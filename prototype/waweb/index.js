// DuesDost's unofficial WhatsApp sender, for TESTING AND DEMOS (Baileys, WhatsApp Web protocol).
//
// This is against WhatsApp's terms: log in only with a spare demo number, never the business's real one.
// To keep that number safe it sends one message at a time with random pauses, shows "typing...",
// has a daily limit, and the app only lets it write to people who wrote to it first.
//
// The app (prototype/app) starts it and stops it (WAWEB_AUTOSTART), on a computer and online alike. It listens
// only on 127.0.0.1, so online it is reachable from the app in the same container and from nowhere else.
// The login is kept in files on a computer and in the app's database online (WAWEB_STORE, lib/store.js).
// To run it yourself: cd prototype/waweb && npm install && npm start
//
// HTTP API (every call needs the X-Waweb-Secret header, except /health):
//   GET  /health   {ok}
//   GET  /status   {state, me, qr_data_url, sent_today, queued, hard_cap}
//   POST /send     {ref, to, text, media_b64?, mime?, filename?, min_gap?, max_gap?, daily_cap?} -> 202 {accepted, id}
//   POST /logout   log out of WhatsApp (a new QR code follows)
// It calls back APP_URL/webhooks/waweb with {type: status|inbound|connection, ...}.

import { createHash, timingSafeEqual } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseEnv } from 'node:util'
import pino from 'pino'

import { SendQueue, typingMs } from './lib/queue.js'
import { openStore } from './lib/store.js'
import { WhatsApp } from './lib/wa.js'

const HERE = dirname(fileURLToPath(import.meta.url))
const ENV_FILE = join(HERE, '..', '.env') // the same settings file as the app
// Only the settings this program uses are taken from .env (never the bot token, database URL or payment keys).
// Started by the app, it gets them from the app instead and doesn't read .env at all.
const WANTED = ['SESSION_SECRET', 'WAWEB_SECRET', 'APP_URL', 'WAWEB_URL', 'WAWEB_HARD_DAILY_CAP', 'WAWEB_LOG_LEVEL', 'TIMEZONE', 'WAWEB_STORE']
if (process.env.WAWEB_SKIP_ENV_FILE !== '1' && existsSync(ENV_FILE)) {
  const fromFile = parseEnv(readFileSync(ENV_FILE, 'utf-8'))
  for (const name of WANTED) if (process.env[name] === undefined && fromFile[name] !== undefined) process.env[name] = fromFile[name]
}

const env = (name, fallback = '') => (process.env[name] ?? fallback).trim()
// Same rule as the app (app/config.py): the known default secret is never used; the app keeps a random one
// in .local-secrets.json
const WEAK = new Set(['', 'change-me', 'dev-secret-change-me', 'change-me-to-a-long-random-string', 'admin', 'password'])
let sessionSecret = env('SESSION_SECRET')
if (WEAK.has(sessionSecret)) {
  try { sessionSecret = JSON.parse(readFileSync(join(HERE, '..', '.local-secrets.json'), 'utf-8')).session_secret || '' } catch { sessionSecret = '' }
}
// Same rule as the app (app/config.py): empty = derived from SESSION_SECRET, which both read from .env
const SECRET = env('WAWEB_SECRET') || createHash('sha256').update(`waweb:${sessionSecret}`).digest('hex').slice(0, 40)
if (!env('WAWEB_SECRET') && !sessionSecret) {
  console.error('No secret to share with the app: start the app first (it makes one), or set WAWEB_SECRET in .env')
  process.exit(1)
}
const APP_URL = env('APP_URL', 'http://127.0.0.1:8000').replace(/\/$/, '')
const ownUrl = new URL(env('WAWEB_URL', 'http://127.0.0.1:8100'))
const PORT = Number(ownUrl.port || 8100)
const HOST = '127.0.0.1' // the app next to it only: never reachable from outside
const HARD_CAP = Number(env('WAWEB_HARD_DAILY_CAP', '100'))
const TIME_ZONE = env('TIMEZONE', 'Asia/Kolkata')
const STORE_MODE = env('WAWEB_STORE', 'file') === 'app' ? 'app' : 'file'
const MAX_BODY = 30 * 1024 * 1024

const logger = pino({ level: env('WAWEB_LOG_LEVEL', 'info'), base: undefined })

// ---------- callbacks to the app (retried, so a restart of the app loses nothing) ----------

const outbox = []
const OUTBOX_MAX = 500 // the app is down for long: keep the newest reports, not an ever-growing list
let flushing = false

function notify(payload) {
  outbox.push({ payload, tries: 0 })
  if (outbox.length > OUTBOX_MAX) logger.warn({ dropped: outbox.splice(1, outbox.length - OUTBOX_MAX).length }, 'callback queue full')
  flush()
}

async function flush() {
  if (flushing) return
  flushing = true
  try {
    while (outbox.length) {
      const item = outbox[0]
      try {
        const res = await fetch(`${APP_URL}/webhooks/waweb`, {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'x-waweb-secret': SECRET },
          body: JSON.stringify(item.payload),
          signal: AbortSignal.timeout(15000),
        })
        if (res.status >= 500) throw new Error(`app answered ${res.status}`)
        if (res.status >= 400) logger.warn({ status: res.status, type: item.payload.type }, 'app refused callback')
        outbox.shift()
      } catch (err) {
        item.tries += 1
        if (item.tries >= 8) {
          logger.error({ err: err.message, payload: item.payload.type }, 'giving up on a callback')
          outbox.shift()
        } else {
          await new Promise(resolve => setTimeout(resolve, Math.min(60000, 1000 * 2 ** item.tries)))
        }
      }
    }
  } finally {
    flushing = false
  }
}

// ---------- WhatsApp + the sending queue ----------

const store = await openStore({ folder: HERE, mode: STORE_MODE, appUrl: APP_URL, secret: SECRET, logger })
logger.info({ where: store.where }, 'login is kept in')
const wa = new WhatsApp({ store, logger, notify })
const queue = new SendQueue({
  send: job => wa.send(job, typingMs(job.text)),
  onFailed: (job, error) => notify({ type: 'status', id: job.ref, status: 'failed', error }),
  isReady: () => wa.isReady(),
  counterStore: { get: () => store.kv.get('sent-today'), set: v => store.kv.set('sent-today', v) },
  hardCap: HARD_CAP,
  timeZone: TIME_ZONE,
})
await queue.load()
await wa.start()

// ---------- HTTP API ----------

function authorized(req) {
  const given = Buffer.from(String(req.headers['x-waweb-secret'] || ''))
  const expected = Buffer.from(SECRET)
  return given.length === expected.length && timingSafeEqual(given, expected)
}

function reply(res, status, body) {
  res.writeHead(status, { 'content-type': 'application/json' })
  res.end(JSON.stringify(body))
}

async function readJson(req) {
  let size = 0
  const chunks = []
  for await (const chunk of req) {
    size += chunk.length
    if (size > MAX_BODY) throw Object.assign(new Error('too large'), { status: 413 })
    chunks.push(chunk)
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf-8') || '{}')
  } catch {
    throw Object.assign(new Error('invalid JSON'), { status: 400 })
  }
}

// Only this computer's own names: stops a web page elsewhere reaching the sender through DNS rebinding
const OWN_HOSTS = new Set([`127.0.0.1:${PORT}`, `localhost:${PORT}`])

const server = createServer(async (req, res) => {
  try {
    if (!OWN_HOSTS.has(String(req.headers.host || '').toLowerCase())) return reply(res, 421, { error: 'wrong host' })
    const path = new URL(req.url, 'http://x').pathname
    if (req.method === 'GET' && path === '/health') return reply(res, 200, { ok: true })
    if (!authorized(req)) return reply(res, 401, { error: 'bad secret' })

    if (req.method === 'GET' && path === '/status') {
      return reply(res, 200, {
        state: wa.state, me: wa.me, qr_data_url: wa.qrDataUrl,
        sent_today: queue.sentToday(), queued: queue.pending, hard_cap: HARD_CAP,
      })
    }
    if (req.method === 'POST' && path === '/send') {
      const body = await readJson(req)
      const to = String(body.to || '').replace(/\D/g, '')
      if (!body.ref || to.length < 10 || !(body.text || body.media_b64)) return reply(res, 400, { error: 'ref, to and text are required' })
      if (!wa.isReady()) return reply(res, 503, { error: wa.state === 'qr' ? 'not logged in: scan the QR code in Settings' : `not connected (${wa.state})` })
      const refused = await queue.add({
        ref: String(body.ref), to, text: String(body.text || ''), media: body.media_b64 || null,
        mime: body.mime, filename: body.filename, minGap: body.min_gap ?? 8, maxGap: body.max_gap ?? 20, dailyCap: body.daily_cap,
      })
      if (refused) return reply(res, 429, { error: refused })
      return reply(res, 202, { accepted: true, id: String(body.ref), queued: queue.pending })
    }
    if (req.method === 'POST' && path === '/logout') {
      await wa.logout()
      return reply(res, 200, { ok: true })
    }
    return reply(res, 404, { error: 'not found' })
  } catch (err) {
    logger.error({ err: err.message }, 'request failed')
    return reply(res, err.status || 500, { error: err.message })
  }
})

server.listen(PORT, HOST, () => logger.info(`WhatsApp demo sender on http://${HOST}:${PORT} (callbacks to ${APP_URL})`))

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    logger.info('stopping')
    server.close()
    try { wa.sock?.end(undefined) } catch {}
    // the last login changes reach the database first (at most 3 s)
    Promise.race([store.flush(), new Promise(resolve => setTimeout(resolve, 3000))]).finally(() => process.exit(0))
  })
}
