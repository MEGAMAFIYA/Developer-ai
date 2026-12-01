"""Developer Mode › 📢 Reklama

Oqim
────
1. Admin «📢 Reklama» ni bosadi.
2. «▶️ Boshlash» → bot guruh ID sini so'raydi.
3. Admin ID yuboradi → ulangan Telegram akkaunt guruhni topadi.
4. Bot necha daqiqada bir o'yin tashlash kerakligini so'raydi.
5. Faol o'yinlar guruhga navbat bilan, aylanma tartibda tashlanadi.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import config as cfg
from handlers.developer.callbacks import (
    DEV_REKLAMA,
    DEV_REKLAMA_START,
    DEV_REKLAMA_STOP,
    DEV_REKLAMA_NOW,
    DEV_REKLAMA_CANCEL,
)
from handlers.developer.modules.ai.action_log import log_action
from services.reklama_service import (
    reklama,
    ReklamaError,
    MIN_INTERVAL,
    MAX_INTERVAL,
)

logger = logging.getLogger(__name__)
router = Router(name="dev:reklama")


class ReklamaFSM(StatesGroup):
    waiting_group = State()
    waiting_interval = State()


# ── Guard ─────────────────────────────────────────────────────────────────────

def _is_admin(uid: int) -> bool:
    return uid == cfg.config.ADMIN_ID


async def _guard(q: CallbackQuery) -> bool:
    if _is_admin(q.from_user.id):
        return True
    await q.answer("⛔ Ruxsat yo'q.", show_alert=True)
    return False


# ── UI ────────────────────────────────────────────────────────────────────────

def _menu_kb() -> InlineKeyboardMarkup:
    rows = []
    if reklama.running:
        rows.append([
            InlineKeyboardButton(text="⏹ To'xtatish", callback_data=DEV_REKLAMA_STOP),
            InlineKeyboardButton(text="📨 Hozir yuborish", callback_data=DEV_REKLAMA_NOW),
        ])
        rows.append([InlineKeyboardButton(text="🔁 Guruh/vaqtni o'zgartirish", callback_data=DEV_REKLAMA_START)])
    else:
        rows.append([InlineKeyboardButton(text="▶️ Boshlash", callback_data=DEV_REKLAMA_START)])
        rows.append([InlineKeyboardButton(text="📨 Hozir yuborish (sinov)", callback_data=DEV_REKLAMA_NOW)])
    rows.append([
        InlineKeyboardButton(text="🔄 Yangilash", callback_data=DEV_REKLAMA),
        InlineKeyboardButton(text="⬅️ Orqaga", callback_data="dev:menu"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="❌ Bekor qilish", callback_data=DEV_REKLAMA_CANCEL),
    ]])


async def _status_text() -> str:
    await reklama.load_saved()

    if not reklama.is_configured():
        acc = "🔴 Ulanmagan (TG_API_ID / TG_API_HASH / TG_SESSION kerak)"
    else:
        acc = "🟢 Sozlangan"

    state = "🟢 Ishlayapti" if reklama.running else "⚪️ To'xtatilgan"
    group = (
        f"{html.escape(reklama.group_title)} <code>{reklama.group_id}</code>"
        if reklama.group_id else "—"
    )
    every = f"{reklama.interval_min} daqiqa" if reklama.interval_min else "—"
    last = html.escape(reklama.last_game) if reklama.last_game else "—"
    err = (
        f"\n⚠️ Oxirgi xato: <code>{html.escape(reklama.last_error)}</code>"
        if reklama.last_error else ""
    )

    return (
        "📢 <b>Reklama</b>\n\n"
        "Ulangan Telegram akkaunt orqali guruhga o'yinlarni navbat bilan "
        "(@bot orqali) tashlab turadi.\n\n"
        f"👤 Akkaunt: {acc}\n"
        f"📍 Holat: {state}\n"
        f"👥 Guruh: {group}\n"
        f"⏱ Oraliq: {every}\n"
        f"📨 Yuborilgan: {reklama.sent_count} ta\n"
        f"🎮 Oxirgi o'yin: {last}"
        f"{err}"
    )


async def _show_menu(target: Message | CallbackQuery) -> None:
    text = await _status_text()
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=_menu_kb(), parse_mode="HTML")
        except Exception:
            # "message is not modified" va h.k.
            pass
    else:
        await target.answer(text, reply_markup=_menu_kb(), parse_mode="HTML")


# ── Menu ──────────────────────────────────────────────────────────────────────

@router.callback_query(lambda c: c.data == DEV_REKLAMA)
async def cb_reklama_menu(q: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _guard(q):
        return
    await state.clear()
    await q.answer()
    _attach_notifier(bot, q.from_user.id)
    await _show_menu(q)


def _attach_notifier(bot: Bot, admin_id: int) -> None:
    """Sikl xatoga uchrasa adminga xabar yuborish uchun."""

    async def _notify(text: str) -> None:
        await bot.send_message(admin_id, text, parse_mode="HTML")

    reklama.set_notify(_notify)


# ── Boshlash: 1) guruh ID ─────────────────────────────────────────────────────

@router.callback_query(lambda c: c.data == DEV_REKLAMA_START)
async def cb_start(q: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not await _guard(q):
        return

    if not reklama.is_configured():
        await q.answer(
            "Avval Telegram akkaunt (TG_API_ID, TG_API_HASH, TG_SESSION) ulanishi kerak.",
            show_alert=True,
        )
        return

    await q.answer()
    _attach_notifier(bot, q.from_user.id)
    await state.set_state(ReklamaFSM.waiting_group)
    await q.message.edit_text(
        "📢 <b>Reklama — guruh</b>\n\n"
        "Guruh <b>ID</b> sini yuboring.\n"
        "Masalan: <code>-1001234567890</code>\n"
        "(@username yoki t.me havola ham bo'ladi)\n\n"
        "ℹ️ Ulangan Telegram akkaunt shu guruhga a'zo bo'lishi va "
        "yozish huquqiga ega bo'lishi kerak.",
        reply_markup=_cancel_kb(),
        parse_mode="HTML",
    )


@router.message(StateFilter(ReklamaFSM.waiting_group))
async def msg_group(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        return

    raw = (message.text or "").strip()
    wait = await message.answer("🔎 Guruh qidirilmoqda…")

    try:
        gid, title = await reklama.resolve_group(raw)
    except ReklamaError as exc:
        await wait.edit_text(
            f"❌ {html.escape(str(exc))}\n\nQayta yuboring yoki bekor qiling.",
            reply_markup=_cancel_kb(),
            parse_mode="HTML",
        )
        return
    except Exception as exc:
        logger.exception("[REKLAMA] resolve_group")
        await wait.edit_text(
            f"❌ Xato: <code>{html.escape(str(exc))[:300]}</code>",
            reply_markup=_cancel_kb(),
            parse_mode="HTML",
        )
        return

    await state.update_data(group_id=gid, group_title=title)
    await state.set_state(ReklamaFSM.waiting_interval)
    await wait.edit_text(
        f"✅ Guruh topildi: <b>{html.escape(title)}</b> <code>{gid}</code>\n\n"
        f"⏱ Necha <b>daqiqada</b> bir o'yin tashlansin?\n"
        f"Raqam yuboring ({MIN_INTERVAL}–{MAX_INTERVAL}). Masalan: <code>30</code>\n\n"
        "⚠️ Juda tez-tez tashlansa, Telegram akkauntni cheklashi (spam) mumkin.",
        reply_markup=_cancel_kb(),
        parse_mode="HTML",
    )


# ── Boshlash: 2) oraliq ───────────────────────────────────────────────────────

@router.message(StateFilter(ReklamaFSM.waiting_interval))
async def msg_interval(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        return

    txt = (message.text or "").strip()
    if not txt.isdigit() or not (MIN_INTERVAL <= int(txt) <= MAX_INTERVAL):
        await message.answer(
            f"❌ {MIN_INTERVAL}–{MAX_INTERVAL} orasida butun son yuboring.",
            reply_markup=_cancel_kb(),
        )
        return

    data = await state.get_data()
    await state.clear()

    try:
        await reklama.start(
            int(data["group_id"]), str(data["group_title"]), int(txt)
        )
    except ReklamaError as exc:
        await message.answer(f"❌ {html.escape(str(exc))}", parse_mode="HTML")
        return

    await log_action(
        message.from_user.id, "REKLAMA_START",
        f"group={data['group_id']}", f"every={txt}min",
    )
    await message.answer(
        f"✅ Reklama boshlandi!\n\n"
        f"👥 {html.escape(str(data['group_title']))}\n"
        f"⏱ Har {txt} daqiqada bitta o'yin, navbat bilan.",
        parse_mode="HTML",
    )
    await _show_menu(message)


# ── To'xtatish / hozir yuborish / bekor ───────────────────────────────────────

@router.callback_query(lambda c: c.data == DEV_REKLAMA_STOP)
async def cb_stop(q: CallbackQuery) -> None:
    if not await _guard(q):
        return
    await reklama.stop()
    await log_action(q.from_user.id, "REKLAMA_STOP", "", "ok")
    await q.answer("⏹ To'xtatildi")
    await _show_menu(q)


@router.callback_query(lambda c: c.data == DEV_REKLAMA_NOW)
async def cb_now(q: CallbackQuery, bot: Bot) -> None:
    if not await _guard(q):
        return
    if not reklama.is_configured():
        await q.answer("Telegram akkaunt ulanmagan.", show_alert=True)
        return
    await q.answer("⏳ Yuborilmoqda…")
    _attach_notifier(bot, q.from_user.id)
    try:
        slug = await reklama.send_once()
        await q.message.answer(f"📨 Yuborildi: <code>{html.escape(slug)}</code>", parse_mode="HTML")
    except ReklamaError as exc:
        await q.message.answer(f"❌ {html.escape(str(exc))}", parse_mode="HTML")
    except Exception as exc:
        logger.exception("[REKLAMA] send_once")
        await q.message.answer(
            f"❌ Xato: <code>{html.escape(str(exc))[:300]}</code>", parse_mode="HTML"
        )
    await _show_menu(q)


@router.callback_query(lambda c: c.data == DEV_REKLAMA_CANCEL)
async def cb_cancel(q: CallbackQuery, state: FSMContext) -> None:
    if not await _guard(q):
        return
    await state.clear()
    await q.answer("Bekor qilindi")
    await _show_menu(q)
