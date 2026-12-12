from typing import Protocol

from sqlalchemy.orm import Session

from app.models import Customer
from app.whatsapp.provider import MediaFile, SendResult


class Channel(Protocol):
    name: str

    def unavailable_reason(self, db: Session | None, customer: Customer) -> str | None:
        """Why this channel can't message this customer right now (None = it can). Shown to the owner."""
        ...

    def send(self, customer: Customer, template_name: str, params: list[str], text: str,
             media: MediaFile | None = None) -> SendResult:
        """Send it. Must never raise: problems come back as SendResult(ok=False, error=...)."""
        ...
