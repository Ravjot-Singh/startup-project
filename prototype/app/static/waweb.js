// Settings -> Channels and devices: keeps the demo phone's state and QR code fresh while the page is open,
// and reloads the page when the phone gets linked or unlinked (each state has its own layout).
(function () {
  const card = document.getElementById('waweb-card')
  if (!card) return
  const el = name => card.querySelector(`[data-waweb="${name}"]`)
  const LABELS = { open: 'Connected', qr: 'Scan to link', connecting: 'Connecting', starting: 'Starting',
    logged_out: 'Logged out', replaced: 'Open elsewhere', offline: 'Not running' }
  const linkedAtStart = el('badge') && el('badge').textContent.trim() === 'Connected'

  async function refresh() {
    try {
      const res = await fetch(card.dataset.poll, { headers: { accept: 'application/json' } })
      if (!res.ok) return
      const s = await res.json()
      if ((s.state === 'open') !== linkedAtStart) { location.reload(); return }
      const badge = el('badge')
      if (badge) {
        badge.textContent = LABELS[s.state] || s.state
        badge.className = 'badge ' + (s.state === 'open' ? 'ok' : ['qr', 'connecting', 'starting'].includes(s.state) ? 'warn' : 'failed')
      }
      const qr = el('qr')
      if (qr) { if (s.qr) { qr.src = s.qr; qr.hidden = false } else { qr.hidden = true } }
      const sent = el('sent')
      if (sent) sent.textContent = s.sent_today
      const text = el('text')
      if (text && s.state !== 'open') {
        if (s.state === 'qr') text.textContent = 'The code renews every few seconds; just keep the phone pointed at it.'
        else if (s.state === 'offline') text.textContent = `The demo sender isn't running (${s.error || 'no answer'}).`
        else text.textContent = 'Getting a code from WhatsApp…'
      }
    } catch (e) { /* offline for a moment: try again next time */ }
  }
  setInterval(refresh, 3000)
})()
