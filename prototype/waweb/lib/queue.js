// One-at-a-time sending with human-like pauses and a daily limit.
//
// Kept free of WhatsApp code so it can be tested on its own (test/queue.test.js): the actual sending
// is the `send` function passed in.

export function dayKey(date, timeZone) {
  // "2026-12-12" in the business's time zone, so the daily limit resets at local midnight
  return new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(date)
}

export function randomGap(minSeconds, maxSeconds, random = Math.random) {
  const min = Math.max(0, Number(minSeconds) || 0)
  const max = Math.max(min, Number(maxSeconds) || min)
  return Math.round((min + random() * (max - min)) * 1000)
}

export function typingMs(text, random = Math.random) {
  // about how long a person takes to type it, between 1.5 and 7 seconds, a little different each time
  const base = Math.min(7000, Math.max(1500, (text || '').length * 35))
  return Math.round(base * (0.8 + random() * 0.4))
}

export class SendQueue {
  /**
   * @param {object} opts
   * @param {(job) => Promise<void>} opts.send       sends one job; throws on failure
   * @param {(job, error) => void} opts.onFailed     called when a job can't be sent
   * @param {() => boolean} opts.isReady             true when WhatsApp is connected
   * @param {{get: () => Promise<object|null>, set: (v) => Promise<void>}} opts.counterStore  keeps the day's count across restarts
   * @param {number} opts.hardCap                    never more than this many a day, whatever the app asks
   * @param {string} opts.timeZone
   * @param {(ms) => Promise<void>} [opts.sleep]
   * @param {() => Date} [opts.now]
   * @param {() => number} [opts.random]
   */
  constructor(opts) {
    this.opts = opts
    this.sleep = opts.sleep || (ms => new Promise(resolve => setTimeout(resolve, ms)))
    this.now = opts.now || (() => new Date())
    this.random = opts.random || Math.random
    this.jobs = []
    this.refs = new Set()
    this.lastSentAt = 0
    this.counter = { day: '', count: 0 }
    this.running = false
    this.loaded = false
  }

  async load() {
    if (this.loaded) return
    this.counter = (await this.opts.counterStore.get()) || { day: '', count: 0 }
    this.loaded = true
  }

  today() {
    return dayKey(this.now(), this.opts.timeZone)
  }

  sentToday() {
    return this.counter.day === this.today() ? this.counter.count : 0
  }

  /** Returns null when accepted, else the reason it was refused. */
  async add(job) {
    await this.load()
    if (this.refs.has(job.ref)) return null // already queued: sending twice is never right
    const cap = Math.min(Number(job.dailyCap) || this.opts.hardCap, this.opts.hardCap)
    if (this.sentToday() + this.jobs.length >= cap) return `daily limit of ${cap} messages reached`
    this.refs.add(job.ref)
    this.jobs.push(job)
    this.kick()
    return null
  }

  get pending() {
    return this.jobs.length
  }

  kick() {
    if (this.running) return
    this.running = true
    this.run().finally(() => {
      this.running = false
      if (this.jobs.length) this.kick() // a job added just as the loop was finishing
    })
  }

  async waitUntilReady(maxMs) {
    const until = this.now().getTime() + maxMs
    while (!this.opts.isReady()) {
      if (this.now().getTime() > until) return false
      await this.sleep(2000)
    }
    return true
  }

  async run() {
    while (this.jobs.length) {
      const job = this.jobs[0]
      if (!(await this.waitUntilReady(5 * 60 * 1000))) {
        this.jobs.shift()
        this.refs.delete(job.ref)
        this.opts.onFailed(job, 'WhatsApp demo number disconnected')
        continue
      }
      const gap = randomGap(job.minGap, job.maxGap, this.random)
      const wait = this.lastSentAt + gap - this.now().getTime()
      if (wait > 0) await this.sleep(wait)
      this.jobs.shift()
      try {
        await this.opts.send(job)
        const day = this.today()
        this.counter = { day, count: (this.counter.day === day ? this.counter.count : 0) + 1 }
        await this.opts.counterStore.set(this.counter)
      } catch (err) {
        this.opts.onFailed(job, err?.message || String(err))
      } finally {
        this.refs.delete(job.ref)
        this.lastSentAt = this.now().getTime()
      }
    }
  }
}
