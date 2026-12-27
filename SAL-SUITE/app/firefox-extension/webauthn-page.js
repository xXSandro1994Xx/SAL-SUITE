/* SAL Passwortmanager – Page-World WebAuthn Interceptor */
(() => {
  if (window.__salWebAuthnPageHooked) return;
  window.__salWebAuthnPageHooked = true;

  const scriptEl = document.currentScript;
  const channelId = scriptEl?.dataset?.salChannel || '';
  if (!channelId || !navigator.credentials) return;

  const origGet = navigator.credentials.get.bind(navigator.credentials);
  const origCreate = navigator.credentials.create.bind(navigator.credentials);

  function toB64Url(buf) {
    if (!buf) return '';
    const u8 = buf instanceof ArrayBuffer
      ? new Uint8Array(buf)
      : ArrayBuffer.isView(buf)
        ? new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength)
        : new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function fromB64Url(str) {
    if (!str) return new ArrayBuffer(0);
    const clean = String(str).replace(/-/g, '+').replace(/_/g, '/');
    const pad = clean.length % 4 === 0 ? '' : '='.repeat(4 - (clean.length % 4));
    const bin = atob(clean + pad);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }

  function askBridge(kind, payload) {
    return new Promise((resolve) => {
      const reqId = Math.random().toString(36).slice(2) + Date.now().toString(36);
      const timer = setTimeout(() => {
        window.removeEventListener('message', onMsg);
        resolve({ action: 'fallback' });
      }, 90000);

      function onMsg(ev) {
        if (ev.source !== window) return;
        const d = ev.data;
        if (!d || d.salChannel !== channelId || d.direction !== 'to-page' || d.reqId !== reqId) return;
        clearTimeout(timer);
        window.removeEventListener('message', onMsg);
        resolve(d);
      }

      window.addEventListener('message', onMsg);
      window.postMessage({ salChannel: channelId, direction: 'to-bridge', reqId, kind, payload }, '*');
    });
  }

  function buildCredentialObject(c, isCreate) {
    const rawId = fromB64Url(c.rawId);
    const clientDataJSON = fromB64Url(c.response.clientDataJSON);
    let response;
    if (isCreate) {
      const attestationObject = fromB64Url(c.response.attestationObject);
      const authData = fromB64Url(c.response.authenticatorData);
      const pubKey = fromB64Url(c.response.publicKey);
      const transports = c.response.transports || ['internal', 'hybrid'];
      response = {
        clientDataJSON,
        attestationObject,
        getAuthenticatorData: () => authData,
        getPublicKey: () => pubKey,
        getPublicKeyAlgorithm: () => c.response.publicKeyAlgorithm ?? -7,
        getTransports: () => transports,
      };
    } else {
      const authenticatorData = fromB64Url(c.response.authenticatorData);
      const signature = fromB64Url(c.response.signature);
      const userHandle = c.response.userHandle ? fromB64Url(c.response.userHandle) : null;
      response = {
        clientDataJSON,
        authenticatorData,
        signature,
        userHandle,
      };
    }

    return {
      id: c.id,
      rawId,
      type: c.type || 'public-key',
      authenticatorAttachment: c.authenticatorAttachment || 'platform',
      response,
      getClientExtensionResults: () => ({}),
      toJSON: () => ({
        id: c.id,
        rawId: c.rawId,
        type: c.type || 'public-key',
        authenticatorAttachment: c.authenticatorAttachment || 'platform',
        response: c.response,
        clientExtensionResults: {},
      }),
    };
  }

  navigator.credentials.get = async function (options) {
    if (!options || !options.publicKey) {
      return origGet(options);
    }
    try {
      const pk = options.publicKey;
      const allowIds = Array.isArray(pk.allowCredentials)
        ? pk.allowCredentials.map((item) => toB64Url(item.id)).filter(Boolean)
        : [];
      const resp = await askBridge('get', {
        rpId: pk.rpId || location.hostname,
        challenge: toB64Url(pk.challenge),
        origin: location.origin,
        allowCredentials: allowIds,
      });
      if (resp?.action === 'resolved' && resp.credential) {
        return buildCredentialObject(resp.credential, false);
      }
      if (resp?.action === 'abort') {
        throw new DOMException('Passkey-Anmeldung abgebrochen.', 'NotAllowedError');
      }
    } catch (err) {
      if (err instanceof DOMException) throw err;
    }
    return origGet(options);
  };

  navigator.credentials.create = async function (options) {
    if (!options || !options.publicKey) {
      return origCreate(options);
    }
    try {
      const pk = options.publicKey;
      const resp = await askBridge('create', {
        rpId: pk.rp?.id || location.hostname,
        rpName: pk.rp?.name || document.title || location.hostname,
        userId: toB64Url(pk.user?.id),
        userName: pk.user?.name || '',
        userDisplayName: pk.user?.displayName || pk.user?.name || '',
        challenge: toB64Url(pk.challenge),
        origin: location.origin,
        uri: location.origin + location.pathname,
      });
      if (resp?.action === 'resolved' && resp.credential) {
        return buildCredentialObject(resp.credential, true);
      }
      if (resp?.action === 'abort') {
        throw new DOMException('Passkey-Erstellung abgebrochen.', 'NotAllowedError');
      }
    } catch (err) {
      if (err instanceof DOMException) throw err;
    }
    return origCreate(options);
  };
})();
