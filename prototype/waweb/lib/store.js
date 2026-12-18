// Where the WhatsApp login (and the day's message count) is kept.
//
//   file: files under prototype/waweb/auth/ and prototype/waweb/state/ (gitignored). The default on a computer.
//   app:  rows in the app's database, through the app (POST /webhooks/waweb/state/...). The default online,
//         where the disk is wiped on every restart: the login then survives restarts and redeploys.
//
// In the database every value is encrypted (AES-256-GCM) and every row is named by a keyed hash, both with keys
// derived from the secret the sender shares with the app. Whoever reads the database learns neither the
// WhatsApp keys nor whose chats they belong to.

import { createCipheriv, createDecipheriv, createHash, createHmac, randomBytes } from 'node:crypto'
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { BufferJSON, initAuthCreds, proto, useMultiFileAuthState } from 'baileys'

// ---------- a small key-value store in files ----------

export class FileKV {
  constructor(folder) { this.folder = folder }
  path(key) { return join(this.folder, `_${key.replace(/[^a-zA-Z0-9_.-]/g, '_')}.json`) }
  async get(key) {
    try { return JSON.parse(await readFile(this.path(key), 'utf-8')) } catch { return null }
  }
  async set(key, value) {
    await mkdir(this.folder, { recursive: true })
    const tmp = `${this.path(key)}.tmp`
    await writeFile(tmp, JSON.stringify(value))
    await rename(tmp, this.path(key))
  }
}

// ---------- the app's database, encrypted ----------

const BATCH = 500 // rows per call (the app takes at most 1000)

export class AppStateStore {
  /**
   * @param {object} opts
   * @param {string} opts.appUrl   the app, e.g. http://127.0.0.1:10000
   * @param {string} opts.secret   the secret shared with the app (WAWEB_SECRET)
   */
  constructor({ appUrl, secret, logger, fetchImpl = fetch, sleep = ms => new Promise(r => setTimeout(r, ms)), batchMs = 150 }) {
    if (!secret) throw new Error('no secret to encrypt the login with')
    this.appUrl = appUrl.replace(/\/$/, '')
    this.secret = secret
    this.logger = logger
    this.fetch = fetchImpl
    this.sleep = sleep
    this.encKey = createHash('sha256').update(`waweb-store:encrypt:${secret}`).digest()
    this.nameKey = createHash('sha256').update(`waweb-store:name:${secret}`).digest()
    this.cache = new Map()            // name -> value (null: known to be missing)
    this.writing = Promise.resolve()  // writes go one after another, in order
    this.batchMs = batchMs            // changes within this long go to the app together, in one call
    this.pending = new Map()          // name -> value or null, not handed to the app yet
    this.batch = null                 // resolves once the pending changes are saved
  }

  rowName(name) { return createHmac('sha256', this.nameKey).update(name).digest('hex') }

  encrypt(row, value) {
    const iv = randomBytes(12)
    const cipher = createCipheriv('aes-256-gcm', this.encKey, iv)
    cipher.setAAD(Buffer.from(row)) // a value can't be moved to another row
    const body = Buffer.concat([cipher.update(JSON.stringify(value, BufferJSON.replacer), 'utf-8'), cipher.final()])
    return Buffer.concat([iv, cipher.getAuthTag(), body]).toString('base64')
  }

  decrypt(row, text) {
    try {
      const raw = Buffer.from(text, 'base64')
      const decipher = createDecipheriv('aes-256-gcm', this.encKey, raw.subarray(0, 12))
      decipher.setAAD(Buffer.from(row))
      decipher.setAuthTag(raw.subarray(12, 28))
      const plain = Buffer.concat([decipher.update(raw.subarray(28)), decipher.final()]).toString('utf-8')
      return JSON.parse(plain, BufferJSON.reviver)
    } catch {
      // another secret (SESSION_SECRET changed) or a damaged row: as if it were never saved
      this.logger?.warn('a saved WhatsApp login value could not be read: it is ignored')
      return null
    }
  }

  async call(path, body, tries = 8) {
    for (let attempt = 1; ; attempt++) {
      try {
        const res = await this.fetch(`${this.appUrl}/webhooks/waweb/state/${path}`, {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'x-waweb-secret': this.secret },
          body: JSON.stringify(body),
          signal: AbortSignal.timeout(20000),
        })
        if (res.status >= 500) throw new Error(`app answered ${res.status}`)
        if (res.status >= 400) throw Object.assign(new Error(`app refused: ${res.status}`), { final: true })
        return await res.json()
      } catch (err) {
        if (err.final || attempt >= tries) throw err
        await this.sleep(Math.min(5000, 250 * 2 ** attempt))
      }
    }
  }

  /** {name: value or null} for these names, from memory where possible. */
  async getMany(names, tries) {
    const missing = names.filter(n => !this.cache.has(n))
    for (let i = 0; i < missing.length; i += BATCH) {
      const part = missing.slice(i, i + BATCH)
      const rows = Object.fromEntries(part.map(n => [this.rowName(n), n]))
      const { values } = await this.call('get', { keys: Object.keys(rows) }, tries)
      for (const [row, name] of Object.entries(rows)) {
        this.cache.set(name, values[row] === undefined ? null : this.decrypt(row, values[row]))
      }
    }
    return Object.fromEntries(names.map(n => [n, this.cache.get(n) ?? null]))
  }

  async get(name, tries) { return (await this.getMany([name], tries))[name] }

  /** Saves {name: value, or null to delete}. Resolves once the app has it (changes close together go in one call). */
  setMany(entries) {
    for (const n of Object.keys(entries)) {
      this.cache.set(n, entries[n] ?? null)
      this.pending.set(n, entries[n] ?? null)
    }
    if (!this.batch) {
      this.batch = this.sleep(this.batchMs).then(() => {
        const changes = [...this.pending]
        this.pending = new Map()
        this.batch = null
        if (!changes.length) return this.writing // cleared meanwhile
        const payload = changes.map(([n, value]) => {
          const row = this.rowName(n)
          return [row, value == null ? null : this.encrypt(row, value)]
        })
        const job = this.writing.then(async () => {
          for (let i = 0; i < payload.length; i += BATCH) {
            await this.call('set', { values: Object.fromEntries(payload.slice(i, i + BATCH)) })
          }
        })
        this.writing = job.catch(err => this.logger?.error({ err: err.message }, 'could not save the WhatsApp login'))
        return job
      })
    }
    return this.batch
  }

  set(name, value) { return this.setMany({ [name]: value }) }

  async clear() {
    this.cache.clear()
    this.pending.clear()
    const job = this.writing.then(() => this.call('clear', {}))
    this.writing = job.catch(err => this.logger?.error({ err: err.message }, 'could not clear the WhatsApp login'))
    return job
  }

  /** Waits for the saves already asked for (on the way out). */
  async flush() {
    if (this.batch) await this.batch.catch(() => {})
    await this.writing
  }
}

/** Baileys' login state ({state, saveCreds}) kept in an AppStateStore, like useMultiFileAuthState does in files. */
export async function appAuthState(db) {
  const creds = (await db.get('creds', 40)) || initAuthCreds() // the app may still be starting: wait for it
  return {
    state: {
      creds,
      keys: {
        get: async (type, ids) => {
          const found = await db.getMany(ids.map(id => `${type}-${id}`))
          const data = {}
          for (const id of ids) {
            let value = found[`${type}-${id}`]
            if (type === 'app-state-sync-key' && value) value = proto.Message.AppStateSyncKeyData.fromObject(value)
            data[id] = value ?? undefined
          }
          return data
        },
        set: async data => {
          const entries = {}
          for (const type of Object.keys(data)) {
            for (const id of Object.keys(data[type])) entries[`${type}-${id}`] = data[type][id] ?? null
          }
          await db.setMany(entries)
        },
      },
    },
    saveCreds: () => db.set('creds', creds),
  }
}

// ---------- the login ----------

/**
 * @returns {Promise<{authState: () => Promise<{state, saveCreds}>, clearAuth: () => Promise<void>, kv, where: string, flush: () => Promise<void>}>}
 */
export async function openStore({ folder, mode = 'file', appUrl, secret, logger }) {
  if (mode === 'app') {
    const db = new AppStateStore({ appUrl, secret, logger })
    return {
      kv: { get: key => db.get(`state:${key}`, 40), set: (key, value) => db.set(`state:${key}`, value) },
      authState: () => appAuthState(db),
      clearAuth: () => db.clear(),
      flush: () => db.flush(),
      where: 'the app database (encrypted)',
    }
  }
  const authFolder = join(folder, 'auth')
  return {
    kv: new FileKV(join(folder, 'state')),
    authState: () => useMultiFileAuthState(authFolder),
    clearAuth: () => rm(authFolder, { recursive: true, force: true }),
    flush: async () => {},
    where: authFolder,
  }
}
