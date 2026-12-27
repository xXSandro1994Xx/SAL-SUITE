(() => {
  if (window.__salRoadmapV2Loaded) return;
  window.__salRoadmapV2Loaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  let modal = null;

  function ensureModal() {
    if (modal) return modal;
    modal = document.createElement('dialog');
    modal.className = 'sal-rm-modal';
    modal.innerHTML = `
      <div class="sal-rm-modal-head">
        <span>🗺️ Projekt-Roadmap &amp; Fortschritt</span>
        <button type="button" class="sal-rm-modal-close" data-rm-close>✕</button>
      </div>
      <div class="sal-rm-modal-body" data-rm-body>Lade Roadmap …</div>
    `;
    document.body.appendChild(modal);
    modal.querySelector('[data-rm-close]').addEventListener('click', () => modal.close());
    modal.addEventListener('click', ev => { if (ev.target === modal) modal.close(); });
    return modal;
  }

  async function openRoadmapModal() {
    const dlg = ensureModal();
    const body = dlg.querySelector('[data-rm-body]');
    body.innerHTML = '<div style="padding:18px;text-align:center;color:#94a3b8">Lade Roadmap …</div>';
    dlg.showModal();
    try {
      const res = await fetch(`${prefix}/api/roadmap`, { cache: 'no-store', credentials: 'same-origin' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      body.innerHTML = (data && data.html) ? data.html : '<div style="color:#94a3b8;padding:15px;text-align:center">Keine Daten verfügbar.</div>';
    } catch (_) {
      body.innerHTML = '<div style="color:#f87171;padding:15px;text-align:center;font-weight:700">Roadmap konnte nicht geladen werden.</div>';
    }
  }

  window.openRoadmapModal = openRoadmapModal;

  function mountFooterLink() {
    const footer = document.querySelector('footer');
    if (!footer) return;
    // Bestehenden Roadmap-Link im Footer auf AJAX-Popup umbiegen oder neuen Link einfügen
    const existing = Array.from(footer.querySelectorAll('a')).find(a => {
      const href = (a.getAttribute('href') || '').toLowerCase();
      const txt = (a.textContent || '').trim().toLowerCase();
      return href.endsWith('/roadmap') || txt === 'roadmap';
    });
    if (existing) {
      if (existing.dataset.salRmBound !== '1') {
        existing.dataset.salRmBound = '1';
        existing.addEventListener('click', ev => {
          ev.preventDefault();
          openRoadmapModal();
        });
      }
      return;
    }
    if (footer.querySelector('[data-sal-rm-footer-link]')) return;
    const link = document.createElement('a');
    link.href = `${prefix}/roadmap`;
    link.textContent = '🗺️ Roadmap';
    link.setAttribute('data-sal-rm-footer-link', '1');
    link.style.marginLeft = '12px';
    link.addEventListener('click', ev => {
      ev.preventDefault();
      openRoadmapModal();
    });
    const target = footer.querySelector('div, nav') || footer;
    target.appendChild(link);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountFooterLink);
  } else {
    mountFooterLink();
  }
})();
