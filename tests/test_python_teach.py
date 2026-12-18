"""The teaching loop of the Python tutor: when a lesson is given, what it holds back, and what never counts. Offline, scratch data."""
import json
import threading
import time
from itertools import groupby

import pytest

import python_tutor
from test_python_plan import ai as planned_ai  # noqa: F401  (fixture)
from test_python_tutor import ENTRANCE, PLAN, ai, anything, client, diagnostic, entrance, numbers, send, sql, use  # noqa: F401
from tutor import demo_provider, pacing, teach
from tutor.demo_provider import DemoProvider

IN_BACKGROUND = python_tutor.prepare_soon
GAPS = "total = 'bad'\nfor e in []:\n    total = e\n"         # a marked gap in every skill the first question shows


def est(pattern):
    """An estimate with these outcomes: s success, g gap, n not counted."""
    return {"explain": [{"weight": 0.0 if x == "n" else 1.0, "outcome": "gap" if x == "g" else "success"} for x in pattern]}


def wrong(n):
    """Code that runs for every skill but carries the fake grader's marker for a gap."""
    return anything(n, "bad = %d\n" % n)


def solved(context):
    return dict(demo_provider.asia_practice(context), solution="def walk(t):\n    return 1 if isinstance(t, int) else sum(walk(x) for x in t)\n")


def taught(monkeypatch, **extra):
    """Four diagnostic questions with gaps in every skill they show: the next exercise, turn 4, comes with a lesson."""
    diagnostic(monkeypatch, 4)
    c = client()
    for n in range(4):
        s = send(c, GAPS + "n = %d\n" % n, **extra).json()
    return c, s


def test_the_stage_follows_recent_counted_outcomes():
    assert [pacing.stage(est(p)) for p in ("", "s", "g", "gg", "sg", "ssg", "sssg", "sgg", "ssgg", "gs", "ggs", "gsg", "nng")] == [
        "unknown", "practise", "teach", "teach", "recheck", "recheck", "recheck", "teach", "teach", "practise", "practise", "teach", "teach"]
    assert pacing.chance(None) == pytest.approx(0.5) and pacing.chance(est("g")) == pytest.approx(0.25) and pacing.chance(est("s")) == pytest.approx(0.75)
    assert pacing.chance(est("ggss")) > pacing.chance(est("ssgg"))            # the displayed Beta cannot tell these apart
    assert pacing.gaps_in_a_row(est("sgng")) == 2 and pacing.strip(est("sgn")) == ["s", "g", "n"]


def test_calibration_waits_for_enough_answers():
    pairs = [("certain", True)] * 12 + [("unsure", False)] * 7
    assert pacing.calibration(pairs) is None
    assert pacing.calibration(pairs + [("unsure", True), (None, True)]) == [
        {"confidence": "unsure", "answers": 8, "right": 1}, {"confidence": "certain", "answers": 12, "right": 12}]


def test_a_gap_is_taught_before_the_next_exercise_and_the_lesson_gives_nothing_away(ai, monkeypatch):
    c, s = taught(monkeypatch)
    lesson = s["lesson"]
    assert lesson["stage"] == "predict" and s["prompt"] and s["why"]["detail"]["lesson"]["approach"] == "worked_example"
    assert set(lesson) == {"stage", "skill", "reason", "title", "need", "question"}
    context = next(ctx for p, ctx in ai.calls if p == "asia_lesson")
    assert context["upcoming_exercise"] == s["prompt"] and "bad" in context["learner_answer"]["python"]
    s = c.post("/lesson", json={"turn": 4, "step": "predict", "text": "an error"}).json()
    assert (s["lesson"]["stage"], s["lesson"]["prediction"]) == ("check", "an error") and s["lesson"]["explanation"] and s["lesson"]["answer"]
    assert "len(w) > 3" not in json.dumps(s) and "solution" not in s["lesson"]
    s = c.post("/lesson", json={"turn": 4, "step": "check", "text": "return []"}).json()
    assert s["lesson"]["stage"] == "check" and s["lesson"]["tries"][0]["missing"] and "len(w) > 3" not in json.dumps(s)
    s = c.post("/lesson", json={"turn": 4, "step": "check", "text": "still wrong"}).json()
    assert s["lesson"]["stage"] == "result" and "len(w) > 3" in s["lesson"]["solution"]              # two tries, then it is shown
    before = numbers(s)
    s = c.post("/lesson", json={"turn": 4, "step": "close"}).json()
    assert s["lesson"] is None and numbers(s) == before and s["turn"] == 4
    assert c.post("/lesson", json={"turn": 4, "step": "close"}).status_code == 409
    s = send(c, anything(1)).json()                                                                    # the exercise alone is the evidence
    assert s["history"][4]["beside"]["lesson"]["title"] and numbers(s) != before


def test_steps_of_a_lesson_cannot_be_taken_out_of_order(ai, monkeypatch):
    c, s = taught(monkeypatch)
    for step in ("check", "close"):
        assert c.post("/lesson", json={"turn": 4, "step": step, "text": "x"}).status_code == 409
    assert c.post("/lesson", json={"turn": 0, "step": "skip"}).status_code == 409
    assert c.post("/lesson", json={"turn": 4, "step": "skip"}).json()["lesson"] is None
    s = send(c, anything(1)).json()
    assert s["history"][4]["beside"]["lesson"] is None                                                 # skipped, so it was never read


def test_a_lesson_that_does_not_pass_its_check_is_not_given(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider({"asia_lesson_check": {"ok": False, "issues": ["The trace is wrong."]}}))
    c, s = taught(monkeypatch)
    assert s["lesson"] is None and s["prompt"] and [p for p, _ in fake.calls].count("asia_lesson") == teach.LESSON_ROUNDS
    assert [ctx for p, ctx in fake.calls if p == "asia_lesson"][1]["issues"] == ["The trace is wrong."]


def test_a_lone_gap_after_successes_is_rechecked_and_not_taught(ai):
    c = client()
    s = entrance(c)
    assert s["lesson"] is None and s["skills"]["Iteration and indexing"]["strip"] == ["s"] * 7
    s = send(c, wrong(1)).json()
    assert s["lesson"] is None and "lesson" not in s["why"]["detail"]


def test_repeated_gaps_change_the_approach_and_then_the_skill(planned_ai):
    c = client()
    states = [entrance(c)]
    for n in range(9):
        if states[-1]["lesson"]:
            c.post("/lesson", json={"turn": states[-1]["turn"], "step": "skip"})
        states.append(send(c, wrong(100 + n)).json())
    targets = [s["why"]["skill_id"] for s in states]
    lessons = [json.loads(b) for (b,) in sql("SELECT body FROM lessons ORDER BY turn")]
    assert targets[0] == "py.types" and lessons
    assert len({(x["skill"], x["evidence"]) for x in lessons}) == len(lessons)                         # never two lessons for the same gap
    for skill in {x["skill"] for x in lessons}:
        used = [x["approach"] for x in lessons if x["skill"] == skill]
        assert len(set(used)) == min(len(used), len(teach.APPROACHES))
    assert max(len(list(g)) for _, g in groupby(targets)) <= pacing.LIMIT and len(set(targets)) >= 2, targets      # not the same skill for ever


def test_not_knowing_yet_leads_to_a_lesson_and_moves_no_estimate(ai):
    c = client()
    s = entrance(c)
    before, skill = numbers(s), s["why"]["skill_id"]
    s = c.post("/answer", json={"turn": 10, "plan": "", "code": "", "skip": True, "confidence": "certain"}).json()
    assert numbers(s) == before and s["why"]["rule"] == "lesson" and s["why"]["skill_id"] == skill
    assert s["lesson"]["reason"] == "You asked to be shown this." and s["history"][10]["confidence"] is None


def test_a_sealed_exam_answer_decides_nothing_about_the_lesson(ai, monkeypatch, tmp_path):
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)
    seen = []
    for name, code in (("right", anything(50)), ("wrong", wrong(50))):
        monkeypatch.setattr(python_tutor, "DB", tmp_path / (name + ".sqlite3"))
        use(monkeypatch, DemoProvider())
        c = client()
        entrance(c)
        s = c.post("/answer", json={"turn": 10, "plan": PLAN, "code": code, "mode": "exam"}).json()
        assert s["history"][10]["beside"] is None and c.post("/revise", json={"turn": 10, "code": "x = 1"}).status_code == 409
        assert c.get("/solution", params={"turn": 10}).status_code == 404
        seen.append((s["lesson"], s["why"]["rule"], s["why"]["skill_id"], s["why"]["detail"].get("lesson")))
    assert seen[0] == seen[1]


def test_a_revision_is_judged_kept_and_never_counted(ai, monkeypatch):
    c, s = taught(monkeypatch)
    ledger, before = sql("SELECT COUNT(*) FROM lm_observations"), numbers(s)
    s = c.post("/revise", json={"turn": 0, "plan": PLAN, "code": ENTRANCE[0]}).json()
    again = s["history"][0]["beside"]["revisions"]
    assert [r["observations"]["Types and conversion"]["result"] for r in again] == ["success"] and again[0]["feedback"]
    assert s["history"][0]["observations"]["Types and conversion"]["result"] == "gap"                  # the first answer stands
    assert numbers(s) == before and sql("SELECT COUNT(*) FROM lm_observations") == ledger and s["turn"] == 4
    assert c.post("/revise", json={"turn": 5, "code": "x"}).status_code == 409 and c.post("/revise", json={"turn": 0}).status_code == 422


def test_nothing_about_a_diagnostic_answer_can_be_fetched_early(ai):
    c = client()
    s = entrance(c, 3)
    assert all(r["beside"] is None for r in s["history"])
    assert c.post("/revise", json={"turn": 0, "code": "x = 1"}).status_code == 409 and c.get("/solution", params={"turn": 0}).status_code == 404


def test_the_worked_solution_is_hidden_until_the_exercise_has_been_answered(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    fake = use(monkeypatch, DemoProvider({"asia_practice": lambda ctx: dict(demo_provider.asia_practice(ctx), solution=anything(7))}))
    c = client()
    send(c, ENTRANCE[0])
    assert "Box7" not in c.get("/state").text and c.get("/solution", params={"turn": 1}).status_code == 404
    s = send(c, anything(1)).json()
    assert s["history"][1]["beside"]["has_solution"] is True and "Box7" not in json.dumps(s)
    assert "Box7" in c.get("/solution", params={"turn": 1}).json()["solution"]
    graded = [ctx for p, ctx in fake.calls if p == "asia_assess"]
    assert "reference_solution" not in graded[0] and "Box7" in graded[1]["reference_solution"]
    s = c.post("/answer", json={"turn": 2, "plan": PLAN, "code": anything(2), "mode": "homework"}).json()
    assert s["history"][2]["beside"]["has_solution"] is False and c.get("/solution", params={"turn": 2}).status_code == 404


def test_an_exercise_is_checked_rewritten_once_and_then_used_without_its_solution():
    context = dict(focus="Recursion", recent=[])
    loop = dict(task="Add the numbers.", solution="def add(ns):\n    return sum(ns)\n")
    fake = DemoProvider({"asia_practice": [loop, solved(context)]})
    made = teach.exercise(fake, "p", context, "py.recursion", "Recursion")
    assert "walk" in made["solution"] and fake.calls[1][1]["issues"] == ["The task can be solved without Recursion."]
    fake = DemoProvider({"asia_practice": solved, "asia_practice_check": {"own": "x", "ok": False, "issues": ["The example is wrong."]}})
    made = teach.exercise(fake, "p", context, "py.recursion", "Recursion")
    assert made["solution"] is None and made["task"] and [p for p, _ in fake.calls].count("asia_practice") == 2


def test_hints_build_on_the_ones_before(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])
    for _ in range(5):
        assert c.post("/hint", json={"turn": 1, "plan": PLAN, "code": ""}).status_code == 200
    assert [len(ctx["earlier_hints"]) for p, ctx in ai.calls if p == "asia_hint"] == [0, 1, 2, 3, 4]


def test_confidence_is_kept_with_the_answer_and_changes_no_estimate(ai, monkeypatch, tmp_path):
    seen = []
    for said in ("certain", None):
        monkeypatch.setattr(python_tutor, "DB", tmp_path / f"{said}.sqlite3")
        use(monkeypatch, DemoProvider())
        c, s = taught(monkeypatch, confidence=said)
        seen.append((numbers(s), s["why"]["detail"]["lesson"]["approach"]))
        assert s["history"][0]["confidence"] == said
    assert seen[0][0] == seen[1][0] and [a for _, a in seen] == ["contrast", "worked_example"]         # a firm wrong idea is set against the right one
    assert c.post("/answer", json={"turn": 4, "plan": "x", "code": "", "confidence": "very"}).status_code == 422


def test_progress_on_a_step_survives_a_new_plan(planned_ai):
    c = client()
    entrance(c)
    s = send(c, anything(1)).json()
    assert s["plan"]["plan"]["steps"][0]["successes"] == 1
    assert c.post("/plan").json()["plan"]["steps"][0]["successes"] == 1 and sql("SELECT COUNT(*) FROM plans") == [(2,)]


def test_an_exercise_written_for_an_erased_record_is_dropped(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()

    def reset_meanwhile(context):
        c.post("/reset", json={"turns": 1})
        return solved(context)
    use(monkeypatch, DemoProvider({"asia_practice": reset_meanwhile}))
    assert send(c, ENTRANCE[0]).json()["turn"] == 0
    assert [sql("SELECT COUNT(*) FROM " + t) for t in ("turns", "prepared", "lessons")] == [[(0,)]] * 3


def test_feedback_is_there_while_the_next_exercise_is_still_being_written(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])
    monkeypatch.setattr(python_tutor, "prepare_soon", IN_BACKGROUND)
    go = threading.Event()

    def slow(context):
        go.wait(20)
        return demo_provider.asia_practice(context)
    use(monkeypatch, DemoProvider({"asia_practice": slow}))
    s = send(c, anything(1)).json()
    assert s["preparing"] is True and s["practice_pending"] is True and s["history"][1]["feedback"]
    go.set()
    assert c.post("/practice").json()["practice_pending"] is False                                     # waits for the same one; it is not written twice
    stop = time.monotonic() + 20
    while c.get("/state").json()["preparing"] and time.monotonic() < stop:
        threading.Event().wait(0.02)
    assert sql("SELECT COUNT(*) FROM prepared") == [(2,)] and c.get("/state").json()["preparing"] is False


def test_the_lesson_is_about_the_skill_the_plan_starts_with(planned_ai, monkeypatch):
    """The first decision is made before there is a plan. A lesson chosen then must not stay when the plan changes the target."""
    def recursion_fails(context):
        out = demo_provider.asia_assess(context)
        if "Recursion" in out["observations"]:
            out["observations"]["Recursion"].update(result="gap")
        return out
    steps = demo_provider.DEFAULTS["asia_plan_write"]
    use(monkeypatch, DemoProvider({"asia_assess": recursion_fails, "asia_plan_write": lambda ctx: (
        lambda out: dict(out, steps=sorted(out["steps"], key=lambda s: s["skill"] != "Iteration and indexing")))(steps(ctx))}))
    s = entrance(client())
    assert s["why"]["skill_id"] == "py.iteration" and s["lesson"] is None and "lesson" not in s["why"]["detail"]


def test_a_renamed_copy_of_an_earlier_exercise_is_no_new_evidence(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    fake = use(monkeypatch, DemoProvider({"asia_practice": lambda ctx: dict(demo_provider.asia_practice(ctx), solution=anything(7)),
                                          "asia_practice_check": {"own": "", "repeats": True, "ok": True, "issues": []}}))
    c = client()
    before = numbers(send(c, ENTRANCE[0]).json())
    asked = [ctx for p, ctx in fake.calls if p == "asia_practice"]
    assert len(asked) == 2 and "other names" in asked[1]["issues"][0] and fake.calls[2][1]["recent_problems"]
    s = send(c, anything(1)).json()
    assert s["history"][1]["condition"] == "independent_repeat" and numbers(s) == before


@pytest.mark.parametrize("reply", [{"own": "", "ok": True}, {"ok": False, "issues": [{"issue": "x"}]}])
def test_a_useless_reply_from_the_exercise_check_does_not_stop_practice(ai, monkeypatch, reply):
    diagnostic(monkeypatch, 1)
    use(monkeypatch, DemoProvider({"asia_practice": lambda ctx: dict(demo_provider.asia_practice(ctx), solution=anything(7)), "asia_practice_check": reply}))
    s = send(client(), ENTRANCE[0]).json()
    assert s["practice_pending"] is False and s["prompt"]


def test_the_same_syntax_slip_again_is_taught(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    s = send(c, "def f(x) return 1").json()
    assert s["kind"] == "notation_drill" and s["lesson"] is None
    for n in range(4):
        s = send(c, "def f%d(x) return 1" % n).json()
        if s["kind"] == "notation_drill":
            break
    assert s["kind"] == "notation_drill" and s["lesson"]["skill"] == "Python syntax"


def test_not_knowing_after_a_hint_is_still_taught_and_not_for_ever(ai):
    c = client()
    skill = entrance(c)["why"]["skill_id"]
    s = send(c, wrong(1), assisted=True).json()
    taught_, asked = [], 0
    while s["why"]["skill_id"] != skill and asked < 4:
        s, asked = send(c, anything(60 + asked)).json(), asked + 1
    for _ in range(3):
        target = s["why"]["skill_id"]
        s = c.post("/answer", json={"turn": s["turn"], "plan": "", "code": "", "skip": True}).json()
        taught_.append(s["why"]["rule"] == "lesson" and s["why"]["skill_id"] == target and s["lesson"] is not None)
    assert taught_ == [True, True, False]


def test_fixing_a_drill_by_deleting_its_construct_is_not_called_right(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, "def f(x) return 1")
    send(c, "def g(x) return 1", plan="")
    s = c.post("/revise", json={"turn": 1, "code": "x = 1\n"}).json()
    assert s["history"][1]["beside"]["revisions"][0]["observations"]["Python syntax"]["result"] == "unknown"


def test_what_another_release_left_behind_is_not_attached_to_a_new_record(ai, monkeypatch):
    """A release without these tables resets only its own: old lessons, solutions and revisions stay under the same numbers."""
    use(monkeypatch, DemoProvider({"asia_practice": lambda ctx: dict(demo_provider.asia_practice(ctx), solution=anything(7))}))
    c, s = taught(monkeypatch)
    c.post("/revise", json={"turn": 0, "code": "x = 1"})
    kept = {t: sql("SELECT * FROM " + t) for t in ("prepared", "lessons", "revisions")}
    assert c.post("/reset", json={"turns": 4}).status_code == 200
    with python_tutor.core().transaction() as db:
        for t, rows in kept.items():
            for row in rows:
                db.execute("INSERT INTO %s VALUES (%s)" % (t, ",".join("?" * len(row))), tuple(row))
    monkeypatch.setattr(python_tutor, "start_plan", python_tutor.grade_diagnostic)                          # graded, next exercise not written
    s = entrance(c)
    assert s["turn"] == 4 and s["lesson"] is None and s["history"][0]["beside"]["revisions"] == []
    assert len(kept["lessons"]) == len(kept["prepared"]) == len(kept["revisions"]) == 1
    with python_tutor.core().connect() as db:
        rows = python_tutor.load(db)
        assert python_tutor.linked(db, "prepared", rows) == python_tutor.linked(db, "lessons", rows) == {}


def test_old_successes_do_not_finish_a_step_written_for_newer_gaps(planned_ai):
    c = client()
    s = entrance(c)
    for n in range(2):
        s = send(c, anything(n)).json()
    assert s["plan"]["plan"]["steps"][0]["done"] is True
    rows = [json.loads(b) for (b,) in sql("SELECT body FROM turns ORDER BY turn")]
    rows[-1]["observations"]["Types and conversion"] = {"result": "gap", "quote": "", "reason": ""}
    with python_tutor.core().connect() as db:
        plan = dict(python_tutor.stored_plan(db), through=len(rows), id=99)
        assert python_tutor.plan_steps(db, plan, rows)[0]["successes"] == 0
        assert python_tutor.plan_steps(db, dict(plan, through=len(rows) - 1), rows)[0]["successes"] == 1


def test_two_tries_at_once_are_both_kept(ai, monkeypatch):
    c, s = taught(monkeypatch)
    c.post("/lesson", json={"turn": 4, "step": "predict"})
    both = threading.Barrier(2, timeout=20)

    def slow(context):
        both.wait()
        return demo_provider.asia_lesson_grade(context)
    use(monkeypatch, DemoProvider({"asia_lesson_grade": slow}))
    tabs = [threading.Thread(target=lambda t=t: client().post("/lesson", json={"turn": 4, "step": "check", "text": t})) for t in ("one", "two")]
    for t in tabs:
        t.start()
    for t in tabs:
        t.join()
    lesson = c.get("/state").json()["lesson"]
    assert lesson["stage"] == "result" and {t["code"] for t in lesson["tries"]} == {"one", "two"}
