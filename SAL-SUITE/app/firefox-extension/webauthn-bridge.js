/* SAL Passwortmanager – Content-Script Bridge for Passkeys (WebAuthn) */
(() => {
  if (window.__salWebAuthnBridgeInstalled) return;
  window.__salWebAuthnBridgeInstalled = true;

  const api = typeof browser !== 'undefined' ? browser : chrome;
  const channelId = 'sal-webauthn-' + Math.random().toString(36).slice(2) + Date.now().toString(36);

  // Inject page-world WebAuthn interceptor immediately at document_start
  const script = document.createElement('script');
  script.src = api.runtime.getURL('webauthn-page.js');
  script.dataset.salChannel = channelId;
  (document.head || document.documentElement).appendChild(script);
  script.onload = () => script.remove();

  function replyToPage(reqId, data) {
    window.postMessage({ salChannel: channelId, direction: 'to-page', reqId, ...data }, '*');
  }

  function showModal(title, subtitle, bodyBuilder) {
    const existing = document.getElementById('sal-passkey-modal');
    if (existing) existing.remove();

    const wrap = document.createElement('div');
    wrap.id = 'sal-passkey-modal';
    wrap.style.cssText = [
      'position:fixed',
      'top:16px',
      'right:16px',
      'z-index:2147483647',
      'width:340px',
      'max-width:calc(100vw - 32px)',
      'background:#0f172a',
      'color:#f8fafc',
      'border:1px solid #334155',
      'border-radius:14px',
      'padding:16px',
      'box-shadow:0 20px 50px rgba(0,0,0,0.45)',
      'font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif',
      'font-size:13px',
    ].join(';');

    const h = document.createElement('div');
    h.textContent = title;
    h.style.cssText = 'font-weight:700;font-size:14px;margin-bottom:4px;color:#38bdf8';

    const sub = document.createElement('div');
    sub.textContent = subtitle;
    sub.style.cssText = 'font-size:12px;color:#cbd5e1;margin-bottom:12px;word-break:break-all';

    wrap.append(h, sub);
    bodyBuilder(wrap, () => wrap.remove());
    (document.body || document.documentElement).appendChild(wrap);
  }

  function normalizeCredId(raw) {
    const s = String(raw || '').trim();
    if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s)) {
      const hex = s.replace(/-/g, '');
      let bin = '';
      for (let i = 0; i < 32; i += 2) bin += String.fromCharCode(parseInt(hex.slice(i, i + 2), 16));
      return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }
    return s.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  window.addEventListener('message', async (ev) => {
    if (ev.source !== window) return;
    const msg = ev.data;
    if (!msg || msg.salChannel !== channelId || msg.direction !== 'to-bridge') return;

    const cfgResp = await api.runtime.sendMessage({ type: 'GET_CONFIG' }).catch(() => null);
    const cfg = cfgResp?.config || {};
    if (!cfg.serverUrl || cfg.passkeysEnabled === false) {
      replyToPage(msg.reqId, { action: 'fallback' });
      return;
    }

    if (msg.kind === 'get') {
      const pkResp = await api.runtime.sendMessage({
        type: 'GET_PASSKEYS_FOR_RP',
        rpId: msg.payload.rpId,
      }).catch(() => null);

      let passkeys = pkResp?.ok && Array.isArray(pkResp.passkeys) ? pkResp.passkeys : [];
      const allow = msg.payload.allowCredentials || [];
      if (allow.length) {
        const allowSet = new Set(allow.map(normalizeCredId));
        const filtered = passkeys.filter((pk) => allowSet.has(normalizeCredId(pk.credentialId)));
        if (filtered.length) passkeys = filtered;
      }

      if (!passkeys.length) {
        replyToPage(msg.reqId, { action: 'fallback' });
        return;
      }

      showModal(
        '🔑 Mit SAL Passkey anmelden',
        `${msg.payload.rpId} fragt nach einem Passkey`,
        (wrap, close) => {
          const list = document.createElement('div');
          list.style.cssText = 'display:grid;gap:8px;margin-bottom:10px';
          for (const pk of passkeys) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.style.cssText = 'text-align:left;padding:9px 10px;border-radius:9px;border:1px solid #3b82f6;background:#1e3a8a;color:#fff;cursor:pointer;font:inherit';
            btn.innerHTML = `<div style="font-weight:700"></div><div style="font-size:11.5px;color:#bfdbfe"></div>`;
            btn.children[0].textContent = pk.userName || pk.userDisplayName || pk.entry_name || 'Passkey';
            btn.children[1].textContent = `${pk.entry_name || pk.rpName || pk.rpId} · ${pk.rpId}`;
            btn.onclick = async () => {
              btn.disabled = true;
              btn.children[1].textContent = 'Signiere …';
              const signed = await api.runtime.sendMessage({
                type: 'SIGN_PASSKEY',
                passkey: pk,
                rpId: msg.payload.rpId,
                challenge: msg.payload.challenge,
                origin: msg.payload.origin,
              }).catch(() => null);
              close();
              if (signed?.ok && signed.credential) {
                replyToPage(msg.reqId, { action: 'resolved', credential: signed.credential });
              } else {
                replyToPage(msg.reqId, { action: 'fallback' });
              }
            };
            list.appendChild(btn);
          }

          const footer = document.createElement('div');
          footer.style.cssText = 'display:flex;justify-content:space-between;gap:8px';
          const fallbackBtn = document.createElement('button');
          fallbackBtn.type = 'button';
          fallbackBtn.textContent = 'Browser / Windows Hello';
          fallbackBtn.style.cssText = 'flex:1;padding:6px 8px;border-radius:7px;border:1px solid #475569;background:transparent;color:#e2e8f0;cursor:pointer;font:inherit;font-size:12px';
          fallbackBtn.onclick = () => { close(); replyToPage(msg.reqId, { action: 'fallback' }); };

          const cancelBtn = document.createElement('button');
          cancelBtn.type = 'button';
          cancelBtn.textContent = 'Abbrechen';
          cancelBtn.style.cssText = 'padding:6px 10px;border-radius:7px;border:1px solid #475569;background:transparent;color:#94a3b8;cursor:pointer;font:inherit;font-size:12px';
          cancelBtn.onclick = () => { close(); replyToPage(msg.reqId, { action: 'abort' }); };

          footer.append(fallbackBtn, cancelBtn);
          wrap.append(list, footer);
        }
      );
      return;
    }

    if (msg.kind === 'create') {
      showModal(
        '🔑 Neuen Passkey in SAL speichern?',
        `${msg.payload.rpName || msg.payload.rpId} (${msg.payload.userName || msg.payload.rpId})`,
        (wrap, close) => {
          const actions = document.createElement('div');
          actions.style.cssText = 'display:grid;gap:8px';

          const saveBtn = document.createElement('button');
          saveBtn.type = 'button';
          saveBtn.textContent = '🔑 Passkey im SAL-Tresor erstellen';
          saveBtn.style.cssText = 'padding:9px 12px;border:0;border-radius:8px;background:#2563eb;color:#fff;font-weight:700;cursor:pointer;font:inherit';
          saveBtn.onclick = async () => {
            saveBtn.disabled = true;
            saveBtn.textContent = 'Erstelle Passkey …';
            const created = await api.runtime.sendMessage({
              type: 'CREATE_PASSKEY',
              payload: msg.payload,
            }).catch(() => null);
            close();
            if (created?.ok && created.credential) {
              replyToPage(msg.reqId, { action: 'resolved', credential: created.credential });
            } else {
              replyToPage(msg.reqId, { action: 'fallback' });
            }
          };

          const row = document.createElement('div');
          row.style.cssText = 'display:flex;gap:8px';
          const fallbackBtn = document.createElement('button');
          fallbackBtn.type = 'button';
          fallbackBtn.textContent = 'Browser / Windows Hello';
          fallbackBtn.style.cssText = 'flex:1;padding:6px 8px;border-radius:7px;border:1px solid #475569;background:transparent;color:#e2e8f0;cursor:pointer;font:inherit;font-size:12px';
          fallbackBtn.onclick = () => { close(); replyToPage(msg.reqId, { action: 'fallback' }); };

          const cancelBtn = document.createElement('button');
          cancelBtn.type = 'button';
          cancelBtn.textContent = 'Abbrechen';
          cancelBtn.style.cssText = 'padding:6px 10px;border-radius:7px;border:1px solid #475569;background:transparent;color:#94a3b8;cursor:pointer;font:inherit;font-size:12px';
          cancelBtn.onclick = () => { close(); replyToPage(msg.reqId, { action: 'abort' }); };

          row.append(fallbackBtn, cancelBtn);
          actions.append(saveBtn, row);
          wrap.append(actions);
        }
      );
    }
  });
})();
