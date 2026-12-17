# Security and robustness review: 17 Dec 2026

What was tested:
- **Automated tests:** all of them pass (Python 498 passed, 1 skipped at the review; 515 after Phase 1; 582 passed, 1 skipped after Phase 6; WhatsApp demo sender 6 passed).
- **Pages:** all 57 pages load without errors (scratch database, test mode, nothing sent).
- **Main actions, with hostile inputs:**
  - adding customers and bills;
  - recording payments and quick "paid";
  - business details;
  - Busy upload;
  - login.
- **Code:** a line-by-line review in four areas: login and pages; public webhooks and money; uploads; config, deployment and the WhatsApp demo sender.

How sure each finding is:
- **Seen**: reproduced on the running app.
- **Code**: traced through the code, not run.
- **Possible**: depends on things outside the code (for example Render's limits).

## Findings

### High

| # | Problem | How sure | Where |
|---|---|---|---|
| H1 | **One Busy upload can mark every other unpaid bill as paid, and it can't be undone.** With "full list" ticked (the default), every bill missing from the file is marked paid, even when some rows of the file couldn't be read. Uploading a one-customer report or a sales register does the same. It also creates thank-you and reorder messages to those customers, and re-uploading the right file doesn't undo it. | **Seen.** One unreadable date in a 2-row file marked ₹50,950 of other bills paid; *Due to you* fell from ₹60,760 to ₹9,810. | `importers/outstanding.py:417-424`, `payments.py:188,208-217` |
| H2 | **The login can be guessed without limit.** There's no slow-down, lockout or log of failed logins, and the online app is on the internet. The production rule only asks for 10+ characters, so "password12" passes. | **Seen** (12 wrong passwords in a row, all checked) | `routes/pages.py:100-106`, `config.py:134-141` |
| H3 | **A local run can send real WhatsApp Business (Meta) messages.** `run_local.py` forces the demo database but not test mode for Meta. With live Meta keys in `.env` (docs/go-live.md asks for that to run `app.check`), the scheduler sends real paid messages from the business number to the sample customers' numbers (98000000xx). | **Code** | `run_local.py` `local_env`, `seed.py:66-69` |

### Medium

| # | Problem | How sure | Where |
|---|---|---|---|
| M1 | **Stored XSS in the bills page.** A bill number such as `x');…;('` runs as JavaScript when *Remove* is pressed on that bill. It can then use the owner's login (send promotions, change settings). It can come from a typed bill or a crafted spreadsheet. | **Seen** | `templates/customer_bills.html:33` |
| M2 | **An old Telegram invite takes over a customer's Telegram chat.** The code never expires and isn't used up. Whoever sends `/start <code>` replaces the customer's chat without telling anyone, gets their bills and amounts, and can send STOP, which also turns WhatsApp off for them. | **Code** | `channels/telegram_inbound.py:33-47`, `channels/telegram.py:124-133` |
| M3 | **Anyone can make the online app read huge request bodies, with no login.** Forms are read in full before the login and CSRF checks, and there's no size limit. FastAPI 0.115.6 pins Starlette 0.41.3, which has public denial-of-service bugs (CVE-2025-54121, CVE-2025-62727). | **Code** (versions confirmed); how big a body Render lets through is **Possible** | `security.py:31-32`, `requirements.txt` |
| M4 | **The same money can be recorded twice.** A double-tap on *Paid in full*, or a pay-link payment arriving while the owner marks the bill paid, can make two receipts, double the totals and send two thank-yous. | **Code** | `payments.py:113-126`, `customer_pages.py:385-399` |
| M5 | **A bill PDF can be attached to another customer's bill and sent to them.** File-name matching takes any number in the name, so `1001-26.pdf` can match bill "26" of a newer year. | **Code** | `bills.py:143-160` |
| M6 | **A Busy upload can move a bill to a different customer.** That includes a hand-entered bill, its payments and its PDF, when Busy has the same bill number for another party that year. | **Code** | `importers/outstanding.py:387-396` |
| M7 | **Adding or importing a lead turns offers back on for someone who said STOP.** This is a WhatsApp-policy and DPDP consent problem. | **Code** | `leads.py:47-60` |
| M8 | **A small crafted spreadsheet or photo can crash the app (memory).** An xlsx declaring a million rows, or a 13000×13000 PNG, does it. Needs a login. | **Code** | `importers/outstanding.py:182-206`, `catalogue.py:36-40` |
| M9 | **The local run uses public default secrets and doesn't check the Host header.** A malicious web page could reach the local app through DNS rebinding and log in with admin/change-me or a forged session. It could also reach the WhatsApp demo sender, read its login QR (taking over the demo phone's WhatsApp) and send to anyone. | **Code / Possible** (browser-dependent) | `run_local.py:63-67`, `main.py`, `waweb/index.js` |
| M10 | **A local dev server can change the live system.** The README and deploy docs put the live Neon URL in `.env`. Starting `uvicorn` then migrates the live database. Polling also takes the live Telegram bot, so customers' STOP replies land locally. | **Code** | `README.md:27-28`, `main.py` lifespan, `telegram_inbound.py:106` |
| M11 | **One broken pay link stops all automatic pay-link checks** for up to 31 days. | **Code** | `paylinks.py:248-254` |

### Low

| # | Problem | How sure |
|---|---|---|
| L1 | **Input that crashes a page ("Internal Server Error") or saves nonsense.** Seen: a bill amount of -500, 1e30 or NaN; a payment of NaN; credit days of -400 accepted on edit; a username with "é"; `/messages/sent?page=10^20`. In the code: the import crashes on NaN, a fake .xlsx, a huge CSV field or a blank header in a leads file; long text and huge amounts crash only on Postgres (online); catalogue or photo file names in Hindi fail to open. | Seen + Code |
| L2 | **No security headers (CSP, frame-ancestors, nosniff, HSTS).** Also, `/docs`, `/redoc` and `/openapi.json` list every route without a login. | Seen |
| L3 | **A session can't be ended from elsewhere.** It slides forward with use, and changing the password doesn't log others out. | Code |
| L4 | **Duplicate sends.** *Send now* / *Send bill* pressed twice sends twice. A "failed" report from the demo sender after a message was sent puts it back in the queue (sent twice). | Code |
| L5 | **A Busy upload overwrites a phone number the owner corrected,** so reminders go to the old (wrong) number. | Code |
| L6 | **Old pay links stay open.** They keep showing the old amount and QR after the bill is paid another way. `/pay/return` calls Razorpay on every visit. | Code |
| L7 | **Webhooks are too open in development.** The Meta webhook accepts unsigned posts locally (Seen), and the Telegram webhook stays open in polling mode. | Seen / Code |
| L8 | **The WhatsApp demo sender is given every secret** in the app's environment. Its callback queue has no limit, and it isn't restarted if it crashes. | Code |
| L9 | **Imports and uploads block the whole app while they run** (blocking code in `async` routes). | Code |
| L10 | **Production protections switch off if `APP_ENV` isn't exactly `production`** (for example, a typo on Render). | Code |
| L11 | **Small issues:** GET pages that call Razorpay or create Telegram codes; `?error=` text shown in the app; long flash messages can log you out; the pay page reveals a customer name to anyone the link is forwarded to. | Code |

### Info
- **Telegram webhook secret:** Render's `generateValue` may not suit Telegram's `secret_token`.
- **Outdated comments:** two say the demo sender can run online.
- **Old versions:** Python 3.11.10, jinja2, tzdata.
- **Bot token:** it could appear in a network error message.
- **Live updates:** the live-update watcher can stick after more than 100 changes at once.
- **Login session:** it isn't renewed when you log in.

### Checked and fine
- Every form that changes something needs both a login and a CSRF token.
- Session cookies are HttpOnly, SameSite=Lax, and Secure online.
- Production refuses to start with weak secrets or with the demo sender switched on.
- The tick endpoint's secret is checked safely.
- No SQL injection: all queries go through the ORM.
- No path traversal: files are stored in the database.
- Uploaded photos are re-encoded and PDFs must really be PDFs, so no HTML or SVG is served.
- Text is escaped everywhere except M1.
- **Razorpay:**
  - the webhook is signed;
  - `/pay/return` asks Razorpay for the status instead of trusting the URL;
  - a link payment can't be recorded twice (guarded update);
  - live keys are refused.
- The demo sender listens on 127.0.0.1 only, with a secret.
- `.env`, the databases and the WhatsApp login folder are not in git, and never were.

## Plan to fix

Each phase is a separate change with its own tests, committed locally.

**Phase 1: money and data can't be damaged** (H1, M4, M5, M6, L5, L4, M11)

> **Done (17 Dec 2026).** What was built, briefly:
> - **Busy upload:** bills missing from a full upload are marked paid by themselves only when every row was
>   read and at most 5 bills (or 20% of open bills) are missing. Otherwise the upload waits on its own page
>   (Settings → Busy uploads → *Check N bills*) with the list and a *Yes, mark these paid* button. The latest
>   upload can be undone: the bills are unpaid again, and thank-you / reorder messages it caused are stopped
>   if they haven't gone out.
> - **Uploads** never move a bill to another customer (a row error instead) and never overwrite a phone
>   number (a different one is listed after the upload).
> - **Bill PDFs:** the whole file name being the bill number wins; otherwise only numbers of 3+ digits in the
>   name count, and a name that could be two bills is listed to rename, not attached.
> - **Payments:** a guarded `UPDATE` never lets a bill be paid past its amount, the same payment entered
>   twice within 90 seconds is refused, and buttons switch off for a few seconds after a press.
> - **Sending:** *Send reminder now* / *Send bill* refuse a repeat within 2 minutes (unless the first one
>   failed), queued messages are claimed before sending, and a late "failed" report from the WhatsApp demo
>   number no longer queues an already-sent message again.
> - **Pay links:** one bad link is logged and skipped; only Razorpay being down stops the round.
> - Tests: `tests/test_phase1_safety.py`; migration `0011_safer_busy_uploads`.
1. **Busy upload** (H1):
   - The "mark missing bills paid" step runs only when every row was read.
   - The upload shows a check page: "N bills (₹X) will be marked paid. Confirm".
   - It refuses more than about 20% of open bills unless confirmed.
   - Add **Undo this upload** for its import receipts.
2. **Bills moved or overwritten by an upload** (M6, L5):
   - A bill number that belongs to another customer, or was entered by hand, becomes a row error instead of being moved.
   - Phone numbers are only filled when empty; a different number is listed for review.
3. **Bill PDF matching** (M5): exact file-name matches first; ambiguous matches are listed, not attached; short numbers match only exactly.
4. **Payments recorded twice** (M4): the bill row is locked, or `amount_paid` is updated with a guarded `UPDATE` (no double recording). Buttons are disabled after a click, and a one-time token is added to the quick-pay and payment forms.
5. **Duplicate sends** (L4):
   - *Send now* / *Send bill* refuse a repeat within 2 minutes.
   - A "failed" report re-queues only messages still `sending`.
   - Messages are claimed with `UPDATE … WHERE status='queued'`.
6. **Pay-link checks** (M11): one bad link is skipped and marked, and the rest are still checked.

**Phase 2: login and web hardening** (H2, M1, M3, L2, L3, L1 login part)

> **Done (17 Dec 2026).**
> - **Login:** 5 free tries per IP and per username, then a wait that starts at 30 seconds and doubles up to
>   15 minutes. Failures are logged. Online, the client IP is the last `X-Forwarded-For` entry (the one
>   Render adds). Passwords are compared as bytes, and production needs a password of 14+ characters.
> - **Sessions:** a fresh session at login. It holds the login time and a mark of the password, so it ends
>   after 12 hours or when the password changes.
> - **Pages:** no inline scripts are left (`early.js`, `data-confirm` / `data-autosubmit` / `data-copy-from`
>   handled in `theme.js`). CSP is `script-src 'self'`, with `frame-ancestors 'none'`, nosniff, a
>   Referrer-Policy, a Permissions-Policy, and HSTS online. `/docs`, `/redoc` and `/openapi.json` are off.
> - **Request size:** 64 KB for forms, 25 MB for uploads (60 MB for bill PDFs), 1 MB for webhooks. Checked
>   before the body is read, chunked bodies included. CSRF says 403 before reading a form when there's no
>   session.
> - FastAPI 0.124.4 / Starlette 0.50.0 (CVE fixes).
> - Tests: `tests/test_phase2_web.py`.
1. **Login limits** (H2):
   - 5 tries, then an increasing wait, per IP and per username; failures are logged.
   - Online, the client IP comes only from Render's proxy (not `--forwarded-allow-ips '*'`).
   - The password minimum becomes 14 characters.
2. **XSS** (M1): the Remove confirm reads `data-confirm` from a static script, and the inline handler is removed.
3. **Security headers** (L2): CSP without inline scripts (move the 3 small inline scripts to files), `frame-ancestors 'none'`, nosniff, Referrer-Policy and HSTS online. `/docs`, `/redoc` and `/openapi.json` are turned off.
4. **Request size and versions** (M3):
   - A middleware refuses bodies over 64 KB (25 MB on upload routes), checked before any form is read.
   - CSRF returns 403 before reading the form when there's no session.
   - Upgrade FastAPI/Starlette to versions with the CVE fixes (Starlette ≥ 0.49.1).
5. **Sessions** (L3):
   - The session stores the login time and a fingerprint of the password; it ends after 12 hours or when the password changes.
   - A new session is made at login.
   - Comparisons are done on bytes, so "é" no longer crashes the login.

**Phase 3: the local run can't touch real things** (H3, M9, M10, L7, L8, L10)

> **Done (17 Dec 2026).**
> - **WhatsApp Business:** `run_local.py` uses test mode (dryrun) unless started with `--meta`. Sample
>   customers have numbers that can't exist (91000000xx).
> - **Secrets:** when `SESSION_SECRET` or `ADMIN_PASSWORD` is a default or weak in development, the app makes
>   random ones in `prototype/.local-secrets.json` (gitignored) and `run_local.py` prints the password. The
>   app doesn't write to `.env`. The demo sender uses the same file.
> - **Hosts:** the app only answers to 127.0.0.1, localhost and the `APP_URL` host in development
>   (`EXTRA_HOSTS` adds more). The demo sender only answers to 127.0.0.1 / localhost (421 otherwise).
> - **Live system:** outside production a non-SQLite database is refused unless `ALLOW_SHARED_DB=1`. Local
>   Telegram polling leaves a bot alone when the online app has set a webhook, unless `TELEGRAM_TAKE_BOT=1`.
> - **Webhooks:** unsigned Meta webhooks get 503 unless `ALLOW_UNSIGNED_WEBHOOKS=1`; non-JSON gets 415.
>   `/webhooks/telegram` is 404 unless Telegram is in webhook mode.
> - **Demo sender:** starts with only the variables it needs, keeps at most 500 callbacks, and is restarted
>   if it stops (at most 5 times an hour).
> - **Production:** Render, any `APP_ENV` other than development/dev/local/test, or (with no `APP_ENV`) a
>   Postgres database.
> - Tests: `tests/test_phase3_local.py`.
1. **Real WhatsApp sends from a local run** (H3):
   - `run_local.py` forces WhatsApp Business into test mode (dryrun) unless started with `--meta`.
   - The sample customers get clearly fake numbers.
2. **Default secrets and DNS rebinding** (M9):
   - The first run writes a random `SESSION_SECRET`, `WAWEB_SECRET` and admin password into `.env`, and shows the password once.
   - Known default secrets are refused everywhere.
   - The app (TrustedHost) and the demo sender only answer to `127.0.0.1` / `localhost`.
3. **Touching the live system** (M10):
   - Outside production, the app refuses a non-SQLite database unless `ALLOW_SHARED_DB=1` is set.
   - Polling checks `getWebhookInfo` and refuses to take a bot that has a webhook.
   - The README and deploy docs are fixed.
4. **Development webhooks** (L7):
   - Unsigned Meta webhooks are refused unless `ALLOW_UNSIGNED_WEBHOOKS=1` is set, and must be JSON.
   - `/webhooks/telegram` returns 404 in polling mode.
5. **The demo sender** (L8):
   - It starts with only the variables it needs.
   - Its callback queue is capped, and it is restarted if it stops.
6. **Production detection** (L10): Render (the `RENDER` variable) or a Postgres URL also counts as production.

**Phase 4: input checks everywhere** (L1, M8, L9)

> **Done (17 Dec 2026).**
> - **Amounts:** one `parse_money` refuses NaN, infinity, negatives and anything over ₹9,99,99,99,999.99, for
>   bills, payments, products and imports.
> - **Days, dates, pages:** credit days 0–365; new bill dates within 2 years of today; page numbers clamped.
> - **Text:** over-long text is cut to the column size just before it is saved; imports give a row error for
>   an over-long bill number or name.
> - **Imports:** a savepoint per row, so a database error is a row error. A fake xlsx, a bad CSV or blank
>   headers give a clear message.
> - **Big files:** at most 20,000 rows × 60 columns; photos only JPEG/PNG/WebP up to 40 MP; uploads read
>   only up to their limit. The heavy work runs off the main loop.
> - **Downloads:** ASCII file name plus UTF-8 `filename*`.
> - Tests: `tests/test_phase4_inputs.py`.
1. **Amounts:**
   - One `parse_money` rejects NaN and Infinity, and anything over ₹99,99,99,999.99 (the column limit).
   - It's used for bills, payments, products and message amounts.
   - The new-bill form shows the error instead of crashing.
2. **Credit days and dates:**
   - Credit days must be 0–365 everywhere (edit, import).
   - Bill dates must be within ±2 years of today.
   - A huge page number is clamped.
3. **Text length:** one helper checks text against the column sizes (names, codes, areas, tags, bill numbers, file names).
4. **Imports:**
   - Each row is wrapped, so a database error becomes a row error.
   - Fake xlsx, CSV and NaN errors become clear messages.
   - Blank headers in a leads file are handled.
5. **Big files** (M8):
   - Spreadsheets: at most 20,000 rows × 60 columns are read.
   - Photos: Pillow is limited to JPEG/PNG/WebP and 40 MP.
   - Uploads: read only up to the size limit.
6. **Download names:** file names in downloads are made ASCII-safe, with a UTF-8 `filename*`.
7. **Blocking work** (L9): imports and uploads run off the main loop (plain `def` routes or a thread pool).

**Phase 5: Telegram, consent and pay links** (M2, M7, L6, L11)

> **Done (17 Dec 2026).**
> - **Telegram:** an invite link is made only by pressing *Make an invite link* (POST). It works once. A
>   connected customer must be disconnected first, and the old chat is told.
> - **Leads:** a list import never switches offers on for someone already there (said stop, or a
>   customer). The result says how many were left as they were.
> - **Pay links:** a link asking for more than the customer still owes is closed by the regular tick
>   (Razorpay links are cancelled through the API first). The app's own pay pages close after 30 days, and
>   the pay page no longer shows the customer's name. `/pay/return` and the payments page check Razorpay
>   at most every 30 / 60 seconds per link.
> - **Errors:** shown as a flash message on the next page, not in the URL. Flash text is capped at 400
>   characters.
> - Tests: `tests/test_phase5_links.py`.
1. **Telegram invite codes** (M2):
   - The code is used up when it connects.
   - A connected customer must be disconnected by the owner before re-linking.
   - The old chat is told when the connection changes.
   - Codes are made only by POST.
2. **Offers consent** (M7): leads never switch offers back on for an existing person. They're reported as "skipped: opted out / already a customer".
3. **Pay links** (L6):
   - When a customer's balance changes, their open pay links are closed (Razorpay links are cancelled through the API).
   - The app's own pay pages expire after 30 days.
   - `/pay/return` checks Razorpay at most once every 30 seconds per link.
4. **Small issues** (L11):
   - Errors are passed as codes, not free text in the URL.
   - Flash messages are shortened.
   - The payments page checks Razorpay at most once a minute.

**Phase 6: tidy-up** (Info): Telegram secret format, outdated comments, Python/jinja2/tzdata versions, bot-token-safe errors, the live-update watcher fix.

> **Done (17 Dec 2026).** A Telegram webhook secret with characters Telegram refuses is turned into a safe
> one. The bot token is hidden in error messages. Live updates page by (time, id), so rows saved in the same
> second aren't missed, and the watcher's memory is capped. jinja2 3.1.6, tzdata 2026.6, python-multipart
> 0.0.35; Render uses Python 3.11.14. Tests: `tests/test_phase6_tidy.py`.

Suggested order: Phase 1 and the H3 part of Phase 3 first (they protect money and real customers), then Phase 2 before the app goes online for real, then 4, 5 and 6.
