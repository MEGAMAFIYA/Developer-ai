"""Admin-only handler: /tuzatish — edit an existing game via 7-step FSM wizard.

Steps (each shows current value + ✅ O'tkazish / ❌ Bekor qilish buttons):
  1. Name          — free text
  2. Description   — free text
  3. Cover image   — photo / image document, yoki 🎬 MP4 YARATISH
                     (o'yinni Mini App'da o'ynab video yozib olish — /yangi dagidek)
  4. HTML file     — .html document  (slug stays the same, links unchanged)
  5. Category      — free text
  6. Tags          — comma-separated free text
  7. Visibility    — inline buttons: 🌍 Ommaviy | 🔒 Yopiq
  → Confirm card  — ✅ Saqlash | ✏️ Yana tahrirlash | ❌ Bekor qilish
"""

import asyncio
import logging
import shutil
from pathlib import Path

from aiogram import Router, Bot, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    FSInputFile,
    WebAppInfo,
)

from config import config
from database.global_db import get_all_games, get_game_by_slug, update_game
from services import recording_bridge
from services.game_video_service import convert_recorded_video_to_mp4
from services.upload_service import (
    save_html, save_image, image_db_url,
    image_ext_from_filename_or_mime, WEBAPP_DIR,
    ASSETS_DIR, GAMES_DIR,
)

logger = logging.getLogger(__name__)
router = Router()

# Background tasks waiting for an uploaded WEBM, keyed by admin user_id.
_EDIT_POLL_TASKS: dict[int, asyncio.Task] = {}
POLL_INTERVAL_SECONDS = 2
POLL_MAX_SECONDS = 15 * 60  # give up waiting after 15 minutes

# Recorded MP4s are kept here until the admin confirms the save, so the
# live cover asset is never overwritten by an unconfirmed recording.
EDIT_VIDEO_TMP_DIR = WEBAPP_DIR / "recording_uploads"

# ── FSM States ────────────────────────────────────────────────────────────────

class EditGameFSM(StatesGroup):
    waiting_name        = State()   # 1 – display name
    waiting_description = State()   # 2 – description
    waiting_image       = State()   # 3 – cover image
    waiting_recording   = State()   # 3b – MP4 recording in the Mini App
    waiting_html        = State()   # 4 – HTML file
    waiting_category    = State()   # 5 – category
    waiting_tags        = State()   # 6 – tags
    waiting_visibility  = State()   # 7 – public / private
    waiting_confirm     = State()   # preview + save


# ── Guard ─────────────────────────────────────────────────────────────────────

def _is_admin(user_id: int) -> bool:
    return user_id == config.ADMIN_ID


# ── Keyboards ─────────────────────────────────────────────────────────────────

def _skip_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ O'tkazish",    callback_data="edit:skip"),
        InlineKeyboardButton(text="❌ Bekor qilish", callback_data="edit:cancel"),
    ]])


def _image_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎬 MP4 YARATISH", callback_data="edit:create_mp4")],
        [
            InlineKeyboardButton(text="✅ O'tkazish",    callback_data="edit:skip"),
            InlineKeyboardButton(text="❌ Bekor qilish", callback_data="edit:cancel"),
        ],
    ])


def _recorder_kb(recorder_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="▶️ O'yinni ochish va yozish",
            web_app=WebAppInfo(url=recorder_url),
        )],
        [InlineKeyboardButton(text="🔄 Holatni tekshirish", callback_data="edit:recording_check")],
        [
            InlineKeyboardButton(text="↩️ Orqaga",       callback_data="edit:recording_back"),
            InlineKeyboardButton(text="❌ Bekor qilish", callback_data="edit:cancel"),
        ],
    ])


def _visibility_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🌍 Ommaviy", callback_data="edit:vis:public"),
            InlineKeyboardButton(text="🔒 Yopiq",   callback_data="edit:vis:private"),
        ],
        [
            InlineKeyboardButton(text="✅ O'tkazish",    callback_data="edit:skip"),
            InlineKeyboardButton(text="❌ Bekor qilish", callback_data="edit:cancel"),
        ],
    ])


def _confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Saqlash",         callback_data="edit:save"),
        InlineKeyboardButton(text="✏️ Yana tahrirlash", callback_data="edit:restart"),
        InlineKeyboardButton(text="❌ Bekor qilish",    callback_data="edit:cancel"),
    ]])


# ── Step prompt senders ───────────────────────────────────────────────────────
# Each _ask_* sets the FSM state and sends the prompt.
# `target` is always a Message (either message or callback.message).

async def _ask_name(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(EditGameFSM.waiting_name)
    await target.answer(
        f"1️⃣ <b>Nomi</b>\n\n"
        f"Hozirgi qiymat: <b>{data['edit_name']}</b>\n\n"
        "Yangi nom yuboring yoki o'tkazib yuboring:",
        parse_mode="HTML",
        reply_markup=_skip_kb(),
    )


async def _ask_description(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(EditGameFSM.waiting_description)
    await target.answer(
        f"2️⃣ <b>Ta'rif</b>\n\n"
        f"Hozirgi qiymat:\n<i>{data['edit_description']}</i>\n\n"
        "Yangi ta'rif yuboring yoki o'tkazib yuboring:",
        parse_mode="HTML",
        reply_markup=_skip_kb(),
    )


async def _ask_image(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    img = data.get("edit_image_url") or "(yo'q)"
    await state.set_state(EditGameFSM.waiting_image)
    await target.answer(
        f"3️⃣ <b>Muqova rasmi</b>\n\n"
        f"Hozirgi rasm: <code>{img}</code>\n\n"
        "Yangi rasm yuboring (foto yoki rasm fayli)\n\n"
        "🎬 <b>MP4 YARATISH</b> — o'yinni o'z telefoningizda ochib, "
        "o'zingiz o'ynab video yozib olasiz.\n\n"
        "Yoki o'tkazib yuboring:",
        parse_mode="HTML",
        reply_markup=_image_kb(),
    )


async def _ask_html(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(EditGameFSM.waiting_html)
    await target.answer(
        f"4️⃣ <b>HTML fayli</b>\n\n"
        f"Hozirgi fayl: <code>{data['edit_html_file']}</code>\n\n"
        "Yangi HTML faylni yuboring yoki o'tkazib yuboring:\n"
        "<i>Slug o'zgarmaydi — mavjud havolalar ishlashda davom etadi.</i>",
        parse_mode="HTML",
        reply_markup=_skip_kb(),
    )


async def _ask_category(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(EditGameFSM.waiting_category)
    await target.answer(
        f"5️⃣ <b>Kategoriya</b>\n\n"
        f"Hozirgi qiymat: <code>{data['edit_category']}</code>\n\n"
        "Yangi kategoriya yuboring yoki o'tkazib yuboring:\n"
        "<i>Masalan: arcade, puzzle, action, strategy, sport</i>",
        parse_mode="HTML",
        reply_markup=_skip_kb(),
    )


async def _ask_tags(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    tags = data.get("edit_tags") or "(yo'q)"
    await state.set_state(EditGameFSM.waiting_tags)
    await target.answer(
        f"6️⃣ <b>Teglar (tags)</b>\n\n"
        f"Hozirgi qiymat: <code>{tags}</code>\n\n"
        "Yangi teglar yuboring (vergul bilan ajrating)\n"
        "yoki o'tkazib yuboring:\n"
        "<i>Masalan: klassik, qiziqarli, yakkabosh</i>",
        parse_mode="HTML",
        reply_markup=_skip_kb(),
    )


async def _ask_visibility(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    current = "🌍 Ommaviy" if data.get("edit_active", True) else "🔒 Yopiq"
    await state.set_state(EditGameFSM.waiting_visibility)
    await target.answer(
        f"7️⃣ <b>Ko'rinish (visibility)</b>\n\n"
        f"Hozirgi holat: {current}\n\n"
        "Yangi holat tanlang yoki o'tkazib yuboring:",
        parse_mode="HTML",
        reply_markup=_visibility_kb(),
    )


async def _ask_confirm(target: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.set_state(EditGameFSM.waiting_confirm)

    active_str = "🌍 Ommaviy" if data.get("edit_active", True) else "🔒 Yopiq"
    tags_str   = data.get("edit_tags") or "—"

    caption = (
        "📋 <b>O'zgartirishlarni tasdiqlang</b>\n\n"
        f"🆔 Slug: <code>{data['slug']}</code>\n"
        f"📛 Nomi: <b>{data['edit_name']}</b>\n"
        f"📝 Ta'rif: {data['edit_description']}\n"
        f"🗂 Kategoriya: <code>{data['edit_category']}</code>\n"
        f"🏷 Teglar: <code>{tags_str}</code>\n"
        f"📄 HTML: <code>{data['edit_html_file']}</code>\n"
        f"👁 Ko'rinish: {active_str}\n\n"
        "<i>Saqlashni tasdiqlaysizmi?</i>"
    )
    kb = _confirm_kb()

    # Newly recorded MP4 → then new image file_id → existing local file → text
    mp4_path = data.get("edit_image_path")
    if data.get("edit_image_kind") == "mp4" and mp4_path and Path(mp4_path).exists():
        await target.answer_video(
            video=FSInputFile(mp4_path), caption=caption, reply_markup=kb,
            parse_mode="HTML", supports_streaming=True,
        )
        return

    new_fid = data.get("edit_image_file_id")
    if new_fid and data.get("edit_image_kind") == "animation":
        await target.answer_animation(
            animation=new_fid, caption=caption, reply_markup=kb, parse_mode="HTML",
        )
        return
    if new_fid and data.get("edit_image_kind") == "gif_document":
        await target.answer_document(
            document=new_fid, caption=caption, reply_markup=kb, parse_mode="HTML",
        )
        return
    if new_fid:
        await target.answer_photo(
            photo=new_fid, caption=caption, reply_markup=kb, parse_mode="HTML",
        )
        return

    orig_url = data.get("edit_image_url", "")
    if orig_url.startswith("/webapp/"):
        fp = WEBAPP_DIR / orig_url.removeprefix("/webapp/")
        if fp.exists():
            try:
                if fp.suffix.lower() == ".mp4":
                    await target.answer_video(
                        video=FSInputFile(str(fp)),
                        caption=caption, reply_markup=kb, parse_mode="HTML",
                        supports_streaming=True,
                    )
                elif fp.suffix.lower() == ".gif":
                    await target.answer_document(
                        document=FSInputFile(str(fp)),
                        caption=caption, reply_markup=kb, parse_mode="HTML",
                    )
                else:
                    await target.answer_photo(
                        photo=FSInputFile(str(fp)),
                        caption=caption, reply_markup=kb, parse_mode="HTML",
                    )
                return
            except Exception as exc:
                logger.warning("Preview photo failed: %s", exc)

    await target.answer(caption, reply_markup=kb, parse_mode="HTML")


# ── Step → next-step map (populated after function definitions) ───────────────
# Filled at module bottom to avoid forward-reference issues.
_NEXT_STEP: dict = {}


# ── /tuzatish command ─────────────────────────────────────────────────────────

@router.message(Command("tuzatish"))
async def cmd_tuzatish(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await message.answer("⛔ Bu buyruq faqat admin uchun!")
        return

    _cleanup_recording(message.from_user.id)
    await state.clear()
    games = await get_all_games(only_active=False)

    if not games:
        await message.answer("😔 Hali hech qanday o'yin qo'shilmagan.")
        return

    # Build 2-column button grid
    # callback_data = "eg:{slug}" (prefix 3 chars; slug ≤ 61 chars safe)
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for g in games:
        status = "✅" if g["active"] else "🔒"
        row.append(InlineKeyboardButton(
            text=f"{status} {g['name']}",
            callback_data=f"eg:{g['slug']}",
        ))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    await message.answer(
        "✏️ <b>Qaysi o'yinni tahrirlash kerak?</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


# ── Game selection callback ───────────────────────────────────────────────────

@router.callback_query(F.data.startswith("eg:"))
async def cb_select_game(callback: CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return

    slug = callback.data[3:]          # strip "eg:" prefix
    game = await get_game_by_slug(slug)
    if not game:
        await callback.answer("❌ O'yin topilmadi!", show_alert=True)
        return

    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)

    # Seed FSM data: all edit_* values start from the current DB row
    await state.set_data({
        "slug":               game["slug"],
        "orig_image_url":     game.get("image_url", ""),
        # Working values — modified step by step
        "edit_name":          game["name"],
        "edit_description":   game["description"],
        "edit_image_url":     game.get("image_url", ""),
        "edit_image_file_id": None,
        "edit_image_ext":     None,
        "edit_image_kind":    None,
        "edit_image_path":    None,
        "edit_html_file":     game.get("html_file", f"{game['slug']}.html"),
        "edit_html_file_id":  None,
        "edit_category":      game.get("category", "arcade"),
        "edit_tags":          game.get("tags", ""),
        "edit_active":        game.get("active", True),
    })

    await callback.message.answer(
        f"✏️ <b>{game['name']}</b> o'yinini tahrirlash boshlandi.\n\n"
        "Har bir qadam uchun yangi qiymat yuboring yoki\n"
        "<b>✅ O'tkazish</b> — hozirgi qiymatni saqlash.",
        parse_mode="HTML",
    )
    await _ask_name(callback.message, state)


# ── Step 1: Name ──────────────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_name)
async def step_name(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("⚠️ Iltimos, matn kiriting.")
        return
    name = message.text.strip()
    if len(name) < 2:
        await message.answer("⚠️ Nom kamida 2 ta belgidan iborat bo'lishi kerak.")
        return
    await state.update_data(edit_name=name)
    await _ask_description(message, state)


# ── Step 2: Description ───────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_description)
async def step_description(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("⚠️ Iltimos, matn kiriting.")
        return
    await state.update_data(edit_description=message.text.strip())
    await _ask_image(message, state)


# ── Step 3: Cover image ───────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_image)
async def step_image(message: Message, state: FSMContext) -> None:
    file_id: str | None = None
    ext = ".jpg"
    image_kind = "photo"

    if message.photo:
        file_id = message.photo[-1].file_id

    elif message.animation:
        animation = message.animation
        # Telegram's Animation metadata can omit MIME/name. The downloaded
        # bytes are validated as GIF before they are persisted.
        ext = ".gif"
        file_id = animation.file_id
        image_kind = "animation"

    elif message.document:
        doc  = message.document
        ext = image_ext_from_filename_or_mime(doc.file_name, doc.mime_type)
        if ext is None:
            await message.answer(
                "⚠️ Faqat rasm fayllari qabul qilinadi (JPEG, PNG, GIF, WEBP)."
            )
            return
        file_id = doc.file_id
        image_kind = "gif_document" if ext == ".gif" else "document"

    else:
        await message.answer(
            "⚠️ Iltimos, rasmni foto yoki rasm fayli sifatida yuboring "
            "yoki 🎬 MP4 YARATISH tugmasini bosing.",
            reply_markup=_image_kb(),
        )
        return

    await state.update_data(
        edit_image_file_id=file_id,
        edit_image_ext=ext,
        edit_image_kind=image_kind,
        edit_image_path=None,
    )
    await _ask_html(message, state)


# ── Step 3b: 🎬 MP4 YARATISH — record gameplay in the Mini App ────────────────

def _cleanup_recording(user_id: int) -> None:
    """Cancel the poll task and any pending recording session of this admin."""
    task = _EDIT_POLL_TASKS.pop(user_id, None)
    if task and not task.done():
        task.cancel()
    recording_bridge.cancel_sessions_for_user(user_id)


@router.callback_query(F.data == "edit:create_mp4", EditGameFSM.waiting_image)
async def cb_create_mp4(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    if not callback.message:
        await callback.answer()
        return

    data = await state.get_data()
    slug = data["slug"]

    # The recorder iframes /games/{slug}, i.e. the HTML currently on disk.
    if not (GAMES_DIR / f"{slug}.html").exists():
        await callback.answer(
            "❌ O'yinning HTML fayli serverda topilmadi.", show_alert=True
        )
        return

    await callback.answer("🎬 MP4 rejimi tayyorlanmoqda...")

    user_id = callback.from_user.id
    chat_id = callback.message.chat.id
    _cleanup_recording(user_id)  # stale session/task from a previous attempt

    token = recording_bridge.create_session(user_id=user_id, chat_id=chat_id, slug=slug)
    await state.update_data(edit_recording_token=token)
    await state.set_state(EditGameFSM.waiting_recording)

    recorder_url = f"{config.WEBAPP_URL.rstrip('/')}/record/{slug}?token={token}"
    await callback.message.answer(
        "🎮 <b>O'yin tayyor!</b>\n\n"
        "▶️ tugmasini bosing — o'yin to'g'ridan-to'g'ri SIZNING "
        "telefoningizda ochiladi.\n\n"
        "🎥 <b>YOZISH</b> — sahifa ichida video yozishni boshlaydi\n"
        "⏹ <b>TO'XTATISH</b> — yozishni tugatadi va avtomatik yuboradi\n\n"
        "Yuborilgach, shu suhbatga o'zimiz qaytamiz — "
        "hech narsa bosishingiz shart emas.\n\n"
        "<i>Eslatma: hozir serverdagi joriy HTML yoziladi.</i>",
        parse_mode="HTML",
        reply_markup=_recorder_kb(recorder_url),
    )

    _EDIT_POLL_TASKS[user_id] = asyncio.create_task(
        _poll_recording_upload(bot, chat_id, user_id, token, state)
    )


async def _finalize_uploaded_recording(
    bot: Bot, chat_id: int, token: str, state: FSMContext
) -> None:
    """Convert the uploaded WEBM to MP4, keep it pending, continue to step 4."""
    session = recording_bridge.get_session(token)
    if not session or session.status != "uploaded" or not session.webm_path:
        return

    status_msg = await bot.send_message(
        chat_id,
        "🎬 <b>Video qabul qilindi!</b>\n\n"
        "📐 640×360 formatga o'tkazilmoqda...\n"
        "⏳ Iltimos, kuting...",
        parse_mode="HTML",
    )
    try:
        # Temp file — copied over the live cover only when the admin saves.
        EDIT_VIDEO_TMP_DIR.mkdir(parents=True, exist_ok=True)
        mp4_path = await convert_recorded_video_to_mp4(
            source=session.webm_path,
            destination=EDIT_VIDEO_TMP_DIR / f"{session.slug}.edit_{token}.mp4",
        )

        # Replace any earlier pending recording.
        old = (await state.get_data()).get("edit_image_path")
        if old and old != str(mp4_path):
            Path(old).unlink(missing_ok=True)

        await state.update_data(
            edit_image_file_id=None,
            edit_image_ext=".mp4",
            edit_image_kind="mp4",
            edit_image_path=str(mp4_path),
        )
        await bot.send_video(
            chat_id=chat_id,
            video=FSInputFile(str(mp4_path)),
            caption="✅ <b>MP4 tayyor!</b> Yangi muqova sifatida saqlanadi.",
            parse_mode="HTML",
            supports_streaming=True,
        )
        await _ask_html(status_msg, state)
        logger.info("[EDIT RECORDING] MP4 finalized: slug=%s path=%s", session.slug, mp4_path)
    except Exception as exc:
        logger.exception("[EDIT RECORDING] Finalize failed: %s", exc)
        await status_msg.edit_text(
            "❌ <b>MP4 yaratishda xato</b>\n\n"
            f"<code>{str(exc)[:800]}</code>\n\n"
            "🎬 MP4 YARATISH tugmasi orqali qaytadan urinib ko'rishingiz "
            "yoki rasm yuborishingiz mumkin.",
            parse_mode="HTML",
        )
        await _ask_image(status_msg, state)
    finally:
        recording_bridge.pop_session(token)
        try:
            if session.webm_path and session.webm_path.exists():
                session.webm_path.unlink(missing_ok=True)
        except Exception:
            pass


async def _poll_recording_upload(
    bot: Bot, chat_id: int, user_id: int, token: str, state: FSMContext
) -> None:
    """Wait in the background until the Mini App uploads the WEBM."""
    try:
        elapsed = 0
        while elapsed < POLL_MAX_SECONDS:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            elapsed += POLL_INTERVAL_SECONDS

            # Admin moved on / cancelled → stop silently.
            if await state.get_state() != EditGameFSM.waiting_recording.state:
                return
            session = recording_bridge.get_session(token)
            if not session:
                return

            if session.status == "uploaded":
                await _finalize_uploaded_recording(bot, chat_id, token, state)
                return
            if session.status == "error":
                await bot.send_message(
                    chat_id, f"❌ Video yozishda xato: {session.error or 'noma`lum xato'}"
                )
                recording_bridge.pop_session(token)
                await state.set_state(EditGameFSM.waiting_image)
                return

        await bot.send_message(
            chat_id,
            "⌛ <b>Video yozish vaqti tugadi.</b>\n\n"
            "🎬 MP4 YARATISH tugmasi orqali qaytadan urinib ko'ring "
            "yoki rasm yuboring.",
            parse_mode="HTML",
        )
        recording_bridge.pop_session(token)
        if await state.get_state() == EditGameFSM.waiting_recording.state:
            await state.set_state(EditGameFSM.waiting_image)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("[EDIT RECORDING] Poll task crashed: token=%s", token)
    finally:
        if _EDIT_POLL_TASKS.get(user_id) is asyncio.current_task():
            _EDIT_POLL_TASKS.pop(user_id, None)


@router.callback_query(F.data == "edit:recording_check", EditGameFSM.waiting_recording)
async def cb_recording_check(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    token = (await state.get_data()).get("edit_recording_token")
    session = recording_bridge.get_session(token) if token else None
    if not session:
        await callback.answer(
            "❌ Session topilmadi yoki muddati tugagan. "
            "Orqaga qaytib, MP4 YARATISH tugmasini qayta bosing.",
            show_alert=True,
        )
        return
    if session.status == "uploaded":
        await callback.answer("✅ Video topildi, ishlanmoqda...")
        await _finalize_uploaded_recording(bot, callback.message.chat.id, token, state)
        return
    if session.status == "error":
        await callback.answer(f"❌ Xato: {session.error}", show_alert=True)
        return
    await callback.answer(
        "⏳ Hali video yuborilmagan. O'ynab, 🎥 YOZISH / ⏹ TO'XTATISH "
        "tugmalarini bosing.",
        show_alert=True,
    )


@router.callback_query(F.data == "edit:recording_back", EditGameFSM.waiting_recording)
async def cb_recording_back(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer("↩️ Orqaga")
    _cleanup_recording(callback.from_user.id)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _ask_image(callback.message, state)


@router.message(EditGameFSM.waiting_recording)
async def step_recording_text(message: Message) -> None:
    await message.answer(
        "⏳ Video yozilishi kutilmoqda. ▶️ tugmasi orqali o'yinni oching, "
        "yoki ↩️ Orqaga / ❌ Bekor qilish tugmalaridan foydalaning."
    )


# ── Step 4: HTML file ─────────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_html)
async def step_html(message: Message, state: FSMContext) -> None:
    doc = message.document
    if not doc:
        await message.answer(
            "⚠️ Iltimos, HTML faylni <b>fayl (document)</b> sifatida yuboring.",
            parse_mode="HTML",
            reply_markup=_skip_kb(),
        )
        return
    if not (doc.file_name or "").lower().endswith(".html"):
        await message.answer(
            "⚠️ Faqat <code>.html</code> kengaytmali fayl qabul qilinadi.",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    await state.update_data(
        edit_html_file_id=doc.file_id,
        edit_html_file=f"{data['slug']}.html",   # always slug-named
    )
    await _ask_category(message, state)


# ── Step 5: Category ──────────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_category)
async def step_category(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("⚠️ Iltimos, matn kiriting.")
        return
    await state.update_data(edit_category=message.text.strip().lower())
    await _ask_tags(message, state)


# ── Step 6: Tags ──────────────────────────────────────────────────────────────

@router.message(EditGameFSM.waiting_tags)
async def step_tags(message: Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("⚠️ Iltimos, matn kiriting.")
        return
    await state.update_data(edit_tags=message.text.strip())
    await _ask_visibility(message, state)


# ── Step 7: Visibility — inline buttons only ──────────────────────────────────

@router.callback_query(
    F.data.in_({"edit:vis:public", "edit:vis:private"}),
    EditGameFSM.waiting_visibility,
)
async def cb_visibility(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(edit_active=(callback.data == "edit:vis:public"))
    await callback.answer()
    await _ask_confirm(callback.message, state)


@router.message(EditGameFSM.waiting_visibility)
async def step_visibility_text(message: Message) -> None:
    """Guard: nudge user to use buttons instead of typing."""
    await message.answer(
        "⚠️ Iltimos, quyidagi tugmalardan birini tanlang:",
        reply_markup=_visibility_kb(),
    )


# ── Confirm step: ignore stray messages ───────────────────────────────────────

@router.message(EditGameFSM.waiting_confirm)
async def step_confirm_text(message: Message) -> None:
    await message.answer(
        "⚠️ Tasdiqlash uchun quyidagi tugmalardan foydalaning:",
        reply_markup=_confirm_kb(),
    )


# ── Shared callback: O'tkazish (skip current step) ────────────────────────────

@router.callback_query(F.data == "edit:skip")
async def cb_skip(callback: CallbackQuery, state: FSMContext) -> None:
    current = await state.get_state()
    next_fn = _NEXT_STEP.get(current)
    if next_fn is None:
        await callback.answer("⚠️ Noto'g'ri holat", show_alert=True)
        return
    await callback.answer("✅ O'tkazildi")
    await next_fn(callback.message, state)


# ── Shared callback: Bekor qilish ─────────────────────────────────────────────

@router.callback_query(F.data == "edit:cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    _cleanup_recording(callback.from_user.id)
    pending = (await state.get_data()).get("edit_image_path")
    if pending:
        Path(pending).unlink(missing_ok=True)
    await state.clear()
    await callback.answer("❌ Bekor qilindi")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer("❌ Tahrirlash bekor qilindi.")


# ── Confirm: Saqlash ──────────────────────────────────────────────────────────

@router.callback_query(F.data == "edit:save", EditGameFSM.waiting_confirm)
async def cb_save(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer("⏳ Saqlanmoqda...")
    data = await state.get_data()
    await state.clear()

    slug      = data["slug"]
    image_url = data["edit_image_url"]   # may be updated below

    try:
        # 1. Replace HTML on disk if a new file was uploaded
        gh_status_line = ""
        if data.get("edit_html_file_id"):
            html_path = await save_html(bot, data["edit_html_file_id"], slug)
            logger.info("Replaced HTML for slug=%s", slug)

            # Match /yangi: keep the runtime save, then persist the same HTML
            # through the shared GitHub project provider when enabled.
            if config.AUTO_GITHUB_PUSH:
                from services.github_service import push_game_html

                gh_ok, gh_msg = await push_game_html(slug, html_path.read_bytes())
                if gh_ok:
                    logger.info("GitHub HTML update OK: slug=%s | %s", slug, gh_msg)
                    gh_status_line = "\n🐙 GitHub: ✅ HTML push qilindi"
                else:
                    logger.error("GitHub HTML update FAILED: slug=%s | %s", slug, gh_msg)
                    gh_status_line = "\n🐙 GitHub: ⚠️ HTML push amalga oshmadi (o'yin saqlandi)"
                    await callback.message.answer(
                        f"⚠️ <b>GitHub HTML push xatosi</b>\n\n"
                        f"O'yin muvaffaqiyatli saqlandi, lekin HTML GitHub'ga push qilinmadi.\n\n"
                        f"<code>{gh_msg[:300]}</code>",
                        parse_mode="HTML",
                    )
            else:
                logger.info("[GITHUB] AUTO_GITHUB_PUSH=False — HTML push o'tkazib yuborildi")

        # 2. Replace image on disk if a new image / recorded MP4 is pending
        image_path = None
        mp4_tmp = data.get("edit_image_path")
        if data.get("edit_image_kind") == "mp4" and mp4_tmp:
            if not Path(mp4_tmp).exists():
                raise RuntimeError("MP4 fayl topilmadi.")
            ASSETS_DIR.mkdir(parents=True, exist_ok=True)
            image_path = ASSETS_DIR / f"{slug}.mp4"
            shutil.copyfile(mp4_tmp, image_path)
            Path(mp4_tmp).unlink(missing_ok=True)
        elif data.get("edit_image_file_id") and data.get("edit_image_ext"):
            image_path = await save_image(
                bot, data["edit_image_file_id"], slug, data["edit_image_ext"]
            )

        if image_path is not None:
            image_url = image_db_url(slug, image_path.suffix)
            logger.info("Replaced image for slug=%s → %s", slug, image_url)

            # Keep the runtime save above non-fatal to GitHub: the game and its
            # local asset must still be persisted if the remote update fails.
            if config.AUTO_GITHUB_PUSH:
                from services.github_service import push_game_image

                gh_ok, gh_msg = await push_game_image(
                    slug,
                    image_path.read_bytes(),
                    image_path.suffix,
                )
                if gh_ok:
                    logger.info("GitHub image update OK: slug=%s | %s", slug, gh_msg)
                    gh_status_line += "\n🐙 GitHub: ✅ rasm asset push qilindi"
                else:
                    logger.error("GitHub image update FAILED: slug=%s | %s", slug, gh_msg)
                    gh_status_line += (
                        "\n🐙 GitHub: ⚠️ rasm push amalga oshmadi (o'yin saqlandi)"
                    )
                    await callback.message.answer(
                        "⚠️ <b>GitHub rasm push xatosi</b>\n\n"
                        "O'yin va lokal rasm muvaffaqiyatli saqlandi, "
                        "lekin rasm GitHub'ga push qilinmadi.\n\n"
                        f"<code>{gh_msg[:300]}</code>",
                        parse_mode="HTML",
                    )
            else:
                logger.info("[GITHUB] AUTO_GITHUB_PUSH=False — image push o'tkazib yuborildi")

        # 3. Update database (ID and slug never change)
        game = await update_game(
            slug        = slug,
            name        = data["edit_name"],
            description = data["edit_description"],
            image_url   = image_url,
            html_file   = data["edit_html_file"],
            category    = data["edit_category"],
            tags        = data.get("edit_tags", ""),
            active      = data.get("edit_active", True),
        )

        # 4. Remove confirm buttons from preview message
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

        # 5. Confirmation summary
        active_str = "🌍 Ommaviy" if game.get("active") else "🔒 Yopiq"
        await callback.message.answer(
            "✅ <b>O'yin muvaffaqiyatli yangilandi!</b>\n\n"
            f"🆔 Slug: <code>{game['slug']}</code>\n"
            f"📛 Nomi: <b>{game['name']}</b>\n"
            f"📝 Ta'rif: {game['description']}\n"
            f"🗂 Kategoriya: {game['category']}\n"
            f"🏷 Teglar: {game.get('tags') or '—'}\n"
            f"📄 HTML: <code>{game['html_file']}</code>\n"
            f"👁 Ko'rinish: {active_str}\n\n"
            f"Ko'rish: /oyinlar {game['slug']}"
            f"{gh_status_line}",
            parse_mode="HTML",
        )

        # 6. Show the live game card (only if public)
        if game.get("active"):
            from services.game_service import send_game_card
            await send_game_card(callback.message, game)

        logger.info("Admin updated game: slug=%s", slug)

    except Exception:
        logger.exception("Failed to update game slug=%s", slug)
        await callback.message.answer(
            "❌ Xato yuz berdi. Qayta urinib ko'ring: /tuzatish"
        )


# ── Confirm: Yana tahrirlash (restart from step 1) ───────────────────────────

@router.callback_query(F.data == "edit:restart", EditGameFSM.waiting_confirm)
async def cb_restart(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer("✏️ Qayta tahrirlash...")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    # Keep all edit_* values so the next pass shows already-changed values
    await _ask_name(callback.message, state)


# ── Step → next-step dispatch map ─────────────────────────────────────────────
# Must be defined AFTER all _ask_* functions to avoid forward-reference issues.

_NEXT_STEP = {
    EditGameFSM.waiting_name.state:        _ask_description,
    EditGameFSM.waiting_description.state: _ask_image,
    EditGameFSM.waiting_image.state:       _ask_html,
    EditGameFSM.waiting_html.state:        _ask_category,
    EditGameFSM.waiting_category.state:    _ask_tags,
    EditGameFSM.waiting_tags.state:        _ask_visibility,
    EditGameFSM.waiting_visibility.state:  _ask_confirm,
}
