import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from telegram import Update, ChatPermissions
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    filters, ContextTypes, ConversationHandler
)
from telegram.error import TelegramError

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ── Config ──────────────────────────────────────────────────────────────────
BOT_TOKEN   = "8806116529:AAEpsOfVElNn0BoAKF2k4WkvFsxY_ecOPBs"
CREATOR_ID  = 8547898258           # Telegram user_id создателя
CHAT_ID     = None                 # будет установлен автоматически при первом сообщении в группе
DATA_FILE   = "data/db.json"

# ── Уровни рангов ────────────────────────────────────────────────────────────
RANKS = {
    5: "⭐⭐⭐⭐⭐ Создатель",
    4: "⭐⭐⭐⭐ Старший администратор",
    3: "⭐⭐⭐ Администратор",
    2: "⭐⭐ Старший модератор",
    1: "⭐ Модератор",
}
RANK_NAMES = {
    5: "Создатель",
    4: "Старший администратор",
    3: "Администратор",
    2: "Старший модератор",
    1: "Модератор",
}
RANK_EMOJI = {5: "🏐", 4: "➖", 3: "🔹", 2: "🔸", 1: "▫️"}

# ── DB helpers ────────────────────────────────────────────────────────────────
def load_db():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "chat_id": None,
        "admins": {},      # str(user_id): {rank, username, name}
        "warns": {},       # str(user_id): int
        "ban_forms": [],   # pending ban requests
    }

def save_db(db):
    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

def get_db():
    return load_db()

# ── Rank helpers ──────────────────────────────────────────────────────────────
def get_rank(db, user_id: int) -> int:
    if user_id == CREATOR_ID:
        return 5
    entry = db["admins"].get(str(user_id))
    if entry:
        return entry.get("rank", 0)
    return 0

def rank_label(rank: int) -> str:
    return RANK_NAMES.get(rank, "Нет ранга")

def can_promote(promoter_rank: int, target_rank: int) -> bool:
    """Промоутер может назначать ранги строго ниже своего."""
    if promoter_rank < 4:
        return False
    return target_rank < promoter_rank

# ── Permission helpers ────────────────────────────────────────────────────────
MUTE_PERMS   = ChatPermissions(can_send_messages=False)
UNMUTE_PERMS = ChatPermissions(
    can_send_messages=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_change_info=False,
    can_invite_users=True,
    can_pin_messages=False,
)

# ── Parse duration ────────────────────────────────────────────────────────────
def parse_duration(text: str):
    """
    Парсит строку типа '24 часа', '2 дня', '1 неделя', '30 минут'.
    Возвращает timedelta или None.
    """
    text = text.strip().lower()
    patterns = [
        (r"(\d+)\s*(мин|минут|минуты)", "minutes"),
        (r"(\d+)\s*(час|часа|часов)", "hours"),
        (r"(\d+)\s*(день|дня|дней)", "days"),
        (r"(\d+)\s*(недел|неделя|недели|недель)", "weeks"),
    ]
    for pattern, unit in patterns:
        m = re.search(pattern, text)
        if m:
            n = int(m.group(1))
            return timedelta(**{unit: n})
    return None

# ── Format name ───────────────────────────────────────────────────────────────
def fmt_user(user) -> str:
    name = user.full_name if hasattr(user, "full_name") else str(user)
    if user.username:
        return f'<a href="tg://user?id={user.id}">{name}</a>'
    return f'<a href="tg://user?id={user.id}">{name}</a>'

def fmt_name_from_db(uid: int, db) -> str:
    entry = db["admins"].get(str(uid))
    if entry:
        name = entry.get("name", str(uid))
        return f'<a href="tg://user?id={uid}">{name}</a>'
    return str(uid)

# ────────────────────────────────────────────────────────────────────────────
#   HANDLERS
# ────────────────────────────────────────────────────────────────────────────

async def register_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Запоминаем chat_id при любом сообщении в группе."""
    if update.effective_chat and update.effective_chat.type in ("group", "supergroup"):
        db = get_db()
        if db.get("chat_id") is None:
            db["chat_id"] = update.effective_chat.id
            save_db(db)
            logger.info(f"Registered chat_id: {update.effective_chat.id}")

        # Регистрируем создателя если ещё не записан
        uid = str(CREATOR_ID)
        if uid not in db["admins"]:
            db["admins"][uid] = {"rank": 5, "username": None, "name": "Создатель"}
            save_db(db)


async def who_is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда 'кто админ' в чате — показывает список."""
    if update.effective_chat.type not in ("group", "supergroup"):
        return

    db = get_db()
    if not db["admins"]:
        await update.message.reply_text("Список администраторов пуст.")
        return

    # Группируем по рангу
    by_rank = {}
    for uid, info in db["admins"].items():
        r = info.get("rank", 0)
        by_rank.setdefault(r, []).append((uid, info))

    text = ""
    for rank in sorted(by_rank.keys(), reverse=True):
        text += f"\n{RANKS[rank]}\n"
        for uid, info in by_rank[rank]:
            emoji = RANK_EMOJI.get(rank, "▫️")
            text += f"{emoji} {info.get('name', uid)}\n"

    await update.message.reply_html(text.strip())


# ── Conversation states ───────────────────────────────────────────────────────
AWAIT_TARGET, AWAIT_REASON = range(2)
ACTION_KEY = "pending_action"   # stored in context.user_data

# ── DM entry points ───────────────────────────────────────────────────────────

async def dm_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатываем любое сообщение боту в ЛС."""
    if update.effective_chat.type != "private":
        return

    db = get_db()
    user = update.effective_user
    rank = get_rank(db, user.id)

    if rank == 0:
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return

    text = update.message.text.strip()
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # ── Повысить [уровень] @username ─────────────────────────────────────────
    promote_match = re.match(r"^повысить\s+(\d)\s+@(\S+)$", text, re.IGNORECASE)
    if promote_match:
        await cmd_promote(update, context, db, user, rank, promote_match)
        return

    # ── Понизить [уровень] @username ──────────────────────────────────────────
    demote_match = re.match(r"^понизить\s+(\d)\s+@(\S+)$", text, re.IGNORECASE)
    if demote_match:
        await cmd_demote(update, context, db, user, rank, demote_match)
        return

    # ── Принять форму бана (для создателя / ст. адм.) ───────────────────────
    if re.match(r"^принять\s+\d+$", text, re.IGNORECASE) and rank >= 4:
        await cmd_accept_ban(update, context, db, user, rank, text)
        return

    # ── Отклонить форму бана ─────────────────────────────────────────────────
    if re.match(r"^отклонить\s+\d+$", text, re.IGNORECASE) and rank >= 4:
        await cmd_reject_ban(update, context, db, user, rank, text)
        return

    # ── Список форм ──────────────────────────────────────────────────────────
    if text.lower() == "формы" and rank >= 4:
        await cmd_list_forms(update, context, db)
        return

    # ── Определяем многострочную команду: действие + цель + причина ──────────
    if len(lines) >= 2:
        action_line = lines[0].lower()
        target_line = lines[1]          # @username или причина
        reason_line = lines[2] if len(lines) >= 3 else ""

        # Мут
        mute_m = re.match(r"^мут\s+(.+)$", action_line)
        if mute_m:
            duration_str = mute_m.group(1)
            # lines: Мут 24 часа / @username / причина
            if target_line.startswith("@") and reason_line:
                await cmd_mute(update, context, db, user, rank,
                               target_username=target_line.lstrip("@"),
                               duration_str=duration_str,
                               reason=reason_line)
            elif target_line.startswith("@"):
                await cmd_mute(update, context, db, user, rank,
                               target_username=target_line.lstrip("@"),
                               duration_str=duration_str,
                               reason="Не указана")
            else:
                # старый формат: Мут 24 часа / причина — без ника
                context.user_data[ACTION_KEY] = {
                    "type": "mute", "duration_str": duration_str, "reason": target_line
                }
                await update.message.reply_text(
                    f"Мут на {duration_str}. Укажите @username пользователя:"
                )
            return

        # Варн
        if action_line in ("варн", "warn"):
            if target_line.startswith("@"):
                reason = reason_line or "Не указана"
                await cmd_warn(update, context, db, user, rank,
                               target_username=target_line.lstrip("@"),
                               reason=reason)
            else:
                context.user_data[ACTION_KEY] = {"type": "warn", "reason": target_line}
                await update.message.reply_text("Укажите @username пользователя:")
            return

        # Бан (с временем)
        ban_m = re.match(r"^бан\s+(.+)$", action_line)
        if ban_m:
            duration_str = ban_m.group(1)
            if target_line.startswith("@"):
                reason = reason_line or "Не указана"
                await cmd_ban(update, context, db, user, rank,
                              target_username=target_line.lstrip("@"),
                              duration_str=duration_str,
                              reason=reason)
            else:
                context.user_data[ACTION_KEY] = {
                    "type": "ban", "duration_str": duration_str, "reason": target_line
                }
                await update.message.reply_text("Укажите @username пользователя:")
            return

        # Бан навсегда
        if action_line == "бан":
            if target_line.startswith("@"):
                reason = reason_line or "Не указана"
                await cmd_ban(update, context, db, user, rank,
                              target_username=target_line.lstrip("@"),
                              duration_str=None,
                              reason=reason)
            else:
                context.user_data[ACTION_KEY] = {"type": "ban", "duration_str": None, "reason": target_line}
                await update.message.reply_text("Укажите @username пользователя:")
            return

    # ── Ожидаем @username после предыдущей команды ────────────────────────────
    if ACTION_KEY in context.user_data and text.startswith("@"):
        pending = context.user_data.pop(ACTION_KEY)
        username = text.lstrip("@")
        if pending["type"] == "mute":
            await cmd_mute(update, context, db, user, rank,
                           target_username=username,
                           duration_str=pending["duration_str"],
                           reason=pending.get("reason", "Не указана"))
        elif pending["type"] == "warn":
            await cmd_warn(update, context, db, user, rank,
                           target_username=username,
                           reason=pending.get("reason", "Не указана"))
        elif pending["type"] == "ban":
            await cmd_ban(update, context, db, user, rank,
                          target_username=username,
                          duration_str=pending.get("duration_str"),
                          reason=pending.get("reason", "Не указана"))
        return

    # ── /ban форма (от низших рангов) ────────────────────────────────────────
    ban_form = re.match(
        r"^/ban\s+(\d+)\s*(?:дн[ея]|дней|день|d)?\s*,\s*@(\S+)\s*,\s*by\s+@(\S+)",
        text, re.IGNORECASE
    )
    if ban_form:
        await cmd_submit_ban_form(update, context, db, user, rank, ban_form)
        return

    await update.message.reply_text(
        "ℹ️ Доступные команды (пишите в ЛС):\n\n"
        "<b>Мут 24 часа</b>\n@username\nПричина\n\n"
        "<b>Варн</b>\n@username\nПричина\n\n"
        "<b>Бан 5 дней</b>\n@username\nПричина\n\n"
        "<b>Бан</b> (навсегда)\n@username\nПричина\n\n"
        "<b>Повысить [1-4] @username</b>\n"
        "<b>Понизить [1-4] @username</b>\n\n"
        "Ранги: 1=Модератор 2=Ст.Мод 3=Адм 4=Ст.Адм\n\n"
        "/ban дней, @user, by @вы  — подать форму на бан",
        parse_mode="HTML"
    )


# ── Resolve username to user_id via chat ─────────────────────────────────────
async def resolve_username(context: ContextTypes.DEFAULT_TYPE, chat_id: int, username: str):
    """Пытаемся найти участника по username через getChatMember."""
    try:
        # Попробуем напрямую
        member = await context.bot.get_chat_member(chat_id, f"@{username}")
        return member.user
    except Exception:
        return None


# ── CMD: Mute ─────────────────────────────────────────────────────────────────
async def cmd_mute(update, context, db, moderator, rank, target_username, duration_str, reason):
    # Права
    if rank < 1:
        await update.message.reply_text("❌ Недостаточно прав.")
        return

    duration = parse_duration(duration_str)
    if not duration:
        await update.message.reply_text(
            f"❌ Не удалось распознать срок: «{duration_str}»\n"
            "Примеры: 30 минут, 2 часа, 1 день, 1 неделя"
        )
        return

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    target_user = await resolve_username(context, chat_id, target_username)
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{target_username} в чате.")
        return

    until = datetime.now(timezone.utc) + duration

    try:
        await context.bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=target_user.id,
            permissions=MUTE_PERMS,
            until_date=until,
        )
    except TelegramError as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return

    mod_link = fmt_user(moderator)
    tgt_link = fmt_user(target_user)

    text = (
        f"🚫 {tgt_link} лишается права слова на {duration_str}\n"
        f"💬 Причина: {reason}\n"
        f"👮 Модератор: {mod_link}"
    )
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    await update.message.reply_text("✅ Мут выдан.")


# ── CMD: Warn ─────────────────────────────────────────────────────────────────
async def cmd_warn(update, context, db, moderator, rank, target_username, reason):
    if rank < 2:
        await update.message.reply_text("❌ Недостаточно прав (нужен Старший модератор+).")
        return

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    target_user = await resolve_username(context, chat_id, target_username)
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{target_username} в чате.")
        return

    uid = str(target_user.id)
    warns = db.get("warns", {})
    warns[uid] = warns.get(uid, 0) + 1
    db["warns"] = warns
    save_db(db)

    count = warns[uid]
    mod_link = fmt_user(moderator)
    tgt_link = fmt_user(target_user)

    if count >= 3:
        # Авто-бан на 10 дней
        until = datetime.now(timezone.utc) + timedelta(days=10)
        try:
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=target_user.id, until_date=until)
        except TelegramError as e:
            await update.message.reply_text(f"❌ Не удалось забанить: {e}")
            return

        warns[uid] = 0
        db["warns"] = warns
        save_db(db)

        text = (
            f"❗ {tgt_link} получает предупреждение ({count}/3)\n"
            f"🔴 Достигнуто максимальное число варнов — бан на 10 дней!\n"
            f"👮 Модератор: {mod_link}\n"
            f"💬 Причина: {reason}"
        )
    else:
        until_str = "через 1 неделю"
        text = (
            f"❗ {tgt_link} получает предупреждение ({count}/3)\n"
            f"🕐 Будет снято {until_str}\n"
            f"👮 Модератор: {mod_link}\n"
            f"💬 Причина: {reason}"
        )

    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    await update.message.reply_text(f"✅ Варн {count}/3 выдан.")


# ── CMD: Ban ──────────────────────────────────────────────────────────────────
async def cmd_ban(update, context, db, moderator, rank, target_username, duration_str, reason):
    if rank < 3:
        await update.message.reply_text("❌ Недостаточно прав (нужен Администратор+).")
        return

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    target_user = await resolve_username(context, chat_id, target_username)
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{target_username} в чате.")
        return

    mod_link = fmt_user(moderator)
    tgt_link = fmt_user(target_user)

    if duration_str:
        duration = parse_duration(duration_str)
        if not duration:
            await update.message.reply_text(
                f"❌ Не удалось распознать срок: «{duration_str}»"
            )
            return
        until = datetime.now(timezone.utc) + duration
        try:
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=target_user.id, until_date=until)
        except TelegramError as e:
            await update.message.reply_text(f"❌ Ошибка: {e}")
            return

        text = (
            f"🔴 {tgt_link} получает бан на {duration_str}\n"
            f"👮 Модератор: {mod_link}\n"
            f"💬 Причина: {reason}"
        )
    else:
        try:
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=target_user.id)
        except TelegramError as e:
            await update.message.reply_text(f"❌ Ошибка: {e}")
            return

        text = (
            f"🔴 {tgt_link} получает постоянный бан\n"
            f"👮 Модератор: {mod_link}\n"
            f"💬 Причина: {reason}"
        )

    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    await update.message.reply_text("✅ Бан выдан.")


# ── CMD: Promote ──────────────────────────────────────────────────────────────
async def cmd_promote(update, context, db, promoter, promoter_rank, match):
    target_rank = int(match.group(1))
    target_username = match.group(2)

    if not can_promote(promoter_rank, target_rank):
        await update.message.reply_text(
            f"❌ Вы не можете назначать ранг {target_rank}.\n"
            f"Ваш ранг: {promoter_rank}. Можно назначать только ранги ниже своего."
        )
        return

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    target_user = await resolve_username(context, chat_id, target_username)
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{target_username} в чате.")
        return

    uid = str(target_user.id)
    db["admins"][uid] = {
        "rank": target_rank,
        "username": target_user.username,
        "name": target_user.full_name,
    }
    save_db(db)

    # Выдаём права администратора в Telegram
    try:
        await context.bot.promote_chat_member(
            chat_id=chat_id,
            user_id=target_user.id,
            can_delete_messages=True,
            can_restrict_members=True,
            can_pin_messages=(target_rank >= 3),
            can_manage_chat=(target_rank >= 4),
            can_promote_members=(target_rank >= 4),
        )
        await context.bot.set_chat_administrator_custom_title(
            chat_id=chat_id,
            user_id=target_user.id,
            custom_title=RANK_NAMES[target_rank]
        )
    except TelegramError as e:
        logger.warning(f"Could not set TG admin rights: {e}")

    tgt_link = fmt_user(target_user)
    text = f"✅ {tgt_link} назначен(а) {RANK_NAMES[target_rank]} [{target_rank}]"
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    await update.message.reply_text("✅ Готово.")


# ── CMD: Demote ───────────────────────────────────────────────────────────────
async def cmd_demote(update, context, db, promoter, promoter_rank, match):
    target_rank = int(match.group(1))
    target_username = match.group(2)

    if promoter_rank < 4:
        await update.message.reply_text("❌ Недостаточно прав.")
        return

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    target_user = await resolve_username(context, chat_id, target_username)
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{target_username} в чате.")
        return

    uid = str(target_user.id)
    if target_rank == 0:
        db["admins"].pop(uid, None)
        try:
            await context.bot.promote_chat_member(
                chat_id=chat_id, user_id=target_user.id,
                can_delete_messages=False, can_restrict_members=False,
            )
        except TelegramError:
            pass
    else:
        db["admins"][uid] = {
            "rank": target_rank,
            "username": target_user.username,
            "name": target_user.full_name,
        }
    save_db(db)

    tgt_link = fmt_user(target_user)
    new_name = RANK_NAMES.get(target_rank, "без ранга")
    text = f"🔻 {tgt_link} понижен(а) до: {new_name}"
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
    await update.message.reply_text("✅ Готово.")


# ── CMD: Submit ban form (rank < 3) ──────────────────────────────────────────
async def cmd_submit_ban_form(update, context, db, user, rank, match):
    days = int(match.group(1))
    target_username = match.group(2)
    submitter_username = match.group(3)

    chat_id = db.get("chat_id")
    if not chat_id:
        await update.message.reply_text("❌ Чат не зарегистрирован.")
        return

    form = {
        "id": len(db.get("ban_forms", [])) + 1,
        "days": days,
        "target_username": target_username,
        "submitter_id": user.id,
        "submitter_name": user.full_name,
        "submitter_username": submitter_username,
        "status": "pending",
    }
    db.setdefault("ban_forms", []).append(form)
    save_db(db)

    await update.message.reply_text(
        f"✅ Форма №{form['id']} подана. Ожидайте решения старшего администратора."
    )

    # Уведомляем создателя и старших администраторов
    notify_text = (
        f"📋 <b>Новая форма на бан #{form['id']}</b>\n"
        f"👤 Цель: @{target_username}\n"
        f"📅 Срок: {days} дней\n"
        f"👮 Подал: @{submitter_username}\n\n"
        f"Команды:\n"
        f"<code>Принять {form['id']}</code>\n"
        f"<code>Отклонить {form['id']}</code>"
    )

    seniors = [CREATOR_ID] + [
        int(uid) for uid, info in db["admins"].items()
        if info.get("rank", 0) >= 4
    ]
    for sid in seniors:
        try:
            await context.bot.send_message(chat_id=sid, text=notify_text, parse_mode="HTML")
        except TelegramError:
            pass


async def cmd_accept_ban(update, context, db, moderator, rank, text):
    m = re.match(r"принять\s+(\d+)", text, re.IGNORECASE)
    form_id = int(m.group(1))

    forms = db.get("ban_forms", [])
    form = next((f for f in forms if f["id"] == form_id and f["status"] == "pending"), None)
    if not form:
        await update.message.reply_text("❌ Форма не найдена или уже обработана.")
        return

    form["status"] = "accepted"
    save_db(db)

    chat_id = db.get("chat_id")
    target_user = await resolve_username(context, chat_id, form["target_username"])
    if not target_user:
        await update.message.reply_text(f"❌ Не удалось найти @{form['target_username']}.")
        return

    until = datetime.now(timezone.utc) + timedelta(days=form["days"])
    try:
        await context.bot.ban_chat_member(chat_id=chat_id, user_id=target_user.id, until_date=until)
    except TelegramError as e:
        await update.message.reply_text(f"❌ Ошибка при бане: {e}")
        return

    mod_link = fmt_user(moderator)
    tgt_link = fmt_user(target_user)
    text_out = (
        f"🔴 {tgt_link} получает бан на {form['days']} дней\n"
        f"👮 Модератор: {mod_link}\n"
        f"💬 Причина: форма #{form_id}, by @{form['submitter_username']}"
    )
    await context.bot.send_message(chat_id=chat_id, text=text_out, parse_mode="HTML")
    await update.message.reply_text(f"✅ Форма #{form_id} принята, бан выдан.")


async def cmd_reject_ban(update, context, db, moderator, rank, text):
    m = re.match(r"отклонить\s+(\d+)", text, re.IGNORECASE)
    form_id = int(m.group(1))

    forms = db.get("ban_forms", [])
    form = next((f for f in forms if f["id"] == form_id and f["status"] == "pending"), None)
    if not form:
        await update.message.reply_text("❌ Форма не найдена или уже обработана.")
        return

    form["status"] = "rejected"
    save_db(db)
    await update.message.reply_text(f"✅ Форма #{form_id} отклонена.")

    # Уведомляем подавшего
    try:
        await context.bot.send_message(
            chat_id=form["submitter_id"],
            text=f"❌ Ваша форма на бан #{form_id} (@{form['target_username']}) была отклонена."
        )
    except TelegramError:
        pass


async def cmd_list_forms(update, context, db):
    forms = [f for f in db.get("ban_forms", []) if f["status"] == "pending"]
    if not forms:
        await update.message.reply_text("📋 Нет ожидающих форм.")
        return

    text = "📋 <b>Ожидающие формы на бан:</b>\n\n"
    for f in forms:
        text += (
            f"<b>#{f['id']}</b> — @{f['target_username']}, {f['days']} дней\n"
            f"   by @{f['submitter_username']}\n\n"
        )
    text += "Команды: <code>Принять N</code> / <code>Отклонить N</code>"
    await update.message.reply_html(text)


# ── кто admin command handler ─────────────────────────────────────────────────
async def text_who_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type not in ("group", "supergroup"):
        return
    await register_chat(update, context)
    text = (update.message.text or "").strip().lower()
    if text in ("кто админ", "кто адм", "кто администратор"):
        await who_is_admin(update, context)


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # Группа: регистрируем чат + команды
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.TEXT,
        text_who_admin
    ))

    # ЛС: все сообщения
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.TEXT,
        dm_message
    ))

    logger.info("Iris | Чат-менеджер запущен")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
