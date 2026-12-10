import os
from dotenv import load_dotenv

load_dotenv()

# Replit provides a single DATABASE_URL; use it for both pools unless
# the user has explicitly set separate URLs.
_default_db_url: str = os.getenv("DATABASE_URL", "")


class Config:
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
    ADMIN_ID: int = int(os.getenv("ADMIN_ID", "0"))
    BOT_USERNAME: str = os.getenv("BOT_USERNAME", "")

    # Telegram delivery mode: auto (webhook on Render, polling elsewhere), webhook, or polling.
    BOT_MODE: str = os.getenv("BOT_MODE", "auto").strip().lower()
    WEBHOOK_URL: str = os.getenv("WEBHOOK_URL", "").strip()

    # Accept individual overrides; fall back to the shared Replit DB.
    GLOBAL_DATABASE_URL: str = os.getenv("GLOBAL_DATABASE_URL", "") or _default_db_url
    GAME_DATABASE_URL: str   = os.getenv("GAME_DATABASE_URL",   "") or _default_db_url

    GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")
    GITHUB_OWNER: str = os.getenv("GITHUB_OWNER", "")
    GITHUB_REPO: str = os.getenv("GITHUB_REPO", "")
    GITHUB_BRANCH: str = os.getenv("GITHUB_BRANCH", "main")

    SECRET_KEY: str = os.getenv("SECRET_KEY", "")

    # 📢 Reklama — botga ulangan Telegram akkaunt (Telethon user-session).
    # my.telegram.org dan API_ID/API_HASH oling; TG_SESSION ni tools/make_session.py beradi.
    TG_API_ID: int = int(os.getenv("TG_API_ID", "0") or "0")
    TG_API_HASH: str = os.getenv("TG_API_HASH", "")
    TG_SESSION: str = os.getenv("TG_SESSION", "")

    # AI Developer — provider, model and key (all optional; empty = disabled)
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "")   # openai | openrouter | gemini | claude | deepseek
    AI_MODEL: str    = os.getenv("AI_MODEL", "")       # e.g. gpt-4o, gemini-1.5-pro, claude-3-5-sonnet
    AI_API_KEY: str  = os.getenv("AI_API_KEY", "")     # provider API key

    # Public URL for WebApp.
    # When running on Replit, REPLIT_DEV_DOMAIN is always the live domain for
    # the current deployment — it is always preferred over any statically-
    # configured WEBAPP_URL so that Play buttons and score submissions never
    # route to a stale deployment (e.g. a previous Render host).
    # On non-Replit environments (local dev, CI) we fall back to WEBAPP_URL,
    # then to localhost.
    _replit_domain: str = os.getenv("REPLIT_DEV_DOMAIN", "").strip()
    WEBAPP_URL: str = (
        f"https://{_replit_domain}"
        if _replit_domain
        else (os.getenv("WEBAPP_URL", "").strip() or "http://localhost:8000")
    )

    DEVELOPER_MODE: bool = os.getenv("DEVELOPER_MODE", "False").lower() == "true"
    # O'yin tugagach natijani guruh chatiga e'lon qilish (o'chirish: GROUP_ANNOUNCE_SCORES=false)
    GROUP_ANNOUNCE_SCORES: bool = os.getenv("GROUP_ANNOUNCE_SCORES", "True").lower() == "true"

    # When True, /yangi automatically commits and pushes new game files
    # (HTML + image) to the remote GitHub repository after saving to disk.
    AUTO_GITHUB_PUSH: bool = os.getenv("AUTO_GITHUB_PUSH", "False").lower() == "true"

    HOST: str = "0.0.0.0"
    PORT: int = int(os.getenv("PORT", "8000"))


config = Config()
