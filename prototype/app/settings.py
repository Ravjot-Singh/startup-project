"""Owner-editable settings stored in the database, with defaults from the environment.

    settings.get_int(db, "send_window_start")
    settings.set_value(db, "sending_paused", True)

Only keys listed in DEFAULTS are allowed, so a typo fails loudly instead of silently reading a default.
The saved values are read once per database session (one request, or one scheduler tick) and kept in
`session.info`; set_value updates that copy, and a rollback drops it.
"""

from collections.abc import Callable

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import config
from app.models import AppSetting

DEFAULTS: dict[str, Callable[[], str]] = {
    # Hour of the day (0-23, business time) from which the daily reminders go out.
    "reminder_run_hour": lambda: str(config.REMINDER_RUN_HOUR),
    # What automatic reminders count their days from: "bill" (the bill date) or "due" (the due date).
    # Each has its own list of steps in Settings -> Reminder schedule.
    "reminder_basis": lambda: "bill",
    # Messages are only ever sent between these hours.
    "send_window_start": lambda: str(config.SEND_WINDOW_START),
    "send_window_end": lambda: str(config.SEND_WINDOW_END),
    # Safety switch: when on, nothing is sent automatically.
    "sending_paused": lambda: "false",
    # Send each new bill's PDF on WhatsApp automatically after an upload from Busy.
    "send_bills_automatically": lambda: "true",
    # Once a customer has paid everything: thank them, and later invite them to order again.
    "send_thank_you": lambda: "true",
    "send_reorder_invites": lambda: "true",
    # Days after a customer pays everything to send them the current catalogue (an invitation to order again).
    "reorder_after_days": lambda: "5",
    # The catalogue PDF sent with reorder invites (a stored file id; empty = none uploaded yet).
    "current_catalogue_file_id": lambda: "",
    # Meta's charge per marketing message in India (Rs.), only used to estimate a promotion's cost.
    # Meta changes its prices: check the current rate in WhatsApp Manager -> Pricing.
    "marketing_message_cost": lambda: "0.80",
    # Promotion messages sent per tick (every ~10 min), to stay well inside WhatsApp's sending limits.
    "promo_batch_size": lambda: "40",
    # First live days: when on, real WhatsApp messages go only to the numbers below; everyone else is
    # handled like test mode (written and listed, not sent). Numbers are stored as 91XXXXXXXXXX, comma separated.
    "test_group_only": lambda: "false",
    "test_group_phones": lambda: "",
    # Channel for customers whose own channel is "auto": auto (first one that can reach them, in the
    # order Meta, unofficial WhatsApp, Telegram), meta, waweb or telegram.
    "default_channel": lambda: "auto",
    # Unofficial WhatsApp safety (the demo number must not get banned):
    # at most this many messages a day, one at a time with a random pause between them,
    "waweb_daily_cap": lambda: "30",
    "waweb_min_gap_seconds": lambda: "8",
    "waweb_max_gap_seconds": lambda: "20",
    # Optional (off unless switched on in Settings): only to people who messaged that number first, or are
    # listed below (91XXXXXXXXXX, comma separated). Safer for the number, but every customer must write first.
    "waweb_known_only": lambda: "false",
    "waweb_allow_phones": lambda: "",
    # The demo phone's own number, noted when it links: it may always write to itself (no ban risk there).
    "waweb_me": lambda: "",
    # The business's own details (Settings -> Your business); empty name/UPI ID = the environment's.
    "business_name": lambda: config.BUSINESS_NAME,
    "business_upi_id": lambda: config.BUSINESS_UPI_ID,
    "business_phone": lambda: "",
    "business_address": lambda: "",
    # Send a "we received your payment" message when someone pays through a pay link (nobody is there to ask).
    "receipt_for_link_payments": lambda: "false",
}


def _check(key: str) -> None:
    if key not in DEFAULTS:
        raise KeyError(f"Unknown setting: {key}")


_CACHE = "app_settings"


def _saved(db: Session) -> dict[str, str]:
    """Every saved setting, read in one query the first time a session needs one."""
    values = db.info.get(_CACHE)
    if values is None:
        values = db.info[_CACHE] = {row.key: row.value for row in db.scalars(select(AppSetting))}
    return values


@event.listens_for(Session, "after_rollback")
def _forget_after_rollback(session: Session) -> None:
    session.info.pop(_CACHE, None)


def get(db: Session, key: str) -> str:
    _check(key)
    values = _saved(db)
    return values[key] if key in values else DEFAULTS[key]()


def get_int(db: Session, key: str) -> int:
    return int(get(db, key))


def get_bool(db: Session, key: str) -> bool:
    return get(db, key).strip().lower() in ("1", "true", "yes", "on")


def set_value(db: Session, key: str, value: str | int | bool) -> None:
    _check(key)
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    row = db.get(AppSetting, key)
    if row:
        row.value = text
    else:
        db.add(AppSetting(key=key, value=text))
    db.commit()
    _saved(db)[key] = text


def test_group_phones(db: Session) -> set[str]:
    return {p for p in get(db, "test_group_phones").split(",") if p}


def waweb_allow_phones(db: Session) -> set[str]:
    return {p for p in get(db, "waweb_allow_phones").split(",") if p}


def all_settings(db: Session) -> dict[str, str]:
    return {key: get(db, key) for key in DEFAULTS}
