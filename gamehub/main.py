"""Entry point — runs the Telegram bot and FastAPI in one process.

On Render the bot uses Telegram webhooks, not long polling. This is important
because Render's zero-downtime deploy briefly overlaps old and new containers;
webhooks avoid two containers competing for getUpdates. Local development keeps
polling by default. Replit can run the web app only with DISABLE_BOT=true.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import signal
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from config import config
from database import init_databases, close_global_pool, close_game_pool
from bot.router import main_router
from bot.commands import register_commands
from services.group_notify import set_bot
from services.reklama_service import reklama
from api.app import app as fastapi_app, configure_telegram_webhook

# ── Logging setup ─────────────────────────────────────────────────────────────
_LOG_FMT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_LOG_DIR = Path(__file__).resolve().parent / "logs"
_LOG_DIR.mkdir(exist_ok=True)
_handlers: list[logging.Handler] = [
    logging.StreamHandler(sys.stdout),
    RotatingFileHandler(
        _LOG_DIR / "app.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    ),
]
logging.basicConfig(level=logging.INFO, format=_LOG_FMT, handlers=_handlers)
logger = logging.getLogger(__name__)


def _make_bot() -> Bot:
    return Bot(
        token=config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def _make_server() -> uvicorn.Server:
    cfg = uvicorn.Config(
        app=fastapi_app,
        host=config.HOST,
        port=config.PORT,
        log_level="info",
        access_log=True,
    )
    server = uvicorn.Server(cfg)
    server.install_signal_handlers = lambda: None
    return server


def _use_webhook() -> bool:
    mode = (config.BOT_MODE or "auto").lower()
    if mode == "webhook":
        return True
    if mode == "polling":
        return False
    # Render exposes RENDER_EXTERNAL_URL automatically. RENDER=true is also
    # present in this project's render.yaml and is used as a secondary signal.
    return bool(os.getenv("RENDER_EXTERNAL_URL") or os.getenv("RENDER"))


def _webhook_public_url() -> str:
    explicit = config.WEBHOOK_URL
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    fallback = config.WEBAPP_URL.strip()
    base = (explicit or render_url or fallback).rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.netloc:
        raise RuntimeError(
            "Webhook mode requires a public HTTPS URL. Set WEBHOOK_URL or "
            "ensure Render provides RENDER_EXTERNAL_URL; received "
            f"{base!r}. For local development set BOT_MODE=polling."
        )
    return f"{base}/telegram/webhook"


def _webhook_secret() -> str:
    """Stable secret across overlapping deploys; never log or expose it."""
    configured = os.getenv("WEBHOOK_SECRET", "").strip()
    if configured:
        return configured
    # Telegram accepts a 1–256 char [A-Za-z0-9_-] secret. Deriving it from
    # the bot token avoids a manual Render env-var change during migration.
    return hashlib.sha256(("telegram-webhook:" + config.BOT_TOKEN).encode()).hexdigest()


async def _wait_for_server(server: uvicorn.Server, server_task: asyncio.Task) -> None:
    """Wait until Uvicorn is accepting requests before registering webhook."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 30
    while not server.started:
        if server_task.done():
            # Re-raise the actual server startup error.
            await server_task
            raise RuntimeError("Uvicorn stopped before becoming ready")
        if loop.time() >= deadline:
            raise TimeoutError("Uvicorn did not become ready within 30 seconds")
        await asyncio.sleep(0.1)


async def main() -> None:
    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()
    bot_disabled = os.getenv("DISABLE_BOT", "").strip().lower() == "true"

    def _handle_signal() -> None:
        if not shutdown_event.is_set():
            logger.info("Shutdown signal received — beginning graceful shutdown.")
            shutdown_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _handle_signal)

    logger.info(
        "BUILD: webhook-rollout | bot_mode=%s | bot_disabled=%s | announce=%s",
        config.BOT_MODE, bot_disabled, config.GROUP_ANNOUNCE_SCORES,
    )
    logger.info("Initialising databases...")
    await init_databases()
    logger.info("Databases ready.")

    bot: Bot | None = None
    dp: Dispatcher | None = None
    bot_task: asyncio.Task | None = None
    webhook_mode = False

    if bot_disabled:
        logger.info("[STARTUP] Telegram bot disabled on this environment.")
    else:
        if not config.BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN is empty; cannot start Telegram bot.")
        bot = _make_bot()
        dp = Dispatcher(storage=MemoryStorage())
        dp.include_router(main_router)
        await register_commands(bot)
        set_bot(bot)
        webhook_mode = _use_webhook()

        if webhook_mode:
            secret = _webhook_secret()
            configure_telegram_webhook(bot, dp, secret)
            logger.info("[STARTUP] Telegram delivery mode: WEBHOOK (polling disabled).")
        else:
            logger.warning(
                "[STARTUP] Telegram delivery mode: POLLING. Ensure no other "
                "instance uses this bot token."
            )

    server = _make_server()
    logger.info("Starting FastAPI on %s:%s...", config.HOST, config.PORT)
    server_task = asyncio.create_task(server.serve(), name="uvicorn-server")

    try:
        if webhook_mode and bot is not None and dp is not None:
            await _wait_for_server(server, server_task)
            webhook_url = _webhook_public_url()
            allowed_updates = dp.resolve_used_update_types()
            if "chosen_inline_result" not in allowed_updates:
                allowed_updates.append("chosen_inline_result")
            await bot.set_webhook(
                url=webhook_url,
                secret_token=_webhook_secret(),
                allowed_updates=allowed_updates,
                drop_pending_updates=False,
            )
            logger.info(
                "[WEBHOOK] Registered successfully: url=%s allowed_updates=%s; "
                "drop_pending_updates=false",
                webhook_url, allowed_updates,
            )
        elif not bot_disabled and bot is not None and dp is not None:
            allowed_updates = dp.resolve_used_update_types()
            if "chosen_inline_result" not in allowed_updates:
                allowed_updates.append("chosen_inline_result")
            bot_task = asyncio.create_task(
                dp.start_polling(bot, allowed_updates=allowed_updates),
                name="bot-polling",
            )
            logger.info("[STARTUP] Polling started; allowed_updates=%s", allowed_updates)

        if not bot_disabled:
            asyncio.create_task(reklama.resume(), name="reklama-resume")

        async def _shutdown_watcher() -> None:
            await shutdown_event.wait()
            await reklama.shutdown()
            logger.info("Stopping uvicorn...")
            server.should_exit = True
            if bot_task is not None:
                logger.info("Stopping bot polling...")
                if not bot_task.done():
                    bot_task.cancel()
                try:
                    await bot_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Bot polling task stopped with an error.")
            # Do NOT delete the webhook here. During zero-downtime deploy the
            # old container may shut down after the new one registered it.
            if webhook_mode:
                logger.info("[WEBHOOK] Leaving webhook registered for the replacement instance.")
            logger.info("Graceful shutdown sequence finished.")

        watcher_task = asyncio.create_task(_shutdown_watcher(), name="shutdown-watcher")

        def _server_finished(task: asyncio.Task) -> None:
            if shutdown_event.is_set() or task.cancelled():
                return
            error = task.exception()
            if error is not None:
                logger.error(
                    "Uvicorn server exited unexpectedly: %s: %s",
                    type(error).__name__, error,
                    exc_info=(type(error), error, error.__traceback__),
                )
            else:
                logger.error("Uvicorn server stopped before shutdown was requested.")
            shutdown_event.set()

        server_task.add_done_callback(_server_finished)

        # The watcher owns the polling task lifecycle; don't include it in the
        # gather below because its intentional cancellation is normal shutdown.
        if bot_task is not None:
            def _polling_finished(task: asyncio.Task) -> None:
                if task.cancelled():
                    return
                error = task.exception()
                if error is not None:
                    logger.error(
                        "Bot polling task exited unexpectedly: %s: %s",
                        type(error).__name__, error,
                        exc_info=(type(error), error, error.__traceback__),
                    )
                    shutdown_event.set()
            bot_task.add_done_callback(_polling_finished)
        await asyncio.gather(server_task, watcher_task)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Fatal application startup/runtime error")
        server.should_exit = True
        raise
    finally:
        if bot is not None:
            await bot.session.close()
        logger.info("Closing database pools...")
        for name, closer in [
            ("global_db", close_global_pool),
            ("game_db", close_game_pool),
        ]:
            try:
                await closer()
                logger.info("%s pool closed.", name)
            except Exception as exc:
                logger.warning("Error closing %s pool: %s", name, exc)
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
