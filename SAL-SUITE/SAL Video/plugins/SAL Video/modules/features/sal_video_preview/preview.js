(() => {
  if (window.__salVideoPreviewLoaded) return;
  window.__salVideoPreviewLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  let dialog = null;

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement('dialog');
    dialog.className = 'sal-vp-dialog';
    dialog.setAttribute('aria-labelledby', 'sal-vp-title');
    dialog.innerHTML = `
      <div class="sal-vp-head">
        <strong class="sal-vp-head-title" id="sal-vp-title">Video-Vorschau</strong>
        <button type="button" class="sal-vp-close" data-vp-close aria-label="Schließen">✕</button>
      </div>
      <div class="sal-vp-body" data-vp-body>
        <div style="padding:28px;text-align:center;opacity:.75">Lade Video-Vorschau …</div>
      </div>
    `;
    document.body.appendChild(dialog);

    const closeBtn = dialog.querySelector('[data-vp-close]');
    const stopAndClose = () => {
      const vid = dialog.querySelector('video');
      if (vid) {
        try { vid.pause(); vid.removeAttribute('src'); vid.load(); } catch (_) {}
      }
      dialog.close();
    };
    closeBtn.addEventListener('click', stopAndClose);
    dialog.addEventListener('close', () => {
      const vid = dialog.querySelector('video');
      if (vid) {
        try { vid.pause(); vid.removeAttribute('src'); vid.load(); } catch (_) {}
      }
    });
    dialog.addEventListener('click', ev => {
      if (ev.target === dialog) stopAndClose();
    });

    return dialog;
  }

  async function openPreview(videoId, fallbackTitle) {
    const dlg = ensureDialog();
    const titleEl = dlg.querySelector('#sal-vp-title');
    const bodyEl = dlg.querySelector('[data-vp-body]');
    titleEl.textContent = fallbackTitle || 'Video-Vorschau';
    bodyEl.innerHTML = '<div style="padding:28px;text-align:center;opacity:.75">Lade Video-Vorschau per AJAX …</div>';
    dlg.showModal();

    try {
      const res = await fetch(`${prefix}/api/video-preview/${encodeURIComponent(videoId)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        bodyEl.innerHTML = `<div style="padding:20px;color:#b91c1c;font-weight:700">${esc(err.detail || 'Vorschau konnte nicht geladen werden.')}</div>`;
        return;
      }
      const d = await res.json();
      titleEl.textContent = d.title || fallbackTitle || 'Video-Vorschau';
      const posterAttr = d.poster_url ? ` poster="${esc(d.poster_url)}"` : '';
      const descHtml = d.description ? `<p class="sal-vp-desc">${esc(d.description)}</p>` : '';
      bodyEl.innerHTML = `
        <div class="sal-vp-player-box">
          <video controls autoplay playsinline preload="metadata"${posterAttr} src="${esc(d.stream_url)}"></video>
        </div>
        <div class="sal-vp-meta">
          <span><strong>Kanal:</strong> ${esc(d.channel_title || '')} · <strong>Status:</strong> ${d.visibility === 'public' ? 'Öffentlich' : 'Privat'} · <strong>Aufrufe:</strong> ${Number(d.views || 0)}</span>
          <a class="sal-vp-btn" href="${esc(prefix)}/watch/${encodeURIComponent(videoId)}" target="_blank" rel="noopener">Auf Watch-Seite öffnen ↗</a>
        </div>
        ${descHtml}
      `;
    } catch (_) {
      bodyEl.innerHTML = '<div style="padding:20px;color:#b91c1c;font-weight:700">Verbindungsfehler beim Laden der Vorschau.</div>';
    }
  }

  function mountButtons() {
    document.querySelectorAll('.studio-row-actions').forEach(actions => {
      if (actions.querySelector('[data-sal-vp-btn]')) return;
      const editBtn = actions.querySelector('button.edit-video[data-id]');
      const watchLink = actions.querySelector('a[href*="/watch/"]');
      let vid = editBtn ? editBtn.dataset.id : '';
      if (!vid && watchLink) {
        const m = (watchLink.getAttribute('href') || '').match(/\/watch\/([a-f0-9]{32})/);
        if (m) vid = m[1];
      }
      if (!vid) return;

      const rowTitle = (actions.closest('tr')?.querySelector('td:nth-child(3) strong')?.textContent || '').trim();
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sal-vp-btn';
      btn.dataset.salVpBtn = '1';
      btn.textContent = '👁 Vorschau';
      btn.title = 'Video im Popup abspielen';
      btn.addEventListener('click', ev => {
        ev.preventDefault();
        openPreview(vid, rowTitle);
      });

      if (editBtn && editBtn.nextSibling) {
        actions.insertBefore(btn, editBtn.nextSibling);
      } else {
        actions.prepend(btn);
      }
    });
  }

  function boot() {
    mountButtons();
    const studioMain = document.querySelector('main');
    if (studioMain) {
      new MutationObserver(mountButtons).observe(studioMain, { childList: true, subtree: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
