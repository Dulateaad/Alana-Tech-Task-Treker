from __future__ import annotations

from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from telegram import User

from bot import db
from bot.dates import format_dt, format_repeat, from_utc_iso

STATUS_LABELS = {
    "doing": "🔥 В работе",
    "blocked": "🚫 Блок",
    "todo": "📥 Бэклог",
}
PRIO_MARK = {"high": "🔴", "mid": "🟡", "low": "⚪️"}
PRIO_ALIASES = {
    "high": "high",
    "hi": "high",
    "p0": "high",
    "крит": "high",
    "срочно": "high",
    "mid": "mid",
    "medium": "mid",
    "p1": "mid",
    "low": "low",
    "p2": "low",
}


def encode_tags(tags: list[str] | None) -> str | None:
    if not tags:
        return None
    return ",".join(sorted({tag.lower() for tag in tags if tag}))


def decode_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part for part in raw.split(",") if part]


def mention_of(user: User | None) -> str | None:
    if not user:
        return None
    if user.username:
        return f"@{user.username}"
    return user.full_name


def is_mine(task: db.Task, user: User | None) -> bool:
    handle = mention_of(user)
    if not handle or not task.assignee:
        return False
    return task.assignee.lower() == handle.lower() or task.assignee.lstrip("@").lower() == (user.username or "").lower()


def task_line(task: db.Task, tz: ZoneInfo, with_id: bool = True) -> str:
    due_dt = from_utc_iso(task.due_at, tz) if task.due_at else None
    prio = PRIO_MARK.get(task.priority or "", "")
    prefix = f"{prio} <b>{task.id}.</b> " if with_id else (f"{prio} " if prio else "")
    bits: list[str] = []
    status = task.status if task.status != "open" else "todo"
    if status == "doing":
        bits.append("в работе")
    elif status == "blocked":
        bits.append("блок")
    if due_dt and due_dt < datetime.now(tz):
        bits.append("просрок")
    if due_dt:
        bits.append(escape(format_dt(due_dt, tz)))
    if task.assignee:
        bits.append(escape(task.assignee))
    tags = " ".join(f"#{escape(tag)}" for tag in decode_tags(task.tags))
    if tags:
        bits.append(tags)
    if task.repeat_rule:
        bits.append("🔁 " + format_repeat(task.repeat_rule))
    extra = ("\n    " + " · ".join(bits)) if bits else ""
    return f"{prefix}{escape(task.title)}{extra}"


def format_list(tasks: list[db.Task], tz: ZoneInfo, title: str) -> str:
    if not tasks:
        return (
            f"{title}\n\nПусто. Кинь задачу:\n"
            "<code>/add починить логин #auth p0 @ivan завтра 18:00</code>"
        )
    body = "\n\n".join(task_line(task, tz) for task in tasks)
    return f"{title} ({len(tasks)})\n\n{body}"


def format_board(tasks: list[db.Task], tz: ZoneInfo) -> str:
    if not tasks:
        return format_list(tasks, tz, "🛠 Доска")
    chunks = ["🛠 Доска"]
    grouped = {
        "doing": [t for t in tasks if t.status == "doing"],
        "blocked": [t for t in tasks if t.status == "blocked"],
        "todo": [t for t in tasks if t.status in {"todo", "open"}],
    }
    for key, label in STATUS_LABELS.items():
        bucket = grouped[key]
        if not bucket:
            continue
        chunks.append(f"\n{label} ({len(bucket)})")
        chunks.extend(task_line(task, tz) for task in bucket)
    return "\n".join(chunks)


def format_standup(tasks: list[db.Task], tz: ZoneInfo) -> str:
    if not tasks:
        return format_list(tasks, tz, "☀️ Стендап")
    now = datetime.now(tz)
    overdue = [t for t in tasks if (d := from_utc_iso(t.due_at, tz)) and d < now]
    blocked = [t for t in tasks if t.status == "blocked"]
    unassigned = [t for t in tasks if not t.assignee]
    by_person: dict[str, list[db.Task]] = {}
    for task in tasks:
        if task.assignee:
            by_person.setdefault(task.assignee, []).append(task)

    chunks = [f"☀️ Стендап {now.strftime('%d.%m')}"]
    if overdue:
        chunks.append(f"\n⚠️ Просрок ({len(overdue)})")
        chunks.extend(task_line(task, tz) for task in overdue)
    if blocked:
        chunks.append(f"\n🚫 Блок ({len(blocked)})")
        chunks.extend(task_line(task, tz) for task in blocked if task not in overdue)
    for person, items in sorted(by_person.items()):
        chunks.append(f"\n👤 {escape(person)}")
        chunks.extend(task_line(task, tz) for task in items)
    if unassigned:
        chunks.append(f"\n📥 Никто не взял ({len(unassigned)})")
        chunks.extend(task_line(task, tz) for task in unassigned)
    return "\n".join(chunks)


def filter_tasks(
    tasks: list[db.Task],
    args: list[str],
    user: User | None,
) -> list[db.Task]:
    result = tasks
    for raw in args:
        token = raw.strip().lower()
        if token in {"my", "мне", "моя", "мои"}:
            result = [task for task in result if is_mine(task, user)]
            continue
        if token in {"todo", "backlog", "бэклог"}:
            result = [task for task in result if task.status in {"todo", "open"}]
            continue
        if token in {"doing", "wip", "работа"}:
            result = [task for task in result if task.status == "doing"]
            continue
        if token in {"block", "blocked", "блок"}:
            result = [task for task in result if task.status == "blocked"]
            continue
        if token.startswith("#"):
            tag = token[1:]
            result = [task for task in result if tag in decode_tags(task.tags)]
            continue
        if token.startswith("@"):
            result = [task for task in result if (task.assignee or "").lower() == token]
            continue
        prio = PRIO_ALIASES.get(token.lstrip("!"))
        if prio:
            result = [task for task in result if task.priority == prio]
    return result


def parse_priority(text: str) -> str | None:
    return PRIO_ALIASES.get(text.strip().lower().lstrip("!"))


def due_in_range(task: db.Task, tz: ZoneInfo, start, end) -> bool:
    due = from_utc_iso(task.due_at, tz)
    return bool(due and start <= due.date() <= end)


def is_overdue(task: db.Task, tz: ZoneInfo) -> bool:
    due = from_utc_iso(task.due_at, tz)
    return bool(due and due < datetime.now(tz))


def is_today(task: db.Task, tz: ZoneInfo) -> bool:
    due = from_utc_iso(task.due_at, tz)
    return bool(due and due.date() == datetime.now(tz).date())


def is_this_week(task: db.Task, tz: ZoneInfo) -> bool:
    today = datetime.now(tz).date()
    return due_in_range(task, tz, today, today + timedelta(days=6))
