(() => {
  if (window.__salLiveWindowsLoaded) return;
  window.__salLiveWindowsLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function dismissKey(sessionKey, windowId) {
    return `sal_lw_dismissed_${sessionKey || 'anon'}_${windowId}`;
  }

  function isDismissed(sessionKey, windowId) {
    try {
      return localStorage.getItem(dismissKey(sessionKey, windowId)) === '1';
    } catch (_) {
      return false;
    }
  }

  function markDismissed(sessionKey, windowId) {
    try {
      localStorage.setItem(dismissKey(sessionKey, windowId), '1');
    } catch (_) {}
  }

  async function initBanner() {
    if (document.querySelector('[data-sal-lw-banner]')) return;
    try {
      const res = await fetch(`${prefix}/api/live-windows/banner`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.show || !data.window) return;

      const win = data.window;
      const sKey = data.session_key || '';
      if (isDismissed(sKey, win.id)) return;

      const bar = document.createElement('div');
      bar.className = 'sal-lw-banner';
      bar.setAttribute('role', 'status');
      bar.setAttribute('data-sal-lw-banner', String(win.id));

      const ctaHtml = win.is_active
        ? `<a class="sal-lw-cta" href="${esc(prefix)}/studio/live">🔴 Jetzt live gehen</a>`
        : '';
      const noteHtml = win.note ? ` · <span>${esc(win.note)}</span>` : '';

      bar.innerHTML = `
        <span class="sal-lw-dot" aria-hidden="true"></span>
        <span><strong>${esc(win.headline)}:</strong> ${esc(win.time_label)}${noteHtml}</span>
        ${ctaHtml}
        <button type="button" class="sal-lw-close" data-lw-close aria-label="Hinweis ausblenden" title="Bis zum nächsten Login ausblenden">✕</button>
      `;

      bar.querySelector('[data-lw-close]').addEventListener('click', () => {
        markDismissed(sKey, win.id);
        bar.remove();
      });

      // Direkt ganz oben auf der Seite einfügen (vor dem Header)
      if (document.body.firstChild) {
        document.body.insertBefore(bar, document.body.firstChild);
      } else {
        document.body.appendChild(bar);
      }
    } catch (_) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initBanner);
  } else {
    initBanner();
  }
})();
