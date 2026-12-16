"""The business's own details: name, UPI ID, phone and address.

Set on Settings -> Your business (stored with the other settings). Until saved there, the values from the
environment (BUSINESS_NAME, BUSINESS_UPI_ID) are used.

    business.details(db).name      # in code that has a database session
    business.of(customer).upi_id   # in code that only has a loaded object
    business.current().name        # in page templates (the copy last read from the database)
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote

from sqlalchemy.orm import Session, object_session

from app import config, settings

# name@bank, as UPI IDs (VPAs) are written: letters, digits, dot, dash and underscore before the @
UPI_ID_RE = re.compile(r"^[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.-]{1,63}$")


@dataclass(frozen=True)
class Business:
    name: str
    upi_id: str
    phone: str
    address: str


def _from_config() -> Business:
    return Business(config.BUSINESS_NAME, config.BUSINESS_UPI_ID, "", "")


_current: Business | None = None


def details(db: Session) -> Business:
    """The business details as saved (falling back to the environment), and remembers them for pages."""
    global _current
    _current = Business(
        name=settings.get(db, "business_name").strip() or config.BUSINESS_NAME,
        upi_id=settings.get(db, "business_upi_id").strip(),
        phone=settings.get(db, "business_phone").strip(),
        address=settings.get(db, "business_address").strip(),
    )
    return _current


def of(obj) -> Business:
    """Details for code that holds a loaded row (a customer, a bill) but no session of its own."""
    db = object_session(obj)
    return details(db) if db is not None else current()


def current() -> Business:
    """The details last read from the database (for page templates); the environment's before any read."""
    return _current or _from_config()


def reset() -> None:
    global _current
    _current = None


class BusinessError(ValueError):
    pass


def valid_upi_id(text: str) -> bool:
    return bool(UPI_ID_RE.match(text))


def save(db: Session, name: str, upi_id: str, phone: str, address: str) -> Business:
    name, upi_id, phone, address = name.strip(), upi_id.strip(), phone.strip(), address.strip()
    if not name:
        raise BusinessError("Enter your business name.")
    if len(name) > 80:
        raise BusinessError("Keep the business name under 80 letters.")
    if upi_id and not valid_upi_id(upi_id):
        raise BusinessError("That doesn't look like a UPI ID. It is written like yourname@okaxis or 9876543210@ybl.")
    if len(address) > 300:
        raise BusinessError("Keep the address under 300 letters.")
    for key, value in (("business_name", name), ("business_upi_id", upi_id), ("business_phone", phone),
                       ("business_address", address)):
        settings.set_value(db, key, value)
    return details(db)


def upi_uri(biz: Business, amount: Decimal, note: str) -> str:
    """upi://pay link that opens any UPI app with the payee, amount and note filled in ('' without a UPI ID)."""
    if not biz.upi_id:
        return ""
    return f"upi://pay?pa={quote(biz.upi_id)}&pn={quote(biz.name)}&am={amount:.2f}&cu=INR&tn={quote(note)}"
