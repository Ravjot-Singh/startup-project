"""Limits on guessing the login: after 5 wrong tries from one address, or for one username, each further try
has to wait, longer every time (30 s, 1 min, 2 min ... up to 15 min). Failures are logged.

Kept in memory: the free host runs one process, and a restart only forgets the waits (never the password).
"""

import logging
import threading
import time
from dataclasses import dataclass

from fastapi import Request

from app import config

log = logging.getLogger("reminders.login")

FREE_TRIES = 5
FIRST_WAIT = 30          # seconds, doubled for every further failure
MAX_WAIT = 15 * 60
FORGET_AFTER = 24 * 60 * 60


@dataclass
class _Record:
    failures: int = 0
    last: float = 0.0
    wait_until: float = 0.0


_lock = threading.Lock()
_records: dict[str, _Record] = {}


def client_ip(request: Request) -> str:
    """Online, the app is only reachable through Render's proxy, which adds the caller's address as the last
    X-Forwarded-For entry (earlier entries can be typed by anyone). Locally: the connection itself."""
    if config.IS_PRODUCTION:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded.strip():
            return forwarded.split(",")[-1].strip()[:64]
    return request.client.host if request.client else "unknown"


def _keys(ip: str, username: str) -> list[str]:
    return [f"ip:{ip}", f"user:{username.strip().lower()[:100]}"]


def wait_seconds(ip: str, username: str, now: float | None = None) -> int:
    """How long this login has to wait before it is even checked (0 = go ahead)."""
    now = now if now is not None else time.monotonic()
    with _lock:
        return max([int(r.wait_until - now) + 1 for k in _keys(ip, username)
                    if (r := _records.get(k)) and r.wait_until > now] or [0])


def failed(ip: str, username: str, now: float | None = None) -> None:
    now = now if now is not None else time.monotonic()
    with _lock:
        for k in [k for k, r in _records.items() if now - r.last > FORGET_AFTER]:
            del _records[k]
        for k in _keys(ip, username):
            r = _records.setdefault(k, _Record())
            r.failures += 1
            r.last = now
            if r.failures >= FREE_TRIES:
                r.wait_until = now + min(MAX_WAIT, FIRST_WAIT * 2 ** (r.failures - FREE_TRIES))
    log.warning("Failed login for %r from %s", username[:100], ip)


def succeeded(ip: str, username: str) -> None:
    with _lock:
        for k in _keys(ip, username):
            _records.pop(k, None)


def reset() -> None:
    """Tests only."""
    with _lock:
        _records.clear()


def wait_text(seconds: int) -> str:
    return f"{seconds} seconds" if seconds < 90 else f"{round(seconds / 60)} minutes"
