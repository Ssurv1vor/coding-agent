from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4


class HistoryError(OSError):
    pass


@dataclass
class Conversation:
    workspace: str
    allow_run: bool
    id: str = field(default_factory=lambda: uuid4().hex)
    messages: list[dict] = field(default_factory=list)
    context: list[list[dict]] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    result: dict | None = None
    round: int = 0
    round_limit: int | None = None
    version: int = 0


class History:
    def __init__(self, path: Path):
        self.path = path
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    workspace TEXT NOT NULL,
                    allow_run INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot TEXT NOT NULL
                )
            """)

    @contextmanager
    def _connect(self):
        try:
            with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                db.row_factory = sqlite3.Row
                yield db
        except sqlite3.Error as error:
            raise HistoryError("无法访问本地对话历史数据库。") from error

    @staticmethod
    def _conversation(row: sqlite3.Row | None) -> Conversation | None:
        if row is None:
            return None
        return Conversation(
            row["workspace"], bool(row["allow_run"]), id=row["id"], version=row["version"],
            **json.loads(row["snapshot"]),
        )

    def list(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, workspace, title FROM conversations ORDER BY updated_at DESC, id DESC"
            )]

    def load(self, conversation_id: str) -> Conversation | None:
        with self._connect() as db:
            return self._conversation(db.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone())

    def latest(self, workspace: str, allow_run: bool) -> Conversation | None:
        with self._connect() as db:
            return self._conversation(db.execute(
                "SELECT * FROM conversations WHERE workspace = ? AND allow_run = ? ORDER BY updated_at DESC LIMIT 1",
                (workspace, allow_run),
            ).fetchone())

    def save(self, chat: Conversation) -> bool:
        snapshot = json.dumps({
            "messages": chat.messages, "context": chat.context, "tools": chat.tools,
            "result": chat.result, "round": chat.round, "round_limit": chat.round_limit,
        }, ensure_ascii=False)
        with self._connect() as db:
            if chat.version == 0:
                title = " ".join(chat.messages[0]["content"].split())[:60] or "新对话"
                change = db.execute(
                    "INSERT OR IGNORE INTO conversations VALUES (?, ?, ?, ?, ?, 1, ?)",
                    (chat.id, chat.workspace, chat.allow_run, title, time.time_ns(), snapshot),
                )
            else:
                change = db.execute(
                    "UPDATE conversations SET snapshot = ?, updated_at = ?, version = version + 1 WHERE id = ? AND version = ?",
                    (snapshot, time.time_ns(), chat.id, chat.version),
                )
            updated = change.rowcount == 1
        if updated:
            chat.version += 1
        return updated
