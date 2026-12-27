(() => {
  const BOOT = window.SAL_PICTURES_BOOT || {};
  const PREFIX = BOOT.prefix || '';
  if (/SALCloudAndroid/i.test(navigator.userAgent || '')) {
    document.body.classList.add('is-android-app');
  }
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  const MONTHS_SHORT = ['','Jan','Feb','Mär','Apr','Mai','Jun','Jul','Aug','Sep','Okt','Nov','Dez'];
  const MONTHS_LONG = ['','Januar','Februar','März','April','Mai','Juni','Juli','August','September','Oktober','November','Dezember'];

  let allItems = [];
  let timeline = [];
  let activeFilter = 'all';
  let activeSource = 'all';
  let activeAlbumId = null;
  let lbIndex = -1;
  let intSettings = { upload_target: 'local', immich_enabled: false, homeserver_enabled: false };

  function toast(msg) {
    const t = $('toast'); t.textContent = msg; t.style.display = 'block';
    clearTimeout(t._tm); t._tm = setTimeout(() => { t.style.display = 'none'; }, 3200);
  }

  function salDialog({ title = 'SAL Pictures', message = '', input = false, defaultValue = '', placeholder = '', okText = 'OK', cancelText = 'Abbrechen', danger = false } = {}) {
    return new Promise(resolve => {
      const overlay = document.createElement('div');
      overlay.style.cssText = 'position:fixed;inset:0;z-index:9999;display:grid;place-items:center;padding:16px;background:rgba(2,6,23,.76);backdrop-filter:blur(6px)';
      const card = document.createElement('form');
      card.style.cssText = 'width:min(420px,100%);background:#0f172a;border:1px solid #334155;border-radius:14px;padding:20px;color:#f1f5f9;box-shadow:0 24px 60px rgba(0,0,0,.55);display:grid;gap:12px';
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:15px">${esc(title)}</strong>
          <button type="button" data-dlg-cancel style="border:0;background:transparent;color:#94a3b8;font-size:16px;cursor:pointer">✕</button>
        </div>
        ${message ? `<p style="margin:0;font-size:13.5px;color:#cbd5e1;line-height:1.5">${esc(message)}</p>` : ''}
        ${input ? `<input id="salDlgInput" value="${esc(defaultValue)}" placeholder="${esc(placeholder)}" style="padding:9px 11px;border-radius:9px;border:1px solid #475569;background:#020617;color:#fff;font:inherit">` : ''}
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
          <button type="button" class="btn sm" data-dlg-cancel>${esc(cancelText)}</button>
          <button type="submit" class="btn ${danger ? 'danger' : 'primary'} sm">${esc(okText)}</button>
        </div>
      `;
      overlay.appendChild(card);
      document.body.appendChild(overlay);
      const inp = card.querySelector('#salDlgInput');
      if (inp) { inp.focus(); inp.select?.(); }
      const done = val => {
        document.removeEventListener('keydown', onKey);
        overlay.remove();
        resolve(val);
      };
      const onKey = ev => { if (ev.key === 'Escape') done(null); };
      document.addEventListener('keydown', onKey);
      overlay.addEventListener('click', ev => { if (ev.target === overlay) done(null); });
      card.querySelectorAll('[data-dlg-cancel]').forEach(b => b.onclick = () => done(null));
      card.onsubmit = ev => { ev.preventDefault(); done(input ? (inp?.value ?? '') : true); };
    });
  }

  async function api(path, opts = {}) {
    const r = await fetch(PREFIX + path, {
      method: opts.method || 'GET',
      headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      credentials: 'same-origin',
    });
    const d = await r.json().catch(() => ({}));
    if (r.status === 401) { $('appShell').hidden = true; $('loginView').hidden = false; throw new Error('Bitte anmelden.'); }
    if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
    return d;
  }

  function fmtDayTitle(dateKey) {
    const [y, m, d] = dateKey.split('-').map(Number);
    return `${d}. ${MONTHS_LONG[m] || m} ${y}`;
  }

  async function loadMedia() {
    const params = new URLSearchParams();
    if (activeFilter === 'image' || activeFilter === 'video') params.set('media_type', activeFilter);
    if (activeFilter === 'favorites') params.set('favorites', '1');
    if (activeSource && activeSource !== 'all') params.set('source', activeSource);
    if (activeAlbumId !== null) params.set('album_id', String(activeAlbumId));
    const q = $('searchInput').value.trim();
    if (q) params.set('q', q);

    try {
      const data = await api('/api/media?' + params.toString());
      allItems = data.items || [];
      timeline = data.timeline || [];
      renderStream();
      renderTimelineRail();
    } catch (e) {
      $('streamContent').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  function renderStream() {
    if (!allItems.length) {
      $('streamContent').innerHTML = '<div style="text-align:center;padding:56px 20px;color:var(--muted)"><div style="font-size:48px;margin-bottom:8px">📸</div><strong>Noch keine Fotos oder Videos hier.</strong><p>Ziehe Dateien per Drag &amp; Drop hinein oder klicke oben auf „⬆ Fotos / Videos“.<br>Alle Uploads landen automatisch in Jahr/Monat/Tag-Ordnern in <code>.SAL Pictures</code>.</p></div>';
      return;
    }
    const groups = new Map();
    for (let i = 0; i < allItems.length; i++) {
      const it = allItems[i];
      if (!groups.has(it.date_key)) groups.set(it.date_key, []);
      groups.get(it.date_key).push({ it, idx: i });
    }
    let html = '';
    for (const [dateKey, entries] of groups.entries()) {
      const monthKey = dateKey.slice(0, 7);
      html += `<section class="day-group" data-day="${esc(dateKey)}" data-month="${esc(monthKey)}">
        <div class="day-head"><span>${esc(fmtDayTitle(dateKey))}</span><small>${entries.length} ${entries.length === 1 ? 'Element' : 'Elemente'}</small></div>
        <div class="photo-grid">
          ${entries.map(({ it, idx }) => `
            <div class="photo-tile" data-idx="${idx}" title="${esc(it.filename)}">
              ${it.media_type === 'video'
                ? `<video muted preload="metadata" src="${esc(it.file_url)}#t=0.5"></video><span class="tile-badge">🎬 Video</span>`
                : `<img loading="lazy" src="${esc(it.thumb_url)}" alt="${esc(it.filename)}">`}
              ${it.source === 'immich' ? '<span class="tile-badge" style="left:6px;right:auto;background:rgba(124,58,237,.85)">🟣 Immich</span>' : ''}
              ${it.source === 'homeserver' ? '<span class="tile-badge" style="left:6px;right:auto;background:rgba(2,132,199,.85)">🏠 Home</span>' : ''}
              ${it.is_favorite ? '<span class="tile-fav">⭐</span>' : ''}
            </div>
          `).join('')}
        </div>
      </section>`;
    }
    $('streamContent').innerHTML = html;
    $('streamContent').querySelectorAll('.photo-tile').forEach(el => {
      el.onclick = () => openLightbox(Number(el.dataset.idx));
    });
  }

  function renderTimelineRail() {
    const rail = $('timelineRail');
    if (!timeline.length) { rail.innerHTML = ''; return; }
    let lastYear = null;
    const rows = [];
    for (const entry of timeline) {
      if (entry.year !== lastYear) {
        lastYear = entry.year;
        rows.push(`<button type="button" class="tl-item is-year" data-jump="${esc(entry.month_key)}" data-lbl="${entry.year}">${entry.year}</button>`);
      }
      rows.push(`<button type="button" class="tl-item" data-jump="${esc(entry.month_key)}" data-lbl="${MONTHS_LONG[entry.month]} ${entry.year} (${entry.count})">${MONTHS_SHORT[entry.month]}</button>`);
    }
    rail.innerHTML = rows.join('');

    const jumpTo = (monthKey, clientY, label) => {
      const target = $('streamContent').querySelector(`[data-month="${monthKey}"]`);
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      rail.querySelectorAll('.tl-item').forEach(b => b.classList.toggle('active', b.dataset.jump === monthKey));
      if (label && clientY) {
        const tip = $('tlTooltip');
        tip.textContent = label;
        tip.style.top = Math.max(66, Math.min(window.innerHeight - 44, clientY - 16)) + 'px';
        tip.hidden = false;
        clearTimeout(tip._tm);
        tip._tm = setTimeout(() => { tip.hidden = true; }, 1100);
      }
    };

    rail.querySelectorAll('.tl-item').forEach(btn => {
      btn.onclick = ev => jumpTo(btn.dataset.jump, ev.clientY, btn.dataset.lbl);
      btn.onmouseenter = ev => {
        const tip = $('tlTooltip');
        tip.textContent = btn.dataset.lbl;
        tip.style.top = Math.max(66, Math.min(window.innerHeight - 44, ev.clientY - 16)) + 'px';
        tip.hidden = false;
      };
      btn.onmouseleave = () => { $('tlTooltip').hidden = true; };
    });

    // Pointer scrubbing along the timeline rail
    let scrubbing = false;
    const scrubAt = ev => {
      const el = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.tl-item');
      if (el) jumpTo(el.dataset.jump, ev.clientY, el.dataset.lbl);
    };
    rail.onpointerdown = ev => { scrubbing = true; rail.setPointerCapture?.(ev.pointerId); scrubAt(ev); };
    rail.onpointermove = ev => { if (scrubbing) scrubAt(ev); };
    rail.onpointerup = () => { scrubbing = false; };
  }

  // Highlight active month on scroll
  function bindScrollSync() {
    let raf = 0;
    $('streamPane').addEventListener('scroll', () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        const paneTop = $('streamPane').getBoundingClientRect().top + 40;
        const groups = $('streamContent').querySelectorAll('.day-group');
        let activeMonth = '';
        for (const g of groups) {
          if (g.getBoundingClientRect().top <= paneTop) activeMonth = g.dataset.month;
          else break;
        }
        if (activeMonth) {
          $('timelineRail').querySelectorAll('.tl-item').forEach(b => b.classList.toggle('active', !b.classList.contains('is-year') && b.dataset.jump === activeMonth));
        }
      });
    });
  }

  // ---------------- LIGHTBOX ----------------
  function openLightbox(idx) {
    if (idx < 0 || idx >= allItems.length) return;
    lbIndex = idx;
    const it = allItems[idx];
    const isLocal = !it.source || it.source === 'local';
    const srcLabel = it.source === 'immich' ? '🟣 Immich' : (it.source === 'homeserver' ? '🏠 Home-Server' : '☁️ .SAL Pictures');
    $('lbTitle').textContent = it.filename;
    $('lbFavBtn').hidden = !isLocal;
    $('lbCaptionBtn').hidden = !isLocal;
    $('lbDeleteBtn').hidden = !(isLocal || it.source === 'homeserver');
    $('lbFavBtn').textContent = it.is_favorite ? '⭐ Favorit ✓' : '☆ Favorit';
    $('lbDownloadBtn').href = it.file_url + '?download=1';
    $('lbMeta').textContent = `📅 ${fmtDayTitle(it.date_key)} · ${srcLabel} · ${it.rel_path || ''}`;
    $('lbCaption').textContent = it.caption || '';
    $('lbMediaSlot').innerHTML = it.media_type === 'video'
      ? `<video controls autoplay src="${esc(it.file_url)}"></video>`
      : `<img src="${esc(it.file_url)}" alt="${esc(it.filename)}">`;
    $('lightbox').hidden = false;
  }

  function closeLightbox() { $('lbMediaSlot').innerHTML = ''; $('lightbox').hidden = true; lbIndex = -1; }

  function fmtSize(b) {
    const n = Number(b || 0);
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1).replace('.', ',') + ' MB';
    return (n / 1073741824).toFixed(2).replace('.', ',') + ' GB';
  }

  function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    let totalBytes = 0;
    for (const f of fileList) {
      totalBytes += Number(f.size || 0);
      fd.append('files', f);
      fd.append('last_modified_ms', String(f.lastModified || Date.now()));
    }
    const xhr = new XMLHttpRequest();
    xhr.open('POST', PREFIX + '/api/upload');
    xhr.withCredentials = true;
    $('uploadProg').hidden = false;
    $('uploadProgText').textContent = `Lade ${fileList.length} Datei(en) (${fmtSize(totalBytes)}) hoch …`;
    $('uploadProgBar').value = 0;
    xhr.upload.onprogress = ev => { if (ev.lengthComputable) $('uploadProgBar').value = Math.round((ev.loaded / ev.total) * 100); };
    xhr.onload = () => {
      $('uploadProg').hidden = true;
      if (xhr.status >= 200 && xhr.status < 300) {
        let tgt = intSettings.upload_target || 'local';
        try { tgt = JSON.parse(xhr.responseText).target || tgt; } catch (_) {}
        const where = tgt === 'homeserver' ? 'an Home-Server durchgereicht' : (tgt === 'immich' ? 'direkt an Immich gesendet' : 'erfolgreich hochgeladen');
        const label = fileList.length === 1 ? '1 Datei' : `${fileList.length} Bilder/Dateien`;
        toast(`✅ ${label} (${fmtSize(totalBytes)}) ${where} — lokale Kopien können auf Wunsch gelöscht werden.`);
        loadMedia();
      } else {
        let msg = 'Upload fehlgeschlagen.';
        try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
        toast('❌ ' + msg);
      }
    };
    xhr.onerror = () => { $('uploadProg').hidden = true; toast('❌ Netzwerkfehler.'); };
    xhr.send(fd);
  }

  async function loadAlbums() {
    try {
      const { albums } = await api('/api/albums');
      $('albumsNav').innerHTML = (albums || []).map(a =>
        `<button type="button" class="nav-btn ${activeAlbumId === a.id ? 'active' : ''}" data-alb="${a.id}">📁 ${esc(a.name)} <small style="margin-left:auto;color:var(--muted)">${a.count}</small></button>`
      ).join('');
      $('albumsNav').querySelectorAll('[data-alb]').forEach(b => {
        b.onclick = () => {
          activeAlbumId = Number(b.dataset.alb); activeFilter = 'all';
          document.querySelectorAll('.nav-btn').forEach(x => x.classList.remove('active'));
          b.classList.add('active');
          $('leftNav').classList.remove('open');
          loadMedia();
        };
      });
    } catch (_) {}
  }

  async function loadIntegrations() {
    try {
      const res = await api('/api/integrations');
      intSettings = res.settings || intSettings;
      if ($('intUploadTarget')) $('intUploadTarget').value = intSettings.upload_target || 'local';
      if ($('intImmichEnabled')) $('intImmichEnabled').checked = Boolean(intSettings.immich_enabled);
      if ($('intImmichUrl')) $('intImmichUrl').value = intSettings.immich_url || '';
      if ($('intImmichKey')) {
        $('intImmichKey').value = '';
        $('intImmichKey').placeholder = intSettings.immich_api_key_set ? '•••••••• (gespeichert – leer lassen zum Behalten)' : 'Immich API-Schlüssel';
      }
      if ($('intHsEnabled')) $('intHsEnabled').checked = Boolean(intSettings.homeserver_enabled);
      if ($('intHsUrl')) $('intHsUrl').value = intSettings.homeserver_url || '';
      if ($('intHsKey')) {
        $('intHsKey').value = '';
        $('intHsKey').placeholder = intSettings.homeserver_api_key_set ? '•••••••• (gespeichert – leer lassen zum Behalten)' : 'Home-Server Node API-Schlüssel';
      }
      if ($('navSourceImmich')) $('navSourceImmich').hidden = !intSettings.immich_enabled;
      if ($('navSourceHomeserver')) $('navSourceHomeserver').hidden = !intSettings.homeserver_enabled;
      const tgtLabel = intSettings.upload_target === 'homeserver' ? ' → 🏠 Home' : (intSettings.upload_target === 'immich' ? ' → 🟣 Immich' : '');
      if ($('uploadBtn')) $('uploadBtn').textContent = '⬆ Fotos / Videos' + tgtLabel;
    } catch (_) {}
  }

  async function loadProfileMenu() {
    try {
      const meRes = await fetch(PREFIX + '/api/me', { credentials: 'same-origin' });
      const meData = await meRes.json();
      if (!meData.authenticated) return false;
      const u = meData.user, ap = meData.active_profile || { type: 'user', icon: '👤', label: u.display_name || u.username };
      $('profileAvatarImg').src = u.avatar_url + '?v=' + Date.now();
      $('profileLabelTop').textContent = (ap.type !== 'user' ? ap.icon + ' ' : '') + (ap.label || u.username);
      $('pdName').textContent = ap.label || u.username;
      $('pdRole').textContent = ap.type === 'user' ? `@${u.username}` : `${ap.icon} ${{channel:'Channel',artist:'Music',fanpage:'Fanpage'}[ap.type] || ap.type}`;
      if ($('openSeoAdminBtn')) $('openSeoAdminBtn').hidden = u.role !== 'admin';

      // Load profile switcher gracefully — never kick authenticated user back to login if /api/profiles fails
      try {
        const pData = await api('/api/profiles');
        const act = pData.active || {};
        const box = $('profileSwitcherList');
        box.innerHTML = (pData.profiles || []).map(p => {
          const isCur = p.type === act.type && String(p.id) === String(act.id);
          const roles = Array.isArray(p.roles) ? p.roles : [];
          const pillsHtml = roles.length
            ? `<span class="sw-pills">${roles.map(r => `<button type="button" class="sw-pill" data-swtype="${esc(p.type)}" data-swid="${esc(p.id)}" title="${esc(r.label)}: ${esc(p.label)}">${esc(r.label)}${isCur ? ' ✓' : ''}</button>`).join('')}</span>`
            : `<small style="font-size:10.5px;color:var(--muted)">${isCur ? '✓ Aktiv' : 'Persönlich'}</small>`;
          return `<div class="sw-group ${isCur ? 'active' : ''}">
            <button type="button" class="sw-main" data-swtype="${esc(p.type)}" data-swid="${esc(p.id)}">
              <img class="avatar-img" style="width:22px;height:22px;flex:none" src="${esc(p.avatar_url)}" alt="">
              <span style="min-width:0;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.label)}</span>
            </button>
            ${pillsHtml}
          </div>`;
        }).join('');
        box.querySelectorAll('[data-swtype]').forEach(b => {
          b.onclick = async () => {
            try {
              await api('/api/profile/switch', { method: 'POST', body: { type: b.dataset.swtype, id: b.dataset.swid } });
              $('profileDropdown').hidden = true;
              activeAlbumId = null;
              await loadProfileMenu();
              await loadIntegrations();
              await Promise.all([loadMedia(), loadAlbums()]);
              toast('🔄 Profil gewechselt!');
            } catch (e) { toast(e.message); }
          };
        });
      } catch (_) {}
      return true;
    } catch (_) { return false; }
  }

  async function boot() {
    if (BOOT.cloud_url) $('cloudLink').href = BOOT.cloud_url;
    const ok = await loadProfileMenu();
    if (!ok) { $('loginView').hidden = false; return; }

    $('appShell').hidden = false;
    bindScrollSync();

    $('profileMenuBtn').onclick = ev => { ev.stopPropagation(); $('profileDropdown').hidden = !$('profileDropdown').hidden; };
    document.addEventListener('click', () => { if ($('profileDropdown')) $('profileDropdown').hidden = true; });

    $('navToggleBtn').onclick = () => $('leftNav').classList.toggle('open');
    $('logoutBtn').onclick = async () => { await api('/api/logout', { method: 'POST' }); $('appShell').hidden = true; $('loginView').hidden = false; };
    $('uploadBtn').onclick = () => $('uploadInput').click();
    $('uploadInput').onchange = ev => { uploadFiles(ev.target.files); ev.target.value = ''; };

    const sp = $('streamPane');
    sp.addEventListener('dragover', ev => { ev.preventDefault(); sp.classList.add('drag-over'); });
    sp.addEventListener('dragleave', ev => { if (ev.target === sp) sp.classList.remove('drag-over'); });
    sp.addEventListener('drop', ev => { ev.preventDefault(); sp.classList.remove('drag-over'); if (ev.dataTransfer?.files?.length) uploadFiles(ev.dataTransfer.files); });

    document.querySelectorAll('.nav-btn[data-filter]').forEach(b => {
      b.onclick = () => {
        activeFilter = b.dataset.filter; activeSource = 'all'; activeAlbumId = null;
        document.querySelectorAll('.nav-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        $('leftNav').classList.remove('open');
        loadMedia();
      };
    });

    document.querySelectorAll('.nav-btn[data-source]').forEach(b => {
      b.onclick = () => {
        activeSource = b.dataset.source; activeFilter = 'all'; activeAlbumId = null;
        document.querySelectorAll('.nav-btn').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        $('leftNav').classList.remove('open');
        loadMedia();
      };
    });

    if ($('openIntegrationsBtn')) {
      $('openIntegrationsBtn').onclick = async () => {
        await loadIntegrations();
        $('integrationsModal').hidden = false;
      };
    }
    if ($('closeIntegrationsBtn')) {
      $('closeIntegrationsBtn').onclick = () => { $('integrationsModal').hidden = true; };
    }
    if ($('testImmichBtn')) {
      $('testImmichBtn').onclick = async () => {
        $('testImmichOut').textContent = 'Teste …';
        try {
          const r = await api('/api/integrations/test-immich', {
            method: 'POST',
            body: { immich_url: $('intImmichUrl').value.trim(), immich_api_key: $('intImmichKey').value.trim() },
          });
          $('testImmichOut').textContent = '✅ ' + r.message;
        } catch (e) { $('testImmichOut').textContent = '❌ ' + e.message; }
      };
    }
    if ($('testHsBtn')) {
      $('testHsBtn').onclick = async () => {
        $('testHsOut').textContent = 'Teste …';
        try {
          const r = await api('/api/integrations/test-homeserver', {
            method: 'POST',
            body: { homeserver_url: $('intHsUrl').value.trim(), homeserver_api_key: $('intHsKey').value.trim() },
          });
          $('testHsOut').textContent = '✅ ' + r.message;
        } catch (e) { $('testHsOut').textContent = '❌ ' + e.message; }
      };
    }
    if ($('integrationsForm')) {
      $('integrationsForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          await api('/api/integrations', {
            method: 'PUT',
            body: {
              upload_target: $('intUploadTarget').value,
              immich_enabled: $('intImmichEnabled').checked,
              immich_url: $('intImmichUrl').value.trim(),
              immich_api_key: $('intImmichKey').value.trim(),
              homeserver_enabled: $('intHsEnabled').checked,
              homeserver_url: $('intHsUrl').value.trim(),
              homeserver_api_key: $('intHsKey').value.trim(),
            },
          });
          $('integrationsModal').hidden = true;
          await loadIntegrations();
          await loadMedia();
          toast('✅ Speicher- & API-Einstellungen gespeichert!');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }

    $('newAlbumBtn').onclick = async () => {
      const name = await salDialog({ title: '📁 Neues Album', input: true, placeholder: 'Name des neuen Albums …', okText: 'Erstellen' });
      if (!name || !name.trim()) return;
      await api('/api/albums', { method: 'POST', body: { name: name.trim() } });
      loadAlbums();
    };

    let stm; $('searchInput').oninput = () => { clearTimeout(stm); stm = setTimeout(loadMedia, 250); };

    $('lbCloseBtn').onclick = closeLightbox;
    $('lbPrevBtn').onclick = () => openLightbox((lbIndex - 1 + allItems.length) % allItems.length);
    $('lbNextBtn').onclick = () => openLightbox((lbIndex + 1) % allItems.length);
    $('lbFavBtn').onclick = async () => {
      if (lbIndex < 0) return;
      const it = allItems[lbIndex];
      const res = await api(`/api/media/${it.id}/favorite`, { method: 'POST' });
      it.is_favorite = res.is_favorite;
      openLightbox(lbIndex); renderStream();
    };
    $('lbCaptionBtn').onclick = async () => {
      if (lbIndex < 0) return;
      const it = allItems[lbIndex];
      const cap = await salDialog({ title: '✎ Beschreibung / Notiz', input: true, defaultValue: it.caption || '', placeholder: 'Notiz eingeben …', okText: 'Speichern' });
      if (cap === null) return;
      await api(`/api/media/${it.id}`, { method: 'PATCH', body: { caption: cap } });
      it.caption = cap; openLightbox(lbIndex);
    };
    $('lbDeleteBtn').onclick = async () => {
      if (lbIndex < 0 || !await salDialog({ title: 'Medium löschen', message: 'Dieses Medium wirklich unwiderruflich löschen?', okText: 'Löschen', danger: true })) return;
      const it = allItems[lbIndex];
      if (it.source === 'homeserver' && it.token) {
        await api(`/api/homeserver/assets/${encodeURIComponent(it.token)}`, { method: 'DELETE' });
      } else {
        await api(`/api/media/${it.id}`, { method: 'DELETE' });
      }
      closeLightbox(); loadMedia(); toast('Gelöscht.');
    };
    document.addEventListener('keydown', ev => {
      if ($('lightbox').hidden) return;
      if (ev.key === 'Escape') closeLightbox();
      if (ev.key === 'ArrowLeft') openLightbox((lbIndex - 1 + allItems.length) % allItems.length);
      if (ev.key === 'ArrowRight') openLightbox((lbIndex + 1) % allItems.length);
    });

    await loadIntegrations();
    await Promise.all([loadMedia(), loadAlbums()]);
  }

  boot();
})();
