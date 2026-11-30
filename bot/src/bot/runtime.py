"""Private durable dialogue/tasks/card snapshots. No dependency on llm-gateway."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time


class ExpiredAction(ValueError):
    pass


class DialogueStore:
    def __init__(
        self,
        path=":memory:",
        *,
        clock=time.time,
        context_seconds=7200,
        max_turns=20,
        max_context_bytes=24000,
    ):
        self.clock = clock
        self.context_seconds = context_seconds
        self.max_turns = max_turns
        self.max_context_bytes = max_context_bytes
        self.lock = threading.RLock()
        self._file_lock = None
        if str(path) != ":memory:":
            import fcntl

            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.parent.is_symlink() or path.parent.stat().st_mode & 0o077:
                raise ValueError("Bot data directory must have mode 700")
            if path.is_symlink():
                raise ValueError("Bot database must not be a symlink")
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            if os.fstat(fd).st_mode & 0o077:
                os.close(fd)
                raise ValueError("Bot database must have mode 600")
            os.close(fd)
            lock_path = path.with_suffix(path.suffix + ".lock")
            if lock_path.is_symlink():
                raise ValueError("Bot lock file must not be a symlink")
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._file_lock = fd
        self.db = sqlite3.connect(
            str(path), check_same_thread=False, isolation_level=None
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS operation_context (
                operation_id TEXT PRIMARY KEY, scope TEXT NOT NULL, source_card TEXT);
            CREATE TABLE IF NOT EXISTS observed_events (
                event_id TEXT PRIMARY KEY, created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS conversations (
                scope TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0,
                snapshot TEXT NOT NULL DEFAULT '{}', snapshot_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY, scope TEXT NOT NULL, user_text TEXT NOT NULL,
                reply TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,
                message_id TEXT NOT NULL, kind TEXT NOT NULL, input TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL,
                prompt_version TEXT, model TEXT, error TEXT);
            CREATE INDEX IF NOT EXISTS tasks_pending ON tasks(state,created_at);
            CREATE TABLE IF NOT EXISTS cards (
                card_id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,
                view TEXT NOT NULL, actions TEXT NOT NULL, expires_at REAL NOT NULL,
                message_id TEXT);
        """)
        self.db.execute("UPDATE tasks SET state='pending' WHERE state='running'")
        self.db.execute("UPDATE tasks SET state='uncertain' WHERE state='sending'")

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def close(self):
        with self.lock:
            self.db.close()
            if self._file_lock is not None:
                os.close(self._file_lock)
                self._file_lock = None

    def enqueue(self, task_id, scope, actor, message_id, kind, value):
        with self.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO conversations(scope) VALUES (?)", (scope,)
            )
            changed = db.execute(
                "INSERT OR IGNORE INTO tasks"
                "(task_id,scope,actor,message_id,kind,input,created_at) VALUES (?,?,?,?,?,?,?)",
                (
                    task_id,
                    scope,
                    actor,
                    message_id,
                    kind,
                    json.dumps(value),
                    self.clock(),
                ),
            ).rowcount
        return bool(changed)

    def claim(self):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM tasks t WHERE state='pending' AND NOT EXISTS ("
                "SELECT 1 FROM tasks r WHERE r.scope=t.scope AND r.state IN ('running','sending')) "
                "ORDER BY created_at,rowid LIMIT 1"
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE tasks SET state='running' WHERE task_id=?",
                    (row["task_id"],),
                )
            return dict(row) if row else None

    def task_state(self, identifier, state, *, prompt_version="", model="", error=""):
        with self.lock:
            self.db.execute(
                "UPDATE tasks SET state=?,prompt_version=?,model=?,error=? WHERE task_id=?",
                (state, prompt_version, model, error, identifier),
            )

    def context(self, scope):
        cutoff = self.clock() - self.context_seconds
        with self.transaction() as db:
            db.execute("DELETE FROM turns WHERE created_at<?", (cutoff,))
            db.execute("DELETE FROM observed_events WHERE created_at<?", (cutoff,))
            db.execute(
                "DELETE FROM tasks WHERE created_at<? AND state IN ('done','failed','stale','uncertain')",
                (self.clock() - 86400,),
            )
            db.execute(
                "UPDATE conversations SET snapshot='{}',snapshot_at=0 WHERE snapshot_at<?",
                (cutoff,),
            )
            db.execute("DELETE FROM cards WHERE expires_at<?", (self.clock() - 86400,))
            row = db.execute(
                "SELECT * FROM conversations WHERE scope=?", (scope,)
            ).fetchone()
            rows = db.execute(
                "SELECT * FROM turns WHERE scope=? ORDER BY id DESC LIMIT ?",
                (scope, self.max_turns),
            ).fetchall()
        history = []
        budget = self.max_context_bytes
        for turn in rows:
            size = len((turn["user_text"] + turn["reply"]).encode("utf-8"))
            if size > budget:
                break
            history[0:0] = [
                {"role": "user", "content": turn["user_text"]},
                {"role": "assistant", "content": turn["reply"]},
            ]
            budget -= size
        snapshot = (
            json.loads(row["snapshot"])
            if row and row["snapshot_at"] >= self.clock() - 600
            else {}
        )
        return history, snapshot, row["revision"] if row else 0

    def finish_turn(self, scope, revision, user_text, reply, snapshot=None):
        with self.transaction() as db:
            row = db.execute(
                "SELECT revision FROM conversations WHERE scope=?", (scope,)
            ).fetchone()
            if not row or row["revision"] != revision:
                return False
            db.execute(
                "INSERT INTO turns(scope,user_text,reply,created_at) VALUES (?,?,?,?)",
                (scope, user_text, reply, self.clock()),
            )
            if snapshot is not None:
                db.execute(
                    "UPDATE conversations SET snapshot=?,snapshot_at=? WHERE scope=?",
                    (json.dumps(snapshot), self.clock(), scope),
                )
            return True

    def save_card(self, scope, actor, view, *, ttl=600):
        identifier = secrets.token_urlsafe(18)
        actions = {}
        # The renderer consumes handles; identities/parameters stay server-side.
        for item in view.get("items", []):
            for action in item.get("actions", []):
                token = secrets.token_urlsafe(18)
                action["value"] = {"card_id": identifier, "token": token}
                actions[token] = {
                    "action": action["action"],
                    "arguments": action.get("arguments", {}),
                }
        for action in view.get("actions", []):
            if action.get("url"):
                continue
            token = secrets.token_urlsafe(18)
            action["value"] = {"card_id": identifier, "token": token}
            actions[token] = {
                "action": action["action"],
                "arguments": action.get("arguments", {}),
            }
        with self.lock:
            self.db.execute(
                "INSERT INTO cards(card_id,scope,actor,view,actions,expires_at) VALUES (?,?,?,?,?,?)",
                (
                    identifier,
                    scope,
                    actor,
                    json.dumps(view),
                    json.dumps(actions),
                    self.clock() + ttl,
                ),
            )
        return identifier

    def bind_message(self, card_id, message_id):
        with self.lock:
            self.db.execute(
                "UPDATE cards SET message_id=? WHERE card_id=?", (message_id, card_id)
            )

    def accept_button(self, actor, card_id, token, event_id):
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM cards WHERE card_id=?", (card_id,)
            ).fetchone()
            if row is None or row["actor"] != actor:
                raise ExpiredAction("这张卡片不属于你，请打开与机器人的私聊。")
            if row["expires_at"] < self.clock():
                raise ExpiredAction("卡片已过期，请点击新卡片中的刷新入口。")
            action = json.loads(row["actions"]).get(token)
            if not action:
                raise ExpiredAction("按钮无效，请刷新卡片。")
            # Writes reuse one durable operation ID across double clicks/event redelivery.
            write = action["action"] in (
                "join",
                "end",
                "subscribe",
                "approve",
                "deny",
                "revoke",
                "unsubscribe",
            )
            if action["action"] == "resume":
                write = action.get("arguments", {}).get("action") in (
                    "join",
                    "end",
                    "subscribe",
                    "approve",
                    "deny",
                    "revoke",
                    "unsubscribe",
                )
            identifier = "button:" + (card_id + ":" + token if write else event_id)
            db.execute(
                "INSERT OR IGNORE INTO conversations(scope) VALUES (?)", (row["scope"],)
            )
            inserted = db.execute(
                "INSERT OR IGNORE INTO tasks"
                "(task_id,scope,actor,message_id,kind,input,created_at) VALUES (?,?,?,?,?,?,?)",
                (
                    identifier,
                    row["scope"],
                    actor,
                    row["message_id"] or "",
                    "button",
                    json.dumps({**action, "source_card": card_id}),
                    self.clock(),
                ),
            ).rowcount
            if inserted:
                db.execute(
                    "UPDATE conversations SET revision=revision+1 WHERE scope=?",
                    (row["scope"],),
                )
            return bool(inserted)

    def remember_operation(self, operation_id, task):
        with self.lock:
            source = (
                json.loads(task["input"]).get("source_card", "")
                if task["kind"] == "button"
                else ""
            )
            self.db.execute(
                "INSERT OR IGNORE INTO operation_context VALUES (?,?,?)",
                (operation_id, task["scope"], source),
            )

    def operation_context(self, operation_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM operation_context WHERE operation_id=?", (operation_id,)
            ).fetchone()
            return dict(row) if row else {}

    def latest_scope(self, actor, fallback):
        with self.lock:
            row = self.db.execute(
                "SELECT scope FROM tasks WHERE actor=? ORDER BY created_at DESC LIMIT 1",
                (actor,),
            ).fetchone()
            return row["scope"] if row else fallback

    def card(self, card_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM cards WHERE card_id=?", (card_id,)
            ).fetchone()
            return dict(row) if row else None

    def set_snapshot(self, scope, revision, snapshot):
        with self.lock:
            return bool(
                self.db.execute(
                    "UPDATE conversations SET snapshot=?,snapshot_at=? "
                    "WHERE scope=? AND revision=?",
                    (json.dumps(snapshot), self.clock(), scope, revision),
                ).rowcount
            )

    def observe_event(self, scope, identifier, summary):
        with self.transaction() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO observed_events VALUES (?,?)",
                (identifier, self.clock()),
            ).rowcount
            if inserted:
                db.execute(
                    "INSERT OR IGNORE INTO conversations(scope) VALUES (?)", (scope,)
                )
                db.execute(
                    "UPDATE conversations SET revision=revision+1 WHERE scope=?",
                    (scope,),
                )
                db.execute(
                    "INSERT INTO turns(scope,user_text,reply,created_at) VALUES (?,?,?,?)",
                    (scope, "（会参谋业务状态更新）", summary, self.clock()),
                )
