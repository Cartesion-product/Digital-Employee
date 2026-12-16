// Store appearance only. Account identity and permissions always come from the server.
(() => {
  const root = document.documentElement
  const screen = matchMedia('(max-width: 760px)')
  const dark = matchMedia('(prefers-color-scheme: dark)')
  function read(key) {
    try { return localStorage.getItem('zeroth.portal.' + key) } catch { return null }
  }
  function save(key, value) {
    try { localStorage.setItem('zeroth.portal.' + key, value) } catch { /* session-only appearance */ }
  }
  function restore() {
    root.dataset.mode = read('mode') || (dark.matches ? 'dark' : 'light')
    root.dataset.contrast = read('contrast') || 'normal'
    root.dataset.rail = read('rail') || 'wide'
  }
  restore()
  root.classList.add('interactive')
  document.addEventListener('DOMContentLoaded', () => {
    const toggle = document.querySelector('.rail-toggle')
    const light = document.querySelector('#light-mode')
    const contrast = document.querySelector('#contrast')

    // Narrow tables repeat their own column headings beside each value.
    for (const table of document.querySelectorAll('.table-wrap table')) {
      const headers = Array.from(table.querySelectorAll('thead th'), th => th.textContent)
      if (!headers.length) continue
      for (const cell of table.querySelectorAll('tbody td:not([colspan])')) {
        cell.dataset.column = headers[cell.cellIndex]
      }
      table.classList.add('responsive')
    }
    function update() {
      const open = screen.matches ? root.hasAttribute('data-menu') : root.dataset.rail === 'wide'
      toggle.setAttribute('aria-expanded', String(open))
      toggle.setAttribute('aria-label', open ? '收起导航' : '展开导航')
      toggle.title = toggle.getAttribute('aria-label')
      if (light) light.checked = root.dataset.mode === 'light'
      if (contrast) contrast.checked = root.dataset.contrast === 'high'
    }
    function close() {
      root.removeAttribute('data-menu')
      update()
    }
    toggle.addEventListener('click', () => {
      if (screen.matches) {
        root.toggleAttribute('data-menu')
      } else {
        root.dataset.rail = root.dataset.rail === 'wide' ? 'compact' : 'wide'
        save('rail', root.dataset.rail)
      }
      update()
    })
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && root.hasAttribute('data-menu')) {
        close()
        toggle.focus()
      }
    })
    light?.addEventListener('change', () => {
      root.dataset.mode = light.checked ? 'light' : 'dark'
      save('mode', root.dataset.mode)
    })
    contrast?.addEventListener('change', () => {
      root.dataset.contrast = contrast.checked ? 'high' : 'normal'
      save('contrast', root.dataset.contrast)
    })
    screen.addEventListener('change', close)
    dark.addEventListener('change', () => { restore(); update() })
    window.addEventListener('pageshow', () => { restore(); close() })
    update()
  })
})()
