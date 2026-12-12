import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import config
from app.db import SessionLocal, migrate
from app.jobs import run_tick
from app.routes import jobs, live, pages, promo_pages, webhooks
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.IS_PRODUCTION and (problems := config.production_problems()):
        raise RuntimeError("Refusing to start in production:\n  - " + "\n  - ".join(problems))
    migrate()
    with SessionLocal() as db:
        seed_rules(db)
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
    try:
        yield
    finally:
        if poller:
            poller.stop()
        if sidecar:
            sidecar.stop()
        if scheduler:
            scheduler.shutdown(wait=False)


app = FastAPI(title="Payment Reminder System", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    max_age=60 * 60 * 12,
    same_site="lax",
    https_only=config.IS_PRODUCTION,
)
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")
app.include_router(jobs.router)
app.include_router(webhooks.router)
app.include_router(pages.router)
app.include_router(promo_pages.router)
app.include_router(live.router)
