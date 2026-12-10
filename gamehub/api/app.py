"""FastAPI application — serves WebApp static files and REST API."""

import asyncio
import logging
from pathlib import Path

from fastapi import FastAPI, Request
import hmac

from aiogram import Bot, Dispatcher
from aiogram.types import Update
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from api.routes import scores as scores_router
from api.routes import recording as recording_router
from api.routes import recorder as recorder_router

logger = logging.getLogger(__name__)

# Set by main.py before Uvicorn starts. Keeping the bot and dispatcher here lets
# FastAPI receive Telegram updates without starting a second polling loop.
_webhook_bot: Bot | None = None
_webhook_dispatcher: Dispatcher | None = None
_webhook_secret: str | None = None


def configure_telegram_webhook(
    bot: Bot, dispatcher: Dispatcher, secret_token: str
) -> None:
    global _webhook_bot, _webhook_dispatcher, _webhook_secret
    _webhook_bot = bot
    _webhook_dispatcher = dispatcher
    _webhook_secret = secret_token


app = FastAPI(title="Mini O'yinlar", version="2.0.0", docs_url=None, redoc_url=None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "POST"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

WEBAPP_DIR = Path(__file__).parent.parent / "webapp"
GAMES_DIR  = WEBAPP_DIR / "games"

# Ensure directories exist before mounting
(WEBAPP_DIR / "assets" / "games").mkdir(parents=True, exist_ok=True)
GAMES_DIR.mkdir(parents=True, exist_ok=True)

if WEBAPP_DIR.exists():
    app.mount("/webapp", StaticFiles(directory=str(WEBAPP_DIR), html=True), name="webapp")


def _parse_start_param(start_param: str) -> tuple[str, str]:
    """Split a `slug__chatId` start param into (slug, chat_id).

    Mirrors the logic that used to live client-side in index.html's JS.
    """

    start_param = (start_param or "").strip()
    if not start_param:
        return "", ""

    idx = start_param.rfind("__")
    if idx > -1:
        return start_param[:idx], start_param[idx + 2:]

    return start_param, ""


@app.api_route("/", methods=["GET", "HEAD"])
async def serve_landing(request: Request):
    """Landing page for the BotFather-registered Mini App root URL.

    Telegram appends the `startapp` value straight to this URL as the
    `tgWebAppStartParam` query parameter (in addition to putting it in
    initData). When it's present we can redirect the browser directly
    to the game page in one hop — the old behaviour served a blank
    "Yuklanmoqda..." page that waited for the Telegram SDK to load
    from telegram.org before doing this same redirect client-side,
    which made every game feel slow to open. `index.html` is kept as
    a fallback for the rare case a client doesn't attach the param to
    the URL.
    """

    start_param = request.query_params.get("tgWebAppStartParam", "")
    slug, chat_id = _parse_start_param(start_param)

    if slug and all(c.isalnum() or c in "-_" for c in slug):
        target = f"/games/{slug}"
        if chat_id:
            target += f"?cid={chat_id}"
        return RedirectResponse(url=target, status_code=302)

    landing_file = WEBAPP_DIR / "index.html"

    if landing_file.exists():
        return FileResponse(
            str(landing_file),
            media_type="text/html"
        )

    return HTMLResponse(
        "<h1>Mini o'yinlar</h1>",
        status_code=200
    )


# ---------------------------------------------------------------------------
# Game route  GET /games/{slug}  → serves webapp/games/{slug}.html
# ---------------------------------------------------------------------------

_NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="uz">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>O'yin topilmadi</title>
  <style>
    body {{ margin: 0; display: flex; flex-direction: column; align-items: center;
            justify-content: center; min-height: 100vh;
            background: #1a1a2e; color: #eee; font-family: sans-serif; text-align: center; }}
    h1 {{ font-size: 3rem; margin-bottom: .5rem; }}
    p  {{ font-size: 1.1rem; color: #aaa; }}
    a  {{ margin-top: 1.5rem; display: inline-block; padding: .6rem 1.4rem;
           background: #e94560; color: #fff; border-radius: 8px;
           text-decoration: none; font-weight: bold; }}
  </style>
</head>
<body>
  <h1>🎮 404</h1>
  <p>Kechirasiz, <strong>{slug}</strong> o'yini topilmadi.</p>
  <a href="javascript:window.history.back()">← Orqaga</a>
</body>
</html>"""


@app.api_route("/games/{slug}", methods=["GET", "HEAD"])
async def serve_game(slug: str):
    """Return the HTML game file for the given slug, or a friendly 404 page."""
    # Basic slug safety: only allow alphanumeric, dash, underscore
    safe = all(c.isalnum() or c in "-_" for c in slug)
    if not safe:
        return HTMLResponse(_NOT_FOUND_HTML.format(slug=slug), status_code=404)

    game_file = GAMES_DIR / f"{slug}.html"
    if game_file.exists():
        # no-cache: Telegram's WebView otherwise keeps showing a stale copy of
        # the game after it has been updated.
        return FileResponse(
            str(game_file),
            media_type="text/html",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    return HTMLResponse(_NOT_FOUND_HTML.format(slug=slug), status_code=404)


# ---------------------------------------------------------------------------
# Telegram webhook
# ---------------------------------------------------------------------------

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> JSONResponse:
    """Validate and dispatch one Telegram update received through webhook."""
    if _webhook_bot is None or _webhook_dispatcher is None or not _webhook_secret:
        logger.error("[WEBHOOK] Update received before webhook handler was configured.")
        return JSONResponse({"ok": False, "description": "Webhook is not ready"}, status_code=503)

    supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(supplied_secret, _webhook_secret):
        logger.warning("[WEBHOOK] Rejected request with invalid secret token.")
        return JSONResponse({"ok": False, "description": "Unauthorized"}, status_code=403)

    try:
        payload = await request.json()
        update = Update.model_validate(payload, context={"bot": _webhook_bot})
    except Exception:
        logger.exception("[WEBHOOK] Invalid Telegram update payload.")
        return JSONResponse({"ok": False, "description": "Invalid update"}, status_code=400)

    try:
        await _webhook_dispatcher.feed_update(_webhook_bot, update)
    except Exception:
        update_id = getattr(update, "update_id", "unknown")
        logger.exception("[WEBHOOK] Failed to process update_id=%s", update_id)
        # Non-2xx tells Telegram to retry the update instead of silently losing it.
        return JSONResponse({"ok": False, "description": "Update processing failed"}, status_code=500)

    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

app.include_router(scores_router.router, prefix="/api")
app.include_router(recording_router.router, prefix="/api")

# GET /record/{slug} — admin-only in-browser game recorder (Mini App page).
# Not under /api since it's an HTML page, not a JSON endpoint.
app.include_router(recorder_router.router)


# ---------------------------------------------------------------------------
# Health check  GET /health
# ---------------------------------------------------------------------------

# UptimeRobot (free plan) and Render's own checker may use HEAD instead of GET.
# FastAPI's @app.get() answers HEAD with 405, which UptimeRobot reports as
# "down" — so every liveness route must accept both methods.

async def _probe(fn) -> bool:
    """Run a DB ping with a hard 3s cap (Neon cold starts can be slow)."""
    try:
        return bool(await asyncio.wait_for(fn(), timeout=3))
    except Exception:
        return False


@app.api_route("/health", methods=["GET", "HEAD"])
@app.api_route("/ping", methods=["GET", "HEAD"])
async def health() -> JSONResponse:
    """Liveness check for Render + UptimeRobot.

    Always answers 200 as long as the web server itself is running. DB status
    is reported for information only: a sleeping/cold Neon database must NOT
    turn this into a 503, otherwise Render restarts the instance in a loop and
    UptimeRobot flags the service as down.
    """
    from database.game_db   import ping as ping_game
    from database.global_db import ping as ping_global

    game_ok, global_ok = await asyncio.gather(_probe(ping_game), _probe(ping_global))

    payload = {
        "status":    "ok",
        "game_db":   "ok" if game_ok   else "unreachable",
        "global_db": "ok" if global_ok else "unreachable",
    }
    if not (game_ok and global_ok):
        logger.warning("Health check: DB not reachable yet: %s", payload)

    return JSONResponse(content=payload, status_code=200)
