/* SAL Passwortmanager – WebAuthn / FIDO2 ECDSA P-256 & CBOR Crypto Helpers */
const SalWebAuthnCrypto = (() => {
  function bytesToBase64Url(bytes) {
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    let bin = '';
    for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function bytesToBase64(bytes) {
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    let bin = '';
    for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
    return btoa(bin);
  }

  function base64ToBytes(str) {
    const clean = String(str || '').trim().replace(/-/g, '+').replace(/_/g, '/');
    const pad = clean.length % 4 === 0 ? '' : '='.repeat(4 - (clean.length % 4));
    const bin = atob(clean + pad);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function credIdToBytes(credId) {
    const raw = String(credId || '').trim();
    // Vaultwarden/Bitwarden sometimes stores credentialId as UUID (16 bytes)
    if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(raw)) {
      const hex = raw.replace(/-/g, '');
      const out = new Uint8Array(16);
      for (let i = 0; i < 16; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
      return out;
    }
    return base64ToBytes(raw);
  }

  function concatBytes(...arrays) {
    const total = arrays.reduce((sum, a) => sum + a.length, 0);
    const out = new Uint8Array(total);
    let offset = 0;
    for (const a of arrays) {
      out.set(a, offset);
      offset += a.length;
    }
    return out;
  }

  // Minimal deterministic CBOR encoder (supports int, neg int, bytes, string, map)
  function cborHead(major, val) {
    const prefix = major << 5;
    if (val < 24) return new Uint8Array([prefix | val]);
    if (val < 256) return new Uint8Array([prefix | 24, val]);
    if (val < 65536) return new Uint8Array([prefix | 25, (val >> 8) & 255, val & 255]);
    return new Uint8Array([
      prefix | 26,
      (val >>> 24) & 255,
      (val >>> 16) & 255,
      (val >>> 8) & 255,
      val & 255,
    ]);
  }

  function cborEncode(val) {
    if (typeof val === 'number') {
      if (val >= 0) return cborHead(0, val);
      return cborHead(1, -1 - val);
    }
    if (typeof val === 'string') {
      const b = new TextEncoder().encode(val);
      return concatBytes(cborHead(3, b.length), b);
    }
    if (val instanceof Uint8Array) {
      return concatBytes(cborHead(2, val.length), val);
    }
    if (val instanceof Map) {
      const parts = [cborHead(5, val.size)];
      for (const [k, v] of val.entries()) {
        parts.push(cborEncode(k), cborEncode(v));
      }
      return concatBytes(...parts);
    }
    if (val && typeof val === 'object') {
      const entries = Object.entries(val);
      const parts = [cborHead(5, entries.length)];
      for (const [k, v] of entries) {
        parts.push(cborEncode(k), cborEncode(v));
      }
      return concatBytes(...parts);
    }
    throw new Error('Unsupported CBOR type');
  }

  // Convert WebCrypto IEEE P1363 (r || s, 64 bytes) ECDSA signature to ASN.1 DER
  function rawEcdsaToDer(rawSig) {
    const sig = new Uint8Array(rawSig);
    const half = sig.length / 2;
    function encodeInt(slice) {
      let i = 0;
      while (i < slice.length - 1 && slice[i] === 0) i++;
      let trimmed = slice.slice(i);
      if (trimmed[0] & 0x80) trimmed = concatBytes(new Uint8Array([0]), trimmed);
      return concatBytes(new Uint8Array([0x02, trimmed.length]), trimmed);
    }
    const r = encodeInt(sig.slice(0, half));
    const s = encodeInt(sig.slice(half));
    const seq = concatBytes(r, s);
    return concatBytes(new Uint8Array([0x30, seq.length]), seq);
  }

  async function sha256(bytes) {
    const u8 = bytes instanceof Uint8Array ? bytes : new TextEncoder().encode(String(bytes));
    return new Uint8Array(await crypto.subtle.digest('SHA-256', u8));
  }

  function uint32BE(n) {
    const b = new Uint8Array(4);
    new DataView(b.buffer).setUint32(0, n >>> 0, false);
    return b;
  }

  async function createPasskey({ rpId, rpName, userIdB64Url, userName, userDisplayName, challengeB64Url, origin }) {
    const keyPair = await crypto.subtle.generateKey(
      { name: 'ECDSA', namedCurve: 'P-256' },
      true,
      ['sign', 'verify']
    );
    const pkcs8 = new Uint8Array(await crypto.subtle.exportKey('pkcs8', keyPair.privateKey));
    const spki = new Uint8Array(await crypto.subtle.exportKey('spki', keyPair.publicKey));
    const jwk = await crypto.subtle.exportKey('jwk', keyPair.publicKey);
    const xBytes = base64ToBytes(jwk.x);
    const yBytes = base64ToBytes(jwk.y);

    const credIdBytes = crypto.getRandomValues(new Uint8Array(32));
    const credIdB64Url = bytesToBase64Url(credIdBytes);

    // COSE EC2 P-256 Public Key: {1: 2 (EC2), 3: -7 (ES256), -1: 1 (P-256), -2: x, -3: y}
    const coseMap = new Map([
      [1, 2],
      [3, -7],
      [-1, 1],
      [-2, xBytes],
      [-3, yBytes],
    ]);
    const cosePubKey = cborEncode(coseMap);

    const rpIdHash = await sha256(rpId);
    // Flags: UP(0x01) | UV(0x04) | BE(0x08) | BS(0x10) | AT(0x40) = 0x5D
    const flags = new Uint8Array([0x5d]);
    const signCount = uint32BE(0);
    const aaguid = new Uint8Array(16); // Software authenticator AAGUID
    const credLen = new Uint8Array([(credIdBytes.length >> 8) & 255, credIdBytes.length & 255]);
    const authData = concatBytes(rpIdHash, flags, signCount, aaguid, credLen, credIdBytes, cosePubKey);

    const attestationObject = cborEncode({
      fmt: 'none',
      attStmt: {},
      authData,
    });

    const clientDataObj = {
      type: 'webauthn.create',
      challenge: challengeB64Url,
      origin,
      crossOrigin: false,
    };
    const clientDataBytes = new TextEncoder().encode(JSON.stringify(clientDataObj));

    return {
      record: {
        credentialId: credIdB64Url,
        keyType: 'public-key',
        keyAlgorithm: 'ECDSA',
        keyCurve: 'P-256',
        keyValue: bytesToBase64(pkcs8),
        rpId,
        rpName: rpName || rpId,
        userHandle: userIdB64Url || '',
        userName: userName || '',
        userDisplayName: userDisplayName || userName || '',
        counter: 0,
        discoverable: true,
      },
      credential: {
        id: credIdB64Url,
        rawId: credIdB64Url,
        type: 'public-key',
        authenticatorAttachment: 'platform',
        response: {
          clientDataJSON: bytesToBase64Url(clientDataBytes),
          attestationObject: bytesToBase64Url(attestationObject),
          authenticatorData: bytesToBase64Url(authData),
          publicKey: bytesToBase64Url(spki),
          publicKeyAlgorithm: -7,
          transports: ['internal', 'hybrid'],
        },
      },
    };
  }

  async function signPasskeyAssertion({ passkey, rpId, challengeB64Url, origin }) {
    const pkcs8 = base64ToBytes(passkey.keyValue);
    const privateKey = await crypto.subtle.importKey(
      'pkcs8',
      pkcs8,
      { name: 'ECDSA', namedCurve: 'P-256' },
      false,
      ['sign']
    );

    const clientDataObj = {
      type: 'webauthn.get',
      challenge: challengeB64Url,
      origin,
      crossOrigin: false,
    };
    const clientDataBytes = new TextEncoder().encode(JSON.stringify(clientDataObj));
    const clientDataHash = await sha256(clientDataBytes);

    const effectiveRpId = passkey.rpId || rpId;
    const rpIdHash = await sha256(effectiveRpId);
    // Flags: UP(0x01) | UV(0x04) | BE(0x08) | BS(0x10) = 0x1D
    const flags = new Uint8Array([0x1d]);
    const nextCounter = Number(passkey.counter || 0) + 1;
    const authData = concatBytes(rpIdHash, flags, uint32BE(nextCounter));

    const sigInput = concatBytes(authData, clientDataHash);
    const rawSig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, privateKey, sigInput);
    const derSig = rawEcdsaToDer(rawSig);

    const credIdBytes = credIdToBytes(passkey.credentialId);
    const credIdB64Url = bytesToBase64Url(credIdBytes);
    let userHandleB64Url = '';
    if (passkey.userHandle) {
      try {
        userHandleB64Url = bytesToBase64Url(base64ToBytes(passkey.userHandle));
      } catch {
        userHandleB64Url = bytesToBase64Url(new TextEncoder().encode(passkey.userHandle));
      }
    }

    return {
      credential: {
        id: credIdB64Url,
        rawId: credIdB64Url,
        type: 'public-key',
        authenticatorAttachment: 'platform',
        response: {
          clientDataJSON: bytesToBase64Url(clientDataBytes),
          authenticatorData: bytesToBase64Url(authData),
          signature: bytesToBase64Url(derSig),
          userHandle: userHandleB64Url,
        },
      },
    };
  }

  return {
    bytesToBase64Url,
    base64ToBytes,
    credIdToBytes,
    createPasskey,
    signPasskeyAssertion,
  };
})();
