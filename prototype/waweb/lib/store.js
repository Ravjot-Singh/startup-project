// Where the WhatsApp login (and the day's message count) is kept.
//
//   files     prototype/waweb/auth/  (on a computer)
//   Postgres  table waweb_auth       (online: the free host wipes its disk on every restart)

import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { BufferJSON, initAuthCreds, proto, useMultiFileAuthState } from 'baileys'

// ---------- small key-value stores ----------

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

export class PgKV {
  constructor(pool) { this.pool = pool }
  async init() {
    await this.pool.query('CREATE TABLE IF NOT EXISTS waweb_auth (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
  }
  async get(key) {
    const r = await this.pool.query('SELECT value FROM waweb_auth WHERE key = $1', [key])
    return r.rows.length ? JSON.parse(r.rows[0].value, BufferJSON.reviver) : null
  }
  async set(key, value) {
    if (value === null || value === undefined) {
      await this.pool.query('DELETE FROM waweb_auth WHERE key = $1', [key])
      return
    }
    await this.pool.query(
      'INSERT INTO waweb_auth (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value',
      [key, JSON.stringify(value, BufferJSON.replacer)])
  }
  async clearAuth() {
    await this.pool.query("DELETE FROM waweb_auth WHERE key LIKE 'auth:%'")
  }
}

// ---------- the login ----------

async function pgAuthState(kv) {
  const creds = (await kv.get('auth:creds')) || initAuthCreds()
  return {
    state: {
      creds,
      keys: {
        get: async (type, ids) => {
          const data = {}
          await Promise.all(ids.map(async id => {
            let value = await kv.get(`auth:${type}:${id}`)
            if (type === 'app-state-sync-key' && value) value = proto.Message.AppStateSyncKeyData.fromObject(value)
            if (value !== null && value !== undefined) data[id] = value
          }))
          return data
        },
        set: async data => {
          for (const type in data) {
            for (const id in data[type]) await kv.set(`auth:${type}:${id}`, data[type][id] || null)
          }
        },
        clear: async () => {
          await kv.pool.query("DELETE FROM waweb_auth WHERE key LIKE 'auth:%' AND key <> 'auth:creds'")
        },
      },
    },
    saveCreds: () => kv.set('auth:creds', creds),
  }
}

/**
 * @returns {Promise<{authState: () => Promise<{state, saveCreds}>, clearAuth: () => Promise<void>, kv}>}
 */
export async function openStore({ authDbUrl, folder }) {
  if (authDbUrl) {
    const { default: pg } = await import('pg')
    const pool = new pg.Pool({ connectionString: authDbUrl, max: 3, ssl: /sslmode=require|neon\.tech/.test(authDbUrl) ? { rejectUnauthorized: false } : undefined })
    const kv = new PgKV(pool)
    await kv.init()
    return { kv, authState: () => pgAuthState(kv), clearAuth: () => kv.clearAuth(), where: 'Postgres (waweb_auth table)' }
  }
  const authFolder = join(folder, 'auth')
  const kv = new FileKV(join(folder, 'state'))
  return {
    kv,
    authState: () => useMultiFileAuthState(authFolder),
    clearAuth: () => rm(authFolder, { recursive: true, force: true }),
    where: authFolder,
  }
}
