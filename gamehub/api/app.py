"""FastAPI application — serves WebApp static files and REST API."""

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from api.routes import scores as scores_router
from api.routes import recording as recording_router
from api.routes import recorder as recorder_router

logger = logging.getLogger(__name__)

app = FastAPI(title="Mini O'yinlar", version="2.0.0", docs_url=None, redoc_url=None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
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


@app.get("/")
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


@app.get("/games/{slug}")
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

@app.get("/health")
async def health() -> JSONResponse:
    """Production health check.

    Probes both asyncpg pools with a lightweight SELECT 1 (2-second timeout).
    Returns 200 {"status":"ok"} when both pools are reachable.
    Returns 503 {"status":"degraded",...} if either pool fails — Render will
    restart the instance when this endpoint returns non-2xx.
    """
    from database.game_db   import ping as ping_game
    from database.global_db import ping as ping_global

    game_ok   = await ping_game()
    global_ok = await ping_global()

    payload = {
        "status":    "ok" if (game_ok and global_ok) else "degraded",
        "game_db":   "ok" if game_ok   else "unreachable",
        "global_db": "ok" if global_ok else "unreachable",
    }

    status_code = 200 if (game_ok and global_ok) else 503
    if status_code != 200:
        logger.warning("Health check degraded: %s", payload)

    return JSONResponse(content=payload, status_code=status_code)
