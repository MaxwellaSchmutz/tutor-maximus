"""Offline walkthrough of the two tutors: five scenarios, a fake model and a simulated clock.

    py scripts/demo.py [--scenario A|B|C|D|E|all] [--json OUT] [--keep] [--serve [--ports 8765,8766]]

A  Math 290: a proof whose reasoning is right and which never declares its variables.
B  Python: a sound plan and a def line with no colon.
C  A new course built from uploaded files, with no course definition in the code.
D  Coming back after a restart and a day away (continues A and B).
E  Why this question, what counted, what is uncertain, why ready or not (continues A, B, D).
A full run does them in the order A, B, D, E, C, all in one workspace.

What this is: both applications are driven through their real HTTP routes with
fastapi's TestClient, in a temporary directory, and every end state is asserted. The
exit code is 1 when any assertion fails.

What this is not: evidence that anyone learned anything. The learner is this script.
Every model call is answered by tutor.demo_provider.DemoProvider, a scripted fake:
the questions, grades and hints below are fixtures written in this file. They show
what the application does with a given grade, not whether a real grade would be
right. Time is simulated: the clock starts at a fixed date and each jump is printed.

No network, no real data and no .env: the environment is pointed at the temporary
directory before either application is imported. --serve starts both applications
on loopback (ports 8765 and 8766) on that same throwaway data for a manual look.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "data"
WATCHED = ("asia_tutor.sqlite3", "workspace.sqlite3", "grading.sqlite3")


def isolate():
    """Point every default path at a scratch folder. Runs before tutor or python_tutor is imported."""
    base = Path(tempfile.mkdtemp(prefix="tutor-demo-"))
    (base / "empty.env").write_text("", encoding="utf-8")
    os.environ.update(TUTOR_DATA_DIR=str(base / "unused-default"), TUTOR_ENV_FILE=str(base / "empty.env"), TUTOR_EXAMPLE_DIR=str(base / "no-example"),
                      PYTHON_TUTOR_DB=str(base / "unused-default" / "asia_tutor.sqlite3"), TUTOR_GATEWAY="", PYTHON_TUTOR_URL="", TUTOR_ACCOUNTS="",
                      DEEPSEEK_API_KEY="", TUTOR_PASSWORD="", TUTOR_PUBLIC_ORIGIN="")
    return base


SCRATCH = isolate() if __name__ == "__main__" else None      # under pytest, tests/conftest.py has already done this
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient    # noqa: E402

import python_tutor                             # noqa: E402
from tutor import config, demo_provider, explain, kgraph, learner_model, ledger, math_evidence    # noqa: E402
from tutor.demo_provider import DemoProvider  # noqa: E402
from tutor.server import create_app           # noqa: E402

START = 1_900_000_000.0     # 2030-03-17 17:46:40 UTC; nothing below reads the real date
NOTICE = ("Scripted demonstration. The learner is a script and every model reply comes from a fake provider, "
          "so nothing here is evidence of real learning or of real grading quality.")
MATH = "/api/courses/math290"
GOAL, GOAL2 = "m290.injectivity_proofs", "m290.surjectivity_proofs"

# --- the scripted fake for the Math app ---------------------------------------------------------

# Ordinary proof statements: nothing in the wording asks for the declaration the scripted learner leaves out,
# so the feedback about it can only come from the grader's notation verdict.
ASK = "Decide whether {f} is {p}, and prove your answer."
PROMPTS = {
    (GOAL, "diagnostic"): "Let f: R -> R be given by f(x) = 3x + 2. " + ASK.format(f="f", p="injective"),
    (GOAL, "related"): "Let g: Z -> Z be given by g(n) = 5n - 7. " + ASK.format(f="g", p="injective"),
    (GOAL, "uncued"): "Let h: Q -> Q be given by h(x) = 2 - 7x. " + ASK.format(f="h", p="injective"),
    (GOAL, "review"): "Let k: R -> R be given by k(x) = 4x + 9. " + ASK.format(f="k", p="injective"),
    (GOAL2, "diagnostic"): "Let s: R -> R be given by s(x) = 2x - 5. " + ASK.format(f="s", p="surjective"),
}
A_OMITTED = "Suppose f(a) = f(b). Then 3a + 2 = 3b + 2, so 3a = 3b and a = b. Hence f is injective."
A_REVISED = "Let a and b be real numbers with f(a) = f(b). Then 3a + 2 = 3b + 2, so 3a = 3b and a = b. Hence f is injective."
A_FRESH = "Let m and n be integers with g(m) = g(n). Then 5m - 7 = 5n - 7, so 5m = 5n and m = n. Hence g is injective."
A_DRAFT = "Let x and y be rational numbers with h(x) = h(y)."
D_UNCUED = A_DRAFT + " Then 2 - 7x = 2 - 7y, so 7x = 7y and x = y. Hence h is injective."
D_REVIEW = "Let u and v be real numbers with k(u) = k(v). Then 4u + 9 = 4v + 9, so 4u = 4v and u = v. Hence k is injective."
E_AMBIGUOUS = "Every output is reached, because you can solve for x. I am uncertain how much of that has to be written down."


def fake_goal_task(context):
    """The default task, with a statement about a named map so the transcript reads like a proof course."""
    out = demo_provider.goal_prepare(context)
    prompt = PROMPTS.get(((context.get("goal_contract") or {}).get("id"), context.get("phase")))
    if prompt:
        out["questions"][0]["prompt"] = prompt
    return out


def fake_proof_grade(context):
    """A fixed rule, not a judgment: an answer that never writes "Let" has sound reasoning and a missing declaration.

    Anything else falls to the provider's default convention ("uncertain" in the text is an
    uncertain grade, otherwise correct and complete).
    """
    text = str(context.get("response") or "")
    if "uncertain" in text or re.search(r"\bLet\b", text):
        return demo_provider.comprehension_grade(context)
    parts = [p.strip().rstrip(".") for p in re.split(r"(?<=\.)\s+", text.strip()) if p.strip()]
    quotes = {"conceptual": parts[0], "procedural": parts[min(1, len(parts) - 1)], "notation": parts[0]}
    return {"correct": True, "complete": False, "uncertain": False, "substantive": True, "error_tag": "presentation",
            "useful_quote": parts[0], "broken_quote": "", "reason": "The variables are never introduced.",
            "question": "Where do the variables come from?", "conceptual": True, "generation": True, "application": True,
            "dimensions": demo_provider.dimensions(text, gaps=("notation",), unknown=("communication",), quotes=quotes)}


# The new course: two note files with a planted disagreement, and a key that must never be cited.
WEEK1 = """# Week 1: describing a sample

Definition (mean): The mean is the sum of the values divided by how many values there are.

Definition (median): The median is the middle value of the sorted sample.

Skill: Compute the mean of a small sample.

Skill: Compute the median of a small sample.
"""
WEEK2 = """Week 2: measuring spread

Definition (median): The median is the most frequent value in the sample.

Definition (variance): The variance is the average squared distance of the values from the mean.

Definition (range): The range is the largest value minus the smallest value.

Skill: Compute the variance of a small sample. Requires: Compute the mean of a small sample. Requires: summation notation.
"""
WEEK2_REVISED = WEEK2.replace("the most frequent value in the sample", "the middle value of the sorted sample").replace(
    "Definition (range): The range is the largest value minus the smallest value.\n\n", "")
KEY_TEXT = "ANSWER-KEY-CANARY: the variance of 2, 4, 9 is 26/3."
DEFINITION = re.compile(r"Definition \(([^)]+)\): ([^\n]+)")
SKILL = re.compile(r"Skill: ([^.\n]+)\.((?: Requires: [^.\n]+\.)*)")
UNGROUNDED = ("Compute the median of a small sample", "Compute the mean of a small sample")
C_ANSWERS = (
    ("variance", "For the sample 2, 4, 9 the variance is 7, because it is the largest value minus the smallest value."),
    ("median", "Sorted, the sample 3, 9, 5 is 3, 5, 9 and its middle value is 5, so the median is 5."),
    ("mean", "For the sample 2, 4, 9 the mean is (2 + 4 + 9) / 3 = 5: the sum of the values divided by how many there are."),
)
C_WRONG = "the largest value minus the smallest value"


def fake_source_map(context):
    """Reads the "Definition (term): sentence" lines of the synthetic notes; nothing else is understood."""
    units = []
    for part in context.get("parts", []):
        text = str(part.get("text") or "")
        found = DEFINITION.findall(text)
        units.append({"id": part["id"], "summary": text.strip()[:700], "topics": [term for term, _ in found],
                      "definitions": [sentence for _, sentence in found], "exercise_refs": [], "uncertainties": []})
    return {"units": units}


def fake_course_map(context):
    """One definition node per "Definition" line and one skill node per "Skill" line, each citing its page.

    It also asserts one prerequisite that no page states (UNGROUNDED), with no page reference,
    the way a model might add a link from general knowledge. The application has to catch that.
    """
    nodes = []
    for unit in context["units"]:
        page = unit["page_id"]
        for term, sentence in DEFINITION.findall(unit["summary"]):
            nodes.append({"label": term.capitalize(), "kind": "definition", "dimension": "conceptual", "summary": sentence,
                          "sources": [page], "requires": []})
        for label, needs in SKILL.findall(unit["summary"]):
            requires = [{"label": need[0].upper() + need[1:], "sources": [page]} for need in re.findall(r"Requires: ([^.]+)\.", needs)]
            if label == UNGROUNDED[0]:
                requires.append({"label": UNGROUNDED[1], "sources": []})
            nodes.append({"label": label, "kind": "skill", "dimension": "procedural", "summary": label + ".",
                          "sources": [page], "requires": requires})
    return {"nodes": nodes, "expectations": []}


def fake_conflict_check(context):
    """A fixed rule: two different defining sentences for the same term are a conflict."""
    said = []
    for statement in context["statements"]:
        said += [s for term, s in DEFINITION.findall(statement["text"]) if term.casefold() == context["label"].casefold()]
    said = list(dict.fromkeys(said))
    return {"verdict": "conflict", "quotes": said} if len(said) > 1 else {"verdict": "consistent", "quotes": []}


def fake_chat_reply(context):
    """The default turn. During a starting-point check, an answer that gives the range for the variance is graded wrong."""
    out = demo_provider.conversation_reply(context)
    text = str(context.get("learner_message") or "")
    if (context.get("diagnostic") or {}).get("awaiting_answer") and C_WRONG in text:
        out.update(problem_status="open", correctness="incorrect", error_tag="concept", broken_quote=C_WRONG,
                   suspected_cause="The definition of the range may have been used for the variance.",
                   dimensions=demo_provider.dimensions(text, gaps=("conceptual",), unknown=demo_provider.DIMENSIONS[1:],
                                                       quotes={"conceptual": C_WRONG}))
    return out


MATH_SCRIPT = {
    "goal_prepare": fake_goal_task,
    "comprehension_grade": fake_proof_grade,
    "comprehension_feedback_check": {"safe": True, "focuses_foundation": True, "mathematically_valid": True,
                                     "non_revealing": True, "preserved_quote_valid": True},
    "source_digest_flash": fake_source_map,
    "kg_consolidate": fake_course_map,
    "kg_conflict_check": fake_conflict_check,
    "conversation_reply": fake_chat_reply,
}

# --- the scripted fake for the Python tutor ------------------------------------------------------

PLAN = ("Start a total at 0. Go through the entries one at a time, turn each string into a number, "
        "and add it to the total only when it is at least 10. Give back the total.")
BROKEN = "def total_minutes(entries)\n    total = 0\n    for entry in entries:\n        if int(entry) >= 10:\n            total += int(entry)\n    return total\n"
DRILL = "def area(width, height):\n    return width * height\n"
ENTRANCE = {
    "task:1": "def bright_positions(rows):\n    found = []\n    for y, row in enumerate(rows):\n        for x, value in enumerate(row):\n            if value > 200:\n                found.append((x, y))\n    return found\n",
    "task:2": "class Tally:\n    def __init__(self):\n        self.count = 0\n\n    def add(self, text):\n        self.count += int(text)\n        return self.count\n",
    "task:3": "def leaf_count(tree):\n    if isinstance(tree, int):\n        return 1\n    return sum(leaf_count(branch) for branch in tree)\n",
    "task:4": "def average_plays(lines):\n    plays = []\n    for line in lines:\n        part = line.split(',')[1]\n        if part.isdigit():\n            plays.append(int(part))\n    return sum(plays) / len(plays) if plays else 0.0\n",
    "task:5": "def count_by_site(links):\n    counts = {}\n    for link in links:\n        if '/' in link:\n            site = link.split('/')[0]\n            counts[site] = counts.get(site, 0) + 1\n    return counts\n",
    "task:6": "def change_pixels(rows, change):\n    return [[change(value) for value in row] for row in rows]\n",
    "task:7": "class Board:\n    def __init__(self, rows):\n        self.rows = [list(row) for row in rows]\n\n    def get(self, x, y):\n        return self.rows[y][x]\n\n    def set(self, x, y, value):\n        self.rows[y][x] = value\n\n    def copy(self):\n        return Board(self.rows)\n",
    "task:8": "class Particle:\n    def __init__(self, x, y):\n        self.x = x\n        self.y = y\n\n    def move(self):\n        return (self.x, self.y)\n\n\nclass Sand(Particle):\n    def move(self):\n        self.y += 1\n        return (self.x, self.y)\n",
    # The last one has the same slip as the first answer: no colon after def.
    "task:9": "def merge(a, b)\n    if not a or not b:\n        return a + b\n    if a[0] <= b[0]:\n        return [a[0]] + merge(a[1:], b)\n    return [b[0]] + merge(a, b[1:])\n",
}
TASKS = {       # skill -> the exercises the fake hands out, in order: (exercise, the scripted learner's answer, a flawed answer or None)
    "Types and conversion": [
        ("Write total_cost(prices). Each price is a string such as '4.50'. Return their sum as a float. An empty list returns 0.0. Example: total_cost(['1.5', '2']) returns 3.5.",
         "def total_cost(prices):\n    total = 0.0\n    for price in prices:\n        total += float(price)\n    return total\n", None),
        ("Write parse_scores(text). The text holds whole numbers separated by commas, such as '7,10,3'. Return them as a list of ints. An empty string returns [].",
         "def parse_scores(text):\n    if not text:\n        return []\n    return [int(part) for part in text.split(',')]\n", None)],
    "Iteration and indexing": [
        ("Write first_negative(values). Return the index of the first negative number in values, or -1 when there is none. Example: first_negative([3, -1, -5]) returns 1.",
         "def first_negative(values):\n    for index, value in enumerate(values):\n        if value < 0:\n            return index\n    return -1\n", None)],
    "Object state": [
        ("Define a class Thermostat with a target that starts at 18. warmer() raises the target of this instance by one and returns it. Two thermostats must keep separate targets.",
         "class Thermostat:\n    def __init__(self):\n        self.target = 18\n\n    def warmer(self):\n        self.target += 1\n        return self.target\n",
         # The flawed answer: one module-level number shared by every thermostat, so no instance has state of its own.
         "target = 18\n\nclass Thermostat:\n    def warmer(self):\n        global target\n        target += 1\n        return target\n"),
        ("Define a class Counter whose count starts at zero. press() adds one to the count of this instance and returns it. Two counters must keep separate counts.",
         "class Counter:\n    def __init__(self):\n        self.count = 0\n\n    def press(self):\n        self.count += 1\n        return self.count\n", None)],
    "Recursion": [
        ("Write recursive depth(tree). A tree is an integer or a list of trees. An integer has depth 0 and a list is one deeper than its deepest item. Example: depth([7, [8]]) returns 2.",
         "def depth(tree):\n    if isinstance(tree, int):\n        return 0\n    return 1 + max([depth(branch) for branch in tree], default=0)\n", None)],
}
PLANS = "Read the contract, name the result, handle the empty case first, then build the result one step at a time."


def fake_python_review(context):
    """The default review, with two changes for code that does not parse.

    It claims the syntax is fine and backs that with a quote the learner never wrote, which the
    application must overrule from the parser; and it leaves the code-only skills ungraded.
    """
    out = demo_provider.asia_assess(context)
    if context.get("parser_error"):
        for factor in out["observations"]:
            if factor == "Python syntax":
                out["observations"][factor] = {"result": "success", "quote": "def total_minutes(entries):", "reason": "The header looks fine."}
            elif factor != "Algorithm":
                out["observations"][factor] = {"result": "unknown", "quote": "", "reason": "Hidden by the syntax error."}
    return out


class FakePythonTasks:
    """Hands out the drill for a syntax gap, else the next prepared exercise for the requested skill, each one once."""

    def __init__(self):
        self.given = set()

    def __call__(self, context):
        if context.get("tag"):
            return {"task": "Syntax drill: write a function area(width, height) that returns width * height. "
                            "The point is " + str(context.get("construct")) + "."}
        for task, _, _ in TASKS.get(context.get("focus"), []):
            if task not in self.given:
                self.given.add(task)
                return {"task": task}
        return demo_provider.asia_practice(context)


def python_script():
    return {"asia_assess": fake_python_review, "asia_practice": FakePythonTasks()}


def spare(n):
    """Valid Python, different for every n, for an exercise this script has no prepared answer to."""
    return (f"class Box{n}:\n    def __init__(self):\n        self.items = []\n\n    def fill(self, values):\n        for value in values:\n"
            f"            self.items.append(int(value))\n        return self.items\n\n"
            f"def walk{n}(tree):\n    return 1 if isinstance(tree, int) else sum(walk{n}(branch) for branch in tree)\n")


# --- plumbing -----------------------------------------------------------------------------------

class DemoError(Exception):
    """A step did not get the response the walkthrough needs."""


class Clock:
    """Simulated time: real seconds keep passing from a fixed start date, and every jump is announced."""

    def __init__(self, say):
        self.real, self.say, self.jumps = time.time, say, []
        self.offset = START - self.real()

    def __call__(self):
        return self.real() + self.offset

    def jump(self, hours, why):
        self.offset += hours * 3600
        self.jumps.append({"hours": hours, "why": why})
        self.say(f"   ~ simulated +{hours:g} h ({why})")


def short(value, limit=150):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


class Report:
    def __init__(self, world, letter, title):
        self.world, self.letter, self.title = world, letter, title
        self.steps, self.assertions, self.end_state, self.finished = [], [], {}, False

    def say(self, text):
        self.world.say(text)

    def step(self, action, request, **fields):
        self.steps.append({"action": action, "request": request, "key_response_fields": fields})
        self.say(f"  {len(self.steps)}. {action}")
        self.say(f"       {request}")
        for key, value in fields.items():
            self.say(f"       {key}: {short(value)}")

    def check(self, name, passed, got=None):
        entry = {"name": name, "passed": bool(passed)}
        if not passed and got is not None:
            entry["got"] = short(got, 600)
        self.assertions.append(entry)
        self.say(f"       [{'ok' if passed else 'FAILED'}] {name}" + ("" if passed or got is None else f" (got {short(got, 300)})"))
        return bool(passed)

    def body(self):
        return {"scenario": self.letter, "title": self.title, "simulated_time": True, "provider": "tutor.demo_provider.DemoProvider (scripted fake)",
                "evidence_of_learning": False, "steps": self.steps, "assertions": self.assertions, "end_state": self.end_state,
                "passed": bool(self.assertions) and all(a["passed"] for a in self.assertions)}


def fingerprint():
    """Existence, size and mtime of the real data files. They are never opened."""
    return {name: ((REAL / name).stat().st_size, (REAL / name).stat().st_mtime_ns) if (REAL / name).exists() else None for name in WATCHED}


def holds(folder, text):
    """Names of the files under folder that contain text, by raw byte search, so no schema is assumed."""
    return sorted(p.name for p in Path(folder).rglob("*") if p.is_file() and text.encode() in p.read_bytes())


class World:
    """Both applications on one temporary directory, with the fake providers and the simulated clock."""

    def __init__(self, root, say):
        self.root, self.say = Path(root), say
        self.math_dir, self.python_db = self.root / "math", self.root / "python" / "asia_tutor.sqlite3"
        self.math_ai, self.python_ai = DemoProvider(MATH_SCRIPT), DemoProvider(python_script())
        self.reports, self.keep, self.events, self.spares = {}, {}, 0, 0
        self.app = self.math = self.python = None

    def __enter__(self):
        if REAL.resolve() == config.DATA or REAL.resolve() in config.DATA.parents or REAL.resolve() in self.root.resolve().parents:
            raise RuntimeError("Refusing to run: the demo must not use the real data folder. Run scripts/demo.py directly or under pytest.")
        self.before = fingerprint()
        self.python_db.parent.mkdir(parents=True, exist_ok=True)
        self.saved = (time.time, python_tutor.DB, python_tutor.model, python_tutor._cores, config.EXAMPLE)
        self.clock = Clock(self.say)
        time.time = self.clock
        python_tutor.DB, python_tutor.model, python_tutor._cores = self.python_db, self.python_ai, {}
        config.EXAMPLE = self.root / "no-example"     # the owner's supplied Math 290 history is never imported into a demo
        try:
            self.boot()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        self.close()
        time.time, python_tutor.DB, python_tutor.model, python_tutor._cores, config.EXAMPLE = self.saved

    def boot(self):
        self.app = create_app(self.math_dir, self.math_ai)
        self.math = TestClient(self.app)
        self.math.__enter__()
        self.math.headers["X-CSRF-Token"] = self.math.get("/api/bootstrap").json()["csrf"]
        self.python = TestClient(python_tutor.app)

    def close(self):
        if self.math:
            self.math.__exit__(None, None, None)     # the lifespan stops the source-map workers
            self.math = None

    def restart(self):
        """A new process for both tutors: nothing survives but the files."""
        self.close()
        python_tutor._cores = {}
        self.boot()

    # Math app
    def call(self, client, method, path, expect=200, **kw):
        response = client.request(method, path, **kw)
        if expect is not None and response.status_code != expect:
            raise DemoError(f"{method} {path} answered {response.status_code}, expected {expect}: {response.text[:300]}")
        return response.json() if expect == 200 else response

    def get(self, path):
        return self.call(self.math, "GET", path)

    def post(self, path, body=None, expect=200):
        return self.call(self.math, "POST", path, expect, json=body) if body is not None else self.call(self.math, "POST", path, expect)

    def view(self, sid):
        return self.get(f"{MATH}/study/{sid}")

    def event(self, sid, kind, **fields):
        self.events += 1
        return self.post(f"{MATH}/study/{sid}/events", {"kind": kind, "event_id": f"demo-{self.events}",
                                                         "expected_revision": self.view(sid)["revision"], **fields})

    def answer(self, sid, text):
        self.event(sid, "answer", text=text)
        seen = self.view(sid)
        if seen["status"] not in ("active", "complete"):
            raise DemoError(f"After the answer the session is '{seen['status']}': {seen.get('error')}")
        return seen

    def audit(self, course, skill):
        """A read-only look at the temporary database, for the moments when the HTTP model views are sealed.

        It replays the ledger with the same functions the /explain route uses.
        """
        rows = [o for o in ledger.observations(self.app.state.store, course, skill)]
        estimates = learner_model.estimate_all(rows, time.time())
        said = {line["obs_id"]: line for est in estimates.values() for line in est["explain"]}
        overall = estimates.get((skill, "overall")) or learner_model.estimate([], time.time(), skill_id=skill, dimension="overall")
        ready = learner_model.readiness(overall, {d: e for (_, d), e in estimates.items() if d != "overall"})
        return {"rows": [{"dimension": o.dimension, "outcome": o.outcome, "condition": o.condition, "phase": o.phase, "grader": o.grader,
                          "weight": said[o.obs_id]["weight"], "why": said[o.obs_id]["reason"]} for o in rows],
                "estimate": {k: overall[k] for k in ("n_effective", "successes", "gaps", "retention")}, "range": explain.range_text(overall),
                "readiness": {k: ready[k] for k in ("state", "met", "unmet")}}

    # Python tutor
    def py(self, method, path, body=None, expect=200):
        return self.call(self.python, method, path, expect, json=body) if body is not None else self.call(self.python, method, path, expect)

    def submit(self, code, plan=PLANS, expect=200, **extra):
        turn = self.py("GET", "/state")["turn"]
        out = self.py("POST", "/answer", {"turn": turn, "plan": plan, "code": code, "mode": "independent", **extra}, expect)
        while expect == 200 and out["preparing"]:       # the next exercise is written in the background
            time.sleep(0.02)
            out = self.py("GET", "/state")
        return out

    def planned(self):
        """Wait for the planning agent's thread, as the page does."""
        stop = time.monotonic() + 60
        while True:
            view = self.py("GET", "/plan")
            if view["status"] != "building" or time.monotonic() > stop:
                return view
            time.sleep(0.05)

    def solve(self, state, flawed=False):
        """The scripted learner's answer to the exercise now open in the Python tutor."""
        for options in TASKS.values():
            for task, code, wrong in options:
                if task == state["prompt"]:
                    return wrong if flawed and wrong else code
        self.spares += 1
        return ENTRANCE.get(state["task_id"]) or spare(self.spares)


def card(payload, skill_id):
    return next(s for s in payload["skills"] if s["skill_id"] == skill_id)


def whys(rows):
    return [row["why"] for row in rows]


# --- A: Math 290, reasoning right and a written step missing -------------------------------------------

def scenario_a(w, r):
    r.say("  A simulated learner takes an assessment on injectivity proofs. The reasoning is sound;")
    r.say("  the proof never says what a and b are. (Entry point: the Math 290 goal loop.)")
    before = card(w.get(MATH + "/explain"), GOAL)
    r.step("Read the learner model before any work", "GET " + MATH + "/explain", estimate=before["range_text"], readiness=before["readiness"]["state"])
    sid = w.post(MATH + "/learn", {"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"})["id"]
    first = w.view(sid)
    r.step("Receive an assessment, to be done without help", f"POST {MATH}/learn {{goal_id: {GOAL}, mode: PROVE, familiarity: try}}",
           question=first["question"]["prompt"], independent=first["independent"], phase=first["loop"]["phase"])
    r.check("the assessment is independent work on a generated task", first["status"] == "active" and first["independent"] is True and first["loop"]["phase"] == "diagnostic", first["status"])
    r.check("the model views answer only {sealed: true} while the assessment is open", w.get(MATH + "/explain") == {"sealed": True})

    w.clock.jump(0.05, "the learner writes the proof")
    seen = w.answer(sid, A_OMITTED)
    verdict = seen["review"][-1]["verdict"]
    found = explain.diagnose(math_evidence.channels(verdict["dimensions"]), "proof")[0]
    audit = w.audit("math290", GOAL)
    by_dimension = {row["dimension"]: row["outcome"] for row in audit["rows"]}
    r.step("Submit the proof with the declaration left out", f"POST {MATH}/study/<id>/events {{kind: answer}}", learner_wrote=A_OMITTED,
           feedback=seen["feedback"], dimensions={d: v["result"] for d, v in verdict["dimensions"].items()}, diagnosis=found["text"],
           phase=seen["loop"]["phase"], goal_colour=seen["color"], ledger_rows_read_from_the_temp_database=by_dimension)
    r.check("ledger: overall gap, conceptual success, procedural success, notation gap",
            by_dimension == {"overall": "gap", "conceptual": "success", "procedural": "success", "notation": "gap"}, by_dimension)
    r.check("diagnosis separates the reasoning from the written form (notation_not_concept)", found["code"] == "notation_not_concept", found)
    r.check("the feedback keeps the learner's own reasoning and quotes it", "Preserved:" in seen["feedback"] and "Suppose f(a) = f(b)" in seen["feedback"], seen["feedback"])
    r.check("the feedback names the missing part from the grader's notation verdict, in the course rubric's words",
            "The reasoning is shown. What is missing is notation (variables declared with their domains" in seen["feedback"]
            and seen["feedback"].endswith("What would you write for that part?") and "State each variable" not in first["question"]["prompt"], seen["feedback"])
    r.check("the grader's own free-text reason is not passed on to the learner", "never introduced" not in seen["feedback"], seen["feedback"])
    probes = [c for p, c in w.math_ai.calls if p == "goal_prepare" and c.get("phase") == "probe"]
    r.check("no prerequisite probe is opened and the goal is not marked needs_work", not probes and seen["loop"]["phase"] == "diagnostic"
            and seen["question"]["id"] == first["question"]["id"] and seen["color"] == "orange", (len(probes), seen["loop"]["phase"], seen["color"]))

    w.clock.jump(0.02, "the learner asks for a hint")
    offered = seen["can_hint"]
    w.event(sid, "hint")
    hint = w.view(sid)["feedback"]
    r.check("a hint is offered once the unaided attempt is graded, and it is about the missing written step",
            offered is True and first["can_hint"] is False and "notation (variables declared with their domains" in hint, (offered, hint))
    seen = w.answer(sid, A_REVISED)
    audit = w.audit("math290", GOAL)
    revision = [row for row in audit["rows"] if row["dimension"] == "overall"][-1]
    core = w.app.state.conversation.core("math290")
    decision, newest = core["decision"], [o for o in core["observations"] if o.dimension == "overall" and o.created is not None][-1]
    r.step("Ask for a hint, then resubmit with the declaration", f"POST {MATH}/study/<id>/events {{kind: hint}}, then {{kind: answer}}", hint=hint,
           learner_wrote=A_REVISED, recorded_as=f"{revision['outcome']}, {revision['condition']}, weight {revision['weight']:g}", why=revision["why"],
           estimate_after=audit["estimate"], next_phase=seen["loop"]["phase"], next_question=seen["question"]["prompt"],
           selector_decision_read_in_process=decision["rule"], newest_ledger_row_read_in_process=f"{newest.source} row for {newest.skill_id}")
    r.check("the helped resubmission is recorded as assisted with weight 0", (revision["outcome"], revision["condition"], revision["weight"]) == ("success", "assisted", 0.0), revision)
    r.check("the estimate did not move: still one counted observation, the gap", audit["estimate"]["n_effective"] == 1 and audit["estimate"]["gaps"] == 1 and audit["estimate"]["successes"] == 0, audit["estimate"])
    r.check("the shared selector's next decision is an independent check on the same skill", (decision["rule"], decision["skill_id"]) == ("independent_check", GOAL),
            f"rule '{decision['rule']}' for {decision['skill_id']}; the newest dated ledger row is the {newest.source} row for {newest.skill_id}")
    r.check("the goal loop gives a fresh task with no help", seen["loop"]["phase"] == "related" and seen["independent"] is True
            and seen["question"]["prompt"] != first["question"]["prompt"] and seen["can_hint"] is False, seen["loop"]["phase"])

    w.clock.jump(0.1, "the learner works the fresh problem alone")
    seen = w.answer(sid, A_FRESH)
    audit = w.audit("math290", GOAL)
    latest = [row for row in audit["rows"] if row["dimension"] == "overall"][-1]
    r.step("Answer the unfamiliar problem without assistance", f"POST {MATH}/study/<id>/events {{kind: answer}}", learner_wrote=A_FRESH,
           recorded_as=f"{latest['outcome']}, {latest['condition']}, weight {latest['weight']:g}", estimate_after=audit["estimate"],
           range=audit["range"], readiness=audit["readiness"], feedback=seen["feedback"])
    r.check("the unaided success on a new task counts", (latest["outcome"], latest["condition"], latest["weight"]) == ("success", "independent_unfamiliar", 1.0), latest)
    r.check("readiness names what is still missing (a second task family)", audit["readiness"]["state"] == "not_ready"
            and "needs a second task family" in audit["readiness"]["unmet"], audit["readiness"])
    w.event(sid, "save_draft", text=A_DRAFT)
    seen = w.view(sid)
    r.step("Start the next unaided question and stop for the day; the first line is saved as a draft", f"POST {MATH}/study/<id>/events {{kind: save_draft}}",
           open_question=seen["question"]["prompt"], draft=seen["draft"]["text"], phase=seen["loop"]["phase"])
    r.check("a second unaided question, on a new task, is open with the draft saved", seen["status"] == "active" and seen["loop"]["phase"] == "uncued"
            and seen["independent"] is True and seen["question"]["prompt"] == PROMPTS[(GOAL, "uncued")] and seen["draft"]["text"] == A_DRAFT, (seen["status"], seen["loop"]["phase"]))
    w.keep["math_session"] = sid
    r.end_state = {"goal": GOAL, "ledger": audit["rows"], "estimate": audit["estimate"], "readiness": audit["readiness"],
                   "open_question": seen["question"]["prompt"], "read": "temp database (the HTTP model views are sealed while unaided work is open)"}


# --- B: Python, plan right and syntax wrong ----------------------------------------------------------

def scenario_b(w, r):
    r.say("  A simulated learner describes a correct algorithm and writes a def line with no colon.")
    start = w.py("GET", "/state")
    r.step("Open the Python tutor", "GET /state", exercise=start["title"], prompt=start["prompt"],
           estimates={f: v["range_text"] for f, v in start["skills"].items()})
    r.check("every skill starts with a range and 'not enough evidence yet', never a bare percentage",
            all(v["range_text"].startswith("not enough evidence yet") for v in start["skills"].values()))

    state = w.py("POST", "/answer", {"turn": 0, "plan": PLAN, "code": BROKEN, "mode": "independent"})
    held = state["history"][0]
    r.step("Submit a sound plan and Python that does not parse", "POST /answer {turn: 0, plan, code}", plan=PLAN, code_first_line=BROKEN.splitlines()[0],
           shown={k: held[k] for k in ("withheld", "feedback", "observations", "parser_error")}, next_question=state["title"])
    r.check("no feedback of any kind: the answer is saved and no estimate moves", held["withheld"] is True and not held["feedback"] and not held["observations"]
            and held["parser_error"] is None and state["skills"] == start["skills"], held)
    r.check("the diagnostic goes straight on to its second question", (state["kind"], state["task_id"], state["entrance"]) == ("entrance", "task:1", 10), state["task_id"])
    replay = w.py("POST", "/answer", {"turn": 0, "plan": PLAN, "code": BROKEN, "mode": "independent"}, expect=409)
    again = w.py("GET", "/state")
    r.step("Send the first answer a second time", "POST /answer {turn: 0, ...}", status=replay.status_code, detail=replay.json()["detail"])
    r.check("the repeated submission is refused (409) and one turn is stored", replay.status_code == 409 and len(again["history"]) == 1 and again["turn"] == 1)

    while again["entrance_done"] < 9:
        w.clock.jump(0.15, "the learner writes the next answer")
        again = w.submit(w.solve(again), assisted=again["task_id"] == "task:2")      # the class question: the learner says they had help
    w.python_ai.fail.add("asia_practice")      # a simulated provider outage while the first exercise is generated
    w.clock.jump(0.15, "the learner writes the last answer, with the colon missing again")
    state = w.submit(w.solve(again))
    started, view = state["plan"], w.planned()
    plan = view["plan"]
    after = w.py("GET", "/state")
    r.step("Finish the ten questions; the planning agent starts by itself", "POST /answer for each question; GET /plan until it is built", on_submit=started["status"],
           stages=[s["label"] for s in started["stages"]], conditions=[h["condition"] for h in after["history"]], behind_the_difficulties=[c["title"] for c in plan["causes"]],
           steps=[s["title"] for s in plan["steps"]])
    r.check("ten questions, no exercise in between", [h["task_id"] for h in state["history"]] == [f"task:{n}" for n in range(10)])
    r.check("the page is given seven stages to show, and all of them finish", len(started["stages"]) == 7 and started["status"] in ("building", "ready")
            and view["status"] == "ready" and all(s["state"] == "done" for s in view["stages"]), view["stages"])
    r.check("the plan starts from the difficulty that came back: Python syntax, in answers 1 and 10", plan["causes"][0]["skill"] == "Python syntax"
            and plan["causes"][0]["turns"] == [0, 9] and plan["steps"][0]["skill"] == "Python syntax", plan["causes"])
    state, row = after, after["history"][0]
    claimed = next(c for p, c in w.python_ai.calls if p == "asia_assess" and c["problem"] == start["prompt"])
    r.step("Read the feedback on the first answer, now that the diagnostic is over", "GET /state", parser=row["parser_error"],
           observations={f: o["result"] for f, o in row["observations"].items()}, graders=row["grader"], diagnosis=row["diagnosis"][0]["text"])
    r.check("the parser decides syntax: a gap, graded deterministically, although the fake model claimed success",
            row["observations"]["Python syntax"]["result"] == "gap" and row["grader"]["Python syntax"] == "deterministic"
            and claimed["parser_error"] and row["observations"]["Python syntax"]["reason"].startswith("Line 1"), row["observations"]["Python syntax"])
    r.check("the plan is credited: Algorithm success", row["observations"]["Algorithm"]["result"] == "success", row["observations"]["Algorithm"])
    r.check("diagnosis: 'Plan is sound; the difficulty is Python syntax.'", row["diagnosis"] == [{"code": "notation_not_concept", "text": "Plan is sound; the difficulty is Python syntax."}], row["diagnosis"])
    r.check("the skills the broken code hid are unknown, not gaps", {o["result"] for f, o in row["observations"].items() if f not in ("Algorithm", "Python syntax")} == {"unknown"}, row["observations"])
    r.check("provider failure: the answers and the plan are saved and the next exercise is pending", state["practice_pending"] is True and len(state["history"]) == 10)
    failed = w.py("POST", "/practice", expect=503)
    w.python_ai.fail.clear()
    state = w.py("POST", "/practice")
    r.step("The next exercise could not be generated; retry", "POST /practice (503 during the simulated outage, then 200)", first_try=failed.json()["detail"],
           exercise=state["title"], prompt=state["prompt"], observes=state["factors"], why=state["why"]["reason"])
    r.check("a fresh syntax slip comes before the plan: a drill on the def header that observes syntax only",
            (state["kind"], state["why"]["rule"], state["why"]["skill_id"], state["why"]["detail"].get("tag"), state["factors"]) ==
            ("notation_drill", "notation_drill", "py.syntax", "def_header", ["Python syntax"]), (state["kind"], state["why"]["detail"], state["factors"]))
    r.check("the retry did not grade the answer again", [p for p, _ in w.python_ai.calls].count("asia_assess") == 10 and len(state["history"]) == 10)

    w.clock.jump(0.1, "the learner writes the drill")
    before = state["skills"]
    state = w.submit(DRILL, plan="")
    drill = state["history"][10]
    syntax = card(w.py("GET", "/explain"), "py.syntax")
    r.step("Write the drill alone, with correct syntax", "POST /answer {turn: 10, code}", code_first_line=DRILL.splitlines()[0], condition=drill["condition"],
           observations={f: o["result"] for f, o in drill["observations"].items()}, syntax_estimate=state["skills"]["Python syntax"]["range_text"],
           counted=syntax["counted"], next_exercise=state["title"])
    r.check("the drill is an independent, counted syntax success graded by the parser",
            drill["condition"] == "independent_unfamiliar" and drill["observations"] == {"Python syntax": {"result": "success", "quote": "", "reason": "The submitted Python parses."}}
            and drill["grader"] == {"Python syntax": "deterministic"} and set(whys(syntax["counted"])) == {"independent, new task family"}, drill["observations"])
    r.check("only the syntax evidence moved", {f: v["n_effective"] - before[f]["n_effective"] for f, v in state["skills"].items() if v["n_effective"] != before[f]["n_effective"]} == {"Python syntax": 1})
    r.check("practice now follows the plan's first step", (state["why"]["rule"], state["why"]["detail"]["plan_step"], state["title"]) == ("plan", 0, "Study plan step 1 \u00b7 Python syntax"), state["why"])
    r.end_state = {"turns": len(state["history"]), "python_syntax": {"counted": syntax["counted"], "readiness": syntax["readiness"]},
                   "skills": {f: {"n_effective": v["n_effective"], "range_text": v["range_text"]} for f, v in state["skills"].items()},
                   "open_exercise": state["title"]}


# --- C: a new course from uploaded material ------------------------------------------------------------

def upload(w, course, name, text, role):
    raw, base = text.encode("utf-8"), f"/api/courses/{course}/context-uploads"
    made = w.post(base, {"name": name, "size": len(raw), "role": role})["upload"]["id"]
    w.call(w.math, "PUT", f"{base}/{made}", content=raw, headers={"upload-offset": "0", "x-chunk-sha256": hashlib.sha256(raw).hexdigest()})
    w.post(f"{base}/{made}/complete")
    status = w.get(f"{base}/{made}")["upload"]["status"]
    if status != "ready":
        raise DemoError(f"Upload {name} is '{status}', not ready")
    return made


def prepare(w, course):
    queued = w.post(f"/api/courses/{course}/prepare")["job_id"]
    return next(j for j in w.get("/api/jobs") if j["id"] == queued)


def scenario_c(w, r):
    r.say("  A simulated learner adds a course the code has never heard of: two synthetic note files and an answer key.")
    r.say("  Planted in the files: two different definitions of the median, and a prerequisite no file covers.")
    course = w.post("/api/courses", {"title": "Intro Statistics", "goal": "Describe a small data set by its centre and spread", "defer_prepare": True})["id"]
    base = f"/api/courses/{course}"
    uploads = {name: upload(w, course, name, text, role) for name, text, role in
               (("week1-notes.md", WEEK1, "notes"), ("week2-notes.txt", WEEK2, "notes"), ("answers.txt", KEY_TEXT, "key"))}
    r.step("Create the course and upload its material", "POST /api/courses, then POST/PUT/POST " + base + "/context-uploads x3", course_id=course, files=list(uploads))
    job = prepare(w, course)
    stages = {s["name"]: s for s in job["result"].get("stages", [])}
    r.step("Run the batch preparation", "POST " + base + "/prepare, then GET /api/jobs", status=job["status"],
           stages={name: {k: v for k, v in s.items() if k != "name"} for name, s in stages.items()}, skills_from=job["result"].get("skills_from"))
    r.check("the job runs source maps, course map, validation and practice in order", job["status"] == "done"
            and list(stages) == ["source_maps", "knowledge_graph", "validate", "skills", "practice"] and job["result"].get("skills_from") == "knowledge_graph", list(stages))

    graph = w.get(base + "/knowledge-graph")
    nodes = {n["label"]: n for n in graph["nodes"]}
    skills = sorted(n["id"] for n in graph["nodes"] if n["kind"] == "skill")
    cited = {p["source"] for n in graph["nodes"] for p in n["pages"]}
    edges = [(next(n["label"] for n in graph["nodes"] if n["id"] == e["src"]), next(n["label"] for n in graph["nodes"] if n["id"] == e["dst"]), e["status"]) for e in graph["edges"]]
    issues = {i["kind"]: i for i in graph["issues"]}
    r.step("Read the course map", "GET " + base + "/knowledge-graph", nodes={n["label"]: f"{n['kind']} ({n['status']})" for n in graph["nodes"]},
           prerequisite_links=edges, issues={k: i["detail"] for k, i in issues.items()}, cited_sources=sorted(cited))
    r.check("typed nodes, each active one with a page reference into the uploaded notes",
            {n["kind"] for n in graph["nodes"]} == {"definition", "skill", "concept"} and cited == {"week1-notes.md", "week2-notes.txt"}
            and all(n["pages"] for n in graph["nodes"] if n["status"] == "active"), sorted(cited))
    r.check("the two definitions of the median are an open contradiction that cites both files",
            issues.get("contradiction", {}).get("status") == "open" and {p["source"] for p in issues["contradiction"]["pages"]} == {"week1-notes.md", "week2-notes.txt"}
            and "middle value" in issues["contradiction"]["detail"] and "most frequent" in issues["contradiction"]["detail"], issues.get("contradiction"))
    r.check("the prerequisite the fake asserted without a page is marked unsupported", (*UNGROUNDED, "unsupported") in edges and "unsupported" in issues, edges)
    r.check("the stated prerequisite is kept, with its page", ("Compute the variance of a small sample", UNGROUNDED[1], "active") in edges, edges)
    r.check("the prerequisite no file covers is a visible missing_prerequisite stub", nodes.get("Summation notation", {}).get("status") == "missing_prerequisite"
            and "missing_prerequisite" in issues, nodes.get("Summation notation", {}).get("status"))
    r.check("the answer key is never cited and never sent to the course-map or practice prompts", "answers.txt" not in cited and "ANSWER-KEY-CANARY" not in json.dumps(graph)
            and "ANSWER-KEY-CANARY" not in json.dumps([c for p, c in w.math_ai.calls if p.startswith(("kg_", "course_"))]))

    model = w.get(base + "/learner-model")
    told = w.get(base + "/explain")
    detail = w.get(base)
    r.step("Read the new course's skills and learner model", "GET " + base + ", " + base + "/learner-model, " + base + "/explain",
           skills=[s["label"] for s in detail["skills"]], estimates={e["label"]: e["range_text"] for e in model["estimates"] if e["dimension"] == "overall"},
           practice_items=detail["items_count"], uncertain=told["uncertain"])
    r.check("the course's skills are exactly the map's skill nodes; nothing about this course is in the code",
            sorted(s["id"] for s in detail["skills"]) == skills and [s["skill_id"] for s in told["skills"]] and sorted(s["skill_id"] for s in told["skills"]) == skills
            and all(i.startswith(course + ".") for i in skills) and len(skills) == 3, skills)
    r.check("an assessment bank was generated for those skills", detail["items_count"] > 0, detail["items_count"])
    r.check("a learner model exists for every skill and claims nothing yet", sorted(e["skill_id"] for e in model["estimates"]) == skills
            and all(e["n_effective"] == 0 and e["range_text"] == "not enough evidence yet (no independent observation)" for e in model["estimates"]))
    r.check("the explanation says the map has open issues and that skills were machine-extracted", any("open issue" in line for line in told["uncertain"])
            and any("extracted from the course materials by machine" in line for s in told["skills"] for line in s["uncertain"]), told["uncertain"])

    seen = w.post(base + "/chat-session/diagnostic", {"event_id": "demo-check"})["session"]
    sid = seen["id"]
    planned = w.app.state.conversation.row(sid)["state"]["diagnostic"]["skills"]
    r.step("Begin adaptive tutoring with a starting-point check", "POST " + base + "/chat-session/diagnostic {event_id}", plan=seen["goal"],
           first_question=seen["messages"][-1]["content"], position=seen["diagnostic"], reasons_read_from_the_temp_database=[s["reason"] for s in planned])
    r.check("the check covers the three skills, the one another skill depends on first",
            seen["diagnostic"] == {"position": 1, "of": 3, "finished": False} and planned[0]["label"] == UNGROUNDED[1]
            and "1 later skill depends on it" in planned[0]["reason"], [s["label"] for s in planned])
    r.check("the unsupported link was not followed when ordering the check", planned[0]["inputs"]["dependents"] == 1, planned[0]["inputs"])
    r.check("the first question is open, unaided and sealed", seen["progress"]["sealed"] is True and seen["why"] is None and w.get(base + "/explain") == {"sealed": True})
    said = []
    for n in range(3):
        question = seen["messages"][-1]["content"]
        text = next(answer for word, answer in C_ANSWERS if word in question)
        w.clock.jump(0.05, "the learner answers")
        seen = w.post(f"{base}/chat-session/{sid}/messages", {"message": text, "event_id": f"demo-answer-{n}"})["session"]
        said.append({"question": question.splitlines()[0], "learner_wrote": text})
    told = w.get(base + "/explain")
    evidence = {s["label"]: {"counted": whys(s["counted"]), "not_counted": whys(s["not_counted"]), "range": s["range_text"],
                             "goal_loop": s["external_gate"]["status"]} for s in told["skills"]}
    r.step("Answer the three questions: two right, one giving the range for the variance", "POST " + base + "/chat-session/<id>/messages x3", exchanges=said,
           finished=seen["diagnostic"], evidence=evidence, next=told["why_this_question"]["reason"])
    r.check("the check finished and the model views opened again", seen["diagnostic"] == {"position": 3, "of": 3, "finished": True} and told["sealed"] is False, seen["diagnostic"])
    r.check("each right answer is one counted independent observation", all(evidence[label]["counted"] == ["independent, new task family"] for label in UNGROUNDED), evidence)
    wrong = evidence["Compute the variance of a small sample"]
    r.check("the wrong answer is one counted independent gap (the check can lower an estimate as well as raise it)",
            wrong["counted"] == ["independent, new task family"] and wrong["not_counted"] == [] and "1 independent observation" in wrong["range"], wrong)
    r.check("the check added evidence only: no goal status moved", {e["goal_loop"] for e in evidence.values()} == {"unassessed"})
    planner = w.app.state.conversation.core(course)["decision"]
    missed = next(s["skill_id"] for s in told["skills"] if s["label"] == "Compute the variance of a small sample")
    r.check("the open question is still the one answered wrongly, and the practice planner (read in process) now picks practice on that skill",
            told["why_this_question"]["label"] == "Compute the variance of a small sample" and (planner["rule"], planner["skill_id"]) == ("practice", missed),
            (told["why_this_question"]["rule"], planner["rule"], planner["skill_id"]))

    removed = w.call(w.math, "DELETE", f"{base}/context-uploads/{uploads['week2-notes.txt']}")
    upload(w, course, "week2-notes-revised.txt", WEEK2_REVISED, "notes")
    job = prepare(w, course)
    again = w.get(base + "/knowledge-graph")
    after = {n["label"]: n for n in again["nodes"]}
    everything = kgraph.graph(w.app.state.store, course, include_retired=True)["nodes"]
    retired = sorted(n["label"] for n in everything.values() if n["status"] == "retired")
    told_again = w.get(base + "/explain")
    evidence_again = {s["label"]: {"counted": whys(s["counted"]), "not_counted": whys(s["not_counted"]), "range": s["range_text"],
                                   "goal_loop": s["external_gate"]["status"]} for s in told_again["skills"]}
    r.step("Replace the week 2 file with a corrected one and prepare again", f"DELETE {base}/context-uploads/<week2>, upload, POST {base}/prepare",
           deleted=removed["deleted"], status=job["status"], nodes={n["label"]: n["status"] for n in again["nodes"]},
           open_issues=sorted(i["kind"] for i in again["issues"] if i["status"] == "open"), retired_read_from_the_temp_database=retired)
    r.check("every node that is still supported kept its id", job["status"] == "done" and all(after[label]["id"] == nodes[label]["id"] for label in after) and len(after) == len(nodes) - 1)
    r.check("the contradiction is no longer open; the missing prerequisite still is",
            sorted(i["kind"] for i in again["issues"] if i["status"] == "open") == ["missing_prerequisite", "unsupported"], [i["kind"] for i in again["issues"]])
    r.check("the definition only the removed file had is retired, not deleted", retired == ["Range"] and "Range" not in after, retired)
    r.check("the learner's evidence is intact after the rebuild", evidence_again == evidence, evidence_again)
    r.end_state = {"course_id": course, "skills": sorted(evidence), "evidence": evidence_again, "nodes": {n["label"]: n["status"] for n in everything.values()},
                   "open_issues": sorted(i["kind"] for i in again["issues"] if i["status"] == "open"), "next": told_again["why_this_question"]["reason"]}


# --- D: back after a restart and a day away ------------------------------------------------------------

def scenario_d(w, r):
    sid = w.keep["math_session"]
    r.say("  Continues A and B. First one step of the Python study plan, its first answer with a hint; then both")
    r.say("  tutors are restarted, a day passes on the simulated clock, and the learner comes back.")
    state = w.py("GET", "/state")
    w.py("POST", "/hint", {"turn": state["turn"], "plan": PLANS, "code": ""})
    day_one = []
    for _ in range(3):
        w.clock.jump(0.15, "the learner writes the next answer")
        title, state = state["title"], w.submit(w.solve(state))
        day_one.append({"exercise": title, "condition": state["history"][-1]["condition"], "next": state["title"],
                        "step_1_successes": state["plan"]["plan"]["steps"][0]["successes"]})
    states = card(w.py("GET", "/explain"), "py.object_state")
    r.step("Python, before the break: the first step of the study plan", "POST /hint once, POST /answer for each exercise", turns=day_one,
           object_state_counted=whys(states["counted"]), object_state_not_counted=whys(states["not_counted"]))
    r.check("the hinted answer was recorded as assisted and followed by an unaided check of the same skill",
            [t["condition"] for t in day_one] == ["assisted", "independent_unfamiliar", "independent_unfamiliar"]
            and day_one[0]["next"] == "Independent check \u00b7 Python syntax", day_one)
    r.check("the step moved only on unaided successes, and two of them finished it", [t["step_1_successes"] for t in day_one] == [0, 1, 2]
            and day_one[2]["next"].startswith("Study plan step 2"), day_one)
    r.check("the class question answered with help is still not counted", whys(states["not_counted"]) == ["assisted: not independent evidence"], states)
    draft = {"turn": state["turn"], "plan": "Handle the empty case first.", "code": w.solve(state).splitlines()[0] + "\n", "assisted": False, "mode": "independent"}
    w.py("POST", "/draft", draft)
    py_before, math_before = w.py("GET", "/state"), w.view(sid)
    rows_before = len(w.audit("math290", GOAL)["rows"])
    r.step("Record where both learners stopped", f"POST /draft; GET /state; GET {MATH}/study/<id>", python_exercise=py_before["title"], python_draft=py_before["draft"]["code"],
           math_question=math_before["question"]["prompt"], math_draft=math_before["draft"]["text"], math_session_status=math_before["status"])

    w.restart()
    w.clock.jump(25, "a day away; both applications were restarted on the same files")
    resumed = w.post(MATH + "/learn", {"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"})
    math_after, py_after = w.view(sid), w.py("GET", "/state")
    r.step("Come back: open both tutors again", f"POST {MATH}/learn (resumes); GET {MATH}/study/<id>; GET /state", math_resumed=resumed,
           math_question=math_after["question"]["prompt"], math_draft=math_after["draft"]["text"], python_exercise=py_after["title"],
           python_draft=py_after["draft"], python_due=[d["skill"] for d in py_after["due"]], python_recommended=py_after["recommended"])
    r.check("Math: the same session, question, phase and draft are back", resumed == {"id": sid, "resumed": True} and math_after["status"] == "active"
            and (math_after["question"], math_after["draft"], math_after["loop"]["phase"]) == (math_before["question"], math_before["draft"], math_before["loop"]["phase"]), resumed)
    r.check("Math: the open question is still unaided work, so the model views stay sealed", math_after["independent"] is True and w.get(MATH + "/explain") == {"sealed": True})
    r.check("Python: the same turn, exercise and server-side draft are back",
            (py_after["turn"], py_after["title"], py_after["prompt"]) == (py_before["turn"], py_before["title"], py_before["prompt"])
            and py_after["draft"] == {k: v for k, v in draft.items() if k != "turn"}, py_after["draft"])
    r.check("nothing was counted twice by the restart", len(w.audit("math290", GOAL)["rows"]) == rows_before and py_after["history"] == py_before["history"]
            and {f: v["n_effective"] for f, v in py_after["skills"].items()} == {f: v["n_effective"] for f, v in py_before["skills"].items()})
    r.check("Python: reviews are now due and the recommended next step is a delayed review", len(py_after["due"]) >= 1 and py_before["due"] == []
            and py_after["recommended"]["kind"] == "delayed_review", py_after["recommended"])

    seen = w.answer(sid, D_UNCUED)
    told = w.get(MATH + "/explain")
    mine = card(told, GOAL)
    estimate = next(e for e in w.get(MATH + "/learner-model")["estimates"] if e["skill_id"] == GOAL and e["dimension"] == "overall")
    r.step("Math: finish the saved question, a day after the last verified result", f"POST {MATH}/study/<id>/events {{kind: answer}}; GET {MATH}/explain",
           learner_wrote=D_UNCUED, feedback=seen["feedback"], counted=mine["counted"], not_counted=mine["not_counted"], retention=mine["retention"],
           next_review=estimate["review"], readiness=mine["readiness"], goal_loop=mine["external_gate"]["status"])
    r.check("Math: the new unaided result counts and the three earlier rows are all still there",
            [row["what"].split(",")[0] for row in mine["counted"]] == ["Gap", "Success", "Success"] and len(mine["not_counted"]) == 1, mine["counted"])
    r.check("Math: the helped success from day one is still not counted", whys(mine["not_counted"]) == ["assisted: not independent evidence"], mine["not_counted"])
    r.check("Math: retention is demonstrated and the next review is in 3 days", mine["retention"] == "demonstrated" and estimate["review"]["interval_days"] == 3, estimate["review"])
    r.check("Math: the goal loop's own rule now reports the goal ready", seen["status"] == "complete" and mine["external_gate"]["status"] == "ready", mine["external_gate"])

    turns, passed, failed = [], None, None
    state = py_after
    while not (passed and failed) and len(turns) < 8:
        chosen, focus = state["kind"], state["why"]["label"]
        flawed = chosen == "delayed_review" and focus == "Object state" and not failed
        w.clock.jump(0.1, "the learner writes the next answer")
        state = w.submit(w.solve(state, flawed=flawed))
        skill = state["skills"][focus]
        result = state["history"][-1]["observations"][focus]["result"]
        turns.append({"chosen_as": chosen, "skill": focus, "result": result, "retention": skill["retention"], "interval_days": skill["review"]["interval_days"],
                      "reason": state["history"][-1]["observations"][focus]["reason"] if result == "gap" else ""})
        if chosen == "delayed_review" and result == "success":
            passed = passed or turns[-1]
        if chosen == "delayed_review" and result == "gap":
            failed = turns[-1]
    states = card(w.py("GET", "/explain"), "py.object_state")
    r.step("Python: answer the saved exercise, then the delayed checks the tutor chooses", "POST /answer for each exercise", turns=turns,
           object_state_not_counted=whys(states["not_counted"]))
    r.check("Python: after the saved exercise the tutor itself chose delayed reviews", [t["chosen_as"] for t in turns[1:]] == ["delayed_review"] * (len(turns) - 1) and len(turns) >= 3, turns)
    r.check("Python: a passed delayed check gives retention 'demonstrated' and a 3-day interval", bool(passed) and (passed["retention"], passed["interval_days"]) == ("demonstrated", 3), passed)
    r.check("Python: a failed delayed check gives 'gap_observed' and the shortest interval, decided from the code itself",
            bool(failed) and (failed["skill"], failed["retention"], failed["interval_days"]) == ("Object state", "gap_observed", 1) and failed["reason"].startswith("Checked from the code"), failed)
    r.check("Python: the helped answer from day one is still recorded and still not counted", whys(states["not_counted"]) == ["assisted: not independent evidence"], states["not_counted"])

    w.clock.jump(73, "three more days away")
    told = w.get(MATH + "/explain")
    why, due = told["why_this_question"], [(d["label"], d["source"]) for d in told["due_reviews"]]
    review = w.post(MATH + "/learn", {"mode": "PROVE", "familiarity": "try", "mixed_review": True})["id"]
    opened = w.view(review)
    done = w.answer(review, D_REVIEW)
    told = w.get(MATH + "/explain")
    mine = card(told, GOAL)
    estimate = next(e for e in w.get(MATH + "/learner-model")["estimates"] if e["skill_id"] == GOAL and e["dimension"] == "overall")
    r.step("Math: three days later the application chooses the reassessment", f"GET {MATH}/explain; POST {MATH}/learn {{mixed_review: true}}; answer",
           why_before=why["reason"], inputs_before={k: why["inputs"].get(k) for k in ("n_effective", "retention", "due", "gate_due", "interval_days")}, due_before=due,
           review_question=opened["question"]["prompt"], phase=opened["loop"]["phase"], learner_wrote=D_REVIEW, feedback=done["feedback"],
           counted=len(mine["counted"]), not_counted=whys(mine["not_counted"]), next_review=estimate["review"], goal_loop=mine["external_gate"]["status"])
    r.check("Math: the selector's reason was a delayed review of this goal, which is listed as due", (why["rule"], why["skill_id"]) == ("delayed_review", GOAL)
            and any(source == "goal loop" for _, source in due), (why["rule"], due))
    r.check("Math: the cold review chose the goal itself, on a new task with no help", opened["loop"]["goal_id"] == GOAL and opened["loop"]["phase"] == "review"
            and opened["independent"] is True and opened["question"]["prompt"] != math_after["question"]["prompt"], opened["loop"])
    r.check("Math: the delayed success is counted, the goal is retained and the interval grew",
            len(mine["counted"]) == 4 and mine["external_gate"]["status"] == "retained" and estimate["review"]["interval_days"] == 6 and mine["readiness"]["state"] == "retained", estimate["review"])
    r.check("Math: every earlier record is still present and the helped one is still not counted", whys(mine["not_counted"]) == ["assisted: not independent evidence"]
            and [row["what"].split(",")[0] for row in mine["counted"]] == ["Gap", "Success", "Success", "Success"], mine["counted"])
    r.end_state = {"math": {"goal": GOAL, "counted": mine["counted"], "not_counted": mine["not_counted"], "retention": mine["retention"],
                            "review": estimate["review"], "readiness": mine["readiness"], "goal_loop": mine["external_gate"]["status"]},
                   "python": {"turns": turns, "skills": {f: {"retention": v["retention"], "interval_days": v["review"]["interval_days"], "n_effective": v["n_effective"]}
                                                         for f, v in state["skills"].items()}}}


# --- E: evidence and explanations ------------------------------------------------------------------------

def scenario_e(w, r):
    r.say("  Continues A, B and D. Both tutors are asked why; then the same question is asked during unaided work.")
    told = w.get(MATH + "/explain")
    why, mine = told["why_this_question"], card(told, GOAL)
    r.step("Math: ask why", "GET " + MATH + "/explain", why_this_question={k: why[k] for k in ("rule", "label", "reason", "applies_to")}, inputs=why["inputs"],
           estimate=mine["range_text"], counted=mine["counted"], not_counted=mine["not_counted"],
           uncertain=mine["uncertain"], readiness=mine["readiness"], goal_loop=mine["external_gate"], baseline=told["baseline"].get("note"))
    r.check("1. why this question: a named rule with its reason, for the next recommendation", bool(why["rule"] and why["reason"] and why["label"]) and "inputs" in why
            and isinstance(why["alternatives"], list) and why["applies_to"] in ("current_problem", "next_recommendation"), why["rule"])
    r.check("2. which observations counted and which did not, each with its reason", len(mine["counted"]) == 4 and all(row["why"] and row["what"] and row["when"] for row in mine["counted"] + mine["not_counted"])
            and whys(mine["not_counted"]) == ["assisted: not independent evidence"])
    r.check("3. what is uncertain: the share of AI grading is stated", any("AI grading" in line for line in mine["uncertain"]), mine["uncertain"])
    r.check("4. why ready: met clauses listed, with the goal loop's own status beside them", mine["readiness"]["state"] == "retained" and len(mine["readiness"]["met"]) >= 5
            and mine["readiness"]["unmet"] == [] and mine["external_gate"] == {**mine["external_gate"], "source": "goal_loop", "status": "retained"}, mine["readiness"])
    unseen = next(s for s in told["skills"] if s["n_effective"] == 0 and not s["not_counted"])
    r.check("4. why not ready: an unobserved skill says so", unseen["readiness"]["state"] == "unassessed" and unseen["readiness"]["unmet"] and unseen["range_text"].startswith("not enough evidence yet"), unseen["readiness"])
    base = told["baseline"]
    r.check("the estimates are labelled uncalibrated and no accuracy is claimed without enough scored predictions", told["calibrated"] is False and "not a prediction" in told["disclaimer"]
            and base["insufficient_data"] == (base["n"] < base["min_scored"]) and (base["scores"] is None) == base["insufficient_data"], base)
    r.check("no learner answer text is in the explanation", "3a + 2" not in json.dumps(told) and "Suppose f(a)" not in json.dumps(told))

    sid = w.post(MATH + "/learn", {"goal_id": GOAL2, "mode": "PROVE", "familiarity": "try"})["id"]
    sealed = [w.get(f"{MATH}/{view}") for view in ("explain", "learner-model", "knowledge-graph")]
    seen = w.answer(sid, E_AMBIGUOUS)
    still = w.get(MATH + "/explain")
    w.event(sid, "end")
    told = w.get(MATH + "/explain")
    other = card(told, GOAL2)
    r.step("Math: ask again during an unaided assessment; the answer cannot be graded with confidence", f"POST {MATH}/learn {{goal_id: {GOAL2}}}; GET the three model views; answer; end",
           during=sealed[0], learner_wrote=E_AMBIGUOUS, feedback=seen["feedback"], after_ending={"counted": other["counted"], "not_counted": other["not_counted"],
                                                                                                  "uncertain": other["uncertain"], "readiness": other["readiness"]})
    r.check("during unaided work all three model views answer exactly {sealed: true}", sealed == [{"sealed": True}] * 3 and still == {"sealed": True}, sealed)
    r.check("3. an uncertain grade is recorded, counted neither way, and named as uncertain", other["counted"] == [] and whys(other["not_counted"]) == ["not assessed or grade uncertain"]
            and any("could not be graded with confidence" in line for line in other["uncertain"]) and seen["feedback"].startswith("Assessment uncertain."), other)
    r.check("4. that skill stays unassessed and its goal status did not move", other["readiness"]["state"] == "unassessed" and other["external_gate"]["status"] == "unassessed", other["readiness"])

    shown = w.py("GET", "/explain")
    why = shown["why_this_question"]
    cards = {s["label"]: s for s in shown["skills"]}
    thin = [label for label, s in cards.items() if any("Thin evidence" in line for line in s["uncertain"])]
    lapsed = cards["Object state"]
    r.step("Python: ask why", "GET /explain", why_this_question={k: why[k] for k in ("rule", "label", "reason")}, inputs=why["inputs"],
           estimates={label: s["range_text"] for label, s in cards.items()}, thin_evidence=thin,
           object_state={"counted": lapsed["counted"], "not_counted": lapsed["not_counted"], "uncertain": lapsed["uncertain"], "readiness": lapsed["readiness"]},
           baseline=shown["baseline"].get("note"))
    r.check("1. Python: the open exercise has a rule, a reason and the numbers the rule read", bool(why["rule"] and why["reason"]) and why["rule"] != "none" and bool(why["inputs"]), why)
    r.check("2. Python: counted and uncounted rows carry their reasons", "assisted: not independent evidence" in whys(lapsed["not_counted"])
            and set(whys(lapsed["counted"])) == {"independent, new task family"}, lapsed["not_counted"])
    r.check("3. Python: thin evidence and a lapsed delayed check are each named", bool(thin)
            and any("latest delayed check showed a gap" in line for line in lapsed["uncertain"]), (thin, lapsed["uncertain"]))
    r.check("4. Python: the skill that failed its delayed check is not ready, and the unmet clause says why", lapsed["readiness"]["state"] == "not_ready"
            and "latest counted outcome is a gap" in lapsed["readiness"]["unmet"], lapsed["readiness"])
    base = shown["baseline"]
    r.check("Python: uncalibrated, and scores appear only with enough scored predictions", shown["calibrated"] is False and base["insufficient_data"] == (base["n"] < base["min_scored"])
            and (base["scores"] is None) == base["insufficient_data"], base)
    r.check("Python: no plan, code or grader reason is in the explanation", "total_minutes" not in json.dumps(shown) and "Start a total at 0" not in json.dumps(shown)
            and "Shown in the submitted work" not in json.dumps(shown))
    r.end_state = {"math": {"why": {k: told["why_this_question"][k] for k in ("rule", "label", "reason")}, "goal": mine["readiness"], "uncertain_goal": other["uncertain"],
                            "baseline": {k: told["baseline"][k] for k in ("n", "min_scored", "insufficient_data")}},
                   "python": {"why": {k: why[k] for k in ("rule", "label", "reason")}, "not_ready": lapsed["readiness"],
                              "baseline": {k: base[k] for k in ("n", "min_scored", "insufficient_data")}}}


# --- running --------------------------------------------------------------------------------------------

SCENARIOS = {
    "A": ("Math 290: reasoning right, a written step missing", scenario_a, ()),
    "B": ("Python: plan right, syntax wrong", scenario_b, ()),
    "C": ("A new course from uploaded material", scenario_c, ()),
    "D": ("Back after a restart and a day away", scenario_d, ("A", "B")),
    "E": ("Why: evidence and explanations", scenario_e, ("A", "B", "D")),
}


# Creating a course suspends an open assessment and marks it interrupted (the application's rule), and A leaves one
# open for D to come back to. So a full run does C last; on its own, C starts from an empty workspace.
ORDER = ("A", "B", "D", "E", "C")


def play(w, letter):
    if letter in w.reports:
        return w.reports[letter]
    title, run_it, needs = SCENARIOS[letter]
    for other in needs:
        play(w, other)
    report = Report(w, letter, title)
    w.say("")
    w.say(f"Scenario {letter}: {title}")
    broken = [n for n in needs if not w.reports[n].finished]
    if broken:      # a failed assertion in an earlier scenario is reported there; only a missing state stops this one
        report.check("the scenarios this one continues ran to their end: " + ", ".join(needs), False, broken)
    else:
        try:
            run_it(w, report)
            report.finished = True
            report.check("the scenario ran to its end", True)
        except Exception as exc:       # a step that cannot continue is a failed assertion, never a silent pass
            report.check("the scenario ran to its end", False, f"{type(exc).__name__}: {exc}")
    w.reports[letter] = report
    return report


def isolation(w):
    """Category (l): the two tutors keep separate files, and nothing outside the temporary directory changed."""
    checks = []

    def check(name, passed):
        checks.append({"name": name, "passed": bool(passed)})
        w.say(f"       [{'ok' if passed else 'FAILED'}] {name}")

    w.say("")
    w.say("Isolation")
    check("both tutors wrote only inside the temporary directory", w.root.resolve() in w.python_db.resolve().parents
          and w.root.resolve() in Path(w.app.state.store.root).resolve().parents and python_tutor.DB == w.python_db)
    if "A" in w.reports:
        check("the Math learner's proof is in the Math files and not in the Python tutor's file", bool(holds(w.math_dir, "3a + 2 = 3b + 2")) and not holds(w.python_db.parent, "3a + 2 = 3b + 2"))
    if "B" in w.reports:
        check("the Python learner's code is in the Python tutor's file and not in the Math files", bool(holds(w.python_db.parent, "def total_minutes(entries)")) and not holds(w.math_dir, "def total_minutes(entries)"))
    check("the real data files were not created or changed (size and time only; fails if the real tutor is in use meanwhile)", fingerprint() == w.before)
    return checks


def run(scenario="all", root=None, quiet=True):
    """Run one scenario (with the ones it continues) or all of them. Returns the JSON-serialisable report."""
    if scenario != "all" and scenario not in SCENARIOS:
        raise ValueError("scenario must be one of A, B, C, D, E or all")
    letters = list(ORDER) if scenario == "all" else [scenario]
    made = root is None
    root = Path(tempfile.mkdtemp(prefix="tutor-demo-run-", dir=SCRATCH) if made else root)
    lines = []

    def say(text):
        lines.append(text)
        if not quiet:
            print(text, flush=True)

    say(NOTICE)
    say("Simulated clock: starts at " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(START)) + "; every jump is printed. Data: a temporary directory.")
    if scenario == "all":
        say("Run order: A, B, D, E, C. Creating a course suspends an open assessment, and A leaves one open for D, so C runs last.")
    world = World(root, say)
    try:
        with world as w:
            for letter in letters:
                play(w, letter)
            checks = isolation(w)
            jumps = list(w.clock.jumps)
            reports = [w.reports[letter].body() for letter in SCENARIOS if letter in w.reports]
            for body in reports:
                body["requested"] = body["scenario"] in letters
    finally:
        if made:
            shutil.rmtree(root, ignore_errors=True)
    passed = all(body["passed"] for body in reports) and all(c["passed"] for c in checks)
    say("")
    for body in reports:
        say(f"Scenario {body['scenario']}: {'passed' if body['passed'] else 'FAILED'} "
            f"({sum(a['passed'] for a in body['assertions'])} of {len(body['assertions'])} assertions)" + ("" if body["requested"] else " [run as a prerequisite]"))
    say("Isolation: " + ("passed" if all(c["passed"] for c in checks) else "FAILED"))
    say("Result: " + ("all assertions passed. " if passed else "AT LEAST ONE ASSERTION FAILED. ") + "These are checks of application behaviour on scripted inputs, not of learning.")
    return {"notice": NOTICE, "simulated_time": True, "clock": {"start": START, "jumps": jumps}, "provider": "tutor.demo_provider.DemoProvider (scripted fake)",
            "evidence_of_learning": False, "requested": letters, "scenarios": reports, "isolation": checks, "passed": passed,
            "data": "temporary directory, deleted" if made else str(root), "transcript": lines}


def serve(root, ports=(8765, 8766)):
    """Both applications on loopback, on throwaway data, with the fake provider. Ctrl+C stops them."""
    import socket
    import uvicorn
    for port in ports:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                print(f"Port {port} is already in use, perhaps by the real tutor. Stop that program or pass --ports.")
                return 1
    root = Path(root)
    (root / "python").mkdir(parents=True, exist_ok=True)
    python_tutor.DB, python_tutor.model, python_tutor._cores = root / "python" / "asia_tutor.sqlite3", DemoProvider(python_script()), {}
    config.EXAMPLE = root / "no-example"              # opening Math 290 in the browser imports no supplied history
    servers = [uvicorn.Server(uvicorn.Config(create_app(root / "math", DemoProvider(MATH_SCRIPT)), host="127.0.0.1", port=ports[0], log_level="warning")),
               uvicorn.Server(uvicorn.Config(python_tutor.app, host="127.0.0.1", port=ports[1], log_level="warning"))]
    threads = [threading.Thread(target=server.run, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    print(NOTICE)
    print(f"Math tutor:   http://127.0.0.1:{ports[0]}   (no password; fake provider; data in {root})")
    print(f"Python tutor: http://127.0.0.1:{ports[1]}")
    print("The real clock applies from here on; records written by a scenario carry simulated dates in 2030. Press Ctrl+C to stop.", flush=True)
    try:
        while all(thread.is_alive() for thread in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    for server in servers:
        server.should_exit = True
    for thread in threads:
        thread.join(timeout=5)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline walkthrough of both tutors on a fake model and a simulated clock.")
    parser.add_argument("--scenario", choices=[*SCENARIOS, "all"], help="default: all, or none with --serve")
    parser.add_argument("--json", metavar="OUT", help="write the full report to this file")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory and print its path")
    parser.add_argument("--serve", action="store_true", help="afterwards, serve both applications on loopback from the same data")
    parser.add_argument("--ports", default="8765,8766", metavar="MATH,PYTHON", help="loopback ports for --serve (default 8765,8766)")
    args = parser.parse_args(argv)
    ports = tuple(int(port) for port in args.ports.split(",")) if re.fullmatch(r"\d{2,5},\d{2,5}", args.ports) else parser.error("--ports takes two numbers, such as 8765,8766")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(tempfile.mkdtemp(prefix="tutor-demo-run-", dir=SCRATCH))
    code = 0
    try:
        if args.scenario or not args.serve:
            report = run(args.scenario or "all", root=root, quiet=False)
            report["data"] = str(root) if args.keep or args.serve else "temporary directory, deleted"
            code = 0 if report["passed"] else 1
            if args.json:
                Path(args.json).write_text(json.dumps(report, indent=1, ensure_ascii=True, default=str), encoding="utf-8")
                print("Report written to " + args.json)
        if args.serve:
            code = serve(root, ports) or code
    finally:
        if args.keep:
            print("Kept: " + str(root))
        else:
            shutil.rmtree(root, ignore_errors=True)
    return code


if __name__ == "__main__":
    status = main()
    if SCRATCH and not any(SCRATCH.glob("tutor-demo-run-*")):
        shutil.rmtree(SCRATCH, ignore_errors=True)
    sys.exit(status)
