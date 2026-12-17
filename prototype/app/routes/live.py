"""Live updates for open pages (Server-Sent Events).

GET /events/stream sends an event whenever a message changes (queued -> sending -> sent -> delivered -> read,
or failed) or a customer replies. It watches the database, so it sees changes made anywhere: the tick, a
button press, a receipt from Meta, the WhatsApp demo sender or Telegram. The page (static/live.js) shows a
short notice and refreshes the parts of the page marked data-live.

Each stream ends after STREAM_SECONDS; the browser reconnects by itself. That way no request stays open
for long (which would hold up a restart of the server).
"""

import asyncio
import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app import channels, clock, ui
from app.db import get_db
from app.models import InboundMessage, Message, Receipt
from app.routes.pages import require_login

router = APIRouter()

POLL_SECONDS = 1.5
STREAM_SECONDS = 25


def _message_event(m: Message) -> dict:
    return {"kind": "message", "id": m.id, "status": m.status, "status_label": ui.status_label(m.status),
            "channel": m.channel, "channel_label": channels.label(m.channel),
            "customer": m.customer.display_name if m.customer else "", "customer_id": m.customer_id,
            "label": ui.message_label(m), "error": m.error}


def _reply_event(r: InboundMessage) -> dict:
    return {"kind": "reply", "id": r.id, "customer": r.customer.display_name if r.customer else f"+{r.phone}",
            "customer_id": r.customer_id, "text": r.text[:200], "channel_label": channels.label(r.channel)}


def _payment_event(r: Receipt) -> dict:
    return {"kind": "payment", "id": r.id, "customer": r.customer.display_name if r.customer else "",
            "customer_id": r.customer_id, "amount": ui.inr(r.amount)}


class Watcher:
    """Remembers what this page has seen and returns what changed since."""

    def __init__(self, bind, since: datetime, last_reply_id: int, last_receipt_id: int = 0):
        self.bind, self.since, self.last_reply_id, self.last_receipt_id = bind, since, last_reply_id, last_receipt_id
        self.seen: dict[int, str] = {}
        self.tie_id = 0  # with many changes stamped the same instant: the last id read at self.since

    @classmethod
    def start(cls, db: Session) -> "Watcher":
        w = cls(db.get_bind(), clock.now(), db.scalar(select(func.max(InboundMessage.id))) or 0,
                db.scalar(select(func.max(Receipt.id))) or 0)
        # the clock can be coarse (Windows): messages stamped "now" just before the page opened are already shown
        for mid, status in db.execute(select(Message.id, Message.status).where(Message.updated_at >= w.since - timedelta(seconds=2))):
            w.seen[mid] = status
        return w

    def changes(self) -> list[dict]:
        with Session(self.bind) as db:
            # read on from (time, id), so more than a page of changes stamped the same instant is not read forever
            msgs = db.scalars(
                select(Message).options(joinedload(Message.customer))
                .where((Message.updated_at > self.since) | ((Message.updated_at == self.since) & (Message.id > self.tie_id)))
                .order_by(Message.updated_at, Message.id).limit(100)
            ).all()
            replies = db.scalars(
                select(InboundMessage).options(joinedload(InboundMessage.customer))
                .where(InboundMessage.id > self.last_reply_id).order_by(InboundMessage.id).limit(50)
            ).all()
            events = []
            for m in msgs:  # remembering each message's last status: nothing is announced twice
                if self.seen.get(m.id) != m.status:
                    self.seen[m.id] = m.status
                    events.append(_message_event(m))
                if m.updated_at > self.since:
                    self.since, self.tie_id = m.updated_at, m.id
                else:
                    self.tie_id = max(self.tie_id, m.id)
            if len(self.seen) > 5000:  # a page left open for days
                self.seen = dict(list(self.seen.items())[-1000:])
            for r in replies:
                events.append(_reply_event(r))
                self.last_reply_id = r.id
            for r in db.scalars(select(Receipt).options(joinedload(Receipt.customer))
                                .where(Receipt.id > self.last_receipt_id).order_by(Receipt.id).limit(50)):
                if (r.note or "").startswith("Paid by pay link"):  # money that came in by itself
                    events.append(_payment_event(r))
                self.last_receipt_id = r.id
            return events


def _sse(data: dict | None = None, comment: str | None = None) -> str:
    return f": {comment}\n\n" if comment else f"data: {json.dumps(data)}\n\n"


@router.get("/events/stream")
async def stream(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    watcher = await run_in_threadpool(Watcher.start, db)

    async def events():
        yield "retry: 3000\n\n"
        loop = asyncio.get_running_loop()
        end = loop.time() + STREAM_SECONDS
        while loop.time() < end:
            if await request.is_disconnected():
                return
            batch = await run_in_threadpool(watcher.changes)
            for event in batch:
                yield _sse(event)
            if not batch:
                yield _sse(comment="ok")  # keeps proxies from closing a quiet connection
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
