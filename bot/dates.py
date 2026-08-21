from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import dateparser

DEFAULT_HOUR = 9
DEFAULT_MINUTE = 0

_WEEKDAYS = {
    "понедельник": 0,
    "вторник": 1,
    "среду": 2,
    "среда": 2,
    "четверг": 3,
    "пятницу": 4,
    "пятница": 4,
    "субботу": 5,
    "суббота": 5,
    "воскресенье": 6,
}

_WHEN_RE = re.compile(
    r"""
    (?P<title>.*?)
    \s+
    (?P<when>
        (?:
            сегодня|завтра|послезавтра|
            через\s+\d+\s+(?:минут(?:у|ы)?|мин|час(?:а|ов)?|ч|день|дня|дней|дн(?:я|ей)?)|
            в\s+(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)|
            (?:понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)|
            \d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?
        )
        (?:\s*(?:в\s+)?\d{1,2}[:.\-]\d{2})?
        |
        (?:в\s+)?\d{1,2}[:.\-]\d{2}
    )
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE | re.DOTALL,
)

_ASSIGNEE_RE = re.compile(r"(?<!\w)@([A-Za-z0-9_]{4,32})")
_TIME_ONLY_RE = re.compile(r"^(?:в\s+)?(\d{1,2})[:.\-](\d{2})$", re.IGNORECASE)
_NUMERIC_DATE_RE = re.compile(
    r"^(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?:\s*(?:в\s+)?(\d{1,2})[:.\-](\d{2}))?$"
)
_DAILY_RE = re.compile(r"(?:каждый\s+день|ежедневно)", re.IGNORECASE)
_WEEKDAY_REPEAT_RE = re.compile(
    r"каждый\s+(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)",
    re.IGNORECASE,
)
_WEEKLY_RE = re.compile(r"каждую\s+неделю", re.IGNORECASE)
_SNOOZE_SHORT_RE = re.compile(
    r"^(\d+)\s*(м|мин|минуту|минуты|минут|ч|час|часа|часов|д|день|дня|дней)$",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"(?<!\w)#([a-zA-Zа-яА-ЯёЁ0-9_-]{1,24})")
_PRIO_RE = re.compile(r"(?:^|\s)(!high|!hi|!mid|!low|p0|p1|p2)\b", re.IGNORECASE)
_PRIO_MAP = {
    "!high": "high",
    "!hi": "high",
    "p0": "high",
    "!mid": "mid",
    "p1": "mid",
    "!low": "low",
    "p2": "low",
}


@dataclass
class ParsedTask:
    title: str
    assignee: str | None
    due_at: datetime | None
    repeat_rule: str | None = None
    priority: str | None = None
    tags: list[str] | None = None


def parse_task_text(text: str, tz: ZoneInfo) -> ParsedTask:
    raw = " ".join(text.strip().split())
    if not raw:
        return ParsedTask(title="", assignee=None, due_at=None)

    assignee = None
    mention = _ASSIGNEE_RE.search(raw)
    if mention:
        assignee = "@" + mention.group(1)
        raw = (_ASSIGNEE_RE.sub("", raw, count=1)).strip()
        raw = " ".join(raw.split())

    raw, tags = _extract_tags(raw)
    raw, priority = _extract_priority(raw)
    raw, repeat_rule = _extract_repeat(raw)
    title, when = _split_title_and_when(raw)
    due_at = parse_when(when, tz) if when else None
    if due_at is None and repeat_rule == "daily":
        due_at = parse_when("09:00", tz)
    title = title.strip(" —-|:,.")
    return ParsedTask(
        title=title,
        assignee=assignee,
        due_at=due_at,
        repeat_rule=repeat_rule,
        priority=priority,
        tags=tags or None,
    )


def parse_when(when: str, tz: ZoneInfo) -> datetime | None:
    cleaned = when.strip().lower()
    if not cleaned:
        return None

    now = datetime.now(tz)
    time_only = _TIME_ONLY_RE.match(cleaned)
    if time_only:
        hour, minute = int(time_only.group(1)), int(time_only.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            return candidate
        return None

    numeric = _parse_numeric_date(cleaned, now)
    if numeric:
        return numeric

    relative = _parse_relative(cleaned, now)
    if relative:
        return relative

    weekday = _parse_weekday(cleaned, now)
    if weekday:
        return weekday

    parsed = dateparser.parse(
        cleaned,
        languages=["ru", "en"],
        settings={
            "TIMEZONE": str(tz),
            "TO_TIMEZONE": str(tz),
            "RETURN_AS_TIMEZONE_AWARE": True,
            "PREFER_DATES_FROM": "future",
            "PREFER_DAY_OF_MONTH": "first",
            "RELATIVE_BASE": now,
        },
    )
    if not parsed:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    else:
        parsed = parsed.astimezone(tz)
    if parsed.hour == 0 and parsed.minute == 0 and not _has_explicit_time(cleaned):
        parsed = parsed.replace(hour=DEFAULT_HOUR, minute=DEFAULT_MINUTE, second=0, microsecond=0)
    return parsed.replace(second=0, microsecond=0)


def format_repeat(rule: str | None) -> str:
    if rule == "daily":
        return "каждый день"
    if rule == "weekly":
        return "каждую неделю"
    return ""


def parse_snooze(text: str, tz: ZoneInfo) -> datetime | None:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    short = _SNOOZE_SHORT_RE.match(cleaned.lower())
    if short:
        amount = int(short.group(1))
        unit = short.group(2).lower()
        now = datetime.now(tz)
        if unit.startswith("м"):
            return (now + timedelta(minutes=amount)).replace(second=0, microsecond=0)
        if unit.startswith("ч"):
            return (now + timedelta(hours=amount)).replace(second=0, microsecond=0)
        return (now + timedelta(days=amount)).replace(second=0, microsecond=0)
    return parse_when(cleaned, tz)


def _extract_tags(text: str) -> tuple[str, list[str]]:
    tags = [m.group(1).lower() for m in _TAG_RE.finditer(text)]
    cleaned = _TAG_RE.sub(" ", text)
    return " ".join(cleaned.split()), tags


def _extract_priority(text: str) -> tuple[str, str | None]:
    match = _PRIO_RE.search(text)
    if not match:
        return text, None
    priority = _PRIO_MAP[match.group(1).lower()]
    cleaned = text[: match.start()] + " " + text[match.end() :]
    return " ".join(cleaned.split()), priority


def _extract_repeat(text: str) -> tuple[str, str | None]:
    weekday = _WEEKDAY_REPEAT_RE.search(text)
    if weekday:
        day = weekday.group(1)
        text = text[: weekday.start()] + f" {day} " + text[weekday.end() :]
        return " ".join(text.split()), "weekly"
    daily = _DAILY_RE.search(text)
    if daily:
        text = text[: daily.start()] + " " + text[daily.end() :]
        return " ".join(text.split()), "daily"
    weekly = _WEEKLY_RE.search(text)
    if weekly:
        text = text[: weekly.start()] + " " + text[weekly.end() :]
        return " ".join(text.split()), "weekly"
    return text, None


def to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def from_utc_iso(value: str | None, tz: ZoneInfo) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz)


def format_dt(dt: datetime | None, tz: ZoneInfo) -> str:
    if dt is None:
        return "без срока"
    local = dt.astimezone(tz)
    weekdays = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
    months = [
        "янв",
        "фев",
        "мар",
        "апр",
        "мая",
        "июн",
        "июл",
        "авг",
        "сен",
        "окт",
        "ноя",
        "дек",
    ]
    return (
        f"{weekdays[local.weekday()]} {local.day} {months[local.month - 1]} "
        f"{local.strftime('%H:%M')}"
    )


def _split_title_and_when(text: str) -> tuple[str, str | None]:
    for sep in (" | ", " — ", " - "):
        if sep in text:
            left, right = text.rsplit(sep, 1)
            if left.strip() and parse_when(right.strip(), ZoneInfo("UTC")) is not None:
                return left.strip(), right.strip()

    match = _WHEN_RE.match(text)
    if match and match.group("title").strip():
        return match.group("title").strip(), match.group("when").strip()
    return text, None


def _has_explicit_time(text: str) -> bool:
    return bool(re.search(r"\d{1,2}[:.\-]\d{2}", text))


def _parse_numeric_date(text: str, now: datetime) -> datetime | None:
    match = _NUMERIC_DATE_RE.match(text)
    if not match:
        return None
    day, month = int(match.group(1)), int(match.group(2))
    year_s, hour_s, minute_s = match.group(3), match.group(4), match.group(5)
    if year_s:
        year = int(year_s)
        if year < 100:
            year += 2000
    else:
        year = now.year
    if hour_s:
        hour, minute = int(hour_s), int(minute_s)
    else:
        hour, minute = DEFAULT_HOUR, DEFAULT_MINUTE
    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    try:
        candidate = now.replace(
            year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0
        )
    except ValueError:
        return None
    if not year_s and candidate.date() < now.date():
        try:
            candidate = candidate.replace(year=year + 1)
        except ValueError:
            return None
    return candidate


def _parse_relative(text: str, now: datetime) -> datetime | None:
    hour, minute = _extract_time(text)
    if text.startswith("сегодня"):
        return _apply_time(now, hour, minute, bump_if_past=True)
    if text.startswith("завтра"):
        return _apply_time(now + timedelta(days=1), hour, minute)
    if text.startswith("послезавтра"):
        return _apply_time(now + timedelta(days=2), hour, minute)

    rel = re.match(
        r"через\s+(\d+)\s+(минут(?:у|ы)?|мин|час(?:а|ов)?|ч|день|дня|дней|дн(?:я|ей)?)",
        text,
    )
    if not rel:
        return None
    amount = int(rel.group(1))
    unit = rel.group(2)
    if unit.startswith("мин"):
        return (now + timedelta(minutes=amount)).replace(second=0, microsecond=0)
    if unit.startswith("час") or unit == "ч":
        return (now + timedelta(hours=amount)).replace(second=0, microsecond=0)
    return _apply_time(now + timedelta(days=amount), hour, minute)


def _parse_weekday(text: str, now: datetime) -> datetime | None:
    cleaned = text.replace("в ", "", 1) if text.startswith("в ") else text
    for name, weekday in _WEEKDAYS.items():
        if cleaned.startswith(name):
            hour, minute = _extract_time(cleaned)
            days_ahead = (weekday - now.weekday()) % 7
            if days_ahead == 0:
                candidate = _apply_time(now, hour, minute, bump_if_past=False)
                if candidate <= now:
                    days_ahead = 7
                else:
                    return candidate
            return _apply_time(now + timedelta(days=days_ahead), hour, minute)
    return None


def _extract_time(text: str) -> tuple[int | None, int | None]:
    match = re.search(r"(?:в\s+)?(\d{1,2})[:.\-](\d{2})", text)
    if not match:
        return None, None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None, None


def _apply_time(
    base: datetime,
    hour: int | None,
    minute: int | None,
    bump_if_past: bool = False,
) -> datetime:
    result = base.replace(
        hour=hour if hour is not None else DEFAULT_HOUR,
        minute=minute if minute is not None else (DEFAULT_MINUTE if hour is None else 0),
        second=0,
        microsecond=0,
    )
    if bump_if_past and result <= datetime.now(base.tzinfo):
        result += timedelta(days=1)
    return result
