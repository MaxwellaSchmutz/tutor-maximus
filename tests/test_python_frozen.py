"""The Python course sends and stores what it did before the engine could run other courses.

The digests were taken from the release before that change. A prompt or a stored string of the
Python course that changes makes this fail: change it on purpose, with the digest, or not at all.
"""
import hashlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import loop_engine
import python_tutor
from loop_engine import Recording
from test_python_tutor import ENTRANCE, PLAN, anything, send
from tutor import course_python, courses, python_plan, teach

FROZEN = {
    python_tutor: dict(RUBRIC="3857bacc9843caeb", PRACTICE="77a2e2cb3c3122b6", DRILL="4417cda5992b6b91", HINT="44f4e61fdea59168",
                       HINT_STYLE="8387fe9da43b6552", HINT_LEVELS="c08896a59683c0d7", TITLES="52b2bfb8bcf5d0e5", RUBRIC_VERSION="a3c445c3f42c86bc"),
    teach: dict(LESSON="d64c4b25d8a9789a", LESSON_CHECK="48119def836e39c2", GRADE="c85898fd7a6da7eb", EXERCISE_CHECK="2348f59ab97bb061",
                APPROACHES="73cc5109a6098a0e"),
    python_plan: dict(READ="7769a8f2a101fb20", MAP="e425b9a3c55d9dd9", CAUSES="e4c623af1fd8a310", WRITE="ef1754a411437496", CHECK="301a50d7a81f8f7b",
                      STAGES="253c70473eef1177"),
    course_python: dict(TASKS="f1054c18f720b391", IDS="7c39e923e1ee7980", FACTORS="7275f2e0a37409a5", PRIMARY="b2a937dc85467643",
                        UNITS="23669b92d637c943", PREREQ="1317dca63c60d92b", WORDS="40285fef772afb68"),
}
PURPOSES = {"asia_" + name for name in ("assess", "practice", "practice_check", "hint", "lesson", "lesson_check", "lesson_grade",
                                        "plan_read", "plan_map", "plan_causes", "plan_write", "plan_check")}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def test_every_prompt_and_course_value_of_the_python_course_is_unchanged():
    for module, names in FROZEN.items():
        for name, expected in names.items():
            assert digest(getattr(module, name)) == expected, module.__name__ + "." + name
    assert teach.approaches() == teach.approaches(course_python) == teach.APPROACHES


def test_the_stored_strings_of_the_python_course_are_unchanged():
    c = course_python
    assert (c.COURSE_ID, c.PURPOSE, c.RUBRIC_VERSION, c.SOURCE, c.DB_FILE, c.ANSWER_KEY) == ("python", "asia", "asia-3", "asia_turn", "asia_tutor.sqlite3", "python")
    assert (c.ANSWER, c.EDITOR, c.FORMAT, c.IDEA, c.FORM, c.REFERENCE, c.SYMBOLS) == ("code", "code", True, "Algorithm", "Python syntax", None, ())
    assert c.WORDS["none_submitted"] == "No Python submitted." and c.WORDS["empty_answer"] == "Enter a plan or some Python."
    assert not hasattr(c, "RUBRIC") and c.CONSTRUCT is c.STATIC.CONSTRUCT
    assert c.required("Write recursive f") == {"py.recursion": True, "py.object_state": False}
    assert c.required("Define a class") == {"py.recursion": False, "py.object_state": True}
    e = python_tutor
    assert e.COURSE is c and (e.SYNTAX, e.ALGORITHM, e.BACKFILL) == ("Python syntax", "Algorithm", "asia_backfill_v1")
    assert (e.TASKS, e.FACTORS, e.IDS, e.PRIMARY, e.UNITS, e.SPEC) == (c.TASKS, c.FACTORS, c.IDS, c.PRIMARY, c.UNITS, c.SPEC)
    courses.check(c)


def test_the_python_database_still_follows_its_own_settings(tmp_path, monkeypatch):
    assert python_tutor.DB == Path(os.environ["PYTHON_TUTOR_DB"]) and python_tutor.DB.name == "asia_tutor.sqlite3"
    line = 'DB = Path((os.environ.get("PYTHON_TUTOR_DB") or os.environ.get("ASIA_TUTOR_DB") or ROOT / "data" / "asia_tutor.sqlite3"))'
    assert line in Path(python_tutor.__file__).read_text(encoding="utf-8")
    # The setting of the other courses is not read by the Python course, and the older name of its own setting still is.
    again = loop_engine.load("python", tmp_path / "other" / "loop.sqlite3", monkeypatch)
    assert again.DB == python_tutor.DB and not (tmp_path / "other").exists()
    monkeypatch.delenv("TUTOR_COURSE")
    monkeypatch.delenv("PYTHON_TUTOR_DB")
    monkeypatch.setenv("ASIA_TUTOR_DB", str(tmp_path / "older" / "asia_tutor.sqlite3"))
    older = loop_engine.load("", tmp_path / "other" / "loop.sqlite3", monkeypatch)
    assert older.COURSE_ID == "python" and older.DB == tmp_path / "older" / "asia_tutor.sqlite3"


@pytest.fixture
def ai(tmp_path, monkeypatch):
    path = tmp_path / "asia" / "asia_tutor.sqlite3"
    path.parent.mkdir()
    monkeypatch.setattr(python_tutor, "DB", path)
    provider = Recording()
    monkeypatch.setattr(python_tutor, "model", provider)
    monkeypatch.setattr(python_tutor, "start_plan", lambda: (python_tutor.grade_diagnostic(), python_tutor.try_prepare()))
    monkeypatch.setattr(python_tutor, "look_ahead", lambda turn, row: None)
    monkeypatch.setattr(python_tutor, "prepare_soon", python_tutor.try_prepare)
    monkeypatch.setattr(python_tutor, "TASKS", course_python.TASKS[:1])
    monkeypatch.setattr(python_tutor.time, "sleep", lambda s: None)
    return provider


def test_a_python_session_sends_only_the_frozen_prompts_under_the_stored_purposes(ai):
    c = TestClient(python_tutor.app)
    assert send(c, ENTRANCE[0]).status_code == 200                                          # the diagnostic answer
    s = c.get("/state").json()
    hint = c.post("/hint", json={"turn": s["turn"], "plan": PLAN, "code": "def f(x) return 1", "mode": "guided"})
    assert hint.status_code == 200 and send(c, anything(1)).status_code == 200              # a practice answer, with a hint
    s = send(c, "", plan="", skip=True).json()                                              # not known yet: a lesson comes first
    assert s["lesson"]["stage"] == "predict"
    c.post("/lesson", json={"turn": s["turn"], "step": "predict", "text": "a guess"})
    assert c.post("/lesson", json={"turn": s["turn"], "step": "check", "text": "x = ___"}).json()["lesson"]["tries"]
    python_plan.read(ai, dict(c.get("/state").json()["history"][0]))
    used = {p for p, _ in ai.systems}
    assert used <= PURPOSES and {"asia_assess", "asia_practice", "asia_hint", "asia_lesson", "asia_lesson_check", "asia_lesson_grade", "asia_plan_read"} <= used
    e = python_tutor
    allowed = {"asia_assess": (e.RUBRIC,), "asia_practice": (e.PRACTICE, e.DRILL), "asia_practice_check": (teach.EXERCISE_CHECK,),
               "asia_lesson": (teach.LESSON,), "asia_lesson_check": (teach.LESSON_CHECK,), "asia_lesson_grade": (teach.GRADE,),
               "asia_plan_read": (python_plan.READ,)}
    for purpose, system in ai.systems:
        if purpose == "asia_hint":
            assert system == e.HINT + e.HINT_STYLE["guided"] + e.HINT_LEVELS[0]
        else:
            assert system in allowed[purpose], purpose
    for purpose in ("asia_assess", "asia_hint", "asia_plan_read"):
        contexts = [context for p, context in ai.calls if p == purpose]
        assert contexts and all("python" in context and "proof" not in context and "parser_error" in context for context in contexts), purpose
    assert list(next(context for p, context in ai.calls if p == "asia_assess")) == ["problem", "factors", "plan", "python", "parser_error"]
    assert next(context for p, context in ai.calls if p == "asia_hint")["parser_error"].startswith("Line 1")
    lesson = next(context for p, context in ai.calls if p == "asia_lesson")
    assert lesson["approach"] in teach.APPROACHES.values() and "python" in lesson["learner_answer"] and "proof" not in lesson["learner_answer"]
    assert "parser_error" in next(context for p, context in ai.calls if p == "asia_lesson_grade")


def test_a_quote_of_python_is_matched_as_before_and_a_proof_quote_needs_text():
    import loop_course_stub
    from tutor import courses
    # Any text that is not empty and occurs in the answer keeps its verdict, spaces alone included; nothing looser is accepted.
    assert courses.quoted(course_python, " ", "x = 1", "") == " " and courses.quoted(course_python, "\n", "", "a\nb") == "\n"
    assert courses.quoted(course_python, "", "x = 1") is None and courses.quoted(course_python, "x=1", "x = 1") is None
    assert courses.quoted(course_python, None, "x = 1") is None and courses.quoted(course_python, " ", "x=1") is None
    assert courses.quoted(loop_course_stub, " ", "a b") is None
    code = "for x in y:\n    pass\n"
    review = {"observations": {"Iteration and indexing": {"result": "success", "quote": " ", "reason": "r"}, "Types and conversion": {"result": "gap", "quote": "", "reason": "r"}}}
    obs, _ = python_tutor.grade(review, ["Iteration and indexing", "Types and conversion"], "", code, None, python_tutor.STATIC.facts(code), {})
    assert obs["Iteration and indexing"]["reason"] != "evidence quote not found" and obs["Types and conversion"] == {"result": "unknown", "quote": "", "reason": "evidence quote not found"}
