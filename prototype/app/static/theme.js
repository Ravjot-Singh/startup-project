// Light / dark switch. The choice is kept on this device (localStorage "theme": auto | light | dark);
// "auto" follows the device. templates/_head_theme.html applies it before the page is drawn.
(() => {
  const root = document.documentElement
  const dark = window.matchMedia('(prefers-color-scheme: dark)')
  const saved = () => { try { return localStorage.getItem('theme') || 'auto' } catch { return 'auto' } }
  const isDark = () => root.getAttribute('data-theme') === 'dark' || (!root.hasAttribute('data-theme') && dark.matches)

  function apply(choice) {
    try { choice === 'auto' ? localStorage.removeItem('theme') : localStorage.setItem('theme', choice) } catch { /* private mode */ }
    if (choice === 'auto') root.removeAttribute('data-theme')
    else root.setAttribute('data-theme', choice)
    const colour = isDark() ? '#1a1815' : '#fbf6ee'
    document.querySelectorAll('meta[name="theme-color"]').forEach(m => m.setAttribute('content', colour))
    label()
    document.querySelectorAll('input[name="theme"]').forEach(r => { r.checked = r.value === choice })
  }

  function label() {
    const b = document.querySelector('[data-theme-toggle]')
    if (b) b.setAttribute('aria-label', isDark() ? 'Switch to light mode' : 'Switch to dark mode')
  }

  document.addEventListener('click', e => {
    if (e.target.closest('[data-theme-toggle]')) apply(isDark() ? 'light' : 'dark')
  })
  // Settings -> Appearance: Automatic / Light / Dark
  document.addEventListener('change', e => {
    if (e.target.matches('input[name="theme"]')) apply(e.target.value)
  })
  dark.addEventListener('change', label)
  document.querySelectorAll('input[name="theme"]').forEach(r => { r.checked = r.value === saved() })
  label()
})()

// Small page helpers (no inline scripts: the pages' security policy only runs scripts from /static).
// - <form data-confirm="Remove bill 12?">: asks first; the text is read as plain text, never run.
// - <input|select data-autosubmit>: sends its form when changed.
// - <button data-copy="text"> / <button data-copy-from="#input">: copies to the clipboard.
;(() => {
  document.addEventListener('submit', e => {
    const text = e.target.getAttribute && e.target.getAttribute('data-confirm')
    if (text && !window.confirm(text)) e.preventDefault()
  })
  document.addEventListener('change', e => {
    const el = e.target
    if (!el.matches('[data-autosubmit]') || !el.form) return
    el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit()
  })
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-copy], [data-copy-from]')
    if (!b) return
    const input = b.hasAttribute('data-copy-from') ? document.querySelector(b.getAttribute('data-copy-from')) : null
    const text = input ? input.value : b.getAttribute('data-copy')
    const done = () => { b.lastChild.textContent = ' Copied' }
    const fallback = () => { if (input) { input.select(); if (document.execCommand('copy')) done() } }
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, fallback)
    else fallback()
  })
})()

// A form that saves something can't be sent twice by a double tap: its buttons are switched off just after
// the press (after, so the pressed button's value still goes with the form), and on again if the page is
// shown from the back button or nothing happened within a few seconds. Buttons the page itself switched off
// are left alone. (The leading ; keeps this from running into the block above.)
;(() => {
  const unlock = root => root.querySelectorAll('[data-locked]').forEach(b => { b.disabled = false; b.removeAttribute('data-locked') })
  document.addEventListener('submit', e => {
    const form = e.target
    if (e.defaultPrevented || (form.method || '').toLowerCase() !== 'post') return
    const buttons = [...form.querySelectorAll('button:not([type="button"]), input[type="submit"]')].filter(b => !b.disabled)
    setTimeout(() => buttons.forEach(b => { b.disabled = true; b.setAttribute('data-locked', '') }), 0)
    setTimeout(() => unlock(form), 8000)
  })
  window.addEventListener('pageshow', e => { if (e.persisted) unlock(document) })
})()
