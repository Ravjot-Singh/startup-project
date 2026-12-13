// Where the WhatsApp login (and the day's message count) is kept: files under prototype/waweb/auth/ and
// prototype/waweb/state/ (gitignored). The demo sender runs only on your own computer, never online.

import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { useMultiFileAuthState } from 'baileys'

// ---------- a small key-value store ----------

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

// ---------- the login ----------

/**
 * @returns {Promise<{authState: () => Promise<{state, saveCreds}>, clearAuth: () => Promise<void>, kv}>}
 */
export async function openStore({ folder }) {
  const authFolder = join(folder, 'auth')
  const kv = new FileKV(join(folder, 'state'))
  return {
    kv,
    authState: () => useMultiFileAuthState(authFolder),
    clearAuth: () => rm(authFolder, { recursive: true, force: true }),
    where: authFolder,
  }
}
