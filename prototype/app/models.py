from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.clock import now as _now
from app.db import Base

# Invoice statuses
OPEN = "open"
PARTIAL = "partial"
PAID = "paid"
DISPUTED = "disputed"
UNPAID_STATUSES = (OPEN, PARTIAL)
OWING_STATUSES = (OPEN, PARTIAL, DISPUTED)  # bills that still count as money owed

# Receipt sources
MANUAL = "manual"    # typed into the app by the owner
IMPORT = "import"    # Busy showed more paid than the app knew about
MANUAL_BILL = "manual"  # Invoice.source_ref of a bill typed into the app (not from Busy)
OPENING = "opening"  # paid amount already in Busy when the app first saw the bill (not new money)


def fiscal_year_of(d: date) -> str:
    """Indian financial year (April-March): 2026-11-18 -> '2026-27', 2027-02-01 -> '2026-27'."""
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _invoice_fy(context) -> str:
    return fiscal_year_of(context.get_current_parameters()["invoice_date"])


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str | None] = mapped_column(String(50), unique=True)  # party code from billing software
    name: Mapped[str] = mapped_column(String(200))
    shop_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(20))  # E.164 without "+", e.g. 919876543210
    whatsapp_opt_in: Mapped[bool] = mapped_column(Boolean, default=True)
    # Gets catalogues, offers and the catalogue after full payment (marketing messages). On unless they said
    # STOP (or "stop offers") or the owner switched it off on their page.
    marketing_opt_in: Mapped[bool] = mapped_column(Boolean, default=True)
    marketing_consent_at: Mapped[datetime | None] = mapped_column(DateTime)
    marketing_consent_source: Mapped[str | None] = mapped_column(String(200))  # e.g. "told the owner in person"
    reminders_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    credit_days: Mapped[int] = mapped_column(Integer, default=15)
    salesman: Mapped[str | None] = mapped_column(String(100))
    area: Mapped[str | None] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # A lead is a prospect with no bills yet, added for promotions. They become a normal customer
    # automatically when a Busy upload has a bill for them.
    is_lead: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    tags: Mapped[str | None] = mapped_column(String(300))  # comma separated, lower case, e.g. "hotel,wholesale"
    # Which channel to message them on: auto (the Settings default), meta, waweb or telegram. See app/channels.
    channel: Mapped[str] = mapped_column(String(10), default="auto", server_default="auto")
    # Telegram: the chat the bot talks to, set when the customer opens their invite link and presses Start
    telegram_chat_id: Mapped[str | None] = mapped_column(String(32), index=True)
    telegram_link_code: Mapped[str | None] = mapped_column(String(32), unique=True)
    telegram_linked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When they first messaged the unofficial WhatsApp (demo) number. With "Only write to people who wrote
    # first" on in Settings, that number only writes to them, which makes it less likely to be banned.
    waweb_known_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Hour of the day (0-23) their automatic reminders go out from; None = the hour in Settings
    send_hour: Mapped[int | None] = mapped_column(Integer)

    invoices: Mapped[list["Invoice"]] = relationship(back_populates="customer")
    receipts: Mapped[list["Receipt"]] = relationship(back_populates="customer")

    @property
    def display_name(self) -> str:
        return self.shop_name or self.name

    @property
    def tag_list(self) -> list[str]:
        return [t for t in (self.tags or "").split(",") if t]


class Invoice(Base):
    __tablename__ = "invoices"
    # Busy restarts bill numbers every financial year, so a bill is identified by number + year.
    __table_args__ = (UniqueConstraint("invoice_no", "fiscal_year", name="uq_invoice_no_fy"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    invoice_no: Mapped[str] = mapped_column(String(50), index=True)
    fiscal_year: Mapped[str] = mapped_column(String(7), default=_invoice_fy)  # e.g. "2026-27"
    invoice_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # Total of the payments allocated to this bill (kept in step by app.payments).
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    # What Busy said was paid on the last upload. Lower than amount_paid = Busy not updated yet.
    busy_paid: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(20), default=OPEN, index=True)
    source_ref: Mapped[str | None] = mapped_column(String(100))  # import batch / sync id
    # The bill PDF exported from Busy, if the owner uploaded it (otherwise a summary PDF is generated)
    bill_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"))

    customer: Mapped[Customer] = relationship(back_populates="invoices")
    payments: Mapped[list["Payment"]] = relationship(back_populates="invoice")

    @property
    def balance(self) -> Decimal:
        return Decimal(self.amount) - Decimal(self.amount_paid or 0)

    @property
    def busy_behind(self) -> bool:
        """Payments were recorded here that Busy doesn't show yet."""
        return self.busy_paid is not None and Decimal(self.busy_paid) < Decimal(self.amount_paid or 0)

    def days_overdue(self, today: date) -> int:
        return (today - self.due_date).days

    def refresh_status(self) -> None:
        if self.status == DISPUTED and self.balance > 0:
            return
        if self.balance <= 0:
            self.status = PAID
        elif self.amount_paid and self.amount_paid > 0:
            self.status = PARTIAL
        else:
            self.status = OPEN


class Receipt(Base):
    """Money received from a customer. It is split across bills by Payment rows; anything not
    split yet is the customer's credit (see app.payments.customer_credit)."""

    __tablename__ = "receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    received_on: Mapped[date] = mapped_column(Date, index=True)
    mode: Mapped[str] = mapped_column(String(20), default="cash")  # cash / upi / cheque / bank / busy
    note: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20), default=MANUAL)  # manual / import / opening
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    customer: Mapped[Customer] = relationship(back_populates="receipts")
    payments: Mapped[list["Payment"]] = relationship(back_populates="receipt", cascade="all, delete-orphan")

    @property
    def allocated(self) -> Decimal:
        return sum((Decimal(p.amount) for p in self.payments), Decimal(0))

    @property
    def unallocated(self) -> Decimal:
        return Decimal(self.amount) - self.allocated


class Payment(Base):
    """The part of a receipt that pays one bill."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("receipts.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    receipt: Mapped[Receipt] = relationship(back_populates="payments")
    invoice: Mapped[Invoice] = relationship(back_populates="payments")


class CustomerEvent(Base):
    """Things that happened to a customer that later steps act on, e.g. 'fully_paid' -> thank-you message."""

    __tablename__ = "customer_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # e.g. the payment that cleared the dues
    # The Busy upload that caused it, so undoing that upload's "marked paid" can take it back
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)

    customer: Mapped[Customer] = relationship()


# What a schedule step counts its days from (Settings -> Reminder schedule picks which list is used)
BASIS_BILL = "bill"  # days after the bill date
BASIS_DUE = "due"    # days from the due date (negative = before)
BASES = (BASIS_BILL, BASIS_DUE)


class ReminderRule(Base):
    """A step of the reminder schedule: remind when a bill is offset_days from its bill date or its due date
    (basis), and again every repeat_days after that until it is paid when repeat_days is set. If a day is
    missed, the step still goes out within GRACE_DAYS."""

    __tablename__ = "reminder_rules"
    __table_args__ = (UniqueConstraint("customer_id", "basis", "offset_days", name="uq_rule_customer_offset"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # None: a step of the schedule in Settings, for everyone. Set: a step of that customer's own schedule,
    # used instead of the one in Settings (a customer with any steps of their own uses only those).
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    offset_days: Mapped[int] = mapped_column(Integer)
    basis: Mapped[str] = mapped_column(String(4), default=BASIS_DUE, server_default=BASIS_DUE)
    repeat_days: Mapped[int | None] = mapped_column(Integer)  # None: once; N: then every N days until paid
    template_name: Mapped[str] = mapped_column(String(100))  # Meta-approved template name (the tone)
    notify_salesman: Mapped[bool] = mapped_column(Boolean, default=False)
    escalate_to_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


# Message kinds
KIND_REMINDER = "reminder"  # automatic, from the schedule
KIND_ONE_OFF = "one_off"    # the owner asked for a reminder on a date and time
KIND_MANUAL = "manual"      # the owner pressed "Send reminder now"
KIND_BILL = "bill"          # a bill PDF (new bill, or the owner pressed "Send bill")
KIND_THANKS = "thanks"      # thank-you once a customer has paid everything
KIND_REORDER = "reorder"    # invitation to order again, with the catalogue (marketing)
KIND_PROMO = "promo"        # part of a promotion (campaign) to many customers or leads (marketing)
KIND_RECEIPT = "receipt"    # "we received your payment": sent when the owner ticks it while recording a payment

# Message statuses
QUEUED = "queued"        # waiting to go out (scheduled_for may be later), or waiting to retry
MSG_SENDING = "sending"  # handed to the unofficial WhatsApp sender, which paces messages; confirmed later
SENT_STATUSES = ("sent", "delivered", "read", "dryrun")
FAILED = "failed"        # gave up after the last retry
SKIPPED = "skipped"      # not sent: no number, opted out, paused customer...
CANCELLED = "cancelled"  # nothing owed any more, or the owner cancelled it


class Message(Base):
    """Every message the app sends or will send, on any channel (the outbox)."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default=KIND_REMINDER, index=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("reminder_rules.id"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))  # for bill messages
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id"), index=True)  # for promotion messages
    template_name: Mapped[str | None] = mapped_column(String(100))
    run_date: Mapped[date] = mapped_column(Date, index=True)  # the day it is for
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime, index=True)  # not before this time
    invoice_nos: Mapped[str] = mapped_column(Text, default="")  # bills mentioned, comma separated
    amount_due: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    message_preview: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str | None] = mapped_column(String(200))  # the owner's note on a one-off reminder
    is_promise: Mapped[bool] = mapped_column(Boolean, default=False)  # customer promised to pay by this date
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    provider_msg_id: Mapped[str | None] = mapped_column(String(200), index=True)
    status: Mapped[str] = mapped_column(String(20), default=QUEUED, index=True)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Stops duplicates, e.g. "auto:<customer>:<date>" = at most one automatic reminder a day
    idempotency_key: Mapped[str | None] = mapped_column(String(100), unique=True)
    # The channel that sent it: meta, waweb, telegram or dryrun (empty while waiting)
    channel: Mapped[str | None] = mapped_column(String(10))
    # The owner's changes to one message before it goes out (None = automatic): the channel to try first,
    # the amount to ask for ({{3}} and the UPI link) and the date it quotes ({{6}})
    channel_choice: Mapped[str | None] = mapped_column(String(10))
    amount_override: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    date_override: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    # Changes whenever the row changes; the live view on the dashboard follows this
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now, onupdate=_now, index=True)

    customer: Mapped[Customer] = relationship()
    rule: Mapped[ReminderRule | None] = relationship()
    invoice: Mapped[Invoice | None] = relationship()
    campaign: Mapped["Campaign | None"] = relationship(back_populates="messages")

    @property
    def is_sent(self) -> bool:
        return self.status in SENT_STATUSES


class ReminderStep(Base):
    """Which schedule step each bill has already been reminded for: each step goes out once per bill, and a
    repeating step once per repeat (occurrence 0 is the first day, 1 the next repeat, ...)."""

    __tablename__ = "reminder_steps"
    __table_args__ = (UniqueConstraint("invoice_id", "rule_id", "occurrence", name="uq_step_once"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    rule_id: Mapped[int] = mapped_column(ForeignKey("reminder_rules.id"), index=True)
    occurrence: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class InboundMessage(Base):
    """Replies customers send back on WhatsApp or Telegram (e.g. 'paid', 'call me')."""

    __tablename__ = "inbound_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    phone: Mapped[str] = mapped_column(String(20))  # 91XXXXXXXXXX, or "tg:<chat id>" for an unknown Telegram user
    text: Mapped[str] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(String(10), default="meta", server_default="meta")
    received_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    handled: Mapped[bool] = mapped_column(Boolean, default=False)

    customer: Mapped[Customer | None] = relationship()


# ImportBatch.paid_state: what a full outstanding upload did with unpaid bills missing from its file
PAID_AUTO = "auto"            # few enough, and every row read: marked paid straight away
PAID_HELD = "held"            # waiting for the owner to check the list and confirm
PAID_CONFIRMED = "confirmed"  # the owner confirmed: marked paid
PAID_UNDONE = "undone"        # marked paid, then the owner undid it
BATCH_BILLS, BATCH_CUSTOMERS = "bills", "customers"


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default=BATCH_BILLS, server_default=BATCH_BILLS)
    file_name: Mapped[str] = mapped_column(String(255))
    rows_ok: Mapped[int] = mapped_column(Integer, default=0)
    rows_failed: Mapped[int] = mapped_column(Integer, default=0)
    marked_paid: Mapped[int] = mapped_column(Integer, default=0)
    paid_state: Mapped[str | None] = mapped_column(String(10))  # None: not a full list, or nothing missing
    held_paid: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # bills waiting in a "held" check
    errors: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class AppSetting(Base):
    """Owner-editable settings (send time, window, pause...). Read through app.settings, not directly."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class StoredFile(Base):
    """A file kept in the database (bill PDFs from Busy, later catalogues and photos).

    The free host wipes its disk on every restart, so files live here; read and write them through
    app.storage, which can later be pointed at cloud storage without touching the rest of the app.
    """

    __tablename__ = "stored_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)  # e.g. "bill_pdf"
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Product(Base):
    """From the old Products page (catalogues are now uploaded PDFs). Not used by the app any more; the
    table is kept so nothing already saved in it is deleted."""

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(100), index=True)
    unit: Mapped[str | None] = mapped_column(String(100))  # e.g. "1 kg pack", "box of 24"
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    photo_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


# Campaign statuses
DRAFT = "draft"
SCHEDULED = "scheduled"  # messages queued for a later time
SENDING = "sending"      # messages queued, going out in batches
DONE = "done"
CAMPAIGN_CANCELLED = "cancelled"

# What a promotion sends
CONTENT_CATALOGUE = "catalogue"  # a catalogue PDF (template catalogue_promo)
CONTENT_OFFER = "offer"          # a photo with an offer line (template offer_image)


class Campaign(Base):
    """A promotion: one message to many customers and/or leads who agreed to offers."""

    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(String(20), default=CONTENT_CATALOGUE)
    message_line: Mapped[str] = mapped_column(String(300), default="")  # {{3}} in the template
    catalogue_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"))
    image_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"))
    # Audience
    audience: Mapped[str] = mapped_column(String(20), default="customers")  # customers / leads / everyone
    area: Mapped[str | None] = mapped_column(String(100))
    salesman: Mapped[str | None] = mapped_column(String(100))
    tag: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default=DRAFT, index=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime)
    queued_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    messages: Mapped[list[Message]] = relationship(back_populates="campaign")


# Pay link providers and states (Razorpay's own state names, so they can be stored as they come)
PAYLINK_RAZORPAY = "razorpay"  # a Razorpay Payment Link (test mode only): payments are recorded on their own
PAYLINK_UPI = "upi"            # the app's own /pay/<token> page: QR and "open UPI app" to the business's UPI ID
LINK_CREATED, LINK_PARTIAL, LINK_PAID, LINK_EXPIRED, LINK_CANCELLED = "created", "partially_paid", "paid", "expired", "cancelled"
LINK_OPEN_STATES = (LINK_CREATED, LINK_PARTIAL)


class PayLink(Base):
    """A link a customer taps to pay, put into a message as its "Pay via UPI" part."""

    __tablename__ = "pay_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))  # the message it was first sent in
    provider: Mapped[str] = mapped_column(String(10))
    external_id: Mapped[str | None] = mapped_column(String(40), unique=True)  # Razorpay's plink_...
    token: Mapped[str] = mapped_column(String(32), unique=True)  # /pay/<token>, and the link's reference_id
    url: Mapped[str] = mapped_column(String(300))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    note: Mapped[str] = mapped_column(String(100), default="")
    status: Mapped[str] = mapped_column(String(20), default=LINK_CREATED, index=True)
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))      # what Razorpay says
    amount_recorded: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))  # what we have recorded
    payment_ids: Mapped[str] = mapped_column(String(500), default="")  # Razorpay pay_... ids recorded, comma separated
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)

    customer: Mapped[Customer] = relationship()


class WawebState(Base):
    """The unofficial WhatsApp sender's login and counters, kept here so they survive restarts online.

    The sender (prototype/waweb) encrypts every value before handing it over, and names each row by a keyed
    hash, so neither the keys nor whose chats they belong to can be read from the database.
    """

    __tablename__ = "waweb_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
