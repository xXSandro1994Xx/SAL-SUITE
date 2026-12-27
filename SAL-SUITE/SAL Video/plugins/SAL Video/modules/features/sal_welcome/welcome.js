(() => {
  if (window.__salWelcomeLoaded) return;
  window.__salWelcomeLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  async function initWelcome() {
    const main = document.querySelector('main');
    if (!main || document.querySelector('[data-sal-wl-banner]')) return;

    try {
      const res = await fetch(`${prefix}/api/welcome/status`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ok || !data.show_banner || !data.message) return;

      const bar = document.createElement('div');
      bar.className = 'sal-wl-banner';
      bar.setAttribute('role', 'status');
      bar.setAttribute('data-sal-wl-banner', '1');
      bar.innerHTML = `
        <span>👋 ${esc(data.message)}</span>
        <button type="button" class="sal-wl-close" data-wl-close aria-label="Willkommenshinweis schließen">✕</button>
      `;

      bar.querySelector('[data-wl-close]').addEventListener('click', async () => {
        bar.hidden = true;
        try {
          await fetch(`${prefix}/api/welcome/dismiss`, {
            method: 'POST',
            credentials: 'same-origin',
          });
        } catch (_) {}
      });

      const h1 = main.querySelector('h1');
      if (h1 && h1.nextSibling) main.insertBefore(bar, h1.nextSibling);
      else main.prepend(bar);
    } catch (_) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initWelcome);
  } else {
    initWelcome();
  }
})();
