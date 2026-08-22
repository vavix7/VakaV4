import os
from dotenv import load_dotenv

load_dotenv()


def get_int_env(name: str, default: int = 0) -> int:
    value = os.getenv(name, str(default)).strip()
    try:
        return int(value)
    except ValueError:
        return default


def get_bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "").strip().lower()
    if value in ("true", "1", "yes", "on"):
        return True
    if value in ("false", "0", "no", "off"):
        return False
    return default


# =========================================================
# БОТ
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN не указан в .env")


# =========================================================
# АДМИНИСТРАТОРЫ
# =========================================================

ADMIN_IDS = {8930370348, 8712560202, 6013589459}

_admin_ids_raw = os.getenv("ADMIN_IDS", "").strip()
if _admin_ids_raw:
    for value in _admin_ids_raw.split(","):
        value = value.strip()
        if value:
            try:
                ADMIN_IDS.add(int(value))
            except ValueError:
                pass

legacy_admin_id = get_int_env("ADMIN_ID", 0)
if legacy_admin_id:
    ADMIN_IDS.add(legacy_admin_id)


# =========================================================
# FREE FIRE API (SiamBhau)
# =========================================================

FF_API_KEY = os.getenv("FF_API_KEY", "").strip()
FF_REGION = os.getenv("FF_REGION", "RU").strip().upper()
FF_GUILD_ID = os.getenv("FF_GUILD_ID", "").strip()
FF_API_BASE = os.getenv("FF_API_BASE", "https://siambhau69.eu.cc").strip()


# =========================================================
# TELEGRAM
# =========================================================

GUILD_CHAT_ID = get_int_env("GUILD_CHAT_ID", 0)
PUBLISH_HOUR = get_int_env("PUBLISH_HOUR", 10)
PUBLISH_MINUTE = get_int_env("PUBLISH_MINUTE", 0)
TIMEZONE = os.getenv("TIMEZONE", "Europe/Helsinki").strip()
PUBLISH_WARNING_HOURS = get_int_env("PUBLISH_WARNING_HOURS", 6)
REWARD_WEEKLY_THRESHOLD = get_int_env("REWARD_WEEKLY_THRESHOLD", 5000)
REWARD_MONTHLY_THRESHOLD = get_int_env("REWARD_MONTHLY_THRESHOLD", 12000)
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/guild_activity.db").strip() or "data/guild_activity.db"

# =========================================================
# COMMUNITY / REFERRALS / MODERATION
# =========================================================
REFERRAL_COINS_PER_INVITE = get_int_env("REFERRAL_COINS_PER_INVITE", 100)
DIAMOND_EXCHANGE_COINS = get_int_env("DIAMOND_EXCHANGE_COINS", 500)
DIAMOND_EXCHANGE_AMOUNT = get_int_env("DIAMOND_EXCHANGE_AMOUNT", 450)
UNBAN_EXCHANGE_COINS = get_int_env("UNBAN_EXCHANGE_COINS", 1000)
REFERRAL_MIN_ACCOUNT_AGE_DAYS = get_int_env("REFERRAL_MIN_ACCOUNT_AGE_DAYS", 0)
SUMMON_COOLDOWN_SECONDS = get_int_env("SUMMON_COOLDOWN_SECONDS", 300)
WELCOME_ENABLED = get_bool_env("WELCOME_ENABLED", True)
RULES_TITLE = os.getenv("RULES_TITLE", "📜 ПРАВИЛА ГИЛЬДИИ").strip()


# =========================================================
# АКТИВНОСТЬ
# =========================================================

LOW_ACTIVITY_LIMIT = 1000
HIGH_ACTIVITY_LIMIT = 5000


# =========================================================
# ЗВАНИЯ (настраиваемые)
# =========================================================

RANKS = [
    (0, "💤 Новичок"),
    (1000, "🔰 Ученик"),
    (3000, "⚔️ Боец"),
    (5000, "🔥 Активист"),
    (7500, "⚡ Опытный"),
    (10000, "💪 Сильный игрок"),
    (15000, "🏆 Ветеран"),
    (20000, "👑 Элитный игрок"),
    (30000, "💎 Мастер"),
    (50000, "🔥 Легенда"),
    (75000, "👑 Грандмастер"),
    (100000, "💀 Бог активности"),
    (150000, "☠️ Абсолют"),
    (200000, "🌌 Легенда гильдии")
]


def get_rank(activity: int) -> str:
    """Получить звание по активности"""
    rank = RANKS[0][1]
    for threshold, rank_name in RANKS:
        if activity >= threshold:
            rank = rank_name
    return rank


if not FF_API_KEY:
    raise RuntimeError("FF_API_KEY не указан в .env")

