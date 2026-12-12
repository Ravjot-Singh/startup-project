// Settings -> WhatsApp demo number: keeps the connection state and QR code fresh while the page is open.
(function () {
  const card = document.getElementById('waweb-card')
  if (!card) return
  const el = name => card.querySelector(`[data-waweb="${name}"]`)
  const LABELS = { open: 'Connected', qr: 'Scan to log in', connecting: 'Connecting', starting: 'Starting',
    logged_out: 'Logged out', replaced: 'Open elsewhere', offline: 'Not running' }
  let last = null

  async function refresh() {
    try {
      const res = await fetch(card.dataset.poll, { headers: { accept: 'application/json' } })
      if (!res.ok) return
      const s = await res.json()
      const badge = el('badge')
      badge.textContent = LABELS[s.state] || s.state
      badge.className = 'badge ' + (s.state === 'open' ? 'ok' : ['qr', 'connecting', 'starting'].includes(s.state) ? 'warn' : 'failed')
      const qr = el('qr')
      if (s.qr) { qr.src = s.qr; qr.hidden = false } else { qr.hidden = true }
      el('sent').textContent = s.sent_today
      const text = el('text')
      if (s.state === 'open') text.textContent = `Logged in as +${s.me}.`
      else if (s.state === 'qr') text.textContent = 'On the demo phone: WhatsApp → Settings → Linked devices → Link a device, then scan this code.'
      else if (s.state === 'offline') text.textContent = `The demo sender isn't running (${s.error || 'no answer'}).`
      else text.textContent = 'Connecting to WhatsApp…'
      if (last && last !== 'open' && s.state === 'open') location.reload() // show the logged-in controls
      last = s.state
    } catch (e) { /* offline for a moment: try again next time */ }
  }
  setInterval(refresh, 3000)
})()
