"""Meta's WhatsApp Cloud API as a channel: the same approved-template sending as before."""

from sqlalchemy.orm import Session

from app.models import Customer
from app.whatsapp.provider import MediaFile, SendResult, WhatsAppProvider


class MetaChannel:
    name = "meta"

    def __init__(self, provider: WhatsAppProvider):
        self.provider = provider

    def unavailable_reason(self, db: Session | None, customer: Customer) -> str | None:
        return None if customer.phone else "no phone number"

    def send(self, customer: Customer, template_name: str, params: list[str], text: str,
             media: MediaFile | None = None) -> SendResult:
        return self.provider.send_template(customer.phone, template_name, params, media=media)
