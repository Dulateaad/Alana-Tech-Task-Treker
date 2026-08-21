from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator

from bot.config import DATA_DIR, DB_PATH, DIGEST_HOUR, DIGEST_MINUTE, TZ_NAME

_lock = threading.Lock()


@dataclass
class Chat:
    chat_id: int
    title: str | None
    tz: str
    digest_hour: int
    digest_minute: int
    enabled: bool
    last_digest_on: str | None


ACTIVE_STATUSES = ("todo", "doing", "blocked", "open")
ACTIVE_SQL = "status IN ('todo','doing','blocked','open')"


@dataclass
class Task:
    id: int
    chat_id: int
    thread_id: int | None
    creator_id: int | None
    creator_name: str | None
    assignee: str | None
    title: str
    due_at: str | None
    remind_at: str | None
    repeat_rule: str | None
    status: str
    priority: str | None
    tags: str | None
    created_at: str
    done_at: str | None


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT,
                tz TEXT NOT NULL DEFAULT 'Asia/Almaty',
                digest_hour INTEGER NOT NULL DEFAULT 9,
                digest_minute INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_digest_on TEXT
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                thread_id INTEGER,
                creator_id INTEGER,
                creator_name TEXT,
                assignee TEXT,
                title TEXT NOT NULL,
                due_at TEXT,
                remind_at TEXT,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                done_at TEXT,
                FOREIGN KEY (chat_id) REFERENCES chats(chat_id)
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_chat_status ON tasks(chat_id, status);
            CREATE INDEX IF NOT EXISTS idx_tasks_remind ON tasks(status, remind_at);
            """
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        if "repeat_rule" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN repeat_rule TEXT")
        if "priority" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN priority TEXT")
        if "tags" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN tags TEXT")
        conn.execute("UPDATE tasks SET status = 'todo' WHERE status = 'open'")


def upsert_chat(chat_id: int, title: str | None) -> Chat:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        if row:
            conn.execute("UPDATE chats SET title = ? WHERE chat_id = ?", (title, chat_id))
        else:
            conn.execute(
                """
                INSERT INTO chats (chat_id, title, tz, digest_hour, digest_minute, enabled)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (chat_id, title, TZ_NAME, DIGEST_HOUR, DIGEST_MINUTE),
            )
        row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
    return _chat(row)


def get_chat(chat_id: int) -> Chat | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
    return _chat(row) if row else None


def list_chats() -> list[Chat]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM chats WHERE enabled = 1").fetchall()
    return [_chat(row) for row in rows]


def set_digest_time(chat_id: int, hour: int, minute: int) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE chats SET digest_hour = ?, digest_minute = ? WHERE chat_id = ?",
            (hour, minute, chat_id),
        )


def mark_digest_sent(chat_id: int, local_date: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE chats SET last_digest_on = ? WHERE chat_id = ?",
            (local_date, chat_id),
        )


def add_task(
    *,
    chat_id: int,
    thread_id: int | None,
    creator_id: int | None,
    creator_name: str | None,
    assignee: str | None,
    title: str,
    due_at: str | None,
    remind_at: str | None,
    repeat_rule: str | None = None,
    priority: str | None = None,
    tags: str | None = None,
    status: str = "todo",
) -> Task:
    created_at = _utc_now()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks (
                chat_id, thread_id, creator_id, creator_name, assignee,
                title, due_at, remind_at, repeat_rule, status, priority, tags, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                thread_id,
                creator_id,
                creator_name,
                assignee,
                title,
                due_at,
                remind_at,
                repeat_rule,
                status,
                priority,
                tags,
                created_at,
            ),
        )
        task_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _task(row)


def get_task(task_id: int) -> Task | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _task(row) if row else None


def list_active_tasks(chat_id: int) -> list[Task]:
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM tasks
            WHERE chat_id = ? AND {ACTIVE_SQL}
            ORDER BY
                CASE priority WHEN 'high' THEN 0 WHEN 'mid' THEN 1 WHEN 'low' THEN 2 ELSE 3 END,
                CASE status WHEN 'blocked' THEN 0 WHEN 'doing' THEN 1 ELSE 2 END,
                CASE WHEN due_at IS NULL THEN 1 ELSE 0 END,
                due_at ASC,
                id ASC
            """,
            (chat_id,),
        ).fetchall()
    return [_task(row) for row in rows]


def list_open_tasks(chat_id: int) -> list[Task]:
    return list_active_tasks(chat_id)


def list_due_reminders(now_iso: str) -> list[Task]:
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM tasks
            WHERE {ACTIVE_SQL}
              AND remind_at IS NOT NULL
              AND remind_at <= ?
            ORDER BY remind_at ASC, id ASC
            """,
            (now_iso,),
        ).fetchall()
    return [_task(row) for row in rows]


def complete_task(task_id: int, chat_id: int) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks
            SET status = 'done', done_at = ?, remind_at = NULL
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (_utc_now(), task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def delete_task(task_id: int, chat_id: int) -> bool:
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        )
        return cur.rowcount > 0


def snooze_task(task_id: int, chat_id: int, remind_at: str) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks
            SET remind_at = ?
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (remind_at, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def clear_reminder(task_id: int) -> None:
    with get_db() as conn:
        conn.execute("UPDATE tasks SET remind_at = NULL WHERE id = ?", (task_id,))


def set_due(task_id: int, chat_id: int, due_at: str | None, remind_at: str | None) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks
            SET due_at = ?, remind_at = ?
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (due_at, remind_at, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def set_status(task_id: int, chat_id: int, status: str) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks
            SET status = ?, done_at = CASE WHEN ? = 'done' THEN ? ELSE NULL END,
                remind_at = CASE WHEN ? = 'done' THEN NULL ELSE remind_at END
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (status, status, _utc_now(), status, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def set_assignee(task_id: int, chat_id: int, assignee: str | None) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks SET assignee = ?
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (assignee, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def set_priority(task_id: int, chat_id: int, priority: str | None) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks SET priority = ?
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (priority, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def claim_task(task_id: int, chat_id: int, assignee: str) -> Task | None:
    with get_db() as conn:
        conn.execute(
            f"""
            UPDATE tasks
            SET assignee = ?, status = 'doing'
            WHERE id = ? AND chat_id = ? AND {ACTIVE_SQL}
            """,
            (assignee, task_id, chat_id),
        )
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ? AND chat_id = ?",
            (task_id, chat_id),
        ).fetchone()
    return _task(row) if row else None


def _utc_now() -> str:
    from datetime import timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _chat(row: sqlite3.Row) -> Chat:
    return Chat(
        chat_id=row["chat_id"],
        title=row["title"],
        tz=row["tz"],
        digest_hour=row["digest_hour"],
        digest_minute=row["digest_minute"],
        enabled=bool(row["enabled"]),
        last_digest_on=row["last_digest_on"],
    )


def _task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        chat_id=row["chat_id"],
        thread_id=row["thread_id"],
        creator_id=row["creator_id"],
        creator_name=row["creator_name"],
        assignee=row["assignee"],
        title=row["title"],
        due_at=row["due_at"],
        remind_at=row["remind_at"],
        repeat_rule=row["repeat_rule"] if "repeat_rule" in row.keys() else None,
        status=row["status"],
        priority=row["priority"] if "priority" in row.keys() else None,
        tags=row["tags"] if "tags" in row.keys() else None,
        created_at=row["created_at"],
        done_at=row["done_at"],
    )
