"""The Python tutor on the shared core: deterministic syntax, weighted evidence, selection, recovery.

Every test runs on its own scratch database with tutor.demo_provider.DemoProvider; no network, no real data.
"""
import json
import sqlite3
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import python_tutor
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
    "def average_plays(lines):\n    plays = []\n    for line in lines:\n        part = line.split(',')[1]\n        if part.isdigit():\n            plays.append(int(part))\n    return sum(plays) / len(plays) if plays else 0.0\n",
    "def count_by_site(links):\n    counts = {}\n    for link in links:\n        if '/' in link:\n            site = link.split('/')[0]\n            counts[site] = counts.get(site, 0) + 1\n    return counts\n",
    "def change_pixels(rows, change):\n    return [[change(v) for v in row] for row in rows]\n",
    "class Board:\n    def __init__(self, rows):\n        self.rows = [list(r) for r in rows]\n    def get(self, x, y):\n        return self.rows[y][x]\n    def set(self, x, y, value):\n        self.rows[y][x] = value\n    def copy(self):\n        return Board(self.rows)\n",
    "class Particle:\n    def __init__(self, x, y):\n        self.x = x\n        self.y = y\n    def move(self):\n        return (self.x, self.y)\nclass Sand(Particle):\n    def move(self):\n        self.y += 1\n        return (self.x, self.y)\n",
    "def merge(a, b):\n    if not a or not b:\n        return a + b\n    if a[0] <= b[0]:\n        return [a[0]] + merge(a[1:], b)\n    return [b[0]] + merge(a, b[1:])\n",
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
    """A fresh database file and a fake provider. The diagnostic is graded but not planned from (tests/test_python_plan.py covers that)."""
    path = tmp_path / "asia" / "asia_tutor.sqlite3"
    path.parent.mkdir()
    monkeypatch.setattr(python_tutor, "DB", path)
    provider = DemoProvider()
    monkeypatch.setattr(python_tutor, "model", provider)
    monkeypatch.setattr(python_tutor, "start_plan", graded_only)
    monkeypatch.setattr(python_tutor, "look_ahead", lambda turn, row: None)
    monkeypatch.setattr(python_tutor, "prepare_soon", python_tutor.try_prepare)
    monkeypatch.setattr(python_tutor, "AT_ONCE", 1)
    monkeypatch.setattr(python_tutor.time, "sleep", lambda s: None)
    return provider


def graded_only():
    python_tutor.grade_diagnostic()
    python_tutor.try_prepare()


def use(monkeypatch, provider):
    monkeypatch.setattr(python_tutor, "model", provider)
    return provider


def diagnostic(monkeypatch, questions):
    """Shorten the diagnostic for a test about what comes after it."""
    monkeypatch.setattr(python_tutor, "TASKS", TASKS[:questions])


def client():
    return TestClient(python_tutor.app)


def send(c, code, plan=PLAN, **extra):
    return c.post("/answer", json={"turn": c.get("/state").json()["turn"], "plan": plan, "code": code, **extra})


def entrance(c, upto=None):
    s = c.get("/state").json()
    for n in range(s["entrance_done"], s["entrance"] if upto is None else upto):
        assert send(c, ENTRANCE[n]).status_code == 200
    return c.get("/state").json()


def sql(query, args=()):
    with closing(sqlite3.connect(python_tutor.DB)) as c:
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
    diagnostic(monkeypatch, 1)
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
    # the drill, answered correctly, is one counted syntax success
    after = send(c, "def area(w, h):\n    return w * h\n", plan="")
    assert after.status_code == 200, after.text
    s = after.json()
    assert list(s["history"][1]["observations"]) == ["Python syntax"] and s["history"][1]["observations"]["Python syntax"]["result"] == "success"
    assert s["history"][1]["task_id"] == "practice:1" and s["skills"]["Python syntax"]["n_effective"] == 2


def test_the_diagnostic_is_ten_questions_in_a_row_whatever_the_answers(ai):
    c = client()
    for n in range(len(TASKS)):
        s = c.get("/state").json()
        assert (s["kind"], s["task_id"], s["title"], s["entrance_done"], s["entrance"]) == ("entrance", f"task:{n}", TASKS[n][0], n, 10)
        send(c, BROKEN.replace("f(", f"f{n}("), assisted=n % 2 == 0)
    s = c.get("/state").json()
    assert (s["kind"], s["entrance_done"], s["turn"]) == ("notation_drill", 10, 10)     # the last slip is drilled once the diagnostic is over


def test_a_quote_that_is_not_in_the_answer_downgrades_that_factor_instead_of_failing_the_request(ai, monkeypatch):
    def mangled(context):
        out = demo_provider.asia_assess(context)
        out["observations"]["Types and conversion"] = {"result": "success", "quote": "int(entry) was never written", "reason": "Converted."}
        out["observations"]["Python syntax"] = {"result": "gap", "quote": "", "reason": "The model disagrees with the parser."}
        return out
    diagnostic(monkeypatch, 1)
    use(monkeypatch, DemoProvider({"asia_assess": mangled}))
    r = send(client(), ENTRANCE[0])
    assert r.status_code == 200, r.text
    obs = r.json()["history"][0]["observations"]
    assert obs["Types and conversion"] == {"result": "unknown", "quote": "", "reason": "evidence quote not found"}
    assert obs["Python syntax"]["result"] == "success"                 # code that parses: the parser decides, not the model
    assert obs["Algorithm"]["result"] == "success" and r.json()["skills"]["Types and conversion"]["n_effective"] == 0
    assert r.json()["skills"]["Algorithm"]["n_effective"] == 1


def test_no_python_leaves_syntax_and_the_code_only_skills_unassessed(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    r = send(client(), "", plan="Convert each entry, keep the ones that are at least ten and add them.")
    assert r.status_code == 200, r.text
    obs = r.json()["history"][0]["observations"]
    assert obs["Python syntax"] == {"result": "unknown", "quote": "", "reason": "No Python submitted."}
    assert obs["Algorithm"]["result"] == "success" and obs["Iteration and indexing"]["result"] == "unknown"
    assert client().post("/answer", json={"turn": 1, "plan": "  ", "code": ""}).status_code == 422


def test_the_syntax_tree_vetoes_a_claimed_success_the_code_does_not_contain(ai, monkeypatch):
    diagnostic(monkeypatch, 4)
    c = client()
    assert send(c, ENTRANCE[0]).status_code == 200
    send(c, "def bright_positions(rows):\n    return [(1, 0)]\n")
    send(c, "class Tally:\n    def add(self, text):\n        return int(text)\n")
    s = send(c, "def leaf_count(tree):\n    total = 0\n    for t in tree:\n        total += 1\n    return total\n").json()
    no_loop, no_state = s["history"][1:3]
    assert no_loop["observations"]["Iteration and indexing"]["result"] == "unknown"
    assert no_loop["grader"]["Iteration and indexing"] == "deterministic"
    assert no_state["observations"]["Object state"]["result"] == "gap" and "Checked from the code" in no_state["observations"]["Object state"]["reason"]
    assert no_state["observations"]["Types and conversion"]["result"] == "success"
    iterative = s["history"][3]
    assert iterative["observations"]["Recursion"]["result"] == "gap" and iterative["grader"]["Recursion"] == "deterministic"
    assert iterative["observations"]["Iteration and indexing"]["result"] == "success"
    assert (s["skills"]["Recursion"]["mean"], s["skills"]["Recursion"]["n_effective"]) == (pytest.approx(1 / 3), 1)
    assert sql("SELECT grader FROM lm_observations WHERE skill_id='py.recursion'") == [("deterministic",)]


# (d) help is recorded and never counted

def test_a_ticked_help_box_changes_no_estimate_and_asks_for_an_unaided_check_on_the_same_skill(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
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
    assert numbers(again) == numbers(before) and again["kind"] != "independent_check"
    assert again["why"]["skill_id"] != "py.types" and again["history"][1]["why"]["detail"]["set_aside"] == "py.types"


def test_an_unaided_recheck_after_help_is_the_first_counted_observation(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0], assisted=True)
    s = send(c, anything(1)).json()
    assert s["history"][1]["condition"] == "independent_unfamiliar" and s["history"][1]["task_id"] == "practice:1"
    assert s["skills"]["Types and conversion"]["n_effective"] == 1 and s["skills"]["Iteration and indexing"]["n_effective"] == 0
    types = card(c, "py.types")
    assert [x["why"] for x in types["counted"]] == ["independent, new task family"] and len(types["not_counted"]) == 1


def test_a_server_recorded_hint_makes_the_turn_assisted_whatever_the_checkbox_says(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    before = send(c, ENTRANCE[0]).json()
    ai.calls.clear()
    h = c.post("/hint", json={"turn": 1, "plan": PLAN, "code": BROKEN})
    assert h.status_code == 200, h.text
    assert h.json()["assisted"] is True and "Line 1" in h.json()["hint"] and h.json()["hints"] == [h.json()["hint"]]
    assert purposes(ai) == ["asia_hint"]
    held = c.get("/state").json()
    assert held["hints"] == [h.json()["hint"]] and held["turn"] == 1 and held["draft"]["code"] == BROKEN
    s = send(c, anything(1), assisted=False).json()
    row = s["history"][1]
    assert (row["assisted"], row["hinted"], row["condition"]) == (True, True, "assisted")
    assert numbers(s) == numbers(before) and s["kind"] == "independent_check" and s["hints"] == []
    assert {r[0] for r in sql("SELECT condition FROM lm_observations WHERE source_id='1'")} == {"assisted"}
    assert c.post("/hint", json={"turn": 1, "plan": "", "code": ""}).status_code == 409      # a hint for a turn already submitted


def test_homework_mode_is_recorded_and_never_counted(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    before = send(c, ENTRANCE[0]).json()
    s = send(c, anything(1), mode="homework").json()
    assert (s["history"][1]["mode"], s["history"][1]["condition"]) == ("homework", "homework")
    assert numbers(s) == numbers(before)
    assert [x["why"] for x in card(c, "py.algorithm")["not_counted"]] == ["homework: not independent evidence"]
    assert client().post("/answer", json={"turn": 2, "plan": "p", "code": "", "mode": "open-book"}).status_code == 422


# (e) repeats

def test_replaying_a_turn_is_refused_and_a_resubmitted_answer_is_never_counted(ai, monkeypatch):
    diagnostic(monkeypatch, 2)
    c = client()
    body = {"turn": 0, "plan": PLAN, "code": ENTRANCE[0]}
    assert c.post("/answer", json=body).status_code == 200
    replay = c.post("/answer", json=body)
    assert replay.status_code == 409 and sql("SELECT COUNT(*) FROM turns") == [(1,)]
    # the same Python pasted into the next exercise is a repeat, not new evidence
    s = send(c, ENTRANCE[0]).json()
    assert s["turn"] == 2 and s["history"][1]["condition"] == "independent_repeat"
    assert sql("SELECT COUNT(*) FROM lm_observations") == [(7,)] and purposes(ai).count("asia_assess") == 2
    assert [x["why"] for x in card(c, "py.iteration")["not_counted"]] == ["independent_repeat: not independent evidence"]
    assert s["skills"]["Iteration and indexing"]["n_effective"] == 1 and s["skills"]["Iteration and indexing"]["not_counted"] == 1


# (h) sparse evidence

def test_a_fresh_database_shows_not_enough_evidence_for_every_skill_and_one_observation_is_thin(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    s = c.get("/state").json()
    assert list(s["skills"]) == list(FACTORS) and s["turn"] == 0 and s["entrance"] == 1 and s["calibrated"] is False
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
    assert "Observed independent success (AI-graded except syntax; help is self-reported or recorded from hints)" in html
    assert "% estimated success" not in html and "v.range_text" in html and "s.entrance" in html and "s.turn<4" not in html
    for name in ("state", "answer", "draft", "hint", "practice"):
        assert f"'{name}'" in html and f"'/{name}'" not in html          # served under a path prefix: URLs stay relative
    assert 'id="mode"' in html and 'id="hint"' in html and "Why this exercise?" in html and "Recheck due now" in html


# (i) interruption

def test_a_new_client_on_the_same_database_resumes_the_same_turn_prompt_and_server_draft(ai, monkeypatch):
    c = client()
    assert send(c, ENTRANCE[0]).status_code == 200
    draft = {"turn": 1, "plan": "half a plan", "code": "def bright_positions(rows):\n    out = [", "assisted": False, "mode": "independent"}
    assert c.post("/draft", json=draft).json() == {"turn": 1, "saved": True}
    assert c.post("/draft", json=dict(draft, plan="half a plan, then more")).status_code == 200      # an upsert, not a second row
    before = c.get("/state").json()
    monkeypatch.setattr(python_tutor, "_cores", {})                     # a restarted process has no cached handle
    resumed = client().get("/state").json()
    assert (resumed["turn"], resumed["title"], resumed["prompt"], resumed["factors"]) == (1, TASKS[1][0], TASKS[1][1], before["factors"])
    assert resumed["draft"] == {k: v for k, v in dict(draft, plan="half a plan, then more").items() if k != "turn"} and resumed["mode"] == "independent"
    assert resumed["history"] == before["history"] and numbers(resumed) == numbers(before)
    assert sql("SELECT COUNT(*) FROM drafts WHERE turn=1") == [(1,)] and resumed["diagnostic"] == "questions"
    assert client().post("/draft", json=dict(draft, turn=0)).status_code == 409
    done = send(client(), ENTRANCE[1]).json()
    assert done["turn"] == 2 and done["draft"] is None


# (j) delayed assessment, simulated time only

def test_after_a_simulated_day_the_selection_is_a_delayed_review_and_retention_follows_the_result(ai, clock, monkeypatch):
    diagnostic(monkeypatch, 4)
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
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])
    for provider in (DemoProvider(fail={"asia_assess"}), DemoProvider({"asia_assess": {"observations": {}, "feedback": "x"}}),
                     DemoProvider({"asia_assess": lambda ctx: dict(demo_provider.asia_assess(ctx), feedback="  ")})):
        use(monkeypatch, provider)
        r = c.post("/answer", json={"turn": 1, "plan": PLAN, "code": anything(1), "mode": "hints"})
        assert r.status_code == 503 and "Retry" in r.json()["detail"]
        assert sql("SELECT COUNT(*) FROM turns") == [(1,)] and sql("SELECT COUNT(*) FROM lm_observations") == [(4,)]
        s = c.get("/state").json()
        assert s["turn"] == 1 and len(s["history"]) == 1 and s["draft"] == {"plan": PLAN, "code": anything(1), "assisted": False, "mode": "hints"}
    use(monkeypatch, DemoProvider())
    assert send(c, anything(1)).status_code == 200                      # the same turn can still be submitted


def test_a_failed_practice_keeps_the_graded_turn_and_the_retry_does_not_grade_again(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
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

def test_explain_and_graph_come_from_the_shared_core(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    entrance(c, 1)
    out = c.get("/explain").json()
    assert out["sealed"] is False and out["calibrated"] is False and out["disclaimer"] and out["assumptions"]
    assert [k["skill_id"] for k in out["skills"]] == list(IDS)
    assert out["why_this_question"]["rule"] == "diagnostic" and out["why_this_question"]["label"] == "Object state"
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

def test_exam_mode_stores_feedback_and_withholds_it_until_the_next_turn(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])
    r = send(c, anything(1), mode="exam")
    assert r.status_code == 200, r.text
    for s in (r.json(), c.get("/state").json()):
        held = s["history"][1]
        assert held["withheld"] is True and held["feedback"] == "" and held["observations"] == {} and held["diagnosis"] is None
        assert held["plan"] == PLAN and held["code"] == anything(1) and held["mode"] == "exam"
    assert c.get("/explain").json() == {"sealed": True}
    saved = json.loads(sql("SELECT body FROM turns WHERE turn=1")[0][0])
    assert saved["feedback"].strip() and saved["observations"]["Algorithm"]["result"] == "success" and "withheld" not in saved
    s = send(c, anything(2)).json()
    assert "withheld" not in s["history"][1] and s["history"][1]["feedback"] == saved["feedback"]
    assert s["history"][1]["observations"] == saved["observations"] and c.get("/explain").json()["sealed"] is False


# rows written before this version

def old_posterior(rows):
    """The estimate python_tutor.py computed before the shared core, kept here as the reference."""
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
    with closing(sqlite3.connect(python_tutor.DB)) as c, c:              # the table exactly as the previous version created it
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
    assert [{k: v for k, v in r.items() if k not in ("turn", "beside")} for r in s["history"]] == rows      # old bodies are returned as they were stored
    assert [json.loads(r[0]) for r in sql("SELECT body FROM turns ORDER BY turn")] == rows  # and are not rewritten
    stored = sql("SELECT source_id,skill_id,family,condition,level,grader,rubric_version,created FROM lm_observations ORDER BY rowid")
    assert len(stored) == sum(len(r["observations"]) for r in rows) and {r[7] for r in stored} == {None}
    assert {(r[0], r[2], r[4]) for r in stored} == {("0", "task:0", "entrance"), ("1", "task:1", "entrance"), ("2", "task:2", "entrance"),
                                                    ("3", "task:3", "entrance"), ("4", "practice:4", "standard")}
    assert {r[3] for r in stored if r[0] == "1"} == {"assisted"} and {r[6] for r in stored} == {"asia-1"}
    assert {(r[0], r[5]) for r in stored if r[1] == "py.syntax"} == {("0", "deterministic"), ("1", "ai_single"), ("2", "ai_single"),
                                                                     ("3", "ai_single"), ("4", "deterministic")}
    assert sql("SELECT COUNT(*) FROM core_meta WHERE key='asia_backfill_v1'") == [(1,)]
    monkeypatch.setattr(python_tutor, "_cores", {})                      # a second start changes nothing
    assert client().get("/state").json()["skills"] == s["skills"] and len(sql("SELECT 1 FROM lm_observations")) == len(stored)
    assert c.get("/explain").status_code == 200
    after = send(c, ENTRANCE[2])                                        # a new turn on top of old rows
    assert after.status_code == 200, after.text
    assert after.json()["turn"] == 6 and after.json()["history"][5]["task_id"] == "practice:5"
    assert sql("SELECT DISTINCT created FROM lm_observations WHERE source_id='5'") == [(T0,)]
    assert after.json()["skills"]["Object state"]["observations"] == expected["Object state"]["observations"] + 1


def test_the_stored_prior_is_the_estimate_a_replay_makes_before_each_observation(ai, clock, monkeypatch):
    from tutor import learner_model, ledger
    diagnostic(monkeypatch, 3)
    c = client()
    for n in range(3):
        clock.now = T0 + 60 * n
        assert send(c, ENTRANCE[n] if n != 1 else ENTRANCE[1] + "# bad\n").status_code == 200
    rows = ledger.observations(python_tutor.core(), "python", "py.algorithm")
    assert [r.outcome for r in rows] == ["success"] * 3 and [r.source_id for r in rows] == ["0", "1", "2"]
    for index, row in enumerate(rows):
        replayed = learner_model.estimate(rows[:index], row.created)
        assert (row.prior["mean"], row.prior["n_effective"]) == (replayed["mean"], replayed["n_effective"]) and row.prior["n_effective"] == index
    iteration = ledger.observations(python_tutor.core(), "python", "py.iteration")
    assert [r.outcome for r in iteration] == ["success", "gap"] and iteration[1].prior["mean"] == pytest.approx(2 / 3)


# a release rollback: rows written here must stay readable by the release before the shared core

def older_release_state(rows):
    """The read rule of the python_tutor.py that was on main before this branch, copied as the reference.

    It served TASKS[row count] for the first four rows and after that unpacked the latest row's
    'practice' into (title, prompt, factors); its /state is the deployed health check.
    """
    counts = {f: [1, 1] for f in FACTORS}
    for row in rows:
        if row["assisted"]:
            continue
        for f, o in row["observations"].items():
            if o["result"] in ("success", "gap"):
                counts[f][int(o["result"] == "gap")] += 1
    if len(rows) < 4:                          # the diagnostic had four tasks then
        title, prompt, indices = TASKS[len(rows)]
        factors = [FACTORS[i] for i in indices]
    else:
        title, prompt, factors = rows[-1]["practice"]
    return title, prompt, list(factors)


def stored_rows():
    return [json.loads(r[0]) for r in sql("SELECT body FROM turns ORDER BY turn")]


def test_rows_stay_readable_by_the_older_release(ai, monkeypatch):
    c = client()
    for n, code in enumerate(ENTRANCE):
        s = send(c, code).json()
        assert older_release_state(stored_rows())                             # never raises, whatever the row count
        if n + 1 < len(TASKS):
            assert stored_rows()[-1]["practice"] == [TASKS[n + 1][0], TASKS[n + 1][1], [FACTORS[i] for i in TASKS[n + 1][2]]]
            assert s["history"][-1]["practice"] is None and s["practice_pending"] is False      # 'practice' is kept for generated exercises
    assert (s["kind"], s["entrance_done"]) == ("practice", 10) and [r["task_id"] for r in stored_rows()] == [f"task:{n}" for n in range(10)]
    assert older_release_state(stored_rows()) == (s["title"], s["prompt"], s["factors"])
    assert all(isinstance(r["practice"], list) and len(r["practice"]) == 3 for r in stored_rows())


def test_a_row_left_pending_by_a_provider_failure_stays_readable_by_the_older_release(ai, monkeypatch):
    diagnostic(monkeypatch, 4)
    c = client()
    entrance(c, 3)
    fake = use(monkeypatch, DemoProvider(fail={"asia_practice"}))
    s = send(c, ENTRANCE[3]).json()                                           # fourth row; its practice could not be generated
    assert s["practice_pending"] is True and s["turn"] == 4 and s["history"][3]["practice"] is None
    title, prompt, factors = older_release_state(stored_rows())               # the older /state would answer, not raise
    assert (title, prompt, factors) == (python_tutor.PENDING, "", [])
    assert stored_rows()[-1]["practice_pending"] is True
    fake.fail.clear()
    ready = c.post("/practice").json()
    assert ready["practice_pending"] is False and ready["prompt"].strip()
    assert older_release_state(stored_rows()) == (ready["title"], ready["prompt"], ready["factors"])
    assert stored_rows()[-1]["practice_pending"] is False


# selection does not stay on a skill whose attempts cannot be counted

def aimed_skills(state, start):
    """The skill each turn from `start` on was chosen for, read from the decision saved by the turn before it."""
    return [state["history"][i - 1]["why"]["skill_id"] for i in range(start, len(state["history"]))]


def test_hints_on_every_turn_do_not_keep_selection_on_one_skill(ai, monkeypatch):
    diagnostic(monkeypatch, 4)
    c = client()
    entrance(c)
    for n in range(11):                                                       # every turn: hint, then a sound answer
        turn = c.get("/state").json()["turn"]
        assert c.post("/hint", json={"turn": turn, "plan": PLAN, "code": ""}).status_code == 200
        s = send(c, anything(10 + n)).json()
        assert s["history"][-1]["condition"] == "assisted"
    skills = aimed_skills(s, 4)
    runs = [len(list(group)) for _, group in __import__("itertools").groupby(skills)]
    assert max(runs) <= python_tutor.STUCK, skills                              # at most two turns in a row on one skill
    assert set(skills) == {"py.recursion", "py.object_state"}, skills         # Object state is practised between the Recursion attempts
    assert skills.count("py.object_state") >= 4
    assert s["skills"]["Recursion"]["n_effective"] == 1                       # the unaided diagnostic answer; helped work counts for nothing
    moved = next(r for r in s["history"] if (r["why"].get("detail") or {}).get("set_aside"))
    assert "could not be counted" in moved["why"]["reason"] and moved["why"]["skill_id"] != moved["why"]["detail"]["set_aside"]


def test_answers_that_cannot_be_graded_do_not_keep_selection_on_one_skill(ai, monkeypatch):
    diagnostic(monkeypatch, 4)
    c = client()
    s = entrance(c)
    assert s["why"]["skill_id"] == "py.object_state"
    for n in range(9):
        # On Object state: valid Python with no instance state, which is vetoed to unknown each time. On anything else: a sound answer.
        on_state = s["skill_id"] == "py.object_state"
        s = send(c, "def unrelated_%d(values):\n    return [int(v) for v in values]\n" % n if on_state else anything(20 + n)).json()
        if on_state:
            assert s["history"][-1]["observations"]["Object state"]["result"] == "unknown"
    skills = aimed_skills(s, 4) + [s["skill_id"]]
    runs = [len(list(group)) for key, group in __import__("itertools").groupby(skills) if key == "py.object_state"]
    assert max(runs) == python_tutor.STUCK and len(runs) >= 3, skills           # two uncounted turns, then another skill, then it comes back
    assert len(set(skills)) >= 2 and s["skills"]["Object state"]["n_effective"] == 1


# a syntax drill is about one construct

def test_a_syntax_drill_answered_without_its_construct_is_not_a_counted_success(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    s = send(c, BROKEN).json()
    assert (s["kind"], s["why"]["detail"]["tag"]) == ("notation_drill", "def_header")
    before = numbers(s)
    s = send(c, "x = 1\n", plan="").json()
    row = s["history"][1]
    assert row["observations"] == {"Python syntax": {"result": "unknown", "quote": "", "reason": "The Python parses, but the construct this drill is about is not in it."}}
    assert row["grader"] == {"Python syntax": "deterministic"} and numbers(s) == before
    assert s["skills"]["Python syntax"]["n_effective"] == 1 and s["skills"]["Python syntax"]["readiness"]["state"] == "not_ready"
    syntax = card(c, "py.syntax")
    assert [x["what"] for x in syntax["counted"]] == ["Gap, independent attempt on a new task"]
    assert [x["why"] for x in syntax["not_counted"]] == ["not assessed or grade uncertain"]


def test_recursion_written_with_map_on_the_built_in_task_is_not_turned_into_a_gap(ai, monkeypatch):
    diagnostic(monkeypatch, 4)
    c = client()
    entrance(c, 3)
    s = send(c, "def leaf_count(tree):\n    if isinstance(tree, int):\n        return 1\n    return sum(map(leaf_count, tree))\n").json()
    row = s["history"][3]
    assert "recursive" in row["problem"].lower() and row["observations"]["Recursion"]["result"] == "success"
    assert row["grader"]["Recursion"] == "ai_single" and s["skills"]["Recursion"]["mean"] == pytest.approx(2 / 3)


# exam practice withholds everything derived from the withheld turn

def exam_world(monkeypatch, tmp_path, name, code, lead):
    """A fresh database: a four-question diagnostic, clean practice up to turn `lead`, then one exam-practice answer. Returns (pre-turn state, answer response, /state)."""
    path = tmp_path / name / "asia_tutor.sqlite3"
    path.parent.mkdir()
    diagnostic(monkeypatch, 4)
    monkeypatch.setattr(python_tutor, "DB", path)
    monkeypatch.setattr(python_tutor, "model", DemoProvider())
    c = client()
    before = entrance(c)
    for n in range(4, lead):
        before = send(c, anything(30 + n)).json()
    r = send(c, code, mode="exam")
    assert r.status_code == 200, r.text
    return c, before, r.json(), c.get("/state").json()


def public(state):
    """Everything a learner is shown, minus their own submitted text."""
    out = json.loads(json.dumps(state))
    for row in out["history"]:
        row.pop("code")
    return out


@pytest.mark.parametrize("lead", [4, 6])
def test_exam_practice_shows_nothing_derived_from_the_withheld_turn(ai, monkeypatch, tmp_path, clock, lead):
    good = anything(7)
    c, before, answered, state = exam_world(monkeypatch, tmp_path, "broken", BROKEN, lead)
    _, _, clean_answered, clean_state = exam_world(monkeypatch, tmp_path, "clean", good, lead)
    # a broken def header and a clean answer are indistinguishable until the next attempt is submitted
    assert public(answered) == public(clean_answered) and public(state) == public(clean_state)
    for s in (answered, state):
        assert s["sealed"] is True and s["skills"] == before["skills"] and s["due"] == before["due"]
        held = s["history"][-1]
        assert held["withheld"] is True and (held["why"], held["grader"], held["condition"], held["practice"], held["gap"]) == (None,) * 5
        text = json.dumps({k: v for k, v in s.items() if k != "history"}) + json.dumps([{k: v for k, v in r.items() if k not in ("code", "plan", "problem")} for r in s["history"][-1:]])
        assert "def_header" not in text and "Syntax drill" not in text and "notation_drill" not in text and "Line 1" not in text
        assert s["kind"] not in ("notation_drill", "independent_check") and s["why"]["detail"].get("tag") is None
    monkeypatch.setattr(python_tutor, "DB", tmp_path / "broken" / "asia_tutor.sqlite3")
    saved = stored_rows()[-1]
    assert saved["observations"]["Python syntax"]["result"] == "gap" and saved["gap"]["syntax_tag"] == "def_header"    # stored in full
    practice = [ctx for p, ctx in python_tutor.model.calls if p == "asia_practice"]
    assert all(ctx["observations"] is None for ctx in practice[-1:])
    # the next submission releases it: the gap, the moved estimate and the real explanation appear
    released = send(c, anything(8)).json()
    assert released["sealed"] is False and "withheld" not in released["history"][-2]
    assert released["history"][-2]["observations"]["Python syntax"]["result"] == "gap" and released["history"][-2]["gap"]["syntax_tag"] == "def_header"
    assert released["skills"]["Python syntax"]["not_counted"] == 0 and released["skills"]["Python syntax"]["n_effective"] == before["skills"]["Python syntax"]["n_effective"] + 2
    assert c.get("/explain").json()["sealed"] is False


# modes

class Recorder(DemoProvider):
    def complete(self, purpose, system, context, images=None, max_tokens=3500):
        self.systems = getattr(self, "systems", []) + [(purpose, system)]
        return super().complete(purpose, system, context, images, max_tokens)


def test_hints_are_refused_when_working_alone_and_worded_by_mode(ai, monkeypatch):
    fake = use(monkeypatch, Recorder())
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])
    fake.calls.clear()
    for mode in ("independent", "exam"):
        r = c.post("/hint", json={"turn": 1, "plan": PLAN, "code": "", "mode": mode})
        assert r.status_code == 409 and "Hints are off" in r.json()["detail"]
    assert fake.calls == [] and sql("SELECT COUNT(*) FROM hints") == [(0,)] and c.get("/state").json()["hints"] == []
    s = send(c, anything(1), mode="independent").json()                       # no hint was stored, so the turn counts
    assert s["history"][1]["condition"] == "independent_unfamiliar"
    for mode in ("hints", "guided", "homework"):
        r = c.post("/hint", json={"turn": 2, "plan": PLAN, "code": "", "mode": mode})
        assert r.status_code == 200, r.text
    prompts = [system for purpose, system in fake.systems if purpose == "asia_hint"]
    assert len(set(prompts)) == 3 and all(p.startswith(python_tutor.HINT) for p in prompts)
    assert "one short pointer" in prompts[0] and "next step" in prompts[1] and "homework" in prompts[2]
    assert [ctx["mode"] for p, ctx in fake.calls if p == "asia_hint"] == ["hints", "guided", "homework"]
    assert c.get("/state").json()["draft"]["mode"] == "homework"
    assert c.post("/hint", json={"turn": 2, "plan": PLAN, "code": ""}).status_code == 200      # no mode: guided, as before
    assert send(c, anything(2), mode="hints").json()["history"][2]["condition"] == "assisted"  # any stored hint still makes it assisted


# cross-site requests

def test_cross_site_posts_are_refused_and_the_local_app_serves_loopback_names_only(ai, monkeypatch):
    c = client()
    assert c.get("/state").status_code == 200
    foreign = c.post("/practice", headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
    assert foreign.status_code == 403 and foreign.json()["detail"] == "Cross-site request refused."
    assert c.post("/draft", json={"turn": 0, "plan": "p", "code": ""}, headers={"Origin": "null"}).status_code == 403
    assert c.post("/practice", headers={"Origin": "http://testserver"}).status_code == 200            # the page's own origin
    assert c.post("/draft", json={"turn": 0, "plan": "p", "code": ""}).status_code == 200             # no Origin header: not a browser cross-site post
    # behind the deployment's proxy the public name is forwarded as Host, and the page's origin matches it
    hosted = {"Host": "tutor.example", "Origin": "https://tutor.example"}
    assert c.get("/state", headers={"Host": "tutor.example"}).status_code == 200
    assert c.post("/practice", headers=hosted).status_code == 200
    assert c.post("/practice", headers=dict(hosted, Origin="https://evil.example")).status_code == 403
    # started as `python python_tutor.py` there is no login, so a name that merely resolves to this machine is refused
    monkeypatch.setattr(python_tutor, "local_only", True)
    for path in ("/state", "/explain", "/graph", "/"):
        assert c.get(path, headers={"Host": "attacker.example"}).status_code == 403
        assert c.get(path, headers={"Host": "attacker.example:8766"}).status_code == 403
    assert c.post("/hint", json={"turn": 0, "plan": "", "code": ""}, headers={"Host": "attacker.example", "Origin": "http://attacker.example"}).status_code == 403
    for host in ("127.0.0.1:8766", "localhost:8766", "localhost", "[::1]:8766", "testserver"):
        assert c.get("/state", headers={"Host": host}).status_code == 200
    assert sql("SELECT COUNT(*) FROM hints") == [(0,)]


# a long history is backfilled without re-reading it for every row

def test_backfilled_priors_equal_a_replay_and_the_history_is_read_once(ai, monkeypatch):
    from tutor import learner_model, ledger
    rows = legacy_rows()
    with closing(sqlite3.connect(python_tutor.DB)) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS turns (turn INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        c.executemany("INSERT INTO turns VALUES (?,?)", [(n, json.dumps(row)) for n, row in enumerate(rows)])
    reads = []
    real = ledger.observations
    monkeypatch.setattr(ledger, "observations", lambda *args, **kwargs: reads.append(args[1:]) or real(*args, **kwargs))
    db = python_tutor.core()                                                    # runs the backfill
    assert len(reads) == 1                                                    # one read for the whole history, not one per inserted row
    monkeypatch.setattr(ledger, "observations", real)
    for skill in IDS:
        stored = ledger.observations(db, "python", skill)
        for index, row in enumerate(stored):
            replayed = learner_model.estimate(stored[:index], 0)
            assert row.prior == {"mean": replayed["mean"], "lo": replayed["lo"], "hi": replayed["hi"], "n_effective": replayed["n_effective"],
                                 "model_version": learner_model.MODEL_VERSION}
    assert sum(len(ledger.observations(db, "python", skill)) for skill in IDS) == sum(len(r["observations"]) for r in rows)


def test_format_lays_out_valid_python_and_leaves_the_rest_alone(ai):
    client = TestClient(python_tutor.app)
    ask = lambda code: client.post("/format", json={"code": code}).json()["code"]
    assert ask("def f( x ):\n  return x+1") == "def f(x):\n    return x + 1\n"
    assert ask("x = 1\n") == "x = 1\n"
    assert ask(BROKEN) is None
    assert client.get("/editor.js").status_code == 200


# the diagnostic gives nothing away until it is over

def test_the_diagnostic_shows_nothing_about_any_answer_until_all_are_graded(ai, monkeypatch):
    """Right and wrong answers look the same."""
    monkeypatch.setattr(python_tutor, "start_plan", lambda: None)
    seen = {}
    for kind in ("right", "wrong"):
        monkeypatch.setattr(python_tutor, "DB", python_tutor.DB.with_name(kind + ".sqlite3"))
        c = client()
        fresh = c.get("/state").json()
        assert (fresh["diagnostic"], fresh["mode"]) == ("questions", "independent")
        for n in range(len(TASKS)):
            s = c.post("/answer", json={"turn": n, "mode": "exam", "plan": PLAN, "code": ENTRANCE[n] if kind == "right" else BROKEN}).json()
            seen.setdefault(n, []).append(s)
            assert s["skills"] == fresh["skills"] and s["hints"] == [] and s["sealed"] is False
            for row in s["history"]:
                assert row["withheld"] is True and (row["feedback"], row["observations"]) == ("", {})
                assert (row["grader"], row["parser_error"], row["gap"], row["why"], row["condition"]) == (None,) * 5
            assert c.get("/explain").json() == {"sealed": True}
            assert c.post("/hint", json={"turn": n + 1, "plan": PLAN, "code": BROKEN}).status_code == 409
        assert (s["diagnostic"], s["practice_pending"], s["prompt"]) == ("review", True, "") and ai.calls == []
        assert c.post("/practice").status_code == 409 and sql("SELECT COUNT(*) FROM lm_observations") == [(0,)]

    def public(s):
        rows = [{k: v for k, v in r.items() if k not in ("code", "created")} for r in s["history"]]
        return json.dumps([{k: v for k, v in s.items() if k not in ("history", "now")}, rows])
    assert all(public(right) == public(wrong) for right, wrong in seen.values())
    python_tutor.grade_diagnostic()
    s = c.get("/state").json()
    assert s["diagnostic"] is None and s["mode"] == "guided" and s["skills"]["Python syntax"]["n_effective"] == 1     # the same broken code ten times counts once
    assert all(r["feedback"] and "withheld" not in r and "ungraded" not in r for r in s["history"])


def test_an_answer_graded_by_the_earlier_release_is_withheld_too(ai):
    c = client()
    send(c, ENTRANCE[0])
    row = stored_rows()[0]
    row.update(observations={"Algorithm": {"result": "gap", "quote": "", "reason": "graded at once"}}, feedback="graded at once")
    del row["ungraded"]
    with closing(sqlite3.connect(python_tutor.DB)) as db, db:
        db.execute("UPDATE turns SET body=?", (json.dumps(row),))
    assert "graded at once" not in c.get("/state").text


def test_grading_that_stops_half_way_continues_without_grading_again(ai, monkeypatch):
    monkeypatch.setattr(python_tutor, "start_plan", lambda: None)
    c = client()
    entrance(c)
    asked = []

    def fails_on_the_fourth(context):
        asked.append(context["problem"])
        if len(asked) in (4, 5, 6):
            raise python_tutor.AIUnavailable("down")
        return demo_provider.asia_assess(context)
    use(monkeypatch, DemoProvider({"asia_assess": fails_on_the_fourth}))
    with pytest.raises(python_tutor.AIUnavailable):
        python_tutor.grade_diagnostic()
    s = c.get("/state").json()
    assert s["diagnostic"] == "review" and all(r["withheld"] for r in s["history"]) and sql("SELECT turn FROM marks") == [(0,), (1,), (2,)]
    assert sql("SELECT COUNT(*) FROM lm_observations") == [(0,)]
    python_tutor.grade_diagnostic()
    assert asked == [t[1] for t in TASKS[:3]] + [TASKS[3][1]] * 3 + [t[1] for t in TASKS[3:]] and c.get("/state").json()["diagnostic"] is None
    count = sql("SELECT COUNT(*) FROM lm_observations")
    python_tutor.grade_diagnostic()
    assert len(asked) == 13 and sql("SELECT COUNT(*) FROM lm_observations") == count


def test_one_answer_the_model_cannot_grade_does_not_block_the_others(ai, monkeypatch):
    from tutor.ai import AIUnusable

    def refuses_two(context):
        if context["problem"] == TASKS[1][1]:
            return {"observations": {}}
        if context["problem"] == TASKS[4][1]:
            raise AIUnusable("filtered")
        return demo_provider.asia_assess(context)
    use(monkeypatch, DemoProvider({"asia_assess": refuses_two}))
    s = entrance(client())
    assert s["diagnostic"] is None and s["practice_pending"] is False
    for n in (1, 4):
        row = s["history"][n]
        assert row["observations"].pop("Python syntax")["result"] == "success" and "could not be graded" in row["feedback"]
        assert {o["result"] for o in row["observations"].values()} == {"unknown"}
    assert s["history"][9]["observations"]["Recursion"]["result"] == "success"


def test_an_answer_still_being_graded_when_the_record_is_reset_is_not_saved(ai, monkeypatch):
    diagnostic(monkeypatch, 1)
    c = client()
    send(c, ENTRANCE[0])

    def reset_meanwhile(context):
        assert c.post("/reset", json={"turns": 1}).status_code == 200
        return demo_provider.asia_assess(context)
    use(monkeypatch, DemoProvider({"asia_assess": reset_meanwhile}))
    assert c.post("/answer", json={"turn": 1, "plan": PLAN, "code": anything(1)}).status_code == 409
    s = c.get("/state").json()
    assert (s["turn"], s["diagnostic"]) == (0, "questions") and sql("SELECT COUNT(*) FROM turns") == [(0,)]


def test_reset_erases_the_record_only_when_the_count_matches_and_keeps_a_copy(ai):
    c = client()
    fresh = c.get("/state").json()
    send(c, ENTRANCE[0])
    c.post("/draft", json={"turn": 1, "plan": "half", "code": ""})
    assert c.post("/reset").status_code == 422 and c.post("/reset", json={"turns": 2}).status_code == 409
    assert sql("SELECT COUNT(*) FROM turns") == [(1,)]
    done = c.post("/reset", json={"turns": 1}).json()
    s = c.get("/state").json()
    assert done["erased"] == 1 and {k: v for k, v in s.items() if k != "now"} == {k: v for k, v in fresh.items() if k != "now"}
    with closing(sqlite3.connect(python_tutor.DB.with_name(done["copy"]))) as old:
        assert old.execute("SELECT COUNT(*) FROM turns").fetchone() == (1,)
    assert send(c, ENTRANCE[0]).json()["turn"] == 1


# behind the gateway of the main service

def test_behind_the_gateway_only_the_gateway_is_answered(ai, monkeypatch):
    monkeypatch.setattr(python_tutor, "gateway", True)
    c = TestClient(python_tutor.app, follow_redirects=False)
    draft = {"turn": 0, "plan": "p", "code": ""}
    for r in (c.get("/"), c.get("/state"), c.get("/theme.css"), c.post("/draft", json=draft), c.post("/reset", json={"turns": 0})):
        assert r.status_code == 303 and r.headers["location"] == "/" and "turn" not in r.text      # the old link lands on the sign-in page
    assert not python_tutor.DB.exists()                                         # nothing was opened or written
    health = c.get("/health")                                                 # the container check: no header, no learner data
    assert health.status_code == 200 and health.json() == {"ok": True}
    signed = {"X-Tutor-Gateway": "1", "X-Tutor-User": "someone", "Host": "tutor.example"}
    assert c.get("/", headers=signed).status_code == 200 and c.get("/state", headers=signed).json()["turn"] == 0
    # Host and Origin arrive unchanged, so the cross-site rule still holds
    assert c.post("/draft", json=draft, headers=dict(signed, Origin="https://tutor.example")).status_code == 200
    assert c.post("/draft", json=draft, headers=dict(signed, Origin="https://evil.example")).status_code == 403
    monkeypatch.setattr(python_tutor, "gateway", False)                         # standalone: as before
    assert c.get("/").status_code == 200 and c.get("/state").status_code == 200 and c.get("/health").json() == {"ok": True}


def test_the_page_uses_the_shared_theme_and_names_no_one(ai, monkeypatch, tmp_path):
    c = client()
    html = c.get("/").text
    assert 'href="theme.css"' in html and 'src="shell.js"' in html and '<body data-course="Python programming">' in html
    assert ":root{" not in html and "--bg:" not in html                       # colours come from theme.css only
    assert "Asia" not in html and "asia" not in html.replace("'asia-", "")    # the browser storage keys keep their old names
    assert "--accent:" in c.get("/theme.css").text and "<svg" in c.get("/mark.svg").text
    assert c.get("/shell.js").status_code in (200, 404)
    monkeypatch.setattr(python_tutor, "ROOT", tmp_path)                         # a file that is not there is a plain 404
    for name in ("shell.js", "theme.css", "mark.svg"):
        assert c.get("/" + name).status_code == 404


def test_the_database_setting_has_a_new_name_and_still_reads_the_old_one(tmp_path):
    import os, subprocess, sys
    def chosen(**names):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHON_TUTOR_DB", "ASIA_TUTOR_DB")}
        out = subprocess.run([sys.executable, "-c", "import python_tutor; print(python_tutor.DB)"], env={**env, **names}, cwd=python_tutor.ROOT, capture_output=True, text=True, check=True)
        return out.stdout.strip()
    old, new = str(tmp_path / "old.sqlite3"), str(tmp_path / "new.sqlite3")
    assert chosen(ASIA_TUTOR_DB=old) == old and chosen(PYTHON_TUTOR_DB=new, ASIA_TUTOR_DB=old) == new
    assert chosen() == str(python_tutor.ROOT / "data" / "asia_tutor.sqlite3")      # the default file keeps its name: saved work lives there
    assert not (tmp_path / "old.sqlite3").exists() and not (tmp_path / "new.sqlite3").exists()
