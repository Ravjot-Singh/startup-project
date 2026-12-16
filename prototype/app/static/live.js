// Live updates: listens to /events/stream and, when a message is sent, delivered, read or fails, or a
// customer replies, shows a short notice and refreshes the parts of the page marked data-live.
(function () {
  if (!window.EventSource) return
  const regions = () => Array.from(document.querySelectorAll('[data-live][id]'))

  const pill = document.createElement('div')
  pill.className = 'live-pill'
  pill.setAttribute('aria-hidden', 'true')
  pill.textContent = 'Live'
  document.body.appendChild(pill)

  const toasts = document.createElement('div')
  toasts.className = 'toasts'
  toasts.setAttribute('role', 'status')
  toasts.setAttribute('aria-live', 'polite')
  document.body.appendChild(toasts)

  function toast(text, kind) {
    const t = document.createElement('div')
    t.className = 'toast ' + (kind || '')
    t.textContent = text
    toasts.appendChild(t)
    setTimeout(() => t.classList.add('out'), 5000)
    setTimeout(() => t.remove(), 5600)
    while (toasts.children.length > 4) toasts.firstChild.remove()
  }

  const ON = { telegram: 'on Telegram', waweb: 'on WhatsApp (demo number)', meta: 'on WhatsApp', dryrun: '(test mode)' }
  function describe(e) {
    if (e.kind === 'reply') return [`${e.customer} replied on ${e.channel_label}: “${e.text}”`, 'reply']
    if (e.kind === 'payment') return [`₹${e.amount} received from ${e.customer} by pay link`, 'ok']
    const on = ON[e.channel] || ''
    switch (e.status) {
      case 'sending': return [`Sending to ${e.customer} ${on}…`, 'info']
      case 'sent': return [`Sent to ${e.customer} ${on}`, 'ok']
      case 'dryrun': return [`Recorded for ${e.customer} (test mode)`, 'info']
      case 'delivered': return [`Delivered to ${e.customer}`, 'ok']
      case 'read': return [`Read by ${e.customer}`, 'ok']
      case 'failed': return [`Failed for ${e.customer}: ${e.error || 'unknown error'}`, 'error']
      case 'skipped': return [`Not sent to ${e.customer}: ${e.error || ''}`, 'warn']
      case 'queued': return e.error ? [`Will retry ${e.customer}: ${e.error}`, 'warn'] : [`Queued for ${e.customer}`, 'info']
      default: return null
    }
  }

  // Refresh the live parts of the page (re-rendered by the server, so they always match a full reload)
  let timer = null
  function refreshSoon() {
    clearTimeout(timer)
    timer = setTimeout(refresh, 700)
  }
  async function refresh() {
    const live = regions()
    if (!live.length) return
    const active = document.activeElement
    if (active && live.some(r => r.contains(active)) && /INPUT|SELECT|TEXTAREA/.test(active.tagName)) return refreshSoon()
    try {
      const res = await fetch(location.href, { headers: { accept: 'text/html' }, credentials: 'same-origin' })
      if (!res.ok || res.redirected) return
      const doc = new DOMParser().parseFromString(await res.text(), 'text/html')
      for (const region of live) {
        const fresh = doc.getElementById(region.id)
        if (!fresh) continue
        const open = new Set(Array.from(region.querySelectorAll('details[open][data-key]')).map(d => d.dataset.key))
        region.innerHTML = fresh.innerHTML
        region.querySelectorAll('details[data-key]').forEach(d => { if (open.has(d.dataset.key)) d.open = true })
      }
    } catch (e) { /* try again on the next event */ }
  }

  function connect() {
    const source = new EventSource('/events/stream')
    source.onopen = () => pill.classList.add('on')
    source.onerror = () => pill.classList.remove('on') // the browser reconnects by itself
    source.onmessage = msg => {
      let e
      try { e = JSON.parse(msg.data) } catch { return }
      const d = describe(e)
      if (d) toast(d[0], d[1])
      document.querySelectorAll(`[data-status-for="${e.id}"]`).forEach(b => {
        if (e.kind !== 'message') return
        b.textContent = e.status_label
        b.className = 'badge ' + e.status
      })
      refreshSoon()
    }
  }
  connect()
})()
