import assert from 'node:assert/strict'
import { test } from 'node:test'

import { initAuthCreds } from 'baileys'

import { AppStateStore, appAuthState } from '../lib/store.js'

/** A stand-in for the app's /webhooks/waweb/state endpoints, keeping rows in a Map. */
function fakeApp({ failFirst = 0 } = {}) {
  const rows = new Map()
  const calls = []
  let failures = failFirst
  const fetchImpl = async (url, { headers, body }) => {
    const path = url.split('/state/')[1]
    const data = JSON.parse(body)
    calls.push({ path, data, secret: headers['x-waweb-secret'] })
    if (failures > 0) { failures--; throw new Error('connection refused') }
    let out = { ok: true }
    if (path === 'get') out = { values: Object.fromEntries(data.keys.filter(k => rows.has(k)).map(k => [k, rows.get(k)])) }
    if (path === 'set') for (const [k, v] of Object.entries(data.values)) v === null ? rows.delete(k) : rows.set(k, v)
    if (path === 'clear') rows.clear()
    return { status: 200, json: async () => out }
  }
  return { rows, calls, fetchImpl }
}

const make = (app, secret = 's'.repeat(40)) =>
  new AppStateStore({ appUrl: 'http://127.0.0.1:9', secret, fetchImpl: app.fetchImpl, sleep: async () => {} })

test('values are encrypted and row names hide what they are', async () => {
  const app = fakeApp()
  const db = make(app)
  await db.set('session-919100000001.0', { phone: '919100000001', key: Buffer.from('secret-bytes') })
  const [[row, value]] = [...app.rows]
  assert.match(row, /^[0-9a-f]{64}$/)
  assert.ok(!value.includes('919100000001') && !value.includes('secret-bytes'))
  assert.ok(!Buffer.from(value, 'base64').toString('latin1').includes('919100000001'))
  assert.equal(app.calls[0].secret, 's'.repeat(40))
})

test('saved values come back, Buffers included, also in a new process', async () => {
  const app = fakeApp()
  await make(app).setMany({ a: { n: 1, b: Buffer.from([1, 2, 3]) }, gone: { x: 1 } })
  await make(app).set('gone', null)
  const fresh = make(app)
  const got = await fresh.getMany(['a', 'gone', 'never'])
  assert.equal(got.a.n, 1)
  assert.ok(Buffer.isBuffer(got.a.b))
  assert.deepEqual([...got.a.b], [1, 2, 3])
  assert.equal(got.gone, null)
  assert.equal(got.never, null)
  // read once: later reads come from memory
  const calls = app.calls.length
  await fresh.getMany(['a', 'never'])
  assert.equal(app.calls.length, calls)
})

test('another secret cannot read the login, and a value cannot be moved to another row', async () => {
  const app = fakeApp()
  await make(app).set('creds', { me: 'x' })
  assert.equal(await make(app, 'other-secret'.padEnd(40, '!')).get('creds'), null)
  const db = make(app)
  const [[row, value]] = [...app.rows]
  app.rows.set(db.rowName('other'), value)
  assert.equal(await db.get('other'), null)
  assert.deepEqual(await make(app).get('creds'), { me: 'x' })
  assert.ok(row)
})

test('big batches are split, clear forgets everything', async () => {
  const app = fakeApp()
  const db = make(app)
  const many = Object.fromEntries(Array.from({ length: 1200 }, (_, i) => [`pre-key-${i}`, { i }]))
  await db.setMany(many)
  assert.equal(app.calls.filter(c => c.path === 'set').length, 3)
  assert.equal(app.rows.size, 1200)
  assert.equal((await make(app).getMany(Object.keys(many)))['pre-key-1199'].i, 1199)
  await db.clear()
  assert.equal(app.rows.size, 0)
  assert.equal(await db.get('pre-key-1'), null)
})

test('changes close together go to the app in one call, the latest value winning', async () => {
  const app = fakeApp()
  const db = make(app)
  await Promise.all([db.set('a', { v: 1 }), db.setMany({ b: { v: 2 }, a: { v: 3 } }), db.set('c', null)])
  assert.equal(app.calls.filter(c => c.path === 'set').length, 1)
  assert.deepEqual(await make(app).getMany(['a', 'b', 'c']), { a: { v: 3 }, b: { v: 2 }, c: null })
  await db.set('d', { v: 4 })
  assert.equal(app.calls.filter(c => c.path === 'set').length, 2)
  await db.flush()
})

test('waits for the app while it is still starting', async () => {
  const app = fakeApp({ failFirst: 3 })
  const db = make(app)
  await db.set('creds', { ok: true })
  assert.deepEqual(await make(app).get('creds'), { ok: true })
})

test('the Baileys login state saves creds and keys and reads them back', async () => {
  const app = fakeApp()
  const first = await appAuthState(make(app))
  assert.ok(first.state.creds.noiseKey)
  await first.saveCreds()
  await first.state.keys.set({ 'pre-key': { 1: { public: Buffer.from([9]) }, 2: null }, session: { 'abc.0': Buffer.from('s') } })

  const second = await appAuthState(make(app))
  assert.deepEqual(second.state.creds.noiseKey.public, first.state.creds.noiseKey.public)
  const keys = await second.state.keys.get('pre-key', ['1', '2'])
  assert.deepEqual([...keys['1'].public], [9])
  assert.equal(keys['2'], undefined)
  assert.equal(String((await second.state.keys.get('session', ['abc.0']))['abc.0']), 's')
  assert.ok(initAuthCreds)
})
