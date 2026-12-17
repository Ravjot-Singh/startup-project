// Runs before the page is drawn (loaded without defer in <head>): use the light/dark choice saved on this
// device (static/theme.js), so the page never flashes the wrong colours.
(function () {
  try {
    var t = localStorage.getItem('theme')
    if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t)
  } catch (e) {}
})()
