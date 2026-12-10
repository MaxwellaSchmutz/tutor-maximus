"""The Python tutor on the shared core: deterministic syntax, weighted evidence, selection, recovery.

Every test runs on its own scratch database with tutor.demo_provider.DemoProvider; no network, no real data.
"""
import json
import sqlite3
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import asia_tutor
from tutor import demo_provider
from tutor.course_python import FACTORS, IDS, TASKS
from tutor.demo_provider import DemoProvider

T0 = 1_800_000_000.0
PLAN = "Go through the input once, convert what is needed and build the result step by step."
ENTRANCE = (
    "def total_minutes(entries):\n    total = 0\n    for e in entries:\n        if int(e) >= 10:\n            total += int(e)\n    return total\n",
    "def bright_positions(rows):\n    out = []\n    for y, row in enumerate(rows):\n        for x, v in enumerate(row):\n            if v > 200:\n                out.append((x, y))\n    return out\n",
    "class Tally:\n    def __init__(self):\n        self.count = 0\n    def add(self, text):\n        self.count += int(text)\n        return self.count\n",
    "def leaf_count(tree):\n    if isinstance(tree, int):\n        return 1\n    return sum(leaf_count(t) for t in tree)\n",
)
BROKEN = "def f(x) return 1"


def anything(n, tail=""):
    """Valid Python, different for every n, that contains a loop, instance state, a conversion and a self-call."""
    return (f"class Box{n}:\n    def __init__(self):\n        self.items = []\n    def fill(self, values):\n        for v in values:\n"
            f"            self.items.append(int(v))\n        return self.items\n"
            f"def walk{n}(tree):\n    return 1 if isinstance(tree, int) else sum(walk{n}(t) for t in tree)\n{tail}")


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(time, "time", c)
    return c


@pytest.fixture
def ai(tmp_path, monkeypatch):
    """A fresh database file and a fake provider; returns the provider (swap it with use())."""
    path = tmp_path / "asia" / "asia_tutor.sqlite3"
    path.parent.mkdir()
    monkeypatch.setattr(asia_tutor, "DB", path)
    provider = DemoProvider()
    monkeypatch.setattr(asia_tutor, "model", provider)
    return provider


def use(monkeypatch, provider):
    monkeypatch.setattr(asia_tutor, "model", provider)
    return provider


def client():
    return TestClient(asia_tutor.app)


def send(c, code, plan=PLAN, **extra):
    return c.post("/answer", json={"turn": c.get("/state").json()["turn"], "plan": plan, "code": code, **extra})


def entrance(c, upto=len(TASKS)):
    for n in range(c.get("/state").json()["entrance_done"], upto):
        assert send(c, ENTRANCE[n]).status_code == 200
    return c.get("/state").json()


def sql(query, args=()):
    with closing(sqlite3.connect(asia_tutor.DB)) as c:
        return c.execute(query, args).fetchall()


def purposes(provider):
    return [p for p, _ in provider.calls]


def numbers(state):
    return {f: (v["mean"], v["lo"], v["hi"], v["n_effective"]) for f, v in state["skills"].items()}


def card(c, skill_id):
    return next(k for k in c.get("/explain").json()["skills"] if k["skill_id"] == skill_id)


# (a) concept right, syntax wrong

def test_sound_plan_with_a_broken_def_header_is_a_syntax_gap_whatever_the_model_claims(ai, monkeypatch, clock):
    def claims_syntax_is_fine(context):
        out = demo_provider.asia_assess(context)
        out["observations"]["Python syntax"] = {"result": "success", "quote": "a quote that is not in the answer", "reason": "Looks fine."}
        return out
    fake = use(monkeypatch, DemoProvider({"asia_assess": claims_syntax_is_fine}))
    c = client()
    r = send(c, BROKEN)
    assert r.status_code == 200, r.text
    s = r.json()
    row = s["history"][0]
    assert row["observations"]["Algorithm"]["result"] == "success"
    assert row["observations"]["Python syntax"]["result"] == "gap" and row["observations"]["Python syntax"]["reason"].startswith("Line 1:")
    assert row["grader"]["Python syntax"] == "deterministic" and row["grader"]["Algorithm"] == "ai_single"
    assert row["diagnosis"] == [{"code": "notation_not_concept", "text": "Plan is sound; the difficulty is Python syntax."}]
    assert row["gap"] == {"factor": "Python syntax", "skill_id": "py.syntax", "syntax_tag": "def_header", "line": 1}
    # the next exercise drills the construct and observes syntax only
    assert (s["kind"], s["why"]["rule"], s["why"]["skill_id"], s["why"]["detail"]["tag"]) == ("notation_drill", "notation_drill", "py.syntax", "def_header")
    assert s["factors"] == ["Python syntax"] and s["title"] == "Syntax drill · Python syntax" and s["prompt"].strip()
    assert row["why"]["kind"] == "notation_drill" and row["why"]["selector_version"] and "alternatives" in row["why"]
    drill = [ctx for p, ctx in fake.calls if p == "asia_practice"]
    assert len(drill) == 1 and drill[0]["tag"] == "def_header" and "colon" in drill[0]["construct"]
    stored = {r[0]: r[1:] for r in sql("SELECT skill_id,outcome,grader,detail,family,level,condition,created FROM lm_observations")}
    assert stored["py.syntax"][:2] == ("gap", "deterministic") and json.loads(stored["py.syntax"][2]) == {"syntax_tag": "def_header", "line": 1}
    assert stored["py.algorithm"][:2] == ("success", "ai_single")
    assert {v[3:] for v in stored.values()} == {("task:0", "entrance", "independent_unfamiliar", T0)}
    # the drill, answered correctly, is one counted syntax success; then the entrance assessment resumes
    after = send(c, "def area(w, h):\n    return w * h\n", plan="")
    assert after.status_code == 200, after.text
    s = after.json()
    assert list(s["history"][1]["observations"]) == ["Python syntax"] and s["history"][1]["observations"]["Python syntax"]["result"] == "success"
    assert s["history"][1]["task_id"] == "practice:1" and s["skills"]["Python syntax"]["n_effective"] == 2
    assert (s["kind"], s["entrance_done"], s["title"], s["task_id"]) == ("entrance", 1, TASKS[1][0], "task:1")


def test_a_quote_that_is_not_in_the_answer_downgrades_that_factor_instead_of_failing_the_request(ai, monkeypatch):
    def mangled(context):
        out = demo_provider.asia_assess(context)
        out["observations"]["Types and conversion"] = {"result": "success", "quote": "int(entry) was never written", "reason": "Converted."}
        out["observations"]["Python syntax"] = {"result": "gap", "quote": "", "reason": "The model disagrees with the parser."}
        return out
    use(monkeypatch, DemoProvider({"asia_assess": mangled}))
    r = send(client(), ENTRANCE[0])
    assert r.status_code == 200, r.text
    obs = r.json()["history"][0]["observations"]
    assert obs["Types and conversion"] == {"result": "unknown", "quote": "", "reason": "evidence quote not found"}
    assert obs["Python syntax"]["result"] == "success"                 # code that parses: the parser decides, not the model
    assert obs["Algorithm"]["result"] == "success" and r.json()["skills"]["Types and conversion"]["n_effective"] == 0
    assert r.json()["skills"]["Algorithm"]["n_effective"] == 1


def test_no_python_leaves_syntax_and_the_code_only_skills_unassessed(ai):
    r = send(client(), "", plan="Convert each entry, keep the ones that are at least ten and add them.")
    assert r.status_code == 200, r.text
    obs = r.json()["history"][0]["observations"]
    assert obs["Python syntax"] == {"result": "unknown", "quote": "", "reason": "No Python submitted."}
    assert obs["Algorithm"]["result"] == "success" and obs["Iteration and indexing"]["result"] == "unknown"
    assert client().post("/answer", json={"turn": 1, "plan": "  ", "code": ""}).status_code == 422


def test_the_syntax_tree_vetoes_a_claimed_success_the_code_does_not_contain(ai):
    c = client()
    assert send(c, ENTRANCE[0]).status_code == 200
    no_loop = send(c, "def bright_positions(rows):\n    return [(1, 0)]\n").json()["history"][1]
    assert no_loop["observations"]["Iteration and indexing"]["result"] == "unknown"
    assert no_loop["grader"]["Iteration and indexing"] == "deterministic"
    no_state = send(c, "class Tally:\n    def add(self, text):\n        return int(text)\n").json()["history"][2]
    assert no_state["observations"]["Object state"]["result"] == "gap" and "Checked from the code" in no_state["observations"]["Object state"]["reason"]
    assert no_state["observations"]["Types and conversion"]["result"] == "success"
    s = send(c, "def leaf_count(tree):\n    total = 0\n    for t in tree:\n        total += 1\n    return total\n").json()
    iterative = s["history"][3]
    assert iterative["observations"]["Recursion"]["result"] == "gap" and iterative["grader"]["Recursion"] == "deterministic"
    assert iterative["observations"]["Iteration and indexing"]["result"] == "success"
    assert (s["skills"]["Recursion"]["mean"], s["skills"]["Recursion"]["n_effective"]) == (pytest.approx(1 / 3), 1)
    assert sql("SELECT grader FROM lm_observations WHERE skill_id='py.recursion'") == [("deterministic",)]


# (d) help is recorded and never counted

def test_a_ticked_help_box_changes_no_estimate_and_asks_for_an_unaided_check_on_the_same_skill(ai):
    c = client()
    before = c.get("/state").json()
    r = send(c, ENTRANCE[0], assisted=True)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["history"][0]["condition"] == "assisted" and s["history"][0]["observations"]["Types and conversion"]["result"] == "success"
    assert numbers(s) == numbers(before) and all(v["n_effective"] == 0 for v in s["skills"].values())
    assert s["skills"]["Types and conversion"]["not_counted"] == 1
    types = card(c, "py.types")
    assert types["counted"] == [] and [x["why"] for x in types["not_counted"]] == ["assisted: not independent evidence"]
    assert (s["kind"], s["why"]["skill_id"], s["title"]) == ("independent_check", "py.types", "Independent check · Types and conversion")
    assert s["factors"] == ["Types and conversion", "Algorithm", "Python syntax"] and s["entrance_done"] == 1
    # help again on the recheck: still nothing counted, and the tutor moves on instead of asking a third time
    again = send(c, anything(1), assisted=True).json()
    assert numbers(again) == numbers(before) and (again["kind"], again["task_id"]) == ("entrance", "task:1")
    assert again["history"][1]["why"]["detail"]["task_id"] == "task:1"


def test_an_unaided_recheck_after_help_is_the_first_counted_observation(ai):
    c = client()
    send(c, ENTRANCE[0], assisted=True)
    s = send(c, anything(1)).json()
    assert s["history"][1]["condition"] == "independent_unfamiliar" and s["history"][1]["task_id"] == "practice:1"
    assert s["skills"]["Types and conversion"]["n_effective"] == 1 and s["skills"]["Iteration and indexing"]["n_effective"] == 0
    types = card(c, "py.types")
    assert [x["why"] for x in types["counted"]] == ["independent, new task family"] and len(types["not_counted"]) == 1


def test_a_server_recorded_hint_makes_the_turn_assisted_whatever_the_checkbox_says(ai):
    c = client()
    before = c.get("/state").json()
    h = c.post("/hint", json={"turn": 0, "plan": PLAN, "code": BROKEN})
    assert h.status_code == 200, h.text
    assert h.json()["assisted"] is True and "Line 1" in h.json()["hint"] and h.json()["hints"] == [h.json()["hint"]]
    assert purposes(ai) == ["asia_hint"]
    held = c.get("/state").json()
    assert held["hints"] == [h.json()["hint"]] and held["turn"] == 0 and held["draft"]["code"] == BROKEN
    s = send(c, ENTRANCE[0], assisted=False).json()
    row = s["history"][0]
    assert (row["assisted"], row["hinted"], row["condition"]) == (True, True, "assisted")
    assert numbers(s) == numbers(before) and s["kind"] == "independent_check" and s["hints"] == []
    assert {r[0] for r in sql("SELECT condition FROM lm_observations")} == {"assisted"}
    assert c.post("/hint", json={"turn": 0, "plan": "", "code": ""}).status_code == 409      # a hint for a turn already submitted


def test_homework_mode_is_recorded_and_never_counted(ai):
    c = client()
    s = send(c, ENTRANCE[0], mode="homework").json()
    assert (s["history"][0]["mode"], s["history"][0]["condition"]) == ("homework", "homework")
    assert all(v["n_effective"] == 0 for v in s["skills"].values())
    assert [x["why"] for x in card(c, "py.algorithm")["not_counted"]] == ["homework: not independent evidence"]
    assert client().post("/answer", json={"turn": 1, "plan": "p", "code": "", "mode": "open-book"}).status_code == 422


# (e) repeats

def test_replaying_a_turn_is_refused_and_a_resubmitted_answer_is_never_counted(ai):
    c = client()
    body = {"turn": 0, "plan": PLAN, "code": ENTRANCE[0]}
    assert c.post("/answer", json=body).status_code == 200
    replay = c.post("/answer", json=body)
    assert replay.status_code == 409 and sql("SELECT COUNT(*) FROM turns") == [(1,)]
    assert sql("SELECT COUNT(*) FROM lm_observations") == [(4,)] and purposes(ai).count("asia_assess") == 1
    first = c.get("/state").json()
    # the same Python pasted into the next exercise is a repeat, not new evidence
    s = send(c, ENTRANCE[0]).json()
    assert s["turn"] == 2 and s["history"][1]["condition"] == "independent_repeat"
    assert numbers(s) == numbers(first)
    assert [x["why"] for x in card(c, "py.iteration")["not_counted"]] == ["independent_repeat: not independent evidence"]
    assert s["skills"]["Iteration and indexing"]["n_effective"] == 1 and s["skills"]["Iteration and indexing"]["not_counted"] == 1


# (h) sparse evidence

def test_a_fresh_database_shows_not_enough_evidence_for_every_skill_and_one_observation_is_thin(ai):
    c = client()
    s = c.get("/state").json()
    assert list(s["skills"]) == list(FACTORS) and s["turn"] == 0 and s["entrance"] == len(TASKS) and s["calibrated"] is False
    for v in s["skills"].values():
        assert v["range_text"].startswith("not enough evidence yet") and "%" not in v["range_text"]
        assert (v["evidence"], v["observations"], v["n_effective"], v["mean"], v["retention"]) == ("none", 0, 0, 0.5, "untested")
        assert (v["lo"], v["hi"]) == (pytest.approx(0.025), pytest.approx(0.975)) and v["readiness"]["state"] == "unassessed"
    assert (s["kind"], s["title"], s["prompt"], s["why"]["rule"]) == ("entrance", TASKS[0][0], TASKS[0][1], "entrance")
    s = send(c, ENTRANCE[0]).json()
    one = s["skills"]["Algorithm"]
    assert (one["evidence"], one["n_effective"], one["observations"], one["stability"]) == ("thin", 1, 1, "insufficient")
    assert one["range_text"].startswith("not enough evidence yet (1 independent observation") and one["readiness"]["state"] == "not_ready"
    assert one["mean"] == pytest.approx(2 / 3) and s["skills"]["Recursion"]["evidence"] == "none"


def test_the_page_shows_ranges_and_keeps_relative_urls(ai):
    html = client().get("/").text
    assert "Observed independent success (self-reported assistance, AI-graded)" in html
    assert "% estimated success" not in html and "v.range_text" in html and "s.entrance" in html and "s.turn<4" not in html
    for name in ("state", "answer", "draft", "hint", "practice"):
        assert f"'{name}'" in html and f"'/{name}'" not in html          # Caddy strips the /asia/ prefix: URLs stay relative
    assert 'id="mode"' in html and 'id="hint"' in html and "Why this exercise?" in html and "Recheck due now" in html


# (i) interruption

def test_a_new_client_on_the_same_database_resumes_the_same_turn_prompt_and_server_draft(ai, monkeypatch):
    c = client()
    assert send(c, ENTRANCE[0]).status_code == 200
    draft = {"turn": 1, "plan": "half a plan", "code": "def bright_positions(rows):\n    out = [", "assisted": False, "mode": "independent"}
    assert c.post("/draft", json=draft).json() == {"turn": 1, "saved": True}
    assert c.post("/draft", json=dict(draft, plan="half a plan, then more")).status_code == 200      # an upsert, not a second row
    before = c.get("/state").json()
    monkeypatch.setattr(asia_tutor, "_cores", {})                     # a restarted process has no cached handle
    resumed = client().get("/state").json()
    assert (resumed["turn"], resumed["title"], resumed["prompt"], resumed["factors"]) == (1, TASKS[1][0], TASKS[1][1], before["factors"])
    assert resumed["draft"] == {k: v for k, v in dict(draft, plan="half a plan, then more").items() if k != "turn"} and resumed["mode"] == "independent"
    assert resumed["history"] == before["history"] and numbers(resumed) == numbers(before)
    assert sql("SELECT COUNT(*) FROM drafts WHERE turn=1") == [(1,)] and sql("SELECT COUNT(*) FROM lm_observations") == [(4,)]
    assert client().post("/draft", json=dict(draft, turn=0)).status_code == 409
    done = send(client(), ENTRANCE[1]).json()
    assert done["turn"] == 2 and done["draft"] is None


# (j) delayed assessment, simulated time only

def test_after_a_simulated_day_the_selection_is_a_delayed_review_and_retention_follows_the_result(ai, clock):
    c = client()
    s = entrance(c)
    assert (s["kind"], s["why"]["rule"], s["why"]["skill_id"]) == ("practice", "practice", "py.object_state")
    assert s["due"] == [] and s["next_due"]["due"] == T0 + 86400 and s["recommended"]["kind"] != "delayed_review"
    assert all(v["retention"] == "untested" and v["review"]["interval_days"] == 1 for v in s["skills"].values())
    clock.now = T0 + 25 * 3600                                         # simulated +25 h
    later = c.get("/state").json()
    assert (later["turn"], later["prompt"]) == (s["turn"], s["prompt"])   # the exercise already set is not swapped on read
    assert len(later["due"]) == 6 and later["recommended"]["kind"] == "delayed_review"
    passed = send(c, anything(4)).json()
    state = passed["skills"]["Object state"]
    assert (state["retention"], state["review"]["interval_days"], state["review"]["due"]) == ("demonstrated", 3, clock.now + 3 * 86400)
    assert passed["skills"]["Types and conversion"]["retention"] == "untested"
    assert (passed["kind"], passed["why"]["rule"], passed["why"]["skill_id"]) == ("delayed_review", "delayed_review", "py.types")
    assert passed["title"] == "Delayed check · Types and conversion" and passed["why"]["inputs"]["interval_days"] == 1
    failed = send(c, anything(5, "# bad\n")).json()
    assert failed["history"][5]["observations"]["Types and conversion"]["result"] == "gap"
    types = failed["skills"]["Types and conversion"]
    assert (types["retention"], types["review"]["interval_days"], types["readiness"]["state"]) == ("gap_observed", 1, "not_ready")
    assert failed["skills"]["Algorithm"]["retention"] == "demonstrated" and failed["kind"] == "delayed_review"


# (k) provider failure

def test_a_failed_review_saves_nothing_but_the_draft(ai, monkeypatch):
    c = client()
    for provider in (DemoProvider(fail={"asia_assess"}), DemoProvider({"asia_assess": {"observations": {}, "feedback": "x"}}),
                     DemoProvider({"asia_assess": lambda ctx: dict(demo_provider.asia_assess(ctx), feedback="  ")})):
        use(monkeypatch, provider)
        r = c.post("/answer", json={"turn": 0, "plan": PLAN, "code": ENTRANCE[0], "mode": "hints"})
        assert r.status_code == 503 and "Retry" in r.json()["detail"]
        assert sql("SELECT COUNT(*) FROM turns") == [(0,)] and sql("SELECT COUNT(*) FROM lm_observations") == [(0,)]
        s = c.get("/state").json()
        assert s["turn"] == 0 and s["history"] == [] and s["draft"] == {"plan": PLAN, "code": ENTRANCE[0], "assisted": False, "mode": "hints"}
    use(monkeypatch, DemoProvider())
    assert send(c, ENTRANCE[0]).status_code == 200                      # the same turn can still be submitted


def test_a_failed_practice_keeps_the_graded_turn_and_the_retry_does_not_grade_again(ai, monkeypatch):
    fake = use(monkeypatch, DemoProvider(fail={"asia_practice"}))
    c = client()
    r = send(c, BROKEN)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["practice_pending"] is True and s["turn"] == 1 and s["prompt"] == "" and s["factors"] == []
    assert s["history"][0]["practice"] is None and s["history"][0]["observations"]["Python syntax"]["result"] == "gap"
    assert sql("SELECT COUNT(*) FROM turns") == [(1,)] and sql("SELECT COUNT(*) FROM lm_observations") == [(4,)]
    assert c.post("/answer", json={"turn": 1, "plan": PLAN, "code": "x = 1\n"}).status_code == 409    # nothing to answer yet
    assert c.post("/practice").status_code == 503 and c.get("/state").json()["practice_pending"] is True
    fake.fail.clear()
    ready = c.post("/practice")
    assert ready.status_code == 200, ready.text
    s = ready.json()
    assert (s["practice_pending"], s["kind"], s["factors"], s["turn"]) == (False, "notation_drill", ["Python syntax"], 1) and s["prompt"].strip()
    assert s["why"]["detail"]["tag"] == "def_header"
    assert purposes(fake).count("asia_assess") == 1 and purposes(fake).count("asia_practice") == 3
    assert c.post("/practice").json()["prompt"] == s["prompt"] and purposes(fake).count("asia_practice") == 3     # idempotent
    assert sql("SELECT COUNT(*) FROM turns") == [(1,)] and sql("SELECT COUNT(*) FROM lm_observations") == [(4,)]


def test_read_routes_never_call_the_provider(ai, monkeypatch):
    c = client()
    entrance(c, 2)
    silent = use(monkeypatch, DemoProvider(fail={"*"}))
    assert [c.get(path).status_code for path in ("/", "/state", "/explain", "/graph")] == [200] * 4
    assert silent.calls == []


# explanation and graph

def test_explain_and_graph_come_from_the_shared_core(ai):
    c = client()
    entrance(c, 1)
    out = c.get("/explain").json()
    assert out["sealed"] is False and out["calibrated"] is False and out["disclaimer"] and out["assumptions"]
    assert [k["skill_id"] for k in out["skills"]] == list(IDS)
    assert out["why_this_question"]["rule"] == "entrance" and out["why_this_question"]["label"] == "Iteration and indexing"
    assert out["baseline"]["insufficient_data"] is True and out["baseline"]["scores"] is None
    algorithm = out["skills"][0]
    assert [x["why"] for x in algorithm["counted"]] == ["independent, new task family"] and algorithm["readiness"]["unmet"]
    assert any("AI grading" in line for line in algorithm["uncertain"]) and any("Retention is untested" in line for line in algorithm["uncertain"])
    assert out["skills"][5]["readiness"]["state"] == "unassessed"
    text = json.dumps(out)
    assert PLAN not in text and "total_minutes(entries)" not in text and "Shown in the submitted work" not in text    # no answer, quote or grader reason
    g = c.get("/graph").json()
    assert [n["id"] for n in g["nodes"]] == list(IDS) and g["course_id"] == "python"
    assert {(e["src"], e["dst"]) for e in g["edges"] if e["kind"] == "prerequisite"} == {
        ("py.recursion", "py.iteration"), ("py.object_state", "py.types"), ("py.iteration", "py.types")}


# exam mode

def test_exam_mode_stores_feedback_and_withholds_it_until_the_next_turn(ai):
    c = client()
    r = send(c, ENTRANCE[0], mode="exam")
    assert r.status_code == 200, r.text
    for s in (r.json(), c.get("/state").json()):
        held = s["history"][0]
        assert held["withheld"] is True and held["feedback"] == "" and held["observations"] == {} and held["diagnosis"] is None
        assert held["plan"] == PLAN and held["code"] == ENTRANCE[0] and held["mode"] == "exam"
    assert c.get("/explain").json() == {"sealed": True}
    saved = json.loads(sql("SELECT body FROM turns WHERE turn=0")[0][0])
    assert saved["feedback"].strip() and saved["observations"]["Algorithm"]["result"] == "success" and "withheld" not in saved
    s = send(c, ENTRANCE[1]).json()
    assert "withheld" not in s["history"][0] and s["history"][0]["feedback"] == saved["feedback"]
    assert s["history"][0]["observations"] == saved["observations"] and c.get("/explain").json()["sealed"] is False


# rows written before this version

def old_posterior(rows):
    """The estimate asia_tutor.py computed before the shared core, kept here as the reference."""
    counts = {f: [1, 1] for f in FACTORS}
    for row in rows:
        if row["assisted"]:
            continue
        for f, o in row["observations"].items():
            if o["result"] in ("success", "gap"):
                counts[f][int(o["result"] == "gap")] += 1
    return {f: {"mean": a / (a + b), "observations": a + b - 2} for f, (a, b) in counts.items()}


def legacy_rows():
    def o(result, reason="Synthetic legacy reason."):
        return {"result": result, "quote": "" if result == "unknown" else "synthetic", "reason": reason}

    def row(n, assisted, observations, practice=None, error=None):
        body = dict(problem=TASKS[n][1] if n < 4 else "Synthetic legacy practice task.", plan="synthetic plan %d" % n, code="synthetic = %d" % n,
                    assisted=assisted, observations=observations, feedback="Synthetic legacy feedback.", parser_error=error)
        if practice:
            body["practice"] = practice
        return body
    return [
        row(0, False, {"Algorithm": o("success"), "Python syntax": o("gap", "Line 1: expected ':'"), "Types and conversion": o("success"),
                       "Iteration and indexing": o("gap")}, error="Line 1: expected ':'"),
        row(1, True, {"Algorithm": o("success"), "Python syntax": o("success"), "Iteration and indexing": o("success")}),
        row(2, False, {"Algorithm": o("gap"), "Python syntax": o("success"), "Types and conversion": o("unknown"), "Object state": o("success")}),
        row(3, False, {"Algorithm": o("success"), "Python syntax": o("success"), "Iteration and indexing": o("success"), "Recursion": o("gap")},
            practice=["Practice · Recursion", "Synthetic: write depth(tree).", ["Recursion", "Algorithm", "Python syntax"]]),
        row(4, False, {"Recursion": o("success"), "Algorithm": o("success"), "Python syntax": o("unknown", "No Python submitted.")},
            practice=["Practice · Object state", "Synthetic: define a Counter.", ["Object state", "Algorithm", "Python syntax"]]),
    ]


def test_legacy_rows_without_new_keys_load_and_backfill_to_the_same_estimates(ai, monkeypatch, clock):
    rows = legacy_rows()
    with closing(sqlite3.connect(asia_tutor.DB)) as c, c:              # the table exactly as the previous version created it
        c.execute("CREATE TABLE IF NOT EXISTS turns (turn INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        c.executemany("INSERT INTO turns VALUES (?,?)", [(n, json.dumps(row)) for n, row in enumerate(rows)])
    c = client()
    s = c.get("/state").json()
    expected = old_posterior(rows)
    assert {f: v["observations"] for f, v in s["skills"].items()} == {f: v["observations"] for f, v in expected.items()}
    for f, v in expected.items():
        assert s["skills"][f]["mean"] == pytest.approx(v["mean"], abs=1e-6)
    assert (s["turn"], s["title"], s["prompt"], s["factors"]) == (5, "Practice · Object state", "Synthetic: define a Counter.", ["Object state", "Algorithm", "Python syntax"])
    assert s["practice_pending"] is False and s["why"]["rule"] == "legacy" and s["entrance_done"] == 4
    assert [{k: v for k, v in r.items() if k != "turn"} for r in s["history"]] == rows      # old bodies are returned as they were stored
    assert [json.loads(r[0]) for r in sql("SELECT body FROM turns ORDER BY turn")] == rows  # and are not rewritten
    stored = sql("SELECT source_id,skill_id,family,condition,level,grader,rubric_version,created FROM lm_observations ORDER BY rowid")
    assert len(stored) == sum(len(r["observations"]) for r in rows) and {r[7] for r in stored} == {None}
    assert {(r[0], r[2], r[4]) for r in stored} == {("0", "task:0", "entrance"), ("1", "task:1", "entrance"), ("2", "task:2", "entrance"),
                                                    ("3", "task:3", "entrance"), ("4", "practice:4", "standard")}
    assert {r[3] for r in stored if r[0] == "1"} == {"assisted"} and {r[6] for r in stored} == {"asia-1"}
    assert {(r[0], r[5]) for r in stored if r[1] == "py.syntax"} == {("0", "deterministic"), ("1", "ai_single"), ("2", "ai_single"),
                                                                     ("3", "ai_single"), ("4", "deterministic")}
    assert sql("SELECT COUNT(*) FROM core_meta WHERE key='asia_backfill_v1'") == [(1,)]
    monkeypatch.setattr(asia_tutor, "_cores", {})                      # a second start changes nothing
    assert client().get("/state").json()["skills"] == s["skills"] and len(sql("SELECT 1 FROM lm_observations")) == len(stored)
    assert c.get("/explain").status_code == 200
    after = send(c, ENTRANCE[2])                                        # a new turn on top of old rows
    assert after.status_code == 200, after.text
    assert after.json()["turn"] == 6 and after.json()["history"][5]["task_id"] == "practice:5"
    assert sql("SELECT DISTINCT created FROM lm_observations WHERE source_id='5'") == [(T0,)]
    assert after.json()["skills"]["Object state"]["observations"] == expected["Object state"]["observations"] + 1


def test_the_stored_prior_is_the_estimate_a_replay_makes_before_each_observation(ai, clock):
    from tutor import learner_model, ledger
    c = client()
    for n in range(3):
        clock.now = T0 + 60 * n
        assert send(c, ENTRANCE[n] if n != 1 else ENTRANCE[1] + "# bad\n").status_code == 200
    rows = ledger.observations(asia_tutor.core(), "python", "py.algorithm")
    assert [r.outcome for r in rows] == ["success"] * 3 and [r.source_id for r in rows] == ["0", "1", "2"]
    for index, row in enumerate(rows):
        replayed = learner_model.estimate(rows[:index], row.created)
        assert (row.prior["mean"], row.prior["n_effective"]) == (replayed["mean"], replayed["n_effective"]) and row.prior["n_effective"] == index
    iteration = ledger.observations(asia_tutor.core(), "python", "py.iteration")
    assert [r.outcome for r in iteration] == ["success", "gap"] and iteration[1].prior["mean"] == pytest.approx(2 / 3)
