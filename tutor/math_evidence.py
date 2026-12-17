"""Math 290 evidence in the shared ledger.

The four older stores (goal_observations, comprehension_evidence, chat_episodes and
evidence) stay authoritative for their own rule engines. Each recorder here writes the
matching lm_observations rows on the caller's connection, so they commit or roll back
with the store write they describe. backfill() rebuilds the same rows, with the same
ids, from the older stores alone.

Condition, family, level and grader are assigned here from application state. A model
supplies only a per-dimension {result, quote}, and validate_dimensions() discards any
part of that it cannot check. The task family of a generated question is the digest of
its own wording (task_family), never the label the generating model gave it.
"""
import json
import sqlite3
import time
import uuid

from . import ledger, registry
from .coredb import meta_set
from .db import dumps

RUBRIC_VERSION = "m290-dim-1"
DIMENSIONS = registry.DIMENSIONS
WRITTEN = ("notation", "communication")
BACKFILL_MARK = "lm_backfill_v1"
TENTATIVE = "tentative; focused check required"
SUPPORTED = "supported by focused check"
WRITTEN_ONLY = "Reasoning shown; a required written step is missing."
ERROR_TAGS = ("none", "concept", "strategy", "logic", "domain", "quantifiers", "direction", "missing_witness",
              "missing_justification", "presentation", "uncertain")
FIXED_ALTERNATIVES = ["A definition may be unavailable.", "The intended approach may be sound but a justification is missing.",
                      "The strategy or logical direction may differ from the assigned target."]
CHAT_OUTCOMES = {"correct": "success", "partial": "gap", "incorrect": "gap", "uncertain": "unknown"}
OLD_OUTCOMES = {"correct": "success", "needs_work": "gap", "uncertain": "unknown"}
FINDINGS = """CREATE TABLE IF NOT EXISTS chat_episode_findings(
  id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, attempt_index INTEGER NOT NULL,
  outcome TEXT, error_tag TEXT, broken_quote TEXT, suspected_cause TEXT,
  alternatives TEXT, status TEXT, created REAL, dimensions TEXT)"""


UNAIDED = """CREATE TABLE IF NOT EXISTS chat_episode_unaided(
  episode_id TEXT PRIMARY KEY, unaided INTEGER NOT NULL, created REAL)"""
COPY_RISK = """CREATE TABLE IF NOT EXISTS chat_episode_copy_risk(
  episode_id TEXT PRIMARY KEY, sources TEXT NOT NULL, created REAL)"""


def ensure_schema(db):
    """Additive only. db is a DbLike or an open connection."""
    ledger.ensure_schema(db)
    db.execute(FINDINGS)
    db.execute(UNAIDED)
    db.execute(COPY_RISK)


# --- what a grader may say -------------------------------------------------

def validate_dimensions(raw, learner_text):
    """{dim: {'result','quote'}} for the four dimensions. Anything unverifiable reads as unknown, never as an error."""
    text = learner_text if isinstance(learner_text, str) else ""
    out = {}
    for dim in DIMENSIONS:
        entry = raw.get(dim) if isinstance(raw, dict) else None
        result = entry.get("result") if isinstance(entry, dict) else None
        quote = entry.get("quote", "") if isinstance(entry, dict) else ""
        if result not in ("ok", "gap") or not isinstance(quote, str) or quote not in text:
            out[dim] = {"result": "unknown", "quote": ""}
        else:
            out[dim] = {"result": result, "quote": quote[:400]}
    return out


def merge_dimensions(first, second):
    """Two graders' verdicts: a dimension keeps its result only where both agree."""
    out = {}
    for dim in DIMENSIONS:
        a, b = (first or {}).get(dim) or {}, (second or {}).get(dim) or {}
        same = a.get("result") in ("ok", "gap") and a.get("result") == b.get("result")
        out[dim] = {"result": a["result"], "quote": a.get("quote", "")} if same else {"result": "unknown", "quote": ""}
    return out


def _stored(dimensions):
    """Dimensions as read back from a saved verdict: enum-checked only, since the text is no longer at hand."""
    out = {}
    for dim in DIMENSIONS:
        entry = dimensions.get(dim) if isinstance(dimensions, dict) else None
        if isinstance(entry, dict) and entry.get("result") in ("ok", "gap"):
            out[dim] = {"result": entry["result"], "quote": str(entry.get("quote") or "")[:400]}
    return out


def gap_dimensions(dimensions):
    return [d for d in DIMENSIONS if ((dimensions or {}).get(d) or {}).get("result") == "gap"]


def written_only(dimensions):
    """The gap dimensions when the reasoning is shown and only its written form is missing, else [].

    Requires conceptual and procedural both 'ok', each backed by a literal quote, and
    every gap to be in notation or communication.
    """
    sound = all(((dimensions or {}).get(d) or {}).get("result") == "ok" and ((dimensions or {}).get(d) or {}).get("quote")
                for d in ("conceptual", "procedural"))
    gaps = gap_dimensions(dimensions)
    return gaps if sound and gaps and all(d in WRITTEN for d in gaps) else []


def alternatives(dimensions, guide=None):
    """Candidate explanations for a hypothesis row: one per gap dimension, else the three general ones."""
    gaps = gap_dimensions(dimensions)
    if not gaps:
        return list(FIXED_ALTERNATIVES)
    guide = guide or registry.GENERAL_GUIDE
    return ["Possible %s gap: %s." % (d, guide.get(d, d)) for d in gaps] + ["The assessment of this response may itself be mistaken."]


def channels(dimensions):
    """{dimension: 'ok'|'gap'|'unknown'}, the shape explain.diagnose reads."""
    return {d: ((dimensions or {}).get(d) or {}).get("result", "unknown") for d in DIMENSIONS}


def dimension_prompt(db, course_id, subject="response"):
    """Prompt clause asking for the four verdicts, worded from the course profile."""
    guide = registry.profile(db, course_id)["dimension_guide"]
    return (' Also return "dimensions":{' + ",".join('%s:{result:"ok"|"gap"|"unknown",quote:string}' % d for d in DIMENSIONS)
            + "}, judging four aspects of the " + subject + " separately: "
            + "; ".join("%s = %s" % (d, guide[d]) for d in DIMENSIONS)
            + ". Each quote is a literal substring of the " + subject + " that shows that verdict, or empty. Use unknown when the "
            + subject + " gives no evidence for that aspect or you are unsure. Sound reasoning that omits a required written "
            "declaration is conceptual ok with a notation gap, not a conceptual gap. These verdicts never change correct or complete.")


# --- recorders -------------------------------------------------------------

def _row(c, sql, args):
    row = c.execute(sql, args).fetchone()
    return None if row is None else tuple(row)


def _taken(c, source, source_id):
    return _row(c, "SELECT 1 FROM lm_observations WHERE source=? AND source_id=? LIMIT 1", (source, str(source_id))) is not None


def _write(c, *, source, source_id, course_id, skill_id, family, outcome, condition, phase, level, grader, grader_model,
           created, facet="", quote="", reason="", detail=None, dimensions=None):
    """One 'overall' row plus a channel row per assessed dimension. Returns the number of rows inserted."""
    if not (course_id and skill_id and source_id):
        return 0
    common = dict(course_id=course_id, skill_id=skill_id, facet=facet, source=source, source_id=str(source_id),
                  family=str(family or "%s:%s" % (source, source_id)), condition=condition, phase=phase, level=level,
                  grader=grader, grader_model=grader_model, rubric_version=RUBRIC_VERSION, created=created)
    added = int(ledger.record(c, ledger.Observation(obs_id="", dimension="overall", outcome=outcome, quote=str(quote or "")[:400],
                                                     reason=str(reason or "")[:400], detail=detail, **common)))
    if outcome == "unknown":        # an unreliable grade says nothing about its parts either
        return added
    for dim, entry in _stored(dimensions).items():
        added += int(ledger.record(c, ledger.Observation(
            obs_id="", dimension=dim, outcome="success" if entry["result"] == "ok" else "gap", quote=entry["quote"],
            reason="", detail=None, **common)))
    return added


def copy_note(names):
    """The ledger's note that the task was not compared with these sources. It never changes what the answer counts for."""
    return {"not_compared": [str(n) for n in names]} if names else None


def _verdict_outcome(verdict):
    if verdict.get("uncertain"):
        return "unknown"
    return "success" if verdict.get("correct") and verdict.get("complete") else "gap"


def _grader(verdict):
    return verdict.get("grader") if verdict.get("grader") in ledger.GRADERS else "ai_single"


def task_family(question):
    """The task family of a generated question: 'q:' plus the digest of its canonical wording, or None.

    The question generator also returns a 'family' label, but a model's label can name a whole
    topic (every question on it would then count once) or differ between two copies of one task
    (each would count). The fingerprint is computed by the application when the question is
    saved, so the same question asked again is one family and a different question is another.
    """
    fingerprint = (question or {}).get("fingerprint")
    return "q:" + str(fingerprint) if fingerprint else None


def _goal_condition(independent, homework, helps):
    return "independent_unfamiliar" if independent else "homework" if homework else "assisted" if helps else "guided"


def record_goal_observation(c, *, course_id, goal_id, attempt, question, verdict, independent, helps, homework, grader_model, not_compared=()):
    """Mirror the goal_observations row just written for this attempt. A repeated call adds nothing."""
    ensure_schema(c)
    saved = _row(c, "SELECT phase,created FROM goal_observations WHERE attempt_id=?", (attempt["id"],))
    phase = saved[0] if saved else question.get("goal_phase")
    outcome = _verdict_outcome(verdict)
    return _write(c, source="goal_observation", source_id=attempt["id"], course_id=course_id, skill_id=goal_id,
                  family=task_family(question), outcome=outcome, condition=_goal_condition(independent, homework, helps),
                  phase=phase, level="standard", grader=_grader(verdict), grader_model=grader_model,
                  detail=copy_note(not_compared), created=saved[1] if saved else attempt.get("created"), quote=verdict.get("broken_quote") if outcome == "gap" else "",
                  reason=verdict.get("error_tag") if outcome == "gap" else "", dimensions=verdict.get("dimensions"))


def record_comprehension(c, *, course_id, topic_id, attempt, verdict, independent, family, grader_model=None, not_compared=()):
    """Mirror the comprehension_evidence row just written for this attempt."""
    ensure_schema(c)
    saved = _row(c, "SELECT created FROM comprehension_evidence WHERE attempt_id=?", (attempt["id"],))
    outcome = _verdict_outcome(verdict)
    return _write(c, source="comprehension", source_id=attempt["id"], course_id=course_id, skill_id=topic_id, family=family,
                  outcome=outcome, condition="independent_unfamiliar" if independent else "assisted", phase=attempt.get("mode"),
                  level="standard", grader=_grader(verdict), grader_model=grader_model,
                  detail=copy_note(not_compared), created=saved[0] if saved else attempt.get("created"), quote=verdict.get("broken_quote") if outcome == "gap" else "",
                  reason=verdict.get("error_tag") if outcome == "gap" else "", dimensions=verdict.get("dimensions"))


def _helps_before(assistance, answered):
    """Help that preceded the first answer. Help given in reply to it does not make that answer assisted."""
    helps = json.loads(assistance) if isinstance(assistance, str) else assistance
    return [h for h in helps or [] if not isinstance(h, dict) or (
        not h.get("after_response") and (answered is None or (h.get("created") or 0) <= answered))]


def note_unaided(c, episode_id, unaided, now=None):
    """Save, once, whether an episode's first answer was given unaided on a task verified as new.

    chat_episodes.independent also requires the answer to be correct, so it cannot say this
    for a wrong answer. The fact is decided when the answer arrives (the novelty comparison
    is made then) and is kept here because chat_episodes itself is never altered.
    """
    c.execute(UNAIDED)
    c.execute("INSERT OR IGNORE INTO chat_episode_unaided VALUES (?,?,?)", (episode_id, int(bool(unaided)), time.time() if now is None else now))


def note_copy_risk(c, episode_id, names, now=None):
    """Save beside a new chat problem which sources it could not be compared with."""
    if names:
        c.execute(COPY_RISK)
        c.execute("INSERT OR IGNORE INTO chat_episode_copy_risk VALUES (?,?,?)", (episode_id, dumps(list(names)), time.time() if now is None else now))


def _unaided(c, episode, mode):
    """The saved fact, or for an episode answered before it was kept, the nearest rule the stored row allows:
    the task was verified as new, it was not homework, and no help came before the first answer."""
    try:
        saved = _row(c, "SELECT unaided FROM chat_episode_unaided WHERE episode_id=?", (episode["id"],))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        saved = None
    if saved is not None:
        return bool(saved[0])
    return bool(episode.get("novelty_verified") and mode != "HOMEWORK"
                and not _helps_before(episode.get("assistance"), episode.get("answered")))


def record_chat_episode(c, *, course_id, episode, specific, dimensions, challenge_verified, mode, grader_model):
    """One observation for an episode's first answer, on the requirement it was mapped to. No row when unmapped.

    dimensions=None means the first answer was graded earlier: its saved verdicts are read back.
    The condition is decided from facts known before grading. A first answer given unaided
    on a task verified as new is independent evidence whether it was right or wrong;
    chat_episodes.independent (which also requires a correct answer) still decides success.
    Whether it was unaided is the saved fact (see note_unaided).
    """
    ensure_schema(c)
    outcome = CHAT_OUTCOMES.get(episode.get("outcome"))
    if not specific or not specific.get("goal_id") or not episode.get("first_answer") or outcome is None:
        return 0
    if _taken(c, "chat_episode", episode["id"]):
        return 0
    if dimensions is None:
        saved = _row(c, "SELECT dimensions FROM chat_episode_findings WHERE episode_id=? AND attempt_index=0", (episode["id"],))
        dimensions = _json(saved[0], {}) if saved else None
    risk = _row(c, "SELECT sources FROM chat_episode_copy_risk WHERE episode_id=?", (episode["id"],))
    independent = bool(episode.get("independent"))
    counted_gap = _unaided(c, episode, mode) and outcome == "gap" and mode != "HOMEWORK"
    condition = ("independent_unfamiliar" if independent or counted_gap else "homework" if mode == "HOMEWORK"
                 else "assisted" if _helps_before(episode.get("assistance"), episode.get("answered")) else "independent_repeat")
    return _write(c, source="chat_episode", source_id=episode["id"], course_id=course_id, skill_id=specific["goal_id"],
                  facet=specific.get("requirement_index", ""), family="chat:" + episode["id"], outcome=outcome, condition=condition,
                  phase=mode, level="harder" if challenge_verified and independent else "standard",
                  grader="ai_double" if independent and outcome == "success" else "ai_single", grader_model=grader_model,
                  detail=copy_note(_json(risk[0], [])) if risk else None, created=episode.get("answered"), dimensions=dimensions)


def _legacy_outcome(stored, verdict):
    if stored == "correct":
        return "success"
    return "unknown" if (verdict or {}).get("outcome") == "pending" else "gap"


def record_legacy(c, *, course_id, skill_id, attempt_id, family, verdict, eligible, created, not_compared=()):
    """Mirror one classic-engine evidence row. A deterministic checker's verdict carries no 'criteria'."""
    ensure_schema(c)
    correct = (verdict or {}).get("outcome") in ("correct", "provisional_correct")
    return _write(c, source="legacy_evidence", source_id=attempt_id, course_id=course_id, skill_id=skill_id, family=family,
                  outcome=_legacy_outcome("correct" if correct else "needs_work", verdict),
                  condition="independent_unfamiliar" if eligible else "assisted", phase="classic", level="standard",
                  grader="ai_single" if "criteria" in (verdict or {}) else "deterministic", grader_model=None, created=created,
                  detail=copy_note(not_compared), dimensions=(verdict or {}).get("dimensions"))


def record_finding(c, *, episode_id, attempt_index, outcome, error_tag, broken_quote, suspected_cause, dimensions, learner_text,
                   guide=None, now=None):
    """Save what the chat grader said about a first answer. A finding is tentative until a focused check.

    A row is written when there is something to keep: a tag, quote or cause on an answer
    that was not correct, or any assessed dimension. Rows without a finding have status 'recorded'.
    """
    c.execute(FINDINGS)
    tag = error_tag if error_tag in ERROR_TAGS and error_tag != "none" else ""
    quote = broken_quote if isinstance(broken_quote, str) and broken_quote and broken_quote in (learner_text or "") else ""
    cause = " ".join(suspected_cause.split())[:400] if isinstance(suspected_cause, str) else ""
    kept = _stored(dimensions)
    flawed = outcome in ("partial", "incorrect")
    finding = flawed and bool(tag or quote or cause or gap_dimensions(kept))
    if not finding and not kept:
        return None
    if _row(c, "SELECT 1 FROM chat_episode_findings WHERE episode_id=? AND attempt_index=?", (episode_id, attempt_index)):
        return None
    fid = "finding_" + uuid.uuid4().hex[:24]
    c.execute("INSERT INTO chat_episode_findings(id,episode_id,attempt_index,outcome,error_tag,broken_quote,suspected_cause,"
              "alternatives,status,created,dimensions) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (fid, episode_id, attempt_index, outcome, tag if flawed else "", quote[:400] if flawed else "", cause if flawed else "",
               dumps(alternatives(kept, guide) if finding else []), TENTATIVE if finding else "recorded",
               time.time() if now is None else now, dumps(kept)))
    return fid


# --- disputes --------------------------------------------------------------

def _amend(c, source, source_id, kind, reason):
    try:
        keys = [row[0] for row in c.execute("SELECT obs_id FROM lm_observations WHERE source=? AND source_id=?",
                                            (source, str(source_id))).fetchall()]
    except sqlite3.OperationalError as exc:        # the ledger does not exist yet
        if "no such table" not in str(exc):
            raise
        return 0
    for key in keys:
        ledger.amend(c, key, kind, reason)
    return len(keys)


def withdraw_legacy(c, families, reason):
    """Call beside `UPDATE evidence SET eligible=0 WHERE family ...`, before it runs: the mirrored rows stop counting too.

    The classic engine withdraws a task family's independent evidence when a hint card, a
    lesson or its solution is shown. Without the matching ledger event the mirrored row
    would go on counting as independent work.
    """
    families = [f for f in families if f]
    if not families:
        return 0
    rows = c.execute("SELECT attempt_id FROM evidence WHERE eligible=1 AND family IN (%s)" % ",".join("?" * len(families)),
                     tuple(families)).fetchall()
    for row in rows:
        downgrade(c, "legacy_evidence", row[0], reason)
    return len(rows)


def reconcile(c):
    """Append a downgrade for every ledger row that still reads as independent after its own store withdrew that.

    The older stores stay authoritative. A row mirrored while its attempt was independent
    and withdrawn there afterwards (homework identified, solution retired) by code that did
    not tell the ledger is brought into line here. Rows are never rewritten. Returns the
    number of attempts downgraded.
    """
    tables, done = _tables(c), 0
    checks = (("legacy_evidence", "evidence", "SELECT attempt_id FROM evidence WHERE eligible=0"),
              ("comprehension", "comprehension_evidence", "SELECT attempt_id FROM comprehension_evidence WHERE independent=0"),
              ("goal_observation", "goal_observations", "SELECT attempt_id FROM goal_observations WHERE independent=0"),
              # a chat success needs the stored independent flag; a counted chat gap never had it
              ("chat_episode", "chat_episodes", "SELECT id FROM chat_episodes WHERE independent=0"))
    for source, table, sql in checks:
        if table not in tables:
            continue
        withdrawn = {str(row[0]) for row in c.execute(sql).fetchall()}
        live = {}
        for obs_key, source_id, outcome in c.execute(
                "SELECT obs_id,source_id,outcome FROM lm_observations WHERE source=? AND dimension='overall' "
                "AND condition='independent_unfamiliar'", (source,)).fetchall():
            if source_id in withdrawn and not (source == "chat_episode" and outcome != "success"):
                live.setdefault(source_id, []).append(obs_key)
        for source_id, keys in live.items():
            latest = [ledger._latest_event(c, key) for key in keys]
            if any(event is None or event[0] == "restore" for event in latest):
                downgrade(c, source, source_id, "withdrawn in its own record; ledger brought into line")
                done += 1
    return done


def void(c, source, source_id, reason):
    """Withdraw every row of one attempt (overall and channels). Rows stay; an event is appended."""
    _amend(c, source, source_id, "void", reason)


def downgrade(c, source, source_id, reason):
    """An attempt later identified as helped (for example homework) stops counting as independent."""
    _amend(c, source, source_id, "downgrade_assisted", reason)


def resolve_probe(c, goal_id, hypothesised, probe_dimensions, correct):
    """Settle the open hypotheses of a goal from a focused check. Returns the new status, or None when nothing is settled.

    A check that passes does not support the suspected gap. A check that fails on a
    hypothesised dimension supports it. A failure elsewhere leaves the hypothesis open.
    """
    if correct:
        status = "not supported; see " + ", ".join(hypothesised) if hypothesised else "follow-up succeeded; cause still uncertain"
    elif hypothesised and set(hypothesised) & set(gap_dimensions(probe_dimensions)):
        status = SUPPORTED
    else:
        return None
    c.execute("UPDATE goal_hypotheses SET status=? WHERE goal_id=? AND status LIKE 'tentative%'", (status, goal_id))
    return status


# --- backfill and gates ----------------------------------------------------

def _tables(c):
    return {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _json(value, default):
    try:
        loaded = json.loads(value) if isinstance(value, str) and value else default
    except ValueError:
        return default
    return loaded if isinstance(loaded, type(default)) else default


def backfill(store):
    """Mirror every row of the four older stores into the ledger. Safe to run again: existing rows are kept.

    Returns the number of source rows mirrored per source, plus 'added', the rows this run
    inserted. Rows are written oldest first so each stored prior matches a replay. A row
    already mirrored is never rewritten; when its own store has since withdrawn its
    independence, reconcile() appends the matching event.
    """
    counts = {"goal_observation": 0, "comprehension": 0, "chat_episode": 0, "legacy_evidence": 0, "added": 0}
    with store.transaction() as c:
        ensure_schema(c)
        tables = _tables(c)
        jobs = []
        if {"goal_observations", "performance_goals", "study_attempts"} <= tables:
            for r in c.execute("""SELECT o.attempt_id,o.goal_id,o.phase,o.independent,o.outcome,o.assistance,o.created,g.course_id,
                    a.verdict,a.family,q.family AS question_family,q.fingerprint,json_extract(s.state,'$.loop.homework') AS homework,s.mode
                    FROM goal_observations o JOIN performance_goals g ON g.id=o.goal_id
                    LEFT JOIN study_attempts a ON a.id=o.attempt_id LEFT JOIN study_questions q ON q.id=a.question_id
                    LEFT JOIN study_sessions s ON s.id=a.session_id""").fetchall():
                verdict = _json(r["verdict"], {})
                outcome = OLD_OUTCOMES.get(r["outcome"], "unknown")
                jobs.append((r["created"], "goal_observation", dict(
                    source="goal_observation", source_id=r["attempt_id"], course_id=r["course_id"], skill_id=r["goal_id"],
                    family=task_family({"fingerprint": r["fingerprint"]}), outcome=outcome,
                    condition=_goal_condition(r["independent"], r["homework"] or r["mode"] == "HOMEWORK", _json(r["assistance"], [])),
                    phase=r["phase"], level="standard", grader=_grader(verdict), grader_model=None, created=r["created"],
                    quote=verdict.get("broken_quote") if outcome == "gap" else "",
                    reason=verdict.get("error_tag") if outcome == "gap" else "", dimensions=verdict.get("dimensions"))))
        if {"comprehension_evidence", "study_attempts", "study_sessions"} <= tables:
            for r in c.execute("""SELECT e.attempt_id,e.topic_id,e.outcome,e.independent,e.family,e.created,a.verdict,a.mode,s.course_id,q.fingerprint
                    FROM comprehension_evidence e JOIN study_attempts a ON a.id=e.attempt_id
                    JOIN study_sessions s ON s.id=a.session_id LEFT JOIN study_questions q ON q.id=a.question_id""").fetchall():
                verdict = _json(r["verdict"], {})
                outcome = OLD_OUTCOMES.get(r["outcome"], "unknown")
                jobs.append((r["created"], "comprehension", dict(
                    source="comprehension", source_id=r["attempt_id"], course_id=r["course_id"], skill_id=r["topic_id"],
                    family=task_family({"fingerprint": r["fingerprint"]}), outcome=outcome,
                    condition="independent_unfamiliar" if r["independent"] else "assisted", phase=r["mode"], level="standard", grader=_grader(verdict), grader_model=None, created=r["created"],
                    quote=verdict.get("broken_quote") if outcome == "gap" else "",
                    reason=verdict.get("error_tag") if outcome == "gap" else "", dimensions=verdict.get("dimensions"))))
        if {"chat_episodes", "chat_episode_skill"} <= tables:
            harder = ({row[0] for row in c.execute("SELECT episode_id FROM chat_challenge_checks WHERE verified=1").fetchall()}
                      if "chat_challenge_checks" in tables else set())
            for r in c.execute("""SELECT e.*,k.goal_id,k.requirement_index FROM chat_episodes e
                    JOIN chat_episode_skill k ON k.episode_id=e.id AND k.verified=1 WHERE e.first_answer!=''""").fetchall():
                ep = dict(r)
                if ep["outcome"] in CHAT_OUTCOMES:
                    jobs.append((ep["answered"], "chat_episode", dict(
                        course_id=ep["course_id"], episode=ep, specific={"goal_id": ep["goal_id"], "requirement_index": ep["requirement_index"]},
                        dimensions=None, challenge_verified=ep["id"] in harder, mode=ep["mode"], grader_model=None)))
        if {"evidence", "attempts"} <= tables:
            for r in c.execute("""SELECT e.attempt_id,e.course_id,e.skill_id,e.family,e.outcome,e.eligible,e.created,a.verdict
                    FROM evidence e LEFT JOIN attempts a ON a.id=e.attempt_id""").fetchall():
                verdict = _json(r["verdict"], {})
                jobs.append((r["created"], "legacy_evidence", dict(
                    source="legacy_evidence", source_id=r["attempt_id"], course_id=r["course_id"], skill_id=r["skill_id"],
                    family=r["family"], outcome=_legacy_outcome(r["outcome"], verdict),
                    condition="independent_unfamiliar" if r["eligible"] else "assisted", phase="classic", level="standard",
                    grader="ai_single" if "criteria" in verdict else "deterministic", grader_model=None, created=r["created"],
                    dimensions=verdict.get("dimensions"))))
        for _created, source, job in sorted(jobs, key=lambda j: (j[0] or 0, j[1])):
            if source == "chat_episode":
                added = record_chat_episode(c, **job)
                present = added or _taken(c, source, job["episode"]["id"])
            else:
                added = 0 if _taken(c, source, job["source_id"]) else _write(c, **job)
                present = added or _taken(c, source, job["source_id"])
            counts[source] += int(bool(present))
            counts["added"] += added
        reconciled = reconcile(c)
        meta_set(c, BACKFILL_MARK, {"counts": counts, "reconciled": reconciled, "at": time.time(), "rubric_version": RUBRIC_VERSION})
    return counts


def gates(store, course_id):
    """{goal_id: {'status','blocked','due'}} as the goal loop sees it; the ledger never writes goal_model.

    blocked: a prerequisite (direct or not) is needs_work or deferred, or the goal itself is
    deferred until a later time. due: the review time of a ready or retained goal, None when
    nothing is scheduled.
    """
    from .goals290 import goals
    try:
        rows = goals(store, course_id)
        models = {m["goal_id"]: m for m in store.rows(
            "SELECT m.* FROM goal_model m JOIN performance_goals g ON g.id=m.goal_id WHERE g.course_id=?", (course_id,))}
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return {}
    now = time.time()
    unresolved = {k for k, m in models.items() if m["status"] in ("needs_work", "deferred")}
    held = set()
    for _ in rows:
        more = {g["id"] for g in rows if (unresolved | held).intersection(g["prerequisites"])} - held
        if not more:
            break
        held |= more
    out = {}
    for g in rows:
        m = models.get(g["id"])
        if not m:
            continue
        waiting = m["status"] == "deferred" and (m["review_due"] or 0) > now
        due = m["review_due"] if m["status"] in ("ready", "retained") and (m["review_due"] or 0) > 0 else None
        out[g["id"]] = {"status": m["status"], "blocked": g["id"] in held or waiting, "due": due}
    return out
