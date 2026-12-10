import asyncio
import hashlib
import html
import io
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command, CommandStart
from aiogram.filters.state import State, StateFilter, StatesGroup
from aiogram.types import (
    InlineKeyboardMarkup, 
    InlineKeyboardButton, 
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo, 
    MenuButtonWebApp,
    BufferedInputFile
)
from supabase import create_client, Client
import config
config.WEBAPP_URL = "https://teachermuzaffar.uz/"
# Telegram Mini App faqat shu manzilda ochiladi (github.io havolalari 404 beradi).
config.WEBAPP_URL = config.WEBAPP_URL.strip().rstrip("/") + "/"


def is_admin(user_id) -> bool:
    """Foydalanuvchi admin (ustoz) ekanini tekshiradi.

    Bir nechta admin qo'llanadi: config.ADMIN_IDS (ADMIN_ID/ADMIN_IDS env).
    """
    try:
        return int(user_id) in config.ADMIN_IDS
    except (TypeError, ValueError):
        return False

def check_password_match(entered: str, stored_hash_or_plain: str) -> bool:
    if not stored_hash_or_plain or not entered:
        return False
    stored = str(stored_hash_or_plain).strip()
    ent = str(entered).strip()
    if len(stored) == 64 and all(c in "0123456789abcdefABCDEF" for c in stored):
        return hashlib.sha256(ent.encode("utf-8")).hexdigest().lower() == stored.lower()
    return stored == ent


# Log hajmi ham Supabase limitiga kiradi: standart bo'yicha faqat
# ogohlantirishlarni yozamiz. Batafsil kerak bo'lsa LOG_LEVEL=INFO qo'yiladi.
logging.basicConfig(level=str(os.getenv("LOG_LEVEL", "WARNING")).upper())

# Faol soatlar (Toshkent, UTC+5) va kechagi tanaffus — env bilan o'zgartiriladi.
ACTIVE_HOUR_START = int(os.getenv("ACTIVE_HOUR_START", "7") or 7)
ACTIVE_HOUR_END = int(os.getenv("ACTIVE_HOUR_END", "22") or 22)
QUIET_SLEEP_SECONDS = int(os.getenv("QUIET_SLEEP_SECONDS", "1800") or 1800)
# Kuzatuvchilar tanaffusini umumiy sekinlashtirish koeffitsiyenti.
# 1 = avvalgidek; 2 = har tick 2 baravar kam (trafik ~2 baravar kam).
# Kodni o'zgartirmasdan Render'dagi env bilan sozlanadi.
TICK_SLOWDOWN = max(1, min(10, int(os.getenv("TICK_SLOWDOWN", "1") or 1)))

# ============================================================
# Fon kuzatuvchilar faqat kerakli paytda ishlaydi.
# Kunduzgi faol soatlardan tashqarida (kechasi) ular kamdan-kam tekshiradi,
# shuning uchun Supabase trafigi (egress) keskin kamayadi.
# ============================================================
def _quiet_mode() -> bool:
    """Toshkent vaqti faol soatlar ichida emasmi?"""
    hour = (datetime.now(timezone.utc) + timedelta(hours=5)).hour
    return not (ACTIVE_HOUR_START <= hour < ACTIVE_HOUR_END)


async def _tick_sleep(active_seconds) -> None:
    """Kuzatuvchi tanaffusi: faol soatda qisqa, kechasi uzoq."""
    if _quiet_mode():
        await asyncio.sleep(QUIET_SLEEP_SECONDS)
    else:
        await asyncio.sleep(active_seconds * TICK_SLOWDOWN)

try:
    bot = Bot(token=config.BOT_TOKEN)
except Exception as _e:
    bot = None
    logging.error(f"BOT_TOKEN yaroqsiz: {_e}")

dp = Dispatcher()
supabase: Client = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)


# ============================================================
# Render uchun kichik Web Server (Port scan xatosini oldini oladi)
# ============================================================
async def handle_ping(request):
    return web.Response(text="Bot is running 24/7 on Render!")

async def start_dummy_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    app.router.add_get("/health", handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Dummy health-check web server started on port {port}")


# ============================================================
# INTERAKTIV MENYULAR (ReplyKeyboardMarkup — doimiy klaviatura)
# ============================================================
ADMIN_MENU = {
    "speak": "🎙 Yangi Speakinglar",
    "students": "👥 O'quvchilar va Qarzlar",
    "backup": "📥 Bazani yuklab olish (Backup)",
    "cleanup": "🗑 Bazani tozalash",
    "movies": "🎬 Kino qo'shish",
    "moviestats": "📊 Kino statistikasi",
}
STUDENT_MENU = {
    "speak": "🎙 Speaking topshirish",
    "grades": "📊 Baholarim va Qarzim",
    "login": "🔑 Login orqali ulash",
}


def admin_reply_keyboard() -> ReplyKeyboardMarkup:
    """Ustoz (Muzaffar Amirov) uchun doimiy menyu tugmalari."""
    return ReplyKeyboardMarkup(
        resize_keyboard=True,
        is_persistent=True,
        keyboard=[
            [KeyboardButton(text="📱 Muzaffar Amirov Paneli",
                            web_app=WebAppInfo(url=config.WEBAPP_URL))],
            [KeyboardButton(text=ADMIN_MENU["speak"]), KeyboardButton(text=ADMIN_MENU["students"])],
            [KeyboardButton(text=ADMIN_MENU["movies"]), KeyboardButton(text=ADMIN_MENU["moviestats"])],
        ],
    )


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Asosiy menyu — barcha foydalanuvchilar uchun."""
    return ReplyKeyboardMarkup(
        resize_keyboard=True,
        is_persistent=True,
        keyboard=[
            [KeyboardButton(text="📱 Shaxsiy Kabinetim",
                            web_app=WebAppInfo(url=config.WEBAPP_URL))],
            [KeyboardButton(text=STUDENT_MENU["speak"]), KeyboardButton(text=STUDENT_MENU["grades"])],
            [KeyboardButton(text=STUDENT_MENU["login"])],
            [KeyboardButton(text="📱 Telefon raqamni ulash", request_contact=True)],
        ],
    )


def webapp_menu_button(admin: bool = False) -> MenuButtonWebApp:
    """Telegram menyu tugmasi — har doim https://teachermuzaffar.uz/ manziliga."""
    return MenuButtonWebApp(
        text="📱 Muzaffar Amirov Paneli" if admin else "📱 Shaxsiy Kabinetim",
        web_app=WebAppInfo(url=config.WEBAPP_URL),
    )


async def sync_menu_button(chat_id: int, admin: bool = False) -> None:
    """chat_id uchun menyu (Menu) tugmasini kanonik Mini App manziliga yangilaydi."""
    if bot is None:
        return
    try:
        await bot.set_chat_menu_button(chat_id=chat_id, menu_button=webapp_menu_button(admin))
    except Exception as e:
        logging.warning(f"set_chat_menu_button ({chat_id}): {e}")


async def _deny_non_admin(message: types.Message) -> bool:
    if is_admin(message.from_user.id):
        return False
    await message.answer("Kechirasiz, bu bo'lim faqat Muzaffar Amirov uchun mavjud.")
    return True


# ---------------- Ustoz: 📥 Backup (tugma) ----------------
@dp.message(F.text == ADMIN_MENU["backup"])
async def btn_admin_backup(message: types.Message):
    if await _deny_non_admin(message):
        return
    await send_backup_document()


# ---------------- Ustoz: 👥 O'quvchilar ro'yxati ----------------
@dp.message(F.text == ADMIN_MENU["students"])
async def btn_admin_students(message: types.Message):
    if await _deny_non_admin(message):
        return
    try:
        studs = supabase.table("students").select("id, name, school_class, speaking_debt, group_id").order("name").execute().data or []
        groups = {g["id"]: g.get("name") for g in (supabase.table("groups").select("id, name").execute().data or [])}
    except Exception as e:
        logging.error(f"students list: {e}")
        await message.answer("⚠️ Bazadan o'quvchilarni olib bo'lmadi. Birozdan keyin qayta urinib ko'ring.")
        return
    if not studs:
        await message.answer("👥 O'quvchilar ro'yxati bo'sh.")
        return
    lines = [f"👥 <b>O'quvchilar ro'yxati</b> — {len(studs)} ta\n"]
    for i, s in enumerate(studs, 1):
        gname = groups.get(s.get("group_id")) or "—"
        debt = int(s.get("speaking_debt") or 0)
        lines.append(
            f"{i}. <b>{html.escape(str(s.get('name') or '?'))}</b>\n"
            f"   🏫 {html.escape(str(s.get('school_class') or '—'))} | 👥 {html.escape(str(gname))} | "
            f"💰 Speaking qarzi: {debt} ta"
        )
    text = "\n".join(lines)
    # Telegram cheklovi uchun 4000 belgidan bo'lib yuboramiz
    chunk = ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 3800:
            await message.answer(chunk, parse_mode="HTML")
            chunk = line
        else:
            chunk = (chunk + "\n" + line) if chunk else line
    if chunk:
        await message.answer(chunk, parse_mode="HTML")


# ---------------- Ustoz: 🗑 Bazani tozalash (AVVAL zaxira!) ----------------
CLEANUP_TARGETS = {
    "messages": ["messages"],
    "attendance": ["attendance"],
    "all": ["messages", "grades", "attendance", "speaking_submissions", "audio_submissions",
            "homework", "students", "groups"],
}


@dp.message(F.text == ADMIN_MENU["cleanup"])
async def btn_admin_cleanup(message: types.Message):
    if await _deny_non_admin(message):
        return
    # 1) AVVAL to'liq zaxira fayli yuboriladi
    await send_backup_document()
    # 2) Keyin tasdiq tugmalari
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧹 Xabarlarni tozalash (chat)", callback_data="cleanup:messages"),
         InlineKeyboardButton(text="🧹 Davomatni tozalash (attendance)", callback_data="cleanup:attendance")],
        [InlineKeyboardButton(text="🧹 Barcha ma'lumotlarni tozalash", callback_data="cleanup:all")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cleanup:cancel")],
    ])
    await message.answer(
        "📤 Zaxira fayli yuborildi.\n"
        "Eski ma'lumotlar fayl ko'rinishida yuklandi. Bazani tozalashni tasdiqlaysizmi?",
        reply_markup=kb,
    )


@dp.callback_query(F.data.startswith("cleanup:"))
async def on_cleanup_answer(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    action = call.data.split(":", 1)[1]
    if action == "cancel" or action not in CLEANUP_TARGETS:
        await call.answer("Bekor qilindi")
        try:
            await call.message.edit_text("❌ Tozalash bekor qilindi.")
        except Exception:
            pass
        return
    await call.answer("Tozalansin...")
    try:
        await call.message.edit_text("⏳ Jadval tozalanmoqda...")
    except Exception:
        pass
    counts = {}
    for t in CLEANUP_TARGETS[action]:
        try:
            res = supabase.table(t).delete().gte("id", 0).execute()
            counts[t] = len(res.data or [])
        except Exception as e:
            logging.error(f"cleanup {t}: {e}")
            counts[t] = -1
    bad = [k for k, v in counts.items() if v < 0]
    lines = "\n".join(f"• {k}: {v if v >= 0 else 'xatolik'} ta" for k, v in counts.items())
    text = f"✅ <b>Jadval tozalandi!</b>\n\n{lines}"
    if bad:
        text += f"\n\n⚠️ Tekshiriladigan jadvallar: {', '.join(bad)}"
    try:
        await call.message.edit_text(text, parse_mode="HTML")
    except Exception:
        pass


# ---------------- Ustoz: 🎙 Yangi Speakinglar ----------------
def is_web_submission(row: dict) -> bool:
    """Sayt orqali yozilgan speaking: telegram_file_id R2 havolasi yoki 'web' bo'ladi."""
    fid = str((row or {}).get("telegram_file_id") or "").strip().lower()
    return fid == "web" or fid.startswith("http://") or fid.startswith("https://")


@dp.message(F.text == ADMIN_MENU["speak"])
async def btn_admin_new_speakings(message: types.Message):
    if await _deny_non_admin(message):
        return
    try:
        subs = supabase.table("speaking_submissions").select(
            "id, student_id, media_type, telegram_file_id, status, created_at"
        ).eq("status", "kutilmoqda").order("id", desc=True).limit(100).execute().data or []
        # Saytdan topshirilgan videolar (telegram_file_id = R2 havolasi) saytdagi ustoz
        # inboxiga tushadi — botda faqat Telegram orqali kelganlari ko'rsatiladi.
        subs = [s for s in subs if not is_web_submission(s)][:15]
        stud_ids = {s.get("student_id") for s in subs}
        studs = {}
        if stud_ids:
            for st in (supabase.table("students").select("id, name, school_class, speaking_debt, voice_allowed").in_("id", list(stud_ids)).execute().data or []):
                studs[st["id"]] = st
    except Exception as e:
        logging.error(f"new speakings: {e}")
        await message.answer("⚠️ Speaking topshiriklarini olib bo'lmadi.")
        return
    if not subs:
        await message.answer("🎙 Hozircha yangi speaking topshirik yo'q.")
        return
    header = f"🎙 <b>Yangi speakinglar</b> — {len(subs)} ta kutilmoqda\n"
    rows = []
    for i, sub in enumerate(subs, 1):
        st = studs.get(sub.get("student_id")) or {}
        name = html.escape(str(st.get('name') or '?'))
        cls = html.escape(str(st.get('school_class') or '—'))
        rows.append(f"{i}. <b>{name}</b> ({cls}) — {sub.get('media_type', '?')} | {sub.get('created_at', '')[:16]}")
    await message.answer(header + "\n" + "\n".join(rows), parse_mode="HTML")

    # Oxirgi 3 ta topshirikni media ko'rinishida qayta yuboradi (1-tap baho bilan)
    for sub in subs[:3]:
        st = studs.get(sub.get("student_id")) or {}
        if not sub.get("telegram_file_id"):
            continue
        await _send_media_to_teacher(
            file_id=sub["telegram_file_id"],
            media_type=sub.get("media_type") or "voice",
            student=st,
            sub_id=sub.get("id"),
        )


# /start command
@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    # Film havolasi: t.me/<bot>?start=m_<token>
    movie_token = _movie_token_from_start(message)
    if movie_token:
        await state.clear()
        try:
            await send_bot_movie(message.chat.id, movie_token, message.from_user)
        except Exception as e:
            logging.error(f"cmd_start film: {e}")
            await message.answer("⛔ Filmni ochib bo'lmadi. Keyinroq qayta urinib ko'ring.")
        return
    await state.clear()
    pending_logins.pop(message.from_user.id, None)
    try:
        # Eski (github.io) menyu tugmasi 404 bermasligi uchun har /start da yangilanadi
        await sync_menu_button(message.from_user.id, admin=is_admin(message.from_user.id))
        user_id = message.from_user.id
        user_name = html.escape(message.from_user.full_name or "O'quvchi")

        # Ustoz /start bosganda o'quvchi menyusi emas, ustoz menyusi kelishi shart
        # (aks holda «🎬 Kino qo'shish» kabi tugmalar ko'rinmay qoladi).
        if is_admin(message.from_user.id):
            await message.answer(
                f"Assalomu alaykum, <b>{user_name}</b>!\n\n"
                "Ustoz menyusi tayyor — kerakli bo'limni tanlang:",
                reply_markup=admin_reply_keyboard(), parse_mode="HTML")
            return

        # Yangi/oldingi foydalanuvchini bazadan topish (single() ishlatilmaydi)
        student = None
        try:
            res = supabase.table("students").select("*")
            res = res.eq("telegram_chat_id", user_id).execute()
            if res.data and len(res.data) > 0:
                student = res.data[0]
        except Exception as e:
            logging.error(f"Student lookup: {e}")

        if student:
            st_name = html.escape(student.get("name", user_name))
            text = (
                f"Assalomu alaykum, <b>{st_name}</b>!\n\n"
                f"Hisobingiz ulangan. Quyidagi menyudan foydalanishingiz mumkin:"
            )
        login_inline = None
        if not student:
            text = (
                f"Assalomu alaykum, <b>{user_name}</b>!\n\n"
                "Teacher Muzaffar Amirovning ingliz tili platformasiga xush kelibsiz!\n\n"
                "Hisobingizni ulash uchun quyidagi tugmani bosing:\n"
                "🔑 <b>Login orqali kirish</b>"
            )
            login_inline = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔑 Login orqali kirish", callback_data="start_login")]
            ])
        try:
            if login_inline is not None:
                await message.answer(text, reply_markup=login_inline, parse_mode="HTML")
                await message.answer("📋 Quyidagi menyudan foydalaning:",
                                     reply_markup=get_main_keyboard(), parse_mode="HTML")
            else:
                await message.answer(text, reply_markup=get_main_keyboard(), parse_mode="HTML")
        except Exception as kb_err:
            logging.error(f"Klaviatura xatosi: {kb_err}")
            await message.answer(text, parse_mode="HTML")
    except Exception as e:
        logging.error(f"cmd_start xatosi: {e}")
        await message.answer(f"Assalomu alaykum! Bot faol.")
        

# /admin command — To'liq ustoz boshqaruv paneli
@dp.message(Command("admin"))
async def cmd_admin(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Kechirasiz! Ushbu buyruq faqat Muzaffar Amirov uchun.")
        return
    await sync_menu_button(message.from_user.id, admin=True)
    inline = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Muzaffar Amirov Panelini ochish",
                              web_app=WebAppInfo(url=config.WEBAPP_URL))],
    ])
    await message.answer(
        "🎛 <b>Muzaffar Amirov — boshqaruv paneli</b>\n\n"
        "Quyidagi tugmalar orqali boshqaruvni amalga oshiring:",
        reply_markup=inline, parse_mode="HTML")
    await message.answer("📋 <b>Ustoz menyusi</b> — kerakli bo'limni tanlang:",
                         reply_markup=admin_reply_keyboard(), parse_mode="HTML")


# ============================================================
# FILMLAR TELEGRAM BOTIDA
# Ustoz botga kino qo'shadi → havola oladi → saytga qo'yadi.
# O'quvchi faqat havola orqali kiradi (pastda «Kinolar» tugmasi yo'q).
# Kontent himoyalangan: nusxalash/forward va screenshot o'chirilgan.
# ============================================================
MOVIE_TABLE = "movie_telegram_files"
MOVIE_VIEW_TABLE = "movie_telegram_views"
_bot_username = ""


class MovieAdd(StatesGroup):
    video = State()
    title = State()


async def bot_username() -> str:
    """Botning @username'i — film havolasi shundan yasaladi."""
    global _bot_username
    if _bot_username:
        return _bot_username
    try:
        me = await bot.get_me()
        _bot_username = str(getattr(me, "username", "") or "")
    except Exception as e:
        logging.warning(f"get_me (film havolasi): {e}")
    return _bot_username


async def movie_link(token: str) -> str:
    uname = await bot_username()
    if uname:
        return f"https://t.me/{uname}?start=m_{token}"
    return f"https://t.me/?start=m_{token}"


def _movie_new_token() -> str:
    return secrets.token_hex(5)


def _movie_missing_table(err) -> bool:
    """Faqat jadval haqiqatan yo'q bo'lsa True. Boshqa xatolar (ustun, NOT NULL)
    o'z matni bilan ko'rsatiladi — aks holda xato sababi yashirin qoladi."""
    msg = str(err)
    return ("PGRST205" in msg or "Could not find the table" in msg
            or ("schema cache" in msg and "column" not in msg))


def _movie_token_from_start(message: types.Message) -> str:
    parts = str(message.text or "").strip().split()
    if len(parts) < 2:
        return ""
    arg = parts[1].strip()
    if arg.lower().startswith("m_") and len(arg) > 2:
        return arg[2:]
    return ""


def _movie_row_by_token(token: str):
    try:
        rows = supabase.table(MOVIE_TABLE).select("*").eq("token", token).limit(1).execute().data
        return rows[0] if rows else None
    except Exception as e:
        logging.warning(f"movie row: {e}")
        return None


def _movie_parse_ts(value):
    """Bazadagi ISO vaqtni tz-aware datetime'ga aylantiradi."""
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _movie_max_percent(started_at, duration: int) -> int:
    """Ochilgandan beri o'tgan vaqtga mos eng yuqori foiz.

    O'quvchi tugma bosmaydi: 90 daqiqalik filmning 25% i uchun
    kamida ~22 daqiqa vaqt o'tgan bo'lishi kerak. Davomiylik noma'lum bo'lsa
    (masalan, fayl ko'rinishida yuborilgan) cheklov qo'yilmaydi.
    """
    duration = int(duration or 0)
    if duration <= 0:
        return 100
    started = _movie_parse_ts(started_at)
    if started is None:
        return 0
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    if elapsed <= 0:
        return 0
    return max(0, min(100, int(elapsed * 100 // duration)))


def _movie_fmt_duration(seconds) -> str:
    """Sekundlarni 1:05:20 yoki 7:30 ko'rinishida qaytaradi."""
    seconds = max(0, int(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _movie_fmt_watched(seconds) -> str:
    """Tomosha qilingan vaqtni «1 soat 34 daqiqa» ko'rinishida qaytaradi."""
    total = max(0, int(seconds or 0))
    hours, minutes = divmod(total // 60, 60)
    if hours and minutes:
        return f"{hours} soat {minutes} daqiqa"
    if hours:
        return f"{hours} soat"
    if minutes:
        return f"{minutes} daqiqa"
    return "1 daqiqadan kam"


def _movie_student_id(uid: int):
    try:
        st = student_by_chat(uid)
        return st.get("id") if st else None
    except Exception:
        return None


def _movie_view_write(payload, view_id=None, insert_row=None) -> bool:
    """movie_telegram_views ga yozadi.

    Yangi ustunlar (supabase-telegram.sql) hali qo'shilmagan bo'lsa, eski
    ustunlar bilan qayta urinadi — bot baribir ishlashda davom etadi.
    """
    def _legacy(d):
        keep = ("movie_token", "telegram_user_id", "student_id",
                "percent", "opened_at", "updated_at")
        return {k: v for k, v in (d or {}).items() if k in keep}

    try:
        if insert_row is not None:
            supabase.table(MOVIE_VIEW_TABLE).insert(insert_row).execute()
        else:
            supabase.table(MOVIE_VIEW_TABLE).update(payload).eq("id", view_id).execute()
        return True
    except Exception as e:
        msg = str(e)
        if not any(k in msg for k in ("PGRST204", "column", "schema cache")):
            if not _movie_missing_table(e):
                logging.warning(f"movie view write: {e}")
            return False
    try:
        if insert_row is not None:
            supabase.table(MOVIE_VIEW_TABLE).insert(_legacy(insert_row)).execute()
        else:
            supabase.table(MOVIE_VIEW_TABLE).update(_legacy(payload)).eq("id", view_id).execute()
        return True
    except Exception as e2:
        if not _movie_missing_table(e2):
            logging.warning(f"movie view write (legacy): {e2}")
        return False


def _movie_view_init(token: str, user, duration: int = 0) -> None:
    """O'quvchi filmni ochdi — ko'rish taymeri shu paytdan boshlanadi."""
    uid = int(getattr(user, "id", 0) or 0)
    if not uid:
        return
    now = datetime.now(timezone.utc).isoformat()
    duration = int(duration or 0)
    payload = {
        "last_event_at": now, "updated_at": now,
        "student_id": _movie_student_id(uid), "trusted": duration > 0,
    }
    if duration > 0:
        payload["duration"] = duration
    try:
        rows = (supabase.table(MOVIE_VIEW_TABLE).select("id, opens")
                .eq("movie_token", token).eq("telegram_user_id", uid).limit(1).execute().data)
        if rows:
            # Birinchi ochilgan vaqt saqlanadi — qayta ochish ko'rish foizini
            # nolga qaytarmaydi (foiz shu vaqtdan hisoblanadi).
            payload["opens"] = int(rows[0].get("opens") or 0) + 1
            _movie_view_write(payload, rows[0]["id"])
        else:
            insert_row = dict(payload)
            insert_row.update({
                "movie_token": token, "telegram_user_id": uid,
                "percent": 0, "claimed_percent": 0, "duration": duration,
                "opens": 1, "events": 0, "finished": False,
                "started_at": now, "opened_at": now,
            })
            _movie_view_write(None, None, insert_row)
    except Exception as e:
        if not _movie_missing_table(e):
            logging.warning(f"movie view init: {e}")


def _movie_live_percent(row, movie_duration: int = 0) -> int:
    """Ko'rish foizini ochilgan paytdan o'tgan vaqtga qarab hisoblaydi.

    O'quvchi hech qanday tugma bosmaydi — film ochilgandan beri o'tgan vaqt
    davomiylikka solishtiriladi. Davomiylik noma'lum bo'lsa eski (taxminiy)
    qiymat qaytadi.
    """
    row = row or {}
    dur = int(row.get("duration") or 0) or int(movie_duration or 0)
    stored = int(row.get("percent") or 0)
    if dur <= 0:
        return stored
    elapsed = _movie_max_percent(row.get("started_at") or row.get("opened_at"), dur)
    return max(stored, elapsed)


async def send_bot_movie(chat_id: int, token: str, user) -> None:
    """Filmni o'quvchiga bot orqali yuboradi (faqat havola orqali kirilganda)."""
    row = _movie_row_by_token(token)
    if not row:
        await bot.send_message(
            chat_id,
            "⛔ Film topilmadi yoki havola eskirgan.\nUstozdan yangi havola so'rang.")
        return
    # Avval ro'yxatdan o'tish (login/parol orqali ulanish) talab qilinadi:
    # hisobi ulanmagan odamga film yuborilmaydi, aks holda statistikada
    # ismi noma'lum ko'rinadi va film begona odamga tarqaladi.
    viewer_id = int(getattr(user, "id", chat_id) or chat_id or 0)
    if not is_admin(viewer_id):
        st = student_by_chat(chat_id)
        if not st:
            await bot.send_message(
                chat_id,
                "🔒 <b>Kinoni ko'rish uchun ro'yxatdan o'ting</b>\n\n"
                "Filmni yuborishdan oldin hisobingizni botga ulashingiz kerak:\n\n"
                "1️⃣ Pastdagi <b>🔑 Login orqali ulash</b> tugmasini bosing\n"
                "2️⃣ Saytga kirishdagi <b>login</b> va <b>parol</b>ni yozing\n\n"
                "Yoki bitta qatorda yuboring: <code>/login login parol</code>\n\n"
                "Ulanganingizdan keyin shu havolani qayta oching.",
                parse_mode="HTML",
                reply_markup=get_main_keyboard())
            return

    title = html.escape(str(row.get("title") or "Film"))
    caption = (f"🎬 <b>{title}</b>\n\n"
               "Kinoni tomosha qiling. Kontent himoyalangan — yuklab olish, "
               "forward va screenshot o'chirilgan.")
    sent = False
    try:
        if str(row.get("file_type") or "video") == "document":
            await bot.send_document(chat_id, row["file_id"], caption=caption,
                                    parse_mode="HTML", protect_content=True)
        else:
            await bot.send_video(chat_id, row["file_id"], caption=caption,
                                 parse_mode="HTML", protect_content=True,
                                 supports_streaming=True)
        sent = True
    except Exception as e:
        logging.warning(f"send_bot_movie #{token}: {e}")
    if not sent:
        try:
            await bot.send_document(chat_id, row["file_id"], caption=caption,
                                    parse_mode="HTML", protect_content=True)
            sent = True
        except Exception as e:
            logging.warning(f"send_bot_movie fallback #{token}: {e}")
    if sent:
        _movie_view_init(token, user, int(row.get("duration") or 0))
    else:
        await bot.send_message(
            chat_id,
            "⛔ Filmni yuborib bo'lmadi.\n"
            "Agar fayl juda katta bo'lsa, ustoz uni saytning <b>Filmlar → Fayl yuklash</b> "
            "bo'limi orqali ham qo'yishi mumkin (u yerda hajm cheklovi kattaroq).")


async def _movie_finish(message: types.Message, state: FSMContext, title: str) -> None:
    data = await state.get_data()
    draft = data.get("movie") or {}
    await state.clear()
    if not draft.get("file_id"):
        await message.answer("⛔ Video topilmadi. Qaytadan «🎬 Kino qo'shish» tugmasini bosing.")
        return
    token = _movie_new_token()
    link = await movie_link(token)
    try:
        supabase.table(MOVIE_TABLE).insert({
            "token": token,
            "title": title[:200],
            "file_id": draft.get("file_id"),
            "file_type": draft.get("file_type") or "video",
            "file_unique_id": draft.get("file_unique_id") or "",
            "duration": int(draft.get("duration") or 0),
            "teacher_id": int(message.from_user.id),
        }).execute()
    except Exception as e:
        logging.error(f"movie save: {e}")
        hint = ("Supabase'da jadvallar yo'q — loyihadagi <code>supabase-telegram.sql</code> "
                "faylini SQL Editor'da Run qiling."
                if _movie_missing_table(e) else f"Sabab: <code>{html.escape(str(e)[:200])}</code>")
        await message.answer(f"⛔ Saqlab bo'lmadi.\n{hint}", parse_mode="HTML")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 Botda tekshirish", url=link)]
    ])
    await message.answer(
        "✅ <b>Kino botga qo'shildi</b>\n\n"
        f"🎞 <b>{html.escape(title)}</b>\n\n"
        "🔗 <b>Havola</b> (nusxalash uchun bosing):\n"
        f"<code>{html.escape(link)}</code>\n\n"
        "Saytda: <b>Filmlar → Link qo'shish</b> → shu havolani qo'ying va poster rasmini tanlang.\n"
        "O'quvchi havolani ko'rmaydi — faqat <b>«Kinoni tomosha qilish»</b> tugmasini bosadi.",
        parse_mode="HTML", reply_markup=kb)


@dp.message(F.text == ADMIN_MENU["movies"])
async def btn_admin_movie_add(message: types.Message, state: FSMContext):
    if await _deny_non_admin(message):
        return
    await state.clear()
    await state.set_state(MovieAdd.video)
    await message.answer(
        "🎬 <b>Kino qo'shish</b>\n\n"
        "Kinoni <b>video</b> yoki <b>fayl</b> ko'rinishida yuboring — hajm bo'yicha "
        "cheklov yo'q (Telegram ruxsat berganicha).\n"
        "Video bilan birga izoh (caption) yozsangiz, u film nomi bo'ladi.",
        parse_mode="HTML")


@dp.message(StateFilter(MovieAdd.video), F.video | F.document)
async def on_movie_video(message: types.Message, state: FSMContext):
    if await _deny_non_admin(message):
        await state.clear()
        return
    media = message.video or message.document
    if message.document:
        mime = str(message.document.mime_type or "").lower()
        fname = str(message.document.file_name or "")
        if not (mime.startswith("video/") or re.search(
                r"\.(mp4|mkv|mov|avi|webm|m4v|3gp|wmv)$", fname, re.I)):
            await message.answer("⛔ Faqat video fayl yuboring (mp4, mkv, mov, avi...).")
            return
    await state.update_data(movie={
        "file_id": media.file_id,
        "file_unique_id": getattr(media, "file_unique_id", "") or "",
        "file_type": "document" if message.document else "video",
        "duration": int(getattr(media, "duration", 0) or 0),
    })
    caption = str(message.caption or "").strip()
    if caption:
        await _movie_finish(message, state, caption)
        return
    await state.set_state(MovieAdd.title)
    await message.answer("✍️ Endi film nomini yozing (masalan: The Pursuit of Happyness).")


@dp.message(StateFilter(MovieAdd.title), F.text)
async def on_movie_title(message: types.Message, state: FSMContext):
    if await _deny_non_admin(message):
        await state.clear()
        return
    title = str(message.text or "").strip()
    if not title:
        await message.answer("Film nomini yozing.")
        return
    await _movie_finish(message, state, title)


@dp.message(F.text == ADMIN_MENU["moviestats"])
async def btn_admin_movie_stats(message: types.Message, state: FSMContext):
    if await _deny_non_admin(message):
        return
    await state.clear()
    try:
        rows = (supabase.table(MOVIE_TABLE).select("id, token, title, created_at")
                .order("created_at", desc=True).limit(15).execute().data or [])
    except Exception as e:
        hint = ("Supabase'da jadvallar yo'q — supabase-telegram.sql ni Run qiling."
                if _movie_missing_table(e) else str(e)[:180])
        await message.answer(f"⛔ Kinolar ro'yxatini olib bo'lmadi.\n{hint}")
        return
    if not rows:
        await message.answer("Hali kino qo'shilmagan. «🎬 Kino qo'shish» tugmasidan boshlang.")
        return
    kb_rows = [
        [InlineKeyboardButton(text=f"🎬 {str(r.get('title') or 'Film')[:38]}",
                              callback_data=f"mstat:{r['id']}")]
        for r in rows
    ]
    await message.answer("📊 <b>Kinolar</b> — statistikasini ko'rish uchun tanlang:",
                         parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@dp.callback_query(F.data.startswith("mstat:"))
async def on_movie_stats(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Faqat ustoz uchun", show_alert=True)
        return
    try:
        mid = int(str(call.data or "").split(":", 1)[1])
    except ValueError:
        await call.answer("Xato")
        return
    try:
        rows = supabase.table(MOVIE_TABLE).select("*").eq("id", mid).limit(1).execute().data or []
    except Exception:
        await call.answer("Bazadan olib bo'lmadi", show_alert=True)
        return
    if not rows:
        await call.answer("Kino topilmadi", show_alert=True)
        return
    row = rows[0]
    token = str(row.get("token") or "")
    movie_duration = int(row.get("duration") or 0)
    link = await movie_link(token)
    try:
        views = (supabase.table(MOVIE_VIEW_TABLE)
                 .select("*")
                 .eq("movie_token", token).order("updated_at", desc=True)
                 .limit(60).execute().data or [])
    except Exception:
        views = []
    # O'quvchi ma'lumotlari (ism + guruh): chat_id va student_id bo'yicha.
    ids = [int(v.get("telegram_user_id") or 0) for v in views]
    ids = [i for i in ids if i]
    by_chat = {}
    if ids:
        try:
            st = (supabase.table("students").select("id, name, group_id, telegram_chat_id")
                  .in_("telegram_chat_id", ids).execute().data or [])
            for s in st:
                by_chat[int(s.get("telegram_chat_id") or 0)] = s
        except Exception:
            by_chat = {}
    sid_ids = [int(v.get("student_id") or 0) for v in views]
    sid_ids = [i for i in sid_ids if i]
    by_id = {}
    if sid_ids:
        try:
            st = (supabase.table("students").select("id, name, group_id")
                  .in_("id", sid_ids).execute().data or [])
            for s in st:
                by_id[int(s.get("id") or 0)] = s
        except Exception:
            by_id = {}

    def _viewer(v) -> dict:
        uid = int(v.get("telegram_user_id") or 0)
        sid = int(v.get("student_id") or 0)
        return by_chat.get(uid) or by_id.get(sid) or {}

    progress = []
    for v in views:
        dur = int(v.get("duration") or 0) or movie_duration
        progress.append((_movie_live_percent(v, movie_duration), dur))
    total = len(views)
    done = sum(1 for pct, dur in progress if dur > 0 and pct >= 95)
    avg = round(sum(pct for pct, _ in progress) / total) if total else 0
    # Guruh nomlari
    gids = []
    for v in views:
        gid = int(_viewer(v).get("group_id") or 0)
        if gid:
            gids.append(gid)
    group_names = {}
    if gids:
        try:
            gr = (supabase.table("groups").select("id, name")
                  .in_("id", list(set(gids))).execute().data or [])
            for g in gr:
                group_names[int(g.get("id") or 0)] = str(g.get("name") or "").strip()
        except Exception:
            group_names = {}

    def _group_of(v) -> str:
        gid = int(_viewer(v).get("group_id") or 0)
        return group_names.get(gid) or "Guruhsiz"

    def _name_of(v) -> str:
        uid = int(v.get("telegram_user_id") or 0)
        name = str(_viewer(v).get("name") or "").strip()
        return name or (f"noma'lum o'quvchi · TG {uid}" if uid else "noma'lum o'quvchi")

    # O'quvchilar guruhi bo'yicha guruhlanadi: guruh nomi yuqorida, ichida
    # har bir o'quvchi alohida qatorda (orasida bo'sh satr). Yangi tomosha
    # qilgan o'quvchi o'z guruhining qatoriga qo'shilaveradi.
    unknown = 0
    sections = {}
    if not views:
        sections["Guruhsiz"] = ["<i>Hali hech kim ochmagan.</i>"]
    for n, (v, (pct, dur)) in enumerate(zip(views, progress), 1):
        if not str(_viewer(v).get("name") or "").strip():
            unknown += 1
        gname = _group_of(v)
        watched = int(dur * pct / 100) if dur > 0 else 0
        mark = " ✅" if dur > 0 and pct >= 95 else ""
        sections.setdefault(gname, []).append(
            f"{n}. <b>{html.escape(_name_of(v))}</b> — 🕒 {_movie_fmt_watched(watched)}{mark}")
    body_parts = []
    for gname in sorted(sections, key=lambda g: (g == "Guruhsiz", g.lower())):
        body_parts.append(f"<b>👥 {html.escape(gname)}</b>\n\n" + "\n\n".join(sections[gname]))
    text = (f"📊 <b>{html.escape(str(row.get('title') or 'Film'))}</b>\n"
            f"👥 {total} o'quvchi · ✅ {done} tugatgan · 📈 o'rtacha {avg}%\n\n"
            + "\n\n".join(body_parts)
            + (f"\n\nℹ️ {unknown} ta o'quvchining ismi noma'lum: ular botga "
               "<code>/login</code> bilan ulanmagan." if unknown else "")
            + f"\n\n🔗 <a href=\"{html.escape(link)}\">Film havolasi</a>")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Filmni o'chirish", callback_data=f"mdel:{mid}")]
    ])
    try:
        await call.message.answer(text, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        logging.warning(f"movie stats send: {e}")
    await call.answer()


@dp.callback_query(F.data.startswith("mdel:"))
async def on_movie_delete_ask(call: types.CallbackQuery):
    """Ustoz statistikadan filmni o'chirishni so'raydi."""
    if not is_admin(call.from_user.id):
        await call.answer("Faqat ustoz uchun", show_alert=True)
        return
    try:
        mid = int(str(call.data or "").split(":", 1)[1])
    except ValueError:
        await call.answer("Xato")
        return
    try:
        rows = supabase.table(MOVIE_TABLE).select("id, title").eq("id", mid).limit(1).execute().data or []
    except Exception:
        await call.answer("Bazadan olib bo'lmadi", show_alert=True)
        return
    if not rows:
        await call.answer("Kino topilmadi", show_alert=True)
        return
    title = html.escape(str(rows[0].get("title") or "Film"))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Ha, o'chirish", callback_data=f"mdelok:{mid}")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"mdelno:{mid}")],
    ])
    await call.message.answer(
        f"🗑 <b>{title}</b> o'chirilsinmi?\n\n"
        "Havola ishlamay qoladi va ko'rish statistikasi ham o'chadi.\n"
        "Saytdagi karta o'z-o'zidan o'chmaydi — uni sayt panelidagi "
        "<b>Filmlar</b> bo'limidan olib tashlang.",
        parse_mode="HTML", reply_markup=kb)
    await call.answer()


@dp.callback_query(F.data.startswith("mdelno:"))
async def on_movie_delete_cancel(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Faqat ustoz uchun", show_alert=True)
        return
    try:
        await call.message.edit_text("❌ O'chirish bekor qilindi.")
    except Exception:
        pass
    await call.answer()


@dp.callback_query(F.data.startswith("mdelok:"))
async def on_movie_delete(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Faqat ustoz uchun", show_alert=True)
        return
    try:
        mid = int(str(call.data or "").split(":", 1)[1])
    except ValueError:
        await call.answer("Xato")
        return
    try:
        rows = supabase.table(MOVIE_TABLE).select("id, token, title").eq("id", mid).limit(1).execute().data or []
    except Exception:
        await call.answer("Bazadan olib bo'lmadi", show_alert=True)
        return
    if not rows:
        await call.answer("Kino allaqachon o'chirilgan", show_alert=True)
        return
    token = str(rows[0].get("token") or "")
    title = str(rows[0].get("title") or "Film")
    try:
        if token:
            supabase.table(MOVIE_VIEW_TABLE).delete().eq("movie_token", token).execute()
        supabase.table(MOVIE_TABLE).delete().eq("id", mid).execute()
    except Exception as e:
        logging.error(f"movie delete #{mid}: {e}")
        await call.answer("O'chirib bo'lmadi", show_alert=True)
        return
    try:
        await call.message.edit_text(
            f"🗑 <b>{html.escape(title)}</b> o'chirildi.\nHavola endi ishlamaydi.",
            parse_mode="HTML")
    except Exception:
        await call.message.answer(f"🗑 {html.escape(title)} o'chirildi.", parse_mode="HTML")
    await call.answer("O'chirildi")


# ============================================================
# O'quvchini Telegram hisobiga ulash (/login) + yordamchilar
# ============================================================
def student_by_chat(chat_id: int):
    """Telegram chat_id bilan ulangan o'quvchini topadi."""
    try:
        rows = supabase.table("students").select("*").eq("telegram_chat_id", chat_id).limit(1).execute().data
        return rows[0] if rows else None
    except Exception as e:
        logging.warning(f"student_by_chat: {e}")
        return None


@dp.message(F.contact)
async def on_contact_shared(message: types.Message):
    """O'quvchi telefon raqamini ulashadi → students.phone ga yoziladi."""
    contact = message.contact
    if contact is None:
        return
    if contact.user_id and message.from_user and contact.user_id != message.from_user.id:
        await message.answer("Iltimos, faqat o'zingizning telefon raqamingizni ulashing.")
        return
    phone = (contact.phone_number or "").strip()
    if not phone:
        await message.answer("Telefon raqamini o'qib bo'lmadi. Qaytadan urinib ko'ring.")
        return
    st = student_by_chat(message.chat.id)
    if not st:
        await message.answer(
            "📱 Raqam qabul qilindi, lekin hisobingiz hali botga ulanmagan.\n"
            "Avval <code>/login &lt;login&gt; &lt;parol&gt;</code> bilan ulang.",
            parse_mode="HTML",
        )
        return
    try:
        supabase.table("students").update({"phone": phone}).eq("id", st["id"]).execute()
    except Exception as e:
        logging.error(f"phone save error: {e}")
        await message.answer("❌ Raqamni saqlashda xatolik. Keyinroq urinib ko'ring.")
        return
    await message.answer(
        "✅ Telefon raqamingiz saqlandi. Parolni tiklashda shu raqamdan foydalanasiz.",
        reply_markup=get_main_keyboard(),
    )


@dp.message(Command("login"))
async def cmd_login(message: types.Message):
    """O'quvchi: /login <login> <parol> — bot va hisobni ulaydi."""
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(
            "🔑 <b>O'quvchi kabineti ulanishi</b>\n\n"
            "Iltimos, shu ko'rinishda yozing:\n"
            "<code>/login jasur 123</code>\n\n"
            "yoki menyudagi <b>🔑 Login orqali ulash</b> tugmasini bosib, "
            "2 qadamda (avval login, so'ng parol) kirining.",
            parse_mode="HTML",
        )
        return
    await attempt_login(message, parts[1], parts[2])


def get_teacher_password() -> str:
    """Ustoz paroli: Supabase bot_settings (key='teacher_password').

    Qator bo'sh yoki topilmasa — eski standart "123" qaytadi.
    Har chaqiriqda bazadan o'qiladi: saytda parol o'zgarsa bot ham darhol
    yangi parolni qabul qiladi.
    """
    value = ""
    try:
        res = (supabase.table("bot_settings").select("value")
               .eq("key", "teacher_password").limit(1).execute().data or [])
        value = str(res[0].get("value") or "").strip() if res else ""
    except Exception as e:
        msg = str(e)
        if "PGRST205" not in msg and "bot_settings" not in msg:
            logging.warning(f"teacher_password o'qishda xato: {e}")
    if not value:
        value = str(getattr(config, "TEACHER_PASSWORD", "") or "").strip() or "123"
    return value


def is_admin_user(user) -> bool:
    """Ustoz akkauntlari (config.ADMIN_IDS) — m_amirov faqat shularga ulanadi."""
    return user is not None and is_admin(getattr(user, "id", None))


async def attempt_login(message: types.Message, login: str, password: str):
    """Login/parolni tekshirib, students.telegram_chat_id ni ulaydi."""
    try:
        # Ustoz tekshiruvi — parol Supabase bot_settings.teacher_password dan olinadi
        if login.lower() == "m_amirov":
            if not is_admin_user(message.from_user):
                logging.warning(
                    f"login: m_amirov urinishi begona akkauntdan "
                    f"({getattr(message.from_user, 'id', None)})"
                )
                await message.answer(
                    "⛔ Bu hisob faqat ustozning shaxsiy Telegram akkauntiga ulanadi."
                )
                return
            if not check_password_match(password, get_teacher_password()):
                await message.answer("❌ Kiritilgan parol noto'g'ri. Qayta urinib ko'ring.", parse_mode="HTML")
                return
            await message.answer("👑 <b>Xush kelibsiz, Muzaffar Amirov!</b>\n\nUstoz hisobingiz ulandi.", reply_markup=admin_reply_keyboard(), parse_mode="HTML")
            return
        # O'quvchini bazadan qidirish
        try:
            res = supabase.table("students").select("*").eq("login", login).execute()
            rows = res.data or []
        except Exception as db_e:
            logging.error(f"login query: {db_e}")
            await message.answer("⚠️ Bazaga ulanib bo'lmadi. Birozdan so'ng qayta urinib ko'ring.")
            return
        if not rows:
            await message.answer(f"❌ <b>'{html.escape(login)}'</b> nomli login topilmadi! Iltimos, to'g'ri login kiriting.", parse_mode="HTML")
            return
        st = rows[0]
        st_pwd = str(st.get("password_hash") or st.get("password") or "").strip()
        entered = str(password).strip()
        if not check_password_match(entered, st_pwd):
            await message.answer("❌ Kiritilgan parol noto'g'ri. Qayta urinib ko'ring.", parse_mode="HTML")
            return
        # Chat ID ulash
        try:
            supabase.table("students").update({"telegram_chat_id": message.from_user.id}).eq("id", st["id"]).execute()
        except Exception as e:
            logging.error(f"login update: {e}")
        pending_logins.pop(message.from_user.id, None)
        st_name = html.escape(str(st.get("name") or login))
        welcome_msg = (
            f"🎉 <b>Xush kelibsiz, {st_name}!</b>\n\n"
            "Hisobingiz muvaffaqiyatli ulandi. Endi speaking topshirishingiz va baholaringizni ko'rishingiz mumkin."
        )
        # Xabarni kafolatlangan holda yuborish
        try:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🚀 Shaxsiy Kabinetga kirish", web_app=WebAppInfo(url=config.WEBAPP_URL))]
            ])
            await message.answer(welcome_msg, reply_markup=kb, parse_mode="HTML")
        except Exception as kb_err:
            logging.error(f"Inline kb error: {kb_err}")
            await message.answer(welcome_msg, parse_mode="HTML")
        try:
            await message.answer("📋 O'quvchi menyusi:", reply_markup=get_main_keyboard(), parse_mode="HTML")
        except Exception:
            pass
    except Exception as e:
        logging.error(f"attempt_login fatal: {e}")
        await message.answer(f"⚠️ Xatolik yuz berdi: {e}")


async def _login_exists(login: str) -> bool:
    '''Login bazada bormi (ustoz uchun m_amirov doim mavjud).'''
    if str(login).lower() == "m_amirov":
        return True
    try:
        res = supabase.table("students").select("id").eq("login", login).limit(1).execute()
        return bool(res.data)
    except Exception as e:
        logging.error(f"_login_exists: {e}")
        return False


async def _finish_login_password(message: types.Message, uid: int, login: str, password: str):
    '''2-qadam: parolni tekshirib, hisobni ulaydi yoki qayta so'raydi.'''
    pwd = str(password).strip()
    if str(login).lower() == "m_amirov":
        if not is_admin_user(message.from_user):
            pending_logins.pop(uid, None)
            logging.warning(
                f"login(2-qadam): m_amirov urinishi begona akkauntdan ({uid})"
            )
            await message.answer(
                "⛔ Bu hisob faqat ustozning shaxsiy Telegram akkauntiga ulanadi."
            )
            return
        if check_password_match(pwd, get_teacher_password()):
            pending_logins.pop(uid, None)
            try:
                await message.answer(
                    "👑 <b>Xush kelibsiz, Muzaffar Amirov!</b>\n\nUstoz hisobingiz ulandi.",
                    reply_markup=admin_reply_keyboard(), parse_mode="HTML",
                )
            except Exception as e:
                logging.error(f"_finish_login_password (admin): {e}")
            return
        await message.answer(
            "❌ <b>Parol noto'g'ri!</b>\nIltimos, parolni qaytadan kiriting:",
            parse_mode="HTML",
        )
        return
    try:
        res = supabase.table("students").select("*").eq("login", login).limit(1).execute()
        rows = res.data or []
    except Exception as e:
        logging.error(f"_finish_login_password (query): {e}")
        await message.answer("⚠️ Bazaga ulanib bo'lmadi. Birozdan so'ng qayta urinib ko'ring.")
        return
    if not rows:
        pending_logins[uid] = {"step": "waiting_login"}
        await message.answer(
            "❌ <b>Bunday login topilmadi!</b>\nIltimos, loginingizni tekshirib qaytadan kiriting:",
            parse_mode="HTML",
        )
        return
    st = rows[0]
    st_pwd = str(st.get("password_hash") or st.get("password") or "").strip()
    if not check_password_match(pwd, st_pwd):
        await message.answer(
            "❌ <b>Parol noto'g'ri!</b>\nIltimos, parolni qaytadan kiriting:",
            parse_mode="HTML",
        )
        return
    try:
        supabase.table("students").update({"telegram_chat_id": uid}).eq("id", st["id"]).execute()
    except Exception as e:
        logging.error(f"_finish_login_password (update): {e}")
    pending_logins.pop(uid, None)
    st_name = html.escape(str(st.get("name") or login))
    try:
        await message.answer(
            f"🎉 <b>Xush kelibsiz, {st_name}!</b>\n\n"
            "Hisobingiz muvaffaqiyatli ulandi. Endi speaking topshirishingiz va baholaringizni ko'rishingiz mumkin.",
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error(f"_finish_login_password (welcome): {e}")
    try:
        await message.answer("📋 O'quvchi menyusi:", reply_markup=get_main_keyboard(), parse_mode="HTML")
    except Exception:
        pass


# ============================================================
# O'QUVCHI MENYUSI (ReplyKeyboard tugmalari)
# ============================================================
pending_logins = {}  # chat_id -> {"step": "waiting_login"|"waiting_password", "login": ...}

LOGIN_STEP1_TEXT = "👤 <b>1-qadam:</b> Iltimos, <b>loginingizni</b> kiriting:"


async def start_login_flow_send(chat_id: int):
    '''1-qadamni bot orqali yuboradi (inline tugma bosilganda).'''
    pending_logins[chat_id] = {"step": "waiting_login"}
    try:
        await bot.send_message(chat_id, LOGIN_STEP1_TEXT, parse_mode="HTML")
    except Exception as e:
        logging.error(f"start_login_flow_send: {e}")


async def _linked_or_prompt(message: types.Message):
    """Ulangan o'quvchini qaytaradi; ulanmagan bo'lsa yo'riqnoma yuborib None."""
    st = student_by_chat(message.from_user.id)
    if st:
        return st
    await message.answer(
        "🔐 <b>Avval hisobingizni ulang!</b>\n\n"
        "Menyudan <b>🔑 Login orqali ulash</b> tugmasini bosing va login/parolni yuboring "
        "(yoki <code>/login jasur 123</code>).",
        parse_mode="HTML",
    )
    return None


@dp.message(F.text == STUDENT_MENU["login"])
async def btn_student_login(message: types.Message):
    if is_admin(message.from_user.id):
        await message.answer("Bu o'quvchi menyusi — siz allaqachon ustoz sifatida kirdingiz.")
        return
    st = student_by_chat(message.from_user.id)
    if st:
        await message.answer(f"✅ Siz ulangan: <b>{html.escape(str(st.get('name') or ''))}</b>", parse_mode="HTML")
        return
    pending_logins[message.from_user.id] = {"step": "waiting_login"}
    try:
        await message.answer(LOGIN_STEP1_TEXT, parse_mode="HTML")
    except Exception as e:
        logging.error(f"btn_student_login: {e}")


# ---------------- 2 qadamli login: inline tugmalar ----------------
@dp.callback_query(F.data == "start_login")
async def cb_login_start(call: types.CallbackQuery):
    '''[🔑 Login orqali kirish] → 1-qadamni boshlaydi.'''
    try:
        await call.answer()
    except Exception:
        pass
    await start_login_flow_send(call.from_user.id)


@dp.message(F.text == STUDENT_MENU["grades"])
async def btn_student_grades(message: types.Message):
    if is_admin(message.from_user.id):
        await message.answer("Bu o'quvchi menyusi — baholaringiz saytda Muzaffar Amirov panelida.")
        return
    st = await _linked_or_prompt(message)
    if not st:
        return
    try:
        rows = supabase.table("grades").select("date, grade, category")\
            .eq("student_id", st["id"]).order("date", desc=True).limit(50).execute().data or []
    except Exception as e:
        logging.error(f"my grades: {e}")
        await message.answer("⚠️ Baholarni olib bo'lmadi. Birozdan keyin qayta urinib ko'ring.")
        return
    debt = int(st.get("speaking_debt") or 0)
    name = html.escape(str(st.get("name") or "?"))
    if not rows:
        await message.answer(
            f"📊 <b>{name}</b> — natijalar\n\n"
            "🧮 Hozircha baho yo'q.\n"
            f"💰 Speaking qarzi: {debt} ta",
            parse_mode="HTML",
        )
        return
    scores = [int(r.get("grade") or 0) for r in rows if r.get("grade") is not None]
    avg = round(sum(scores) / len(scores), 1) if scores else 0
    lines = [
        f"📊 <b>{name}</b> — natijalar\n",
        f"🧮 <b>O'rtacha baho: {avg}/10</b> ({len(scores)} ta baho)",
        f"💰 <b>Speaking qarzi: {debt} ta</b>\n",
        "So'nggi baholar:",
    ]
    for r in rows[:7]:
        d = _fmt_date(r.get("date"))
        cat = html.escape(str(r.get("category") or ""))
        lines.append(f"• {d} — {r.get('grade')}/10 ({cat})")
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(F.text == STUDENT_MENU["speak"])
async def btn_student_speak(message: types.Message):
    if is_admin(message.from_user.id):
        await message.answer("🎙 Ovozli topshiriklar o'quvchilardan keladi — ular menyudan foydalanadi.")
        return
    st = await _linked_or_prompt(message)
    if not st:
        return
    if st.get("voice_allowed") is False:
        await message.answer(
            "⛔ Kechirasiz! Ustoz hozircha sizga ovozli topshirishga ruxsat bermagan. Darsda topshiring."
        )
        return
    debt = int(st.get("speaking_debt") or 0)
    await message.answer(
        "🎙 <b>Speaking topshirish</b>\n\n"
        "Shu yerga <b>dumaloq video</b> (krujok) yuboring — kamerani yoqib, yuz ko'rinadigan "
        "holda yozing. <b>Ovozli xabar qabul qilinmaydi.</b>\n"
        "Men ustozga yo'llayman va baho qaytganda xabar olasiz.\n\n"
        f"💰 Joriy speaking qarzi: {debt} ta",
        parse_mode="HTML",
    )


# ============================================================
# Speaking Submissions — FAQAT dumaloq video (krujok). Ovozli xabar va oddiy video
# qabul qilinmaydi (faqat ulangan o'quvchi, voice_allowed = true bo'lgandagina).
# ============================================================
def grade_keyboard(sub_id) -> InlineKeyboardMarkup:
    """Ustoz uchun 1-tap baho: [10][9][8][7][6] / [5][4][3][2][1] + [📝 Saytda ochish]."""
    rows = [
        [InlineKeyboardButton(text=str(n), callback_data=f"g:{sub_id}:{n}")
         for n in (10, 9, 8, 7, 6)],
        [InlineKeyboardButton(text=str(n), callback_data=f"g:{sub_id}:{n}")
         for n in (5, 4, 3, 2, 1)],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows + [
        [InlineKeyboardButton(text="❌ Bekor qilish (Qabul qilmaslik)", callback_data=f"reject:{sub_id}")],
        [InlineKeyboardButton(text="📝 Saytda ochish", web_app=WebAppInfo(url=config.WEBAPP_URL))],
    ])


def speaking_caption(student: dict, media_type: str) -> str:
    """Ustozga yuboriladigan kaptor: ism, sinf va joriy speaking qarzi."""
    name = html.escape(str(student.get("name") or "?"))
    cls = html.escape(str(student.get("school_class") or "—"))
    debt = int(student.get("speaking_debt") or 0)
    return (
        "🎙 <b>YANGI SPEAKING TOPSHIRILDI!</b>\n\n"
        f"👤 <b>O'quvchi:</b> {name}\n"
        f"🏫 <b>Sinf:</b> {cls}\n"
        f"💰 <b>Speaking qarzi:</b> {debt} ta\n"
        f"📹 <b>Turi:</b> {media_type.upper()}\n\n"
        "Pastdagi tugmalar bilan 1-tap baho qo'ying yoki 📝 Saytda oching."
    )


async def _send_media_to_teacher(file_id: str, media_type: str, student: dict, sub_id=None):
    """Mediafaylni ustozga yuboradi (baho tugmalari bilan)."""
    # Sayt videolari botga media sifatida yuborilmaydi — faqat saytda baholanadi.
    if is_web_submission({"telegram_file_id": file_id}):
        logging.warning("web speaking media botga yuborilmadi")
        return
    caption = speaking_caption(student, media_type)
    kb = grade_keyboard(sub_id) if sub_id is not None else InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Saytda ochish", web_app=WebAppInfo(url=config.WEBAPP_URL))],
    ])
    for aid in config.ADMIN_IDS:
        try:
            if media_type == "video_note":
                # Krujokka inline tugma ilova bo'lmaydi — matn xabari bilan yuboramiz
                await bot.send_video_note(chat_id=aid, video_note=file_id)
                await bot.send_message(chat_id=aid, text=caption, reply_markup=kb, parse_mode="HTML")
            elif media_type == "video":
                await bot.send_video(chat_id=aid, video=file_id, caption=caption,
                                     reply_markup=kb, parse_mode="HTML")
            else:
                await bot.send_voice(chat_id=aid, voice=file_id, caption=caption,
                                     reply_markup=kb, parse_mode="HTML")
        except Exception as e:
            logging.error(f"speaking -> admin {aid}: {e}")


@dp.message(F.voice | F.video_note | F.video)
async def handle_speaking_submission(message: types.Message):
    user = message.from_user
    # Speaking topshirig'i FAQAT dumaloq video (krujok) ko'rinishida qabul qilinadi.
    if not message.video_note:
        if message.voice:
            await message.answer(
                "⛔ <b>Ovozli xabar qabul qilinmaydi.</b>\n\n"
                "Speaking topshirig'i faqat <b>dumaloq video</b> (krujok) ko'rinishida yuboriladi. "
                "Kamerani yoqib, dumaloq video yozib yuboring.",
                parse_mode="HTML",
            )
        else:
            await message.answer(
                "⛔ <b>Oddiy video qabul qilinmaydi.</b>\n\n"
                "Speaking topshirig'i faqat <b>dumaloq video</b> (krujok) ko'rinishida yuboriladi.",
                parse_mode="HTML",
            )
        return
    media_type = "video_note"
    file_id = message.video_note.file_id

    # 1) O'quvchi ulanganmi?
    student = student_by_chat(user.id)
    if not student:
        await message.answer(
            "🔐 <b>Avval hisobingizni ulang!</b>\n\n"
            "Menyudan <b>🔑 Login orqali ulash</b> tugmasini bosing yoki shunday yozing: <code>/login jasur 123</code>\n"
            "(Login va parolingizni o'quvchi kabinetasidan oling)",
            parse_mode="HTML",
        )
        return

    # 2) Muzaffar Amirov ruxsat berganmi? (students.voice_allowed)
    if student.get("voice_allowed") is False:
        await message.answer(
            "⛔ Kechirasiz! Ustoz hozircha sizga ovozli topshirishga ruxsat bermagan. Darsda topshiring."
        )
        return

    # 3) Supabase'ga yozish — TOPSHIRISH SPEAKING QARZINI HECH QACHON OSHIRMAYDI!
    #    (mantiq: qarzni faqat BAHOLASH kamaytiradi — botda yoki saytda)
    sub_id = None
    try:
        res = supabase.table("speaking_submissions").insert({
            "student_id": student["id"],
            "media_type": media_type,
            "telegram_file_id": file_id,
            "status": "kutilmoqda",
        }).select("id").execute()
        if res.data:
            sub_id = res.data[0].get("id")
    except Exception as e:
        logging.error(f"Supabase error (speaking_submissions): {e}")

    # 4) Ustozga yuborish (ism, sinf, qarz + 1-tap baho tugmalari bilan)
    try:
        await _send_media_to_teacher(file_id, media_type, student, sub_id)
    except Exception as e:
        logging.error(f"forward to teacher: {e}")

    await message.reply(
        "✅ <b>Qabul qilindi!</b>\nSpeaking vazifangiz Muzaffar Amirovga yuborildi. Muzaffar Amirov tekshirib baho qo'yishi bilan speaking qarzingiz kamayadi.",
        parse_mode="HTML",
    )


# ---------------- Ustoz: 1-tap baho (Telegramda) ----------------
@dp.callback_query(F.data.startswith("g:"))
async def on_grade_tap(call: types.CallbackQuery):
    """Ustoz [9] bosadi → baho jurnalga, qarz −1, o'quvchiga xabar."""
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    try:
        _p = call.data.split(":")
        sub_id, score = int(_p[1]), int(_p[2])
        if not (1 <= score <= 10):
            raise ValueError("score 1..10")
    except Exception:
        await call.answer("Noto'g'ri baho", show_alert=True)
        return

    try:
        subs = supabase.table("speaking_submissions").select(
            "id, student_id, status, media_type, telegram_file_id, created_at"
        ).eq("id", sub_id).limit(1).execute().data
    except Exception as e:
        logging.error(f"grade load sub: {e}")
        await call.answer("Bazaga ulanib bo'lmadi", show_alert=True)
        return
    if not subs:
        await call.answer("Topshirik topilmadi", show_alert=True)
        return
    sub = subs[0]
    if is_web_submission(sub):
        await call.answer("Sayt videosi faqat saytda baholanadi", show_alert=True)
        return
    if sub.get("status") == "baholandi":
        await call.answer(f"Bu topshirik allaqachon baholangan ({sub.get('score')}/10)", show_alert=True)
        return

    # O'quvchi HAR BIR tapda to'g'ridan-to'g'ri Supabase'dan o'qiladi
    # (in-memory lug'at/kesh ishlatilmaydi) — telegram_chat_id ham shu yangi qatordan.
    try:
        studs = supabase.table("students").select("id, name, school_class, speaking_debt, telegram_chat_id").\
            eq("id", sub["student_id"]).limit(1).execute().data
    except Exception as e:
        logging.error(f"grade load student: {e}")
        await call.answer("O'quvchi topilmadi", show_alert=True)
        return
    if not studs:
        await call.answer("O'quvchi topilmadi", show_alert=True)
        return
    st = studs[0]

    gdate = (str(sub.get("created_at") or "")[:10]) or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # 1) Bahoni jurnalga yozish (sinfmodel: bitta kunda bitta baho)
    try:
        supabase.table("grades").delete().eq("student_id", st["id"]).eq("date", gdate).execute()
        supabase.table("grades").insert({
            "student_id": st["id"], "date": gdate, "grade": score,
            "category": "Speaking", "note": "Speaking (Telegram)",
        }).execute()
    except Exception as e:
        logging.error(f"grade insert: {e}")

    # 2) Speaking qarzini −1 (faqat birinchi marta)
    debt_before = int(st.get("speaking_debt") or 0)
    debt_after = max(0, debt_before - 1)
    try:
        supabase.table("students").update({"speaking_debt": debt_after}).eq("id", st["id"]).execute()
    except Exception as e:
        logging.error(f"debt update: {e}")

    # 3) Topshirikni baholandi deb belgilash
    try:
        supabase.table("speaking_submissions").update(
            {"status": "baholandi", "score": score}
        ).eq("id", sub_id).execute()
    except Exception as e:
        logging.error(f"sub update: {e}")

    # 4) O'quvchiga xabar (telegram_chat_id — Supabase qatordan)
    chat_id = st.get("telegram_chat_id")
    notified = False
    if chat_id:
        try:
            if debt_after < debt_before:
                note = (f"🎉 Muzaffar Amirov sizga {score}/10 ball qo'ydi! "
                        "Speaking qarzingiz 1 taga kamaydi.")
            else:
                note = (f"🎉 Muzaffar Amirov sizga {score}/10 ball qo'ydi! "
                        "Speaking qarzingiz yo'q.")
            await bot.send_message(chat_id=int(chat_id), text=note)
            notified = True
        except Exception as e:
            logging.error(f"notify student {chat_id}: {e}")

    # 5) Ustozga tasdiq (xabar yangilanadi)
    name = html.escape(str(st.get("name") or "?"))
    if debt_after < debt_before:
        done_text = ("✅ <b>Baholandi!</b> Speaking qarzi 1 taga kamaytirildi.\n"
                     f"{name} — {score}/10\n💰 Qarz: {debt_before} → {debt_after} ta")
    else:
        done_text = ("✅ <b>Baholandi!</b>\n"
                     f"{name} — {score}/10\n💰 Qarz: {debt_after} ta (qarz yo'q — kamaymadi)")
    if not notified:
        done_text += "\n⚠️ O'quvchi Telegramga ulanmagan — xabar yuborilmadi."
    try:
        if call.message.caption is not None:
            await call.message.edit_caption(caption=done_text, parse_mode="HTML")
        else:
            await call.message.edit_text(done_text, parse_mode="HTML")
    except Exception:
        pass
    await call.answer(f"✅ {score} ball qo'yildi")


# ---------------- Ustoz: speakingni bekor qilish (qabul qilmaslik) ----------------
@dp.callback_query(F.data.startswith("reject:"))
async def on_reject_tap(call: types.CallbackQuery):
    '''Ustoz [❌ Bekor qilish] bosadi → status='rad_etildi'.

    MUHIM: speaking qarzi (speaking_debt) KAMAYMAYDI va
    grades jadvaliga HECH QANDAY baho yozilmaydi!
    '''
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    try:
        sub_id = int(call.data.split(":", 1)[1])
    except Exception:
        await call.answer("Noto'g'ri so'rov", show_alert=True)
        return

    try:
        subs = supabase.table("speaking_submissions").select(
            "id, student_id, status, media_type, telegram_file_id, created_at"
        ).eq("id", sub_id).limit(1).execute().data
    except Exception as e:
        logging.error(f"reject load sub: {e}")
        await call.answer("Bazaga ulanib bo'lmadi", show_alert=True)
        return
    if not subs:
        await call.answer("Topshirik topilmadi", show_alert=True)
        return
    sub = subs[0]
    if is_web_submission(sub):
        await call.answer("Sayt videosi faqat saytda baholanadi", show_alert=True)
        return
    if sub.get("status") == "rad_etildi":
        await call.answer("Bu topshirik allaqachon bekor qilingan", show_alert=True)
        return
    if sub.get("status") == "baholandi":
        await call.answer("Bu topshirik allaqachon baholangan", show_alert=True)
        return

    try:
        studs = supabase.table("students").select("id, name, school_class, speaking_debt, telegram_chat_id").\
            eq("id", sub["student_id"]).limit(1).execute().data
    except Exception as e:
        logging.error(f"reject load student: {e}")
        await call.answer("O'quvchi topilmadi", show_alert=True)
        return
    if not studs:
        await call.answer("O'quvchi topilmadi", show_alert=True)
        return
    st = studs[0]
    debt = int(st.get("speaking_debt") or 0)

    # 1) Faqat status yangilanadi: qarz o'zgarmaydi, baho yozilmaydi
    try:
        supabase.table("speaking_submissions").update(
            {"status": "rad_etildi"}
        ).eq("id", sub_id).execute()
    except Exception as e:
        logging.error(f"reject sub update: {e}")

    # 2) O'quvchiga aynan specdagi xabar
    chat_id = st.get("telegram_chat_id")
    if chat_id:
        try:
            await bot.send_message(
                chat_id=int(chat_id),
                text="<b>SPEAKING BEKOR QILINDI ❌</b>\n\n"
                     "Speaking javobingizda shubhali holat aniqlandi!",
                parse_mode="HTML",
            )
        except Exception as e:
            logging.error(f"reject notify student {chat_id}: {e}")

    # 3) Ustozdagi xabar matni/kaptori yangilanadi
    student_name = html.escape(str(st.get("name") or "?"))
    done_text = (f"❌ <b>SPEAKING BEKOR QILINDI</b>\n"
                 f"👤 {student_name}\n"
                 f"💰 Qarz o'zgarmadi: {debt} ta")
    try:
        if call.message is not None and call.message.caption is not None:
            await call.message.edit_caption(caption=done_text, parse_mode="HTML")
        else:
            await call.message.edit_text(done_text, parse_mode="HTML")
    except Exception:
        pass
    await call.answer("❌ Topshirik bekor qilindi")


# ============================================================
# Uyga vazifalari: yangi homework → guruh o'quvchilariga xabar
# ============================================================
HW_TEXT = (
    "📚 <b>YANGI UYGA VAZIFA!</b>\n"
    "Guruh: {group_name}\n"
    "Mavzu: {title}\n"
    "Vazifa: {description}\n"
    "Muddati: {due_date}"
)

_last_hw_seen = None  # bot boshlanganda mavjud vazifalar "ko'rilgan" bo'ladi


async def broadcast_homework(row: dict) -> int:
    """Bitta vazifani guruh o'quvchilariga yuboradi (ulanganlarga)."""
    hw_id = row.get("id")
    try:
        groups = supabase.table("groups").select("id, name").eq("id", row.get("group_id")).limit(1).execute().data
        group_name = groups[0]["name"] if groups else "—"
        studs = supabase.table("students").select("id, name, telegram_chat_id")\
            .eq("group_id", row.get("group_id")).execute().data
    except Exception as e:
        logging.warning(f"homework lookup {hw_id}: {e}")
        return 0

    due = _fmt_date(row.get("due_date"))
    text = HW_TEXT.format(
        group_name=html.escape(str(group_name)),
        title=html.escape(str(row.get("title") or "—")),
        description=html.escape(str(row.get("description") or "—")),
        due_date=html.escape(due),
    )
    sent = 0
    for st in studs:
        chat_id = st.get("telegram_chat_id")
        if not chat_id:
            continue
        try:
            await bot.send_message(chat_id=int(chat_id), text=text, parse_mode="HTML",
                               disable_notification=False)  # ovozli (sound)
            sent += 1
        except Exception as e:
            logging.warning(f"homework notify {st.get('id')} -> {chat_id}: {e}")
    return sent


async def hw_tick():
    """Bitta kuzatuv qadamini bajaradi (test qilinadigan mantiq)."""
    global _last_hw_seen
    # Trafikni kamaytirish: har safar butun jadvalni emas, faqat yangi
    # qatorlarni o'qiymiz (id bo'yicha).
    if _last_hw_seen is None:
        # birinchi start: mavjud vazifalarni SPAM qilmaymiz
        last = (supabase.table("homework").select("id").order("id", desc=True)
                .limit(1).execute().data or [])
        _last_hw_seen = int((last[0] or {}).get("id") or 0) if last else 0
        logging.info(f"homework watcher: oxirgi id = {_last_hw_seen}")
        return 0
    rows = (supabase.table("homework")
            .select("id, group_id, title, description, due_date")
            .gt("id", _last_hw_seen).order("id").execute().data or [])
    sent_total = 0
    for row in rows:
        sent_total += await broadcast_homework(row)
        logging.info(f"homework #{row['id']} -> yangi vazifa yuborildi")
        _last_hw_seen = row["id"]
    return sent_total


async def homework_watcher():
    """homework jadvalini kuzatadi: yangi qator → guruhga xabar (faqat yangilar)."""
    await asyncio.sleep(3)
    while True:
        try:
            await hw_tick()
        except Exception as e:
            msg = str(e)
            if "PGRST205" in msg or "homework" in msg:
                logging.warning("homework jadvali topilmadi — supabase.sql ni ishga tushiring (60s dan keyin qayta)")
                await asyncio.sleep(60)
            else:
                logging.warning(f"homework watcher: {e}")
        await _tick_sleep(180)


# ============================================================
# Avtomatik eslatmalar (Toshkent vaqti, UTC+5)
#   1) Uyga vazifa eslatmasi — muddatdan 1 kun oldin, 19:00 da
#      (maktab ham, repetitorlik ham)
#   2) To'lov eslatmasi — har Juma 00:00 da, faqat repetitorlik
#      guruhlaridagi qarzdorlarga
#   3) Bajarilmagan vazifalar eslatmasi — har kuni 08:00 da, faqat
#      repetitorlik guruhlaridagi o'quvchilarga (mock + speaking qarzi)
# ============================================================
REMINDER_TZ = timezone(timedelta(hours=5))   # Asia/Tashkent
HW_REMINDER_HOUR = 19                        # muddatdan 1 kun oldin
PAY_REMINDER_WEEKDAY = 4                     # Juma (dushanba = 0)
PAY_REMINDER_HOUR = 0                        # 00:00
MOCK_DEBT_REMINDER_HOUR = 8                   # har kuni 08:00
REMINDER_TICK_SECONDS = 300

# Shu jarayonda yuborilgan/belgilangan eslatma kalitlari (takror so'rov bo'lmasin)
_reminder_sent: set = set()

HW_REMINDER_TEXT = (
    "⏰ <b>Uyga vazifa eslatmasi</b>\n"
    "<b>Guruh:</b> {group_name}\n"
    "<b>Mavzu:</b> {title}\n"
    "<b>Vazifa:</b> {description}\n"
    "<b>Muddat:</b> {due_date} (ertaga)\n"
    "<b>Uyga vazifani o'z vaqtida topshirishni unutmang!</b>"
)

PAY_REMINDER_TEXT = (
    "💳 <b>To'lov eslatmasi</b>\n"
    "<b>Guruh:</b> {group_name}\n"
    "<b>O'quvchi:</b> {student_name}\n"
    "<b>Oylik to'lov:</b> {fee} so'm\n"
    "<b>Qarzingiz:</b> {debt} so'm\n"
    "<b>Iltimos, to'lovni amalga oshiring. Rahmat!</b>"
)

MOCK_DEBT_REMINDER_TITLE = "📌 <b>Bajarilmagan vazifalar eslatmasi</b>"
MOCK_DEBT_REMINDER_FOOTER = "<b>Berilgan vazifalarni o'z vaqtida topshirishni unutmang!</b>"
MOCK_DEBT_REMINDER_MAX_ITEMS = 12   # bo'limdagi mavzular soni (xabar 4096 belgidan oshmasin)


def reminder_now() -> datetime:
    """Hozirgi Toshkent vaqti."""
    return datetime.now(REMINDER_TZ)


def _is_tutoring_group(row: dict) -> bool:
    """Repetitorlik guruhi: group_type faqat 'school' bo'lsa maktab.

    Saytdagi groupTypeOf() bilan bir xil mantiq — maydoni yo'q eski guruhlar
    repetitorlik hisoblanadi.
    """
    return str((row or {}).get("group_type") or "tutoring").strip().lower() != "school"


def _fmt_date(value) -> str:
    """2026-12-01 → '01.12.2026' (boshqa format o'zgarmaydi)."""
    s = str(value or "").strip()[:10]
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else (s or "—")


def _money(value) -> str:
    """300000 → '300 000'."""
    try:
        return f"{int(float(value or 0)):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "0"


def _reminder_seen(key: str) -> bool:
    """Eslatma avval yuborilganmi (jarayon xotirasi + bot_settings)."""
    if key in _reminder_sent:
        return True
    if _setting_read("reminder_" + key) is not None:
        _reminder_sent.add(key)
        return True
    return False


def _reminder_mark(key: str) -> None:
    """Eslatma yuborildi deb belgilaydi (bot qayta ishga tushsa ham takror yo'q)."""
    _reminder_sent.add(key)
    _setting_write("reminder_" + key, datetime.now(timezone.utc).isoformat())


async def broadcast_homework_reminder(row: dict) -> int:
    """Bitta vazifa uchun guruh o'quvchilariga «Uyga vazifa eslatmasi» yuboradi."""
    hw_id = row.get("id")
    try:
        groups = supabase.table("groups").select("id, name").eq("id", row.get("group_id")).limit(1).execute().data
        group_name = groups[0]["name"] if groups else "—"
        studs = supabase.table("students").select("id, name, telegram_chat_id")\
            .eq("group_id", row.get("group_id")).execute().data
    except Exception as e:
        logging.warning(f"homework reminder lookup {hw_id}: {e}")
        return 0

    due = _fmt_date(row.get("due_date"))
    text = HW_REMINDER_TEXT.format(
        group_name=html.escape(str(group_name)),
        title=html.escape(str(row.get("title") or "—")),
        description=html.escape(str(row.get("description") or "—")),
        due_date=html.escape(due),
    )
    sent = 0
    for st in studs:
        chat_id = st.get("telegram_chat_id")
        if not chat_id:
            continue
        try:
            await bot.send_message(int(chat_id), text=text, parse_mode="HTML",
                                   disable_notification=False)
            sent += 1
        except Exception as e:
            logging.warning(f"homework reminder {st.get('id')} -> {chat_id}: {e}")
    return sent


async def hw_reminder_tick(now: datetime = None) -> int:
    """Muddati ERTAGA bo'lgan vazifalar uchun 19:00 da eslatma yuboradi."""
    now = now or reminder_now()
    if now.hour != HW_REMINDER_HOUR:
        return 0
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    try:
        rows = (supabase.table("homework")
                .select("id, group_id, title, description, due_date")
                .eq("due_date", tomorrow).execute().data or [])
    except Exception as e:
        logging.warning(f"hw_reminder_tick: {e}")
        return 0
    total = 0
    for row in rows:
        key = f"hw_{row.get('id')}_{tomorrow}"
        if _reminder_seen(key):
            continue
        sent = await broadcast_homework_reminder(row)
        _reminder_mark(key)
        total += sent
        logging.info(f"homework #{row.get('id')} -> eslatma {sent} ta o'quvchiga yuborildi")
    return total


async def payment_reminder_tick(now: datetime = None) -> int:
    """Har Juma 00:00 da repetitorlik guruhlaridagi qarzdorlarga to'lov eslatmasi."""
    now = now or reminder_now()
    if now.weekday() != PAY_REMINDER_WEEKDAY or now.hour != PAY_REMINDER_HOUR:
        return 0
    week_key = now.date().isoformat()
    try:
        groups = (supabase.table("groups")
                  .select("id, name, group_type, monthly_fee").execute().data or [])
        students = (supabase.table("students")
                    .select("id, name, group_id, telegram_chat_id, payment_debt")
                    .execute().data or [])
    except Exception as e:
        logging.warning(f"payment_reminder_tick: {e}")
        return 0

    tutoring = {g.get("id"): g for g in groups if _is_tutoring_group(g)}
    sent = 0
    for st in students:
        group = tutoring.get(st.get("group_id"))
        if group is None:
            continue
        try:
            debt = float(st.get("payment_debt") or 0)
        except (TypeError, ValueError):
            debt = 0
        if debt <= 0:
            continue
        chat_id = st.get("telegram_chat_id")
        if not chat_id:
            continue
        key = f"pay_{st.get('id')}_{week_key}"
        if _reminder_seen(key):
            continue
        text = PAY_REMINDER_TEXT.format(
            group_name=html.escape(str(group.get("name") or "—")),
            student_name=html.escape(str(st.get("name") or "—")),
            fee=_money(group.get("monthly_fee")),
            debt=_money(debt),
        )
        try:
            await bot.send_message(int(chat_id), text=text, parse_mode="HTML",
                                   disable_notification=False)
            sent += 1
            _reminder_mark(key)
        except Exception as e:
            logging.warning(f"payment reminder {st.get('id')} -> {chat_id}: {e}")
    if sent:
        logging.info(f"to'lov eslatmasi: {sent} ta qarzdorga yuborildi")
    return sent


def _mock_assignment_defs(rows) -> list:
    """mock_tests qatorlaridan faqat tirik (o'chirilmagan) mock ta'riflari."""
    out = []
    for r in rows or []:
        payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
        if payload.get("deleted") is True:
            continue
        # Eski o'rnatishlarda bu jadvalda natijalar ham saqlanardi — ularni o'tkazib yuboramiz
        if payload.get("kind") and payload.get("kind") != "mock":
            continue
        # Eski yozuvlarda group_ids ustuni bo'sh bo'lishi mumkin — payload'dan olamiz
        raw_groups = r.get("group_ids")
        if not _id_list(raw_groups):
            raw_groups = payload.get("groupIds")
        groups = [g for g in (_group_db_id(x) for x in _id_list(raw_groups)) if g is not None]
        if not groups:
            continue
        cat_key = str(r.get("category") or payload.get("category") or "").strip().lower()
        title = str(r.get("title") or payload.get("title") or "").strip()
        out.append({
            "id": str(r.get("id")),
            "title": title or MOCK_CATEGORY_LABELS.get(cat_key, cat_key.title() or "Mock"),
            "category": cat_key,
            "groups": groups,
        })
    return out


def _mock_attempt_keys(rows) -> set:
    """Bajarilgan mocklar: {(student_id, sid, mock_id)} ko'rinishida."""
    done = set()
    for r in rows or []:
        payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
        if payload.get("kind") == "mock":
            continue
        mock_id = str(payload.get("mockId") or "").strip()
        if not mock_id:
            continue
        sid = str(payload.get("sid") or r.get("sid") or "").strip()
        done.add((mock_id, sid, r.get("student_id")))
    return done


def _mock_attempt_done(done: set, student_id, mock_id: str) -> bool:
    """O'quvchi shu mockni topshirganmi (student_id ustuni yoki sid orqali)."""
    sid = f"s{student_id}"
    return ((mock_id, sid, student_id) in done
            or (mock_id, sid, None) in done
            or (mock_id, "", student_id) in done)


def mock_debt_reminder_text(name: str, sections: dict) -> str:
    """Kunlik eslatma matni: bo'lim nomlari qalin, bajarilganlar kirmaydi."""
    order = list(MOCK_CATEGORY_LABELS.keys())
    keys = [k for k in order if sections.get(k)]
    keys += [k for k in sections if k not in order and sections.get(k)]
    blocks = []
    for key in keys:
        label = MOCK_CATEGORY_LABELS.get(key) or key.title() or "Mock"
        items = [x for x in sections[key] if str(x).strip()]
        shown = items[:MOCK_DEBT_REMINDER_MAX_ITEMS]
        lines = "\n".join(f"• {html.escape(str(x))}" for x in shown)
        rest = len(items) - len(shown)
        if rest > 0:
            lines += f"\n• … yana {rest} ta"
        blocks.append(f"<b>{html.escape(label)}</b>\n{lines}")
    if not blocks:
        return ""
    return (
        f"{MOCK_DEBT_REMINDER_TITLE}\n\n"
        f"Hurmatli <b>{html.escape(str(name or '—'))}</b>, "
        f"quyidagi topshiriqlarni hali bajarmadingiz:\n\n"
        + "\n\n".join(blocks)
        + f"\n\n{MOCK_DEBT_REMINDER_FOOTER}"
    )


async def mock_debt_reminder_tick(now: datetime = None) -> int:
    """Har kuni 08:00 da repetitorlik o'quvchilariga bajarilmagan ishlar ro'yxati.

    Faqat bajarilmagan bo'limlar kiritiladi: guruhga biriktirilgan mock
    testlar (bo'limlar bo'yicha, mavzu nomi bilan) va speaking qarzi.
    """
    now = now or reminder_now()
    if now.hour != MOCK_DEBT_REMINDER_HOUR:
        return 0
    day_key = now.date().isoformat()
    try:
        groups = (supabase.table("groups")
                  .select("id, name, group_type").execute().data or [])
        students = (supabase.table("students")
                    .select("id, name, group_id, telegram_chat_id, speaking_debt")
                    .execute().data or [])
        tests = (supabase.table("mock_tests")
                 .select("id, title, category, group_ids, payload").execute().data or [])
        attempts = (supabase.table("mock_attempts")
                    .select("id, student_id, sid, category, payload").execute().data or [])
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "does not exist" in msg:
            logging.warning("mock debt reminder: jadvallar topilmadi")
            return 0
        logging.warning(f"mock_debt_reminder_tick: {e}")
        return 0

    tutoring = {g.get("id") for g in groups if _is_tutoring_group(g)}
    defs = _mock_assignment_defs(tests)
    done = _mock_attempt_keys(attempts)

    sent = 0
    for st in students:
        group_id = st.get("group_id")
        if group_id not in tutoring:
            continue
        chat_id = st.get("telegram_chat_id")
        if not chat_id:
            continue
        key = f"mockdebt_{st.get('id')}_{day_key}"
        if _reminder_seen(key):
            continue

        sections: dict = {}
        speaking_debt = 0
        try:
            speaking_debt = int(float(st.get("speaking_debt") or 0))
        except (TypeError, ValueError):
            speaking_debt = 0
        if speaking_debt > 0:
            sections.setdefault("speaking", []).append(f"Qarz: {speaking_debt} ta topshiriq")

        for d in defs:
            if group_id not in d["groups"]:
                continue
            if _mock_attempt_done(done, st.get("id"), d["id"]):
                continue
            cat = d["category"] or "mock"
            sections.setdefault(cat, [])
            if d["title"] not in sections[cat]:
                sections[cat].append(d["title"])

        if not sections:
            continue
        text = mock_debt_reminder_text(st.get("name"), sections)
        if not text:
            continue
        try:
            await bot.send_message(int(chat_id), text=text, parse_mode="HTML",
                                   disable_notification=False)
            sent += 1
            _reminder_mark(key)
        except Exception as e:
            logging.warning(f"mock debt reminder {st.get('id')} -> {chat_id}: {e}")
    if sent:
        logging.info(f"bajarilmagan vazifalar eslatmasi: {sent} ta o'quvchiga yuborildi")
    return sent


async def reminders_watcher():
    """Uyga vazifa (19:00), to'lov (Juma 00:00) va kunlik mock/speaking (08:00)."""
    await asyncio.sleep(8)
    while True:
        try:
            await hw_reminder_tick()
            await payment_reminder_tick()
            await mock_debt_reminder_tick()
        except Exception as e:
            logging.warning(f"reminders watcher: {e}")
        await _tick_sleep(REMINDER_TICK_SECONDS)


# ============================================================
# Ovozli topshirish ruxsati — ustoz web ilovada yoqsa, o'quvchiga xabar
# ============================================================
VOICE_ALERT_TEXT = (
    "🎙 <b>Ruxsat berildi!</b>\n\n"
    "<b>Muzaffar Amirov</b> sizga dumaloq video (krujok) orqali "
    "Speaking topshirishga ruxsat berdi.\n"
    "Marhamat, javobingizni shu yerga yuborishingiz mumkin!"
)

_voice_seen: dict = {}  # student_id -> oxirgi voice_allowed holati


async def voice_tick() -> int:
    """voice_allowed false -> true o'tishlarini topib, o'quvchiga xabar yuboradi."""
    global _voice_seen
    try:
        rows = supabase.table("students").select(
            "id, name, voice_allowed, telegram_chat_id"
        ).execute().data or []
    except Exception as e:
        logging.warning(f"voice watcher: {e}")
        return 0

    current = {r["id"]: bool(r.get("voice_allowed")) for r in rows}
    first_run = not _voice_seen
    sent = 0
    for r in rows:
        sid = r["id"]
        allowed = current[sid]
        was = _voice_seen.get(sid)
        # faqat yangi qo'shilgan yoki false -> true o'tishida xabar ketadi
        if not first_run and was is not None and was is False and allowed is True:
            chat_id = r.get("telegram_chat_id")
            if chat_id:
                try:
                    await bot.send_message(chat_id=int(chat_id), text=VOICE_ALERT_TEXT,
                                            parse_mode="HTML", disable_notification=False)  # ovozli (sound)
                    sent += 1
                except Exception as e:
                    logging.warning(f"voice alert {sid} -> {chat_id}: {e}")
    _voice_seen = current
    return sent


async def voice_watcher():
    """students.voice_allowed o'zgarishlarini kuzatadi (ustoz ilovada toggle qilganda)."""
    await asyncio.sleep(3)
    while True:
        try:
            await voice_tick()
        except Exception as e:
            logging.warning(f"voice watcher: {e}")
        await _tick_sleep(120)


# ============================================================
# Tezkor Telegram bildirishnomalar: yangi baho va chat xabari
# Web ilovadagi brauzer bildirishnomalari bilan bir vaqtda ishlaydi.
# disable_notification=False → ovozli (sound) yetkazish
# ============================================================
def grade_alert_text(grade) -> str:
    return f"📚 <b>Muzaffar Amirov: Sizga yangi baho qo'yildi ({grade}/10)!</b>"


def msg_alert_from_teacher(text: str) -> str:
    return "💬 <b>Muzaffar Amirovdan yangi xabar:</b>\n\n" + html.escape(text)


def msg_alert_from_student(name: str, text: str) -> str:
    return f"💬 <b>{html.escape(name)}: Yangi xabar keldi</b>\n\n" + html.escape(text)


async def send_alert(chat_id, text: str) -> bool:
    """Ovozli (sound) tezkor xabar yuboradi; muvaffaqiyatsiz bo'lsa False."""
    if bot is None or not chat_id:
        return False
    try:
        await bot.send_message(chat_id=int(chat_id), text=text, parse_mode="HTML",
                               disable_notification=False)
        return True
    except Exception as e:
        logging.warning(f"alert -> {chat_id}: {e}")
        return False


_last_grade_seen = None
_last_msg_seen = None


async def grade_tick() -> int:
    """Yangi bahoni topib, o'quvchiga tezkor xabar yuboradi (test qilinadigan mantiq)."""
    global _last_grade_seen
    if _last_grade_seen is None:
        # birinchi start: mavjud baholarni SPAM qilmaymiz
        last = (supabase.table("grades").select("id").order("id", desc=True)
                .limit(1).execute().data or [])
        _last_grade_seen = int((last[0] or {}).get("id") or 0) if last else 0
        logging.info(f"grades watcher: oxirgi id = {_last_grade_seen}")
        return 0
    # Faqat yangi baholar o'qiladi (butun jadval har 5 soniyada o'qilmaydi).
    rows = (supabase.table("grades").select("id, student_id, grade, date")
            .gt("id", _last_grade_seen).order("id").execute().data or [])
    sent = 0
    for row in rows:
        _last_grade_seen = row["id"]  # qayta yuborilmaydi
        try:
            studs = supabase.table("students").select("id, telegram_chat_id").\
                eq("id", row["student_id"]).limit(1).execute().data
        except Exception as e:
            logging.warning(f"grades watcher student: {e}")
            continue
        if not studs:
            continue
        if await send_alert(studs[0].get("telegram_chat_id"), grade_alert_text(row.get("grade"))):
            sent += 1
    return sent


async def grades_watcher():
    """grades jadvalini kuzatadi: yangi baho → o'quvchiga tezkor xabar."""
    await asyncio.sleep(3)
    while True:
        try:
            await grade_tick()
        except Exception as e:
            logging.warning(f"grades watcher: {e}")
        await _tick_sleep(60)


async def message_tick() -> int:
    """Yangi chat xabarini qabul qiluvchiga tezkor xabar qiladi (test qilinadigan mantiq)."""
    global _last_msg_seen
    if _last_msg_seen is None:
        # birinchi start: mavjud xabarlarni SPAM qilmaymiz
        last = (supabase.table("messages").select("id").order("id", desc=True)
                .limit(1).execute().data or [])
        _last_msg_seen = int((last[0] or {}).get("id") or 0) if last else 0
        logging.info(f"messages watcher: oxirgi id = {_last_msg_seen}")
        return 0
    # Faqat yangi xabarlar o'qiladi (butun jadval har 5 soniyada o'qilmaydi).
    rows = (supabase.table("messages").select("id, student_id, sender, text")
            .gt("id", _last_msg_seen).order("id").execute().data or [])
    sent = 0
    for row in rows:
        _last_msg_seen = row["id"]  # qayta yuborilmaydi
        sender = row.get("sender")
        text = str(row.get("text") or "")
        if sender == "teacher":
            # Ustoz yozgan → o'quvchiga
            try:
                studs = supabase.table("students").select("id, telegram_chat_id").\
                    eq("id", row["student_id"]).limit(1).execute().data
            except Exception as e:
                logging.warning(f"messages watcher student: {e}")
                continue
            if studs and await send_alert(studs[0].get("telegram_chat_id"),
                                          msg_alert_from_teacher(text)):
                sent += 1
        elif sender == "student":
            # O'quvchi yozgan → ustozga
            try:
                studs = supabase.table("students").select("id, name").\
                    eq("id", row["student_id"]).limit(1).execute().data
            except Exception as e:
                logging.warning(f"messages watcher name: {e}")
                continue
            name = (studs[0].get("name") if studs else None) or "O'quvchi"
            alert_text = msg_alert_from_student(name, text)
            for aid in config.ADMIN_IDS:
                if await send_alert(aid, alert_text):
                    sent += 1
    return sent


async def messages_watcher():
    """messages jadvalini kuzatadi: yangi xabar → qabul qiluvchiga tezkor xabar."""
    await asyncio.sleep(3)
    while True:
        try:
            await message_tick()
        except Exception as e:
            logging.warning(f"messages watcher: {e}")
        await _tick_sleep(60)


# ============================================================
# MOCK TESTLAR: guruhga yuborilganda o'quvchilarga, natija kelganda ustozga
# ============================================================
# Sayt ham telegram_outbox ga yozadi, lekin o'quvchi qurilmasida bu yozuv
# ba'zan yetib bormaydi (mini-app yopilishi, eski kesh va h.k.). Shu sababli
# bot jadvallarni o'zi ham kuzatadi: takroriy xabar ketmasligi uchun avval
# outbox'da shu xabar bor-yo'qligi tekshiriladi (NOTIFY_GRACE_SECONDS kutish).
MOCK_CATEGORY_LABELS = {
    "reading": "Reading",
    "listening": "Listening",
    "writing": "Writing",
    "speaking": "Speaking",
    "grammar": "Grammar",
    "vocabulary": "Vocabulary",
    "podcasts": "Podcasts",
}
MOCK_NEW_TEXT = (
    "📝 <b>YANGI MOCK TEST!</b>\n\n"
    "<b>{title}</b> · {category}\n"
    "Guruh: <b>{group}</b>\n"
    "O'qituvchi: <b>Muzaffar Amirov</b>\n\n"
    "Ilovadagi <b>Mock testlar</b> bo'limidan kirib ishlashingiz mumkin."
)
NOTIFY_GRACE_SECONDS = 20      # sayt outbox yozuviga ulgurishi uchun
OUTBOX_DEDUPE_SECONDS = 1800   # shu vaqt ichida bir xil xabar bo'lsa — takrorlamaymiz


def _setting_read(key):
    """bot_settings dan bitta qiymat (yo'q bo'lsa None)."""
    try:
        rows = (supabase.table("bot_settings").select("value")
                .eq("key", key).limit(1).execute().data or [])
        return rows[0].get("value") if rows else None
    except Exception as e:
        logging.warning(f"settings read {key}: {e}")
        return None


def _setting_write(key, value) -> bool:
    """bot_settings ga kalit/qiymat yozadi (bot qayta ishga tushsa holat saqlanadi)."""
    try:
        supabase.table("bot_settings").upsert(
            {"key": key, "value": str(value)}, on_conflict="key"
        ).execute()
        return True
    except Exception as e:
        logging.warning(f"settings write {key}: {e}")
        return False


def _id_list(value) -> list:
    """jsonb massiv / JSON matn / "g1,g2" — hammasini id ro'yxatiga aylantiradi."""
    if isinstance(value, list):
        raw = value
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
            raw = parsed if isinstance(parsed, list) else []
        except Exception:
            raw = [x for x in re.split(r"[,\s]+", value) if x]
    else:
        raw = []
    out = []
    for x in raw:
        s = str(x).strip()
        if s and s not in out:
            out.append(s)
    return out


def _group_db_id(value):
    """'g17' / 17 / '17' → 17 (groups.id)."""
    s = str(value if value is not None else "").strip()
    if re.fullmatch(r"g\d+", s):
        return int(s[1:])
    return int(s) if s.isdigit() else None


def _iso_age_seconds(value):
    """ISO vaqt → hozirgidan necha soniya o'tgan (aniqlab bo'lmasa None)."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return None


_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _plain_match_text(value) -> str:
    """Taqqoslash uchun matn: HTML teglar va entity'lar olib tashlanadi.

    Sayt xabar matnini esc() bilan yozadi (E'zoza → E&#39;zoza), bot esa
    payload'dagi xom ismni qidiradi. Entity'lar ochilmasa nom topilmay,
    ustozga xabar ikki marta ketadi.
    """
    s = html.unescape(str(value if value is not None else ""))
    s = _HTML_TAG_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.casefold()


def _outbox_has(chat_id, needles, max_age_seconds=OUTBOX_DEDUPE_SECONDS) -> bool:
    """Shu chatga yaqin vaqt ichida aynan shu xabar navbatga qo'yilganmi?

    Sayt allaqachon xabar yozgan bo'lsa, bot ikkinchi marta yubormaydi.
    """
    keys = [_plain_match_text(n) for n in (needles or [])]
    keys = [k for k in keys if k]
    if not keys:
        return False
    # telegram_outbox.chat_id bigint: ustoz uchun "0" sentineli ishlatiladi
    chat_key = 0 if str(chat_id).strip().upper() in ("ADMIN", "0") else str(chat_id)
    try:
        rows = (supabase.table("telegram_outbox").select("text, created_at, status")
                .eq("chat_id", chat_key).order("id", desc=True).limit(30).execute().data or [])
    except Exception as e:
        logging.warning(f"outbox dedupe {chat_id}: {e}")
        return False
    for r in rows:
        age = _iso_age_seconds(r.get("created_at"))
        if age is not None and age > max_age_seconds:
            continue
        text = _plain_match_text(r.get("text"))
        # Navbatdan yuborilmagan (failed) xabar bildirishnomani to'smasin.
        if str(r.get("status") or "").lower() == "failed":
            continue
        if all(k in text for k in keys):
            return True
    return False


async def mock_students_broadcast(row: dict, group_ids) -> int:
    """Mock test guruh o'quvchilariga (Telegram ulanganlariga) yuboriladi."""
    ids = [g for g in (_group_db_id(x) for x in (group_ids or [])) if g is not None]
    if not ids:
        return 0
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    title = str(row.get("title") or payload.get("title") or "Mock test")
    cat_key = str(row.get("category") or payload.get("category") or "")
    category = MOCK_CATEGORY_LABELS.get(cat_key, cat_key.title() or "Mock")
    try:
        groups = supabase.table("groups").select("id, name").in_("id", ids).execute().data or []
        studs = (supabase.table("students").select("id, name, telegram_chat_id")
                 .in_("group_id", ids).execute().data or [])
    except Exception as e:
        logging.warning(f"mock broadcast lookup: {e}")
        return 0
    names = {g.get("id"): g.get("name") for g in groups}
    group_name = ", ".join(str(names.get(i) or f"#{i}") for i in ids)
    text = MOCK_NEW_TEXT.format(
        title=html.escape(title),
        category=html.escape(category),
        group=html.escape(group_name),
    )
    sent = 0
    for st in studs:
        chat_id = st.get("telegram_chat_id")
        if not chat_id:
            continue
        if _outbox_has(chat_id, ["YANGI MOCK TEST", title]):
            continue  # sayt allaqachon yuborgan
        try:
            await bot.send_message(chat_id=int(chat_id), text=text,
                                   parse_mode="HTML", disable_notification=False)
            sent += 1
        except Exception as e:
            logging.warning(f"mock notify {st.get('id')} -> {chat_id}: {e}")
    return sent


_MOCK_TESTS_STATE_KEY = "mock_tests_state"
_mock_tests_state = None  # mock id -> biriktirilgan guruhlar (oxirgi holat)


def _mock_row_group_ids(row: dict) -> list:
    """mock_tests qatoridagi guruhlar: group_ids ustuni bo'sh bo'lsa payload'dan.

    Eski yozuvlarda ustun bo'sh qolgan, guruh esa faqat payload.groupIds'da.
    Fallback bo'lmasa, ustun keyin to'lganda ESKI guruhlar ham "yangi" bo'lib
    ko'rinib, ularga bildirishnoma qayta ketardi.
    """
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    raw = row.get("group_ids")
    if not _id_list(raw):
        raw = payload.get("groupIds")
    return _id_list(raw)


async def mock_tests_tick() -> int:
    """Yangi mock yoki guruhga yangi biriktirilgan mock → o'quvchilarga xabar."""
    global _mock_tests_state
    try:
        rows = (supabase.table("mock_tests")
                .select("id, title, category, group_ids, payload, updated_at")
                .execute().data or [])
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "mock_tests" in msg:
            return 0
        logging.warning(f"mock tests watcher: {e}")
        return 0

    if _mock_tests_state is None:
        stored = _setting_read(_MOCK_TESTS_STATE_KEY)
        if stored is None:
            # Birinchi ishga tushish: mavjud mocklarni SPAM qilmaymiz
            _mock_tests_state = {str(r.get("id")): _mock_row_group_ids(r) for r in rows}
            _setting_write(_MOCK_TESTS_STATE_KEY, json.dumps(_mock_tests_state))
            logging.info(f"mock tests watcher: {len(rows)} ta mavjud mock ko'rib chiqildi")
            return 0
        try:
            parsed = json.loads(stored)
            _mock_tests_state = parsed if isinstance(parsed, dict) else {}
        except Exception:
            _mock_tests_state = {}

    current_ids = set()
    changed = False
    sent = 0
    for r in rows:
        mid = str(r.get("id"))
        current_ids.add(mid)
        groups = _mock_row_group_ids(r)
        prev = _mock_tests_state.get(mid)
        if prev is None:
            new_groups = groups
        else:
            have = {str(x) for x in _id_list(prev)}
            new_groups = [g for g in groups if str(g) not in have]
        if not new_groups:
            if prev is None:
                _mock_tests_state[mid] = groups
                changed = True
            continue
        age = _iso_age_seconds(r.get("updated_at"))
        if age is not None and age < NOTIFY_GRACE_SECONDS:
            continue  # keyingi qadamda qayta tekshiriladi (sayt outbox yozishga ulgursin)
        sent += await mock_students_broadcast(r, new_groups)
        _mock_tests_state[mid] = groups
        changed = True

    for mid in list(_mock_tests_state.keys()):
        if mid not in current_ids:
            _mock_tests_state.pop(mid, None)
            changed = True
    if changed:
        _setting_write(_MOCK_TESTS_STATE_KEY, json.dumps(_mock_tests_state))
    return sent


async def mock_tests_watcher():
    await asyncio.sleep(5)
    while True:
        try:
            await mock_tests_tick()
        except Exception as e:
            logging.warning(f"mock tests watcher loop: {e}")
        await _tick_sleep(180)


_MOCK_ATTEMPTS_SEEN_KEY = "mock_attempts_seen"
_mock_attempts_seen = None  # oxirgi yuborilgan natijalar id'lari (takror yubormaslik)


def _mock_attempt_notice(row: dict) -> tuple:
    """Yangi mock natijasi uchun matn: (text, name, title — dedupe uchun)."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    name = str(payload.get("studentName") or "—")
    cls = str(payload.get("gradeClass") or "—")
    group = str(payload.get("groupName") or "—")
    cat_key = str(payload.get("category") or row.get("category") or "")
    category = MOCK_CATEGORY_LABELS.get(cat_key, cat_key.title())
    title = str(payload.get("mockTitle") or category or "Mock")
    score = payload.get("score")
    total = payload.get("total")
    percent = payload.get("percent")
    status = str(payload.get("status") or "")
    # Podcast/reading kabi avtomatik tekshiriladiganlarda ball bo'lsa,
    # "pending" holati natijani yashirmasin (u faqat yozma/speaking uchun).
    if score is None or (cat_key in ("writing", "speaking") and status in ("pending", "")):
        result = "Baholanmoqda"
    else:
        result = f"{int(score)}/{int(total or 0)} · {int(percent or 0)}%"
    mock_line = title + (f" · {category}" if category else "")
    text = (
        "📝 <b>YANGI MOCK NATIJASI!</b>\n\n"
        f"👤 <b>O'quvchi:</b> {html.escape(name)}\n"
        f"🏫 <b>Sinf:</b> {html.escape(cls)}\n"
        f"👥 <b>Guruh:</b> {html.escape(group)}\n"
        f"📘 <b>Mock:</b> {html.escape(mock_line)}\n"
        f"📊 <b>Natija:</b> {html.escape(result)}\n\n"
        "Javoblar tahlilini ilovadagi <b>Mock testlar</b> bo'limida ko'ring."
    )
    return text, name, title


async def mock_attempts_tick() -> int:
    """Yangi mock urinishi → ustoz (admin) Telegramiga bildirishnoma."""
    global _mock_attempts_seen
    try:
        rows = (supabase.table("mock_attempts")
                .select("id, student_id, sid, category, payload, created_at, updated_at")
                .order("updated_at", desc=True).limit(50).execute().data or [])
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "mock_attempts" in msg:
            return 0
        logging.warning(f"mock attempts watcher: {e}")
        return 0

    if _mock_attempts_seen is None:
        stored = _setting_read(_MOCK_ATTEMPTS_SEEN_KEY)
        if stored is None:
            # Birinchi start: eski urinishlarni SPAM qilmaymiz, lekin hozir
            # tugagan (grace ichida) urinishlar baribir yuboriladi.
            seed = [str(r.get("id")) for r in rows
                    if (_iso_age_seconds(r.get("updated_at")) or 0) > NOTIFY_GRACE_SECONDS]
            _mock_attempts_seen = seed
            _setting_write(_MOCK_ATTEMPTS_SEEN_KEY, json.dumps(seed[-500:]))
            logging.info(f"mock attempts watcher: {len(seed)} ta eski natija ko'rib chiqildi")
        else:
            try:
                parsed = json.loads(stored)
                _mock_attempts_seen = [str(x) for x in parsed] if isinstance(parsed, list) else []
            except Exception:
                _mock_attempts_seen = []

    # Eng eskisidan boshlab yuriladi — ro'yxat oxirida eng yangilari qoladi
    rows = list(reversed(rows))
    seen_list = [str(x) for x in (_mock_attempts_seen or [])]
    seen = set(seen_list)
    sent = 0
    changed = False
    for r in rows:
        rid = str(r.get("id"))
        if rid in seen:
            continue
        age = _iso_age_seconds(r.get("updated_at"))
        if age is not None and age < NOTIFY_GRACE_SECONDS:
            continue  # keyingi qadamda
        text, name, title = _mock_attempt_notice(r)
        if not _outbox_has("ADMIN", ["YANGI MOCK NATIJASI", name, title]):
            for aid in config.ADMIN_IDS:
                try:
                    await bot.send_message(chat_id=aid, text=text, parse_mode="HTML",
                                           disable_notification=False,
                                           reply_markup=admin_reply_keyboard())
                    sent += 1
                except Exception as e:
                    logging.warning(f"mock result notify {aid}: {e}")
        seen_list.append(rid)
        seen.add(rid)
        changed = True
    if changed:
        _mock_attempts_seen = seen_list[-500:]
        _setting_write(_MOCK_ATTEMPTS_SEEN_KEY, json.dumps(_mock_attempts_seen))
    return sent


async def mock_attempts_watcher():
    await asyncio.sleep(6)
    while True:
        try:
            await mock_attempts_tick()
        except Exception as e:
            logging.warning(f"mock attempts watcher loop: {e}")
        await _tick_sleep(180)


# ============================================================
# Saytda yozilgan speaking videosi → ustozga bildirishnoma
# ============================================================
_SPEAKING_SEEN_KEY = "speaking_web_seen"
_speaking_seen = None


def _is_web_speaking(row: dict) -> bool:
    """Saytdan yuborilgan speaking (R2 havolasi yoki media_url ustuni)."""
    if row.get("media_url"):
        return True
    fid = str(row.get("telegram_file_id") or "").strip().lower()
    return fid == "web" or fid.startswith("http://") or fid.startswith("https://")


async def _web_speaking_notice(row: dict) -> int:
    student = {"id": row.get("student_id"), "name": "O'quvchi", "school_class": "—"}
    group_name = "—"
    try:
        studs = (supabase.table("students")
                 .select("id, name, school_class, group_id")
                 .eq("id", row.get("student_id")).limit(1).execute().data or [])
        if studs:
            student = studs[0]
            if student.get("group_id") is not None:
                g = (supabase.table("groups").select("name")
                     .eq("id", student["group_id"]).limit(1).execute().data or [])
                if g:
                    group_name = str(g[0].get("name") or "—")
    except Exception as e:
        logging.warning(f"web speaking lookup: {e}")
    name = str(student.get("name") or "O'quvchi")
    text = (
        "<b>Yangi sayt speaking videosi</b>\n\n"
        f"O'quvchi: <b>{html.escape(name)}</b>\n"
        f"Guruh: <b>{html.escape(group_name)}</b>\n\n"
        "Video saytda saqlandi. Uni faqat <b>Speaking slotlari</b> bo'limida "
        "ko'ring va baholang."
    )
    if _outbox_has("ADMIN", ["Yangi sayt speaking videosi", name]):
        return 0  # sayt allaqachon yozgan
    sent = 0
    for aid in config.ADMIN_IDS:
        try:
            await bot.send_message(chat_id=aid, text=text, parse_mode="HTML",
                                   disable_notification=False)
            sent += 1
        except Exception as e:
            logging.warning(f"web speaking notify {aid}: {e}")
    return sent


async def speaking_web_tick() -> int:
    global _speaking_seen
    cols = "id, student_id, media_type, telegram_file_id, status, created_at"
    try:
        try:
            rows = (supabase.table("speaking_submissions")
                    .select(cols + ", media_url")
                    .order("id", desc=True).limit(50).execute().data or [])
        except Exception:
            rows = (supabase.table("speaking_submissions")
                    .select(cols).order("id", desc=True).limit(50).execute().data or [])
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "speaking_submissions" in msg:
            return 0
        logging.warning(f"speaking web watcher: {e}")
        return 0

    rows = [r for r in rows if _is_web_speaking(r)]
    if _speaking_seen is None:
        stored = _setting_read(_SPEAKING_SEEN_KEY)
        if stored is None:
            seed = [int(r["id"]) for r in rows
                    if (_iso_age_seconds(r.get("created_at")) or 0) > NOTIFY_GRACE_SECONDS]
            _speaking_seen = seed
            _setting_write(_SPEAKING_SEEN_KEY, json.dumps(seed[-500:]))
            logging.info(f"speaking web watcher: {len(seed)} ta eski video ko'rib chiqildi")
        else:
            try:
                parsed = json.loads(stored)
                _speaking_seen = [int(x) for x in parsed] if isinstance(parsed, list) else []
            except Exception:
                _speaking_seen = []

    seen = {int(x) for x in _speaking_seen}
    sent = 0
    changed = False
    for r in rows:
        try:
            rid = int(r["id"])
        except (TypeError, ValueError):
            continue
        if rid in seen:
            continue
        age = _iso_age_seconds(r.get("created_at"))
        if age is not None and age < NOTIFY_GRACE_SECONDS:
            continue
        sent += await _web_speaking_notice(r)
        seen.add(rid)
        changed = True
    if changed:
        _speaking_seen = sorted(seen)[-500:]
        _setting_write(_SPEAKING_SEEN_KEY, json.dumps(_speaking_seen))
    return sent


async def speaking_web_watcher():
    await asyncio.sleep(7)
    while True:
        try:
            await speaking_web_tick()
        except Exception as e:
            logging.warning(f"speaking web watcher loop: {e}")
        await _tick_sleep(120)


# ============================================================
# Zaxira (backup / restore) — Supabase
# ============================================================
BACKUP_TABLES = ["groups", "students", "attendance", "grades", "messages", "speaking_submissions", "audio_submissions", "homework"]
RESTORE_PLAN = [
    ("groups", ["id", "name", "days", "time"]),
    ("students", ["id", "name", "school_class", "group_id", "login", "password", "speaking_debt"]),
    ("attendance", ["id", "student_id", "date", "status"]),
    ("grades", ["id", "student_id", "date", "grade", "category", "note"]),
    ("messages", ["id", "student_id", "sender", "text", "created_at"]),
    ("speaking_submissions", ["id", "media_type", "telegram_file_id", "status", "created_at"]),
    ("audio_submissions", ["id", "student_id", "date", "url", "status", "score", "feedback", "created_at"]),
    ("homework", ["id", "group_id", "title", "description", "due_date", "created_at"]),
]
pending_restore_file = {}

BACKUP_LABELS = {
    "groups": "Guruhlar",
    "students": "O'quvchilar",
    "attendance": "Davomat",
    "grades": "Baholar",
    "messages": "Xabarlar",
    "speaking_submissions": "Speaking topshiriklari",
    "audio_submissions": "Ovozli topshiriklar",
    "homework": "Uyga vazifalar",
}


def backup_filename() -> str:
    """english_crm_backup_YYYY-MM-DD.json"""
    return f"english_crm_backup_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.json"


def _to_int(v):
    """g1/s3 kabi lokal idlarni ham raqamga aylantiradi."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(re.sub(r"^[gs]", "", str(v)))
    except (TypeError, ValueError):
        return None


def fetch_all_backup() -> dict:
    """Barcha jadvallarni olib, JSON uchun lug'at qaytaradi (o'qish only)."""
    out = {}
    for t in BACKUP_TABLES:
        try:
            out[t] = supabase.table(t).select("*").execute().data or []
        except Exception as e:
            logging.warning(f"Backup {t}: {e}")
            out[t] = []
    return out


def prepare_restore(data: dict) -> dict:
    """Zaxira qatorlarini tayyorlaydi (pure funksiya — DB'siz test qilinadi):
    id raqamga aylantiriladi, FK mosligi tekshiriladi, yaroqsiz qatorlar tashlanadi."""
    group_ids = {_to_int(g.get("id")) for g in (data.get("groups") or []) if isinstance(g, dict)} - {None}
    student_ids = {_to_int(x.get("id")) for x in (data.get("students") or []) if isinstance(x, dict)} - {None}

    prepared = {}
    for table, cols in RESTORE_PLAN:
        rows = []
        for r in (data.get(table) or []):
            if not isinstance(r, dict):
                continue
            row = {c: r[c] for c in cols if c in r}
            if "id" in row:
                n = _to_int(row["id"])
                if n is None:
                    del row["id"]
                else:
                    row["id"] = n
            if "group_id" in row and row["group_id"] is not None:
                n = _to_int(row["group_id"])
                row["group_id"] = n if n in group_ids else None
            if "student_id" in row:
                n = _to_int(row["student_id"])
                if n not in student_ids:
                    continue  # yo'q o'quvchiga bog'langan qator — tashlanadi
                row["student_id"] = n
            rows.append(row)
        prepared[table] = rows
    return prepared


def restore_backup(data: dict) -> dict:
    """Zaxirani Supabase'ga qayta tiklaydi: avval O'CHIRISH (bog'liq jadvallardan),
    keyin ID saqlanib qayta YOZISH. Har jadval uchun son qaytaradi."""
    for t in ["messages", "grades", "attendance", "speaking_submissions", "audio_submissions", "homework", "students", "groups"]:
        try:
            supabase.table(t).delete().gte("id", 0).execute()
        except Exception as e:
            logging.warning(f"Restore delete {t}: {e}")

    prepared = prepare_restore(data)
    counts = {}
    for table, _cols in RESTORE_PLAN:
        rows = prepared.get(table) or []
        if not rows:
            counts[table] = 0
            continue
        try:
            supabase.table(table).insert(rows).execute()
            counts[table] = len(rows)
        except Exception as e:
            logging.error(f"Restore insert {table}: {e}")
            counts[table] = -1
    return counts


async def send_backup_document(chat_id: int = None):
    """Barcha jadvallarni timestamped JSON fayl sifatida yuboradi (faqat ustoz).

    chat_id berilmasa — config.ADMIN_IDS dagi barcha adminlarga yuboriladi.
    """
    data = fetch_all_backup()
    payload = {
        "app": "english-tutor",
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(data)
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fname = backup_filename()
    counts = {t: len(data.get(t) or []) for t in BACKUP_TABLES}
    summary = "\n".join(
        f"• {BACKUP_LABELS.get(t, t)}: {counts.get(t, 0)} ta" for t in BACKUP_TABLES
    )
    caption = (
        f"💾 <b>Zaxira tayyor — {fname}</b>\n\n"
        f"👦 O'quvchilar: {counts.get('students', 0)} ta\n"
        f"👥 Guruhlar: {counts.get('groups', 0)} ta\n"
        f"⭐ Baholar: {counts.get('grades', 0)} ta\n\n"
        f"{summary}\n\n"
        "Qayta tiklash uchun shu faylni menga qayta yuboring "
        "(yoki /restore yozing) — tasdiq tugmasini ko'rsataman."
    )
    targets = [chat_id] if chat_id else list(config.ADMIN_IDS)
    for target in targets:
        try:
            await bot.send_document(
                chat_id=target,
                document=BufferedInputFile(raw, filename=fname),
                caption=caption,
                parse_mode="HTML",
            )
        except Exception as e:
            logging.error(f"backup -> {target}: {e}")


@dp.message(Command("backup"))
async def cmd_backup(message: types.Message):
    """Zaxirani JSON fayl sifatida ADMIN_ID ga yuboradi (faqat ustoz)."""
    if not is_admin(message.from_user.id):
        await message.answer("Kechirasiz, bu buyruq faqat Muzaffar Amirov uchun mavjud.")
        return
    await send_backup_document()


@dp.callback_query(F.data == "backup_req")
async def on_backup_button(call: types.CallbackQuery):
    """ /start dagi '📥 Barcha ma'lumotlarni yuklab olish (Backup)' tugmasi. """
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    await call.answer("Zaxira tayyorlanmoqda...")
    try:
        await send_backup_document()
    except Exception as e:
        logging.error(f"Backup button error: {e}")
        try:
            await call.message.reply(f"❌ Zaxira tayyorlashda xatolik: {e}")
        except Exception:
            pass


@dp.message(Command("restore"))
async def cmd_restore(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("Kechirasiz, bu buyruq faqat Muzaffar Amirov uchun mavjud.")
        return
    await message.answer(
        "📤 <b>Qayta tiklash</b>\n\n"
        f"<code>{backup_filename()}</code> faylini shu yerga yuboring "
        "(xohlasangiz kaptonga /restore yozing) — men tasdiq tugmasini ko'rsataman.",
        parse_mode="HTML",
    )


@dp.message(F.document, F.from_user.id.in_(list(config.ADMIN_IDS)))
async def on_backup_file(message: types.Message):
    """ADMIN_ID json fayl yuborsa — tasdiq tugmasini so'raydi."""
    doc = message.document
    name = (doc.file_name or "") if doc else ""
    if not name.lower().endswith(".json"):
        await message.reply("Iltimos, .json formatidagi zaxira faylini yuboring.")
        return
    pending_restore_file["file_id"] = doc.file_id
    pending_restore_file["name"] = name
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Bazani qayta tiklash", callback_data="restore_yes")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="restore_no")],
    ])
    await message.reply(
        "Haqiqatan ham bazani ushbu fayldan qayta tiklamoqchimisiz? "
        "Hozirgi ma'lumotlar yangilanadi.\n\n"
        f"📄 <b>{html.escape(name)}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.in_(["restore_yes", "restore_no"]))
async def on_restore_answer(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return

    if call.data == "restore_no" or not pending_restore_file.get("file_id"):
        pending_restore_file.clear()
        try:
            await call.message.edit_text("❌ Qayta tiklash bekor qilindi.")
        except Exception:
            pass
        await call.answer("Bekor qilindi")
        return

    await call.answer()
    try:
        await call.message.edit_text("⏳ Baza qayta tiklanmoqda...")
        tg_file = await bot.get_file(pending_restore_file["file_id"])
        buf = io.BytesIO()
        await bot.download(tg_file, destination=buf)
        data = json.loads(buf.getvalue().decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("groups"), list) or not isinstance(data.get("students"), list):
            await call.message.edit_text("❌ Fayl noto'g'ri: bu mos kelmaydigan zaxira fayli.")
            pending_restore_file.clear()
            return
        counts = restore_backup(data)
        bad = [k for k, v in counts.items() if v < 0]
        lines = "\n".join(f"• {k}: {'xatolik' if v < 0 else str(v) + ' ta'}" for k, v in counts.items())
        text = f"✅ <b>Baza qayta tiklandi!</b>\n\n{lines}"
        if bad:
            text += f"\n\n⚠️ Tekshiriladigan jadvallar: {', '.join(bad)}"
        await call.message.edit_text(text, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Restore error: {e}")
        try:
            await call.message.edit_text(f"❌ Qayta tiklashda xatolik: {e}")
        except Exception:
            pass
    pending_restore_file.clear()


def _e(value) -> str:
    return html.escape(str(value if value is not None else ""))


async def send_absence_alert(chat_id: int, student_name: str, date: str) -> bool:
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ <b>Davomat xabarnomasi:</b> Hurmatli ota-ona / o'quvchi, "
            f"<b>{_e(student_name)}</b> bugun (<b>{_e(date)}</b>) darsda qatnashmadi. "
            "Biron uzrli sabab bo'lsa Muzaffar Amirovga xabar bering."
            ),
            parse_mode="HTML",
        )
        return True
    except Exception as e:
        logging.error(f"Absence alert error: {e}")
        return False


async def send_speaking_reminder(chat_id: int, student_name: str, time: str) -> bool:
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "🎙 <b>Speaking eslatmasi:</b> Salom <b>{name}</b>! "
                "Bugun soat <b>{time}</b> da yakkama-yakka Speaking darsingiz bor. "
                "O'z vaqtingizda tayyor bo'ling!"
            ).format(name=_e(student_name), time=_e(time)),
            parse_mode="HTML",
        )
        return True
    except Exception as e:
        logging.error(f"Speaking reminder error: {e}")
        return False


async def send_grade_alert(chat_id: int, subject: str, grade) -> bool:
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "📝 <b>Yangi baho:</b> Sizga <b>{subject}</b> uchun "
                "<b>{grade}</b>/10 ball qo'yildi! Batafsil ilovada ko'ring."
            ).format(subject=_e(subject), grade=_e(grade)),
            parse_mode="HTML",
        )
        return True
    except Exception as e:
        logging.error(f"Grade alert error: {e}")
        return False


async def send_credentials(chat_id: int, student_name: str, login: str, password: str) -> bool:
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "🔑 <b>Tizimga kirish ma'lumotlari:</b> Salom <b>{name}</b>! "
                "Tizimga kirish loginingiz: <code>{login}</code>, parolingiz: <code>{password}</code>. "
                "Ilovaga kirib parolni o'zgartirishingiz mumkin."
            ).format(name=_e(student_name), login=_e(login), password=_e(password)),
            parse_mode="HTML",
        )
        return True
    except Exception as e:
        logging.error(f"Credentials error: {e}")
        return False


# ============================================================
# Erkin matn: "🔑 Login orqali ulash" ni bosganlar uchun
# login/parol qabuli (ro'yxatdagi barcha handlerlardan KEYIN)
# ============================================================
@dp.message(F.text)
async def on_free_text(message: types.Message):
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return
    uid = message.from_user.id
    parts = text.split()
    step = (pending_logins.get(uid) or {}).get("step")

    try:
        # --- 2-qadam: parol kutilmoqda ---
        if step == "waiting_password":
            await _finish_login_password(message, uid, pending_logins[uid]["login"], text)
            return

        # --- Tezkor kirish: "jasur 123" yoki "/login jasur 123" (ikki so'z) ---
        if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_.\-]+", parts[0]):
            await attempt_login(message, parts[0], parts[1])
            return

        # --- 1-qadam: login kutilmoqda ---
        if step == "waiting_login":
            login = parts[0]
            if not await _login_exists(login):
                await message.answer(
                    "❌ <b>Bunday login topilmadi!</b>\nIltimos, loginingizni tekshirib qaytadan kiriting:",
                    parse_mode="HTML",
                )
                return
            pending_logins[uid] = {"step": "waiting_password", "login": login}
            await message.answer(
                f"✅ <b>Login qabul qilindi!</b> (<code>{html.escape(login)}</code>)\n\n"
                "🔒 <b>2-qadam:</b> Endi <b>parolingizni</b> kiriting:",
                parse_mode="HTML",
            )
            return

        # --- Yordam: erkin matn → menyuni qayta ko'rsatamiz ---
        if is_admin(uid):
            await message.answer("📋 Ustoz menyusi:", reply_markup=admin_reply_keyboard())
        else:
            await message.answer("📋 O'quvchi menyusi:", reply_markup=get_main_keyboard())
    except Exception as e:
        logging.error(f"on_free_text: {e}")



# ============================================================
# Karta to'lov cheklari (payment_receipts) — Ikki tomonlama (Kanal + Lichka)
# va Rad etishda sabab so'rash tizimi
# ============================================================
MONTHS_UZ_MAP = {
    "01": "Yanvar", "02": "Fevral", "03": "Mart", "04": "Aprel",
    "05": "May", "06": "Iyun", "07": "Iyul", "08": "Avgust",
    "09": "Sentabr", "10": "Oktabr", "11": "Noyabr", "12": "Dekabr"
}

def format_month_key(key: str) -> str:
    if not key:
        return "Joriy oy"
    m = re.match(r"^(\d{4})-(\d{2})$", str(key).strip())
    if m:
        year, month = m.group(1), m.group(2)
        m_name = MONTHS_UZ_MAP.get(month, month)
        return f"{m_name} {year}"
    return str(key)

REJECTION_REASONS = {
    "not_received": "Pul hisobga kelib tushmadi",
    "blurry": "Chek rasmi xira yoki noaniq (ma'lumotlar o'qilmadi)",
    "short": "To'lov summasi to'liq emas",
}

def get_payments_channel_id():
    ch = getattr(config, "PAYMENTS_CHANNEL_ID", None) or os.getenv("PAYMENTS_CHANNEL_ID")
    if ch:
        return ch
    try:
        res = supabase.table("bot_settings").select("value").eq("key", "payments_channel_id").limit(1).execute().data
        if res and res[0].get("value"):
            val = str(res[0]["value"]).strip()
            if val:
                try:
                    return int(val)
                except ValueError:
                    return val
    except Exception as e:
        logging.warning(f"get_payments_channel_id error: {e}")
    return None

def receipt_main_keyboard(r_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay_ok:{r_id}"),
            InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay_reject:{r_id}")
        ]
    ])

def receipt_reject_reasons_keyboard(r_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Pul hisobga tushmadi", callback_data=f"rej_res:{r_id}:not_received")],
        [InlineKeyboardButton(text="📸 Chek xira / noaniq", callback_data=f"rej_res:{r_id}:blurry")],
        [InlineKeyboardButton(text="💰 Summa to'liq emas", callback_data=f"rej_res:{r_id}:short")],
        [InlineKeyboardButton(text="✏️ Boshqa sabab yozish", callback_data=f"rej_res:{r_id}:custom")],
        [InlineKeyboardButton(text="↩️ Bekor qilish", callback_data=f"pay_cancel:{r_id}")]
    ])

# Custom izoh yozish kutayotgan adminlar: admin_id -> {"receipt_id": ..., "chat_id": ..., "message_id": ...}
pending_custom_rejections = {}

_last_receipt_seen = None

async def broadcast_receipt_to_admin(receipt: dict):
    r_id = receipt.get("id")
    st_id = receipt.get("student_id")
    amount = int(receipt.get("amount") or 0)
    month_key = receipt.get("month_key") or ""
    month_name = format_month_key(month_key)
    receipt_url = receipt.get("receipt_url")

    student_name = "O'quvchi"
    group_name = "Repetitorlik"
    try:
        s_res = supabase.table("students").select("id, name, group_id, telegram_chat_id").eq("id", st_id).limit(1).execute().data
        if s_res:
            student_name = s_res[0].get("name") or "O'quvchi"
            g_id = s_res[0].get("group_id")
            if g_id:
                g_res = supabase.table("groups").select("id, name").eq("id", g_id).limit(1).execute().data
                if g_res:
                    group_name = g_res[0].get("name") or "Repetitorlik"
    except Exception as e:
        logging.warning(f"receipt lookup student: {e}")

    caption = (
        "💳 <b>YANGI TO'LOV CHEKI KELDI!</b>\n\n"
        f"👤 <b>O'quvchi:</b> {html.escape(student_name)} ({html.escape(group_name)})\n"
        f"📅 <b>Oy:</b> {html.escape(month_name)}\n"
        f"💰 <b>Summa:</b> {amount:,} so'm\n\n"
        "To'lov tushganini tekshirib, tasdiqlang:"
    ).replace(",", " ")

    kb = receipt_main_keyboard(r_id)
    admin_messages = []   # [{"chat_id": "...", "message_id": ...}] — barcha adminlar
    channel_msg_id = None
    channel_chat_id = get_payments_channel_id()

    # 1. Barcha admin (ustoz) lichkalariga yuborish
    for aid in config.ADMIN_IDS:
        try:
            if receipt_url:
                m = await bot.send_photo(
                    chat_id=aid,
                    photo=receipt_url,
                    caption=caption,
                    reply_markup=kb,
                    parse_mode="HTML"
                )
            else:
                m = await bot.send_message(
                    chat_id=aid,
                    text=caption,
                    reply_markup=kb,
                    parse_mode="HTML"
                )
            admin_messages.append({"chat_id": str(aid), "message_id": m.message_id})
        except Exception as e:
            logging.error(f"send receipt to admin {aid}: {e}")

    # 2. Yopiq to'lovlar kanaliga yuborish (agar payments_channel_id sozlangan bo'lsa)
    if channel_chat_id:
        try:
            if receipt_url:
                cm = await bot.send_photo(
                    chat_id=channel_chat_id,
                    photo=receipt_url,
                    caption=caption,
                    reply_markup=kb,
                    parse_mode="HTML"
                )
                channel_msg_id = cm.message_id
            else:
                cm = await bot.send_message(
                    chat_id=channel_chat_id,
                    text=caption,
                    reply_markup=kb,
                    parse_mode="HTML"
                )
                channel_msg_id = cm.message_id
        except Exception as e_ch:
            logging.error(f"send receipt to channel ({channel_chat_id}): {e_ch}")

    # 3. Message ID larni saqlash (sinxron tahrirlash uchun)
    try:
        update_data = {}
        if admin_messages:
            update_data["admin_messages"] = admin_messages
            # Orqaga moslik: birinchi adminning message_id si alohida saqlanadi
            update_data["admin_message_id"] = admin_messages[0]["message_id"]
            update_data["admin_chat_id"] = admin_messages[0]["chat_id"]
        if channel_msg_id:
            update_data["channel_message_id"] = channel_msg_id
            update_data["channel_chat_id"] = str(channel_chat_id)
        if update_data:
            supabase.table("payment_receipts").update(update_data).eq("id", r_id).execute()
    except Exception as e_up:
        logging.warning(f"save receipt message ids: {e_up}")

async def receipt_tick() -> int:
    global _last_receipt_seen
    try:
        rows = supabase.table("payment_receipts").select("id, student_id, month_key, amount, receipt_url, status, created_at")\
            .eq("status", "kutilmoqda").order("id").execute().data or []
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "payment_receipts" in msg:
            return 0
        logging.warning(f"receipt_tick: {e}")
        return 0

    if _last_receipt_seen is None:
        _last_receipt_seen = rows[-1]["id"] if rows else 0
        logging.info(f"receipts watcher: {len(rows)} ta kutilayotgan chek ko'rib chiqildi")
        return 0

    sent = 0
    for r in rows:
        if r["id"] > _last_receipt_seen:
            await broadcast_receipt_to_admin(r)
            _last_receipt_seen = r["id"]
            sent += 1
    return sent

async def receipt_watcher():
    await asyncio.sleep(4)
    while True:
        try:
            await receipt_tick()
        except Exception as e:
            logging.warning(f"receipt watcher loop: {e}")
        await _tick_sleep(300)

def _receipt_admin_targets(receipt: dict):
    """Chek yuborilgan barcha admin chatlari + kanal: [(chat_id, message_id), ...]."""
    targets = []
    raw = receipt.get("admin_messages")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = None
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("chat_id") and item.get("message_id"):
                targets.append((item["chat_id"], item["message_id"]))
    elif isinstance(raw, dict):
        for chat_id, msg_id in raw.items():
            if chat_id and msg_id:
                targets.append((chat_id, msg_id))
    # Eski yozuvlar: faqat admin_chat_id/admin_message_id saqlangan
    if not targets and receipt.get("admin_message_id"):
        targets.append((receipt.get("admin_chat_id") or config.ADMIN_ID,
                        receipt.get("admin_message_id")))
    if receipt.get("channel_chat_id") and receipt.get("channel_message_id"):
        targets.append((receipt.get("channel_chat_id"), receipt.get("channel_message_id")))
    return targets


async def _sync_receipt_messages(receipt: dict, new_text: str):
    targets = _receipt_admin_targets(receipt)
    seen = set()
    for chat_id, msg_id in targets:
        if not chat_id or not msg_id:
            continue
        if (str(chat_id), str(msg_id)) in seen:
            continue
        seen.add((str(chat_id), str(msg_id)))
        try:
            await bot.edit_message_caption(
                chat_id=int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id),
                message_id=int(msg_id),
                caption=new_text,
                reply_markup=None,
                parse_mode="HTML"
            )
        except Exception:
            try:
                await bot.edit_message_text(
                    chat_id=int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id),
                    message_id=int(msg_id),
                    text=new_text,
                    reply_markup=None,
                    parse_mode="HTML"
                )
            except Exception as e_txt:
                logging.warning(f"sync msg {chat_id}/{msg_id}: {e_txt}")

# ---------------- [ ✅ Tasdiqlash ] handler ----------------
@dp.callback_query(F.data.startswith("pay_ok:"))
async def on_pay_ok(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    try:
        r_id = int(call.data.split(":", 1)[1])
    except Exception:
        await call.answer("Noto'g'ri so'rov", show_alert=True)
        return

    try:
        res = supabase.table("payment_receipts").select("*").eq("id", r_id).limit(1).execute().data
    except Exception as e:
        logging.error(f"pay_ok load receipt: {e}")
        await call.answer("Bazaga ulanib bo'lmadi", show_alert=True)
        return

    if not res:
        await call.answer("Chek topilmadi", show_alert=True)
        return
    receipt = res[0]
    if receipt.get("status") == "tasdiqlandi":
        await call.answer("Bu chek allaqachon tasdiqlangan", show_alert=True)
        return
    if receipt.get("status") == "rad_etildi":
        await call.answer("Bu chek allaqachon rad etilgan", show_alert=True)
        return

    admin_username = call.from_user.username or call.from_user.full_name or "Muzaffar Amirov"
    student_id = receipt["student_id"]
    amount = int(receipt.get("amount") or 0)
    month_key = receipt.get("month_key") or ""
    month_name = format_month_key(month_key)

    # 1. status = 'tasdiqlandi'
    try:
        supabase.table("payment_receipts").update({"status": "tasdiqlandi"}).eq("id", r_id).execute()
    except Exception as e:
        logging.error(f"pay_ok update receipt: {e}")

    # 2. students.payment_debt ni kamaytirish
    st_name = "O'quvchi"
    chat_id = None
    new_debt = 0
    try:
        st_rows = supabase.table("students").select("id, name, group_id, payment_debt, telegram_chat_id").eq("id", student_id).limit(1).execute().data
        if st_rows:
            st = st_rows[0]
            st_name = st.get("name") or "O'quvchi"
            chat_id = st.get("telegram_chat_id")
            old_debt = int(st.get("payment_debt") or 0)
            new_debt = max(0, old_debt - amount)
            supabase.table("students").update({"payment_debt": new_debt}).eq("id", student_id).execute()
            
            try:
                supabase.table("student_payments").insert({
                    "student_id": student_id,
                    "group_id": st.get("group_id"),
                    "month_key": month_key,
                    "month_name": month_name,
                    "amount_paid": amount,
                    "is_paid": True,
                    "paid_at": datetime.now(timezone.utc).isoformat(),
                    "note": f"{month_name} oyi uchun to'lov (tasdiqladi: @{admin_username})"
                }).execute()
            except Exception as e_sp:
                logging.warning(f"insert student_payments: {e_sp}")
            try:
                supabase.table("payments").insert({
                    "student_id": student_id,
                    "amount": amount,
                    "period": month_key,
                    "note": f"{month_name} oyi uchun to'lov"
                }).execute()
            except Exception as e_p:
                logging.warning(f"insert payments: {e_p}")
    except Exception as e:
        logging.error(f"pay_ok update student: {e}")

    # 3. O'quvchiga xabar
    if chat_id:
        try:
            msg = (
                "🎉 <b>To'lovingiz tasdiqlandi!</b>\n\n"
                f"{month_name} oyi uchun to'lovingiz qabul qilindi. Rahmat!"
            )
            await bot.send_message(chat_id=int(chat_id), text=msg, parse_mode="HTML")
        except Exception as e:
            logging.error(f"pay_ok notify student {chat_id}: {e}")

    # 4. Ham kanalda, ham lichkada xabarni sinxron yangilash
    done_text = (
        f"✅ <b>TO'LOV TASDIQLANDI!</b> (Admin: @{admin_username})\n\n"
        f"👤 <b>O'quvchi:</b> {html.escape(st_name)}\n"
        f"📅 <b>Oy:</b> {html.escape(month_name)}\n"
        f"💰 <b>Qabul qilingan summa:</b> {amount:,} so'm\n"
        f"📉 <b>Qolgan qarz:</b> {new_debt:,} so'm"
    ).replace(",", " ")

    await _sync_receipt_messages(receipt, done_text)
    await call.answer("To'lov tasdiqlandi! ✓")

# ---------------- [ ❌ Rad etish ] bosilganda sabablar menyusi ----------------
@dp.callback_query(F.data.startswith("pay_reject:"))
async def on_pay_reject_menu(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    try:
        r_id = int(call.data.split(":", 1)[1])
    except Exception:
        await call.answer("Noto'g'ri so'rov", show_alert=True)
        return
    kb = receipt_reject_reasons_keyboard(r_id)
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
        await call.answer("Rad etish sababini tanlang:")
    except Exception:
        pass

# ---------------- [ ↩️ Bekor qilish ] bosilganda asosiy menyuni qaytarish ----------------
@dp.callback_query(F.data.startswith("pay_cancel:"))
async def on_pay_cancel(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    try:
        r_id = int(call.data.split(":", 1)[1])
    except Exception:
        await call.answer("Noto'g'ri so'rov", show_alert=True)
        return
    kb = receipt_main_keyboard(r_id)
    try:
        await call.message.edit_reply_markup(reply_markup=kb)
        await call.answer("Bekor qilindi")
    except Exception:
        pass

# ---------------- Sabab tanlanganda bajarish ----------------
@dp.callback_query(F.data.startswith("rej_res:"))
async def on_rejection_reason_chosen(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Ruxsat yo'q", show_alert=True)
        return
    parts = call.data.split(":")
    if len(parts) < 3:
        await call.answer("Xatolik", show_alert=True)
        return
    r_id = int(parts[1])
    reason_code = parts[2]

    if reason_code == "custom":
        pending_custom_rejections[call.from_user.id] = {
            "receipt_id": r_id,
            "chat_id": call.message.chat.id,
            "message_id": call.message.message_id
        }
        await call.answer()
        await bot.send_message(
            chat_id=call.from_user.id,
            text="✏️ <b>O'quvchiga yuboriladigan rad etish sababini yozing:</b>\n\n"
                 "(Masalan: <i>Chek sanasi eski yoki to'lov boshqa hisobga tushgan</i>)",
            parse_mode="HTML"
        )
        return

    reason_text = REJECTION_REASONS.get(reason_code, "To'lov cheki qabul qilinmadi")
    await execute_rejection(r_id, reason_text, call.from_user)
    await call.answer("Chek rad etildi")

async def execute_rejection(r_id: int, reason_text: str, admin_user: types.User):
    try:
        res = supabase.table("payment_receipts").select("*").eq("id", r_id).limit(1).execute().data
    except Exception as e:
        logging.error(f"execute_rejection load: {e}")
        return

    if not res:
        return
    receipt = res[0]
    if receipt.get("status") in ("tasdiqlandi", "rad_etildi"):
        return

    admin_username = admin_user.username or admin_user.full_name or "Muzaffar Amirov"
    student_id = receipt["student_id"]
    amount = int(receipt.get("amount") or 0)
    month_name = format_month_key(receipt.get("month_key") or "")

    # 1. status='rad_etildi', note=reason_text
    try:
        supabase.table("payment_receipts").update({
            "status": "rad_etildi",
            "note": reason_text
        }).eq("id", r_id).execute()
    except Exception as e:
        logging.error(f"update receipt rejection: {e}")

    # 2. O'quvchiga xabar
    st_name = "O'quvchi"
    try:
        st_rows = supabase.table("students").select("id, name, telegram_chat_id").eq("id", student_id).limit(1).execute().data
        if st_rows:
            st_name = st_rows[0].get("name") or "O'quvchi"
            chat_id = st_rows[0].get("telegram_chat_id")
            if chat_id:
                msg = (
                    "❌ <b>To'lov chekingiz rad etildi!</b>\n\n"
                    f"📌 <b>Sababi:</b> {html.escape(reason_text)}\n\n"
                    "Iltimos, qaytadan to'g'ri chekni yuklang yoki ustoz bilan bog'laning."
                )
                await bot.send_message(chat_id=int(chat_id), text=msg, parse_mode="HTML")
    except Exception as e:
        logging.error(f"rejection notify student: {e}")

    # 3. Ham kanalda, ham lichkada xabarni sinxron yangilash
    done_text = (
        "❌ <b>TO'LOV RAD ETILDI</b>\n\n"
        f"👤 <b>O'quvchi:</b> {html.escape(st_name)}\n"
        f"📌 <b>Sabab:</b> {html.escape(reason_text)}\n"
        f"<b>Rad etdi:</b> @{admin_username}"
    )
    await _sync_receipt_messages(receipt, done_text)



# ============================================================
# Telegram Outbox (Saytdan yuborilgan eslatma va to'lov xabarlari)
# ============================================================
def resolve_phone_chat(raw_chat: str):
    """Telefon raqamni students.telegram_chat_id ga aylantiradi.

    Sayt ba'zi qatorlarga chat_id o'rniga telefon raqamini yozgan bo'lsa ham
    (eski/chetlab o'tilgan holat), kod o'quvchining ulangan Telegramiga yetadi.
    Oxirgi 9 raqam bo'yicha qidiriladi: +998 90..., 99890... va 90... bir xil.
    """
    digits = re.sub(r"\D", "", str(raw_chat or ""))
    last9 = digits[-9:] if len(digits) >= 9 else ""
    if not last9:
        return None
    try:
        rows = (supabase.table("students").select("telegram_chat_id, phone")
                .ilike("phone", f"%{last9}").limit(5).execute().data or [])
    except Exception as e:
        logging.warning(f"phone lookup xato: {e}")
        return None
    for r in rows:
        if r.get("telegram_chat_id"):
            try:
                return int(r["telegram_chat_id"])
            except (TypeError, ValueError):
                continue
    return None


async def outbox_tick() -> int:
    # Bitta so'rov: kutilayotgan (pending) va statusi NULL bo'lgan qatorlar.
    # Ilgari har tick ikkita so'rov ketardi — trafikni kamaytirish uchun birlashtirildi.
    try:
        rows = (supabase.table("telegram_outbox")
                .select("id, chat_id, text, status")
                .or_("status.eq.pending,status.is.null")
                .order("id").limit(20).execute().data or [])
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "telegram_outbox" in msg:
            return 0
        # Eski supabase-py `or_` ni bilmasa — oddiy so'rovga qaytamiz.
        try:
            rows = (supabase.table("telegram_outbox").select("id, chat_id, text, status")
                    .is_("status", "null").order("id").limit(20).execute().data or [])
        except Exception:
            logging.warning(f"outbox_tick: {e}")
            return 0

    sent_count = 0
    for r in rows:
        row_id = r["id"]
        chat_id = r.get("chat_id")
        text = r.get("text") or ""
        # chat_id=0 — ustozga ketadigan xabar sentineli; uni bo'sh deb hisoblamaymiz.
        if chat_id is None or str(chat_id).strip() == "":
            try:
                supabase.table("telegram_outbox").update({"status": "failed"}).eq("id", row_id).execute()
            except Exception:
                pass
            continue

        try:
            raw_chat = str(chat_id).strip()
            if raw_chat.upper() == "ADMIN" or raw_chat == "0":
                # Ustoz uchun "0" sentineli (chat_id ustuni bigint) — BARCHA ustozlarga boradi
                target_ids = list(config.ADMIN_IDS)
            elif raw_chat.startswith("+") or re.fullmatch(r"998\d{9}", raw_chat):
                # Telefon ko'rinishidagi chat_id → o'quvchining ulangan Telegrami
                target_id = resolve_phone_chat(raw_chat)
                if target_id is None:
                    logging.warning(
                        f"Outbox #{row_id}: {raw_chat} raqamiga Telegram bot ulanmagan"
                    )
                    try:
                        supabase.table("telegram_outbox") \
                            .update({"status": "failed"}).eq("id", row_id).execute()
                    except Exception:
                        pass
                    continue
                target_ids = [target_id]
            else:
                target_ids = [int(raw_chat) if raw_chat.lstrip("-").isdigit() else raw_chat]
            is_admin = raw_chat.upper() == "ADMIN" or raw_chat == "0"
            delivered = 0
            for target_id in target_ids:
                try:
                    await bot.send_message(
                        chat_id=target_id,
                        text=text,
                        parse_mode="HTML",
                        disable_notification=False,
                        reply_markup=admin_reply_keyboard() if is_admin else None
                    )
                    delivered += 1
                except Exception as e_t:
                    logging.error(f"outbox send error row {row_id} -> {target_id}: {e_t}")
            if not delivered:
                raise RuntimeError(f"hech kimga yetib bormadi ({chat_id})")
            supabase.table("telegram_outbox").update({"status": "sent"}).eq("id", row_id).execute()
            sent_count += 1
            logging.info(f"Outbox sent message #{row_id} to {chat_id} ({delivered} ta chat)")
        except Exception as e:
            logging.error(f"outbox send error row {row_id} to {chat_id}: {e}")
            try:
                supabase.table("telegram_outbox").update({"status": "failed"}).eq("id", row_id).execute()
            except Exception:
                pass
    return sent_count

async def outbox_watcher():
    await asyncio.sleep(2)
    while True:
        try:
            await outbox_tick()
        except Exception as e:
            logging.warning(f"outbox watcher loop error: {e}")
        await _tick_sleep(30)


# ============================================================
# FILM SUBTITRLARI — avtomatik transkripsiya (AssemblyAI)
# ============================================================
# Sayt `library_movie_cues` jadvaliga status='pending' qator yozadi.
# Bot video havolasini AssemblyAI'ga yuboradi, tayyor bo'lgach SRT'ni
# qat'iy tekshirib, vaqt belgilangan cue'larga aylantirib saqlaydi.
AAI_BASE = "https://api.assemblyai.com/v2"
_RE_TS = re.compile(
    r"(\d{1,3}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[.,](\d{1,3})"
)


def parse_srt_cues(raw: str) -> list:
    """SRT/VTT matnini qat'iy tekshirib [{start,end,text}] qaytaradi.

    Buzuq vaqt belgilari, bo'sh matn va 1 soatdan uzun cue'lar tashlanadi.
    """
    txt = str(raw or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    if not txt.strip():
        return []
    cues, bad = [], 0
    for block in re.split(r"\n{2,}", txt):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if lines[0].strip().upper().startswith("WEBVTT"):
            lines = lines[1:]
            if not lines:
                continue
        idx = 1 if lines[0].strip().isdigit() else 0
        if idx >= len(lines):
            bad += 1
            continue
        m = _RE_TS.search(lines[idx])
        if not m:
            bad += 1
            continue
        try:
            start = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
                     + int((m.group(4) + "000")[:3]) / 1000)
            end = (int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7))
                   + int((m.group(8) + "000")[:3]) / 1000)
        except (TypeError, ValueError):
            bad += 1
            continue
        text = " ".join(ln.strip() for ln in lines[idx + 1:])
        text = re.sub(r"<[^>]*>", "", text)
        text = re.sub(r"\{\\[^}]*\}", "", text).strip()
        if not text or end <= start or (end - start) > 3600:
            bad += 1
            continue
        cues.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    if not cues or bad > len(cues):
        return []
    cues.sort(key=lambda c: (c["start"], c["end"]))
    unique = []
    for c in cues:
        if unique and c["start"] == unique[-1]["start"] and c["text"] == unique[-1]["text"]:
            continue
        unique.append(c)
    return unique[:10000]


def _aai_headers() -> dict:
    return {"authorization": config.ASSEMBLYAI_API_KEY, "content-type": "application/json"}


LIB_CUE_PREFIX = "lib_cue_"
LIB_MOV_PREFIX = "lib_mov_"


def _lib_missing(e) -> bool:
    msg = str(e)
    return "PGRST205" in msg or "library_movie_cues" in msg or "schema cache" in msg


def _kv_parse(row) -> dict:
    try:
        value = json.loads(str((row or {}).get("value") or "null"))
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _kv_put(key: str, value: dict) -> None:
    (supabase.table("bot_settings")
     .upsert({"key": key, "value": json.dumps(value, ensure_ascii=False)}).execute())


def _kv_get(key: str):
    rows = (supabase.table("bot_settings").select("key,value")
            .eq("key", key).limit(1).execute().data or [])
    return _kv_parse(rows[0]) if rows else None


def _kv_delete(key: str) -> None:
    supabase.table("bot_settings").delete().eq("key", key).execute()


def _kv_keys(pattern: str) -> list:
    return (supabase.table("bot_settings").select("key")
            .like("key", pattern).execute().data or [])


def _kv_values(pattern: str) -> list:
    return (supabase.table("bot_settings").select("key,value")
            .like("key", pattern).execute().data or [])


def _kv_movie_id(key: str) -> str:
    return str(key)[len(LIB_CUE_PREFIX):].split("_")[0]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _kv_fail(key: str, message: str) -> None:
    """pending/processing kalitini failed kaliti bilan almashtiradi."""
    mid = _kv_movie_id(key)
    try:
        _kv_delete(key)
        _kv_put(f"{LIB_CUE_PREFIX}{mid}_failed", {"error": message[:400], "updated_at": _now_iso()})
    except Exception as e:
        logging.warning(f"movie_subs kv fail: {e}")


async def _movie_subs_tick_kv() -> int:
    """Jadval bo'lmaganda: subtitr navbati bot_settings (lib_cue_*) ichida."""
    try:
        pending = _kv_keys(f"{LIB_CUE_PREFIX}*_pending")
    except Exception as e:
        logging.warning(f"movie_subs kv scan: {e}")
        return 0

    if not config.ASSEMBLYAI_API_KEY:
        for row in pending[:20]:
            await _kv_fail(row["key"], "ASSEMBLYAI_API_KEY sozlanmagan")
        return 0

    try:
        processing = _kv_values(f"{LIB_CUE_PREFIX}*_processing")
    except Exception:
        processing = []
    if not pending and not processing:
        return 0

    done = 0
    async with aiohttp.ClientSession(headers=_aai_headers()) as session:
        for row in pending[:3]:
            key = row["key"]
            mid = _kv_movie_id(key)
            try:
                movie = _kv_get(LIB_MOV_PREFIX + mid) or {}
                url = str(movie.get("video_url") or "")
                if not url.lower().startswith(("http://", "https://")):
                    raise RuntimeError("video havolasi noto'g'ri")
                payload = {
                    "audio_url": url,
                    "language_detection": True,
                    "punctuate": True,
                    "format_text": True,
                }
                async with session.post(f"{AAI_BASE}/transcript", json=payload) as resp:
                    data = await resp.json(content_type=None)
                if resp.status >= 400 or not data.get("id"):
                    raise RuntimeError(str(data.get("error") or f"HTTP {resp.status}"))
                _kv_delete(key)
                _kv_put(f"{LIB_CUE_PREFIX}{mid}_processing",
                        {"job_id": data["id"], "updated_at": _now_iso()})
            except Exception as e:
                logging.warning(f"movie_subs kv submit #{mid}: {e}")
                await _kv_fail(key, str(e))

        for row in processing[:3]:
            key = row["key"]
            mid = _kv_movie_id(key)
            job = str(_kv_parse(row).get("job_id") or "")
            if not job:
                await _kv_fail(key, "job_id yo'q")
                continue
            try:
                async with session.get(f"{AAI_BASE}/transcript/{job}") as resp:
                    data = await resp.json(content_type=None)
                if resp.status >= 400:
                    raise RuntimeError(str(data.get("error") or f"HTTP {resp.status}"))
                status = str(data.get("status") or "")
                if status in ("queued", "processing"):
                    continue
                if status != "completed":
                    raise RuntimeError(str(data.get("error") or "transkripsiya xatosi"))
                async with session.get(f"{AAI_BASE}/transcript/{job}/srt") as sres:
                    srt = await sres.text()
                cues = parse_srt_cues(srt)
                if not cues:
                    raise RuntimeError("subtitr bo'sh yoki buzuq")
                lang = str(data.get("language_code") or "auto")
                _kv_delete(key)
                _kv_put(f"{LIB_CUE_PREFIX}{mid}_ready_{lang}",
                        {"lang": lang, "cues": cues, "updated_at": _now_iso()})
                done += 1
            except Exception as e:
                logging.warning(f"movie_subs kv poll #{mid}: {e}")
                await _kv_fail(key, str(e))
    return done


async def movie_subs_tick() -> int:
    """pending → transkripsiya yuborish, processing → natijani yig'ish."""
    try:
        (supabase.table("library_movie_cues").select("id").limit(1).execute())
    except Exception as e:
        if _lib_missing(e):
            return await _movie_subs_tick_kv()
        logging.warning(f"movie_subs probe: {e}")
        return 0

    if not config.ASSEMBLYAI_API_KEY:
        try:
            rows = (supabase.table("library_movie_cues").select("id")
                    .eq("status", "pending").limit(20).execute().data or [])
            for r in rows:
                (supabase.table("library_movie_cues")
                 .update({"status": "failed", "error": "ASSEMBLYAI_API_KEY sozlanmagan",
                          "updated_at": datetime.now(timezone.utc).isoformat()})
                 .eq("id", r["id"]).execute())
        except Exception:
            pass
        return 0

    done = 0
    try:
        pending = (supabase.table("library_movie_cues").select("id, movie_id")
                   .eq("status", "pending").order("id").limit(3).execute().data or [])
    except Exception as e:
        if "PGRST205" in str(e) or "library_movie_cues" in str(e):
            return 0
        logging.warning(f"movie_subs pending: {e}")
        return 0
    try:
        processing = (supabase.table("library_movie_cues").select("id, movie_id, job_id")
                      .eq("status", "processing").order("id").limit(3).execute().data or [])
    except Exception:
        processing = []

    if not pending and not processing:
        return 0

    async with aiohttp.ClientSession(headers=_aai_headers()) as session:
        for row in pending:
            try:
                mv = (supabase.table("library_movies").select("video_url")
                      .eq("id", row["movie_id"]).limit(1).execute().data or [])
                url = str((mv[0] if mv else {}).get("video_url") or "")
                if not url.lower().startswith(("http://", "https://")):
                    raise RuntimeError("video havolasi noto'g'ri")
                payload = {
                    "audio_url": url,
                    "language_detection": True,
                    "punctuate": True,
                    "format_text": True,
                }
                async with session.post(f"{AAI_BASE}/transcript", json=payload) as resp:
                    data = await resp.json(content_type=None)
                if resp.status >= 400 or not data.get("id"):
                    raise RuntimeError(str(data.get("error") or f"HTTP {resp.status}"))
                (supabase.table("library_movie_cues")
                 .update({"status": "processing", "job_id": data["id"], "error": None,
                          "updated_at": datetime.now(timezone.utc).isoformat()})
                 .eq("id", row["id"]).execute())
            except Exception as e:
                logging.warning(f"movie_subs submit #{row['id']}: {e}")
                try:
                    (supabase.table("library_movie_cues")
                     .update({"status": "failed", "error": str(e)[:400],
                              "updated_at": datetime.now(timezone.utc).isoformat()})
                     .eq("id", row["id"]).execute())
                except Exception:
                    pass

        for row in processing:
            job = str(row.get("job_id") or "")
            if not job:
                try:
                    (supabase.table("library_movie_cues")
                     .update({"status": "failed", "error": "job_id yo'q"})
                     .eq("id", row["id"]).execute())
                except Exception:
                    pass
                continue
            try:
                async with session.get(f"{AAI_BASE}/transcript/{job}") as resp:
                    data = await resp.json(content_type=None)
                if resp.status >= 400:
                    raise RuntimeError(str(data.get("error") or f"HTTP {resp.status}"))
                status = str(data.get("status") or "")
                if status in ("queued", "processing"):
                    continue
                if status != "completed":
                    raise RuntimeError(str(data.get("error") or "transkripsiya xatosi"))
                async with session.get(f"{AAI_BASE}/transcript/{job}/srt") as sres:
                    srt = await sres.text()
                cues = parse_srt_cues(srt)
                if not cues:
                    raise RuntimeError("subtitr bo'sh yoki buzuq")
                lang = str(data.get("language_code") or "auto")
                (supabase.table("library_movie_cues")
                 .update({"status": "ready", "cues": cues, "lang": lang, "error": None,
                          "updated_at": datetime.now(timezone.utc).isoformat()})
                 .eq("id", row["id"]).execute())
                done += 1
            except Exception as e:
                logging.warning(f"movie_subs poll #{row['id']}: {e}")
                try:
                    (supabase.table("library_movie_cues")
                     .update({"status": "failed", "error": str(e)[:400],
                              "updated_at": datetime.now(timezone.utc).isoformat()})
                     .eq("id", row["id"]).execute())
                except Exception:
                    pass
    return done


async def movie_subs_watcher():
    await asyncio.sleep(15)
    while True:
        try:
            await movie_subs_tick()
        except Exception as e:
            logging.warning(f"movie subs watcher loop: {e}")
        await _tick_sleep(300)


# ============================================================
# Gmail (smtplib) — email_outbox orqali xat yuborish
# ============================================================
# Ustozning Gmail manzili keshi (bot_settings.admin_email — 60 soniya)
_admin_email_cache = {"value": "", "ts": 0.0}


def get_admin_email() -> str:
    """Ustoz Gmail manzili: avval bot_settings.admin_email, keyin config.ADMIN_EMAIL."""
    now = time.monotonic()
    if now - _admin_email_cache["ts"] < 60:
        return _admin_email_cache["value"]
    value = ""
    try:
        res = (supabase.table("bot_settings").select("value")
               .eq("key", "admin_email").limit(1).execute().data or [])
        value = str(res[0].get("value") or "").strip() if res else ""
    except Exception as e:
        msg = str(e)
        if "PGRST205" not in msg and "bot_settings" not in msg:
            logging.warning(f"admin_email o'qishda xato: {e}")
    if not value:
        value = (getattr(config, "ADMIN_EMAIL", "")
                 or getattr(config, "GMAIL_USER", "") or "").strip()
    _admin_email_cache["value"] = value
    _admin_email_cache["ts"] = now
    return value


async def send_gmail(to_email: str, subject: str, body_html: str) -> bool:
    """HTML xat yuboradi.

    1) BREVO_API_KEY berilgan bo'lsa — Brevo transactional API
       (https://api.brevo.com/v3/smtp/email) orqali yuboriladi.
       200/201/202 → True; aks holda javob matni logga yozilib False.
    2) GMAIL_WEBHOOK_URL berilgan bo'lsa — xat o'sha manzilga JSON
       ({"to", "subject", "html"}) ko'rinishida POST qilinadi (200 → True).
    3) Aks holda — eski Gmail SMTP (SSL, 465) usuli ishlaydi.
    """
    brevo_key = (os.getenv("BREVO_API_KEY") or "").strip()
    if brevo_key:
        payload = {
            "sender": {
                "name": "English Teacher",
                "email": (getattr(config, "GMAIL_USER", "") or "").strip()
                         or "teachermuzaffar.noreply@gmail.com",
            },
            "to": [{"email": str(to_email).strip()}],
            "subject": subject or "Bildirishnoma",
            "htmlContent": body_html or "",
        }
        headers = {
            "api-key": brevo_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=30)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post("https://api.brevo.com/v3/smtp/email",
                                        json=payload, headers=headers) as resp:
                    if resp.status in (200, 201, 202):
                        logging.info(f"Brevo OK -> {payload['to'][0]['email']}")
                        return True
                    text = (await resp.text())[:500]
                    logging.error(f"Brevo error {resp.status} -> {payload['to'][0]['email']}: {text}")
                    return False
        except Exception as e:
            logging.error(f"Brevo request error -> {to_email}: {e}")
            return False

    webhook_url = (os.getenv("GMAIL_WEBHOOK_URL") or "").strip()
    if webhook_url:
        payload = {
            "to": str(to_email).strip(),
            "subject": subject or "Bildirishnoma",
            "html": body_html or "",
        }
        timeout = aiohttp.ClientTimeout(total=30)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(webhook_url, json=payload) as resp:
                    text = (await resp.text())[:300]
                    if resp.status == 200:
                        logging.info(f"Email webhook OK -> {payload['to']}")
                        return True
                    raise RuntimeError(f"webhook {resp.status}: {text}")
        except Exception as e:
            logging.error(f"email webhook error -> {payload['to']}: {e}")
            raise

    user = (getattr(config, "GMAIL_USER", "") or "").strip()
    app_pw = (getattr(config, "GMAIL_APP_PASSWORD", "") or "").strip()
    if not user or not app_pw:
        raise RuntimeError("GMAIL_USER / GMAIL_APP_PASSWORD sozlanmagan")

    def _send() -> bool:
        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = str(to_email).strip()
        msg["Subject"] = subject or "Bildirishnoma"
        msg.set_content("Bu xat HTML formatda. HTML qo'llab-quvvatlaydigan pochtadan oching.")
        msg.add_alternative(body_html or "", subtype="html")
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx, timeout=30) as smtp:
            smtp.login(user, app_pw)
            smtp.send_message(msg)
        return True

    return await asyncio.to_thread(_send)


async def email_outbox_tick() -> int:
    """email_outbox'dagi pending xatlarni Gmail orqali yuboradi."""
    try:
        rows = supabase.table("email_outbox").select("id, to_email, subject, body_html, status")\
            .eq("status", "pending").order("id").limit(20).execute().data or []
    except Exception as e:
        msg = str(e)
        if "PGRST205" in msg or "email_outbox" in msg:
            return 0
        logging.warning(f"email_outbox_tick: {e}")
        return 0

    sent = 0
    for r in rows:
        row_id = r["id"]
        target = str(r.get("to_email") or "").strip()
        # 'ADMIN' — ustozning Gmail manzili (config.ADMIN_EMAIL)
        if target.upper() == "ADMIN":
            target = get_admin_email()
        try:
            if not target or "@" not in target:
                raise ValueError(f"noto'g'ri manzil: {target!r}")
            delivered = await send_gmail(target, r.get("subject") or "Bildirishnoma", r.get("body_html") or "")
            if not delivered:
                raise RuntimeError("provayder xat yuborilmaganini qaytardi")
            supabase.table("email_outbox").update({"status": "sent"}).eq("id", row_id).execute()
            sent += 1
            logging.info(f"Email outbox sent #{row_id} -> {target}")
        except Exception as e:
            logging.error(f"email send error row {row_id} -> {target}: {e}")
            try:
                supabase.table("email_outbox").update({"status": "failed"}).eq("id", row_id).execute()
            except Exception:
                pass
    return sent


async def email_outbox_watcher():
    await asyncio.sleep(3)
    while True:
        try:
            await email_outbox_tick()
        except Exception as e:
            logging.warning(f"email outbox watcher loop error: {e}")
        await _tick_sleep(600)


# Asosiy ishga tushirish
_bg_tasks: set = set()  # fon vazifalari GC'dan himoya uchun shu yerda saqlanadi


async def main():
    if bot is None or not config.BOT_TOKEN or config.BOT_TOKEN.startswith("YOUR_"):
        logging.error("BOT_TOKEN o'rnatilmagan.")
        return

    # Render portini ochish
    await start_dummy_web_server()

    # Eski webhook tozalanadi — aks holda polling 409 Conflict bilan ishga tushmaydi
    await bot.delete_webhook(drop_pending_updates=True)

    # Supabase'ni kuzatuvchi FON vazifalari — hech qachon to'g'ridan-to'g'ri
    # await qilinmaydi (event loop qotib qolmasin), ichida faqat
    # await asyncio.sleep() ishlatiladi — time.sleep() TAQIQLANADI.
    _bg_tasks.add(asyncio.create_task(homework_watcher()))   # uyga vazifalari
    _bg_tasks.add(asyncio.create_task(voice_watcher()))      # voice_allowed ruxsati
    _bg_tasks.add(asyncio.create_task(grades_watcher()))     # yangi baho
    _bg_tasks.add(asyncio.create_task(messages_watcher()))   # yangi chat xabari
    _bg_tasks.add(asyncio.create_task(receipt_watcher()))    # to'lov cheklari
    _bg_tasks.add(asyncio.create_task(mock_tests_watcher()))       # yangi mock → guruhga
    _bg_tasks.add(asyncio.create_task(mock_attempts_watcher()))    # mock natijasi → ustozga
    _bg_tasks.add(asyncio.create_task(speaking_web_watcher()))     # sayt speaking → ustozga
    _bg_tasks.add(asyncio.create_task(outbox_watcher()))     # telegram_outbox eslatmalari
    # Film subtitrlari hozircha ishlatilmaydi (library_movie_cues bo'sh) —
    # kerak bo'lsa ENABLE_MOVIE_SUBS=1 qo'yiladi, aks holda so'rov ketmaydi.
    if str(os.getenv("ENABLE_MOVIE_SUBS", "")).strip().lower() in ("1", "true", "yes"):
        _bg_tasks.add(asyncio.create_task(movie_subs_watcher()))  # film avtomatik subtitrlari
    _bg_tasks.add(asyncio.create_task(email_outbox_watcher()))  # Gmail xatlari
    _bg_tasks.add(asyncio.create_task(reminders_watcher()))  # uyga vazifa / to'lov eslatmalari

    # Diagnostika: qaysi bot jonli — logda username ko'rinadi
    global _bot_username
    try:
        me = await bot.get_me()
        _bot_username = str(getattr(me, "username", "") or "")
        logging.info(f"DIAGNOSTIKA: bot ishga tushdi -> @{me.username} (id={me.id})")
    except Exception as e:
        logging.error(f"DIAGNOSTIKA: getMe muvaffaqiyatsiz — TOKEN noto'g'ri yoki tarmoqda muammo: {e}")

    # Diagnostika: polling jonli ekanini 60s da bir marta loglaydi
    async def _polling_watchdog():
        while True:
            await asyncio.sleep(60)
            logging.info("DIAGNOSTIKA: POLLING FAOL (60s heartbeat)")

    _bg_tasks.add(asyncio.create_task(_polling_watchdog()))

    logging.info("Bot starting with polling...")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except Exception:
        logging.exception("DIAGNOSTIKA: POLLING TO'XTADI — xatoni ko'ring!")
        raise


if __name__ == "__main__":
    asyncio.run(main())
