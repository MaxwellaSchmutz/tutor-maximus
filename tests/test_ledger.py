"""The evidence ledger is append-only, idempotent on obs_id and replayable into the learner model."""
import json
import sqlite3

import pytest

from tutor import learner_model, ledger
from tutor.coredb import CoreDB
from tutor.db import Store
from tutor.ledger import Observation, obs_id

T0 = 1_700_000_000.0


@pytest.fixture(params=["coredb", "store"])
def db(request, tmp_path):
    made = CoreDB(tmp_path / "core" / "core.sqlite3") if request.param == "coredb" else Store(tmp_path / "workspace")
    ledger.ensure_schema(made)
    return made


def ob(n, outcome="success", *, family=None, condition="independent_unfamiliar", t=T0, skill="s.one",
       dimension="overall", course="c1", **over):
    fields = dict(obs_id=obs_id("demo", n, skill, dimension), course_id=course, skill_id=skill, dimension=dimension,
                  facet="", source="demo", source_id=str(n), family="fam:%s" % n if family is None else family, outcome=outcome,
                  condition=condition, phase=None, level="standard", grader="ai_single", grader_model="demo-fake",
                  rubric_version="r1", quote="", reason="", detail=None, created=t)
    fields.update(over)
    return Observation(**fields)


def put(db, *rows, now=T0 + 1):
    with db.transaction() as c:
        return [ledger.record(c, row, now=now) for row in rows]


def count(db, table="lm_observations"):
    return db.one("SELECT COUNT(*) AS n FROM %s" % table)["n"]


def test_schema_is_additive_and_repeatable(db):
    before = {r["name"]: r["sql"] for r in db.rows("SELECT name, sql FROM sqlite_master")}
    ledger.ensure_schema(db)
    with db.connect() as c:
        ledger.ensure_schema(c)                                    # a bare connection works too
    assert {r["name"]: r["sql"] for r in db.rows("SELECT name, sql FROM sqlite_master")} == before
    columns = [r["name"] for r in db.rows("PRAGMA table_info(lm_observations)")]
    assert columns == ["obs_id", "learner_id", "course_id", "skill_id", "dimension", "facet", "source", "source_id",
                       "family", "outcome", "condition", "phase", "level", "grader", "grader_model", "rubric_version",
                       "quote", "reason", "detail", "prior", "created", "recorded"]
    assert [r["name"] for r in db.rows("PRAGMA table_info(lm_events)")] == ["id", "obs_id", "kind", "reason", "created"]
    assert db.one("SELECT name FROM sqlite_master WHERE type='index' AND name='lm_obs_skill'")


def test_obs_id_is_the_documented_join_of_its_fields():
    assert obs_id("asia_turn", 7, "py.syntax") == "asia_turn:7:py.syntax:overall:"
    assert obs_id("chat_episode", "ep1", "m290.x", "notation", 2) == "chat_episode:ep1:m290.x:notation:2"


def test_record_is_idempotent_on_obs_id(db):
    first = ob(1, quote="for some integer k", reason="stated", detail={"syntax_tag": "def_header", "line": 1})
    assert put(db, first) == [True]
    assert put(db, first, ob(1, "gap", family="other", t=T0 + 50), now=T0 + 99) == [False, False]
    assert count(db) == 1
    row = db.one("SELECT * FROM lm_observations")
    assert (row["outcome"], row["family"], row["recorded"], row["created"], row["learner_id"]) == ("success", "fam:1", T0 + 1, T0, "owner")
    got = ledger.observations(db, "c1")
    assert len(got) == 1 and got[0].detail == {"syntax_tag": "def_header", "line": 1} and got[0].quote == "for some integer k"
    assert got[0].voided is False and got[0].void_reason == ""
    assert got[0] == Observation(**{**first.__dict__, "prior": got[0].prior})


def test_empty_obs_id_is_derived_and_a_mismatched_one_is_refused(db):
    assert put(db, ob(1, obs_id="")) == [True]
    assert ledger.observations(db, "c1")[0].obs_id == "demo:1:s.one:overall:"
    with pytest.raises(ValueError, match="obs_id"):
        put(db, ob(2, obs_id="demo:999:s.one:overall:"))
    assert count(db) == 1


def test_facet_zero_is_a_real_facet_and_keeps_its_own_row(db):
    """Chat rows use the requirement index as the facet; index 0 must not collapse into the unfaceted id."""
    def row(facet):
        return ob(1, source="chat_episode", source_id="ep1", facet=facet, family="chat:ep1",
                  obs_id=obs_id("chat_episode", "ep1", "s.one", "overall", facet))

    assert put(db, row(0), row(1), row("")) == [True, True, True]
    assert put(db, row(0), row("0")) == [False, False]                       # idempotent, int or text
    stored = {o.obs_id: o.facet for o in ledger.observations(db, "c1")}
    assert stored == {"chat_episode:ep1:s.one:overall:0": "0", "chat_episode:ep1:s.one:overall:1": "1",
                      "chat_episode:ep1:s.one:overall:": ""}
    # three facets of one episode share a family, so only one of them counts
    assert learner_model.estimate(ledger.observations(db, "c1"), T0)["n_effective"] == 1


@pytest.mark.parametrize("field,value", [
    ("outcome", "correct"), ("condition", "independent"), ("grader", "llm"), ("dimension", "syntax"),
    ("level", "hard"), ("source", "somewhere"), ("skill_id", ""), ("family", ""), ("course_id", None)])
def test_bad_enum_raises_value_error_and_writes_nothing(db, field, value):
    bad = ob(1, **{field: value, "obs_id": ""})
    with pytest.raises(ValueError):
        put(db, ob(2, t=T0 - 5), bad)
    assert count(db) == 0                                          # the caller's transaction rolled back as a whole


def test_enums_match_the_contract():
    assert ledger.OUTCOMES == ("success", "gap", "unknown")
    assert ledger.CONDITIONS == ("independent_unfamiliar", "independent_repeat", "assisted", "guided", "homework")
    assert ledger.GRADERS == ("deterministic", "ai_single", "ai_double", "human")


def test_stored_prior_equals_the_estimate_over_the_preceding_rows(db):
    rows = [ob(1, "success", t=T0), ob(2, "gap", t=T0 + 60), ob(3, "success", condition="assisted", t=T0 + 120),
            ob(4, "unknown", t=T0 + 180), ob(5, "success", family="fam:1", t=T0 + 240), ob(6, "success", t=T0 + 90000),
            ob(7, "gap", dimension="notation", t=T0 + 90000), ob(8, "success", skill="s.two", t=T0 + 90001)]
    for row in rows:
        put(db, row)
    stored = ledger.observations(db, "c1", "s.one", "overall")
    assert [o.obs_id for o in stored] == [r.obs_id for r in rows[:6]]
    for index, observation in enumerate(stored):
        replayed = learner_model.estimate(stored[:index], observation.created)
        assert observation.prior == {"mean": replayed["mean"], "lo": replayed["lo"], "hi": replayed["hi"],
                                     "n_effective": replayed["n_effective"], "model_version": "beta-1"}
    assert stored[0].prior == {"mean": 0.5, "lo": 0.025, "hi": 0.975, "n_effective": 0, "model_version": "beta-1"}
    assert [o.prior["n_effective"] for o in stored] == [0, 1, 2, 2, 2, 2]
    assert stored[1].prior["lo"] == pytest.approx(0.158114, abs=1e-6)
    # channels and other skills start from their own prior
    assert ledger.observations(db, "c1", "s.one", "notation")[0].prior["n_effective"] == 0
    assert ledger.observations(db, "c1", "s.two")[0].prior["mean"] == 0.5
    raw = json.loads(db.one("SELECT prior FROM lm_observations WHERE obs_id=?", (rows[1].obs_id,))["prior"])
    assert set(raw) == {"mean", "lo", "hi", "n_effective", "model_version"}


def test_observations_filter_and_order_with_unknown_times_first(db):
    put(db, ob(1, t=T0 + 100), ob(2, t=None), ob(3, t=T0), ob(4, t=None, dimension="notation"),
        ob(5, t=T0 + 50, course="c2"), ob(6, t=T0 + 50, skill="s.two"))
    assert [o.source_id for o in ledger.observations(db, "c1")] == ["2", "4", "3", "6", "1"]
    assert [o.source_id for o in ledger.observations(db, "c1", "s.one")] == ["2", "4", "3", "1"]
    assert [o.source_id for o in ledger.observations(db, "c1", "s.one", "overall")] == ["2", "3", "1"]
    assert [o.source_id for o in ledger.observations(db, "c1", dimension="notation")] == ["4"]
    assert [o.source_id for o in ledger.observations(db, "c2")] == ["5"] and ledger.observations(db, "nope") == []
    assert ledger.observations(db, "c1")[0].created is None
    with db.connect() as c:                                        # same answer on an open connection
        assert ledger.observations(c, "c1", "s.one", "overall") == ledger.observations(db, "c1", "s.one", "overall")
    estimate = learner_model.estimate(ledger.observations(db, "c1", "s.one", "overall"), T0 + 200)
    assert estimate["successes"] == 3 and estimate["last_verified"] == T0 + 100


def test_void_then_restore_round_trips(db):
    put(db, ob(1), ob(2, t=T0 + 60))
    target = obs_id("demo", 1, "s.one")
    original = ledger.observations(db, "c1")
    before = learner_model.estimate(original, T0 + 100)
    with db.transaction() as c:
        ledger.amend(c, target, "void", "learner disputed the grade", now=T0 + 70)
    voided = ledger.observations(db, "c1")
    assert (voided[0].voided, voided[0].void_reason, voided[1].voided) == (True, "learner disputed the grade", False)
    during = learner_model.estimate(voided, T0 + 100)
    assert (during["successes"], during["tallies"]["voided"], during["explain"][0]["reason"]) == (1, 1, "disputed or voided")
    with db.transaction() as c:
        ledger.amend(c, target, "restore", "recheck upheld the grade", now=T0 + 80)
    assert ledger.observations(db, "c1") == original
    assert learner_model.estimate(ledger.observations(db, "c1"), T0 + 100) == before
    assert [r["kind"] for r in db.rows("SELECT kind FROM lm_events ORDER BY created")] == ["void", "restore"]
    assert count(db) == 2 and db.one("SELECT outcome FROM lm_observations WHERE obs_id=?", (target,))["outcome"] == "success"


def test_latest_event_wins_and_no_change_events_are_not_appended(db):
    put(db, ob(1))
    target = obs_id("demo", 1, "s.one")
    with db.transaction() as c:
        ledger.amend(c, target, "restore", "nothing to restore", now=T0 + 5)
        ledger.amend(c, target, "void", "first", now=T0 + 10)
        ledger.amend(c, target, "void", "again", now=T0 + 20)
    assert count(db, "lm_events") == 1 and ledger.observations(db, "c1")[0].void_reason == "first"
    with db.transaction() as c:
        ledger.amend(c, target, "downgrade_assisted", "a hint was shown", now=T0 + 30)
    downgraded = ledger.observations(db, "c1")[0]
    assert (downgraded.voided, downgraded.condition) == (False, "assisted")
    assert learner_model.estimate([downgraded], T0)["explain"][0]["reason"] == "assisted: not independent evidence"
    assert db.one("SELECT condition FROM lm_observations")["condition"] == "independent_unfamiliar"    # row untouched
    with db.transaction() as c:
        ledger.amend(c, target, "void", "second dispute", now=T0 + 40)
    assert ledger.observations(db, "c1")[0].void_reason == "second dispute" and count(db, "lm_events") == 3


def test_amend_rejects_unknown_kinds_and_unknown_observations(db):
    put(db, ob(1))
    with db.transaction() as c:
        with pytest.raises(ValueError, match="kind"):
            ledger.amend(c, obs_id("demo", 1, "s.one"), "delete", "no")
        with pytest.raises(ValueError, match="unknown observation"):
            ledger.amend(c, "demo:404:s.one:overall:", "void", "no")
    assert count(db, "lm_events") == 0


def test_seen_family_is_per_course_and_skill(db):
    put(db, ob(1, "unknown", family="task:1", condition="assisted"))
    with db.connect() as c:
        assert ledger.seen_family(c, "c1", "s.one", "task:1") is True
        assert ledger.seen_family(c, "c1", "s.one", "task:2") is False
        assert ledger.seen_family(c, "c1", "s.two", "task:1") is False
        assert ledger.seen_family(c, "c2", "s.one", "task:1") is False


def test_record_rolls_back_with_the_callers_transaction(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            assert ledger.record(c, ob(1), now=T0)
            raise RuntimeError("the legacy write failed")
    assert count(db) == 0


def test_reading_before_the_schema_exists_is_empty(tmp_path):
    fresh = CoreDB(tmp_path / "fresh.sqlite3")
    assert ledger.observations(fresh, "c1") == []
    plain = sqlite3.connect(tmp_path / "plain.sqlite3")            # no row_factory: tuples
    try:
        ledger.ensure_schema(plain)
        assert ledger.record(plain, ob(1, detail={"line": 3}), now=T0) is True
        assert ledger.observations(plain, "c1")[0].detail == {"line": 3}
    finally:
        plain.close()


def test_two_files_never_share_observations(tmp_path):
    math, python = Store(tmp_path / "workspace"), CoreDB(tmp_path / "asia" / "asia.sqlite3")
    for made in (math, python):
        ledger.ensure_schema(made)
    put(math, ob(1, course="math290"))
    put(python, ob(1, course="python", skill="py.syntax", dimension="notation"))
    assert [o.course_id for o in ledger.observations(math, "math290")] == ["math290"]
    assert ledger.observations(math, "python") == [] and ledger.observations(python, "math290") == []
