from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route
from telegram import BotCommand, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from bot import db
from bot.config import BOT_TOKEN, POLLING, PORT, WEBHOOK_SECRET, require_token, webhook_base_url
from bot.handlers import (
    cmd_add,
    cmd_assign,
    cmd_block,
    cmd_board,
    cmd_del,
    cmd_digest,
    cmd_doing,
    cmd_done,
    cmd_help,
    cmd_list,
    cmd_my,
    cmd_overdue,
    cmd_prio,
    cmd_snooze,
    cmd_start,
    cmd_take,
    cmd_today,
    cmd_todo,
    cmd_week,
    cmd_when,
    on_callback,
    on_error,
    on_pending_add,
)
from bot.jobs import check_digests, check_due_tasks

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("bot")


def _secret() -> str:
    if WEBHOOK_SECRET:
        return WEBHOOK_SECRET
    token = require_token()
    return hashlib.sha256(f"tg-task-bot:{token}".encode()).hexdigest()[:32]


def build_application(post_init=None) -> Application:
    token = require_token()
    builder = Application.builder().token(token)
    if post_init is not None:
        builder = builder.post_init(post_init)
    application = builder.build()
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("add", cmd_add))
    application.add_handler(CommandHandler("board", cmd_board))
    application.add_handler(CommandHandler("list", cmd_list))
    application.add_handler(CommandHandler("my", cmd_my))
    application.add_handler(CommandHandler("today", cmd_today))
    application.add_handler(CommandHandler("week", cmd_week))
    application.add_handler(CommandHandler("overdue", cmd_overdue))
    application.add_handler(CommandHandler("take", cmd_take))
    application.add_handler(CommandHandler("doing", cmd_doing))
    application.add_handler(CommandHandler("todo", cmd_todo))
    application.add_handler(CommandHandler(["block", "blocked"], cmd_block))
    application.add_handler(CommandHandler("assign", cmd_assign))
    application.add_handler(CommandHandler(["prio", "priority"], cmd_prio))
    application.add_handler(CommandHandler("done", cmd_done))
    application.add_handler(CommandHandler(["del", "delete"], cmd_del))
    application.add_handler(CommandHandler(["snooze", "напомни"], cmd_snooze))
    application.add_handler(CommandHandler("when", cmd_when))
    application.add_handler(CommandHandler("digest", cmd_digest))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_pending_add))
    application.add_error_handler(on_error)
    if application.job_queue is None:
        raise SystemExit("Установи python-telegram-bot[job-queue]")
    application.job_queue.run_repeating(check_due_tasks, interval=30, first=5, name="due-tasks")
    application.job_queue.run_repeating(check_digests, interval=30, first=10, name="digests")
    return application


async def _setup_bot(application: Application) -> None:
    db.init_db()
    await application.bot.set_my_commands(
        [
            BotCommand("add", "Добавить задачу"),
            BotCommand("board", "Доска команды"),
            BotCommand("list", "Список задач"),
            BotCommand("my", "Мои задачи"),
            BotCommand("take", "Взять задачу"),
            BotCommand("today", "На сегодня"),
            BotCommand("overdue", "Просрок"),
            BotCommand("done", "Закрыть"),
            BotCommand("help", "Справка"),
        ]
    )


application = build_application() if BOT_TOKEN else None


async def health(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


async def telegram_webhook(request: Request) -> Response:
    app: Application = request.app.state.tg
    secret = request.app.state.webhook_secret
    header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if header != secret:
        return PlainTextResponse("forbidden", status_code=403)
    payload = await request.json()
    update = Update.de_json(payload, app.bot)
    await app.process_update(update)
    return Response(status_code=204)


@asynccontextmanager
async def lifespan(starlette_app: Starlette):
    if application is None:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")
    async with application:
        await _setup_bot(application)
        await application.start()
        base = webhook_base_url()
        if not base:
            raise RuntimeError("Нет WEBHOOK_URL / RENDER_EXTERNAL_URL")
        secret = _secret()
        webhook_url = f"{base}/telegram"
        await application.bot.set_webhook(
            url=webhook_url,
            secret_token=secret,
            drop_pending_updates=False,
            allowed_updates=Update.ALL_TYPES,
        )
        starlette_app.state.tg = application
        starlette_app.state.webhook_secret = secret
        log.info("Webhook: %s", webhook_url)
        yield
        await application.stop()


app = Starlette(
    lifespan=lifespan,
    routes=[
        Route("/", health, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/telegram", telegram_webhook, methods=["POST"]),
    ],
)


async def _polling_post_init(application: Application) -> None:
    await _setup_bot(application)
    await application.bot.delete_webhook(drop_pending_updates=False)


def run() -> None:
    require_token()
    db.init_db()
    if POLLING:
        log.info("Запуск в polling (локально)")
        polling_app = build_application(post_init=_polling_post_init)
        polling_app.run_polling(allowed_updates=Update.ALL_TYPES)
        return

    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    run()
