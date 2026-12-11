import contextlib
import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path

from .config import DATA


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def uid(prefix=""):
    return prefix + secrets.token_hex(12)


def digest(value):
    return hashlib.sha256((value if isinstance(value, bytes) else dumps(value).encode())).hexdigest()


class Store:
    def __init__(self, root=DATA, recover=True):
        # recover=False is for a second process (an operator script) opening a store the server may be using:
        # crash recovery belongs to the one process that owns the running jobs.
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "files").mkdir(exist_ok=True)
        self.path = self.root / "workspace.sqlite3"
        self.keypath = self.root / "grading.sqlite3"
        with self.connect() as c:
            c.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, csrf TEXT, expires REAL);
            CREATE TABLE IF NOT EXISTS courses (id TEXT PRIMARY KEY, title TEXT, goal TEXT, scope TEXT,
              deadline TEXT, minutes INTEGER, created REAL, plan_version INTEGER DEFAULT 1, status TEXT DEFAULT 'ready');
            CREATE TABLE IF NOT EXISTS skills (id TEXT PRIMARY KEY, course_id TEXT, label TEXT, description TEXT,
              prerequisites TEXT, position INTEGER);
            CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, course_id TEXT, skill_id TEXT, family TEXT,
              kind TEXT, prompt TEXT, choices TEXT, hints TEXT, lesson TEXT, verified INTEGER,
              source TEXT, fingerprint TEXT);
            CREATE TABLE IF NOT EXISTS assignments (id TEXT PRIMARY KEY, course_id TEXT, kind TEXT, phase TEXT,
              previous_phase TEXT, revision INTEGER, slots TEXT, cursor INTEGER, closed INTEGER,
              policy TEXT, policy_hash TEXT, settings TEXT, created REAL, ended REAL, plan_version INTEGER);
            CREATE TABLE IF NOT EXISTS events (assignment_id TEXT, event_id TEXT, hash TEXT, result TEXT,
              created REAL, PRIMARY KEY(assignment_id,event_id));
            CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, assignment_id TEXT, item_id TEXT,
              slot INTEGER, text TEXT, ink TEXT, snapshot_hash TEXT, confirmed TEXT, vision TEXT,
              status TEXT, verdict TEXT, assisted INTEGER, fresh INTEGER, created REAL,
              UNIQUE(assignment_id,slot));
            CREATE TABLE IF NOT EXISTS transcription_corrections (id TEXT PRIMARY KEY, attempt_id TEXT,
              snapshot_hash TEXT, reading TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS drafts (assignment_id TEXT, slot INTEGER, body TEXT,
              PRIMARY KEY(assignment_id,slot));
            CREATE TABLE IF NOT EXISTS exposure (family TEXT PRIMARY KEY, reason TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS presentations (family TEXT PRIMARY KEY, assignment_id TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS reservations (family TEXT, assignment_id TEXT, PRIMARY KEY(family,assignment_id));
            CREATE TABLE IF NOT EXISTS blueprints (id TEXT PRIMARY KEY, course_id TEXT, items TEXT);
            CREATE TABLE IF NOT EXISTS heldout (item_id TEXT PRIMARY KEY, blueprint_id TEXT);
            CREATE TABLE IF NOT EXISTS disclosures (id TEXT PRIMARY KEY, family TEXT, assignment_id TEXT,
              kind TEXT, ordinal INTEGER, created REAL, UNIQUE(family,kind,ordinal));
            CREATE TABLE IF NOT EXISTS evidence (attempt_id TEXT PRIMARY KEY, course_id TEXT, skill_id TEXT,
              family TEXT, kind TEXT, outcome TEXT, eligible INTEGER, created REAL, due REAL);
            CREATE TABLE IF NOT EXISTS gaps (id TEXT PRIMARY KEY, course_id TEXT, skill_id TEXT,
              parent_skill TEXT, status TEXT, sources TEXT, probes TEXT, return_point TEXT, round_id TEXT,
              UNIQUE(course_id,skill_id));
            CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, course_id TEXT, version INTEGER,
              reason TEXT, body TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, course_id TEXT, assignment_id TEXT,
              role TEXT, text TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS lessons (id TEXT PRIMARY KEY, course_id TEXT, skill_id TEXT,
              body TEXT, question TEXT, status TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, course_id TEXT, name TEXT, hash TEXT,
              duplicate_of TEXT, role TEXT, status TEXT, pages TEXT, analysis TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, course_id TEXT, target TEXT,
              status TEXT, result TEXT, created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS ai_calls (id TEXT PRIMARY KEY, purpose TEXT, model TEXT,
              status TEXT, input_tokens INTEGER, output_tokens INTEGER, seconds REAL, created REAL);
            """)
            for key, value in [("profile", {"name": "Maxwell", "onboarded": False}),
                               ("owner_secret", secrets.token_hex(32))]:
                c.execute("INSERT OR IGNORE INTO meta VALUES (?,?)", (key, dumps(value)))
            # Interrupted jobs are recoverable, never silently treated as completed.
            if recover:
                c.execute("UPDATE jobs SET status='interrupted' WHERE status IN ('queued','running')")
        with contextlib.closing(sqlite3.connect(self.keypath)) as c:
            c.execute("CREATE TABLE IF NOT EXISTS keys (item_id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            c.commit()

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

    def key(self, item_id):
        with contextlib.closing(sqlite3.connect(self.keypath)) as c:
            row = c.execute("SELECT body FROM keys WHERE item_id=?", (item_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def put_key(self, item_id, body):
        with contextlib.closing(sqlite3.connect(self.keypath)) as c:
            c.execute("INSERT OR IGNORE INTO keys VALUES (?,?)", (item_id, dumps(body)))
            c.commit()

    def job(self, kind, course_id, target=""):
        job_id = uid("job_")
        self.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)",
                     (job_id, kind, course_id, target, "queued", "{}", time.time(), time.time()))
        return job_id

    def finish_job(self, job_id, status, result):
        self.execute("UPDATE jobs SET status=?,result=?,updated=? WHERE id=?",
                     (status, dumps(result), time.time(), job_id))
