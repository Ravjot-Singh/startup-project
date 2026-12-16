"""Customers and bills typed in by hand, for when there is no Busy file (or the customer isn't in Busy yet).

Hand-entered bills are saved with source_ref = "manual". A full Busy upload marks bills that are missing from
its list as paid, but leaves these alone: they were never in Busy. If a later Busy upload has the same bill
(same number and financial year), it simply updates it.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import bills, storage
from app.importers.outstanding import normalize_phone
from app.models import MANUAL_BILL, Customer, Invoice, Payment, StoredFile, fiscal_year_of

MAX_AMOUNT = Decimal("10000000")  # Rs. 1 crore: anything bigger is surely a typo


class EntryError(ValueError):
    pass


def new_customer(db: Session, name: str, shop_name: str = "", phone: str = "", area: str = "", salesman: str = "",
                 credit_days: int = 15) -> Customer:
    name, shop_name = name.strip(), shop_name.strip()
    if not name:
        raise EntryError("Enter the customer's name.")
    if len(name) > 200 or len(shop_name) > 200:
        raise EntryError("Keep the name under 200 letters.")
    if db.scalar(select(Customer).where(func.lower(Customer.name) == name.lower())):
        raise EntryError(f"There is already a customer called {name}.")
    normalized = None
    if phone.strip():
        normalized = normalize_phone(phone)
        if not normalized:
            raise EntryError("That doesn't look like a mobile number.")
    if not 0 <= credit_days <= 365:
        raise EntryError("Credit days must be between 0 and 365.")
    c = Customer(name=name, shop_name=shop_name or None, phone=normalized, area=area.strip() or None,
                 salesman=salesman.strip() or None, credit_days=credit_days)
    db.add(c)
    db.commit()
    return c


def add_bill(db: Session, customer: Customer, invoice_no: str, invoice_date: date, due_date: date, amount: Decimal | None,
             pdf: tuple[str, bytes] | None = None) -> Invoice:
    invoice_no = invoice_no.strip()
    if not invoice_no:
        raise EntryError("Enter the bill number.")
    if len(invoice_no) > 50:
        raise EntryError("Keep the bill number under 50 letters.")
    if amount is None or amount <= 0:
        raise EntryError("Enter the bill amount.")
    if amount > MAX_AMOUNT:
        raise EntryError("That amount looks too big. Check it.")
    if due_date < invoice_date:
        raise EntryError("The due date can't be before the bill date.")
    fy = fiscal_year_of(invoice_date)
    if db.scalar(select(Invoice).where(Invoice.invoice_no == invoice_no, Invoice.fiscal_year == fy)):
        raise EntryError(f"Bill {invoice_no} already exists for {fy}.")
    stored = None
    if pdf is not None:
        filename, data = pdf
        if not data.startswith(b"%PDF"):
            raise EntryError("The bill file must be a PDF.")
        try:
            stored = storage.save(db, bills.BILL_PDF, filename or f"Bill-{invoice_no}.pdf", bills.PDF_MIME, data)
        except storage.StorageError as e:
            raise EntryError(str(e)) from e
    inv = Invoice(customer=customer, invoice_no=invoice_no, fiscal_year=fy, invoice_date=invoice_date, due_date=due_date,
                  amount=amount, source_ref=MANUAL_BILL, bill_file_id=stored.id if stored else None)
    if customer.is_lead:
        customer.is_lead = False  # a bill makes a lead a customer, as a Busy upload would
    db.add(inv)
    db.commit()
    return inv


def can_remove(db: Session, inv: Invoice) -> bool:
    """Only a hand-entered bill with no payments against it can be removed."""
    return inv.source_ref == MANUAL_BILL and not db.scalar(select(Payment.id).where(Payment.invoice_id == inv.id).limit(1))


def remove_bill(db: Session, inv: Invoice) -> None:
    if not can_remove(db, inv):
        raise EntryError("Only a bill you added by hand, with no payments, can be removed.")
    from app.models import Message, ReminderStep

    for m in db.scalars(select(Message).where(Message.invoice_id == inv.id)):
        m.invoice_id = None  # keep the message history; it just no longer points at the bill
    for step in db.scalars(select(ReminderStep).where(ReminderStep.invoice_id == inv.id)):
        db.delete(step)
    file_id = inv.bill_file_id
    db.delete(inv)
    db.flush()
    if file_id and (f := db.get(StoredFile, file_id)) is not None:
        db.delete(f)
    db.commit()
