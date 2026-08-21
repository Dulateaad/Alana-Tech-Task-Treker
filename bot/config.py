from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TZ_NAME = os.getenv("TZ", "Asia/Almaty").strip() or "Asia/Almaty"
TZ = ZoneInfo(TZ_NAME)

DATA_DIR = Path(os.getenv("DATA_DIR", "data")).expanduser()
DB_PATH = DATA_DIR / "tasks.db"

DIGEST_HOUR = _int("DIGEST_HOUR", 9)
DIGEST_MINUTE = _int("DIGEST_MINUTE", 0)
POLLING = _bool("POLLING", False)

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
ALLOWED_CHAT_IDS = {
    int(item.strip())
    for item in os.getenv("ALLOWED_CHAT_IDS", "").split(",")
    if item.strip()
}

PORT = _int("PORT", 8080)


def webhook_base_url() -> str:
    explicit = os.getenv("WEBHOOK_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    return render_url


def require_token() -> str:
    if not BOT_TOKEN:
        raise SystemExit(
            "Нет TELEGRAM_BOT_TOKEN. Создай бота у @BotFather и положи токен в .env"
        )
    return BOT_TOKEN
