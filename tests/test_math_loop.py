"""The lesson loop with proofs as answers, on a made-up course (tests/loop_course_stub.py). Offline, scratch data.

The engine is python_tutor.py run a second time for that course, with tutor.demo_provider.DemoProvider as the model.
"""
import json
import re
import shutil
import sqlite3
import subprocess
import threading
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import loop_course_stub as stub
import loop_engine
from loop_engine import Recording
import python_tutor
from test_accounts import LEARNER, OWNER, signed
from tutor import config, courses, demo_provider, proof_prompts
from tutor.demo_provider import DemoProvider
from tutor.server import create_app

IDEA = "Assume two inputs have equal outputs and show the inputs are equal."
PROOF = "Let $a,b\\in\\mathbb{Z}$ with $f(a)=f(b)$. Then $a+4=b+4$, so $a=b$. Hence $f$ is injective."
POOR = "f is injective because of a bad step."
STRATEGY, NOTATION, SKILL = stub.FACTORS
PURPOSES = {"m290_" + name for name in ("assess", "practice", "practice_check", "hint", "lesson", "lesson_check", "lesson_grade",
                                        "plan_read", "plan_map", "plan_causes", "plan_write", "plan_check")}
OTHERS = ("workspace.sqlite3", "grading.sqlite3")


@pytest.fixture
def eng(tmp_path, monkeypatch):
    """The engine for the stub course on its own file, beside two files that belong to the workspace. Threads run to their end at once."""
    folder = tmp_path / "data"
    folder.mkdir()
    for name in OTHERS:
        (folder / name).write_bytes(b"another part of the site: " + name.encode())
    engine = loop_engine.load("loop_course_stub", folder / "stub_loop.sqlite3", monkeypatch)

    class Now(threading.Thread):
        def start(self):
            self.run()

        def join(self, timeout=None):
            pass
    monkeypatch.setattr(engine.threading, "Thread", Now)
    monkeypatch.setattr(engine.time, "sleep", lambda s: None)
    monkeypatch.setattr(engine, "model", Recording())
    return engine


def proof(n):
    """A written answer the fake grades as sound, different for every n so that none is a repeat."""
    return PROOF + " (version %d)" % n


def answer(c, proof, plan=IDEA, **extra):
    r = c.post("/answer", json={"turn": c.get("/state").json()["turn"], "plan": plan, "code": proof, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def diagnostic(c, last=PROOF):
    answer(c, PROOF)
    return answer(c, last)


def rows(engine, query):
    with closing(sqlite3.connect(engine.DB)) as db:
        return db.execute(query).fetchall()


def calls(engine, purpose):
    return [context for p, context in engine.model.calls if p == purpose]


def test_the_engine_runs_the_course_it_was_started_for(eng):
    assert eng.COURSE is stub and eng.COURSE_ID == "stubproof" and python_tutor.COURSE_ID == "python"
    assert eng.DB.name == "stub_loop.sqlite3" and eng.DB != python_tutor.DB
    assert (eng.SYNTAX, eng.ALGORITHM, eng.RUBRIC_VERSION, eng.TITLES["notation_drill"]) == (NOTATION, STRATEGY, "stub-1", "Notation drill")
    assert eng.RUBRIC == stub.RUBRIC and eng.RUBRIC != python_tutor.RUBRIC
    for prompt in (eng.PRACTICE, eng.DRILL, eng.HINT, *eng.HINT_STYLE.values(), *eng.HINT_LEVELS):
        assert "Python" not in prompt and "[[" not in prompt
    assert stub.SCOPE in eng.PRACTICE


def test_the_diagnostic_gives_no_feedback_until_every_question_is_answered(eng):
    c = TestClient(eng.app)
    s = c.get("/state").json()
    assert (s["entrance"], s["diagnostic"], s["mode"], s["title"]) == (2, "questions", "independent", "Stub · first")
    assert c.post("/hint", json={"turn": 0, "plan": IDEA, "code": "", "mode": "guided"}).status_code == 409
    assert c.post("/answer", json={"turn": 0, "plan": " ", "code": ""}).json()["detail"] == "Enter an idea or a proof."
    s = answer(c, POOR)
    assert s["diagnostic"] == "questions" and s["plan"]["status"] == "none" and c.get("/explain").json() == {"sealed": True}
    assert [(r["withheld"], r["feedback"], r["observations"]) for r in s["history"]] == [(True, "", {})]
    assert all(v["observations"] == 0 for v in s["skills"].values())
    s = answer(c, PROOF)
    assert s["diagnostic"] is None and [x["state"] for x in s["plan"]["stages"]] == ["done"] * 7
    first, second = s["history"]
    assert {f: o["result"] for f, o in first["observations"].items()} == {STRATEGY: "success", NOTATION: "gap", SKILL: "gap"}
    assert all(set(o) == {"result", "quote", "reason"} and o["result"] == "success" for o in second["observations"].values()) and first["feedback"]
    assert first["grader"] == dict.fromkeys(stub.FACTORS, "ai_single") and first["rubric_version"] == "stub-1" and first["parser_error"] is None
    assert first["diagnosis"][0]["code"] == "notation_not_concept"


def test_only_the_proof_purposes_are_used_and_the_answer_is_sent_as_proof(eng):
    c = TestClient(eng.app)
    diagnostic(c)
    assert {p for p, _ in eng.model.calls} <= PURPOSES
    graded = calls(eng, "m290_assess")
    assert len(graded) == 2 and all(g["proof"] == PROOF and "python" not in g and g["parser_error"] is None for g in graded)
    assert [g["reference_solution"] for g in graded] == list(stub.REFERENCE)
    read = calls(eng, "m290_plan_read")
    assert len(read) == 2 and all(r["proof"] == PROOF and "python" not in r and r["skills"] == stub.FACTORS for r in read)
    assert calls(eng, "m290_plan_map")[0]["units"] == stub.UNITS


def test_the_page_is_never_sent_the_rubric_or_the_model_answers(eng):
    c = TestClient(eng.app)
    seen = [c.get("/course").text, c.get("/state").text, c.get("/").text]
    s = diagnostic(c, POOR)
    c.post("/revise", json={"turn": 1, "plan": IDEA, "code": PROOF})
    assert calls(eng, "m290_assess")[-1]["reference_solution"] == stub.REFERENCE[1]       # the grader of a revision has it
    seen += [c.get(path).text for path in ("/course", "/state", "/explain", "/plan", "/graph", "/")] + [c.get("/solution?turn=1").text]
    assert s["turn"] == 2 and not any("CANARY" in text for text in seen)
    assert (s["calibrated"], s["disclaimer"]) == (False, python_tutor.learner_model.DISCLAIMER)       # the same caveat as the Python course
    assert c.get("/course").json() == {"id": "stubproof", "title": "Stub proofs", "answer": "proof", "editor": "math", "format": False,
                                       "words": {k: stub.WORDS[k] for k in courses.PAGE_WORDS}, "symbols": [list(p) for p in stub.SYMBOLS]}
    page = c.get("/").text
    assert page.count("Stub proofs") == 3 and "Python programming" not in page
    assert c.post("/format", json={"code": "x=1"}).json() == {"code": None}
    assert c.get("/katex/katex.min.js").status_code == 200 and c.get("/katex/auto-render.min.js").headers["cache-control"] == "no-cache"
    assert c.get("/katex/fonts/KaTeX_Main-Regular.woff2").status_code == 200
    assert c.get("/katex/nothing.js").status_code == 404 and c.get("/katex/fonts/nothing.woff2").status_code == 404


def test_a_notation_gap_with_a_sound_idea_leads_to_a_notation_drill_graded_by_the_model(eng):
    c = TestClient(eng.app)
    s = diagnostic(c, POOR)
    assert (s["kind"], s["title"], s["factors"]) == ("notation_drill", "Notation drill · " + NOTATION, [NOTATION]) and s["lesson"] is None
    written = calls(eng, "m290_practice")[-1]
    assert (written["tag"], written["construct"], written["kind"]) == ("other", stub.CONSTRUCT["other"], "notation_drill")
    assert [system for p, system in eng.model.systems if p == "m290_practice"][-1] == eng.DRILL
    s = answer(c, proof(1), plan="")
    last = s["history"][-1]
    assert last["observations"] == {NOTATION: {"result": "success", "quote": proof(1)[:40].rstrip(), "reason": "Shown in the submitted work."}}
    assert (last["grader"], last["condition"], last["parser_error"]) == ({NOTATION: "ai_single"}, "independent_unfamiliar", None)
    assert s["why"]["rule"] == "plan" and s["title"] == "Study plan step 1 · " + NOTATION and s["factors"] == [NOTATION, SKILL, STRATEGY]
    assert rows(eng, "SELECT DISTINCT source,course_id FROM lm_observations") == [("loop_turn", "stubproof")]
    assert rows(eng, "SELECT COUNT(*) FROM lm_observations WHERE grader='deterministic'") == [(0,)]
    with eng.core().connect() as db:
        assert eng.meta_get(db, "loop_backfill_v1") is not None and eng.meta_get(db, "asia_backfill_v1") is None


def test_an_idea_without_a_proof_leaves_the_notation_skill_unjudged(eng):
    c = TestClient(eng.app)
    answer(c, PROOF)
    first = answer(c, "")["history"][1]
    assert first["observations"][NOTATION] == {"result": "unknown", "quote": "", "reason": "No proof submitted."}
    assert first["grader"][NOTATION] == "deterministic" and first["observations"][STRATEGY]["result"] == "success"
    assert rows(eng, "SELECT grader FROM lm_observations WHERE source_id='1' AND skill_id='stub.notation'") == [("deterministic",)]


def test_an_answer_the_model_cannot_grade_is_not_counted(eng, monkeypatch):
    monkeypatch.setattr(eng, "model", Recording({"m290_assess": {"observations": {}, "feedback": ""}}))
    c = TestClient(eng.app)
    s = diagnostic(c)
    assert s["diagnostic"] is None
    for row in s["history"]:
        assert {o["result"] for o in row["observations"].values()} == {"unknown"} and row["grader"][NOTATION] == "deterministic"
        assert "could not be graded" in row["feedback"]


def test_a_lesson_is_predict_then_explanation_then_fill_in_twice_then_a_guided_exercise_and_one_alone(eng):
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    answer(c, proof(1), plan="")
    s = answer(c, "", plan="", skip=True)       # "I don't know this yet" on a practice exercise
    turn, lesson = s["turn"], s["lesson"]
    assert set(lesson) == {"stage", "skill", "reason", "title", "need", "question"} and (lesson["stage"], lesson["skill"]) == ("predict", NOTATION)
    assert [p for p, _ in eng.model.calls[-3:]] == ["m290_practice_check", "m290_lesson", "m290_lesson_check"]
    assert dict(eng.model.systems)["m290_lesson"].startswith("Teach one idea to a stub learner who") and "Python" not in dict(eng.model.systems)["m290_lesson"]
    step = lambda name, text="": c.post("/lesson", json={"turn": turn, "step": name, "text": text})
    assert step("check", "x").status_code == 409
    lesson = step("predict", "I think it is").json()["lesson"]
    assert lesson["stage"] == "check" and "___" in lesson["check"]["starter"] and set(lesson["check"]) == {"task", "starter"} and "solution" not in lesson
    assert lesson["example"]["steps"] and lesson["answer"] and step("check", " ").status_code == 422
    lesson = step("check", "Let $a,b$ be integers with nothing.").json()["lesson"]
    assert lesson["stage"] == "check" and [t["result"] for t in lesson["tries"]] == ["gap"] and "solution" not in lesson
    assert "parser_error" not in calls(eng, "m290_lesson_grade")[-1]
    lesson = step("check", "Let $a,b$ be integers with something else.").json()["lesson"]
    assert lesson["stage"] == "result" and len(lesson["tries"]) == 2 and "k(a)=k(b)" in lesson["solution"]
    s = step("close").json()
    assert s["lesson"] is None and s["turn"] == turn and s["kind"] == "practice" and s["prompt"]
    before = rows(eng, "SELECT COUNT(*) FROM lm_observations")
    counted = "SELECT COUNT(*) FROM lm_observations WHERE condition='independent_unfamiliar'"
    alone = rows(eng, counted)
    s = answer(c, proof(2), mode="independent")
    # The lesson was written for the step of this exercise, so the answer is kept as guided practice and a fresh exercise follows without a lesson.
    assert s["history"][-1]["condition"] == "guided" and s["history"][-1]["beside"]["lesson"]["title"] == "Start from equal outputs"
    assert rows(eng, "SELECT COUNT(*) FROM lm_observations") > before and rows(eng, counted) == alone
    assert (s["kind"], s["skill_id"], s["lesson"]) == ("independent_check", "stub.notation", None) and "guided" in s["why"]["reason"]
    s = answer(c, proof(3), mode="independent")
    assert s["history"][-1]["condition"] == "independent_unfamiliar" and rows(eng, counted) > alone
    assert python_tutor.after_lesson({"stage": "done"}) is False      # the Python course counts the exercise after its lesson, as before


def test_a_lesson_left_before_its_explanation_leaves_the_exercise_counted(eng):
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    answer(c, proof(1), plan="")
    s = answer(c, "", plan="", skip=True)
    assert c.post("/lesson", json={"turn": s["turn"], "step": "skip"}).json()["lesson"] is None
    assert answer(c, proof(2), mode="independent")["history"][-1]["condition"] == "independent_unfamiliar"
    assert [eng.after_lesson(l) for l in (None, {"stage": "predict"}, {"stage": "check"}, {"stage": "result"}, {"stage": "done", "left": "check"},
                                          {"stage": "done", "left": "predict"})] == [False, False, True, True, True, False]


def test_a_fill_in_that_is_right_the_first_time_ends_the_lesson(eng):
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    answer(c, proof(1), plan="")
    turn = answer(c, "", plan="", skip=True)["turn"]
    c.post("/lesson", json={"turn": turn, "step": "predict", "text": ""})
    lesson = c.post("/lesson", json={"turn": turn, "step": "check", "text": "Let $a,b$ be integers with $k(a)=k(b)$. Then $a-3=b-3$, so $a=b$."}).json()["lesson"]
    assert lesson["stage"] == "result" and [t["result"] for t in lesson["tries"]] == ["success"]


def test_hints_revision_solution_exam_practice_and_reset(eng):
    c = TestClient(eng.app)
    s = diagnostic(c)
    assert s["kind"] == "practice" and s["lesson"] is None
    body = {"turn": s["turn"], "plan": IDEA, "code": "Let $a$", "mode": "independent"}
    assert c.post("/hint", json=body).status_code == 409
    hint = c.post("/hint", json={**body, "mode": "guided"}).json()
    sent = calls(eng, "m290_hint")[-1]
    assert hint["assisted"] is True and len(hint["hints"]) == 1 and sent["proof"] == "Let $a$" and sent["parser_error"] is None and "python" not in sent
    assert eng.model.systems[-1] == ("m290_hint", eng.HINT + eng.HINT_STYLE["guided"] + eng.HINT_LEVELS[0])
    s = answer(c, proof(1), mode="guided")
    assert (s["history"][-1]["condition"], s["history"][-1]["hinted"]) == ("assisted", True)

    turn = s["turn"]
    s = answer(c, POOR + " again", mode="independent")
    last = s["history"][-1]
    assert "gap" in {o["result"] for o in last["observations"].values()} and last["beside"]["has_solution"] is True
    counted = rows(eng, "SELECT COUNT(*) FROM lm_observations")
    s = c.post("/revise", json={"turn": turn, "plan": IDEA, "code": proof(2)}).json()
    again = s["history"][turn]["beside"]["revisions"]
    assert len(again) == 1 and {o["result"] for o in again[0]["observations"].values()} == {"success"} and again[0]["code"] == proof(2)
    assert rows(eng, "SELECT COUNT(*) FROM lm_observations") == counted      # a revision is never evidence
    assert "injective" in c.get("/solution?turn=%d" % turn).json()["solution"]
    assert c.post("/revise", json={"turn": turn, "plan": "", "code": " "}).json()["detail"] == "Enter an idea or a proof."

    if s["practice_pending"]:
        s = c.post("/practice").json()
    if s["lesson"]:
        s = c.post("/lesson", json={"turn": s["turn"], "step": "skip"}).json()
    s = answer(c, proof(3), mode="exam")
    assert s["sealed"] is True and s["history"][-1]["withheld"] is True and s["history"][-1]["observations"] == {}

    assert c.post("/reset", json={"turns": 1}).status_code == 409
    done = c.post("/reset", json={"turns": s["turn"]}).json()
    s = c.get("/state").json()
    assert done["erased"] == 5 and (s["turn"], s["diagnostic"], s["history"]) == (0, "questions", [])
    names = {p.name for p in eng.DB.parent.iterdir()}
    assert done["copy"] in names and done["copy"].startswith("stub_loop-before-reset-")
    assert names - {done["copy"]} - {"stub_loop.sqlite3" + tail for tail in ("", "-wal", "-shm")} == set(OTHERS)
    assert {p for p, _ in eng.model.calls} <= PURPOSES


def test_the_files_of_the_workspace_and_the_python_course_are_never_opened(eng, tmp_path, monkeypatch):
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    for name in OTHERS:
        assert (eng.DB.parent / name).read_bytes() == b"another part of the site: " + name.encode()
    assert not python_tutor.DB.exists() or python_tutor.DB.parent != eng.DB.parent
    for name in ("workspace.sqlite3", "grading.sqlite3", "asia_tutor.sqlite3", "Workspace.SQLite3"):
        with pytest.raises(RuntimeError, match="belongs to another part of the site"):
            loop_engine.load("loop_course_stub", tmp_path / "refused" / name, monkeypatch)
    assert not (tmp_path / "refused").exists()
    # PYTHON_TUTOR_DB is the Python course's setting. Another course does not read it.
    monkeypatch.setenv("PYTHON_TUTOR_DB", str(tmp_path / "python" / "asia_tutor.sqlite3"))
    own = loop_engine.load("loop_course_stub", None, monkeypatch)
    assert own.DB == config.DATA / "stub_loop.sqlite3" and not (tmp_path / "python").exists()


def test_a_course_that_breaks_a_rule_does_not_load(monkeypatch):
    assert courses.load("python").COURSE_ID == "python" and courses.load("loop_course_stub") is stub
    for name, value, said in (("FORM", "Missing", "IDEA and FORM"), ("PRIMARY", (2,), "PRIMARY"), ("REFERENCE", ("one",), "REFERENCE"),
                              ("RUBRIC", " ", "RUBRIC"), ("FORMAT", True, "FORMAT"), ("PREREQ", {"stub.notation": ("stub.notation",)}, "cycle"),
                              ("TASKS", [("t", "p", [0, 1])] * 2, "task 0"), ("CONSTRUCT", {}, "CONSTRUCT"), ("EDITOR", "pen", "EDITOR"),
                              ("WORDS", {**stub.WORDS, "learner": ""}, "WORDS"), ("COURSE_ID", "other", "SPEC.id")):
        with monkeypatch.context() as m:
            m.setattr(stub, name, value)
            with pytest.raises(ValueError, match=said):
                courses.check(stub)
    with monkeypatch.context() as m:
        m.delattr(stub, "SYMBOLS")
        with pytest.raises(ValueError, match="missing SYMBOLS"):
            courses.check(stub)
    assert courses.fill("[[learner]] / [[teacher]] / [[scope]]", stub) == "a stub learner / stub teacher / " + stub.SCOPE


@pytest.fixture
def site(eng, tmp_path, monkeypatch):
    """The main service with the stub course behind /course/proofs290/."""
    monkeypatch.setattr(config, "PASSWORD", OWNER["password"])
    monkeypatch.setattr(config, "LEARNER_PASSWORD", LEARNER["password"])
    monkeypatch.setattr(eng, "gateway", True)
    app = create_app(tmp_path / "math", DemoProvider())
    seen = {}

    async def recorded(scope, receive, send):
        seen.update(path=scope["path"], headers={k.decode(): v.decode() for k, v in scope["headers"]})
        await eng.app(scope, receive, send)
    app.state.loop_transports["proofs290"] = httpx.ASGITransport(app=recorded)
    app.seen = seen
    return app


def test_the_owner_opens_the_course_through_the_gateway(site, eng):
    owner = signed(site, OWNER)
    moved = owner.get("/course/proofs290")
    assert moved.status_code == 308 and moved.headers["location"] == "/course/proofs290/"
    page = owner.get("/course/proofs290/")
    assert page.status_code == 200 and "<title>Stub proofs · Tutor Maximus</title>" in page.text
    assert "'unsafe-inline'" in page.headers["content-security-policy"].split("script-src")[1].split(";")[0]
    assert site.seen["path"] == "/" and site.seen["headers"]["x-tutor-gateway"] == "1" and site.seen["headers"]["x-tutor-user"] == "maxwell"
    state = owner.get("/course/proofs290/state")
    assert state.json()["entrance"] == 2 and "script-src 'self';" in state.headers["content-security-policy"]
    s = owner.post("/course/proofs290/answer", json={"turn": 0, "plan": IDEA, "code": PROOF}).json()
    assert s["turn"] == 1 and s["history"][0]["withheld"] is True
    for path in ("katex/katex.min.css", "katex/katex.min.js", "katex/auto-render.min.js", "katex/fonts/KaTeX_Math-Italic.woff2", "theme.css", "shell.js"):
        got = owner.get("/course/proofs290/" + path)
        assert got.status_code == 200 and got.headers["cache-control"] == "no-cache", path
    assert owner.get("/course/proofs290/katex/fonts/none.woff2").status_code == 404
    assert TestClient(eng.app, follow_redirects=False).get("/state").status_code == 303      # the course service itself answers the gateway only


def test_the_course_card_comes_first_and_the_older_pages_are_named(site):
    owner = signed(site, OWNER)
    cards = owner.get("/api/home").json()["courses"]
    assert cards[0] == {"id": "proofs290", "title": "Math 290", "kind": "course", "href": "/course/proofs290/", "status": "First check: 0 of 2 done", "next": "Stub · first"}
    assert len(cards) > 1 and all(c["kind"] == "workspace" and c["title"].endswith(" · chat workspace") and c["href"].startswith("/workspace?course=") for c in cards[1:])
    assert {c["id"]: c for c in cards}["math290"]["title"] == "Math 290 · chat workspace"
    assert owner.get("/workspace").status_code == 200


def test_other_accounts_and_visitors_are_kept_out_of_the_course(site):
    learner, owner, visitor = signed(site, LEARNER), signed(site, OWNER), TestClient(site, follow_redirects=False)
    for path in ("/course/proofs290/", "/course/proofs290/state", "/course/proofs290"):
        assert learner.get(path).status_code == 403, path
    assert learner.post("/course/proofs290/answer", json={}).status_code == 403
    assert [c["id"] for c in learner.get("/api/home").json()["courses"]] == ["python"]
    for path in ("/python/", "/python/state"):
        assert owner.get(path).status_code == 403, path
    page = visitor.get("/course/proofs290/", headers={"Accept": "text/html,application/xhtml+xml"})
    assert page.status_code == 303 and page.headers["location"] == "/"
    assert visitor.get("/course/proofs290/state", headers={"Accept": "application/json"}).status_code == 401
    assert visitor.post("/course/proofs290/answer", json={}).status_code == 401
    for client in (learner, owner):         # one address per course: the Python course is at /python/ only, and no other id exists
        assert client.get("/course/python/").status_code == 404 and client.get("/course/python").status_code == 404
        assert client.get("/course/unknown/state").status_code == 404
    assert owner.post("/course/proofs290/draft", json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403


def test_an_account_can_be_given_its_own_list_of_courses(site, monkeypatch):
    rows = [{"name": "Kim", "password": "pw-kim", "space": "python", "courses": ["python", "proofs290", "made-up"]},
            {"name": "Lee", "password": "pw-lee", "space": "workspace", "courses": []}]
    monkeypatch.setattr(config, "ACCOUNTS", json.dumps(rows))
    assert [config.courses_of(a) for a in config.accounts().values()] == [("python", "proofs290"), ()]
    kim, lee = signed(site, {"name": "kim", "password": "pw-kim"}), signed(site, {"name": "lee", "password": "pw-lee"})
    assert kim.get("/course/proofs290/state").status_code == 200 and lee.get("/course/proofs290/state").status_code == 403
    assert all(c["kind"] == "workspace" and "chat workspace" not in c["title"] for c in lee.get("/api/home").json()["courses"])


def test_without_the_course_service_the_owner_sees_what_was_there_before(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASSWORD", OWNER["password"])
    app = create_app(tmp_path / "math", DemoProvider())
    owner = signed(app, OWNER)
    cards = owner.get("/api/home").json()["courses"]
    assert cards and all(c["kind"] == "workspace" and "chat workspace" not in c["title"] for c in cards)
    assert owner.get("/course/proofs290/state").status_code == 503

    def refuse(request):
        raise httpx.ConnectError("down")
    app.state.loop_transports["proofs290"] = httpx.MockTransport(refuse)
    first = owner.get("/api/home").json()["courses"][0]
    assert (first["id"], first["status"]) == ("proofs290", "This course cannot be reached right now.")
    assert owner.get("/course/proofs290/state").status_code == 502


def test_the_real_course_runs_its_ten_questions(tmp_path, monkeypatch):
    real = pytest.importorskip("tutor.course_proofs290")
    courses.check(real)
    assert courses.LOOPS["proofs290"] == "tutor.course_proofs290" and config.LOOPS["proofs290"]["title"] == real.SPEC.title
    engine = loop_engine.load("proofs290", tmp_path / "real" / real.DB_FILE, monkeypatch)
    monkeypatch.setattr(engine, "model", Recording())
    monkeypatch.setattr(engine, "start_plan", lambda: (engine.grade_diagnostic(), engine.try_prepare()))
    monkeypatch.setattr(engine, "look_ahead", lambda turn, row: None)
    monkeypatch.setattr(engine, "prepare_soon", engine.try_prepare)
    monkeypatch.setattr(engine, "AT_ONCE", 1)
    c = TestClient(engine.app)
    assert c.get("/course").json()["id"] == "proofs290" and c.get("/").text.count(real.SPEC.title) >= 3
    for n in range(10):
        s = answer(c, proof(n))
        assert n == 9 or all(r["withheld"] and not r["observations"] for r in s["history"])
    assert s["diagnostic"] is None and s["turn"] == 10 and s["kind"] != "entrance" and s["prompt"]
    graded = calls(engine, "m290_assess")
    assert [g["reference_solution"] for g in graded] == list(real.REFERENCE) and [g["problem"] for g in graded] == [t[1] for t in real.TASKS]
    assert all(r["observations"] and set(r["observations"]) == {real.FACTORS[i] for i in real.TASKS[n][2]} for n, r in enumerate(s["history"]))
    assert {p for p, _ in engine.model.calls} <= PURPOSES and dict(engine.model.systems)["m290_assess"] == real.RUBRIC
    text = c.get("/state").text + c.get("/course").text
    assert not any(ref in text for ref in real.REFERENCE) and real.RUBRIC not in text


def test_a_quote_copied_without_its_dollar_signs_is_still_the_learners_text(eng, monkeypatch):
    text = "Let $a,b\\in\\mathbb{Z}$ with $f(a)=f(b)$."
    assert courses.quoted(stub, "Let a,b\\in\\mathbb{Z} with  f(a)=f(b)", IDEA, text) == "Let $a,b\\in\\mathbb{Z}$ with $f(a)=f(b)"
    assert courses.quoted(stub, "f(a)=f(b)", text) == "f(a)=f(b)"
    assert all(courses.quoted(stub, q, IDEA, text) is None for q in ("Let a,b in Z", "$ $", "", None, 3))
    assert courses.quoted(python_tutor.COURSE, "x = 1", "x=1") is None and courses.quoted(python_tutor.COURSE, "x=1", "y", "x=1") == "x=1"

    def bare(reply):
        def answer_of(context):
            out = reply(context)
            for o in list(out.get("observations", {}).values()) + out.get("strengths", []) + out.get("difficulties", []):
                o["quote"] = o["quote"].replace("$", "")
            return out
        return answer_of
    monkeypatch.setattr(eng, "model", Recording({"m290_assess": bare(demo_provider.m290_assess), "m290_plan_read": bare(demo_provider.m290_plan_read)}))
    weak = "So $f$ is injective by a bad step, and $f(a)=f(b)$."
    s = diagnostic(TestClient(eng.app), weak)
    first, last = s["history"][0], s["history"][1]
    assert first["observations"][SKILL]["result"] == "success" and first["observations"][SKILL]["quote"].startswith("Let $a,b\\in")
    assert first["observations"][SKILL]["quote"] in PROOF and first["observations"][STRATEGY]["quote"] in IDEA
    assert not any(o["reason"] == "evidence quote not found" for row in s["history"] for o in row["observations"].values())
    assert [n["quote"] for n in last["beside"]["notes"]] == ["So $f$ is injective by a bad step, and"]      # the planner's note keeps the words as they were typed


def test_a_line_break_typed_as_two_characters_becomes_a_line_break(eng, tmp_path, monkeypatch):
    typed = {"task": "One.\\n(a) Two.\\n\\nProof: $a\\ne b$, $\\nu\\notin A$, $x\\nRightarrow y$", "parts": ["a\\nB", 3, None]}
    assert courses.lines(typed) == {"task": "One.\n(a) Two.\n\nProof: $a\\ne b$, $\\nu\\notin A$, $x\\nRightarrow y$", "parts": ["a\nB", 3, None]}
    fresh = loop_engine.load("loop_course_stub", tmp_path / "fresh.sqlite3", monkeypatch)
    assert isinstance(fresh.model, courses.Tidy) and isinstance(fresh.model.thorough(), courses.Tidy) and fresh.model.model == config.MODEL
    assert not isinstance(python_tutor.model, courses.Tidy)       # Python code may hold the two characters on purpose
    monkeypatch.setattr(eng, "model", courses.Tidy(Recording({"m290_practice": {
        "task": "Let $f$ be a map with $f(1)\\ne f(2)$.\\n(a) Prove it.", "solution": "Proof.\\nDone."}})))
    s = diagnostic(TestClient(eng.app))
    assert s["prompt"] == "Let $f$ be a map with $f(1)\\ne f(2)$.\n(a) Prove it."
    assert rows(eng, "SELECT body FROM prepared")[0][0].count("Proof.\\nDone.") == 1      # stored as JSON: one real line break


def test_a_new_exercise_is_compared_with_the_first_check_and_a_repeat_is_named_in_proof_words(eng, monkeypatch):
    again = {"own": "", "repeats": True, "ok": True, "issues": []}
    monkeypatch.setattr(eng, "model", Recording({"m290_practice_check": [again, dict(again, repeats=False)]}))
    s = diagnostic(TestClient(eng.app))
    first, second = calls(eng, "m290_practice")
    asked = [t[1] for t in stub.TASKS]
    assert first["recent"] == asked and calls(eng, "m290_practice_check")[0]["recent_problems"] == asked
    assert second["issues"] == [proof_prompts.REPEAT] and "shape of data" not in proof_prompts.REPEAT
    assert s["prompt"] and python_tutor.teach.REPEAT == "This is an earlier problem with other names. Use a different shape of data and a different operation."
    assert eng.recent([{"problem": "p%d" % n, "task_id": "practice:%d" % n, "why": {"skill_id": "stub.injective" if n % 2 else "stub.strategy"}}
                       for n in range(14)], SKILL) == ["p4", "p6", "p8", "p10", "p12", "p9", "p11", "p13"]
    assert python_tutor.recent([{"problem": "p%d" % n} for n in range(8)], "Loops") == ["p3", "p4", "p5", "p6", "p7"]


def test_the_proof_prompts_ask_for_dollar_signs_and_name_nothing_the_tutor_does_not_have():
    said = {name: courses.fill(getattr(proof_prompts, name), stub) for name in
            ("PRACTICE", "DRILL", "HINT", "LESSON", "GRADE", "READ", "MAP", "CAUSES", "WRITE", "CHECK")}
    assert all("between $ signs" in text and "Board" not in text and "Python" not in text for text in said.values())
    for name in ("READ", "MAP", "CAUSES", "WRITE", "CHECK"):
        assert "never by its id" in said[name] and "The tutor has no reading material" in said[name]
    assert "the first check included" in said["PRACTICE"] and "skipped as not known" in said["PRACTICE"]
    assert "teach that step" in said["LESSON"] and "does not teach the step" in proof_prompts.LESSON_CHECK
    assert "with its $ signs and backslashes" in said["READ"] and "not only on the exercise they got wrong" in said["WRITE"]

def test_a_plan_step_that_gives_the_unit_title_is_filed_under_the_unit_id(eng, monkeypatch):
    def titled(context):
        out = demo_provider.m290_plan_write(context)
        for step in out["steps"]:
            step.update(unit="Stub unit", practice=["A proof from the definition.", "A claim to decide."])
        return out
    monkeypatch.setattr(eng, "model", Recording({"m290_plan_write": titled}))
    s = diagnostic(TestClient(eng.app))
    assert s["plan"]["status"] == "ready" and {step["unit"] for step in s["plan"]["plan"]["steps"]} == {"one"}
    assert {step["practice"] for step in s["plan"]["plan"]["steps"]} == {"A proof from the definition. A claim to decide."}
    assert "practice: one string" in proof_prompts.WRITE
    assert "a unit field of the reply still holds the id" in proof_prompts.PLAN_VOICE
    with pytest.raises(ValueError):     # the Python course's plans are held to the id, as before
        python_tutor.python_plan.write(Recording({"asia_plan_write": lambda context: dict(demo_provider.asia_plan_write(context), steps=[
            dict(step, unit=context["units"][0]["title"]) for step in demo_provider.asia_plan_write(context)["steps"]])}),
            {"notes": [{"turn": 0}], "estimates": {}}, [], [])

def test_a_review_that_retypes_a_quote_is_asked_for_once_more(eng, monkeypatch):
    assert courses.quoted(stub, "so $f(a)=f(b)$.", "Then $a=b$, so $f(a)=f(b)$, hence done.") == "so $f(a)=f(b)"
    seen = []

    def retyped(context):
        out = demo_provider.m290_assess(context)
        seen.append(context["proof"])
        if seen.count(context["proof"]) == 1 or "version 7" in context["proof"]:
            out["observations"][NOTATION]["quote"] = "words the learner never wrote"
        return out
    monkeypatch.setattr(eng, "model", Recording({"m290_assess": retyped}))
    s = diagnostic(TestClient(eng.app), proof(7))
    first, last = (row["observations"][NOTATION] for row in s["history"])
    assert first["result"] == "success" and first["quote"] in PROOF
    assert last == {"result": "unknown", "quote": "", "reason": "evidence quote not found"}      # twice retyped: not counted
    assert len(calls(eng, "m290_assess")) == 4

def test_a_proof_lesson_gets_three_drafts_and_its_blanks_are_plain_underscores(eng, monkeypatch):
    escaped = dict(demo_provider.m290_lesson({"skill": NOTATION}))
    escaped["check"] = dict(escaped["check"], starter="Let $a,b$ be integers with $k(a)=\\_\\_\\_$. Then $a-3=b-3$, so $a=b$.")
    no, yes = {"ok": False, "issues": ["A step does not follow."]}, {"ok": True, "issues": []}
    monkeypatch.setattr(eng, "model", Recording({"m290_lesson": lambda context: escaped, "m290_lesson_check": [no, no, yes]}))
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    answer(c, proof(1), plan="")
    s = answer(c, "", plan="", skip=True)
    assert s["lesson"]["stage"] == "predict" and len(calls(eng, "m290_lesson")) == 3 == python_tutor.teach.PROOF_ROUNDS
    assert calls(eng, "m290_lesson")[-1]["issues"] == ["A step does not follow."] and python_tutor.teach.LESSON_ROUNDS == 2
    lesson = c.post("/lesson", json={"turn": s["turn"], "step": "predict", "text": ""}).json()["lesson"]
    assert lesson["check"]["starter"] == "Let $a,b$ be integers with $k(a)=___$. Then $a-3=b-3$, so $a=b$."
    page = c.get("/").text
    assert "preProcess:tex=>tex.replace(/_{3,}/g,'\\\\_\\\\_\\\\_')" in page       # a blank inside a formula is shown as a blank, not as a TeX error
    assert "nothing in the lesson" in proof_prompts.LESSON.lower() and "three plain underscores" in proof_prompts.LESSON


def test_a_strategy_or_writing_exercise_is_also_graded_on_the_skill_of_its_topic(eng):
    c = TestClient(eng.app)
    diagnostic(c, POOR)
    s = answer(c, proof(1), plan="")           # the drill is done; plan step 1 is for the writing skill
    assert s["factors"] == [NOTATION, SKILL, STRATEGY] and calls(eng, "m290_practice")[-1]["topic"] == SKILL
    assert json.loads(rows(eng, "SELECT body FROM turns ORDER BY turn DESC LIMIT 1")[0][0])["why"]["detail"]["topic"] == "stub.injective"
    s = answer(c, POOR + " once more", mode="independent")
    assert calls(eng, "m290_assess")[-1]["factors"] == [NOTATION, SKILL, STRATEGY] and s["history"][-1]["observations"][SKILL]["result"] == "gap"
    assert "If topic is given" in eng.PRACTICE and "topic" not in python_tutor.PRACTICE
    why = {"skill_id": "stub.strategy", "kind": "practice", "detail": {}}
    assert eng.with_topic(why, None, {})["detail"] == {"topic": "stub.injective"} and eng.exercise(eng.with_topic(why, None, {}))[1] == [STRATEGY, SKILL, NOTATION]
    for same in (dict(why, kind="notation_drill"), dict(why, skill_id="stub.injective"), dict(why, detail={"topic": "stub.notation"})):
        assert eng.with_topic(same, None, {}) is same
    first = {"skill_id": python_tutor.SKILL_ID[python_tutor.ALGORITHM], "kind": "practice", "detail": {}}
    assert python_tutor.with_topic(first, None, {}) is first and python_tutor.exercise(first)[1] == [python_tutor.ALGORITHM, python_tutor.SYNTAX]


def test_a_proof_exercise_that_fails_its_check_is_not_given(eng, monkeypatch):
    no = {"own": "", "ok": False, "issues": ["The claim is false as stated."]}
    for script, fail, written in (({"m290_practice_check": no}, (), 2), ({}, ("m290_practice_check",), 1), ({"m290_practice": {"task": "Prove it."}}, (), 1)):
        monkeypatch.setattr(eng, "model", Recording(script, fail))
        c = TestClient(eng.app)
        s = diagnostic(c)
        assert (s["practice_pending"], s["prompt"], s["plan"]["status"]) == (True, "", "ready") and len(calls(eng, "m290_practice")) == written
        assert rows(eng, "SELECT COUNT(*) FROM prepared") == [(0,)] and c.post("/practice").status_code == 503
        assert c.post("/answer", json={"turn": 2, "plan": IDEA, "code": PROOF}).status_code == 409
        monkeypatch.setattr(eng, "model", Recording())
        s = c.post("/practice").json()
        assert s["practice_pending"] is False and s["prompt"] and rows(eng, "SELECT COUNT(*) FROM prepared") == [(1,)]
        assert c.post("/reset", json={"turns": 2}).status_code == 200


def test_the_page_of_a_proof_course_names_its_course_and_keeps_its_keys_and_formulas_in_place(eng):
    page = TestClient(eng.app).get("/").text
    assert '<body data-loop="stubproof" data-course="Stub proofs">' in page
    assert 'data-loop="' not in TestClient(python_tutor.app).get("/").text      # the Python page runs on its own text when /course fails
    assert "if(!document.body.dataset.loop)return null;if(n>=3)throw" in page
    assert '<button id="fixsend">Check this version</button>' in page and "[el('fixsend')]" in page and "el('fixform').querySelector('button')" not in page
    assert "keys.setAttribute('role','toolbar')" in page and "b.tabIndex=b.previousSibling?-1:0" in page
    assert ".mathpage :is(p,li,.preview,.proof,.katex-display){overflow-x:auto;overflow-y:hidden}" in page and "classList.add('mathpage')" in page
    assert "guided:'it came straight after a lesson on its main step'" in page


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_first_line_of_a_past_answer_never_stops_inside_a_formula(tmp_path):
    from tutor import course_proofs290
    page = (Path(python_tutor.__file__).parent / "python_tutor.html").read_text(encoding="utf-8")
    brief = re.search(r"function brief\(text\)\{.*?\n return [^\n]*\}\n", page, re.S).group(0)
    long = "A" * 85 + " $" + "x+" * 120 + "y$ and the rest"
    texts = [t[1] for t in course_proofs290.TASKS] + [long, "B" * 80 + " \\(a+b+c+d+e+f\\) and more text after it", "C" * 80 + " $$a+b+c+d+e+f$$ and more text after it", "short $x$"]
    (tmp_path / "texts.json").write_text(json.dumps(texts), encoding="utf-8")
    (tmp_path / "run.js").write_text("const fs=require('fs'),texts=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));let MATH=true;\n" + brief +
        "const cut=texts.map(brief);MATH=false;fs.writeFileSync(process.argv[3],JSON.stringify([cut,texts.map(brief)]))", encoding="utf-8")
    subprocess.run(["node", str(tmp_path / "run.js"), str(tmp_path / "texts.json"), str(tmp_path / "out.json")], check=True, timeout=60)
    cut, plain = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    for text, shown in zip(texts, cut):
        body = shown.removesuffix("…")
        assert text.startswith(body) and body.count("$") % 2 == 0 and body.count("\\(") == body.count("\\)") and 0 < len(body) <= 160, text
        assert (shown == text) == (len(text) <= 90)
    assert cut[10] == "A" * 85 + "…" and cut[11].endswith("\\(a+b+c+d+e+f\\)…") and cut[12].endswith("$$a+b+c+d+e+f$$…") and cut[13] == "short $x$"
    assert sum(len(c) > 91 for c in cut[:10]) >= 5      # the five first-check questions that used to stop inside a formula now run to its end
    assert plain[:10] == [t[:90].rstrip() + "…" for t in texts[:10]]       # code courses: the plain cut
