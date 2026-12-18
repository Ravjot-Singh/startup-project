# Demo channels: unofficial WhatsApp and Telegram

The WhatsApp Business (Meta) setup in [go-live.md](go-live.md) stays the real way to send. Until that account
is ready, two extra channels let you test the app and show it working with real phones:

| Channel | What it is | Read receipts | Risk |
|---|---|---|---|
| **WhatsApp (demo number)** | A spare WhatsApp number, logged in by QR code (`prototype/waweb`, Baileys) | Sent, delivered, read | Against WhatsApp's terms: **the number can be banned**. Never use the business's real number. |
| **Telegram** | A Telegram bot (official Bot API) | Sent only | None |

Each customer has a channel (their page → *How and when we send* → *Mode of sending*): **Automatic** uses the Settings default,
and if a channel can't reach someone the next one is tried: WhatsApp Business → demo number → Telegram.
The Messages page shows which channel sent each message.

Bills, catalogues and offer photos go on every channel, with the same text as the WhatsApp templates.

## Set up on your computer

Both demo channels work on your computer and online. Online the WhatsApp demo number runs inside the same
Render service ([below](#the-whatsapp-demo-number-online)); a login from a server's address is more likely to
be flagged than one from home, so keep its sends few there.

1. Install [Python](https://python.org/downloads) 3.11+ and, for the demo number only,
   [Node.js](https://nodejs.org) 20+.
2. Make the Telegram bot: in Telegram, message **@BotFather**, send `/newbot`, pick a name and a username
   ending in `bot`. Copy the token it gives you.
3. In `prototype/.env` (the first run makes it from `.env.example`) set:

   ```
   TELEGRAM_BOT_TOKEN=<the token from BotFather>
   ```

   The WhatsApp demo number needs nothing in `.env`: `run_local.py` starts it whenever Node.js is
   installed. To leave it off for one run, start with `python run_local.py --no-whatsapp`.

4. Start it from the `prototype` folder:

   ```powershell
   python run_local.py
   ```

   The first run installs everything (Python packages and the demo sender's Node packages), fills a local
   database, `prototype/demo.db`, with sample customers, and opens the browser. It **never uses the
   `DATABASE_URL` in `.env`**, so the live data is safe. The scheduler checks every minute, so a reminder set
   for a time goes out within a minute. `python run_local.py --fresh` starts over with new sample data.

   Put your own test phone numbers on the sample customers (their page → *Contact details*).
5. **Log in the demo number:** Settings → *Channels and devices* → *WhatsApp demo phone* shows a QR code. On the spare
   phone: WhatsApp → Settings → **Linked devices** → **Link a device**, and scan it. The card turns
   *Connected*. The login is kept in `prototype/waweb/auth/` (never commit or share that folder).

## Keeping the demo number safe

WhatsApp bans numbers that message strangers in bulk or get reported. The app is strict about this:

- **Optional: only people who wrote first.** Off by default. Switch on *Settings → Channels → Safety limits →
  Only write to people who wrote first* for extra safety: then each test customer must send “hi” to the demo
  number once before their page says *Ready*, and anyone else is skipped (or reached on Telegram instead),
  with the reason shown. You can list your own test phones under *Safety limits → Also allowed*. The linked
  phone's own number is always allowed (a test message to yourself), and this list is kept in the app's
  database, so an online copy starts with an empty one.
- **One message at a time**, with a random pause (8–20 seconds by default) and “typing…” before each one.
- **A daily limit** (30 by default, never more than 100). Every message counts, including the daily
  reminders from the bill-date schedule: with a limit of 1, that day's reminder uses it up and anything
  else waits or goes by Telegram.
- It doesn't appear “online” all the time, and it never marks chats as read.

Even so, use a number you can afford to lose, keep demos small, and don't send promotions to people who
don't know the number.

## Connecting a customer on Telegram

A bot can only message people who pressed **Start** on it. Each customer's page has their own invite link
and QR code (their page → *How and when we send* → *Connect* next to Telegram → **Make an invite link**). When they open it and press Start, they're connected and the
bot confirms. **STOP** and **START** work like on WhatsApp. An invite works once: someone else opening the
same link is told it was already used. To switch a customer to another Telegram account, *Disconnect*
them first (the old chat is told), then make a new invite.

If the link or QR code doesn't work on their phone (the Start button on the t.me web page does nothing
without the Telegram app, and Telegram's own "Scan QR" only reads login codes), they can search for the
bot in Telegram and send `/start` followed by the code shown under the QR, e.g. `/start QN95PRU2`.
Codes have no look-alike characters, and capitals and spaces don't matter.

**Replies are not kept on the demo channels.** The demo WhatsApp number is often someone's own phone, so
what people write to it or to the bot is never stored or shown. A customer's message only marks them as
known to the demo number, and STOP / START still switch their messages off and on (the customer page shows
it). Replies on the WhatsApp Business (Meta) number still appear under *Needs you* as before.

## Pay links with Razorpay (test mode, free)

Razorpay is an RBI-authorised payment gateway. In **test mode** it costs nothing, needs no business documents,
and no real money moves, but a payment made through a link is recorded in the app by itself, which makes a
good demo.

1. Sign up at razorpay.com, open the Dashboard and switch to **Test Mode** (the toggle at the top).
2. **Account & Settings → API Keys → Generate Test Key**. Copy the Key ID (it starts with `rzp_test_`) and the
   Key Secret.
3. In `prototype/.env` set `RAZORPAY_KEY_ID=rzp_test_...` and `RAZORPAY_KEY_SECRET=...`, then restart
   `run_local.py`. Settings → Your business now says **Razorpay test mode**. Live keys (`rzp_live_`) are refused.
4. Send yourself a reminder (on Telegram or the demo number) and tap the `rzp.io` link in it.
5. Pay by **UPI** with the test UPI ID **success@razorpay** (or a test card from Razorpay's docs).
6. Within a minute the customer's **Payments** page shows the payment marked *Pay link*, the bill's balance drops,
   and open pages show "₹… received … by pay link".

Test mode allows only a few dozen links per Razorpay account, so the app reuses a customer's open link
when the amount is the same; keep demo sends few. Each link stays open for 30 days. For the hosted app you
can also add a webhook in Razorpay (Account & Settings → Webhooks, URL `https://<your app>/webhooks/razorpay`,
event `payment_link.paid`, a secret of your choice, set as `RAZORPAY_WEBHOOK_SECRET`). The app checks links
every minute anyway, so this is optional.

## A 5-minute demo

1. Start with `python run_local.py`. Open Today in one window and the demo phone / Telegram next to it.
   The **Live** dot in the corner means the page updates by itself.
2. **Send now.** On a customer who owes money, press *Send reminder now*: the message arrives within a few
   seconds, and the page shows *Sending → Sent → Delivered → Read* as it happens.
3. **Send a bill.** Under *Bills*, press *Send bill*: the PDF arrives with the bill text as its caption.
4. **Scheduled reminder.** *Remind on a date and time* → today, two minutes from now. Watch it go out on
   time without touching anything.
5. **Daily reminders.** Settings → *Sending* → set *Daily reminders go out from* to the current hour (or set one customer's own *Time of day* on their *How and when we send* page), then press
   *Run the scheduler now* on Today (or wait a minute). Every customer whose schedule step is due gets their reminder.
6. **STOP.** Reply **STOP** to the bot: it confirms, and the customer's page shows reminders switched
   off. **START** turns them back on.

## Online (Render, free)

Online there is one free Render service (`render.yaml` at the top of the repository). It is one Docker
container (`prototype/Dockerfile`) running the app **and the WhatsApp demo number's sender**, plus
**Telegram** (and later WhatsApp Business).

### The WhatsApp demo number online

1. `render.yaml` already sets `WAWEB_ENABLED=true` and `WAWEB_STORE=app`. After the first deploy, open the
   online app → Settings → **Channels and devices** and scan the QR code with the spare phone (WhatsApp →
   Linked devices → Link a device).
2. The login is kept **in the Neon database**, encrypted by the sender (table `waweb_state`: the values and
   even the row names are unreadable without the app's secret). Render wipes its disk on every restart, sleep
   and deploy; the phone stays linked anyway and you scan only once.
3. Changing `SESSION_SECRET` (or `WAWEB_SECRET`) on Render makes the saved login unreadable: scan again.
   *Unlink the demo phone* on the Settings page, or removing the linked device on the phone, forgets it.

Things to know:

- **Sleep.** The free service sleeps after 15 minutes without visits, and the demo number is offline while it
  sleeps. The cron-job.org call every 10 minutes during sending hours keeps it awake then. Messages people
  send to the number at night usually reach the app when it wakes; for a demo, open the app a minute early.
- **Ban risk.** A login from a server's address is more likely to be flagged by WhatsApp than one from home.
  Keep sends few: the daily limit in Settings, and at most `WAWEB_HARD_DAILY_CAP` (30 in `render.yaml`)
  whatever Settings says. The other safety rules (one at a time, random pauses, and “only people who wrote
  first” if you switch it on) apply online too.
- **One copy per number.** Don't link the same number on your computer while the online app uses it: the
  second copy takes over and the first one stops ("replaced" on the Settings page). During a deploy Render
  starts the new copy before stopping the old one; the old one steps back by itself.
- **Memory.** Both programs share the free plan's 512 MB. The sender is limited to about 192 MB
  (`NODE_OPTIONS` in the Dockerfile).

### Telegram online

For Telegram online, set `TELEGRAM_BOT_TOKEN` and `APP_URL` (the app's https address, e.g.
`https://duesdost.onrender.com`) in the service's Environment tab. The app registers the bot's
webhook by itself every time it starts; no Shell needed. A sleeping free service is woken by Telegram's
call, so a /start may take up to a minute to be answered.

**One bot, one place.** A bot delivers its messages either to the online app (webhook) or to the app on your
computer (fetching them itself). If the online app has set its webhook, the app on your computer leaves the
bot alone and logs why, so the online app keeps working. To take the bot anyway, set `TELEGRAM_TAKE_BOT=1`
(the online app gets it back when it restarts). Easiest: make a second bot with @BotFather for your computer.

**Free limits.** Neon's free database has about 400 hours a month and sleeps after 5 minutes unused. Keep
cron-job.org at every 10 minutes during sending hours (see [deploy.md](deploy.md)); for a live demo you can
switch it to every minute for the demo's duration and then back.
