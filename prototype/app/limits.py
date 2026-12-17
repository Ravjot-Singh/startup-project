"""Input limits shared by the pages and the uploads, so odd input gives a clear message, never a crash.

- Text never goes over its column's size (SQLite doesn't care, Postgres online refuses it): fit_text_columns
  cuts any over-long text to fit just before it is saved, and the forms check the important ones first.
- File names in downloads work in any language (content_disposition).
- Uploads are read only up to their limit (read_upload).
- Big spreadsheets and photos are refused before they can use up the memory (MAX_ROWS, MAX_COLS, MAX_PIXELS).
"""

import logging
import unicodedata
from datetime import date, timedelta
from urllib.parse import quote

from sqlalchemy import String, event, inspect
from sqlalchemy.orm import Session

log = logging.getLogger("reminders.limits")

MAX_ROWS = 20_000       # rows read from one spreadsheet
MAX_COLS = 60           # columns read from one spreadsheet
MAX_PIXELS = 40_000_000  # a 40-megapixel photo; bigger ones are refused (a tiny file can claim a huge size)
BILL_DATE_YEARS = 2     # a bill typed by hand is dated within this many years of today
MAX_PAGE = 10_000


class TooLarge(ValueError):
    """Shown to the owner as-is."""


def fit_text_columns(session: Session, *_):
    for obj in list(session.new) + list(session.dirty):
        try:
            mapper = inspect(obj).mapper
        except Exception:  # noqa: BLE001 - not a mapped object
            continue
        for col in mapper.columns:
            if not isinstance(col.type, String) or not col.type.length:
                continue
            key = mapper.get_property_by_column(col).key
            value = getattr(obj, key, None)
            if isinstance(value, str) and len(value) > col.type.length:
                log.info("Cut %s.%s to %s characters", mapper.class_.__name__, key, col.type.length)
                setattr(obj, key, value[: col.type.length])


def install() -> None:
    if not event.contains(Session, "before_flush", fit_text_columns):
        event.listen(Session, "before_flush", fit_text_columns)


def check_text(value: str, limit: int, what: str) -> str:
    value = (value or "").strip()
    if len(value) > limit:
        raise ValueError(f"Keep {what} under {limit} letters.")
    return value


def bill_date_ok(day: date, today: date) -> bool:
    return abs((day - today).days) <= 366 * BILL_DATE_YEARS


def clamp_page(page: int) -> int:
    return min(max(page, 1), MAX_PAGE)


def content_disposition(filename: str, inline: bool = True) -> str:
    """A header that works for names in any language: a plain-ASCII name, and the real one for browsers."""
    kind = "inline" if inline else "attachment"
    stem, dot, ext = filename.rpartition(".") if "." in filename else (filename, "", "")

    def ascii_part(text: str) -> str:
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return "".join(ch if ch.isalnum() or ch in "_- " else "_" for ch in text).strip(" _")

    plain = (ascii_part(stem) or "file") + (dot + ascii_part(ext) if ascii_part(ext) else "")
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


SHEET_BYTES = 10 * 1024 * 1024   # a spreadsheet
PHOTO_BYTES = 15 * 1024 * 1024   # a photo before it is made smaller


async def read_upload(upload, limit: int) -> bytes:
    """An uploaded file's bytes, refusing more than `limit` without reading the rest."""
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise TooLarge(f"{upload.filename or 'The file'} is larger than {limit // (1024 * 1024)} MB")
    return data


def date_window(today: date) -> tuple[date, date]:
    span = timedelta(days=366 * BILL_DATE_YEARS)
    return today - span, today + span
