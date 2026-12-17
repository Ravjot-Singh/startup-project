# How to use the app

The app chases payments on WhatsApp so you don't have to phone people. It sends reminders, bills, thank-you
messages and catalogues automatically. You can also do everything by hand. Most days it takes about
five minutes of your time.

Every page shows a short summary of each part. **Tap a card or *See all* to open that part on its own
page**, and use the back link at the top to return.

## Your daily five minutes

1. **Upload today's outstanding from Busy.** Settings → **Busy uploads**. In Busy, export the
   bill-wise outstanding (receivables) report to Excel and upload it under *Outstanding bills (upload
   daily)*. If it is the full list, tick *This is the full list*: bills that aren't in it any more are marked
   paid.

   If many bills would be marked paid at once (more than 5, and more than a fifth of what's open), or a row
   of the file couldn't be read, nothing is marked paid yet: the upload shows **Check N bills**. Open it,
   look at the list, and press **Yes, mark these paid** only if those bills really were paid. A wrong
   report (one party only, a sales register) would otherwise make everyone look paid. Marked paid by
   mistake? Open the latest upload and press **Undo**: the bills are unpaid again and any thank-you that
   hasn't gone out is stopped.

   An upload never changes a phone number you already have. If Busy has a different one, it's listed after
   the upload so you can check.
2. **Open Today.** The top shows money collected this week, what is due now and what is overdue.
   **Needs you** lists the only things that wait for you:
   - replies from customers;
   - messages that failed;
   - payment promises that were missed;
   - customers 15+ days overdue, where a phone call may help (the **Call list**);
   - customers with dues but no WhatsApp number (**Add numbers**).

   Today shows the first three of each list; **See all** opens the full list. **More detail** opens how late
   payments are and who owes most.
3. **Record payments** that came in and aren't in Busy yet (see below).

That's it. Everything under **Going out today** is sent by the app on its own.

## The first time

- **Your business details.** Settings → **Your business**: your business name, **UPI ID** (where customers
  pay, like yourname@okaxis), phone and address. They appear in every message, on bill summaries and on the
  pay page.
- **Customers' mobile numbers.** Busy's outstanding report usually has no phone numbers. Once, upload
  the customer (party) list with mobile numbers under *Customer list with mobile numbers* on the same upload page.
- **Check the reminder schedule** under Settings → Reminder schedule. First choose what the days count from:
  - **The bill date** (the default): the first reminder 4 days after the bill, then after 6 and 8 days, then
    **every day until it is paid**.
  - **The due date**: a gentle message 3 days before it is due, on the day, then 3, 7, 15 and 30 days late.

  Each has its own list of steps, and switching keeps the other list for later. You can change the days, the
  tone, switch steps off or add your own. *Then repeat every* makes a step come back every few days until the
  bill is paid. The wording gets firmer along the list but never says "overdue" before a bill is due: until
  then it is a friendly "due on …" message. A customer still gets at most one reminder a day for all their bills.
- **Set the send time.** Settings → **Sending** → *Change the send time and sending hours*. Reminders
  start at that hour, and nothing is ever sent outside the sending hours. These are the defaults for every
  customer; one customer can have their own (see *Each customer's page*).
- **Bill PDFs (optional).** If you also export bills as PDFs from Busy, upload them under *Bill PDFs from Busy*.
  They are matched by the bill number in the file name. Without them, the app makes a neat one-page bill
  with a UPI QR code.

## Customers and bills without Busy

- **New customer**: Customers → **New customer**. Name, shop, WhatsApp number, area, salesman and credit
  days. If a Busy upload later has the same name, it is matched to this customer.
- **Add a bill**: open the customer → **Bills** → **Add a bill**. Bill number, amount, bill date and pay-by date
  (filled from their credit days), and the bill PDF if you have one. Tick *Send it now* to send it straight
  away. Reminders include it from then on, like a bill from Busy.
- A full Busy upload never marks a hand-entered bill as paid (it was never in Busy). If Busy later has the
  same bill number, the upload simply updates it.
- **Remove** appears on a hand-entered bill that has no payments, for one added by mistake.

## Recording a payment

**Quickest:** open the customer → **Bills**, and under the bill press **Record money for this bill**:

- **Paid in full** records the whole balance of that bill;
- for a part payment, type the amount and press **Save part payment**.

Choose how it was paid and the date. Tick **Send a receipt** to message the customer "we received Rs. X,
thank you" with what is still due (it starts unticked, so you decide each time).

**For one payment across several bills**, open the customer → **Record payment** (or the **Payments** card):

1. Enter the amount, how it was paid and the date.
2. Under **Which bills does it pay?**, tick the bills and adjust the split if needed.
3. Tick **Send a receipt** if you want, then **Save payment**.

Money left over is kept as credit and can be used on later bills (*Put credit against these bills*). Made a
mistake? Under *Payments received*, use **Remove this payment**.

When a later Busy upload shows *less* paid than you recorded, your payment is kept. The bill shows **Busy not
updated yet** so you know to enter it in Busy. Uploads never lower a payment you recorded.

## Pay links

Every reminder, bill and receipt carries a **pay link** the customer taps to pay (WhatsApp and Telegram
don't open plain UPI codes, so it is a normal web link).

- **Razorpay (test mode for now).** With Razorpay test keys set up (see `docs/demo-channels.md`), the link opens
  Razorpay's payment page. When the customer pays, **the payment is recorded by itself** within about a
  minute, split across their bills oldest first, marked **Pay link** under *Received*. It is checked every
  minute, when they come back from Razorpay, and when you open their **Payments** page (or press **Check
  payments now**). This works even while sending is paused. Test mode means no real money moves.
- **Without Razorpay**, the link opens the app's own page with the amount, a UPI QR code and an **Open UPI app**
  button to your UPI ID. The money goes straight to your bank, so record it yourself (quick buttons above).
  This page works when the app is online (on your own computer only you can open it).
- Each message's page shows its pay link and whether it was paid; the **Payments** page lists the links sent.
- A link closes by itself when it asks for more than the customer still owes (say you recorded a cash
  payment), and the app's own pay pages close after 30 days. The next reminder carries a fresh link.
- To message customers automatically when they pay by link: Settings → Your business → **Send a receipt for
  link payments** (off at first).

## Reminders

Reminders go out automatically. Each customer gets **one message** that covers all their unpaid bills: what
is due now and the total balance, always after part payments. Nobody gets more than one automatic reminder
a day.

**Pause all sending** under Settings → Sending stops everything automatic at once. Use it if anything ever
looks wrong.

## Each customer's page

The top has their phone, what they owe and quick buttons: **Call**, **WhatsApp**, **Send reminder now** and
**Record payment**. Below are cards, each opening its own page:

- **Messages**: what is waiting to go out and what was sent, with the text, the mode of sending and the
  time. Tap a message to see it in full.
  - A message still **waiting** can be changed: its **send time**, **mode of sending**, the **amount** it
    asks for and the **pay-by date** in it. The wording stays the approved template. You can also send it now
    or cancel it.
  - **Change** next to the next *Automatic* reminder turns that planned reminder into a waiting message you can
    change in the same way. It is still sent only once.
  - **Remind on a date and time**: for example "call back on the 5th". Tick *They promised to pay by this
    date* if they promised: if nothing comes in by then, it shows under Needs you.
- **Bills**: unpaid and paid bills, the PDF, **Send bill**, and **Mark as disputed** (left out of reminders
  until you clear it).
- **Payments**: record a payment, use credit, and remove a payment entered by mistake.
- **How and when we send**: settings for just this customer. Each one says what the default from Settings
  is, and *Use default* goes back to it.
  - **Mode of sending**: WhatsApp Business, the demo phone or Telegram.
  - **Time of day**: the hour their reminders go out.
  - **Reminder days**: the usual schedule, or their own steps (it starts as a copy of the list in use, from
    the bill date or the due date, that you can change).
  - **Pause reminders** for just this customer (for example during a talk about the price).
- **Contact details**: name, numbers, area, salesman, and whether they agreed to offers.

## Bills on WhatsApp

After an upload from Busy, each new bill is sent to the customer about 30 minutes later, with the PDF
attached. To send one by hand, use **Send bill** on the customer's **Bills** page. You can switch
the automatic part off under Settings → Bills on WhatsApp.

## When someone pays everything

They get a thank-you straight away. Later, around the time they usually order again, they get an
invitation to order with your current catalogue. If they order before that, the invitation is cancelled.
Change this under Settings → After full payment.

The invitation is an offer, so it only goes to customers who **agreed to offers and catalogues**. Tick that
on the customer's **Contact details** page, and write how they agreed (for example "said
yes on the phone, 12 Nov").

## Promotions

The **Promotions** tab has four tabs of its own at the top: **Promotions · Products · Catalogues · Leads**.

- **Products**: add each product with a photo, pack size and price.
- **Catalogues**: **Build from my products** makes a catalogue PDF from your products, or **upload a
  catalogue PDF** you already have (up to 5 MB). The one marked *Current* goes with reorder invitations;
  *Make current* changes it.
- **Leads**: anyone you want to send your catalogue or offers to who isn't a customer yet. Add a name and a
  WhatsApp number (area and tags are optional), or import a CSV/Excel list with Name and Mobile columns.
  A lead becomes a customer automatically when a Busy upload has a bill for them.
  Importing a list never switches offers back on for someone who said stop or who is already a customer;
  the result says how many were left as they were.
- **New promotion**:
  1. Choose what to send: a catalogue, or a photo with an offer line. Only the fields for that choice show;
     *Upload a catalogue PDF or build one* takes you to Catalogues.
  2. Choose who gets it: customers, leads or both, by area, salesman or tag.
  3. **Preview** shows how many people get it, who is left out and why, and roughly what WhatsApp will
     charge.
  4. Send now, or schedule it for later.

Messages go out in small batches every few minutes so your number stays in good standing. The promotion's
page shows how many were delivered, read, failed or replied.

Anyone can be a lead, but WhatsApp blocks numbers that many people report as spam, so send to people
likely to want your offers. Anyone who replies STOP is never sent offers again.

## The Messages tab

The latest messages sent and the latest replies. **See all** opens the full list of sent messages, which you
can filter by mode of sending and status; tap one to see it in full.

| It says | Meaning |
|---|---|
| Waiting | Will go out at the next chance (within sending hours) |
| Sent / Delivered / Read | On its way / on their phone / they opened it |
| Test mode | Written but not really sent (see below) |
| Failed | WhatsApp refused it, the reason is shown. The app tries 3 times before giving up |
| Not sent | Skipped on purpose: paused, opted out, no number, or already paid today |
| Not needed | Cancelled because nothing was owed any more |

**Replies** from customers appear on Today under Needs you. Press **Done** once you have dealt with one.
If a customer writes **STOP**, the app stops all messages to them (**START** turns them back on).
"Stop promotions" stops only offers and catalogues.

## Test mode and the test group

Until WhatsApp is connected, the app runs in **test mode**: every message is written and listed, but nothing
is sent. Use the first week this way and check the Messages page: right people, right amounts, right days?

When WhatsApp is connected, go to Settings → Sending → **Who gets real messages**. Choose *Only these numbers* and add
your own number and a few friendly customers. After a few good days, switch to *Everyone*.

## Demo channels: a spare WhatsApp number and Telegram

Before the WhatsApp Business account is ready, the app can also send from a **spare WhatsApp number**
or a **Telegram bot**. They are for testing
and showing the app; the spare number can be banned by WhatsApp, so never use your business number for it.

- **Linking the spare phone:** Settings → **Channels and devices**. On the spare phone open WhatsApp →
  Settings → **Linked devices** → **Link a device** and point it at the QR code. The page shows **Connected**
  by itself. *Unlink the demo phone* logs it out.
- **Telegram:** on a customer's **How and when we send** page, press **Connect** next to Telegram, then
  **Make an invite link**: a link, a QR code to scan, *Copy link* and *Share by WhatsApp*. Once they press
  Start in the bot, they are connected. Each invite works **once**; to move a customer to another Telegram
  account, press *Disconnect* first (their old chat is told) and make a new invite. Settings → Channels and
  devices lists who still needs an invite.
- The spare number writes only to people who sent it “hi” first; the customer's sending page shows whether
  it may write to them yet.
- Pages update by themselves while open (the **Live** dot): you see messages being sent, delivered and
  read.
- Replies to the spare number or the bot are not kept or shown (only STOP / START are acted on). Replies
  under *Needs you* come from the WhatsApp Business number only.

The full setup and a short demo script are in `docs/demo-channels.md`.

## When something looks wrong

- **A customer didn't get a reminder.** Open their page. The badge at the top shows if they opted out or are
  paused, or have no number. Their **Messages** page shows "Not sent" with the reason.
- **"Failed: not on WhatsApp".** That number has no WhatsApp. Correct the number on the customer's **Contact details** page,
  or phone them.
- **Amounts look wrong.** Check the last upload (Settings → Busy uploads): open it to see which bills it
  marked paid, and **Undo** if that was wrong. Then check the payments on the customer's page.
- **A bill PDF wasn't attached.** The upload says why. Rename the file to just the bill number (e.g.
  `1001.pdf`) and upload it again.
- **"Too many tries" at login.** After 5 wrong passwords the login waits 30 seconds, and the wait doubles
  with each further wrong try (up to 15 minutes). Wait, then type it carefully. You are also logged out
  after 12 hours, and everywhere when the password changes.
- **Running it on your own computer.** `python run_local.py` shows the login password when it starts. If
  your `.env` still has a sample password, a random one is made and kept in `.local-secrets.json`. A local
  run never sends real WhatsApp Business messages (add `--meta` only when you mean to), and it refuses the
  online database unless `ALLOW_SHARED_DB=1` is set.
- **Anything else.** Press **Pause all sending** first, then look. Nothing goes out while it is paused.
