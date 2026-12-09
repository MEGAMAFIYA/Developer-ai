"""📢 Reklama — botga ulangan Telegram akkaunt orqali guruhga o'yinlarni
navbat bilan, belgilangan oraliqda tashlab turish.

Qanday ishlaydi
───────────────
Bot o'zi inline-natijani guruhga yubora olmaydi (inline faqat foydalanuvchi
nomidan yuboriladi). Shuning uchun Telethon (user-akkaunt) ishlatiladi:

    @bot_username <slug>   →  natijani tanlash  →  guruhga "via @bot" bo'lib tushadi

Bu xuddi odam guruhda ``@Kichik_oyinlar_bot`` deb yozib, o'yinni tanlagandek
bo'ladi. Keyin ``handlers/inline.py`` dagi ``on_game_chosen`` xabarni rasm/GIF/
videoga yangilaydi (BotFather'da Inline feedback = 100% bo'lishi kerak).

Holat DB `settings` jadvalida saqlanadi, shuning uchun bot qayta ishga
tushganda reklama avtomatik davom etadi (``resume()``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from config import config
from database.global_db import get_all_games, get_game_by_slug, get_setting, set_setting

logger = logging.getLogger(__name__)

# ── DB kalitlari ──────────────────────────────────────────────────────────────
K_GROUP = "reklama_group_id"
K_TITLE = "reklama_group_title"
K_INTERVAL = "reklama_interval_min"
K_RUNNING = "reklama_running"
K_CURSOR = "reklama_cursor"          # eski (bitta guruh) — faqat migratsiya uchun
K_GROUPS = "reklama_groups"          # JSON: [{id, title, interval, enabled}, ...]
K_CURSOR_PREFIX = "reklama_cursor:"  # + guruh id — har guruh uchun alohida navbat

MAX_GROUPS = 50

MIN_INTERVAL = 1       # daqiqa
MAX_INTERVAL = 1440    # 24 soat
MAX_FAILS = 5          # ketma-ket xato — to'xtatamiz

Notify = Callable[[str], Awaitable[None]]


class ReklamaError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato."""


@dataclass
class GroupJob:
    """Bitta guruh uchun reklama sozlamasi va ish holati."""

    id: int
    title: str
    interval: int
    enabled: bool = True
    sent_count: int = 0
    last_game: str = ""
    last_error: str = ""
    task: "asyncio.Task | None" = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title,
            "interval": self.interval, "enabled": self.enabled,
        }


class ReklamaService:
    def __init__(self) -> None:
        self._client = None
        self._notify: Notify | None = None
        self._lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()   # guruhlarga ketma-ket yuborish (flood'dan saqlanish)

        self.groups: dict[int, GroupJob] = {}
        self._loaded = False

    # ── sozlanganmi ───────────────────────────────────────────────────────────

    @staticmethod
    def is_configured() -> bool:
        return bool(config.TG_API_ID and config.TG_API_HASH and config.TG_SESSION)

    @property
    def running(self) -> bool:
        """Kamida bitta guruh uchun sikl ishlayaptimi."""
        return any(g.running for g in self.groups.values())

    @property
    def sent_count(self) -> int:
        return sum(g.sent_count for g in self.groups.values())

    def set_notify(self, notify: Notify | None) -> None:
        self._notify = notify

    async def _say(self, text: str) -> None:
        if self._notify:
            try:
                await self._notify(text)
            except Exception as exc:  # pragma: no cover
                logger.warning("[REKLAMA] notify failed: %s", exc)

    # ── Telethon klient ───────────────────────────────────────────────────────

    async def _get_client(self):
        if not self.is_configured():
            raise ReklamaError(
                "Telegram akkaunt ulanmagan. TG_API_ID, TG_API_HASH va "
                "TG_SESSION muhit o'zgaruvchilarini kiriting "
                "(tools/make_session.py yordamida session oling)."
            )

        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
        except ImportError as exc:
            raise ReklamaError(
                "telethon o'rnatilmagan. `pip install telethon` qiling."
            ) from exc

        if self._client is None:
            self._client = TelegramClient(
                StringSession(config.TG_SESSION),
                config.TG_API_ID,
                config.TG_API_HASH,
            )

        if not self._client.is_connected():
            await self._client.connect()

        if not await self._client.is_user_authorized():
            raise ReklamaError(
                "Session yaroqsiz yoki akkauntdan chiqib ketilgan. "
                "tools/make_session.py bilan yangi session oling."
            )
        return self._client

    # ── Saqlash / yuklash ─────────────────────────────────────────────────────

    async def _save_groups(self) -> None:
        await set_setting(
            K_GROUPS, json.dumps([g.to_dict() for g in self.groups.values()])
        )
        await set_setting(K_RUNNING, "1" if self.running else "0")

    async def load_saved(self) -> None:
        """Saqlangan guruhlarni xotiraga yuklaydi (bir marta).

        Eski (bitta guruhli) sozlama bo'lsa, uni ro'yxatga ko'chiradi.
        """
        if self._loaded:
            return

        raw = await get_setting(K_GROUPS)
        items: list[dict] = []
        if raw:
            try:
                items = json.loads(raw)
            except ValueError:
                logger.warning("[REKLAMA] %s buzilgan, e'tiborsiz", K_GROUPS)
        else:
            old = await get_setting(K_GROUP)
            interval = await get_setting(K_INTERVAL)
            if old and interval:
                items = [{
                    "id": int(old),
                    "title": await get_setting(K_TITLE) or old,
                    "interval": int(interval),
                    "enabled": (await get_setting(K_RUNNING)) == "1",
                }]

        for it in items:
            try:
                gid = int(it["id"])
                self.groups[gid] = GroupJob(
                    id=gid,
                    title=str(it.get("title") or gid),
                    interval=int(it["interval"]),
                    enabled=bool(it.get("enabled", True)),
                )
            except (KeyError, TypeError, ValueError):
                continue
        self._loaded = True

    # ── Guruhni topish ────────────────────────────────────────────────────────

    async def resolve_group(self, raw: str) -> tuple[int, str]:
        """Admin yuborgan ID / @username / t.me havoladan guruhni topadi.

        Qaytaradi: (telethon dialog id, guruh nomi).
        """
        client = await self._get_client()
        raw = (raw or "").strip()
        if not raw:
            raise ReklamaError("Guruh ID bo'sh.")

        # t.me/username  yoki  @username
        m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})/?$", raw)
        if m:
            raw = "@" + m.group(1)

        if raw.startswith("@"):
            try:
                ent = await client.get_entity(raw)
            except Exception as exc:
                raise ReklamaError(f"{raw} topilmadi: {exc}") from exc
            title = getattr(ent, "title", None) or getattr(ent, "first_name", "") or raw
            from telethon import utils
            return utils.get_peer_id(ent), str(title)

        try:
            gid = int(raw)
        except ValueError as exc:
            raise ReklamaError(
                "Noto'g'ri format. Guruh ID (masalan -1001234567890), "
                "@username yoki t.me havolasini yuboring."
            ) from exc

        # Mumkin bo'lgan variantlar: -100xxxxxxxxxx, xxxxxxxxxx, -xxxxxxxx
        candidates = {gid}
        if gid > 0:
            candidates.add(int(f"-100{gid}"))
            candidates.add(-gid)
        elif not str(gid).startswith("-100"):
            candidates.add(int(f"-100{abs(gid)}"))

        # Akkaunt a'zo bo'lgan chatlar ichidan qidiramiz
        async for dialog in client.iter_dialogs():
            if dialog.id in candidates:
                return dialog.id, dialog.name or str(dialog.id)

        raise ReklamaError(
            "Bu ID bo'yicha guruh topilmadi. Ulangan Telegram akkaunt shu "
            "guruhga a'zo bo'lishi kerak. ID to'g'riligini ham tekshiring."
        )

    # ── Bitta o'yinni yuborish ────────────────────────────────────────────────

    @staticmethod
    def _ad_keyboard(slug: str, group_id: int):
        """Keep the exact URL/start-parameter contract used by inline.py."""
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        username = (config.BOT_USERNAME or "").lstrip("@")
        start_param = f"{slug}__{group_id}"
        play_url = f"https://t.me/{username}/play?startapp={start_param}"
        bot_url = f"https://t.me/{username}?start=ad_{abs(group_id)}"
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎮 O'ynash", url=play_url)],
            [InlineKeyboardButton(text="🤖 Botga o'tish", url=bot_url)],
        ])

    @staticmethod
    def _public_media_url(raw: str) -> str:
        raw = (raw or "").strip()
        if raw.startswith(("https://", "http://")):
            return raw
        if raw.startswith("/"):
            return f"{config.WEBAPP_URL.rstrip('/')}{raw}"
        return ""

    async def _check_bot_permissions(self, bot, group_id: int, media_kind: str) -> None:
        """Check the Bot API bot's own membership and send rights, not Telethon's."""
        if not config.BOT_TOKEN:
            raise ReklamaError("BOT_TOKEN mavjud emas; Bot API fallback ishlay olmaydi.")
        try:
            me = await bot.get_me()
            expected_username = (config.BOT_USERNAME or "").lstrip("@").lower()
            actual_username = (getattr(me, "username", "") or "").lower()
            if expected_username and actual_username and expected_username != actual_username:
                raise ReklamaError(
                    "BOT_TOKEN va BOT_USERNAME bir xil botga tegishli emas: "
                    f"BOT_USERNAME=@{expected_username}, BOT_TOKEN bot=@{actual_username}. "
                    "Ikkalasini aynan bir botga moslang."
                )
            member = await bot.get_chat_member(group_id, me.id)
            chat = await bot.get_chat(group_id)
        except ReklamaError:
            raise
        except Exception as exc:
            error_text = str(exc).lower()
            if "chat not found" in error_text:
                raise ReklamaError(
                    "Bot API 'chat not found' qaytardi. Bu guruh Bot API botiga ko'rinmayapti: "
                    f"group_id={group_id}. Botni aynan shu guruhga qo'shing (yoki qayta qo'shing), "
                    "guruhdan chiqarilmaganini tekshiring va reklama guruhlari ro'yxatidagi ID "
                    "to'g'riligini tasdiqlang. Telethon akkauntining guruhda borligi yetarli emas."
                ) from exc
            raise ReklamaError(
                f"Bot guruh a'zoligi/huquqlarini tekshira olmadi: {type(exc).__name__}: {exc}"
            ) from exc

        status = getattr(member, "status", "unknown")
        if status in {"left", "kicked"}:
            raise ReklamaError("Bot guruhga qo'shilmagan yoki guruhdan chiqarilgan.")
        if status == "restricted" and not getattr(member, "can_send_messages", False):
            raise ReklamaError("Bot guruhda xabar yuborish huquqiga ega emas (restricted).")
        if status == "member":
            permissions = getattr(chat, "permissions", None)
            if permissions is not None and getattr(permissions, "can_send_messages", True) is False:
                raise ReklamaError("Guruh ruxsatlarida bot a'zolariga xabar yuborish taqiqlangan.")
        if status not in {"creator", "administrator", "member", "restricted"}:
            raise ReklamaError(f"Bot guruh a'zosi emas yoki noma'lum status: {status}.")

        if media_kind in {"photo", "animation", "video"}:
            # Telegram models GIF animations under the general "other messages" right.
            permission_names = {
                "photo": ("can_send_photos",),
                "animation": ("can_send_other_messages",),
                "video": ("can_send_videos",),
            }[media_kind]
            if status == "restricted" and any(getattr(member, right, None) is False for right in permission_names):
                raise ReklamaError(f"Botda {media_kind} yuborish huquqi yo'q.")
            permissions = getattr(chat, "permissions", None)
            if status == "member" and permissions is not None and any(
                getattr(permissions, right, True) is False for right in permission_names
            ):
                raise ReklamaError(f"Guruh ruxsatlarida botga {media_kind} yuborish taqiqlangan.")

    async def _download_media(self, raw_url: str, suffix: str) -> str:
        """Download remote media to a temporary file when Telegram cannot fetch its URL."""
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=45, connect=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(raw_url) as response:
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "").lower()
                if content_type.startswith("text/html"):
                    raise ReklamaError("Media URL fayl o'rniga HTML sahifa qaytardi.")
                data = await response.read()
        if len(data) > 50 * 1024 * 1024:
            raise ReklamaError("Reklama media fayli 50 MB dan katta.")
        handle = tempfile.NamedTemporaryFile(prefix="reklama_", suffix=suffix, delete=False)
        try:
            handle.write(data)
            return handle.name
        finally:
            handle.close()

    async def _send_via_bot_api(self, group_id: int, slug: str, game: dict) -> None:
        from aiogram.types import FSInputFile
        from services.group_notify import _get_bot

        bot = _get_bot()
        if bot is None:
            raise ReklamaError("BOT_TOKEN mavjud emas; Bot API botini yaratib bo'lmadi.")

        name = str(game.get("name") or slug)
        description = str(game.get("description") or "")
        caption = f"🎮 <b>{name}</b>\n\n{description}".strip()
        keyboard = self._ad_keyboard(slug, group_id)
        raw_media = str(game.get("image_url") or "").strip()
        suffix = Path(urlparse(raw_media).path).suffix.lower()
        supported = {".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".webp": "photo", ".gif": "animation", ".mp4": "video"}
        media_kind = supported.get(suffix, "text")

        await self._check_bot_permissions(bot, group_id, media_kind)
        if media_kind == "text" or not raw_media:
            await bot.send_message(group_id, caption, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)
            logger.info("[REKLAMA] Bot API text sent: group_id=%s group=%s slug=%s", group_id, self.groups.get(group_id).title if group_id in self.groups else "?", slug)
            return

        media_url = self._public_media_url(raw_media)
        local_path = None
        # If the asset is stored locally, validate/repair legacy Telegram
        # animations before Telegram fetches the public static URL. Telegram
        # Animation uploads are MP4 bytes even though older code saved them
        # with a .gif suffix.
        webapp_dir = Path(__file__).resolve().parents[1] / "webapp"
        if raw_media.startswith("/webapp/"):
            candidate = (webapp_dir / raw_media.removeprefix("/webapp/")).resolve()
            if candidate.is_file() and webapp_dir.resolve() in candidate.parents:
                local_path = str(candidate)
                if suffix == ".gif":
                    from services.upload_service import ensure_gif_file
                    await ensure_gif_file(candidate)
            elif not media_url:
                raise ReklamaError(f"Media URL yoki serverdagi fayl topilmadi: {raw_media}")
        elif not media_url:
            candidate = Path(raw_media).resolve()
            if candidate.is_file():
                local_path = str(candidate)
                if suffix == ".gif":
                    from services.upload_service import ensure_gif_file
                    await ensure_gif_file(candidate)
            else:
                raise ReklamaError(f"Media URL yoki serverdagi fayl topilmadi: {raw_media}")

        async def send_media(media):
            if media_kind == "photo":
                return await bot.send_photo(group_id, media, caption=caption, parse_mode="HTML", reply_markup=keyboard)
            if media_kind == "animation":
                return await bot.send_animation(group_id, media, caption=caption, parse_mode="HTML", reply_markup=keyboard)
            return await bot.send_video(group_id, media, caption=caption, parse_mode="HTML", reply_markup=keyboard, supports_streaming=True)

        if local_path:
            await send_media(FSInputFile(local_path))
        else:
            try:
                await send_media(media_url)
            except Exception as url_exc:
                logger.warning("[REKLAMA] Bot API URL media yuborilmadi; fayl yuklab qayta uriniladi: group_id=%s slug=%s error=%s: %s", group_id, slug, type(url_exc).__name__, url_exc)
                downloaded = await self._download_media(media_url, suffix)
                try:
                    await send_media(FSInputFile(downloaded))
                finally:
                    try:
                        Path(downloaded).unlink(missing_ok=True)
                    except OSError:
                        logger.warning("[REKLAMA] vaqtinchalik media faylini o'chirib bo'lmadi: %s", downloaded)
        logger.info("[REKLAMA] Bot API media sent: group_id=%s group=%s slug=%s kind=%s", group_id, self.groups.get(group_id).title if group_id in self.groups else "?", slug, media_kind)

    async def _send_game(self, group_id: int, slug: str) -> None:
        """Try the existing Telethon inline flow first; fallback only on the exact Telegram error."""
        job = self.groups.get(group_id)
        group_title = job.title if job else str(group_id)
        logger.info("[REKLAMA] send begin: group_id=%s group=%s slug=%s method=telethon_inline", group_id, group_title, slug)
        try:
            client = await self._get_client()
        except Exception as exc:
            logger.exception("[REKLAMA] Telethon client unavailable (no fallback): group_id=%s group=%s slug=%s error=%s: %s", group_id, group_title, slug, type(exc).__name__, exc)
            raise
        bot_username = (config.BOT_USERNAME or "").lstrip("@")
        if not bot_username:
            raise ReklamaError("BOT_USERNAME sozlanmagan.")

        async with self._send_lock:
            entity = await client.get_entity(group_id)
            try:
                results = await client.inline_query(bot_username, f"{slug} #ad{group_id}", entity=entity)
                wanted = f"game:{slug}"
                pick = next((r for r in results if getattr(r.result, "id", None) == wanted), None)
                if pick is None:
                    raise ReklamaError(f"Inline natijada '{slug}' topilmadi.")
                await pick.click(entity)
                await asyncio.sleep(2)
                logger.info(
                    "[REKLAMA] Inline result selected/submitted: group_id=%s group=%s slug=%s. "
                    "GIF/photo/video conversion is completed asynchronously by the bot's "
                    "chosen_inline_result handler; verify a following [INLINE] Media upgrade SUCCESS log.",
                    group_id, group_title, slug,
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Do not misclassify any other Telegram or application error as an inline restriction.
                try:
                    from telethon.errors.rpcerrorlist import ChatSendInlineForbiddenError
                except ImportError:
                    ChatSendInlineForbiddenError = ()
                if not isinstance(exc, ChatSendInlineForbiddenError):
                    logger.exception("[REKLAMA] Telethon inline failed (no fallback): group_id=%s group=%s slug=%s error_type=%s error=%s", group_id, group_title, slug, type(exc).__name__, exc)
                    raise
                logger.warning("[REKLAMA] fallback triggered: group_id=%s group=%s slug=%s reason=%s: %s", group_id, group_title, slug, type(exc).__name__, exc)
                game = await get_game_by_slug(slug)
                if not game:
                    raise ReklamaError(f"Fallback uchun '{slug}' o'yin ma'lumoti topilmadi.") from exc
                try:
                    await self._send_via_bot_api(group_id, slug, game)
                except asyncio.CancelledError:
                    raise
                except Exception as fallback_exc:
                    logger.exception("[REKLAMA] Bot API fallback FAILED: group_id=%s group=%s slug=%s original_error=%s: %s fallback_error=%s: %s", group_id, group_title, slug, type(exc).__name__, exc, type(fallback_exc).__name__, fallback_exc)
                    raise ReklamaError(
                        f"Inline taqiqlandi ({type(exc).__name__}: {exc}); Bot API fallback ham ishlamadi "
                        f"({type(fallback_exc).__name__}: {fallback_exc})."
                    ) from fallback_exc
                logger.info("[REKLAMA] Bot API fallback SUCCESS: group_id=%s group=%s slug=%s original_error=%s", group_id, group_title, slug, type(exc).__name__)

    # ── Asosiy sikl (har guruh uchun alohida) ─────────────────────────────────

    async def _next_slug(self, group_id: int) -> str | None:
        games = await get_all_games(only_active=True)
        if not games:
            return None
        key = f"{K_CURSOR_PREFIX}{group_id}"
        cursor = int(await get_setting(key) or "0")
        game = games[cursor % len(games)]
        await set_setting(key, str((cursor + 1) % len(games)))
        return str(game["slug"])

    async def _loop(self, job: GroupJob, delay: float = 0) -> None:
        from telethon import errors

        fails = 0
        logger.info(
            "[REKLAMA] started: group=%s every=%s min", job.id, job.interval,
        )
        if delay:
            await asyncio.sleep(delay)

        while True:
            slug = await self._next_slug(job.id)

            if slug is None:
                logger.warning("[REKLAMA] faol o'yin yo'q, 60s kutamiz")
                await asyncio.sleep(60)
                continue

            try:
                await self._send_game(job.id, slug)
                fails = 0
                job.sent_count += 1
                job.last_game = slug
                job.last_error = ""
                logger.info("[REKLAMA] sent: group_id=%s group=%s slug=%s result=success", job.id, job.title, slug)

            except errors.FloodWaitError as exc:
                wait = int(getattr(exc, "seconds", 60)) + 5
                job.last_error = f"FloodWait {wait}s"
                logger.warning("[REKLAMA] FloodWait %ss (%s)", wait, job.id)
                await self._say(
                    f"⚠️ Telegram cheklov qo'ydi (FloodWait). "
                    f"{html_escape(job.title)} uchun {wait} soniya kutaman."
                )
                await asyncio.sleep(wait)
                continue

            except (
                errors.ChatWriteForbiddenError,
                errors.ChatAdminRequiredError,
                errors.UserBannedInChannelError,
                errors.ChannelPrivateError,
                errors.InlineBotRequiredError,
            ) as exc:
                job.last_error = type(exc).__name__
                logger.error("[REKLAMA] fatal (%s): %s", job.id, exc)
                job.enabled = False
                await self._save_groups_safe()
                await self._say(
                    f"⛔ <b>{html_escape(job.title)}</b> uchun reklama to'xtadi: "
                    "akkauntning guruhga yozish yoki inline-bot ishlatish "
                    f"huquqi yo'q ({type(exc).__name__})."
                )
                return

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                fails += 1
                job.last_error = str(exc)[:200]
                logger.exception(
                    "[REKLAMA] send failed: group_id=%s group=%s slug=%s (%s/%s) error=%s: %s", job.id, job.title, slug, fails, MAX_FAILS, type(exc).__name__, exc
                )
                if fails >= MAX_FAILS:
                    job.enabled = False
                    await self._save_groups_safe()
                    await self._say(
                        f"⛔ <b>{html_escape(job.title)}</b>: reklama {MAX_FAILS} "
                        f"marta ketma-ket xato bilan to'xtadi.\n"
                        f"Oxirgi xato: <code>{html_escape(job.last_error)}</code>"
                    )
                    return

            await asyncio.sleep(job.interval * 60)

    async def _save_groups_safe(self) -> None:
        try:
            await self._save_groups()
        except Exception as exc:  # pragma: no cover
            logger.warning("[REKLAMA] save failed: %s", exc)

    # ── Boshqaruv ─────────────────────────────────────────────────────────────

    def _spawn(self, job: GroupJob) -> None:
        # guruhlar bir vaqtda yuborib yubormasligi uchun siljitamiz
        idx = list(self.groups).index(job.id)
        job.task = asyncio.create_task(
            self._loop(job, delay=idx * 5), name=f"reklama-{job.id}"
        )

    @staticmethod
    async def _cancel(job: GroupJob) -> None:
        if job.task and not job.task.done():
            job.task.cancel()
            try:
                await job.task
            except (asyncio.CancelledError, Exception):
                pass
        job.task = None

    async def add_group(self, group_id: int, title: str, interval_min: int) -> bool:
        """Guruh qo'shadi (yoki mavjudining oralig'ini yangilaydi) va ishga
        tushiradi. Qaytaradi: True — yangi qo'shildi, False — yangilandi."""
        if not (MIN_INTERVAL <= interval_min <= MAX_INTERVAL):
            raise ReklamaError(
                f"Oraliq {MIN_INTERVAL}–{MAX_INTERVAL} daqiqa orasida bo'lsin."
            )
        await self.load_saved()

        async with self._lock:
            job = self.groups.get(group_id)
            is_new = job is None
            if is_new:
                if len(self.groups) >= MAX_GROUPS:
                    raise ReklamaError(f"Ko'pi bilan {MAX_GROUPS} ta guruh qo'shish mumkin.")
                job = GroupJob(id=group_id, title=title, interval=interval_min)
                self.groups[group_id] = job
            else:
                await self._cancel(job)
                job.title = title
                job.interval = interval_min
                job.enabled = True
                job.last_error = ""

            await self._save_groups()
            self._spawn(job)
            await self._save_groups()
            return is_new

    async def remove_group(self, group_id: int) -> None:
        await self.load_saved()
        async with self._lock:
            job = self.groups.pop(group_id, None)
            if job:
                await self._cancel(job)
            await self._save_groups()

    async def toggle_group(self, group_id: int) -> bool:
        """Bitta guruhni to'xtatadi/yoqadi. Qaytaradi: yangi holat (yoqilganmi)."""
        await self.load_saved()
        async with self._lock:
            job = self.groups.get(group_id)
            if job is None:
                raise ReklamaError("Guruh ro'yxatda yo'q.")
            if job.running:
                await self._cancel(job)
                job.enabled = False
            else:
                job.enabled = True
                job.last_error = ""
                self._spawn(job)
            await self._save_groups()
            return job.enabled

    async def start_all(self) -> None:
        await self.load_saved()
        async with self._lock:
            for job in self.groups.values():
                if not job.running:
                    job.enabled = True
                    job.last_error = ""
                    self._spawn(job)
            await self._save_groups()

    async def stop(self) -> None:
        """Hamma guruhlar uchun to'xtatadi."""
        await self.load_saved()
        async with self._lock:
            for job in self.groups.values():
                await self._cancel(job)
                job.enabled = False
            await self._save_groups()

    async def shutdown(self) -> None:
        """Bot o'chayotganda: sikllar to'xtaydi, lekin `enabled` o'zgarmaydi
        (qayta ishga tushganda davom etishi uchun)."""
        async with self._lock:
            for job in self.groups.values():
                await self._cancel(job)
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def resume(self) -> None:
        """Bot ishga tushganda: yoqilgan guruhlar uchun davom ettiradi."""
        try:
            if not self.is_configured():
                return
            await self.load_saved()
            async with self._lock:
                for job in self.groups.values():
                    if job.enabled and not job.running:
                        self._spawn(job)
                await self._save_groups()
            if self.running:
                logger.info("[REKLAMA] resumed %d group(s)", len(self.groups))
        except Exception as exc:
            logger.warning("[REKLAMA] resume failed: %s", exc)

    async def send_once(self, group_id: int | None = None) -> list[tuple[str, str]]:
        """Sinov: keyingi o'yinni darhol yuboradi (siklni buzmaydi).

        group_id berilmasa — hamma guruhlarga. Qaytaradi: [(guruh nomi, slug)].
        """
        await self.load_saved()
        jobs = [self.groups[group_id]] if group_id in self.groups else list(self.groups.values())
        if not jobs:
            raise ReklamaError("Avval guruh qo'shing.")

        sent: list[tuple[str, str]] = []
        for job in jobs:
            slug = await self._next_slug(job.id)
            if slug is None:
                raise ReklamaError("Faol o'yin yo'q.")
            try:
                await self._send_game(job.id, slug)
            except Exception as exc:
                job.last_error = f"{type(exc).__name__}: {exc}"[:200]
                logger.exception("[REKLAMA] send_once failed: group_id=%s group=%s slug=%s error=%s: %s", job.id, job.title, slug, type(exc).__name__, exc)
                raise
            job.sent_count += 1
            job.last_game = slug
            sent.append((job.title, slug))
        return sent


_TASHKENT = timezone(timedelta(hours=5))


async def notify_play(
    *,
    chat_id: int,
    user_id: int,
    username: str,
    first_name: str,
    game_name: str,
    score: int,
) -> None:
    """Reklama guruhida kimdir o'yin o'ynasa, adminga xabar yuboradi. Never raises."""
    try:
        if chat_id >= 0 or not config.ADMIN_ID:
            return
        await reklama.load_saved()
        job = reklama.groups.get(chat_id)
        if job is None:
            return

        from services.group_notify import _get_bot
        bot = _get_bot()
        if bot is None:
            return

        shown = html_escape(first_name or username or f"ID:{user_id}")
        if username:
            who = f'<a href="https://t.me/{html_escape(username)}">@{html_escape(username)}</a>'
        else:
            who = f'<a href="tg://user?id={user_id}">{shown}</a>'

        now = datetime.now(_TASHKENT).strftime("%H:%M")
        await bot.send_message(
            config.ADMIN_ID,
            f"📢 {who} foydalanuvchi <b>{html_escape(job.title)}</b> guruhiga "
            f"yuborilgan <b>{html_escape(game_name)}</b> o'yinini o'ynadi\n"
            f"🕐 Soat {now}\n"
            f"⭐️ Reyting: <b>{score:,}</b>",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        logger.warning("[REKLAMA] notify_play failed: %s", exc)


async def notify_join(
    *,
    ad_param: str,
    user_id: int,
    username: str,
    first_name: str,
) -> None:
    """Reklamadagi "Botga o'tish" tugmasi orqali /start bosgan odam haqida
    adminga xabar beradi (har bir foydalanuvchi/guruh uchun bir marta).
    Never raises."""
    try:
        m = re.fullmatch(r"ad_(\d+)", ad_param or "")
        if not m or not config.ADMIN_ID:
            return
        group_id = -int(m.group(1))

        await reklama.load_saved()
        job = reklama.groups.get(group_id)
        if job is None:
            return

        key = f"reklama_joined:{group_id}:{user_id}"
        if await get_setting(key):
            return
        await set_setting(key, "1")

        from services.group_notify import _get_bot
        bot = _get_bot()
        if bot is None:
            return

        shown = html_escape(first_name or username or f"ID:{user_id}")
        if username:
            who = f'<a href="https://t.me/{html_escape(username)}">@{html_escape(username)}</a>'
        else:
            who = f'<a href="tg://user?id={user_id}">{shown}</a>'

        now = datetime.now(_TASHKENT).strftime("%H:%M")
        await bot.send_message(
            config.ADMIN_ID,
            "✅ <b>A'zo qo'shildi</b>\n"
            f"👥 Guruh: <b>{html_escape(job.title)}</b>\n"
            f"👤 Foydalanuvchi: {who}\n"
            f"🕐 Soat: {now}",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        logger.warning("[REKLAMA] notify_join failed: %s", exc)


def html_escape(text: str) -> str:
    import html
    return html.escape(str(text))


reklama = ReklamaService()
