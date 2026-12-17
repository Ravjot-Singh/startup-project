import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import business, config
from app.web_guard import BodyLimit, SecurityHeaders
from app.db import SessionLocal, migrate
from app.jobs import run_tick
from app.routes import customer_pages, jobs, live, pages, pay_pages, promo_pages, webhooks
from app.seed import seed_rules
from app.whatsapp.provider import get_provider

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("reminders")
# httpx logs every request URL at INFO, and Telegram's URLs contain the bot token: keep those out of the logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

def local_tick() -> None:
    with SessionLocal() as db:
        run_tick(db, get_provider(db))


def _register_telegram_webhook() -> None:
    from app.channels.telegram import TelegramError
    from app.telegram_setup import register_webhook

    try:
        log.info("Telegram: messages come to %s", register_webhook())
    except TelegramError as e:
        log.warning("Telegram webhook not set: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.IS_PRODUCTION and (problems := config.production_problems()):
        raise RuntimeError("Refusing to start in production:\n  - " + "\n  - ".join(problems))
    if not config.IS_PRODUCTION and (problems := config.development_problems()):
        raise RuntimeError("Refusing to start:\n  - " + "\n  - ".join(problems))
    if config.GENERATED_PASSWORD:
        log.warning("Login: %s, with the password in %s (the default password is never used)",
                    config.ADMIN_USERNAME, config.LOCAL_SECRETS_FILE.name)
    migrate()
    with SessionLocal() as db:
        seed_rules(db)
        business.details(db)  # pages show the saved business name from the first request
    scheduler = None
    if config.LOCAL_SCHEDULER:
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler()
        scheduler.add_job(local_tick, "interval", seconds=config.LOCAL_TICK_SECONDS, id="tick", max_instances=1, coalesce=True)
        scheduler.start()
        log.info("Local scheduler on: tick every %s seconds", config.LOCAL_TICK_SECONDS)
    sidecar = None
    if config.WAWEB_ENABLED and config.WAWEB_AUTOSTART:
        from app.channels.waweb_process import Sidecar

        sidecar = Sidecar()
        sidecar.start()
    poller = None
    if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_MODE == "polling":
        from app.channels.telegram import telegram_channel
        from app.channels.telegram_inbound import TelegramPoller

        poller = TelegramPoller(telegram_channel(), SessionLocal)
        poller.start()
        log.info("Telegram: fetching bot messages (polling)")
    elif config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_MODE == "webhook":
        # Online: (re)register the webhook on every start, so no one has to run app.telegram_setup by hand
        threading.Thread(target=_register_telegram_webhook, name="telegram-webhook", daemon=True).start()
    try:
        yield
    finally:
        if poller:
            poller.stop()
        if sidecar:
            sidecar.stop()
        if scheduler:
            scheduler.shutdown(wait=False)


# No /docs, /redoc or /openapi.json: they would list every page to anyone
app = FastAPI(title=config.PRODUCT_NAME, version=config.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    max_age=60 * 60 * 12,
    same_site="lax",
    https_only=config.IS_PRODUCTION,
)
app.add_middleware(BodyLimit)        # before any form is read
if not config.IS_PRODUCTION:
    # On a computer: answer only to its own names, so a web page elsewhere can't reach the app (DNS rebinding)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.allowed_hosts())
app.add_middleware(SecurityHeaders)  # outermost: on every response
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")
app.include_router(jobs.router)
app.include_router(webhooks.router)
app.include_router(pages.router)
app.include_router(customer_pages.router)
app.include_router(promo_pages.router)
app.include_router(pay_pages.router)
app.include_router(live.router)
