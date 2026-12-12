// Unofficial WhatsApp sender for TESTING AND DEMOS of the dashboard (Baileys, WhatsApp Web protocol).
//
// This is against WhatsApp's terms: log in only with a spare demo number, never the business's real one.
// To keep that number safe it sends one message at a time with random pauses, shows "typing...",
// has a daily limit, and the app only lets it write to people who wrote to it first.
//
// The app (prototype/app) starts it automatically on a computer (WAWEB_AUTOSTART). To run it yourself:
//   cd prototype/waweb && npm install && npm start
//
// HTTP API (every call needs the X-Waweb-Secret header, except /health):
//   GET  /health   {ok}
//   GET  /status   {state, me, qr_data_url, sent_today, queued, hard_cap}
//   POST /send     {ref, to, text, media_b64?, mime?, filename?, min_gap?, max_gap?, daily_cap?} -> 202 {accepted, id}
//   POST /logout   log out of WhatsApp (a new QR code follows)
// It calls back APP_URL/webhooks/waweb with {type: status|inbound|connection, ...}.

import { createHash, timingSafeEqual } from 'node:crypto'
import { existsSync } from 'node:fs'
import { createServer } from 'node:http'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import pino from 'pino'

import { SendQueue, typingMs } from './lib/queue.js'
import { openStore } from './lib/store.js'
import { WhatsApp } from './lib/wa.js'

const HERE = dirname(fileURLToPath(import.meta.url))
const ENV_FILE = join(HERE, '..', '.env') // the same settings file as the app
if (existsSync(ENV_FILE)) process.loadEnvFile(ENV_FILE)

const env = (name, fallback = '') => (process.env[name] ?? fallback).trim()
const sessionSecret = env('SESSION_SECRET', 'dev-secret-change-me')
// Same rule as the app (app/config.py): empty = derived from SESSION_SECRET, which both read from .env
const SECRET = env('WAWEB_SECRET') || createHash('sha256').update(`waweb:${sessionSecret}`).digest('hex').slice(0, 40)
const APP_URL = env('APP_URL', 'http://127.0.0.1:8000').replace(/\/$/, '')
const ownUrl = new URL(env('WAWEB_URL', 'http://127.0.0.1:8100'))
const PORT = Number(env('PORT') || ownUrl.port || 8100)
const HOST = env('PORT') ? '0.0.0.0' : '127.0.0.1' // online hosts give a PORT and need every interface
const HARD_CAP = Number(env('WAWEB_HARD_DAILY_CAP', '100'))
const TIME_ZONE = env('TIMEZONE', 'Asia/Kolkata')
const MAX_BODY = 30 * 1024 * 1024

const logger = pino({ level: env('WAWEB_LOG_LEVEL', 'info'), base: undefined })

// ---------- callbacks to the app (retried, so a restart of the app loses nothing) ----------

const outbox = []
let flushing = false

function notify(payload) {
  outbox.push({ payload, tries: 0 })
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

const store = await openStore({ authDbUrl: env('WAWEB_AUTH_DB_URL'), folder: HERE })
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

const server = createServer(async (req, res) => {
  try {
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
    setTimeout(() => process.exit(0), 300)
  })
}
