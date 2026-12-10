"""Math 290 evidence in the shared ledger: dimension verdicts, dual-write, disputes and backfill.

Every provider call goes to DemoProvider. Its grading convention ("bad" is incorrect,
"uncertain" is uncertain) is a controller fixture and says nothing about real mathematics.
"""
import json
import shutil
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from tutor import explain, learner_model, ledger, math_evidence, registry
from tutor.db import Store, dumps
from tutor.demo_provider import DemoProvider, comprehension_grade
from tutor.server import create_app

GOAL = "m290.injectivity_proofs"
DECLARED = "Since f(a)=f(b) forces a=b, the map is injective"
OMITTED = DECLARED + " [variables not declared]"


def grade(context):
    """The default fixture, plus one response whose reasoning is sound and whose declaration is missing."""
    response = str(context.get("response") or "")
    if "[variables not declared]" not in response:
        return comprehension_grade(context)
    dims = {"conceptual": {"result": "ok", "quote": "f(a)=f(b) forces a=b"}, "procedural": {"result": "ok", "quote": "the map is injective"},
            "notation": {"result": "gap", "quote": "[variables not declared]"}, "communication": {"result": "unknown", "quote": ""}}
    return {"correct": True, "complete": False, "uncertain": False, "substantive": True, "error_tag": "presentation",
            "useful_quote": "f(a)=f(b) forces a=b", "broken_quote": "", "reason": "The variables are never introduced.",
            "question": "Where do a and b come from?", "conceptual": True, "generation": True, "application": True, "dimensions": dims}


@pytest.fixture
def env(tmp_path):
    ai = DemoProvider({"comprehension_grade": grade})
    app = create_app(tmp_path, ai)
    with TestClient(app) as client:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        yield client, app, ai


def view(env, sid):
    return env[0].get("/api/courses/math290/study/" + sid).json()


def begin(env, goal=GOAL, familiarity="try", mode="PROVE", cold=False):
    body = {"familiarity": familiarity, "mode": mode, **({"mixed_review": True} if cold else {"goal_id": goal})}
    r = env[0].post("/api/courses/math290/learn", json=body)
    assert r.status_code == 200, r.text
    assert view(env, r.json()["id"])["status"] == "active"
    return r.json()["id"]


def event(env, sid, kind, **fields):
    body = {"kind": kind, "event_id": str(time.time_ns()), "expected_revision": view(env, sid)["revision"], **fields}
    return env[0].post("/api/courses/math290/study/" + sid + "/events", json=body)


def answer(env, sid, text="valid argument"):
    r = event(env, sid, "answer", text=text)
    assert r.status_code == 200, r.text
    return view(env, sid)


def store(env):
    return env[1].state.store


def model(env, goal=GOAL):
    return store(env).one("SELECT * FROM goal_model WHERE goal_id=?", (goal,))


def rows(env, source="goal_observation", skill=GOAL):
    return [o for o in ledger.observations(store(env), "math290", skill) if o.source == source]


def by_dimension(env, **kw):
    return {o.dimension: o for o in rows(env, **kw)}


def hypotheses(env):
    return store(env).rows("SELECT * FROM goal_hypotheses WHERE goal_id=? ORDER BY created", (GOAL,))


def estimate(env, skill=GOAL, dimension="overall"):
    return learner_model.estimate(ledger.observations(store(env), "math290", skill, dimension), time.time())


# --- validate_dimensions ----------------------------------------------------

def test_dimension_verdicts_are_kept_only_when_they_can_be_checked():
    text = "Let a and b be integers. Then f(a)=f(b)."
    raw = {"conceptual": {"result": "ok", "quote": "f(a)=f(b)"}, "procedural": {"result": "gap", "quote": "not in the response"},
           "notation": {"result": "excellent", "quote": "Let a"}, "communication": {"result": "gap", "quote": ""}}
    assert math_evidence.validate_dimensions(raw, text) == {
        "conceptual": {"result": "ok", "quote": "f(a)=f(b)"}, "procedural": {"result": "unknown", "quote": ""},
        "notation": {"result": "unknown", "quote": ""}, "communication": {"result": "gap", "quote": ""}}
    unknown = {d: {"result": "unknown", "quote": ""} for d in registry.DIMENSIONS}
    for missing in (None, "ok", [], {"conceptual": "ok"}, {"conceptual": {"result": "ok", "quote": 7}}):
        assert math_evidence.validate_dimensions(missing, text) == unknown
    # The written-only rule needs both reasoning verdicts backed by a quote.
    assert math_evidence.written_only({**raw, "procedural": {"result": "ok", "quote": "Then"}, "notation": {"result": "gap", "quote": ""}}) == ["notation", "communication"]
    assert math_evidence.written_only({"conceptual": {"result": "ok", "quote": ""}, "procedural": {"result": "ok", "quote": "x"},
                                       "notation": {"result": "gap", "quote": "x"}}) == []
    assert math_evidence.written_only(unknown) == []


def test_prompt_clause_is_worded_from_the_course_profile(env):
    clause = math_evidence.dimension_prompt(store(env), "math290")
    assert "variables declared with their domains" in clause and all(d in clause for d in registry.DIMENSIONS)
    assert "variables declared" not in math_evidence.dimension_prompt(store(env), "some-other-course")
    assert registry.GENERAL_GUIDE["notation"] in math_evidence.dimension_prompt(store(env), "some-other-course")


def test_first_start_installs_the_seeded_course_and_prompts_take_its_scope(env):
    s = store(env)
    profile = registry.profile(s, "math290")
    assert profile["origin"] == "seed" and profile["domain"] == "proof"
    assert s.one("SELECT COUNT(*) n FROM kg_nodes WHERE course_id='math290' AND kind='skill'")["n"] == 35
    begin(env)
    prepared = [c for p, c in env[2].calls if p == "goal_prepare"]
    assert prepared and all(c["scope"].startswith(profile["scope_label"]) for c in prepared)
    # A second start changes nothing: the install and the backfill are both idempotent.
    nodes, marker = s.one("SELECT COUNT(*) n FROM kg_nodes")["n"], s.one("SELECT value FROM core_meta WHERE key='lm_backfill_v1'")
    from tutor.goals290 import initialize
    initialize(s)
    assert s.one("SELECT COUNT(*) n FROM kg_nodes")["n"] == nodes and s.one("SELECT value FROM core_meta WHERE key='lm_backfill_v1'") == marker


# --- (b) reasoning shown, written step missing --------------------------------

def test_notation_only_gap_is_developing_without_a_probe(env):
    sid = begin(env)
    after = answer(env, sid, OMITTED)
    assert model(env)["status"] == "developing"
    assert json.loads(model(env)["body"])["conclusion"] == "Reasoning shown; a required written step is missing."
    assert after["status"] == "active" and after["loop"]["phase"] == "diagnostic"
    assert "Part of the requested work appears to be missing." in after["feedback"] and "What would you write for that part?" in after["feedback"]
    assert not [c for p, c in env[2].calls if p == "goal_prepare" and c["phase"] == "probe"]
    assert not store(env).one("SELECT COUNT(*) n FROM goal_assistance WHERE kind='focused_diagnostic'")["n"]
    got = by_dimension(env)
    assert {d: o.outcome for d, o in got.items()} == {"overall": "gap", "conceptual": "success", "procedural": "success", "notation": "gap"}
    assert len({(o.source_id, o.family, o.condition, o.created) for o in got.values()}) == 1      # channels share their sibling's facts
    assert got["overall"].condition == "independent_unfamiliar" and got["overall"].phase == "diagnostic"
    verdict = json.loads(store(env).one("SELECT verdict FROM study_attempts WHERE id=?", (got["overall"].source_id,))["verdict"])
    found = explain.diagnose(math_evidence.channels(verdict["dimensions"]), "proof")
    assert found == [{"code": "notation_not_concept", "text": "Reasoning shown; a required written step is missing."}]
    (hypothesis,) = hypotheses(env)
    assert hypothesis["claim"] == "Reasoning shown; a required written step is missing."
    alternatives = json.loads(hypothesis["alternatives"])
    assert alternatives[0].startswith("Possible notation gap: variables declared") and not any("definition may be unavailable" in a for a in alternatives)
    # The learner supplies the missing part on the same question; the loop then moves to fresh independent work.
    assert answer(env, sid, DECLARED + ", for arbitrary integers a and b.")["loop"]["phase"] == "related"
    # The goal loop stores the completed revision as its own non-independent row; the ledger mirrors it with no weight.
    revision = [o for o in rows(env) if o.dimension == "overall"][-1]
    assert (revision.outcome, revision.condition) == ("success", "guided") and learner_model.weight(revision, set())[0] == 0.0
    assert estimate(env)["n_effective"] == 1 and estimate(env)["gaps"] == 1 and model(env)["status"] == "developing"


def test_conceptual_gap_is_needs_work_with_a_probe(env):
    sid = begin(env)
    after = answer(env, sid, "bad reasoning")
    assert model(env)["status"] == "needs_work" and after["loop"]["phase"] == "probe"
    got = by_dimension(env)
    assert {d: o.outcome for d, o in got.items()} == {"overall": "gap", "conceptual": "gap"}
    verdict = json.loads(store(env).one("SELECT verdict FROM study_attempts WHERE id=?", (got["overall"].source_id,))["verdict"])
    assert explain.diagnose(math_evidence.channels(verdict["dimensions"]), "proof")[0]["code"] in ("concept_not_notation", "cannot_separate")
    assert json.loads(hypotheses(env)[0]["alternatives"])[0].startswith("Possible conceptual gap")


def test_grader_without_dimensions_keeps_the_old_behaviour(tmp_path):
    def plain(context):
        result = comprehension_grade(context)
        del result["dimensions"]
        return result
    app = create_app(tmp_path, DemoProvider({"comprehension_grade": plain}))
    with TestClient(app) as client:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        e = (client, app, None)
        sid = begin(e)
        assert answer(e, sid, "bad reasoning")["loop"]["phase"] == "probe" and model(e)["status"] == "needs_work"
        assert [o.dimension for o in rows(e)] == ["overall"]
        assert json.loads(hypotheses(e)[0]["alternatives"]) == math_evidence.FIXED_ALTERNATIVES
        assert answer(e, sid)["loop"]["phase"] == "return"
        assert hypotheses(e)[0]["status"] == "follow-up succeeded; cause still uncertain"


# --- (c) uncertain and pending ------------------------------------------------

def test_uncertain_verdict_is_unknown_weight_zero_and_no_hypothesis(env):
    sid = begin(env)
    answer(env, sid, "uncertain argument")
    (obs,) = rows(env)
    assert obs.outcome == "unknown" and obs.dimension == "overall"
    assert learner_model.weight(obs, set()) == (0.0, "not assessed or grade uncertain")
    assert estimate(env)["n_effective"] == 0 and estimate(env)["tallies"]["unknown"] == 1
    assert hypotheses(env) == [] and model(env)["status"] == "unassessed"


def classic_round(client, app, text):
    r = client.post("/api/courses/math290/sessions", json={"kind": "problem_frq"})
    assert r.status_code == 200, r.text
    aid = r.json()["id"]
    while not (a := client.get(f"/api/courses/math290/sessions/{aid}").json())["closed"]:
        sent = client.post(f"/v1/assignments/{aid}/events", json={"kind": "submit_attempt", "event_id": f"e-{time.time_ns()}",
                           "expected_revision": a["revision"], "slot": a["cursor"], "text": text, "ink": {}})
        assert sent.status_code == 200, sent.text
    return client.get(f"/api/courses/math290/sessions/{aid}").json()


def test_pending_legacy_rubric_writes_no_evidence_and_no_gap(env):
    client, app, _ = env
    closed = classic_round(client, app, "uncertain response for model review")
    assert all(r["verdict"]["outcome"] == "pending" for r in closed["review"])
    assert store(env).one("SELECT COUNT(*) n FROM attempts WHERE status='graded'")["n"] == len(closed["review"]) > 0
    assert store(env).one("SELECT COUNT(*) n FROM evidence")["n"] == 0
    assert store(env).one("SELECT COUNT(*) n FROM gaps")["n"] == 0
    assert [o for o in ledger.observations(store(env), "math290") if o.source == "legacy_evidence"] == []


def test_resolved_legacy_rubric_is_mirrored_as_assisted(env):
    client, app, _ = env
    closed = classic_round(client, app, "bad response for model review")
    evidence = store(env).rows("SELECT * FROM evidence ORDER BY created")
    assert len(evidence) == len(closed["review"]) > 0 and {e["outcome"] for e in evidence} == {"needs_work"}
    mirrored = [o for o in ledger.observations(store(env), "math290") if o.source == "legacy_evidence" and o.dimension == "overall"]
    assert sorted(o.source_id for o in mirrored) == sorted(e["attempt_id"] for e in evidence)
    for o in mirrored:
        row = next(e for e in evidence if e["attempt_id"] == o.source_id)
        # A model-only rubric grade is never eligible, so it is recorded and carries no weight.
        assert (o.skill_id, o.family, o.outcome, o.condition, o.grader, o.created) == (
            row["skill_id"], row["family"], "gap", "assisted", "ai_single", row["created"])
        assert learner_model.weight(o, set())[0] == 0.0


# --- (d) assisted and homework ------------------------------------------------

def seed_chat(app, episode, assistance=(), novelty=False, mode="LEARN", problem="Prove the synthetic map is injective."):
    now = time.time()
    sid = "session-" + episode
    state = {"context_id": episode, "episode_id": episode, "current_problem": problem, "last_justified": "",
             "next_obstacle": "Complete the saved proof.", "problem_status": "open", "problem_started": False,
             "pending": None, "pending_reading": None, "detour": None, "homework": ""}
    timer = {"duration_seconds": 1800, "elapsed": 0, "running_since": now, "break_started": None}
    plan = {"steps": [{"id": "step-1", "title": "Prove the target", "note": "", "status": "current"}], "current_step": "step-1", "parking_lot": []}
    s = app.state.store
    s.execute("INSERT INTO chat_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              (sid, "math290", mode, "active", "Prove the target.", "", dumps(plan), dumps(state), dumps(timer), 0, now, now))
    s.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (episode, sid, "math290", problem, "synthetic", mode, "", "", dumps([]), dumps(list(assistance)), "unassessed", 0,
               int(novelty), now, None, None, 1))
    if novelty:
        s.execute("INSERT INTO chat_episode_novelty VALUES (?,?)", (episode, dumps([])))
    return sid


def reply(text, **changes):
    return {"reply": text, "intent": "answer", "step_action": "stay", "current_problem": "", "last_justified": "",
            "next_obstacle": "Continue the saved task.", "problem_status": "open", "assistance": "none", "correctness": "not_assessed",
            "skill": "injectivity", "citation_ids": [], "generated_problem": "", "detour_action": "none", "detour_topic": "",
            "plan_updates": [], "skill_goal_id": GOAL, "skill_requirement_index": 0, **changes}


def say(client, sid, message, event_id):
    r = client.post(f"/api/courses/math290/chat-session/{sid}/messages", json={"message": message, "event_id": event_id})
    assert r.status_code == 200, r.text
    body = r.json()
    return body.get("session", body)


def chat_rows(env, episode):
    return {o.dimension: o for o in ledger.observations(store(env), "math290", GOAL) if o.source == "chat_episode" and o.source_id == episode}


def test_assisted_chat_episode_is_recorded_with_weight_zero_and_a_tentative_finding(env):
    client, app, ai = env
    message = "Suppose f(a)=f(b). Then a=b because the map is linear."
    dims = {"conceptual": {"result": "ok", "quote": "Suppose f(a)=f(b)"}, "procedural": {"result": "gap", "quote": "because the map is linear"},
            "notation": {"result": "ok", "quote": "INVENTED QUOTE"}, "communication": {"result": "unknown", "quote": ""}}
    ai.script["conversation_reply"] = [reply("Which property of the map gives that step?", correctness="incorrect", error_tag="missing_justification",
                                             broken_quote="because the map is linear", suspected_cause="The   step may rest on an unstated property.",
                                             dimensions=dims)]
    sid = seed_chat(app, "helped", assistance=[{"kind": "hint", "created": time.time() - 30}])
    assert not say(client, sid, message, "first").get("pending")
    got = chat_rows(env, "helped")
    assert {d: o.outcome for d, o in got.items()} == {"overall": "gap", "conceptual": "success", "procedural": "gap"}     # the unverifiable quote is dropped
    overall = got["overall"]
    assert (overall.condition, overall.facet, overall.family, overall.level, overall.grader) == ("assisted", "0", "chat:helped", "standard", "ai_single")
    assert learner_model.weight(overall, set()) == (0.0, "assisted: not independent evidence")
    assert estimate(env)["n_effective"] == 0 and estimate(env)["tallies"]["assisted_gap"] == 1
    (finding,) = store(env).rows("SELECT * FROM chat_episode_findings")
    assert (finding["episode_id"], finding["attempt_index"], finding["outcome"], finding["error_tag"], finding["broken_quote"]) == (
        "helped", 0, "incorrect", "missing_justification", "because the map is linear")
    assert finding["suspected_cause"] == "The step may rest on an unstated property." and finding["status"] == "tentative; focused check required"
    assert json.loads(finding["alternatives"])[0].startswith("Possible procedural gap")
    # A revision is not a new observation.
    ai.script["conversation_reply"] = [reply("Valid and complete.", correctness="correct", problem_status="complete")]
    say(client, sid, "Suppose f(a)=f(b). Then 3a=3b, so a=b.", "second")
    assert set(chat_rows(env, "helped")) == {"overall", "conceptual", "procedural"} and chat_rows(env, "helped")["overall"].outcome == "gap"
    assert store(env).one("SELECT COUNT(*) n FROM chat_episode_findings")["n"] == 1


def test_chat_quote_that_is_not_literal_is_dropped_and_unmapped_work_has_no_ledger_row(env):
    client, app, ai = env
    ai.script["conversation_reply"] = [reply("Check that step.", correctness="partial", error_tag="not-a-tag", broken_quote="WORDS NOT WRITTEN",
                                             suspected_cause="A justification may be missing.", skill_goal_id="m290.no_such_goal")]
    sid = seed_chat(app, "unmapped")
    say(client, sid, "The map is injective since it is increasing.", "first")
    assert chat_rows(env, "unmapped") == {}
    (finding,) = store(env).rows("SELECT * FROM chat_episode_findings")
    assert (finding["error_tag"], finding["broken_quote"], finding["suspected_cause"]) == ("", "", "A justification may be missing.")


def test_independent_chat_success_counts_once_as_ai_double(env):
    client, app, ai = env
    ai.script["conversation_reply"] = [reply("Valid and complete.", correctness="correct", problem_status="complete")]
    sid = seed_chat(app, "cold", novelty=True, mode="PROVE")
    say(client, sid, "Suppose f(a)=f(b). Then 3a=3b, so a=b. Hence f is injective.", "first")
    assert store(env).one("SELECT independent FROM chat_episodes WHERE id='cold'")["independent"] == 1
    got = chat_rows(env, "cold")
    assert (got["overall"].outcome, got["overall"].condition, got["overall"].grader) == ("success", "independent_unfamiliar", "ai_double")
    assert estimate(env)["n_effective"] == 1 and estimate(env)["successes"] == 1


def test_independent_chat_answer_later_identified_as_copied_stops_counting(env):
    client, app, ai = env
    ai.script["conversation_reply"] = [reply("Valid and complete.", correctness="correct", problem_status="complete"),
                                       reply("Thank you for saying so.", intent="other")]
    sid = seed_chat(app, "copied", novelty=True, mode="PROVE")
    say(client, sid, "Suppose f(a)=f(b). Then 3a=3b, so a=b. Hence f is injective.", "first")
    assert estimate(env)["n_effective"] == 1
    say(client, sid, "To be honest, I copied that argument from a worked example.", "second")
    assert store(env).one("SELECT independent FROM chat_episodes WHERE id='copied'")["independent"] == 0
    # The ledger follows the episode: the row is kept, reads as assisted and no longer counts.
    assert chat_rows(env, "copied")["overall"].condition == "assisted" and estimate(env)["n_effective"] == 0
    stored = store(env).rows("SELECT condition FROM lm_observations WHERE source='chat_episode' AND dimension='overall'")
    assert [r["condition"] for r in stored] == ["independent_unfamiliar"]
    assert store(env).one("SELECT COUNT(*) n FROM lm_events WHERE kind='downgrade_assisted'")["n"] >= 1


def test_auxiliary_check_failure_is_recorded_and_the_reply_still_arrives(env):
    client, app, ai = env
    ai.fail.add("conversation_skill_mapping")
    ai.script["conversation_reply"] = [reply("Check that step.", correctness="incorrect")]
    sid = seed_chat(app, "outage")
    after = say(client, sid, "The map is injective since it is increasing.", "first")
    assert not after.get("pending") and after["messages"][-1]["content"] == "Check that step."
    assert store(env).one("SELECT COUNT(*) n FROM chat_episode_skill")["n"] == 0 and chat_rows(env, "outage") == {}
    with sqlite3.connect(store(env).keypath) as keys:
        failures = [json.loads(body) for (body,) in keys.execute("SELECT body FROM keys WHERE item_id LIKE 'conversation_failure_%'")]
    assert [(f["kind"], f["error_type"]) for f in failures] == [("skill_mapping", "AIUnavailable")]


def test_detour_success_does_not_overwrite_what_the_first_answer_showed(env):
    client, app, ai = env
    sid = seed_chat(app, "detour", problem="What must equal outputs of an injective map imply?")
    s = store(env)
    answered = time.time() - 600
    s.execute("UPDATE chat_episodes SET first_answer='an earlier wrong answer',outcome='incorrect',answered=? WHERE id='detour'", (answered,))
    state = json.loads(s.one("SELECT state FROM chat_sessions WHERE id=?", (sid,))["state"])
    state["detour"] = {"phase": "learning", "parent_problem": "", "reported_gap": "injectivity"}
    s.execute("UPDATE chat_sessions SET state=? WHERE id=?", (dumps(state), sid))
    after = say(client, sid, "Equal outputs force equal inputs.", "detour-answer")
    assert after["messages"][-1]["content"].startswith("You have shown understanding.")
    row = s.one("SELECT * FROM chat_episodes WHERE id='detour'")
    assert (row["first_answer"], row["outcome"], row["independent"], row["answered"]) == ("an earlier wrong answer", "incorrect", 0, answered)
    assert [(r["text"], r["outcome"]) for r in json.loads(row["revisions"])] == [("Equal outputs force equal inputs.", "correct")]
    # With no earlier answer the detour response is the first answer and is recorded as correct.
    sid = seed_chat(app, "detour-fresh", problem="What must equal outputs of an injective map imply?")
    state["context_id"] = state["episode_id"] = "detour-fresh"
    s.execute("UPDATE chat_sessions SET state=? WHERE id=?", (dumps(state), sid))
    say(client, sid, "Equal outputs force equal inputs.", "detour-first")
    row = s.one("SELECT * FROM chat_episodes WHERE id='detour-fresh'")
    assert (row["first_answer"], row["outcome"], row["independent"]) == ("Equal outputs force equal inputs.", "correct", 0)


def test_homework_goal_attempt_is_recorded_with_weight_zero(env):
    sid = begin(env)
    assert event(env, sid, "message", text="This is my graded homework.").status_code == 200
    answer(env, sid)
    (obs,) = [o for o in rows(env) if o.dimension == "overall"]
    assert obs.outcome == "success" and obs.condition == "homework"
    assert learner_model.weight(obs, set()) == (0.0, "homework: not independent evidence")
    assert estimate(env)["n_effective"] == 0


def test_work_done_before_homework_was_identified_stops_counting(env):
    sid = begin(env)
    answer(env, sid, OMITTED)
    assert estimate(env)["n_effective"] == 1
    assert event(env, sid, "message", text="This is my graded homework.").status_code == 200
    assert {o.condition for o in rows(env)} == {"assisted"} and estimate(env)["n_effective"] == 0
    stored = store(env).rows("SELECT condition FROM lm_observations WHERE source='goal_observation'")
    assert [r["condition"] for r in stored] == ["independent_unfamiliar"] * 4            # the rows themselves are not rewritten


# --- (e) replay and dispute ---------------------------------------------------

def test_replaying_an_attempt_leaves_one_row_and_a_dispute_voids_it(env):
    sid = begin(env)
    answer(env, sid)
    assert model(env)["status"] == "ready"
    path = lambda: next(g for g in env[1].state.study.goal_loop.path("math290")["goals"] if g["id"] == GOAL)
    assert path()["independent_successes"] == 1 and estimate(env)["successes"] == 1
    attempt = store(env).one("SELECT * FROM study_attempts")
    (first,) = [o for o in rows(env) if o.dimension == "overall"]
    assert first.obs_id == ledger.obs_id("goal_observation", attempt["id"], GOAL) and first.grader == "ai_double"
    before = store(env).one("SELECT COUNT(*) n FROM lm_observations")["n"]
    question = {"family": first.family, "goal_phase": "diagnostic"}
    with store(env).transaction() as c:
        again = math_evidence.record_goal_observation(c, course_id="math290", goal_id=GOAL, attempt=attempt, question=question,
            verdict=json.loads(attempt["verdict"]), independent=True, helps=[], homework=False, grader_model="demo-fake")
    assert again == 0 and store(env).one("SELECT COUNT(*) n FROM lm_observations")["n"] == before
    assert event(env, sid, "dispute").status_code == 200
    assert path()["independent_successes"] == 0
    voided = rows(env)
    assert voided and all(o.voided and o.void_reason == "assessment disputed" for o in voided)
    assert estimate(env)["successes"] == 0 and estimate(env)["n_effective"] == 0 and estimate(env)["tallies"]["voided"] == 1
    assert all(o.voided for o in rows(env, "comprehension", attempt["topic_id"]))
    assert store(env).one("SELECT COUNT(*) n FROM lm_observations")["n"] == before          # nothing was deleted or rewritten
    events = store(env).one("SELECT COUNT(*) n FROM lm_events")["n"]
    with store(env).transaction() as c:
        math_evidence.void(c, "goal_observation", attempt["id"], "second dispute")
        math_evidence.void(c, "goal_observation", "no-such-attempt", "unknown")
    assert store(env).one("SELECT COUNT(*) n FROM lm_events")["n"] == events


def test_recheck_keeps_the_first_row_voided(env):
    sid = begin(env)
    answer(env, sid, "bad reasoning")
    assert event(env, sid, "dispute").status_code == 200
    assert event(env, sid, "reassess").status_code == 200
    got = rows(env)
    assert len([o for o in got if o.dimension == "overall"]) == 1 and all(o.voided for o in got)
    assert estimate(env)["n_effective"] == 0


# --- (f) hypothesis resolution ------------------------------------------------

def test_failed_probe_on_the_same_dimension_supports_the_hypothesis(env):
    sid = begin(env)
    assert answer(env, sid, "bad reasoning")["loop"]["phase"] == "probe"
    assert [h["status"] for h in hypotheses(env)] == ["tentative; focused check required"]
    answer(env, sid, "bad again")
    assert [h["status"] for h in hypotheses(env)] == ["supported by focused check", "tentative; focused check required"]


def test_passed_probe_does_not_support_the_hypothesis(env):
    sid = begin(env)
    answer(env, sid, "bad reasoning")
    answer(env, sid)
    assert [h["status"] for h in hypotheses(env)] == ["not supported; see conceptual"]


def test_probe_failing_on_another_dimension_leaves_the_hypothesis_open(env):
    sid = begin(env)
    answer(env, sid, "bad reasoning")
    answer(env, sid, OMITTED)
    assert [h["status"] for h in hypotheses(env)] == ["tentative; focused check required"] * 2


def gap_fixture(env, error):
    s = store(env)
    skill = s.one("SELECT id,prerequisites FROM skills WHERE course_id='math290' AND prerequisites!='[]' LIMIT 1")
    target = json.loads(skill["prerequisites"])[0]
    s.execute("INSERT INTO gaps VALUES (?,?,?,?,?,?,?,?,?)", ("gap_synthetic", "math290", target, skill["id"], "suspected",
              dumps([{"attempt_id": "synthetic-attempt", "error": error}]), "[]", dumps({"assignment": "a", "slot": 0, "parent_skill": skill["id"]}), ""))
    return target


def probe(env, target, family, correct, error):
    from tutor.workers import Workers
    workers = Workers(store(env), env[2], env[1].state.engine)
    with store(env).transaction() as c:
        workers.record_gap(c, {"kind": "probe", "course_id": "math290", "id": "probe-round"}, {"id": "attempt-" + family, "assisted": 0, "slot": 0},
                           {"skill_id": target, "family": family, "verified": 1}, correct, 1, error)
    return store(env).one("SELECT status,probes FROM gaps WHERE id='gap_synthetic'")


def test_two_passing_probe_families_after_a_suspected_gap_create_no_plan(env):
    target = gap_fixture(env, "quantifiers")
    plans = store(env).one("SELECT COUNT(*) n FROM plans")["n"]
    assert probe(env, target, "family-one", True, "none")["status"] == "collect_probe"
    assert probe(env, target, "family-two", True, "none")["status"] == "return_to_current_application"
    assert store(env).one("SELECT COUNT(*) n FROM plans")["n"] == plans


def test_legacy_probe_carries_the_real_error_tag(env):
    target = gap_fixture(env, "quantifiers")
    plans = store(env).one("SELECT COUNT(*) n FROM plans")["n"]
    first = probe(env, target, "family-one", False, "quantifiers")
    assert first["status"] == "collect_probe" and json.loads(first["probes"])[0]["error_tag"] == "quantifiers"
    # A miss for a different reason is not confirmation of the suspected one.
    assert probe(env, target, "family-two", False, "domain")["status"] == "needs_review"
    assert store(env).one("SELECT COUNT(*) n FROM plans")["n"] == plans


def test_two_probe_misses_with_the_suspected_error_do_create_a_plan(env):
    target = gap_fixture(env, "quantifiers")
    plans = store(env).one("SELECT COUNT(*) n FROM plans")["n"]
    probe(env, target, "family-one", False, "quantifiers")
    assert probe(env, target, "family-two", False, "quantifiers")["status"] == "repair_prerequisite"
    assert store(env).one("SELECT COUNT(*) n FROM plans")["n"] == plans + 1


# --- (j) delayed review -------------------------------------------------------

def test_failed_delayed_review_halves_the_interval(env):
    sid = begin(env)
    answer(env, sid)
    store(env).execute("UPDATE goal_model SET review_due=?,last_practice=?,interval_days=12 WHERE goal_id=?", (time.time() - 2, time.time() - 90000, GOAL))
    sid = begin(env, cold=True)
    assert view(env, sid)["loop"]["phase"] == "review"
    answer(env, sid, "bad delayed attempt")
    assert model(env)["interval_days"] == 6 and model(env)["retention"] == "gap_observed" and model(env)["status"] == "needs_work"


# --- gates --------------------------------------------------------------------

def test_gates_report_status_blocking_and_due_from_goal_model(env):
    s = store(env)
    gates = math_evidence.gates(s, "math290")
    assert len(gates) == 35 and all(g == {"status": "unassessed", "blocked": False, "due": None} for g in gates.values())
    due = time.time() + 500
    s.execute("UPDATE goal_model SET status='needs_work' WHERE goal_id='m290.typed_function_checks'")
    s.execute("UPDATE goal_model SET status='ready',review_due=? WHERE goal_id='m290.relation_diagrams'", (due,))
    s.execute("UPDATE goal_model SET status='deferred',review_due=? WHERE goal_id='m290.trig_domains'", (due,))
    gates = math_evidence.gates(s, "math290")
    assert gates["m290.typed_function_checks"] == {"status": "needs_work", "blocked": False, "due": None}
    assert gates[GOAL]["blocked"] and gates["m290.composition_implications"]["blocked"]         # direct and transitive dependents
    assert gates["m290.relation_diagrams"] == {"status": "ready", "blocked": False, "due": due}
    assert gates["m290.trig_domains"] == {"status": "deferred", "blocked": True, "due": None}
    assert math_evidence.gates(s, "no-such-course") == {}


# --- backfill -----------------------------------------------------------------

def synthetic_history(s):
    """Rows as the older stores hold them, with no ledger rows: what a database from before this change looks like."""
    now = time.time() - 5000
    verdict = dumps({"correct": True, "complete": True, "uncertain": False})
    with s.transaction() as c:
        c.execute("INSERT INTO study_sessions VALUES ('old-session','math290','math290.injectivity','PROVE','complete',1,?,?,?)", (dumps({"loop": {}}), now, now))
        for n, (outcome, independent, helps) in enumerate([("correct", 1, []), ("needs_work", 0, [{"kind": "hint"}]), ("uncertain", 0, []), ("correct", 0, [])]):
            aid, qid = f"old-attempt-{n}", f"old-question-{n}"
            c.execute("INSERT INTO study_questions VALUES (?,?,?,?,?,?,?,1)", (qid, "old-session", "math290.injectivity", "synthetic prompt", f"old-family-{n}", "fp", "pack"))
            c.execute("INSERT INTO study_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (aid, "old-session", "math290.injectivity", qid, f"old-family-{n}", "proof", "synthetic work", "{}", "hash", "", "{}", "graded", verdict, 0, 1, "PROVE", 0, now + n))
            c.execute("INSERT INTO goal_observations VALUES (?,?,?,?,?,?,?,?,?,?)", (aid, GOAL, "diagnostic", independent, outcome, None, dumps(helps), "", "provisional AI assessment", now + n))
            if n < 3:
                c.execute("INSERT INTO comprehension_evidence VALUES (?,?,?,?,?,?,?,?,?,?,?)", (aid, "math290.injectivity", "proof", outcome, 1, independent, 1, f"old-family-{n}", 0, 1, now + n))
        for n, (outcome, verdict_outcome, eligible) in enumerate([("correct", "correct", 1), ("needs_work", "needs_work", 1), ("needs_work", "pending", 0)]):
            c.execute("INSERT INTO attempts (id,assignment_id,item_id,slot,text,verdict,status,created) VALUES (?,?,?,?,?,?,?,?)",
                      (f"old-legacy-{n}", "old-round", "item", n, "synthetic", dumps({"outcome": verdict_outcome}), "graded", now + 10 + n))
            c.execute("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?,?)", (f"old-legacy-{n}", "math290", "math290.injectivity", f"legacy-family-{n}", "recognition", outcome, eligible, now + 10 + n, now + 99999))
        for n, (outcome, independent, mapped) in enumerate([("correct", 1, True), ("incorrect", 0, True), ("partial", 0, False)]):
            c.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"old-episode-{n}", "old-chat", "math290", "synthetic problem", "synthetic", "LEARN", "", "synthetic answer", "[]", "[]", outcome, independent, 1, now + 20 + n, now + 20 + n, None, 1))
            if mapped:
                c.execute("INSERT INTO chat_episode_skill VALUES (?,?,?,?,?)", (f"old-episode-{n}", GOAL, n, "synthetic requirement", 1))
        c.execute("INSERT INTO chat_challenge_checks VALUES ('old-episode-0',1,'{}',?)", (now,))


def test_backfill_counts_equal_the_source_rows_and_a_second_run_adds_nothing(env):
    s = store(env)
    assert s.one("SELECT value FROM core_meta WHERE key='lm_backfill_v1'")            # first start ran it on the empty stores
    assert s.one("SELECT COUNT(*) n FROM lm_observations")["n"] == 0
    synthetic_history(s)
    counts = math_evidence.backfill(s)
    assert counts == {"goal_observation": s.one("SELECT COUNT(*) n FROM goal_observations")["n"], "comprehension": s.one("SELECT COUNT(*) n FROM comprehension_evidence")["n"],
                      "legacy_evidence": s.one("SELECT COUNT(*) n FROM evidence")["n"], "chat_episode": s.one("SELECT COUNT(*) n FROM chat_episode_skill")["n"], "added": 12}
    assert counts["goal_observation"] == 4 and counts["comprehension"] == 3 and counts["legacy_evidence"] == 3 and counts["chat_episode"] == 2
    again = math_evidence.backfill(s)
    assert again == {**counts, "added": 0} and s.one("SELECT COUNT(*) n FROM lm_observations")["n"] == 12
    got = {o.obs_id: o for o in ledger.observations(s, "math290")}
    goal = [got[ledger.obs_id("goal_observation", f"old-attempt-{n}", GOAL)] for n in range(4)]
    assert [(o.outcome, o.condition) for o in goal] == [("success", "independent_unfamiliar"), ("gap", "assisted"), ("unknown", "guided"), ("success", "guided")]
    assert [o.family for o in goal] == [f"old-family-{n}" for n in range(4)] and goal[0].created == pytest.approx(time.time() - 5000, abs=60)
    legacy = [got[ledger.obs_id("legacy_evidence", f"old-legacy-{n}", "math290.injectivity")] for n in range(3)]
    assert [(o.outcome, o.condition, o.grader) for o in legacy] == [("success", "independent_unfamiliar", "deterministic"),
        ("gap", "independent_unfamiliar", "deterministic"), ("unknown", "assisted", "deterministic")]
    chat = [got[ledger.obs_id("chat_episode", f"old-episode-{n}", GOAL, "overall", n)] for n in range(2)]
    assert [(o.outcome, o.condition, o.level, o.grader, o.family) for o in chat] == [
        ("success", "independent_unfamiliar", "harder", "ai_double", "chat:old-episode-0"), ("gap", "independent_repeat", "standard", "ai_single", "chat:old-episode-1")]
    assert not any("old-episode-2" in key for key in got)
    # Rows were written oldest first, so every stored prior equals the prior a replay gives.
    for o in ledger.observations(s, "math290", GOAL, "overall"):
        earlier = [p for p in ledger.observations(s, "math290", GOAL, "overall") if p.created < o.created]
        assert o.prior["n_effective"] == learner_model.estimate(earlier, o.created)["n_effective"]
    assert estimate(env)["n_effective"] == 2 and estimate(env)["successes"] == 2


def test_dual_write_and_backfill_produce_identical_observation_ids(env, tmp_path):
    client, app, ai = env
    classic_round(client, app, "bad response for model review")
    sid = begin(env)
    answer(env, sid, OMITTED)                           # channels
    answer(env, sid, DECLARED + " for arbitrary a, b.")  # assisted revision, then a fresh independent task
    answer(env, sid, "bad related attempt")
    answer(env, sid, "uncertain probe")
    ai.script["conversation_reply"] = [reply("Which property gives that step?", correctness="incorrect", dimensions={
        "conceptual": {"result": "ok", "quote": "Suppose f(a)=f(b)"}, "procedural": {"result": "gap", "quote": "so a=b"}})]
    say(client, seed_chat(app, "mirrored"), "Suppose f(a)=f(b), so a=b.", "first")
    s = store(env)
    written = {r["obs_id"]: (r["outcome"], r["condition"], r["family"], r["level"], r["grader"], r["created"]) for r in s.rows("SELECT * FROM lm_observations")}
    assert {key.split(":")[0] for key in written} == {"goal_observation", "comprehension", "legacy_evidence", "chat_episode"}
    assert sum(":overall:" not in key for key in written) >= 5
    # A copy of the same database with the ledger removed is what a restore from the older stores alone would see.
    copy = tmp_path / "copy"
    copy.mkdir()
    with sqlite3.connect(s.path) as live:
        live.execute("PRAGMA wal_checkpoint(FULL)")
    for name in ("workspace.sqlite3", "grading.sqlite3"):
        shutil.copy(s.root / name, copy / name)
    with sqlite3.connect(copy / "workspace.sqlite3") as c:
        c.execute("DROP TABLE lm_observations")
        c.execute("DROP TABLE lm_events")
        c.execute("DELETE FROM core_meta WHERE key='lm_backfill_v1'")
    restored = Store(copy)
    counts = math_evidence.backfill(restored)
    rebuilt = {r["obs_id"]: (r["outcome"], r["condition"], r["family"], r["level"], r["grader"], r["created"]) for r in restored.rows("SELECT * FROM lm_observations")}
    assert set(rebuilt) == set(written) and counts["added"] == len(written)
    assert rebuilt == written
