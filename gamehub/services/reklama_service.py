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
import logging
import re
from typing import Awaitable, Callable

from config import config
from database.global_db import get_all_games, get_setting, set_setting

logger = logging.getLogger(__name__)

# ── DB kalitlari ──────────────────────────────────────────────────────────────
K_GROUP = "reklama_group_id"
K_TITLE = "reklama_group_title"
K_INTERVAL = "reklama_interval_min"
K_RUNNING = "reklama_running"
K_CURSOR = "reklama_cursor"

MIN_INTERVAL = 1       # daqiqa
MAX_INTERVAL = 1440    # 24 soat
MAX_FAILS = 5          # ketma-ket xato — to'xtatamiz

Notify = Callable[[str], Awaitable[None]]


class ReklamaError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato."""


class ReklamaService:
    def __init__(self) -> None:
        self._client = None
        self._task: asyncio.Task | None = None
        self._notify: Notify | None = None
        self._lock = asyncio.Lock()

        # joriy ish holati (xotirada, tezkor ko'rsatish uchun)
        self.group_id: int | None = None
        self.group_title: str = ""
        self.interval_min: int = 0
        self.sent_count: int = 0
        self.last_game: str = ""
        self.last_error: str = ""

    # ── sozlanganmi ───────────────────────────────────────────────────────────

    @staticmethod
    def is_configured() -> bool:
        return bool(config.TG_API_ID and config.TG_API_HASH and config.TG_SESSION)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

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

    async def _send_game(self, slug: str) -> None:
        client = await self._get_client()
        bot_username = (config.BOT_USERNAME or "").lstrip("@")
        if not bot_username:
            raise ReklamaError("BOT_USERNAME sozlanmagan.")

        entity = await client.get_entity(self.group_id)

        results = await client.inline_query(bot_username, slug, entity=entity)
        wanted = f"game:{slug}"

        pick = None
        for r in results:
            if getattr(r.result, "id", None) == wanted:
                pick = r
                break

        if pick is None:
            raise ReklamaError(f"Inline natijada '{slug}' topilmadi.")

        await pick.click(entity)

    # ── Asosiy sikl ───────────────────────────────────────────────────────────

    async def _next_slug(self) -> str | None:
        games = await get_all_games(only_active=True)
        if not games:
            return None
        cursor = int(await get_setting(K_CURSOR) or "0")
        game = games[cursor % len(games)]
        await set_setting(K_CURSOR, str((cursor + 1) % len(games)))
        return str(game["slug"])

    async def _loop(self) -> None:
        from telethon import errors

        fails = 0
        logger.info(
            "[REKLAMA] started: group=%s every=%s min",
            self.group_id, self.interval_min,
        )

        while True:
            slug = await self._next_slug()

            if slug is None:
                logger.warning("[REKLAMA] faol o'yin yo'q, 60s kutamiz")
                await asyncio.sleep(60)
                continue

            try:
                await self._send_game(slug)
                fails = 0
                self.sent_count += 1
                self.last_game = slug
                self.last_error = ""
                logger.info("[REKLAMA] sent %s -> %s", slug, self.group_id)

            except errors.FloodWaitError as exc:
                wait = int(getattr(exc, "seconds", 60)) + 5
                self.last_error = f"FloodWait {wait}s"
                logger.warning("[REKLAMA] FloodWait %ss", wait)
                await self._say(
                    f"⚠️ Telegram cheklov qo'ydi (FloodWait). {wait} soniya kutaman."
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
                self.last_error = type(exc).__name__
                logger.error("[REKLAMA] fatal: %s", exc)
                await self._say(
                    "⛔ Reklama to'xtadi: akkauntning guruhga yozish yoki "
                    f"inline-bot ishlatish huquqi yo'q ({type(exc).__name__})."
                )
                await set_setting(K_RUNNING, "0")
                return

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                fails += 1
                self.last_error = str(exc)[:200]
                logger.exception("[REKLAMA] send failed (%s/%s)", fails, MAX_FAILS)
                if fails >= MAX_FAILS:
                    await self._say(
                        f"⛔ Reklama {MAX_FAILS} marta ketma-ket xato bilan "
                        f"to'xtadi.\nOxirgi xato: <code>{self.last_error}</code>"
                    )
                    await set_setting(K_RUNNING, "0")
                    return

            await asyncio.sleep(self.interval_min * 60)

    # ── Boshqaruv ─────────────────────────────────────────────────────────────

    async def start(self, group_id: int, title: str, interval_min: int) -> None:
        if not (MIN_INTERVAL <= interval_min <= MAX_INTERVAL):
            raise ReklamaError(
                f"Oraliq {MIN_INTERVAL}–{MAX_INTERVAL} daqiqa orasida bo'lsin."
            )

        async with self._lock:
            await self._cancel_task()

            self.group_id = group_id
            self.group_title = title
            self.interval_min = interval_min
            self.sent_count = 0
            self.last_game = ""
            self.last_error = ""

            await set_setting(K_GROUP, str(group_id))
            await set_setting(K_TITLE, title)
            await set_setting(K_INTERVAL, str(interval_min))
            await set_setting(K_RUNNING, "1")

            self._task = asyncio.create_task(self._loop(), name="reklama-loop")

    async def stop(self) -> None:
        async with self._lock:
            await self._cancel_task()
            await set_setting(K_RUNNING, "0")

    async def _cancel_task(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def shutdown(self) -> None:
        """Bot o'chayotganda: sikl to'xtaydi, lekin K_RUNNING o'zgarmaydi
        (qayta ishga tushganda davom etishi uchun)."""
        async with self._lock:
            await self._cancel_task()
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def resume(self) -> None:
        """Bot ishga tushganda: oldin yoqilgan bo'lsa — davom ettiradi."""
        try:
            if (await get_setting(K_RUNNING)) != "1" or not self.is_configured():
                return
            gid = await get_setting(K_GROUP)
            interval = await get_setting(K_INTERVAL)
            if not gid or not interval:
                return
            title = await get_setting(K_TITLE) or gid
            await self.start(int(gid), title, int(interval))
            logger.info("[REKLAMA] resumed after restart")
        except Exception as exc:
            logger.warning("[REKLAMA] resume failed: %s", exc)

    async def send_once(self) -> str:
        """Sinov: keyingi o'yinni darhol yuboradi (siklni buzmaydi)."""
        if self.group_id is None:
            gid = await get_setting(K_GROUP)
            if not gid:
                raise ReklamaError("Avval guruhni sozlang.")
            self.group_id = int(gid)
        slug = await self._next_slug()
        if slug is None:
            raise ReklamaError("Faol o'yin yo'q.")
        await self._send_game(slug)
        self.sent_count += 1
        self.last_game = slug
        return slug

    async def load_saved(self) -> None:
        """Menyu ochilganda saqlangan sozlamalarni xotiraga yuklaydi."""
        if self.group_id is None:
            gid = await get_setting(K_GROUP)
            if gid:
                self.group_id = int(gid)
                self.group_title = await get_setting(K_TITLE) or gid
                self.interval_min = int(await get_setting(K_INTERVAL) or "0")


reklama = ReklamaService()
