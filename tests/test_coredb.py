"""CoreDB gives the Python tutor's file the same access surface as the Math 290 Store."""
import sqlite3

import pytest

from tutor.coredb import CoreDB, DbLike, ensure_schema, meta_get, meta_set
from tutor.db import Store


@pytest.fixture(params=["coredb", "store"])
def db(request, tmp_path):
    made = CoreDB(tmp_path / "core" / "core.sqlite3") if request.param == "coredb" else Store(tmp_path / "workspace")
    made.execute("CREATE TABLE IF NOT EXISTS probe(id TEXT PRIMARY KEY, n INTEGER NOT NULL)")
    return made


def test_store_and_coredb_both_satisfy_the_protocol(db):
    assert isinstance(db, DbLike)
    assert not isinstance(object(), DbLike) and not isinstance(sqlite3.connect(":memory:"), DbLike)
    db.execute("INSERT INTO probe VALUES (?,?)", ("a", 1))
    with db.transaction() as c:
        c.execute("INSERT INTO probe VALUES (?,?)", ("b", 2))
        assert isinstance(c, sqlite3.Connection) and c.execute("SELECT n FROM probe WHERE id='b'").fetchone()["n"] == 2
    assert db.rows("SELECT * FROM probe ORDER BY id") == [{"id": "a", "n": 1}, {"id": "b", "n": 2}]
    assert db.one("SELECT n FROM probe WHERE id=?", ("b",)) == {"n": 2}
    assert db.one("SELECT n FROM probe WHERE id=?", ("missing",)) is None


def test_exception_rolls_back_the_whole_transaction(db):
    db.execute("INSERT INTO probe VALUES ('kept',1)")
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            c.execute("INSERT INTO probe VALUES ('lost',2)")
            c.execute("UPDATE probe SET n=99 WHERE id='kept'")
            raise RuntimeError("stop")
    with pytest.raises(sqlite3.IntegrityError):
        with db.connect() as c:
            c.execute("INSERT INTO probe VALUES ('also-lost',3)")
            c.execute("INSERT INTO probe VALUES ('kept',4)")
    assert db.rows("SELECT * FROM probe") == [{"id": "kept", "n": 1}]
    with db.transaction() as c:                      # the file is not left locked
        c.execute("INSERT INTO probe VALUES ('after',5)")
    assert db.one("SELECT COUNT(*) AS n FROM probe")["n"] == 2


def test_a_second_writer_waits_for_the_open_transaction(tmp_path):
    db = CoreDB(tmp_path / "core.sqlite3")
    db.execute("CREATE TABLE probe(id TEXT PRIMARY KEY)")
    with db.transaction() as c:
        c.execute("INSERT INTO probe VALUES ('first')")
        other = sqlite3.connect(db.path, timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
            assert other.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 0   # uncommitted work is invisible
        finally:
            other.close()
    assert db.one("SELECT COUNT(*) AS n FROM probe")["n"] == 1


def test_meta_round_trips_json_and_commits_with_the_callers_transaction(db):
    ensure_schema(db)
    assert meta_get(db, "marker") is None and meta_get(db, "marker", {"n": 0}) == {"n": 0}
    with db.transaction() as c:
        meta_set(c, "marker", {"done": True, "counts": [1, 2], "label": "é"})
        assert meta_get(c, "marker")["counts"] == [1, 2]     # visible on the writing connection
    assert meta_get(db, "marker") == {"done": True, "counts": [1, 2], "label": "é"}
    with db.transaction() as c:
        meta_set(c, "marker", 7)                              # replaces, never duplicates
    assert meta_get(db, "marker") == 7 and db.one("SELECT COUNT(*) AS n FROM core_meta")["n"] == 1
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            meta_set(c, "marker", "rolled back")
            raise RuntimeError("stop")
    assert meta_get(db, "marker") == 7


def test_meta_get_before_the_table_exists_is_absent_not_an_error(tmp_path):
    store = Store(tmp_path)
    assert meta_get(store, "lm_backfill_v1", "absent") == "absent"
    assert store.one("SELECT name FROM sqlite_master WHERE name='core_meta'") is None    # a read creates nothing
    with store.transaction() as c:
        meta_set(c, "lm_backfill_v1", {"rows": 3})
    assert meta_get(store, "lm_backfill_v1") == {"rows": 3}


def test_opening_an_existing_file_is_additive(tmp_path):
    path = tmp_path / "python.sqlite3"
    with sqlite3.connect(path) as raw:
        raw.execute("CREATE TABLE turns (turn INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        raw.execute("INSERT INTO turns VALUES (0,'{\"plan\":\"kept\"}')")
    raw.close()
    before = sqlite3.connect(path).execute("SELECT sql FROM sqlite_master WHERE name='turns'").fetchone()[0]
    db = CoreDB(path)
    CoreDB(path)                                              # idempotent
    assert db.rows("SELECT * FROM turns") == [{"turn": 0, "body": '{"plan":"kept"}'}]
    assert db.one("SELECT sql FROM sqlite_master WHERE name='turns'")["sql"] == before
    assert {r["name"] for r in db.rows("SELECT name FROM sqlite_master WHERE type='table'")} == {"turns", "core_meta"}


def test_two_core_files_do_not_share_rows(tmp_path):
    one, two = CoreDB(tmp_path / "a" / "one.sqlite3"), CoreDB(tmp_path / "b" / "two.sqlite3")
    with one.transaction() as c:
        meta_set(c, "owner", "one")
    assert meta_get(one, "owner") == "one" and meta_get(two, "owner") is None
    assert one.path.is_file() and two.path.is_file() and one.path != two.path
