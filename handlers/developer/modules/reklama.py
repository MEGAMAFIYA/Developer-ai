"""Developer Mode › 📢 Reklama

Oqim
────
1. Admin «📢 Reklama» ni bosadi.
2. «▶️ Boshlash» → bot guruh ID sini so'raydi.
3. Admin bitta yoki bir nechta ID yuboradi (har qatorga bittadan) →
   ulangan Telegram akkaunt guruhlarni topadi.
4. Bot necha daqiqada bir o'yin tashlash kerakligini so'raydi.
5. Faol o'yinlar har guruhga alohida, navbat bilan (aylanma tartibda) tashlanadi.
6. Guruhlarni alohida yoqish/o'chirish va o'chirib tashlash mumkin.
"""

from __future__ import annotations

import html
import logging
import re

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
    DEV_REKLAMA_TOGGLE,
    DEV_REKLAMA_DEL,
    DEV_REKLAMA_ALL_ON,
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
    for g in reklama.groups.values():
        icon = "🟢" if g.running else "⚪️"
        rows.append([
            InlineKeyboardButton(
                text=f"{icon} {g.title[:22]} · {g.interval} daq",
                callback_data=f"{DEV_REKLAMA_TOGGLE}{g.id}",
            ),
            InlineKeyboardButton(text="🗑", callback_data=f"{DEV_REKLAMA_DEL}{g.id}"),
        ])
    rows.append([InlineKeyboardButton(text="➕ Guruh qo'shish", callback_data=DEV_REKLAMA_START)])
    if reklama.groups:
        if reklama.running:
            rows.append([
                InlineKeyboardButton(text="⏹ Hammasini to'xtatish", callback_data=DEV_REKLAMA_STOP),
                InlineKeyboardButton(text="📨 Hozir yuborish", callback_data=DEV_REKLAMA_NOW),
            ])
        else:
            rows.append([
                InlineKeyboardButton(text="▶️ Hammasini boshlash", callback_data=DEV_REKLAMA_ALL_ON),
                InlineKeyboardButton(text="📨 Hozir (sinov)", callback_data=DEV_REKLAMA_NOW),
            ])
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

    if reklama.groups:
        lines = []
        for g in reklama.groups.values():
            icon = "🟢" if g.running else "⚪️"
            line = (
                f"{icon} {html.escape(g.title)} <code>{g.id}</code> — "
                f"har {g.interval} daq, {g.sent_count} ta"
            )
            if g.last_error:
                line += f"\n    ⚠️ <code>{html.escape(g.last_error)}</code>"
            lines.append(line)
        groups = "\n".join(lines)
    else:
        groups = "—"

    return (
        "📢 <b>Reklama</b>\n\n"
        "Ulangan Telegram akkaunt orqali guruhlarga o'yinlarni navbat bilan "
        "(@bot orqali) tashlab turadi.\n\n"
        f"👤 Akkaunt: {acc}\n"
        f"📍 Holat: {state}\n"
        f"📨 Jami yuborilgan: {reklama.sent_count} ta\n\n"
        f"👥 <b>Guruhlar ({len(reklama.groups)}):</b>\n{groups}\n\n"
        "Guruh nomini bosing — yoqish/o'chirish, 🗑 — ro'yxatdan olib tashlash."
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
        "📢 <b>Reklama — guruh qo'shish</b>\n\n"
        "Guruh <b>ID</b> sini yuboring.\n"
        "Masalan: <code>-1001234567890</code>\n"
        "(@username yoki t.me havola ham bo'ladi)\n\n"
        "➕ <b>Bir nechta guruh</b> qo'shish uchun har birini yangi qatordan "
        "(yoki vergul bilan) yozing:\n"
        "<code>-1001111111111\n-1002222222222\n@guruh_nomi</code>\n\n"
        "ℹ️ Ulangan Telegram akkaunt shu guruhlarga a'zo bo'lishi va "
        "yozish huquqiga ega bo'lishi kerak.",
        reply_markup=_cancel_kb(),
        parse_mode="HTML",
    )


@router.message(StateFilter(ReklamaFSM.waiting_group))
async def msg_group(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        return

    # qator / vergul / nuqtali vergul / bo'sh joy bilan ajratilgan ID lar
    tokens = [t for t in re.split(r"[\s,;]+", (message.text or "").strip()) if t]
    if not tokens:
        await message.answer("❌ Guruh ID yuboring.", reply_markup=_cancel_kb())
        return
    tokens = list(dict.fromkeys(tokens))[:20]

    wait = await message.answer(f"🔎 Guruh qidirilmoqda… ({len(tokens)} ta)")

    found: dict[int, str] = {}
    failed: list[str] = []
    for raw in tokens:
        try:
            gid, title = await reklama.resolve_group(raw)
            found[gid] = title
        except ReklamaError as exc:
            failed.append(f"• <code>{html.escape(raw)}</code> — {html.escape(str(exc))[:120]}")
        except Exception as exc:
            logger.exception("[REKLAMA] resolve_group")
            failed.append(f"• <code>{html.escape(raw)}</code> — {html.escape(str(exc))[:120]}")

    failed_txt = ("\n\n❌ Topilmadi:\n" + "\n".join(failed)) if failed else ""

    if not found:
        await wait.edit_text(
            f"❌ Hech qaysi guruh topilmadi.{failed_txt}\n\nQayta yuboring yoki bekor qiling.",
            reply_markup=_cancel_kb(),
            parse_mode="HTML",
        )
        return

    await state.update_data(groups=[[gid, title] for gid, title in found.items()])
    await state.set_state(ReklamaFSM.waiting_interval)
    found_txt = "\n".join(
        f"• <b>{html.escape(t)}</b> <code>{g}</code>" for g, t in found.items()
    )
    await wait.edit_text(
        f"✅ Topildi ({len(found)} ta):\n{found_txt}{failed_txt}\n\n"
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

    added: list[str] = []
    updated: list[str] = []
    errors_: list[str] = []
    for gid, title in data.get("groups", []):
        try:
            is_new = await reklama.add_group(int(gid), str(title), int(txt))
            (added if is_new else updated).append(str(title))
        except ReklamaError as exc:
            errors_.append(f"{title}: {exc}")

    await log_action(
        message.from_user.id, "REKLAMA_ADD",
        f"groups={[g[0] for g in data.get('groups', [])]}", f"every={txt}min",
    )

    parts = ["✅ <b>Reklama sozlandi!</b>"]
    if added:
        parts.append("➕ Qo'shildi:\n" + "\n".join(f"• {html.escape(t)}" for t in added))
    if updated:
        parts.append("🔁 Yangilandi:\n" + "\n".join(f"• {html.escape(t)}" for t in updated))
    if errors_:
        parts.append("❌ Xato:\n" + "\n".join(f"• {html.escape(e)}" for e in errors_))
    parts.append(f"⏱ Har {txt} daqiqada bitta o'yin, navbat bilan.")
    await message.answer("\n\n".join(parts), parse_mode="HTML")
    await _show_menu(message)


# ── To'xtatish / hozir yuborish / bekor ───────────────────────────────────────

@router.callback_query(lambda c: c.data == DEV_REKLAMA_STOP)
async def cb_stop(q: CallbackQuery) -> None:
    if not await _guard(q):
        return
    await reklama.stop()
    await log_action(q.from_user.id, "REKLAMA_STOP", "all", "ok")
    await q.answer("⏹ Hammasi to'xtatildi")
    await _show_menu(q)


@router.callback_query(lambda c: c.data == DEV_REKLAMA_ALL_ON)
async def cb_all_on(q: CallbackQuery, bot: Bot) -> None:
    if not await _guard(q):
        return
    if not reklama.is_configured():
        await q.answer("Telegram akkaunt ulanmagan.", show_alert=True)
        return
    _attach_notifier(bot, q.from_user.id)
    await reklama.start_all()
    await log_action(q.from_user.id, "REKLAMA_START_ALL", "", "ok")
    await q.answer("▶️ Boshlandi")
    await _show_menu(q)


@router.callback_query(lambda c: (c.data or "").startswith(DEV_REKLAMA_TOGGLE))
async def cb_toggle(q: CallbackQuery, bot: Bot) -> None:
    if not await _guard(q):
        return
    try:
        gid = int(q.data[len(DEV_REKLAMA_TOGGLE):])
        _attach_notifier(bot, q.from_user.id)
        on = await reklama.toggle_group(gid)
    except (ValueError, ReklamaError) as exc:
        await q.answer(str(exc), show_alert=True)
        return
    await log_action(q.from_user.id, "REKLAMA_TOGGLE", str(gid), "on" if on else "off")
    await q.answer("▶️ Yoqildi" if on else "⏹ To'xtatildi")
    await _show_menu(q)


@router.callback_query(lambda c: (c.data or "").startswith(DEV_REKLAMA_DEL))
async def cb_delete(q: CallbackQuery) -> None:
    if not await _guard(q):
        return
    try:
        gid = int(q.data[len(DEV_REKLAMA_DEL):])
    except ValueError:
        await q.answer()
        return
    await reklama.remove_group(gid)
    await log_action(q.from_user.id, "REKLAMA_REMOVE", str(gid), "ok")
    await q.answer("🗑 Olib tashlandi")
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
        sent = await reklama.send_once()
        lines = "\n".join(
            f"• {html.escape(t)}: <code>{html.escape(sl)}</code>" for t, sl in sent
        )
        await q.message.answer(f"📨 Yuborildi:\n{lines}", parse_mode="HTML")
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
