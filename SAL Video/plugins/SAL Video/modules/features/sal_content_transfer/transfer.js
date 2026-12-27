(() => {
  if (window.__salContentTransferLoaded) return;
  window.__salContentTransferLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  const KIND_LABELS = {
    video: '🎬 Video',
    short: '⚡ Short',
    livestream: '🔴 Livestream-Aufnahme',
    podcast: '🎙️ Podcast',
  };

  // =========================================================================
  // TEIL 1: Upload-Formular (#upload-dialog) — Weitere Eigentümer (Co-Inhaber)
  // =========================================================================
  function mountUploadCoOwners() {
    const dialog = document.getElementById('upload-dialog');
    const visSelect = document.getElementById('video-visibility');
    if (!dialog || !visSelect || dialog.dataset.salCtUploadReady === '1') return;
    dialog.dataset.salCtUploadReady = '1';

    const selectedHandles = new Set();

    const box = document.createElement('div');
    box.className = 'sal-ct-upload-box';
    box.innerHTML = `
      <label style="margin:0;font-weight:700;font-size:13.5px">👥 Weitere Eigentümer / Co-Inhaber hinzufügen (optional)</label>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <input type="text" id="sal-ct-upload-input" list="sal-ct-channel-datalist" placeholder="Channel-Handle (z. B. @kanalname) …" autocomplete="off" style="flex:1;min-width:180px;margin:0">
        <button type="button" id="sal-ct-upload-add" class="sal-ct-btn is-primary">+ Hinzufügen</button>
      </div>
      <datalist id="sal-ct-channel-datalist"></datalist>
      <div class="sal-ct-chips" id="sal-ct-upload-chips"></div>
      <small style="opacity:.8">Eingetragene Channels erhalten eine Co-Inhaber-Einladung und können das Video nach Zustimmung gemeinsam verwalten.</small>
    `;

    const visLabel = visSelect.closest('label') || visSelect;
    visLabel.parentNode.insertBefore(box, visLabel.nextSibling);

    const input = box.querySelector('#sal-ct-upload-input');
    const addBtn = box.querySelector('#sal-ct-upload-add');
    const chipsEl = box.querySelector('#sal-ct-upload-chips');
    const dlEl = box.querySelector('#sal-ct-channel-datalist');

    function renderChips() {
      chipsEl.replaceChildren(...[...selectedHandles].map(h => {
        const span = document.createElement('span');
        span.className = 'sal-ct-chip';
        span.innerHTML = `<span>@${esc(h)}</span><button type="button" aria-label="Entfernen">✕</button>`;
        span.querySelector('button').addEventListener('click', () => {
          selectedHandles.delete(h);
          renderChips();
        });
        return span;
      }));
    }

    function addHandle() {
      const clean = (input.value || '').trim().replace(/^@+/, '');
      if (!clean) return;
      selectedHandles.add(clean);
      input.value = '';
      renderChips();
    }

    addBtn.addEventListener('click', addHandle);
    input.addEventListener('keydown', ev => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        addHandle();
      }
    });

    let searchTimer = null;
    input.addEventListener('input', () => {
      const q = (input.value || '').trim().replace(/^@+/, '');
      if (q.length < 1) return;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(async () => {
        try {
          const res = await fetch(`${prefix}/api/content-transfer/channels?q=${encodeURIComponent(q)}`, {
            cache: 'no-store',
            credentials: 'same-origin',
          });
          if (!res.ok) return;
          const data = await res.json();
          dlEl.innerHTML = (data.channels || []).map(c =>
            `<option value="${esc(c.name)}">${esc(c.title)} (@${esc(c.name)})</option>`
          ).join('');
        } catch (_) {}
      }, 150);
    });

    const origFetch = window.fetch.bind(window);
    window.fetch = async (fetchInput, init) => {
      const urlStr = typeof fetchInput === 'string' ? fetchInput : (fetchInput && fetchInput.url ? fetchInput.url : '');
      const resp = await origFetch(fetchInput, init);
      const m = urlStr.match(/\/api\/videos\/([a-f0-9]{32})\/details\b/);
      if (m && init && init.method && init.method.toUpperCase() === 'POST' && resp.ok && selectedHandles.size > 0) {
        const videoId = m[1];
        const handles = [...selectedHandles];
        selectedHandles.clear();
        renderChips();
        for (const h of handles) {
          try {
            await origFetch(`${prefix}/api/content-transfer/request`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              credentials: 'same-origin',
              body: JSON.stringify({
                content_type: 'video',
                content_id: videoId,
                target_channel: h,
                mode: 'co_owner',
              }),
            });
          } catch (_) {}
        }
      }
      return resp;
    };
  }

  // =========================================================================
  // TEIL 2: Studio (/studio) — Nur offene Anfragen oben + Filter & Buttons in .studio-table
  // =========================================================================
  function mountStudioIntegration() {
    if (!location.pathname.includes('/studio')) return;
    const main = document.querySelector('main');
    if (!main || main.dataset.salCtIntegrated === '1') return;
    main.dataset.salCtIntegrated = '1';

    const params = new URLSearchParams(location.search);
    const currentTab = params.get('tab') || 'channel';

    // 1. Kompaktes Anfrage-Banner (standardmäßig versteckt; wird NUR eingeblendet, wenn Anfragen offen sind)
    const reqCard = document.createElement('section');
    reqCard.className = 'sal-ct-card';
    reqCard.hidden = true;
    reqCard.innerHTML = `
      <div class="sal-ct-head">
        <h2>🔔 Offene Übertragungs- &amp; Co-Inhaber-Anfragen</h2>
        <span data-ct-status role="status" style="font-size:13px;font-weight:700;color:#15803d"></span>
      </div>
      <div class="sal-ct-list" data-ct-req-list></div>
    `;

    const h1 = main.querySelector('h1');
    if (h1 && h1.nextSibling) main.insertBefore(reqCard, h1.nextSibling);
    else main.prepend(reqCard);

    // 2. Modal für Übertragung / Co-Inhaber-Einladung
    const dialog = document.createElement('dialog');
    dialog.className = 'sal-ct-dialog';
    dialog.innerHTML = `
      <div class="sal-ct-dlg-head">
        <span>🔄 Inhalt übertragen / Co-Inhaber einladen</span>
        <button type="button" class="sal-ct-btn" data-ct-dlg-close>✕</button>
      </div>
      <form class="sal-ct-dlg-body" data-ct-dlg-form>
        <div data-ct-dlg-item style="font-weight:700;font-size:14px"></div>
        <label style="margin:0;font-size:13px;font-weight:600">Art der Übertragung
          <select name="mode" style="margin-top:4px;width:100%">
            <option value="co_owner">👥 Als Co-Inhaber (gemeinsam verwalten)</option>
            <option value="full_transfer">👑 Eigentümerschaft vollständig abtreten</option>
          </select>
        </label>
        <label style="margin:0;font-size:13px;font-weight:600">Ziel-Channel (@Handle)
          <input type="text" name="target_channel" list="sal-ct-studio-dl" required placeholder="z. B. kanalname" autocomplete="off" style="margin-top:4px">
          <datalist id="sal-ct-studio-dl"></datalist>
        </label>
        <small style="opacity:.8">Beide Seiten müssen zustimmen: Der Ziel-Channel erhält eine Benachrichtigung und muss die Anfrage im Studio annehmen.</small>
        <p data-ct-dlg-status style="margin:0;font-size:12.5px;font-weight:600;color:#b91c1c"></p>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
          <button type="button" class="sal-ct-btn" data-ct-dlg-cancel>Abbrechen</button>
          <button type="submit" class="sal-ct-btn is-primary">Anfrage senden</button>
        </div>
      </form>
    `;
    document.body.appendChild(dialog);

    const dlgForm = dialog.querySelector('[data-ct-dlg-form]');
    const dlgDl = dialog.querySelector('#sal-ct-studio-dl');
    const dlgStatus = dialog.querySelector('[data-ct-dlg-status]');
    const reqListEl = reqCard.querySelector('[data-ct-req-list]');
    const reqStatusEl = reqCard.querySelector('[data-ct-status]');

    let selectedItem = null;
    let activeFilter = 'all'; // all | own | co

    function openTransferModal(item) {
      selectedItem = item;
      dlgStatus.textContent = '';
      dialog.querySelector('[data-ct-dlg-item]').textContent = `${KIND_LABELS[item.kind] || item.kind}: ${item.title}`;
      dlgForm.elements.target_channel.value = '';
      dialog.showModal();
    }

    dialog.querySelector('[data-ct-dlg-close]').addEventListener('click', () => dialog.close());
    dialog.querySelector('[data-ct-dlg-cancel]').addEventListener('click', () => dialog.close());

    dlgForm.elements.target_channel.addEventListener('input', async () => {
      const q = dlgForm.elements.target_channel.value.trim().replace(/^@+/, '');
      if (!q) return;
      try {
        const res = await fetch(`${prefix}/api/content-transfer/channels?q=${encodeURIComponent(q)}`, { cache: 'no-store', credentials: 'same-origin' });
        if (!res.ok) return;
        const d = await res.json();
        dlgDl.innerHTML = (d.channels || []).map(c => `<option value="${esc(c.name)}">${esc(c.title)} (@${esc(c.name)})</option>`).join('');
      } catch (_) {}
    });

    dlgForm.addEventListener('submit', async ev => {
      ev.preventDefault();
      if (!selectedItem) return;
      const target = dlgForm.elements.target_channel.value.trim().replace(/^@+/, '');
      const mode = dlgForm.elements.mode.value;
      try {
        const res = await fetch(`${prefix}/api/content-transfer/request`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({
            content_type: selectedItem.content_type,
            content_id: selectedItem.content_id,
            target_channel: target,
            mode,
          }),
        });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) {
          dlgStatus.textContent = d.detail || 'Anfrage konnte nicht gesendet werden.';
        } else {
          dialog.close();
          loadAndIntegrate();
        }
      } catch (_) {
        dlgStatus.textContent = 'Verbindungsfehler.';
      }
    });

    async function respondRequest(reqId, action) {
      try {
        const res = await fetch(`${prefix}/api/content-transfer/requests/${reqId}/${action}`, {
          method: 'POST',
          credentials: 'same-origin',
        });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) {
          reqStatusEl.style.color = '#b91c1c';
          reqStatusEl.textContent = d.detail || 'Aktion fehlgeschlagen.';
        } else {
          reqStatusEl.style.color = '#15803d';
          reqStatusEl.textContent = action === 'accept' ? '✓ Übertragung angenommen!' : 'Anfrage aktualisiert.';
          loadAndIntegrate();
        }
      } catch (_) {}
    }

    function renderRequests(incoming, outgoing) {
      const total = incoming.length + outgoing.length;
      reqCard.hidden = total === 0;
      if (total === 0) return;

      const nodes = [];
      incoming.forEach(req => {
        const row = document.createElement('div');
        row.className = 'sal-ct-row';
        const modeTxt = req.mode === 'full_transfer'
          ? '<span class="sal-ct-badge">👑 Eigentum komplett übernehmen</span>'
          : '<span class="sal-ct-badge is-co">👥 Co-Inhaber werden</span>';
        row.innerHTML = `
          <div class="sal-ct-row-info">
            <div class="sal-ct-row-title">📥 ${esc(KIND_LABELS[req.kind] || req.kind)}: ${esc(req.title)}</div>
            <div class="sal-ct-row-meta">Von <strong>@${esc(req.from_channel_name)}</strong> → an <strong>@${esc(req.to_channel_name)}</strong> · ${modeTxt}</div>
          </div>
          <div class="sal-ct-actions">
            <button type="button" class="sal-ct-btn is-ok" data-act="accept">✓ Zustimmen</button>
            <button type="button" class="sal-ct-btn is-danger" data-act="decline">✕ Ablehnen</button>
          </div>
        `;
        row.querySelector('[data-act="accept"]').addEventListener('click', () => respondRequest(req.id, 'accept'));
        row.querySelector('[data-act="decline"]').addEventListener('click', () => respondRequest(req.id, 'decline'));
        nodes.push(row);
      });

      outgoing.forEach(req => {
        const row = document.createElement('div');
        row.className = 'sal-ct-row';
        const modeTxt = req.mode === 'full_transfer' ? '👑 Eigentum abtreten' : '👥 Co-Inhaber';
        row.innerHTML = `
          <div class="sal-ct-row-info">
            <div class="sal-ct-row-title">📤 ${esc(KIND_LABELS[req.kind] || req.kind)}: ${esc(req.title)}</div>
            <div class="sal-ct-row-meta">An <strong>@${esc(req.to_channel_name)}</strong> · ${modeTxt} · <em>Wartet auf Zustimmung</em></div>
          </div>
          <div class="sal-ct-actions">
            <button type="button" class="sal-ct-btn is-danger" data-act="cancel">Zurückziehen</button>
          </div>
        `;
        row.querySelector('[data-act="cancel"]').addEventListener('click', () => respondRequest(req.id, 'cancel'));
        nodes.push(row);
      });

      reqListEl.replaceChildren(...nodes);
    }

    function applyTableFilter(tbody) {
      if (!tbody) return;
      tbody.querySelectorAll('tr').forEach(tr => {
        const role = tr.dataset.salCtRole || 'own';
        if (activeFilter === 'all') tr.hidden = false;
        else if (activeFilter === 'own') tr.hidden = role !== 'own';
        else if (activeFilter === 'co') tr.hidden = role !== 'co';
      });
    }

    function enhanceStudioTable(items) {
      if (!['videos', 'shorts', 'livestreams', 'podcasts'].includes(currentTab)) return;
      const tableWrap = main.querySelector('.studio-table-wrap');
      const table = tableWrap ? tableWrap.querySelector('table.studio-table') : null;
      const tbody = table ? table.querySelector('tbody') : null;
      if (!tableWrap || !tbody) return;

      const byId = new Map(items.map(it => [`${it.content_type}:${it.content_id}`, it]));

      // 1. Bestehende eigene Zeilen markieren + "Übertragen / Co-Inhaber"-Button einfügen
      tbody.querySelectorAll('tr:not([data-sal-ct-injected])').forEach(tr => {
        tr.dataset.salCtRole = 'own';
        const editBtn = tr.querySelector('button.edit-video[data-id]');
        if (editBtn) {
          const vid = editBtn.dataset.id;
          const info = byId.get(`video:${vid}`);
          const actions = tr.querySelector('.studio-row-actions');
          if (actions && !actions.querySelector('[data-sal-ct-btn]')) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'sal-ct-btn';
            btn.dataset.salCtBtn = '1';
            btn.textContent = '🔄 Übertragen / Co-Inhaber';
            btn.addEventListener('click', () => openTransferModal(info || {
              content_type: 'video',
              content_id: vid,
              kind: currentTab === 'shorts' ? 'short' : (currentTab === 'livestreams' ? 'livestream' : 'video'),
              title: (tr.querySelector('strong')?.textContent || 'Video').trim(),
            }));
            actions.appendChild(btn);
          }
          if (info && info.co_owners && info.co_owners.length && !tr.querySelector('[data-sal-ct-co-badge]')) {
            const titleEl = tr.querySelector('td:nth-child(3) strong');
            if (titleEl) {
              const badge = document.createElement('span');
              badge.className = 'sal-ct-badge is-co';
              badge.dataset.salCtCoBadge = '1';
              badge.style.marginLeft = '6px';
              badge.textContent = '👥 Co-Inhaber: ' + info.co_owners.map(c => '@' + c.name).join(', ');
              titleEl.parentNode.insertBefore(badge, titleEl.nextSibling);
            }
          }
        } else if (currentTab === 'podcasts') {
          const podLink = tr.querySelector('a[href*="/studio/podcasts/"]');
          const pm = podLink ? podLink.getAttribute('href').match(/\/studio\/podcasts\/(\d+)/) : null;
          if (pm && !tr.querySelector('[data-sal-ct-btn]')) {
            const pid = pm[1];
            const info = byId.get(`podcast:${pid}`);
            const lastTd = tr.lastElementChild;
            if (lastTd) {
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'sal-ct-btn';
              btn.dataset.salCtBtn = '1';
              btn.style.marginLeft = '8px';
              btn.textContent = '🔄 Übertragen / Co-Inhaber';
              btn.addEventListener('click', () => openTransferModal(info || {
                content_type: 'podcast',
                content_id: pid,
                kind: 'podcast',
                title: (podLink.textContent || 'Podcast').trim(),
              }));
              lastTd.appendChild(btn);
            }
          }
        }
      });

      // 2. Co-Inhaber-Videos passend zum aktuellen Tab direkt in die Tabelle einfügen
      tbody.querySelectorAll('tr[data-sal-ct-injected="1"]').forEach(el => el.remove());

      const tabKind = currentTab === 'shorts' ? 'short'
        : currentTab === 'livestreams' ? 'livestream'
        : currentTab === 'podcasts' ? 'podcast'
        : 'video';

      const coItems = items.filter(it => !it.is_owner && it.kind === tabKind);
      coItems.forEach(item => {
        const tr = document.createElement('tr');
        tr.dataset.salCtInjected = '1';
        tr.dataset.salCtRole = 'co';
        tr.className = 'sal-ct-co-row';
        if (currentTab === 'podcasts') {
          tr.innerHTML = `
            <td><strong>${esc(item.title)}</strong> <span class="sal-ct-badge is-co">👥 Co-Inhaber</span></td>
            <td>${item.visibility === 'public' ? 'Öffentlich' : 'Privat'}</td>
            <td>—</td>
          `;
        } else {
          tr.innerHTML = `
            <td><span title="Co-Inhaber">👥</span></td>
            <td><img src="${esc(prefix)}/api/videos/${encodeURIComponent(item.content_id)}/thumbnail" alt=""></td>
            <td><strong>${esc(item.title)}</strong> <span class="sal-ct-badge is-co">👥 Co-Inhaber</span><p>${esc(item.owner_channel ? 'Hauptkanal: @' + item.owner_channel : '')}</p></td>
            <td>${item.visibility === 'public' ? 'Öffentlich' : 'Privat'}</td>
            <td>${esc(item.created_at || '')}</td>
            <td>${Number(item.views || 0)}</td>
            <td>${Number(item.comments || 0)}</td>
            <td><div class="studio-row-actions"><a class="button" href="${esc(prefix)}/watch/${encodeURIComponent(item.content_id)}">Ansehen</a></div></td>
          `;
        }
        tbody.appendChild(tr);
      });

      // 3. Filter-Leiste (Alle / Eigene / Co-Inhaber) direkt über der Tabelle einfügen
      let filterBar = tableWrap.parentNode.querySelector('[data-sal-ct-filter]');
      if (!filterBar) {
        filterBar = document.createElement('div');
        filterBar.className = 'sal-ct-filter-bar';
        filterBar.setAttribute('data-sal-ct-filter', '1');
        tableWrap.parentNode.insertBefore(filterBar, tableWrap);
      }

      const ownCount = tbody.querySelectorAll('tr[data-sal-ct-role="own"]').length;
      const coCount = coItems.length;
      filterBar.innerHTML = `
        <span class="sal-ct-filter-label">Filter:</span>
        <button type="button" class="sal-ct-tab ${activeFilter === 'all' ? 'is-active' : ''}" data-ct-f="all">Alle (${ownCount + coCount})</button>
        <button type="button" class="sal-ct-tab ${activeFilter === 'own' ? 'is-active' : ''}" data-ct-f="own">Eigene (${ownCount})</button>
        <button type="button" class="sal-ct-tab ${activeFilter === 'co' ? 'is-active' : ''}" data-ct-f="co">👥 Co-Inhaber (${coCount})</button>
      `;
      filterBar.querySelectorAll('[data-ct-f]').forEach(btn => {
        btn.addEventListener('click', () => {
          activeFilter = btn.dataset.ctF;
          filterBar.querySelectorAll('[data-ct-f]').forEach(b => b.classList.toggle('is-active', b === btn));
          applyTableFilter(tbody);
        });
      });

      applyTableFilter(tbody);
    }

    async function loadAndIntegrate() {
      try {
        const res = await fetch(`${prefix}/api/content-transfer/overview`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const data = await res.json();
        renderRequests(data.incoming || [], data.outgoing || []);
        enhanceStudioTable(data.items || []);
      } catch (_) {}
    }

    loadAndIntegrate();
  }

  function boot() {
    mountUploadCoOwners();
    mountStudioIntegration();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
