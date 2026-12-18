"""Category (l): the two tutors keep separate records, and tests never touch the real data folder."""
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "data"
WATCHED = ("asia_tutor.sqlite3", "workspace.sqlite3", "grading.sqlite3")


def fingerprint():
    """Existence, size and mtime only; the real files are never opened."""
    out = {}
    for name in WATCHED:
        path = REAL / name
        out[name] = (path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else None
    return out


BEFORE = fingerprint()      # taken before this module imports either application

import python_tutor            # noqa: E402
from tutor import config     # noqa: E402
from tutor.demo_provider import DemoProvider    # noqa: E402
from tutor.server import create_app             # noqa: E402

PYTHON_CANARY = "PYTHON_ONLY_CANARY_7f3a91"
MATH_CANARY = "MATH_ONLY_CANARY_c52e08"


def inside(path, folder):
    return Path(folder).resolve() in Path(path).resolve().parents


def holds(folder, text):
    """Raw byte search of every file, so the check does not depend on either schema."""
    return [p.name for p in sorted(Path(folder).rglob("*")) if p.is_file() and text.encode() in p.read_bytes()]


def test_conftest_points_every_default_path_away_from_the_real_data():
    assert python_tutor.DB == Path(os.environ["PYTHON_TUTOR_DB"]) and not inside(python_tutor.DB, REAL)
    assert python_tutor.DB.parent != config.DATA and not inside(python_tutor.DB, config.DATA)
    assert config.KEY == "" and config.PASSWORD == "" and config.ORIGIN == ""
    assert Path(os.environ["TUTOR_ENV_FILE"]).read_text(encoding="utf-8") == ""
    if os.environ.get("TUTOR_REAL_DATA_TESTS") != "1":
        assert config.DATA == Path(os.environ["TUTOR_DATA_DIR"]).resolve()
        assert config.DATA != REAL.resolve() and not inside(config.DATA, REAL)
        # The supplied-history folder holds a private chat export; a hermetic run points it at nothing.
        assert config.EXAMPLE != (ROOT / "example").resolve() and not inside(config.EXAMPLE, ROOT)
        assert not config.EXAMPLE.exists()


def test_a_math290_chat_started_in_a_hermetic_run_imports_no_supplied_history(tmp_path):
    if os.environ.get("TUTOR_REAL_DATA_TESTS") == "1":
        pytest.skip("the opt-in real-data run reads the supplied history on purpose")
    app = create_app(tmp_path, DemoProvider())
    try:
        with TestClient(app) as math:
            math.headers["X-CSRF-Token"] = math.get("/api/bootstrap").json()["csrf"]
            started = math.post("/api/courses/math290/chat-session/initialize", json={"event_id": "isolation-start"})
            assert started.status_code == 200, started.text
        store = app.state.store
        assert store.one("SELECT COUNT(*) AS n FROM chat_sessions")["n"] == 1
        assert store.one("SELECT COUNT(*) AS n FROM chat_transcript_sources")["n"] == 0
        assert store.one("SELECT COUNT(*) AS n FROM chat_messages WHERE kind LIKE 'import%'")["n"] == 0
    finally:
        app.state.source_digests.close()


def test_importing_python_tutor_never_creates_or_touches_the_real_database():
    assert fingerprint() == BEFORE
    assert python_tutor.DB.parent.is_dir()             # the import created only its scratch folder


def test_default_adapter_refuses_without_a_key_instead_of_calling_out(tmp_path, monkeypatch):
    import urllib.request
    from tutor.ai import AIUnavailable, DeepSeek
    from tutor.db import Store
    def refuse(*args, **kwargs):
        raise AssertionError("no request may be sent")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(AIUnavailable):
        DeepSeek(Store(tmp_path)).complete("connection_test", "s", {})


def test_the_two_apps_write_disjoint_files_and_neither_sees_the_others_text(tmp_path, monkeypatch):
    math_root = tmp_path / "math"
    python_dir = python_tutor.DB.parent
    assert not inside(python_tutor.DB, math_root) and not inside(math_root, python_dir)
    monkeypatch.setattr(python_tutor, "model", DemoProvider())
    app = create_app(math_root, DemoProvider())
    try:
        with TestClient(app) as math, TestClient(python_tutor.app) as py:
            math.headers["X-CSRF-Token"] = math.get("/api/bootstrap").json()["csrf"]
            made = math.post("/api/courses", json={"title": MATH_CANARY, "goal": "Synthetic goal " + MATH_CANARY, "defer_prepare": True})
            assert made.status_code == 200, made.text
            state = py.get("/state")
            assert state.status_code == 200, state.text
            sent = py.post("/answer", json={"turn": state.json()["turn"], "plan": "Add each value. " + PYTHON_CANARY,
                                             "code": "def total(xs):\n    return sum(xs)  # " + PYTHON_CANARY + "\n"})
            assert sent.status_code == 200, sent.text
            assert sent.json()["turn"] == state.json()["turn"] + 1
    finally:
        app.state.source_digests.close()
    math_files = {p.name for p in math_root.rglob("*") if p.is_file()}
    python_files = {p.name for p in python_dir.rglob("*") if p.is_file()}
    assert {"workspace.sqlite3", "grading.sqlite3"} <= math_files and python_tutor.DB.name in python_files
    assert not {p.resolve() for p in math_root.rglob("*")} & {p.resolve() for p in python_dir.rglob("*")}
    # Each canary was really stored by its own app, and only there.
    assert holds(python_dir, PYTHON_CANARY) and holds(math_root, MATH_CANARY)
    assert holds(math_root, PYTHON_CANARY) == [] and holds(python_dir, MATH_CANARY) == []
    if os.environ.get("TUTOR_REAL_DATA_TESTS") != "1":       # the default data dir is scratch; real data is never opened
        assert holds(config.DATA, PYTHON_CANARY) == [] and holds(config.DATA, MATH_CANARY) == []
    assert fingerprint() == BEFORE


def test_python_state_never_calls_the_provider(monkeypatch):
    ai = DemoProvider(fail={"*"})
    monkeypatch.setattr(python_tutor, "model", ai)
    with TestClient(python_tutor.app) as py:
        assert py.get("/state").status_code == 200
    assert ai.calls == []
