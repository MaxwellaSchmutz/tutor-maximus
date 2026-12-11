"""Append-only evidence ledger: the single input to tutor.learner_model.

One row per (source, source_id, skill, dimension, facet). Rows are never updated or
deleted; a dispute is an lm_events row applied when the ledger is read. The same two
tables live in the Math 290 workspace file and in the Python tutor's file, never shared.
Condition, family, level and grader are assigned by application code, not by a model
(a generated question's family is the digest of its own wording, see math_evidence.task_family).
"""
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, replace

from . import learner_model
from .db import dumps

OUTCOMES = ("success", "gap", "unknown")
CONDITIONS = ("independent_unfamiliar", "independent_repeat", "assisted", "guided", "homework")
GRADERS = ("deterministic", "ai_single", "ai_double", "human")
DIMENSIONS = ("overall", "conceptual", "procedural", "notation", "communication")
LEVELS = ("entrance", "standard", "harder")
SOURCES = ("asia_turn", "goal_observation", "chat_episode", "comprehension", "legacy_evidence", "demo")
EVENTS = ("void", "downgrade_assisted", "restore")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS lm_observations(
  obs_id TEXT PRIMARY KEY,
  learner_id TEXT NOT NULL DEFAULT 'owner',
  course_id TEXT NOT NULL, skill_id TEXT NOT NULL,
  dimension TEXT NOT NULL DEFAULT 'overall', facet TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL,
  source_id TEXT NOT NULL, family TEXT NOT NULL,
  outcome TEXT NOT NULL,
  condition TEXT NOT NULL,
  phase TEXT, level TEXT NOT NULL DEFAULT 'standard',
  grader TEXT NOT NULL,
  grader_model TEXT, rubric_version TEXT,
  quote TEXT, reason TEXT, detail TEXT,
  prior TEXT,
  created REAL,
  recorded REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS lm_obs_skill ON lm_observations(course_id,skill_id,dimension)",
    """CREATE TABLE IF NOT EXISTS lm_events(
  id TEXT PRIMARY KEY, obs_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  reason TEXT NOT NULL, created REAL NOT NULL)""",
)
FIELDS = ("obs_id", "course_id", "skill_id", "dimension", "facet", "source", "source_id", "family", "outcome",
          "condition", "phase", "level", "grader", "grader_model", "rubric_version", "quote", "reason", "detail",
          "prior", "created")


@dataclass(frozen=True)
class Observation:
    obs_id: str
    course_id: str
    skill_id: str
    dimension: str
    facet: str
    source: str
    source_id: str
    family: str
    outcome: str
    condition: str
    phase: str
    level: str
    grader: str
    grader_model: str
    rubric_version: str
    quote: str
    reason: str
    detail: dict            # JSON object or None, e.g. {"syntax_tag": "def_header", "line": 1}
    created: float          # None = unknown (backfilled rows)
    prior: dict = None      # filled by record(): the estimate before this observation counted
    voided: bool = False
    void_reason: str = ""


def ensure_schema(db):
    """Additive only. db is a DbLike or an open connection."""
    for sql in SCHEMA:
        db.execute(sql)


def obs_id(source, source_id, skill_id, dimension="overall", facet=""):
    return "%s:%s:%s:%s:%s" % (source, source_id, skill_id, dimension, facet)


def _facet(obs):
    return "" if obs.facet is None else str(obs.facet)      # 0 is a real facet (a requirement index)


def _check(obs):
    for name, allowed in (("outcome", OUTCOMES), ("condition", CONDITIONS), ("grader", GRADERS),
                          ("dimension", DIMENSIONS), ("level", LEVELS), ("source", SOURCES)):
        if getattr(obs, name) not in allowed:
            raise ValueError("lm_observations.%s must be one of %s, not %r" % (name, "|".join(allowed), getattr(obs, name)))
    for name in ("course_id", "skill_id", "family"):
        if not isinstance(getattr(obs, name), str) or not getattr(obs, name):
            raise ValueError("lm_observations.%s must be a non-empty string" % name)
    if obs.source_id in (None, ""):
        raise ValueError("lm_observations.source_id is required")
    expected = obs_id(obs.source, obs.source_id, obs.skill_id, obs.dimension, _facet(obs))
    if obs.obs_id and obs.obs_id != expected:
        raise ValueError("obs_id %r does not match its fields (%r)" % (obs.obs_id, expected))
    return expected


def _json(value):
    return None if value is None else value if isinstance(value, str) else dumps(value)


def record(c, obs, *, now=None, history=None):
    """Insert one observation on the caller's connection. False when obs_id is already present.

    The stored prior is the estimate over the rows already present for the same course,
    skill and dimension, so it is the prediction made before this observation counted.
    history, when given, is the caller's own copy of exactly those rows (as observations()
    returns them, in ledger order); a bulk backfill passes it so a long history is not
    read again for every insert.
    """
    key = _check(obs)
    if c.execute("SELECT 1 FROM lm_observations WHERE obs_id=?", (key,)).fetchone():
        return False
    now = time.time() if now is None else now
    before = learner_model.estimate(observations(c, obs.course_id, obs.skill_id, obs.dimension) if history is None else history,
                                    now if obs.created is None else obs.created)
    prior = {"mean": before["mean"], "lo": before["lo"], "hi": before["hi"],
             "n_effective": before["n_effective"], "model_version": learner_model.MODEL_VERSION}
    done = c.execute(
        "INSERT OR IGNORE INTO lm_observations(obs_id,course_id,skill_id,dimension,facet,source,source_id,family,outcome,"
        "condition,phase,level,grader,grader_model,rubric_version,quote,reason,detail,prior,created,recorded) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, obs.course_id, obs.skill_id, obs.dimension, _facet(obs), obs.source, str(obs.source_id), obs.family,
         obs.outcome, obs.condition, obs.phase, obs.level, obs.grader, obs.grader_model, obs.rubric_version, obs.quote,
         obs.reason, _json(obs.detail), dumps(prior), obs.created, now))
    return done.rowcount == 1


def _latest_event(c, key):
    return c.execute("SELECT kind, reason FROM lm_events WHERE obs_id=? ORDER BY created DESC, rowid DESC LIMIT 1", (key,)).fetchone()


def amend(c, obs_id, kind, reason, *, now=None):
    """Append a dispute event; the observation row itself is never changed.

    The latest event decides how the row is read. An event that would not change that
    (a second void, a restore of an untouched row) is not appended.
    """
    if kind not in EVENTS:
        raise ValueError("lm_events.kind must be one of %s, not %r" % ("|".join(EVENTS), kind))
    if not c.execute("SELECT 1 FROM lm_observations WHERE obs_id=?", (obs_id,)).fetchone():
        raise ValueError("unknown observation %r" % (obs_id,))
    latest = _latest_event(c, obs_id)
    if (latest[0] if latest else "restore") == kind:
        return
    c.execute("INSERT INTO lm_events VALUES (?,?,?,?,?)",
              (uuid.uuid4().hex, obs_id, kind, str(reason or ""), time.time() if now is None else now))


def _load(value):
    return None if value is None else json.loads(value)


def _read(c, course_id, skill_id, dimension):
    sql, args = "SELECT %s FROM lm_observations WHERE course_id=?" % ",".join(FIELDS), [course_id]
    for column, value in (("skill_id", skill_id), ("dimension", dimension)):
        if value is not None:
            sql, args = sql + " AND %s=?" % column, args + [value]
    # tuple() makes this independent of the caller's row_factory
    rows = [dict(zip(FIELDS, tuple(row))) for row in c.execute(sql + " ORDER BY COALESCE(created, 0), rowid", args)]
    events = {}
    if rows:
        for event in c.execute(
                "SELECT e.obs_id, e.kind, e.reason FROM lm_events e JOIN lm_observations o ON o.obs_id=e.obs_id "
                "WHERE o.course_id=? ORDER BY e.created, e.rowid", (course_id,)):
            events[event[0]] = (event[1], event[2])              # latest event wins
    result = []
    for row in rows:
        obs = Observation(**{name: row[name] for name in FIELDS if name not in ("detail", "prior")},
                          detail=_load(row["detail"]), prior=_load(row["prior"]))
        kind, reason = events.get(obs.obs_id, ("restore", ""))
        if kind == "void":
            obs = replace(obs, voided=True, void_reason=reason)
        elif kind == "downgrade_assisted" and obs.condition in ("independent_unfamiliar", "independent_repeat"):
            obs = replace(obs, condition="assisted")
        result.append(obs)
    return result


def observations(db_or_c, course_id, skill_id=None, dimension=None):
    """Observations in ledger order (unknown times first), with dispute events applied. A missing table reads as empty."""
    try:
        if isinstance(db_or_c, sqlite3.Connection):
            return _read(db_or_c, course_id, skill_id, dimension)
        with db_or_c.connect() as c:
            return _read(c, course_id, skill_id, dimension)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return []


def seen_family(c, course_id, skill_id, family):
    """True when any observation, counted or not, already exists for this skill and task family."""
    return c.execute("SELECT 1 FROM lm_observations WHERE course_id=? AND skill_id=? AND family=? LIMIT 1",
                     (course_id, skill_id, family)).fetchone() is not None
