(() => {
  const BOOT = window.SAL_CLOUD_BOOT || {};
  const PREFIX = BOOT.prefix || '';
  if (/SALCloudAndroid/i.test(navigator.userAgent || '')) {
    document.body.classList.add('is-android-app');
  }
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));

  let me = null;
  let isAdmin = false;
  let route = 'files';
  let currentFolderId = null;
  let currentPlatformRoot = '';
  let currentPlatformPath = '';
  let showHiddenFolders = localStorage.getItem('sal_cloud_hidden') === '1';
  let currentItems = [];
  let selectedItemId = null;
  let activeRightTab = 'chat';
  let cachedContacts = [];
  let cachedAdminUsers = [];
  let calDavUrl = '';
  let cardDavUrl = '';
  let officeEditor = null;
  let chatLoaded = false;

  // Markdown editor state
  let mdEditingItem = null;

  // Music player state
  let playlist = [];
  let playIdx = -1;

  function toast(msg) {
    const t = $('toast');
    t.textContent = msg;
    t.style.display = 'block';
    clearTimeout(t._tm);
    t._tm = setTimeout(() => { t.style.display = 'none'; }, 3400);
  }

  function salDialog({ title = 'SAL Cloud', message = '', fields = null, okText = 'OK', cancelText = 'Abbrechen', danger = false } = {}) {
    return new Promise(resolve => {
      const overlay = document.createElement('div');
      overlay.style.cssText = 'position:fixed;inset:0;z-index:9999;display:grid;place-items:center;padding:16px;background:rgba(2,6,23,.76);backdrop-filter:blur(6px)';
      const card = document.createElement('form');
      card.style.cssText = 'width:min(440px,100%);background:#0f172a;border:1px solid #334155;border-radius:14px;padding:20px;color:#f1f5f9;box-shadow:0 24px 60px rgba(0,0,0,.55);display:grid;gap:12px';
      let fieldsHtml = '';
      if (Array.isArray(fields)) {
        fieldsHtml = fields.map((f, i) => {
          const fid = `salDlgField_${i}`;
          if (f.type === 'select') {
            return `<label style="display:grid;gap:5px;font-size:13px;color:#cbd5e1"><span>${esc(f.label || '')}</span><select id="${fid}" style="padding:9px 11px;border-radius:9px;border:1px solid #475569;background:#020617;color:#fff;font:inherit">${(f.options || []).map(o => `<option value="${esc(o.value)}" ${o.value === f.value ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select></label>`;
          }
          if (f.type === 'textarea') {
            return `<label style="display:grid;gap:5px;font-size:13px;color:#cbd5e1"><span>${esc(f.label || '')}</span><textarea id="${fid}" rows="3" placeholder="${esc(f.placeholder || '')}" style="padding:9px 11px;border-radius:9px;border:1px solid #475569;background:#020617;color:#fff;font:inherit;resize:vertical">${esc(f.value || '')}</textarea></label>`;
          }
          return `<label style="display:grid;gap:5px;font-size:13px;color:#cbd5e1"><span>${esc(f.label || '')}</span><input id="${fid}" type="${esc(f.type || 'text')}" value="${esc(f.value || '')}" placeholder="${esc(f.placeholder || '')}" style="padding:9px 11px;border-radius:9px;border:1px solid #475569;background:#020617;color:#fff;font:inherit"></label>`;
        }).join('');
      }
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:15px">${esc(title)}</strong>
          <button type="button" data-dlg-cancel style="border:0;background:transparent;color:#94a3b8;font-size:16px;cursor:pointer">✕</button>
        </div>
        ${message ? `<p style="margin:0;font-size:13.5px;color:#cbd5e1;line-height:1.5">${esc(message)}</p>` : ''}
        ${fieldsHtml}
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
          <button type="button" class="btn sm" data-dlg-cancel>${esc(cancelText)}</button>
          <button type="submit" class="btn ${danger ? 'danger' : 'primary'} sm">${esc(okText)}</button>
        </div>
      `;
      overlay.appendChild(card);
      document.body.appendChild(overlay);
      const firstInput = card.querySelector('input,textarea,select');
      if (firstInput) { firstInput.focus(); firstInput.select?.(); }
      const done = val => {
        document.removeEventListener('keydown', onKey);
        overlay.remove();
        resolve(val);
      };
      const onKey = ev => { if (ev.key === 'Escape') done(null); };
      document.addEventListener('keydown', onKey);
      overlay.addEventListener('click', ev => { if (ev.target === overlay) done(null); });
      card.querySelectorAll('[data-dlg-cancel]').forEach(b => b.onclick = () => done(null));
      card.onsubmit = ev => {
        ev.preventDefault();
        if (!Array.isArray(fields)) return done(true);
        const out = {};
        fields.forEach((f, i) => { out[f.name] = card.querySelector(`#salDlgField_${i}`)?.value ?? ''; });
        done(out);
      };
    });
  }

  async function salPrompt(title, defaultValue = '', placeholder = '', okText = 'Speichern') {
    const res = await salDialog({
      title,
      fields: [{ name: 'val', label: '', value: defaultValue, placeholder }],
      okText,
    });
    return res ? res.val : null;
  }

  async function salConfirm(message, { title = 'Bestätigen', okText = 'Bestätigen', danger = false } = {}) {
    return Boolean(await salDialog({ title, message, okText, danger }));
  }

  function fmtSize(b) {
    const n = Number(b || 0);
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
    return (n / 1073741824).toFixed(2) + ' GB';
  }

  function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '0:00';
    const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function fmtDate(iso) {
    if (!iso) return '—';
    try { return new Date(iso).toLocaleString('de-DE'); } catch (_) { return iso; }
  }

  async function api(path, opts = {}) {
    const r = await fetch(PREFIX + path, {
      method: opts.method || 'GET',
      headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      credentials: 'same-origin',
    });
    const d = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showLogin();
      throw new Error('Bitte neu anmelden.');
    }
    if (!r.ok) throw new Error(d.detail || d.error || ('HTTP ' + r.status));
    return d;
  }

  // ---------------- SAFE MARKDOWN RENDERER ----------------
  function renderMarkdown(src) {
    const lines = String(src || '').replace(/\r\n/g, '\n').split('\n');
    let out = [], inCode = false, codeBuf = [], inUl = false, inTable = false, tableRows = [];

    const inline = txt => {
      let s = esc(txt);
      s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
      s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      s = s.replace(/\*([^*]+)\*/g, '<em>$1</em>');
      s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
      return s;
    };
    const flushUl = () => { if (inUl) { out.push('</ul>'); inUl = false; } };
    const flushTable = () => {
      if (!inTable) return;
      if (tableRows.length) {
        let html = '<table><thead><tr>' + tableRows[0].map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>';
        for (let i = 1; i < tableRows.length; i++) {
          html += '<tr>' + tableRows[i].map(c => `<td>${inline(c)}</td>`).join('') + '</tr>';
        }
        html += '</tbody></table>';
        out.push(html);
      }
      inTable = false; tableRows = [];
    };

    for (const rawLine of lines) {
      if (rawLine.trim().startsWith('```')) {
        flushUl(); flushTable();
        if (inCode) {
          out.push('<pre><code>' + esc(codeBuf.join('\n')) + '</code></pre>');
          inCode = false; codeBuf = [];
        } else { inCode = true; }
        continue;
      }
      if (inCode) { codeBuf.push(rawLine); continue; }

      if (rawLine.trim().startsWith('|') && rawLine.trim().endsWith('|')) {
        flushUl();
        const cells = rawLine.trim().slice(1, -1).split('|').map(c => c.trim());
        if (cells.every(c => /^:?-{2,}:?$/.test(c))) { inTable = true; continue; }
        inTable = true; tableRows.push(cells);
        continue;
      } else { flushTable(); }

      const h = rawLine.match(/^(#{1,4})\s+(.*)$/);
      if (h) { flushUl(); const lvl = h[1].length; out.push(`<h${lvl}>${inline(h[2])}</h${lvl}>`); continue; }
      if (/^---+$/.test(rawLine.trim())) { flushUl(); out.push('<hr>'); continue; }
      if (rawLine.startsWith('> ')) { flushUl(); out.push(`<blockquote>${inline(rawLine.slice(2))}</blockquote>`); continue; }
      const chk = rawLine.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)$/);
      if (chk) {
        if (!inUl) { out.push('<ul style="list-style:none;padding-left:6px">'); inUl = true; }
        out.push(`<li>${chk[1].toLowerCase() === 'x' ? '☑' : '☐'} ${inline(chk[2])}</li>`);
        continue;
      }
      const li = rawLine.match(/^\s*[-*]\s+(.*)$/);
      if (li) {
        if (!inUl) { out.push('<ul>'); inUl = true; }
        out.push(`<li>${inline(li[1])}</li>`);
        continue;
      }
      flushUl();
      if (!rawLine.trim()) continue;
      out.push(`<p>${inline(rawLine)}</p>`);
    }
    flushUl(); flushTable();
    if (inCode) out.push('<pre><code>' + esc(codeBuf.join('\n')) + '</code></pre>');
    return out.join('\n') || '<p style="color:var(--muted)">Leeres Dokument …</p>';
  }

  function showLogin() {
    $('appShell').hidden = true;
    $('loginView').hidden = false;
    const err = new URLSearchParams(location.search).get('sso_error');
    if (err) {
      $('ssoErrorMsg').hidden = false;
      $('ssoErrorMsg').textContent = 'SSO-Anmeldung konnte nicht abgeschlossen werden. Bitte erneut versuchen.';
    }
  }

  // ---------------- RIGHT PANEL (INFO | TEILEN | SAL CHAT) ----------------
  function setRightVisible(show) {
    const ws = $('workspace');
    const sb = $('chatSidebar');
    if (window.innerWidth <= 960) sb.classList.toggle('open', show);
    else ws.classList.toggle('chat-hidden', !show);
    if (show && activeRightTab === 'chat' && !chatLoaded && BOOT.chat_url) {
      chatLoaded = true;
      $('chatIframe').src = BOOT.chat_url;
    }
  }

  function switchRightTab(tab, ensureOpen = true) {
    activeRightTab = tab;
    document.querySelectorAll('[data-rtab]').forEach(b => b.classList.toggle('active', b.dataset.rtab === tab));
    $('rightPaneInfo').hidden = tab !== 'info';
    $('rightPaneShare').hidden = tab !== 'share';
    $('rightPaneChat').hidden = tab !== 'chat';
    if (ensureOpen) setRightVisible(true);
    if (tab === 'chat' && !chatLoaded && BOOT.chat_url) {
      chatLoaded = true;
      $('chatIframe').src = BOOT.chat_url;
    }
  }

  async function inspectItem(itemId, tab = 'info') {
    selectedItemId = Number(itemId);
    document.querySelectorAll('.file-row').forEach(r => r.classList.toggle('is-selected', Number(r.dataset.rid) === selectedItemId));
    switchRightTab(tab, true);
    $('rightPaneInfo').innerHTML = '<p style="color:var(--muted);font-size:13px">Lade Details …</p>';
    $('rightPaneShare').innerHTML = '<p style="color:var(--muted);font-size:13px">Lade Freigaben …</p>';
    try {
      const data = await api(`/api/files/${selectedItemId}/details`);
      const it = data.item;
      const shares = data.shares || [];

      // Render INFO tab
      $('rightPaneInfo').innerHTML = `
        <div class="insp-hero">
          <div class="insp-ico">${iconFor(it)}</div>
          <div style="min-width:0">
            <div style="font-weight:800;font-size:14.5px;overflow-wrap:anywhere">${esc(it.name)}</div>
            <div style="margin-top:4px">${permBadge(it)}</div>
          </div>
        </div>
        <div class="insp-kv">
          <span>Typ</span><strong>${it.is_folder ? 'Ordner' : esc((it.ext || it.kind).toUpperCase())}</strong>
          <span>Größe</span><strong>${it.is_folder ? '—' : fmtSize(it.file_size)}</strong>
          <span>Besitzer</span><strong>${esc(it.owner || 'System')}</strong>
          <span>Erstellt</span><strong>${esc(fmtDate(it.created_at))}</strong>
          <span>Favorit</span><strong>${it.is_favorite ? '⭐ Ja' : 'Nein'}</strong>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${it.kind === 'markdown' ? `<button type="button" class="btn primary sm" id="inspOpenMd">🗒️ Markdown bearbeiten</button>` : ''}
          ${it.office_editable ? `<button type="button" class="btn primary sm" id="inspOpenOff">✏️ Euro-Office</button>` : ''}
          ${!it.is_folder ? `<a class="btn sm" href="${esc(it.download_url)}">⬇ Download</a>` : ''}
          <button type="button" class="btn sm" id="inspGoShare">🔗 Teilen</button>
          ${it.can_manage ? `<button type="button" class="btn sm" id="inspRename">✎ Umbenennen</button>` : ''}
        </div>
      `;
      if ($('inspOpenMd')) $('inspOpenMd').onclick = () => openMarkdownEditor(it);
      if ($('inspOpenOff')) $('inspOpenOff').onclick = () => openEuroOffice(it);
      if ($('inspGoShare')) $('inspGoShare').onclick = () => switchRightTab('share', true);
      if ($('inspRename')) $('inspRename').onclick = () => renameItemPrompt(it);

      // Render SHARE tab
      $('rightPaneShare').innerHTML = `
        <div class="insp-hero" style="padding:10px">
          <div class="insp-ico" style="font-size:24px">🔗</div>
          <div style="min-width:0"><strong style="font-size:13.5px;overflow-wrap:anywhere">${esc(it.name)}</strong><div style="font-size:11.5px;color:var(--muted)">Freigabe &amp; Links</div></div>
        </div>
        ${it.can_manage ? `
        <form id="inspPermForm" class="card" style="padding:12px">
          <h4 style="margin:0 0 8px;font-size:13.5px">Interne Berechtigung</h4>
          <label class="field">Zugriff
            <select id="inspPermType">
              <option value="private" ${it.perm_type==='private'?'selected':''}>🔒 Privat (nur ich)</option>
              <option value="public" ${it.perm_type==='public'?'selected':''}>🌐 Öffentlich (alle SAL-Nutzer)</option>
              <option value="group" ${it.perm_type==='group'?'selected':''}>👥 Gruppe</option>
              <option value="user" ${it.perm_type==='user'?'selected':''}>👤 Bestimmte Benutzer</option>
            </select>
          </label>
          <label class="field" id="inspGrpWrap" ${it.perm_type==='group'?'':'hidden'}>Gruppenname <input id="inspGrpInp" value="${esc(it.allowed_group)}"></label>
          <div id="inspUsrWrap" ${it.perm_type==='user'?'':'hidden'}>
            <label class="field">Benutzer (kommagetrennt) <input id="inspUsrInp" value="${esc(it.allowed_users)}" placeholder="z. B. anna, max"></label>
            <div id="inspUserDirPills" style="display:flex;gap:4px;flex-wrap:wrap;margin:-4px 0 8px"></div>
          </div>
          <button type="submit" class="btn primary sm" style="width:100%">💾 Rechte speichern</button>
        </form>` : ''}
        <div class="card" style="padding:12px">
          <h4 style="margin:0 0 8px;font-size:13.5px">Öffentliche Freigabe-Links</h4>
          ${data.public_shares_enabled ? `
            <div style="display:grid;gap:6px;margin-bottom:8px">
              <input id="inspShareName" placeholder="Anzeige-Name (optional)" style="padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:#0b1222;font-size:12.5px">
              <input id="inspShareSlug" placeholder="Fester Permalink-Slug (z. B. mein-vertrag)" style="padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:#0b1222;font-size:12.5px">
              <input id="inspSharePass" type="password" placeholder="Passwort-Schutz (optional)" style="padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:#0b1222;font-size:12.5px">
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px">
                <input id="inspShareMaxDl" type="number" min="0" placeholder="Limit (0=∞)" title="Maximale Downloads/Aufrufe" style="padding:7px 9px;border-radius:8px;border:1px solid var(--border);background:#0b1222;font-size:12px">
                <input id="inspShareExp" type="datetime-local" title="Ablaufdatum" style="padding:7px 6px;border-radius:8px;border:1px solid var(--border);background:#0b1222;font-size:11.5px">
              </div>
              <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted)">
                <input type="checkbox" id="inspViewOnly" style="width:auto"> 👁️ Download verbergen (Nur Vorschau)
              </label>
              <button type="button" class="btn ok sm" id="inspCreateShareBtn" style="width:100%">➕ Freigabe-Link erstellen</button>
            </div>
          ` : '<p style="font-size:12px;color:#fbbf24;margin:0 0 8px">Öffentliche Links sind durch den Admin deaktiviert.</p>'}
          <div style="display:grid;gap:6px">
            ${shares.length ? shares.map(s => `
              <div class="share-item-row" style="flex-direction:column;align-items:stretch;gap:5px">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px">
                  <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1" title="${esc(location.origin + s.url)}">${esc(s.custom_name || s.token)}</strong>
                  <div style="display:flex;gap:4px">
                    <button type="button" class="btn sm" data-icp="${esc(location.origin + s.url)}" title="Link kopieren">📋</button>
                    <button type="button" class="btn sm" data-imail="${esc(s.token)}" title="Per E-Mail senden">✉️</button>
                    <button type="button" class="btn sm" data-iedit="${esc(s.token)}" title="Bearbeiten">✎</button>
                    <button type="button" class="btn danger sm" data-idel="${esc(s.token)}" title="Löschen">✕</button>
                  </div>
                </div>
                <div style="font-size:11px;color:var(--muted);display:flex;gap:6px;flex-wrap:wrap">
                  <span>/s/${esc(s.token)}</span>
                  ${s.view_only ? '<span>👁️ Vorschau</span>' : ''}
                  ${s.has_password ? '<span>🔐 Passwort</span>' : ''}
                  ${s.max_downloads > 0 ? `<span>🔢 ${s.downloads_count}/${s.max_downloads}</span>` : ''}
                  ${s.expires_at ? `<span>⏳ ${esc(s.expires_at.slice(0, 16).replace('T', ' '))}</span>` : ''}
                </div>
              </div>
            `).join('') : '<p style="font-size:12px;color:var(--muted);margin:0">Noch keine externen Links.</p>'}
          </div>
        </div>
      `;

      // Populate clickable Cloud users directory for sharing
      if ($('inspUserDirPills')) {
        api('/api/users/directory').then(du => {
          const us = du.users || [];
          $('inspUserDirPills').innerHTML = us.slice(0, 15).map(u =>
            `<button type="button" class="btn sm" data-addusr="${esc(u.username)}" style="padding:2px 7px;font-size:11px">+ ${esc(u.display_name || u.username)}</button>`
          ).join('');
          $('inspUserDirPills').querySelectorAll('[data-addusr]').forEach(ub => {
            ub.onclick = () => {
              const cur = ($('inspUsrInp').value || '').split(',').map(x => x.trim()).filter(Boolean);
              if (!cur.includes(ub.dataset.addusr)) cur.push(ub.dataset.addusr);
              $('inspUsrInp').value = cur.join(', ');
            };
          });
        }).catch(() => {});
      }

      if ($('inspPermType')) {
        $('inspPermType').onchange = () => {
          const v = $('inspPermType').value;
          $('inspGrpWrap').hidden = v !== 'group';
          $('inspUsrWrap').hidden = v !== 'user';
        };
      }
      if ($('inspPermForm')) {
        $('inspPermForm').onsubmit = async ev => {
          ev.preventDefault();
          try {
            await api(`/api/files/${it.id}/permissions`, {
              method: 'POST',
              body: {
                perm_type: $('inspPermType').value,
                allowed_group: $('inspGrpInp')?.value || '',
                allowed_users: $('inspUsrInp')?.value || '',
              }
            });
            toast('Rechte gespeichert.');
            reloadCurrentView();
            inspectItem(it.id, 'share');
          } catch (e) { toast(e.message); }
        };
      }
      if ($('inspCreateShareBtn')) {
        $('inspCreateShareBtn').onclick = async () => {
          try {
            const res = await api(`/api/files/${it.id}/share`, {
              method: 'POST',
              body: {
                custom_name: $('inspShareName')?.value.trim() || '',
                slug: $('inspShareSlug')?.value.trim() || '',
                password: $('inspSharePass')?.value || '',
                max_downloads: Number($('inspShareMaxDl')?.value || 0),
                expires_at: $('inspShareExp')?.value || '',
                view_only: Boolean($('inspViewOnly')?.checked),
              }
            });
            const full = location.origin + res.url;
            navigator.clipboard?.writeText(full).catch(() => {});
            toast('🔗 Freigabe-Link erstellt & kopiert!');
            inspectItem(it.id, 'share');
          } catch (e) { toast(e.message); }
        };
      }
      $('rightPaneShare').querySelectorAll('[data-icp]').forEach(b => b.onclick = () => { navigator.clipboard?.writeText(b.dataset.icp); toast('Link kopiert!'); });
      $('rightPaneShare').querySelectorAll('[data-imail]').forEach(b => b.onclick = () => emailShareDialog(b.dataset.imail));
      $('rightPaneShare').querySelectorAll('[data-iedit]').forEach(b => b.onclick = async () => {
        const s = shares.find(x => x.token === b.dataset.iedit);
        if (s && await editShareDialog(s)) inspectItem(it.id, 'share');
      });
      $('rightPaneShare').querySelectorAll('[data-idel]').forEach(b => b.onclick = async () => {
        await api('/api/shares/' + encodeURIComponent(b.dataset.idel), { method: 'DELETE' });
        inspectItem(it.id, 'share');
      });
    } catch (e) {
      $('rightPaneInfo').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  // ---------------- NAVIGATION ----------------
  function navigate(nextRoute, folderId = null, push = true) {
    route = nextRoute;
    if (route === 'files') { currentFolderId = folderId; currentPlatformRoot = ''; currentPlatformPath = ''; }
    document.querySelectorAll('.nav-btn[data-route]').forEach(b => b.classList.toggle('active', b.dataset.route === route));
    $('leftNav').classList.remove('open');
    $('profileDropdown').hidden = true;

    $('viewFiles').hidden = !['files', 'favorites', 'music'].includes(route);
    $('viewShares').hidden = route !== 'shares';
    $('viewCalendar').hidden = route !== 'calendar';
    $('viewContacts').hidden = route !== 'contacts';
    if ($('viewNotes')) $('viewNotes').hidden = route !== 'notes';
    if ($('viewTasks')) $('viewTasks').hidden = route !== 'tasks';
    if ($('viewSign')) $('viewSign').hidden = route !== 'sign';
    if ($('viewForms')) $('viewForms').hidden = route !== 'forms';
    if ($('viewPasswords')) $('viewPasswords').hidden = route !== 'passwords';
    $('viewProfile').hidden = route !== 'profile';
    $('viewProfileEdit').hidden = route !== 'profile-edit';
    $('viewAdmin').hidden = route !== 'admin';

    if (push) {
      const slug = route === 'profile-edit' ? 'profile/edit' : (route === 'files' ? '' : route);
      const url = PREFIX + '/' + slug + (route === 'files' && folderId ? '?folder=' + folderId : '');
      try { history.pushState({ route, folderId }, '', url); } catch (_) {}
    }

    if (route === 'files') loadFiles(currentFolderId);
    else if (route === 'favorites') loadFiles(null, { only_favorites: 1 });
    else if (route === 'music') loadFiles(null, { only_audio: 1 });
    else if (route === 'shares') loadShares();
    else if (route === 'calendar') loadCalendar();
    else if (route === 'contacts') loadContacts();
    else if (route === 'notes') loadNotes();
    else if (route === 'tasks') loadTasks();
    else if (route === 'sign') loadSign();
    else if (route === 'forms') loadForms();
    else if (route === 'passwords') loadPasswords();
    else if (route === 'profile' || route === 'profile-edit') loadProfile();
    else if (route === 'admin') loadAdmin();
  }

  async function refreshStorage() {
    try {
      const st = await api('/api/storage');
      $('storageCount').textContent = `${st.file_count} Dateien`;
      const cap = st.quota_bytes > 0 ? st.quota_bytes : (st.disk_total_bytes || 0);
      if (st.quota_bytes > 0) {
        $('storageUsed').textContent = `${fmtSize(st.used_bytes)} von ${fmtSize(st.quota_bytes)}`;
      } else if (st.disk_total_bytes > 0) {
        $('storageUsed').textContent = `${fmtSize(st.used_bytes)} von ${fmtSize(st.disk_total_bytes)} (Unbegrenzt)`;
        $('storageUsed').title = `Frei auf Datenträger: ${fmtSize(st.disk_free_bytes || 0)}`;
      } else {
        $('storageUsed').textContent = `${fmtSize(st.used_bytes)} · Unbegrenzt`;
      }
      const pct = cap > 0 ? Math.min(100, Math.max(2, Math.round((st.used_bytes / cap) * 100))) : 4;
      $('storageBarFill').style.width = pct + '%';
    } catch (_) {}
  }

  function iconFor(item) {
    if (item.is_folder) return '📁';
    if (String(item.name || '').toLowerCase().endsWith('.zip')) return '🗜️';
    return { pdf: '📕', markdown: '🗒️', audio: '🎵', video: '🎬', image: '🖼️', office: '📝', text: '📄' }[item.kind] || '📄';
  }

  let bulkSelectedIds = new Set();

  function updateBulkBar() {
    const bar = $('bulkBar');
    if (!bar) return;
    const selectable = currentItems.filter(it => !it.virtual && it.id);
    // Prune stale IDs not in current view
    const validSet = new Set(selectable.map(it => it.id));
    for (const id of Array.from(bulkSelectedIds)) {
      if (!validSet.has(id)) bulkSelectedIds.delete(id);
    }
    const cnt = bulkSelectedIds.size;
    bar.hidden = cnt === 0;
    if ($('bulkCountLbl')) $('bulkCountLbl').textContent = `${cnt} ausgewählt`;
    if ($('bulkSelectAll')) {
      $('bulkSelectAll').checked = selectable.length > 0 && cnt === selectable.length;
      $('bulkSelectAll').indeterminate = cnt > 0 && cnt < selectable.length;
    }
    $('fileList').querySelectorAll('.file-row[data-rid]').forEach(row => {
      const id = Number(row.dataset.rid);
      const checked = bulkSelectedIds.has(id);
      row.classList.toggle('is-checked', checked);
      const cb = row.querySelector('[data-bulkcb]');
      if (cb) cb.checked = checked;
    });
  }

  async function pickTargetFolderDialog(title, okText) {
    const { folders } = await api('/api/folders/tree');
    const res = await salDialog({
      title,
      okText,
      fields: [
        {
          name: 'folder',
          label: 'Zielordner auswählen',
          type: 'select',
          value: currentFolderId !== null ? String(currentFolderId) : '',
          options: (folders || []).map(f => ({ value: f.id === null ? '' : String(f.id), label: f.path })),
        },
      ],
    });
    if (!res) return undefined;
    return res.folder === '' ? null : Number(res.folder);
  }

  async function openZipBrowser(item) {
    try {
      const data = await api(`/api/files/${item.id}/zip/list`);
      const entries = data.entries || [];
      const overlay = document.createElement('div');
      overlay.style.cssText = 'position:fixed;inset:0;z-index:9998;display:grid;place-items:center;padding:16px;background:rgba(2,6,23,.8);backdrop-filter:blur(6px)';
      const box = document.createElement('div');
      box.style.cssText = 'width:min(760px,100%);max-height:84vh;background:#0f172a;border:1px solid #334155;border-radius:16px;padding:20px;color:#f1f5f9;display:flex;flex-direction:column;gap:12px;box-shadow:0 24px 60px rgba(0,0,0,.6)';
      box.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
          <strong style="font-size:16px">🗜️ ${esc(data.name || item.name)} <small style="color:#94a3b8;font-weight:500">(${entries.length} Einträge)</small></strong>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn primary sm" id="zipExtractBtn">📂 In Cloud entpacken</button>
            <a class="btn sm" href="${esc(item.download_url)}">⬇ ZIP laden</a>
            <button type="button" class="btn sm" id="zipCloseBtn">✕ Schließen</button>
          </div>
        </div>
        <div style="overflow-y:auto;display:grid;gap:6px;flex:1;padding-right:4px">
          ${entries.length ? entries.map(e => {
            const entryUrl = `${PREFIX}/api/files/${item.id}/zip/entry?entry=${encodeURIComponent(e.name)}`;
            return `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:9px;background:#1e293b;border:1px solid #334155;font-size:13px">
              <div style="min-width:0;flex:1">
                <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600">${e.is_dir ? '📁' : '📄'} ${esc(e.name)}</div>
                <div style="font-size:11.5px;color:#94a3b8">${e.is_dir ? 'Ordner' : fmtSize(e.size)} · ${esc(e.modified)}</div>
              </div>
              ${!e.is_dir ? `<div style="display:flex;gap:5px;flex:none">
                ${e.previewable ? `<a class="btn sm" href="${esc(entryUrl)}" target="_blank" rel="noopener">👁️</a>` : ''}
                <a class="btn sm" href="${esc(entryUrl)}&download=1">⬇</a>
              </div>` : ''}
            </div>`;
          }).join('') : '<p style="color:#94a3b8">Das ZIP-Archiv ist leer.</p>'}
        </div>
      `;
      overlay.appendChild(box);
      document.body.appendChild(overlay);
      const close = () => { document.removeEventListener('keydown', onKey); overlay.remove(); };
      const onKey = ev => { if (ev.key === 'Escape') close(); };
      document.addEventListener('keydown', onKey);
      overlay.onclick = ev => { if (ev.target === overlay) close(); };
      box.querySelector('#zipCloseBtn').onclick = close;
      box.querySelector('#zipExtractBtn').onclick = async () => {
        const btn = box.querySelector('#zipExtractBtn');
        btn.disabled = true; btn.textContent = 'Entpacke …';
        try {
          const res = await api(`/api/files/${item.id}/zip/extract`, { method: 'POST' });
          toast(`📂 Entpackt in „${res.folder_name}“ (${res.extracted_files} Dateien)!`);
          close();
          reloadCurrentView();
          refreshStorage();
        } catch (e) {
          toast('❌ ' + e.message);
          btn.disabled = false; btn.textContent = '📂 In Cloud entpacken';
        }
      };
    } catch (e) { toast('❌ ' + e.message); }
  }

  function permBadge(item) {
    if (item.perm_type === 'public') return '<span class="badge pub">🌐 Öffentlich</span>';
    if (item.perm_type === 'group') return `<span class="badge grp">👥 ${esc(item.allowed_group)}</span>`;
    if (item.perm_type === 'user') return '<span class="badge usr">👤 Geteilt</span>';
    return '<span class="badge priv">🔒 Privat</span>';
  }

  async function renameItemPrompt(it) {
    const next = await salPrompt('Umbenennen', it?.name || '', 'Neuer Name …', 'Umbenennen');
    if (!next || !next.trim() || next.trim() === it?.name) return;
    try {
      await api(`/api/files/${it.id}/rename`, { method: 'POST', body: { name: next.trim() } });
      toast('Umbenannt.');
      reloadCurrentView();
      if (selectedItemId === it.id) inspectItem(it.id, activeRightTab === 'share' ? 'share' : 'info');
    } catch (e) { toast(e.message); }
  }

  async function loadFiles(folderId = null, extra = {}) {
    const q = $('globalSearch').value.trim();
    const params = new URLSearchParams();
    if (folderId !== null && folderId !== undefined) params.set('folder_id', String(folderId));
    if (q) params.set('q', q);
    if (extra.only_favorites) params.set('only_favorites', '1');
    if (extra.only_audio) params.set('only_audio', '1');
    if (showHiddenFolders) params.set('include_hidden', '1');

    $('fileList').innerHTML = '<p style="color:var(--muted)">Lade Dateien …</p>';
    try {
      const data = await api('/api/files?' + params.toString());
      currentItems = data.items || [];
      if (route === 'files' && folderId === null && !q && !extra.only_favorites && !extra.only_audio && showHiddenFolders) {
        const hiddenRoots = [
          { virtual: true, root: '.SAL Pictures', vpath: '', name: '.SAL Pictures', is_folder: true, kind: 'folder', file_size: 0, meta_label: '🖼️ Jahr / Monat / Tag (SAL Pictures)' },
          { virtual: true, root: '.SAL Videos', vpath: '', name: '.SAL Videos', is_folder: true, kind: 'folder', file_size: 0, meta_label: '🎬 Videos aus SAL Videos' },
          { virtual: true, root: '.SAL Music', vpath: '', name: '.SAL Music', is_folder: true, kind: 'folder', file_size: 0, meta_label: '🎵 Musik aus SAL Music' },
        ];
        currentItems = [...hiddenRoots, ...currentItems];
      }

      const bc = $('breadcrumbs');
      if (extra.only_favorites) bc.innerHTML = '<span>⭐ Favoriten</span>';
      else if (extra.only_audio) bc.innerHTML = '<span>🎵 Alle Audiodateien</span>';
      else if (q) bc.innerHTML = `<span>🔍 Suche: „${esc(q)}“ (${currentItems.length})</span>`;
      else {
        const parts = [`<button type="button" data-bc="">☁️ Alle Dateien</button>`];
        for (const b of (data.breadcrumbs || [])) {
          parts.push(`<span style="color:var(--muted)">/</span><button type="button" data-bc="${b.id}">${esc(b.name)}</button>`);
        }
        bc.innerHTML = parts.join('');
        bc.querySelectorAll('[data-bc]').forEach(btn => {
          btn.onclick = () => navigate('files', btn.dataset.bc ? Number(btn.dataset.bc) : null);
        });
      }

      if (!currentItems.length) {
        bulkSelectedIds.clear();
        updateBulkBar();
        $('fileList').innerHTML = '<div class="card" style="text-align:center;color:var(--muted)">Keine Dateien hier. Ziehe Dateien per Drag &amp; Drop hinein oder klicke oben auf „⬆ Hochladen“.</div>';
        return;
      }

      $('fileList').innerHTML = currentItems.map(it => {
        if (it.virtual) {
          return `<div class="file-row" style="opacity:.92;border-style:dashed">
            <div></div>
            <div class="file-ico">📂</div>
            <div class="file-info">
              <div class="file-name" data-vroot="${esc(it.root)}" data-vpath="${esc(it.vpath || '')}">${esc(it.name)}</div>
              <div class="file-meta"><span class="badge grp">Versteckter Plattform-Ordner</span><span>${esc(it.meta_label || '')}</span></div>
            </div>
            <div class="file-actions"><button type="button" class="btn sm" data-vroot="${esc(it.root)}" data-vpath="${esc(it.vpath || '')}">📂 Öffnen</button></div>
          </div>`;
        }
        const isZip = !it.is_folder && String(it.name || '').toLowerCase().endsWith('.zip');
        const favStyle = it.is_favorite ? 'color:#facc15' : '';
        let primaryBtn = '';
        if (it.is_folder) primaryBtn = `<button type="button" class="btn sm" data-open="${it.id}">📂 Öffnen</button>`;
        else if (isZip) primaryBtn = `<button type="button" class="btn primary sm" data-zip="${it.id}">🗜️ Öffnen</button>`;
        else if (it.kind === 'markdown') primaryBtn = `<button type="button" class="btn primary sm" data-md="${it.id}">🗒️ Markdown</button>`;
        else if (it.office_editable) primaryBtn = `<button type="button" class="btn primary sm" data-office="${it.id}">✏️ Euro-Office</button>`;
        else if (it.kind === 'audio') primaryBtn = `<button type="button" class="btn ok sm" data-play="${it.id}">▶ Abspielen</button>`;
        else if (['pdf', 'image', 'video', 'text'].includes(it.kind)) primaryBtn = `<button type="button" class="btn primary sm" data-prev="${it.id}">👁️ Vorschau</button>`;

        const thumbHtml = (!it.is_folder && it.kind === 'image' && it.preview_url)
          ? `<img class="file-thumb" loading="lazy" src="${esc(it.preview_url)}" alt="" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline'"><span style="display:none">${iconFor(it)}</span>`
          : iconFor(it);

        return `<div class="file-row ${selectedItemId === it.id ? 'is-selected' : ''} ${bulkSelectedIds.has(it.id) ? 'is-checked' : ''}" data-rid="${it.id}">
          <input type="checkbox" data-bulkcb="${it.id}" ${bulkSelectedIds.has(it.id) ? 'checked' : ''} aria-label="Auswählen" style="width:15px;height:15px;accent-color:var(--accent);cursor:pointer">
          <div class="file-ico">${thumbHtml}</div>
          <div class="file-info">
            <div class="file-name" data-click="${it.id}">${esc(it.name)}</div>
            <div class="file-meta">
              <span>${it.is_folder ? 'Ordner' : fmtSize(it.file_size)}</span>
              ${permBadge(it)}
              <span class="hide-sm">von ${esc(it.owner || 'System')}</span>
            </div>
          </div>
          <div class="file-actions">
            <div class="file-sub-actions">
              <button type="button" class="icon-mini" title="Datei-Info rechts öffnen" data-info="${it.id}">ℹ️</button>
              <button type="button" class="icon-mini" title="Teilen &amp; Freigaben" data-share="${it.id}">🔗</button>
              ${it.can_manage ? `<button type="button" class="icon-mini" title="Umbenennen" data-ren="${it.id}">✎</button>` : ''}
              <button type="button" class="icon-mini" style="${favStyle}" title="Favorit" data-fav="${it.id}">★</button>
              ${!it.is_folder && it.kind === 'pdf' ? `<button type="button" class="icon-mini" title="PDF digital signieren" data-signpdf="${it.id}">✍️</button>` : ''}
              ${!it.is_folder ? `<a class="icon-mini" href="${esc(it.download_url)}" title="Herunterladen">⬇</a>` : ''}
              ${it.can_manage ? `<button type="button" class="icon-mini danger" title="Löschen" data-del="${it.id}">✕</button>` : ''}
            </div>
            ${primaryBtn}
          </div>
        </div>`;
      }).join('');

      $('fileList').querySelectorAll('[data-bulkcb]').forEach(cb => {
        cb.onchange = () => {
          const id = Number(cb.dataset.bulkcb);
          if (cb.checked) bulkSelectedIds.add(id);
          else bulkSelectedIds.delete(id);
          updateBulkBar();
        };
      });
      updateBulkBar();

      $('fileList').querySelectorAll('[data-vroot]').forEach(el => {
        el.onclick = () => openPlatformFolder(el.dataset.vroot, el.dataset.vpath || '');
      });
      $('fileList').querySelectorAll('[data-click]').forEach(el => {
        el.onclick = () => {
          const it = currentItems.find(x => x.id === Number(el.dataset.click));
          if (!it) return;
          if (it.is_folder) navigate('files', it.id);
          else if (String(it.name || '').toLowerCase().endsWith('.zip')) openZipBrowser(it);
          else if (it.kind === 'markdown') openMarkdownEditor(it);
          else if (it.office_editable) openEuroOffice(it);
          else if (it.kind === 'audio') playAudioItem(it);
          else if (['pdf', 'image', 'video', 'text'].includes(it.kind)) openPreviewModal(it);
          else inspectItem(it.id, 'info');
        };
      });
      $('fileList').querySelectorAll('[data-zip]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.zip)); if (it) openZipBrowser(it); });
      $('fileList').querySelectorAll('[data-open]').forEach(b => b.onclick = () => navigate('files', Number(b.dataset.open)));
      $('fileList').querySelectorAll('[data-md]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.md)); if (it) openMarkdownEditor(it); });
      $('fileList').querySelectorAll('[data-office]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.office)); if (it) openEuroOffice(it); });
      $('fileList').querySelectorAll('[data-play]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.play)); if (it) playAudioItem(it); });
      $('fileList').querySelectorAll('[data-prev]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.prev)); if (it) openPreviewModal(it); });
      $('fileList').querySelectorAll('[data-signpdf]').forEach(b => b.onclick = async () => {
        const pid = String(b.dataset.signpdf);
        setRoute('sign');
        setTimeout(() => {
          const sel = $('signPdfSelect') || document.querySelector('#viewSign select');
          if (sel) sel.value = pid;
        }, 250);
      });
      $('fileList').querySelectorAll('[data-info]').forEach(b => b.onclick = () => inspectItem(Number(b.dataset.info), 'info'));
      $('fileList').querySelectorAll('[data-share]').forEach(b => b.onclick = () => inspectItem(Number(b.dataset.share), 'share'));
      $('fileList').querySelectorAll('[data-fav]').forEach(b => b.onclick = async () => {
        try { await api(`/api/files/${b.dataset.fav}/favorite`, { method: 'POST' }); reloadCurrentView(); } catch (e) { toast(e.message); }
      });
      $('fileList').querySelectorAll('[data-ren]').forEach(b => b.onclick = () => { const it = currentItems.find(x => x.id === Number(b.dataset.ren)); if (it) renameItemPrompt(it); });
      $('fileList').querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
        if (!await salConfirm('Datei / Ordner wirklich unwiderruflich löschen?', { title: 'Löschen', okText: 'Löschen', danger: true })) return;
        try { await api(`/api/files/${b.dataset.del}`, { method: 'DELETE' }); toast('Gelöscht.'); reloadCurrentView(); refreshStorage(); } catch (e) { toast(e.message); }
      });
    } catch (e) {
      $('fileList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  function reloadCurrentView() {
    if (currentPlatformRoot) openPlatformFolder(currentPlatformRoot, currentPlatformPath);
    else if (route === 'favorites') loadFiles(null, { only_favorites: 1 });
    else if (route === 'music') loadFiles(null, { only_audio: 1 });
    else loadFiles(currentFolderId);
  }

  async function openPlatformFolder(rootName, subPath = '') {
    currentPlatformRoot = rootName;
    currentPlatformPath = subPath;
    const q = $('globalSearch').value.trim();
    const params = new URLSearchParams({ root: rootName, path: subPath });
    if (q) params.set('q', q);
    $('fileList').innerHTML = '<p style="color:var(--muted)">Lade ' + esc(rootName) + ' …</p>';
    try {
      const data = await api('/api/platform-folder?' + params.toString());
      const items = data.items || [];
      currentItems = items;
      const bcParts = [
        `<button type="button" id="pfRootBack">☁️ Alle Dateien</button>`,
        `<span style="color:var(--muted)">/</span>`,
        `<button type="button" data-pfnav="">${esc(rootName)}</button>`,
      ];
      let acc = '';
      for (const seg of (data.parts || [])) {
        acc = acc ? (acc + '/' + seg) : seg;
        bcParts.push(`<span style="color:var(--muted)">/</span><button type="button" data-pfnav="${esc(acc)}">${esc(seg)}</button>`);
      }
      $('breadcrumbs').innerHTML = bcParts.join('');
      $('pfRootBack').onclick = () => navigate('files', null);
      $('breadcrumbs').querySelectorAll('[data-pfnav]').forEach(b => {
        b.onclick = () => openPlatformFolder(rootName, b.dataset.pfnav);
      });

      if (data.error) {
        $('fileList').innerHTML = `<div class="card" style="color:#fbbf24">${esc(data.error)}</div>`;
        return;
      }
      if (!items.length) {
        $('fileList').innerHTML = `<div class="card" style="color:var(--muted)">Dieser Ordner in <strong>${esc(rootName)}</strong> ist noch leer.</div>`;
        return;
      }

      $('fileList').innerHTML = items.map((it, idx) => {
        if (it.is_folder) {
          return `<div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto">
            <div class="file-ico">📁</div>
            <div class="file-info">
              <div class="file-name" data-pfopen="${esc(it.vpath)}">${esc(it.name)}</div>
              <div class="file-meta"><span>${esc(it.meta_label || 'Ordner')}</span></div>
            </div>
            <div class="file-actions"><button type="button" class="btn sm" data-pfopen="${esc(it.vpath)}">📂 Öffnen</button></div>
          </div>`;
        }
        const playOrPrev = it.kind === 'audio'
          ? `<button type="button" class="btn ok sm" data-pfplay="${idx}">▶ Abspielen</button>`
          : `<button type="button" class="btn primary sm" data-pfprev="${idx}">👁️ Ansehen</button>`;
        const editBtn = it.platform === 'videos'
          ? `<button type="button" class="icon-mini" data-pfvedit="${idx}">✏️ Bearbeiten</button>`
          : (it.platform === 'pictures' ? `<button type="button" class="icon-mini" data-pfpren="${idx}">✎ Umbenennen</button>` : '');
        const delBtn = (it.platform === 'videos' || it.platform === 'pictures')
          ? `<button type="button" class="icon-mini danger" data-pfdel="${idx}">✕ Löschen</button>` : '';
        return `<div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto">
          <div class="file-ico">${iconFor(it)}</div>
          <div class="file-info">
            <div class="file-name" data-pfprev="${idx}">${esc(it.name)}</div>
            <div class="file-meta">
              ${it.file_size ? `<span>${fmtSize(it.file_size)}</span>` : ''}
              ${it.channel ? `<span class="badge pub">📺 ${esc(it.channel)}</span>` : ''}
              ${it.visibility ? `<span class="badge">${esc(it.visibility)}</span>` : ''}
              ${it.owner ? `<span>von ${esc(it.owner)}</span>` : ''}
            </div>
            <div class="file-sub-actions">
              ${editBtn}
              <a class="icon-mini" href="${esc(it.download_url)}">⬇ Download</a>
              ${delBtn}
            </div>
          </div>
          <div class="file-actions">${playOrPrev}</div>
        </div>`;
      }).join('');

      $('fileList').querySelectorAll('[data-pfopen]').forEach(b => b.onclick = () => openPlatformFolder(rootName, b.dataset.pfopen));
      $('fileList').querySelectorAll('[data-pfplay]').forEach(b => b.onclick = () => playAudioItem(items[Number(b.dataset.pfplay)]));
      $('fileList').querySelectorAll('[data-pfprev]').forEach(b => b.onclick = () => {
        const it = items[Number(b.dataset.pfprev)];
        if (!it) return;
        if (it.kind === 'audio') playAudioItem(it);
        else openPreviewModal(it);
      });
      $('fileList').querySelectorAll('[data-pfpren]').forEach(b => b.onclick = async () => {
        const it = items[Number(b.dataset.pfpren)];
        const next = await salPrompt('Datei umbenennen', it.name, 'Neuer Dateiname …', 'Umbenennen');
        if (!next || !next.trim() || next.trim() === it.name) return;
        try { await api(`/api/platform/pictures/${it.id}`, { method: 'PATCH', body: { name: next.trim() } }); toast('Umbenannt.'); openPlatformFolder(rootName, subPath); } catch (e) { toast(e.message); }
      });
      $('fileList').querySelectorAll('[data-pfvedit]').forEach(b => b.onclick = async () => {
        const it = items[Number(b.dataset.pfvedit)];
        const res = await salDialog({
          title: '✏️ Video bearbeiten',
          okText: 'Speichern',
          fields: [
            { name: 'title', label: 'Videotitel', value: it.name || '', placeholder: 'Titel …' },
            { name: 'description', label: 'Beschreibung', type: 'textarea', value: it.description || '', placeholder: 'Beschreibung …' },
            { name: 'visibility', label: 'Sichtbarkeit', type: 'select', value: it.visibility === 'private' ? 'private' : 'public', options: [{ value: 'public', label: '🌐 Öffentlich' }, { value: 'private', label: '🔒 Privat' }] },
          ],
        });
        if (!res || !res.title.trim()) return;
        try {
          await api(`/api/platform/videos/${encodeURIComponent(it.id)}`, { method: 'PATCH', body: { title: res.title.trim(), description: res.description, visibility: res.visibility } });
          toast('✅ Video in SAL Videos aktualisiert!');
          openPlatformFolder(rootName, subPath);
        } catch (e) { toast(e.message); }
      });
      $('fileList').querySelectorAll('[data-pfdel]').forEach(b => b.onclick = async () => {
        const it = items[Number(b.dataset.pfdel)];
        if (!await salConfirm(`„${it.name}“ wirklich löschen?`, { title: 'Löschen', okText: 'Löschen', danger: true })) return;
        const ep = it.platform === 'videos' ? `/api/platform/videos/${encodeURIComponent(it.id)}` : `/api/platform/pictures/${it.id}`;
        try { await api(ep, { method: 'DELETE' }); toast('Gelöscht.'); openPlatformFolder(rootName, subPath); } catch (e) { toast(e.message); }
      });
    } catch (e) {
      $('fileList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  // ---------------- MARKDOWN EDITOR ----------------
  async function openMarkdownEditor(item) {
    try {
      const res = await api(`/api/files/${item.id}/content`);
      mdEditingItem = item;
      $('mdEditorTitle').textContent = '🗒️ ' + item.name;
      $('mdTextarea').value = res.content || '';
      $('mdPreview').innerHTML = renderMarkdown($('mdTextarea').value);
      $('mdSplit').className = 'md-split';
      $('mdOverlay').hidden = false;
      $('mdTextarea').focus();
    } catch (e) { toast(e.message); }
  }

  async function saveMarkdown() {
    if (!mdEditingItem) return;
    try {
      await api(`/api/files/${mdEditingItem.id}/content`, {
        method: 'PUT',
        body: { content: $('mdTextarea').value }
      });
      toast('💾 Markdown gespeichert!');
      reloadCurrentView();
      refreshStorage();
    } catch (e) { toast(e.message); }
  }

  function initMarkdownEditor() {
    const ta = $('mdTextarea');
    ta.oninput = () => { $('mdPreview').innerHTML = renderMarkdown(ta.value); };
    ta.onkeydown = ev => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
        ev.preventDefault();
        saveMarkdown();
      }
    };
    $('mdSaveBtn').onclick = saveMarkdown;
    $('mdCloseBtn').onclick = () => { $('mdOverlay').hidden = true; mdEditingItem = null; };
    document.querySelectorAll('[data-mdmode]').forEach(b => {
      b.onclick = () => {
        $('mdSplit').className = 'md-split' + (b.dataset.mdmode === 'split' ? '' : ' mode-' + b.dataset.mdmode);
      };
    });
    $('mdToolbar').querySelectorAll('[data-mdins]').forEach(b => {
      b.onclick = () => {
        const ins = b.dataset.mdins.replace(/\\n/g, '\n');
        const st = ta.selectionStart, en = ta.selectionEnd;
        ta.value = ta.value.slice(0, st) + ins + ta.value.slice(en);
        ta.selectionStart = ta.selectionEnd = st + ins.length;
        ta.focus(); ta.oninput();
      };
    });
    $('mdToolbar').querySelectorAll('[data-mdwrap]').forEach(b => {
      b.onclick = () => {
        const w = b.dataset.mdwrap, st = ta.selectionStart, en = ta.selectionEnd;
        const sel = ta.value.slice(st, en) || 'Text';
        ta.value = ta.value.slice(0, st) + w + sel + w + ta.value.slice(en);
        ta.selectionStart = st + w.length; ta.selectionEnd = st + w.length + sel.length;
        ta.focus(); ta.oninput();
      };
    });
  }

  // ---------------- AJAX POPUP PREVIEW ----------------
  let previewPdfState = null;

  function renderPreviewError(stage, item, msg) {
    stage.innerHTML = `<div class="preview-err">
      <div style="font-size:32px;margin-bottom:6px">⚠️</div>
      <strong>Vorschau konnte nicht geladen werden</strong>
      <p style="margin:6px 0 12px;color:var(--muted);font-size:13px">${esc(msg || 'Die Datei konnte im Vorschau-Fenster nicht angezeigt werden.')}</p>
      <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
        <button type="button" class="btn sm" id="previewRetryBtn">🔄 Erneut versuchen</button>
        <a class="btn primary sm" href="${esc(item.download_url)}" download>⬇ Herunterladen</a>
      </div>
    </div>`;
    const rb = stage.querySelector('#previewRetryBtn');
    if (rb) rb.onclick = () => openPreviewModal(item);
  }

  async function renderPdfPreview(stage, item) {
    stage.innerHTML = `<div class="preview-loader"><div class="sal-spinner"></div><span>Lade PDF-Vorschau …</span></div>`;
    try {
      const pdfjs = await ensurePdfJs();
      const resp = await fetch(item.preview_url, { credentials: 'same-origin' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const buf = await resp.arrayBuffer();
      const pdf = await pdfjs.getDocument({ data: buf }).promise;
      previewPdfState = { pdf, page: 1, scale: 1.0, rendering: false };

      stage.innerHTML = `
        <div class="preview-pdf-bar">
          <div style="display:flex;gap:6px;align-items:center">
            <button type="button" class="btn sm" id="prevPdfPrev">‹ Zurück</button>
            <span id="prevPdfPageInfo" style="font-size:12.5px;color:#cbd5e1;min-width:86px;text-align:center">Seite 1 / ${pdf.numPages}</span>
            <button type="button" class="btn sm" id="prevPdfNext">Weiter ›</button>
          </div>
          <div style="display:flex;gap:6px;align-items:center">
            <button type="button" class="btn sm" id="prevPdfZoomOut" title="Verkleinern">－</button>
            <span id="prevPdfZoomLbl" style="font-size:12px;color:var(--muted);min-width:44px;text-align:center">100%</span>
            <button type="button" class="btn sm" id="prevPdfZoomIn" title="Vergrößern">＋</button>
          </div>
        </div>
        <div class="preview-pdf-wrap" id="prevPdfWrap">
          <canvas id="prevPdfCanvas"></canvas>
        </div>`;

      const drawPage = async () => {
        if (!previewPdfState || previewPdfState.rendering) return;
        previewPdfState.rendering = true;
        try {
          const page = await previewPdfState.pdf.getPage(previewPdfState.page);
          const wrap = $('prevPdfWrap');
          const baseVp = page.getViewport({ scale: 1 });
          const fitScale = wrap ? Math.max(0.5, Math.min(2.0, (wrap.clientWidth - 20) / baseVp.width)) : 1.0;
          const dpr = Math.min(window.devicePixelRatio || 1, 2);
          const effScale = fitScale * previewPdfState.scale;
          const vp = page.getViewport({ scale: effScale * dpr });
          const canvas = $('prevPdfCanvas');
          if (!canvas) return;
          canvas.width = Math.floor(vp.width);
          canvas.height = Math.floor(vp.height);
          canvas.style.width = Math.floor(vp.width / dpr) + 'px';
          canvas.style.height = Math.floor(vp.height / dpr) + 'px';
          await page.render({ canvasContext: canvas.getContext('2d'), viewport: vp }).promise;
          if ($('prevPdfPageInfo')) $('prevPdfPageInfo').textContent = `Seite ${previewPdfState.page} / ${previewPdfState.pdf.numPages}`;
          if ($('prevPdfZoomLbl')) $('prevPdfZoomLbl').textContent = `${Math.round(previewPdfState.scale * 100)}%`;
          if ($('prevPdfPrev')) $('prevPdfPrev').disabled = previewPdfState.page <= 1;
          if ($('prevPdfNext')) $('prevPdfNext').disabled = previewPdfState.page >= previewPdfState.pdf.numPages;
        } finally {
          if (previewPdfState) previewPdfState.rendering = false;
        }
      };

      $('prevPdfPrev').onclick = () => { if (previewPdfState && previewPdfState.page > 1) { previewPdfState.page--; drawPage(); } };
      $('prevPdfNext').onclick = () => { if (previewPdfState && previewPdfState.page < previewPdfState.pdf.numPages) { previewPdfState.page++; drawPage(); } };
      $('prevPdfZoomOut').onclick = () => { if (previewPdfState) { previewPdfState.scale = Math.max(0.5, +(previewPdfState.scale - 0.25).toFixed(2)); drawPage(); } };
      $('prevPdfZoomIn').onclick = () => { if (previewPdfState) { previewPdfState.scale = Math.min(3.0, +(previewPdfState.scale + 0.25).toFixed(2)); drawPage(); } };
      await drawPage();
    } catch (e) {
      // Fallback to native iframe on desktop if PDF.js fails; show friendly error on Android WebView
      if (document.body.classList.contains('is-android-app')) {
        renderPreviewError(stage, item, 'PDF-Vorschau konnte nicht gerendert werden (' + (e?.message || 'Fehler') + ').');
      } else {
        stage.innerHTML = `<iframe src="${esc(item.preview_url)}" title="${esc(item.name)}"></iframe>`;
      }
    }
  }

  async function openPreviewModal(item) {
    previewPdfState = null;
    $('previewTitle').textContent = item.name;
    $('previewDownloadBtn').href = item.download_url;
    $('previewNewTabBtn').href = item.preview_url;
    $('previewEditMdBtn').hidden = !['markdown', 'text'].includes(item.kind);
    $('previewEditMdBtn').onclick = () => { closePreviewModal(); openMarkdownEditor(item); };
    const stage = $('previewStage');
    stage.innerHTML = '<div class="preview-loader"><div class="sal-spinner"></div><span>Lade Vorschau …</span></div>';
    $('previewModal').showModal();

    if (item.kind === 'pdf') {
      await renderPdfPreview(stage, item);
    } else if (item.kind === 'image') {
      stage.innerHTML = `<div class="preview-loader" id="prevImgLoader"><div class="sal-spinner"></div><span>Lade Bild …</span></div>`;
      const img = document.createElement('img');
      img.alt = item.name || 'Bild';
      img.style.display = 'none';
      img.onload = () => {
        const ld = stage.querySelector('#prevImgLoader');
        if (ld) ld.remove();
        img.style.display = 'block';
      };
      img.onerror = () => renderPreviewError(stage, item, 'Bild konnte nicht geladen werden.');
      img.src = item.preview_url;
      stage.appendChild(img);
    } else if (item.kind === 'video') {
      stage.innerHTML = `<div class="preview-loader" id="prevVidLoader"><div class="sal-spinner"></div><span>Lade Video …</span></div>`;
      const vid = document.createElement('video');
      vid.controls = true;
      vid.playsInline = true;
      vid.setAttribute('playsinline', '');
      vid.preload = 'metadata';
      vid.onloadeddata = () => {
        const ld = stage.querySelector('#prevVidLoader');
        if (ld) ld.remove();
      };
      vid.onerror = () => renderPreviewError(stage, item, 'Video-Format wird im Browser/WebView nicht unterstützt oder konnte nicht geladen werden.');
      vid.src = item.preview_url;
      stage.appendChild(vid);
    } else if (item.kind === 'audio') {
      stage.innerHTML = `<div style="padding:24px;text-align:center"><audio controls preload="metadata" style="width:100%" src="${esc(item.preview_url)}"></audio></div>`;
      const aud = stage.querySelector('audio');
      if (aud) aud.onerror = () => renderPreviewError(stage, item, 'Audio-Datei konnte nicht geladen werden.');
    } else if (item.kind === 'markdown') {
      try {
        const r = await fetch(item.preview_url, { credentials: 'same-origin' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        stage.innerHTML = `<div class="md-preview" style="max-height:72vh;border-radius:10px">${renderMarkdown(await r.text())}</div>`;
      } catch (e) { renderPreviewError(stage, item, e.message); }
    } else if (item.kind === 'text') {
      try {
        const r = await fetch(item.preview_url, { credentials: 'same-origin' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        stage.innerHTML = `<pre>${esc((await r.text()).slice(0, 120000))}</pre>`;
      } catch (e) { renderPreviewError(stage, item, e.message); }
    } else {
      renderPreviewError(stage, item, 'Für diesen Dateityp ist keine Direktvorschau verfügbar.');
    }
  }
  window.closePreviewModal = () => { previewPdfState = null; $('previewStage').innerHTML = ''; $('previewModal').close(); };

  // ---------------- PERSISTENT BOTTOM MUSIC PLAYER ----------------
  function playAudioItem(item) {
    playlist = currentItems.filter(x => x.kind === 'audio');
    if (!playlist.some(x => x.id === item.id)) playlist = [item];
    playIdx = playlist.findIndex(x => x.id === item.id);
    startTrackAt(playIdx);
  }
  function startTrackAt(idx) {
    if (idx < 0 || idx >= playlist.length) return;
    playIdx = idx;
    const tr = playlist[playIdx], audio = $('mpAudio');
    $('mpTitle').textContent = tr.name;
    $('mpSub').textContent = `Titel ${playIdx + 1} von ${playlist.length}`;
    $('musicBar').hidden = false;
    $('appShell').classList.add('has-player');
    audio.src = tr.preview_url;
    audio.volume = Number($('mpVol').value || 0.85);
    audio.play().catch(() => {});
    $('mpPlayBtn').textContent = '⏸';
  }
  function initMusicPlayer() {
    const audio = $('mpAudio');
    $('mpPlayBtn').onclick = () => {
      if (!audio.src) return;
      if (audio.paused) { audio.play().catch(() => {}); $('mpPlayBtn').textContent = '⏸'; }
      else { audio.pause(); $('mpPlayBtn').textContent = '▶'; }
    };
    $('mpPrevBtn').onclick = () => { if (playlist.length) startTrackAt((playIdx - 1 + playlist.length) % playlist.length); };
    $('mpNextBtn').onclick = () => { if (playlist.length) startTrackAt((playIdx + 1) % playlist.length); };
    $('mpCloseBtn').onclick = () => {
      audio.pause(); audio.removeAttribute('src');
      $('musicBar').hidden = true; $('appShell').classList.remove('has-player');
    };
    $('mpVol').oninput = e => { audio.volume = Number(e.target.value); };
    $('mpSeek').oninput = e => { if (audio.duration) audio.currentTime = (Number(e.target.value) / 100) * audio.duration; };
    audio.ontimeupdate = () => {
      $('mpCurTime').textContent = fmtTime(audio.currentTime);
      if (audio.duration) {
        $('mpDurTime').textContent = fmtTime(audio.duration);
        $('mpSeek').value = String((audio.currentTime / audio.duration) * 100);
      }
    };
    audio.onended = () => { if (playlist.length > 1) startTrackAt((playIdx + 1) % playlist.length); else $('mpPlayBtn').textContent = '▶'; };
  }

  // ---------------- EURO-OFFICE ----------------
  function loadOfficeScript(src) {
    return new Promise((resolve, reject) => {
      if (window.DocsAPI) return resolve();
      const ex = document.getElementById('euroOfficeApiJs');
      if (ex) { ex.addEventListener('load', resolve); return; }
      const s = document.createElement('script');
      s.id = 'euroOfficeApiJs'; s.src = src;
      s.onload = resolve; s.onerror = () => reject(new Error('Euro-Office API konnte nicht geladen werden.'));
      document.head.appendChild(s);
    });
  }
  async function openEuroOffice(item) {
    try {
      toast('Öffne Euro-Office …');
      const res = await api(`/api/files/${item.id}/office-config`);
      $('officeDocTitle').textContent = '📝 ' + item.name + ' (Euro-Office)';
      $('officeOverlay').hidden = false;
      $('officeMount').innerHTML = '';
      await loadOfficeScript(res.api_js);
      const cfg = res.config;
      cfg.events = { onRequestClose: closeEuroOffice };
      officeEditor = new window.DocsAPI.DocEditor('officeMount', cfg);
    } catch (e) { $('officeOverlay').hidden = true; toast(e.message); }
  }
  function closeEuroOffice() {
    if (officeEditor && typeof officeEditor.destroyEditor === 'function') { try { officeEditor.destroyEditor(); } catch (_) {} }
    officeEditor = null; $('officeMount').innerHTML = ''; $('officeOverlay').hidden = true;
    reloadCurrentView();
  }

  // ---------------- UPLOAD ----------------
  function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    const fd = new FormData();
    for (const f of fileList) fd.append('files', f);
    if (route === 'files' && currentFolderId !== null) fd.append('parent_id', String(currentFolderId));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', PREFIX + '/api/upload');
    xhr.withCredentials = true;
    $('uploadProg').hidden = false;
    $('uploadProgText').textContent = `Lade ${fileList.length} Datei(en) hoch …`;
    $('uploadProgBar').value = 0;
    xhr.upload.onprogress = ev => { if (ev.lengthComputable) $('uploadProgBar').value = Math.round((ev.loaded / ev.total) * 100); };
    xhr.onload = () => {
      $('uploadProg').hidden = true;
      if (xhr.status >= 200 && xhr.status < 300) {
        toast(`✅ ${fileList.length} Datei(en) hochgeladen!`);
        reloadCurrentView(); refreshStorage();
      } else {
        let msg = 'Upload fehlgeschlagen.';
        try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
        toast('❌ ' + msg);
      }
    };
    xhr.onerror = () => { $('uploadProg').hidden = true; toast('❌ Netzwerkfehler beim Upload.'); };
    xhr.send(fd);
  }

  async function emailShareDialog(token) {
    const res = await salDialog({
      title: '✉️ Freigabe-Link per E-Mail senden',
      okText: 'E-Mail senden',
      fields: [
        { name: 'to', label: 'Empfänger E-Mail', type: 'email', placeholder: 'empfaenger@beispiel.de' },
        { name: 'message', label: 'Nachricht (optional)', type: 'textarea', placeholder: 'Hier ist der Link zur Datei …' },
      ],
    });
    if (!res || !res.to.trim()) return;
    try {
      await api(`/api/shares/${encodeURIComponent(token)}/email`, { method: 'POST', body: { to: res.to.trim(), message: res.message } });
      toast('✉️ Freigabe-Link per E-Mail gesendet!');
    } catch (e) { toast('❌ ' + e.message); }
  }

  async function editShareDialog(s) {
    const res = await salDialog({
      title: '✎ Freigabe-Link bearbeiten',
      okText: 'Speichern',
      fields: [
        { name: 'custom_name', label: 'Anzeige-Name', value: s.custom_name || s.name || '', placeholder: 'Eigener Link-Name' },
        { name: 'view_only', label: 'Download-Modus', type: 'select', value: s.view_only ? '1' : '0', options: [{ value: '0', label: '⬇ Vorschau & Download erlaubt' }, { value: '1', label: '👁️ Download verbergen (Nur Vorschau)' }] },
        { name: 'max_downloads', label: 'Download-Limit (0 = Unbegrenzt)', type: 'number', value: String(s.max_downloads || 0) },
        { name: 'expires_at', label: 'Ablaufdatum (leer = kein Ablauf)', type: 'datetime-local', value: (s.expires_at || '').slice(0, 16) },
        { name: 'password', label: 'Neues Passwort (leer = behalten, __CLEAR__ = entfernen)', type: 'password', value: '', placeholder: s.has_password ? 'Passwort gesetzt' : 'Optional' },
      ],
    });
    if (!res) return false;
    try {
      await api(`/api/shares/${encodeURIComponent(s.token)}`, {
        method: 'PATCH',
        body: {
          custom_name: res.custom_name.trim(),
          view_only: res.view_only === '1',
          max_downloads: Number(res.max_downloads || 0),
          expires_at: res.expires_at || '',
          ...(res.password ? { password: res.password } : {}),
        },
      });
      toast('✅ Freigabe aktualisiert.');
      return true;
    } catch (e) { toast('❌ ' + e.message); return false; }
  }

  // ---------------- SHARES / PROFILE SHARES / CALENDAR / CONTACTS ----------------
  let activeProfileShare = null;

  async function browseProfileShare(ptype, pid, folderId = null) {
    const box = $('profileSharesBrowser');
    if (!box) return;
    box.hidden = false;
    box.innerHTML = '<div class="card" style="color:var(--muted)">Lade Dateien der Seite …</div>';
    try {
      const qs = folderId != null ? `?folder_id=${encodeURIComponent(folderId)}` : '';
      const data = await api(`/api/shares/profiles/${encodeURIComponent(ptype)}/${encodeURIComponent(pid)}/files${qs}`);
      const prof = data.profile || {};
      activeProfileShare = { ptype, pid, folderId };
      const crumbs = [
        `<a href="#" data-ps-crumb="" style="color:var(--accent);text-decoration:none">${esc(prof.icon || '📂')} ${esc(prof.label || pid)}</a>`,
        ...(data.breadcrumbs || []).map(c => `<span style="color:var(--muted)">/</span> <a href="#" data-ps-crumb="${c.id}" style="color:var(--accent);text-decoration:none">${esc(c.name)}</a>`),
      ].join(' ');
      const rows = (data.items || []).length
        ? data.items.map(it => `
            <div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto">
              <div class="file-ico">${it.is_folder ? '📁' : fileIcon(it.kind)}</div>
              <div class="file-info" style="cursor:${it.is_folder ? 'pointer' : 'default'}" ${it.is_folder ? `data-ps-open="${it.id}"` : ''}>
                <div class="file-name">${esc(it.name)}</div>
                <div class="file-meta"><span>${it.is_folder ? 'Ordner' : fmtSize(it.file_size)}</span></div>
              </div>
              <div class="file-actions">
                ${it.is_folder
                  ? `<button type="button" class="btn sm" data-ps-open="${it.id}">📂 Öffnen</button>`
                  : `<a class="btn sm" href="${esc(it.preview_url)}" target="_blank" rel="noopener">👁️ Vorschau</a>
                     <a class="btn sm" href="${esc(it.download_url)}">⬇ Download</a>`}
              </div>
            </div>`).join('')
        : '<div style="color:var(--muted);padding:12px">Keine Dateien in diesem Ordner.</div>';
      box.innerHTML = `
        <div class="card" style="padding:12px">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-weight:600">${crumbs}</div>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn primary sm" id="psSwitchProfileBtn">🔄 Zu diesem Profil wechseln</button>
              <button type="button" class="btn sm" id="psCloseBtn">✕ Schließen</button>
            </div>
          </div>
          <div class="file-list">${rows}</div>
        </div>`;
      box.querySelectorAll('[data-ps-crumb]').forEach(a => a.onclick = (e) => {
        e.preventDefault();
        const cid = a.dataset.psCrumb ? Number(a.dataset.psCrumb) : null;
        browseProfileShare(ptype, pid, cid);
      });
      box.querySelectorAll('[data-ps-open]').forEach(el => el.onclick = () => browseProfileShare(ptype, pid, Number(el.dataset.psOpen)));
      const closeBtn = $('psCloseBtn');
      if (closeBtn) closeBtn.onclick = () => { box.hidden = true; box.innerHTML = ''; activeProfileShare = null; };
      const swBtn = $('psSwitchProfileBtn');
      if (swBtn) swBtn.onclick = async () => {
        try {
          await api('/api/profile/switch', { method: 'POST', body: { type: ptype, id: pid } });
          location.reload();
        } catch (e) { toast('❌ ' + e.message); }
      };
    } catch (e) {
      box.innerHTML = `<div class="card" style="color:#fca5a5">${esc(e.message)}</div>`;
    }
  }

  async function loadProfileShares() {
    const list = $('profileSharesList');
    const box = $('profileSharesBrowser');
    if (!list) return;
    if (box) { box.hidden = true; box.innerHTML = ''; }
    list.innerHTML = '<p style="color:var(--muted)">Lade eigene Profile …</p>';
    try {
      const { profiles } = await api('/api/shares/profiles');
      if (!profiles || !profiles.length) {
        list.innerHTML = '<div class="card" style="color:var(--muted)">Keine weiteren Seiten/Profile in diesem Konto vorhanden.</div>';
        return;
      }
      list.innerHTML = profiles.map(p => {
        const badges = (p.roles || []).map(r => `<span class="badge">${esc(r.label)}</span>`).join(' ');
        return `
          <div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto">
            <div class="file-ico">${esc(p.icon || '📂')}</div>
            <div class="file-info" style="cursor:pointer" data-ps-prof="${esc(p.type)}|${esc(p.id)}">
              <div class="file-name">${esc(p.label)} ${badges}</div>
              <div class="file-meta">
                <span>${p.file_count} Datei(en) · ${p.folder_count} Ordner · ${fmtSize(p.total_bytes || 0)}</span>
              </div>
            </div>
            <div class="file-actions">
              <button type="button" class="btn primary sm" data-ps-prof="${esc(p.type)}|${esc(p.id)}">📂 Dateien öffnen</button>
            </div>
          </div>`;
      }).join('');
      list.querySelectorAll('[data-ps-prof]').forEach(el => el.onclick = () => {
        const [pt, id] = el.dataset.psProf.split('|');
        browseProfileShare(pt, id, null);
      });
    } catch (e) {
      list.innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  async function loadShares() {
    loadProfileShares();
    $('sharesList').innerHTML = '<p style="color:var(--muted)">Lade Freigaben …</p>';
    try {
      const { shares } = await api('/api/shares');
      if (!shares.length) { $('sharesList').innerHTML = '<div class="card" style="color:var(--muted)">Noch keine öffentlichen Freigabe-Links erstellt.</div>'; return; }
      $('sharesList').innerHTML = shares.map(s => `
        <div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto">
          <div class="file-ico">${s.is_folder ? '📁' : '🔗'}</div>
          <div class="file-info">
            <div class="file-name">${esc(s.name)} ${s.custom_name && s.original_name && s.custom_name !== s.original_name ? `<small style="color:var(--muted);font-weight:400">(${esc(s.original_name)})</small>` : ''}</div>
            <div class="file-meta">
              <span>${esc(location.origin + s.url)}</span>
              ${s.view_only ? '<span class="badge usr">👁️ Nur Vorschau</span>' : ''}
              ${s.has_password ? '<span class="badge grp">🔐 Passwort</span>' : ''}
              ${s.max_downloads > 0 ? `<span class="badge">🔢 ${s.downloads_count}/${s.max_downloads}</span>` : ''}
              ${s.expires_at ? `<span class="badge ${s.expired ? 'danger' : ''}">⏳ ${esc(s.expires_at.slice(0, 16).replace('T', ' '))}</span>` : ''}
            </div>
          </div>
          <div class="file-actions">
            <button type="button" class="btn sm" data-cpsh="${esc(location.origin + s.url)}">📋 Kopieren</button>
            <button type="button" class="btn sm" data-mailsh="${esc(s.token)}">✉️ Mail</button>
            <button type="button" class="btn sm" data-editsh="${esc(s.token)}">✎ Bearbeiten</button>
            <button type="button" class="btn danger sm" data-delsh="${esc(s.token)}">✕</button>
          </div>
        </div>`).join('');
      $('sharesList').querySelectorAll('[data-cpsh]').forEach(b => b.onclick = () => { navigator.clipboard?.writeText(b.dataset.cpsh); toast('Link kopiert!'); });
      $('sharesList').querySelectorAll('[data-mailsh]').forEach(b => b.onclick = () => emailShareDialog(b.dataset.mailsh));
      $('sharesList').querySelectorAll('[data-editsh]').forEach(b => b.onclick = async () => {
        const s = shares.find(x => x.token === b.dataset.editsh);
        if (s && await editShareDialog(s)) loadShares();
      });
      $('sharesList').querySelectorAll('[data-delsh]').forEach(b => b.onclick = async () => {
        if (!await salConfirm('Diesen Freigabe-Link löschen?', { title: 'Freigabe löschen', okText: 'Löschen', danger: true })) return;
        await api('/api/shares/' + encodeURIComponent(b.dataset.delsh), { method: 'DELETE' });
        loadShares();
      });
    } catch (e) { $('sharesList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  let calCalendars = [];
  let calEvents = [];
  let calHiddenSet = new Set();
  let calViewDate = new Date();
  const CAL_MONTHS = ['Januar','Februar','März','April','Mai','Juni','Juli','August','September','Oktober','November','Dezember'];

  function parseIcsDateKey(raw) {
    const s = String(raw || '').replace(/[^0-9]/g, '');
    if (s.length < 8) return '';
    return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
  }

  function fmtIcsTime(raw) {
    const s = String(raw || '').replace(/[^0-9T]/g, '');
    if (s.length >= 13 && s.includes('T')) {
      const t = s.split('T')[1] || '';
      return `${s.slice(6, 8)}.${s.slice(4, 6)}.${s.slice(0, 4)} ${t.slice(0, 2)}:${t.slice(2, 4)}`;
    }
    if (s.length >= 8) return `${s.slice(6, 8)}.${s.slice(4, 6)}.${s.slice(0, 4)}`;
    return raw || '';
  }

  function renderCalendarUI() {
    const visibleEvs = calEvents.filter(ev => !calHiddenSet.has(ev.calendar_href || ''));

    // Render Month Grid
    const year = calViewDate.getFullYear();
    const month = calViewDate.getMonth();
    if ($('calMonthTitle')) $('calMonthTitle').textContent = `${CAL_MONTHS[month]} ${year}`;
    const firstDay = new Date(year, month, 1);
    const startOffset = (firstDay.getDay() + 6) % 7; // Monday = 0
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const todayKey = new Date().toISOString().slice(0, 10);

    const byDay = new Map();
    for (const ev of visibleEvs) {
      const dk = parseIcsDateKey(ev.start);
      if (!dk) continue;
      if (!byDay.has(dk)) byDay.set(dk, []);
      byDay.get(dk).push(ev);
    }

    const headDays = ['Mo','Di','Mi','Do','Fr','Sa','So'].map(d =>
      `<div style="text-align:center;font-size:11.5px;font-weight:700;color:var(--muted);padding:4px 0">${d}</div>`
    ).join('');
    let cells = '';
    for (let i = 0; i < startOffset; i++) {
      cells += `<div class="cal-cell" style="min-height:78px;border-radius:8px;background:rgba(2,6,23,.25);border:1px solid rgba(51,65,85,.35)"></div>`;
    }
    for (let d = 1; d <= daysInMonth; d++) {
      const dk = `${year}-${String(month + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
      const isToday = dk === todayKey;
      const dayEvs = byDay.get(dk) || [];
      const pills = dayEvs.slice(0, 3).map(ev =>
        `<div data-calev="${esc(ev.href)}" title="${esc(ev.summary)} (${esc(ev.calendar_name || '')})" style="font-size:10.5px;padding:1px 4px;border-radius:4px;background:${esc(ev.calendar_color || '#3b82f6')}33;border-left:3px solid ${esc(ev.calendar_color || '#3b82f6')};color:#f8fafc;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer">${esc(ev.summary)}</div>`
      ).join('') + (dayEvs.length > 3 ? `<div style="font-size:10px;color:var(--muted)">+${dayEvs.length - 3}</div>` : '');
      cells += `<div class="cal-cell" data-calday="${dk}" style="min-height:78px;padding:5px;border-radius:8px;background:${isToday ? 'rgba(37,99,235,.18)' : 'rgba(15,23,42,.55)'};border:1px solid ${isToday ? '#3b82f6' : 'var(--border)'};display:flex;flex-direction:column;gap:2px;cursor:pointer;min-width:0;overflow:hidden">
        <div style="font-size:12px;font-weight:${isToday ? '800' : '600'};color:${isToday ? '#60a5fa' : '#cbd5e1'}">${d}</div>
        ${pills}
      </div>`;
    }
    if ($('calMonthGrid')) {
      $('calMonthGrid').innerHTML = `<div class="cal-grid" style="display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px">${headDays}${cells}</div>`;
      $('calMonthGrid').querySelectorAll('[data-calday]').forEach(el => {
        el.onclick = ev => {
          if (ev.target.closest('[data-calev]')) return;
          openNewEventModal(el.dataset.calday);
        };
      });
      $('calMonthGrid').querySelectorAll('[data-calev]').forEach(el => {
        el.onclick = async ev => {
          ev.stopPropagation();
          const item = calEvents.find(x => x.href === el.dataset.calev);
          if (!item) return;
          const del = await salDialog({
            title: `📅 ${item.summary}`,
            message: `${fmtIcsTime(item.start)}${item.end && item.end !== item.start ? ' – ' + fmtIcsTime(item.end) : ''}${item.location ? '\n📍 ' + item.location : ''}${item.description ? '\n' + item.description : ''}\nKalender: ${item.calendar_name || 'Kalender'}`,
            okText: 'Termin löschen',
            cancelText: 'Schließen',
            danger: true,
          });
          if (del) {
            await api('/api/calendar/events?href=' + encodeURIComponent(item.href), { method: 'DELETE' });
            toast('Termin gelöscht.');
            loadCalendar();
          }
        };
      });
    }

    // Render Upcoming List
    $('calList').innerHTML = visibleEvs.length ? visibleEvs.map(ev => `
      <div class="item-card">
        <div style="border-left:3px solid ${esc(ev.calendar_color || '#3b82f6')};padding-left:10px">
          <strong>${esc(ev.summary)}</strong> <span class="badge">${esc(ev.calendar_name || 'Kalender')}</span>
          <div style="font-size:12.5px;color:var(--mint);margin-top:2px">🕒 ${esc(fmtIcsTime(ev.start))}${ev.end && ev.end !== ev.start ? ' – ' + esc(fmtIcsTime(ev.end)) : ''}</div>
          ${ev.location ? `<div style="font-size:12px;color:var(--muted)">📍 ${esc(ev.location)}</div>` : ''}
          ${ev.description ? `<div style="font-size:12.5px;color:#cbd5e1;margin-top:4px">${esc(ev.description)}</div>` : ''}
        </div>
        <button type="button" class="btn danger sm" data-delcal="${esc(ev.href)}">✕</button>
      </div>`).join('') : '<p style="color:var(--muted)">Noch keine Termine in den gewählten Kalendern.</p>';

    $('calList').querySelectorAll('[data-delcal]').forEach(b => b.onclick = async () => {
      if (!await salConfirm('Diesen Termin wirklich löschen?', { title: 'Termin löschen', okText: 'Löschen', danger: true })) return;
      await api('/api/calendar/events?href=' + encodeURIComponent(b.dataset.delcal), { method: 'DELETE' });
      loadCalendar();
    });
  }

  async function openNewEventModal(dateKey = '') {
    const day = dateKey || new Date().toISOString().slice(0, 10);
    const calOpts = calCalendars.length
      ? calCalendars.map(c => ({ value: c.href, label: `📅 ${c.name}` }))
      : [{ value: '', label: '📅 SAL Kalender' }];
    const res = await salDialog({
      title: `📅 Neuer Termin (${day.split('-').reverse().join('.')})`,
      okText: '💾 Termin speichern',
      fields: [
        { name: 'calendar_href', label: 'Kalender', type: 'select', value: calOpts[0].value, options: calOpts },
        { name: 'summary', label: 'Titel', placeholder: 'z. B. Team-Meeting' },
        { name: 'start', label: 'Beginn', type: 'datetime-local', value: `${day}T09:00` },
        { name: 'end', label: 'Ende', type: 'datetime-local', value: `${day}T10:00` },
        { name: 'location', label: 'Ort (optional)', placeholder: 'z. B. Büro oder Online' },
        { name: 'description', label: 'Beschreibung (optional)', type: 'textarea', placeholder: '' },
      ],
    });
    if (!res || !res.summary.trim() || !res.start) return;
    try {
      await api('/api/calendar/events', {
        method: 'POST',
        body: {
          calendar_href: res.calendar_href || '',
          summary: res.summary.trim(),
          start: res.start,
          end: res.end || res.start,
          location: (res.location || '').trim(),
          description: (res.description || '').trim(),
        },
      });
      toast('📅 Termin gespeichert.');
      loadCalendar();
    } catch (e) { toast('❌ ' + e.message); }
  }

  function renderMobileCalendarBar() {
    const bar = $('calMobileBar');
    if (!bar) return;
    bar.innerHTML = calCalendars.map(c => {
      const active = !calHiddenSet.has(c.href);
      return `<button type="button" class="cal-chip ${active ? 'active' : 'inactive'}" data-mcal="${esc(c.href)}" style="border-color:${esc(c.color)};${active ? `background:${esc(c.color)}33` : ''}">
        <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${esc(c.color)}"></span>
        <span>${esc(c.name)}</span>
      </button>`;
    }).join('') + `<button type="button" class="cal-chip" id="calMobileAddBtn">＋</button>`;
    bar.querySelectorAll('[data-mcal]').forEach(btn => {
      btn.onclick = () => {
        const href = btn.dataset.mcal;
        if (calHiddenSet.has(href)) calHiddenSet.delete(href);
        else calHiddenSet.add(href);
        // Sync desktop checkboxes too
        const chk = $('calCalendarsList')?.querySelector(`[data-caltoggle="${CSS.escape(href)}"]`);
        if (chk) chk.checked = !calHiddenSet.has(href);
        renderMobileCalendarBar();
        renderCalendarUI();
      };
    });
    const addBtn = bar.querySelector('#calMobileAddBtn');
    if (addBtn) addBtn.onclick = () => $('newCalendarBtn')?.click();
  }

  async function loadCalendar() {
    $('calList').innerHTML = '<p style="color:var(--muted)">Lade Kalender &amp; Termine …</p>';
    try {
      const res = await api('/api/calendar/events');
      calDavUrl = res.dav_url || '';
      if (!res.ok) { $('calList').innerHTML = `<p style="color:#fbbf24">${esc(res.error || 'Kalender nicht erreichbar.')}</p>`; return; }
      calCalendars = res.calendars || [];
      calEvents = res.events || [];

      if ($('calCalendarsList')) {
        $('calCalendarsList').innerHTML = calCalendars.map(c => `
          <label style="display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:8px;background:rgba(15,23,42,.55);border:1px solid var(--border);cursor:pointer;font-size:13px">
            <input type="checkbox" data-caltoggle="${esc(c.href)}" ${calHiddenSet.has(c.href) ? '' : 'checked'} style="width:15px;height:15px;accent-color:${esc(c.color)}">
            <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${esc(c.color)};flex:none"></span>
            <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.name)}</span>
          </label>
        `).join('') || '<p style="color:var(--muted);font-size:12.5px;margin:0">Kein Kalender gefunden.</p>';
        $('calCalendarsList').querySelectorAll('[data-caltoggle]').forEach(chk => {
          chk.onchange = () => {
            if (chk.checked) calHiddenSet.delete(chk.dataset.caltoggle);
            else calHiddenSet.add(chk.dataset.caltoggle);
            renderMobileCalendarBar();
            renderCalendarUI();
          };
        });
      }

      if ($('calSelect')) {
        const prev = $('calSelect').value;
        $('calSelect').innerHTML = calCalendars.map(c => `<option value="${esc(c.href)}" ${c.href === prev ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
      }

      renderMobileCalendarBar();
      renderCalendarUI();
    } catch (e) { $('calList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  function renderContacts() {
    const q = ($('ctFilter').value || '').trim().toLowerCase();
    const list = cachedContacts.filter(c => !q || (c.name + ' ' + c.email + ' ' + c.phone + ' ' + c.org).toLowerCase().includes(q));
    $('contactsList').innerHTML = list.length ? list.map(c => `
      <div class="item-card">
        <div><strong>${esc(c.name)}</strong> ${c.org ? `<span class="badge">${esc(c.org)}</span>` : ''}${c.email ? `<div style="font-size:12.5px;color:#93c5fd">✉️ <a href="mailto:${esc(c.email)}">${esc(c.email)}</a></div>` : ''}${c.phone ? `<div style="font-size:12.5px;color:var(--mint)">📞 <a href="tel:${esc(c.phone)}">${esc(c.phone)}</a></div>` : ''}${c.note ? `<div style="font-size:12px;color:var(--muted);margin-top:3px">${esc(c.note)}</div>` : ''}</div>
        <button type="button" class="btn danger sm" data-delct="${esc(c.href)}">✕</button>
      </div>`).join('') : '<p style="color:var(--muted)">Keine Kontakte gefunden.</p>';
    $('contactsList').querySelectorAll('[data-delct]').forEach(b => b.onclick = async () => {
      if (!await salConfirm('Diesen Kontakt wirklich löschen?', { title: 'Kontakt löschen', okText: 'Löschen', danger: true })) return;
      await api('/api/contacts?href=' + encodeURIComponent(b.dataset.delct), { method: 'DELETE' });
      loadContacts();
    });
  }

  async function loadContacts() {
    $('contactsList').innerHTML = '<p style="color:var(--muted)">Lade Kontakte …</p>';
    try {
      const res = await api('/api/contacts');
      cardDavUrl = res.dav_url || '';
      if (!res.ok) { $('contactsList').innerHTML = `<p style="color:#fbbf24">${esc(res.error || 'Adressbuch nicht erreichbar.')}</p>`; return; }
      cachedContacts = res.contacts || [];
      renderContacts();
    } catch (e) { $('contactsList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  // ---------------- BACKEND-SYNC NOTES & TASKS ----------------
  let activeNoteId = null;
  let cachedNoteCats = [];
  let activeTaskListId = '';

  async function loadNotes() {
    if (!$('notesList')) return;
    const cat = $('noteCatFilter')?.value || 'all';
    const q = ($('noteSearch')?.value || '').trim();
    const params = new URLSearchParams({ category: cat });
    if (q) params.set('q', q);
    try {
      const data = await api('/api/notes?' + params.toString());
      cachedNoteCats = data.categories || [];
      const curFilter = $('noteCatFilter').value;
      $('noteCatFilter').innerHTML = '<option value="all">Alle Kategorien</option><option value="none">Ohne Kategorie</option>'
        + cachedNoteCats.map(c => `<option value="${c.id}" ${String(c.id) === curFilter ? 'selected' : ''}>📁 ${esc(c.name)}</option>`).join('');
      const curEdCat = $('neCategory').value;
      $('neCategory').innerHTML = '<option value="">Ohne Kategorie</option>'
        + cachedNoteCats.map(c => `<option value="${c.id}" ${String(c.id) === curEdCat ? 'selected' : ''}>📁 ${esc(c.name)}</option>`).join('');

      const list = data.notes || [];
      $('notesList').innerHTML = list.length ? list.map(n => `
        <button type="button" class="item-card" data-noteid="${n.id}" style="text-align:left;cursor:pointer;border-color:${n.id === activeNoteId ? '#3b82f6' : 'var(--border)'};background:${n.id === activeNoteId ? 'rgba(37,99,235,.16)' : ''}">
          <div style="min-width:0;width:100%">
            <div style="display:flex;justify-content:space-between;gap:6px;align-items:center">
              <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(n.title)}</strong>
              <span class="badge" style="flex:none">${esc(n.category_name)}</span>
            </div>
            ${n.preview ? `<div style="font-size:12px;color:var(--muted);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(n.preview)}</div>` : ''}
          </div>
        </button>
      `).join('') : '<p style="color:var(--muted);font-size:13px">Noch keine Notizen vorhanden.</p>';

      $('notesList').querySelectorAll('[data-noteid]').forEach(b => {
        b.onclick = () => openNote(Number(b.dataset.noteid));
      });
    } catch (e) { $('notesList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  async function openNote(noteId) {
    try {
      const { note } = await api(`/api/notes/${noteId}`);
      activeNoteId = note.id;
      $('noteEditorEmpty').hidden = true;
      $('noteEditorForm').hidden = false;
      $('neTitle').value = note.title || '';
      $('neCategory').value = note.category_id ? String(note.category_id) : '';
      $('neContent').value = note.content || '';
      loadNotes();
    } catch (e) { toast(e.message); }
  }

  async function loadTasks() {
    if (!$('tasksList')) return;
    const status = $('taskStatusFilter')?.value || 'open';
    const q = ($('taskSearch')?.value || '').trim();
    const params = new URLSearchParams({ status });
    if (activeTaskListId) params.set('list_id', activeTaskListId);
    if (q) params.set('q', q);
    try {
      const data = await api('/api/tasks?' + params.toString());
      const lists = data.lists || [];
      if ($('taskListDropdown')) {
        $('taskListDropdown').innerHTML = `
          <option value="" ${activeTaskListId === '' ? 'selected' : ''}>📋 Alle Aufgabenlisten</option>
          <option value="none" ${activeTaskListId === 'none' ? 'selected' : ''}>📌 Allgemein</option>
          ${lists.map(l => `<option value="${l.id}" ${activeTaskListId === String(l.id) ? 'selected' : ''}>📁 ${esc(l.name)}</option>`).join('')}
        `;
      }
      if ($('delTaskListBtn')) {
        $('delTaskListBtn').hidden = !(activeTaskListId && activeTaskListId !== 'none');
      }

      const curSel = $('tkListSelect').value;
      $('tkListSelect').innerHTML = '<option value="">Allgemein</option>'
        + lists.map(l => `<option value="${l.id}" ${String(l.id) === (curSel || activeTaskListId) ? 'selected' : ''}>📁 ${esc(l.name)}</option>`).join('');

      const tasks = data.tasks || [];
      $('tasksList').innerHTML = tasks.length ? tasks.map(t => `
        <div class="item-card" style="align-items:center;opacity:${t.is_done ? '.65' : '1'}">
          <label style="display:flex;align-items:flex-start;gap:10px;flex:1;cursor:pointer;min-width:0">
            <input type="checkbox" data-tktoggle="${t.id}" ${t.is_done ? 'checked' : ''} style="width:18px;height:18px;margin-top:2px;accent-color:#22c55e">
            <div style="min-width:0">
              <div style="font-weight:600;${t.is_done ? 'text-decoration:line-through;color:var(--muted)' : ''}">${esc(t.title)}</div>
              <div style="font-size:12px;color:var(--muted);margin-top:3px;display:flex;gap:8px;flex-wrap:wrap">
                <span class="badge">${esc(t.list_name)}</span>
                ${t.due_at ? `<span>⏰ Fällig: ${esc(t.due_at.replace('T', ' '))}</span>` : ''}
                ${t.created_by ? `<span>von ${esc(t.created_by)}</span>` : ''}
              </div>
            </div>
          </label>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn sm" data-tkedit="${t.id}" data-tktitle="${esc(t.title)}">✎</button>
            <button type="button" class="btn danger sm" data-tkdel="${t.id}">✕</button>
          </div>
        </div>
      `).join('') : '<p style="color:var(--muted);font-size:13px">Keine Aufgaben in dieser Ansicht.</p>';

      $('tasksList').querySelectorAll('[data-tktoggle]').forEach(chk => {
        chk.onchange = async () => {
          try {
            await api(`/api/tasks/${chk.dataset.tktoggle}`, { method: 'PATCH', body: { is_done: chk.checked } });
            loadTasks();
          } catch (e) { toast(e.message); }
        };
      });
      $('tasksList').querySelectorAll('[data-tkedit]').forEach(b => {
        b.onclick = async () => {
          const next = await salPrompt('Aufgabe bearbeiten', b.dataset.tktitle || '', 'Aufgabentitel …', 'Speichern');
          if (!next || !next.trim()) return;
          try { await api(`/api/tasks/${b.dataset.tkedit}`, { method: 'PATCH', body: { title: next.trim() } }); loadTasks(); } catch (e) { toast(e.message); }
        };
      });
      $('tasksList').querySelectorAll('[data-tkdel]').forEach(b => {
        b.onclick = async () => {
          if (!await salConfirm('Diese Aufgabe wirklich löschen?', { title: 'Aufgabe löschen', okText: 'Löschen', danger: true })) return;
          try { await api(`/api/tasks/${b.dataset.tkdel}`, { method: 'DELETE' }); loadTasks(); toast('Aufgabe gelöscht.'); } catch (e) { toast(e.message); }
        };
      });
    } catch (e) { $('tasksList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  // ---------------- DIGITALES SIGNIEREN (LIBRESIGN-STYLE) & FORMULARE (DOCUSEAL-STYLE) ----------------
  let signPlacedFields = [];
  let signPdfDoc = null;
  let signPdfPageNum = 1;
  let pdfJsReadyPromise = null;

  function ensurePdfJs() {
    if (window.pdfjsLib) return Promise.resolve(window.pdfjsLib);
    if (pdfJsReadyPromise) return pdfJsReadyPromise;
    pdfJsReadyPromise = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js';
      s.onload = () => {
        if (window.pdfjsLib) {
          window.pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
          resolve(window.pdfjsLib);
        } else reject(new Error('PDF.js konnte nicht geladen werden.'));
      };
      s.onerror = () => reject(new Error('PDF.js konnte nicht geladen werden.'));
      document.head.appendChild(s);
    });
    return pdfJsReadyPromise;
  }

  function renderSignFieldOverlays() {
    const ov = $('signPdfOverlay');
    if (ov) {
      const pageFields = signPlacedFields.map((f, i) => ({ f, i })).filter(x => x.f.page === signPdfPageNum);
      ov.innerHTML = pageFields.map(({ f, i }) => `
        <div style="position:absolute;left:${(f.x * 100).toFixed(2)}%;top:${(f.y * 100).toFixed(2)}%;width:${(f.w * 100).toFixed(2)}%;height:${(f.h * 100).toFixed(2)}%;border:2px solid #2563eb;background:rgba(37,99,235,.22);border-radius:6px;display:grid;place-items:center;color:#1e3a8a;font-size:11px;font-weight:800;box-sizing:border-box">
          ✍️ Signatur #${i + 1}
        </div>
      `).join('');
    }
    const sum = $('signFieldsSummary');
    if (sum) {
      sum.innerHTML = signPlacedFields.map((f, i) => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 8px;border-radius:7px;background:#020617;border:1px solid var(--border);font-size:12px">
          <span>✍️ Feld #${i + 1} · Seite ${f.page} (${Math.round(f.x * 100)}%, ${Math.round(f.y * 100)}%)</span>
          <button type="button" class="btn danger sm" data-rmsigfld="${i}" style="padding:2px 6px">✕</button>
        </div>
      `).join('');
      sum.querySelectorAll('[data-rmsigfld]').forEach(b => {
        b.onclick = () => {
          signPlacedFields.splice(Number(b.dataset.rmsigfld), 1);
          renderSignFieldOverlays();
        };
      });
    }
  }

  async function renderSignPdfPage(num) {
    if (!signPdfDoc) return;
    signPdfPageNum = Math.max(1, Math.min(signPdfDoc.numPages, num));
    $('signPdfPageLbl').textContent = `Seite ${signPdfPageNum} / ${signPdfDoc.numPages}`;
    const page = await signPdfDoc.getPage(signPdfPageNum);
    const vp = page.getViewport({ scale: 1.35 });
    const canvas = $('signPdfCanvas');
    canvas.width = vp.width;
    canvas.height = vp.height;
    await page.render({ canvasContext: canvas.getContext('2d'), viewport: vp }).promise;
    renderSignFieldOverlays();
  }

  async function loadSign() {
    if (!$('signList')) return;
    $('signList').innerHTML = '<p style="color:var(--muted)">Lade Signatur-Anfragen …</p>';
    try {
      const data = await api('/api/sign');
      const files = data.files || [];
      if ($('signFileSelect')) {
        $('signFileSelect').innerHTML = files.length
          ? files.map(f => `<option value="${f.id}">${esc(f.name)}</option>`).join('')
          : '<option value="">Noch keine Dateien in der Cloud</option>';
      }
      const reqs = data.requests || [];
      $('signList').innerHTML = reqs.length ? reqs.map(r => `
        <div class="item-card" style="flex-direction:column;gap:8px">
          <div style="display:flex;justify-content:space-between;align-items:center;width:100%;gap:8px;flex-wrap:wrap">
            <div>
              <strong>${esc(r.title)}</strong>
              <span class="badge ${r.status === 'signed' ? 'pub' : 'usr'}" style="margin-left:6px">${r.status === 'signed' ? '✅ Unterschrieben' : '⏳ Ausstehend'}</span>
              ${r.fields_count > 0 ? `<span class="badge" style="margin-left:4px">📍 ${r.fields_count} Feld(er)</span>` : ''}
              <div style="font-size:12px;color:var(--muted);margin-top:2px">📄 ${esc(r.file_name)} · Unterzeichner: ${esc(r.signer_name || 'Offen')} ${r.signer_email ? `(${esc(r.signer_email)})` : ''}</div>
            </div>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              <a class="btn primary sm" href="${esc(r.sign_url)}" target="_blank" rel="noopener">✍️ Öffnen</a>
              <button type="button" class="btn sm" data-sigcp="${esc(location.origin + r.sign_url)}">📋 Link</button>
              <button type="button" class="btn sm" data-sigmail="${esc(r.token)}" data-sigem="${esc(r.signer_email || '')}">✉️ Mail</button>
              ${r.has_signed_pdf ? `<a class="btn ok sm" href="${esc(r.signed_pdf_url)}?download=1">⬇ Signierte PDF</a>` : ''}
              ${r.status === 'signed' ? `<a class="btn sm" href="${esc(r.cert_url)}" target="_blank" rel="noopener">🖨️ Zertifikat</a>` : ''}
              <button type="button" class="btn danger sm" data-sigdel="${esc(r.token)}">✕</button>
            </div>
          </div>
        </div>
      `).join('') : '<p style="color:var(--muted);font-size:13px">Noch keine Signatur-Anfragen erstellt.</p>';

      $('signList').querySelectorAll('[data-sigcp]').forEach(b => b.onclick = () => { navigator.clipboard?.writeText(b.dataset.sigcp); toast('Signatur-Link kopiert!'); });
      $('signList').querySelectorAll('[data-sigmail]').forEach(b => b.onclick = async () => {
        const to = await salPrompt('✉️ Signatur-Link per E-Mail senden', b.dataset.sigem || '', 'empfaenger@beispiel.de', 'Senden');
        if (!to || !to.trim()) return;
        try { await api(`/api/sign/${encodeURIComponent(b.dataset.sigmail)}/email`, { method: 'POST', body: { to: to.trim() } }); toast('✉️ Signatur-Link gesendet!'); } catch (e) { toast('❌ ' + e.message); }
      });
      $('signList').querySelectorAll('[data-sigdel]').forEach(b => b.onclick = async () => {
        if (!await salConfirm('Diese Signatur-Anfrage löschen?', { title: 'Löschen', okText: 'Löschen', danger: true })) return;
        await api(`/api/sign/${encodeURIComponent(b.dataset.sigdel)}`, { method: 'DELETE' });
        loadSign();
      });
    } catch (e) { $('signList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  let formBuilderFields = [
    { label: 'Anschrift / Adresse', type: 'text', required: true },
    { label: 'Geburtsdatum / Datum', type: 'date', required: false },
    { label: 'Bemerkungen', type: 'textarea', required: false },
    { label: 'Ich akzeptiere die Bedingungen', type: 'checkbox', required: true },
  ];

  function renderFormFieldsBuilder() {
    const box = $('fcFieldsBuilder');
    if (!box) return;
    box.innerHTML = formBuilderFields.map((f, idx) => `
      <div style="display:grid;grid-template-columns:1fr 110px auto;gap:6px;align-items:center">
        <input data-fbf-lbl="${idx}" value="${esc(f.label)}" placeholder="Feldname" style="padding:6px 8px;border-radius:7px;border:1px solid var(--border);background:#020617;font-size:12.5px">
        <select data-fbf-type="${idx}" style="padding:6px 6px;border-radius:7px;border:1px solid var(--border);background:#020617;font-size:12px">
          ${[['text','Text'],['textarea','Mehrzeilig'],['email','E-Mail'],['date','Datum'],['checkbox','Checkbox']].map(([v,l]) => `<option value="${v}" ${f.type===v?'selected':''}>${l}</option>`).join('')}
        </select>
        <button type="button" class="btn danger sm" data-fbf-del="${idx}" style="padding:4px 8px">✕</button>
      </div>
    `).join('');
    box.querySelectorAll('[data-fbf-lbl]').forEach(inp => inp.oninput = () => { formBuilderFields[Number(inp.dataset.fbfLbl)].label = inp.value; });
    box.querySelectorAll('[data-fbf-type]').forEach(sel => sel.onchange = () => { formBuilderFields[Number(sel.dataset.fbfType)].type = sel.value; });
    box.querySelectorAll('[data-fbf-del]').forEach(b => b.onclick = () => { formBuilderFields.splice(Number(b.dataset.fbfDel), 1); renderFormFieldsBuilder(); });
  }

  async function loadForms() {
    if (!$('formsList')) return;
    renderFormFieldsBuilder();
    $('formsList').innerHTML = '<p style="color:var(--muted)">Lade Formulare …</p>';
    try {
      const { forms } = await api('/api/forms');
      $('formsList').innerHTML = forms.length ? forms.map(f => `
        <div class="item-card" style="flex-direction:column;gap:8px">
          <div style="display:flex;justify-content:space-between;align-items:center;width:100%;gap:8px;flex-wrap:wrap">
            <div>
              <strong>${esc(f.title)}</strong>
              <span class="badge pub" style="margin-left:6px">${f.submissions_count} Einreichung(en)</span>
              ${f.description ? `<div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(f.description)}</div>` : ''}
            </div>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              <a class="btn primary sm" href="${esc(f.form_url)}" target="_blank" rel="noopener">📋 Öffnen</a>
              <button type="button" class="btn sm" data-fcp="${esc(location.origin + f.form_url)}">📋 Link</button>
              <button type="button" class="btn sm" data-fmail="${esc(f.token)}">✉️ Mail</button>
              <button type="button" class="btn sm" data-fsubs="${esc(f.token)}">📥 Einträge (${f.submissions_count})</button>
              <button type="button" class="btn danger sm" data-fdel="${esc(f.token)}">✕</button>
            </div>
          </div>
        </div>
      `).join('') : '<p style="color:var(--muted);font-size:13px">Noch keine Formulare angelegt.</p>';

      $('formsList').querySelectorAll('[data-fcp]').forEach(b => b.onclick = () => { navigator.clipboard?.writeText(b.dataset.fcp); toast('Formular-Link kopiert!'); });
      $('formsList').querySelectorAll('[data-fmail]').forEach(b => b.onclick = async () => {
        const res = await salDialog({
          title: '✉️ Formular-Link per E-Mail senden',
          okText: 'Senden',
          fields: [
            { name: 'to', label: 'Empfänger E-Mail', type: 'email', placeholder: 'empfaenger@beispiel.de' },
            { name: 'message', label: 'Nachricht (optional)', type: 'textarea', placeholder: 'Bitte Formular ausfüllen & unterschreiben …' },
          ],
        });
        if (!res || !res.to.trim()) return;
        try { await api(`/api/forms/${encodeURIComponent(b.dataset.fmail)}/email`, { method: 'POST', body: { to: res.to.trim(), message: res.message } }); toast('✉️ Formular-Link gesendet!'); } catch (e) { toast('❌ ' + e.message); }
      });
      $('formsList').querySelectorAll('[data-fsubs]').forEach(b => b.onclick = async () => {
        try {
          const data = await api(`/api/forms/${encodeURIComponent(b.dataset.fsubs)}/submissions`);
          $('formSubsTitle').textContent = `📥 Einreichungen: ${data.title}`;
          $('formSubsCard').hidden = false;
          const subs = data.submissions || [];
          $('formSubsList').innerHTML = subs.length ? subs.map(s => `
            <div class="item-card">
              <div>
                <strong>${esc(s.signer_name)}</strong> <span style="font-size:12px;color:var(--muted)">(${esc(s.signer_email || '—')})</span>
                <div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(s.created_at.replace('T', ' '))} · ${s.has_signature ? '✅ Digital unterschrieben' : 'Ohne Signatur'}</div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <a class="btn primary sm" href="${esc(s.pdf_url || s.print_url)}" target="_blank" rel="noopener">🔐 PDF mit Zertifikat</a>
                <a class="btn sm" href="${esc(s.print_url)}" target="_blank" rel="noopener">🖨️ Ansicht</a>
              </div>
            </div>
          `).join('') : '<p style="color:var(--muted);font-size:13px">Noch keine ausgefüllten Formulare eingegangen.</p>';
        } catch (e) { toast(e.message); }
      });
      $('formsList').querySelectorAll('[data-fdel]').forEach(b => b.onclick = async () => {
        if (!await salConfirm('Dieses Formular inkl. aller Einreichungen löschen?', { title: 'Formular löschen', okText: 'Löschen', danger: true })) return;
        await api(`/api/forms/${encodeURIComponent(b.dataset.fdel)}`, { method: 'DELETE' });
        loadForms();
      });
    } catch (e) { $('formsList').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`; }
  }

  // ---------------- PROFILE VIEW & EDIT ----------------
  const SOCIAL_META = [
    ['website', '🌐 Website', 'peSocWebsite'],
    ['instagram', '📸 Instagram', 'peSocInstagram'],
    ['youtube', '▶️ YouTube', 'peSocYoutube'],
    ['tiktok', '🎵 TikTok', 'peSocTiktok'],
    ['twitter', '𝕏 X / Twitter', 'peSocTwitter'],
    ['facebook', '📘 Facebook', 'peSocFacebook'],
    ['spotify', '🎧 Spotify', 'peSocSpotify'],
    ['github', '💻 GitHub', 'peSocGithub'],
    ['linkedin', '💼 LinkedIn', 'peSocLinkedin'],
    ['discord', '💬 Discord', 'peSocDiscord'],
  ];

  function renderSalNetworkHtml(salNet) {
    const platforms = (salNet && Array.isArray(salNet.platforms)) ? salNet.platforms : [];
    if (!platforms.length) return '<p style="color:var(--muted);font-size:13px;margin:0">Keine SAL-Netzwerk-Daten verfügbar.</p>';
    return platforms.map(p => {
      const itemsHtml = (p.items || []).map(it => `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:8px;background:rgba(15,23,42,.65);border:1px solid var(--border);margin-top:6px">
          <div style="min-width:0">
            <strong style="font-size:13px">${esc(it.name)}</strong>
            ${it.handle ? `<span style="color:var(--muted);font-size:12px"> @${esc(it.handle)}</span>` : ''}
          </div>
          <a class="btn sm" href="${esc(it.url)}" target="_blank" rel="noopener">Öffnen ↗</a>
        </div>
      `).join('');
      return `
        <div style="padding:11px 12px;border-radius:10px;background:rgba(2,6,23,.45);border:1px solid ${p.connected ? 'rgba(34,197,94,.4)' : 'var(--border)'}">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
            <div>
              <strong style="font-size:13.5px">${esc(p.icon)} ${esc(p.name)}</strong>
              <span class="badge ${p.connected ? 'pub' : ''}" style="margin-left:6px">${p.connected ? '✓ Verbunden' : 'Nicht verbunden'}</span>
              <div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(p.desc || '')}</div>
            </div>
            ${p.connected
              ? `<a class="btn sm" href="${esc(p.manage_url)}" target="_blank" rel="noopener">Verwalten</a>`
              : `<a class="btn primary sm" href="${esc(p.connect_url)}" target="_blank" rel="noopener">➕ Verbinden</a>`}
          </div>
          ${itemsHtml}
        </div>
      `;
    }).join('');
  }

  async function loadProfile() {
    try {
      const { profile } = await api('/api/profile');
      const avUrl = profile.avatar_url + '?v=' + Date.now();
      $('profileAvatarImg').src = avUrl;
      $('editAvatarPreview').src = avUrl;
      $('peDisplayName').value = profile.display_name || '';
      $('peEmail').value = profile.email || '';
      $('peBio').value = profile.short_bio || '';
      if ($('peAboutMe')) $('peAboutMe').value = profile.about_me || '';
      if ($('peMyStory')) $('peMyStory').value = profile.my_story || '';
      const soc = profile.social_links || {};
      for (const [key, , inputId] of SOCIAL_META) {
        if ($(inputId)) $(inputId).value = soc[key] || '';
      }
      if ($('peSsoNotice')) $('peSsoNotice').hidden = !profile.sso_fallback_used;
      const salNet = profile.sal_network || {};
      if ($('peSsoManageLink') && salNet.sso_url) $('peSsoManageLink').href = salNet.sso_url + '/';
      if ($('peSalNetworkList')) $('peSalNetworkList').innerHTML = renderSalNetworkHtml(salNet);

      const socPills = SOCIAL_META
        .filter(([k]) => soc[k])
        .map(([k, lbl]) => {
          const val = soc[k];
          if (val.startsWith('http://') || val.startsWith('https://')) {
            return `<a class="btn sm" href="${esc(val)}" target="_blank" rel="noopener">${esc(lbl)} ↗</a>`;
          }
          return `<span class="badge">${esc(lbl)}: ${esc(val)}</span>`;
        }).join('');

      $('profileViewCard').innerHTML = `
        <div class="profile-hero">
          <img class="profile-avatar-lg" src="${esc(avUrl)}" alt="Profilbild">
          <div>
            <h2 style="margin:0">${esc(profile.display_name || profile.username)}</h2>
            <div style="color:var(--muted);font-size:13.5px">@${esc(profile.username)} · <span class="badge usr">${esc(profile.role)}</span>${profile.sso_fallback_used ? ' <span class="badge pub">🔐 Aus SAL SSO geladen</span>' : ''}</div>
            ${profile.short_bio ? `<p style="margin:8px 0 0;color:#cbd5e1">${esc(profile.short_bio)}</p>` : ''}
          </div>
        </div>
        ${profile.about_me ? `<div style="margin-top:16px"><h3 style="margin:0 0 6px;font-size:14px">Über mich</h3><div style="white-space:pre-wrap;color:#cbd5e1;font-size:13.5px;line-height:1.6">${esc(profile.about_me)}</div></div>` : ''}
        ${profile.my_story ? `<div style="margin-top:16px"><h3 style="margin:0 0 6px;font-size:14px">Meine Geschichte</h3><div style="white-space:pre-wrap;color:#cbd5e1;font-size:13.5px;line-height:1.6">${esc(profile.my_story)}</div></div>` : ''}
        ${socPills ? `<div style="margin-top:16px"><h3 style="margin:0 0 8px;font-size:14px">🌐 Social-Media-Links</h3><div style="display:flex;gap:8px;flex-wrap:wrap">${socPills}</div></div>` : ''}
        <div style="margin-top:18px">
          <h3 style="margin:0 0 8px;font-size:14px">🔗 Verknüpfte Kanäle im SAL-Netzwerk</h3>
          <div style="display:grid;gap:8px">${renderSalNetworkHtml(salNet)}</div>
        </div>
        <div class="insp-kv" style="margin-top:18px">
          <span>E-Mail</span><strong>${esc(profile.email || 'Nicht hinterlegt')}</strong>
          <span>Abteilung</span><strong>${esc(profile.department || '—')}</strong>
          <span>Gruppen</span><strong>${esc((profile.groups || []).join(', ') || '—')}</strong>
          <span>Profilbild-Quelle</span><strong>${profile.has_cloud_avatar ? '☁️ SAL Cloud Upload' : (profile.profile_image ? '🔐 SAL SSO Profilbild' : '✨ Standard-Avatar')}</strong>
          <span>CalDAV / CardDAV</span><strong style="word-break:break-all">${esc(profile.calendar_dav_url || '')}</strong>
        </div>
      `;
    } catch (e) { toast(e.message); }
  }

  // ---------------- ADMIN PANEL ----------------
  function renderAdminUsers() {
    const q = ($('admUserFilter').value || '').trim().toLowerCase();
    const list = cachedAdminUsers.filter(u => !q || (u.username + ' ' + u.display_name + ' ' + u.email + ' ' + u.role).toLowerCase().includes(q));
    $('admUsersList').innerHTML = list.map(u => `
      <div class="admin-user-row">
        <img class="avatar-img" style="width:38px;height:38px" src="${esc(u.avatar_url)}" alt="">
        <div style="min-width:0">
          <div><strong>${esc(u.display_name || u.username)}</strong> <span style="color:var(--muted);font-size:12px">@${esc(u.username)}</span></div>
          <div style="font-size:12px;color:var(--muted)">${esc(u.email || 'keine E-Mail')} · Abteilung: ${esc(u.department || '—')} · Gruppen: ${esc(u.allowed_groups || '—')}</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <select data-urole="${u.id}" style="padding:5px 8px;border-radius:8px;background:#111827;border:1px solid var(--border);font-size:12px">
            ${['admin','edit','user','viewer'].map(r => `<option value="${r}" ${u.role===r?'selected':''}>${r}</option>`).join('')}
          </select>
          <button type="button" class="btn sm" data-usave="${u.id}">💾</button>
          ${u.id !== me.id ? `<button type="button" class="btn primary sm" data-uimp="${u.id}" data-uname="${esc(u.username)}">🎭 Nachahmen</button>` : '<span class="badge pub">Aktiv</span>'}
        </div>
      </div>
    `).join('') || '<p style="color:var(--muted)">Keine Benutzer gefunden.</p>';

    $('admUsersList').querySelectorAll('[data-usave]').forEach(b => b.onclick = async () => {
      const uid = b.dataset.usave;
      const role = $('admUsersList').querySelector(`[data-urole="${uid}"]`).value;
      try { await api(`/api/admin/users/${uid}`, { method: 'PUT', body: { role } }); toast('Benutzer aktualisiert.'); loadAdmin(); } catch (e) { toast(e.message); }
    });
    $('admUsersList').querySelectorAll('[data-uimp]').forEach(b => b.onclick = async () => {
      if (!await salConfirm(`Wirklich als „${b.dataset.uname}“ anmelden (Benutzer nachahmen)?`, { title: '🎭 Benutzer nachahmen', okText: 'Nachahmen' })) return;
      try {
        await api(`/api/admin/impersonate/${b.dataset.uimp}`, { method: 'POST' });
        toast(`🎭 Du ahmst jetzt „${b.dataset.uname}“ nach.`);
        await refreshSessionAndShell();
        navigate('files', null);
      } catch (e) { toast(e.message); }
    });
  }

  // ---------------- PASSWORT-MANAGER (SHARED VAULT) ----------------
  let pwFolders = [];
  let pwEntries = [];
  let pwActiveFilter = 'all';

  function generateStrongPassword(len = 20) {
    const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%&*_-+=?';
    const arr = new Uint32Array(len);
    crypto.getRandomValues(arr);
    let out = '';
    for (let i = 0; i < len; i++) out += chars[arr[i] % chars.length];
    return out;
  }

  function renderPasswords() {
    const chips = $('pwFolderChips');
    const list = $('pwEntriesList');
    if (!chips || !list) return;
    chips.innerHTML = [
      `<button type="button" class="btn sm ${pwActiveFilter === 'all' ? 'primary' : ''}" data-pwf="all">Alle (${pwEntries.length})</button>`,
      `<button type="button" class="btn sm ${pwActiveFilter === 'fav' ? 'primary' : ''}" data-pwf="fav">⭐ Favoriten</button>`,
      ...pwFolders.map(f => `<button type="button" class="btn sm ${pwActiveFilter === String(f.id) ? 'primary' : ''}" data-pwf="${f.id}">📁 ${esc(f.name)}</button>`),
    ].join('');
    chips.querySelectorAll('[data-pwf]').forEach(b => b.onclick = () => { pwActiveFilter = b.dataset.pwf; renderPasswords(); });

    const q = ($('pwSearchInput')?.value || '').trim().toLowerCase();
    const filtered = pwEntries.filter(e => {
      if (pwActiveFilter === 'fav' && !e.favorite) return false;
      if (pwActiveFilter !== 'all' && pwActiveFilter !== 'fav' && String(e.folder_id || '') !== pwActiveFilter) return false;
      if (q) {
        const hay = `${e.name} ${e.username} ${e.uri} ${e.notes}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      list.innerHTML = '<div class="card" style="color:var(--muted)">Keine Passwort-Einträge gefunden. Klicke oben auf „➕ Neuer Eintrag“.</div>';
      return;
    }

    const folderMap = Object.fromEntries(pwFolders.map(f => [f.id, f.name]));
    list.innerHTML = filtered.map(e => `
      <div class="file-row" style="grid-template-columns:36px minmax(0,1fr) auto;align-items:start" data-pwe="${e.id}">
        <div class="file-ico">${e.favorite ? '⭐' : '🔐'}</div>
        <div class="file-info">
          <div class="file-name">
            ${esc(e.name)}
            ${e.folder_id && folderMap[e.folder_id] ? `<span class="badge" style="margin-left:6px">📁 ${esc(folderMap[e.folder_id])}</span>` : ''}
          </div>
          <div class="file-meta" style="display:flex;gap:10px;flex-wrap:wrap;margin-top:4px">
            ${e.username ? `<span>👤 <b>${esc(e.username)}</b></span>` : ''}
            ${e.uri ? `<a href="${esc(e.uri.startsWith('http') ? e.uri : 'https://' + e.uri)}" target="_blank" rel="noopener" style="color:#93c5fd">${esc(e.uri)}</a>` : ''}
            ${e.totp_code ? `<span class="badge" style="background:rgba(20,184,166,.18);color:#5eead4">🔢 2FA: <b>${esc(e.totp_code)}</b> (${e.totp_remaining}s)</span>` : ''}
          </div>
          <div style="margin-top:6px;display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <code data-pw-val="${e.id}" style="padding:3px 8px;border-radius:6px;background:#020617;border:1px solid var(--border);font-size:12.5px">••••••••••••</code>
            <button type="button" class="btn sm" data-pw-toggle="${e.id}">👁️</button>
            <button type="button" class="btn sm" data-pw-copy="${e.id}">📋 Passwort</button>
            ${e.username ? `<button type="button" class="btn sm" data-pw-copyu="${e.id}">📋 Nutzer</button>` : ''}
            ${e.totp_code ? `<button type="button" class="btn sm" data-pw-copyt="${e.id}">📋 2FA</button>` : ''}
          </div>
          ${e.notes ? `<div style="margin-top:5px;font-size:12px;color:var(--muted);white-space:pre-wrap">${esc(e.notes)}</div>` : ''}
        </div>
        <div class="file-actions">
          <button type="button" class="btn sm" data-pw-fav="${e.id}" title="Favorit">${e.favorite ? '★' : '☆'}</button>
          <button type="button" class="btn sm" data-pw-edit="${e.id}">✎</button>
          <button type="button" class="btn danger sm" data-pw-del="${e.id}">🗑️</button>
        </div>
      </div>`).join('');

    list.querySelectorAll('[data-pw-toggle]').forEach(b => b.onclick = () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwToggle);
      const el = list.querySelector(`[data-pw-val="${b.dataset.pwToggle}"]`);
      if (!e || !el) return;
      const shown = el.dataset.shown === '1';
      el.textContent = shown ? '••••••••••••' : (e.password || '(leer)');
      el.dataset.shown = shown ? '0' : '1';
    });
    list.querySelectorAll('[data-pw-copy]').forEach(b => b.onclick = () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwCopy);
      if (e) { navigator.clipboard?.writeText(e.password || ''); toast('📋 Passwort kopiert!'); }
    });
    list.querySelectorAll('[data-pw-copyu]').forEach(b => b.onclick = () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwCopyu);
      if (e) { navigator.clipboard?.writeText(e.username || ''); toast('📋 Benutzername kopiert!'); }
    });
    list.querySelectorAll('[data-pw-copyt]').forEach(b => b.onclick = () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwCopyt);
      if (e && e.totp_code) { navigator.clipboard?.writeText(e.totp_code); toast('📋 2FA-Code kopiert!'); }
    });
    list.querySelectorAll('[data-pw-fav]').forEach(b => b.onclick = async () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwFav);
      if (!e) return;
      await api(`/api/passwords/${e.id}`, { method: 'PUT', body: { favorite: !e.favorite } });
      loadPasswords();
    });
    list.querySelectorAll('[data-pw-edit]').forEach(b => b.onclick = () => {
      const e = pwEntries.find(x => String(x.id) === b.dataset.pwEdit);
      if (e) openPasswordDialog(e);
    });
    list.querySelectorAll('[data-pw-del]').forEach(b => b.onclick = async () => {
      if (!await salConfirm('Diesen Passwort-Eintrag dauerhaft löschen?', { title: 'Eintrag löschen', okText: 'Löschen', danger: true })) return;
      await api(`/api/passwords/${b.dataset.pwDel}`, { method: 'DELETE' });
      toast('🗑️ Eintrag gelöscht.');
      loadPasswords();
    });
  }

  async function openPasswordDialog(existing = null) {
    const folderOpts = [{ value: '', label: '— Kein Ordner —' }, ...pwFolders.map(f => ({ value: String(f.id), label: f.name }))];
    const res = await salDialog({
      title: existing ? '✎ Passwort-Eintrag bearbeiten' : '🔐 Neuer Passwort-Eintrag',
      okText: '💾 Speichern',
      fields: [
        { name: 'name', label: 'Titel / Dienst', value: existing?.name || '', placeholder: 'z. B. GitHub, Bank, Server' },
        { name: 'folder_id', label: 'Ordner', type: 'select', value: existing?.folder_id ? String(existing.folder_id) : '', options: folderOpts },
        { name: 'username', label: 'Benutzername / E-Mail', value: existing?.username || '', placeholder: 'name@beispiel.de' },
        { name: 'password', label: 'Passwort (leer lassen = starkes Passwort automatisch generieren)', value: existing?.password || '', placeholder: 'Passwort oder leer für Generator' },
        { name: 'uri', label: 'Website / URL', value: existing?.uri || '', placeholder: 'https://...' },
        { name: 'totp', label: '2FA / TOTP-Secret (optional)', value: existing?.totp || '', placeholder: 'Base32 Secret oder otpauth://...' },
        { name: 'notes', label: 'Notizen (optional)', type: 'textarea', value: existing?.notes || '' },
      ],
    });
    if (!res || !res.name.trim()) return;
    const body = {
      name: res.name.trim(),
      folder_id: res.folder_id ? Number(res.folder_id) : null,
      username: res.username.trim(),
      password: res.password || generateStrongPassword(20),
      uri: res.uri.trim(),
      totp: res.totp.trim(),
      notes: res.notes || '',
    };
    try {
      if (existing) {
        await api(`/api/passwords/${existing.id}`, { method: 'PUT', body });
        toast('✅ Passwort aktualisiert.');
      } else {
        await api('/api/passwords', { method: 'POST', body });
        toast('✅ Passwort sicher im Tresor gespeichert.');
      }
      loadPasswords();
    } catch (e) { toast('❌ ' + e.message); }
  }

  async function loadPasswords() {
    const list = $('pwEntriesList');
    if (list) list.innerHTML = '<p style="color:var(--muted)">Lade Passwort-Tresor …</p>';
    try {
      const data = await api('/api/passwords');
      pwFolders = data.folders || [];
      pwEntries = data.entries || [];
      renderPasswords();
    } catch (e) {
      if (list) list.innerHTML = `<div class="card" style="color:#fca5a5">${esc(e.message)}</div>`;
    }
  }

  // ---------------- SITE BRANDING, FOOTER & AJAX ROADMAP/CHANGELOG POPUPS ----------------
  function applySiteConfig(site) {
    if (!site) return;
    if (site.seo_title || site.site_title) document.title = site.seo_title || site.site_title;
    if ($('topbarBrandTitle')) $('topbarBrandTitle').textContent = site.site_title || 'SAL Cloud';
    if ($('loginSiteTitle')) $('loginSiteTitle').textContent = site.site_title || 'SAL Cloud';
    if ($('loginSiteDesc') && site.site_description) $('loginSiteDesc').textContent = site.site_description;

    const defaultLogoUrl = `${PREFIX}/static/sal-cloud-logo.png`;
    const activeLogoUrl = (site.has_logo && site.logo_url) ? site.logo_url : defaultLogoUrl;
    if ($('topbarBrandLogo') && $('topbarBrandDot')) {
      $('topbarBrandLogo').src = activeLogoUrl;
      $('topbarBrandLogo').hidden = false;
      $('topbarBrandDot').hidden = true;
    }
    if ($('loginBrandLogo')) {
      $('loginBrandLogo').innerHTML = `<img src="${esc(activeLogoUrl)}" alt="${esc(site.site_title || 'SAL Cloud')}" style="max-height:68px;max-width:220px;object-fit:contain;border-radius:${site.has_logo ? '8px' : '50%'}">`;
    }
    if ($('footerCopyright')) $('footerCopyright').textContent = site.footer_copyright || '© SAL Unternehmensgruppe';
    if ($('footerRoadmapLink')) $('footerRoadmapLink').textContent = '🗺️ ' + (site.footer_roadmap_label || 'Roadmap');
    if ($('footerChangelogLink')) $('footerChangelogLink').textContent = '📜 ' + (site.footer_changelog_label || 'Changelog');
    if ($('footerCoffeeLink')) {
      if (site.footer_coffee_url) {
        $('footerCoffeeLink').href = site.footer_coffee_url;
        $('footerCoffeeLink').textContent = site.footer_coffee_label || '☕ Spendier mir einen Kaffee';
        $('footerCoffeeLink').hidden = false;
      } else {
        $('footerCoffeeLink').hidden = true;
      }
    }
    if ($('footerGithubLink')) {
      if (site.footer_github_url) {
        $('footerGithubLink').href = site.footer_github_url;
        $('footerGithubLink').hidden = false;
      } else {
        $('footerGithubLink').hidden = true;
      }
    }
    if ($('admLogoPreview') && $('admLogoPlaceholder')) {
      if (site.has_logo && site.logo_url) {
        $('admLogoPreview').src = site.logo_url;
        $('admLogoPreview').hidden = false;
        $('admLogoPlaceholder').hidden = true;
      } else {
        $('admLogoPreview').hidden = true;
        $('admLogoPlaceholder').hidden = false;
      }
    }
  }

  async function openRoadmapPopup() {
    const dlg = $('infoPopupModal');
    if (!dlg) return;
    $('infoPopupTitle').textContent = '🗺️ Roadmap';
    $('infoPopupBody').innerHTML = '<p style="color:var(--muted)">Lade Roadmap …</p>';
    dlg.showModal();
    try {
      const { items } = await api('/api/roadmap');
      if (!items || !items.length) {
        $('infoPopupBody').innerHTML = '<p style="color:var(--muted)">Noch keine Roadmap-Einträge vorhanden.</p>';
        return;
      }
      $('infoPopupBody').innerHTML = items.map(it => {
        const pct = Math.max(0, Math.min(100, Number(it.progress || 0)));
        return `
          <div class="roadmap-item">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <div><span class="badge">${esc(it.version || 'v1.0')}</span> <strong style="margin-left:6px">${esc(it.title)}</strong></div>
              <strong style="color:#5eead4;font-size:12.5px">${pct}%</strong>
            </div>
            ${it.description ? `<p style="margin:6px 0 0;color:var(--muted);font-size:13px">${esc(it.description)}</p>` : ''}
            <div class="roadmap-bar-wrap"><div class="roadmap-bar-fill" style="width:${pct}%"></div></div>
          </div>`;
      }).join('');
    } catch (e) {
      $('infoPopupBody').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  async function openChangelogPopup() {
    const dlg = $('infoPopupModal');
    if (!dlg) return;
    $('infoPopupTitle').textContent = '📜 Changelog';
    $('infoPopupBody').innerHTML = '<p style="color:var(--muted)">Lade Changelog …</p>';
    dlg.showModal();
    try {
      const data = await api('/api/changelog');
      $('infoPopupTitle').textContent = '📜 ' + (data.title || 'Changelog');
      const md = String(data.content || '').trim();
      $('infoPopupBody').innerHTML = md
        ? `<div class="md-preview" style="padding:10px 4px">${renderMd(md)}</div>`
        : '<p style="color:var(--muted)">Noch kein Changelog hinterlegt.</p>';
    } catch (e) {
      $('infoPopupBody').innerHTML = `<p style="color:#fca5a5">${esc(e.message)}</p>`;
    }
  }

  function renderAdminRoadmap(items) {
    const box = $('admRoadmapList');
    if (!box) return;
    if (!items || !items.length) {
      box.innerHTML = '<p style="color:var(--muted)">Keine Roadmap-Einträge vorhanden.</p>';
      return;
    }
    box.innerHTML = items.map(it => `
      <div class="roadmap-item" data-rmrow="${it.id}">
        <div style="display:grid;grid-template-columns:90px 1fr 78px;gap:8px;margin-bottom:6px">
          <input data-rm-ver="${it.id}" value="${esc(it.version || '')}" placeholder="Version" style="padding:6px 8px;border-radius:8px;background:#020617;border:1px solid var(--border)">
          <input data-rm-title="${it.id}" value="${esc(it.title || '')}" placeholder="Titel" style="padding:6px 8px;border-radius:8px;background:#020617;border:1px solid var(--border)">
          <input data-rm-prog="${it.id}" type="number" min="0" max="100" value="${Number(it.progress || 0)}" style="padding:6px 8px;border-radius:8px;background:#020617;border:1px solid var(--border)">
        </div>
        <textarea data-rm-desc="${it.id}" rows="2" placeholder="Beschreibung" style="width:100%;padding:6px 8px;border-radius:8px;background:#020617;border:1px solid var(--border);margin-bottom:8px">${esc(it.description || '')}</textarea>
        <div style="display:flex;gap:8px;justify-content:flex-end">
          <button type="button" class="btn primary sm" data-rm-save="${it.id}">💾 Speichern</button>
          <button type="button" class="btn danger sm" data-rm-del="${it.id}">🗑️ Löschen</button>
        </div>
      </div>`).join('');
    box.querySelectorAll('[data-rm-save]').forEach(btn => btn.onclick = async () => {
      const id = btn.dataset.rmSave;
      try {
        const res = await api(`/api/admin/roadmap/${id}`, {
          method: 'PUT',
          body: {
            version: box.querySelector(`[data-rm-ver="${id}"]`).value.trim(),
            title: box.querySelector(`[data-rm-title="${id}"]`).value.trim(),
            description: box.querySelector(`[data-rm-desc="${id}"]`).value.trim(),
            progress: Number(box.querySelector(`[data-rm-prog="${id}"]`).value || 0),
          },
        });
        renderAdminRoadmap(res.items || []);
        toast('✅ Roadmap-Eintrag aktualisiert.');
      } catch (e) { toast('❌ ' + e.message); }
    });
    box.querySelectorAll('[data-rm-del]').forEach(btn => btn.onclick = async () => {
      const id = btn.dataset.rmDel;
      if (!await salConfirm('Diesen Roadmap-Eintrag löschen?', { title: 'Eintrag löschen', okText: 'Löschen', danger: true })) return;
      try {
        const res = await api(`/api/admin/roadmap/${id}`, { method: 'DELETE' });
        renderAdminRoadmap(res.items || []);
        toast('🗑️ Roadmap-Eintrag gelöscht.');
      } catch (e) { toast('❌ ' + e.message); }
    });
  }

  async function loadAdmin() {
    if (!isAdmin) return;
    try {
      const [uRes, sRes, aRes, rRes, rmRes, scRes] = await Promise.all([
        api('/api/admin/users'),
        api('/api/admin/settings'),
        api('/api/admin/audit'),
        api('/api/admin/rights'),
        api('/api/roadmap'),
        api('/api/site-config'),
      ]);
      cachedAdminUsers = uRes.users || [];
      renderAdminUsers();
      renderAdminRoadmap(rmRes.items || []);
      if (scRes?.site) applySiteConfig(scRes.site);

      if ($('admRightsList')) {
        const rUsers = rRes.users || [];
        const rightLabels = [
          ['can_upload', '⬆ Hochladen'],
          ['can_share_public', '🔗 Öffentl. Links'],
          ['can_share_users', '👥 Nutzer-Teilen'],
          ['can_sign', '✍️ Signieren'],
          ['can_forms', '📋 Formulare'],
          ['can_delete', '🗑 Löschen'],
        ];
        $('admRightsList').innerHTML = rUsers.map(u => `
          <div class="item-card" style="flex-direction:column;gap:10px" data-rrow="${u.id}">
            <div style="display:flex;justify-content:space-between;align-items:center;width:100%;gap:10px;flex-wrap:wrap">
              <div><strong>${esc(u.display_name)}</strong> <span style="color:var(--muted);font-size:12px">@${esc(u.username)}</span></div>
              <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                <select data-rrole="${u.id}" style="padding:5px 8px;border-radius:8px;background:#020617;border:1px solid var(--border);font-size:12px">
                  ${['admin','edit','user','viewer'].map(r => `<option value="${r}" ${u.role===r?'selected':''}>${r}</option>`).join('')}
                </select>
                <label style="display:flex;align-items:center;gap:5px;font-size:12px;color:var(--muted)">Limit GB:
                  <input type="number" min="0" step="0.5" data-rquota="${u.id}" value="${u.quota_gb}" title="0 = Unbegrenzt" style="width:74px;padding:5px 7px;border-radius:8px;background:#020617;border:1px solid var(--border);font-size:12px">
                </label>
                <button type="button" class="btn primary sm" data-rsave="${u.id}">💾 Speichern</button>
              </div>
            </div>
            <div style="display:flex;gap:12px;flex-wrap:wrap;font-size:12.5px">
              ${rightLabels.map(([k, lbl]) => `
                <label style="display:flex;align-items:center;gap:5px;cursor:pointer">
                  <input type="checkbox" data-rchk="${u.id}:${k}" ${u.rights?.[k] ? 'checked' : ''} style="width:auto"> ${lbl}
                </label>
              `).join('')}
            </div>
          </div>
        `).join('');
        $('admRightsList').querySelectorAll('[data-rsave]').forEach(b => b.onclick = async () => {
          const uid = b.dataset.rsave;
          const rights = {};
          for (const [k] of rightLabels) {
            rights[k] = Boolean($('admRightsList').querySelector(`[data-rchk="${uid}:${k}"]`)?.checked);
          }
          try {
            await api(`/api/admin/rights/${uid}`, {
              method: 'PUT',
              body: {
                role: $('admRightsList').querySelector(`[data-rrole="${uid}"]`).value,
                quota_gb: Number($('admRightsList').querySelector(`[data-rquota="${uid}"]`).value || 0),
                rights,
              },
            });
            toast('✅ Rechte & Speicherlimit gespeichert.');
            refreshStorage();
            loadAdmin();
          } catch (e) { toast('❌ ' + e.message); }
        });
      }

      const st = sRes.settings || {};
      if ($('admSiteTitle')) $('admSiteTitle').value = st.site_title || 'SAL Cloud';
      if ($('admSiteDesc')) $('admSiteDesc').value = st.site_description || '';
      if ($('admSeoTitle')) $('admSeoTitle').value = st.seo_title || '';
      if ($('admSeoDesc')) $('admSeoDesc').value = st.seo_description || '';
      if ($('admSocialTitle')) $('admSocialTitle').value = st.social_title || '';
      if ($('admSocialDesc')) $('admSocialDesc').value = st.social_description || '';
      if ($('admFooterCoffeeUrl')) $('admFooterCoffeeUrl').value = st.footer_coffee_url || '';
      if ($('admFooterCoffeeLabel')) $('admFooterCoffeeLabel').value = st.footer_coffee_label || '☕ Spendier mir einen Kaffee';
      if ($('admFooterGithubUrl')) $('admFooterGithubUrl').value = st.footer_github_url || '';
      if ($('admFooterCopyright')) $('admFooterCopyright').value = st.footer_copyright || '© SAL Unternehmensgruppe';
      if ($('admFooterRoadmapLabel')) $('admFooterRoadmapLabel').value = st.footer_roadmap_label || 'Roadmap';
      if ($('admFooterChangelogLabel')) $('admFooterChangelogLabel').value = st.footer_changelog_label || 'Changelog';
      if ($('admChangelogText')) $('admChangelogText').value = st.changelog_text || '';

      $('admSmtpHost').value = st.smtp_host || '';
      $('admSmtpPort').value = st.smtp_port || '587';
      $('admSmtpSec').value = st.smtp_security || 'starttls';
      $('admSmtpFrom').value = st.smtp_from || '';
      $('admSmtpUser').value = st.smtp_username || '';
      $('admSmtpPass').value = '';
      $('admSmtpPass').placeholder = st.smtp_password_set ? '•••••••• (gespeichert – leer lassen zum Behalten)' : 'SMTP-Passwort';

      $('admSecPubShare').checked = st.sec_public_shares === 'true';
      $('admSecImpersonate').checked = st.sec_allow_impersonation === 'true';
      $('admSecRequireSso').checked = st.sec_require_sso === 'true';
      $('admSecDefPerm').value = st.sec_default_perm || 'private';
      $('admSecMaxMb').value = st.sec_max_upload_mb || '500';
      if ($('admStampEnabled')) {
        $('admStampEnabled').checked = (st.sign_stamp_enabled ?? 'true') === 'true';
        $('admStampTitle').value = st.sign_stamp_title || 'SAL SIGN';
        $('admStampSubtitle').value = st.sign_stamp_subtitle || 'SAL Unternehmensgruppe';
        $('admStampColor').value = st.sign_stamp_color || '#2563eb';
        updateStampPreview();
      }

      const logs = aRes.logs || [];
      $('admAuditList').innerHTML = logs.length ? logs.map(l => `
        <div class="item-card" style="padding:8px 10px;font-size:12px">
          <div><strong>${esc(l.actor)}</strong> · <span class="badge">${esc(l.action)}</span> ${l.target ? `→ <em>${esc(l.target)}</em>` : ''}<div style="color:var(--muted);margin-top:2px">${esc(l.detail)} · ${esc(fmtDate(l.created_at))}</div></div>
        </div>
      `).join('') : '<p style="color:var(--muted);font-size:13px">Noch keine Protokoll-Einträge.</p>';
    } catch (e) { toast(e.message); }
  }

  async function refreshSessionAndShell() {
    const res = await fetch(PREFIX + '/api/me', { credentials: 'same-origin' });
    const data = await res.json();
    if (!data.authenticated) { showLogin(); return false; }
    me = data.user;
    isAdmin = Boolean(data.is_admin);
    const avUrl = me.avatar_url + '?v=' + Date.now();
    const ap = data.active_profile || { type: 'user', icon: '👤', label: me.display_name || me.username };
    $('profileAvatarImg').src = avUrl;
    $('userLabelTop').textContent = (ap.type !== 'user' ? ap.icon + ' ' : '') + (ap.label || me.display_name || me.username);
    $('pdName').textContent = ap.label || me.display_name || me.username;
    $('pdRole').textContent = ap.type === 'user' ? `@${me.username} · ${me.role}` : `${ap.icon} ${{channel:'Channel',artist:'Music',fanpage:'Fanpage'}[ap.type] || ap.type}`;
    $('adminMenuBtn').hidden = !isAdmin;
    $('leftAdminNav').hidden = !isAdmin;
    $('impersonateBanner').hidden = !data.impersonating;
    if (data.impersonating) {
      $('impersonateText').textContent = `🎭 Admin „${data.real_admin}“ ahmt gerade Benutzer „${me.username}“ nach`;
    }
    loadProfileSwitcher();
    return true;
  }

  async function loadProfileSwitcher() {
    const box = $('profileSwitcherList');
    if (!box) return;
    try {
      const data = await api('/api/profiles');
      const act = data.active || {};
      const list = data.profiles || [];
      box.innerHTML = list.map(p => {
        const isCur = p.type === act.type && String(p.id) === String(act.id);
        const roles = Array.isArray(p.roles) ? p.roles : [];
        const pillsHtml = roles.length
          ? `<span class="sw-pills">${roles.map(r => `<button type="button" class="sw-pill" data-swtype="${esc(p.type)}" data-swid="${esc(p.id)}" data-swurl="${esc(r.url || '')}" title="${esc(r.label)}: ${esc(p.label)}">${esc(r.label)}${isCur ? ' ✓' : ''}</button>`).join('')}</span>`
          : `<small style="font-size:10.5px;color:var(--muted)">${isCur ? '✓ Aktiv' : 'Persönlich'}</small>`;
        return `<div class="sw-group ${isCur ? 'active' : ''}">
          <button type="button" class="sw-main" data-swtype="${esc(p.type)}" data-swid="${esc(p.id)}">
            <img class="avatar-img" style="width:22px;height:22px;flex:none" src="${esc(p.avatar_url)}" alt="">
            <span style="min-width:0;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.label)}</span>
          </button>
          ${pillsHtml}
        </div>`;
      }).join('') || '<span style="padding:4px 10px;font-size:12px;color:var(--muted)">Keine weiteren Seiten verknüpft.</span>';
      box.querySelectorAll('[data-swtype]').forEach(b => {
        b.onclick = async () => {
          try {
            await api('/api/profile/switch', { method: 'POST', body: { type: b.dataset.swtype, id: b.dataset.swid } });
            $('profileDropdown').hidden = true;
            await refreshSessionAndShell();
            currentFolderId = null; currentPlatformRoot = ''; currentPlatformPath = '';
            reloadCurrentView(); refreshStorage();
            if (route === 'profile' || route === 'profile-edit') loadProfile();
            toast('🔄 Profil gewechselt!');
          } catch (e) { toast(e.message); }
        };
      });
    } catch (_) {}
  }

  // ---------------- BOOTSTRAP ----------------
  async function boot() {
    if (BOOT && BOOT.site) applySiteConfig(BOOT.site);
    initMusicPlayer();
    initMarkdownEditor();
    if (BOOT.public_url) {
      try {
        const pu = new URL(BOOT.public_url);
        const host = pu.hostname.replace(/^(www|agency|sso)\./i, '');
        const isRealDom = host.includes('.') && !/^[0-9.]+$/.test(host);
        const portPart = pu.port ? (':' + pu.port) : '';
        const picUrl = isRealDom
          ? `${pu.protocol}//photos.${host}${portPart}/sso/start`
          : `${BOOT.public_url.replace(/\/+$/, '')}/SALPhotos/sso/start`;
        const beUrl = isRealDom
          ? `${pu.protocol}//backend.${host}${portPart}/sso/start`
          : `${BOOT.public_url.replace(/\/+$/, '')}/SALBackend/sso/start`;
        if ($('picturesLink')) $('picturesLink').href = picUrl;
        if ($('backendLink')) $('backendLink').href = beUrl;
      } catch (_) {
        if ($('backendLink')) $('backendLink').href = BOOT.public_url + '/SALBackend/sso/start';
        if ($('picturesLink')) $('picturesLink').href = BOOT.public_url + '/SALPhotos/sso/start';
      }
    }
    if (BOOT.chat_url) $('chatPopoutLink').href = BOOT.chat_url;

    try {
      const ok = await refreshSessionAndShell();
      if (!ok) return;
    } catch (_) { showLogin(); return; }

    $('loginView').hidden = true;
    $('appShell').hidden = false;
    setRightVisible(window.innerWidth > 960);

    // Profile menu dropdown
    $('profileMenuBtn').onclick = ev => {
      ev.stopPropagation();
      $('profileDropdown').hidden = !$('profileDropdown').hidden;
    };
    document.addEventListener('click', () => { if ($('profileDropdown')) $('profileDropdown').hidden = true; });
    document.querySelectorAll('[data-route-menu]').forEach(b => {
      b.onclick = () => navigate(b.dataset.routeMenu, null);
    });

    $('stopImpersonateBtn').onclick = async () => {
      await api('/api/admin/impersonate/stop', { method: 'POST' });
      toast('↩ Nachahmung beendet.');
      await refreshSessionAndShell();
      navigate('admin', null);
    };

    if (window.innerWidth > 960 && localStorage.getItem('sal_cloud_nav_hidden') === '1') {
      $('workspace').classList.add('nav-hidden');
    }
    $('navToggleBtn').onclick = () => {
      if (window.innerWidth <= 960) {
        $('leftNav').classList.toggle('open');
      } else {
        const hidden = $('workspace').classList.toggle('nav-hidden');
        localStorage.setItem('sal_cloud_nav_hidden', hidden ? '1' : '0');
      }
    };
    $('rightToggleBtn').onclick = () => {
      const isOpen = window.innerWidth <= 960 ? $('chatSidebar').classList.contains('open') : !$('workspace').classList.contains('chat-hidden');
      setRightVisible(!isOpen);
    };
    $('chatCloseBtn').onclick = () => setRightVisible(false);
    document.querySelectorAll('[data-rtab]').forEach(b => b.onclick = () => switchRightTab(b.dataset.rtab, true));

    $('logoutBtn').onclick = async () => { await api('/api/logout', { method: 'POST' }); showLogin(); };
    $('closeOfficeBtn').onclick = closeEuroOffice;

    document.querySelectorAll('.nav-btn[data-route]').forEach(b => { b.onclick = () => navigate(b.dataset.route, null); });

    let searchTm;
    $('globalSearch').oninput = () => {
      clearTimeout(searchTm);
      searchTm = setTimeout(() => {
        if (!['files', 'favorites', 'music'].includes(route)) navigate('files', currentFolderId, false);
        else reloadCurrentView();
      }, 240);
    };

    $('topUploadBtn').onclick = $('uploadTriggerBtn').onclick = () => $('fileUploadInput').click();
    $('fileUploadInput').onchange = ev => { uploadFiles(ev.target.files); ev.target.value = ''; };

    const mp = $('mainPane');
    mp.addEventListener('dragover', ev => { ev.preventDefault(); mp.classList.add('drag-over'); });
    mp.addEventListener('dragleave', ev => { if (ev.target === mp) mp.classList.remove('drag-over'); });
    mp.addEventListener('drop', ev => { ev.preventDefault(); mp.classList.remove('drag-over'); if (ev.dataTransfer?.files?.length) uploadFiles(ev.dataTransfer.files); });

    $('toggleHiddenBtn').classList.toggle('primary', showHiddenFolders);
    $('toggleHiddenBtn').onclick = () => {
      showHiddenFolders = !showHiddenFolders;
      localStorage.setItem('sal_cloud_hidden', showHiddenFolders ? '1' : '0');
      $('toggleHiddenBtn').classList.toggle('primary', showHiddenFolders);
      toast(showHiddenFolders ? '👁️ Versteckte Plattform-Ordner eingeblendet (.SAL Pictures, .SAL Videos, .SAL Music)' : 'Versteckte Ordner ausgeblendet.');
      if (!currentPlatformRoot) reloadCurrentView();
    };

    // Bulk multi-select actions
    if ($('bulkSelectAll')) {
      $('bulkSelectAll').onchange = () => {
        const selectable = currentItems.filter(it => !it.virtual && it.id);
        if ($('bulkSelectAll').checked) selectable.forEach(it => bulkSelectedIds.add(it.id));
        else bulkSelectedIds.clear();
        updateBulkBar();
      };
    }
    if ($('bulkClearBtn')) $('bulkClearBtn').onclick = () => { bulkSelectedIds.clear(); updateBulkBar(); };
    if ($('bulkCopyBtn')) {
      $('bulkCopyBtn').onclick = async () => {
        const ids = Array.from(bulkSelectedIds);
        if (!ids.length) return;
        const target = await pickTargetFolderDialog(`📋 ${ids.length} Element(e) kopieren`, 'Hierher kopieren');
        if (target === undefined) return;
        try {
          const res = await api('/api/files/bulk', { method: 'POST', body: { action: 'copy', ids, target_folder_id: target } });
          toast(`📋 ${res.copied} Element(e) kopiert.`);
          bulkSelectedIds.clear();
          reloadCurrentView(); refreshStorage();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('bulkMoveBtn')) {
      $('bulkMoveBtn').onclick = async () => {
        const ids = Array.from(bulkSelectedIds);
        if (!ids.length) return;
        const target = await pickTargetFolderDialog(`📦 ${ids.length} Element(e) verschieben`, 'Hierher verschieben');
        if (target === undefined) return;
        try {
          const res = await api('/api/files/bulk', { method: 'POST', body: { action: 'move', ids, target_folder_id: target } });
          toast(`📦 ${res.moved} Element(e) verschoben.`);
          bulkSelectedIds.clear();
          reloadCurrentView();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('bulkZipBtn')) {
      $('bulkZipBtn').onclick = async () => {
        const ids = Array.from(bulkSelectedIds);
        if (!ids.length) return;
        const zname = await salPrompt('🗜️ Als ZIP packen', 'Archiv.zip', 'Name des ZIP-Archivs …', 'ZIP erstellen');
        if (!zname || !zname.trim()) return;
        try {
          const res = await api('/api/files/bulk', { method: 'POST', body: { action: 'zip', ids, zip_name: zname.trim(), parent_id: currentFolderId } });
          toast(`🗜️ „${res.name}“ erstellt (${res.files_packed} Dateien).`);
          bulkSelectedIds.clear();
          reloadCurrentView(); refreshStorage();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('bulkDelBtn')) {
      $('bulkDelBtn').onclick = async () => {
        const ids = Array.from(bulkSelectedIds);
        if (!ids.length) return;
        if (!await salConfirm(`${ids.length} ausgewählte Datei(en)/Ordner wirklich unwiderruflich löschen?`, { title: 'Mehrfach löschen', okText: 'Alle löschen', danger: true })) return;
        try {
          const res = await api('/api/files/bulk', { method: 'POST', body: { action: 'delete', ids } });
          toast(`🗑️ ${res.deleted} Element(e) gelöscht.`);
          bulkSelectedIds.clear();
          reloadCurrentView(); refreshStorage();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }

    $('newFolderBtn').onclick = async () => {
      const name = await salPrompt('📁 Neuer Ordner', '', 'Name des neuen Ordners …', 'Erstellen');
      if (!name || !name.trim()) return;
      try { await api('/api/folders', { method: 'POST', body: { name: name.trim(), parent_id: currentFolderId } }); toast('📁 Ordner erstellt.'); reloadCurrentView(); } catch (e) { toast(e.message); }
    };

    $('newMdBtn').onclick = async () => {
      const name = await salPrompt('📝 Neue Markdown-Datei', 'Notizen.md', 'z. B. Notizen.md', 'Erstellen');
      if (!name || !name.trim()) return;
      try {
        const res = await api('/api/files/new-markdown', { method: 'POST', body: { name: name.trim(), parent_id: currentFolderId } });
        reloadCurrentView(); refreshStorage();
        if (res.item) openMarkdownEditor(res.item);
      } catch (e) { toast(e.message); }
    };

    $('newOfficeBtn').onclick = () => { $('newDocName').value = ''; $('officeCreateModal').showModal(); };
    $('officeCreateForm').onsubmit = async ev => {
      ev.preventDefault();
      try {
        const res = await api('/api/files/new-office', { method: 'POST', body: { name: $('newDocName').value.trim(), ext: $('newDocExt').value, parent_id: currentFolderId } });
        $('officeCreateModal').close(); reloadCurrentView(); refreshStorage();
        if (res.item) openEuroOffice(res.item);
      } catch (e) { toast(e.message); }
    };

    // Profile buttons
    $('goProfileEditBtn').onclick = () => navigate('profile-edit', null);
    $('backProfileViewBtn').onclick = () => navigate('profile', null);
    $('uploadAvatarBtn').onclick = () => $('avatarFileInput').click();
    $('avatarFileInput').onchange = async ev => {
      const f = ev.target.files?.[0]; ev.target.value = '';
      if (!f) return;
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch(PREFIX + '/api/profile/avatar', { method: 'POST', body: fd, credentials: 'same-origin' });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || 'Upload fehlgeschlagen.');
        toast('✅ Profilbild aktualisiert!');
        loadProfile();
      } catch (e) { toast(e.message); }
    };
    $('removeAvatarBtn').onclick = async () => {
      await api('/api/profile/avatar', { method: 'DELETE' });
      toast('Profilbild zurückgesetzt (SSO / Standard).');
      loadProfile();
    };
    if ($('syncSsoProfileBtn')) {
      $('syncSsoProfileBtn').onclick = async () => {
        try {
          await api('/api/profile/sync-sso', { method: 'POST' });
          await loadProfile();
          toast('🔄 Profildaten aus SAL SSO übernommen.');
        } catch (e) { toast(e.message); }
      };
    }
    $('profileEditForm').onsubmit = async ev => {
      ev.preventDefault();
      const social_links = {};
      for (const [key, , inputId] of SOCIAL_META) {
        if ($(inputId) && $(inputId).value.trim()) social_links[key] = $(inputId).value.trim();
      }
      try {
        await api('/api/profile', {
          method: 'PUT',
          body: {
            display_name: $('peDisplayName').value.trim(),
            email: $('peEmail').value.trim(),
            short_bio: $('peBio').value.trim(),
            about_me: $('peAboutMe') ? $('peAboutMe').value.trim() : '',
            my_story: $('peMyStory') ? $('peMyStory').value.trim() : '',
            social_links,
          },
        });
        toast('✅ Profil gespeichert.');
        await refreshSessionAndShell();
        loadProfile();
      } catch (e) { toast(e.message); }
    };

    // Admin subtabs & forms
    $('adminSubtabs').querySelectorAll('[data-admtab]').forEach(b => {
      b.onclick = () => {
        $('adminSubtabs').querySelectorAll('[data-admtab]').forEach(x => x.classList.toggle('active', x === b));
        const t = b.dataset.admtab;
        if ($('admPaneGeneral')) $('admPaneGeneral').hidden = t !== 'general';
        if ($('admPaneRoadmap')) $('admPaneRoadmap').hidden = t !== 'roadmap';
        $('admPaneUsers').hidden = t !== 'users';
        if ($('admPaneRights')) $('admPaneRights').hidden = t !== 'rights';
        $('admPaneMail').hidden = t !== 'mail';
        if ($('admPaneSeo')) {
          $('admPaneSeo').hidden = t !== 'seo';
          if (t === 'seo' && $('admSeoFrame') && !$('admSeoFrame').src) {
            $('admSeoFrame').src = $('admSeoFrame').dataset.src;
          }
        }
        $('admPaneSecurity').hidden = t !== 'security';
      };
    });
    if ($('admGeneralForm')) {
      $('admGeneralForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          const res = await api('/api/admin/settings', {
            method: 'PUT',
            body: {
              site_title: $('admSiteTitle').value.trim(),
              site_description: $('admSiteDesc').value.trim(),
              seo_title: $('admSeoTitle').value.trim(),
              seo_description: $('admSeoDesc').value.trim(),
              social_title: $('admSocialTitle').value.trim(),
              social_description: $('admSocialDesc').value.trim(),
              footer_coffee_url: $('admFooterCoffeeUrl').value.trim(),
              footer_coffee_label: $('admFooterCoffeeLabel').value.trim(),
              footer_github_url: $('admFooterGithubUrl').value.trim(),
              footer_copyright: $('admFooterCopyright').value.trim(),
              footer_roadmap_label: $('admFooterRoadmapLabel').value.trim(),
              footer_changelog_label: $('admFooterChangelogLabel').value.trim(),
            },
          });
          if (res?.site) applySiteConfig(res.site);
          toast('✅ Allgemeine Einstellungen gespeichert.');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('admLogoUploadBtn')) {
      $('admLogoUploadBtn').onclick = async () => {
        const inp = $('admLogoFile');
        if (!inp || !inp.files || !inp.files[0]) { toast('Bitte zuerst eine Logo-Datei auswählen.'); return; }
        const fd = new FormData();
        fd.append('file', inp.files[0]);
        try {
          const r = await fetch(PREFIX + '/api/admin/logo', { method: 'POST', body: fd, credentials: 'same-origin' });
          const data = await r.json();
          if (!r.ok) throw new Error(data.detail || 'Upload fehlgeschlagen');
          if (data.site) applySiteConfig(data.site);
          inp.value = '';
          toast('✅ Logo aktualisiert.');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('admLogoDeleteBtn')) {
      $('admLogoDeleteBtn').onclick = async () => {
        try {
          const res = await api('/api/admin/logo', { method: 'DELETE' });
          if (res?.site) applySiteConfig(res.site);
          toast('🗑️ Logo entfernt.');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('admRoadmapAddForm')) {
      $('admRoadmapAddForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          const res = await api('/api/admin/roadmap', {
            method: 'POST',
            body: {
              version: $('admRmNewVer').value.trim(),
              title: $('admRmNewTitle').value.trim(),
              description: $('admRmNewDesc').value.trim(),
              progress: Number($('admRmNewProg').value || 0),
            },
          });
          $('admRoadmapAddForm').reset();
          renderAdminRoadmap(res.items || []);
          toast('✅ Roadmap-Eintrag hinzugefügt.');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('admChangelogForm')) {
      $('admChangelogForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          await api('/api/admin/settings', {
            method: 'PUT',
            body: { changelog_text: $('admChangelogText').value },
          });
          toast('✅ Changelog gespeichert.');
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('admPreviewRoadmapBtn')) $('admPreviewRoadmapBtn').onclick = openRoadmapPopup;
    if ($('admPreviewChangelogBtn')) $('admPreviewChangelogBtn').onclick = openChangelogPopup;
    if ($('footerRoadmapLink')) $('footerRoadmapLink').onclick = openRoadmapPopup;
    if ($('footerChangelogLink')) $('footerChangelogLink').onclick = openChangelogPopup;
    if (BOOT && BOOT.site) applySiteConfig(BOOT.site);
    $('admUserFilter').oninput = renderAdminUsers;
    $('admRefreshAuditBtn').onclick = loadAdmin;
    $('admMailForm').onsubmit = async ev => {
      ev.preventDefault();
      try {
        await api('/api/admin/settings', {
          method: 'PUT',
          body: {
            smtp_host: $('admSmtpHost').value.trim(),
            smtp_port: $('admSmtpPort').value.trim(),
            smtp_security: $('admSmtpSec').value,
            smtp_from: $('admSmtpFrom').value.trim(),
            smtp_username: $('admSmtpUser').value.trim(),
            smtp_password: $('admSmtpPass').value,
          }
        });
        toast('✅ Mail-Einstellungen gespeichert.');
        loadAdmin();
      } catch (e) { toast(e.message); }
    };
    $('admTestMailBtn').onclick = async () => {
      const to = await salPrompt('📨 Test-E-Mail senden', me.email || '', 'empfaenger@sal-sys.de', 'Senden');
      if (!to || !to.trim()) return;
      try { await api('/api/admin/mail/test', { method: 'POST', body: { to: to.trim() } }); toast('📨 Test-E-Mail erfolgreich gesendet!'); } catch (e) { toast(e.message); }
    };
    $('admSecForm').onsubmit = async ev => {
      ev.preventDefault();
      try {
        await api('/api/admin/settings', {
          method: 'PUT',
          body: {
            sec_public_shares: $('admSecPubShare').checked ? 'true' : 'false',
            sec_allow_impersonation: $('admSecImpersonate').checked ? 'true' : 'false',
            sec_require_sso: $('admSecRequireSso').checked ? 'true' : 'false',
            sec_default_perm: $('admSecDefPerm').value,
            sec_max_upload_mb: $('admSecMaxMb').value,
            sign_stamp_enabled: $('admStampEnabled')?.checked ? 'true' : 'false',
            sign_stamp_title: $('admStampTitle')?.value.trim() || 'SAL SIGN',
            sign_stamp_subtitle: $('admStampSubtitle')?.value.trim() || '',
            sign_stamp_color: $('admStampColor')?.value || '#2563eb',
          }
        });
        toast('✅ Sicherheits- & Stempel-Einstellungen gespeichert.');
        loadAdmin();
      } catch (e) { toast(e.message); }
    };

    // Calendar & Contacts forms
    $('calForm').onsubmit = async ev => {
      ev.preventDefault();
      try {
        await api('/api/calendar/events', {
          method: 'POST',
          body: {
            calendar_href: $('calSelect') ? $('calSelect').value : '',
            summary: $('calSummary').value.trim(),
            start: $('calStart').value,
            end: $('calEnd').value,
            location: $('calLocation').value.trim(),
            description: $('calDesc').value.trim(),
          },
        });
        $('calForm').reset(); toast('📅 Termin gespeichert.'); loadCalendar();
      } catch (e) { toast(e.message); }
    };
    if ($('calQuickAddBtn')) $('calQuickAddBtn').onclick = () => openNewEventModal('');
    if ($('calPrevMonth')) $('calPrevMonth').onclick = () => { calViewDate = new Date(calViewDate.getFullYear(), calViewDate.getMonth() - 1, 1); renderCalendarUI(); };
    if ($('calNextMonth')) $('calNextMonth').onclick = () => { calViewDate = new Date(calViewDate.getFullYear(), calViewDate.getMonth() + 1, 1); renderCalendarUI(); };
    if ($('calTodayBtn')) $('calTodayBtn').onclick = () => { calViewDate = new Date(); renderCalendarUI(); };
    if ($('newCalendarBtn')) {
      $('newCalendarBtn').onclick = async () => {
        const res = await salDialog({
          title: '📅 Neuen Kalender anlegen',
          okText: 'Erstellen',
          fields: [
            { name: 'name', label: 'Kalendername', placeholder: 'z. B. Arbeit, Privat, Studio' },
            { name: 'color', label: 'Farbe', type: 'select', value: '#3b82f6', options: [
              { value: '#3b82f6', label: '🔵 Blau' },
              { value: '#10b981', label: '🟢 Grün' },
              { value: '#a855f7', label: '🟣 Lila' },
              { value: '#f59e0b', label: '🟠 Orange' },
              { value: '#ef4444', label: '🔴 Rot' },
              { value: '#06b6d4', label: '🩵 Cyan' },
            ] },
          ],
        });
        if (!res || !res.name.trim()) return;
        try {
          await api('/api/calendar/calendars', { method: 'POST', body: { name: res.name.trim(), color: res.color } });
          toast('📅 Kalender erstellt.');
          loadCalendar();
        } catch (e) { toast(e.message); }
      };
    }
    $('refreshCalBtn').onclick = loadCalendar;
    $('copyCalDavBtn').onclick = () => { navigator.clipboard?.writeText(calDavUrl); toast('CalDAV-Link kopiert!'); };

    $('contactForm').onsubmit = async ev => {
      ev.preventDefault();
      try {
        await api('/api/contacts', { method: 'POST', body: { name: $('ctName').value.trim(), email: $('ctEmail').value.trim(), phone: $('ctPhone').value.trim(), org: $('ctOrg').value.trim(), note: $('ctNote').value.trim() } });
        $('contactForm').reset(); toast('👤 Kontakt gespeichert.'); loadContacts();
      } catch (e) { toast(e.message); }
    };
    $('ctFilter').oninput = renderContacts;
    $('refreshContactsBtn').onclick = loadContacts;
    $('copyCardDavBtn').onclick = () => { navigator.clipboard?.writeText(cardDavUrl); toast('CardDAV-Link kopiert!'); };

    // Notes & Tasks events
    if ($('noteCatFilter')) $('noteCatFilter').onchange = loadNotes;
    if ($('noteSearch')) {
      let ntm; $('noteSearch').oninput = () => { clearTimeout(ntm); ntm = setTimeout(loadNotes, 200); };
    }
    if ($('newNoteCatBtn')) {
      $('newNoteCatBtn').onclick = async () => {
        const name = await salPrompt('📁 Neue Notiz-Kategorie', '', 'Kategoriename …', 'Erstellen');
        if (!name || !name.trim()) return;
        try { await api('/api/notes/categories', { method: 'POST', body: { name: name.trim() } }); toast('📁 Kategorie erstellt.'); loadNotes(); } catch (e) { toast(e.message); }
      };
    }
    if ($('newNoteBtn')) {
      $('newNoteBtn').onclick = async () => {
        const res = await salDialog({
          title: '📝 Neue Notiz',
          okText: 'Erstellen',
          fields: [
            { name: 'title', label: 'Titel', placeholder: 'Notiz-Titel …' },
            { name: 'category_id', label: 'Kategorie', type: 'select', value: '', options: [{ value: '', label: 'Ohne Kategorie' }, ...cachedNoteCats.map(c => ({ value: String(c.id), label: c.name }))] },
          ],
        });
        if (!res || !res.title.trim()) return;
        try {
          const created = await api('/api/notes', { method: 'POST', body: { title: res.title.trim(), category_id: res.category_id || null, content: '' } });
          toast('📝 Notiz erstellt.');
          if (created.note?.id) await openNote(created.note.id);
          else loadNotes();
        } catch (e) { toast(e.message); }
      };
    }
    if ($('noteEditorForm')) {
      $('noteEditorForm').onsubmit = async ev => {
        ev.preventDefault();
        if (!activeNoteId) return;
        try {
          await api(`/api/notes/${activeNoteId}`, {
            method: 'PUT',
            body: { title: $('neTitle').value.trim(), category_id: $('neCategory').value || null, content: $('neContent').value },
          });
          toast('💾 Notiz gespeichert (auch im Backend aktuell).');
          loadNotes();
        } catch (e) { toast(e.message); }
      };
    }
    if ($('neDeleteBtn')) {
      $('neDeleteBtn').onclick = async () => {
        if (!activeNoteId || !await salConfirm('Diese Notiz wirklich unwiderruflich löschen?', { title: 'Notiz löschen', okText: 'Löschen', danger: true })) return;
        try {
          await api(`/api/notes/${activeNoteId}`, { method: 'DELETE' });
          activeNoteId = null;
          $('noteEditorForm').hidden = true;
          $('noteEditorEmpty').hidden = false;
          toast('Notiz gelöscht.');
          loadNotes();
        } catch (e) { toast(e.message); }
      };
    }

    if ($('taskListDropdown')) {
      $('taskListDropdown').onchange = () => {
        activeTaskListId = $('taskListDropdown').value;
        loadTasks();
      };
    }
    if ($('delTaskListBtn')) {
      $('delTaskListBtn').onclick = async () => {
        if (!activeTaskListId || activeTaskListId === 'none') return;
        if (!await salConfirm('Diese Aufgabenliste entfernen? Aufgaben bleiben unter „Allgemein“ erhalten.', { title: 'Liste entfernen', okText: 'Entfernen', danger: true })) return;
        await api(`/api/tasks/lists/${activeTaskListId}`, { method: 'DELETE' });
        activeTaskListId = '';
        loadTasks();
      };
    }
    if ($('taskStatusFilter')) $('taskStatusFilter').onchange = loadTasks;
    if ($('taskSearch')) {
      let ttm; $('taskSearch').oninput = () => { clearTimeout(ttm); ttm = setTimeout(loadTasks, 200); };
    }
    if ($('refreshTasksBtn')) $('refreshTasksBtn').onclick = loadTasks;
    if ($('newTaskListBtn')) {
      $('newTaskListBtn').onclick = async () => {
        const name = await salPrompt('📋 Neue Aufgabenliste', '', 'Listenname …', 'Erstellen');
        if (!name || !name.trim()) return;
        try { await api('/api/tasks/lists', { method: 'POST', body: { name: name.trim() } }); toast('📋 Liste erstellt.'); loadTasks(); } catch (e) { toast(e.message); }
      };
    }
    if ($('taskCreateForm')) {
      $('taskCreateForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          await api('/api/tasks', {
            method: 'POST',
            body: {
              title: $('tkTitle').value.trim(),
              list_id: $('tkListSelect').value || null,
              due_at: $('tkDueAt').value || '',
            },
          });
          $('taskCreateForm').reset();
          toast('✅ Aufgabe angelegt (auch im Backend sichtbar).');
          loadTasks();
        } catch (e) { toast(e.message); }
      };
    }

    function updateStampPreview() {
      const col = $('admStampColor')?.value || '#2563eb';
      if ($('admStampPreview')) {
        $('admStampPreview').style.borderColor = col;
        $('admStampPreview').style.background = col + '20';
      }
      if ($('admStampPrevTitle')) {
        $('admStampPrevTitle').textContent = $('admStampTitle')?.value.trim() || 'SAL SIGN';
        $('admStampPrevTitle').style.color = col;
      }
      if ($('admStampPrevSub')) {
        $('admStampPrevSub').textContent = $('admStampSubtitle')?.value.trim() || '';
      }
    }
    ['admStampTitle', 'admStampSubtitle', 'admStampColor'].forEach(id => {
      if ($(id)) $(id).oninput = updateStampPreview;
    });

    // Signing & Forms events
    if ($('signFileSelect')) {
      $('signFileSelect').onchange = () => {
        signPlacedFields = [];
        signPdfDoc = null;
        if ($('signPdfPlacer')) $('signPdfPlacer').hidden = true;
        renderSignFieldOverlays();
      };
    }
    if ($('signLoadPdfBtn')) {
      $('signLoadPdfBtn').onclick = async () => {
        const fid = $('signFileSelect')?.value;
        if (!fid) return toast('Bitte zuerst eine PDF-Datei auswählen.');
        try {
          const pdfjs = await ensurePdfJs();
          const url = PREFIX + `/api/files/${encodeURIComponent(fid)}/preview`;
          signPdfDoc = await pdfjs.getDocument({ url, withCredentials: true }).promise;
          $('signPdfPlacer').hidden = false;
          await renderSignPdfPage(1);
          toast('📍 Klicke in die PDF, um Unterschriftsfelder zu markieren.');
        } catch (e) { toast('❌ PDF konnte nicht geladen werden (ist es eine PDF-Datei?): ' + e.message); }
      };
    }
    if ($('signPdfPrev')) $('signPdfPrev').onclick = () => renderSignPdfPage(signPdfPageNum - 1);
    if ($('signPdfNext')) $('signPdfNext').onclick = () => renderSignPdfPage(signPdfPageNum + 1);
    if ($('signPdfClearFields')) $('signPdfClearFields').onclick = () => { signPlacedFields = []; renderSignFieldOverlays(); };
    if ($('signPdfStage')) {
      $('signPdfStage').onclick = ev => {
        const rect = $('signPdfCanvas').getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const w = 0.30, h = 0.11;
        const cx = (ev.clientX - rect.left) / rect.width;
        const cy = (ev.clientY - rect.top) / rect.height;
        const x = Math.max(0.02, Math.min(1 - w - 0.02, cx - w / 2));
        const y = Math.max(0.02, Math.min(1 - h - 0.02, cy - h / 2));
        signPlacedFields.push({ page: signPdfPageNum, x, y, w, h, label: `Unterschrift #${signPlacedFields.length + 1}` });
        renderSignFieldOverlays();
      };
    }

    if ($('refreshSignBtn')) $('refreshSignBtn').onclick = loadSign;
    if ($('signCreateForm')) {
      $('signCreateForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          const res = await api('/api/sign', {
            method: 'POST',
            body: {
              item_id: Number($('signFileSelect').value),
              title: $('signTitle').value.trim(),
              signer_name: $('signSignerName').value.trim(),
              signer_email: $('signSignerEmail').value.trim(),
              message: $('signMessage').value.trim(),
              fields: signPlacedFields,
            },
          });
          $('signCreateForm').reset();
          signPlacedFields = [];
          if ($('signPdfPlacer')) $('signPdfPlacer').hidden = true;
          renderSignFieldOverlays();
          navigator.clipboard?.writeText(location.origin + res.sign_url).catch(() => {});
          toast('✍️ Signatur-Link erstellt & kopiert!');
          loadSign();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }
    if ($('refreshFormsBtn')) $('refreshFormsBtn').onclick = loadForms;
    if ($('closeFormSubsBtn')) $('closeFormSubsBtn').onclick = () => { $('formSubsCard').hidden = true; };
    if ($('fcAddFieldBtn')) {
      $('fcAddFieldBtn').onclick = () => {
        formBuilderFields.push({ label: '', type: 'text', required: true });
        renderFormFieldsBuilder();
      };
    }
    if ($('formCreateForm')) {
      $('formCreateForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          const res = await api('/api/forms', {
            method: 'POST',
            body: {
              title: $('fcTitle').value.trim(),
              description: $('fcDesc').value.trim(),
              body_text: $('fcBody').value.trim(),
              fields: formBuilderFields.filter(f => f.label && f.label.trim()),
              require_signature: Boolean($('fcRequireSig').checked),
            },
          });
          $('formCreateForm').reset();
          navigator.clipboard?.writeText(location.origin + res.form_url).catch(() => {});
          toast('📋 Formular erstellt & Link kopiert!');
          loadForms();
        } catch (e) { toast('❌ ' + e.message); }
      };
    }

    if ($('pwSearchInput')) $('pwSearchInput').oninput = renderPasswords;
    if ($('pwRefreshBtn')) $('pwRefreshBtn').onclick = loadPasswords;
    if ($('pwNewEntryBtn')) $('pwNewEntryBtn').onclick = () => openPasswordDialog(null);
    if ($('pwNewFolderBtn')) $('pwNewFolderBtn').onclick = async () => {
      const name = await salPrompt('📁 Neuer Passwort-Ordner', '', 'z. B. Arbeit, Privat, Server', 'Erstellen');
      if (!name || !name.trim()) return;
      try {
        await api('/api/passwords/folders', { method: 'POST', body: { name: name.trim() } });
        toast('✅ Ordner erstellt.');
        loadPasswords();
      } catch (e) { toast('❌ ' + e.message); }
    };

    window.addEventListener('popstate', ev => {
      const st = ev.state || { route: 'files', folderId: null };
      navigate(st.route || 'files', st.folderId ?? null, false);
    });

    const cleanPath = location.pathname.replace(PREFIX, '').replace(/^\/+|\/+$/g, '');
    const initFolder = new URLSearchParams(location.search).get('folder');
    const mapped = cleanPath === 'profile/edit' ? 'profile-edit' : cleanPath;
    const validRoutes = new Set(['files', 'favorites', 'music', 'shares', 'calendar', 'contacts', 'notes', 'tasks', 'sign', 'forms', 'passwords', 'profile', 'profile-edit', 'admin']);
    navigate(validRoutes.has(mapped) ? mapped : 'files', initFolder ? Number(initFolder) : null, false);
    refreshStorage();
  }

  boot();
})();
