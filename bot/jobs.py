from __future__ import annotations

import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import db
from bot.config import TZ
from bot.dates import to_utc_iso
from bot.handlers import digest_text, list_keyboard, reminder_text, task_keyboard
from bot.reminders import next_after_sent

log = logging.getLogger(__name__)


async def check_due_tasks(context: ContextTypes.DEFAULT_TYPE) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    due_tasks = db.list_due_reminders(now)
    for task in due_tasks:
        try:
            tz = _tz_for(task.chat_id)
            kwargs = {}
            if task.thread_id:
                kwargs["message_thread_id"] = task.thread_id
            await context.bot.send_message(
                chat_id=task.chat_id,
                text=reminder_text(task, tz),
                parse_mode=ParseMode.HTML,
                reply_markup=task_keyboard(task.id),
                **kwargs,
            )
            nxt = next_after_sent(task, datetime.now(tz), tz)
            if nxt:
                db.snooze_task(task.id, task.chat_id, to_utc_iso(nxt))
            else:
                db.clear_reminder(task.id)
        except Exception:
            log.exception("Не отправилось напоминание task_id=%s chat_id=%s", task.id, task.chat_id)


async def check_digests(context: ContextTypes.DEFAULT_TYPE) -> None:
    for chat in db.list_chats():
        try:
            tz = ZoneInfo(chat.tz)
        except Exception:
            tz = TZ
        local_now = datetime.now(tz)
        if local_now.hour != chat.digest_hour or local_now.minute != chat.digest_minute:
            continue
        today = local_now.date().isoformat()
        if chat.last_digest_on == today:
            continue
        tasks = db.list_open_tasks(chat.chat_id)
        if not tasks:
            db.mark_digest_sent(chat.chat_id, today)
            continue
        try:
            await context.bot.send_message(
                chat_id=chat.chat_id,
                text=digest_text(tasks, tz),
                parse_mode=ParseMode.HTML,
                reply_markup=list_keyboard(tasks),
            )
            db.mark_digest_sent(chat.chat_id, today)
        except Exception:
            log.exception("Не отправился дайджест chat_id=%s", chat.chat_id)


def _tz_for(chat_id: int) -> ZoneInfo:
    chat = db.get_chat(chat_id)
    try:
        return ZoneInfo(chat.tz) if chat else TZ
    except Exception:
        return TZ
