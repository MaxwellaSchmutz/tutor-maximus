"""Sign-in accounts, named sessions, the split between the workspace and the Python course, and the gateway between them."""
import hashlib
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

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


def test_a_session_saved_without_a_name_is_signed_out(app):
    store = app.state.store
    assert "account" in {c["name"] for c in store.rows("PRAGMA table_info(sessions)")}
    for token, account in (("old-token", None), ("gone-token", "someone-removed")):
        store.execute("INSERT INTO sessions (token,csrf,expires,account) VALUES (?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), "c", time.time() + 999, account))
        old = TestClient(app, cookies={"tutor_session": token})
        assert old.get("/api/me").status_code == 401 and old.get("/api/courses").status_code == 401
        assert 'id="signin"' in old.get("/").text


def test_the_session_table_gains_its_column_on_an_existing_database(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PASSWORD", OWNER["password"])
    first = create_app(tmp_path, DemoProvider())
    first.state.store.execute("ALTER TABLE sessions DROP COLUMN account")
    first.state.store.execute("INSERT INTO sessions VALUES (?,?,?)", (hashlib.sha256(b"kept").hexdigest(), "c", time.time() + 999))
    again = create_app(tmp_path, DemoProvider())
    assert again.state.store.one("SELECT account FROM sessions") == {"account": None}
    assert signed(again, OWNER).get("/api/courses").status_code == 200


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
