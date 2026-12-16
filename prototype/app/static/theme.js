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
