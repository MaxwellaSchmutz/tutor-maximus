"""The offline walkthrough (scripts/demo.py) as a regression test.

The full run happens once per module, on its own scratch directory, and each scenario's
end state is asserted here as well as inside the script. Everything is synthetic: the
learner is the script, the model is tutor.demo_provider.DemoProvider and the clock is
simulated. Nothing here says anything about real learning or real grading.
"""
import importlib.util
import json
import time
from pathlib import Path

import pytest

import asia_tutor

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("demo_script", ROOT / "scripts" / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


def patched():
    return time.time, asia_tutor.DB, asia_tutor.model, demo.config.EXAMPLE


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    before = patched()
    report = demo.run("all", root=tmp_path_factory.mktemp("demo"))
    assert patched() == before          # the clock and the Python tutor's globals are put back
    return report


def scenario(report, letter):
    return next(s for s in report["scenarios"] if s["scenario"] == letter)


def failed(body):
    return [a for a in body["assertions"] if not a["passed"]]


def names(body):
    return [a["name"] for a in body["assertions"]]


# --- the scenarios ------------------------------------------------------------------------------

@pytest.mark.parametrize("letter", list("ABCDE"))
def test_every_assertion_the_scenario_makes_about_the_application_holds(full, letter):
    body = scenario(full, letter)
    assert body["steps"] and len(body["assertions"]) >= 10 and "the scenario ran to its end" in names(body)
    assert failed(body) == []
    assert body["passed"] is True


def test_a_ends_with_the_gap_counted_the_helped_success_not_counted_and_the_unaided_one_counted(full):
    end = scenario(full, "A")["end_state"]
    overall = [(r["outcome"], r["condition"], r["weight"]) for r in end["ledger"] if r["dimension"] == "overall"]
    assert overall == [("gap", "independent_unfamiliar", 1.0), ("success", "assisted", 0.0), ("success", "independent_unfamiliar", 1.0)]
    first = {r["dimension"]: r["outcome"] for r in end["ledger"][:4]}
    assert first == {"overall": "gap", "conceptual": "success", "procedural": "success", "notation": "gap"}
    assert end["estimate"] == {"n_effective": 2, "successes": 1, "gaps": 1, "retention": "untested"}
    assert end["readiness"]["state"] == "not_ready" and "needs a second task family" in end["readiness"]["unmet"]
    assert "Let h: Q -> Q" in end["open_question"]
    steps = {s["action"]: s["key_response_fields"] for s in scenario(full, "A")["steps"]}
    told = steps["Submit the proof with the declaration left out"]
    assert told["diagnosis"] == "Reasoning shown; a required written step is missing." and told["phase"] == "diagnostic"
    # The missing part is named from the grader's notation verdict. The question is an ordinary proof statement, so
    # nothing in its wording could have supplied that (before, the demo's own prompt asked for the declaration).
    assert told["feedback"].startswith("Preserved: ") and "The reasoning is shown. What is missing is notation (variables declared with their domains" in told["feedback"]
    received = steps["Receive an assessment, to be done without help"]["question"]
    assert received == "Let f: R -> R be given by f(x) = 3x + 2. Decide whether f is injective, and prove your answer." and "domain" not in received
    hinted = steps["Ask for a hint, then resubmit with the declaration"]["hint"]
    assert hinted.startswith("Hint: keep every line of your reasoning.") and "notation" in hinted


def test_b_ends_with_a_parser_decided_gap_then_an_unaided_syntax_success(full):
    body = scenario(full, "B")
    end = body["end_state"]
    assert [row["what"] for row in end["python_syntax"]["counted"]] == ["Gap, independent attempt on a new task", "Success, independent attempt on a new task"]
    assert {f: v["n_effective"] for f, v in end["skills"].items()} == {"Algorithm": 1, "Python syntax": 2, "Types and conversion": 0,
                                                                     "Iteration and indexing": 0, "Object state": 0, "Recursion": 0}
    assert end["turns"] == 2 and all(v["range_text"].startswith("not enough evidence yet") for v in end["skills"].values())
    steps = {s["action"]: s["key_response_fields"] for s in body["steps"]}
    wrong = steps["Submit a sound plan and Python that does not parse"]
    assert wrong["observations"]["Python syntax"] == "gap" and wrong["graders"]["Python syntax"] == "deterministic"
    assert wrong["observations"]["Algorithm"] == "success" and wrong["diagnosis"] == "Plan is sound; the difficulty is Python syntax."
    drill = steps["The next exercise could not be generated; retry"]
    assert drill["observes"] == ["Python syntax"] and "Retry" in drill["first_try"] and "def_header" in drill["why"]
    assert steps["Send the first answer a second time"]["status"] == 409


def test_c_builds_skills_from_the_uploads_flags_what_is_wrong_and_keeps_evidence_through_a_rebuild(full):
    end = scenario(full, "C")["end_state"]
    assert end["skills"] == ["Compute the mean of a small sample", "Compute the median of a small sample", "Compute the variance of a small sample"]
    assert end["nodes"]["Range"] == "retired" and end["nodes"]["Summation notation"] == "missing_prerequisite"
    assert {status for label, status in end["nodes"].items() if label not in ("Range", "Summation notation")} == {"active"}
    assert end["open_issues"] == ["missing_prerequisite", "unsupported"]
    assert end["evidence"]["Compute the mean of a small sample"]["counted"] == ["independent, new task family"]
    # The unaided wrong answer in the starting-point check is counted as a gap, not filed as "not independent".
    assert end["evidence"]["Compute the variance of a small sample"] == {
        "counted": ["independent, new task family"], "not_counted": [],
        "range": "not enough evidence yet (1 independent observation; plausible range 1% to 84%)", "goal_loop": "unassessed"}
    assert end["course_id"].startswith("subject_") and "variance" in end["next"]
    seen = {s["action"]: s["key_response_fields"] for s in scenario(full, "C")["steps"]}
    assert "contradiction" in seen["Read the course map"]["issues"] and seen["Read the course map"]["cited_sources"] == ["week1-notes.md", "week2-notes.txt"]


def test_d_resumes_both_tutors_and_updates_retention_from_delayed_unaided_work(full):
    end = scenario(full, "D")["end_state"]
    math = end["math"]
    assert [row["what"].split(",")[0] for row in math["counted"]] == ["Gap", "Success", "Success", "Success"]
    assert [row["why"] for row in math["not_counted"]] == ["assisted: not independent evidence"]
    assert (math["retention"], math["review"]["interval_days"], math["goal_loop"], math["readiness"]["state"]) == ("demonstrated", 6, "retained", "retained")
    whens = [row["when"] for row in math["counted"]]
    assert whens[2] - whens[1] >= 86400 and whens[3] - whens[2] >= 3 * 86400       # the two delayed checks, on the simulated clock
    turns = end["python"]["turns"]
    assert turns[0]["chosen_as"] == "practice" and {t["chosen_as"] for t in turns[1:]} == {"delayed_review"}
    assert any(t["result"] == "success" and (t["retention"], t["interval_days"]) == ("demonstrated", 3) for t in turns[1:])
    lapse = next(t for t in turns if t["result"] == "gap")
    assert (lapse["skill"], lapse["result"], lapse["retention"], lapse["interval_days"]) == ("Object state", "gap", "gap_observed", 1)
    assert lapse["reason"].startswith("Checked from the code")
    assert end["python"]["skills"]["Object state"]["retention"] == "gap_observed"


def test_e_explains_why_what_counted_what_is_uncertain_and_readiness_for_both_tutors(full):
    body = scenario(full, "E")
    end = body["end_state"]
    assert end["math"]["why"]["rule"] in ("diagnostic", "practice", "delayed_review", "independent_check") and end["math"]["why"]["reason"]
    assert end["math"]["goal"]["state"] == "retained" and end["math"]["goal"]["unmet"] == []
    assert any("could not be graded with confidence" in line for line in end["math"]["uncertain_goal"])
    assert end["python"]["why"]["rule"] == "delayed_review" and end["python"]["not_ready"]["state"] == "not_ready"
    assert "latest counted outcome is a gap" in end["python"]["not_ready"]["unmet"]
    for app in ("math", "python"):
        base = end[app]["baseline"]
        assert base["insufficient_data"] == (base["n"] < base["min_scored"])
    steps = {s["action"]: s["key_response_fields"] for s in body["steps"]}
    assert steps["Math: ask again during an unaided assessment; the answer cannot be graded with confidence"]["during"] == {"sealed": True}


# --- the report and the command line ----------------------------------------------------------------

def test_the_report_says_it_is_scripted_simulated_and_no_evidence_of_learning(full):
    assert full["simulated_time"] is True and full["evidence_of_learning"] is False and "scripted fake" in full["provider"]
    assert full["transcript"][0] == demo.NOTICE and "nothing here is evidence of real learning" in demo.NOTICE
    assert [s["scenario"] for s in full["scenarios"]] == list("ABCDE") and full["requested"] == list(demo.ORDER)
    assert all(s["simulated_time"] is True and s["evidence_of_learning"] is False for s in full["scenarios"])
    hours = [j["hours"] for j in full["clock"]["jumps"]]
    assert 25 in hours and 73 in hours and all(h > 0 for h in hours)
    assert sum(line.strip().startswith("~ simulated +") for line in full["transcript"]) == len(hours)      # every jump is printed
    assert full["clock"]["start"] == demo.START and time.time() < demo.START                                # and the real clock is back
    assert json.loads(json.dumps(full))["scenarios"][0]["steps"]


def test_the_two_tutors_stayed_in_their_own_files_and_the_real_data_was_not_touched(full):
    assert len(full["isolation"]) == 4 and [c for c in full["isolation"] if not c["passed"]] == []


def test_the_demo_never_imports_the_supplied_math290_history(tmp_path):
    """On the owner's machine example/ holds a private transcript; opening the Math 290 thread in a demo must not copy it."""
    before = patched()
    with demo.World(tmp_path / "world", lambda text: None) as w:
        assert tmp_path in demo.config.EXAMPLE.parents and not demo.config.EXAMPLE.exists()
        w.post(demo.MATH + "/chat-session/initialize", {"event_id": "open-1"})
        store = w.app.state.store
        assert store.rows("SELECT 1 FROM chat_imports") == [] and store.rows("SELECT 1 FROM chat_messages WHERE kind LIKE 'imported%'") == []
    assert patched() == before


def test_c_also_runs_alone_from_an_empty_workspace(tmp_path):
    report = demo.run("C", root=tmp_path)
    assert [s["scenario"] for s in report["scenarios"]] == ["C"] and failed(report["scenarios"][0]) == [] and report["passed"] is True
    assert (tmp_path / "math" / "workspace.sqlite3").is_file()         # a caller's directory is left in place


def test_main_prints_the_transcript_writes_the_report_and_exits_zero_when_everything_holds(tmp_path, capsys):
    out = tmp_path / "report.json"
    assert demo.main(["--scenario", "B", "--json", str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith(demo.NOTICE) and "~ simulated +" in printed and "Scenario B: passed" in printed
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["passed"] is True and saved["requested"] == ["B"] and saved["data"] == "temporary directory, deleted"
    assert [s["scenario"] for s in saved["scenarios"]] == ["B"]


def test_a_failed_assertion_or_a_step_that_cannot_continue_gives_exit_code_one(monkeypatch, capsys):
    monkeypatch.setitem(demo.SCENARIOS, "B", ("A check that is false", lambda w, r: r.check("deliberately false", False, "nothing"), ()))
    assert demo.main(["--scenario", "B"]) == 1
    assert "[FAILED] deliberately false" in capsys.readouterr().out

    def stops(w, r):
        raise demo.DemoError("the step did not get its response")
    monkeypatch.setitem(demo.SCENARIOS, "B", ("A step that stops", stops, ()))
    monkeypatch.setitem(demo.SCENARIOS, "D", ("Continues B", lambda w, r: r.check("never reached", True), ("B",)))
    report = demo.run("D")
    first, second = report["scenarios"]
    assert report["passed"] is False and first["requested"] is False and second["requested"] is True
    assert [(a["name"], a["passed"]) for a in first["assertions"]] == [("the scenario ran to its end", False)]
    assert "DemoError" in first["assertions"][0]["got"]
    assert [(a["name"], a["passed"]) for a in second["assertions"]] == [("the scenarios this one continues ran to their end: B", False)]


def test_an_unknown_scenario_and_the_real_data_folder_are_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        demo.run("Z", root=tmp_path)
    before = patched()
    monkeypatch.setattr(demo.config, "DATA", demo.REAL.resolve())
    with pytest.raises(RuntimeError, match="must not use the real data folder"):
        demo.run("B", root=tmp_path)
    assert patched() == before and not (tmp_path / "math").exists()
