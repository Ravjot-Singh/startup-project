"""Message templates.

Business-initiated WhatsApp messages must use templates approved by Meta. Create each template
below in WhatsApp Manager (category: UTILITY) with the SAME name and body text; {{1}}..{{7}} are:

  {{1}} customer / shop name
  {{2}} distributor business name
  {{3}} amount this message is about: what is due or overdue now (or, before anything is due,
        the bills coming due next), after any part payments, e.g. "12,450"
  {{4}} the customer's total balance, all unpaid bills, e.g. "18,900"
  {{5}} those bills' numbers, e.g. "INV101, INV102 +2 more"
  {{6}} the earliest due date among them, e.g. "05-Nov-2026"
  {{7}} UPI payment details

Amounts always reflect payments recorded so far, so a part-paid customer is asked only for the rest.
"""

TEMPLATES: dict[str, str] = {
    "payment_reminder_upcoming": (
        "Hi {{1}}, a friendly reminder from {{2}}: Rs. {{3}} for bill(s) {{5}} is due on {{6}}. "
        "Your total balance with us is Rs. {{4}}. Pay via UPI: {{7}}. Please ignore if already paid."
    ),
    "payment_due_today": (
        "Hi {{1}}, Rs. {{3}} for bill(s) {{5}} from {{2}} is due today ({{6}}). "
        "Total balance: Rs. {{4}}. Pay via UPI: {{7}}. Please ignore if already paid."
    ),
    "payment_overdue": (
        "Hi {{1}}, Rs. {{3}} for bill(s) {{5}} from {{2}} was due on {{6}} and is now overdue. "
        "Total balance: Rs. {{4}}. Kindly clear it at the earliest. Pay via UPI: {{7}}. Reply PAID if already paid."
    ),
    "payment_overdue_firm": (
        "Dear {{1}}, Rs. {{3}} for bill(s) {{5}} from {{2}} has been overdue since {{6}} (total balance Rs. {{4}}). "
        "Please make the payment immediately to avoid disruption in supply. Pay via UPI: {{7}}. "
        "Reply CALL if you would like us to call you."
    ),
    "payment_final_notice": (
        "Dear {{1}}, this is a final notice from {{2}}. Rs. {{3}} for bill(s) {{5}} has been "
        "overdue since {{6}} (total balance Rs. {{4}}). Further supplies may be put on hold until the "
        "dues are cleared. Pay via UPI: {{7}}."
    ),
}

# Bill messages carry the bill PDF as a DOCUMENT header (create the template with header type "Document").
#   {{1}} customer, {{2}} business, {{3}} bill number, {{4}} bill date, {{5}} bill amount,
#   {{6}} balance still due on it, {{7}} due date, {{8}} UPI payment details
TEMPLATES["bill_document"] = (
    "Hi {{1}}, thank you for your business with {{2}}. Your bill {{3}} dated {{4}} for Rs. {{5}} is attached. "
    "Balance due: Rs. {{6}} by {{7}}. Pay via UPI: {{8}}."
)
BILL_TEMPLATE = "bill_document"

# Once a customer has paid everything (Utility, no header). {{1}} customer, {{2}} amount just paid, {{3}} business
TEMPLATES["payment_thanks"] = (
    "Hi {{1}}, we have received your payment of Rs. {{2}}. Your account with {{3}} is now fully clear. Thank you!"
)
THANKS_TEMPLATE = "payment_thanks"

# A payment was recorded and the owner chose to tell the customer (Utility, no header).
#   {{1}} customer, {{2}} business, {{3}} amount received, {{4}} date received,
#   {{5}} what is left: "Balance still due: Rs. X. Pay via UPI: <link>" or "Nothing more is due."
TEMPLATES["payment_receipt"] = (
    "Hi {{1}}, {{2}} has received your payment of Rs. {{3}} on {{4}}. Thank you! {{5}}"
)
RECEIPT_TEMPLATE = "payment_receipt"

# Invitation to order again (MARKETING, header: Document = the catalogue PDF). {{1}} customer, {{2}} business
TEMPLATES["reorder_invite"] = (
    "Hi {{1}}, thank you for your continued business with {{2}}. Our latest catalogue is attached. "
    "Reply to this message to place your next order."
)
REORDER_TEMPLATE = "reorder_invite"

# Promotions (MARKETING). {{1}} customer, {{2}} business, {{3}} the owner's line for this promotion
# catalogue_promo: header Document (a catalogue PDF); offer_image: header Image (a photo)
TEMPLATES["catalogue_promo"] = (
    "Hi {{1}}, here is the latest catalogue from {{2}}. {{3}} Reply to this message to order or to ask for prices."
)
TEMPLATES["offer_image"] = "Hi {{1}}, {{2}} has a new offer for you: {{3}}. Reply to this message to order."
CATALOGUE_PROMO_TEMPLATE = "catalogue_promo"
OFFER_TEMPLATE = "offer_image"

# Reply words that switch WhatsApp messages off / on again (Meta expects opt-out to be honoured).
STOP_WORDS = {"stop", "unsubscribe", "stop all", "band", "band karo", "no more"}
START_WORDS = {"start", "subscribe", "resume"}
# Meta's "Stop promotions" button and similar: marketing messages off, payment messages still allowed.
MARKETING_STOP_WORDS = {"stop promotions", "stop offers", "no offers", "no promotions"}


def render(template_name: str, params: list[str]) -> str:
    text = TEMPLATES.get(template_name, f"[{template_name}] " + " | ".join("{{%d}}" % (i + 1) for i in range(len(params))))
    for i, p in enumerate(params, start=1):
        text = text.replace("{{%d}}" % i, p)
    return text
