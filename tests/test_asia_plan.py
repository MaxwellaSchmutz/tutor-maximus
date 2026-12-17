"""The Python tutor's planning agent: stages, validation, recovery, and how the plan steers practice. Offline, scratch data."""
import json
import threading

import pytest

import asia_tutor
from test_asia_tutor import BROKEN, PLAN, anything, client, entrance, send, sql, use
from tutor import demo_provider, python_plan
from tutor.course_python import FACTORS, TASKS, UNITS
from tutor.demo_provider import DemoProvider

READS = "asia_plan_read"


@pytest.fixture
def ai(tmp_path, monkeypatch):
    """A scratch database and the fake provider; the planning thread is run to its end before start_plan returns."""
    path = tmp_path / "asia" / "asia_tutor.sqlite3"
    path.parent.mkdir()
    monkeypatch.setattr(asia_tutor, "DB", path)
    monkeypatch.setattr(asia_tutor.time, "sleep", lambda s: None)

    class Now(threading.Thread):
        def start(self):
            self.run()

        def join(self, timeout=None):
            pass
    monkeypatch.setattr(asia_tutor.threading, "Thread", Now)
    return use(monkeypatch, DemoProvider())


def count(provider, purpose):
    return [p for p, _ in provider.calls].count(purpose)


def test_the_tenth_answer_starts_the_planner_and_practice_follows_its_first_step(ai):
    c = client()
    assert c.get("/state").json()["plan"]["status"] == "none" and c.post("/plan").status_code == 409
    s = entrance(c)
    view = s["plan"]
    assert view["status"] == "ready" and [x["state"] for x in view["stages"]] == ["done"] * 7 and count(ai, READS) == len(TASKS)
    assert [u["unit"] for u in view["plan"]["map"]] == [u["id"] for u in UNITS] and view["new_answers"] == 0
    assert (s["why"]["rule"], s["title"], s["factors"][0]) == ("plan", "Study plan step 1 · Types and conversion", "Types and conversion")
    context = next(ctx for p, ctx in ai.calls if p == "asia_practice")
    assert context["plan_step"]["goal"] and context["plan_step"]["unit"]["id"] == "hw00"


def test_the_page_can_show_which_stage_is_running(ai, monkeypatch):
    seen = []

    def watched(name):
        def call(context):
            view = c.get("/plan").json()
            if view["status"] == "none":                # read ahead, while the questions are still being answered
                return demo_provider.DEFAULTS[name](context)
            active = [x for x in view["stages"] if x["state"] == "active"]
            assert view["status"] == "building" and len(active) == 1
            seen.append((active[0]["id"], active[0]["progress"]))
            return demo_provider.DEFAULTS[name](context)
        return call
    names = ["asia_assess", READS, "asia_plan_map", "asia_plan_causes", "asia_plan_write", "asia_plan_check", "asia_practice"]
    use(monkeypatch, DemoProvider({n: watched(n) for n in names}))
    c = client()
    entrance(c)
    assert seen == [("grade", "9 of 10"), ("read", "9 of 10"), ("map", None), ("causes", None), ("write", None), ("check", "round 1"), ("exercise", None)]


def test_a_failed_stage_keeps_what_was_finished_and_continues_from_there(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider(fail={"asia_plan_causes"}))
    c = client()
    s = entrance(c)
    assert s["plan"]["status"] == "failed" and s["plan"]["error"] and s["practice_pending"] is True and s["plan"]["plan"] is None
    assert [x["state"] for x in s["plan"]["stages"]] == ["done", "done", "done", "failed", "waiting", "waiting", "waiting"]
    assert count(fake, "asia_plan_causes") == asia_tutor.PLAN_TRIES
    fake.fail.clear()
    assert c.post("/plan").json()["status"] == "ready"
    assert count(fake, READS) == 10 and count(fake, "asia_plan_map") == 1
    assert c.get("/state").json()["why"]["rule"] == "plan"


def test_a_failed_grade_is_retried_from_the_answer_it_stopped_at(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider(fail={"asia_assess"}))
    c = client()
    s = entrance(c)
    assert (s["diagnostic"], s["plan"]["status"], s["plan"]["stages"][0]["state"]) == ("review", "failed", "failed")
    assert all(r["withheld"] for r in s["history"]) and c.post("/practice").status_code == 409
    fake.fail.clear()
    assert c.post("/plan").json()["status"] == "ready" and c.get("/state").json()["diagnostic"] is None


def test_answers_are_graded_and_read_while_the_next_ones_are_written_and_nothing_shows(ai):
    c = client()
    before = c.get("/state").json()
    for n in range(1, len(TASKS)):
        s = entrance(c, n)
        assert (count(ai, "asia_assess"), count(ai, READS)) == (n, n)
        assert s["skills"] == before["skills"] and s["plan"] == before["plan"] | {"new_answers": n} and c.get("/explain").json() == {"sealed": True}
        assert all(r["withheld"] and not r["feedback"] and not r["observations"] for r in s["history"])
    assert sql("SELECT COUNT(*) FROM lm_observations") == [(0,)]
    s = entrance(c)
    assert s["plan"]["status"] == "ready" and (count(ai, "asia_assess"), count(ai, READS)) == (10, 10)
    assert sql("SELECT COUNT(*) FROM marks") == [(0,)]


def test_reading_ahead_that_fails_is_made_up_for_after_the_last_question(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider(fail={"asia_assess"}))
    c = client()
    assert entrance(c, 9)["turn"] == 9                                        # an outage is not the learner's problem
    fake.fail.clear()
    assert entrance(c)["plan"]["status"] == "ready" and count(fake, READS) == 10


def test_a_result_for_an_answer_that_was_erased_is_dropped(ai, monkeypatch):
    c = client()

    def reset_meanwhile(context):
        assert c.post("/reset", json={"turns": 1}).status_code == 200
        return demo_provider.asia_assess(context)
    use(monkeypatch, DemoProvider({"asia_assess": reset_meanwhile}))
    assert entrance(c, 1)["turn"] == 0
    assert sql("SELECT COUNT(*) FROM marks") == sql("SELECT COUNT(*) FROM plan_notes") == [(0,)]


def test_real_threads_work_at_the_same_time_and_never_ask_twice(tmp_path, monkeypatch):
    """Ten answers at once: grades land in question order and no step is paid for twice."""
    monkeypatch.setattr(asia_tutor, "DB", tmp_path / "asia_tutor.sqlite3")
    together = threading.Barrier(10, timeout=20)

    def all_at_once(context):
        together.wait()                         # passes only if all ten are being read at the same time
        return demo_provider.DEFAULTS[READS](context)
    fake = use(monkeypatch, DemoProvider({READS: all_at_once}))
    c = client()
    entrance(c)
    for _ in range(600):
        if c.get("/plan").json()["status"] != "building":
            break
        threading.Event().wait(0.05)
    assert c.get("/state").json()["plan"]["status"] == "ready" and (count(fake, "asia_assess"), count(fake, READS)) == (10, 10)
    order = [int(r[0]) for r in sql("SELECT source_id FROM lm_observations ORDER BY rowid")]
    assert order == sorted(order) and len(set(order)) == 10


def test_a_server_that_stopped_right_after_the_last_answer_still_grades_and_plans(ai, monkeypatch):
    start = asia_tutor.start_plan
    monkeypatch.setattr(asia_tutor, "start_plan", lambda: None)
    c = client()
    s = entrance(c)
    assert (s["diagnostic"], s["plan"]["status"]) == ("review", "none")       # the page posts /plan when it sees this
    monkeypatch.setattr(asia_tutor, "start_plan", start)
    assert c.post("/plan").json()["status"] == "ready"


def test_no_plan_is_built_from_an_unfinished_diagnostic(ai):
    entrance(client(), 3)
    asia_tutor.start_plan()
    assert sql("SELECT COUNT(*) FROM plans") == [(0,)]


def test_practice_without_a_plan_is_possible_while_the_planner_is_unavailable(ai, monkeypatch):
    use(monkeypatch, DemoProvider(fail={READS}))
    c = client()
    assert entrance(c)["plan"]["status"] == "failed"
    s = c.post("/practice").json()
    assert s["practice_pending"] is False and s["prompt"] and s["why"]["rule"] != "plan"


def test_a_build_cut_off_by_a_restart_is_reported_as_stopped_and_resumed_once(ai):
    c = client()
    entrance(c)
    with asia_tutor.core().transaction() as db:
        db.execute("UPDATE plans SET status='building',stage='write'")
    assert c.get("/plan").json()["status"] == "stopped"
    assert c.post("/plan").json()["status"] == "ready" and sql("SELECT COUNT(*) FROM plans") == [(1,)]
    assert c.post("/plan").json()["status"] == "ready" and count(ai, READS) == 10     # nothing new to read


def test_an_unexpected_error_is_a_failed_plan_and_not_a_build_that_never_ends(ai, monkeypatch):
    def broken(context):
        raise RuntimeError("a defect")
    use(monkeypatch, DemoProvider({"asia_plan_map": broken}))
    assert entrance(client())["plan"]["status"] == "failed" and asia_tutor._building == set()


def test_the_checker_sends_the_plan_back_until_it_has_no_objection(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider({"asia_plan_check": [{"ok": False, "issues": ["Step 1 has a vague goal."]}, {"ok": True, "issues": []}]}))
    entrance(client())
    writes = [ctx for p, ctx in fake.calls if p == "asia_plan_write"]
    assert len(writes) == 2 and writes[1]["issues"] == ["Step 1 has a vague goal."] and writes[1]["previous_draft"]["steps"]
    stubborn = DemoProvider({"asia_plan_check": {"ok": False, "issues": ["Still vague."]}})
    notes = dict(notes=[], estimates={})
    assert python_plan.check(stubborn, notes, [dict(unit="hw04", title="Homework 04", status="gap")], [dict(title="Base cases", skill="Recursion")],
                             dict(summary="", steps=[dict(skill="Algorithm", unit="hw00")])) == [
        "No step works on Recursion, which is behind 'Base cases'.", "No step covers the unit 'Homework 04', which is marked as a gap.", "Still vague."]


def test_the_last_round_is_applied_and_its_notes_are_not_shown(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider({"asia_plan_check": {"ok": False, "issues": ["Do not name the missing colon."]}}))
    s = entrance(client())
    assert s["plan"]["status"] == "ready" and count(fake, "asia_plan_write") == 1 + python_plan.ROUNDS
    assert "missing colon" not in json.dumps(s["plan"])


def test_unsupported_claims_are_dropped():
    row = dict(problem="p", plan="add them", code="total = 0", observations={})
    note = python_plan.read(DemoProvider({READS: {"strengths": [{"skill": "Algorithm", "quote": "never written", "point": "x"}, {"skill": "Magic", "quote": "total", "point": "x"}],
        "difficulties": [{"skill": "Algorithm", "quote": "total = 0", "what": "a", "likely_cause": "b"}], "missing": [], "summary": "s"}}), row)
    assert note["strengths"] == [] and [d["quote"] for d in note["difficulties"]] == ["total = 0"]
    evidence = dict(notes=[dict(turn=0)], estimates={})
    claims = DemoProvider({"asia_plan_map": {"units": [dict(unit=u["id"], status="solid", why="w", turns=[0] if u["id"] == "hw00" else [7]) for u in UNITS]}})
    units = python_plan.course_map(claims, evidence)
    assert [u["status"] for u in units] == ["solid"] + ["untested"] * (len(UNITS) - 1)
    with pytest.raises(KeyError):
        python_plan.course_map(DemoProvider({"asia_plan_map": {"units": []}}), evidence)


def test_a_step_is_finished_by_unaided_successes_only_and_then_the_next_begins(ai):
    c = client()
    s = entrance(c)
    step = lambda s, n=0: s["plan"]["plan"]["steps"][n]
    s = send(c, anything(1), assisted=True).json()
    assert step(s)["successes"] == 0 and s["kind"] == "independent_check"         # help first, then an unaided recheck that belongs to the step
    s = send(c, anything(2)).json()
    assert (step(s)["successes"], step(s)["done"]) == (1, False) and s["why"]["detail"]["plan_step"] == 0
    s = send(c, anything(3)).json()
    assert step(s)["done"] is True and s["title"].startswith("Study plan step 2")
    assert s["plan"]["new_answers"] == 3
    again = c.post("/plan").json()                                                # a new plan reads only the new answers
    assert again["status"] == "ready" and count(ai, READS) == 13 and again["new_answers"] == 0


def test_a_new_syntax_slip_is_drilled_before_the_plan_goes_on(ai):
    c = client()
    entrance(c)
    s = send(c, BROKEN).json()
    assert s["kind"] == "notation_drill"
    assert send(c, "def area(w, h):\n    return w * h\n", plan="").json()["why"]["rule"] == "plan"


def test_a_skipped_question_moves_no_estimate_and_reaches_the_planner(ai):
    c = client()
    s = c.post("/answer", json={"turn": 0, "plan": "", "code": "", "skip": True}).json()
    assert s["history"][0]["skipped"] is True and s["task_id"] == "task:1"
    s = entrance(c)
    assert {o["result"] for o in s["history"][0]["observations"].values()} == {"unknown"} and count(ai, "asia_assess") == 9
    assert s["skills"]["Types and conversion"]["not_counted"] >= 1
    notes = next(ctx for p, ctx in ai.calls if p == "asia_plan_map")["notes"]
    assert notes[0]["skipped"] is True and count(ai, READS) == 9
    assert c.post("/answer", json={"turn": 10, "plan": "", "code": "", "skip": True}).status_code == 409


def test_a_withheld_exam_answer_is_not_read_by_the_planner(ai):
    c = client()
    entrance(c)
    s = c.post("/answer", json={"turn": 10, "plan": PLAN, "code": BROKEN, "mode": "exam"}).json()
    assert s["sealed"] is True and s["plan"]["new_answers"] == 0 and c.post("/plan").json()["status"] == "ready" and count(ai, READS) == 10
    assert "Python syntax" not in json.dumps(s["plan"]["plan"]["causes"]) and s["prompt"]
    assert send(c, anything(5)).json()["plan"]["new_answers"] == 2


def test_every_factor_can_be_a_step():
    assert set(FACTORS) == set(asia_tutor.SKILL_ID)
