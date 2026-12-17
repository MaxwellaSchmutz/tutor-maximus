"""The Math app's view of the shared core: model routes, the starting-point check, preparation and chat controls.

Everything here is synthetic. The model is tutor.demo_provider.DemoProvider; nothing touches
the network or the operator's data. Chat threads for Math 290 are inserted directly so that
no test depends on whether a private example transcript exists on this machine.
"""
import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

from tutor import conversation as conversation_module
from tutor import demo_provider, goals290, kgraph, learner_model, ledger, server
from tutor.db import dumps
from tutor.demo_provider import DemoProvider
from tutor.goal_report import estimate_card
from tutor.server import create_app

DAY = 86400
GOAL = "m290.injectivity_proofs"
VIEWS = ("learner-model", "explain", "knowledge-graph")
QUOTE_CANARY = "QUOTECANARY-learner-wrote-this"
KEY_CANARY = "KEYCANARY-the-answer-is-forty-two"


class Killed(BaseException):
    """Stands in for the process dying during a model call: nothing in the application catches it."""


@pytest.fixture
def boot(tmp_path):
    opened = []

    def start(ai=None, signed_in=True):
        app = create_app(tmp_path, ai or DemoProvider())
        client = TestClient(app)
        client.__enter__()
        opened.append(client)
        if signed_in:
            client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        return app, client

    yield start
    for client in opened:
        client.__exit__(None, None, None)       # the lifespan closes the source-map workers


def open_thread(app, course="math290", mode="LEARN", problem="", parked=(), sid="thread-1", **state):
    """An open chat thread, as initialize() leaves it, with an optional open problem."""
    now = time.time()
    episode = "episode-open" if problem else None
    body = {"context_id": episode or "context-1", "episode_id": episode, "current_problem": problem, "last_justified": "",
            "next_obstacle": "", "problem_status": "open" if problem else "none", "problem_started": False, "pending": None,
            "pending_reading": None, "detour": None, "homework": "", "parked_problems": list(parked), **state}
    plan = {"steps": [{"id": "step-1", "title": "Work the saved problem", "note": "", "status": "current"}], "current_step": "step-1", "parking_lot": []}
    timer = {"duration_seconds": 1800, "elapsed": 0, "running_since": now, "break_started": None}
    store = app.state.store
    store.execute("INSERT INTO chat_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, course, mode, "active", "Understand injective maps.", "", dumps(plan), dumps(body), dumps(timer), 0, now, now))
    if problem:
        store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (episode, sid, course, problem, "synthetic", mode, "", "", "[]", dumps(["guided teaching"]), "unassessed", 0, 0, now, None, None, 1))
    return sid


def say(client, sid, message, event_id, course="math290"):
    sent = client.post(f"/api/courses/{course}/chat-session/{sid}/messages", json={"message": message, "event_id": event_id})
    assert sent.status_code == 200, sent.text
    return sent.json()["session"]


def observe(store, skill_id, source_id, outcome="success", condition="independent_unfamiliar", created=None, course="math290", **fields):
    values = dict(obs_id="", course_id=course, skill_id=skill_id, dimension="overall", facet="", source="demo", source_id=source_id,
                  family="family:" + source_id, outcome=outcome, condition=condition, phase="test", level="standard", grader="ai_single",
                  grader_model="demo-fake", rubric_version="test-1", quote=QUOTE_CANARY, reason=QUOTE_CANARY, detail=None,
                  created=time.time() if created is None else created)
    values.update(fields)
    with store.transaction() as c:
        assert ledger.record(c, ledger.Observation(**values))


def statuses(store, course="math290"):
    return store.rows("SELECT m.goal_id,m.status,m.retention,m.review_due FROM goal_model m JOIN performance_goals g ON g.id=m.goal_id "
                      "WHERE g.course_id=? ORDER BY m.goal_id", (course,))


def purposes(ai):
    return [purpose for purpose, _ in ai.calls]


# --- read-only model routes ---------------------------------------------------------------------

def test_model_views_need_a_session(boot):
    _, client = boot(signed_in=False)
    for view in VIEWS:
        assert client.get("/api/courses/math290/" + view).status_code == 401
    assert client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "d"}).status_code == 401


def test_model_views_answer_only_sealed_during_prove(boot):
    app, client = boot()
    observe(app.state.store, GOAL, "a1")
    for view in VIEWS:
        assert client.get("/api/courses/math290/" + view).json()["sealed"] is False
    open_thread(app, mode="PROVE", problem="Prove that the synthetic map is injective.")
    for view in VIEWS:
        answer = client.get("/api/courses/math290/" + view)
        assert answer.status_code == 200 and answer.json() == {"sealed": True}
    # Other learning material of the course stays closed while the independent work is open.
    assert client.get("/api/courses/math290/learning-path").status_code == 403


def test_model_views_are_also_sealed_by_an_independent_attempt_in_the_earlier_workspace(boot):
    app, client = boot()
    started = client.post("/api/courses/math290/learn", json={"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"})
    assert started.status_code == 200, started.text
    for view in VIEWS:
        assert client.get("/api/courses/math290/" + view).json() == {"sealed": True}


def test_model_views_of_an_unknown_course_are_not_found(boot):
    _, client = boot()
    for view in VIEWS:
        assert client.get("/api/courses/no-such-course/" + view).status_code == 404


def test_explain_payload_answers_the_four_questions_without_quoting_the_learner(boot):
    app, client = boot()
    store, now = app.state.store, time.time()
    observe(store, GOAL, "a1", created=now - 600)
    observe(store, GOAL, "a2", outcome="unknown", created=now - 300)
    observe(store, GOAL, "a3", condition="assisted", created=now - 100)       # the latest attempt: a success with help
    payload = client.get("/api/courses/math290/explain").json()
    assert payload["sealed"] is False and payload["calibrated"] is False
    assert "not a prediction of exam performance" in payload["disclaimer"] and payload["assumptions"]
    # 1. Why this question: the rule, its reason and the numbers it read.
    why = payload["why_this_question"]
    assert why["rule"] == "independent_check" and why["skill_id"] == GOAL and why["label"] and why["reason"]
    assert why["applies_to"] == "next_recommendation" and "inputs" in why and isinstance(why["alternatives"], list)
    # 2. Which observations counted and which did not, each with its reason.
    card = next(s for s in payload["skills"] if s["skill_id"] == GOAL)
    assert [row["why"] for row in card["counted"]] == ["independent, new task family"]
    assert sorted(row["why"] for row in card["not_counted"]) == ["assisted: not independent evidence", "not assessed or grade uncertain"]
    # 3. What is uncertain.
    assert any("Thin evidence" in line for line in card["uncertain"]) and any("Retention is untested" in line for line in card["uncertain"])
    assert any("could not be graded with confidence" in line for line in card["uncertain"])
    assert any("AI grading" in line for line in card["uncertain"])
    # 4. Why ready or not ready: the advisory rule's clauses, with the goal loop's own gate beside them.
    assert card["readiness"]["state"] == "not_ready" and "needs a second task family" in card["readiness"]["unmet"]
    assert card["external_gate"]["source"] == "goal_loop" and card["external_gate"]["status"] == "unassessed"
    assert payload["baseline"]["insufficient_data"] is True and payload["baseline"]["scores"] is None
    assert len(payload["skills"]) == 35 and "%" not in card["range_text"].split("(")[0]
    assert QUOTE_CANARY not in json.dumps(payload)


def test_learner_model_route_lists_every_skill_with_ranges_and_no_learner_text(boot):
    app, client = boot()
    observe(app.state.store, GOAL, "a1")
    payload = client.get("/api/courses/math290/learner-model").json()
    assert payload["sealed"] is False and payload["calibrated"] is False and payload["model_version"] == "beta-1" and payload["assumptions"]
    overall = {e["skill_id"]: e for e in payload["estimates"] if e["dimension"] == "overall"}
    assert len(overall) == 35 and all(e["calibrated"] is False for e in payload["estimates"])
    seen, unseen = overall[GOAL], overall["m290.relation_diagrams"]
    assert (seen["n_effective"], seen["successes"], seen["evidence"]) == (1, 1, "thin") and seen["lo"] < seen["mean"] < seen["hi"]
    assert seen["range_text"].startswith("not enough evidence yet (1 independent observation")
    assert unseen["n_effective"] == 0 and unseen["range_text"] == "not enough evidence yet (no independent observation)"
    assert QUOTE_CANARY not in json.dumps(payload)


def test_knowledge_graph_route_serves_the_public_view_of_the_seeded_course(boot):
    app, client = boot()
    payload = client.get("/api/courses/math290/knowledge-graph").json()
    assert payload["sealed"] is False and payload["course_id"] == "math290" and payload["build"]["origin"] == "seed"
    skills = [n for n in payload["nodes"] if n["kind"] == "skill"]
    assert len(skills) == 35 and all(n["id"].startswith("m290.") and n["pages"] == [] for n in skills)
    assert any(e["kind"] == "prerequisite" for e in payload["edges"])
    assert "design" not in json.dumps([n["body"] for n in payload["nodes"]])


# --- preparation: source maps, course map, practice -------------------------------------------------

def upload(client, course, name, text, role):
    raw = text.encode("utf-8")
    base = f"/api/courses/{course}/context-uploads"
    made = client.post(base, json={"name": name, "size": len(raw), "role": role})
    assert made.status_code == 200, made.text
    upload_id = made.json()["upload"]["id"]
    sent = client.put(f"{base}/{upload_id}", content=raw, headers={"upload-offset": "0", "x-chunk-sha256": hashlib.sha256(raw).hexdigest()})
    assert sent.status_code == 200, sent.text
    assert client.post(f"{base}/{upload_id}/complete").status_code == 200
    assert client.get(f"{base}/{upload_id}").json()["upload"]["status"] == "ready"


def new_course(client):
    made = client.post("/api/courses", json={"title": "Intro Statistics", "goal": "Describe a data set", "defer_prepare": True})
    assert made.status_code == 200 and made.json()["job_id"] is None
    course = made.json()["id"]
    upload(client, course, "week1.md", "The median is the middle value of the sorted sample.", "book")
    upload(client, course, "week2.txt", "Variance measures the spread of values around the sample mean.", "notes")
    upload(client, course, "answers.txt", KEY_CANARY, "key")
    return course


def prepare(client, course):
    queued = client.post(f"/api/courses/{course}/prepare")
    assert queued.status_code == 200, queued.text
    return next(j for j in client.get("/api/jobs").json() if j["id"] == queued.json()["job_id"])


ASIDE_CANARY = "Asidecanary"


def test_material_set_aside_after_a_build_is_not_shown_assessed_or_named_to_the_model(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store = app.state.store
    course = client.post("/api/courses", json={"title": "Intro Statistics", "goal": "Describe a data set", "defer_prepare": True}).json()["id"]
    upload(client, course, "week1.md", "The median is the middle value of the sorted sample.", "book")
    upload(client, course, "private.txt", ASIDE_CANARY + " zebra quokka is a synthetic measure nobody should see.", "notes")
    assert prepare(client, course)["status"] == "done"
    base = f"/api/courses/{course}"
    shown = lambda: json.dumps([client.get(f"{base}/{view}").json() for view in VIEWS])
    assert ASIDE_CANARY.lower() in shown().lower()                              # it is in the map while it is included
    nodes = store.one("SELECT COUNT(*) AS n FROM kg_nodes WHERE course_id=? AND status='active'", (course,))["n"]
    private = next(u["id"] for u in client.get(f"{base}/context-uploads").json()["uploads"] if u["name"] == "private.txt")
    aside = client.post(f"{base}/context-uploads/{private}/defer", json={"deferred": True})
    assert aside.status_code == 200 and aside.json()["upload"]["deferred"] is True
    # No rebuild has run: the rows are still stored, but nothing this app shows, assesses or sends carries the text.
    assert store.one("SELECT COUNT(*) AS n FROM kg_nodes WHERE course_id=? AND status='active'", (course,))["n"] == nodes
    assert ASIDE_CANARY.lower() not in shown().lower()
    graph = client.get(f"{base}/knowledge-graph").json()
    assert graph["nodes"] and all(n["pages"] for n in graph["nodes"]) and {p["source"] for n in graph["nodes"] for p in n["pages"]} == {"week1.md"}
    before = len(ai.calls)
    started = client.post(f"{base}/chat-session/diagnostic", json={"event_id": "check-1"})
    assert started.status_code == 200, started.text
    session = started.json()["session"]
    row = app.state.conversation.row(session["id"])
    assert ASIDE_CANARY.lower() not in (row["goal"] + json.dumps(row["state"]["diagnostic"]) + json.dumps(session)).lower()
    assert ASIDE_CANARY.lower() not in json.dumps([c for _, c in ai.calls[before:]]).lower()
    assert before < len(ai.calls)
    # Taking it back in restores the view at once.
    store.execute("UPDATE chat_sessions SET status='ended' WHERE id=?", (session["id"],))
    assert client.post(f"{base}/context-uploads/{private}/defer", json={"deferred": False}).status_code == 200
    assert ASIDE_CANARY.lower() in json.dumps(client.get(f"{base}/knowledge-graph").json()).lower()


def test_prepare_job_on_a_two_file_course_yields_a_graph_skills_and_goals(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, course = app.state.store, new_course(client)
    job = prepare(client, course)
    assert job["status"] == "done" and job["result"]["skills_from"] == "knowledge_graph" and job["result"]["items"] == 10
    stages = {s["name"]: s for s in job["result"]["stages"]}
    assert list(stages) == ["source_maps", "knowledge_graph", "validate", "skills", "practice"]
    assert stages["source_maps"] == {"name": "source_maps", "status": "done", "ready": 3, "partial": 0, "failed": 0, "total": 3}
    assert stages["knowledge_graph"]["status"] == "complete" and stages["knowledge_graph"]["added"] > 0
    assert stages["validate"]["skills"] == 2 and stages["validate"]["nodes"] == stages["knowledge_graph"]["added"]
    assert stages["skills"] == {"name": "skills", "status": "done", "saved": 2} and stages["practice"]["status"] == "done"
    assert store.one("SELECT status FROM courses WHERE id=?", (course,))["status"] == "ready"
    # The graph, with its page references, is what the learner sees; nothing of the answer key is in it.
    shown = client.get(f"/api/courses/{course}/knowledge-graph").json()
    assert shown["build"]["origin"] == "extracted" and shown["issues"] == []
    nodes = {n["label"]: n for n in shown["nodes"]}
    assert {n["label"] for n in shown["nodes"] if n["kind"] == "skill"} == {"Work with median", "Work with variance"}
    assert nodes["median"]["kind"] == "concept" and [p["source"] for p in nodes["median"]["pages"]] == ["week1.md"]
    assert all(n["pages"] and all(set(p) == {"id", "source_id", "source", "role", "page", "pdf_page", "has_image"} for p in n["pages"])
               for n in shown["nodes"])
    assert {p["source"] for n in shown["nodes"] for p in n["pages"]} == {"week1.md", "week2.txt"}
    assert KEY_CANARY not in json.dumps(shown) and KEY_CANARY not in json.dumps([c for p, c in ai.calls if p.startswith(("kg_", "course_"))])
    # Skills and goals come from the graph's skill nodes; no definition of them exists in the code.
    skill_nodes = sorted(n["id"] for n in shown["nodes"] if n["kind"] == "skill")
    assert sorted(r["id"] for r in store.rows("SELECT id FROM skills WHERE course_id=?", (course,))) == skill_nodes
    assert sorted(g["id"] for g in goals290.goals(store, course)) == skill_nodes
    assert [(m["goal_id"], m["status"]) for m in statuses(store, course)] == [(i, "unassessed") for i in skill_nodes]
    assert sorted(r["id"] for r in store.rows("SELECT id FROM concepts WHERE course_id=?", (course,))) == skill_nodes
    assert {r["skill_id"] for r in store.rows("SELECT skill_id FROM items WHERE course_id=?", (course,))} <= set(skill_nodes)
    explained = client.get(f"/api/courses/{course}/explain").json()
    assert [s["skill_id"] for s in explained["skills"]] == [nodes["Work with median"]["id"], nodes["Work with variance"]["id"]]
    assert any("extracted from the course materials by machine" in line for line in explained["skills"][0]["uncertain"])
    # Preparing again with unchanged material rebuilds nothing and keeps every goal.
    calls, before = len([p for p in purposes(ai) if p.startswith("kg_")]), statuses(store, course)
    again = prepare(client, course)
    assert again["status"] == "done" and {s["name"]: s["status"] for s in again["result"]["stages"]}["knowledge_graph"] == "unchanged"
    assert len([p for p in purposes(ai) if p.startswith("kg_")]) == calls and statuses(store, course) == before


def test_prepare_job_names_the_stage_that_failed_and_a_retry_resumes(boot):
    ai = DemoProvider(fail={"kg_consolidate"})
    app, client = boot(ai)
    store, course = app.state.store, new_course(client)
    job = prepare(client, course)
    assert job["status"] == "failed" and job["result"]["stage"] == "knowledge_graph"
    assert [(s["name"], s["status"]) for s in job["result"]["stages"]] == [("source_maps", "done"), ("knowledge_graph", "failed")]
    assert store.one("SELECT status FROM courses WHERE id=?", (course,))["status"] == "needs_preparation"
    assert store.rows("SELECT id FROM skills WHERE course_id=?", (course,)) == [] and "course_preparation" not in purposes(ai)
    assert kgraph.graph(store, course)["nodes"] == {}
    ai.fail.clear()
    assert prepare(client, course)["status"] == "done" and len(goals290.goals(store, course)) == 2


def test_prepare_job_waits_for_source_maps_and_asks_for_a_retry_when_they_do_not_finish(boot, monkeypatch):
    app, client = boot()
    course = new_course(client)
    monkeypatch.setattr(server, "PREPARE_WAIT", 0.0)
    monkeypatch.setattr(app.state.source_digests, "enqueue_course", lambda course_id, retry=False: {"waiting": True})
    job = prepare(client, course)
    assert job["status"] == "failed" and job["result"]["stage"] == "source_maps" and "Retry preparation" in job["result"]["message"]
    assert kgraph.graph(app.state.store, course)["nodes"] == {}


def test_prepare_job_keeps_waiting_while_source_maps_make_progress(boot, monkeypatch):
    app, client = boot()
    course = new_course(client)
    digests = app.state.source_digests
    monkeypatch.setattr(server, "PREPARE_WAIT", 1.0)        # shorter than the whole mapping below, longer than any pause in it
    monkeypatch.setattr(server, "PREPARE_POLL", 0.05)
    real, polls = digests.status, []

    def slow(course_id):
        polls.append(time.monotonic())
        state = real(course_id)
        # thirty polls (about 1.5 s) on each of which another part has finished, as with a long textbook; then the real state
        return dict(state, waiting=True, done_parts=len(polls), total_parts=30) if len(polls) <= 30 else state

    monkeypatch.setattr(digests, "status", slow)
    monkeypatch.setattr(digests, "enqueue_course", lambda course_id, retry=False, enqueue=digests.enqueue_course: dict(enqueue(course_id, retry=retry), waiting=True, done_parts=0))
    job = prepare(client, course)
    assert polls[-1] - polls[0] > 1.0                        # the old fixed budget would have failed the job at source_maps
    assert job["status"] == "done" and [s["name"] for s in job["result"]["stages"]] == ["source_maps", "knowledge_graph", "validate", "skills", "practice"]


def test_re_preparing_a_course_that_has_its_own_earlier_skills_adds_no_second_skill_set(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, course = app.state.store, new_course(client)
    # A course prepared before the course map existed: two skills of its own, one of them already practised.
    for position, (slug, status) in enumerate((("central_tendency", "unassessed"), ("spread", "yellow"))):
        store.execute("INSERT INTO skills (id,course_id,label,description,prerequisites,position) VALUES (?,?,?,?,?,?)",
                      (f"{course}.{slug}", course, slug.replace("_", " ").title(), "An earlier skill.", "[]", position))
    earlier = store.rows("SELECT id,position FROM skills WHERE course_id=? ORDER BY id", (course,))
    path = client.get(f"/api/courses/{course}/learning-path").json()
    assert path["goals"] == [] and [t["id"].split(".", 1)[1] for t in path["topics"]] == ["central_tendency", "spread"]
    job = prepare(client, course)
    assert job["status"] == "done" and job["result"]["skills_from"] == "course_preparation"
    assert kgraph.graph(store, course)["nodes"]                                 # the map was still built
    after = client.get(f"/api/courses/{course}/learning-path").json()
    assert after["goals"] == []                                               # the workspace stays on the topic flow
    assert {"central_tendency", "spread"} <= {t["id"].split(".", 1)[1] for t in after["topics"]}
    assert store.one("SELECT COUNT(*) AS n FROM performance_goals WHERE course_id=?", (course,))["n"] == 0
    kept = {r["id"]: r["position"] for r in store.rows("SELECT id,position FROM skills WHERE course_id=?", (course,))}
    assert all(kept[r["id"]] == r["position"] for r in earlier)
    assert not [i for i in kept if i.split(".", 1)[1].startswith("kg_")]
    sent = [c for p, c in ai.calls if p == "course_preparation"][-1]
    assert "required_skills" not in sent and {e["id"] for e in sent["existing_skills"]} == {r["id"] for r in earlier}


def test_a_seeded_course_keeps_its_reviewed_map_when_practice_is_prepared(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store = app.state.store
    before = store.rows("SELECT id,body FROM performance_goals WHERE course_id='math290' ORDER BY id"), store.rows("SELECT * FROM kg_nodes ORDER BY id")
    job = prepare(client, "math290")
    assert job["result"]["stages"][0] == {"name": "knowledge_graph", "status": "skipped", "reason": "This course uses its reviewed course map."}
    assert not [p for p in purposes(ai) if p.startswith(("kg_", "source_digest"))]
    assert (store.rows("SELECT id,body FROM performance_goals WHERE course_id='math290' ORDER BY id"), store.rows("SELECT * FROM kg_nodes ORDER BY id")) == before


def test_demo_defaults_alone_give_an_uploaded_course_assessable_skills():
    units = [{"page_id": "p1", "role": "book", "summary": "Defines the median.", "topics": ["median", "sample"], "definitions": []},
             {"page_id": "p2", "role": "notes", "summary": "No topics here.", "topics": [], "definitions": []}]
    nodes = DemoProvider().complete("kg_consolidate", "", {"existing": [], "units": units})["nodes"]
    assert [(n["kind"], n["label"], n["dimension"], n["sources"]) for n in nodes if n["kind"] == "skill"] == [
        ("skill", "Work with median", "procedural", ["p1"])]
    required = [{"slug": "kg_a", "label": "A", "description": "", "prerequisites": []}, {"slug": "kg_b", "label": "B", "description": "", "prerequisites": ["kg_a"]}]
    pack = DemoProvider().complete("course_preparation", "", {"course": {"title": "T"}, "required_skills": required})
    assert pack["skills"] == required and {i["skill_slug"] for i in pack["items"]} == {"kg_a", "kg_b"}
    assert [s["slug"] for s in DemoProvider().complete("course_preparation", "", {"course": {"title": "T"}})["skills"]] == ["core", "application"]


# --- starting-point check ---------------------------------------------------------------------------

def test_diagnostic_start_is_idempotent_and_leaves_every_goal_status_unchanged(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, sid = app.state.store, open_thread(app, problem="Prove that the saved synthetic map is injective.")
    before = statuses(store)
    assert len(before) == 35 and {m["status"] for m in before} == {"unassessed"}
    started = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    assert started.status_code == 200, started.text
    view = started.json()["session"]
    assert view["id"] == sid and view["pending"] is None and view["mode"] == "LEARN"
    row = app.state.conversation.row(sid)
    check = row["state"]["diagnostic"]
    core = app.state.conversation.core("math290")
    # The application chose the skills (the selector's plan over the course graph) and owns the plan steps.
    planned = [s["id"] for s in check["skills"]]
    assert len(planned) == 5 and planned[0] == "m290.relation_diagrams" and check["index"] == 0
    assert all(s["reason"].startswith("There is no independent observation of ") for s in check["skills"])
    assert [(s["skill_id"], s["status"]) for s in row["plan"]["steps"]] == [(planned[0], "current")] + [(i, "pending") for i in planned[1:]]
    assert all(s["title"].startswith("Check: ") for s in row["plan"]["steps"])
    assert [i for i in planned if i not in core["graph"]["nodes"]] == []
    # One uncued question is open; it is an ordinary chat episode, and the earlier problem is parked, not lost.
    episode = store.one("SELECT * FROM chat_episodes WHERE id=?", (row["state"]["episode_id"],))
    assert (episode["source"], episode["assistance"], episode["outcome"], episode["novelty_verified"]) == ("diagnostic", "[]", "unassessed", 1)
    assert row["state"]["uncued"] is True and row["state"]["why"]["decision"]["skill_id"] == planned[0]
    assert [p["current_problem"] for p in row["state"]["parked_problems"]] == ["Prove that the saved synthetic map is injective."]
    assert view["checkpoint"]["current_problem"] == episode["problem"] and view["messages"][-1]["content"].startswith(episode["problem"])
    # While the uncued question is unanswered nothing about the model is shown.
    assert view["progress"]["sealed"] is True and view["why"] is None and view["plan"]["steps"] == []
    assert view["diagnostic"] == {"position": 1, "of": 5, "finished": False}
    assert client.get("/api/courses/math290/explain").json() == {"sealed": True}
    # The same event id is a replay: same thread, no second plan, message or episode.
    counts = lambda: (store.one("SELECT COUNT(*) n FROM chat_messages WHERE session_id=?", (sid,))["n"],
                      store.one("SELECT COUNT(*) n FROM chat_episodes WHERE session_id=?", (sid,))["n"], purposes(ai).count("conversation_plan"))
    seen = counts()
    again = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    assert again.status_code == 200 and again.json()["session"]["revision"] == view["revision"] and counts() == seen
    assert client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1", "extra": 1}).status_code == 422
    assert statuses(store) == before


def test_diagnostic_answers_add_evidence_for_the_chosen_skills_and_never_set_a_goal_status(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, sid = app.state.store, open_thread(app)
    before = statuses(store)
    client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    planned = [s["id"] for s in app.state.conversation.row(sid)["state"]["diagnostic"]["skills"]]
    answers = ["A complete valid argument.", "This has a bad step.", "An uncertain reading of it.", "Another complete valid argument.", "A last complete valid argument."]
    for n, answer in enumerate(answers):
        view = say(client, sid, answer, f"answer-{n}")
        assert view["pending"] is None
        state = app.state.conversation.row(sid)["state"]
        assert state["diagnostic"]["index"] == n + 1
        if n < 4:   # the next question is again uncued and names the next chosen skill as its reason
            assert state["why"]["decision"]["skill_id"] == planned[n + 1] and state["uncued"] is True and view["progress"]["sealed"] is True
    assert view["messages"][-1]["content"] == "That completes the starting-point check." and view["progress"]["sealed"] is False
    assert view["diagnostic"] == {"position": 5, "of": 5, "finished": True}
    assert [s["status"] for s in view["plan"]["steps"][:5]] == ["done", "review", "review", "done", "done"]
    episodes = store.rows("SELECT source,outcome,independent,first_answer FROM chat_episodes WHERE session_id=? ORDER BY created,rowid", (sid,))
    assert [(e["source"], e["outcome"], e["independent"]) for e in episodes] == [
        ("diagnostic", "correct", 1), ("diagnostic", "incorrect", 0), ("diagnostic", "uncertain", 0), ("diagnostic", "correct", 1), ("diagnostic", "correct", 1)]
    assert [e["first_answer"] for e in episodes] == answers
    # Evidence only: ledger rows for the chosen skills, and no goal status moved.
    rows = {o.skill_id: o for o in ledger.observations(store, "math290", dimension="overall")}
    assert set(rows) == {planned[0], planned[1], planned[3], planned[4]}       # an uncertain answer is not mapped to a skill
    # The wrong answer was just as unaided, on a question just as new, as the right ones: it is independent evidence of a gap.
    # (Before, only right answers were counted, so a check could raise an estimate and never find a gap.)
    assert [(rows[i].outcome, rows[i].condition, rows[i].source) for i in (planned[0], planned[1])] == [
        ("success", "independent_unfamiliar", "chat_episode"), ("gap", "independent_unfamiliar", "chat_episode")]
    estimates = learner_model.estimate_all(ledger.observations(store, "math290", dimension="overall"), time.time())
    missed = estimates[(planned[1], "overall")]
    assert (missed["n_effective"], missed["gaps"], missed["successes"], missed["tallies"]["repeat_gap"]) == (1, 1, 0, 0)
    assert learner_model.readiness(missed)["state"] == "not_ready"
    assert [r["unaided"] for r in store.rows("SELECT u.unaided FROM chat_episode_unaided u JOIN chat_episodes e ON e.id=u.episode_id "
                                              "WHERE e.session_id=? ORDER BY e.created,e.rowid", (sid,))] == [1, 1, 1, 1, 1]
    assert statuses(store) == before
    assert view["why"]["applies_to"] == "next_recommendation" and view["why"]["rule"] in ("diagnostic", "practice", "delayed_review")
    # A new daily goal after the check is an ordinary goal again.
    say(client, sid, "Today's goal is to study composition of functions", "new-goal")
    assert app.state.conversation.row(sid)["state"]["diagnostic"]["closed"] is True


def issues(problem, practice_type="guided", assistance="none", lead="", **changes):
    """A scripted reply in which the tutor writes a new problem."""
    def reply(context):
        body = demo_provider.conversation_reply(context)
        body.update({"reply": lead + problem, "intent": "problem", "generated_problem": problem, "practice_type": practice_type,
                     "assistance": assistance, "skill_goal_id": GOAL, "skill_requirement_index": 0, **changes})
        return body
    return reply


def test_leaving_a_starting_point_check_for_guided_work_closes_it(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, sid = app.state.store, open_thread(app)
    started = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"}).json()["session"]
    question = started["checkpoint"]["current_problem"]
    assert started["diagnostic"] == {"position": 1, "of": 5, "finished": False} and started["progress"]["sealed"] is True
    first = "Find the composite of the two synthetic maps g then f on {1, 2}."
    ai.script["conversation_reply"] = issues(first, plan_updates=[])
    view = say(client, sid, "Skip this. Teach me composition instead, with hints.", "leave")
    state = app.state.conversation.row(sid)["state"]
    # The check's question is saved for later and the check is over: the header and the seal are gone.
    assert state["diagnostic"]["closed"] is True and state["diagnostic"]["index"] == 0 and state["uncued"] is False
    assert [p["current_problem"] for p in state["parked_problems"]] == [question]
    assert view["diagnostic"] is None and view["progress"]["sealed"] is False
    a = store.one("SELECT source,assistance,novelty_verified FROM chat_episodes WHERE id=?", (state["episode_id"],))
    assert (a["source"], json.loads(a["assistance"])) == ("generated", ["guided teaching"])
    # The guided success is followed by one unaided question on the same skill, whatever the tutor called it: not a check question.
    second = "Now find the composite f then g on {1, 2}."
    ai.script["conversation_reply"] = issues(second, lead="Right. Hint: apply g last.\n\n", intent="answer",
                                             correctness="correct", problem_status="complete")
    view = say(client, sid, "g(f(1)) = 2 and g(f(2)) = 1.", "answer-a")
    state = app.state.conversation.row(sid)["state"]
    b = store.one("SELECT source,assistance,novelty_verified,problem FROM chat_episodes WHERE id=?", (state["episode_id"],))
    assert (b["problem"], b["source"], json.loads(b["assistance"])) == (second, "generated", [])
    assert state["uncued"] is True and view["progress"]["sealed"] is True and view["diagnostic"] is None and b["novelty_verified"] == 1
    assert "Hint: apply g last." not in view["messages"][-1]["content"]           # an unaided question is shown without the lead-in
    sent = [c for p, c in ai.calls if p == "conversation_reply"][-1]
    assert "diagnostic" not in sent                                            # the tutor is no longer told that it must not teach
    assert (state["why"]["episode_id"], state["why"]["decision"]["rule"], state["why"]["decision"]["skill_id"]) == (state["episode_id"], "independent_check", GOAL)
    assert store.one("SELECT COUNT(*) AS n FROM chat_episodes WHERE session_id=? AND source='diagnostic'", (sid,))["n"] == 1


def test_a_plain_request_ends_a_starting_point_check_without_a_model_call(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    sid = open_thread(app)
    started = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"}).json()["session"]
    question = started["checkpoint"]["current_problem"]
    say(client, sid, "A complete valid argument.", "answer-0")                 # one question answered, the second is open
    open_question = app.state.conversation.row(sid)["state"]["current_problem"]
    before = len(ai.calls)
    view = say(client, sid, "End the starting-point check.", "stop")
    state = app.state.conversation.row(sid)["state"]
    assert len(ai.calls) == before and view["messages"][-1]["content"].startswith("The starting-point check is closed.")
    assert state["diagnostic"]["closed"] is True and state["diagnostic"]["index"] == 1 and state["current_problem"] == "" and state["uncued"] is False
    assert [p["current_problem"] for p in state["parked_problems"]] == [open_question] and open_question != question
    assert view["diagnostic"] is None and view["progress"]["sealed"] is False
    # The answered question stays as evidence; the unanswered one added none.
    rows = ledger.observations(app.state.store, "math290", dimension="overall")
    assert [(o.outcome, o.condition) for o in rows] == [("success", "independent_unfamiliar")]
    assert conversation_module.END_CHECK.search("Stop the check") and conversation_module.END_CHECK.search("skip this check please")
    assert not conversation_module.END_CHECK.search("Check where I am.") and not conversation_module.END_CHECK.search("I will check the end case first.")


def test_asking_for_help_on_a_check_question_ends_the_check_and_the_tutor_may_teach(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    sid = open_thread(app)
    client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    question = app.state.conversation.row(sid)["state"]["current_problem"]
    view = say(client, sid, "Can you give me a hint?", "help")
    state = app.state.conversation.row(sid)["state"]
    sent = [c for p, c in ai.calls if p == "conversation_reply"][-1]
    assert "diagnostic" not in sent and sent["explicit_help_request"] is True
    assert state["diagnostic"]["closed"] is True and state["uncued"] is False and state["current_problem"] == question
    assert view["diagnostic"] is None and view["progress"]["sealed"] is False
    assert "The starting-point check is closed." in view["messages"][-1]["content"] and "asked for help" in view["messages"][-1]["content"]
    # The question stays open as ordinary helped work: an answer now is recorded as assisted, never as an unaided check result.
    say(client, sid, "This has a bad step.", "after-help")
    assert [(o.outcome, o.condition) for o in ledger.observations(app.state.store, "math290", dimension="overall")] in ([], [("gap", "assisted")])


def test_diagnostic_is_refused_during_independent_work_and_without_skills(boot):
    app, client = boot()
    empty = client.post("/api/courses", json={"title": "Empty", "goal": "Nothing yet", "defer_prepare": True}).json()["id"]
    refused = client.post(f"/api/courses/{empty}/chat-session/diagnostic", json={"event_id": "d"})
    assert refused.status_code == 409 and "no skill to check" in refused.json()["detail"]
    assert client.post("/api/courses/no-such-course/chat-session/diagnostic", json={"event_id": "d"}).status_code == 404
    open_thread(app, mode="PROVE", problem="Prove the synthetic target.")
    sealed = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "d"})
    assert sealed.status_code == 409 and "independent" in sealed.json()["detail"]
    assert "diagnostic" not in app.state.conversation.row("thread-1")["state"]


def test_restart_mid_diagnostic_gives_retry_and_loses_no_work(boot):
    def die(context):
        raise Killed()

    app, client = boot(DemoProvider({"conversation_plan": die}))
    sid = open_thread(app)
    with pytest.raises(Killed):
        app.state.conversation.start_diagnostic("math290", {"event_id": "check-1"})
    stranded = app.state.conversation.row(sid)
    assert stranded["state"]["pending"] == {"kind": "plan", "event_id": "check-1", "status": "processing"}
    planned = [s["id"] for s in stranded["state"]["diagnostic"]["skills"]]
    client.__exit__(None, None, None)

    # A new process on the same data: the interrupted step waits for an explicit retry.
    app, client = boot(DemoProvider({"conversation_reply": die}))
    store, base = app.state.store, f"/api/courses/math290/chat-session/{sid}"
    view = client.get(base).json()["session"]
    assert view["pending"]["status"] == "retry" and view["pending"]["event_id"] == "check-1"
    replay = client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    assert replay.status_code == 200 and replay.json()["session"]["pending"]["status"] == "retry"
    retried = client.post(base + "/retry", json={"event_id": "retry-1"})
    assert retried.status_code == 200 and retried.json()["session"]["pending"] is None
    row = app.state.conversation.row(sid)
    assert [s["id"] for s in row["state"]["diagnostic"]["skills"]] == planned and row["state"]["diagnostic"]["index"] == 0
    first = store.one("SELECT problem,source FROM chat_episodes WHERE id=?", (row["state"]["episode_id"],))
    assert first["source"] == "diagnostic" and store.one("SELECT COUNT(*) n FROM chat_episodes WHERE session_id=?", (sid,))["n"] == 1
    assert store.one("SELECT COUNT(*) n FROM chat_messages WHERE session_id=? AND content='Check where I am.'", (sid,))["n"] == 1

    # The process dies again while the first answer is being assessed.
    answer = "A complete valid argument."
    with pytest.raises(Killed):
        app.state.conversation.send("math290", sid, {"message": answer, "event_id": "answer-1"})
    client.__exit__(None, None, None)
    app, client = boot(DemoProvider())
    store = app.state.store
    view = client.get(base).json()["session"]
    assert view["pending"]["status"] == "retry" and view["checkpoint"]["current_problem"] == first["problem"]
    assert store.one("SELECT first_answer FROM chat_episodes WHERE problem=?", (first["problem"],))["first_answer"] == ""
    done = client.post(base + "/retry", json={"event_id": "retry-2"})
    assert done.status_code == 200 and done.json()["session"]["pending"] is None
    row = app.state.conversation.row(sid)
    assert row["state"]["diagnostic"]["index"] == 1 and row["state"]["why"]["decision"]["skill_id"] == planned[1]
    assert store.one("SELECT first_answer,outcome FROM chat_episodes WHERE problem=?", (first["problem"],)) == {"first_answer": answer, "outcome": "correct"}
    assert store.one("SELECT COUNT(*) n FROM chat_messages WHERE session_id=? AND role='user' AND content=?", (sid, answer))["n"] == 1
    assert [o.skill_id for o in ledger.observations(store, "math290", dimension="overall")] == [planned[0]]      # counted once
    assert {m["status"] for m in statuses(store)} == {"unassessed"}


# --- chat context and view ---------------------------------------------------------------------------

def test_source_context_carries_the_recommendation_hypotheses_and_evidence_cards(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    observe(store, GOAL, "a1", condition="assisted", created=now - 60)
    store.execute("INSERT INTO goal_hypotheses VALUES (?,?,?,?,?,?,?,?)",
                  ("hyp-1", GOAL, "attempt-1", "The direction of the implication may be reversed.", "[]", "so a equals b", "tentative; focused check required", now))
    store.execute("INSERT INTO goal_hypotheses VALUES (?,?,?,?,?,?,?,?)",
                  ("hyp-2", GOAL, "attempt-2", "Settled earlier.", "[]", "", "supported by focused check", now))
    say(client, sid, "I would take two inputs with equal images.", "turn-1")
    context = next(c for p, c in reversed(ai.calls) if p == "conversation_reply")
    assert context["recommended_next"]["goal_id"] == GOAL and context["recommended_next"]["kind"] == "independent_check"
    assert [(h["goal_id"], h["claim"]) for h in context["open_hypotheses"]] == [(GOAL, "The direction of the implication may be reversed.")]
    assert context["repeated_error"] is None and context["hint_level"] == "normal" and "hint_policy" not in context
    assert context["skill_evidence"] == [{"goal_id": GOAL, "label": context["recommended_next"]["label"],
                                          "evidence": "no independent observation yet (1 recorded, not counted)", "goal_loop": "unassessed"}]
    assert "recommended_next" in conversation_module.TUTOR_RULES and QUOTE_CANARY not in json.dumps(context["skill_evidence"])


def test_view_lists_due_reviews_from_the_ledger_and_the_goal_loop_and_says_why(boot):
    app, client = boot()
    store, now = app.state.store, time.time()
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    observe(store, GOAL, "a1", created=now - 3 * DAY)                           # first success: recheck after one day, now overdue
    store.execute("UPDATE goal_model SET status='ready',review_due=? WHERE goal_id='m290.surjectivity_proofs'", (now - 60,))
    store.execute("UPDATE goal_model SET status='ready',review_due=? WHERE goal_id='m290.function_equality'", (now + DAY,))
    view = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]
    due = {d["skill_id"]: d for d in view["progress"]["due_reviews"]}
    assert set(due) == {GOAL, "m290.surjectivity_proofs"}
    assert (due[GOAL]["source"], due["m290.surjectivity_proofs"]["source"]) == ("review schedule", "goal loop")
    assert due[GOAL]["due"] == pytest.approx(now - 2 * DAY, abs=5) and due[GOAL]["label"]
    assert view["why"]["rule"] == "delayed_review" and view["why"]["skill_id"] == GOAL and view["why"]["applies_to"] == "next_recommendation"
    assert view["parked_problems"] == [] and view["hint_level"] == "normal" and view["diagnostic"] is None
    assert client.get("/api/courses/math290/explain").json()["due_reviews"] == view["progress"]["due_reviews"]


def test_a_goal_loop_review_overtaken_by_later_checks_in_the_ledger_is_no_longer_due(boot):
    app, client = boot()
    store, now = app.state.store, time.time()
    conversation = app.state.conversation
    store.execute("UPDATE goal_model SET status='ready',review_due=? WHERE goal_id=?", (now - 2 * DAY, GOAL))
    due = conversation.due_reviews("math290")
    assert [(d["skill_id"], d["source"]) for d in due] == [(GOAL, "goal loop")]
    assert conversation.core("math290")["decision"]["rule"] == "delayed_review"
    # Unaided checks recorded since then, as passed reviews in chat are: an earlier success, then one after the date fell due.
    observe(store, GOAL, "c1", created=now - 4 * DAY)
    observe(store, GOAL, "c2", created=now - 60)
    core = conversation.core("math290")
    est = core["estimates"][(GOAL, "overall")]
    assert est["retention"] == "demonstrated" and est["review"]["due"] > now + 2 * DAY
    assert core["gates"][GOAL]["due"] == pytest.approx(now - 2 * DAY, abs=5)    # the goal loop's own record is untouched
    assert conversation.due_reviews("math290") == []
    assert (core["decision"]["rule"], core["decision"]["skill_id"]) != ("delayed_review", GOAL)
    sid = open_thread(app)
    view = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]
    assert view["progress"]["due_reviews"] == [] and view["why"]["rule"] != "delayed_review"
    # A check dated before the goal loop's date does not overtake it.
    store.execute("UPDATE goal_model SET status='ready',review_due=? WHERE goal_id='m290.surjectivity_proofs'", (now - 30,))
    observe(store, "m290.surjectivity_proofs", "s1", created=now - 5 * DAY)
    observe(store, "m290.surjectivity_proofs", "s2", created=now - 3 * DAY)
    assert [(d["skill_id"], d["source"]) for d in conversation.due_reviews("math290")] == [("m290.surjectivity_proofs", "goal loop")]


@pytest.mark.parametrize("opened", [True, False])
def test_the_start_review_control_opens_an_unaided_problem_with_or_without_an_open_one(boot, opened):
    review = "Decide whether the synthetic map h on the integers given by h(n) = 2n is injective, and justify it."
    ai = DemoProvider({"conversation_reply": issues(review, practice_type="delayed_review")})
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    observe(store, GOAL, "a1", created=now - 3 * DAY)
    saved = "Prove that the saved synthetic map is injective."
    sid = open_thread(app, problem=saved if opened else "")
    label = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]["progress"]["due_reviews"][0]["label"]
    for text in ("Start a cold review, without help, for: " + label, "Start the delayed review for: " + label):     # the control, and its earlier wording
        assert conversation_module.wants_independent(conversation_module.affirmative_navigation(text))
    view = say(client, sid, "Start a cold review, without help, for: " + label, "review")
    assert view["pending"] is None                                            # not "The tutor could not finish this step"
    state = app.state.conversation.row(sid)["state"]
    episode = store.one("SELECT problem,source,assistance,novelty_verified FROM chat_episodes WHERE id=?", (state["episode_id"],))
    assert (episode["problem"], episode["assistance"], episode["novelty_verified"]) == (review, "[]", 1)
    assert state["uncued"] is True and state["current_problem"] == review
    assert [p["current_problem"] for p in state["parked_problems"]] == ([saved] if opened else [])
    assert purposes(ai).count("conversation_reply") == 1


def test_welcome_back_mentions_a_due_review(boot, monkeypatch):
    ai = DemoProvider()
    app, client = boot(ai)
    store, start = app.state.store, time.time()
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    store.execute("INSERT INTO chat_messages VALUES (?,?,?,?,?,?,?)", ("msg-old", sid, "user", "An earlier turn.", "text", "{}", start))
    observe(store, GOAL, "a1", created=start)
    monkeypatch.setattr(time, "time", lambda: start + 25 * 3600)                 # simulated +25 h
    view = say(client, sid, "hello", "back")
    label = app.state.conversation.core("math290")["graph"]["nodes"][GOAL]["label"]
    assert view["messages"][-1]["content"] == ("Welcome back. Would you like to continue the saved problem or set a goal for today?"
                                               "\n\nA delayed review is due for: " + label + ".")
    assert "conversation_reply" not in purposes(ai)


def test_goal_report_adds_an_evidence_line_and_confidence_without_changing_levels(boot):
    app, client = boot()
    store, now = app.state.store, time.time()
    sid = open_thread(app)
    store.execute("UPDATE chat_sessions SET goal='Sections 25 through 26' WHERE id=?", (sid,))
    whole, parts = "m290.function_equality", "m290.modular_bijections"       # three requirements each
    observe(store, whole, "a1", created=now - 2 * DAY)                           # the whole goal
    observe(store, whole, "a2", created=now - 60, facet="1")                     # its second requirement only
    observe(store, whole, "a3", condition="assisted", created=now - 30, facet="1")
    for n, outcome in enumerate(("uncertain", "incorrect")):
        store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"ep-{n}", sid, "math290", f"Synthetic problem {n}", "generated", "LEARN", "", "An answer.", "[]", "[]", outcome, 0, 0, now, now, None, 1))
        store.execute("INSERT INTO chat_episode_skill VALUES (?,?,?,?,?)", (f"ep-{n}", parts, n, "A requirement", 1))
    track = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]["progress"]["track"]
    items = {i["id"]: i for i in track["items"]}
    first, second = items[whole]["requirements"][:2]
    assert (first["estimate"], first["confidence"]) == ("1 independent observation, 1 task family; retention untested", "thin")
    assert (second["estimate"], second["confidence"]) == ("2 independent observations, 2 task families; retention demonstrated", "repeated")
    assert (first["level"], first["status"]) == (0, "Unassessed")              # the ordinal level still rests on chat evidence alone
    uncertain, wrong = items[parts]["requirements"][:2]
    assert uncertain["note"] == "The latest grade was uncertain, so it is not counted either way." and uncertain["level"] == 1
    assert wrong["note"] == "Needs practice or justification." and (wrong["estimate"], wrong["confidence"]) == ("no independent observation yet", "none")
    assert "%" not in json.dumps([r["estimate"] for i in track["items"] for r in i["requirements"] if "estimate" in r])
    assert estimate_card(None) == "no independent observation yet"


# --- modes and explicit controls ------------------------------------------------------------------------

def test_hint_level_is_a_state_flag_that_reaches_the_tutor_and_is_not_a_mode(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    base = f"/api/courses/math290/chat-session/{sid}"
    assert conversation_module.MODES == {"LEARN", "PROVE", "QUIZ", "EXAM", "HOMEWORK"}
    assert client.post(base + "/mode", json={"hint_level": "none", "event_id": "h0"}).status_code == 422
    assert client.post(base + "/mode", json={"event_id": "h0"}).status_code == 422
    changed = client.post(base + "/mode", json={"hint_level": "minimal", "event_id": "h1"})
    assert changed.status_code == 200, changed.text
    view = changed.json()["session"]
    assert view["hint_level"] == "minimal" and view["mode"] == "LEARN" and view["messages"][-1]["kind"] == "mode"
    assert view["messages"][-1]["content"].startswith("Minimal hints are on.") and ai.calls == []
    replay = client.post(base + "/mode", json={"hint_level": "minimal", "event_id": "h1"}).json()["session"]
    assert len(replay["messages"]) == len(view["messages"]) and replay["revision"] == view["revision"]
    say(client, sid, "I am not sure how to begin.", "turn-1")
    context = next(c for p, c in reversed(ai.calls) if p == "conversation_reply")
    assert context["hint_level"] == "minimal" and context["hint_policy"] == conversation_module.MINIMAL_HINTS
    back = client.post(base + "/mode", json={"mode": "LEARN", "hint_level": "normal", "event_id": "h2"}).json()["session"]
    assert back["hint_level"] == "normal" and back["mode"] == "LEARN" and back["messages"][-1]["content"] == "Guided help is back on."
    # Together with a real mode change the flag is set and the ordinary switch runs.
    client.post(base + "/mode", json={"mode": "HOMEWORK", "hint_level": "minimal", "event_id": "h3"})
    row = app.state.conversation.row(sid)
    assert row["mode"] == "HOMEWORK" and row["state"]["hint_level"] == "minimal"


def test_typing_exam_explains_how_an_exam_is_started_and_changes_nothing(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    view = say(client, sid, "EXAM", "exam-word")
    reply = view["messages"][-1]
    assert reply["kind"] == "mode" and "time limit" in reply["content"] and "tools menu" in reply["content"]
    assert "separate exam session" not in reply["content"]
    assert view["mode"] == "LEARN" and view["checkpoint"]["current_problem"] == "Prove that the saved synthetic map is injective." and ai.calls == []


def test_resume_parked_problem_restores_the_saved_entry_without_a_model_call(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("episode-b", "thread-1", "math290", "Parked problem B.", "generated", "LEARN", "", "My first line.", "[]", "[]", "partial", 0, 0, now, now, None, 1))
    parked = [{"current_problem": "Parked problem A.", "last_justified": "", "next_obstacle": "", "parked_at": now - 50},
              {"current_problem": "Parked problem B.", "context_id": "episode-b", "episode_id": "episode-b", "last_justified": "My first line.",
               "next_obstacle": "Finish the second inclusion.", "parked_at": now - 20}]
    sid = open_thread(app, problem="The open problem.", parked=parked)
    before = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]
    assert [(p["number"], p["problem"]) for p in before["parked_problems"]] == [(1, "Parked problem A."), (2, "Parked problem B.")]
    missing = say(client, sid, "Resume parked problem 7", "resume-7")
    assert missing["messages"][-1]["content"] == "There is no parked problem 7. Parked problems are numbered 1 to 2."
    assert missing["checkpoint"]["current_problem"] == "The open problem." and len(missing["parked_problems"]) == 2
    view = say(client, sid, "Resume parked problem 2", "resume-2")
    assert view["messages"][-1]["content"] == "Back to the parked problem:\n\nParked problem B."
    assert view["checkpoint"] == {"context_id": "episode-b", "current_problem": "Parked problem B.", "last_justified": "My first line.",
                                  "next_obstacle": "Finish the second inclusion.", "problem_status": "open", "detour": None}
    state = app.state.conversation.row(sid)["state"]
    assert state["episode_id"] == "episode-b" and state["problem_started"] is True
    # The entry left the list and the problem that was open took a place in it, so nothing is lost.
    assert [(p["number"], p["problem"]) for p in view["parked_problems"]] == [(1, "Parked problem A."), (2, "The open problem.")]
    # An entry saved without an episode gets a fresh one when it is resumed.
    again = say(client, sid, "resume parked problem 1.", "resume-1")
    state = app.state.conversation.row(sid)["state"]
    assert again["checkpoint"]["current_problem"] == "Parked problem A." and state["problem_started"] is False
    assert store.one("SELECT source,problem FROM chat_episodes WHERE id=?", (state["episode_id"],)) == {"source": "resumed", "problem": "Parked problem A."}
    assert sorted(p["problem"] for p in again["parked_problems"]) == ["Parked problem B.", "The open problem."]
    assert ai.calls == []


def test_asking_to_practise_an_assessment_problem_offers_the_picker_and_keeps_the_goal(boot):
    ai = DemoProvider()
    app, client = boot(ai)
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    before = app.state.conversation.row(sid)
    view = say(client, sid, "I want to practice an exam problem.", "offer")
    after = app.state.conversation.row(sid)
    assert view["messages"][-1]["kind"] == "source_practice_offer" and ai.calls == []
    assert (after["goal"], after["plan"], after["state"]["current_problem"], after["state"]["episode_id"]) == (
        before["goal"], before["plan"], before["state"]["current_problem"], before["state"]["episode_id"])
    # A message that names a goal still sets one.
    say(client, sid, "Today's goal is to practice an exam problem on injective maps", "goal")
    assert app.state.conversation.row(sid)["goal"] == "to practice an exam problem on injective maps"
    assert conversation_module.assessment_practice_request("Let me try a quiz question") is True
    assert conversation_module.assessment_practice_request("I want to practice injectivity proofs") is False


# --- evidence follow-ups ----------------------------------------------------------------------------------

def answered(view_reply, **changes):
    """A scripted reply that grades the learner's message as an answer to the open problem."""
    def reply(context):
        body = demo_provider.conversation_reply(context)
        body.update({"reply": view_reply, "intent": "answer", "skill_goal_id": GOAL, "skill_requirement_index": 0, **changes})
        return body
    return reply


def test_a_repeated_error_on_a_second_problem_offers_the_existing_short_lesson(boot):
    wrong = answered("Not yet. Which claim are you allowed to assume?", correctness="incorrect", problem_status="open",
                     error_tag="direction", broken_quote="bad", suspected_cause="The implication may be read backwards.")
    ai = DemoProvider({"conversation_reply": wrong})
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("episode-old", "thread-0", "math290", "An earlier, different synthetic problem.", "generated", "LEARN", "", "A bad start.", "[]", "[]", "incorrect", 0, 0, now - DAY, now - DAY, None, 1))
    store.execute("INSERT INTO chat_episode_findings(id,episode_id,attempt_index,outcome,error_tag,broken_quote,suspected_cause,alternatives,status,created,dimensions) "
                  "VALUES ('finding-old','episode-old',0,'incorrect','direction','bad','','[]','tentative; focused check required',?,'{}')", (now - DAY,))
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    view = say(client, sid, "So f(a)=f(b) follows from a=b, a bad step.", "turn-1")
    text = view["messages"][-1]["content"]
    assert text.startswith("Not yet. Which claim are you allowed to assume?") and "has come up on 2 different problems: which way an implication runs" in text
    assert "tentative" in text and text.endswith("Would you like to do that?")
    detour = view["checkpoint"]["detour"]
    assert detour["phase"] == "proposed" and detour["parent_problem"] == "Prove that the saved synthetic map is injective."
    # Declining returns to the saved problem through the existing detour branch, and the offer is not repeated.
    declined = say(client, sid, "No, back to the current problem.", "turn-2")
    assert declined["checkpoint"]["detour"] is None and declined["checkpoint"]["current_problem"] == "Prove that the saved synthetic map is injective."
    assert app.state.conversation.row(sid)["state"]["repeated_error_offered"] == ["direction"]
    context = [c for p, c in ai.calls if p == "conversation_reply"][0]
    assert context["repeated_error"] is None                                  # one tagged problem is not a pattern
    assert app.state.conversation.source_context(app.state.conversation.row(sid))["repeated_error"] == {
        "tag": "direction", "problems": 2, "topic": "which way an implication runs"}


@pytest.mark.parametrize("answer", [
    "I am allowed to assume f(a)=f(b). Then 2a+1=2b+1, so a=b.",                       # matched no keyword: was answered with the offer again
    "Assume f(a)=f(b). There is no other assumption, so 2a+1=2b+1 and a=b.",           # 'no' used to decline the offer
    "Ok, assume f(a)=f(b). Then 2a+1=2b+1 so a=b.",                                    # 'ok' used to start a lesson nobody chose
])
def test_an_answer_to_the_tutors_question_after_a_lesson_offer_is_graded_not_read_as_a_choice(boot, answer):
    wrong = answered("Not yet. Which claim are you allowed to assume?", correctness="incorrect", problem_status="open",
                     error_tag="direction", broken_quote="bad", suspected_cause="The implication may be read backwards.")
    ai = DemoProvider({"conversation_reply": wrong})
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("episode-old", "thread-0", "math290", "An earlier, different synthetic problem.", "generated", "LEARN", "", "A bad start.", "[]", "[]", "incorrect", 0, 0, now - DAY, now - DAY, None, 1))
    store.execute("INSERT INTO chat_episode_findings(id,episode_id,attempt_index,outcome,error_tag,broken_quote,suspected_cause,alternatives,status,created,dimensions) "
                  "VALUES ('finding-old','episode-old',0,'incorrect','direction','bad','','[]','tentative; focused check required',?,'{}')", (now - DAY,))
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    offered = say(client, sid, "So f(a)=f(b) follows from a=b, a bad step.", "turn-1")
    assert offered["messages"][-1]["content"].endswith("Would you like to do that?") and offered["checkpoint"]["detour"]["phase"] == "proposed"
    assert purposes(ai).count("conversation_reply") == 1
    ai.script["conversation_reply"] = answered("Yes. That is the assumption; the rest follows.", correctness="correct", problem_status="complete")
    view = say(client, sid, answer, "turn-2")
    # The message went to the tutor as an answer to the open problem and was graded as a revision of it.
    assert purposes(ai).count("conversation_reply") == 2
    assert [c for p, c in ai.calls if p == "conversation_reply"][-1]["learner_message"] == answer
    assert view["messages"][-1]["content"].startswith("Yes. That is the assumption")
    episode = store.one("SELECT first_answer,revisions,outcome FROM chat_episodes WHERE id='episode-open'")
    assert episode["first_answer"] == "So f(a)=f(b) follows from a=b, a bad step." and episode["outcome"] == "incorrect"
    assert [(r["text"], r["outcome"]) for r in json.loads(episode["revisions"])] == [(answer, "correct")]
    # No lesson was started, the offer is gone and it is not made again for this difficulty.
    state = app.state.conversation.row(sid)["state"]
    assert state["detour"] is None and state["repeated_error_offered"] == ["direction"] and state["episode_id"] == "episode-open"
    assert store.one("SELECT COUNT(*) AS n FROM chat_episodes WHERE assistance LIKE '%prerequisite detour%'")["n"] == 0


def test_a_plain_yes_to_a_lesson_offer_still_starts_the_lesson(boot):
    wrong = answered("Not yet. Which claim are you allowed to assume?", correctness="incorrect", problem_status="open", error_tag="direction", broken_quote="bad")
    ai = DemoProvider({"conversation_reply": wrong})
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("episode-old", "thread-0", "math290", "An earlier, different synthetic problem.", "generated", "LEARN", "", "A bad start.", "[]", "[]", "incorrect", 0, 0, now - DAY, now - DAY, None, 1))
    store.execute("INSERT INTO chat_episode_findings(id,episode_id,attempt_index,outcome,error_tag,broken_quote,suspected_cause,alternatives,status,created,dimensions) "
                  "VALUES ('finding-old','episode-old',0,'incorrect','direction','bad','','[]','tentative; focused check required',?,'{}')", (now - DAY,))
    sid = open_thread(app, problem="Prove that the saved synthetic map is injective.")
    say(client, sid, "So f(a)=f(b) follows from a=b, a bad step.", "turn-1")
    ai.script.pop("conversation_reply")
    view = say(client, sid, "Yes please.", "turn-2")
    detour = view["checkpoint"]["detour"]
    assert detour["phase"] == "learning" and detour["parent_problem"] == "Prove that the saved synthetic map is injective."
    assert store.one("SELECT COUNT(*) AS n FROM chat_episodes WHERE assistance LIKE '%prerequisite detour%'")["n"] == 1
    assert json.loads(store.one("SELECT revisions FROM chat_episodes WHERE id='episode-open'")["revisions"]) == []     # yes is not an answer


def test_a_passed_delayed_review_doubles_the_next_interval(boot):
    ai = DemoProvider({"conversation_reply": answered("Yes, that is complete.", correctness="correct", problem_status="complete")})
    app, client = boot(ai)
    store, now = app.state.store, time.time()
    earlier = now - 2 * DAY
    store.execute("INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("episode-first", "thread-0", "math290", "An earlier synthetic injectivity task.", "generated", "PROVE", "injectivity", "A full proof.",
                   "[]", "[]", "correct", 1, 1, earlier, earlier, earlier + DAY, 1))
    requirement = goals290.goal(store, GOAL)["requirements"][0]
    store.execute("INSERT INTO chat_episode_skill VALUES (?,?,?,?,?)", ("episode-first", GOAL, 0, requirement, 1))
    sid = open_thread(app, problem="Prove that a fresh synthetic map is injective.")
    store.execute("UPDATE chat_episodes SET novelty_verified=1,assistance='[]' WHERE id='episode-open'")
    store.execute("INSERT INTO chat_episode_novelty VALUES (?,?)", ("episode-open", dumps(["chat:episode-first"])))
    say(client, sid, "Take a and b with equal images. Then a equals b.", "turn-1")
    later = store.one("SELECT outcome,independent,answered,review_due FROM chat_episodes WHERE id='episode-open'")
    assert (later["outcome"], later["independent"]) == ("correct", 1)
    assert store.one("SELECT earlier_episode_id,later_episode_id,verified FROM chat_retention_reviews") == {
        "earlier_episode_id": "episode-first", "later_episode_id": "episode-open", "verified": 1}
    assert later["review_due"] - later["answered"] == pytest.approx(3 * DAY, abs=1)      # one day held, doubled, at least three


# --- the goal loop's own attempts as the shared selector reads them ------------------------------------------

def written_step_missing(context):
    """A fixture rule, not a judgment: an answer that never writes "Let" has sound reasoning and no declaration."""
    text = str(context.get("response") or "")
    if "Let" in text:
        return demo_provider.comprehension_grade(context)
    return {"correct": True, "complete": False, "uncertain": False, "substantive": True, "error_tag": "presentation", "useful_quote": text,
            "broken_quote": "", "reason": "The variables are never introduced.", "question": "Where do the variables come from?",
            "conceptual": True, "generation": True, "application": True,
            "dimensions": demo_provider.dimensions(text, gaps=("notation",), unknown=("communication",))}


def goal_loop_provider():
    return DemoProvider({"comprehension_grade": written_step_missing,
                         "comprehension_feedback_check": {"safe": True, "focuses_foundation": True, "mathematically_valid": True,
                                                          "non_revealing": True, "preserved_quote_valid": True}})


def study_event(client, sid, kind, event_id, **fields):
    revision = client.get(f"/api/courses/math290/study/{sid}").json()["revision"]
    sent = client.post(f"/api/courses/math290/study/{sid}/events", json={"kind": kind, "event_id": event_id, "expected_revision": revision, **fields})
    assert sent.status_code == 200, sent.text
    seen = client.get(f"/api/courses/math290/study/{sid}").json()
    assert seen["status"] in ("active", "complete"), seen.get("error")
    return seen


def test_a_helped_success_in_the_goal_loop_makes_the_next_recommendation_an_independent_check(boot):
    app, client = boot(goal_loop_provider())
    conversation = app.state.conversation
    sid = client.post("/api/courses/math290/learn", json={"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"}).json()["id"]
    study_event(client, sid, "answer", "e1", text="Suppose f(a) = f(b). Then a = b. Hence f is injective.")
    core = conversation.core("math290")
    assert (core["decision"]["rule"], core["decision"]["skill_id"]) == ("notation_drill", GOAL)       # idea shown, written form missing
    study_event(client, sid, "hint", "e2")
    study_event(client, sid, "answer", "e3", text="Let a and b be real numbers with f(a) = f(b). Then a = b. Hence f is injective.")
    core = conversation.core("math290")
    dated = [o for o in core["observations"] if o.dimension == "overall" and o.created is not None]
    # Each attempt is in the ledger twice: on the goal, and mirrored on its topic with a later timestamp.
    assert [(o.source, o.outcome, o.condition) for o in dated if o.skill_id == GOAL] == [
        ("goal_observation", "gap", "independent_unfamiliar"), ("goal_observation", "success", "assisted")]
    assert (dated[-1].source, core["graph"]["nodes"][dated[-1].skill_id]["kind"]) == ("comprehension", "concept")
    # The mirrored topic row is the same attempt, so it does not hide the helped success on the goal.
    assert conversation._last_attempt(core["observations"], {GOAL})["condition"] == "assisted"
    assert (core["decision"]["rule"], core["decision"]["skill_id"]) == ("independent_check", GOAL)
    assert core["decision"]["detail"] == {"after_condition": "assisted"}


def test_a_goal_loop_success_is_due_for_review_once_and_under_the_goal_not_its_topic(boot, monkeypatch):
    app, client = boot(goal_loop_provider())
    conversation = app.state.conversation
    sid = client.post("/api/courses/math290/learn", json={"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"}).json()["id"]
    study_event(client, sid, "answer", "e1", text="Let a and b be real numbers with f(a) = f(b). Then a = b. Hence f is injective.")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 2 * DAY)
    core = conversation.core("math290")
    topics = {o.skill_id for o in core["observations"] if o.source == "comprehension"}
    assert topics and all(core["graph"]["nodes"][t]["kind"] == "concept" for t in topics)
    assert all((core["estimates"][(t, "overall")]["review"] or {}).get("due") for t in topics)       # the mirror has a schedule of its own
    due = conversation.due_reviews("math290", core)
    assert [d["skill_id"] for d in due] == [GOAL] and due[0]["source"] == "review schedule"
    assert (core["decision"]["rule"], core["decision"]["skill_id"]) == ("delayed_review", GOAL)


# --- a mode command is a control, not an answer ---------------------------------------------------------------

def test_a_mode_command_during_a_starting_point_check_is_not_graded_as_its_answer(boot):
    ai = DemoProvider()             # its default grades any message as the answer while a check question is waiting
    app, client = boot(ai)
    store, sid = app.state.store, open_thread(app)
    base = f"/api/courses/math290/chat-session/{sid}"
    client.post("/api/courses/math290/chat-session/diagnostic", json={"event_id": "check-1"})
    opened = app.state.conversation.row(sid)["state"]
    question, episode = opened["current_problem"], opened["episode_id"]
    assert client.post(base + "/mode", json={"mode": "HOMEWORK", "event_id": "m1"}).status_code == 200
    replies = purposes(ai).count("conversation_reply")
    back = client.post(base + "/mode", json={"mode": "LEARN", "event_id": "m2"})
    assert back.status_code == 200, back.text
    view = back.json()["session"]
    state = app.state.conversation.row(sid)["state"]
    # Back in guided mode the same question is still the open one, unanswered, and no model call decided that.
    assert view["mode"] == "LEARN" and view["pending"] is None and view["diagnostic"] == {"position": 1, "of": 5, "finished": False}
    assert (state["diagnostic"]["index"], state["current_problem"], state["episode_id"]) == (0, question, episode)
    assert view["messages"][-1]["kind"] == "mode" and view["messages"][-1]["content"].endswith(question)
    assert purposes(ai).count("conversation_reply") == replies
    assert store.one("SELECT first_answer,outcome FROM chat_episodes WHERE id=?", (episode,)) == {"first_answer": "", "outcome": "unassessed"}
    assert ledger.observations(store, "math290") == []
    # The learner's own answer is what moves the check on.
    say(client, sid, "A complete valid argument.", "answer-1")
    assert app.state.conversation.row(sid)["state"]["diagnostic"]["index"] == 1
    assert store.one("SELECT first_answer FROM chat_episodes WHERE id=?", (episode,))["first_answer"] == "A complete valid argument."


def test_a_mode_command_is_never_recorded_as_an_attempt_at_the_open_problem(boot):
    # A reply that wrongly treats the control message as a correct answer to the saved problem.
    ai = DemoProvider({"conversation_reply": answered("Homework help is on.", correctness="correct", problem_status="open")})
    app, client = boot(ai)
    store, sid = app.state.store, open_thread(app, problem="Prove that the saved synthetic map is injective.")
    changed = client.post(f"/api/courses/math290/chat-session/{sid}/mode", json={"mode": "HOMEWORK", "event_id": "m1"})
    assert changed.status_code == 200 and changed.json()["session"]["mode"] == "HOMEWORK" and changed.json()["session"]["pending"] is None
    assert purposes(ai).count("conversation_reply") == 1
    assert store.one("SELECT first_answer,outcome,answered FROM chat_episodes WHERE id='episode-open'") == {"first_answer": "", "outcome": "unassessed", "answered": None}
    assert ledger.observations(store, "math290") == []
    # The same reply to a message the learner wrote is still recorded as the first answer.
    say(client, sid, "Take a and b with equal images. Then a equals b.", "turn-1")
    assert store.one("SELECT first_answer FROM chat_episodes WHERE id='episode-open'")["first_answer"] == "Take a and b with equal images. Then a equals b."


# --- the supplied Math 290 history ------------------------------------------------------------------------------

def test_the_supplied_history_is_read_only_from_the_configured_folder(boot, tmp_path, monkeypatch):
    """TUTOR_EXAMPLE_DIR decides where the one-time Math 290 import looks; an empty folder means no import."""
    supplied = tmp_path / "supplied"
    supplied.mkdir()
    monkeypatch.setattr(conversation_module.config, "EXAMPLE", tmp_path / "nothing-here")
    app, client = boot()
    store = app.state.store
    opened = client.post("/api/courses/math290/chat-session/initialize", json={"event_id": "open-1"})
    assert opened.status_code == 200, opened.text
    assert store.rows("SELECT 1 FROM chat_imports") == [] and store.rows("SELECT 1 FROM chat_messages WHERE kind LIKE 'imported%'") == []
    # A synthetic note placed in the configured folder is what gets imported, and only once.
    (supplied / "best_example_current_context.md").write_text("SYNTHETIC-HISTORY-CANARY: a made-up note, not a transcript.\n", encoding="utf-8")
    monkeypatch.setattr(conversation_module.config, "EXAMPLE", supplied)
    for event in ("open-2", "open-3"):
        assert client.post("/api/courses/math290/chat-session/initialize", json={"event_id": event}).status_code == 200
    assert len(store.rows("SELECT 1 FROM chat_imports")) == 1
    imported = store.rows("SELECT content FROM chat_messages WHERE kind LIKE 'imported%'")
    assert len(imported) == 1 and "SYNTHETIC-HISTORY-CANARY" in imported[0]["content"]


def test_a_course_map_page_of_a_pdf_names_the_image_the_page_link_opens(boot):
    """The Course map links a cited PDF page to /sources/{source_id}/pages/{pdf_page}; a text file has no page image."""
    import fitz
    app, client = boot()
    course = client.post("/api/courses", json={"title": "Intro Statistics", "goal": "Describe a data set", "defer_prepare": True}).json()["id"]
    with fitz.open() as pdf:
        pdf.new_page().insert_text((72, 96), "The median is the middle value of the sorted sample.")
        raw = pdf.tobytes()
    base = f"/api/courses/{course}/context-uploads"
    upload_id = client.post(base, json={"name": "week1.pdf", "size": len(raw), "role": "book"}).json()["upload"]["id"]
    assert client.put(f"{base}/{upload_id}", content=raw, headers={"upload-offset": "0", "x-chunk-sha256": hashlib.sha256(raw).hexdigest()}).status_code == 200
    assert client.post(f"{base}/{upload_id}/complete").status_code == 200
    upload(client, course, "week2.txt", "Variance measures the spread of values around the sample mean.", "notes")
    assert prepare(client, course)["status"] == "done"
    shown = client.get(f"/api/courses/{course}/knowledge-graph").json()
    pages = {p["source"]: p for n in shown["nodes"] for p in n["pages"]}
    assert set(pages) == {"week1.pdf", "week2.txt"}
    assert (pages["week1.pdf"]["has_image"], pages["week1.pdf"]["pdf_page"]) == (True, 1) and pages["week2.txt"]["has_image"] is False
    image = client.get(f"/api/courses/{course}/sources/{pages['week1.pdf']['source_id']}/pages/{pages['week1.pdf']['pdf_page']}")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png" and image.content.startswith(b"\x89PNG")
