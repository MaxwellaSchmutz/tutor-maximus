"""Course registry: what a course is, independent of any one subject.

A CourseSpec is a reviewed, in-code description of a course: its assessed skills,
their prerequisites and how the four evidence dimensions read in that subject.
install() copies a spec into the knowledge graph tables of one SQLite file. Courses
built from uploads have no spec; they get the general profile until a profile is saved.
"""
import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass

from .db import dumps

DIMENSIONS = ("conceptual", "procedural", "notation", "communication")
NODE_KINDS = ("skill", "concept", "definition", "procedure", "technique", "expectation")
EDGE_KINDS = ("prerequisite", "part_of", "assessed_by", "example_of")
DOMAINS = ("proof", "code", "general")
ORIGINS = ("seed", "extracted")

SCHEMA = """CREATE TABLE IF NOT EXISTS course_profiles(
  course_id TEXT PRIMARY KEY, domain TEXT NOT NULL,
  contract TEXT NOT NULL, version INTEGER NOT NULL,
  origin TEXT NOT NULL,
  body TEXT NOT NULL, updated REAL NOT NULL)"""

GENERAL_GUIDE = {
    "conceptual": "the ideas and definitions the task depends on, and what is being asked",
    "procedural": "a workable method carried out with valid steps",
    "notation": "the subject's symbols, syntax and conventions written correctly",
    "communication": "reasons given and the result stated clearly",
}


@dataclass(frozen=True)
class SkillSpec:
    id: str
    label: str
    dimension: str
    kind: str = "skill"
    prerequisites: tuple = ()
    body: dict = None
    sources: tuple = ()
    position: int = 0


@dataclass(frozen=True)
class CourseSpec:
    id: str
    title: str
    domain: str
    version: int
    contract: str  # key naming the tutoring contract (study.contract_for owns the wording)
    skills: tuple
    dimension_guide: dict
    diagnostic: tuple = ()
    scope_label: str = ""
    extras: dict = None  # optional 'edges': [(src, dst, kind)] beyond skill prerequisites


_SEEDED = {}
_loaded = False


def ensure_schema(db):
    """Additive only: creates course_profiles when absent."""
    db.execute(SCHEMA)


def check(spec):
    """Reject a spec that could not be installed cleanly. Raises ValueError."""
    if spec.domain not in DOMAINS:
        raise ValueError(f"unknown domain {spec.domain!r}")
    if set(spec.dimension_guide) != set(DIMENSIONS):
        raise ValueError("dimension_guide must describe exactly the four dimensions")
    ids = [s.id for s in spec.skills]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate skill id")
    for s in spec.skills:
        if s.kind not in NODE_KINDS or s.dimension not in DIMENSIONS:
            raise ValueError(f"bad kind or dimension on {s.id}")
    for src, dst, kind in spec_edges(spec):
        if kind not in EDGE_KINDS or src not in ids or dst not in ids:
            raise ValueError(f"bad edge {src} -> {dst} ({kind})")


def register(spec):
    check(spec)
    _SEEDED[spec.id] = spec


def seeded(course_id):
    global _loaded
    if not _loaded:
        _loaded = True
        from . import course_math290, course_python  # noqa: F401  (each registers its SPEC on import)
    return _SEEDED.get(course_id)


def spec_edges(spec):
    """(src, dst, kind) in a stable order; a prerequisite edge reads 'src requires dst'."""
    out = [(s.id, p, "prerequisite") for s in spec.skills for p in s.prerequisites]
    out += [tuple(e) for e in (spec.extras or {}).get("edges", ())]
    return list(dict.fromkeys(out))


def _profile_body(spec):
    return {"title": spec.title, "dimension_guide": dict(spec.dimension_guide), "scope_label": spec.scope_label,
            "diagnostic": list(spec.diagnostic), "extras": spec.extras or {}}


def _nodes(spec):
    return [{"id": s.id, "kind": s.kind, "dimension": s.dimension, "label": s.label, "body": s.body or {},
             "sources": list(s.sources), "status": "active", "confidence": "reviewed", "position": s.position}
            for s in spec.skills]


def fingerprint(spec):
    """Changes exactly when the installed content would change."""
    edges = [list(e) for e in spec_edges(spec)]
    raw = dumps([spec.id, spec.domain, spec.version, spec.contract, _profile_body(spec), _nodes(spec), edges])
    return "seed:" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def put_profile(c, course_id, *, domain, contract, version, origin, body, now=None):
    """Upsert one profile on the caller's connection. True when the stored row changed."""
    if domain not in DOMAINS or origin not in ORIGINS:
        raise ValueError("unknown domain or origin")
    c.execute(SCHEMA)
    old = c.execute("SELECT domain,contract,version,origin,body FROM course_profiles WHERE course_id=?", (course_id,)).fetchone()
    new = (domain, contract, int(version), origin, dumps(body))
    if old and tuple(old) == new:
        return False
    c.execute("""INSERT INTO course_profiles VALUES (?,?,?,?,?,?,?) ON CONFLICT(course_id) DO UPDATE SET
        domain=excluded.domain,contract=excluded.contract,version=excluded.version,origin=excluded.origin,
        body=excluded.body,updated=excluded.updated""", (course_id, *new, time.time() if now is None else now))
    return True


def install(db, spec, now=None):
    """Copy a reviewed spec into this file's graph. Idempotent; ids are never changed or deleted.

    A skill dropped from the spec is retired, not removed, so ledger rows keep their target.
    Returns {'added', 'updated', 'retired'} node counts (all zero when nothing changed).
    """
    from . import kgraph
    check(spec)
    ensure_schema(db)
    kgraph.ensure_schema(db)
    now = time.time() if now is None else now
    mark = fingerprint(spec)
    with db.transaction() as c:
        changed = put_profile(c, spec.id, domain=spec.domain, contract=spec.contract, version=spec.version,
                              origin="seed", body=_profile_body(spec), now=now)
        last = c.execute("SELECT fingerprint FROM kg_builds WHERE course_id=? AND fingerprint LIKE 'seed:%' "
                         "ORDER BY created DESC, rowid DESC LIMIT 1", (spec.id,)).fetchone()
        if last and last[0] == mark and not changed:
            return {"added": 0, "updated": 0, "retired": 0}
        edges = [{"src": s, "dst": d, "kind": k} for s, d, k in spec_edges(spec)]
        done = kgraph.apply_build(c, spec.id, _nodes(spec), edges, [], origin="seed", fingerprint=mark, model=None, now=now)
    return {"added": done["added"], "updated": done["changed"], "retired": done["retired"]}


def profile(db, course_id):
    """The saved profile, else the seeded spec's, else the general default. db is a DbLike or a connection."""
    sql = "SELECT * FROM course_profiles WHERE course_id=?"
    try:
        if isinstance(db, sqlite3.Connection):
            row = db.execute(sql, (course_id,)).fetchone()
        else:
            with db.connect() as c:
                row = c.execute(sql, (course_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        row = None
    if row is not None:
        domain, contract, version, origin, body = row[1], row[2], row[3], row[4], json.loads(row[5])
    elif seeded(course_id):
        spec = seeded(course_id)
        domain, contract, version, origin, body = spec.domain, spec.contract, spec.version, "seed", _profile_body(spec)
    else:
        domain, contract, version, origin, body = "general", "general", 0, "default", {}
    return {"course_id": course_id, "domain": domain, "contract": contract, "version": version, "origin": origin,
            "dimension_guide": {**GENERAL_GUIDE, **body.get("dimension_guide", {})},
            "scope_label": body.get("scope_label", ""), "title": body.get("title", ""),
            "diagnostic": body.get("diagnostic", []), "extras": body.get("extras", {})}
