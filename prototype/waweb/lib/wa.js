// The WhatsApp connection (Baileys): logging in by QR code, sending, receipts and replies.

import makeWASocket, { DisconnectReason, isJidBroadcast, isJidGroup, isJidNewsletter, isJidStatusBroadcast, isLidUser, isPnUser, jidNormalizedUser } from 'baileys'
import QRCode from 'qrcode'

// WhatsApp's message status numbers -> the app's words
const STATUS = { 0: 'failed', 2: 'sent', 3: 'delivered', 4: 'read', 5: 'read' }

// Chats the app never uses: groups, broadcast lists, status updates and channels. Ignoring them means WhatsApp's
// traffic for them is never decrypted or stored, which on a personal number is most of it (and online the free
// server has only 512 MB and a slice of a CPU).
export const ignoredJid = jid => Boolean(isJidGroup(jid) || isJidBroadcast(jid) || isJidStatusBroadcast(jid) || isJidNewsletter(jid))

export const phoneFromJid = jid => (jid || '').split('@')[0].split(':')[0].replace(/\D/g, '')

function textOf(message) {
  const m = message || {}
  const inner = m.ephemeralMessage?.message || m.viewOnceMessage?.message || m
  return inner.conversation || inner.extendedTextMessage?.text || inner.imageMessage?.caption
    || inner.videoMessage?.caption || inner.documentMessage?.caption || inner.buttonsResponseMessage?.selectedDisplayText
    || inner.listResponseMessage?.title || (Object.keys(inner)[0] ? `[${Object.keys(inner)[0].replace(/Message$/, '')}]` : '')
}

export class WhatsApp {
  constructor({ store, logger, notify }) {
    this.store = store
    this.logger = logger
    this.notify = notify            // (payload) => void : sends a callback to the app
    this.state = 'starting'         // starting | qr | connecting | open | logged_out | replaced
    this.qrDataUrl = null
    this.me = null
    this.sock = null
    this.retry = 0
    this.sentIds = new Map()        // WhatsApp message id -> app ref (for receipts); newest 5000
    this.checked = new Map()        // phone -> WhatsApp jid (or null when not on WhatsApp)
  }

  isReady() { return this.state === 'open' }

  setState(state) {
    if (state !== this.state) {
      this.state = state
      this.logger.info({ state }, 'whatsapp state')
      this.notify({ type: 'connection', state, me: this.me })
    }
  }

  async start() {
    const { state, saveCreds } = await this.store.authState()
    const sock = makeWASocket({
      auth: state,
      logger: this.logger.child({ module: 'baileys' }, { level: process.env.WAWEB_BAILEYS_LOG_LEVEL || 'warn' }),
      markOnlineOnConnect: false,  // the phone keeps getting notifications, and it looks less like a bot
      syncFullHistory: false,
      // Never download old chats: the app only needs new messages, and a linked phone's recent history can be
      // tens of MB, more than the free server's memory holds
      shouldSyncHistoryMessage: () => false,
      shouldIgnoreJid: ignoredJid,
      generateHighQualityLinkPreview: false,
    })
    this.sock = sock
    sock.ev.on('creds.update', saveCreds)
    sock.ev.on('connection.update', update => this.onConnection(update, sock))
    sock.ev.on('messages.update', updates => this.onMessageUpdates(updates))
    sock.ev.on('messages.upsert', event => this.onIncoming(event))
  }

  async onConnection({ connection, lastDisconnect, qr }, sock) {
    if (sock !== this.sock) return
    if (qr) {
      this.qrDataUrl = await QRCode.toDataURL(qr, { margin: 1, width: 280 })
      this.setState('qr')
      this.logger.info('Scan the QR code on the dashboard: Settings -> WhatsApp demo number')
    }
    if (connection === 'connecting' && this.state !== 'qr') this.setState('connecting')
    if (connection === 'open') {
      this.retry = 0
      this.qrDataUrl = null
      this.me = phoneFromJid(sock.user?.id)
      this.setState('open')
    }
    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode
      this.sock = null
      if (code === DisconnectReason.loggedOut) {
        this.logger.warn('Logged out from the phone: clearing the login, a new QR code follows')
        this.me = null
        await this.store.clearAuth()
        this.setState('logged_out')
        setTimeout(() => this.start(), 1000)
      } else if (code === DisconnectReason.connectionReplaced) {
        this.setState('replaced') // another copy of this program uses the same login: don't fight it
      } else {
        const delay = code === DisconnectReason.restartRequired ? 0 : Math.min(60000, 2000 * 2 ** this.retry++)
        this.setState('connecting')
        setTimeout(() => this.start(), delay)
      }
    }
  }

  async logout() {
    if (this.sock) {
      try { await this.sock.logout() } catch (err) { this.logger.warn({ err }, 'logout') }
    } else {
      await this.store.clearAuth()
      this.setState('logged_out')
      setTimeout(() => this.start(), 500)
    }
  }

  async jidFor(phone) {
    if (!this.checked.has(phone)) {
      const [found] = await this.sock.onWhatsApp(phone)
      this.checked.set(phone, found?.exists ? found.jid : null)
    }
    return this.checked.get(phone)
  }

  /** Sends one job like a person would: open the chat, type for a moment, send. Throws on failure. */
  async send(job, typingMs) {
    if (!this.isReady()) throw new Error('WhatsApp demo number disconnected')
    const jid = await this.jidFor(job.to)
    if (!jid) throw new Error(`${job.to} is not on WhatsApp`)
    await this.sock.presenceSubscribe(jid).catch(() => {})
    await this.sock.sendPresenceUpdate('composing', jid)
    await new Promise(resolve => setTimeout(resolve, typingMs))
    await this.sock.sendPresenceUpdate('paused', jid)

    let content
    if (job.media) {
      const data = Buffer.from(job.media, 'base64')
      content = job.mime?.startsWith('image/')
        ? { image: data, mimetype: job.mime, caption: job.text }
        : { document: data, mimetype: job.mime || 'application/pdf', fileName: job.filename || 'file.pdf', caption: job.text }
    } else {
      content = { text: job.text }
    }
    const sent = await this.sock.sendMessage(jid, content)
    const id = sent?.key?.id
    if (id) {
      this.sentIds.set(id, job.ref)
      if (this.sentIds.size > 5000) this.sentIds.delete(this.sentIds.keys().next().value)
    }
    this.notify({ type: 'status', id: job.ref, status: 'sent' })
  }

  onMessageUpdates(updates) {
    for (const { key, update } of updates) {
      if (!key?.fromMe || update?.status === undefined || update.status === null) continue
      const ref = this.sentIds.get(key.id)
      const status = STATUS[update.status]
      if (ref && status) this.notify({ type: 'status', id: ref, status, error: status === 'failed' ? 'WhatsApp could not deliver it' : undefined })
    }
  }

  onIncoming({ messages, type }) {
    if (type !== 'notify') return
    for (const msg of messages) {
      const key = msg.key || {}
      const jid = key.remoteJid
      if (key.fromMe || !jid || ignoredJid(jid)) continue
      // Newer WhatsApp hides the number behind a "LID"; the phone number then comes as the alternative id.
      const pnJid = isPnUser(jid) ? jid : (isLidUser(jid) && key.remoteJidAlt && isPnUser(key.remoteJidAlt) ? key.remoteJidAlt : null)
      if (!pnJid) continue
      const text = textOf(msg.message)
      if (!text) continue
      // Passed on only: never marked read, since the demo number is often someone's own phone and its owner
      // should still see their other chats as unread. The app ignores senders who are not customers.
      this.notify({ type: 'inbound', from: phoneFromJid(jidNormalizedUser(pnJid)), text, id: key.id, name: msg.pushName || null })
    }
  }
}
