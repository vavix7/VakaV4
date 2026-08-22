import asyncio
import html
import json
import logging
import re
import sys
from datetime import date, timedelta, datetime
import time
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message
)

from config import (
    TIMEZONE, PUBLISH_HOUR, PUBLISH_MINUTE, PUBLISH_WARNING_HOURS,
    ADMIN_IDS,
    BOT_TOKEN,
    DATABASE_PATH,
    FF_API_KEY,
    FF_GUILD_ID,
    FF_REGION,
    GUILD_CHAT_ID,
    LOW_ACTIVITY_LIMIT,
    HIGH_ACTIVITY_LIMIT,
    get_rank, REFERRAL_COINS_PER_INVITE, DIAMOND_EXCHANGE_COINS, DIAMOND_EXCHANGE_AMOUNT, UNBAN_EXCHANGE_COINS, SUMMON_COOLDOWN_SECONDS, WELCOME_ENABLED, RULES_TITLE
)

from database import Database
from ff_api import FreeFireAPI
from parser import (
    ActivityEntry,
    format_number,
    parse_activity_text,
    total_activity
)
from scheduler import WeeklyScheduler


# =========================================================
# LOGGING
# =========================================================

import os
os.makedirs("logs", exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("logs/bot.log", encoding="utf-8")
    ]
)

logger = logging.getLogger(__name__)


# =========================================================
# GLOBAL
# =========================================================
db = Database(DATABASE_PATH)
dp = Dispatcher(storage=MemoryStorage())
bot = None

ff_client = FreeFireAPI(FF_API_KEY, FF_REGION)

pending_uploads = {}
selected_weeks = {}
USERS_PAGE_SIZE = 8


class LifetimeActivityStates(StatesGroup):
    waiting_value = State()

class AddPlayerStates(StatesGroup):
    waiting_uid = State()
    waiting_telegram = State()
    waiting_nick = State()

class RefreshStates(StatesGroup):
    waiting_player = State()

class WeekSelectStates(StatesGroup):
    waiting_date = State()

class WeeklyActivityStates(StatesGroup):
    waiting_value = State()

# Temporary per-admin confirmation data.
pending_lifetime_activity = {}
pending_publish = {}
pending_weekly_activity = {}


# =========================================================
# HELPERS
# =========================================================

ADMIN_ROLE_NAMES = {7:"👑 Лидер",6:"🛡 Зам",5:"🔨 Админ чата",4:"🔍 Главный проверяющий",3:"🔎 Проверяющий",2:"⚡ ССМШИК",1:"👤 Участник"}

# Закреплённые роли руководства гильдии.
FIXED_ADMIN_RANKS = {
    8930370348: 7,  # 👑 Лидер
    8712560202: 6,  # 🛡 Зам
    6013589459: 5,  # 🔨 Админ чата
}

def get_admin_rank(user_id: int) -> int:
    user_id = int(user_id)
    if user_id in FIXED_ADMIN_RANKS:
        return FIXED_ADMIN_RANKS[user_id]
    try:
        # ADMIN_IDS остаётся резервным способом дать максимальный доступ.
        if user_id in ADMIN_IDS:
            return 7
        return int(db.get_admin_role(user_id) or 1)
    except Exception:
        return 7 if user_id in ADMIN_IDS else 1


def require_rank(user_id: int, minimum: int) -> bool:
    return get_admin_rank(user_id) >= minimum


def activity_admin(user_id: int) -> bool:
    """Настройка/изменение активности гильдии: только Лидер, Зам и Админ чата."""
    return require_rank(user_id, 5)


def moderation_admin(user_id: int) -> bool:
    """Модерация чата: только Админ чата и выше."""
    return require_rank(user_id, 5)

def is_admin(user_id: int, minimum_rank: int = 2) -> bool:
    return get_admin_rank(user_id) >= minimum_rank

def rank_name(level: int) -> str:
    return ADMIN_ROLE_NAMES.get(int(level), "👤 Участник")

def can_manage_rank(actor_id: int, target_rank: int) -> bool:
    actor_rank = get_admin_rank(actor_id)
    # Leader can manage everyone below leader. Deputy can manage up to chat admins.
    if actor_rank >= 7:
        return target_rank < 7
    if actor_rank >= 6:
        return 1 <= target_rank <= 5
    return False

def resolve_user_id_for_admin(message: Message, token: str | None = None) -> int | None:
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user.id
    if not token:
        return None
    token = token.strip().lstrip("@")
    if token.isdigit():
        return int(token)
    try:
        row = db.get_player_by_telegram_username(token)
        if row:
            return int(row["telegram_id"])
    except Exception:
        pass
    return None

def format_duration(seconds: int) -> str:
    if seconds % 86400 == 0: return f"{seconds//86400} дн."
    if seconds % 3600 == 0: return f"{seconds//3600} ч."
    if seconds % 60 == 0: return f"{seconds//60} мин."
    return f"{seconds} сек."


def get_status(activity: int):
    if activity < LOW_ACTIVITY_LIMIT:
        return "🔴", "низкая"
    if activity < HIGH_ACTIVITY_LIMIT:
        return "🟡", "нормальная"
    return "🟢", "высокая"


def get_medal(position: int):
    if position == 1:
        return "🥇"
    if position == 2:
        return "🥈"
    if position == 3:
        return "🥉"
    return f"{position}."


def format_date(value: str):
    try:
        year, month, day = map(int, value.split("-"))
        return f"{day:02d}.{month:02d}.{year}"
    except:
        return value


def week_label(start: str, end: str):
    return f"{format_date(start)} — {format_date(end)}"


def get_default_week():
    try:
        today = datetime.now(ZoneInfo(TIMEZONE)).date()
    except Exception:
        today = date.today()
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6)


def get_selected_week(user_id: int):
    if user_id in selected_weeks:
        monday = selected_weeks[user_id]
        return monday, monday + timedelta(days=6)
    return get_default_week()

def get_current_week_record():
    start, _ = get_default_week()
    return db.get_week(start.isoformat())


def extract_uid(text: str) -> str:
    match = re.search(r"\b(\d{8,12})\b", text)
    return match.group(1) if match else None


# =========================================================
# KEYBOARDS - ПОЛНАЯ ПАНЕЛЬ
# =========================================================

def panel_keyboard(user_id: int):
    buttons = [
        [
            InlineKeyboardButton(text="👤 Профиль", callback_data="menu_profile"),
            InlineKeyboardButton(text="🏆 Топ", callback_data="menu_top")
        ],
        [
            InlineKeyboardButton(text="📊 Статистика", callback_data="menu_stats"),
            InlineKeyboardButton(text="👥 Участники", callback_data="users_page_0")
        ],
        [
            InlineKeyboardButton(text="📅 Недели", callback_data="menu_history"),
            InlineKeyboardButton(text="🔴 Низкая активность", callback_data="menu_low")
        ],
        [
            InlineKeyboardButton(text="🎮 FF Профиль", callback_data="menu_ff"),
            InlineKeyboardButton(text="📝 Регистрация", callback_data="menu_register")
        ],
        [
            InlineKeyboardButton(text="📜 Правила", callback_data="menu_rules"),
            InlineKeyboardButton(text="🪙 Коины", callback_data="menu_coins"),
            InlineKeyboardButton(text="🔗 Реферал", callback_data="menu_ref")
        ]
    ]

    if is_admin(user_id):
        buttons.extend([
            [
                InlineKeyboardButton(text="🔥 Установить активность", callback_data="menu_activity_help"),
                InlineKeyboardButton(text="📥 Импорт", callback_data="menu_import")
            ],
            [
                InlineKeyboardButton(text="📢 Опубликовать", callback_data="menu_publish"),
                InlineKeyboardButton(text="📆 Выбрать неделю", callback_data="menu_week")
            ],
            [
                InlineKeyboardButton(text="👑 Админ-панель", callback_data="menu_admin")
            ]
        ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_keyboard(user_id: int | None = None):
    user_id = user_id if user_id is not None else 0
    level = get_admin_rank(user_id)
    rows = [
        [
            InlineKeyboardButton(text="➕ Добавить игрока", callback_data="menu_adduser"),
            InlineKeyboardButton(text="🗑 Удалить игрока", callback_data="menu_removeuser")
        ],
        [
            InlineKeyboardButton(text="🔓 Отвязать Telegram", callback_data="menu_unbind"),
            InlineKeyboardButton(text="🔄 Обновить профиль", callback_data="menu_refresh")
        ],
        [
            InlineKeyboardButton(text="📊 Полная статистика", callback_data="menu_full_stats"),
            InlineKeyboardButton(text="📋 Логи", callback_data="menu_logs")
        ],
        [
            InlineKeyboardButton(text="📈 Всего за всё время", callback_data="menu_lifetime_activity"),
            InlineKeyboardButton(text="🎁 Награды", callback_data="menu_rewards")
        ],
        [
            InlineKeyboardButton(text="📣 Созыв", callback_data="menu_summon")
        ]
    ]
    if level >= 5:
        rows[-1].append(InlineKeyboardButton(text="🛡 Модерация", callback_data="menu_moderation"))
    if level >= 6:
        rows.append([
            InlineKeyboardButton(text="👑 Ранги", callback_data="menu_ranks"),
            InlineKeyboardButton(text="📋 Администрация", callback_data="menu_admins")
        ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_main")]
    ])


def confirm_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить", callback_data="activity_confirm"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="activity_cancel")
        ]
    ])


# =========================================================
# BUILD PANEL
# =========================================================

def build_admin_panel():
    latest = db.get_latest_week()
    players_count = db.get_players_count()
    all_time = db.get_all_time_total()

    lines = [
        "🤖 <b>ПАНЕЛЬ ГИЛЬДИИ</b>",
        "",
        f"👥 Участников: <b>{players_count}</b>",
        f"🔥 За всё время: <b>{format_number(all_time)}</b>"
    ]

    if latest:
        low = len(db.get_low_activity_players(latest["week_start"], 10000, LOW_ACTIVITY_LIMIT))
        lines.extend([
            "",
            "📅 <b>ПОСЛЕДНЯЯ НЕДЕЛЯ</b>",
            "",
            week_label(latest["week_start"], latest["week_end"]),
            f"🔥 {format_number(latest['total_activity'])}",
            f"👥 {latest['players_count']}",
            f"🔴 Низкая: <b>{low}</b>"
        ])
    else:
        lines.extend(["", "📭 Статистика ещё не загружена."])

    return "\n".join(lines)


def build_stats_text(mode="current"):
    count = db.get_players_count()
    latest = db.get_latest_week()
    if mode == "current" and latest:
        rows = db.get_week_players(latest["week_start"])
        total = sum(int(r["activity"]) for r in rows)
        low = sum(1 for r in rows if int(r["activity"]) < LOW_ACTIVITY_LIMIT)
        active = sum(1 for r in rows if int(r["activity"]) >= HIGH_ACTIVITY_LIMIT)
        avg = round(total / len(rows), 1) if rows else 0
        rank_counts = {}
        for r in rows:
            rank = get_rank(int(r["activity"]))
            rank_counts[rank] = rank_counts.get(rank, 0) + 1
        lines = [
            "📊 <b>СТАТИСТИКА — ТЕКУЩАЯ НЕДЕЛЯ</b>", "",
            f"📅 {week_label(latest['week_start'], latest['week_end'])}",
            f"👥 Участников: <b>{len(rows)}</b>",
            f"🔥 Общая активность: <b>{format_number(total)}</b>",
            f"📈 Средняя активность: <b>{format_number(int(avg))}</b>",
            f"🟢 Активных: <b>{active}</b>",
            f"🔴 Низкая: <b>{low}</b>", "",
            "🏅 <b>ЗВАНИЯ</b>"
        ]
        lines.extend(f"• {html.escape(k)} — {v}" for k,v in sorted(rank_counts.items(), key=lambda x: -x[1]))
        return "\n".join(lines)
    if mode == "history":
        weeks = db.get_history(30)
        total = sum(int(w["total_activity"] or 0) for w in weeks)
        return "\n".join(["📚 <b>СТАТИСТИКА — ИСТОРИЯ</b>", "", f"📅 Недель: <b>{len(weeks)}</b>", f"🔥 Сумма недель: <b>{format_number(total)}</b>", f"👥 Игроков в базе: <b>{count}</b>"])
    lifetime = db.get_all_time_total()
    avg = int(lifetime / count) if count else 0
    return "\n".join(["📊 <b>СТАТИСТИКА — ЗА ВСЁ ВРЕМЯ</b>", "", f"👥 Участников: <b>{count}</b>", f"🔥 Всего нафармлено: <b>{format_number(lifetime)}</b>", f"📈 Среднее на игрока: <b>{format_number(avg)}</b>", f"📅 Недель в истории: <b>{len(db.get_history(1000))}</b>"])


# =========================================================
# TEXT ALIASES
# =========================================================

TEXT_ALIASES = {
    "кто я": "whoami",
    "кто это": "who",
    "кто админ": "admins",
    "админы": "admins",
    "кто здесь власть": "admins",
    "ид": "userid",
    "айди": "userid",
    "пинг": "ping",
    "бот": "ping",
    "вака": "vaka",
    "vaka": "vaka",
    "чат инфо": "chatinfo",
    "инфо чата": "chatinfo",
    "рандом": "random",
    "выбери": "choose",
    "данет": "yesno",
        "панель": "panel",
    "профиль": "profile",
    "мой профиль": "profile",
    "мой акк": "profile",
    "топ": "top",
    "рейтинг": "top",
    "активность": "activity",
    "статистика": "stats",
    "стата": "stats",
    "помощь": "help",
    "что умеешь": "help",
    "команды": "help",
    "регистрация": "register",
    "зарегистрироваться": "register",
    "привязать аккаунт": "register",
    "история": "history",
    "участники": "users",
    "юзеры": "users",
    "правила": "rules",
    "стата": "stats",
    "кто сильный": "strongest",
    "кто сильный?": "strongest",
    "кто сильнейший": "strongest",
    "кто сильнейший?": "strongest",
    "сильнейший": "strongest",
    "моя стата": "profile",
    "моя стата?": "profile",
    "ники": "users",
    "коины": "coins",
    "реферал": "ref",
    "магазин": "shop",
    "админка": "panel", "панель администратора": "panel",
    "правила гильдии": "rules", "преды": "warnings", "предупреждения": "warnings",
    "созвать": "summon", "созыв": "summon", "рефералы": "ref", "монеты": "coins"
}


async def handle_alias(message: Message, command: str):
    if command == "whoami":
        await command_whoami(message)
    elif command == "who":
        await command_who(message)
    elif command == "admins":
        await command_admins(message)
    elif command == "userid":
        await command_user_id(message)
    elif command == "ping":
        await command_ping(message)
    elif command == "chatinfo":
        await command_chatinfo(message)
    elif command == "random":
        await command_random(message)
    elif command == "choose":
        await command_choose(message)
    elif command == "yesno":
        await command_yesno(message)
    elif command == "vaka":
        await vaka_trigger(message)
    if command == "panel":
        await command_panel(message)
    elif command == "profile":
        await command_profile(message)
    elif command == "top":
        await command_top(message)
    elif command == "strongest":
        await command_strongest(message)
    elif command == "activity":
        await command_activity(message)
    elif command == "stats":
        await command_stats(message)
    elif command == "help":
        await command_help(message)
    elif command == "register":
        await command_register(message)
    elif command == "history":
        await command_history(message)
    elif command == "users":
        await command_users(message)
    elif command == "rules":
        await command_rules(message)
    elif command == "coins":
        await command_coins(message)
    elif command == "ref":
        await command_ref(message)
    elif command == "shop":
        await command_shop(message)
    elif command == "warnings":
        await command_warnings(message)
    elif command == "summon":
        await command_summon(message)
    elif command == "admins":
        await command_admins(message)
    elif command == "adminpanel":
        await command_rank_adminpanel(message)
    elif command == "setrole":
        await command_setrole(message)


# =========================================================
# COMMANDS (с сокращениями)
# =========================================================

# ----- START -----

@dp.message(CommandStart())
async def command_start(message: Message):
    user_id = message.from_user.id
    # Referral deep-link: /start ref_<telegram_id>
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_"):
        raw_ref = parts[1][4:]
        if raw_ref.isdigit() and int(raw_ref) != user_id and db.get_player_by_telegram(int(raw_ref)):
            db.set_referral_pending(user_id, int(raw_ref), None)
    existing = db.get_player_by_telegram(user_id)

    if existing:
        db.update_telegram_username(user_id, message.from_user.username)
        await message.answer(
            "🤖 <b>БОТ АКТИВНОСТИ ГИЛЬДИИ</b>\n\n"
            f"👤 Ты зарегистрирован как:\n"
            f"<b>{html.escape(existing['nick'])}</b>\n\n"
            f"🎮 Free Fire ID:\n<code>{existing['player_id']}</code>\n\n"
            "🔥 Активность выдаёт администрация.\n\n"
            "📌 <b>Команды (сокращения):</b>\n"
            "/panel (/pan) — панель\n"
            "/profile (/prof) — мой профиль\n"
            "/top (/t) — рейтинг\n"
            "/stats (/st) — статистика\n"
            "/history (/hist) — история\n"
            "/users (/us) — участники\n"
            "/ff UID — информация о Free Fire\n"
            "/register (/reg) UID — регистрация\n"
            "/help (/h) — помощь"
        )
        return

    await message.answer(
        "🤖 <b>БОТ АКТИВНОСТИ ГИЛЬДИИ</b>\n\n"
        "Ты ещё не зарегистрирован.\n\n"
        "🎮 Отправь свой Free Fire UID:\n\n"
        "<code>/register UID</code> или <code>/reg UID</code>\n\n"
        "Например:\n"
        "<code>/register 1429409544</code>\n\n"
        "Или просто отправь UID: 1429409544\n\n"
        "⚠️ Регистрация доступна только для членов гильдии."
    )


# ----- HELP (с сокращениями) -----

@dp.message(Command("help", "h"))
async def command_help(message: Message):
    user_id = message.from_user.id

    lines = [
        "🎮 <b>КОМАНДЫ БОТА</b>",
        "",
        "👤 <b>Личные команды:</b>",
        "/profile (/prof) — мой профиль",
        "/top (/t) — топ активности",
        "/stats (/st) — статистика гильдии",
        "/history (/hist) — история недель",
        "/users (/us) — список участников",
        "/ff UID — информация об игроке Free Fire",
        "/panel (/pan) — панель управления",
        "/help (/h) — эта справка",
        "",
        "📝 <b>Регистрация:</b>",
        "/register (/reg) UID — зарегистрироваться в гильдии",
        "",
        "💬 <b>Команды сообщества:</b>",
        "/rules — правила гильдии",
        "/ref — личная реферальная ссылка",
        "/coins — баланс коинов",
        "/shop — обмен коинов",
        "/summon — созыв участников (админ)",
        "/strongest — один самый сильный участник",
        "/warn /warnings /ban /unban /kick — модерация (админ)",
        "Текстом: «Кто сильный?», «Моя стата», «Ники», «Правила», «Коины»"
    ]

    if is_admin(user_id):
        lines.extend([
            "",
            "👑 <b>Админские команды:</b>",
            "/activity (/act) UID +ОЧКИ — изменить активность (только ранг 5+)",
            "/set UID ОЧКИ — установить активность недели",
            "/total UID +ОЧКИ/-ОЧКИ/=ОЧКИ — изменить показатель за всё время",
            "/publish (/pub) — предпросмотр и подтверждение публикации",
            "/adduser TELEGRAM_ID UID NICK — добавить игрока",
            "/removeplayer UID — удалить игрока",
            "/unbind UID — отвязать Telegram",
            "/refresh — обновить профили через API",
            "/logs — последние логи",
            "/week (/wk) YYYY-MM-DD — выбрать неделю"
        ])

    await message.answer("\n".join(lines))


# ----- PANEL -----

@dp.message(Command("panel", "pan"))
async def command_panel(message: Message):
    user_id = message.from_user.id
    await message.answer(
        build_admin_panel(),
        reply_markup=panel_keyboard(user_id)
    )


# ----- PROFILE -----

@dp.message(Command("profile", "prof"))
async def command_profile(message: Message):
    user_id = message.from_user.id
    player = db.get_player_by_telegram(user_id)

    if not player:
        await message.answer(
            "❌ Ты не зарегистрирован.\n\n"
            "Используй:\n<code>/register UID</code> или <code>/reg UID</code>"
        )
        return

    await send_player_profile(message.chat.id, player["player_id"])


async def send_player_profile(chat_id: int, player_id: str, edit_message=None):
    player = db.get_player(player_id)

    if not player:
        text = "❌ Участник не найден."
        if edit_message:
            await edit_message.edit_text(text, reply_markup=back_keyboard())
        else:
            await bot.send_message(chat_id, text)
        return

    latest = get_current_week_record()
    current_activity = None
    position = None

    if latest:
        current = db.get_week_player(latest["week_start"], player_id)
        if current:
            current_activity = current["activity"]
            position = db.get_week_player_position(latest["week_start"], player_id)

    total_activity = int(player["total_activity"] or 0)
    rank_activity = int(current_activity) if current_activity is not None else 0
    rank = get_rank(rank_activity)

    lines = [
        "👤 <b>ПРОФИЛЬ УЧАСТНИКА</b>",
        "",
        f"🎮 Ник: <b>{html.escape(player['nick'])}</b>",
        f"🆔 UID: <code>{player['player_id']}</code>",
        f"🎖 Звание: <b>{rank}</b>"
    ]

    if player["region"]:
        lines.append(f"🌍 Регион: {player['region']}")
    if player["level"]:
        lines.append(f"🏅 Уровень: {player['level']}")
    if player["guild_name"]:
        lines.append(f"🏰 Гильдия: <b>{html.escape(player['guild_name'])}</b>")

    if player["telegram_id"]:
        admin_level = get_admin_rank(int(player["telegram_id"]))
        if admin_level >= 2:
            lines.append(f"🛡 Роль в боте: <b>{rank_name(admin_level)}</b>")
        telegram = f"<code>{player['telegram_id']}</code>"
        if player["telegram_username"]:
            telegram += f" (@{html.escape(player['telegram_username'])})"
        lines.append(f"📱 Telegram: {telegram}")
    else:
        lines.append("📱 Telegram: не привязан")

    lines.extend([
        "",
        "📊 <b>СТАТИСТИКА</b>",
        "",
        f"🔥 За всё время: <b>{format_number(total_activity)}</b>",
        f"📅 Недель: <b>{player['weeks_count']}</b>"
    ])

    if player["weeks_count"]:
        avg = total_activity // player["weeks_count"]
        lines.append(f"📈 Среднее: <b>{format_number(avg)}</b>")

    if latest and current_activity is not None:
        status, status_name = get_status(current_activity)
        lines.extend([
            "",
            "📅 <b>ПОСЛЕДНЯЯ НЕДЕЛЯ</b>",
            "",
            week_label(latest["week_start"], latest["week_end"]),
            f"{status} Активность: <b>{format_number(current_activity)}</b>",
            f"📊 Статус: <b>{status_name}</b>"
        ])
        if position:
            lines.append(f"🏆 Место: <b>#{position}</b>")

    history = db.get_player_history(player_id, 5)
    if history:
        lines.extend(["", "📚 <b>ПОСЛЕДНИЕ НЕДЕЛИ</b>", ""])
        for row in history:
            icon, _ = get_status(row["activity"])
            lines.append(f"{icon} {format_date(row['week_start'])} — {format_number(row['activity'])}")

    text = "\n".join(lines)

    if edit_message:
        await edit_message.edit_text(text, reply_markup=back_keyboard())
    else:
        await bot.send_message(chat_id, text)


# ----- FF -----

@dp.message(Command("ff"))
async def command_ff(message: Message):
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("🎮 Использование:\n<code>/ff UID</code>")
        return

    uid = parts[1].strip()

    if not uid.isdigit():
        await message.answer("❌ UID должен состоять только из цифр.")
        return

    if len(uid) < 8 or len(uid) > 12:
        await message.answer("❌ UID должен содержать от 8 до 12 цифр.")
        return

    loading = await message.answer(f"⏳ Ищу игрока...\n\nUID: <code>{uid}</code>")

    try:
        profile = await ff_client.get_player_profile(uid, FF_REGION)
    except ValueError as e:
        await loading.edit_text(f"❌ <b>Ошибка</b>\n\n{str(e)}")
        return
    except Exception as e:
        logger.exception(f"Ошибка /ff: {e}")
        await loading.edit_text(
            "⚠️ <b>API временно недоступен</b>\n\n"
            "Попробуй позже."
        )
        return

    if not profile:
        await loading.edit_text("❌ Игрок не найден.")
        return

    lines = [
        "🎮 <b>ПРОФИЛЬ FREE FIRE</b>",
        "",
        f"👤 Ник: <b>{html.escape(profile.nickname)}</b>",
        f"🆔 UID: <code>{profile.uid}</code>",
        f"🏅 Уровень: {profile.level}",
        f"🌍 Регион: {profile.region}",
        f"❤️ Лайки: {format_number(profile.likes)}",
        f"⭐ BR Ранг: {profile.rank_br} ({format_number(profile.rank_br_points)} очков)",
        f"⭐ CS Ранг: {profile.rank_cs} ({format_number(profile.rank_cs_points)} очков)",
    ]

    if profile.guild_name:
        lines.append(f"🏰 Гильдия: <b>{html.escape(profile.guild_name)}</b>")
        lines.append(f"🆔 ID гильдии: <code>{profile.guild_id}</code>")
        lines.append(f"📊 Участников: {profile.guild_members}/{profile.guild_capacity}")

    lines.extend([
        f"📅 Создан: {profile.created_at}",
        f"🕐 Последний вход: {profile.last_login}",
    ])

    await loading.edit_text("\n".join(lines))


# ----- REGISTER (с сокращением /reg) -----

@dp.message(Command("register", "reg"))
async def command_register(message: Message):
    user_id = message.from_user.id

    existing_telegram = db.get_player_by_telegram(user_id)
    if existing_telegram:
        await message.answer(
            f"⚠️ Ты уже зарегистрирован.\n\n"
            f"👤 Ник: <b>{html.escape(existing_telegram['nick'])}</b>\n"
            f"🎮 UID: <code>{existing_telegram['player_id']}</code>"
        )
        return

    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer(
            "📝 <b>РЕГИСТРАЦИЯ</b>\n\n"
            "<code>/register UID</code> или <code>/reg UID</code>\n\n"
            "Например:\n"
            "<code>/register 1429409544</code>\n\n"
            "⚠️ Регистрация только для членов гильдии."
        )
        return

    uid = parts[1].strip()

    if not uid.isdigit():
        await message.answer("❌ UID должен состоять только из цифр.")
        return

    if len(uid) < 8 or len(uid) > 12:
        await message.answer("❌ UID должен содержать от 8 до 12 цифр.")
        return

    loading = await message.answer("⏳ Проверяю UID через Free Fire API...")

    try:
        profile = await ff_client.get_player_profile(uid, FF_REGION)
    except ValueError as e:
        await loading.edit_text(f"❌ <b>Ошибка</b>\n\n{str(e)}")
        return
    except Exception as e:
        logger.exception(f"Ошибка регистрации: {e}")
        await loading.edit_text(
            "⚠️ <b>Free Fire API временно недоступен</b>\n\n"
            "Попробуй позже."
        )
        return

    if not profile:
        await loading.edit_text(
            f"❌ <b>Игрок не найден</b>\n\n"
            f"UID <code>{uid}</code> не существует в регионе {FF_REGION}."
        )
        return

    # Проверка гильдии
    if FF_GUILD_ID:
        profile_guild_id = str(profile.guild_id) if profile.guild_id else None
        target_guild_id = str(FF_GUILD_ID)

        if profile_guild_id != target_guild_id:
            await loading.edit_text(
                "❌ <b>Ты не состоишь в нашей гильдии.</b>\n\n"
                f"🔍 Твоя гильдия: <b>{profile.guild_name or 'Неизвестно'}</b>\n"
                f"🆔 ID твоей гильдии: <code>{profile_guild_id or 'Нет'}</code>\n\n"
                f"💬 Для регистрации необходимо состоять в гильдии с ID: <code>{target_guild_id}</code>"
            )
            return

    # Проверяем, не зарегистрирован ли уже этот UID
    existing_player = db.get_player(uid)
    if existing_player and existing_player["telegram_id"]:
        await loading.edit_text(
            f"❌ <b>Этот Free Fire ID уже зарегистрирован.</b>\n\n"
            f"👤 <b>{html.escape(existing_player['nick'])}</b>\n"
            f"🎮 UID: <code>{uid}</code>\n\n"
            "Если это твой аккаунт, обратись к администратору."
        )
        return

    # Регистрируем
    try:
        db.register_player(
            player_id=uid,
            nick=profile.nickname,
            telegram_id=user_id,
            telegram_username=message.from_user.username,
            api_data=profile.raw_data if profile else None
        )
        referral = db.complete_referral(user_id)
        referral_bonus = 0
        if referral:
            referral_bonus = REFERRAL_COINS_PER_INVITE
            try:
                db.add_coins(int(referral["referrer_telegram_id"]), referral_bonus, "referral", json.dumps({"invited": user_id, "uid": uid}, ensure_ascii=False))
                db.log("referral_completed", user_id, json.dumps({"referrer": referral["referrer_telegram_id"], "bonus": referral_bonus, "uid": uid}, ensure_ascii=False))
            except Exception:
                logger.exception("Не удалось начислить реферальные коины")
    except ValueError as e:
        await loading.edit_text(f"❌ {html.escape(str(e))}")
        return

    rank = get_rank(0)

    lines = [
        "✅ <b>РЕГИСТРАЦИЯ ЗАВЕРШЕНА</b>",
        "",
        f"👤 Ник: <b>{html.escape(profile.nickname)}</b>",
        f"🎮 UID: <code>{uid}</code>",
        f"🏅 Уровень: {profile.level}",
        f"🎖 Звание: <b>{rank}</b>"
    ]

    if profile.guild_name:
        lines.append(f"🏰 Гильдия: <b>{html.escape(profile.guild_name)}</b>")

    lines.append(f"📱 Telegram ID: <code>{user_id}</code>")
    if referral_bonus:
        lines.append(f"\n🎁 Реферальный бонус отправлен пригласившему: <b>+{referral_bonus} 🪙</b>")

    await loading.edit_text("\n".join(lines))


# ----- STRONGEST: один человек, не список -----
@dp.message(Command("strongest", "strong"))
async def command_strongest(message: Message):
    latest = get_current_week_record()
    if not latest:
        await message.answer("📭 Статистика за текущую неделю пока пустая.")
        return
    players = db.get_week_players(latest["week_start"])
    if not players:
        await message.answer("📭 Нет данных за эту неделю.")
        return
    strongest = max(players, key=lambda p: (int(p["activity"] or 0), str(p["nick"]).lower()))
    value = int(strongest["activity"] or 0)
    rank = get_rank(value)
    await message.answer(
        "👑 <b>САМЫЙ СИЛЬНЫЙ УЧАСТНИК</b>\\n\\n"
        f"🥇 <b>{html.escape(strongest['nick'])}</b>\\n"
        f"🔥 Активность: <b>{format_number(value)}</b>\\n"
        f"🎖 Звание: <b>{html.escape(rank)}</b>\\n"
        f"📅 {week_label(latest['week_start'], latest['week_end'])}"
    )

# ----- TOP (с сокращением /t) -----

@dp.message(Command("top", "t"))
async def command_top(message: Message):
    latest = get_current_week_record()

    if not latest:
        await message.answer("📭 Статистика пустая.")
        return

    players = db.get_week_players(latest["week_start"])
    if not players:
        await message.answer("📭 Нет данных за эту неделю.")
        return

    lines = [
        "🏆 <b>ТОП АКТИВНОСТИ</b>",
        "",
        f"📅 {week_label(latest['week_start'], latest['week_end'])}",
        ""
    ]

    for index, player in enumerate(players[:20], start=1):
        rank = get_rank(player["activity"])
        lines.append(
            f"{get_medal(index)} <b>{html.escape(player['nick'])}</b>\n"
            f"   🔥 {format_number(player['activity'])} | 🎖 {rank}"
        )

    if len(players) > 20:
        lines.append(f"\n... и ещё {len(players) - 20} участников")

    await message.answer("\n".join(lines))


# ----- STATS (с сокращением /st) -----

@dp.message(Command("stats", "st"))
async def command_stats(message: Message):
    await message.answer(build_stats_text(), reply_markup=back_keyboard())


# ----- HISTORY (с сокращением /hist) -----

@dp.message(Command("history", "hist"))
async def command_history(message: Message):
    await send_history(message)


async def send_history(target):
    weeks = db.get_history(30)

    if not weeks:
        text = "📭 История пустая."
        if isinstance(target, CallbackQuery):
            await target.message.edit_text(text, reply_markup=back_keyboard())
            await target.answer()
        else:
            await target.answer(text, reply_markup=back_keyboard())
        return

    lines = ["📚 <b>ИСТОРИЯ НЕДЕЛЬ</b>", ""]

    for index, week in enumerate(weeks, start=1):
        published = "✅" if week["published"] else "⏳"
        lines.append(
            f"{index}. {published} <b>{week_label(week['week_start'], week['week_end'])}</b>\n"
            f"   👥 {week['players_count']} | 🔥 {format_number(week['total_activity'])}"
        )

    if isinstance(target, CallbackQuery):
        await target.message.edit_text("\n".join(lines), reply_markup=back_keyboard())
        await target.answer()
    else:
        await target.answer("\n".join(lines), reply_markup=back_keyboard())


# ----- USERS (с сокращением /us) -----

@dp.message(Command("users", "us"))
async def command_users(message: Message):
    await show_users_page(message, 0)


async def show_users_page(message_or_callback, page: int):
    total = db.get_players_count()
    total_pages = max(1, (total + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))

    players = db.get_players_page(USERS_PAGE_SIZE, page * USERS_PAGE_SIZE)

    lines = [
        "👥 <b>УЧАСТНИКИ ГИЛЬДИИ</b>",
        "",
        f"Страница <b>{page + 1}/{total_pages}</b>",
        ""
    ]

    buttons = []
    latest = get_current_week_record()

    for player in players:
        row = db.get_week_player(latest["week_start"], player["player_id"]) if latest else None
        if row:
            status, _ = get_status(row["activity"])
            activity = format_number(row["activity"])
        else:
            status = "⚪"
            activity = "нет данных"

        lifetime = format_number(int(player["total_activity"] or 0))
        lines.append(f"{status} <b>{html.escape(player['nick'])}</b> — {activity} | 📈 {lifetime}")

        buttons.append([
            InlineKeyboardButton(
                text=f"{status} {player['nick'][:25]}",
                callback_data=f"player_{player['player_id']}"
            )
        ])

    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton(text="⬅️", callback_data=f"users_page_{page - 1}"))
    if page < total_pages - 1:
        navigation.append(InlineKeyboardButton(text="➡️", callback_data=f"users_page_{page + 1}"))

    if navigation:
        buttons.append(navigation)

    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_main")])

    markup = InlineKeyboardMarkup(inline_keyboard=buttons)

    if isinstance(message_or_callback, CallbackQuery):
        await message_or_callback.message.edit_text("\n".join(lines), reply_markup=markup)
        await message_or_callback.answer()
    else:
        await message_or_callback.answer("\n".join(lines), reply_markup=markup)


# =========================================================
# ACTIVITY (с сокращением /act) - ИСПРАВЛЕННАЯ ВЕРСИЯ
# =========================================================

def parse_manual_activity(text: str):
    """
    Parse manual activity commands.

    Supported formats:
      UID +100
      UID -50
      UID =3000
      /act UID +100
      /act UID -50
      /act UID =3000
      /set UID 3000

    Multiple players may be supplied on separate lines.
    Returns a list of dictionaries:
      {"uid": int, "mode": "add"|"subtract"|"set", "value": int}
    """
    if not text:
        return []

    lines = text.splitlines()
    result = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        # Normalize command prefix.
        command = None
        m = re.match(r"^/(act|activity|set)\b\s*(.*)$", line, re.IGNORECASE)
        if m:
            command = m.group(1).lower()
            line = m.group(2).strip()

        # /set UID N means SET, not ADD.
        if command == "set":
            m = re.fullmatch(r"(\d{5,15})\s+(\d+)", line)
            if m:
                result.append({
                    "uid": int(m.group(1)),
                    "mode": "set",
                    "value": int(m.group(2)),
                })
                continue

            # Also accept /set UID =N.
            m = re.fullmatch(r"(\d{5,15})\s*=\s*(\d+)", line)
            if m:
                result.append({
                    "uid": int(m.group(1)),
                    "mode": "set",
                    "value": int(m.group(2)),
                })
                continue

            continue

        # Explicit operation: UID +N / UID -N / UID =N
        m = re.fullmatch(r"(\d{5,15})\s*([+\-=])\s*(\d+)", line)
        if m:
            uid = int(m.group(1))
            op = m.group(2)
            value = int(m.group(3))

            mode = {
                "+": "add",
                "-": "subtract",
                "=": "set",
            }[op]

            result.append({
                "uid": uid,
                "mode": mode,
                "value": value,
            })
            continue

        # If a command was supplied but the line did not match, ignore it.
        # This keeps normal chat messages from being interpreted as activity.
        continue

    return result

async def process_manual_activity(message: Message, text: str):
    if not is_admin(message.from_user.id):
        return False
    entries = parse_manual_activity(text)
    if not entries:
        return False
    start, end = get_selected_week(message.from_user.id)
    results = []
    for item in entries:
        uid = str(item["uid"]); mode = item["mode"]; value = int(item["value"])
        player = db.get_player(uid)
        if not player:
            results.append(f"❌ <code>{uid}</code> — UID не зарегистрирован")
            continue
        try:
            row = db.get_week_player(start.isoformat(), uid)
            old = int(row["activity"]) if row else 0
            if mode == "set":
                result = db.set_week_activity(start.isoformat(), end.isoformat(), uid, value)
                new_value = value
                change = new_value - old
                label = f"🎯 {format_number(value)}"
            else:
                delta = value if mode == "add" else -value
                result = db.add_activity(start.isoformat(), end.isoformat(), uid, delta)
                new_value = result["new_activity"]
                change = delta
                label = f"{'➕' if delta >= 0 else '➖'} {format_number(abs(delta))}"
            db.log("manual_activity", message.from_user.id, json.dumps({"uid":uid,"week":start.isoformat(),"old":old,"new":new_value,"delta":change}, ensure_ascii=False))
            results.append(f"✅ <b>{html.escape(player['nick'])}</b> — {format_number(old)} → <b>{format_number(new_value)}</b> | {label} | 🎖 {get_rank(new_value)}")
        except Exception as e:
            results.append(f"❌ <code>{uid}</code> — {html.escape(str(e))}")
    await message.answer("🔥 <b>АКТИВНОСТЬ ОБНОВЛЕНА</b>\n\n" + f"📅 {week_label(start.isoformat(), end.isoformat())}\n\n" + "\n".join(results))
    return True


@dp.message(Command("set"))
async def command_set_activity(message: Message):
    if not activity_admin(message.from_user.id): return
    text=(message.text or "").replace("/set", "", 1).strip()
    if not text:
        await message.answer("Формат: <code>/set UID 3000</code>"); return
    await process_manual_activity(message, f"/set {text}")

@dp.message(Command("activity", "act"))
async def command_activity(message: Message):
    if not activity_admin(message.from_user.id):
        return

    text = message.text or ""
    success = await process_manual_activity(message, text)

    if not success:
        await message.answer(
            "❌ <b>ФОРМАТ</b>\n\n"
            "Добавить: <code>UID +100</code>\n"
            "Вычесть: <code>UID -50</code>\n"
            "Установить: <code>UID =1000</code>\n"
            "Установить 0: <code>UID =0</code>\n\n"
            "Пример:\n"
            "<code>1429409544 +500</code>"
        )


# ----- WEEK (с сокращением /wk) -----

@dp.message(Command("week", "wk"))
async def command_week(message: Message):
    if not activity_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Пример:\n<code>/week 2026-08-17</code> или <code>/wk 2026-08-17</code>")
        return

    try:
        monday = date.fromisoformat(parts[1])
    except ValueError:
        await message.answer("❌ Неверная дата.")
        return

    if monday.weekday() != 0:
        await message.answer("❌ Дата должна быть понедельником.")
        return

    selected_weeks[message.from_user.id] = monday
    sunday = monday + timedelta(days=6)

    await message.answer(
        f"✅ Неделя выбрана:\n\n"
        f"<b>{monday.strftime('%d.%m.%Y')} — {sunday.strftime('%d.%m.%Y')}</b>\n\n"
        "Теперь активность можно добавлять."
    )


# ----- PUBLISH (с сокращением /pub) -----

@dp.message(Command("publish", "pub"))
async def command_publish(message: Message):
    if not is_admin(message.from_user.id): return
    weeks = db.get_unpublished_completed_weeks(datetime.now(ZoneInfo(TIMEZONE)).date().isoformat())
    if not weeks:
        await message.answer("📭 Нет завершённых недель для публикации.")
        return
    week = weeks[0]
    await show_publish_preview(message, week["week_start"], admin_id=message.from_user.id)

async def show_publish_preview(target, week_start: str, admin_id: int):
    week = db.get_week(week_start)
    if not week:
        return
    text = "📢 <b>ПРЕДПРОСМОТР ПУБЛИКАЦИИ</b>\n\n" + await build_week_report(week_start)
    pending_publish[admin_id] = week_start
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"publish_confirm_{week_start}"), InlineKeyboardButton(text="⏰ Отложить", callback_data="publish_delay")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="publish_cancel")]
    ])
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=markup); await target.answer()
    elif isinstance(target, Message):
        await target.edit_text(text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


async def build_week_report(week_start: str):
    week = db.get_week(week_start)
    if not week:
        return ""
    players = db.get_week_players(week_start)
    rewards = db.calculate_rewards(week_start)
    lines = ["🏆 <b>ИТОГИ АКТИВНОСТИ ГИЛЬДИИ</b>", "", f"📅 {week_label(week['week_start'], week['week_end'])}", f"🔥 Общая активность: <b>{format_number(week['total_activity'])}</b>", f"👥 Участников: <b>{week['players_count']}</b>", "", "🏆 <b>РЕЙТИНГ</b>", ""]
    for i, player in enumerate(players, 1):
        lines.append(f"{get_medal(i)} <b>{html.escape(player['nick'])}</b> — 🔥 {format_number(int(player['activity']))} — 🎖 {get_rank(int(player['activity']))}")
    monthly = [r for r in rewards if r["reward_type"] == "monthly" and r["status"] != "cancelled"]
    weekly = [r for r in rewards if r["reward_type"] == "weekly" and r["status"] != "cancelled"]
    lines.extend(["", "🎁 <b>НАГРАДЫ ЗА АКТИВНОСТЬ</b>", "", "💎 <b>Месячный ваучер — 2600 алмазов</b>"])
    lines.extend(f"• {html.escape(r['nick'] or r['player_id'])} — {format_number(int(r['actual_activity']))}" for r in monthly)
    if not monthly: lines.append("• Нет заслуживших")
    lines.extend(["", "💎 <b>Недельный ваучер — 450 алмазов</b>"])
    lines.extend(f"• {html.escape(r['nick'] or r['player_id'])} — {format_number(int(r['actual_activity']))}" for r in weekly)
    if not weekly: lines.append("• Нет заслуживших")
    return "\n".join(lines)

async def send_week_report(chat_id: int, week_start: str):
    text = await build_week_report(week_start)
    if text:
        await bot.send_message(chat_id=chat_id, text=text)



async def publish_week(week_start: str):
    if not GUILD_CHAT_ID:
        raise RuntimeError("GUILD_CHAT_ID не установлен.")
    week = db.get_week(week_start)
    if not week or int(week["published"]):
        return False
    if not week["publish_confirmed_at"]:
        logger.info("Неделя %s не подтверждена администраторами — публикация пропущена", week_start)
        return False
    if not db.claim_publish(week_start):
        return False
    try:
        await send_week_report(GUILD_CHAT_ID, week_start)
        db.mark_published(week_start)
        db.log("published", None, json.dumps({"week_start":week_start}, ensure_ascii=False))
        return True
    except Exception:
        db.release_publish_claim(week_start)
        raise


# =========================================================

@dp.callback_query(F.data == "menu_ranks")
async def callback_menu_ranks(callback: CallbackQuery):
    if get_admin_rank(callback.from_user.id) < 6:
        await callback.answer("Нет доступа.", show_alert=True); return
    await callback.message.answer(
        "👑 <b>РАНГИ</b>\n\n" +
        "\n".join(f"{n}. {rank_name(n)}" for n in range(7,0,-1)) +
        "\n\nИспользуй:\n<code>роль TELEGRAM_ID УРОВЕНЬ</code>\n"
        "или ответь на сообщение: <code>роль УРОВЕНЬ</code>"
    )
    await callback.answer()

@dp.callback_query(F.data == "menu_admins")
async def callback_menu_admins(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True); return
    await command_admins(callback.message)
    await callback.answer()

# CALLBACKS - ПОЛНАЯ ПАНЕЛЬ
# =========================================================


# =========================================================
# ADMIN INTERACTIVE FLOWS
# =========================================================

async def show_admin_player_picker(target, action: str, page: int = 0):
    players = db.get_all_players()
    page_size = 8
    total_pages = max(1, (len(players) + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    chunk = players[page*page_size:(page+1)*page_size]
    buttons = [[InlineKeyboardButton(text=f"👤 {p['nick'][:28]}", callback_data=f"adminpick_{action}_{p['player_id']}")] for p in chunk]
    nav=[]
    if page: nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adminpickpage_{action}_{page-1}"))
    if page < total_pages-1: nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adminpickpage_{action}_{page+1}"))
    if nav: buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_admin")])
    title={"remove":"🗑 <b>УДАЛЕНИЕ ИГРОКА</b>","unbind":"🔓 <b>ОТВЯЗКА TELEGRAM</b>"}.get(action,"👤 Игроки")
    text=f"{title}\n\nВыбери игрока (страница {page+1}/{total_pages}):"
    if isinstance(target, CallbackQuery): await target.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)); await target.answer()
    else: await target.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

@dp.callback_query(F.data.startswith("adminpickpage_"))
async def callback_admin_pick_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    _,_,action,page=callback.data.split("_",3)
    await show_admin_player_picker(callback, action, int(page))

@dp.callback_query(F.data.startswith("adminpick_remove_"))
async def callback_admin_remove_pick(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    uid=callback.data[len("adminpick_remove_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден", show_alert=True); return
    wp=db.get_latest_week(); row=db.get_week_player(wp["week_start"],uid) if wp else None
    activity=int(row["activity"]) if row else 0
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🗑 Удалить",callback_data=f"remove_confirm_{uid}"),InlineKeyboardButton(text="❌ Отмена",callback_data="menu_removeuser")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_removeuser")]])
    await callback.message.edit_text(f"🗑 <b>Удалить игрока?</b>\n\n👤 {html.escape(p['nick'])}\n🆔 <code>{uid}</code>\n🔥 Активность текущей недели: <b>{format_number(activity)}</b>\n\nИстория недель сохранится.",reply_markup=kb); await callback.answer()

@dp.callback_query(F.data.startswith("remove_confirm_"))
async def callback_remove_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    uid=callback.data[len("remove_confirm_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок уже удалён",show_alert=True); return
    db.delete_player(uid); db.log("player_deleted",callback.from_user.id,json.dumps({"uid":uid,"nick":p["nick"]},ensure_ascii=False))
    await callback.message.edit_text(f"✅ Игрок <b>{html.escape(p['nick'])}</b> удалён.\n\n📚 История активности в week_players сохранена.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Удалено")

@dp.callback_query(F.data.startswith("adminpick_unbind_"))
async def callback_admin_unbind_pick(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    uid=callback.data[len("adminpick_unbind_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден",show_alert=True); return
    tg=p["telegram_id"] or "не привязан"
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔓 Отвязать",callback_data=f"unbind_confirm_{uid}"),InlineKeyboardButton(text="❌ Отмена",callback_data="menu_unbind")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_unbind")]])
    await callback.message.edit_text(f"🔓 <b>Отвязать Telegram?</b>\n\n👤 {html.escape(p['nick'])}\n🆔 <code>{uid}</code>\n📱 Telegram: <code>{tg}</code>",reply_markup=kb); await callback.answer()

@dp.callback_query(F.data.startswith("unbind_confirm_"))
async def callback_unbind_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    uid=callback.data[len("unbind_confirm_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден",show_alert=True); return
    db.unbind_player(uid); db.log("telegram_unbound",callback.from_user.id,json.dumps({"uid":uid},ensure_ascii=False))
    await callback.message.edit_text(f"✅ Telegram отвязан от <b>{html.escape(p['nick'])}</b>.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Готово")

@dp.callback_query(F.data == "refresh_all")
async def callback_refresh_all(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    players=db.get_all_players(); ok=0; errors=0
    await callback.message.edit_text(f"⏳ Обновление профилей: 0/{len(players)}")
    for i,p in enumerate(players,1):
        try:
            profile=await ff_client.get_player_profile(p["player_id"],FF_REGION)
            if not profile: raise ValueError("API не вернул профиль")
            if FF_GUILD_ID and str(profile.guild_id or "") != str(FF_GUILD_ID):
                raise ValueError("Игрок больше не состоит в указанной гильдии")
            db.update_player_profile(p["player_id"],profile.raw_data)
            ok+=1
        except Exception as e:
            errors+=1; db.log("api_error",callback.from_user.id,json.dumps({"uid":p["player_id"],"error":str(e)},ensure_ascii=False))
        if i==len(players) or i%5==0:
            try: await callback.message.edit_text(f"⏳ Обновление профилей: {i}/{len(players)}\n\n✅ {ok} | ❌ {errors}")
            except Exception: pass
    db.log("profiles_refreshed",callback.from_user.id,json.dumps({"total":len(players),"ok":ok,"errors":errors},ensure_ascii=False))
    await callback.message.edit_text(f"✅ <b>ОБНОВЛЕНИЕ ЗАВЕРШЕНО</b>\n\n✅ Обновлено: <b>{ok}</b>\n❌ Ошибок: <b>{errors}</b>",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer()

@dp.callback_query(F.data.startswith("refresh_player_"))
async def callback_refresh_player(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    uid=callback.data[len("refresh_player_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден",show_alert=True); return
    try:
        profile=await ff_client.get_player_profile(uid,FF_REGION)
        if not profile: raise ValueError("API не вернул профиль")
        if FF_GUILD_ID and str(profile.guild_id or "") != str(FF_GUILD_ID): raise ValueError("Игрок больше не состоит в указанной гильдии")
        db.update_player_profile(uid,profile.raw_data); db.log("profile_refreshed",callback.from_user.id,json.dumps({"uid":uid},ensure_ascii=False))
        await callback.message.edit_text(f"✅ Профиль <b>{html.escape(profile.nickname)}</b> обновлён.\n\n🌍 {profile.region}\n🏅 Уровень: {profile.level}\n🏰 {html.escape(profile.guild_name or '—')}",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Обновлено")
    except Exception as e:
        db.log("api_error",callback.from_user.id,json.dumps({"uid":uid,"error":str(e)},ensure_ascii=False)); await callback.answer(str(e),show_alert=True)

@dp.message(AddPlayerStates.waiting_uid)
async def add_player_uid(message: Message,state:FSMContext):
    if not is_admin(message.from_user.id): await state.clear(); return
    uid=(message.text or "").strip()
    if not uid.isdigit() or not 8<=len(uid)<=12: await message.answer("❌ UID должен содержать 8–12 цифр."); return
    try:
        profile=await ff_client.get_player_profile(uid,FF_REGION)
        if not profile: raise ValueError("Игрок не найден через Free Fire API.")
        if FF_GUILD_ID and str(profile.guild_id or "") != str(FF_GUILD_ID): raise ValueError("Игрок не состоит в нужной гильдии.")
    except Exception as e: await message.answer(f"❌ {html.escape(str(e))}"); return
    await state.update_data(uid=uid,profile=profile.raw_data,nick=profile.nickname); await state.set_state(AddPlayerStates.waiting_telegram)
    await message.answer(f"👤 {html.escape(profile.nickname)}\n🆔 <code>{uid}</code>\n🏰 {html.escape(profile.guild_name or '—')}\n🌍 {profile.region}\n\nВведите Telegram ID игрока:",reply_markup=back_keyboard())

@dp.message(AddPlayerStates.waiting_telegram)
async def add_player_telegram(message: Message,state:FSMContext):
    if not is_admin(message.from_user.id): await state.clear(); return
    raw=(message.text or "").strip()
    if not raw.lstrip("-").isdigit(): await message.answer("❌ Telegram ID должен быть числом."); return
    tg=int(raw); data=await state.get_data(); existing=db.get_player_by_telegram(tg)
    if existing and existing["player_id"] != data["uid"]: await message.answer("❌ Этот Telegram уже привязан к другому игроку."); return
    await state.update_data(telegram_id=tg); await state.set_state(AddPlayerStates.waiting_nick)
    await message.answer(f"👤 Полученный ник: <b>{html.escape(data['nick'])}</b>\n\nВведите ник или отправьте <code>-</code>, чтобы использовать ник из API:")

@dp.message(AddPlayerStates.waiting_nick)
async def add_player_nick(message: Message,state:FSMContext):
    if not is_admin(message.from_user.id): await state.clear(); return
    data=await state.get_data(); nick=(message.text or "").strip(); nick=data["nick"] if nick=="-" else nick
    if not nick: await message.answer("❌ Ник не может быть пустым."); return
    await state.update_data(nick=nick); await state.clear()
    profile=data["profile"]
    preview=f"📋 <b>ПРЕДПРОСМОТР</b>\n\n👤 {html.escape(nick)}\n🆔 <code>{data['uid']}</code>\n📱 <code>{data['telegram_id']}</code>\n🏰 {html.escape(profile.get('clanBasicInfo',{}).get('clanName') or '—')}\n🌍 {html.escape(str(profile.get('basicInfo',{}).get('region') or '—'))}\n\nДобавить игрока?"
    pending_publish[message.from_user.id]=None
    # Reuse pending_lifetime dictionary only for compact confirmation storage.
    pending_lifetime_activity[message.from_user.id]={"kind":"add_player","data":data}
    await message.answer(preview,reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Добавить",callback_data="addplayer_confirm"),InlineKeyboardButton(text="❌ Отмена",callback_data="addplayer_cancel")]]))

@dp.callback_query(F.data == "addplayer_confirm")
async def addplayer_confirm(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    pending=pending_lifetime_activity.pop(callback.from_user.id,None)
    if not pending or pending.get("kind")!="add_player": await callback.answer("Данные устарели",show_alert=True); return
    d=pending["data"]
    try:
        db.add_or_update_player(d["uid"],d["nick"],int(d["telegram_id"]),None,d["profile"]); db.log("player_added",callback.from_user.id,json.dumps({"uid":d["uid"]},ensure_ascii=False))
        await callback.message.edit_text(f"✅ Игрок <b>{html.escape(d['nick'])}</b> добавлен.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Добавлен")
    except Exception as e: await callback.answer(str(e),show_alert=True)

@dp.callback_query(F.data == "addplayer_cancel")
async def addplayer_cancel(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): return
    pending_lifetime_activity.pop(callback.from_user.id,None); await callback.message.edit_text("❌ Добавление отменено.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Отменено")

@dp.callback_query(F.data.startswith("reward_award_"))
async def callback_reward_award(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    try: rid=int(callback.data[len("reward_award_"):])
    except: await callback.answer("Некорректная награда",show_alert=True); return
    db.mark_reward_awarded(rid,callback.from_user.id); db.log("reward_awarded",callback.from_user.id,json.dumps({"reward_id":rid},ensure_ascii=False))
    await callback.answer("Награда отмечена как выданная")
    await callback_menu_rewards(callback)

@dp.callback_query(F.data == "publish_delay")
async def callback_publish_delay(callback:CallbackQuery):
    pending_publish.pop(callback.from_user.id,None); await callback.message.edit_text("⏰ Публикация отложена. Её можно открыть снова через 📢 Опубликовать.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Отложено")

@dp.callback_query(F.data == "publish_cancel")
async def callback_publish_cancel(callback:CallbackQuery):
    pending_publish.pop(callback.from_user.id,None); await callback.message.edit_text("❌ Публикация отменена.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Отменено")

@dp.callback_query(F.data.startswith("publish_confirm_"))
async def callback_publish_confirm(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    week_start=callback.data[len("publish_confirm_"):]; week=db.get_week(week_start)
    if not week: await callback.answer("Неделя не найдена",show_alert=True); return
    if int(week["published"]): await callback.answer("Уже опубликовано",show_alert=True); return
    db.confirm_publish(week_start); pending_publish.pop(callback.from_user.id,None); db.log("publish_confirmed",callback.from_user.id,json.dumps({"week_start":week_start},ensure_ascii=False))
    try:
        now=datetime.now(ZoneInfo(TIMEZONE)); publish_at=now.replace(hour=PUBLISH_HOUR,minute=PUBLISH_MINUTE,second=0,microsecond=0)
        if now >= publish_at and week["week_end"] < now.date().isoformat():
            await publish_week(week_start)
            await callback.message.edit_text(f"✅ <b>ПУБЛИКАЦИЯ ПОДТВЕРЖДЕНА И ВЫПОЛНЕНА</b>\n\n📅 {week_label(week_start,week['week_end'])}",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Опубликовано"); return
    except Exception as e:
        logger.exception("Отложенная публикация не выполнена")
        await callback.answer(f"Подтверждено, но публикация не выполнена: {e}",show_alert=True); return
    await callback.message.edit_text(f"✅ <b>ПУБЛИКАЦИЯ ПОДТВЕРЖДЕНА</b>\n\n📅 {week_label(week_start,week['week_end'])}\n\nВ понедельник в заданное время бот опубликует результаты.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Подтверждено")

async def send_publish_warning(week_start: str):
    db.mark_publish_requested(week_start)
    for admin_id in ADMIN_IDS:
        try:
            await show_publish_preview(await bot.send_message(admin_id,"📢 Готовлю предпросмотр…"),week_start,admin_id)
        except Exception as e:
            logger.exception("Не удалось отправить предупреждение админу %s: %s",admin_id,e)
            db.log("publish_warning_error",None,json.dumps({"admin_id":admin_id,"error":str(e)},ensure_ascii=False))

@dp.callback_query(F.data == "menu_rules")
async def callback_menu_rules(callback: CallbackQuery):
    await callback.message.edit_text(RULES_TEXT, reply_markup=back_keyboard())
    await callback.answer()

@dp.callback_query(F.data == "menu_coins")
async def callback_menu_coins(callback: CallbackQuery):
    balance=db.get_coin_balance(callback.from_user.id); refs=db.get_referral_stats(callback.from_user.id)
    await callback.message.edit_text(f"🪙 <b>КОИНЫ</b>\n\nБаланс: <b>{balance}</b>\n👥 Приглашено: <b>{refs}</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔗 Моя ссылка",callback_data="menu_ref")],[InlineKeyboardButton(text="🛒 Магазин",callback_data="menu_shop")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_main")]]))
    await callback.answer()

@dp.callback_query(F.data == "menu_ref")
async def callback_menu_ref(callback: CallbackQuery):
    me=await bot.get_me(); link=f"https://t.me/{me.username}?start=ref_{callback.from_user.id}"
    await callback.message.edit_text(f"🔗 <b>ТВОЯ РЕФЕРАЛЬНАЯ ССЫЛКА</b>\n\n<code>{link}</code>\n\n🎁 +{REFERRAL_COINS_PER_INVITE} 🪙 за каждого нового участника после его успешной регистрации.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🛒 Магазин",callback_data="menu_shop")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_main")]]))
    await callback.answer()

@dp.callback_query(F.data == "menu_shop")
async def callback_menu_shop(callback: CallbackQuery):
    await callback.message.edit_text("🛒 <b>МАГАЗИН</b>\n\nВыбери обмен:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"💎 {DIAMOND_EXCHANGE_COINS} 🪙 → {DIAMOND_EXCHANGE_AMOUNT} 💎",callback_data="shop_diamonds")],[InlineKeyboardButton(text=f"🔓 Разбан → {UNBAN_EXCHANGE_COINS} 🪙",callback_data="shop_unban")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_coins")]]))
    await callback.answer()

@dp.callback_query(F.data == "menu_summon")
async def callback_menu_summon(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("Только администрация.",show_alert=True); return
    if callback.message.chat.type not in ("group","supergroup"): await callback.answer("Открой админ-панель в группе.",show_alert=True); return
    # Reuse the same safe summon implementation.
    await callback.answer("Используй /summon в группе — так бот сможет отметить участников.",show_alert=True)

@dp.callback_query(F.data == "menu_moderation")
async def callback_menu_moderation(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("Только администрация.",show_alert=True); return
    await callback.message.edit_text("🛡 <b>МОДЕРАЦИЯ</b>\n\nОтветь на сообщение участника:\n/warn причина — предупреждение\n/warnings — история предупреждений\n/mute — ограничение\n/ban причина — бан\n/unban — снять бан\n/kick — исключить", reply_markup=admin_keyboard(message.from_user.id))
    await callback.answer()

@dp.callback_query(F.data == "menu_main")
async def callback_menu_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    pending_lifetime_activity.pop(callback.from_user.id, None)
    pending_weekly_activity.pop(callback.from_user.id, None)
    await callback.message.edit_text(
        build_admin_panel(),
        reply_markup=panel_keyboard(callback.from_user.id)
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_profile")
async def callback_menu_profile(callback: CallbackQuery):
    player = db.get_player_by_telegram(callback.from_user.id)

    if not player:
        await callback.message.edit_text(
            "❌ Ты не зарегистрирован.\n\n"
            "Используй:\n<code>/register UID</code>",
            reply_markup=back_keyboard()
        )
        await callback.answer()
        return

    await send_player_profile(callback.message.chat.id, player["player_id"], callback.message)
    await callback.answer()


@dp.callback_query(F.data == "menu_stats")
async def callback_menu_stats(callback: CallbackQuery):
    await callback.message.edit_text(build_stats_text(), reply_markup=back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "menu_top")
async def callback_menu_top(callback: CallbackQuery):
    latest = get_current_week_record()

    if not latest:
        await callback.message.edit_text("📭 Статистика пустая.", reply_markup=back_keyboard())
        await callback.answer()
        return

    players = db.get_week_players(latest["week_start"])
    if not players:
        await callback.message.edit_text("📭 Нет данных за эту неделю.", reply_markup=back_keyboard())
        await callback.answer()
        return

    lines = [
        "🏆 <b>ТОП АКТИВНОСТИ</b>",
        "",
        f"📅 {week_label(latest['week_start'], latest['week_end'])}",
        ""
    ]

    for index, player in enumerate(players[:20], start=1):
        rank = get_rank(player["activity"])
        lines.append(
            f"{get_medal(index)} <b>{html.escape(player['nick'])}</b>\n"
            f"   🔥 {format_number(player['activity'])} | 🎖 {rank}"
        )

    if len(players) > 20:
        lines.append(f"\n... и ещё {len(players) - 20} участников")

    await callback.message.edit_text("\n".join(lines), reply_markup=back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "menu_low")
async def callback_menu_low(callback: CallbackQuery):
    latest = get_current_week_record()

    if not latest:
        await callback.message.edit_text("📭 Статистика ещё не загружена.", reply_markup=back_keyboard())
        await callback.answer()
        return

    players = db.get_low_activity_players(latest["week_start"], 100, LOW_ACTIVITY_LIMIT)

    lines = [
        "🔴 <b>НИЗКАЯ АКТИВНОСТЬ</b>",
        "",
        week_label(latest["week_start"], latest["week_end"]),
        "",
        f"Порог: <b>{LOW_ACTIVITY_LIMIT}</b>",
        ""
    ]

    if not players:
        lines.append("🎉 Игроков с низкой активностью нет!")
    else:
        for index, player in enumerate(players, start=1):
            lines.append(f"{index}. <b>{html.escape(player['nick'])}</b> — {format_number(player['activity'])}")

    await callback.message.edit_text("\n".join(lines), reply_markup=back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "menu_history")
async def callback_menu_history(callback: CallbackQuery):
    await send_history(callback)


@dp.callback_query(F.data == "menu_ff")
async def callback_menu_ff(callback: CallbackQuery):
    await callback.message.edit_text(
        "🎮 <b>ПРОВЕРКА FREE FIRE</b>\n\n"
        "Отправь UID командой:\n"
        "<code>/ff UID</code>\n\n"
        "Например:\n"
        "<code>/ff 1429409544</code>",
        reply_markup=back_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_register")
async def callback_menu_register(callback: CallbackQuery):
    await callback.message.edit_text(
        "📝 <b>РЕГИСТРАЦИЯ</b>\n\n"
        "Отправь свой UID:\n"
        "<code>/register UID</code> или <code>/reg UID</code>\n\n"
        "Например:\n"
        "<code>/register 1429409544</code>\n\n"
        "⚠️ Регистрация только для членов гильдии.",
        reply_markup=back_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_week")
async def callback_menu_week(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    current,_=get_default_week(); previous=current-timedelta(days=7)
    kb=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📅 Текущая: {current.strftime('%d.%m.%Y')}",callback_data=f"week_select_{current.isoformat()}")],
        [InlineKeyboardButton(text=f"📅 Предыдущая: {previous.strftime('%d.%m.%Y')}",callback_data=f"week_select_{previous.isoformat()}")],
        [InlineKeyboardButton(text="✏️ Ввести дату",callback_data="week_enter_date")],
        [InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_main")]
    ])
    await state.clear(); await callback.message.edit_text("📆 <b>ВЫБОР НЕДЕЛИ</b>\n\nВыбери неделю или введи понедельник вручную.",reply_markup=kb); await callback.answer()

@dp.callback_query(F.data.startswith("week_select_"))
async def callback_week_select(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    try: monday=date.fromisoformat(callback.data[len("week_select_"):])
    except: await callback.answer("Неверная дата",show_alert=True); return
    if monday.weekday()!=0: await callback.answer("Дата должна быть понедельником",show_alert=True); return
    selected_weeks[callback.from_user.id]=monday; sunday=monday+timedelta(days=6)
    await callback.message.edit_text(f"✅ Неделя выбрана:\n\n<b>{week_label(monday.isoformat(),sunday.isoformat())}</b>\n\nТеперь импорт и ручная активность будут работать для этой недели.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer("Неделя выбрана")

@dp.callback_query(F.data == "week_enter_date")
async def callback_week_enter_date(callback:CallbackQuery,state:FSMContext):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    await state.set_state(WeekSelectStates.waiting_date); await callback.message.edit_text("✏️ Введи дату понедельника в формате <code>YYYY-MM-DD</code>:",reply_markup=back_keyboard()); await callback.answer()

@dp.message(WeekSelectStates.waiting_date)
async def receive_week_date(message:Message,state:FSMContext):
    if not is_admin(message.from_user.id): await state.clear(); return
    try: monday=date.fromisoformat((message.text or '').strip())
    except: await message.answer("❌ Неверный формат. Пример: <code>2026-08-17</code>"); return
    if monday.weekday()!=0: await message.answer("❌ Дата должна быть понедельником."); return
    selected_weeks[message.from_user.id]=monday; await state.clear(); sunday=monday+timedelta(days=6); await message.answer(f"✅ Неделя выбрана: <b>{week_label(monday.isoformat(),sunday.isoformat())}</b>",reply_markup=admin_keyboard(message.from_user.id))


@dp.callback_query(F.data == "menu_import")
async def callback_menu_import(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return

    await callback.message.edit_text(
        "📥 <b>ИМПОРТ АКТИВНОСТИ</b>\n\n"
        "Можно выбрать неделю:\n"
        "<code>/week YYYY-MM-DD</code>\n\n"
        "Затем отправить таблицу активности.\n\n"
        "Для ручного изменения используй:\n"
        "<code>/activity UID +12000</code>",
        reply_markup=back_keyboard()
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_activity_help")
async def callback_activity_help(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    start_date,_=get_selected_week(callback.from_user.id); rows=db.get_all_players()
    buttons=[]
    for p in rows:
        wp=db.get_week_player(start_date.isoformat(),p["player_id"]); value=int(wp["activity"]) if wp else 0
        buttons.append([InlineKeyboardButton(text=f"👤 {p['nick'][:24]} — {format_number(value)}",callback_data=f"weekly_player_{p['player_id']}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_admin")]); await state.clear(); await callback.message.edit_text(f"🔥 <b>УСТАНОВИТЬ АКТИВНОСТЬ</b>\n\n📅 {week_label(start_date.isoformat(),(start_date+timedelta(days=6)).isoformat())}\n\nВыбери игрока:",reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)); await callback.answer()

@dp.callback_query(F.data.startswith("weekly_player_"))
async def callback_weekly_player(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    uid=callback.data[len("weekly_player_"):]; p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден",show_alert=True); return
    start_date,_=get_selected_week(callback.from_user.id); row=db.get_week_player(start_date.isoformat(),uid); current=int(row["activity"]) if row else 0
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="➕ Добавить",callback_data=f"weekly_add_{uid}"),InlineKeyboardButton(text="➖ Вычесть",callback_data=f"weekly_sub_{uid}")],[InlineKeyboardButton(text="🎯 Установить",callback_data=f"weekly_set_{uid}")],[InlineKeyboardButton(text="⬅️ К игрокам",callback_data="menu_activity_help")]])
    await callback.message.edit_text(f"👤 <b>{html.escape(p['nick'])}</b>\n🆔 <code>{uid}</code>\n🔥 Текущая активность: <b>{format_number(current)}</b>\n\nВыбери действие:",reply_markup=kb); await callback.answer()

async def start_weekly_edit(callback:CallbackQuery,state:FSMContext,uid:str,mode:str):
    p=db.get_player(uid)
    if not p: await callback.answer("Игрок не найден",show_alert=True); return
    start_date,_=get_selected_week(callback.from_user.id); row=db.get_week_player(start_date.isoformat(),uid); current=int(row["activity"]) if row else 0
    await state.set_state(WeeklyActivityStates.waiting_value); await state.update_data(player_id=uid,mode=mode,week_start=start_date.isoformat())
    prompt={"add":"➕ Введи количество для добавления","sub":"➖ Введи количество для вычитания","set":"🎯 Введи конечную активность"}[mode]
    await callback.message.edit_text(f"👤 <b>{html.escape(p['nick'])}</b>\n🔥 Сейчас: <b>{format_number(current)}</b>\n\n{prompt}:\n\nОтправь целое число.",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена",callback_data=f"weekly_player_{uid}")]])); await callback.answer()

@dp.callback_query(F.data.startswith("weekly_add_"))
async def callback_weekly_add(callback:CallbackQuery,state:FSMContext):
    if not is_admin(callback.from_user.id): return
    await start_weekly_edit(callback,state,callback.data[len("weekly_add_"):],"add")

@dp.callback_query(F.data.startswith("weekly_sub_"))
async def callback_weekly_sub(callback:CallbackQuery,state:FSMContext):
    if not is_admin(callback.from_user.id): return
    await start_weekly_edit(callback,state,callback.data[len("weekly_sub_"):],"sub")

@dp.callback_query(F.data.startswith("weekly_set_"))
async def callback_weekly_set(callback:CallbackQuery,state:FSMContext):
    if not is_admin(callback.from_user.id): return
    await start_weekly_edit(callback,state,callback.data[len("weekly_set_"):],"set")

@dp.message(WeeklyActivityStates.waiting_value)
async def receive_weekly_value(message:Message,state:FSMContext):
    if not is_admin(message.from_user.id): await state.clear(); return
    raw=(message.text or '').strip().replace(' ','')
    if not raw.isdigit(): await message.answer("❌ Введи только неотрицательное целое число."); return
    value=int(raw); data=await state.get_data(); uid=data.get('player_id'); mode=data.get('mode'); week_start=data.get('week_start'); p=db.get_player(uid)
    if not p or mode not in {'add','sub','set'}: await state.clear(); await message.answer("❌ Сценарий устарел.",reply_markup=admin_keyboard(message.from_user.id)); return
    row=db.get_week_player(week_start,uid); old=int(row['activity']) if row else 0; new=value if mode=='set' else old+(value if mode=='add' else -value)
    if new<0: await message.answer("❌ Активность не может быть отрицательной."); return
    pending_weekly_activity[message.from_user.id]={"uid":uid,"week_start":week_start,"old":old,"new":new,"delta":new-old}
    await state.clear(); await message.answer(f"📋 <b>ПОДТВЕРЖДЕНИЕ</b>\n\n👤 {html.escape(p['nick'])}\n🔥 Было: <b>{format_number(old)}</b>\n🔥 Новое: <b>{format_number(new)}</b>\n📊 Изменение: <b>{'+' if new-old>=0 else ''}{format_number(new-old)}</b>",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Подтвердить",callback_data="weekly_confirm"),InlineKeyboardButton(text="❌ Отмена",callback_data="weekly_cancel")]]))

@dp.callback_query(F.data == "weekly_confirm")
async def callback_weekly_confirm(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): return
    pending=pending_weekly_activity.pop(callback.from_user.id,None)
    if not pending: await callback.answer("Данные устарели",show_alert=True); return
    start=pending['week_start']; end=(date.fromisoformat(start)+timedelta(days=6)).isoformat()
    try: db.set_week_activity(start,end,pending['uid'],pending['new']); db.log('manual_activity_panel',callback.from_user.id,json.dumps(pending,ensure_ascii=False))
    except Exception as e: await callback.answer(str(e),show_alert=True); return
    p=db.get_player(pending['uid']); await callback.message.edit_text(f"✅ <b>АКТИВНОСТЬ ИЗМЕНЕНА</b>\n\n👤 {html.escape(p['nick'])}\n🔥 {format_number(pending['old'])} → <b>{format_number(pending['new'])}</b>\n📈 За всё время: <b>{format_number(int(p['total_activity']))}</b>",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer('Сохранено')

@dp.callback_query(F.data == "weekly_cancel")
async def callback_weekly_cancel(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): return
    pending_weekly_activity.pop(callback.from_user.id,None); await callback.message.edit_text("❌ Изменение активности отменено.",reply_markup=admin_keyboard(message.from_user.id)); await callback.answer('Отменено')


@dp.callback_query(F.data == "menu_publish")
async def callback_menu_publish(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return
    if not GUILD_CHAT_ID:
        await callback.message.edit_text("❌ GUILD_CHAT_ID не установлен.", reply_markup=back_keyboard())
        await callback.answer(); return
    today=datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
    weeks=db.get_unpublished_completed_weeks(today)
    if not weeks:
        await callback.message.edit_text("📭 <b>НЕТ ЗАВЕРШЁННЫХ НЕДЕЛЬ</b>",reply_markup=back_keyboard()); await callback.answer(); return
    await show_publish_preview(callback,weeks[0]["week_start"],callback.from_user.id)


# ----- АДМИН-ПАНЕЛЬ -----

@dp.callback_query(F.data == "menu_admin")
async def callback_menu_admin(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return

    await callback.message.edit_text(
        "👑 <b>АДМИН-ПАНЕЛЬ</b>\n\n"
        "Управление гильдией:",
        reply_markup=admin_keyboard(callback.from_user.id)
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_adduser")
async def callback_menu_adduser(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await state.clear(); await state.set_state(AddPlayerStates.waiting_uid)
    await callback.message.edit_text("➕ <b>ДОБАВИТЬ ИГРОКА</b>\n\nВведите Free Fire UID:", reply_markup=back_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "menu_removeuser")
async def callback_menu_removeuser(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await show_admin_player_picker(callback, "remove", 0)


@dp.callback_query(F.data == "menu_unbind")
async def callback_menu_unbind(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await show_admin_player_picker(callback, "unbind", 0)


@dp.callback_query(F.data == "menu_refresh")
async def callback_menu_refresh(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.", show_alert=True); return
    buttons=[[InlineKeyboardButton(text="👥 Обновить всех", callback_data="refresh_all")]]
    for p in db.get_all_players(): buttons.append([InlineKeyboardButton(text=f"🔄 {p['nick'][:30]}", callback_data=f"refresh_player_{p['player_id']}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_admin")])
    await callback.message.edit_text("🔄 <b>ОБНОВИТЬ ПРОФИЛЬ</b>\n\nВыбери игрока или обнови всех:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data == "menu_full_stats")
async def callback_menu_full_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return

    text = build_stats_text("current")
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📅 Текущая",callback_data="fullstats_current"),InlineKeyboardButton(text="📚 История",callback_data="fullstats_history"),InlineKeyboardButton(text="📊 Всё время",callback_data="fullstats_all")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_admin")]])
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


@dp.callback_query(F.data.startswith("fullstats_"))
async def callback_fullstats_mode(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    mode=callback.data[len("fullstats_"):]; text=build_stats_text("current" if mode=="current" else ("history" if mode=="history" else "all"))
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📅 Текущая",callback_data="fullstats_current"),InlineKeyboardButton(text="📚 История",callback_data="fullstats_history"),InlineKeyboardButton(text="📊 Всё время",callback_data="fullstats_all")],[InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_admin")]])
    await callback.message.edit_text(text,reply_markup=markup); await callback.answer()

@dp.callback_query(F.data == "menu_rewards")
async def callback_menu_rewards(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return
    latest = get_current_week_record()
    if not latest:
        await callback.message.edit_text("📭 Недель пока нет.", reply_markup=admin_keyboard(message.from_user.id))
        await callback.answer()
        return
    rewards = db.calculate_rewards(latest["week_start"])
    lines = [
        "🎁 <b>НАГРАДЫ</b>", "",
        f"📅 {week_label(latest['week_start'], latest['week_end'])}", ""
    ]
    if not rewards:
        lines.append("🏆 Заслуживших награды пока нет.")
    buttons=[]
    if not rewards:
        lines.append("🏆 Заслуживших награды пока нет.")
    else:
        for reward in rewards:
            label = "💎 2600 — месячный ваучер" if reward["reward_type"] == "monthly" else "💎 450 — недельный ваучер"
            status = "✅ Выдано" if reward["status"] == "awarded" else ("❌ Отменено" if reward["status"] == "cancelled" else "⏳ Не выдано")
            lines.append(f"{label}\n• <b>{html.escape(reward['nick'] or reward['player_id'])}</b> — {format_number(reward['actual_activity'])}\n  {status}")
            if reward["status"] not in ("awarded","cancelled"):
                buttons.append([InlineKeyboardButton(text=f"✅ Выдано: {reward['nick'] or reward['player_id']}",callback_data=f"reward_award_{reward['reward_id']}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_admin")])
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


async def render_logs(target, page=0):
    limit=10; rows=db.get_logs(limit, page*limit); total=len(db.get_logs(100000,0)); total_pages=max(1,(total+limit-1)//limit); page=max(0,min(page,total_pages-1)); rows=db.get_logs(limit,page*limit)
    lines=["📋 <b>ПОСЛЕДНИЕ СОБЫТИЯ</b>","",f"Страница <b>{page+1}/{total_pages}</b>",""]
    if not rows: lines.append("📭 Лог пуст.")
    for r in rows:
        details=f" — {html.escape(r['details'] or '')}" if r['details'] else ''
        lines.append(f"<code>{r['created_at']}</code> · <b>{html.escape(r['action'])}</b>{details}")
    nav=[]
    if page: nav.append(InlineKeyboardButton(text="⬅️",callback_data=f"logs_page_{page-1}"))
    if page<total_pages-1: nav.append(InlineKeyboardButton(text="➡️",callback_data=f"logs_page_{page+1}"))
    kb=[]
    if nav: kb.append(nav)
    kb.append([InlineKeyboardButton(text="🔄 Обновить",callback_data=f"logs_page_{page}"),InlineKeyboardButton(text="⬅️ Назад",callback_data="menu_admin")])
    markup=InlineKeyboardMarkup(inline_keyboard=kb)
    if isinstance(target,CallbackQuery): await target.message.edit_text("\n".join(lines),reply_markup=markup); await target.answer()
    else: await target.answer("\n".join(lines),reply_markup=markup)

@dp.callback_query(F.data == "menu_logs")
async def callback_menu_logs(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    await render_logs(callback,0)

@dp.callback_query(F.data.startswith("logs_page_"))
async def callback_logs_page(callback:CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("🔒 Только для администратора.",show_alert=True); return
    await render_logs(callback,int(callback.data[len("logs_page_"):]))


@dp.callback_query(F.data == "menu_lifetime_activity")
async def callback_menu_lifetime_activity(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return

    await state.clear()
    pending_lifetime_activity.pop(callback.from_user.id, None)
    players = db.get_all_players()
    if not players:
        await callback.message.edit_text("📭 Игроков пока нет.", reply_markup=admin_keyboard(message.from_user.id))
        await callback.answer()
        return

    lines = [
        "📈 <b>ОБЩЕЕ КОЛИЧЕСТВО ОЧКОВ</b>",
        "",
        "Выбери игрока. Это значение хранится отдельно от активности конкретной недели.",
        ""
    ]
    buttons = []
    for player in players:
        buttons.append([
            InlineKeyboardButton(
                text=f"👤 {player['nick']} — {format_number(int(player['total_activity'] or 0))}",
                callback_data=f"lifetime_player_{player['player_id']}"
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_admin")])
    await callback.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data.startswith("lifetime_player_"))
async def callback_lifetime_player(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True)
        return
    player_id = callback.data[len("lifetime_player_"):]
    player = db.get_player(player_id)
    if not player:
        await callback.answer("Игрок не найден.", show_alert=True)
        return

    await state.clear()
    pending_lifetime_activity.pop(callback.from_user.id, None)
    current = int(player["total_activity"] or 0)
    text = (
        "📈 <b>ОБЩИЕ ОЧКИ ЗА ВСЁ ВРЕМЯ</b>\n\n"
        f"👤 <b>{html.escape(player['nick'])}</b>\n"
        f"🆔 UID: <code>{player_id}</code>\n"
        f"🔥 Сейчас: <b>{format_number(current)}</b>\n\n"
        "Выбери действие. Изменение этого числа <b>не меняет недельную активность</b>."
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Добавить", callback_data=f"lifetime_add_{player_id}"),
            InlineKeyboardButton(text="➖ Вычесть", callback_data=f"lifetime_sub_{player_id}")
        ],
        [InlineKeyboardButton(text="🎯 Установить", callback_data=f"lifetime_set_{player_id}")],
        [InlineKeyboardButton(text="⬅️ К игрокам", callback_data="menu_lifetime_activity")]
    ])
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


async def start_lifetime_edit(callback: CallbackQuery, state: FSMContext, player_id: str, mode: str):
    player = db.get_player(player_id)
    if not player:
        await callback.answer("Игрок не найден.", show_alert=True)
        return
    await state.set_state(LifetimeActivityStates.waiting_value)
    await state.update_data(player_id=player_id, mode=mode)
    current = int(player["total_activity"] or 0)
    prompts = {
        "add": "➕ Введи количество очков для добавления:",
        "sub": "➖ Введи количество очков для вычитания:",
        "set": "🎯 Введи новое общее количество очков:"
    }
    await callback.message.edit_text(
        f"👤 <b>{html.escape(player['nick'])}</b>\n"
        f"🔥 Сейчас: <b>{format_number(current)}</b>\n\n"
        f"{prompts[mode]}\n\n"
        "Отправь только целое неотрицательное число.\n"
        "❌ Отмена — кнопкой ниже.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"lifetime_player_{player_id}")]
        ])
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("lifetime_add_"))
async def callback_lifetime_add(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await start_lifetime_edit(callback, state, callback.data[len("lifetime_add_"):], "add")


@dp.callback_query(F.data.startswith("lifetime_sub_"))
async def callback_lifetime_sub(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await start_lifetime_edit(callback, state, callback.data[len("lifetime_sub_"):], "sub")


@dp.callback_query(F.data.startswith("lifetime_set_"))
async def callback_lifetime_set(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True); return
    await start_lifetime_edit(callback, state, callback.data[len("lifetime_set_"):], "set")


@dp.message(LifetimeActivityStates.waiting_value)
async def receive_lifetime_activity_value(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip().replace(" ", "")
    if not raw.isdigit():
        await message.answer("❌ Введи только целое неотрицательное число.")
        return
    value = int(raw)
    data = await state.get_data()
    player_id = data.get("player_id")
    mode = data.get("mode")
    player = db.get_player(player_id)
    if not player or mode not in {"add", "sub", "set"}:
        await state.clear()
        await message.answer("❌ Сценарий редактирования устарел. Открой панель заново.", reply_markup=admin_keyboard(message.from_user.id))
        return
    old_value = int(player["total_activity"] or 0)
    new_value = value if mode == "set" else old_value + (value if mode == "add" else -value)
    if new_value < 0:
        await message.answer("❌ Общее количество очков не может быть отрицательным.")
        return
    pending_lifetime_activity[message.from_user.id] = {
        "player_id": player_id,
        "mode": mode,
        "old": old_value,
        "value": value,
        "new": new_value,
    }
    await message.answer(
        "📋 <b>ПОДТВЕРЖДЕНИЕ</b>\n\n"
        f"👤 {html.escape(player['nick'])}\n"
        f"🔥 Было: <b>{format_number(old_value)}</b>\n"
        f"🔥 Новое: <b>{format_number(new_value)}</b>\n"
        f"📊 Изменение: <b>{'+' if new_value-old_value >= 0 else ''}{format_number(new_value-old_value)}</b>\n\n"
        "Изменится только показатель «за всё время». Недельная статистика останется без изменений.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить", callback_data="lifetime_confirm"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="lifetime_cancel")
            ]
        ])
    )


@dp.callback_query(F.data == "lifetime_confirm")
async def callback_lifetime_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True); return
    pending = pending_lifetime_activity.pop(callback.from_user.id, None)
    if not pending:
        await callback.answer("Данные устарели.", show_alert=True)
        await state.clear()
        return
    try:
        result = db.set_total_activity(pending["player_id"], pending["new"])
        db.log("lifetime_activity_changed", callback.from_user.id, json.dumps({"player_id": pending["player_id"], "old": result["old_total"], "new": result["new_total"]}, ensure_ascii=False))
    except Exception as e:
        await callback.answer(str(e), show_alert=True)
        return
    await state.clear()
    player = db.get_player(pending["player_id"])
    await callback.message.edit_text(
        "✅ <b>ОБЩИЕ ОЧКИ ИЗМЕНЕНЫ</b>\n\n"
        f"👤 {html.escape(player['nick'])}\n"
        f"🔥 Было: <b>{format_number(result['old_total'])}</b>\n"
        f"🔥 Стало: <b>{format_number(result['new_total'])}</b>\n"
        f"📊 Изменение: <b>{'+' if result['delta'] >= 0 else ''}{format_number(result['delta'])}</b>\n\n"
        "📅 Недельная активность не изменена.",
        reply_markup=admin_keyboard(callback.from_user.id)
    )
    await callback.answer("Сохранено")


@dp.callback_query(F.data == "lifetime_cancel")
async def callback_lifetime_cancel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("🔒 Только для администратора.", show_alert=True); return
    pending_lifetime_activity.pop(callback.from_user.id, None)
    await state.clear()
    await callback.message.edit_text("❌ Изменение отменено.", reply_markup=admin_keyboard(message.from_user.id))
    await callback.answer("Отменено")


@dp.callback_query(F.data.startswith("users_page_"))
async def callback_users_page(callback: CallbackQuery):
    try:
        page = int(callback.data.split("_")[-1])
    except ValueError:
        await callback.answer("Ошибка страницы.", show_alert=True)
        return

    await show_users_page(callback, page)


@dp.callback_query(F.data.startswith("player_"))
async def callback_player(callback: CallbackQuery):
    player_id = callback.data[len("player_"):]
    await send_player_profile(callback.message.chat.id, player_id, callback.message)
    await callback.answer()


# =========================================================
# ACTIVITY IMPORT (текстовые сообщения)
# =========================================================

def build_preview(entries: list[ActivityEntry], start: date, end: date):
    sorted_entries = sorted(entries, key=lambda x: x.activity, reverse=True)
    total = total_activity(entries)
    low_count = sum(1 for entry in entries if entry.activity < LOW_ACTIVITY_LIMIT)

    lines = [
        "📋 <b>ПРЕДПРОСМОТР</b>",
        "",
        f"📅 <b>{start.strftime('%d.%m.%Y')} — {end.strftime('%d.%m.%Y')}</b>",
        "",
        f"👥 Игроков: <b>{len(entries)}</b>",
        f"🔥 Всего: <b>{format_number(total)}</b>",
        f"🔴 Низкая активность: <b>{low_count}</b>",
        "",
        "🏆 <b>TOP 10</b>",
        ""
    ]

    for index, entry in enumerate(sorted_entries[:10], start=1):
        status, _ = get_status(entry.activity)
        lines.append(
            f"{get_medal(index)} <b>{html.escape(entry.nick)}</b> — {format_number(entry.activity)} {status}"
        )

    lines.extend([
        "",
        "⚠️ Проверь данные.",
        "",
        "После подтверждения они будут сохранены."
    ])

    return "\n".join(lines)


def looks_like_activity_data(text: str) -> bool:
    text = text.strip()
    if not text:
        return False
    if text.startswith("/"):
        return False

    lower = text.lower()
    activity_words = ("активность", "activity", "free fire", "freefire", "ник", "id")

    if any(word in lower for word in activity_words):
        return True

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) >= 2:
        numeric_lines = sum(1 for line in lines if sum(1 for c in line if c.isdigit()) >= 2)
        if numeric_lines >= 2:
            return True

    return False



# =========================================================
# COMMUNITY / IRIS-LIKE FEATURES
# =========================================================

RULES_TEXT = """📜 <b>ПРАВИЛА ГИЛЬДИИ</b>

🚨 <b>ПРАВИЛА «ШЛЮХ НАДЗОР»</b>

1. 🤝 <b>Уважение</b>
Уважительно относимся к участникам.
Шутки разрешены, но если человек просит остановиться — останавливаемся.

2. 🚫 <b>Никакой политики и национальной/религиозной вражды</b>
Мы здесь играть, а не выяснять, кто лучше.
Оскорбления по национальности, религии или политические срачи → предупреждение / кик в зависимости от ситуации.

3. 🎤 <b>Будь частью команды</b>
По возможности играем с микрофоном и общаемся.
Постоянно сидеть молча и никогда не играть с другими участниками — не наша философия.

4. 🎮 <b>Участие в жизни гильдии</b>
КВ, тренировки, совместные игры, мероприятия и розыгрыши — желательно участвовать.

5. 💤 <b>AFK</b>
Уходишь надолго — предупреди руководство.
Если человек пропал без предупреждения, руководство может убрать его из состава.

6. 💎 <b>Награды</b>
Награды получают участники, которые выполнили условия активности.
Попрошайничество запрещено.

7. 👑 <b>Руководство</b>
Решения по составу и организации гильдии принимает руководство.
Если не согласен — спокойно объясни свою позицию, а не устраивай конфликт.

8. 🧠 <b>Адекватность</b>
Неважно, насколько хорошо ты играешь.
Если от тебя постоянно проблемы — место в составе не гарантируется.

9. 🕵️ <b>Никакого намеренного саботажа</b>
Не мешаем КВ, тренировкам и другим участникам специально.

10. 🔥 <b>Главное правило</b>
Не будь просто цифрой в составе. Будь частью «Шлюх надзор».

⚠️ <b>За нарушение:</b>
1 предупреждение → ограничение → исключение
Тяжёлые нарушения могут привести к мгновенному исключению."""

summon_last = {}

def mention_user(user_id: int, name: str):
    return f'<a href="tg://user?id={int(user_id)}">{html.escape(name or "Участник")}</a>'

@dp.message(Command("rules"))
async def command_rules(message: Message):
    await message.answer(RULES_TEXT)

@dp.message(Command("greet"))
async def command_greet(message: Message):
    await message.answer("👋 <b>Привет!</b>\n\nПривет, ник!\nРады видеть тебя в гильдии. Не забудь вписать\n<code>/reg</code> и свой ID из игры.")

@dp.message(Command("ref", "referral"))
async def command_ref(message: Message):
    if not bot:
        return
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{message.from_user.id}"
    coins = db.get_coin_balance(message.from_user.id)
    refs = db.get_referral_stats(message.from_user.id)
    await message.answer(
        "🔗 <b>ТВОЯ РЕФЕРАЛЬНАЯ ССЫЛКА</b>\n\n"
        f"{link}\n\n"
        f"👥 Приглашено: <b>{refs}</b>\n"
        f"🪙 Баланс: <b>{coins}</b>\n\n"
        f"🎁 За каждого нового зарегистрированного участника: <b>+{REFERRAL_COINS_PER_INVITE} 🪙</b>\n"
        "Награда начисляется один раз после успешной регистрации приглашённого игрока."
    )

@dp.message(Command("coins", "coin"))
async def command_coins(message: Message):
    balance = db.get_coin_balance(message.from_user.id)
    refs = db.get_referral_stats(message.from_user.id)
    await message.answer(f"🪙 <b>КОИНЫ</b>\n\nБаланс: <b>{balance}</b>\n👥 Успешных приглашений: <b>{refs}</b>\n\n/shop — обменять коины")

@dp.message(Command("shop"))
async def command_shop(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 {DIAMOND_EXCHANGE_COINS} 🪙 → {DIAMOND_EXCHANGE_AMOUNT} 💎", callback_data="shop_diamonds")],
        [InlineKeyboardButton(text=f"🔓 Разбан → {UNBAN_EXCHANGE_COINS} 🪙", callback_data="shop_unban")]
    ])
    await message.answer("🛒 <b>МАГАЗИН</b>\n\nВыбери обмен. Обмен на алмазы создаёт заявку администрации — бот не притворяется, что сам выдал валюту Free Fire.", reply_markup=kb)

@dp.callback_query(F.data == "shop_diamonds")
async def callback_shop_diamonds(callback: CallbackQuery):
    balance=db.get_coin_balance(callback.from_user.id)
    if balance < DIAMOND_EXCHANGE_COINS:
        await callback.answer(f"Нужно {DIAMOND_EXCHANGE_COINS} 🪙, у тебя {balance}.", show_alert=True); return
    existing=[r for r in db.get_shop_requests('pending',50) if int(r['telegram_id'])==callback.from_user.id and r['request_type']=='diamonds']
    if existing:
        await callback.answer("У тебя уже есть ожидающая заявка.", show_alert=True); return
    rid=db.create_shop_request(callback.from_user.id,'diamonds',DIAMOND_EXCHANGE_COINS,DIAMOND_EXCHANGE_AMOUNT)
    db.log("diamond_exchange_request", callback.from_user.id, json.dumps({"request_id":rid,"coins":DIAMOND_EXCHANGE_COINS,"diamonds":DIAMOND_EXCHANGE_AMOUNT}, ensure_ascii=False))
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, f"💎 <b>ЗАЯВКА НА АЛМАЗЫ #{rid}</b>\n\n👤 Telegram ID: <code>{callback.from_user.id}</code>\n💎 Алмазы: <b>{DIAMOND_EXCHANGE_AMOUNT}</b>\n🪙 Стоимость: <b>{DIAMOND_EXCHANGE_COINS}</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='✅ Одобрить',callback_data=f'shop_approve_{rid}'),InlineKeyboardButton(text='❌ Отклонить',callback_data=f'shop_decline_{rid}')]]))
        except Exception: pass
    await callback.message.answer(f"📨 Заявка <b>#{rid}</b> создана. После одобрения администрации с тебя спишется {DIAMOND_EXCHANGE_COINS} 🪙 и будет выдано {DIAMOND_EXCHANGE_AMOUNT} 💎.")
    await callback.answer("Заявка создана")

@dp.callback_query(F.data == "shop_unban")
async def callback_shop_unban(callback: CallbackQuery):
    if not GUILD_CHAT_ID:
        await callback.answer("GUILD_CHAT_ID не настроен.", show_alert=True); return
    balance=db.get_coin_balance(callback.from_user.id)
    if balance < UNBAN_EXCHANGE_COINS:
        await callback.answer(f"Нужно {UNBAN_EXCHANGE_COINS} 🪙, у тебя {balance}.", show_alert=True); return
    ban = db.get_ban(GUILD_CHAT_ID, callback.from_user.id)
    if not ban:
        await callback.answer("Активного бана нет.", show_alert=True); return
    try:
        await bot.unban_chat_member(GUILD_CHAT_ID, callback.from_user.id, only_if_banned=True)
        db.spend_coins(callback.from_user.id, UNBAN_EXCHANGE_COINS, "unban_exchange")
        db.clear_ban(GUILD_CHAT_ID, callback.from_user.id)
    except ValueError as e:
        await callback.answer(str(e), show_alert=True); return
    except Exception as e:
        await callback.answer(f"Не удалось снять бан: {e}", show_alert=True); return
    db.log("unban_exchange", callback.from_user.id, None)
    await callback.message.answer("🔓 <b>Разбан выполнен.</b> Добро пожаловать обратно.")
    await callback.answer("Разбанено")

@dp.callback_query(F.data.startswith("shop_approve_"))
async def callback_shop_approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("Только администрация.",show_alert=True); return
    rid=int(callback.data.rsplit('_',1)[1])
    try: status=db.handle_shop_request(rid,callback.from_user.id,True)
    except ValueError as e: await callback.answer(str(e),show_alert=True); return
    row=db.get_shop_request(rid)
    await callback.message.edit_text(f"✅ <b>Заявка #{rid} одобрена</b>\n\n👤 <code>{row['telegram_id']}</code>\n💎 {row['reward_amount']}\n🪙 Списано: {row['coins_cost']}")
    try: await bot.send_message(row['telegram_id'],f"✅ Заявка #{rid} одобрена. {row['coins_cost']} 🪙 списано, ожидай выдачу {row['reward_amount']} 💎 администрацией.")
    except Exception: pass
    await callback.answer("Одобрено")

@dp.callback_query(F.data.startswith("shop_decline_"))
async def callback_shop_decline(callback: CallbackQuery):
    if not is_admin(callback.from_user.id): await callback.answer("Только администрация.",show_alert=True); return
    rid=int(callback.data.rsplit('_',1)[1])
    try: status=db.handle_shop_request(rid,callback.from_user.id,False)
    except ValueError as e: await callback.answer(str(e),show_alert=True); return
    row=db.get_shop_request(rid)
    await callback.message.edit_text(f"❌ <b>Заявка #{rid} отклонена</b>\n\n👤 <code>{row['telegram_id']}</code>")
    try: await bot.send_message(row['telegram_id'],f"❌ Заявка #{rid} на обмен алмазов отклонена. Коины не списаны.")
    except Exception: pass
    await callback.answer("Отклонено")

@dp.message(Command("shoprequests"))
async def command_shoprequests(message: Message):
    if not is_admin(message.from_user.id): return
    rows=db.get_shop_requests('pending',30)
    if not rows: await message.answer("📭 Ожидающих заявок нет."); return
    lines=["🛒 <b>ЗАЯВКИ</b>",""]
    for r in rows: lines.append(f"#{r['request_id']} — <code>{r['telegram_id']}</code> — {r['reward_amount']} 💎 — {r['coins_cost']} 🪙")
    await message.answer("\n".join(lines))

@dp.message(Command("summon", "call"))
async def command_summon(message: Message):
    if not is_admin(message.from_user.id): return
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("Эту команду используй в групповом чате."); return
    now = time.monotonic(); last = summon_last.get(message.chat.id, 0)
    if now - last < SUMMON_COOLDOWN_SECONDS:
        await message.answer(f"⏳ Созыв можно повторить через {int(SUMMON_COOLDOWN_SECONDS-(now-last))} сек."); return
    summon_last[message.chat.id] = now
    players = [p for p in db.get_all_players() if p["telegram_id"]]
    if not players:
        await message.answer("📭 Нет привязанных участников."); return
    chunks=[]; current="📣 <b>СОЗЫВ УЧАСТНИКОВ</b>\n\n"
    for p in players:
        item = mention_user(p["telegram_id"], p["nick"]) + " "
        if len(current)+len(item)>3800:
            chunks.append(current); current=""
        current += item
    if current.strip(): chunks.append(current)
    for chunk in chunks:
        await message.answer(chunk)

@dp.message(Command("warn"))
async def command_warn(message: Message):
    if not moderation_admin(message.from_user.id): return
    target = message.reply_to_message.from_user if message.reply_to_message else None
    parts=(message.text or "").split(maxsplit=1)
    if not target:
        await message.answer("Ответь на сообщение пользователя и напиши <code>/warn причина</code>."); return
    reason=parts[1].strip() if len(parts)>1 else "Нарушение правил"
    if target.id in ADMIN_IDS:
        await message.answer("❌ Администратора предупреждать через эту систему нельзя."); return
    count=db.add_warning(message.chat.id,target.id,message.from_user.id,reason,1)
    text=f"⚠️ <b>ПРЕДУПРЕЖДЕНИЕ</b>\n\n{mention_user(target.id,target.full_name)}\nПричина: {html.escape(reason)}\n\nПредупреждений: <b>{count}</b>"
    if count == 2:
        try:
            await bot.restrict_chat_member(message.chat.id,target.id,permissions=ChatPermissions(can_send_messages=False),until_date=datetime.now()+timedelta(hours=1))
            text += "\n🔇 Ограничение: 1 час."
        except Exception as e: text += f"\n⚠️ Не удалось выдать ограничение: {html.escape(str(e))}"
    elif count >= 3:
        try:
            await bot.ban_chat_member(message.chat.id,target.id,until_date=datetime.now()+timedelta(days=1))
            db.set_ban(message.chat.id,target.id,message.from_user.id,reason,(datetime.now()+timedelta(days=1)).isoformat())
            text += "\n🚫 Бан: 24 часа."
        except Exception as e: text += f"\n⚠️ Не удалось выдать бан: {html.escape(str(e))}"
    db.log("warn",message.from_user.id,json.dumps({"chat_id":message.chat.id,"user_id":target.id,"reason":reason,"count":count},ensure_ascii=False))
    await message.answer(text)

@dp.message(Command("mute"))
async def command_mute(message: Message):
    if not moderation_admin(message.from_user.id): return
    target=message.reply_to_message.from_user if message.reply_to_message else None
    if not target: await message.answer("Ответь на сообщение и напиши <code>/mute</code>."); return
    if target.id in ADMIN_IDS: await message.answer("❌ Нельзя ограничить администратора."); return
    try:
        await bot.restrict_chat_member(message.chat.id,target.id,permissions=ChatPermissions(can_send_messages=False),until_date=datetime.now()+timedelta(hours=1))
        await message.answer(f"🔇 {mention_user(target.id,target.full_name)} ограничен на 1 час.")
    except Exception as e: await message.answer(f"❌ Не удалось ограничить: {html.escape(str(e))}")

@dp.message(Command("warnings", "warns"))
async def command_warnings(message: Message):
    target=message.reply_to_message.from_user if message.reply_to_message else message.from_user
    rows=db.get_warnings(message.chat.id,target.id,10)
    count=db.get_warning_count(message.chat.id,target.id)
    if not rows: await message.answer(f"⚠️ {mention_user(target.id,target.full_name)} — активных предупреждений нет."); return
    lines=[f"⚠️ <b>ПРЕДУПРЕЖДЕНИЯ</b> — {mention_user(target.id,target.full_name)}",f"Всего: <b>{count}</b>",""]
    lines += [f"• {html.escape(r['reason'])}" for r in rows]
    await message.answer("\n".join(lines))

@dp.message(Command("ban"))
async def command_ban(message: Message):
    if not moderation_admin(message.from_user.id): return
    target=message.reply_to_message.from_user if message.reply_to_message else None
    if not target:
        await message.answer("Ответь на сообщение и используй <code>/ban причина</code>."); return
    if target.id in ADMIN_IDS: await message.answer("❌ Нельзя забанить администратора."); return
    parts=(message.text or "").split(maxsplit=1); reason=parts[1] if len(parts)>1 else "Нарушение правил"
    try:
        await bot.ban_chat_member(message.chat.id,target.id)
        db.set_ban(message.chat.id,target.id,message.from_user.id,reason,None)
        db.log("ban",message.from_user.id,json.dumps({"chat_id":message.chat.id,"user_id":target.id,"reason":reason},ensure_ascii=False))
        await message.answer(f"🚫 {mention_user(target.id,target.full_name)} исключён из чата.\nПричина: {html.escape(reason)}")
    except Exception as e: await message.answer(f"❌ Не удалось забанить: {html.escape(str(e))}")

@dp.message(Command("unban"))
async def command_unban(message: Message):
    if not moderation_admin(message.from_user.id): return
    target=message.reply_to_message.from_user if message.reply_to_message else None
    parts=(message.text or "").split()
    uid=int(parts[1]) if len(parts)==2 and parts[1].isdigit() else (target.id if target else 0)
    if not uid: await message.answer("Ответь на сообщение или используй <code>/unban TELEGRAM_ID</code>."); return
    try: await bot.unban_chat_member(message.chat.id,uid,only_if_banned=True)
    except Exception as e: await message.answer(f"❌ Не удалось снять бан: {html.escape(str(e))}"); return
    db.clear_ban(message.chat.id,uid); await message.answer(f"🔓 Бан снят: <code>{uid}</code>")

@dp.message(Command("kick"))
async def command_kick(message: Message):
    if not moderation_admin(message.from_user.id): return
    target=message.reply_to_message.from_user if message.reply_to_message else None
    if not target: await message.answer("Ответь на сообщение пользователя и напиши <code>/kick</code>."); return
    try:
        await bot.ban_chat_member(message.chat.id,target.id); await bot.unban_chat_member(message.chat.id,target.id,only_if_banned=True)
        await message.answer(f"👢 {mention_user(target.id,target.full_name)} исключён из чата.")
    except Exception as e: await message.answer(f"❌ Не удалось исключить: {html.escape(str(e))}")

@dp.chat_member()
async def on_chat_member_update(event: ChatMemberUpdated):
    if not WELCOME_ENABLED: return
    if event.chat.type not in ("group","supergroup"): return
    old=event.old_chat_member.status; new=event.new_chat_member.status
    if new not in ("member","restricted") or old in ("member","restricted","administrator","creator"): return
    user=event.new_chat_member.user
    if is_admin(user.id): return
    await bot.send_message(event.chat.id, f"👋 <b>Привет, {html.escape(user.full_name)}!</b>\n\nРады видеть тебя в гильдии.\nНе забудь вписать <code>/reg</code> и свой ID из игры.\n\n📜 /rules")


# =========================================================
# IRIS-STYLE COMMUNITY UTILITIES
# Без дуэлей/рулетки/кубов/РП — только полезные функции гильдии.
# =========================================================

def resolve_target_user(message: Message):
    """Resolve Telegram target from reply, @username or numeric ID."""
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user

    text = (message.text or "").strip()
    parts = text.split()
    if len(parts) < 2:
        return None

    token = parts[1].lstrip("@")
    if token.isdigit():
        class SimpleUser:
            def __init__(self, uid):
                self.id = int(uid)
                self.full_name = str(uid)
                self.username = None
        return SimpleUser(token)

    # Try registered Telegram username from the guild DB.
    try:
        row = db.get_player_by_telegram_username(token)
        if row and row["telegram_id"]:
            class SimpleUser:
                def __init__(self, uid, username=None, name=None):
                    self.id = int(uid)
                    self.username = username
                    self.full_name = name or username or str(uid)
            return SimpleUser(row["telegram_id"], token, row["nick"])
    except Exception:
        pass
    return None


async def render_who_user(message: Message, target):
    uid = int(target.id)
    player = db.get_player_by_telegram(uid)
    admin_level = get_admin_rank(uid)

    lines = [
        "👤 <b>ИНФОРМАЦИЯ О ПОЛЬЗОВАТЕЛЕ</b>",
        "",
        f"🆔 Telegram ID: <code>{uid}</code>",
    ]

    username = getattr(target, "username", None)
    if username:
        lines.append(f"🔗 Username: @{html.escape(username)}")
    if getattr(target, "full_name", None):
        lines.append(f"👤 Имя: <b>{html.escape(target.full_name)}</b>")

    if admin_level >= 2:
        lines.append(f"🛡 Ранг: <b>{rank_name(admin_level)}</b>")
    else:
        lines.append("🛡 Ранг: <b>👤 Участник</b>")

    if player:
        lines.extend([
            "",
            "🎮 <b>FREE FIRE</b>",
            f"🏷 Ник: <b>{html.escape(player['nick'])}</b>",
            f"🆔 UID: <code>{player['player_id']}</code>",
            f"🔥 За всё время: <b>{format_number(int(player['total_activity'] or 0))}</b>",
            f"📅 Недель: <b>{int(player['weeks_count'] or 0)}</b>",
        ])
    else:
        lines.extend(["", "🎮 Free Fire: <b>не зарегистрирован</b>"])

    await message.answer("\n".join(lines))


@dp.message(Command("whoami"))
async def command_whoami(message: Message):
    await render_who_user(message, message.from_user)


@dp.message(Command("who", "whois"))
async def command_who(message: Message):
    target = resolve_target_user(message)
    if not target:
        await message.answer(
            "👤 Укажи пользователя или ответь на его сообщение.\n"
            "<code>кто это @username</code>\n"
            "или просто ответь: <code>кто это</code>"
        )
        return
    await render_who_user(message, target)


@dp.message(Command("id", "userid"))
async def command_user_id(message: Message):
    target = resolve_target_user(message) or message.from_user
    await message.answer(f"🆔 Telegram ID: <code>{target.id}</code>")


@dp.message(Command("admins", "administrators", "whoadmins"))
async def command_admins_iris_alias(message: Message):
    # Keep the existing command_admins implementation as the source of truth.
    await command_admins(message)


@dp.message(Command("ping"))
async def command_ping(message: Message):
    await message.answer("🏓 <b>Понг!</b>\n🤖 Vaka на связи.")


@dp.message(Command("chatinfo"))
async def command_chatinfo(message: Message):
    try:
        chat = await bot.get_chat(message.chat.id)
        count = await bot.get_chat_member_count(message.chat.id)
        lines = [
            "🏰 <b>ИНФОРМАЦИЯ О ЧАТЕ</b>",
            "",
            f"💬 Название: <b>{html.escape(chat.title or 'Без названия')}</b>",
            f"🆔 ID: <code>{message.chat.id}</code>",
            f"👥 Участников Telegram: <b>{count}</b>",
            f"🎮 Участников гильдии в БД: <b>{db.get_players_count()}</b>",
        ]
        await message.answer("\n".join(lines))
    except Exception as e:
        await message.answer(f"❌ Не удалось получить информацию о чате: {html.escape(str(e))}")


@dp.message(Command("random"))
async def command_random(message: Message):
    parts = (message.text or "").split()
    if len(parts) not in (2, 3) or not all(p.lstrip("-").isdigit() for p in parts[1:]):
        await message.answer("🎲 Формат: <code>рандом 100</code> или <code>рандом 10 100</code>")
        return
    a = int(parts[1])
    b = int(parts[2]) if len(parts) == 3 else a
    lo, hi = (a, b) if a <= b else (b, a)
    await message.answer(f"🎲 Выпало: <b>{random.randint(lo, hi)}</b>")


@dp.message(Command("choose"))
async def command_choose(message: Message):
    raw = (message.text or "").split(maxsplit=1)
    if len(raw) < 2:
        await message.answer("🎯 Формат: <code>выбери первое или второе</code>")
        return
    options = [x.strip() for x in re.split(r"\s+или\s+", raw[1], flags=re.I) if x.strip()]
    if len(options) < 2:
        await message.answer("🎯 Раздели варианты словом <code>или</code>.")
        return
    await message.answer(f"🎯 Я выбираю: <b>{html.escape(random.choice(options))}</b>")


@dp.message(Command("yesno"))
async def command_yesno(message: Message):
    answers = ["Да ✅", "Нет ❌", "Неопределённо 🤔"]
    await message.answer(random.choice(answers))


@dp.message(F.text.regexp(r"^(вака|vaka|вака!|vaka!)$", flags=re.IGNORECASE))
async def vaka_trigger(message: Message):
    await message.answer(
        "🤖 <b>Вака на связи.</b>\n"
        "Я здесь 👋\n\n"
        "Напиши <code>команды</code>, чтобы посмотреть доступные функции."
    )



@dp.message(F.text)
async def receive_activity_or_alias(message: Message):
    text = message.text or ""
    text_lower = text.lower().strip()

    # Команды без / с аргументами. Обрабатываются только при точном первом слове.
    first = text_lower.split(maxsplit=1)[0] if text_lower else ""
    text_command_map = {
        "пред": "warn", "предупреждение": "warn", "мут": "mute", "бан": "ban",
        "разбан": "unban", "кик": "kick", "преды": "warnings", "созыв": "summon",
        "созвать": "summon", "итого": "total", "добавить": "adduser", "отвязать": "unbind",
        "удалить": "removeplayer", "обновить": "refresh", "логи": "logs", "администраторы": "admins", "админы": "admins", "админка": "adminpanel", "права": "adminpanel", "роль": "setrole", "назначить": "setrole"
    }
    if first in text_command_map and len(text_lower.split()) > 1:
        original = message.text
        message.text = "/" + original
        try:
            # Existing Command handlers parse message.text, so reuse them safely.
            fn = {
                "warn": command_warn, "mute": command_mute, "ban": command_ban, "unban": command_unban,
                "kick": command_kick, "warnings": command_warnings, "summon": command_summon, "total": command_total_activity,
                "adduser": command_adduser, "unbind": command_unbind, "removeplayer": command_removeplayer,
                "refresh": command_refresh, "logs": command_logs, "admins": command_admins,
                "setrole": command_setrole, "adminpanel": command_rank_adminpanel
            }[text_command_map[first]]
            await fn(message)
        finally:
            message.text = original
        return

    if text_lower in TEXT_ALIASES:
        await handle_alias(message, TEXT_ALIASES[text_lower])
        return

    uid = extract_uid(text)
    if uid and len(text.strip()) < 20 and text.strip() == uid:
        player = db.get_player(uid)
        if player:
            await send_player_profile(message.chat.id, uid)
        else:
            await message.answer(
                f"❌ Игрок с UID <code>{uid}</code> не зарегистрирован.\n\n"
                f"Для регистрации используй:\n<code>/register {uid}</code>"
            )
        return

    if activity_admin(message.from_user.id):
        if re.search(r"\b\d{8,12}\s+[+-=]?\d", text):
            processed = await process_manual_activity(message, text)
            if processed:
                return

        if looks_like_activity_data(text):
            await handle_activity_import(message, text)


async def handle_activity_import(message: Message, text: str):
    if not activity_admin(message.from_user.id):
        return
    entries, errors = parse_activity_text(text)

    if not entries:
        await message.answer(
            "❌ Похоже, это статистика активности, но я не смог распознать игроков."
        )
        return

    start, end = get_selected_week(message.from_user.id)
    start_text = start.isoformat()

    if db.week_exists(start_text):
        await message.answer(
            "⚠️ Эта неделя уже сохранена.\n\n"
            "Для ручного изменения используй:\n"
            "<code>UID +ОЧКИ</code>"
        )
        return

    pending_uploads[message.from_user.id] = {
        "entries": entries,
        "week_start": start_text,
        "week_end": end.isoformat()
    }

    preview = build_preview(entries, start, end)

    if errors:
        preview += "\n\n⚠️ <b>ПРЕДУПРЕЖДЕНИЯ</b>\n\n"
        for error in errors[:10]:
            preview += f"• {html.escape(error)}\n"

    await message.answer(preview, reply_markup=confirm_keyboard())


# =========================================================
# CONFIRM / CANCEL
# =========================================================

@dp.callback_query(F.data == "activity_confirm")
async def activity_confirm(callback: CallbackQuery):
    if not activity_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    upload = pending_uploads.get(callback.from_user.id)
    if not upload:
        await callback.answer("Данные устарели.", show_alert=True)
        return

    try:
        db.save_week(
            upload["week_start"],
            upload["week_end"],
            upload["entries"]
        )
    except Exception as e:
        logger.exception("Ошибка сохранения.")
        await callback.answer(str(e), show_alert=True)
        return

    total = total_activity(upload["entries"])
    low_count = sum(1 for entry in upload["entries"] if entry.activity < LOW_ACTIVITY_LIMIT)

    del pending_uploads[callback.from_user.id]

    await callback.message.edit_text(
        "✅ <b>СТАТИСТИКА СОХРАНЕНА</b>\n\n"
        f"📅 {week_label(upload['week_start'], upload['week_end'])}\n\n"
        f"👥 Игроков: <b>{len(upload['entries'])}</b>\n"
        f"🔥 Активность: <b>{format_number(total)}</b>\n"
        f"🔴 Низкая активность: <b>{low_count}</b>"
    )

    await callback.answer("Сохранено!")


@dp.callback_query(F.data == "activity_cancel")
async def activity_cancel(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    pending_uploads.pop(callback.from_user.id, None)

    await callback.message.edit_text(
        "❌ <b>ЗАГРУЗКА ОТМЕНЕНА</b>\n\nДанные не сохранены."
    )

    await callback.answer("Отменено.")


# =========================================================
# LIFETIME ACTIVITY COMMAND
# =========================================================

@dp.message(Command("total"))
async def command_total_activity(message: Message, state: FSMContext):
    if not activity_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(
            "📈 <b>ОБЩИЕ ОЧКИ ЗА ВСЁ ВРЕМЯ</b>\n\n"
            "Формат:\n"
            "<code>/total UID +100</code> — добавить\n"
            "<code>/total UID -50</code> — вычесть\n"
            "<code>/total UID =3000</code> — установить\n\n"
            "Это меняет только общий накопленный показатель и не меняет недельную активность."
        )
        return

    uid, operation = parts[1], parts[2]
    if not uid.isdigit() or not re.fullmatch(r"[+\-=]?\d+", operation):
        await message.answer("❌ Формат: <code>/total UID +100</code>, <code>/total UID -50</code> или <code>/total UID =3000</code>")
        return
    player = db.get_player(uid)
    if not player:
        await message.answer("❌ Игрок с таким UID не найден.")
        return

    current = int(player["total_activity"] or 0)
    if operation.startswith("="):
        mode, value = "set", int(operation[1:])
        new_value = value
    elif operation.startswith("-"):
        mode, value = "sub", int(operation[1:])
        new_value = current - value
    else:
        mode, value = "add", int(operation.lstrip("+"))
        new_value = current + value
    if new_value < 0:
        await message.answer("❌ Общее количество очков не может быть отрицательным.")
        return

    pending_lifetime_activity[message.from_user.id] = {
        "player_id": uid, "mode": mode, "old": current, "value": value, "new": new_value
    }
    await state.clear()
    await message.answer(
        "📋 <b>ПОДТВЕРЖДЕНИЕ</b>\n\n"
        f"👤 {html.escape(player['nick'])}\n"
        f"🔥 Было: <b>{format_number(current)}</b>\n"
        f"🔥 Новое: <b>{format_number(new_value)}</b>\n"
        f"📊 Изменение: <b>{'+' if new_value-current >= 0 else ''}{format_number(new_value-current)}</b>\n\n"
        "Недельная статистика не изменится.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подтвердить", callback_data="lifetime_confirm"), InlineKeyboardButton(text="❌ Отмена", callback_data="lifetime_cancel")]
        ])
    )



# =========================================================
# RANK / ADMIN MANAGEMENT
# =========================================================

@dp.message(Command("role", "setrole"))
async def command_setrole(message: Message):
    actor = message.from_user.id
    actor_rank = get_admin_rank(actor)
    if actor_rank < 6:
        await message.answer("❌ Назначать ранги могут только 👑 Лидер и 🛡 Зам.")
        return

    parts = (message.text or "").split()
    target = message.reply_to_message.from_user if message.reply_to_message else None
    level = int(parts[-1]) if parts and parts[-1].isdigit() else None

    if target:
        target_id = target.id
    elif len(parts) >= 2:
        raw = parts[1].lstrip("@")
        if raw.isdigit():
            target_id = int(raw)
        else:
            row = db.get_player_by_telegram_username(raw)
            target_id = int(row["telegram_id"]) if row else 0
    else:
        target_id = 0

    if not target_id or level is None or not 1 <= level <= 7:
        await message.answer(
            "📋 <b>НАЗНАЧЕНИЕ РАНГА</b>\n\n"
            "Ответом на сообщение: <code>роль 5</code>\n"
            "По ID: <code>роль 6013589459 5</code>\n\n"
            "7 👑 Лидер\n6 🛡 Зам\n5 🔨 Админ чата\n4 🔍 Главный проверяющий\n"
            "3 🔎 Проверяющий\n2 ⚡ ССМШИК\n1 👤 Участник"
        )
        return

    if target_id == actor:
        await message.answer("❌ Нельзя менять собственный ранг.")
        return

    current = get_admin_rank(target_id)
    if current >= actor_rank:
        await message.answer("❌ Нельзя управлять человеком с равным или более высоким рангом.")
        return
    if not can_manage_rank(actor, level):
        await message.answer("❌ Ты не можешь назначить этот ранг.")
        return

    db.set_admin_role(target_id, level)
    await message.answer(f"✅ <b>{rank_name(level)}</b>\n👤 <code>{target_id}</code>")

@dp.message(Command("admins", "administrators"))
async def command_admins(message: Message):
    rows = db.get_admin_roles()
    fixed = {8930370348:7, 8712560202:6, 6013589459:5}
    seen = set()
    lines = ["👑 <b>АДМИНИСТРАЦИЯ ГИЛЬДИИ</b>", ""]
    for uid, lvl in sorted(fixed.items(), key=lambda x: -x[1]):
        lines.append(f"{rank_name(lvl)} — <code>{uid}</code>")
        seen.add(uid)
    for row in rows:
        uid = int(row["telegram_id"])
        if uid in seen:
            continue
        lines.append(f"{rank_name(int(row['role_level']))} — <code>{uid}</code>")
    await message.answer("\n".join(lines))

@dp.message(Command("adminpanel"))
async def command_rank_adminpanel(message: Message):
    r = get_admin_rank(message.from_user.id)
    if r < 2:
        await message.answer("👤 У тебя нет административных прав.")
        return
    lines = [
        "🛡 <b>АДМИН-ПАНЕЛЬ</b>",
        f"Твой ранг: <b>{rank_name(r)}</b>",
        "",
        "📊 Профиль / статистика / топ",
    ]
    if r >= 3:
        lines.append("🔎 Проверка / участники / созыв")
    if r >= 5:
        lines.append("🔥 Активность гильдии / модерация")
    if r >= 6:
        lines.append("👑 Управление рангами")
    await message.answer("\n".join(lines))


# =========================================================
# ADMIN COMMANDS
# =========================================================

@dp.message(Command("adduser"))
async def command_adduser(message: Message):
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4:
        await message.answer(
            "❌ Формат:\n\n"
            "<code>/adduser TELEGRAM_ID UID NICK</code>"
        )
        return

    try:
        telegram_id = int(parts[1])
    except ValueError:
        await message.answer("❌ Telegram ID должен быть числом.")
        return

    uid = parts[2]
    nick = parts[3].strip()

    if not uid.isdigit():
        await message.answer("❌ UID должен состоять из цифр.")
        return

    db.add_or_update_player(uid, nick, telegram_id, None)

    await message.answer(
        f"✅ <b>УЧАСТНИК СОХРАНЁН</b>\n\n"
        f"👤 Ник: <b>{html.escape(nick)}</b>\n"
        f"🎮 UID: <code>{uid}</code>\n"
        f"📱 Telegram: <code>{telegram_id}</code>"
    )


@dp.message(Command("unbind"))
async def command_unbind(message: Message):
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Использование:\n<code>/unbind UID</code>")
        return

    player = db.get_player(parts[1])
    if not player:
        await message.answer("❌ Участник не найден.")
        return

    db.unbind_player(parts[1])

    await message.answer(
        f"🔓 Telegram-привязка удалена.\n\n"
        f"🎮 UID: <code>{parts[1]}</code>\n"
        f"👤 Ник: <b>{html.escape(player['nick'])}</b>"
    )



@dp.message(Command("removeplayer"))
async def command_removeplayer(message:Message):
    if not is_admin(message.from_user.id): return
    parts=(message.text or "").split()
    if len(parts)!=2: await message.answer("Формат: <code>/removeplayer UID</code>"); return
    p=db.get_player(parts[1])
    if not p: await message.answer("❌ Игрок не найден."); return
    db.delete_player(parts[1]); db.log("player_deleted",message.from_user.id,json.dumps({"uid":parts[1]},ensure_ascii=False)); await message.answer(f"✅ Игрок <b>{html.escape(p['nick'])}</b> удалён. История сохранена.")

@dp.message(Command("refresh"))
async def command_refresh(message:Message):
    if not is_admin(message.from_user.id): return
    players=db.get_all_players(); ok=0; errors=0
    status=await message.answer(f"⏳ Обновление: 0/{len(players)}")
    for i,p in enumerate(players,1):
        try:
            profile=await ff_client.get_player_profile(p["player_id"],FF_REGION)
            if not profile: raise ValueError("API не вернул профиль")
            if FF_GUILD_ID and str(profile.guild_id or "")!=str(FF_GUILD_ID): raise ValueError("Игрок не в нужной гильдии")
            db.update_player_profile(p["player_id"],profile.raw_data); ok+=1
        except Exception as e: errors+=1; db.log("api_error",message.from_user.id,json.dumps({"uid":p["player_id"],"error":str(e)},ensure_ascii=False))
        if i%5==0 or i==len(players):
            try: await status.edit_text(f"⏳ Обновление: {i}/{len(players)}\\n✅ {ok} | ❌ {errors}")
            except Exception: pass
    db.log("profiles_refreshed",message.from_user.id,json.dumps({"ok":ok,"errors":errors},ensure_ascii=False)); await status.edit_text(f"✅ Обновление завершено.\\n\\n✅ {ok} | ❌ {errors}")

@dp.message(Command("logs"))
async def command_logs(message:Message):
    if not is_admin(message.from_user.id): return
    await render_logs(message,0)

# =========================================================
# START BOT
# =========================================================

async def main():
    global bot

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )

    scheduler = WeeklyScheduler(db, send_publish_warning, publish_week)
    asyncio.create_task(scheduler.run())

    logger.info("✅ Бот активности V6 запущен (SiamBhau API)")

    try:
        await dp.start_polling(bot)
    finally:
        db.close()
        await ff_client.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
