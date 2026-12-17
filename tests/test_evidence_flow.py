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


def digest(summary, **fields):
    return lambda context: {"units": [{"id": p["id"], "summary": summary, "topics": [], "definitions": [], "exercise_refs": [], "uncertainties": [], **fields}
                                      for p in context["parts"]]}


@pytest.mark.parametrize("fields", [{"uncertainties": ["whole page illegible"]}, {"readable": False, "topics": ["unknown"]}])
def test_a_reading_that_only_says_the_page_is_illegible_still_blocks(start, fields):
    app, client, ai = start
    course = new_course(client)
    ai.script["source_digest_flash"] = digest("The scan is too blurred to read.", **fields)
    sheet = upload(client, course, "sheet.pdf", page_with_figure(), "practice")
    mapped(app, client, course)
    guard, questions = app.state.study.reserved, {"questions": [{"prompt": "Decide whether nine divides eighty-one."}]}
    assert guard.machine_readings(course) == []
    with pytest.raises(AIUnavailable, match="have not been read"):
        guard.check(course, questions)
    # A transcription of nothing but markers is no reading either; a real one is.
    for proposed, unread in (("[?] [?]\n[?]", 1), (SHEET, 0)):
        app.state.store.execute("INSERT OR REPLACE INTO context_readings VALUES (?,?,?,?,?)", (sheet["id"], 1, proposed, "", time.time()))
        with app.state.store.connect() as c:
            assert len(materials_state.unread_protected_pages(c, course)) == unread


def test_a_doubt_about_one_symbol_does_not_undo_a_reading(start):
    app, client, ai = start
    course = new_course(client)
    ai.script["source_digest_flash"] = digest(SHEET, exercise_refs=["Question 1"], uncertainties=["one subscript in question 1"])
    upload(client, course, "sheet.pdf", page_with_figure(), "practice")
    mapped(app, client, course)
    assert [r["text"] for r in app.state.study.reserved.machine_readings(course)] == [SHEET]
    assert app.state.study.reserved.scan_sources(course) == 0


def test_a_scan_with_only_a_stamp_of_text_blocks_until_a_machine_has_read_it(start):
    app, client, ai = start
    course = new_course(client)
    ai.fail.add("source_digest_flash")
    upload(client, course, "cam.pdf", page_with_figure("Scanned with CamScanner"), "practice")
    mapped(app, client, course)
    guard = app.state.study.reserved
    with pytest.raises(AIUnavailable, match="have not been read"):
        guard.scan_sources(course)
    ai.fail.clear()
    ai.script["source_digest_flash"] = digest(SHEET)
    app.state.source_digests.enqueue_course(course, retry=True)
    mapped(app, client, course)
    assert guard.scan_sources(course) == 0
    # A short sheet that is all text has nothing unread on it.
    upload(client, course, "short.txt", b"1. Show that 4 is even.", "practice")
    mapped(app, client, course)
    assert guard.scan_sources(course) == 0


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
    ("Skip this", False), ("Let's do problem 5", False), ("f(x)=x", False), ("next ∀", False),
    ("Let's move on", True), ("next topic", True), ("I'm done, what's next?", True), ("ok what else?", True), ("Can we do some more?", True),
    ("Let's keep practicing", True), ("Quiz me", True), ("Test me", True), ("I don't know what to do", True), ("Where should I start?", True),
    ("I'm done", False), ("I'm done with practice for today", False), ("Quiz me on composition", False), ("Move on to composition", False),
    ("I don't want to continue", False), ("something else please", False), ("I don't know", False)])
def test_only_a_message_without_a_wish_of_its_own_leaves_the_choice_to_the_application(text, free):
    assert conversation_module.asks_what_next(text) is free


@pytest.mark.parametrize("text,asked", [
    ("If 2a=2b then a=b so injective. Now give me a guided surjectivity problem with hints.", True), ("a=b. Next, teach me composition.", True),
    ("So a=b, and can we do surjectivity now?", True), ("a=b. Now a surjectivity problem, please", True),
    ("If 2a = 2b then a = b, so it is injective.", False), ("a=b. Next question please", False), ("So a=b, now give me another problem", False),
    ("Let us take x = 2. Then f(x) = 4.", False)])
def test_a_request_in_the_same_message_as_an_answer_is_recognised(text, asked):
    assert bool(conversation_module.own_request(text)) is asked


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


SURJECTIVE = "Decide whether g(n) = n + 7 is surjective on the integers."


def test_a_request_sent_with_a_completing_answer_beats_the_applications_choice(start):
    app, client, ai = start
    sid = open_thread(app)
    ai.script["conversation_reply"] = issues("Decide whether h(n) = 2n is injective on the integers.")
    say(client, sid, "Teach me injectivity", "topic")
    ai.script["conversation_reply"] = graded(skill_goal_id=GOAL, reply="Yes. Hint: solve g(n) = m.\n\n" + SURJECTIVE, generated_problem=SURJECTIVE, practice_type="independent")
    view = say(client, sid, "If 2a=2b then a=b so injective. Now give me a guided surjectivity problem with hints.", "both")
    now = state(app)
    assert sent_question(ai) is None and "Hint:" in view["messages"][-1]["content"]
    assert (now["current_problem"], now["uncued"]) == (SURJECTIVE, False) and (now.get("why") or {}).get("episode_id") != now["episode_id"]
    assert [(o.skill_id, o.outcome) for o in overall(app)] == [(GOAL, "success")]           # the answer itself still counts for what it is


def test_more_practice_with_hints_after_a_guided_success_stays_guided(start):
    app, client, ai = start
    sid = open_thread(app, recheck=GOAL)
    problem = "Decide whether k(n) = 3n is injective on the integers."
    ai.script["conversation_reply"] = {**issues(problem)({}), "reply": "Hint: compare two inputs.\n\n" + problem, "skill_goal_id": GOAL}
    view = say(client, sid, "Work through one more injectivity example with me, with hints please", "more")
    assert sent_question(ai) is None and state(app)["uncued"] is False and "Hint:" in view["messages"][-1]["content"]
    # Without that wish the next question on the skill is the check without help, and the saved reason is about that skill.
    app.state.store.execute("UPDATE chat_sessions SET state=json_set(state,'$.recheck',?,'$.problem_status','complete') WHERE id=?", (GOAL, sid))
    ai.script["conversation_reply"] = {**issues("Decide whether k(n) = 5n is injective on the integers.")({}), "skill_goal_id": GOAL}
    say(client, sid, "One about injectivity", "plain")
    assert state(app)["uncued"] is True and state(app)["why"]["decision"]["skill_id"] == GOAL


@pytest.mark.parametrize("text", ["Let me continue on my own", "I'm ready to start on my own", "Let me continue without hints"])
def test_continuing_alone_keeps_the_open_problem(start, text):
    app, client, ai = start
    own = "Find the composite of two synthetic maps on {1, 2}."
    sid = open_thread(app, problem=own)
    say(client, sid, text, "alone")
    assert not (sent_question(ai) or {}).get("pose_now")
    assert (state(app)["current_problem"], state(app)["problem_status"], state(app)["parked_problems"]) == (own, "open", [])
    say(client, sid, "Give me another problem without help", "other")                # asking for another one still leaves it
    assert state(app)["uncued"] is True and [p["current_problem"] for p in state(app)["parked_problems"]] == [own]


def test_the_saved_reason_is_only_for_the_skill_that_was_asked_for(start):
    app, client, ai = start
    sid, late = open_thread(app), "m290.surjectivity_proofs"
    ai.script["conversation_reply"] = issues("Decide whether g(n) = 2n is surjective on the integers.")
    say(client, sid, "Give me a surjectivity problem without help", "topic")
    # Which skill it was is known only from this reply, so the tutor wrote its question without seeing the application's choice.
    ai.script["conversation_reply"] = graded(skill_goal_id=late, reply="Yes.\n\n" + SURJECTIVE, generated_problem=SURJECTIVE)
    say(client, sid, "No: 1 is not of the form 2n.", "answer")
    now = state(app)
    assert sent_question(ai) is None and now["current_problem"] == SURJECTIVE and (now.get("why") or {}).get("episode_id") != now["episode_id"]


def test_a_question_on_another_skill_is_sent_back_and_never_given_the_chosen_reason(start):
    app, client, ai = start
    sid = open_thread(app)
    skill = app.state.conversation.core("math290")["decision"]["skill_id"]
    ai.script["conversation_reply"] = {**issues(SURJECTIVE)({}), "skill_goal_id": next(g["id"] for g in goals290.goals(app.state.store, "math290") if g["id"] != skill)}
    say(client, sid, "Next question", "ask")
    assert purposes(ai).count("conversation_reply") == 2 and not (state(app).get("why") or {}).get("decision")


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


@pytest.mark.parametrize("where", ["homework", "lesson", "offer", "check"])
def test_start_review_also_works_in_homework_a_lesson_and_a_check(start, where):
    app, client, ai = start
    parent = "Prove that the assigned synthetic map is bijective."
    lesson = {"parent_problem": parent, "parent_context_id": "c", "parent_episode_id": None, "parent_status": "open", "topic": "maps", "problem": ""}
    extra = {"homework": {"mode": "HOMEWORK", "problem": parent, "homework": parent},
             "lesson": {"problem": "What is a map?", "detour": {**lesson, "phase": "learning"}}, "offer": {"detour": {**lesson, "phase": "proposed"}},
             "check": {"problem": parent, "diagnostic": {"index": 0, "skills": [{"id": "m290.relation_diagrams", "label": "Relations", "reason": ""}]}}}[where]
    sid = open_thread(app, **extra)
    observe(app.state.store, GOAL, "a1", created=time.time() - 3 * DAY)
    label = app.state.conversation.core("math290")["graph"]["nodes"][GOAL]["label"]
    say(client, sid, "Start a cold review, without help, for: " + label, "review")
    now = state(app)
    assert (now["why"]["decision"]["rule"], now["why"]["decision"]["skill_id"], now["why"]["episode_id"]) == ("delayed_review", GOAL, now["episode_id"])
    assert now["uncued"] is True and now["detour"] is None and app.state.conversation.row(sid)["mode"] == "LEARN"
    assert [p["current_problem"] for p in now["parked_problems"]] == [parent]
    assert not now.get("homework_statements") and (where != "check" or now["diagnostic"]["closed"])
    ai.script["conversation_reply"] = graded()
    say(client, sid, "A complete valid argument.", "answer")
    assert [(o.skill_id, o.condition) for o in overall(app)] == [(GOAL, "independent_unfamiliar")]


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
