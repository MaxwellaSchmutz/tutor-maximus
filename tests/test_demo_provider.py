"""The offline provider is deterministic, strict about unknown prompts and never uses the network."""
import json
import re
import socket
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tutor.ai import AIUnavailable
from tutor.demo_provider import DEFAULTS, DIMENSIONS, KEY_CANARY, SOLUTION_CANARY, DemoProvider, dimensions
from tutor.server import create_app

ROOT = Path(__file__).resolve().parents[1]
PLANNED = {"asia_assess", "asia_practice", "asia_hint", "kg_consolidate", "kg_conflict_check",
           "source_digest_flash", "source_digest_pro"}
# Minimal synthetic contexts with the keys each caller really sends.
CONTEXTS = {
    "comprehension_prepare": {"mode": "LEARN", "count": 4, "needed_stage": "explain", "exercise_kind": "proof",
                              "accessed_book_pages": [{"id": "page-1"}]},
    "goal_prepare": {"phase": "original", "independent": False, "focus": "the definition", "book_pages": [],
                     "goal_contract": {"id": "m290.synthetic", "target": "Decide injectivity."}},
    "comprehension_grade": {"response": "Take a and b with equal images.\nThen a equals b."},
    "rubric_grade": {"prompt": "p", "rubric": "r", "response": "Take a and b with equal images."},
    "conversation_plan": {"daily_goal": "composition"},
    "conversation_reply": {"learner_message": "I think the composite is injective."},
    "course_preparation": {"course": {"title": "Synthetic Statistics"}},
    "source_digest_flash": {"source": "notes.txt", "role": "notes",
                            "parts": [{"id": "P1", "text": "A sample mean averages observed values."}, {"id": "P2", "image_number": 1}]},
    "source_digest_pro": {"source": "notes.txt", "nodes": [{"id": "N1", "topics": ["sample"]}, {"id": "N2", "topics": ["mean", "sample"]}]},
    "kg_consolidate": {"existing": [{"id": "stats.mean", "label": "Mean", "kind": "concept"}],
                       "units": [{"page_id": "pg1", "summary": "Defines the mean.", "topics": ["mean"], "definitions": ["sample mean"]},
                                 {"page_id": "pg2", "summary": "Uses the mean.", "topics": ["mean", "spread"]}]},
    "asia_assess": {"problem": "Write total(xs).", "factors": ["Algorithm", "Python syntax", "Recursion"],
                    "plan": "Add each value to a running total.", "python": "def total(xs):\n    return sum(xs)\n", "parser_error": None},
    "asia_practice": {"focus": "Python syntax", "recent": ["Write total(xs)."]},
    "asia_hint": {"plan": "Add values.", "code": "def total(xs) return 1", "parser_error": "Line 1: expected ':'"},
}


def call(provider, purpose, context):
    return provider.complete(purpose, "system prompt", context, max_tokens=100)


@pytest.mark.parametrize("purpose", sorted(CONTEXTS))
def test_same_input_gives_same_output_on_fresh_and_reused_providers(purpose):
    first, second = DemoProvider(), DemoProvider()
    a = call(first, purpose, CONTEXTS[purpose])
    assert a == call(second, purpose, CONTEXTS[purpose]) == call(first, purpose, CONTEXTS[purpose])
    assert json.loads(json.dumps(a)) == a           # plain JSON, as a real provider returns
    assert first.calls == [(purpose, CONTEXTS[purpose])] * 2


def test_generated_task_family_depends_on_the_context():
    ai = DemoProvider()
    base = CONTEXTS["goal_prepare"]
    one = call(ai, "goal_prepare", base)["questions"][0]
    two = call(ai, "goal_prepare", {**base, "focus": "a different obstacle"})["questions"][0]
    assert one["family"] != two["family"] and one["prompt"] != two["prompt"]
    assert one["solution"] == SOLUTION_CANARY and len(one["hints"]) == 5


def test_unscripted_purpose_raises_assertion_error():
    ai = DemoProvider()
    with pytest.raises(AssertionError, match="Unscripted purpose brand_new_prompt"):
        call(ai, "brand_new_prompt", {})
    assert ai.calls == [("brand_new_prompt", {})]


def test_script_entries_callable_list_and_dict():
    seen = []
    script = {"connection_test": lambda context: seen.append(context) or {"connected": False, "echo": context["task"]},
              "lesson_critique": [{"acceptable": False}, {"acceptable": True}],
              "brand_new_prompt": {"value": [1, 2]}}
    ai = DemoProvider(script)
    assert call(ai, "connection_test", {"task": "t"}) == {"connected": False, "echo": "t"} and seen == [{"task": "t"}]
    assert [call(ai, "lesson_critique", {})["acceptable"] for _ in range(2)] == [False, True]
    with pytest.raises(AssertionError, match="exhausted"):
        call(ai, "lesson_critique", {})
    assert len(script["lesson_critique"]) == 2      # the caller's script is not consumed
    result = call(ai, "brand_new_prompt", {})
    result["value"].append(3)                        # a caller mutating a result cannot change the next one
    assert call(ai, "brand_new_prompt", {}) == {"value": [1, 2]}
    assert call(ai, "course_pack_critique", {}) == {"acceptable": True, "issues": []}   # unscripted purposes keep defaults


def test_fail_raises_ai_unavailable_for_named_purposes_only():
    ai = DemoProvider(fail={"asia_practice"})
    with pytest.raises(AIUnavailable):
        call(ai, "asia_practice", CONTEXTS["asia_practice"])
    assert call(ai, "connection_test", {}) == {"connected": True}
    assert [p for p, _ in ai.calls] == ["asia_practice", "connection_test"]
    ai.fail.discard("asia_practice")                 # an outage can end mid-test
    assert call(ai, "asia_practice", CONTEXTS["asia_practice"])["task"].strip()
    everything = DemoProvider({"connection_test": {"connected": True}}, fail={"*"})
    with pytest.raises(AIUnavailable):
        call(everything, "connection_test", {})


def test_defaults_cover_every_purpose_in_the_application_source():
    used = set()
    for path in [*sorted((ROOT / "tutor").glob("*.py")), ROOT / "python_tutor.py"]:
        if path.name != "demo_provider.py":
            used |= set(re.findall(r"""complete\(\s*['"]([a-z_]+)['"]""", path.read_text(encoding="utf-8-sig")))
    assert len(used) > 40                            # the scan really found the call sites
    assert not (used | PLANNED) - set(DEFAULTS)


def test_grader_defaults_follow_the_fixture_convention_and_quote_literally():
    ai = DemoProvider()
    good = "Take a and b with equal images.\nThen a equals b."
    for text, correct, uncertain in ((good, True, False), ("a bad step", False, False), ("uncertain reading", True, True)):
        verdict = call(ai, "comprehension_grade", {"response": text})
        assert (verdict["correct"], verdict["complete"], verdict["uncertain"]) == (correct, correct, uncertain)
        assert set(verdict["dimensions"]) == set(DIMENSIONS)
        for d in verdict["dimensions"].values():
            assert d["result"] in ("ok", "gap", "unknown")
            assert d["quote"] in text and (d["quote"] or d["result"] == "unknown")
    assert {d["result"] for d in call(ai, "comprehension_grade", {"response": good})["dimensions"].values()} == {"ok"}
    bad = call(ai, "comprehension_grade", {"response": "a bad step"})
    assert bad["dimensions"]["conceptual"] == {"result": "gap", "quote": "bad"} and bad["broken_quote"] == "bad"
    assert {d["result"] for d in call(ai, "comprehension_grade", {"response": "uncertain reading"})["dimensions"].values()} == {"unknown"}
    rubric = call(ai, "rubric_grade", {"response": "a bad step"})
    assert (rubric["correct"], rubric["error_tag"], rubric["first_unsupported_quote"]) == (False, "unsupported_step", "bad")
    assert isinstance(rubric["criteria"], dict)
    review = call(ai, "conversation_independent_review", {"response": good, "requested_specific_requirement": None})
    assert review["valid"] and review["complete"] and review["uncertain"] is False and review["assesses_requirement"] is False


def test_dimensions_helper_never_emits_a_quote_that_is_not_in_the_text():
    text = "Let x be an integer.\nThen x*x is odd."
    made = dimensions(text, gaps=("notation",), unknown=("communication",), quotes={"notation": "x*x is odd", "procedural": "not present"})
    assert made["conceptual"] == {"result": "ok", "quote": "Let x be an integer."}
    assert made["notation"] == {"result": "gap", "quote": "x*x is odd"}
    assert made["procedural"] == {"result": "unknown", "quote": ""}       # a non-literal quote downgrades
    assert made["communication"] == {"result": "unknown", "quote": ""}
    assert {d["result"] for d in dimensions("").values()} == {"unknown"}


def test_python_defaults_satisfy_the_python_tutor_rules():
    ai = DemoProvider()
    context = CONTEXTS["asia_assess"]
    review = call(ai, "asia_assess", context)
    assert set(review["observations"]) == set(context["factors"]) and review["feedback"].strip()
    for o in review["observations"].values():
        assert o["result"] == "success" and o["quote"] and (o["quote"] in context["plan"] or o["quote"] in context["python"])
    broken = call(ai, "asia_assess", {**context, "python": "def total(xs) return 1", "parser_error": "Line 1: expected ':'"})
    assert broken["observations"]["Python syntax"]["result"] == "gap" and broken["observations"]["Algorithm"]["result"] == "success"
    blank = call(ai, "asia_assess", {**context, "python": ""})
    assert blank["observations"]["Python syntax"] == {"result": "unknown", "quote": "", "reason": "Nothing was submitted for this factor."}
    assert "Python syntax" in call(ai, "asia_practice", CONTEXTS["asia_practice"])["task"]
    assert "expected ':'" in call(ai, "asia_hint", CONTEXTS["asia_hint"])["hint"]


def test_source_and_knowledge_defaults_are_schema_valid():
    ai = DemoProvider()
    flash = call(ai, "source_digest_flash", CONTEXTS["source_digest_flash"])
    assert [u["id"] for u in flash["units"]] == ["P1", "P2"] and all(u["summary"].strip() for u in flash["units"])
    pro = call(ai, "source_digest_pro", CONTEXTS["source_digest_pro"])
    assert pro["input_ids"] == ["N1", "N2"] and pro["topics"] == ["sample", "mean"] and pro["summary"].strip()
    graph = call(ai, "kg_consolidate", CONTEXTS["kg_consolidate"])
    nodes = {(n["kind"], n["label"]): n for n in graph["nodes"]}
    assert set(nodes) == {("concept", "mean"), ("definition", "sample mean"), ("concept", "spread")}
    assert nodes[("concept", "mean")]["id"] == "stats.mean" and nodes[("concept", "mean")]["sources"] == ["pg1", "pg2"]
    assert "id" not in nodes[("concept", "spread")] and nodes[("concept", "spread")]["sources"] == ["pg2"]
    assert all(n["dimension"] in DIMENSIONS and n["requires"] == [] for n in graph["nodes"]) and graph["expectations"] == []
    assert call(ai, "kg_conflict_check", {}) == {"verdict": "consistent", "quotes": []}


@pytest.fixture
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("The offline provider must not open a network connection.")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def boot(tmp_path, ai):
    app = create_app(tmp_path, ai)
    client = TestClient(app)
    client.__enter__()
    return app, client


def test_app_boots_and_health_never_calls_the_provider(tmp_path, offline):
    ai = DemoProvider()
    app, client = boot(tmp_path, ai)
    try:
        health = client.get("/health")
        assert health.status_code == 200 and health.json()["status"] == "ok"
        assert app.state.ai is ai and ai.calls == []
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        assert client.post("/api/provider/test").json() == {"connected": True, "model": "demo-fake"}
    finally:
        client.__exit__(None, None, None)


def test_goal_loop_runs_on_defaults_without_leaking_the_private_solution(tmp_path, offline):
    ai = DemoProvider()
    app, client = boot(tmp_path, ai)
    try:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        started = client.post("/api/courses/math290/learn", json={"familiarity": "new", "mode": "LEARN", "goal_id": "m290.injectivity_proofs"})
        assert started.status_code == 200, started.text
        base = "/api/courses/math290/study/" + started.json()["id"]
        view = client.get(base).json()
        assert view["status"] == "active" and view["question"]["prompt"].startswith("For sample")
        assert SOLUTION_CANARY not in json.dumps(view)
        sent = client.post(base + "/events", json={"kind": "answer", "event_id": "demo-1", "expected_revision": view["revision"], "text": "valid argument"})
        assert sent.status_code == 200, sent.text
        after = client.get(base).json()
        assert after["feedback"].startswith("Valid and complete") and not after["error"]
        assert {"goal_prepare", "goal_content_check", "comprehension_grade"} <= {p for p, _ in ai.calls}
    finally:
        client.__exit__(None, None, None)


def test_new_subject_is_prepared_and_chat_replies_on_defaults(tmp_path, offline):
    ai = DemoProvider()
    app, client = boot(tmp_path, ai)
    try:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        made = client.post("/api/courses", json={"title": "Synthetic Statistics", "goal": "Learn the sample mean"})
        assert made.status_code == 200, made.text
        course = made.json()["id"]
        job = next(j for j in client.get("/api/jobs").json() if j["id"] == made.json()["job_id"])
        assert job["status"] == "done" and job["result"]["items"] == 10
        store = app.state.store
        assert store.one("SELECT status FROM courses WHERE id=?", (course,))["status"] == "ready"
        assert [s["label"] for s in store.rows("SELECT label FROM skills WHERE course_id=? ORDER BY position", (course,))] == [
            "Core ideas of Synthetic Statistics", "Applying Synthetic Statistics"]
        assert SOLUTION_CANARY not in json.dumps(store.rows("SELECT * FROM items WHERE course_id=?", (course,)))
        session = client.post(f"/api/courses/{course}/chat-session/initialize", json={"event_id": "init"}).json()["session"]
        chat = f"/api/courses/{course}/chat-session/{session['id']}"
        planned = client.post(chat + "/messages", json={"message": "Today's goal is the sample mean", "event_id": "goal"})
        assert planned.status_code == 200, planned.text
        plan = client.get(chat).json()
        plan = plan.get("session", plan)
        assert not plan.get("pending") and [s["title"] for s in plan["plan"]["steps"]] == ["Work on: the sample mean", "Check it without help"]
        said = client.post(chat + "/messages", json={"message": "I would add the values first.", "event_id": "turn"})
        assert said.status_code == 200, said.text
        view = client.get(chat).json()
        view = view.get("session", view)
        assert not view.get("pending") and view["messages"][-1]["role"] == "assistant"
        assert view["messages"][-1]["content"] == "Noted. What is your next step?"
        assert not view["progress"]["independent_successes"]          # a neutral reply awards nothing
        assert {"course_preparation", "course_pack_critique", "conversation_plan", "conversation_reply", "conversation_review"} <= {p for p, _ in ai.calls}
    finally:
        client.__exit__(None, None, None)
        app.state.source_digests.close()


def test_import_default_keeps_the_source_key_out_of_the_visible_items():
    result = DemoProvider().complete("historical_import", "", {"text": "Q1 synthetic prompt", "skills": [{"id": "c.core"}]})
    item = result["items"][0]
    assert item["official_key"] == KEY_CANARY and item["skill_id"] == "c.core" and item["uncertain"] is True
    assert KEY_CANARY not in json.dumps({k: v for k, v in item.items() if k != "official_key"})
