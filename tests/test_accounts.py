"""Sign-in accounts, named sessions, the split between the workspace and the Python course, and the gateway between them."""
import hashlib
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import loop_engine
import python_tutor
from tutor import config
from tutor.demo_provider import DemoProvider
from tutor.server import create_app

WEB = Path(__file__).resolve().parents[1] / "web"
OWNER = {"name": "maxwell", "password": "owner-secret"}
LEARNER = {"name": "asia", "password": "learner-secret"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASSWORD", OWNER["password"])
    monkeypatch.setattr(config, "LEARNER_PASSWORD", LEARNER["password"])
    return create_app(tmp_path / "math", DemoProvider())


@pytest.fixture
def python(app, tmp_path, monkeypatch):
    """The Python course service behind the gateway, on its own scratch database."""
    path = tmp_path / "python" / "asia_tutor.sqlite3"
    path.parent.mkdir()
    monkeypatch.setattr(python_tutor, "DB", path)
    monkeypatch.setattr(python_tutor, "model", DemoProvider())
    monkeypatch.setattr(python_tutor, "gateway", True)
    seen = {}

    async def recorded(scope, receive, send):
        """The Python app, noting what the gateway sent it last."""
        async def read():
            message = await receive()
            seen["body"] = seen.get("body", b"") + message.get("body", b"")
            return message
        seen.clear()
        seen.update(method=scope["method"], path=scope["path"], query=scope["query_string"].decode(),
                    headers={k.decode(): v.decode() for k, v in scope["headers"]})
        await python_tutor.app(scope, read, send)
    app.state.python_transport = httpx.ASGITransport(app=recorded)
    monkeypatch.setattr(python_tutor.app, "seen", seen, raising=False)
    return python_tutor.app


def signed(app, account):
    client = TestClient(app, follow_redirects=False)
    assert client.post("/api/login", json=account).status_code == 200
    client.headers["X-CSRF-Token"] = client.get("/api/me").json()["csrf"]
    return client


def test_a_visitor_always_gets_the_same_sign_in_page(app):
    visitor = TestClient(app, follow_redirects=False)
    for path in ("/", "/?classic=1", "/?next=%2Fworkspace"):
        page = visitor.get(path)
        assert page.status_code == 200 and 'id="signin"' in page.text and 'name="name"' in page.text and 'name="password"' in page.text
        assert "tutor_session" not in page.headers.get("set-cookie", "")
    for name in ("signin.html", "signin.js", "home.html", "home.js", "shell.js"):
        text = (WEB / name).read_text(encoding="utf-8").lower()
        assert not any(word in text for word in ("maxwell", "asia", "python", "math 290")), name
    assert visitor.get("/api/home").status_code == 401 and visitor.get("/api/me").status_code == 401
    assert visitor.get("/api/bootstrap").json() == {"authenticated": False}


def test_names_are_trimmed_and_case_blind_and_passwords_are_exact(app):
    visitor = TestClient(app)
    assert visitor.post("/api/login", json={"password": OWNER["password"]}).status_code == 422       # a password alone names nobody
    assert visitor.post("/api/login", json={"name": "maxwell", "password": "wrong"}).status_code == 401
    assert visitor.post("/api/login", json={"name": "nobody", "password": OWNER["password"]}).status_code == 401
    assert visitor.post("/api/login", json={"name": "asia", "password": OWNER["password"]}).status_code == 401
    assert visitor.post("/api/login", json={"name": "maxwell", "password": ""}).status_code == 401
    assert visitor.get("/api/me").status_code == 401
    assert visitor.post("/api/login", json={"name": "  MaxWell ", "password": OWNER["password"]}).status_code == 200
    assert visitor.get("/api/me").json()["name"] == "maxwell"
    cookie = visitor.post("/api/login", json=LEARNER).headers["set-cookie"].lower()
    assert "tutor_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert visitor.get("/api/me").json()["name"] == "asia"


def test_repeated_wrong_passwords_are_slowed_down(app):
    visitor = TestClient(app)
    codes = [visitor.post("/api/login", json={"name": "asia", "password": "guess"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    assert visitor.post("/api/login", json=LEARNER).status_code == 429
    assert visitor.post("/api/login", json=OWNER).status_code == 200      # another name is not held up


def test_account_names_and_the_override_list_come_from_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASSWORD", "pw-one")
    monkeypatch.setattr(config, "OWNER_NAME", "Robin")
    monkeypatch.setattr(config, "LEARNER_NAME", "Sam")
    monkeypatch.setattr(config, "LEARNER_PASSWORD", "pw-two")
    assert config.accounts() == {"robin": {"name": "Robin", "password": "pw-one", "space": "workspace"},
                                 "sam": {"name": "Sam", "password": "pw-two", "space": "python"}}
    monkeypatch.setattr(config, "ACCOUNTS", '[{"name":"Kim","password":"pw-three","space":"python"},{"name":"x","password":"y","space":"other"}]')
    assert config.accounts() == {"kim": {"name": "Kim", "password": "pw-three", "space": "python"}}
    app = create_app(tmp_path, DemoProvider())
    assert TestClient(app).post("/api/login", json={"name": "robin", "password": "pw-one"}).status_code == 401
    assert signed(app, {"name": "kim", "password": "pw-three"}).get("/api/home").json()["user"] == {"name": "Kim"}


def test_sessions_of_the_earlier_release_sign_nobody_in_and_its_table_is_left_alone(app):
    store = app.state.store
    # The earlier release inserts three values by position, so its table must keep its three columns for a rollback to work.
    assert [c["name"] for c in store.rows("PRAGMA table_info(sessions)")] == ["token", "csrf", "expires"]
    store.execute("INSERT INTO sessions VALUES (?,?,?)", (hashlib.sha256(b"old-token").hexdigest(), "c", time.time() + 999))
    old = TestClient(app, cookies={"tutor_session": "old-token"})
    assert old.get("/api/me").status_code == 401 and old.get("/api/courses").status_code == 401
    assert 'id="signin"' in old.get("/").text
    signed(app, OWNER)
    assert store.one("SELECT COUNT(*) n FROM sessions")["n"] == 1      # new sessions are not visible to the earlier release
    assert store.one("SELECT account FROM account_sessions") == {"account": "maxwell"}


def test_a_session_of_a_removed_or_expired_account_is_signed_out(app, monkeypatch):
    owner, learner = signed(app, OWNER), signed(app, LEARNER)
    app.state.store.execute("UPDATE account_sessions SET expires=? WHERE account='maxwell'", (time.time() - 1,))
    assert owner.get("/api/me").status_code == 401
    monkeypatch.setattr(config, "LEARNER_NAME", "someone-else")
    assert learner.get("/api/me").status_code == 401


def test_changing_a_password_ends_the_sessions_opened_with_the_old_one(app, python, monkeypatch):
    owner, learner = signed(app, OWNER), signed(app, LEARNER)
    assert learner.get("/python/state").status_code == 200
    monkeypatch.setattr(config, "LEARNER_PASSWORD", "a-new-learner-secret")
    assert learner.get("/api/me").status_code == 401 and learner.get("/python/state").status_code == 401
    assert owner.get("/api/me").status_code == 200      # the other account is not touched
    assert signed(app, {"name": "asia", "password": "a-new-learner-secret"}).get("/api/me").status_code == 200
    monkeypatch.setattr(config, "PASSWORD", "a-new-owner-secret")
    assert owner.get("/api/courses").status_code == 401 and 'id="signin"' in owner.get("/").text
    row = app.state.store.one("SELECT * FROM account_sessions WHERE account='asia'")
    assert "a-new-learner-secret" not in "".join(str(v) for v in row.values())


def test_the_learner_cannot_sign_in_on_a_protected_site_until_a_password_is_set(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASSWORD", OWNER["password"])
    assert config.LEARNER_PASSWORD == "" and config.accounts()["asia"]["password"] == ""
    visitor = TestClient(create_app(tmp_path / "protected", DemoProvider()))
    for guess in ("asia", "", OWNER["password"]):
        assert visitor.post("/api/login", json={"name": "asia", "password": guess}).status_code == 401, guess
    assert visitor.get("/api/me").status_code == 401
    assert visitor.post("/api/login", json=OWNER).status_code == 200
    # Loopback use without a site password keeps the simple default.
    monkeypatch.setattr(config, "PASSWORD", "")
    assert config.accounts()["asia"]["password"] == "asia"
    assert TestClient(create_app(tmp_path / "local", DemoProvider())).post("/api/login", json={"name": "asia", "password": "asia"}).status_code == 200


def test_wrong_guesses_from_one_caller_do_not_lock_the_account_for_others(app):
    def caller(address):
        # The reverse proxy is the peer; the caller is the last address it appended.
        return TestClient(app, client=("10.0.0.7", 50000), headers={"X-Forwarded-For": address})
    noisy = caller("203.0.113.1")
    codes = [noisy.post("/api/login", json={"name": "maxwell", "password": "guess"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    assert noisy.post("/api/login", json=OWNER).status_code == 429
    assert caller("198.51.100.4, 203.0.113.1").post("/api/login", json=OWNER).status_code == 429      # an invented first entry does not help
    assert caller("203.0.113.2").post("/api/login", json={"name": " MAXWELL ", "password": OWNER["password"]}).status_code == 200
    # Invented names share one count per caller, and a successful sign-in leaves nothing behind.
    other = caller("203.0.113.3")
    codes = [other.post("/api/login", json={"name": f"nobody-{i}", "password": "x"}).status_code for i in range(12)]
    assert codes == [401] * 10 + [429] * 2
    assert {k for k in app.state.limits if k[-1] == "login"} == {("203.0.113.1", "maxwell", "login"), ("203.0.113.3", "", "login")}


def test_signing_out_ends_the_session(app):
    owner = signed(app, OWNER)
    assert TestClient(app, cookies=dict(owner.cookies)).post("/api/logout").status_code == 403      # needs the session's token
    assert owner.post("/api/logout").status_code == 200
    assert owner.get("/api/me").status_code == 401 and 'id="signin"' in owner.get("/").text


def test_home_lists_the_courses_of_the_workspace_account(app):
    owner = signed(app, OWNER)
    page = owner.get("/")
    assert page.status_code == 200 and "Your courses" in page.text and 'id="signin"' not in page.text
    home = owner.get("/api/home").json()
    assert home["user"] == {"name": "maxwell"} and home["csrf"] == owner.headers["X-CSRF-Token"]
    listed = {c["id"]: c for c in home["courses"]}
    assert set(listed) == {c["id"] for c in owner.get("/api/courses").json()} - {"cs"} and "math290" in listed
    for card in home["courses"]:
        assert set(card) == {"id", "title", "kind", "href", "status", "next"} and card["kind"] == "workspace"
        assert card["href"] == "/workspace?course=" + card["id"] and card["title"] and card["status"]
    assert listed["math290"]["next"] == "Start a session"
    owner.post("/api/courses/math290/chat-session/initialize", json={"event_id": "home-card"})
    assert {c["id"]: c for c in owner.get("/api/home").json()["courses"]}["math290"]["next"] == "Continue your session"


def test_the_workspace_page_and_old_links_still_open(app):
    owner = signed(app, OWNER)
    page = owner.get("/workspace?classic=1")
    assert page.status_code == 200 and "/assets/chat.js" in page.text and "/assets/shell.js" in page.text
    moved = owner.get("/?legacy=1")
    assert moved.status_code == 303 and moved.headers["location"] == "/workspace?legacy=1"
    assert owner.get("/api/bootstrap").json()["authenticated"] is True
    assert owner.get("/sw.js").status_code == 200 and owner.get("/assets/shell.js").status_code == 200
    for script in ("app.js", "chat.js", "studio.js"):
        text = (WEB / script).read_text(encoding="utf-8")
        assert "/api/login" not in text and 'type="password"' not in text and "location.replace('/?next='" in text
    worker = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "'/workspace'" in worker and "['/'," not in worker and "caches.match('/')" not in worker


def test_every_page_loads_the_shared_header_and_theme():
    for name in ("signin.html", "home.html", "index.html"):
        page = (WEB / name).read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/assets/theme.css">' in page and 'src="/assets/shell.js"' in page
        assert "<script>" not in page and "<style" not in page
    shell = (WEB / "shell.js").read_text(encoding="utf-8")
    assert "'site-bar'" in shell and "/api/me" in shell and "/api/logout" in shell and "dataset.course" in shell
    assert ".site-bar{" in (WEB / "theme.css").read_text(encoding="utf-8")


def test_a_python_account_is_kept_out_of_the_workspace(app, python):
    learner = signed(app, LEARNER)
    assert learner.get("/api/me").json()["name"] == "asia"
    assert learner.get("/api/bootstrap").json() == {"authenticated": False}
    for path in ("/api/courses", "/api/courses/math290", "/api/jobs", "/api/courses/math290/learner-model", "/v1/assignments/x/events", "/assessment-imports"):
        assert learner.get(path).status_code == 403, path
    assert learner.post("/api/courses", json={"title": "t", "goal": "g"}).status_code == 403
    assert learner.post("/v1/assignments/x/events", json={}).status_code == 403
    assert learner.post("/api/onboard", json={"name": "x"}).status_code == 403
    assert learner.get("/?classic=1").status_code == 200      # the course list, not the workspace
    assert learner.post("/api/logout").status_code == 200


def test_a_workspace_account_and_a_visitor_are_kept_out_of_the_python_course(app, python):
    owner, visitor = signed(app, OWNER), TestClient(app, follow_redirects=False)
    for path in ("/python/", "/python/state", "/python"):
        assert owner.get(path).status_code == 403, path
    assert owner.post("/python/draft", json={}).status_code == 403
    page = visitor.get("/python/", headers={"Accept": "text/html,application/xhtml+xml"})
    assert page.status_code == 303 and page.headers["location"] == "/"
    assert visitor.get("/python/state", headers={"Accept": "application/json"}).status_code == 401
    assert visitor.post("/python/draft", json={}).status_code == 401


def test_the_gateway_forwards_to_the_python_course(app, python):
    learner = signed(app, LEARNER)
    assert learner.get("/python").headers["location"] == "/python/"
    page = learner.get("/python/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html") and "<script" in page.text
    assert "script-src 'self' 'unsafe-inline'" in page.headers["content-security-policy"]
    state = learner.get("/python/state")
    assert state.status_code == 200 and state.json()["turn"] == 0
    assert "'unsafe-inline'" not in state.headers["content-security-policy"].split("style-src")[0] and state.headers["cache-control"] == "no-store"
    for name in ("shell.js", "theme.css", "mark.svg"):
        assert learner.get("/python/" + name).content == (WEB / name).read_bytes()
    assert learner.get("/python/nothing-here").status_code == 404
    # The service itself answers nobody else.
    direct = TestClient(python, follow_redirects=False)
    assert direct.get("/state").status_code == 303 and direct.get("/health").status_code == 200

    seen = python.seen
    reply = learner.post("/python/draft?x=1&y=two", content=b'{"turn":0,"plan":"p","code":"c"}', headers={"Content-Type": "application/json", "Origin": "http://testserver"})
    assert reply.status_code == 200
    assert (seen["method"], seen["path"], seen["query"], seen["body"]) == ("POST", "/draft", "x=1&y=two", b'{"turn":0,"plan":"p","code":"c"}')
    sent = seen["headers"]
    assert sent["x-tutor-gateway"] == "1" and sent["x-tutor-user"] == "asia" and sent["host"] == "testserver"
    assert sent["origin"] == "http://testserver" and sent["content-type"] == "application/json" and "cookie" not in sent
    assert learner.get("/python/state").json()["draft"]["code"] == "c"
    # A caller cannot pass itself off as another user, and another site cannot post through the gateway.
    learner.get("/python/state", headers={"X-Tutor-User": "maxwell", "X-Tutor-Gateway": "0"})
    assert seen["headers"]["x-tutor-user"] == "asia" and seen["headers"]["x-tutor-gateway"] == "1"
    seen.clear()
    assert learner.post("/python/draft", json={"turn": 0, "plan": "", "code": "evil"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert seen == {}


def test_the_python_card_reports_the_course_state(app, python):
    learner = signed(app, LEARNER)
    page = learner.get("/")
    assert page.status_code == 200 and page.text == signed(app, OWNER).get("/").text      # one course list page for everyone
    home = learner.get("/api/home").json()
    assert home["user"] == {"name": "asia"} and len(home["courses"]) == 1
    card, state = home["courses"][0], learner.get("/python/state").json()
    assert card == {"id": "python", "title": "Python programming", "kind": "python", "href": "/python/",
                    "status": f"First check: 0 of {state['entrance']} done", "next": state["title"]}


def test_without_the_python_service_the_course_is_shown_as_not_running(app):
    learner = signed(app, LEARNER)
    card = learner.get("/api/home").json()["courses"][0]
    assert card["status"] == "This course is not running here." and card["href"] == "" and card["id"] == "python"
    assert learner.get("/python/").status_code == 503 and learner.get("/python/state").status_code == 503


def test_an_unreachable_python_service_does_not_break_the_course_list(app):
    def refuse(request):
        raise httpx.ConnectError("down")
    app.state.python_transport = httpx.MockTransport(refuse)
    learner = signed(app, LEARNER)
    card = learner.get("/api/home").json()["courses"][0]
    assert card["status"] == "This course cannot be reached right now." and card["href"] == "/python/"
    assert learner.get("/python/state").status_code == 502


def test_without_a_password_the_owner_needs_no_sign_in(tmp_path):
    assert config.PASSWORD == ""
    app = create_app(tmp_path, DemoProvider())
    local = TestClient(app, follow_redirects=False)
    page = local.get("/")
    assert page.status_code == 200 and "Your courses" in page.text and "tutor_session=" in page.headers["set-cookie"]
    assert local.get("/api/home").json()["user"] == {"name": "maxwell"}
    fresh = TestClient(app)
    assert fresh.get("/api/bootstrap").json()["authenticated"] is True and fresh.get("/api/courses").status_code == 200
    assert fresh.post("/api/login", json={"name": "maxwell", "password": ""}).status_code == 401


def test_the_python_service_can_require_a_shared_gateway_key(app, python, monkeypatch):
    monkeypatch.setattr(python_tutor, "gateway_key", "shared-key")
    direct = TestClient(python, follow_redirects=False)
    for sent in ({}, {"X-Tutor-Gateway": "1"}, {"X-Tutor-Gateway": "shared-key-and-more"}):
        assert direct.get("/state", headers=sent).status_code == 303, sent
    assert direct.get("/state", headers={"X-Tutor-Gateway": "shared-key"}).status_code == 200
    assert direct.get("/health").status_code == 200
    learner = signed(app, LEARNER)
    assert learner.get("/python/state").status_code == 303      # the app has no key yet
    monkeypatch.setattr(config, "GATEWAY_KEY", "shared-key")
    assert learner.get("/python/state").status_code == 200
    assert learner.get("/api/home").json()["courses"][0]["status"].startswith("First check")


@pytest.fixture
def mathloop(app, tmp_path, monkeypatch):
    """The Math 290 lesson course behind the gateway: a second copy of the course program, on its own scratch database."""
    engine = loop_engine.load("proofs290", tmp_path / "loop" / "proofs290_loop.sqlite3", monkeypatch)
    monkeypatch.setattr(engine, "model", DemoProvider())
    monkeypatch.setattr(engine, "gateway", True)
    monkeypatch.setattr(engine, "look_ahead", lambda turn, row: None)       # nothing is graded in the background here
    seen = {}

    async def recorded(scope, receive, send):
        seen.update(path=scope["path"], headers={k.decode(): v.decode() for k, v in scope["headers"]})
        await engine.app(scope, receive, send)
    app.state.loop_transports["proofs290"] = httpx.ASGITransport(app=recorded)
    engine.seen = seen
    return engine


def test_each_account_opens_its_own_lesson_course_and_not_the_other(app, python, mathloop):
    owner, learner, visitor = signed(app, OWNER), signed(app, LEARNER), TestClient(app, follow_redirects=False)
    assert owner.get("/course/proofs290").headers["location"] == "/course/proofs290/"
    page = owner.get("/course/proofs290/")
    assert page.status_code == 200 and "<h1>Math 290</h1>" in page.text and "Python programming" not in page.text
    assert "script-src 'self' 'unsafe-inline'" in page.headers["content-security-policy"]
    sent = mathloop.seen["headers"]
    assert sent["x-tutor-gateway"] == "1" and sent["x-tutor-user"] == "maxwell" and "cookie" not in sent
    state = owner.get("/course/proofs290/state")
    assert (state.json()["turn"], state.json()["entrance"], state.json()["diagnostic"]) == (0, 10, "questions")
    assert "'unsafe-inline'" not in state.headers["content-security-policy"].split("style-src")[0] and state.headers["cache-control"] == "no-store"
    said = owner.post("/course/proofs290/answer", json={"turn": 0, "plan": "Check the definition.", "code": "Each input has one output."}).json()
    assert said["turn"] == 1 and said["history"][0]["withheld"] is True and not said["history"][0]["observations"]
    # Each course is closed to the other account, and the answer above went to the Math course's own file only.
    for path in ("/python/", "/python/state"):
        assert owner.get(path).status_code == 403, path
    for path in ("/course/proofs290/", "/course/proofs290/state", "/course/proofs290"):
        assert learner.get(path).status_code == 403, path
    assert learner.post("/course/proofs290/answer", json={"turn": 1, "plan": "p", "code": "c"}).status_code == 403
    assert learner.get("/python/state").json()["turn"] == 0 and owner.get("/course/proofs290/state").json()["turn"] == 1
    assert mathloop.DB != python_tutor.DB and mathloop.DB.name == "proofs290_loop.sqlite3" and mathloop.DB.is_file()
    # A visitor is sent to the sign-in page, and another site cannot post through the gateway.
    page = visitor.get("/course/proofs290/", headers={"Accept": "text/html,application/xhtml+xml"})
    assert page.status_code == 303 and page.headers["location"] == "/"
    assert visitor.get("/course/proofs290/state").status_code == 401 and visitor.post("/course/proofs290/answer", json={}).status_code == 401
    mathloop.seen.clear()
    assert owner.post("/course/proofs290/draft", json={"turn": 1, "plan": "", "code": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert mathloop.seen == {}
    owner.get("/course/proofs290/state", headers={"X-Tutor-User": "asia", "X-Tutor-Gateway": "0"})
    assert mathloop.seen["headers"]["x-tutor-user"] == "maxwell" and mathloop.seen["headers"]["x-tutor-gateway"] == "1"
    assert TestClient(mathloop.app, follow_redirects=False).get("/state").status_code == 303


def test_the_owner_sees_the_lesson_course_first_and_the_chat_workspace_under_its_own_name(app, python, mathloop):
    owner, learner = signed(app, OWNER), signed(app, LEARNER)
    cards, state = owner.get("/api/home").json()["courses"], owner.get("/course/proofs290/state").json()
    assert cards[0] == {"id": "proofs290", "title": "Math 290", "kind": "course", "href": "/course/proofs290/",
                        "status": "First check: 0 of 10 done", "next": state["title"]}
    older = {c["id"]: c for c in cards[1:]}
    assert older["math290"]["title"] == "Math 290 · chat workspace" and older["math290"]["href"] == "/workspace?course=math290"
    assert all(c["kind"] == "workspace" for c in older.values()) and owner.get("/workspace?course=math290").status_code == 200
    assert learner.get("/api/home").json()["courses"] == [{"id": "python", "title": "Python programming", "kind": "python", "href": "/python/",
                                                           "status": "First check: 0 of 10 done", "next": learner.get("/python/state").json()["title"]}]


def test_the_math_course_service_can_require_the_shared_gateway_key(app, mathloop, monkeypatch):
    monkeypatch.setattr(mathloop, "gateway_key", "shared-key")
    owner = signed(app, OWNER)
    assert owner.get("/course/proofs290/state").status_code == 303      # the app has no key yet
    assert owner.get("/api/home").json()["courses"][0]["status"] == "This course cannot be reached right now."
    monkeypatch.setattr(config, "GATEWAY_KEY", "shared-key")
    assert owner.get("/course/proofs290/state").status_code == 200
    assert owner.get("/api/home").json()["courses"][0]["status"] == "First check: 0 of 10 done"


def run_signin(search):
    """Run web/signin.js in node with a stub page, submit the form, and return where the page went."""
    import json, shutil, subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    stub = """
const went=[];let submit;
globalThis.location={origin:'https://tutor.example',pathname:'/',search:%s,hash:'#sources',replace:u=>went.push(['replace',u]),reload:()=>went.push(['reload'])};
globalThis.document={getElementById:id=>id==='signin'?{addEventListener:(n,f)=>{submit=f;},querySelector:()=>({})}:{}};
globalThis.FormData=class{get(){return 'x';}};
globalThis.fetch=async()=>({ok:true});
%s
submit({preventDefault(){}}).then(()=>console.log(JSON.stringify(went)));
""" % (json.dumps(search), (WEB / "signin.js").read_text(encoding="utf-8"))
    out = subprocess.run([node, "--input-type=module", "-"], input=stub, capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_sign_in_only_follows_an_address_on_this_site():
    assert run_signin("?next=%2Fworkspace%3Fcourse%3Dmath290%23ledger") == [["replace", "/workspace?course=math290#ledger"]]
    for other in ("/%09/evil.example/x", "/%0A/evil.example", "//evil.example/x", "/%5Cevil.example", "%5C%5Cevil.example", "https://evil.example/x",
                  "javascript:alert(1)", "https://tutor.example.evil.example/", "%20//evil.example"):
        assert run_signin("?next=" + other) == [["replace", "/"]], other
    # Without ?next= the same address is loaded again: the course list, or the workspace for a link saved before it moved.
    assert run_signin("") == [["reload"]] and run_signin("?classic=1") == [["reload"]]


def test_an_old_workspace_link_survives_sign_in(app):
    visitor = TestClient(app, follow_redirects=False)
    assert 'id="signin"' in visitor.get("/?classic=1").text
    assert visitor.post("/api/login", json=OWNER).status_code == 200
    moved = visitor.get("/?classic=1")      # what the sign-in page loads next
    assert moved.status_code == 303 and moved.headers["location"] == "/workspace?classic=1"


def test_the_worker_opens_the_kept_workspace_page_when_the_site_cannot_be_reached():
    worker = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "url.pathname==='/workspace'||url.pathname==='/'" in worker and "caches.match('/workspace')" in worker
    assert "tutor-maximus-shell-v18" not in worker      # a changed worker needs a new cache name


def test_the_workspace_asks_for_sign_in_when_the_session_belongs_to_another_account(app):
    import re
    refusal = signed(app, LEARNER).post("/api/courses/math290/chat-session/x/events", json={})
    assert refusal.status_code == 403
    chat, studio = (WEB / "chat.js").read_text(encoding="utf-8"), (WEB / "studio.js").read_text(encoding="utf-8")
    asked = re.search(r"needsLogin=error\.status===401\|\|\(error\.status===403&&/([^/]+)/i", chat)
    assert asked and re.search(asked[1], refusal.json()["detail"], re.I)
    asked = re.search(r"err\.status===401\|\|err\.status===403&&/([^/]+)/i\.test\(err\.message\)\)\{S\.needsLogin=true;\}", studio)
    assert asked and re.search(asked[1], refusal.json()["detail"], re.I)


def test_the_header_and_buttons_share_one_shape():
    import re
    theme = (WEB / "theme.css").read_text(encoding="utf-8")
    assert ".site-bar .site-name{min-width:0;" in theme and "text-overflow:ellipsis" in theme.split(".site-bar .site-name{")[1].split("}")[0]
    assert "@media(max-width:480px){.site-bar{" in theme and "flex-shrink:0" not in theme.split(".site-bar .site-user{")[1].split("}")[0]
    for name in ("chat.css", "style.css", "studio.css"):
        assert not re.search(r"border-radius:[789]px", (WEB / name).read_text(encoding="utf-8")), name
    page = (WEB.parent / "python_tutor.html").read_text(encoding="utf-8")
    button = page.split("button:where(:not(.site-bar *)){")[1].split("}")[0]
    site = theme.split(".site-button{")[1].split("}")[0]
    for rule in ("min-height:44px", "border:1px solid var(--accent)", "border-radius:var(--r-m)"):
        assert rule in button and rule in site, rule
    assert "font-size:14px" in button and "font:600 14px/" in site


def test_the_python_course_has_one_name_everywhere():
    from tutor.course_python import SPEC
    page = (WEB.parent / "python_tutor.html").read_text(encoding="utf-8")
    assert f'<body data-course="{SPEC.title}">' in page and f"<h1>{SPEC.title}</h1>" in page and f"<title>{SPEC.title} · " in page


def test_the_workspace_names_no_person(tmp_path):
    import json
    from tutor import db, learning, study
    for module in (db, learning, study):
        text = Path(module.__file__).read_text(encoding="utf-8").lower()
        assert "maxwell" not in text and "asia" not in text, module.__name__
    app = create_app(tmp_path, DemoProvider())
    assert json.loads(app.state.store.one("SELECT value FROM meta WHERE key='profile'")["value"]) == {"name": "", "onboarded": False}
    assert TestClient(app).get("/api/bootstrap").json()["profile"]["name"] == "maxwell"      # the account name, until the learner types one


def test_the_list_of_courses_of_an_account_decides_what_it_opens_and_is_shown(app, python, mathloop, monkeypatch):
    import json
    accounts = [{"name": "both", "password": "pw-both", "space": "python", "courses": ["python", "proofs290"]},
                {"name": "wide", "password": "pw-wide", "space": "workspace", "courses": ["proofs290", "python"]},
                {"name": "none", "password": "pw-none", "space": "python", "courses": []},
                {"name": "plain", "password": "pw-plain", "space": "workspace", "courses": []}]
    monkeypatch.setattr(config, "ACCOUNTS", json.dumps(accounts))
    both, wide, none, plain = (signed(app, {"name": a["name"], "password": a["password"]}) for a in accounts)
    listed = lambda client: [(c["id"], c["kind"], c["href"]) for c in client.get("/api/home").json()["courses"]]
    assert listed(both) == [("python", "python", "/python/"), ("proofs290", "course", "/course/proofs290/")]
    assert both.get("/python/state").status_code == 200 and both.get("/course/proofs290/state").status_code == 200
    assert both.get("/api/courses").status_code == 403                  # the space still decides the workspace
    cards = listed(wide)
    assert cards[:2] == [("proofs290", "course", "/course/proofs290/"), ("python", "python", "/python/")] and {c[1] for c in cards[2:]} == {"workspace"}
    assert wide.get("/python/state").status_code == 200 and wide.get("/api/courses").status_code == 200
    assert listed(none) == [] and none.get("/python/").status_code == 403 and none.get("/python/state").status_code == 403
    assert none.get("/course/proofs290/state").status_code == 403
    assert {c[1] for c in listed(plain)} == {"workspace"} and plain.get("/python/state").status_code == 403
    assert not any("chat workspace" in c["title"] for c in plain.get("/api/home").json()["courses"])
