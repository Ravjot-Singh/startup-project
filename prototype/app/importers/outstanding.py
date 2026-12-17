"""Import reports exported from the billing software (built for Busy and Marg; works with any CSV/Excel).

Two imports:
  * Outstanding report  -> invoices   ("Bill-wise Outstanding" / "Receivables" / "Party-wise Outstanding")
  * Customer list       -> customers  (party / account master with mobile numbers, area, credit days)

Busy and Marg reports differ in their column names and layout, so:
  * column headers are matched against COLUMN_ALIASES (add one here if a report uses a new header);
  * title lines above the table ("ABC Frozen Foods", "Outstanding as on ...") are skipped;
  * "grouped" reports, where the party name is a heading row with its bills listed below it
    (or appears only on the party's first bill), are handled by carrying the party name down;
  * total / sub-total rows are ignored;
  * amounts like "12,500.00 Dr" are read; a "Cr" balance means the party has paid in advance.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import clock
from app.limits import MAX_COLS, MAX_ROWS
from app.models import (
    BATCH_BILLS,
    BATCH_CUSTOMERS,
    CANCELLED,
    IMPORT,
    MANUAL_BILL,
    PAID,
    PAID_AUTO,
    PAID_CONFIRMED,
    PAID_HELD,
    PAID_UNDONE,
    QUEUED,
    UNPAID_STATUSES,
    Customer,
    CustomerEvent,
    ImportBatch,
    Invoice,
    Message,
    Receipt,
    fiscal_year_of,
)
from app.payments import FULLY_PAID, MAX_MONEY, apply_busy_paid, outstanding, record_fully_paid
from app.reminders.engine import queue_new_bills

COLUMN_ALIASES: dict[str, list[str]] = {
    "invoice_no": [
        "bill no", "bill number", "invoice no", "invoice number", "inv no", "vch no", "vchbill no",
        "voucher no", "voucher number", "ref no", "bill ref", "reference no", "bill", "invoice",
    ],
    "customer_name": [
        "party name", "party", "customer name", "customer", "account name", "account", "ledger name",
        "ledger", "party ac", "name", "particulars",
    ],
    "customer_code": ["party code", "customer code", "account code", "ac code", "alias", "code"],
    "invoice_date": ["bill date", "invoice date", "inv date", "vch date", "voucher date", "date", "dated"],
    "due_date": ["due date", "due dt", "due on", "due"],
    "amount": [
        "bill amount", "bill amt", "invoice amount", "inv amt", "bill value", "original amount",
        "amount", "amt", "net amount", "total amount", "grand total",
    ],
    "received": ["received", "rcvd amt", "received amt", "received amount", "paid", "paid amt", "adjusted", "adj amt"],
    "balance": [
        "pending amount", "pending amt", "pending", "balance", "balance amt", "bal amt", "balance amount",
        "outstanding", "outstanding amt", "due amount", "due amt", "balance due", "net balance", "closing balance",
    ],
    "phone": [
        "mobile", "mobile no", "mobile number", "mob no", "mob", "whatsapp", "whatsapp no",
        "phone", "phone no", "phone 1", "contact", "contact no",
    ],
    "area": ["area", "route", "beat", "city", "station", "town"],
    "salesman": ["salesman", "sales man", "salesperson", "sales person", "agent", "broker", "mr"],
    "credit_days": ["credit days", "cr days", "credit period", "due days"],
}

OUTSTANDING_REQUIRED = ("invoice_no", "invoice_date")
CUSTOMER_REQUIRED = ("customer_name",)
TOTAL_LABELS = ("total", "sub total", "subtotal", "grand total", "party total", "net total")

DATE_FORMATS = (
    "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d/%b/%Y",
    "%d-%m-%y", "%d/%m/%y", "%d.%m.%y", "%d-%b-%y", "%d %b %y",
)


class ImportError_(ValueError):
    pass


@dataclass
class ImportResult:
    batch: ImportBatch
    column_map: dict[str, str]
    errors: list[str] = field(default_factory=list)
    # Bills where payments recorded in the app are not in Busy yet (Busy shows less paid).
    busy_behind: list[str] = field(default_factory=list)
    # Bill PDFs queued to go to customers on WhatsApp (new, recent bills)
    bills_queued: int = 0
    # Customers whose mobile in the file differs from the one in the app: (name, in the file, in the app)
    phone_conflicts: list[tuple[str, str, str]] = field(default_factory=list)


# ---------- parsing helpers ----------

def _norm(header) -> str:
    text = re.sub(r"[^a-z0-9 ]", "", str(header or "").lower())
    return " ".join(text.split())


def clean_name(value) -> str:
    return " ".join(str(value or "").split())


def detect_columns(headers: list) -> dict[str, str]:
    """Return {field: original_header}, matching normalised headers exactly against COLUMN_ALIASES."""
    normed: dict[str, str] = {}
    for h in headers:
        n = _norm(h)
        if n and n not in normed:
            normed[n] = h
    result: dict[str, str] = {}
    used: set[str] = set()
    for fld, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            h = normed.get(alias)
            if h is not None and h not in used:
                result[fld] = h
                used.add(h)
                break
    return result


def parse_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:40]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ImportError_(f"unrecognised date '{text}'")


def parse_amount(value) -> Decimal | None:
    """'12,500.00 Dr' -> 12500.00 ; '500 Cr' -> -500.00 (credit / advance)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > MAX_MONEY:
            raise ImportError_(f"unrecognised amount '{value}'")
        return number.quantize(Decimal("0.01"))
    text = str(value).strip()
    sign = -1 if re.search(r"(?i)cr\.?$", text) else 1
    text = re.sub(r"(?i)(rs\.?|inr|₹|,|\s|dr\.?$|cr\.?$)", "", text)
    if text.startswith("(") and text.endswith(")"):
        text, sign = text[1:-1], -sign
    if text in ("", "-"):
        return None
    try:
        number = sign * Decimal(text)
    except InvalidOperation:
        raise ImportError_(f"unrecognised amount '{str(value)[:40]}'") from None
    if not number.is_finite() or abs(number) > MAX_MONEY:
        raise ImportError_(f"unrecognised amount '{str(value)[:40]}'")
    return number.quantize(Decimal("0.01"))


def normalize_phone(value) -> str | None:
    """Return 91XXXXXXXXXX, or None. If a cell holds several numbers, the first mobile number wins."""
    if value is None or value == "":
        return None
    if isinstance(value, float):
        value = int(value)
    for part in re.split(r"[,/;]|\s{2,}", str(value)):
        digits = re.sub(r"\D", "", part)
        if len(digits) == 10 and digits[0] in "6789":
            return "91" + digits
        if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
            return "91" + digits[1:]
        if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            return digits
    return None


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


# ---------- file reading ----------

def _raw_rows(filename: str, content: bytes) -> list[list]:
    """The first sheet's rows, at most MAX_ROWS of MAX_COLS cells (a file can claim a million rows)."""
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            rows = []
            for r in wb.active.iter_rows(values_only=True, max_col=MAX_COLS):
                if len(rows) >= MAX_ROWS:
                    raise ImportError_(f"This file has more than {MAX_ROWS:,} rows. Export a shorter report.")
                rows.append(list(r))
            return rows
        except ImportError_:
            raise
        except Exception:  # noqa: BLE001 - not a real Excel file (renamed, damaged)
            raise ImportError_("Could not read this Excel file. Open it in Excel, save it again as .xlsx or CSV, "
                               "and upload that.") from None
    if name.endswith(".xls"):
        import xlrd

        try:
            book = xlrd.open_workbook(file_contents=content)
        except Exception:
            raise ImportError_(
                "Could not read this .xls file. Open it in Excel and use Save As -> Excel Workbook (.xlsx) or CSV, "
                "then upload that."
            )
        sheet = book.sheet_by_index(0)
        if sheet.nrows > MAX_ROWS:
            raise ImportError_(f"This file has more than {MAX_ROWS:,} rows. Export a shorter report.")
        rows = []
        for r in range(sheet.nrows):
            row = []
            for c in range(min(sheet.ncols, MAX_COLS)):
                cell = sheet.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                else:
                    row.append(cell.value)
            rows.append(row)
        return rows
    text = content.decode("utf-8-sig", errors="replace")
    rows = []
    try:
        for r in csv.reader(io.StringIO(text)):
            if len(rows) >= MAX_ROWS:
                raise ImportError_(f"This file has more than {MAX_ROWS:,} rows. Export a shorter report.")
            rows.append(r[:MAX_COLS])
    except csv.Error as e:
        raise ImportError_(f"Could not read this CSV file ({e}). Export it again from Busy or Excel.") from None
    return rows


def read_table(filename: str, content: bytes, required: tuple[str, ...]) -> tuple[list[str], list[dict], dict[str, str], int]:
    """Find the header row (skipping report titles) and return (headers, rows, column_map, header_line_no)."""
    raw = _raw_rows(filename, content)
    best_idx, best_map = 0, {}
    for i, row in enumerate(raw[:30]):
        cmap = detect_columns(row)
        if all(f in cmap for f in required) and len(cmap) > len(best_map):
            best_idx, best_map = i, cmap
    if not best_map:
        first = next((r for r in raw if any(_cell_text(c) for c in r)), [])
        raise ImportError_(
            f"Could not find the column(s) {', '.join(required)} in this file "
            f"(first row: {[_cell_text(c) for c in first if _cell_text(c)]}). "
            "Check that you exported the right report, or add the header to COLUMN_ALIASES."
        )
    # blank or repeated headers get their own names, so no column hides another
    headers, seen = [], set()
    for i, h in enumerate(raw[best_idx]):
        key = h if _cell_text(h) else f"column {i + 1}"
        while key in seen:
            key = f"{key} (2)"
        seen.add(key)
        headers.append(key)
    rows = []
    for r in raw[best_idx + 1 :]:
        if any(_cell_text(c) for c in r):
            rows.append(dict(zip(headers, r)))
        else:
            rows.append(None)  # keep blank rows so reported line numbers match the file
    return headers, rows, best_map, best_idx + 1


def _getter(cmap: dict[str, str]):
    def get(row: dict, fld: str):
        col = cmap.get(fld)
        v = row.get(col) if col is not None else None
        return v.strip() if isinstance(v, str) else v

    return get


def _is_total_label(text: str) -> bool:
    n = _norm(text)
    return any(n == t or n.startswith(t + " ") for t in TOTAL_LABELS)


# ---------- customers ----------

def _find_customer(db: Session, code: str | None, name: str) -> Customer | None:
    if code:
        c = db.scalar(select(Customer).where(Customer.code == code))
        if c:
            return c
    return db.scalar(select(Customer).where(func.lower(Customer.name) == name.lower()))


def _apply_customer_fields(customer: Customer, row: dict, get, phone_conflicts: list | None = None) -> None:
    phone = normalize_phone(get(row, "phone"))
    if phone and not customer.phone:
        customer.phone = phone
    elif phone and phone != customer.phone and phone_conflicts is not None:
        # The owner may have corrected it in the app: never send reminders to the old number again
        conflict = (customer.display_name, phone, customer.phone)
        if conflict not in phone_conflicts:
            phone_conflicts.append(conflict)
    for fld in ("area", "salesman"):
        v = _cell_text(get(row, fld))
        if v:
            setattr(customer, fld, v)
    days = _cell_text(get(row, "credit_days"))
    if days.isdigit() and int(days) <= 365:
        customer.credit_days = int(days)


def import_customers(db: Session, filename: str, content: bytes) -> ImportResult:
    """Party / account master export: fills in mobile numbers, area, salesman, credit days."""
    _, rows, cmap, header_line = read_table(filename, content, CUSTOMER_REQUIRED)
    get = _getter(cmap)
    batch = ImportBatch(file_name=f"[customers] {filename}"[:255], kind=BATCH_CUSTOMERS)
    db.add(batch)
    db.flush()
    errors: list[str] = []
    conflicts: list[tuple[str, str, str]] = []
    for line_no, row in enumerate(rows, start=header_line + 1):
        if row is None:
            continue
        name = clean_name(get(row, "customer_name"))
        if not name or _is_total_label(name):
            continue
        code = _cell_text(get(row, "customer_code")) or None
        if len(name) > 200 or len(code or "") > 50:
            errors.append(f"Row {line_no}: the name or code is too long (200 and 50 letters at most)")
            continue
        try:
            with db.begin_nested():
                customer = _find_customer(db, code, name)
                if customer is None:
                    customer = Customer(name=name, code=code)
                    db.add(customer)
                elif code and not customer.code:
                    customer.code = code
                _apply_customer_fields(customer, row, get, conflicts)
                db.flush()
        except SQLAlchemyError as e:  # e.g. a code another customer already has
            errors.append(f"Row {line_no}: {name}: couldn't be saved ({type(e).__name__})")
            continue
        if get(row, "phone") not in (None, "") and not normalize_phone(get(row, "phone")):
            errors.append(f"Row {line_no}: {name}: '{_cell_text(get(row, 'phone'))[:40]}' is not a valid mobile number")
        batch.rows_ok += 1
    batch.rows_failed = len(errors)
    batch.errors = "\n".join(errors) if errors else None
    db.commit()
    return ImportResult(batch=batch, column_map=cmap, errors=errors, phone_conflicts=conflicts)


# ---------- outstanding bills ----------

def import_outstanding(
    db: Session,
    filename: str,
    content: bytes,
    full_outstanding_report: bool = True,
    today: date | None = None,
) -> ImportResult:
    """Upsert invoices from an outstanding report.

    Bills are matched on bill number + financial year (Busy restarts numbering every April).
    Paid amounts go through app.payments.apply_busy_paid, so a payment recorded in the app is
    never lowered by an upload that doesn't have it yet.

    If full_outstanding_report is True, the file is treated as the complete list of unpaid bills: unpaid
    bills from Busy that are NOT in the file are marked paid. Because that can't be taken back by another
    upload, it happens straight away only when every row was read and few bills are affected; otherwise
    the batch waits ("held") for the owner to check the list and confirm (confirm_missing_paid). Either
    way it can be undone (undo_missing_paid) while it is the latest upload.

    A bill number that belongs to a different customer in the app is not moved: that row is an error.
    A mobile number is only filled in when the app has none (a different one is listed, not copied).
    """
    today = today or clock.today()
    _, rows, cmap, header_line = read_table(filename, content, OUTSTANDING_REQUIRED)
    if "amount" not in cmap and "balance" not in cmap:
        raise ImportError_("Could not find a bill amount or pending/balance column in this file.")
    get = _getter(cmap)

    batch = ImportBatch(file_name=filename[:255], kind=BATCH_BILLS)
    db.add(batch)
    db.flush()
    errors: list[str] = []
    conflicts: list[tuple[str, str, str]] = []
    behind: list[str] = []
    open_before = len(_busy_unpaid(db))
    new_bills: list[Invoice] = []
    before = outstanding(db)  # to spot customers who become fully paid with this upload
    current_party: str | None = None

    for line_no, row in enumerate(rows, start=header_line + 1):
        if row is None:
            continue
        invoice_no = _cell_text(get(row, "invoice_no"))
        name = clean_name(get(row, "customer_name"))
        texts = [_cell_text(v) for v in row.values() if _cell_text(v)]

        has_amount = any(get(row, f) not in (None, "") for f in ("amount", "balance", "received"))
        if not has_amount and (not invoice_no or get(row, "invoice_date") in (None, "")):
            # A party heading. Its name may sit in any column (Busy puts it under "Date", others under "Bill No").
            first = name or clean_name(texts[0] if texts else "")
            if first and not _is_total_label(first) and not _norm(first).startswith("opening"):
                current_party = first
            continue
        if not invoice_no or _is_total_label(invoice_no):
            # Total lines, and "Opening" / "On Account" lines without a bill number, are skipped.
            continue
        if name:
            current_party = name  # party column filled only on a party's first bill
        name = name or current_party

        try:
            if not name:
                raise ImportError_("no party name for this bill")
            if len(invoice_no) > 50 or len(name) > 200:
                raise ImportError_("the bill number or party name is too long (50 and 200 letters at most)")
            code = _cell_text(get(row, "customer_code")) or None
            inv_date = parse_date(get(row, "invoice_date"))
            amount = parse_amount(get(row, "amount"))
            balance = parse_amount(get(row, "balance"))
            received = parse_amount(get(row, "received"))
            if amount is None:
                amount = balance if balance is not None else None
            if inv_date is None or amount is None:
                raise ImportError_("missing bill date or amount")
            if amount < 0:
                continue  # credit note / receipt line, not a bill

            with db.begin_nested():
                customer = _find_customer(db, code, name)
                if customer is None:
                    customer = Customer(name=name, code=code)
                    db.add(customer)
                customer.is_lead = False  # a lead with a bill is now a customer
                _apply_customer_fields(customer, row, get, conflicts)
                db.flush()

                due = parse_date(get(row, "due_date")) or inv_date + timedelta(days=customer.credit_days or 0)
                fy = fiscal_year_of(inv_date)
                inv = db.scalar(select(Invoice).where(Invoice.invoice_no == invoice_no, Invoice.fiscal_year == fy))
                first_seen = inv is None
                if not first_seen and inv.customer_id != customer.id:
                    # Never move a bill (its payments, its PDF) to another customer because of a file
                    other = db.get(Customer, inv.customer_id)
                    raise ImportError_(
                        f"bill {invoice_no} is {other.display_name}'s in the app, but {name}'s in this file, so it was "
                        "left as it is. If the party was renamed in Busy, rename the customer in the app to match.")
                if first_seen:
                    inv = Invoice(invoice_no=invoice_no, fiscal_year=fy, customer=customer, amount_paid=Decimal("0"))
                    db.add(inv)
                inv.customer = customer
                inv.invoice_date = inv_date
                inv.due_date = due
                inv.amount = amount
                inv.source_ref = f"import:{batch.id}"
                db.flush()
                busy_paid = None
                if balance is not None:  # negative ("Cr") balance = advance: treat the bill as fully paid
                    busy_paid = amount - balance
                elif received is not None:
                    busy_paid = received
                if busy_paid is not None:
                    apply_busy_paid(db, inv, busy_paid, batch, today, first_seen)
                else:
                    inv.refresh_status()
                if inv.busy_behind:
                    behind.append(invoice_no)
                if first_seen:
                    new_bills.append(inv)
            batch.rows_ok += 1
        except (ImportError_, ValueError) as e:
            batch.rows_failed += 1
            errors.append(f"Row {line_no}: {e}")
        except SQLAlchemyError as e:  # the savepoint was rolled back: only this row is lost
            batch.rows_failed += 1
            errors.append(f"Row {line_no}: couldn't be saved ({type(e).__name__})")

    if full_outstanding_report and batch.rows_ok > 0:
        db.flush()
        missing = missing_bills(db, batch)
        if missing and (batch.rows_failed or needs_check(len(missing), open_before)):
            batch.paid_state, batch.held_paid = PAID_HELD, len(missing)  # the owner checks the list first
        elif missing:
            _mark_paid(db, batch, missing, today)
            batch.paid_state = PAID_AUTO

    db.flush()
    record_fully_paid(db, before, before.keys(), _paid_in_batch(db, batch), batch_id=batch.id)

    batch.errors = "\n".join(errors) if errors else None
    db.commit()
    if new_bills:  # a new order: a pending "time to reorder" invite is no longer needed
        from app.reminders.followups import cancel_reorders

        cancel_reorders(db, {inv.customer_id for inv in new_bills})
    queued = queue_new_bills(db, new_bills, datetime.combine(today, clock.now().time()))
    return ImportResult(batch=batch, column_map=cmap, errors=errors, busy_behind=behind, bills_queued=len(queued),
                        phone_conflicts=conflicts)


# ---------- bills missing from a full upload: marked paid, checked first, or undone ----------

MISSING_NOTE = "Not in the Busy upload: marked paid"  # on the receipts that step makes (so they can be undone)
AUTO_MAX_BILLS = 5         # up to this many missing bills are marked paid without asking...
AUTO_MAX_SHARE = 0.2       # ...or more, as long as they are at most this share of the open bills


class BatchError(ValueError):
    """Shown to the owner as-is."""


def needs_check(missing: int, open_bills: int) -> bool:
    """Too many bills would be marked paid to do it without the owner looking (a wrong report, a one-party export)."""
    return missing > AUTO_MAX_BILLS and missing > open_bills * AUTO_MAX_SHARE


def _busy_unpaid(db: Session) -> list[Invoice]:
    return [inv for inv in db.scalars(select(Invoice).where(Invoice.status.in_(UNPAID_STATUSES))
                                      .order_by(Invoice.customer_id, Invoice.due_date, Invoice.id)).all()
            if inv.source_ref != MANUAL_BILL]  # typed into the app: Busy never lists them


def missing_bills(db: Session, batch: ImportBatch) -> list[Invoice]:
    """Unpaid bills from Busy that this upload doesn't have (every bill it read is tagged with it)."""
    return [inv for inv in _busy_unpaid(db) if inv.source_ref != f"import:{batch.id}"]


def _paid_in_batch(db: Session, batch: ImportBatch, only_missing: bool = False) -> dict[int, Decimal]:
    q = (select(Receipt.customer_id, func.sum(Receipt.amount))
         .where(Receipt.import_batch_id == batch.id, Receipt.source == IMPORT).group_by(Receipt.customer_id))
    if only_missing:
        q = q.where(Receipt.note == MISSING_NOTE)
    return dict(db.execute(q).all())


def _mark_paid(db: Session, batch: ImportBatch, bills: list[Invoice], today: date) -> None:
    for inv in bills:  # gone from Busy's outstanding list = paid in full
        apply_busy_paid(db, inv, Decimal(inv.amount), batch, today, first_seen=False, note=MISSING_NOTE)
    batch.marked_paid = len(bills)


def latest_bills_batch(db: Session) -> ImportBatch | None:
    return db.scalar(select(ImportBatch).where(ImportBatch.kind == BATCH_BILLS).order_by(ImportBatch.id.desc()).limit(1))


def _check_latest(db: Session, batch: ImportBatch) -> None:
    latest = latest_bills_batch(db)
    if latest is None or latest.id != batch.id:
        raise BatchError("A newer bills upload came in after this one, so this one can't be changed any more.")


def confirm_missing_paid(db: Session, batch: ImportBatch, today: date | None = None) -> int:
    """The owner checked the list of a held upload: mark those bills paid now. Returns how many."""
    if batch.paid_state != PAID_HELD:
        raise BatchError("There is nothing waiting to be marked paid for this upload.")
    _check_latest(db, batch)
    today = today or clock.today()
    bills = missing_bills(db, batch)
    customer_ids = {inv.customer_id for inv in bills}
    before = outstanding(db, customer_ids)
    _mark_paid(db, batch, bills, today)
    db.flush()
    record_fully_paid(db, before, customer_ids, _paid_in_batch(db, batch, only_missing=True), batch_id=batch.id)
    batch.paid_state, batch.held_paid = PAID_CONFIRMED, 0
    db.commit()
    return len(bills)


@dataclass
class Undone:
    bills: int
    thanks_cancelled: int
    thanks_already_sent: int


def marked_paid_bills(db: Session, batch: ImportBatch) -> list[Invoice]:
    """The bills this upload marked paid because they weren't in its file."""
    receipts = db.scalars(select(Receipt).where(Receipt.import_batch_id == batch.id, Receipt.source == IMPORT,
                                                Receipt.note == MISSING_NOTE)).all()
    return sorted({p.invoice for r in receipts for p in r.payments}, key=lambda i: (i.customer_id, i.due_date, i.id))


def undo_missing_paid(db: Session, batch: ImportBatch, now: datetime | None = None) -> Undone:
    """Put the bills this upload marked paid (for not being in its file) back as they were, and stop the
    thank-you and reorder messages that made. Only for the latest bills upload."""
    if batch.paid_state not in (PAID_AUTO, PAID_CONFIRMED):
        raise BatchError("This upload didn't mark any missing bills paid.")
    _check_latest(db, batch)
    now = now or clock.now()
    receipts = db.scalars(select(Receipt).where(Receipt.import_batch_id == batch.id, Receipt.source == IMPORT,
                                                Receipt.note == MISSING_NOTE)).all()
    customer_ids, bills = set(), 0
    for r in receipts:
        for p in r.payments:
            inv = p.invoice
            inv.amount_paid = max(Decimal(inv.amount_paid or 0) - Decimal(p.amount), Decimal(0))
            inv.busy_paid = None  # the next upload says again what Busy has
            if inv.status == PAID:
                inv.status = "open"
            inv.refresh_status()
            bills += 1
        customer_ids.add(r.customer_id)
        db.delete(r)
    db.flush()
    owing = outstanding(db, customer_ids)
    cancelled = sent = 0
    events = db.scalars(select(CustomerEvent).where(CustomerEvent.import_batch_id == batch.id, CustomerEvent.kind == FULLY_PAID,
                                                    CustomerEvent.customer_id.in_(customer_ids))).all()
    for ev in events:
        if owing.get(ev.customer_id, Decimal(0)) <= 0:
            continue  # paid off by the bills the file did list: still true
        ev.handled_at = ev.handled_at or now  # never turned into messages now
        for m in db.scalars(select(Message).where(Message.idempotency_key.in_([f"thanks:{ev.id}", f"reorder:{ev.id}"]))):
            if m.status == QUEUED:
                m.status, m.error = CANCELLED, "The upload that marked their bills paid was undone"
                cancelled += 1
            elif m.status != CANCELLED:
                sent += 1
    batch.paid_state, batch.marked_paid = PAID_UNDONE, 0
    db.commit()
    return Undone(bills=bills, thanks_cancelled=cancelled, thanks_already_sent=sent)
