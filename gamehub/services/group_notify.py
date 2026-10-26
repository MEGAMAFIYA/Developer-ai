"""Announce finished-game results in the Telegram group the game was played in.

The FastAPI layer has no direct access to the aiogram ``Bot`` instance, so
``main.py`` registers it here once at startup via :func:`set_bot`.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import LinkPreviewOptions

from config import config

logger = logging.getLogger(__name__)

_bot: Bot | None = None


def set_bot(bot: Bot | None) -> None:
    global _bot
    _bot = bot


def _get_bot() -> Bot | None:
    """Bot used for sending announcements.

    Normally this is the polling bot registered by main.py. On deployments
    that run with DISABLE_BOT=true (e.g. a web-only Replit instance) no polling
    bot exists, so we create a send-only Bot from BOT_TOKEN. Sending messages
    does not conflict with another instance that is polling for updates.
    """
    global _bot
    if _bot is None and config.BOT_TOKEN:
        _bot = Bot(
            token=config.BOT_TOKEN,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        logger.info("group_notify: created send-only Bot (polling bot not available here)")
    return _bot


def _player_label(username: str, first_name: str, user_id: int) -> str:
    """Clickable name for the announcement (works even without @username)."""
    shown = html.escape(first_name or username or f"ID:{user_id}")
    if username:
        return f'<a href="https://t.me/{html.escape(username)}">{shown}</a>'
    return f'<a href="tg://user?id={user_id}">{shown}</a>'


async def announce_score(
    *,
    chat_id: int,
    user_id: int,
    username: str,
    first_name: str,
    game_name: str,
    score: int,
    is_new_record: bool,
) -> None:
    """Post "player / game / score" to the group chat. Never raises."""
    # Telegram groups/supergroups/channels have negative IDs; 0 = private/unknown.
    if chat_id >= 0 or not config.GROUP_ANNOUNCE_SCORES:
        return

    bot = _get_bot()
    if bot is None:
        logger.warning("Announce skipped: BOT_TOKEN is not configured")
        return

    try:
        # chat_id comes from the client URL, so make sure this player really is
        # in that group before the bot writes there (prevents spoofed spam).
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status in ("left", "kicked"):
            logger.warning("Announce skipped: user=%s not in chat=%s", user_id, chat_id)
            return

        record = "\n🏆 <b>Yangi rekord!</b>" if is_new_record else ""
        text = (
            "🎮 <b>O'yin tugadi!</b>\n\n"
            f"👤 O'yinchi: {_player_label(username, first_name, user_id)}\n"
            f"🕹 O'yin: <b>{html.escape(game_name)}</b>\n"
            f"⭐️ To'plagan ball: <b>{score:,}</b>"
            f"{record}"
        )
        await bot.send_message(
            chat_id,
            text,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        logger.info("Score announced: chat=%s user=%s game=%s score=%s", chat_id, user_id, game_name, score)
    except Exception as exc:  # network, bot kicked, no rights, etc.
        logger.warning("Score announce failed (chat=%s): %s", chat_id, exc)
