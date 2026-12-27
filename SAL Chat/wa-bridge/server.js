import express from 'express';
import fs from 'node:fs';
import path from 'node:path';
import pino from 'pino';
import QRCode from 'qrcode';
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  fetchLatestWaWebVersion,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';

const app = express();
app.use(express.json({ limit: '2mb' }));

const AUTH_ROOT = process.env.WA_AUTH_DIR || '/data/wa-auth';
const CHAT_WEBHOOK = process.env.SAL_CHAT_WEBHOOK || 'http://sal-chat:8000/internal/whatsapp/incoming';
const logger = pino({ level: 'warn' });

fs.mkdirSync(AUTH_ROOT, { recursive: true });

// Dynamically fetch live WhatsApp Web version to prevent 405 / Connection Closed
let cachedVersion = null;
let cachedVersionAt = 0;
const VERSION_TTL_MS = 15 * 60 * 1000;

async function resolveWaVersion(forceRefresh = false) {
  if (!forceRefresh && cachedVersion && (Date.now() - cachedVersionAt) < VERSION_TTL_MS) {
    return cachedVersion;
  }
  try {
    const res = await fetchLatestWaWebVersion({});
    if (Array.isArray(res?.version) && res.version.length === 3) {
      cachedVersion = res.version;
      cachedVersionAt = Date.now();
      console.log(`WA Web version resolved (live): ${cachedVersion.join('.')}`);
      return cachedVersion;
    }
  } catch (err) {
    console.warn('fetchLatestWaWebVersion failed:', err?.message || err);
  }
  try {
    const swResp = await fetch('https://web.whatsapp.com/sw.js', {
      headers: { 'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' },
      signal: AbortSignal.timeout(8000),
    });
    if (swResp.ok) {
      const txt = await swResp.text();
      const m = txt.match(/\\"client_revision\\":(\d+)/) || txt.match(/"client_revision":(\d+)/);
      if (m && Number(m[1]) > 0) {
        cachedVersion = [2, 3000, Number(m[1])];
        cachedVersionAt = Date.now();
        console.log(`WA Web version resolved (sw.js): ${cachedVersion.join('.')}`);
        return cachedVersion;
      }
    }
  } catch (_) {}
  try {
    const res = await fetchLatestBaileysVersion();
    if (Array.isArray(res?.version) && res.version.length === 3) {
      cachedVersion = res.version;
      cachedVersionAt = Date.now();
      console.log(`WA Web version resolved (baileys): ${cachedVersion.join('.')}`);
      return cachedVersion;
    }
  } catch (_) {}
  return cachedVersion || [2, 3000, 1020608496];
}

// Warm up version cache at startup
resolveWaVersion(true).catch(() => {});

// ownerId -> { sock, status, qrDataUrl, pairingCode, phone, name, contacts: Map, chats: Map, messages: Map, saveTimer }
const sessions = new Map();

function storeFile(uid) {
  return path.join(AUTH_ROOT, String(uid), 'store.json');
}

function loadStoreFromDisk(s) {
  try {
    const f = storeFile(s.uid);
    if (!fs.existsSync(f)) return;
    const raw = JSON.parse(fs.readFileSync(f, 'utf8'));
    (raw.contacts || []).forEach(([k, v]) => s.contacts.set(k, v));
    (raw.chats || []).forEach(([k, v]) => s.chats.set(k, v));
    (raw.messages || []).forEach(([k, v]) => s.messages.set(k, v));
  } catch (_) {}
}

function scheduleSaveStore(s) {
  if (s.saveTimer) return;
  s.saveTimer = setTimeout(() => {
    s.saveTimer = null;
    try {
      const dir = path.join(AUTH_ROOT, String(s.uid));
      fs.mkdirSync(dir, { recursive: true });
      const payload = {
        contacts: [...s.contacts.entries()].slice(-500),
        chats: [...s.chats.entries()].slice(-250),
        messages: [...s.messages.entries()].slice(-200).map(([jid, list]) => [jid, list.slice(-100)]),
      };
      fs.writeFileSync(storeFile(s.uid), JSON.stringify(payload));
    } catch (_) {}
  }, 1500);
}

function ensureSessionStore(uid) {
  let s = sessions.get(uid);
  if (!s) {
    s = {
      uid,
      sock: null,
      status: 'disconnected',
      qrDataUrl: '',
      pairingCode: '',
      phone: '',
      name: '',
      contacts: new Map(),
      chats: new Map(),
      messages: new Map(),
      avatars: new Map(),
      connecting: false,
      saveTimer: null,
      reconnectTimer: null,
      lastError: '',
      retryCount: 0,
    };
    loadStoreFromDisk(s);
    sessions.set(uid, s);
  }
  return s;
}

function extractText(msg) {
  const m = msg?.message;
  if (!m) return '';
  return (
    m.conversation ||
    m.extendedTextMessage?.text ||
    m.imageMessage?.caption ||
    m.videoMessage?.caption ||
    (m.imageMessage ? '📷 Foto' : '') ||
    (m.audioMessage ? '🎤 Sprachnachricht' : '') ||
    (m.videoMessage ? '🎥 Video' : '') ||
    (m.stickerMessage ? '✨ Sticker' : '') ||
    (m.documentMessage ? `📎 ${m.documentMessage.fileName || 'Dokument'}` : '') ||
    ''
  );
}

function resolveName(s, jid, fallback = '') {
  const c = s.contacts.get(jid);
  return c?.name || c?.notify || fallback || jid.split('@')[0];
}

function ingestMessage(s, msg, notify = false) {
  const jid = msg.key?.remoteJid;
  if (!jid || jid === 'status@broadcast' || jid.endsWith('@newsletter')) return;
  const body = extractText(msg);
  if (!body) return;
  const fromMe = Boolean(msg.key?.fromMe);
  const rawTs = Number(msg.messageTimestamp?.low ?? msg.messageTimestamp ?? Math.floor(Date.now() / 1000));
  const ts = rawTs > 1e12 ? rawTs : rawTs * 1000;
  const senderName = resolveName(s, jid, msg.pushName || '');

  const existing = s.chats.get(jid) || { jid, name: senderName, lastText: '', lastTs: 0, unread: 0 };
  if (!fromMe && msg.pushName && existing.name === jid.split('@')[0]) {
    existing.name = msg.pushName;
  }
  if (ts >= (existing.lastTs || 0)) {
    existing.lastText = body.slice(0, 100);
    existing.lastTs = ts;
  }
  if (notify && !fromMe) existing.unread = (existing.unread || 0) + 1;
  s.chats.set(jid, existing);

  const list = s.messages.get(jid) || [];
  const item = {
    id: msg.key?.id || `${ts}_${Math.random()}`,
    jid,
    fromMe,
    senderName: fromMe ? 'Du' : senderName,
    body,
    ts,
  };
  if (!list.some(x => x.id === item.id)) {
    list.push(item);
    list.sort((a, b) => a.ts - b.ts);
    if (list.length > 150) list.splice(0, list.length - 150);
    s.messages.set(jid, list);
  }
  scheduleSaveStore(s);
  if (notify) {
    notifySalChat(s.uid, { event: 'message', jid, message: item });
  }
}

async function notifySalChat(uid, payload) {
  try {
    await fetch(CHAT_WEBHOOK, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ owner_id: Number(uid), ...payload }),
    });
  } catch (_) {}
}

async function startSession(uid, pairPhone = '', opts = {}) {
  const s = ensureSessionStore(uid);
  if (s.sock && s.status === 'connected') return s;
  if (s.connecting && !pairPhone && !opts.force) return s;

  if (s.reconnectTimer) {
    clearTimeout(s.reconnectTimer);
    s.reconnectTimer = null;
  }

  if (s.sock) {
    const oldSock = s.sock;
    s.sock = null;
    try { oldSock.ev.removeAllListeners(); } catch (_) {}
    try { oldSock.end(); } catch (_) {}
  }

  s.connecting = true;
  s.status = 'connecting';
  s.qrDataUrl = '';
  s.pairingCode = '';
  s.lastError = '';

  const authDir = path.join(AUTH_ROOT, String(uid));
  // If starting fresh QR/pairing and existing creds are unregistered, clear stale auth state
  if (opts.clearIfUnregistered) {
    try {
      const credsFile = path.join(authDir, 'creds.json');
      if (fs.existsSync(credsFile)) {
        const parsed = JSON.parse(fs.readFileSync(credsFile, 'utf8'));
        if (!parsed?.registered) {
          fs.rmSync(authDir, { recursive: true, force: true });
        }
      }
    } catch (_) {
      fs.rmSync(authDir, { recursive: true, force: true });
    }
  }
  fs.mkdirSync(authDir, { recursive: true });

  const version = await resolveWaVersion(Boolean(opts.refreshVersion));
  const { state, saveCreds } = await useMultiFileAuthState(authDir);

  let readyResolve = null;
  let closedEarly = false;
  let closeReasonText = '';
  const wsReadyPromise = new Promise(resolve => { readyResolve = resolve; });

  const sock = makeWASocket({
    version,
    auth: state,
    logger,
    printQRInTerminal: false,
    browser: Browsers.ubuntu('Chrome'),
    syncFullHistory: true,
    shouldSyncHistoryMessage: () => true,
    markOnlineOnConnect: false,
    connectTimeoutMs: 30000,
  });

  s.sock = sock;
  sock.ev.on('creds.update', () => {
    if (s.sock !== sock) return;
    saveCreds();
  });

  sock.ev.on('connection.update', async update => {
    if (s.sock !== sock) return;
    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      s.status = 'qr';
      s.connecting = false;
      s.retryCount = 0;
      s.lastError = '';
      if (readyResolve) { readyResolve(true); readyResolve = null; }
      try {
        s.qrDataUrl = await QRCode.toDataURL(qr, { width: 280, margin: 2 });
      } catch (_) {}
    }
    if (connection === 'connecting' && pairPhone && readyResolve) {
      // Give noise handshake a brief moment before requesting pairing code
      setTimeout(() => { if (readyResolve) { readyResolve(true); readyResolve = null; } }, 1500);
    }
    if (connection === 'open') {
      s.status = 'connected';
      s.connecting = false;
      s.retryCount = 0;
      s.lastError = '';
      s.qrDataUrl = '';
      s.pairingCode = '';
      s.phone = (sock.user?.id || '').split(':')[0];
      s.name = sock.user?.name || s.phone || 'WhatsApp';
      if (readyResolve) { readyResolve(true); readyResolve = null; }
      // Immediately pull all participating WhatsApp groups so chat list populates right away
      sock.groupFetchAllParticipating().then(groups => {
        for (const [jid, g] of Object.entries(groups || {})) {
          const existing = s.chats.get(jid) || { jid, name: g.subject || jid.split('@')[0], lastText: 'WhatsApp-Gruppe', lastTs: (g.creation || 0) * 1000, unread: 0 };
          if (g.subject) existing.name = g.subject;
          s.chats.set(jid, existing);
        }
        scheduleSaveStore(s);
        notifySalChat(uid, { event: 'chats_updated', chat_count: s.chats.size });
      }).catch(() => {});
      notifySalChat(uid, { event: 'connected', phone: s.phone, name: s.name });
    } else if (connection === 'close') {
      s.connecting = false;
      const errObj = lastDisconnect?.error;
      const code = errObj?.output?.statusCode;
      const errMsg = String(errObj?.message || `Code ${code || 'unknown'}`);
      console.warn(`WA session ${uid} closed (code=${code}): ${errMsg}`);
      s.lastError = errMsg;
      closedEarly = true;
      closeReasonText = errMsg;
      if (readyResolve) { readyResolve(false); readyResolve = null; }

      const loggedOut = code === DisconnectReason.loggedOut || code === 401;
      const outdatedClient = code === 405;
      if (outdatedClient) {
        cachedVersion = null;
        cachedVersionAt = 0;
      }

      if (loggedOut) {
        s.status = 'disconnected';
        s.qrDataUrl = '';
        s.pairingCode = '';
        s.sock = null;
        fs.rmSync(authDir, { recursive: true, force: true });
      } else if (s.status !== 'disconnected') {
        s.retryCount = (s.retryCount || 0) + 1;
        // Restart Required (515) happens normally right after QR/pairing scan — always reconnect immediately
        const isRestartRequired = code === DisconnectReason.restartRequired || code === 515;
        if (isRestartRequired || state.creds?.registered || s.retryCount <= 3) {
          s.status = 'reconnecting';
          const delayMs = isRestartRequired ? 500 : 2500;
          s.reconnectTimer = setTimeout(() => {
            s.reconnectTimer = null;
            startSession(uid, '', { refreshVersion: outdatedClient }).catch(() => {});
          }, delayMs);
        } else {
          s.status = 'disconnected';
          s.sock = null;
        }
      }
    }
  });

  // Sync existing WhatsApp chats, contacts & recent history immediately upon connect!
  sock.ev.on('messaging-history.set', ({ chats, contacts, messages }) => {
    for (const c of contacts || []) {
      if (c?.id) s.contacts.set(c.id, { name: c.name || '', notify: c.notify || '' });
    }
    for (const ch of chats || []) {
      const jid = ch?.id;
      if (!jid || jid === 'status@broadcast' || jid.endsWith('@newsletter')) continue;
      const ts = Number(ch.conversationTimestamp?.low ?? ch.conversationTimestamp ?? 0) * 1000;
      const existing = s.chats.get(jid) || { jid, name: resolveName(s, jid, ch.name || ''), lastText: '', lastTs: ts, unread: Number(ch.unreadCount || 0) };
      if (ch.name) existing.name = ch.name;
      if (ts > (existing.lastTs || 0)) existing.lastTs = ts;
      s.chats.set(jid, existing);
    }
    for (const msg of messages || []) {
      ingestMessage(s, msg, false);
    }
    scheduleSaveStore(s);
    notifySalChat(uid, { event: 'history_synced', chat_count: s.chats.size });
  });

  sock.ev.on('contacts.upsert', contacts => {
    for (const c of contacts || []) {
      if (!c?.id) continue;
      s.contacts.set(c.id, { name: c.name || '', notify: c.notify || '' });
      const ch = s.chats.get(c.id);
      if (ch && (c.name || c.notify)) {
        ch.name = c.name || c.notify;
      }
    }
    scheduleSaveStore(s);
  });

  sock.ev.on('chats.upsert', chats => {
    for (const ch of chats || []) {
      const jid = ch?.id;
      if (!jid || jid === 'status@broadcast' || jid.endsWith('@newsletter')) continue;
      const ts = Number(ch.conversationTimestamp?.low ?? ch.conversationTimestamp ?? 0) * 1000;
      const existing = s.chats.get(jid) || { jid, name: resolveName(s, jid, ch.name || ''), lastText: '', lastTs: ts, unread: Number(ch.unreadCount || 0) };
      if (ch.name) existing.name = ch.name;
      if (ts > (existing.lastTs || 0)) existing.lastTs = ts;
      s.chats.set(jid, existing);
    }
    scheduleSaveStore(s);
    notifySalChat(uid, { event: 'chats_updated' });
  });

  sock.ev.on('chats.update', updates => {
    for (const ch of updates || []) {
      const jid = ch?.id;
      if (!jid || jid === 'status@broadcast' || jid.endsWith('@newsletter')) continue;
      const ts = Number(ch.conversationTimestamp?.low ?? ch.conversationTimestamp ?? 0) * 1000;
      const existing = s.chats.get(jid) || { jid, name: resolveName(s, jid, ch.name || ''), lastText: '', lastTs: ts, unread: Number(ch.unreadCount || 0) };
      if (ch.name) existing.name = ch.name;
      if (ts > (existing.lastTs || 0)) existing.lastTs = ts;
      if (typeof ch.unreadCount === 'number') existing.unread = ch.unreadCount;
      s.chats.set(jid, existing);
    }
    scheduleSaveStore(s);
  });

  sock.ev.on('messages.upsert', ({ messages }) => {
    for (const msg of messages || []) {
      ingestMessage(s, msg, true);
    }
  });

  if (pairPhone && !state.creds?.registered) {
    const ready = await Promise.race([
      wsReadyPromise,
      new Promise(r => setTimeout(() => r(!closedEarly), 8000)),
    ]);
    if (!ready || closedEarly || s.sock !== sock) {
      throw new Error(closeReasonText || 'WhatsApp-Verbindung wurde vor Code-Abruf geschlossen. Bitte erneut versuchen.');
    }
    const code = await sock.requestPairingCode(pairPhone);
    s.pairingCode = code.match(/.{1,4}/g)?.join('-') || code;
    s.status = 'pairing';
    s.connecting = false;
  }

  return s;
}

app.get('/session/:uid/status', (req, res) => {
  const s = ensureSessionStore(req.params.uid);
  const authDir = path.join(AUTH_ROOT, String(req.params.uid));
  if (s.status === 'disconnected' && fs.existsSync(path.join(authDir, 'creds.json'))) {
    try {
      const parsed = JSON.parse(fs.readFileSync(path.join(authDir, 'creds.json'), 'utf8'));
      if (parsed?.registered) {
        startSession(req.params.uid).catch(() => {});
      }
    } catch (_) {}
  }
  res.json({
    bridge_available: true,
    status: s.status,
    qr_data_url: s.qrDataUrl,
    pairing_code: s.pairingCode,
    phone: s.phone,
    name: s.name,
    chat_count: s.chats.size,
    last_error: s.lastError || '',
  });
});

app.post('/session/:uid/start', async (req, res) => {
  try {
    const s = await startSession(req.params.uid, '', { force: true, clearIfUnregistered: true, refreshVersion: true });
    for (let i = 0; i < 50 && !s.qrDataUrl && s.status !== 'connected' && s.status !== 'disconnected'; i++) {
      await new Promise(r => setTimeout(r, 200));
    }
    res.json({
      bridge_available: true,
      status: s.status,
      qr_data_url: s.qrDataUrl,
      phone: s.phone,
      name: s.name,
      last_error: s.lastError || '',
    });
  } catch (err) {
    res.status(500).json({ error: String(err?.message || err) });
  }
});

app.post('/session/:uid/pair-code', async (req, res) => {
  try {
    const phone = String(req.body?.phone || '').replace(/[^0-9]/g, '');
    if (phone.length < 8) return res.status(400).json({ error: 'Ungültige Telefonnummer.' });
    const authDir = path.join(AUTH_ROOT, String(req.params.uid));
    fs.rmSync(authDir, { recursive: true, force: true });
    const s = await startSession(req.params.uid, phone, { force: true, refreshVersion: true });
    res.json({
      bridge_available: true,
      status: s.status,
      pairing_code: s.pairingCode,
    });
  } catch (err) {
    res.status(500).json({ error: String(err?.message || err) });
  }
});

app.post('/session/:uid/logout', async (req, res) => {
  const uid = req.params.uid;
  const s = ensureSessionStore(uid);
  try {
    if (s.sock) await s.sock.logout().catch(() => {});
  } catch (_) {}
  s.sock = null;
  s.status = 'disconnected';
  s.qrDataUrl = '';
  s.pairingCode = '';
  s.phone = '';
  s.name = '';
  s.contacts.clear();
  s.chats.clear();
  s.messages.clear();
  fs.rmSync(path.join(AUTH_ROOT, String(uid)), { recursive: true, force: true });
  res.json({ ok: true });
});

app.get('/session/:uid/chats', (req, res) => {
  const s = ensureSessionStore(req.params.uid);
  const chats = [...s.chats.values()].sort((a, b) => (b.lastTs || 0) - (a.lastTs || 0));
  res.json({ chats });
});

app.get('/session/:uid/avatar', async (req, res) => {
  const s = ensureSessionStore(req.params.uid);
  const jid = String(req.query.jid || '').trim();
  if (!jid || !s.sock || s.status !== 'connected') return res.status(404).end();

  const cached = s.avatars.get(jid);
  const now = Date.now();
  if (cached && cached.expiresAt > now) {
    if (!cached.buf) return res.status(404).end();
    res.setHeader('Content-Type', cached.ctype || 'image/jpeg');
    res.setHeader('Cache-Control', 'private, max-age=1800');
    return res.send(cached.buf);
  }

  try {
    let url = '';
    try {
      url = await s.sock.profilePictureUrl(jid, 'image');
    } catch (_) {
      url = await s.sock.profilePictureUrl(jid, 'preview').catch(() => '');
    }
    if (!url) {
      s.avatars.set(jid, { buf: null, expiresAt: now + 10 * 60 * 1000 });
      return res.status(404).end();
    }
    const imgResp = await fetch(url, { signal: AbortSignal.timeout(6000) });
    if (!imgResp.ok) {
      s.avatars.set(jid, { buf: null, expiresAt: now + 5 * 60 * 1000 });
      return res.status(404).end();
    }
    const buf = Buffer.from(await imgResp.arrayBuffer());
    const ctype = imgResp.headers.get('content-type') || 'image/jpeg';
    s.avatars.set(jid, { buf, ctype, expiresAt: now + 30 * 60 * 1000 });
    res.setHeader('Content-Type', ctype);
    res.setHeader('Cache-Control', 'private, max-age=1800');
    return res.send(buf);
  } catch (_) {
    s.avatars.set(jid, { buf: null, expiresAt: now + 10 * 60 * 1000 });
    return res.status(404).end();
  }
});

app.get('/session/:uid/messages', (req, res) => {
  const s = ensureSessionStore(req.params.uid);
  const jid = String(req.query.jid || '');
  const chat = s.chats.get(jid);
  if (chat) chat.unread = 0;
  res.json({ messages: s.messages.get(jid) || [] });
});

app.post('/session/:uid/send', async (req, res) => {
  const s = ensureSessionStore(req.params.uid);
  if (!s.sock || s.status !== 'connected') {
    return res.status(409).json({ error: 'WhatsApp ist nicht verbunden.' });
  }
  let jid = String(req.body?.jid || '').trim();
  if (jid && !jid.includes('@')) {
    jid = jid.replace(/[^0-9]/g, '') + '@s.whatsapp.net';
  }
  const body = String(req.body?.body || '').trim();
  if (!jid || !body) return res.status(400).json({ error: 'Empfänger oder Text fehlt.' });
  try {
    const sent = await s.sock.sendMessage(jid, { text: body });
    const ts = Date.now();
    const item = { id: sent?.key?.id || `${ts}`, jid, fromMe: true, senderName: 'Du', body, ts };
    const list = s.messages.get(jid) || [];
    list.push(item);
    s.messages.set(jid, list);
    const existing = s.chats.get(jid) || { jid, name: resolveName(s, jid), lastText: '', lastTs: 0, unread: 0 };
    existing.lastText = body.slice(0, 100);
    existing.lastTs = ts;
    s.chats.set(jid, existing);
    scheduleSaveStore(s);
    res.json({ ok: true, message: item, jid });
  } catch (err) {
    res.status(500).json({ error: String(err?.message || err) });
  }
});

app.listen(3001, '0.0.0.0', () => {
  console.log('SAL Chat WhatsApp Bridge listening on :3001');
  // Automatically restore all logged-in WhatsApp sessions on container startup (24/7 persistent login)
  try {
    for (const entry of fs.readdirSync(AUTH_ROOT, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const credsFile = path.join(AUTH_ROOT, entry.name, 'creds.json');
      if (!fs.existsSync(credsFile)) continue;
      try {
        const parsed = JSON.parse(fs.readFileSync(credsFile, 'utf8'));
        if (parsed?.registered) {
          console.log(`Auto-restoring persistent WhatsApp session for user ${entry.name}`);
          startSession(entry.name).catch(err => console.warn(`Auto-restore ${entry.name} failed:`, err?.message || err));
        }
      } catch (_) {}
    }
  } catch (_) {}
});
