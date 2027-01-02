"""Local task database (SQLite). The only place task state lives.

tasks: one row per contract that has entered the factory.
runs:  one row per role invocation (plan/test/build/select/review/verify/pr/merge, and resolve/ci/human_review), with its report.
       A run's role stays its kind; `flow` and `step` name the flow and the flow step it ran under.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

from .contracts import Task

STATUSES = ("queued", "planning", "building", "reviewing", "verifying", "pr_open", "conflict", "ci_failed",
            "changes_requested", "merged", "failed", "abandoned")
ROLES = ("plan", "test", "build", "select", "resolve", "ci", "human_review", "review", "security", "verify",
         "pr", "merge", "land")
ACTIVE = ("planning", "building", "reviewing", "verifying")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,
    plan          TEXT NOT NULL,
    contract      TEXT NOT NULL,
    status        TEXT NOT NULL,
    branch        TEXT,
    base_ref      TEXT,
    base_sha      TEXT,
    candidate_sha TEXT,
    pr_url        TEXT,
    claim         TEXT,
    claim_failed_at TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    note          TEXT,
    progress      TEXT,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL REFERENCES tasks(id),
    role       TEXT NOT NULL,
    attempt    INTEGER NOT NULL,
    model      TEXT,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    outcome    TEXT,
    sha        TEXT,
    report     TEXT,
    steps      INTEGER NOT NULL DEFAULT 0,
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS runs_task ON runs(task_id, id);
CREATE TABLE IF NOT EXISTS wiki_runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    op         TEXT NOT NULL,
    source     TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    outcome    TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0,
    sha        TEXT,
    branch     TEXT,
    pr_url     TEXT,
    report     TEXT,
    steps      INTEGER NOT NULL DEFAULT 0,
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd   REAL
);
CREATE INDEX IF NOT EXISTS wiki_runs_started ON wiki_runs(started_at, id);
CREATE TABLE IF NOT EXISTS release_reviews (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trunk         TEXT NOT NULL,
    release       TEXT NOT NULL,
    head          TEXT NOT NULL,
    base          TEXT NOT NULL,
    pr_url        TEXT,
    model         TEXT,
    prompt_version TEXT,
    outcome       TEXT,
    notes         TEXT NOT NULL DEFAULT '',
    report        TEXT NOT NULL DEFAULT '',
    steps         INTEGER NOT NULL DEFAULT 0,
    tokens_in     INTEGER NOT NULL DEFAULT 0,
    tokens_out    INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL,
    started_at    TEXT NOT NULL,
    ended_at      TEXT
);
CREATE INDEX IF NOT EXISTS release_reviews_head ON release_reviews(head, id);
CREATE INDEX IF NOT EXISTS release_reviews_promotion ON release_reviews(trunk, release, id);
CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY,
    task_id      TEXT NOT NULL,
    run_started  TEXT NOT NULL,
    text         TEXT NOT NULL,
    sent_at      TEXT NOT NULL,
    run_id       INTEGER,
    before_step  INTEGER,
    delivered_at TEXT,
    dropped_at   TEXT
);
CREATE TABLE IF NOT EXISTS land_tasks (
    task_id    TEXT PRIMARY KEY,
    record     TEXT NOT NULL,
    state      TEXT NOT NULL,
    code       TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS land_instances (
    board      TEXT PRIMARY KEY,
    record     TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS land_cache (
    id         INTEGER PRIMARY KEY CHECK (id=1),
    fetched_at TEXT NOT NULL
);
"""
# Columns added after the first release; ALTERed into older databases on open.
MIGRATIONS = {
    "tasks": [("progress", "TEXT"), ("pid", "INTEGER"), ("started_at", "TEXT"), ("heartbeat_at", "TEXT"),
              ("activity", "TEXT"), ("cost_usd", "REAL"), ("trunk", "TEXT"), ("stacked_on", "TEXT"),
              ("reviews_addressed", "INTEGER"), ("land_hold", "INTEGER"),
              ("land_holds", "INTEGER NOT NULL DEFAULT 0"),
              ("land_fixes", "INTEGER NOT NULL DEFAULT 0"), ("claim", "TEXT"), ("claim_failed_at", "TEXT")],
    "runs": [("steps", "INTEGER NOT NULL DEFAULT 0"), ("tokens_in", "INTEGER NOT NULL DEFAULT 0"),
             ("tokens_out", "INTEGER NOT NULL DEFAULT 0"), ("cost_usd", "REAL"),
             ("refused", "INTEGER NOT NULL DEFAULT 0"), ("transcript", "TEXT"),
             ("flow", "TEXT"), ("step", "TEXT"), ("prompt_version", "TEXT"), ("candidate", "INTEGER")],
}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path, timeout: float = 30.0, readonly: bool = False):
        self.path = path
        if readonly:
            self.conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=timeout)
            self.conn.row_factory = sqlite3.Row
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=timeout)
        self.conn.row_factory = sqlite3.Row
        # Readers never block writers in WAL; a locked switch is retried on the next open.
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ tasks

    def upsert_task(self, task: Task) -> None:
        """Insert a task as queued, or refresh its contract (status untouched)."""
        self.conn.execute(
            "INSERT INTO tasks (id, plan, contract, status, updated_at) VALUES (?, ?, ?, 'queued', ?) "
            "ON CONFLICT(id) DO UPDATE SET plan=excluded.plan, contract=excluded.contract, updated_at=excluded.updated_at",
            (task.id, task.plan, task.to_json(), now()))
        self.conn.commit()

    def update(self, task_id: str, **fields) -> None:
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"unknown status {fields['status']!r}")
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE tasks SET {cols}, updated_at=? WHERE id=?", (*fields.values(), now(), task_id))
        self.conn.commit()

    def task(self, task_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    def tasks(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()

    def contract(self, task_id: str) -> Task:
        row = self.task(task_id)
        if row is None:
            raise KeyError(task_id)
        return Task.from_json(row["contract"])

    def deps(self, task: Task) -> tuple[list[str], list[str]]:
        """(open, unmet): dependencies with an open PR, which a dependent is built on top of (stacked),
        and dependencies with neither a merged nor an open PR, annotated with their status."""
        open_, unmet = [], []
        for d in task.depends_on:
            row = self.task(d)
            if row is not None and row["status"] == "merged":
                continue
            if row is not None and row["status"] == "pr_open" and row["candidate_sha"]:
                open_.append(d)
            else:
                unmet.append(f"{d} ({row['status'] if row else 'not in factory'})")
        return open_, unmet

    def ready(self, task_id: str) -> bool:
        """Every dependency is merged or has an open PR to build on."""
        return not self.deps(self.contract(task_id))[1]

    # ------------------------------------------------------------ wiki runs

    def start_wiki_run(self, op: str, source: str, branch: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO wiki_runs (op, source, started_at, branch) VALUES (?, ?, ?, ?)",
            (op, source, now(), branch))
        self.conn.commit()
        return cur.lastrowid

    def update_wiki_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{name}=?" for name in fields)
        self.conn.execute(f"UPDATE wiki_runs SET {cols} WHERE id=?", (*fields.values(), run_id))
        self.conn.commit()

    def wiki_runs(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM wiki_runs ORDER BY id").fetchall()

    # ------------------------------------------------------------ release reviews

    def record_release_review(self, trunk: str, release: str, head: str, base: str, outcome: str,
                              notes: str = "", report: str = "", model: str | None = None,
                              prompt_version: str | None = None, pr_url: str | None = None,
                              steps: int = 0, tokens_in: int = 0, tokens_out: int = 0,
                              cost_usd: float | None = None, started_at: str | None = None,
                              ended_at: str | None = None) -> int:
        """Store one completed (or interrupted) review of a promotion head."""
        cur = self.conn.execute(
            "INSERT INTO release_reviews "
            "(trunk, release, head, base, pr_url, model, prompt_version, outcome, notes, report, "
            "steps, tokens_in, tokens_out, cost_usd, started_at, ended_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (trunk, release, head, base, pr_url, model, prompt_version, outcome, notes, report,
             steps, tokens_in, tokens_out, cost_usd, started_at or now(), ended_at or now()))
        self.conn.commit()
        return cur.lastrowid

    def last_release_review(self, trunk: str, release: str) -> sqlite3.Row | None:
        """The newest review for this trunk/release pair, regardless of outcome."""
        return self.conn.execute(
            "SELECT * FROM release_reviews WHERE trunk=? AND release=? ORDER BY id DESC LIMIT 1",
            (trunk, release)).fetchone()

    def latest_release_review(self, trunk: str, release: str) -> sqlite3.Row | None:
        return self.last_release_review(trunk, release)

    def release_review(self, trunk: str, release: str) -> sqlite3.Row | None:
        return self.last_release_review(trunk, release)

    def release_review_at(self, head: str) -> sqlite3.Row | None:
        """The newest review recorded for one exact trunk head."""
        return self.conn.execute(
            "SELECT * FROM release_reviews WHERE head=? ORDER BY id DESC LIMIT 1", (head,)).fetchone()

    def release_review_of_head(self, head: str) -> sqlite3.Row | None:
        return self.release_review_at(head)

    # ------------------------------------------------------------ messages

    def add_message(self, task_id: str, text: str) -> int:
        """Store a message for the task's current run and return its id."""
        row = self.task(task_id)
        if row is None:
            raise KeyError(task_id)
        cur = self.conn.execute(
            "INSERT INTO messages (task_id, run_started, text, sent_at) VALUES (?, ?, ?, ?)",
            (task_id, row["started_at"], text, now()))
        self.conn.commit()
        return cur.lastrowid

    def run_messages(self, task_id: str) -> list[sqlite3.Row]:
        """The task's current run's messages, oldest first."""
        row = self.task(task_id)
        if row is None:
            return []
        return self.conn.execute(
            "SELECT * FROM messages WHERE task_id=? AND run_started=? ORDER BY id",
            (task_id, row["started_at"])).fetchall()

    def message_label(self, message: sqlite3.Row) -> str:
        """The receiving run's label, as `factory show` and later agents' message histories name it."""
        received = self.conn.execute("SELECT * FROM runs WHERE id=?", (message["run_id"],)).fetchone()
        return f"{received['step'] or received['role']}#{received['attempt']}"

    def message_fate(self, message: sqlite3.Row) -> str:
        """What became of one of this run's messages, in the wording `factory show` uses."""
        if message["dropped_at"]:
            return "not delivered: the run ended first"
        if message["delivered_at"]:
            return f"{self.message_label(message)} got it before step {message['before_step']}"
        return "waiting"

    def deliver_messages(self, task_id: str, run_id: int | None, before_step: int) -> list[tuple[str, str]]:
        """Mark the current run's waiting messages delivered to one agent call, oldest first."""
        if run_id is None:
            return []
        try:
            # One transaction keeps parallel board connections from delivering the same message twice.
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.task(task_id)
            if row is None:
                self.conn.rollback()
                return []
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE task_id=? AND run_started=? "
                "AND delivered_at IS NULL AND dropped_at IS NULL ORDER BY id",
                (task_id, row["started_at"])).fetchall()
            if rows:
                self.conn.execute(
                    "UPDATE messages SET run_id=?, before_step=?, delivered_at=? "
                    "WHERE task_id=? AND run_started=? AND delivered_at IS NULL AND dropped_at IS NULL",
                    (run_id, before_step, now(), task_id, row["started_at"]))
            self.conn.commit()
            return [(r["sent_at"], r["text"]) for r in rows]
        except sqlite3.OperationalError as e:
            self.conn.rollback()
            if "database is locked" in str(e):
                return []                    # leave the messages waiting for the next model call
            raise
        except Exception:
            self.conn.rollback()
            raise

    def drop_messages(self, task_id: str) -> list[sqlite3.Row]:
        """Mark this run's still-waiting messages dropped, oldest first, and return them for logging."""
        try:
            # The same write lock as delivery keeps a message from being both delivered and dropped.
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.task(task_id)
            if row is None:
                self.conn.rollback()
                return []
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE task_id=? AND run_started=? "
                "AND delivered_at IS NULL AND dropped_at IS NULL ORDER BY id",
                (task_id, row["started_at"])).fetchall()
            if rows:
                self.conn.execute(
                    "UPDATE messages SET dropped_at=? WHERE task_id=? AND run_started=? "
                    "AND delivered_at IS NULL AND dropped_at IS NULL",
                    (now(), task_id, row["started_at"]))
            self.conn.commit()
            return rows
        except Exception:
            self.conn.rollback()
            raise

    # ------------------------------------------------------------ runs

    def start_run(self, task_id: str, role: str, attempt: int, model: str | None = None,
                  flow: str | None = None, step: str | None = None, candidate: int | None = None) -> int:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        cur = self.conn.execute(
            "INSERT INTO runs (task_id, role, attempt, model, flow, step, candidate, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, role, attempt, model, flow, step, candidate, now()))
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, outcome: str, report: str = "", sha: str | None = None) -> None:
        self.conn.execute("UPDATE runs SET ended_at=?, outcome=?, report=?, sha=? WHERE id=?",
                          (now(), outcome, report, sha, run_id))
        self.conn.commit()

    def progress(self, task_id: str, run_id: int, text: str, steps: int, tokens_in: int, tokens_out: int,
                 cost_usd: float | None = None, refused: int = 0) -> bool:
        """Advisory live progress for observers: True on commit, False when the board is locked."""
        try:
            self.conn.execute("UPDATE runs SET steps=?, tokens_in=?, tokens_out=?, cost_usd=?, refused=? WHERE id=?",
                              (steps, tokens_in, tokens_out, cost_usd, refused, run_id))
            self.conn.execute(
                "UPDATE tasks SET progress=?, cost_usd=(SELECT SUM(cost_usd) FROM runs WHERE task_id=?), "
                "heartbeat_at=?, updated_at=? WHERE id=?", (text, task_id, now(), now(), task_id))
            self.conn.commit()
        except sqlite3.OperationalError as e:
            if "database is locked" not in str(e):
                raise
            self.conn.rollback()
            return False
        return True

    def heartbeat(self, task_id: str, activity: str | None = None) -> bool:
        """Advisory last sign of life for observers: True on commit, False when the board is locked."""
        try:
            if activity is None:
                self.conn.execute("UPDATE tasks SET heartbeat_at=? WHERE id=?", (now(), task_id))
            else:
                self.conn.execute("UPDATE tasks SET heartbeat_at=?, activity=? WHERE id=?",
                                  (now(), activity[:500], task_id))
            self.conn.commit()
        except sqlite3.OperationalError as e:
            if "database is locked" not in str(e):
                raise
            self.conn.rollback()
            return False
        return True

    def claim(self, task_id: str, pid: int) -> None:
        """Record the process that is running this task (liveness is checked against it)."""
        self.conn.execute("UPDATE tasks SET pid=?, started_at=?, heartbeat_at=?, activity=NULL WHERE id=?",
                          (pid, now(), now(), task_id))
        self.conn.commit()

    def sync(self, tasks: dict[str, Task]) -> tuple[list[str], list[str], list[str]]:
        """Load every contract: new ones become queued, known ones get their contract refreshed
        (status untouched). Returns (added, updated, orphaned) task ids; orphaned = in the db
        but no longer in any plan."""
        added, updated = [], []
        for t in tasks.values():
            row = self.task(t.id)
            if row is None:
                added.append(t.id)
            elif row["contract"] != t.to_json():
                updated.append(t.id)
            self.upsert_task(t)
        orphaned = [r["id"] for r in self.tasks() if r["id"] not in tasks]
        return added, updated, orphaned

    def readiness(self, task_id: str) -> str:
        """A claim's holder, or 'ready', 'ready, stacks on <open PRs>', or what a task waits for."""
        row = self.task(task_id)
        if row is not None and row["claim"]:
            try:
                block = json.loads(row["claim"])
            except json.JSONDecodeError:
                block = {}

            def clock(value) -> tuple[str, dt.datetime | None]:
                text = str(value or "")
                try:
                    when = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
                    when = when.replace(tzinfo=dt.timezone.utc) if when.tzinfo is None \
                        else when.astimezone(dt.timezone.utc)
                    return f"{when:%H:%M}", when
                except ValueError:
                    return text[11:16], None

            host = block.get("host") or "another board"
            since, _ = clock(block.get("since"))
            heartbeat, heard = clock(block.get("heartbeat") or block.get("since"))
            from .claims import TTL             # claims imports DB; resolve the cycle only when needed
            silent = heard is not None and (dt.datetime.now(dt.timezone.utc) - heard).total_seconds() > TTL
            if silent:
                return f"claim on {host} silent since {heartbeat} UTC; a run takes it over"
            url = block.get("url") or row["pr_url"]
            return f"claimed on {host} since {since} UTC" + (f": {url}" if url else "")
        open_, unmet = self.deps(self.contract(task_id))
        if unmet:
            return "waits for " + ", ".join(unmet)
        return "ready" + (", stacks on " + ", ".join(open_) if open_ else "")

    def runs(self, task_id: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM runs WHERE task_id=? ORDER BY id", (task_id,)).fetchall()

    def spent_today(self) -> float:
        """USD spent by every run on this board since 00:00 UTC today; unpriced runs count as zero."""
        midnight = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        row = self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS spent FROM runs WHERE started_at >= ?",
            (midnight.isoformat(timespec="seconds"),),
        ).fetchone()
        return float(row["spent"])

    def last_report(self, task_id: str, role: str, outcome: str) -> str:
        """The newest report of `role` that ended with `outcome`, e.g. the plan a PR was built from."""
        row = self.conn.execute("SELECT report FROM runs WHERE task_id=? AND role=? AND outcome=? ORDER BY id DESC",
                                (task_id, role, outcome)).fetchone()
        return (row["report"] or "") if row else ""


def open_db(home: Path, readonly: bool = False) -> DB:
    return DB(home / "factory.db", readonly=readonly)


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def seconds_since(ts: str | None) -> float | None:
    if not ts:
        return None
    return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(ts)).total_seconds()
