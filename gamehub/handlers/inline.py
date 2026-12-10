"""Inline mode — search and launch games from the Telegram inline query.

Picker (the "@Kichik_oyinlar_bot ..." results list) always uses
InlineQueryResultArticle so the list keeps its usual look — a small
thumbnail, bold title and description, exactly like before.

Telegram's article thumbnail must be a static JPEG; pointing it at a
`.gif`/`.mp4` file makes the preview silently disappear. So for
GIF/MP4 games we generate (and cache) a static poster frame with
ffmpeg via `services.poster_service` and use that as the thumbnail.

Article results can only carry *text* as their sent message — Telegram
does not allow photo/animation/video content for InlineQueryResultArticle.
So right after the user picks a game, we receive a `chosen_inline_result`
update (this requires "Inline feedback" to be enabled for the bot via
@BotFather → /setinlinefeedback → 100%) and immediately upgrade that
just-sent text message into the real photo/GIF/video with
`edit_message_media`, using the message's `inline_message_id`.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

from aiogram import Bot, Router
from aiogram.types import (
    ChosenInlineResult,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    InputMediaAnimation,
    InputMediaPhoto,
    InputMediaVideo,
)

from database.global_db import get_all_games, get_game_by_slug
from config import config
from services.poster_service import get_or_create_poster
from services.reklama_service import reklama

logger = logging.getLogger(__name__)

router = Router()

WEBAPP_DIR = Path(__file__).parent.parent / "webapp"

_ANIMATION_EXTS = {".gif", ".mp4"}
_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def _public_url(local_or_remote: str) -> str:
    """Turn a stored `image_url` (local `/webapp/...` path, or an
    absolute http(s) URL) into a public URL Telegram's servers can fetch.
    """

    local_or_remote = (local_or_remote or "").strip()

    if not local_or_remote:
        return ""

    if local_or_remote.startswith("/"):
        return f"{config.WEBAPP_URL.rstrip('/')}{local_or_remote}"

    if local_or_remote.startswith("http://") or local_or_remote.startswith("https://"):
        return local_or_remote

    return ""


# Reklama (Telethon) so'rovi oxiriga guruh belgisini qo'shadi: "slug #ad-1001234567890".
# Shu orqali "O'ynash" tugmasiga guruh ID si yoziladi va o'yin natijasi qaysi
# reklama guruhidan kelganini bilamiz.
_AD_TAG_RE = re.compile(r"\s*#ad(-?\d+)\s*$")


async def _split_ad_tag(raw_query: str) -> tuple[str, int | None]:
    """So'rovdan reklama belgisini ajratadi. Faqat ro'yxatdagi reklama
    guruhlari uchun belgi qabul qilinadi."""
    m = _AD_TAG_RE.search(raw_query or "")
    if not m:
        return raw_query, None
    query = raw_query[: m.start()]
    gid = int(m.group(1))
    await reklama.load_saved()
    return query, (gid if gid in reklama.groups else None)


def _build_keyboard(
    slug: str, user_id: int, ad_chat_id: int | None = None
) -> InlineKeyboardMarkup:
    start_param = f"{slug}__{ad_chat_id if ad_chat_id else user_id}"
    url = f"https://t.me/{config.BOT_USERNAME}/play?startapp={start_param}"

    rows = [[InlineKeyboardButton(text="🎮 O'ynash", url=url)]]

    # Reklama orqali guruhga tushgan o'yinlarda botga o'tish tugmasi ham chiqadi.
    if ad_chat_id:
        # start parametri guruh ID sini olib boradi: ad_<id> (minussiz).
        bot_url = (
            f"https://t.me/{config.BOT_USERNAME.lstrip('@')}"
            f"?start=ad_{abs(ad_chat_id)}"
        )
        rows.append([InlineKeyboardButton(text="🤖 Botga o'tish", url=bot_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _build_caption(name: str, description: str) -> str:
    return f"🎮 <b>{name}</b>\n\n{description}"


async def _thumbnail_url_for(raw_image_url: str, suffix: str) -> str:
    """Resolve a *static* thumbnail URL suitable for an Article result.

    JPG/PNG/WEBP are used directly. GIF/MP4 assets get a cached poster
    frame generated via ffmpeg. Remote (http/https) GIF/MP4 assets are
    used as-is (best effort — we don't download+extract remote files).
    """

    if suffix in _PHOTO_EXTS or not raw_image_url:
        return _public_url(raw_image_url)

    if suffix in _ANIMATION_EXTS and raw_image_url.startswith("/webapp/"):
        source_path = WEBAPP_DIR / raw_image_url.removeprefix("/webapp/")
        poster = await get_or_create_poster(source_path)

        if poster is not None:
            rel = poster.relative_to(WEBAPP_DIR).as_posix()
            return _public_url(f"/webapp/{rel}")

        # Poster generation failed — no reliable static preview available.
        return ""

    # Remote gif/mp4 or anything else — best effort passthrough.
    return _public_url(raw_image_url)


@router.inline_query()
async def inline_games(inline_query: InlineQuery) -> None:
    query, ad_chat_id = await _split_ad_tag(inline_query.query or "")
    query = query.strip().lower()

    games = await get_all_games(only_active=True)

    # Query bo'sh bo'lsa barcha faol o'yinlarni ko'rsatamiz.
    # Yozilgan matn bo'lsa nom, slug va description bo'yicha qidiramiz.
    if query:
        games = [
            game
            for game in games
            if query in str(game.get("name", "")).lower()
            or query in str(game.get("slug", "")).lower()
            or query in str(game.get("description", "")).lower()
        ]

    results = []

    for game in games[:50]:
        slug = str(game["slug"])
        name = str(game.get("name") or slug)
        description = str(game.get("description") or "")

        keyboard = _build_keyboard(slug, inline_query.from_user.id, ad_chat_id)
        caption = _build_caption(name, description)

        raw_image_url = str(game.get("image_url") or "").strip()
        suffix = Path(raw_image_url.split("?", 1)[0]).suffix.lower()

        thumbnail_url = await _thumbnail_url_for(raw_image_url, suffix)

        result_kwargs = {
            "id": f"game:{slug}",
            "title": f"🎮 {name}",
            "description": description[:200],
            "input_message_content": InputTextMessageContent(
                message_text=caption,
                parse_mode="HTML",
            ),
            "reply_markup": keyboard,
        }

        if thumbnail_url:
            result_kwargs["thumbnail_url"] = thumbnail_url
            result_kwargs["thumbnail_width"] = 320
            result_kwargs["thumbnail_height"] = 180

        results.append(InlineQueryResultArticle(**result_kwargs))

    await inline_query.answer(
        results=results,
        cache_time=0,
        is_personal=True,
    )


@router.chosen_inline_result()
async def on_game_chosen(chosen: ChosenInlineResult, bot: Bot) -> None:
    """Upgrade the selected inline text card to its real media and log every failure."""
    result_id = chosen.result_id or ""
    inline_id = chosen.inline_message_id
    user_id = getattr(chosen.from_user, "id", None)

    logger.info(
        "[INLINE_MEDIA] chosen result received: result_id=%r user_id=%s "
        "inline_message_id_present=%s query=%r",
        result_id,
        user_id,
        bool(inline_id),
        (chosen.query or "")[:160],
    )

    if not inline_id:
        logger.error(
            "[INLINE_MEDIA] STOP: Telegram did not provide inline_message_id; "
            "result_id=%r user_id=%s. Check @BotFather /setinlinefeedback = 100%% "
            "and confirm chosen_inline_result is in Dispatcher allowed_updates.",
            result_id,
            user_id,
        )
        return

    if not result_id.startswith("game:"):
        logger.warning(
            "[INLINE_MEDIA] STOP: unsupported inline result id: %r user_id=%s",
            result_id,
            user_id,
        )
        return

    slug = result_id.removeprefix("game:")
    try:
        game = await get_game_by_slug(slug)
    except Exception:
        logger.exception(
            "[INLINE_MEDIA] STOP: database lookup failed: slug=%s user_id=%s",
            slug,
            user_id,
        )
        return

    if not game:
        logger.error(
            "[INLINE_MEDIA] STOP: selected game not found in database: slug=%s user_id=%s",
            slug,
            user_id,
        )
        return

    name = str(game.get("name") or slug)
    description = str(game.get("description") or "")
    caption = _build_caption(name, description)
    try:
        _, ad_chat_id = await _split_ad_tag(chosen.query or "")
        keyboard = _build_keyboard(slug, chosen.from_user.id, ad_chat_id)
    except Exception:
        logger.exception(
            "[INLINE_MEDIA] STOP: could not build game keyboard/ad context: slug=%s query=%r",
            slug,
            (chosen.query or "")[:160],
        )
        return

    raw_image_url = str(game.get("image_url") or "").strip()
    parsed_url = urlsplit(raw_image_url)
    suffix = Path(parsed_url.path).suffix.lower()

    if not raw_image_url:
        logger.warning(
            "[INLINE_MEDIA] NO_MEDIA: game has empty image_url; slug=%s name=%r. "
            "Telegram text card will remain text-only.",
            slug,
            name,
        )
        return

    if suffix not in (_ANIMATION_EXTS | _PHOTO_EXTS):
        logger.error(
            "[INLINE_MEDIA] UNSUPPORTED_MEDIA: slug=%s image_url=%r suffix=%r "
            "supported=%s. Text card will remain unchanged.",
            slug,
            raw_image_url[:300],
            suffix,
            sorted(_ANIMATION_EXTS | _PHOTO_EXTS),
        )
        return

    # For local assets, verify the exact file before asking Telegram to fetch its URL.
    if raw_image_url.startswith("/webapp/"):
        try:
            local_path = (WEBAPP_DIR / raw_image_url.removeprefix("/webapp/")).resolve()
            webapp_root = WEBAPP_DIR.resolve()
            if webapp_root not in local_path.parents:
                logger.error(
                    "[INLINE_MEDIA] INVALID_LOCAL_PATH: slug=%s path=%s is outside webapp root",
                    slug,
                    local_path,
                )
                return
            if not local_path.is_file():
                logger.error(
                    "[INLINE_MEDIA] LOCAL_FILE_MISSING: slug=%s path=%s image_url=%r",
                    slug,
                    local_path,
                    raw_image_url,
                )
                return

            file_size = local_path.stat().st_size
            with local_path.open("rb") as media_file:
                header = media_file.read(32)
            logger.info(
                "[INLINE_MEDIA] local asset found: slug=%s path=%s size_bytes=%s "
                "suffix=%s header_hex=%s",
                slug,
                local_path,
                file_size,
                suffix,
                header[:16].hex(),
            )

            if file_size == 0:
                logger.error(
                    "[INLINE_MEDIA] EMPTY_LOCAL_FILE: slug=%s path=%s; cannot send empty media",
                    slug,
                    local_path,
                )
                return

            if suffix == ".gif":
                from services.upload_service import ensure_gif_file
                try:
                    await ensure_gif_file(local_path)
                    with local_path.open("rb") as media_file:
                        gif_header = media_file.read(6)
                    if not gif_header.startswith((b"GIF87a", b"GIF89a")):
                        raise RuntimeError(
                            f"GIF signature check failed after normalization: {gif_header!r}"
                        )
                    logger.info(
                        "[INLINE_MEDIA] GIF_VALID: slug=%s path=%s size_bytes=%s",
                        slug,
                        local_path,
                        local_path.stat().st_size,
                    )
                except Exception as exc:
                    logger.exception(
                        "[INLINE_MEDIA] GIF_PREPARATION_FAILED: slug=%s path=%s "
                        "error_type=%s error=%s",
                        slug,
                        local_path,
                        type(exc).__name__,
                        exc,
                    )
                    return
        except Exception:
            logger.exception(
                "[INLINE_MEDIA] LOCAL_ASSET_CHECK_FAILED: slug=%s image_url=%r",
                slug,
                raw_image_url[:300],
            )
            return
    elif parsed_url.scheme not in {"http", "https"}:
        logger.error(
            "[INLINE_MEDIA] INVALID_MEDIA_URL: slug=%s image_url=%r; expected /webapp/... or http(s) URL",
            slug,
            raw_image_url[:300],
        )
        return
    else:
        # Do not print URL query parameters: they may contain signed access tokens.
        logger.info(
            "[INLINE_MEDIA] remote asset selected: slug=%s scheme=%s host=%s path=%s suffix=%s. "
            "Telegram servers must be able to fetch this public URL.",
            slug,
            parsed_url.scheme,
            parsed_url.hostname,
            parsed_url.path[:240],
            suffix,
        )

    media_url = _public_url(raw_image_url)
    if not media_url:
        logger.error(
            "[INLINE_MEDIA] PUBLIC_URL_RESOLUTION_FAILED: slug=%s raw_image_url=%r "
            "WEBAPP_URL=%r",
            slug,
            raw_image_url[:300],
            config.WEBAPP_URL,
        )
        return

    try:
        if suffix == ".gif":
            media = InputMediaAnimation(
                media=media_url,
                caption=caption,
                parse_mode="HTML",
            )
            media_kind = "animation/GIF"
        elif suffix == ".mp4":
            media = InputMediaVideo(
                media=media_url,
                caption=caption,
                parse_mode="HTML",
                supports_streaming=True,
            )
            media_kind = "video/MP4"
        elif suffix in _PHOTO_EXTS:
            media = InputMediaPhoto(
                media=media_url,
                caption=caption,
                parse_mode="HTML",
            )
            media_kind = "photo"
        else:  # Defensive; suffix was checked above.
            logger.error(
                "[INLINE_MEDIA] NO_MEDIA_HANDLER: slug=%s suffix=%s",
                slug,
                suffix,
            )
            return

        logger.info(
            "[INLINE_MEDIA] edit_message_media starting: slug=%s media_kind=%s "
            "inline_message_id_present=%s public_url_host=%s public_url_path=%s",
            slug,
            media_kind,
            bool(inline_id),
            urlsplit(media_url).hostname,
            urlsplit(media_url).path[:240],
        )
        await bot.edit_message_media(
            inline_message_id=inline_id,
            media=media,
            reply_markup=keyboard,
        )
        logger.info(
            "[INLINE_MEDIA] SUCCESS: slug=%s media_kind=%s user_id=%s "
            "inline_message_id=%s",
            slug,
            media_kind,
            user_id,
            inline_id,
        )
    except Exception as exc:
        logger.exception(
            "[INLINE_MEDIA] TELEGRAM_EDIT_MEDIA_FAILED: slug=%s media_kind=%s "
            "user_id=%s inline_message_id=%s error_type=%s error=%s. "
            "Telegram Bot API rejected the media edit; inspect the exact Telegram error above. "
            "Common causes include an inaccessible URL, wrong MIME/file bytes, file size limits, "
            "or trying to edit a text-only inline message as media.",
            slug,
            locals().get("media_kind", "unknown"),
            user_id,
            inline_id,
            type(exc).__name__,
            exc,
        )

