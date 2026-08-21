from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import db
from bot.config import ALLOWED_CHAT_IDS, TZ
from bot.dates import format_dt, from_utc_iso, parse_snooze, parse_task_text, to_utc_iso
from bot.reminders import finish_task, first_remind_iso
from bot.tracker import (
    encode_tags,
    filter_tasks,
    format_board,
    format_list,
    format_standup,
    is_mine,
    is_overdue,
    is_this_week,
    is_today,
    mention_of,
    parse_priority,
    task_line,
)

log = logging.getLogger(__name__)

HELP_TEXT = """
<b>Трекер для группы</b>

Кинуть задачу:
<code>/add починить логин #auth p0 @ivan завтра 18:00</code>
<code>/add релиз каждый понедельник 11:00</code>
Ответь /add на сообщение — возьму текст.

Доска и фильтры:
/board — бэклог / в работе / блок
/list — все открытые
/list @ivan · /list #auth · /list p0 · /list doing
/my — мои
/today /week /overdue

Двигать:
/take 3 — взять себе
/doing 3 · /todo 3 · /block 3
/assign 3 @ivan
/prio 3 p0
/done 3 · /del 3
/snooze 3 2ч · /when 3 завтра 12:00

Утром — стендап в группу. Напоминает за час, в срок и каждый день, пока не закроете.
/digest 09:00
""".strip()


def _chat_tz(chat_id: int) -> ZoneInfo:
    chat = db.get_chat(chat_id)
    try:
        return ZoneInfo(chat.tz) if chat else TZ
    except Exception:
        return TZ


def _is_allowed(chat_id: int) -> bool:
    return not ALLOWED_CHAT_IDS or chat_id in ALLOWED_CHAT_IDS


async def _guard(update: Update, context: ContextTypes.DEFAULT_TYPE | None = None) -> bool:
    chat = update.effective_chat
    if not chat or not _is_allowed(chat.id):
        if update.effective_message:
            await update.effective_message.reply_text("Этот чат не подключён к боту.")
        return False
    db.upsert_chat(chat.id, chat.title)
    if context and update.effective_message and (update.effective_message.text or "").startswith("/"):
        cmd = update.effective_message.text.split()[0].split("@", 1)[0].lower()
        if cmd not in {"/add"}:
            context.user_data.pop("pending_add", None)
    return True


def list_keyboard(tasks: list[db.Task]) -> InlineKeyboardMarkup | None:
    if not tasks:
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for task in tasks[:8]:
        rows.append(
            [
                InlineKeyboardButton(f"▶ {task.id}", callback_data=f"g:{task.id}"),
                InlineKeyboardButton(f"✅ {task.id}", callback_data=f"d:{task.id}"),
                InlineKeyboardButton(f"🚫 {task.id}", callback_data=f"b:{task.id}"),
            ]
        )
    return InlineKeyboardMarkup(rows)


def task_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Взять", callback_data=f"g:{task_id}"),
                InlineKeyboardButton("В работе", callback_data=f"w:{task_id}"),
                InlineKeyboardButton("Готово", callback_data=f"d:{task_id}"),
            ],
            [
                InlineKeyboardButton("Блок", callback_data=f"b:{task_id}"),
                InlineKeyboardButton("+1ч", callback_data=f"s:{task_id}:60"),
                InlineKeyboardButton("Удалить", callback_data=f"x:{task_id}"),
            ],
        ]
    )


async def _reply_task(message, task: db.Task, tz: ZoneInfo, prefix: str = "") -> None:
    await message.reply_text(
        prefix + task_line(task, tz),
        parse_mode=ParseMode.HTML,
        reply_markup=task_keyboard(task.id),
    )


def _need_id(args: list[str] | None) -> int | None:
    if not args or not args[0].isdigit():
        return None
    return int(args[0])


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    chat = update.effective_chat
    kind = "группе" if chat and chat.type in {"group", "supergroup"} else "этом чате"
    await update.effective_message.reply_text(
        f"Трекер включён в {kind}.\n\n{HELP_TEXT}",
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await update.effective_message.reply_text(HELP_TEXT, parse_mode=ParseMode.HTML)


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    args = " ".join(context.args).strip() if context.args else ""
    reply_text = ""
    if message.reply_to_message and (message.reply_to_message.text or message.reply_to_message.caption):
        reply_text = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    if reply_text and args:
        text = f"{reply_text} {args}"
    elif reply_text:
        text = reply_text
    else:
        text = args
    if not text:
        context.user_data["pending_add"] = {"chat_id": update.effective_chat.id}
        await message.reply_text(
            "Кинь задачу следующим сообщением.\n"
            "<code>починить логин #auth p0 @ivan завтра 18:00</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await _create_from_text(update, text)


async def on_pending_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pending = context.user_data.get("pending_add")
    message = update.effective_message
    chat = update.effective_chat
    if not pending or not message or not chat:
        return
    if pending.get("chat_id") != chat.id:
        return
    text = (message.text or message.caption or "").strip()
    if not text or text.startswith("/"):
        return
    context.user_data.pop("pending_add", None)
    if not await _guard(update, context):
        return
    await _create_from_text(update, text)


async def _create_from_text(update: Update, text: str) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    tz = _chat_tz(chat.id)
    parsed = parse_task_text(text, tz)
    if not parsed.title:
        await message.reply_text(
            "Не понял. Пример: <code>/add починить логин #auth p0 завтра 18:00</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    due_iso = to_utc_iso(parsed.due_at) if parsed.due_at else None
    task = db.add_task(
        chat_id=chat.id,
        thread_id=message.message_thread_id,
        creator_id=user.id if user else None,
        creator_name=user.full_name if user else None,
        assignee=parsed.assignee,
        title=parsed.title,
        due_at=due_iso,
        remind_at=first_remind_iso(parsed.due_at, datetime.now(tz)),
        repeat_rule=parsed.repeat_rule,
        priority=parsed.priority,
        tags=encode_tags(parsed.tags),
        status="todo",
    )
    await _reply_task(message, task, tz, "✅ В бэклог:\n")


async def _send_filtered(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    title: str,
    predicate=None,
) -> None:
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    tasks = db.list_active_tasks(chat.id)
    if predicate:
        tasks = [task for task in tasks if predicate(task)]
    tasks = filter_tasks(tasks, list(context.args or []), update.effective_user)
    await update.effective_message.reply_text(
        format_list(tasks, tz, title),
        parse_mode=ParseMode.HTML,
        reply_markup=list_keyboard(tasks),
    )


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    title = "📋 Задачи"
    if context.args:
        title = "📋 Фильтр " + " ".join(context.args)
    await _send_filtered(update, context, title)


async def cmd_board(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    tasks = db.list_active_tasks(chat.id)
    await update.effective_message.reply_text(
        format_board(tasks, tz),
        parse_mode=ParseMode.HTML,
        reply_markup=list_keyboard(tasks),
    )


async def cmd_my(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    user = update.effective_user
    await _send_filtered(update, context, "👤 Мои задачи", lambda task: is_mine(task, user))


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    tz = _chat_tz(update.effective_chat.id)
    await _send_filtered(update, context, "📅 Сегодня", lambda task: is_today(task, tz))


async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    tz = _chat_tz(update.effective_chat.id)
    await _send_filtered(update, context, "🗓 Неделя", lambda task: is_this_week(task, tz))


async def cmd_overdue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    tz = _chat_tz(update.effective_chat.id)
    await _send_filtered(update, context, "⚠️ Просрок", lambda task: is_overdue(task, tz))


async def cmd_take(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _claim(update, context)


async def cmd_doing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _set_status(update, context, "doing")


async def cmd_todo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _set_status(update, context, "todo")


async def cmd_block(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _set_status(update, context, "blocked")


async def cmd_assign(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    task_id = _need_id(context.args)
    who = context.args[1] if context.args and len(context.args) > 1 else None
    if task_id is None or not who:
        await message.reply_text("Так: <code>/assign 3 @ivan</code>", parse_mode=ParseMode.HTML)
        return
    if not who.startswith("@"):
        who = "@" + who
    task = db.set_assignee(task_id, chat.id, who)
    if not task:
        await message.reply_text("Нет такой задачи.")
        return
    await _reply_task(message, task, tz, f"Назначил {escape(who)}:\n")


async def cmd_prio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    task_id = _need_id(context.args)
    raw = context.args[1] if context.args and len(context.args) > 1 else ""
    prio = parse_priority(raw)
    if task_id is None or not prio:
        await message.reply_text("Так: <code>/prio 3 p0</code> (p0/p1/p2)", parse_mode=ParseMode.HTML)
        return
    task = db.set_priority(task_id, chat.id, prio)
    if not task:
        await message.reply_text("Нет такой задачи.")
        return
    await _reply_task(message, task, tz, "Приоритет обновил:\n")


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _mutate_by_id(update, context, complete=True)


async def cmd_del(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    await _mutate_by_id(update, context, complete=False)


async def cmd_snooze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    task_id = _need_id(context.args)
    if task_id is None or not context.args or len(context.args) < 2:
        await message.reply_text(
            "Так: <code>/snooze 3 2ч</code> или <code>/snooze 3 завтра 10:00</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    when = parse_snooze(" ".join(context.args[1:]), tz)
    if when is None:
        await message.reply_text("Не понял время. <code>30м</code>, <code>2ч</code>, <code>завтра 10:00</code>", parse_mode=ParseMode.HTML)
        return
    task = db.snooze_task(task_id, chat.id, to_utc_iso(when))
    if not task:
        await message.reply_text("Нет такой открытой задачи.")
        return
    await message.reply_text(
        f"⏰ Напомню {escape(format_dt(when, tz))}:\n{escape(task.title)}",
        parse_mode=ParseMode.HTML,
        reply_markup=task_keyboard(task.id),
    )


async def cmd_when(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    task_id = _need_id(context.args)
    if task_id is None or not context.args or len(context.args) < 2:
        await message.reply_text("Так: <code>/when 3 завтра 12:00</code>", parse_mode=ParseMode.HTML)
        return
    due = parse_snooze(" ".join(context.args[1:]), tz)
    if due is None:
        await message.reply_text("Не понял срок.", parse_mode=ParseMode.HTML)
        return
    task = db.set_due(task_id, chat.id, to_utc_iso(due), first_remind_iso(due, datetime.now(tz)))
    if not task:
        await message.reply_text("Нет такой открытой задачи.")
        return
    await _reply_task(message, task, tz, "Срок обновил:\n")


async def cmd_digest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    if not context.args:
        current = db.get_chat(chat.id)
        await message.reply_text(
            f"Стендап сейчас в {current.digest_hour:02d}:{current.digest_minute:02d}.\n"
            "Поставь так: <code>/digest 09:00</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    raw = context.args[0]
    try:
        hour_s, minute_s = raw.split(":")
        hour, minute = int(hour_s), int(minute_s)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError:
        await message.reply_text("Формат: <code>/digest 09:00</code>", parse_mode=ParseMode.HTML)
        return
    db.set_digest_time(chat.id, hour, minute)
    await message.reply_text(f"Утренний стендап буду слать в {hour:02d}:{minute:02d}.")


async def _claim(update: Update, context: ContextTypes.DEFAULT_TYPE, task_id: int | None = None) -> None:
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    if task_id is None:
        task_id = _need_id(context.args)
    handle = mention_of(update.effective_user)
    if task_id is None or not handle:
        await message.reply_text("Так: <code>/take 3</code> (нужен @username в Telegram)", parse_mode=ParseMode.HTML)
        return
    task = db.claim_task(task_id, chat.id, handle)
    if not task:
        await message.reply_text("Нет такой открытой задачи.")
        return
    await _reply_task(message, task, tz, f"{escape(handle)} взял:\n")


async def _set_status(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, task_id: int | None = None) -> None:
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    if task_id is None:
        task_id = _need_id(context.args)
    if task_id is None:
        await message.reply_text(f"Укажи номер: <code>/{status} 3</code>", parse_mode=ParseMode.HTML)
        return
    task = db.set_status(task_id, chat.id, status)
    if not task:
        await message.reply_text("Нет такой открытой задачи.")
        return
    labels = {"doing": "В работе:\n", "todo": "Вернул в бэклог:\n", "blocked": "Заблокировал:\n"}
    await _reply_task(message, task, tz, labels.get(status, ""))


def _done_text(task: db.Task, kind: str, tz: ZoneInfo) -> str:
    if kind == "rolled":
        return f"✅ Сделано, следующее: {escape(format_dt(from_utc_iso(task.due_at, tz), tz))}\n{escape(task.title)}"
    return f"✅ Готово: {escape(task.title)}"


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not query.message:
        return
    chat = query.message.chat
    user = query.from_user
    if not _is_allowed(chat.id):
        await query.answer("Этот чат не подключён.", show_alert=True)
        return
    db.upsert_chat(chat.id, chat.title)
    tz = _chat_tz(chat.id)
    parts = query.data.split(":")
    action = parts[0]

    if action == "g" and len(parts) == 2:
        handle = mention_of(user)
        if not handle:
            await query.answer("Поставь @username в Telegram", show_alert=True)
            return
        await query.answer()
        task = db.claim_task(int(parts[1]), chat.id, handle)
        if not task:
            await query.edit_message_text("Задача уже закрыта или не найдена.")
            return
        await query.edit_message_text(
            f"{escape(handle)} взял:\n" + task_line(task, tz),
            parse_mode=ParseMode.HTML,
            reply_markup=task_keyboard(task.id),
        )
        return

    await query.answer()
    if action == "w" and len(parts) == 2:
        task = db.set_status(int(parts[1]), chat.id, "doing")
        if not task:
            await query.edit_message_text("Задача не найдена.")
            return
        await query.edit_message_text("В работе:\n" + task_line(task, tz), parse_mode=ParseMode.HTML, reply_markup=task_keyboard(task.id))
        return
    if action == "b" and len(parts) == 2:
        task = db.set_status(int(parts[1]), chat.id, "blocked")
        if not task:
            await query.edit_message_text("Задача не найдена.")
            return
        await query.edit_message_text("Блок:\n" + task_line(task, tz), parse_mode=ParseMode.HTML, reply_markup=task_keyboard(task.id))
        return
    if action == "d" and len(parts) == 2:
        task, kind = finish_task(int(parts[1]), chat.id, tz)
        if not task:
            await query.edit_message_text("Задача уже закрыта или не найдена.")
            return
        await query.edit_message_text(_done_text(task, kind, tz), parse_mode=ParseMode.HTML)
        return
    if action == "x" and len(parts) == 2:
        ok = db.delete_task(int(parts[1]), chat.id)
        await query.edit_message_text("Удалил." if ok else "Задача не найдена.")
        return
    if action == "s" and len(parts) == 3:
        minutes = int(parts[2])
        remind_at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
        task = db.snooze_task(int(parts[1]), chat.id, remind_at)
        if not task:
            await query.edit_message_text("Задача не найдена.")
            return
        when = format_dt(from_utc_iso(task.remind_at, tz), tz)
        await query.edit_message_text(
            f"⏰ Напомню {escape(when)}:\n{escape(task.title)}",
            parse_mode=ParseMode.HTML,
            reply_markup=task_keyboard(task.id),
        )


async def _mutate_by_id(update: Update, context: ContextTypes.DEFAULT_TYPE, *, complete: bool) -> None:
    message = update.effective_message
    chat = update.effective_chat
    tz = _chat_tz(chat.id)
    task_id = _need_id(context.args)
    if task_id is None:
        command = "done" if complete else "del"
        await message.reply_text(f"Укажи номер: <code>/{command} 3</code>", parse_mode=ParseMode.HTML)
        return
    if complete:
        task, kind = finish_task(task_id, chat.id, tz)
        if not task:
            await message.reply_text("Нет такой открытой задачи.")
            return
        await message.reply_text(_done_text(task, kind, tz), parse_mode=ParseMode.HTML)
        return
    if db.delete_task(task_id, chat.id):
        await message.reply_text("Удалил задачу.")
    else:
        await message.reply_text("Нет такой задачи.")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Ошибка обработки апдейта", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Что-то сломалось, попробуй ещё раз.")
        except Exception:
            pass


def reminder_text(task: db.Task, tz: ZoneInfo) -> str:
    due_dt = from_utc_iso(task.due_at, tz) if task.due_at else None
    due = format_dt(due_dt, tz) if due_dt else "без срока"
    who = f"\n{escape(task.assignee)}" if task.assignee else ""
    label = "⏰ Напоминание"
    if task.status == "blocked":
        label = "🚫 Всё ещё блок"
    elif due_dt and due_dt < datetime.now(tz):
        label = "⚠️ Просрок"
    elif due_dt and datetime.now(tz) + timedelta(minutes=5) < due_dt:
        label = "⏰ Скоро срок"
    return f"{label}\n\n{task_line(task, tz)}\nсрок: {escape(due)}{who}"


def digest_text(tasks: list[db.Task], tz: ZoneInfo) -> str:
    return format_standup(tasks, tz)
