# Demo channels: unofficial WhatsApp and Telegram

The WhatsApp Business (Meta) setup in [go-live.md](go-live.md) stays the real way to send. Until that account
is ready, two extra channels let you test the app and show it working with real phones:

| Channel | What it is | Read receipts | Risk |
|---|---|---|---|
| **WhatsApp (demo number)** | A spare WhatsApp number, logged in by QR code (`prototype/waweb`, Baileys) | Sent, delivered, read | Against WhatsApp's terms: **the number can be banned**. Never use the business's real number. |
| **Telegram** | A Telegram bot (official Bot API) | Sent only | None |

Each customer has a channel (their page → *How we reach them*): **Automatic** uses the Settings default,
and if a channel can't reach someone the next one is tried: WhatsApp Business → demo number → Telegram.
The Messages page shows which channel sent each message.

Bills, catalogues and offer photos go on every channel, with the same text as the WhatsApp templates.

## Set up on your computer

1. Install [Node.js](https://nodejs.org) 20 or newer (only needed for the demo number), then once:

   ```powershell
   cd prototype/waweb; npm install
   ```

2. Make the Telegram bot: in Telegram, message **@BotFather**, send `/newbot`, pick a name and a username
   ending in `bot`. Copy the token it gives you.
3. In `prototype/.env` set:

   ```
   WAWEB_ENABLED=true
   TELEGRAM_BOT_TOKEN=<the token from BotFather>
   LOCAL_TICK_SECONDS=60
   ```

4. Start the app as usual. It starts the WhatsApp demo sender and fetches Telegram messages by itself.
   `python -m app.check` shows whether both are working.

   **If `DATABASE_URL` in `.env` is the live Neon database**, the app on your computer works on the live
   data and does not send automatically (no built-in timer). For a demo, use a separate local database
   instead, without changing `.env`: in the Claude desktop app start the **demo-local** preview
   (`.claude/launch.json`; port 8010, its own `prototype/demo.db`, timer every minute, demo sender on).
   Fill it with sample customers once:

   ```powershell
   $env:DATABASE_URL="sqlite:///D:/jpal/startup-project/prototype/demo.db"; prototype/.venv/Scripts/python -m app.seed --demo
   ```

   Then put your own test phone numbers on the sample customers (their page → *Contact and reminder settings*).
5. **Log in the demo number:** Settings → *Channels* → *WhatsApp demo number* shows a QR code. On the spare
   phone: WhatsApp → Settings → **Linked devices** → **Link a device**, and scan it. The card turns
   *Connected*. The login is kept in `prototype/waweb/auth/` (never commit or share that folder).

## Keeping the demo number safe

WhatsApp bans numbers that message strangers in bulk or get reported. The app is strict about this:

- **It only writes to people who wrote to it first.** Ask each test customer to send “hi” to the demo
  number once; their page then says *Ready*. Anyone else is skipped (or reached on Telegram instead), with
  the reason shown. You can list your own test phones under *Safety limits → Also allowed*.
- **One message at a time**, with a random pause (8–20 seconds by default) and “typing…” before each one.
- **A daily limit** (30 by default, never more than 100).
- It doesn't appear “online” all the time, and it never marks chats as read.

Even so, use a number you can afford to lose, keep demos small, and don't send promotions to people who
don't know the number.

## Connecting a customer on Telegram

A bot can only message people who pressed **Start** on it. Each customer's page has their own invite link
and QR code (*How we reach them → Telegram*). When they open it and press Start, they're connected and the
bot confirms. **STOP** and **START** work like on WhatsApp.

If the link or QR code doesn't work on their phone (the Start button on the t.me web page does nothing
without the Telegram app, and Telegram's own "Scan QR" only reads login codes), they can search for the
bot in Telegram and send `/start` followed by the code shown under the QR, e.g. `/start QN95PRU2`.
Codes have no look-alike characters, and capitals and spaces don't matter.

**Replies are not kept on the demo channels.** The demo WhatsApp number is often someone's own phone, so
what people write to it or to the bot is never stored or shown. A customer's message only marks them as
known to the demo number, and STOP / START still switch their messages off and on (the customer page shows
it). Replies on the WhatsApp Business (Meta) number still appear under *Needs you* as before.

## A 5-minute demo

1. In `.env`: `LOCAL_TICK_SECONDS=60`. Open Today in one window and the demo phone / Telegram next to it.
   The **Live** dot in the corner means the page updates by itself.
2. **Send now.** On a customer who owes money, press *Send reminder now*: the message arrives within a few
   seconds, and the page shows *Sending → Sent → Delivered → Read* as it happens.
3. **Send a bill.** Under *Bills*, press *Send bill*: the PDF arrives with the bill text as its caption.
4. **Scheduled reminder.** *Remind on a date and time* → today, two minutes from now. Watch it go out on
   time without touching anything.
5. **Daily reminders.** Settings → set *Daily reminders go out from* to the current hour, then press
   *Run the scheduler now* on Today (or wait a minute). Every customer whose schedule step is due gets their reminder.
6. **STOP.** Reply **STOP** to the bot: it confirms, and the customer's page shows reminders switched
   off. **START** turns them back on.

## Online (Render)

`render.yaml` also creates a second free service, **whatsapp-demo-sender**. Fill in its `APP_URL` (the
app's https address) and `WAWEB_AUTH_DB_URL` (the Neon string, so the login survives restarts). On the app,
set `WAWEB_ENABLED=true`, `WAWEB_URL` (the sender's https address), `APP_URL`, and `TELEGRAM_BOT_TOKEN`, then
in the app's Shell run `python -m app.telegram_setup` once. Set cron-job.org to every minute for demos.
