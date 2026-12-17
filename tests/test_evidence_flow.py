"""Evidence flows: an unread figure does not stop it, a failed practice pack does not stop it, and the application chooses the next question.

Synthetic material and the scripted provider only.
"""
import hashlib
import io
import json
import time

import fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_core_api import DAY, GOAL, issues, observe, open_thread, prepare, purposes, say
from tutor import conversation as conversation_module
from tutor import demo_provider, goals290, ledger, materials_state
from tutor.ai import AIUnavailable
from tutor.demo_provider import DemoProvider
from tutor.server import create_app

SHEET = "A scanned exercise: show that the sum of two odd integers is even."


@pytest.fixture
def start(tmp_path):
    ai = DemoProvider()
    app = create_app(tmp_path, ai)
    with TestClient(app) as client:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf"]
        yield app, client, ai


def picture():
    out = io.BytesIO()
    Image.new("RGB", (60, 60), "white").save(out, format="PNG")
    return out.getvalue()


def page_with_figure(text=""):
    with fitz.open() as pdf:
        page = pdf.new_page()
        if text:
            page.insert_text((72, 72), text)
        page.insert_image(fitz.Rect(72, 110, 160, 198), stream=picture())
        return pdf.tobytes()


def upload(client, course, name, raw, role):
    base = f"/api/courses/{course}/context-uploads"
    uid = client.post(base, json={"name": name, "size": len(raw), "role": role}).json()["upload"]["id"]
    sent = client.put(f"{base}/{uid}", content=raw, headers={"upload-offset": "0", "x-chunk-sha256": hashlib.sha256(raw).hexdigest()})
    assert sent.status_code == 200, sent.text
    assert client.post(f"{base}/{uid}/complete").status_code == 200
    return client.get(f"{base}/{uid}").json()["upload"]


def mapped(app, client, course):
    """Wait for the background source maps, which is when the machine readings exist."""
    for _ in range(200):
        state = app.state.source_digests.status(course)
        if not state["waiting"]:
            return state
        time.sleep(.05)
    raise AssertionError("source maps did not finish")


def new_course(client):
    made = client.post("/api/courses", json={"title": "Number theory", "goal": "Prove parity facts", "defer_prepare": True})
    return made.json()["id"]


def overall(app, course="math290"):
    return [o for o in ledger.observations(app.state.store, course, dimension="overall") if o.source != "demo"]


def graded(**changes):
    """A scripted reply that accepts the learner's message as a complete, correct answer."""
    def reply(context):
        if (context.get("next_question") or {}).get("pose_now"):
            return demo_provider.conversation_reply(context)
        body = {**demo_provider.conversation_reply({**context, "next_question": None}), "reply": "Yes, that is complete.", "intent": "answer",
                "correctness": "correct", "problem_status": "complete", "skill_goal_id": "", "skill_requirement_index": 0}
        return {**body, **changes}
    return reply


# --- unread material ------------------------------------------------------------------------------------------

def test_a_textbook_with_a_figure_lets_an_unaided_chat_answer_count_and_keeps_a_note(start):
    app, client, ai = start
    course = new_course(client)
    book = upload(client, course, "lecture.pdf", page_with_figure("An even integer is twice an integer."), "book")
    assert book["status"] == "partial" and book["unreadable_units"] == 1
    assert prepare(client, course)["status"] == "done"
    sid = open_thread(app, course=course)
    say(client, sid, "What should I work on next?", "ask", course)
    ai.script["conversation_reply"] = graded()
    view = say(client, sid, "A complete valid argument.", "answer", course)
    assert view["pending"] is None and "independent mastery" not in view["messages"][-1]["content"]
    [row] = overall(app, course)
    assert (row.outcome, row.condition, row.detail) == ("success", "independent_unfamiliar", {"not_compared": ["lecture.pdf"]})
    episode = app.state.store.one("SELECT independent,review_due FROM chat_episodes WHERE first_answer!=''")
    assert episode["independent"] == 1 and episode["review_due"]


def test_a_practice_sheet_nobody_could_read_blocks_a_new_problem_until_it_is_set_aside(start):
    app, client, ai = start
    course = new_course(client)
    upload(client, course, "week1.txt", b"An even integer is twice an integer.", "notes")
    assert prepare(client, course)["status"] == "done"
    sheet = upload(client, course, "sheet.png", picture(), "practice")
    assert sheet["status"] == "unreadable"
    mapped(app, client, course)
    with pytest.raises(AIUnavailable, match="have not been read"):
        app.state.study.reserved.check(course, {"questions": [{"prompt": "Prove that six is even."}]})
    sid = open_thread(app, course=course)
    view = say(client, sid, "What should I work on next?", "ask", course)
    assert view["pending"]["status"] == "retry" and view["checkpoint"]["current_problem"] == ""
    assert app.state.store.rows("SELECT 1 FROM chat_episodes") == []
    # Set aside by the learner: generation goes on, and the evidence says what it was not compared with.
    assert client.post(f"/api/courses/{course}/context-uploads/{sheet['id']}/defer", json={"deferred": True}).status_code == 200
    view = client.post(f"/api/courses/{course}/chat-session/{sid}/retry", json={"event_id": "again"}).json()["session"]
    assert view["pending"] is None and view["checkpoint"]["current_problem"]
    ai.script["conversation_reply"] = graded()
    say(client, sid, "A complete valid argument.", "answer", course)
    [row] = overall(app, course)
    assert (row.condition, row.detail) == ("independent_unfamiliar", {"not_compared": ["sheet.png"]})


def test_a_machine_reading_of_a_scanned_sheet_is_compared_with_new_problems(start):
    app, client, ai = start
    course = new_course(client)
    ai.script["source_digest_flash"] = lambda context: {"units": [
        {"id": p["id"], "summary": SHEET, "topics": [], "definitions": [], "exercise_refs": [], "uncertainties": []} for p in context["parts"]]}
    upload(client, course, "sheet.pdf", page_with_figure(), "practice")
    mapped(app, client, course)
    with app.state.store.connect() as c:
        assert materials_state.unread_protected_pages(c, course) == []
    guard = app.state.study.reserved
    result = guard.check(course, {"questions": [{"prompt": "Decide whether nine divides eighty-one."}]})
    assert result["distinct"] is True and result["not_compared"] == ["sheet.pdf"]         # read by machine only, so the note stays
    sent = [c for p, c in ai.calls if p == "reserved_problem_check"][-1]
    assert [r["text"] for r in sent["reserved_problems"]] == [SHEET]
    with pytest.raises(AIUnavailable, match="repeats reserved"):
        guard.check(course, {"questions": [{"prompt": "Consider this. " + SHEET}]})


def test_the_goal_loop_and_its_topic_count_beside_a_figure_and_stop_at_an_unreadable_sheet(start):
    app, client, ai = start
    store = app.state.store
    upload(client, "math290", "lecture.pdf", page_with_figure("A map is injective when equal images come from equal inputs."), "book")
    mapped(app, client, "math290")
    sid = client.post("/api/courses/math290/learn", json={"goal_id": GOAL, "mode": "PROVE", "familiarity": "try"}).json()["id"]
    url = f"/api/courses/math290/study/{sid}"
    seen = client.get(url).json()
    assert seen["status"] == "active"
    sent = client.post(url + "/events", json={"kind": "answer", "event_id": "a1", "expected_revision": seen["revision"], "text": "a complete valid argument"})
    assert sent.status_code == 200, sent.text
    assert store.one("SELECT status FROM goal_model WHERE goal_id=?", (GOAL,))["status"] == "ready"
    assert [r["independent"] for r in store.rows("SELECT independent FROM goal_observations UNION ALL SELECT independent FROM comprehension_evidence")] == [1, 1]
    assert {(o.source, o.condition, json.dumps(o.detail)) for o in overall(app)} == {
        (source, "independent_unfamiliar", '{"not_compared": ["lecture.pdf"]}') for source in ("goal_observation", "comprehension")}
    upload(client, "math290", "sheet.png", picture(), "assessment")
    blocked = client.post("/api/courses/math290/learn", json={"goal_id": "m290.surjectivity_proofs", "mode": "PROVE", "familiarity": "try"}).json()["id"]
    assert client.get(f"/api/courses/math290/study/{blocked}").json()["status"] == "retry"


def test_a_topic_study_session_counts_beside_a_figure(start):
    app, client, _ = start
    upload(client, "math290", "lecture.pdf", page_with_figure("A map is injective when equal images come from equal inputs."), "book")
    mapped(app, client, "math290")
    study = app.state.study
    sid = study.start("math290", topic_id="math290.functions", mode="PROVE")["id"]
    study.prepare(sid)
    seen = client.get(f"/api/courses/math290/study/{sid}").json()
    assert seen["status"] == "active", seen.get("error")
    sent = client.post(f"/api/courses/math290/study/{sid}/events", json={"kind": "answer", "event_id": "a1", "expected_revision": seen["revision"], "text": "a complete valid argument"})
    assert sent.status_code == 200, sent.text
    assert app.state.store.one("SELECT independent FROM comprehension_evidence")["independent"] == 1


# --- preparation ------------------------------------------------------------------------------------------------

def test_a_failed_practice_pack_leaves_a_course_whose_answers_are_recorded(start):
    app, client, ai = start
    store, course = app.state.store, new_course(client)
    upload(client, course, "week1.txt", b"Parity separates even integers from odd integers.", "notes")
    ai.fail.add("course_preparation")
    job = prepare(client, course)
    assert job["status"] == "failed"
    assert [(s["name"], s["status"]) for s in job["result"]["stages"]][-2:] == [("skills", "done"), ("practice", "failed")]
    assert store.one("SELECT status FROM courses WHERE id=?", (course,))["status"] == "ready"
    [goal] = goals290.goals(store, course)
    assert store.one("SELECT COUNT(*) n FROM concepts WHERE id=?", (goal["id"],))["n"] == 1 and store.rows("SELECT 1 FROM items WHERE course_id=?", (course,)) == []
    sid = open_thread(app, course=course)
    say(client, sid, "Next question please", "ask", course)
    ai.script["conversation_reply"] = graded()
    say(client, sid, "A complete valid argument.", "answer", course)
    assert [(o.skill_id, o.condition) for o in overall(app, course)] == [(goal["id"], "independent_unfamiliar")]
    # The pack can be retried later without a second skill set.
    ai.fail.clear()
    assert prepare(client, course)["status"] == "done" and [g["id"] for g in goals290.goals(store, course)] == [goal["id"]]


# --- the application chooses the next question --------------------------------------------------------------------

def state(app, sid="thread-1"):
    return app.state.conversation.row(sid)["state"]


def sent_question(ai):
    return [c for p, c in ai.calls if p in ("conversation_reply", "conversation_plan")][-1].get("next_question")


@pytest.mark.parametrize("text,free", [
    ("What should I work on next?", True), ("next", True), ("Give me another problem, please.", True), ("I'm ready", True), ("You choose.", True),
    ("Teach me composition", False), ("next, injectivity", False), ("What is a function?", False), ("I have a question", False), ("ok", False),
    ("Skip this", False), ("Let's do problem 5", False), ("f(x)=x", False), ("next ∀", False)])
def test_only_a_message_without_a_wish_of_its_own_leaves_the_choice_to_the_application(text, free):
    assert conversation_module.asks_what_next(text) is free


def test_without_a_choice_of_the_learners_own_the_selector_picks_the_question(start):
    app, client, ai = start
    sid = open_thread(app)
    decision = app.state.conversation.core("math290")["decision"]
    view = client.get(f"/api/courses/math290/chat-session/{sid}").json()["session"]
    assert (view["next"]["skill_id"], view["next"]["rule"]) == (decision["skill_id"], "diagnostic") and view["next"]["reason"]
    view = say(client, sid, "What should I work on next?", "ask")
    told, now = sent_question(ai), state(app)
    assert told["pose_now"] is True and told["without_help"] is True and told["skill"]["goal_id"] == decision["skill_id"]
    assert (now["why"]["episode_id"], now["why"]["decision"]["skill_id"], now["why"]["decision"]["rule"]) == (now["episode_id"], decision["skill_id"], "diagnostic")
    assert now["uncued"] is True and view["progress"]["sealed"] is True and view["next"] is None and view["why"] is None
    # Wrong or right, the answer is evidence on the chosen skill, even when the reply does not name one.
    ai.script["conversation_reply"] = graded(correctness="incorrect", problem_status="open", reply="Not yet. Which step is not justified?")
    say(client, sid, "This has a bad step.", "answer")
    assert [(o.skill_id, o.outcome, o.condition) for o in overall(app)] == [(decision["skill_id"], "gap", "independent_unfamiliar")]


def test_the_learners_own_topic_or_open_problem_is_never_replaced(start):
    app, client, ai = start
    sid = open_thread(app)
    own = "Find the composite of two synthetic maps on {1, 2}."
    ai.script["conversation_reply"] = issues(own)
    say(client, sid, "Teach me composition", "topic")
    assert sent_question(ai) is None and state(app)["current_problem"] == own and "why" not in state(app)
    ai.script.pop("conversation_reply")
    say(client, sid, "I would start from the inner map.", "work")
    assert state(app)["current_problem"] == own and not (sent_question(ai) or {}).get("pose_now")


def test_a_guided_success_is_followed_by_one_unaided_question_that_counts(start):
    app, client, ai = start
    sid = open_thread(app)
    ai.script["conversation_reply"] = issues("Decide whether h(n) = 2n is injective on the integers.")
    say(client, sid, "Teach me injectivity", "topic")
    assert state(app)["uncued"] is False
    ai.script["conversation_reply"] = graded(skill_goal_id=GOAL)
    view = say(client, sid, "If 2a = 2b then a = b, so it is injective.", "guided")
    label = app.state.conversation.core("math290")["graph"]["nodes"][GOAL]["label"]
    assert view["messages"][-1]["content"].endswith('Next: one new question on %s, without help. Say "next" when you are ready, or choose something else.' % label)
    assert (view["next"]["skill_id"], view["next"]["rule"]) == (GOAL, "independent_check")
    say(client, sid, "ok", "go")                                                 # a plain yes accepts what was just offered
    now = state(app)
    assert now["uncued"] is True and (now["why"]["decision"]["rule"], now["why"]["decision"]["skill_id"]) == ("independent_check", GOAL)
    say(client, sid, "A complete valid argument.", "alone")
    assert [(o.skill_id, o.outcome, o.condition) for o in overall(app)] == [(GOAL, "success", "assisted"), (GOAL, "success", "independent_unfamiliar")]


def test_a_corrected_answer_is_not_taken_for_an_unaided_success(start):
    app, client, ai = start
    sid = open_thread(app)
    say(client, sid, "Next question", "ask")
    skill = state(app)["why"]["decision"]["skill_id"]
    ai.script["conversation_reply"] = graded(correctness="incorrect", problem_status="open", reply="Not yet. Which step is not justified?")
    say(client, sid, "This has a bad step.", "first")
    ai.script["conversation_reply"] = graded()
    view = say(client, sid, "A complete valid argument.", "second")
    assert state(app)["recheck"] == skill and (view["next"]["skill_id"], view["next"]["rule"]) == (skill, "independent_check")


def test_start_review_forces_the_due_skill(start):
    app, client, ai = start
    store, now = app.state.store, time.time()
    sid = open_thread(app)
    late = "m290.surjectivity_proofs"
    observe(store, late, "a1", created=now - 5 * DAY)                              # due first
    observe(store, GOAL, "a2", created=now - 3 * DAY)
    label = app.state.conversation.core("math290")["graph"]["nodes"][GOAL]["label"]
    say(client, sid, "Start a cold review, without help, for: " + label, "review")
    assert sent_question(ai)["skill"]["goal_id"] == GOAL and sent_question(ai)["pose_now"] is True
    assert (state(app)["why"]["decision"]["rule"], state(app)["why"]["decision"]["skill_id"]) == ("delayed_review", GOAL) and state(app)["uncued"] is True


def test_one_skill_does_not_repeat_for_ever(start):
    app, client, ai = start
    sid, chosen = open_thread(app), []
    for n in range(3):
        say(client, sid, "Next question", f"ask-{n}")
        chosen.append(state(app)["why"]["decision"])
        ai.script["conversation_reply"] = graded(correctness="uncertain", problem_status="open")       # never counts
        say(client, sid, "An unclear answer.", f"answer-{n}")
        ai.script.pop("conversation_reply")
        app.state.store.execute("UPDATE chat_sessions SET state=json_set(state,'$.problem_status','finished_by_learner') WHERE id=?", (sid,))
    assert chosen[0]["skill_id"] == chosen[1]["skill_id"] != chosen[2]["skill_id"]
    assert chosen[2]["detail"]["set_aside"] == chosen[0]["skill_id"] and "set aside for one question" in chosen[2]["reason"]


def test_the_choice_stays_inside_the_learners_goal_until_nothing_is_left_there(start):
    app, client, _ = start
    sid = open_thread(app)
    app.state.store.execute("UPDATE chat_sessions SET goal='Study section 27' WHERE id=?", (sid,))
    inside = {g["id"] for g in goals290.goals(app.state.store, "math290") if g["section"] == 27}
    conversation = app.state.conversation
    assert conversation._upcoming(conversation.row(sid), conversation.core("math290"))["skill"]["goal_id"] in inside
    for skill in inside:
        for n in range(2):
            observe(app.state.store, skill, f"{skill}-{n}")
    assert conversation._upcoming(conversation.row(sid), conversation.core("math290"))["skill"]["goal_id"] not in inside


def test_an_opening_message_without_a_topic_gets_the_chosen_question(start):
    app, client, ai = start
    opened = client.post("/api/courses/math290/chat-session/initialize", json={"event_id": "open"}).json()["session"]
    say(client, opened["id"], "What should I work on?", "first")
    now = state(app, opened["id"])
    assert sent_question(ai)["pose_now"] is True and now["why"]["episode_id"] == now["episode_id"] and now["uncued"] is True
    assert purposes(ai).count("conversation_plan") == 1
