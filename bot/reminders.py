from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bot import db
from bot.dates import from_utc_iso, to_utc_iso

EARLY_MINUTES = 60
NAG_HOURS = 24


def first_remind_iso(due: datetime | None, now: datetime) -> str | None:
    when = first_remind_at(due, now)
    return to_utc_iso(when) if when else None


def first_remind_at(due: datetime | None, now: datetime) -> datetime | None:
    if due is None:
        return None
    early = due - timedelta(minutes=EARLY_MINUTES)
    if early > now + timedelta(minutes=2):
        return early
    return due


def next_after_sent(task: db.Task, now: datetime, tz: ZoneInfo) -> datetime | None:
    due = from_utc_iso(task.due_at, tz)
    if due is not None and now + timedelta(minutes=2) < due:
        return due
    if due is None and not task.repeat_rule:
        return None
    return now + timedelta(hours=NAG_HOURS)


def roll_due_iso(due_iso: str | None, rule: str, tz: ZoneInfo) -> str | None:
    due = from_utc_iso(due_iso, tz)
    if due is None:
        due = datetime.now(tz).replace(second=0, microsecond=0)
    step = timedelta(days=1 if rule == "daily" else 7)
    nxt = due + step
    now = datetime.now(tz)
    while nxt <= now:
        nxt += step
    return to_utc_iso(nxt)


def finish_task(task_id: int, chat_id: int, tz: ZoneInfo) -> tuple[db.Task | None, str]:
    task = db.get_task(task_id)
    if not task or task.chat_id != chat_id or task.status not in db.ACTIVE_STATUSES:
        return None, "missing"
    if task.repeat_rule:
        new_due = roll_due_iso(task.due_at, task.repeat_rule, tz)
        due_dt = from_utc_iso(new_due, tz)
        remind_at = first_remind_iso(due_dt, datetime.now(tz))
        db.set_due(task_id, chat_id, new_due, remind_at)
        db.set_status(task_id, chat_id, "todo")
        return db.get_task(task_id), "rolled"
    done = db.complete_task(task_id, chat_id)
    return done, "done"
