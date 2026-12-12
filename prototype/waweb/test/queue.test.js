import assert from 'node:assert/strict'
import { test } from 'node:test'

import { dayKey, randomGap, SendQueue, typingMs } from '../lib/queue.js'

function makeQueue({ ready = true, cap = 100, fail = new Set() } = {}) {
  let clock = Date.parse('2026-12-12T06:00:00Z')
  const sent = [], failed = [], waits = []
  let stored = null
  const q = new SendQueue({
    send: async job => { if (fail.has(job.ref)) throw new Error('boom'); sent.push({ ref: job.ref, at: clock }) },
    onFailed: (job, error) => failed.push([job.ref, error]),
    isReady: () => ready,
    counterStore: { get: async () => stored, set: async v => { stored = v } },
    hardCap: cap,
    timeZone: 'Asia/Kolkata',
    sleep: async ms => { waits.push(ms); clock += ms },
    now: () => new Date(clock),
    random: () => 0.5,
  })
  const drain = async () => { while (q.running || q.jobs.length) await new Promise(r => setImmediate(r)) }
  return { q, sent, failed, waits, drain, stored: () => stored }
}

const job = (ref, extra = {}) => ({ ref, to: '919800000001', text: 'hi', minGap: 8, maxGap: 20, ...extra })

test('sends one at a time with a pause between messages', async () => {
  const { q, sent, waits, drain } = makeQueue()
  await q.add(job('a'))
  await q.add(job('b'))
  await drain()
  assert.deepEqual(sent.map(s => s.ref), ['a', 'b'])
  assert.equal(sent[1].at - sent[0].at, 14000) // halfway between 8 and 20 seconds
  assert.ok(waits.includes(14000))
})

test('the same message is never queued twice', async () => {
  const { q, sent, drain } = makeQueue()
  await q.add(job('a'))
  await q.add(job('a'))
  await drain()
  assert.equal(sent.length, 1)
})

test('daily limit: the lower of the app setting and the hard cap', async () => {
  const { q, drain, stored } = makeQueue({ cap: 3 })
  assert.equal(await q.add(job('a', { dailyCap: 2 })), null)
  assert.equal(await q.add(job('b', { dailyCap: 2 })), null)
  assert.match(await q.add(job('c', { dailyCap: 2 })), /daily limit of 2/)
  await drain()
  assert.deepEqual(stored(), { day: '2026-12-12', count: 2 })
  assert.equal(await q.add(job('d', { dailyCap: 50 })), null) // 2 of 3 used: one more allowed
  await drain()
  assert.match(await q.add(job('e', { dailyCap: 50 })), /daily limit of 3/)
})

test('a failed send is reported and the queue goes on', async () => {
  const { q, sent, failed, drain } = makeQueue({ fail: new Set(['a']) })
  await q.add(job('a'))
  await q.add(job('b'))
  await drain()
  assert.deepEqual(failed, [['a', 'boom']])
  assert.deepEqual(sent.map(s => s.ref), ['b'])
})

test('gives up on a job when WhatsApp stays disconnected', async () => {
  const { q, failed, drain } = makeQueue({ ready: false })
  await q.add(job('a'))
  await drain()
  assert.deepEqual(failed, [['a', 'WhatsApp demo number disconnected']])
})

test('helpers', () => {
  assert.equal(dayKey(new Date('2026-12-11T19:00:00Z'), 'Asia/Kolkata'), '2026-12-12') // 00:30 in India
  assert.equal(randomGap(8, 20, () => 0), 8000)
  assert.equal(randomGap(8, 20, () => 1), 20000)
  assert.equal(randomGap(30, 5, () => 0.5), 30000) // max below min: min wins
  assert.equal(typingMs('', () => 0.5), 1500)
  assert.equal(typingMs('x'.repeat(1000), () => 0.5), 7000)
})
