(() => {
  if (window.__salPrivateShareLoaded) return;
  window.__salPrivateShareLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  let dlg = null;
  function ensureDialog() {
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.className = 'sal-ps-dialog';
    dlg.innerHTML = `
      <div class="sal-ps-head">
        <span data-ps-title>🔒 Privater Freigabe-Link</span>
        <button type="button" class="sal-ps-btn" data-ps-close>✕</button>
      </div>
      <div class="sal-ps-body" data-ps-body>Lade …</div>
    `;
    document.body.appendChild(dlg);
    dlg.querySelector('[data-ps-close]').addEventListener('click', () => dlg.close());
    dlg.addEventListener('click', ev => { if (ev.target === dlg) dlg.close(); });
    return dlg;
  }

  async function openShareManager(videoId, title) {
    const dialog = ensureDialog();
    const titleEl = dialog.querySelector('[data-ps-title]');
    const bodyEl = dialog.querySelector('[data-ps-body]');
    titleEl.textContent = `🔒 Freigabe-Link · ${title || videoId}`;
    bodyEl.innerHTML = '<div style="padding:14px;text-align:center;opacity:.75">Lade Link-Status …</div>';
    dialog.showModal();

    async function render(st) {
      const shareUrl = st && st.token
        ? `${location.origin}${prefix}/watch/${encodeURIComponent(videoId)}?share_token=${encodeURIComponent(st.token)}`
        : '';
      bodyEl.innerHTML = `
        <p style="margin:0;font-size:13px;opacity:.85">
          Mit diesem Link können ausgewählte Personen das Video auch dann ansehen, wenn es auf <strong>Privat</strong> steht oder als <strong>Premiere / Geplant</strong> vor dem Release liegt.
        </p>
        ${shareUrl ? `
          <div class="sal-ps-link-row">
            <input type="text" readonly value="${esc(shareUrl)}" data-ps-url>
            <button type="button" class="sal-ps-btn is-primary" data-ps-copy>Kopieren</button>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px">
            <button type="button" class="sal-ps-btn" data-ps-regen>🔄 Neuen Link erzeugen</button>
            <button type="button" class="sal-ps-btn" data-ps-revoke>🗑 Link deaktivieren</button>
          </div>
        ` : `
          <div>
            <button type="button" class="sal-ps-btn is-primary" data-ps-create>🔗 Freigabe-Link erstellen</button>
          </div>
        `}
        <div data-ps-status style="font-size:12.5px;font-weight:700;color:#15803d"></div>
      `;

      const copyBtn = bodyEl.querySelector('[data-ps-copy]');
      const urlInp = bodyEl.querySelector('[data-ps-url]');
      const stEl = bodyEl.querySelector('[data-ps-status]');

      if (copyBtn && urlInp) {
        copyBtn.addEventListener('click', async () => {
          urlInp.select();
          try { await navigator.clipboard.writeText(urlInp.value); } catch (_) { document.execCommand('copy'); }
          if (stEl) stEl.textContent = '✓ Link in die Zwischenablage kopiert!';
        });
      }

      const callApi = async (method) => {
        const res = await fetch(`${prefix}/api/private-share/${encodeURIComponent(videoId)}`, {
          method,
          credentials: 'same-origin',
        });
        if (res.ok) {
          const next = await res.json();
          await render(next);
        }
      };

      bodyEl.querySelector('[data-ps-create]')?.addEventListener('click', () => callApi('POST'));
      bodyEl.querySelector('[data-ps-regen]')?.addEventListener('click', () => callApi('POST'));
      bodyEl.querySelector('[data-ps-revoke]')?.addEventListener('click', () => callApi('DELETE'));
    }

    try {
      const r = await fetch(`${prefix}/api/private-share/${encodeURIComponent(videoId)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (r.ok) {
        await render(await r.json());
      } else {
        bodyEl.innerHTML = '<div style="color:#b91c1c;font-weight:700">Keine Berechtigung oder Video nicht gefunden.</div>';
      }
    } catch (_) {
      bodyEl.innerHTML = '<div style="color:#b91c1c;font-weight:700">Verbindungsfehler.</div>';
    }
  }

  function mountStudioButtons() {
    document.querySelectorAll('.studio-row-actions').forEach(actions => {
      if (actions.querySelector('[data-sal-ps-btn]')) return;
      const editBtn = actions.querySelector('button.edit-video[data-id]');
      const vid = editBtn ? editBtn.dataset.id : '';
      if (!vid) return;
      const rowTitle = (actions.closest('tr')?.querySelector('td:nth-child(3) strong')?.textContent || '').trim();

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sal-ps-btn';
      btn.setAttribute('data-sal-ps-btn', '1');
      btn.textContent = '🔒 Link';
      btn.title = 'Privaten / Vorab-Freigabe-Link verwalten';
      btn.addEventListener('click', ev => {
        ev.preventDefault();
        openShareManager(vid, rowTitle);
      });
      actions.appendChild(btn);
    });
  }

  function boot() {
    mountStudioButtons();
    const main = document.querySelector('main');
    if (main) {
      new MutationObserver(mountStudioButtons).observe(main, { childList: true, subtree: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
