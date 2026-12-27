/* SAL Passwortmanager – Popup Script */
(() => {
  const api = typeof browser !== 'undefined' ? browser : chrome;

  const statusBar = document.getElementById('status-bar');
  const currentHostEl = document.getElementById('current-host');
  const currentListEl = document.getElementById('current-list');
  const vaultListEl = document.getElementById('vault-list');
  const vaultSearchEl = document.getElementById('vault-search');
  const vaultFolderEl = document.getElementById('vault-folder');
  const quickForm = document.getElementById('quick-add-form');

  let activeTab = null;
  let config = { serverUrl: '', token: '', inlineIcon: true, savePrompt: true };
  let allItems = [];
  let allFolders = [];

  function showStatus(text, isOk = false) {
    if (!text) {
      statusBar.hidden = true;
      return;
    }
    statusBar.textContent = text;
    statusBar.className = 'status-bar' + (isOk ? ' ok' : '');
    statusBar.hidden = false;
  }

  async function copyText(text, btn) {
    if (!text) return;
    await navigator.clipboard.writeText(text);
    if (btn) {
      const prev = btn.textContent;
      btn.textContent = 'Kopiert ✓';
      setTimeout(() => { btn.textContent = prev; }, 1100);
    }
  }

  function generatePassword(len = 20, upper = true, lower = true, num = true, sym = true) {
    const sets = [];
    if (upper) sets.push('ABCDEFGHJKLMNPQRSTUVWXYZ');
    if (lower) sets.push('abcdefghijkmnopqrstuvwxyz');
    if (num) sets.push('23456789');
    if (sym) sets.push('!@#$%&*+=?_-');
    if (!sets.length) return '';
    const all = sets.join('');
    const out = sets.map((s) => s[crypto.getRandomValues(new Uint32Array(1))[0] % s.length]);
    while (out.length < len) {
      out.push(all[crypto.getRandomValues(new Uint32Array(1))[0] % all.length]);
    }
    for (let i = out.length - 1; i > 0; i--) {
      const j = crypto.getRandomValues(new Uint32Array(1))[0] % (i + 1);
      [out[i], out[j]] = [out[j], out[i]];
    }
    return out.join('');
  }

  // RFC 6238 TOTP via WebCrypto
  function base32ToBytes(b32) {
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
    const clean = (b32 || '').toUpperCase().replace(/[^A-Z2-7]/g, '');
    let bits = 0, val = 0;
    const out = [];
    for (const ch of clean) {
      val = (val << 5) | alphabet.indexOf(ch);
      bits += 5;
      if (bits >= 8) {
        out.push((val >>> (bits - 8)) & 255);
        bits -= 8;
      }
    }
    return new Uint8Array(out);
  }

  async function computeTotp(secret) {
    const bytes = base32ToBytes(secret);
    if (!bytes.length || !crypto.subtle) return '------';
    const counter = Math.floor(Date.now() / 1000 / 30);
    const buf = new ArrayBuffer(8);
    new DataView(buf).setUint32(4, counter, false);
    const key = await crypto.subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-1' }, false, ['sign']);
    const sig = new Uint8Array(await crypto.subtle.sign('HMAC', key, buf));
    const off = sig[sig.length - 1] & 0x0f;
    const code = (((sig[off] & 0x7f) << 24) | (sig[off + 1] << 16) | (sig[off + 2] << 8) | sig[off + 3]) % 1000000;
    return String(code).padStart(6, '0');
  }

  function renderItemCard(item, allowFill = true) {
    const card = document.createElement('div');
    card.className = 'card';

    const head = document.createElement('div');
    head.className = 'item-head';

    const avatar = document.createElement('div');
    avatar.className = 'avatar';
    avatar.textContent = (item.name || '?')[0].toUpperCase();

    const meta = document.createElement('div');
    meta.className = 'item-meta';
    const nameEl = document.createElement('div');
    nameEl.className = 'item-name';
    nameEl.textContent = (item.favorite ? '★ ' : '') + (item.name || 'Account') + (item.passkey_count ? ' · 🔑 Passkey' : '');
    const subEl = document.createElement('div');
    subEl.className = 'item-sub';
    subEl.textContent = [item.username, item.host].filter(Boolean).join(' · ') || item.folder_name || '';
    meta.append(nameEl, subEl);
    head.append(avatar, meta);

    const actions = document.createElement('div');
    actions.className = 'item-actions';

    if (allowFill) {
      const fillBtn = document.createElement('button');
      fillBtn.type = 'button';
      fillBtn.className = 'primary-sm';
      fillBtn.textContent = 'Ausfüllen';
      fillBtn.onclick = async () => {
        const res = await api.runtime.sendMessage({
          type: 'FILL_ACTIVE_TAB',
          username: item.username || '',
          password: item.password || '',
          name: item.name || '',
        });
        if (res?.ok) {
          window.close();
        } else {
          showStatus(res?.error || 'Auf dieser Seite wurde kein Login-Feld gefunden.');
        }
      };
      actions.appendChild(fillBtn);
    }

    if (item.username) {
      const userBtn = document.createElement('button');
      userBtn.type = 'button';
      userBtn.textContent = 'Benutzer';
      userBtn.onclick = () => copyText(item.username, userBtn);
      actions.appendChild(userBtn);
    }

    const pwBtn = document.createElement('button');
    pwBtn.type = 'button';
    pwBtn.textContent = 'Passwort';
    pwBtn.onclick = () => copyText(item.password, pwBtn);
    actions.appendChild(pwBtn);

    card.append(head, actions);

    if (item.totp_secret) {
      const totpRow = document.createElement('div');
      totpRow.className = 'totp-row';
      const codeEl = document.createElement('span');
      codeEl.className = 'totp-val';
      codeEl.dataset.totpSecret = item.totp_secret;
      codeEl.textContent = '------';
      const remEl = document.createElement('span');
      remEl.className = 'totp-rem';
      remEl.dataset.totpRem = '1';
      remEl.textContent = '30s';
      const copyTotp = document.createElement('button');
      copyTotp.type = 'button';
      copyTotp.textContent = '2FA kopieren';
      copyTotp.onclick = async () => {
        const code = await computeTotp(item.totp_secret);
        copyText(code, copyTotp);
      };
      totpRow.append(codeEl, remEl, copyTotp);
      card.appendChild(totpRow);
    }

    return card;
  }

  async function refreshTotpDisplay() {
    const rem = 30 - (Math.floor(Date.now() / 1000) % 30);
    document.querySelectorAll('[data-totp-rem]').forEach((el) => { el.textContent = rem + 's'; });
    const nodes = [...document.querySelectorAll('[data-totp-secret]')];
    for (const node of nodes) {
      const code = await computeTotp(node.dataset.totpSecret);
      node.textContent = code.slice(0, 3) + ' ' + code.slice(3);
    }
  }

  function renderCurrentList(items) {
    currentListEl.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      empty.textContent = 'Keine gespeicherten Passwörter für diese Webseite.';
      currentListEl.appendChild(empty);
      return;
    }
    for (const item of items) {
      currentListEl.appendChild(renderItemCard(item, true));
    }
    refreshTotpDisplay();
  }

  function renderVaultList() {
    const q = vaultSearchEl.value.trim().toLowerCase();
    const fid = vaultFolderEl.value;
    const filtered = allItems.filter((item) => {
      if (fid && String(item.folder_id || '') !== fid) return false;
      if (!q) return true;
      const hay = [item.name, item.username, item.uri, item.notes, item.folder_name].join(' ').toLowerCase();
      return hay.includes(q);
    });
    vaultListEl.replaceChildren();
    if (!filtered.length) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      empty.textContent = 'Keine Einträge gefunden.';
      vaultListEl.appendChild(empty);
      return;
    }
    for (const item of filtered) {
      vaultListEl.appendChild(renderItemCard(item, true));
    }
    refreshTotpDisplay();
  }

  async function loadCurrentSite() {
    const [tab] = await api.tabs.query({ active: true, currentWindow: true });
    activeTab = tab || null;
    let hostText = 'Keine Webseite';
    if (tab?.url && /^https?:\/\//i.test(tab.url)) {
      try { hostText = new URL(tab.url).hostname; } catch {}
    }
    currentHostEl.textContent = hostText;

    if (!config.serverUrl) {
      showStatus('Bitte in den Einstellungen (⚙) deine SAL-Server-Adresse eintragen.');
      renderCurrentList([]);
      return;
    }

    const resp = await api.runtime.sendMessage({ type: 'GET_ITEMS_FOR_URL', url: tab?.url || '' });
    if (!resp?.ok) {
      showStatus(resp?.error || 'Verbindung fehlgeschlagen.');
      renderCurrentList([]);
      return;
    }
    showStatus('');
    renderCurrentList(resp.items || []);
  }

  async function loadAllVault() {
    if (!config.serverUrl) return;
    const resp = await api.runtime.sendMessage({ type: 'GET_ALL_ITEMS' });
    if (!resp?.ok) {
      showStatus(resp?.error || 'Tresor konnte nicht geladen werden.');
      return;
    }
    allItems = resp.items || [];
    allFolders = resp.folders || [];
    const prev = vaultFolderEl.value;
    vaultFolderEl.replaceChildren(new Option('Alle Ordner', ''));
    for (const f of allFolders) {
      vaultFolderEl.appendChild(new Option(f.name, String(f.id)));
    }
    vaultFolderEl.value = prev;
    renderVaultList();
  }

  // Tab switching
  document.querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
      document.querySelectorAll('.panel').forEach((p) => p.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById('tab-' + btn.dataset.tab).classList.add('active');
      if (btn.dataset.tab === 'vault' && !allItems.length) {
        loadAllVault();
      }
    });
  });

  // Quick Add Login
  document.getElementById('toggle-add-btn').onclick = () => {
    quickForm.hidden = !quickForm.hidden;
    if (!quickForm.hidden && activeTab) {
      let host = '';
      try { host = new URL(activeTab.url).hostname; } catch {}
      quickForm.elements.name.value = (activeTab.title || host || '').slice(0, 100);
      quickForm.elements.uri.value = /^https?:\/\//i.test(activeTab.url || '') ? activeTab.url : '';
      quickForm.elements.username.focus();
    }
  };
  document.getElementById('quick-cancel').onclick = () => { quickForm.hidden = true; };
  document.getElementById('quick-gen').onclick = () => {
    const pw = generatePassword(20, true, true, true, true);
    const input = document.getElementById('quick-pw');
    input.value = pw;
    input.type = 'text';
  };
  quickForm.onsubmit = async (ev) => {
    ev.preventDefault();
    const payload = {
      name: quickForm.elements.name.value.trim(),
      username: quickForm.elements.username.value.trim(),
      password: quickForm.elements.password.value,
      uri: quickForm.elements.uri.value.trim(),
    };
    const resp = await api.runtime.sendMessage({ type: 'CREATE_ITEM', payload });
    if (!resp?.ok) {
      showStatus(resp?.error || 'Konnte nicht gespeichert werden.');
      return;
    }
    quickForm.reset();
    quickForm.hidden = true;
    showStatus('Login im SAL-Tresor gespeichert ✓', true);
    allItems = [];
    await loadCurrentSite();
  };

  // Vault Search
  vaultSearchEl.addEventListener('input', renderVaultList);
  vaultFolderEl.addEventListener('change', renderVaultList);

  // Generator
  const genOut = document.getElementById('gen-output');
  const genLen = document.getElementById('gen-len');
  const genLenVal = document.getElementById('gen-len-val');
  function updateGen() {
    genLenVal.textContent = genLen.value;
    genOut.textContent = generatePassword(
      Number(genLen.value),
      document.getElementById('gen-upper').checked,
      document.getElementById('gen-lower').checked,
      document.getElementById('gen-num').checked,
      document.getElementById('gen-sym').checked
    );
  }
  ['gen-len', 'gen-upper', 'gen-lower', 'gen-num', 'gen-sym'].forEach((id) => {
    document.getElementById(id).addEventListener('input', updateGen);
  });
  document.getElementById('gen-refresh').onclick = updateGen;
  document.getElementById('gen-copy').onclick = (ev) => copyText(genOut.textContent, ev.currentTarget);
  updateGen();

  // Settings
  const settingsForm = document.getElementById('settings-form');
  const settingsMsg = document.getElementById('settings-msg');
  settingsForm.onsubmit = async (ev) => {
    ev.preventDefault();
    const next = {
      serverUrl: document.getElementById('set-server').value.trim(),
      token: document.getElementById('set-token').value.trim(),
      inlineIcon: document.getElementById('set-inline').checked,
      savePrompt: document.getElementById('set-saveprompt').checked,
      passkeysEnabled: document.getElementById('set-passkeys').checked,
    };
    const resp = await api.runtime.sendMessage({ type: 'SAVE_CONFIG', config: next });
    if (resp?.ok) {
      config = resp.config;
      settingsMsg.textContent = 'Einstellungen gespeichert ✓';
      settingsMsg.style.color = '#166534';
      allItems = [];
      await loadCurrentSite();
    }
  };
  document.getElementById('test-conn-btn').onclick = async () => {
    settingsMsg.textContent = 'Verbindung wird geprüft …';
    settingsMsg.style.color = '#475569';
    const next = {
      serverUrl: document.getElementById('set-server').value.trim(),
      token: document.getElementById('set-token').value.trim(),
      inlineIcon: document.getElementById('set-inline').checked,
      savePrompt: document.getElementById('set-saveprompt').checked,
      passkeysEnabled: document.getElementById('set-passkeys').checked,
    };
    await api.runtime.sendMessage({ type: 'SAVE_CONFIG', config: next });
    config = next;
    const resp = await api.runtime.sendMessage({ type: 'TEST_CONNECTION' });
    if (resp?.ok) {
      settingsMsg.textContent = `Verbunden als ${resp.status.user.name} (${resp.status.count} Passwörter) ✓`;
      settingsMsg.style.color = '#166534';
      showStatus('');
      await loadCurrentSite();
    } else {
      settingsMsg.textContent = resp?.error || 'Verbindung fehlgeschlagen.';
      settingsMsg.style.color = '#b91c1c';
    }
  };

  document.getElementById('open-vault-btn').onclick = () => {
    if (!config.serverUrl) {
      document.querySelector('.tab[data-tab="settings"]').click();
      return;
    }
    api.tabs.create({ url: config.serverUrl + '/agency/passwords' });
  };

  // Init
  (async () => {
    const cfgResp = await api.runtime.sendMessage({ type: 'GET_CONFIG' });
    if (cfgResp?.ok && cfgResp.config) {
      config = cfgResp.config;
      document.getElementById('set-server').value = config.serverUrl || '';
      document.getElementById('set-token').value = config.token || '';
      document.getElementById('set-inline').checked = config.inlineIcon !== false;
      document.getElementById('set-saveprompt').checked = config.savePrompt !== false;
      document.getElementById('set-passkeys').checked = config.passkeysEnabled !== false;
    }
    await loadCurrentSite();
    setInterval(refreshTotpDisplay, 1000);
  })();
})();
