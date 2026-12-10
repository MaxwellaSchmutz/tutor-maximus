"""SQLite access for the course-agnostic core.

Core modules (registry, kgraph, ledger) take any DbLike. tutor.db.Store already
satisfies it for the Math 290 workspace; CoreDB gives the Python tutor's own file
the same surface. The two files are never shared, attached or copied into each other.
"""
import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Protocol, runtime_checkable

from .db import dumps

META = "CREATE TABLE IF NOT EXISTS core_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"


@runtime_checkable
class DbLike(Protocol):
    def connect(self): ...
    def transaction(self): ...
    def rows(self, sql, args=()): ...
    def one(self, sql, args=()): ...
    def execute(self, sql, args=()): ...


class CoreDB:
    """One SQLite file. Each call opens its own connection, so a real path is required."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ensure_schema(self)

    @contextlib.contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @contextlib.contextmanager
    def transaction(self):
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            yield c

    def rows(self, sql, args=()):
        with self.connect() as c:
            return [dict(row) for row in c.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.rows(sql, args)
        return rows[0] if rows else None

    def execute(self, sql, args=()):
        with self.connect() as c:
            c.execute(sql, args)


def ensure_schema(db):
    """Additive only: creates core_meta when absent and touches nothing else."""
    db.execute(META)


def meta_get(db, key, default=None):
    """Read a JSON value. db is a DbLike or an open connection; a missing table reads as absent."""
    sql = "SELECT value FROM core_meta WHERE key=?"
    try:
        if isinstance(db, sqlite3.Connection):
            row = db.execute(sql, (key,)).fetchone()
        else:
            with db.connect() as c:
                row = c.execute(sql, (key,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return default
    return default if row is None else json.loads(row[0])


def meta_set(c, key, value):
    """Write a JSON value on the caller's connection, so it commits with the caller's transaction."""
    c.execute(META)
    c.execute("INSERT INTO core_meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, dumps(value)))
