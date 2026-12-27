/* SAL Passwortmanager – Background Script (Firefox MV3) */
const api = typeof browser !== 'undefined' ? browser : chrome;

const DEFAULT_CONFIG = {
  serverUrl: '',
  token: '',
  inlineIcon: true,
  savePrompt: true,
  passkeysEnabled: true,
};

let defaultServerLoaded = false;

async function loadBundledServerUrl() {
  if (defaultServerLoaded) return '';
  defaultServerLoaded = true;
  try {
    const res = await fetch(api.runtime.getURL('default-config.json'));
    if (!res.ok) return '';
    const data = await res.json();
    return typeof data.serverUrl === 'string' ? data.serverUrl.trim().replace(/\/+$/, '') : '';
  } catch {
    return '';
  }
}

async function getConfig() {
  const stored = await api.storage.local.get(Object.keys(DEFAULT_CONFIG));
  const cfg = { ...DEFAULT_CONFIG, ...stored };
  if (!cfg.serverUrl) {
    const bundled = await loadBundledServerUrl();
    if (bundled) {
      cfg.serverUrl = bundled;
      await api.storage.local.set({ serverUrl: bundled });
    }
  }
  cfg.serverUrl = (cfg.serverUrl || '').trim().replace(/\/+$/, '');
  cfg.token = (cfg.token || '').trim();
  return cfg;
}

async function apiFetch(path, options = {}) {
  const cfg = await getConfig();
  if (!cfg.serverUrl) {
    throw new Error('Bitte zuerst die SAL-Server-Adresse in den Einstellungen eintragen.');
  }
  const headers = {
    Accept: 'application/json',
    ...(options.headers || {}),
  };
  if (cfg.token) {
    headers.Authorization = 'Bearer ' + cfg.token;
  }
  const res = await fetch(cfg.serverUrl + path, {
    ...options,
    headers,
    credentials: 'include',
    cache: 'no-store',
  });
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  if (!res.ok) {
    const msg = payload?.detail || (res.status === 401
      ? 'Nicht angemeldet. Bitte in der SAL Suite anmelden oder einen Erweiterungs-Token hinterlegen.'
      : `Serverfehler (HTTP ${res.status}).`);
    throw new Error(msg);
  }
  return payload;
}

async function fetchItemsForUrl(url) {
  if (!url || !/^https?:\/\//i.test(url)) {
    return { items: [], folders: [], total: 0 };
  }
  return apiFetch('/agency/api/extension/passwords/items?' + new URLSearchParams({ url }));
}

async function updateTabBadge(tabId, url) {
  if (!tabId || !url || !/^https?:\/\//i.test(url)) {
    try { await api.action.setBadgeText({ tabId, text: '' }); } catch {}
    return;
  }
  const cfg = await getConfig();
  if (!cfg.serverUrl) return;
  try {
    const data = await fetchItemsForUrl(url);
    const count = Array.isArray(data.items) ? data.items.length : 0;
    await api.action.setBadgeText({ tabId, text: count > 0 ? String(count) : '' });
    if (count > 0) {
      await api.action.setBadgeBackgroundColor({ tabId, color: '#2563eb' });
    }
  } catch {
    try { await api.action.setBadgeText({ tabId, text: '' }); } catch {}
  }
}

api.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status === 'complete' && tab?.url) {
    updateTabBadge(tabId, tab.url);
  }
});

api.tabs.onActivated.addListener(async ({ tabId }) => {
  try {
    const tab = await api.tabs.get(tabId);
    if (tab?.url) updateTabBadge(tabId, tab.url);
  } catch {}
});

api.commands.onCommand.addListener(async (command) => {
  if (command !== 'autofill-login') return;
  try {
    const [tab] = await api.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id || !tab.url) return;
    const data = await fetchItemsForUrl(tab.url);
    const first = data.items?.[0];
    if (!first) return;
    await api.tabs.sendMessage(tab.id, {
      type: 'SAL_FILL_CREDENTIALS',
      username: first.username || '',
      password: first.password || '',
      name: first.name || '',
    });
  } catch (err) {
    console.warn('SAL Autofill fehlgeschlagen:', err);
  }
});

api.runtime.onMessage.addListener((message, sender) => {
  return (async () => {
    switch (message?.type) {
      case 'GET_CONFIG':
        return { ok: true, config: await getConfig() };

      case 'SAVE_CONFIG': {
        const next = {
          serverUrl: String(message.config?.serverUrl || '').trim().replace(/\/+$/, ''),
          token: String(message.config?.token || '').trim(),
          inlineIcon: message.config?.inlineIcon !== false,
          savePrompt: message.config?.savePrompt !== false,
          passkeysEnabled: message.config?.passkeysEnabled !== false,
        };
        await api.storage.local.set(next);
        return { ok: true, config: next };
      }

      case 'TEST_CONNECTION': {
        const status = await apiFetch('/agency/api/extension/passwords/status');
        return { ok: true, status };
      }

      case 'GET_ITEMS_FOR_URL': {
        const targetUrl = message.url || sender?.tab?.url || '';
        const data = await fetchItemsForUrl(targetUrl);
        if (sender?.tab?.id) {
          const count = data.items?.length || 0;
          try {
            await api.action.setBadgeText({ tabId: sender.tab.id, text: count > 0 ? String(count) : '' });
            if (count > 0) await api.action.setBadgeBackgroundColor({ tabId: sender.tab.id, color: '#2563eb' });
          } catch {}
        }
        return { ok: true, ...data };
      }

      case 'GET_ALL_ITEMS': {
        const params = new URLSearchParams();
        if (message.q) params.set('q', message.q);
        if (message.folder_id) params.set('folder_id', String(message.folder_id));
        if (message.favorites) params.set('favorites', '1');
        const qs = params.toString();
        const data = await apiFetch('/agency/api/extension/passwords/items' + (qs ? '?' + qs : ''));
        return { ok: true, ...data };
      }

      case 'CREATE_ITEM': {
        const data = await apiFetch('/agency/api/extension/passwords/items', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(message.payload || {}),
        });
        if (sender?.tab?.id && sender?.tab?.url) {
          updateTabBadge(sender.tab.id, sender.tab.url);
        }
        return { ok: true, ...data };
      }

      case 'FILL_ACTIVE_TAB': {
        const [tab] = await api.tabs.query({ active: true, currentWindow: true });
        if (!tab?.id) throw new Error('Kein aktiver Tab gefunden.');
        const result = await api.tabs.sendMessage(tab.id, {
          type: 'SAL_FILL_CREDENTIALS',
          username: message.username || '',
          password: message.password || '',
          name: message.name || '',
        });
        return { ok: true, result };
      }

      case 'GET_PASSKEYS_FOR_RP': {
        const rpId = String(message.rpId || '').trim();
        const data = await apiFetch('/agency/api/extension/passwords/passkeys?' + new URLSearchParams({ rp_id: rpId }));
        return { ok: true, passkeys: data.passkeys || [] };
      }

      case 'SIGN_PASSKEY': {
        const signed = await SalWebAuthnCrypto.signPasskeyAssertion({
          passkey: message.passkey,
          rpId: message.rpId,
          challengeB64Url: message.challenge,
          origin: message.origin,
        });
        apiFetch('/agency/api/extension/passwords/passkeys/' + encodeURIComponent(message.passkey.credentialId) + '/counter', {
          method: 'POST',
        }).catch(() => {});
        return { ok: true, credential: signed.credential };
      }

      case 'CREATE_PASSKEY': {
        const p = message.payload || {};
        const created = await SalWebAuthnCrypto.createPasskey({
          rpId: p.rpId,
          rpName: p.rpName,
          userIdB64Url: p.userId,
          userName: p.userName,
          userDisplayName: p.userDisplayName,
          challengeB64Url: p.challenge,
          origin: p.origin,
        });
        await apiFetch('/agency/api/extension/passwords/passkeys', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ...created.record, uri: p.uri || '' }),
        });
        return { ok: true, credential: created.credential };
      }

      default:
        return { ok: false, error: 'Unbekannte Nachricht.' };
    }
  })().catch((error) => ({
    ok: false,
    error: error?.message || 'Verbindung zum SAL Passwortmanager fehlgeschlagen.',
  }));
});
