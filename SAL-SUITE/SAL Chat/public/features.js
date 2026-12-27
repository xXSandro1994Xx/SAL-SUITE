/* SAL Chat — Per-Identity Address Book (CardDAV / vCard) & 3-Pane Email Client */
(() => {
  'use strict';

  const el = id => document.getElementById(id);
  const B = () => window.SALAppBridge;

  // -------------------------------------------------------------------------
  // State
  // -------------------------------------------------------------------------
  const abState = {
    loadedForId: null,
    contacts: [],
    carddav: { mode: 'none', server_url: '', username: '', book_name: 'contacts', last_synced_at: null },
    salAvailable: false,
    salUrl: '',
    salBooks: [],
    syncing: false,
  };

  const mailState = {
    loadedForId: null,
    defaultHost: 'example.local',
    accounts: [],
    foldersByAcc: {},      // accountId -> [{name, label, icon, unread}]
    expandedAcc: {},       // accountId -> boolean
    activeAccId: null,
    activeFolder: 'INBOX',
    messages: [],
    loadingMsgs: false,
    selectedUid: null,
    selectedMsg: null,
    composing: false,
    composeDraft: { to: '', cc: '', subject: '', body: '', in_reply_to: '' },
    filterText: '',
  };

  const FOLDER_LABELS = {
    inbox: '📥 Posteingang',
    sent: '📤 Gesendet',
    'sent messages': '📤 Gesendet',
    'sent items': '📤 Gesendet',
    drafts: '📝 Entwürfe',
    trash: '🗑 Papierkorb',
    'deleted items': '🗑 Papierkorb',
    'deleted messages': '🗑 Papierkorb',
    junk: '🛡 Spam / Junk',
    spam: '🛡 Spam',
    archive: '📦 Archiv',
  };

  function prettyFolderName(raw, folderObj = null) {
    if (folderObj && folderObj.label) {
      return `${folderObj.icon || '📁'} ${folderObj.label}`;
    }
    const key = String(raw || '').trim().toLowerCase();
    if (FOLDER_LABELS[key]) return FOLDER_LABELS[key];
    const tail = String(raw || '').split(/[./]/).pop() || raw;
    const tailKey = tail.toLowerCase();
    if (FOLDER_LABELS[tailKey]) return FOLDER_LABELS[tailKey];
    return `📁 ${raw}`;
  }

  // =========================================================================
  // 1. PER-PROFILE ADDRESS BOOK & CARDDAV SYNC
  // =========================================================================
  async function loadAddressBook(force = false) {
    const me = B()?.getMe();
    if (!me) return;
    if (!force && abState.loadedForId === me.id) return;
    try {
      const res = await B().api('/api/addressbook');
      abState.loadedForId = me.id;
      abState.contacts = res.contacts || [];
      abState.carddav = res.carddav || { mode: 'none', server_url: '', username: '', book_name: 'contacts', last_synced_at: null };
      abState.salAvailable = Boolean(res.sal_carddav_available);
      abState.salUrl = res.sal_carddav_url || '';
      if (abState.salAvailable) {
        const booksRes = await B().api('/api/addressbook/sal-books').catch(() => ({ books: [] }));
        abState.salBooks = booksRes.books || [];
      } else {
        abState.salBooks = [];
      }
    } catch (err) {
      B().toast(err.message, true);
    }
  }

  async function openAddressBookStage() {
    const stage = el('addressBookStage');
    if (!stage) return;
    stage.hidden = false;
    stage.innerHTML = `<div class="muted" style="padding:28px;text-align:center;">Lade Adressbuch …</div>`;
    await loadAddressBook(true);
    renderAddressBookSidebar();
    renderAddressBookStage();
  }

  function renderAddressBookSidebar() {
    el('sidebarHeading').textContent = 'Adressbuch';
    el('activeSpaceBar').hidden = true;
    el('sidebarFilterPills').hidden = true;
    el('statusStrip').hidden = true;
    el('totalUnreadBadge').hidden = true;

    const listEl = el('chatList');
    const esc = B().esc;
    const q = (B().getSearchQuery() || '').toLowerCase();
    const qDigits = q.replace(/[^0-9]/g, '');

    const filtered = abState.contacts.filter(c => {
      if (!q) return true;
      const hay = `${c.display_name || ''} ${c.email || ''} ${c.phone || ''} ${c.organization || ''} ${c.notes || ''}`.toLowerCase();
      if (hay.includes(q)) return true;
      if (qDigits.length >= 3 && c.phone && String(c.phone).replace(/[^0-9]/g, '').includes(qDigits)) return true;
      return false;
    });

    const topBar = document.createElement('div');
    topBar.style.cssText = 'display:flex;gap:6px;padding:4px 4px 10px;';
    topBar.innerHTML = `
      <button type="button" class="btn-primary btn-sm" id="abSbNewBtn" style="flex:1;">＋ Kontakt</button>
      <button type="button" class="btn-secondary btn-sm" id="abSbSyncBtn" title="CardDAV synchronisieren">🔄 Sync</button>
    `;
    topBar.querySelector('#abSbNewBtn').onclick = () => openContactEditorModal(null);
    topBar.querySelector('#abSbSyncBtn').onclick = () => triggerCardDavSync();

    const rows = filtered.map(c => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chat-row';
      const initials = (c.display_name || '?').trim().slice(0, 2).toUpperCase();
      const sub = [c.phone, c.email, c.organization].filter(Boolean).join(' · ') || 'Kontakt';
      btn.innerHTML = `
        <span class="avatar avatar-sm" style="background:linear-gradient(135deg,#0284c7,#2563eb);">${esc(initials)}</span>
        <div class="chat-row-body">
          <div class="chat-row-top">
            <span class="chat-row-name">${esc(c.display_name)}</span>
            ${c.linked_account_id ? '<span class="role-mini-tag">Chat</span>' : ''}
          </div>
          <div class="chat-row-bottom">
            <span class="chat-row-preview">${esc(sub)}</span>
          </div>
        </div>
      `;
      btn.onclick = () => {
        if (c.linked_account_id) {
          B().openDirectChat(c.linked_account_id);
        } else {
          openContactEditorModal(c);
        }
      };
      return btn;
    });

    if (!rows.length) {
      const empty = document.createElement('div');
      empty.className = 'muted';
      empty.style.cssText = 'padding:20px 12px;text-align:center;';
      empty.textContent = q ? 'Kein Kontakt gefunden.' : 'Noch keine Kontakte in diesem Profil-Adressbuch.';
      listEl.replaceChildren(topBar, empty);
    } else {
      listEl.replaceChildren(topBar, ...rows);
    }
  }

  function renderAddressBookStage() {
    const stage = el('addressBookStage');
    if (!stage || stage.hidden) return;
    const esc = B().esc;
    const me = B().getMe() || { name: 'Profil' };
    const cfg = abState.carddav || { mode: 'none' };
    const isConnected = cfg.mode === 'sal' || cfg.mode === 'custom';
    const q = (B().getSearchQuery() || '').toLowerCase();
    const qDigits = q.replace(/[^0-9]/g, '');

    const filtered = abState.contacts.filter(c => {
      if (!q) return true;
      const hay = `${c.display_name || ''} ${c.email || ''} ${c.phone || ''} ${c.organization || ''} ${c.notes || ''}`.toLowerCase();
      if (hay.includes(q)) return true;
      if (qDigits.length >= 3 && c.phone && String(c.phone).replace(/[^0-9]/g, '').includes(qDigits)) return true;
      return false;
    });

    const syncStatusText = isConnected
      ? `🟢 Verbunden (${cfg.mode === 'sal' ? 'SAL Agency CardDAV: ' + (cfg.book_name || 'contacts') : 'Eigener CardDAV'})${cfg.last_synced_at ? ' · Zuletzt: ' + B().formatShortTime(cfg.last_synced_at) : ''}`
      : '⚪ Noch kein CardDAV-Server verknüpft';

    stage.innerHTML = `
      <div class="ab-header-card">
        <div class="ab-top-row">
          <div>
            <h2>📇 Adressbuch — ${esc(me.name)}</h2>
            <small class="muted">Eigenes Adressbuch für dieses Chat-Profil (${abState.contacts.length} Kontakte) · ${esc(syncStatusText)}</small>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn-primary btn-sm" id="abAddContactBtn">＋ Kontakt anlegen</button>
            <label class="btn-secondary btn-sm" style="cursor:pointer;">
              📥 .vcf Importieren
              <input type="file" id="abVcfImportInput" accept=".vcf,text/vcard,text/x-vcard" hidden>
            </label>
            <a class="btn-secondary btn-sm" href="./api/addressbook/export.vcf" download style="text-decoration:none;">📤 .vcf Exportieren</a>
            ${isConnected ? `<button type="button" class="btn-success btn-sm" id="abSyncNowBtn">${abState.syncing ? '⏳ Synchronisiere …' : '🔄 Jetzt synchronisieren'}</button>` : ''}
          </div>
        </div>
      </div>

      <div class="ab-sync-card">
        <div class="ab-top-row">
          <h3 style="margin:0;font-size:15.5px;">🔗 CardDAV Synchronisation</h3>
          ${isConnected ? `<button type="button" class="ghost-btn btn-sm danger-text" id="abDisableCarddavBtn">Verknüpfung trennen</button>` : ''}
        </div>
        <div class="ab-grid-2">
          <div style="border:1px solid var(--border);border-radius:12px;padding:13px;display:grid;gap:8px;align-content:start;">
            <strong>🏢 SAL Agency CardDAV Server</strong>
            ${abState.salAvailable ? `
              <small class="muted">Direkt mit deinem SAL Agency CardDAV-Adressbuch synchronisieren:</small>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <select id="abSalBookSelect" style="flex:1;min-width:160px;">
                  ${abState.salBooks.map(b => `<option value="${esc(b.slug)}" ${cfg.book_name === b.slug ? 'selected' : ''}>${esc(b.title)} (${esc(b.slug)})</option>`).join('')}
                  <option value="chat-${me.id || 'profile'}">＋ Eigenes Buch für dieses Profil (chat-${me.id || 'profile'})</option>
                </select>
                <button type="button" class="btn-primary btn-sm" id="abLinkSalBtn">Verknüpfen &amp; Sync</button>
              </div>
            ` : `
              <small class="muted">Melde dich über <strong>Mit SAL Suite anmelden</strong> an, um dieses Profil direkt mit dem internen SAL Agency CardDAV-Server im Backend zu synchronisieren.</small>
            `}
          </div>

          <form id="abCustomCarddavForm" style="border:1px solid var(--border);border-radius:12px;padding:13px;display:grid;gap:8px;">
            <strong>🌐 Eigener CardDAV-Server (Nextcloud, Radicale, Baïkal, iCloud …)</strong>
            <input type="url" name="server_url" placeholder="https://dav.example.de/addressbooks/user/contacts/" value="${cfg.mode === 'custom' ? esc(cfg.server_url || '') : ''}" required>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
              <input type="text" name="username" placeholder="Benutzername" value="${cfg.mode === 'custom' ? esc(cfg.username || '') : ''}">
              <input type="password" name="password" placeholder="Passwort / App-Token">
            </div>
            <button type="submit" class="btn-secondary btn-sm">Eigenen CardDAV speichern &amp; synchronisieren</button>
          </form>
        </div>
      </div>

      <div class="ab-contacts-card">
        <div class="ab-top-row">
          <h3 style="margin:0;font-size:15.5px;">👥 Gespeicherte Kontakte (${filtered.length})</h3>
        </div>
        ${filtered.length ? `
          <div class="ab-contact-grid" id="abContactsGrid"></div>
        ` : `
          <p class="muted" style="margin:8px 0;">Keine Kontakte vorhanden. Lege oben einen Kontakt an, importiere eine <code>.vcf</code>-Datei oder synchronisiere per CardDAV.</p>
        `}
      </div>
    `;

    stage.querySelector('#abAddContactBtn').onclick = () => openContactEditorModal(null);

    stage.querySelector('#abVcfImportInput').onchange = async e => {
      const f = e.target.files[0];
      if (!f) return;
      try {
        const vcfText = await f.text();
        const res = await B().api('/api/addressbook/import', { method: 'POST', body: { vcard_text: vcfText } });
        B().toast(`${res.imported_count || 0} Kontakte aus vCard importiert.`);
        await loadAddressBook(true);
        renderAddressBookSidebar();
        renderAddressBookStage();
      } catch (err) {
        B().toast(err.message, true);
      }
    };

    const syncBtn = stage.querySelector('#abSyncNowBtn');
    if (syncBtn) syncBtn.onclick = () => triggerCardDavSync();

    const disableBtn = stage.querySelector('#abDisableCarddavBtn');
    if (disableBtn) {
      disableBtn.onclick = async () => {
        try {
          await B().api('/api/addressbook/carddav', { method: 'POST', body: { mode: 'none' } });
          await loadAddressBook(true);
          renderAddressBookStage();
          B().toast('CardDAV-Verknüpfung getrennt.');
        } catch (err) { B().toast(err.message, true); }
      };
    }

    const linkSalBtn = stage.querySelector('#abLinkSalBtn');
    if (linkSalBtn) {
      linkSalBtn.onclick = async () => {
        const sel = stage.querySelector('#abSalBookSelect');
        const bookSlug = (sel && sel.value) ? sel.value : 'contacts';
        abState.syncing = true;
        renderAddressBookStage();
        try {
          const res = await B().api('/api/addressbook/carddav', {
            method: 'POST',
            body: { mode: 'sal', book_name: bookSlug },
          });
          const st = res.stats || {};
          B().toast(`SAL CardDAV synchronisiert (↓ ${st.pulled || 0} geladen, ↑ ${st.pushed || 0} gesendet).`);
          await loadAddressBook(true);
        } catch (err) {
          B().toast(err.message, true);
        } finally {
          abState.syncing = false;
          renderAddressBookSidebar();
          renderAddressBookStage();
        }
      };
    }

    stage.querySelector('#abCustomCarddavForm').onsubmit = async ev => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      abState.syncing = true;
      renderAddressBookStage();
      try {
        const res = await B().api('/api/addressbook/carddav', {
          method: 'POST',
          body: {
            mode: 'custom',
            server_url: String(fd.get('server_url') || '').trim(),
            username: String(fd.get('username') || '').trim(),
            password: String(fd.get('password') || ''),
          },
        });
        const st = res.stats || {};
        B().toast(`CardDAV synchronisiert (↓ ${st.pulled || 0} geladen, ↑ ${st.pushed || 0} gesendet).`);
        await loadAddressBook(true);
      } catch (err) {
        B().toast(err.message, true);
      } finally {
        abState.syncing = false;
        renderAddressBookSidebar();
        renderAddressBookStage();
      }
    };

    const grid = stage.querySelector('#abContactsGrid');
    if (grid) {
      grid.replaceChildren(...filtered.map(c => {
        const tile = document.createElement('div');
        tile.className = 'ab-contact-tile';
        const initials = (c.display_name || '?').trim().slice(0, 2).toUpperCase();
        tile.innerHTML = `
          <div class="ab-contact-tile-head">
            <span class="avatar avatar-sm" style="background:linear-gradient(135deg,#0284c7,#2563eb);">${esc(initials)}</span>
            <div style="min-width:0;flex:1;">
              <strong style="display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(c.display_name)}</strong>
              ${c.organization ? `<small class="muted">${esc(c.organization)}</small>` : ''}
            </div>
            ${c.linked_account_id ? `<span class="badge-pill" title="Mit SAL Chat Nutzer verknüpft">SAL Chat</span>` : ''}
          </div>
          <div class="ab-contact-meta">
            ${c.phone ? `<div>📱 ${esc(c.phone)}</div>` : ''}
            ${c.email ? `<div>✉️ ${esc(c.email)}</div>` : ''}
            ${c.notes ? `<div>📝 ${esc(c.notes)}</div>` : ''}
          </div>
          <div class="ab-contact-actions">
            ${c.linked_account_id ? `<button type="button" class="btn-primary btn-sm" data-act="chat">💬 Chat</button>` : ''}
            ${c.email ? `<button type="button" class="btn-secondary btn-sm" data-act="mail">✉️ E-Mail</button>` : ''}
            <button type="button" class="ghost-btn btn-sm" data-act="edit">✎ Bearbeiten</button>
            <button type="button" class="ghost-btn btn-sm danger-text" data-act="del">🗑</button>
          </div>
        `;
        const chatBtn = tile.querySelector('[data-act="chat"]');
        if (chatBtn) chatBtn.onclick = () => B().openDirectChat(c.linked_account_id);
        const mailBtn = tile.querySelector('[data-act="mail"]');
        if (mailBtn) mailBtn.onclick = () => B().activateRailMode('email', { composeTo: c.email, composeName: c.display_name });
        tile.querySelector('[data-act="edit"]').onclick = () => openContactEditorModal(c);
        tile.querySelector('[data-act="del"]').onclick = async () => {
          if (!confirm(`Kontakt „${c.display_name}“ löschen?`)) return;
          try {
            await B().api(`/api/addressbook/contacts/${c.id}`, { method: 'DELETE' });
            await loadAddressBook(true);
            renderAddressBookSidebar();
            renderAddressBookStage();
            B().toast('Kontakt gelöscht.');
          } catch (err) { B().toast(err.message, true); }
        };
        return tile;
      }));
    }
  }

  async function triggerCardDavSync() {
    if (abState.syncing) return;
    abState.syncing = true;
    renderAddressBookStage();
    try {
      const res = await B().api('/api/addressbook/sync', { method: 'POST' });
      const st = res.stats || {};
      B().toast(`CardDAV synchronisiert (↓ ${st.pulled || 0} geladen, ↑ ${st.pushed || 0} gesendet).`);
      await loadAddressBook(true);
    } catch (err) {
      B().toast(err.message, true);
    } finally {
      abState.syncing = false;
      renderAddressBookSidebar();
      renderAddressBookStage();
    }
  }

  function openContactEditorModal(contact = null) {
    const esc = B().esc;
    B().openModal(contact ? 'Kontakt bearbeiten' : 'Neuer Adressbuch-Kontakt', body => {
      body.innerHTML = `
        <form id="abContactForm" class="stack-form">
          <label><span>Anzeigename *</span>
            <input type="text" name="display_name" required maxlength="160" value="${esc(contact?.display_name || '')}" placeholder="Max Mustermann">
          </label>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <label><span>Vorname</span>
              <input type="text" name="given_name" maxlength="80" value="${esc(contact?.given_name || '')}">
            </label>
            <label><span>Nachname</span>
              <input type="text" name="family_name" maxlength="80" value="${esc(contact?.family_name || '')}">
            </label>
          </div>
          <label><span>Telefonnummer</span>
            <input type="text" name="phone" maxlength="60" value="${esc(contact?.phone || '')}" placeholder="+49 176 12345678">
          </label>
          <label><span>E-Mail-Adresse</span>
            <input type="email" name="email" maxlength="160" value="${esc(contact?.email || '')}" placeholder="admin@example.local">
          </label>
          <label><span>Firma / Projekt / Label</span>
            <input type="text" name="organization" maxlength="120" value="${esc(contact?.organization || '')}" placeholder="SAL Agency">
          </label>
          <label><span>Notizen</span>
            <textarea name="notes" rows="2" maxlength="600">${esc(contact?.notes || '')}</textarea>
          </label>
          <small class="muted">Hinweis: Stimmt Name, Telefonnummer oder E-Mail mit einem SAL Chat Nutzer überein, wird der Kontakt automatisch mit dessen Chat-Profil verknüpft.</small>
          <button type="submit" class="btn-primary">${contact ? '✓ Änderungen speichern' : '＋ Kontakt speichern'}</button>
        </form>
      `;
      body.querySelector('#abContactForm').onsubmit = async ev => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        const payload = {
          display_name: String(fd.get('display_name') || '').trim(),
          given_name: String(fd.get('given_name') || '').trim(),
          family_name: String(fd.get('family_name') || '').trim(),
          phone: String(fd.get('phone') || '').trim(),
          email: String(fd.get('email') || '').trim(),
          organization: String(fd.get('organization') || '').trim(),
          notes: String(fd.get('notes') || '').trim(),
        };
        try {
          if (contact) {
            await B().api(`/api/addressbook/contacts/${contact.id}`, { method: 'PATCH', body: payload });
          } else {
            await B().api('/api/addressbook/contacts', { method: 'POST', body: payload });
          }
          B().closeModal();
          await loadAddressBook(true);
          renderAddressBookSidebar();
          renderAddressBookStage();
          B().toast('Kontakt gespeichert.');
        } catch (err) { B().toast(err.message, true); }
      };
    });
  }

  // =========================================================================
  // 2. 3-PANE EMAIL INTEGRATION (Accounts/Folders -> Messages -> Preview/Compose)
  // =========================================================================
  function openCentralMail() {
    const dialog=document.createElement('dialog');
    dialog.style.cssText='width:min(900px,95vw);max-height:90vh;overflow:auto';
    dialog.innerHTML=`<h2>SAL Mail</h2><p>App-Zugriff aus dem SAL Backend verwenden.</p><input type="password" autocomplete="off" placeholder="Mail Access-Token"><button data-connect>Verbinden</button> <button data-close>Schließen</button><p data-status></p><select data-box></select><select data-folder></select><button data-load>Aktualisieren</button><button data-prev>Zurück</button><span data-page></span><button data-next>Weiter</button><div data-list></div><pre data-body style="white-space:pre-wrap"></pre><div data-files></div><form><input name="to" placeholder="An" required><input name="cc" placeholder="CC"><input name="bcc" placeholder="BCC"><input name="subject" placeholder="Betreff"><textarea name="body" placeholder="Nachricht"></textarea><input type="file" name="files" multiple><button>Senden</button></form>`;
    document.body.append(dialog); dialog.showModal();
    const $=s=>dialog.querySelector(s), status=$('[data-status]'), boxes=$('[data-box]'), folders=$('[data-folder]'), list=$('[data-list]'), form=$('form');
    let token='', grants=[], generation=0, page=1, total=0, detailGeneration=0; const profile=B().getMe()?.id;
    const close=()=>{token='';generation++;dialog.remove()}; $('[data-close]').onclick=close;dialog.addEventListener('cancel',close);
    async function call(op,params={},body=null,binary=false){
      if(!token || B().getMe()?.id!==profile || !dialog.isConnected) throw Error('Bitte neu verbinden');
      const me=B().getMe(); const res=await fetch('./api/sal-mail/'+op+'?'+new URLSearchParams(params),{method:body?'POST':'GET',credentials:'same-origin',headers:{'X-SAL-Mail-Token':token,'X-SAL-Profile-Context':`${me.owner_id}:${me.id}`},body});
      if(!res.ok) throw Error('SAL Mail: HTTP '+res.status); if(!dialog.isConnected || B().getMe()?.id!==profile) throw Error('Profil gewechselt'); return binary?res.blob():res.json();
    }
    const run=fn=>async()=>{try{status.textContent='Lade …';await fn();status.textContent='';}catch(e){status.textContent=e.message;}};
    function options(select,values){select.replaceChildren(...values.map(v=>new Option(v,v)));}
    async function load(){const g=++generation,address=boxes.value,folder=folders.value; list.replaceChildren();$('[data-body]').textContent='';$('[data-files]').replaceChildren();const r=await call('messages',{address,folder,page});if(g!==generation)return;total=r.total||0;$('[data-page]').textContent=` Seite ${page} / ${Math.max(1,Math.ceil(total/50))} `;$('[data-prev]').disabled=page<=1;$('[data-next]').disabled=page*50>=total;for(const m of r.messages||[]){const b=document.createElement('button');b.style.display='block';b.textContent=(m.seen?'':'● ')+(m.from||'')+' – '+m.subject;b.onclick=run(async()=>{const dg=++detailGeneration;const detail=await call('message',{address,folder,uid:m.uid,uidvalidity:r.uidvalidity});if(g!==generation||dg!==detailGeneration)return;$('[data-body]').textContent=detail.body||'';const files=$('[data-files]');files.replaceChildren();for(const a of detail.attachments||[]){const link=document.createElement('button');link.textContent=a.filename;link.onclick=run(async()=>{const blob=await call('attachment',{address,folder,uid:m.uid,uidvalidity:r.uidvalidity,attachment:a.index},null,true);const u=URL.createObjectURL(blob),el=document.createElement('a');el.href=u;el.download=a.filename;el.click();setTimeout(()=>URL.revokeObjectURL(u),1000)});files.append(link);}const reply=document.createElement('button');reply.textContent='Antwort verfassen';reply.onclick=()=>{form.elements.to.value=detail.from||'';form.elements.subject.value='Re: '+(detail.subject||'');};files.append(reply);});list.append(b);}}
    async function selectBox(){generation++;page=1;form.reset();const address=boxes.value;form.hidden=grants.find(x=>x.address===address)?.scope!=='write';const r=await call('folders',{address});if(address!==boxes.value)return;options(folders,r.folders||[]);if((r.folders||[]).includes('INBOX'))folders.value='INBOX';await load();}
    $('[data-connect]').onclick=run(async()=>{token=$('input[type=password]').value.trim();$('input[type=password]').value='';const r=await call('mailboxes');grants=r.mailboxes||[];options(boxes,grants.map(x=>x.address));if(grants.length)await selectBox();else throw Error('Keine freigegebenen Postfächer');});
    boxes.onchange=run(selectBox);folders.onchange=run(async()=>{page=1;await load()});$('[data-prev]').onclick=run(async()=>{if(page>1){page--;await load()}});$('[data-next]').onclick=run(async()=>{if(page*50<total){page++;await load()}});$('[data-load]').onclick=run(load);form.hidden=true;form.onsubmit=e=>{e.preventDefault();run(async()=>{const button=form.querySelector('button');button.disabled=true;try{const data=await call('send',{address:boxes.value},new FormData(form));if(data.refused)throw Error('Einige Empfänger wurden abgelehnt');form.reset();await load();}finally{button.disabled=false;}})();};
  }

  async function loadMailAccounts(force = false) {
    const me = B()?.getMe();
    if (!me) return;
    if (!force && mailState.loadedForId === me.id && mailState.accounts.length) return;
    if (mailState.loadedForId !== me.id) { Object.assign(mailState, {accounts: [], foldersByAcc: {}, expandedAcc: {}, activeAccId: null, activeFolder: 'INBOX', messages: [], selectedMsg: null, selectedUid: null, composing: false}); }
    try {
      const res = await B().api('/api/mail/accounts');
      if (B().getMe()?.id !== me.id) return;
      mailState.loadedForId = me.id;
      mailState.defaultHost = res.default_mail_host || 'example.local';
      mailState.accounts = res.accounts || [];
      if (mailState.accounts.length) {
        if (!mailState.accounts.some(a => a.id === mailState.activeAccId)) {
          mailState.activeAccId = mailState.accounts[0].id;
          mailState.activeFolder = 'INBOX';
        }
        mailState.accounts.forEach(a => {
          if (mailState.expandedAcc[a.id] === undefined) mailState.expandedAcc[a.id] = true;
        });
      } else {
        mailState.activeAccId = null;
        mailState.messages = [];
        mailState.selectedMsg = null;
      }
    } catch (err) {
      B().toast(err.message, true);
    }
  }

  async function ensureFoldersForAccount(accId) {
    if (!accId || mailState.foldersByAcc[accId]) return;
    try {
      const res = await B().api(`/api/mail/accounts/${accId}/folders`);
      mailState.foldersByAcc[accId] = res.folders?.length ? res.folders : [{ name: 'INBOX', label: 'Posteingang', icon: '📥', unread: 0 }];
    } catch (_) {
      mailState.foldersByAcc[accId] = [{ name: 'INBOX', label: 'Posteingang', icon: '📥', unread: 0 }];
    }
  }

  async function loadFolderMessages() {
    if (!mailState.activeAccId) return;
    mailState.loadingMsgs = true;
    renderEmailStage();
    try {
      const res = await B().api(
        `/api/mail/accounts/${mailState.activeAccId}/messages?folder=${encodeURIComponent(mailState.activeFolder)}&limit=50`
      );
      mailState.messages = res.messages || [];
    } catch (err) {
      mailState.messages = [];
      B().toast(err.message, true);
    } finally {
      mailState.loadingMsgs = false;
      renderEmailStage();
    }
  }

  async function openEmailStage(opts = {}) {
    const stage = el('emailStage');
    if (!stage) return;
    el("emptyState").hidden = true;
    el("conversationView").hidden = true;
    stage.hidden = false;
    stage.classList.remove("has-mail-open");
    const ws = el('appWorkspace');
    if (ws) {
      ws.classList.add('is-chat-open', 'is-overview-stage');
    }
    stage.innerHTML = `<div class="muted" style="padding:24px">Postfächer werden geladen …</div>`;
    renderEmailSidebar();
    await loadMailAccounts(true);
    if (stage.hidden) return;

    if (opts.composeTo) {
      mailState.composing = true;
      mailState.selectedMsg = null;
      mailState.selectedUid = null;
      mailState.composeDraft = {
        to: opts.composeName ? `${opts.composeName} <${opts.composeTo}>` : opts.composeTo,
        cc: '',
        subject: opts.subject || '',
        body: '',
        in_reply_to: '',
      };
      stage.classList.add('has-mail-open');
      if (ws) ws.classList.remove('is-overview-stage');
    }

    if (mailState.activeAccId) {
      await ensureFoldersForAccount(mailState.activeAccId);
      renderEmailSidebar();
      await loadFolderMessages();
    } else {
      renderEmailSidebar();
      renderEmailStage();
    }
  }

  function renderEmailSidebar() {
    if (el('emailStage').hidden) return;
    el('sidebarHeading').textContent = 'E-Mail';
    el('activeSpaceBar').hidden = true;
    el('sidebarFilterPills').hidden = true;
    el('statusStrip').hidden = true;
    el('totalUnreadBadge').hidden = true;

    const listEl = el('chatList');
    const esc = B().esc;

    const topActions = document.createElement('div');
    topActions.style.cssText = 'display:flex;gap:6px;padding:4px 4px 10px;';
    topActions.innerHTML = `
      <button type="button" class="btn-primary btn-sm" id="mailSbComposeBtn" style="flex:1;" ${!mailState.accounts.length ? 'disabled' : ''}>✉️ Schreiben</button>
      <button type="button" class="btn-secondary btn-sm" id="mailSbAddAccBtn">＋ Konto</button>
    `;
    topActions.querySelector('#mailSbComposeBtn').onclick = () => {
      mailState.composing = true;
      mailState.selectedMsg = null;
      mailState.selectedUid = null;
      mailState.composeDraft = { to: '', cc: '', subject: '', body: '', in_reply_to: '' };
      el('emailStage')?.classList.add('has-mail-open');
      el('appWorkspace')?.classList.add('is-chat-open');
      el('appWorkspace')?.classList.remove('is-overview-stage');
      renderEmailStage();
    };
    topActions.querySelector('#mailSbAddAccBtn').onclick = () => openAddMailAccountModal();
    const central = document.createElement("button"); central.className="btn-secondary btn-sm"; central.textContent="SAL Mail"; central.onclick=()=>openCentralMail(); topActions.append(central);

    if (!mailState.accounts.length) {
      const empty = document.createElement('div');
      empty.className = 'muted';
      empty.style.cssText = 'padding:20px 12px;text-align:center;';
      empty.innerHTML = `Noch kein E-Mail-Konto verbunden.<br><small>Klicke oben auf <strong>＋ Konto</strong> (z. B. SAL Mail oder IMAP).</small>`;
      listEl.replaceChildren(topActions, empty);
      return;
    }

    const tree = document.createElement('div');
    tree.className = 'mail-tree';

    mailState.accounts.forEach(acc => {
      const expanded = Boolean(mailState.expandedAcc[acc.id]);
      const grp = document.createElement('div');
      grp.className = 'mail-acc-group';

      const head = document.createElement('div');
      head.style.cssText = 'display:flex;align-items:center;';
      head.innerHTML = `
        <button type="button" class="mail-acc-head" style="flex:1;" title="${esc(acc.email_address)}">
          <span class="mail-acc-title">
            <span>${expanded ? '▾' : '▸'}</span>
            <span>📧 ${esc(acc.label || acc.email_address)}</span>
          </span>
        </button>
        <button type="button" class="icon-btn icon-btn-xs danger-text" title="Postfach entfernen" style="margin-right:6px;">🗑</button>
      `;

      const [toggleBtn, delBtn] = head.querySelectorAll('button');
      toggleBtn.onclick = async () => {
        mailState.expandedAcc[acc.id] = !expanded;
        if (mailState.expandedAcc[acc.id]) {
          await ensureFoldersForAccount(acc.id);
        }
        renderEmailSidebar();
      };
      delBtn.onclick = async e => {
        e.stopPropagation();
        if (!confirm(`E-Mail-Konto „${acc.email_address}“ wirklich trennen?`)) return;
        try {
          await B().api(`/api/mail/accounts/${acc.id}`, { method: 'DELETE' });
          delete mailState.foldersByAcc[acc.id];
          await loadMailAccounts(true);
          if (mailState.activeAccId) {
            await ensureFoldersForAccount(mailState.activeAccId);
            await loadFolderMessages();
          }
          renderEmailSidebar();
          renderEmailStage();
          B().toast('E-Mail-Konto entfernt.');
        } catch (err) { B().toast(err.message, true); }
      };
      grp.append(head);

      if (expanded) {
        const folders = mailState.foldersByAcc[acc.id] || [{ name: 'INBOX', label: 'Posteingang', icon: '📥', unread: 0 }];
        const fWrap = document.createElement('div');
        fWrap.className = 'mail-folder-list';
        folders.forEach(f => {
          const isAct = mailState.activeAccId === acc.id && mailState.activeFolder === f.name;
          const fb = document.createElement('button');
          fb.type = 'button';
          fb.className = 'mail-folder-btn' + (isAct ? ' is-active' : '');
          fb.innerHTML = `
            <span>${esc(prettyFolderName(f.name, f))}</span>
            ${f.unread > 0 ? `<span class="badge-count">${f.unread}</span>` : ''}
          `;
          fb.onclick = async () => {
            mailState.activeAccId = acc.id;
            mailState.activeFolder = f.name;
            mailState.selectedUid = null;
            mailState.selectedMsg = null;
            mailState.composing = false;
            el('emailStage')?.classList.remove('has-mail-open');
            el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
            renderEmailSidebar();
            await loadFolderMessages();
          };
          fWrap.append(fb);
        });
        grp.append(fWrap);
        if (!mailState.foldersByAcc[acc.id]) {
          ensureFoldersForAccount(acc.id).then(() => renderEmailSidebar());
        }
      }
      tree.append(grp);
    });

    listEl.replaceChildren(topActions, tree);
  }

  function renderEmailStage() {
    const stage = el('emailStage');
    if (!stage || stage.hidden) return;
    el('emptyState').hidden = true;
    el('conversationView').hidden = true;
    const esc = B().esc;

    if (!mailState.accounts.length) {
      el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
      stage.innerHTML = `
        <div style="grid-column:1 / -1;display:grid;place-items:center;padding:24px 16px;">
          <div class="empty-card">
            <div class="empty-icon">✉️</div>
            <h2>E-Mail in SAL Chat</h2>
            <p class="muted">Verbinde dein SAL Mail Postfach (<code>${esc(mailState.defaultHost)}</code>) oder jedes beliebige IMAP/SMTP-Konto. Für <code>@example.local</code>-Adressen werden die Serverdaten automatisch vorausgefüllt.</p>
            <div class="empty-actions">
              <button type="button" class="btn-primary" id="mailEmptyConnectBtn">＋ E-Mail-Konto verbinden</button>
              <button type="button" class="btn-secondary" id="mailEmptyCentralBtn">🔐 SAL Mail (Token)</button>
            </div>
          </div>
        </div>
      `;
      stage.querySelector('#mailEmptyConnectBtn').onclick = () => openAddMailAccountModal();
      stage.querySelector('#mailEmptyCentralBtn').onclick = () => openCentralMail();
      return;
    }

    const activeFolders = mailState.foldersByAcc[mailState.activeAccId] || [{ name: 'INBOX', label: 'Posteingang', icon: '📥', unread: 0 }];
    const activeFolderObj = activeFolders.find(x => x.name === mailState.activeFolder) || null;

    stage.innerHTML = `
      <!-- Column 2: Message List -->
      <div class="email-list-pane">
        <div class="email-list-head">
          <div class="email-mobile-bar">
            <select id="mailMobileAccSelect" aria-label="E-Mail-Konto wechseln">
              ${mailState.accounts.map(a => `<option value="${a.id}" ${a.id === mailState.activeAccId ? 'selected' : ''}>📧 ${esc(a.label || a.email_address)}</option>`).join('')}
            </select>
            <button type="button" class="btn-secondary btn-sm" id="mailMobileAccBtn" title="Postfächer verwalten">⚙</button>
            <button type="button" class="btn-secondary btn-sm" id="mailMobileSalBtn" title="SAL Mail Token-Zugriff">SAL</button>
          </div>
          <div class="email-mobile-folders" id="mailMobileFolders" role="tablist" aria-label="Ordner">
            ${activeFolders.map(f => `
              <button type="button" class="pill ${f.name === mailState.activeFolder ? 'is-active' : ''}" data-mfolder="${esc(f.name)}">
                ${esc(prettyFolderName(f.name, f))}${f.unread > 0 ? ` (${f.unread})` : ''}
              </button>
            `).join('')}
          </div>
          <div class="email-list-head-top">
            <h3>${esc(prettyFolderName(mailState.activeFolder, activeFolderObj))}</h3>
            <div style="display:flex;gap:6px;">
              <button type="button" class="icon-btn icon-btn-sm" id="mailRefreshBtn" title="Postfach aktualisieren">🔄</button>
              <button type="button" class="btn-primary btn-sm" id="mailNewBtn">✉️ Neu</button>
            </div>
          </div>
          <input type="search" id="mailListSearch" placeholder="Betreff oder Absender filtern …" value="${esc(mailState.filterText)}">
        </div>
        <div class="email-items-scroll" id="mailItemsScroll">
          ${mailState.loadingMsgs
            ? `<div class="muted" style="padding:24px;text-align:center;">⏳ Lade Nachrichten …</div>`
            : ''}
        </div>
      </div>

      <!-- Column 3: Message Preview OR Composer -->
      <div class="email-detail-pane" id="mailDetailPane"></div>
    `;

    const mobAccSel = stage.querySelector('#mailMobileAccSelect');
    if (mobAccSel) {
      mobAccSel.onchange = async () => {
        mailState.activeAccId = Number(mobAccSel.value);
        mailState.activeFolder = 'INBOX';
        mailState.selectedUid = null;
        mailState.selectedMsg = null;
        mailState.composing = false;
        stage.classList.remove('has-mail-open');
        el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
        await ensureFoldersForAccount(mailState.activeAccId);
        renderEmailSidebar();
        await loadFolderMessages();
      };
    }
    const mobAccBtn = stage.querySelector('#mailMobileAccBtn');
    if (mobAccBtn) mobAccBtn.onclick = () => openAddMailAccountModal();
    const mobSalBtn = stage.querySelector('#mailMobileSalBtn');
    if (mobSalBtn) mobSalBtn.onclick = () => openCentralMail();
    stage.querySelectorAll('[data-mfolder]').forEach(btn => {
      btn.onclick = async () => {
        mailState.activeFolder = btn.dataset.mfolder;
        mailState.selectedUid = null;
        mailState.selectedMsg = null;
        mailState.composing = false;
        stage.classList.remove('has-mail-open');
        el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
        renderEmailSidebar();
        await loadFolderMessages();
      };
    });

    stage.querySelector('#mailRefreshBtn').onclick = () => loadFolderMessages();
    stage.querySelector('#mailNewBtn').onclick = () => {
      mailState.composing = true;
      mailState.selectedMsg = null;
      mailState.selectedUid = null;
      mailState.composeDraft = { to: '', cc: '', subject: '', body: '', in_reply_to: '' };
      stage.classList.add('has-mail-open');
      el('appWorkspace')?.classList.add('is-chat-open');
      el('appWorkspace')?.classList.remove('is-overview-stage');
      renderEmailDetailPane();
    };
    const sInp = stage.querySelector('#mailListSearch');
    sInp.oninput = () => {
      mailState.filterText = sInp.value;
      renderEmailMessageRows();
    };

    renderEmailMessageRows();
    renderEmailDetailPane();
  }

  function renderEmailMessageRows() {
    const wrap = el('mailItemsScroll');
    if (!wrap || mailState.loadingMsgs) return;
    const esc = B().esc;
    const q = (mailState.filterText || B().getSearchQuery() || '').toLowerCase();
    const msgs = mailState.messages.filter(m => {
      if (!q) return true;
      return `${m.subject || ''} ${m.from_name || ''} ${m.from_addr || ''} ${m.date || ''}`.toLowerCase().includes(q);
    });
    if (!msgs.length) {
      wrap.innerHTML = `<div class="muted" style="padding:24px;text-align:center;">Keine E-Mails in diesem Ordner.</div>`;
      return;
    }
    wrap.replaceChildren(...msgs.map(m => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'email-msg-row'
        + (String(mailState.selectedUid) === String(m.uid) && !mailState.composing ? ' is-active' : '')
        + (!m.seen ? ' is-unread' : '');
      const shortDate = m.date ? m.date.replace(/:\d\d\s+[+-]\d{4}.*$/, '').slice(0, 22) : '';
      const fromLabel = m.from_name || m.from_addr || 'Unbekannt';
      btn.innerHTML = `
        <div class="email-msg-top">
          <span class="email-msg-from">${!m.seen ? '🔵 ' : ''}${esc(fromLabel)}</span>
          <span class="email-msg-date">${esc(shortDate)}</span>
        </div>
        <div class="email-msg-subj">${esc(m.subject || '(Kein Betreff)')}</div>
      `;
      btn.onclick = () => openMailMessage(m.uid);
      return btn;
    }));
  }

  async function openMailMessage(uid) {
    if (!mailState.activeAccId) return;
    mailState.composing = false;
    mailState.selectedUid = uid;
    mailState.selectedMsg = { loading: true };
    el('emailStage')?.classList.add('has-mail-open');
    el('appWorkspace')?.classList.add('is-chat-open');
    el('appWorkspace')?.classList.remove('is-overview-stage');
    renderEmailMessageRows();
    renderEmailDetailPane();
    try {
      const msg = await B().api(
        `/api/mail/accounts/${mailState.activeAccId}/messages/${encodeURIComponent(uid)}?folder=${encodeURIComponent(mailState.activeFolder)}`
      );
      mailState.selectedMsg = msg;
      const item = mailState.messages.find(x => String(x.uid) === String(uid));
      if (item) item.seen = true;
    } catch (err) {
      mailState.selectedMsg = null;
      B().toast(err.message, true);
    }
    renderEmailMessageRows();
    renderEmailDetailPane();
  }

  function renderEmailDetailPane() {
    const pane = el('mailDetailPane');
    if (!pane) return;
    const esc = B().esc;

    if (mailState.composing) {
      const suggestions = new Map();
      abState.contacts.forEach(c => {
        if (c.email) suggestions.set(c.email, c.display_name ? `${c.display_name} <${c.email}>` : c.email);
      });
      (B().getContacts() || []).forEach(u => {
        if (u.contact_email && !suggestions.has(u.contact_email)) {
          suggestions.set(u.contact_email, `${u.name} <${u.contact_email}>`);
        }
      });

      const d = mailState.composeDraft;
      pane.innerHTML = `
        <form id="mailComposeForm" class="email-compose-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <button type="button" class="ghost-btn btn-sm" id="mailComposeCancelBtn">← Postfach</button>
            <h3 style="margin:0;flex:1;">✉️ Neue E-Mail</h3>
          </div>
          <label><small class="muted">Absender-Konto</small>
            <select id="mailComposeAccSelect">
              ${mailState.accounts.map(a => `<option value="${a.id}" ${a.id === mailState.activeAccId ? 'selected' : ''}>${esc(a.label || a.email_address)} (${esc(a.email_address)})</option>`).join('')}
            </select>
          </label>
          <label><small class="muted">An (Empfänger — Vorschläge aus deinem Adressbuch)</small>
            <input type="text" name="to" list="mailAddressBookDatalist" required placeholder="name@domain.de" value="${esc(d.to || '')}">
          </label>
          <datalist id="mailAddressBookDatalist">
            ${[...suggestions.values()].map(v => `<option value="${esc(v)}"></option>`).join('')}
          </datalist>
          <label><small class="muted">Cc (optional)</small>
            <input type="text" name="cc" list="mailAddressBookDatalist" placeholder="kopie@domain.de" value="${esc(d.cc || '')}">
          </label>
          <label><small class="muted">Betreff</small>
            <input type="text" name="subject" required maxlength="300" placeholder="Betreff eingeben …" value="${esc(d.subject || '')}">
          </label>
          <label><small class="muted">Nachricht</small>
            <textarea name="body" rows="11" placeholder="Deine E-Mail-Nachricht …">${esc(d.body || '')}</textarea>
          </label>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="submit" class="btn-primary" id="mailSendSubmitBtn">📨 E-Mail senden</button>
          </div>
        </form>
      `;

      window.SALContactLinks?.recipients(pane.querySelector('#mailComposeForm'));
      pane.querySelector('#mailComposeCancelBtn').onclick = () => {
        mailState.composing = false;
        el('emailStage')?.classList.remove('has-mail-open');
        el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
        renderEmailDetailPane();
      };

      pane.querySelector('#mailComposeForm').onsubmit = async ev => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        const accId = Number(pane.querySelector('#mailComposeAccSelect').value || mailState.activeAccId);
        const btn = pane.querySelector('#mailSendSubmitBtn');
        btn.disabled = true;
        btn.textContent = '⏳ Sende …';
        try {
          await B().api(`/api/mail/accounts/${accId}/send`, {
            method: 'POST',
            body: {
              to: String(fd.get('to') || '').trim(),
              cc: String(fd.get('cc') || '').trim(),
              subject: String(fd.get('subject') || '').trim(),
              body: String(fd.get('body') || ''),
              in_reply_to: d.in_reply_to || '',
            },
          });
          B().toast('E-Mail erfolgreich gesendet.');
          mailState.composing = false;
          mailState.composeDraft = { to: '', cc: '', subject: '', body: '', in_reply_to: '' };
          el('emailStage')?.classList.remove('has-mail-open');
          el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
          renderEmailDetailPane();
        } catch (err) {
          B().toast(err.message, true);
          btn.disabled = false;
          btn.textContent = '📨 E-Mail senden';
        }
      };
      return;
    }

    if (!mailState.selectedMsg) {
      pane.innerHTML = `
        <div class="muted" style="margin:auto;text-align:center;padding:40px 16px;">
          <div style="font-size:36px;margin-bottom:8px;">📬</div>
          Wähle eine Nachricht aus der Liste, um sie hier zu lesen,<br>oder klicke auf <strong>✉️ Schreiben</strong>.
        </div>
      `;
      return;
    }

    if (mailState.selectedMsg.loading) {
      pane.innerHTML = `<div class="muted" style="margin:auto;text-align:center;">⏳ Lade E-Mail-Inhalt …</div>`;
      return;
    }

    const m = mailState.selectedMsg;
    const fromFull = m.from_name && m.from_addr && m.from_name !== m.from_addr
      ? `${m.from_name} <${m.from_addr}>`
      : (m.from_addr || m.from_name || '');

    pane.innerHTML = `
      <div class="email-reader-card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <button type="button" class="ghost-btn btn-sm" id="mailMobileBackBtn">← Postfach</button>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-left:auto;">
            <button type="button" class="btn-primary btn-sm" id="mailReplyBtn">↩ Antworten</button>
            <button type="button" class="btn-secondary btn-sm" id="mailForwardBtn">↪ Weiterleiten</button>
            <button type="button" class="ghost-btn btn-sm danger-text" id="mailDeleteBtn">🗑 Löschen</button>
          </div>
        </div>
        <div class="email-reader-head">
          <h2>${esc(m.subject || '(Kein Betreff)')}</h2>
          <div class="email-meta-line">
            <span><strong>Von:</strong> ${esc(fromFull)}</span>
            <span>${esc(m.date || '')}</span>
          </div>
          <div class="email-meta-line">
            <span><strong>An:</strong> ${esc(m.to || '')}</span>
            ${m.cc ? `<span><strong>Cc:</strong> ${esc(m.cc)}</span>` : ''}
          </div>
          ${(m.attachments && m.attachments.length) ? `
            <div style="display:flex;gap:6px;flex-wrap:wrap;padding-top:4px;">
              ${m.attachments.map(a => `<span class="badge-pill">📎 ${esc(a.filename)} (${Math.max(1, Math.round((a.size || 0) / 1024))} KB)</span>`).join('')}
            </div>
          ` : ''}
        </div>
        <div id="mailReaderBodyWrap"></div>
      </div>
    `;

    pane.querySelector('#mailMobileBackBtn').onclick = () => {
      el('emailStage')?.classList.remove('has-mail-open');
      el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
    };

    pane.querySelector('#mailReplyBtn').onclick = () => {
      const subj = m.subject?.toLowerCase().startsWith('re:') ? m.subject : `Re: ${m.subject || ''}`;
      const quoted = `\n\n--- Ursprüngliche Nachricht von ${fromFull} (${m.date || ''}) ---\n${m.text || ''}`;
      mailState.composing = true;
      mailState.composeDraft = { to: m.from_addr || fromFull, cc: '', subject: subj, body: quoted, in_reply_to: m.message_id || '' };
      renderEmailDetailPane();
    };

    pane.querySelector('#mailForwardBtn').onclick = () => {
      const subj = m.subject?.toLowerCase().startsWith('fwd:') ? m.subject : `Fwd: ${m.subject || ''}`;
      const quoted = `\n\n--- Weitergeleitete Nachricht ---\nVon: ${fromFull}\nDatum: ${m.date || ''}\nBetreff: ${m.subject || ''}\n\n${m.text || ''}`;
      mailState.composing = true;
      mailState.composeDraft = { to: '', cc: '', subject: subj, body: quoted, in_reply_to: '' };
      renderEmailDetailPane();
    };

    pane.querySelector('#mailDeleteBtn').onclick = async () => {
      if (!confirm('Diese E-Mail wirklich löschen?')) return;
      try {
        await B().api(
          `/api/mail/accounts/${mailState.activeAccId}/messages/${encodeURIComponent(m.uid)}?folder=${encodeURIComponent(mailState.activeFolder)}`,
          { method: 'DELETE' }
        );
        mailState.messages = mailState.messages.filter(x => String(x.uid) !== String(m.uid));
        mailState.selectedMsg = null;
        mailState.selectedUid = null;
        el('emailStage')?.classList.remove('has-mail-open');
        el('appWorkspace')?.classList.add('is-chat-open', 'is-overview-stage');
        renderEmailMessageRows();
        renderEmailDetailPane();
        B().toast('E-Mail gelöscht.');
      } catch (err) { B().toast(err.message, true); }
    };

    const bodyWrap = pane.querySelector('#mailReaderBodyWrap');
    if (m.html) {
      const iframe = document.createElement('iframe');
      iframe.className = 'email-html-frame';
      iframe.setAttribute('sandbox', 'allow-popups allow-popups-to-escape-sandbox');
      iframe.srcdoc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"><style>body{font-family:system-ui,-apple-system,sans-serif;font-size:14px;line-height:1.5;color:#111827;margin:14px;overflow-wrap:anywhere;}img{max-width:100%;height:auto;}</style></head><body>${m.html}</body></html>`;
      bodyWrap.append(iframe);
    } else {
      const pre = document.createElement('div');
      pre.className = 'email-plain-body';
      pre.textContent = m.text || '(Kein Textinhalt)';
      bodyWrap.append(pre);
    }
  }

  function openAddMailAccountModal() { window.SALMailSettings.open(); }
  async function refreshMailAccounts() {
    mailState.foldersByAcc = {};
    mailState.selectedMsg = null; mailState.selectedUid = null; mailState.messages = [];
    mailState.composing = false;
    if (!el('emailStage').hidden) await openEmailStage();
  }

  window.SALFeatures = {
    openAddressBookStage,
    renderAddressBookSidebar,
    openEmailStage,
    refreshMailAccounts,
    renderEmailSidebar,
  };
})();
