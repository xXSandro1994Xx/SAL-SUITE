/* SAL Chat — Zero-Reload Modern SPA Controller (AJAX, WebSockets, Inline Editing, Groups, Threads & Calls) */
'use strict';

(() => {
  const el = id => document.getElementById(id);

  const QUICK_EMOJIS = ['👍', '❤️', '😂', '😮', '😢', '🎉', '🔥', '👏', '🙌', '✨', '🎵', '🎬'];
  const REACTION_BAR = ['👍', '❤️', '😂', '😮', '😢', '🎉'];

  const state = {
    authenticated: false,
    publicSettings: {},
    me: null,
    identities: [],
    contacts: [],
    rooms: [],
    spaces: [],
    inboxes: [],
    railMode: 'all',      // 'all' | 'favorites' | 'rooms' | 'space:<id>' | 'inbox:<id>'
    filterPill: 'all',    // 'all' | 'unread' | 'groups' | 'own'
    searchQuery: '',
    activeConv: null,     // { scope: 'direct'|'room', id: number }
    messages: [],
    hasMoreMessages: false,
    replyTo: null,        // { id, sender_name, body }
    pendingAttachment: null, // { filename, mime, content_b64 }
    editingMessageId: null,
    drawerOpen: false,
    drawerTab: 'info',    // 'info' | 'threads'
    drawerProfileMode: 'conv', // 'conv' | 'me'
    threads: [],
    activeThread: null,
    threadMessages: [],
    typingUsers: new Map(),
    lastTypingSent: 0,
    seq: 0,
    ws: null,
    wsConnected: false,
    pollTimer: null,
    registering: false,
    installPrompt: null,
    mediaRecorder: null,
    audioChunks: [],
    adminTab: 'users',
  };

  // -------------------------------------------------------------------------
  // Utilities & API Client
  // -------------------------------------------------------------------------
  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function linkify(text) {
    const safe = esc(text);
    return safe.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  }

  function extractFirstUrl(text) {
    const m = String(text || '').match(/https?:\/\/[^\s<>"']+/i);
    return m ? m[0].replace(/[.,!?;:)]+$/, '') : '';
  }

  const linkPreviewCache = new Map();
  let activeVoiceAudio = null;

  function fmtSec(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '0:00';
    const s = Math.floor(sec);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  function createVoicePlayer(m) {
    const wrap = document.createElement('div');
    wrap.className = 'voice-msg';

    const avWrap = document.createElement('div');
    avWrap.className = 'voice-avatar-wrap';
    const avSrc = m.sender_avatar || (m.is_mine && state.me?.avatar) || '';
    const senderName = m.sender_name || (m.is_mine && state.me?.name) || 'S';
    const avEl = avSrc
      ? Object.assign(document.createElement('img'), { src: avSrc, alt: '' })
      : Object.assign(document.createElement('span'), { className: 'avatar', textContent: senderName.slice(0, 2).toUpperCase() });
    const mic = document.createElement('span');
    mic.className = 'voice-mic-badge';
    mic.textContent = '🎤';
    avWrap.append(avEl, mic);

    const playBtn = document.createElement('button');
    playBtn.type = 'button';
    playBtn.className = 'voice-play-btn';
    playBtn.textContent = '▶';
    playBtn.setAttribute('aria-label', 'Sprachnachricht abspielen');

    const trackCol = document.createElement('div');
    trackCol.className = 'voice-track-col';

    const waveWrap = document.createElement('div');
    waveWrap.className = 'voice-wave-wrap';
    const barHeights = [30, 55, 40, 82, 65, 95, 48, 76, 88, 44, 70, 92, 58, 84, 62, 74, 42, 86, 68, 52, 78, 46, 64, 34];
    const bars = barHeights.map(pct => {
      const b = document.createElement('span');
      b.className = 'voice-wave-bar';
      b.style.height = pct + '%';
      waveWrap.append(b);
      return b;
    });
    const dot = document.createElement('span');
    dot.className = 'voice-wave-dot';
    dot.style.left = '0%';
    waveWrap.append(dot);

    const timeRow = document.createElement('div');
    timeRow.className = 'voice-time-row';
    const durLabel = document.createElement('span');
    durLabel.textContent = '0:00';
    timeRow.append(durLabel);
    trackCol.append(waveWrap, timeRow);

    const audio = new Audio(m.attachment.url);
    audio.preload = 'metadata';

    function setWaveProgress(frac) {
      const clamped = Math.max(0, Math.min(1, frac));
      dot.style.left = (clamped * 100).toFixed(1) + '%';
      const activeCount = Math.round(clamped * bars.length);
      bars.forEach((b, i) => b.classList.toggle('is-played', i < activeCount));
    }

    audio.addEventListener('loadedmetadata', () => {
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        durLabel.textContent = fmtSec(audio.duration);
      }
    });
    audio.addEventListener('timeupdate', () => {
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        const frac = audio.currentTime / audio.duration;
        setWaveProgress(frac);
        durLabel.textContent = audio.paused ? fmtSec(audio.duration) : fmtSec(audio.currentTime);
      }
    });
    audio.addEventListener('ended', () => {
      playBtn.textContent = '▶';
      setWaveProgress(0);
      if (Number.isFinite(audio.duration) && audio.duration > 0) durLabel.textContent = fmtSec(audio.duration);
    });
    audio.addEventListener('pause', () => { playBtn.textContent = '▶'; });
    audio.addEventListener('play', () => {
      if (activeVoiceAudio && activeVoiceAudio !== audio) {
        try { activeVoiceAudio.pause(); } catch (_) {}
      }
      activeVoiceAudio = audio;
      playBtn.textContent = '⏸';
    });

    playBtn.onclick = () => {
      if (audio.paused) audio.play().catch(() => {});
      else audio.pause();
    };
    waveWrap.onclick = ev => {
      if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
      const rect = waveWrap.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      audio.currentTime = frac * audio.duration;
      setWaveProgress(frac);
    };

    wrap.append(avWrap, playBtn, trackCol);
    return wrap;
  }

  async function attachLinkPreview(bubble, rawUrl, insertBeforeNode) {
    if (!rawUrl || !bubble) return;
    let info = linkPreviewCache.get(rawUrl);
    if (!info) {
      try {
        info = await api('/api/link-preview?url=' + encodeURIComponent(rawUrl));
        linkPreviewCache.set(rawUrl, info);
      } catch (_) {
        return;
      }
    }
    if (!info || (!info.title && !info.description && !info.image)) return;
    const card = document.createElement('a');
    card.className = 'link-preview-card';
    card.href = rawUrl;
    card.target = '_blank';
    card.rel = 'noopener noreferrer';
    if (info.image) {
      const img = document.createElement('img');
      img.className = 'link-preview-img';
      img.src = info.image;
      img.loading = 'lazy';
      img.alt = '';
      img.onerror = () => img.remove();
      card.append(img);
    }
    const body = document.createElement('div');
    body.className = 'link-preview-body';
    if (info.title) {
      const t = document.createElement('div');
      t.className = 'link-preview-title';
      t.textContent = info.title;
      body.append(t);
    }
    if (info.description) {
      const d = document.createElement('div');
      d.className = 'link-preview-desc';
      d.textContent = info.description;
      body.append(d);
    }
    const dom = document.createElement('div');
    dom.className = 'link-preview-domain';
    dom.textContent = info.domain || '';
    body.append(dom);
    card.append(body);
    if (insertBeforeNode && insertBeforeNode.parentNode === bubble) {
      bubble.insertBefore(card, insertBeforeNode);
    } else {
      bubble.prepend(card);
    }
  }

  function formatShortTime(isoStr) {
    if (!isoStr) return '';
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    return sameDay
      ? d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })
      : d.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit' });
  }

  function formatDateLabel(isoStr) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return 'Heute';
    return d.toLocaleDateString('de-DE', { weekday: 'short', day: '2-digit', month: 'long', year: 'numeric' });
  }

  function toast(msg, isError = false) {
    const box = el('toastContainer');
    const item = document.createElement('div');
    item.className = 'toast' + (isError ? ' is-error' : '');
    item.textContent = msg;
    box.append(item);
    setTimeout(() => item.remove(), 3400);
  }

  async function api(path, options = {}) {
    const opts = {
      method: options.method || 'GET',
      credentials: 'same-origin',
      headers: { ...(options.headers || {}) },
    };
    if (options.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(options.body);
    }
    const context = state.authenticated && state.me ? `${state.me.owner_id}:${state.me.id}` : null;
    if (contextReloading) throw new Error('Profil wird gewechselt.');
    if (context && path !== '/api/bootstrap') opts.headers['X-SAL-Profile-Context'] = context;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), path === "/api/auth/suite-finish" ? 25000 : 45000);
    opts.signal = controller.signal;
    let res, data;
    try {
      res = await fetch('.' + path, opts);
      data = await res.json().catch(err => { if (controller.signal.aborted) throw err; return {}; });
    } catch (err) {
      if (controller.signal.aborted) throw new Error("Zeitlimit erreicht. Bitte erneut versuchen.");
      throw err;
    } finally { clearTimeout(timer); }
    if (res.status === 409 && data.detail === 'SAL_PROFILE_CONTEXT_CHANGED') {
      reloadProfileContext();
      throw new Error('Profil wurde gewechselt.');
    }
    if (contextReloading || (context && path !== '/api/bootstrap' && context !== `${state.me?.owner_id}:${state.me?.id}`)) throw new Error('Veraltete Profilanfrage.');
    if (!res.ok) {
      if (res.status === 401 && state.authenticated) {
        void checkSessionContext();
      }
      throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function avatarHtml(item, sizeCls = '', isGroup = false) {
    const label = ((item?.name || '?').trim().slice(0, 2) || '?').toUpperCase();
    const cls = `avatar ${sizeCls} ${isGroup ? 'avatar-group' : ''}`.trim();
    const dot = (!isGroup && item?.online) ? '<span class="status-dot"></span>' : '';
    if (item?.avatar) {
      return `<span class="${cls}"><img src="${esc(item.avatar)}" alt="" loading="lazy">${dot}</span>`;
    }
    return `<span class="${cls}">${esc(label)}${dot}</span>`;
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('Datei konnte nicht gelesen werden.'));
      reader.readAsDataURL(file);
    });
  }

  // -------------------------------------------------------------------------
  // User Design & Sizing Customization (Live 0ms + AJAX Sync)
  // -------------------------------------------------------------------------
  const DEFAULT_UI_PREFS = {
    theme: 'light',
    font_scale: 100,
    sidebar_width: 345,
    density: 'standard',
    accent: '#2563eb',
    bubble_style: 'rounded',
    chat_background: 'plain',
    bubble_color: 'accent',
  };
  let uiPrefs = { ...DEFAULT_UI_PREFS };
  let uiPrefsSaveTimer = null;
  let studioTab = 'profile';

  function applyUiPrefs(prefs, persistServer = false) {
    uiPrefs = { ...DEFAULT_UI_PREFS, ...uiPrefs, ...(prefs || {}) };
    const root = document.documentElement;
    const theme = uiPrefs.theme === 'system' ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : (['light', 'dark', 'midnight'].includes(uiPrefs.theme) ? uiPrefs.theme : 'light');
    root.style.colorScheme = theme === 'light' ? 'light' : 'dark';
    root.dataset.chatBackground = ['plain','dots','grid','waves'].includes(uiPrefs.chat_background) ? uiPrefs.chat_background : 'plain';
    root.dataset.bubbleColor = uiPrefs.bubble_color === 'neutral' ? 'neutral' : 'accent';
    root.setAttribute('data-theme', theme);
    el('themeToggle').textContent = theme === 'light' ? '🌙' : '☀️';

    const scale = Math.min(135, Math.max(85, Number(uiPrefs.font_scale) || 100));
    root.style.setProperty('--ui-font-size', (15.5 * (scale / 100)).toFixed(2) + 'px');

    const sbw = Math.min(460, Math.max(280, Number(uiPrefs.sidebar_width) || 345));
    root.style.setProperty('--sidebar-w', sbw + 'px');

    const densityMap = {
      compact: ['7px', '11px'],
      standard: ['11px', '15px'],
      spacious: ['15px', '19px'],
    };
    const [py, px] = densityMap[uiPrefs.density] || densityMap.standard;
    root.style.setProperty('--msg-pad-y', py);
    root.style.setProperty('--msg-pad-x', px);

    const accent = /^#[0-9a-fA-F]{6}$/.test(uiPrefs.accent || '') ? uiPrefs.accent : '#2563eb';
    if (!root.hasAttribute('data-platform')) {
      root.style.setProperty('--accent', accent);
      root.style.setProperty('--accent-hover', accent);
      root.style.setProperty('--bubble-mine', accent);
      const rgb = [1,3,5].map(i => parseInt(accent.slice(i,i+2),16)/255).map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4);
      const lum = .2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2];
      root.style.setProperty('--bubble-mine-text', lum > .179 ? '#000000' : '#ffffff');
      root.style.setProperty('--accent-soft', accent + '22');
    }

    if (uiPrefs.bubble_style === 'pill') {
      root.style.setProperty('--bubble-radius', '26px');
      root.style.setProperty('--msg-max-w', '760px');
    } else if (uiPrefs.bubble_style === 'sharp') {
      root.style.setProperty('--bubble-radius', '8px');
      root.style.setProperty('--msg-max-w', '760px');
    } else if (uiPrefs.bubble_style === 'wide') {
      root.style.setProperty('--bubble-radius', '14px');
      root.style.setProperty('--msg-max-w', '1120px');
    } else {
      root.style.setProperty('--bubble-radius', '17px');
      root.style.setProperty('--msg-max-w', '760px');
    }

    try { localStorage.setItem('sal_chat_ui_prefs', JSON.stringify(uiPrefs)); } catch (_) {}
    if (persistServer && state.authenticated) {
      clearTimeout(uiPrefsSaveTimer);
      uiPrefsSaveTimer = setTimeout(() => {
        api('/api/profile/ui-prefs', { method: 'PATCH', body: uiPrefs }).catch(() => {});
      }, 350);
    }
  }

  let pendingOpenContact = null;

  function openContactByHint(hint) {
    if (!hint || typeof hint !== 'object') return false;
    if (!state.authenticated || !state.contacts.length) {
      pendingOpenContact = hint;
      return false;
    }
    const plat = String(hint.platform || '').toLowerCase();
    const extId = Number(hint.externalId || 0);
    const rawName = String(hint.name || '').trim();
    const rawHandle = String(hint.handle || '').replace(/^@/, '').trim();
    const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    const nName = norm(rawName);
    const nHandle = norm(rawHandle);

    let match = null;
    if (plat && extId > 0) {
      match = state.contacts.find(c =>
        (c.external_platform === plat && Number(c.external_id || 0) === extId) ||
        (c.platform_links && Number(c.platform_links[plat] || 0) === extId)
      );
    }
    if (!match && rawHandle) {
      const hLow = rawHandle.toLowerCase();
      match = state.contacts.find(c =>
        String(c.handle || '').replace(/^@/, '').toLowerCase() === hLow ||
        String(c.name || '').toLowerCase() === hLow
      );
    }
    if (!match && rawName) {
      const nLow = rawName.toLowerCase();
      match = state.contacts.find(c => String(c.name || '').toLowerCase() === nLow);
    }
    if (!match && (nName || nHandle)) {
      match = state.contacts.find(c => {
        const cn = norm(c.name);
        const ch = norm(c.handle);
        return (nName && (cn === nName || (cn && (cn.includes(nName) || nName.includes(cn))))) ||
               (nHandle && (ch === nHandle || cn === nHandle));
      });
    }
    if (match) {
      openConversation('direct', match.id);
      return true;
    }
    const q = rawName || rawHandle;
    if (q && el('sidebarSearch')) {
      closeConversation();
      el('sidebarSearch').value = q;
      state.searchQuery = q;
      renderSidebarList();
    }
    return false;
  }

  function initEmbedMode() {
    const qp = new URLSearchParams(location.search);
    const isEmbed = qp.get('embed') === '1';
    const plat = qp.get('platform') || '';
    const forcedTheme = qp.get('theme') || '';
    if (isEmbed) {
      document.documentElement.classList.add('is-embed');
    } else {
      const apkBanner = el('apkDownloadBanner');
      const isApp = /SALChatAndroid/i.test(navigator.userAgent || '');
      const isMobile = window.innerWidth <= 900 || /Android|Mobile/i.test(navigator.userAgent || '');
      let dismissedUntil = 0;
      try { dismissedUntil = Number(localStorage.getItem('sal_chat_apk_dismissed') || 0); } catch (_) {}
      if (apkBanner && !isApp && isMobile && Date.now() > dismissedUntil) {
        apkBanner.hidden = false;
        const closeBtn = el('apkBannerClose');
        if (closeBtn) {
          closeBtn.onclick = () => {
            apkBanner.hidden = true;
            try { localStorage.setItem('sal_chat_apk_dismissed', String(Date.now() + 7 * 86400 * 1000)); } catch (_) {}
          };
        }
      }
    }
    if (['video', 'social', 'music'].includes(plat)) {
      document.documentElement.setAttribute('data-platform', plat);
    }
    if (['light', 'dark', 'midnight'].includes(forcedTheme)) {
      applyUiPrefs({ theme: forcedTheme }, false);
    }
    window.addEventListener('message', ev => {
      if (ev.source !== window.parent || !ev.data || typeof ev.data !== 'object') return;
      if (ev.data.type === 'sal-chat-theme' && ['light', 'dark', 'midnight'].includes(ev.data.theme)) {
        applyUiPrefs({ theme: ev.data.theme }, false);
      }
      if (ev.data.type === 'sal-chat-open-contact') {
        openContactByHint(ev.data);
      }
    });
  }

  function notifyHostUnread(count) {
    if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({ type: 'sal-chat-unread', count: Number(count) || 0 }, '*');
      } catch (_) {}
    }
  }

  function notifyHostReady() {
    if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({ type: 'sal-chat-ready' }, '*');
      } catch (_) {}
    }
  }

  function initTheme() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem('sal_chat_ui_prefs') || '{}'); } catch (_) {}
    applyUiPrefs(saved, false);
    initEmbedMode();
    const systemTheme = window.matchMedia('(prefers-color-scheme: dark)');
    const onSystemTheme = () => { if (uiPrefs.theme === 'system') applyUiPrefs({}, false); };
    if (systemTheme.addEventListener) systemTheme.addEventListener('change', onSystemTheme);
    else if (systemTheme.addListener) systemTheme.addListener(onSystemTheme);
    el('themeToggle').onclick = () => {
      const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
      applyUiPrefs({ theme: next }, true);
    };
  }

  // -------------------------------------------------------------------------
  // Bootstrap & Authentication (Zero Reload)
  // -------------------------------------------------------------------------
  async function finishSuiteSsoIfPresent() {
    if (!location.hash.includes('suite_ticket=')) return;
    const params = new URLSearchParams(location.hash.slice(1));
    const ticket = params.get('suite_ticket');
    if (!ticket) return;
    try {
      const result = await api('/api/auth/suite-finish', { method: 'POST', body: { ticket } });
      if (result && result.native_return) {
        const link = document.createElement('a');
        link.href = 'salchat://sso/complete';
        link.textContent = 'SAL Chat App öffnen';
        link.style.cssText = 'position:fixed;bottom:20px;left:50%;transform:translateX(-50%);z-index:2147483647;padding:14px 22px;background:#2563eb;color:white;border-radius:12px;text-decoration:none';
        document.body.appendChild(link);
        window.location.href = link.href;
      }
      window.history.replaceState(null, '', location.pathname + location.search);
      toast('Mit SAL Suite angemeldet.');
    } catch (err) {
      window.history.replaceState(null, '', location.pathname + location.search);
      throw new Error('SAL Suite Anmeldung: ' + (err.name === 'TimeoutError' ? 'Zeitlimit erreicht. Bitte neu anmelden.' : err.message));
    }
  }

  async function loadBootstrap(preserveActive = true) {
    const data = await api('/api/bootstrap');
    state.publicSettings = data.public_settings || {};
    state.seq = Math.max(state.seq, Number(data.seq || 0));

    if (typeof data.authenticated !== "boolean") throw new Error("Ungültige Sitzungsantwort. Bitte erneut laden.");
    if (!data.authenticated) {
      handleLoggedOut();
      return;
    }

    state.authenticated = true;
    state.me = data.me;
    applyLocalLayout();
    window.SALCryptoText?.device(Number(state.me.id), api).then(() => { if(window.SALCryptoFiles?.seal && window.SALCryptoRecovery?.show && window.SALCryptoText?.sealRoom) return api("/api/security/client-status", {method:"POST", headers:{"X-SAL-Crypto-Client":"5B4/6A"}}); }).catch(err => console.warn(err));
    window.SALCrypto?.prepare(state.me, api).catch(err => console.warn("SAL Crypto:", err.message));
    state.identities = data.identities || [];
    state.contacts = data.contacts || [];
    // Optional address book must not block initial rendering.
    window.SALContactLinks?.load().then(() => { if (state.authenticated) renderSidebarList(); }).catch(err => console.warn('[SAL Chat] contacts', err));
    state.rooms = data.rooms || [];
    state.spaces = data.spaces || [];
    state.inboxes = data.inboxes || [];
    if (data.ui_prefs && Object.keys(data.ui_prefs).length) {
      applyUiPrefs(data.ui_prefs, false);
    }

    el('authView').hidden = true;
    el('appWorkspace').hidden = false;
    el('connStatus').hidden = false;
    el('designBtn').hidden = false;
    el('profileMenuWrap').hidden = false;
    el('adminToggleBtn').hidden = !state.me.chat_admin;
    el('identityBar').hidden = true;

    renderTopIdentityBar();
    renderNavRail();
    renderSidebarList();
    loadStatuses();
    notifyHostReady();
    if (pendingOpenContact) {
      const hint = pendingOpenContact;
      pendingOpenContact = null;
      openContactByHint(hint);
    }

    if (preserveActive && state.activeConv) {
      const stillValid = state.activeConv.scope === 'room'
        ? state.rooms.some(r => r.id === state.activeConv.id)
        : state.contacts.some(c => c.id === state.activeConv.id);
      if (stillValid) {
        updateConversationHeader();
        if (state.drawerOpen) renderRightDrawer();
      } else {
        closeConversation();
      }
    }

    connectWebSocket();
    startEventPolling();
    window.SALCalls?.init({
      api,
      getMe: () => state.me,
      toast,
      onCallListChanged: () => {
        renderSidebarList();
        updateActiveCallBanner();
      },
    });

    handleDeepLinkConnect();
  }

  function handleLoggedOut() {
    window.SALPhone?.close();
    historyGeneration++;
    el('drawerHistoryPane')?.replaceChildren();
    el('drawerMediaPane')?.replaceChildren();
    closeMedia();
    window.SALContactLinks?.clear();
    state.authenticated = false;
    state.me = null;
    if (state.ws) { try { state.ws.close(); } catch (_) {} state.ws = null; }
    el('appWorkspace').hidden = true;
    el('adminDrawer').hidden = true;
    el('connStatus').hidden = true;
    el('designBtn').hidden = true;
    el('profileMenuWrap').hidden = true;
    el('profileDropdown').hidden = true;
    el('adminToggleBtn').hidden = true;
    el('identityBar').hidden = true;
    el('authView').hidden = false;
    const ssoEnforced = Boolean(state.publicSettings.sso_enforced);
    const allowLocalAdmin = Boolean(state.publicSettings.sso_allow_local_admin);
    const suiteEnabled = Boolean(state.publicSettings.suite_enabled);
    el('suiteSsoLink').hidden = !suiteEnabled;
    const isLocalAdminMode = new URLSearchParams(location.search).get('local_admin') === '1';
    if (ssoEnforced && suiteEnabled && (!allowLocalAdmin || !isLocalAdminMode) && !sessionStorage.getItem('sal_chat_sso_tried')) {
      sessionStorage.setItem('sal_chat_sso_tried', String(Date.now()));
      window.location.href = './api/auth/suite-start';
      return;
    }
    const hideLocal = ssoEnforced && !allowLocalAdmin;
    const authForm = el('authForm');
    if (authForm) authForm.hidden = hideLocal;
    const divider = document.querySelector('#authView .auth-divider');
    if (divider) divider.hidden = hideLocal;
    const footerActions = document.querySelector('#authView .auth-footer-actions');
    if (footerActions) footerActions.hidden = ssoEnforced;
  }

  function handleDeepLinkConnect() {
    if (!location.hash.startsWith('#connect?')) return;
    const params = new URLSearchParams(location.hash.slice('#connect?'.length));
    const targetExt = Number(params.get('target') || 0);
    const source = params.get('source') || '';
    window.history.replaceState(null, '', location.pathname);
    if (targetExt > 0) {
      const match = state.contacts.find(c => c.external_platform === source && Number(c.external_id) === targetExt);
      if (match) openConversation('direct', match.id);
    }
  }

  // -------------------------------------------------------------------------
  // Top Multi-Identity Switcher (Instant AJAX Switch)
  // -------------------------------------------------------------------------
  function renderTopIdentityBar() {
    const me = state.me;
    if (!me) return;
    el('myTopName').textContent = me.name;
    el('myTopAvatar').innerHTML = me.avatar
      ? `<img src="${esc(me.avatar)}" alt="">`
      : esc(me.name.slice(0, 2).toUpperCase());

    const bar = el('identityBar');
    bar.replaceChildren(...state.identities.map(ident => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ident-circle' + (ident.active ? ' is-active' : '');
      btn.title = `${ident.name} (${ident.type}) – Klicken zum Wechseln`;
      btn.innerHTML = ident.avatar
        ? `<img src="${esc(ident.avatar)}" alt="">`
        : esc((ident.name || '?').slice(0, 2).toUpperCase());
      btn.onclick = async () => {
        if (ident.active) return;
        try {
          await api('/api/identities/switch', { method: 'POST', body: { identity_id: ident.id } });
          state.activeConv = null;
          closeConversation();
          await loadBootstrap(false);
          if (state.railMode === 'addressbook') window.SALFeatures?.openAddressBookStage();
          if (state.railMode === 'email') window.SALFeatures?.openEmailStage();
          if (state.ws && state.ws.readyState === WebSocket.OPEN) {
            state.ws.send(JSON.stringify({ type: 'rebind' }));
          }
          toast(`Gewechselt zu ${ident.name}`);
        } catch (err) {
          toast(err.message, true);
        }
      };
      return btn;
    }));
  }

  function toggleProfileDropdown(forceOpen = null) {
    const dd = el('profileDropdown');
    const nextOpen = forceOpen !== null ? forceOpen : dd.hidden;
    dd.hidden = !nextOpen;
    el('myProfileBtn').setAttribute('aria-expanded', String(nextOpen));
    if (nextOpen) renderProfileDropdown();
  }

  function renderProfileDropdown() {
    const me = state.me;
    const dd = el('profileDropdown');
    if (!me || !dd) return;

    dd.innerHTML = `
      <div class="pd-head">
        ${avatarHtml(me, 'avatar-sm')}
        <div class="pd-head-meta">
          <strong>${esc(me.name)}</strong>
          <small class="muted">${me.handle ? '@' + esc(me.handle) + ' · ' : ''}${esc((me.badges || []).join(' · '))}</small>
        </div>
      </div>

      <button type="button" class="pd-item" id="pdEditProfileBtn">
        <span>✏️ Profil bearbeiten</span>
        <span class="muted">→</span>
      </button>
      <button type="button" class="pd-item" id="pdAddressBookBtn">
        <span>📇 Adressbuch &amp; CardDAV</span>
        <span class="muted">→</span>
      </button>
      <button type="button" class="pd-item" id="pdEmailBtn">
        <span>✉️ E-Mail Postfächer</span>
        <span class="muted">→</span>
      </button>

      <button type="button" class="pd-item" id="pdPrivacyBtn"><span>⚙ Privatsphäre &amp; Benachrichtigungen</span><span class="muted">→</span></button>
      <button type="button" class="pd-item" id="pdCryptoBtn"><span>🔐 Sicherheit &amp; Verschlüsselung</span><span class="muted">→</span></button>
      <div class="pd-divider"></div>
      <div class="pd-section-label">Channel · Fanpage · Artist wechseln</div>
      <div class="pd-ident-list" id="pdIdentList"></div>

      ${me.chat_admin ? `
        <div class="pd-divider"></div>
        <button type="button" class="pd-item" id="pdAdminBtn">
          <span>⚙ Admin-Panel</span>
          <span class="badge-pill">Admin</span>
        </button>
      ` : ''}

      <div class="pd-divider"></div>
      <button type="button" class="pd-item danger-text" id="pdLogoutBtn">
        <span>⎋ Abmelden</span>
      </button>
    `;

    dd.querySelector('#pdEditProfileBtn').onclick = () => {
      toggleProfileDropdown(false);
      openStudioModal('profile');
    };
    dd.querySelector('#pdAddressBookBtn').onclick = () => {
      toggleProfileDropdown(false);
      activateRailMode('addressbook');
    };
    dd.querySelector('#pdEmailBtn').onclick = () => {
      toggleProfileDropdown(false);
      openMailSettings();
    };

    dd.querySelector('#pdPrivacyBtn').onclick = () => { toggleProfileDropdown(false); openPrivacyPrefs(); };
    dd.querySelector('#pdCryptoBtn').onclick = () => {
      toggleProfileDropdown(false);
      const account = Number(state.me?.id);
      openModal('Sicherheit & Verschlüsselung', root => {
        el('modalCard').classList.add('security-wide');
        const panel = document.createElement('div');
        panel.className = 'studio-card'; root.append(panel);
        panel.textContent = 'Sicherheitseinstellungen werden geladen …';
        if (!window.SALCryptoRecovery?.show) { panel.textContent = 'Sicherheitsmodul fehlt. Bitte Installation prüfen und STRG + F5 drücken.'; return; }
        Promise.resolve().then(() => window.SALCryptoRecovery.show(account, api, () => Number(state.me?.id) === account && panel.isConnected && !el('modalBackdrop').hidden, panel)).catch(e => { panel.textContent = 'Sicherheitseinstellungen konnten nicht geladen werden: ' + e.message; });
      });
    };
    const identList = dd.querySelector('#pdIdentList');
    identList.replaceChildren(...(state.identities || []).map(ident => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'pd-item' + (ident.active ? ' is-active' : '');
      btn.innerHTML = `
        <span style="display:flex;align-items:center;gap:8px;min-width:0;">
          ${avatarHtml(ident, 'avatar-xs')}
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(ident.name)}</span>
        </span>
        <span style="display:flex;align-items:center;gap:5px;flex-shrink:0;">
          <span class="role-mini-tag">${esc(ident.type)}</span>
          ${ident.active ? '<span>✓</span>' : ''}
        </span>
      `;
      btn.onclick = async () => {
        toggleProfileDropdown(false);
        if (ident.active) return;
        try {
          await api('/api/identities/switch', { method: 'POST', body: { identity_id: ident.id } });
          state.activeConv = null;
          closeConversation();
          await loadBootstrap(false);
          if (state.railMode === 'addressbook') window.SALFeatures?.openAddressBookStage();
          if (state.railMode === 'email') window.SALFeatures?.openEmailStage();
          if (state.ws && state.ws.readyState === WebSocket.OPEN) {
            state.ws.send(JSON.stringify({ type: 'rebind' }));
          }
          toast(`Gewechselt zu ${ident.name}`);
        } catch (err) { toast(err.message, true); }
      };
      return btn;
    }));

    const admBtn = dd.querySelector('#pdAdminBtn');
    if (admBtn) {
      admBtn.onclick = () => {
        toggleProfileDropdown(false);
        el('adminDrawer').hidden = false;
        renderAdminDrawer();
      };
    }

    dd.querySelector('#pdLogoutBtn').onclick = async () => {
      toggleProfileDropdown(false);
      try { await api('/api/auth/logout', { method: 'POST' }); } catch (err) { toast(err.message, true); return; }
      handleLoggedOut();
      toast('Abgemeldet.');
    };
  }

  // -------------------------------------------------------------------------
  // Left Rail & Spaces (Folders)
  // -------------------------------------------------------------------------
  function hideCustomStages() {
    hideWhatsAppStage();
    const ab = el('addressBookStage');
    const em = el('emailStage');
    if (ab) ab.hidden = true;
    if (em) em.hidden = true;
  }

  function openMailSettings() {
    if (typeof window.SALMailSettings?.open !== 'function') {
      toast('E-Mail-Modul konnte nicht geladen werden. Bitte Browser neu laden und Server-Dateien prüfen.', true);
      return;
    }
    window.SALMailSettings.open();
  }

  function activateRailMode(mode, opts = {}) {
    if (mode === 'email' && typeof window.SALFeatures?.openEmailStage !== 'function') {
      toast('E-Mail-Client konnte nicht geladen werden (features.js).', true);
      return;
    }
    if (mode === 'phone' && typeof window.SALPhone?.open !== 'function') {
      toast('Telefonmodul konnte nicht geladen werden. Bitte Server-Dateien prüfen und neu laden.', true);
      return;
    }
    window.SALPhone?.close();
    state.railMode = mode;
    const ws = el('appWorkspace');
    ws.classList.toggle('is-overview-stage', ['phone', 'addressbook', 'email'].includes(mode));
    if (mode === 'addressbook') ws.classList.add('is-chat-open');
    if (mode === 'phone') {
      hideCustomStages();
      el('emptyState').hidden = true; el('conversationView').hidden = true;
      ws.classList.add('is-chat-open');
      window.SALPhone.open(api);
    } else if (mode === 'whatsapp') {
      const ab = el('addressBookStage');
      const em = el('emailStage');
      if (ab) ab.hidden = true;
      if (em) em.hidden = true;
      if (waStatusCache.status === 'connected') {
        ws.classList.remove('is-chat-open', 'is-overview-stage');
      } else {
        ws.classList.add('is-chat-open', 'is-overview-stage');
      }
      openWhatsAppStage();
    } else if (mode === 'addressbook') {
      hideWhatsAppStage();
      if (el('emailStage')) el('emailStage').hidden = true;
      el('emptyState').hidden = true;
      el('conversationView').hidden = true;
      window.SALFeatures?.openAddressBookStage(opts);
    } else if (mode === 'email') {
      hideWhatsAppStage();
      if (el('addressBookStage')) el('addressBookStage').hidden = true;
      el('emptyState').hidden = true;
      el('conversationView').hidden = true;
      ws.classList.add('is-chat-open', 'is-overview-stage');
      window.SALFeatures?.openEmailStage(opts);
    } else {
      hideCustomStages();
      if (state.activeConv) {
        el('emptyState').hidden = true;
        el('conversationView').hidden = false;
      } else {
        el('conversationView').hidden = true;
        el('emptyState').hidden = false;
        ws.classList.remove('is-chat-open', 'is-overview-stage');
      }
      updateSidebarSpaceBar();
      renderSidebarList();
    }
    renderNavRail();
  }

  function renderNavRail() {
    document.querySelectorAll('.nav-rail [data-rail]').forEach(btn => {
      btn.classList.toggle('is-active', btn.dataset.rail === state.railMode);
      btn.onclick = () => activateRailMode(btn.dataset.rail);
    });
    const activeMob = ['whatsapp', 'email', 'phone'].includes(state.railMode)
      ? state.railMode
      : (state.railMode === 'all' ? 'all' : '');
    document.querySelectorAll('#mobileBottomNav [data-mobile-nav]').forEach(btn => {
      btn.classList.toggle('is-active', btn.dataset.mobileNav === activeMob);
    });

    const spacesWrap = el('spacesRailList');
    spacesWrap.replaceChildren(...state.spaces.map(sp => {
      const key = `space:${sp.id}`;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'rail-btn' + (state.railMode === key ? ' is-active' : '');
      btn.title = `Ordner: ${sp.name}`;
      btn.textContent = sp.name.slice(0, 2).toUpperCase();
      btn.dataset.navLabel = sp.name;
      btn.onclick = () => activateRailMode(key);
      return btn;
    }));

    const inboxWrap = el('externalInboxesRail');
    const labels = { whatsapp: 'WA', facebook: 'FB', instagram: 'IG' };
    inboxWrap.replaceChildren(...state.inboxes.map(ib => {
      const key = `inbox:${ib.id}`;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'rail-btn' + (state.railMode === key ? ' is-active' : '');
      btn.title = `Verknüpfter Eingang: ${ib.provider}`;
      btn.textContent = labels[ib.provider] || ib.provider.slice(0, 2).toUpperCase();
      btn.dataset.navLabel = ib.provider;
      btn.onclick = () => activateRailMode(key);
      return btn;
    }));

    updateSidebarSpaceBar();
  }

  function updateSidebarSpaceBar() {
    const bar = el('activeSpaceBar');
    if (!state.railMode.startsWith('space:')) {
      bar.hidden = true;
      const titles = {
        all: 'Chats',
        favorites: 'Favoriten',
        rooms: 'Gruppen',
        addressbook: 'Adressbuch',
        email: 'E-Mail',
        whatsapp: 'WhatsApp',
      };
      el('sidebarHeading').textContent = titles[state.railMode] || 'Chats';
      return;
    }
    const sid = Number(state.railMode.split(':')[1]);
    const sp = state.spaces.find(s => s.id === sid);
    if (!sp) {
      state.railMode = 'all';
      bar.hidden = true;
      return;
    }
    el('sidebarHeading').textContent = sp.name;
    bar.hidden = false;
    const inp = el('activeSpaceNameInput');
    inp.value = sp.name;
    inp.onkeydown = async e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        inp.blur();
      }
    };
    inp.onblur = async () => {
      const nextName = inp.value.trim();
      if (!nextName || nextName === sp.name) { inp.value = sp.name; return; }
      try {
        const res = await api(`/api/spaces/${sp.id}`, { method: 'PATCH', body: { name: nextName } });
        state.spaces = res.spaces;
        renderNavRail();
        toast('Ordnername gespeichert.');
      } catch (err) {
        inp.value = sp.name;
        toast(err.message, true);
      }
    };
    el('editSpaceMembersBtn').onclick = () => openSpaceAssignModal(sp);
    el('deleteSpaceBtn').onclick = async () => {
      if (!confirm(`Ordner „${sp.name}“ wirklich löschen?`)) return;
      try {
        await api(`/api/spaces/${sp.id}`, { method: 'DELETE' });
        state.spaces = state.spaces.filter(x => x.id !== sp.id);
        state.railMode = 'all';
        renderNavRail();
        renderSidebarList();
        toast('Ordner gelöscht.');
      } catch (err) {
        toast(err.message, true);
      }
    };
  }

  // -------------------------------------------------------------------------
  // Sidebar Chat & Group List
  // -------------------------------------------------------------------------
  // Preferences are device-local and isolated by active SAL identity.
  const localDefaults = { preview:false, desktop:false, sender:true, layout:'bubble', avatars:true };
  function localPrefs() {
    try { return {...localDefaults, ...JSON.parse(localStorage.getItem('sal-chat-local-prefs:'+state.me?.id)||'{}')}; }
    catch (_) { return {...localDefaults}; }
  }
  function saveLocalPrefs(change) {
    if (!state.me) return;
    try { localStorage.setItem('sal-chat-local-prefs:'+state.me.id, JSON.stringify({...localPrefs(),...change})); }
    catch (_) { toast('Einstellungen konnten nicht gespeichert werden.',true); }
    applyLocalLayout(); renderSidebarList();
  }
  function applyLocalLayout() {
    const p=localPrefs();
    document.documentElement.dataset.salChatLayout = ['bubble','classic','modern','compact','minimal'].includes(p.layout)?p.layout:'bubble';
    document.documentElement.dataset.salChatAvatars = p.avatars?'yes':'no';
  }
  function openPrivacyPrefs() {
    openModal('Privatsphäre & Benachrichtigungen', root => {
      const p=localPrefs();
      root.innerHTML = `<div class="studio-card"><p class="muted">Einstellungen für dieses Profil auf diesem Gerät. Entschlüsselte Inhalte bleiben lokal.</p>${[['preview','Nachrichteninhalt in der Chatliste'],['desktop','Nachrichteninhalt in Desktop-Benachrichtigungen'],['sender','Absender in Desktop-Benachrichtigungen']].map(([k,l])=>`<label style="display:flex;gap:12px;padding:12px 0;align-items:center"><input type="checkbox" data-privacy="${k}" ${p[k]?'checked':''}>${l}</label>`).join('')}<p class="muted">Desktop-Vorschauen können auf dem Sperrbildschirm sichtbar sein.</p></div>`;
      root.querySelectorAll('[data-privacy]').forEach(x=>x.onchange=()=>saveLocalPrefs({[x.dataset.privacy]:x.checked}));
    });
  }
  async function fillEncryptedPreview(item, node, account) {
    if (!localPrefs().preview || !item.last_id) return;
    try {
      const data=await api('/api/crypto/preview?message_id='+encodeURIComponent(item.last_id));
      const m=await window.SALCryptoText.open(data.message,account,api);
      if (Number(state.me?.id)!==account || !localPrefs().preview || !node.isConnected || !m?.salEncrypted || m.salDecryptFailed) return;
      node.textContent=(item.raw.last_mine?'Du: ':'')+'🔒 '+m.body;
    } catch (_) {}
  }

  function renderSidebarList() {
    if (state.railMode === "phone") { window.SALPhone?.sidebar(); return; }
    if (state.railMode === 'whatsapp') {
      renderWhatsAppSidebar();
      return;
    }
    if (state.railMode === 'addressbook') {
      window.SALFeatures?.renderAddressBookSidebar();
      return;
    }
    if (state.railMode === 'email') {
      window.SALFeatures?.renderEmailSidebar();
      return;
    }
    el('sidebarFilterPills').hidden = false;
    el('statusStrip').hidden = false;
    const totalUnread =
      state.contacts.reduce((s, c) => s + (c.unread || 0), 0) +
      state.rooms.reduce((s, r) => s + (r.unread || 0), 0);
    const badge = el('totalUnreadBadge');
    badge.textContent = totalUnread > 99 ? '99+' : String(totalUnread);
    badge.hidden = totalUnread <= 0;
    notifyHostUnread(totalUnread);

    const listEl = el('chatList');
    const q = state.searchQuery.toLowerCase();

    // Combine rooms and contacts into unified items
    let items = [
      ...state.rooms.map(r => ({
        scope: 'room',
        id: r.id,
        name: r.name,
        tag: `Gruppe · ${r.member_count}`,
        preview: r.preview || `${r.member_count} Mitglieder`,
        last_at: r.last_at,
        last_id: r.last_id || 0,
        unread: r.unread || 0,
        is_favorite: r.is_favorite,
        is_own_channel: false,
        raw: r,
      })),
      ...state.contacts.map(c => ({
        scope: 'direct',
        id: c.id,
        name: window.SALContactLinks?.name(c) || c.name,
        tag: (c.badges || []).filter(b => b !== 'Benutzer').join(' · '),
        preview: c.preview ? `${c.last_mine ? 'Du: ' : ''}${c.preview}` : (c.handle ? `@${c.handle}` : 'Chat starten'),
        last_at: c.last_at,
        last_id: c.last_id || 0,
        unread: c.unread || 0,
        is_favorite: c.is_favorite,
        is_own_channel: c.is_own_channel,
        raw: c,
      })),
    ];

    // Rail filter
    if (state.railMode === 'favorites') {
      items = items.filter(i => i.is_favorite);
    } else if (state.railMode === 'rooms') {
      items = items.filter(i => i.scope === 'room');
    } else if (state.railMode.startsWith('space:')) {
      const sid = Number(state.railMode.split(':')[1]);
      const sp = state.spaces.find(s => s.id === sid);
      if (sp) {
        items = items.filter(i =>
          (i.scope === 'direct' && sp.peers.includes(i.id)) ||
          (i.scope === 'room' && sp.rooms.includes(i.id))
        );
      }
    }

    // Pill filter
    if (state.filterPill === 'unread') {
      items = items.filter(i => i.unread > 0);
    } else if (state.filterPill === 'groups') {
      items = items.filter(i => i.scope === 'room');
    } else if (state.filterPill === 'own') {
      items = items.filter(i => i.is_own_channel);
    }

    // Search filter (matches name, @handle, former names / aliases, phone number, email)
    if (q) {
      const qDigits = q.replace(/[^0-9]/g, '');
      items = items.filter(i => {
        const formerJoined = Array.isArray(i.raw.former_names) ? i.raw.former_names.join(' ') : (i.raw.former_name || '');
        const hay = `${i.name} ${i.raw.handle || ''} ${formerJoined} ${i.raw.phone || ''} ${i.raw.contact_email || ''} ${i.preview} ${(i.raw.badges || []).join(' ')}`.toLowerCase();
        if (hay.includes(q)) return true;
        if (qDigits.length >= 3 && i.raw.phone) {
          const phoneDigits = String(i.raw.phone).replace(/[^0-9]/g, '');
          if (phoneDigits.includes(qDigits)) return true;
        }
        return false;
      });
    }

    // Sort: active call first -> unread -> recent message -> alphabetical
    items.sort((a, b) => {
      const aCall = window.SALCalls?.getOpenCallFor(a.scope, a.id) ? 1 : 0;
      const bCall = window.SALCalls?.getOpenCallFor(b.scope, b.id) ? 1 : 0;
      if (aCall !== bCall) return bCall - aCall;
      if ((a.unread > 0) !== (b.unread > 0)) return (b.unread > 0) - (a.unread > 0);
      if (a.last_id !== b.last_id) return b.last_id - a.last_id;
      return a.name.localeCompare(b.name);
    });

    if (!items.length) {
      listEl.innerHTML = `<div class="muted" style="padding:24px 12px;text-align:center;">Keine Unterhaltungen in dieser Ansicht.</div>`;
      return;
    }

    listEl.replaceChildren(...items.map(item => {
      const isActive = state.activeConv && state.activeConv.scope === item.scope && state.activeConv.id === item.id;
      const openCall = window.SALCalls?.getOpenCallFor(item.scope, item.id);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chat-row' + (isActive ? ' is-active' : '') + (item.unread > 0 ? ' has-unread' : '');
      btn.innerHTML = `
        ${avatarHtml(item.raw, '', item.scope === 'room')}
        <div class="chat-row-body">
          <div class="chat-row-top">
            <span class="chat-row-name">
              ${item.is_favorite ? '★ ' : ''}${esc(item.name)}
              ${item.tag ? `<span class="role-mini-tag">${esc(item.tag)}</span>` : ''}
              ${item.raw.former_name ? `<span class="chat-row-alias">Früher: ${esc(item.raw.former_name)}</span>` : ''}
            </span>
            <span class="chat-row-time">
              ${openCall ? '<span class="call-live-tag">🟢 Call</span>' : esc(formatShortTime(item.last_at))}
            </span>
          </div>
          <div class="chat-row-bottom">
            <span class="chat-row-preview">${esc(item.preview.replace(/^(Du: )?SALENC[23]:[\s\S]*$/, (_, prefix) => (prefix || "") + "🔒 Verschlüsselte Nachricht"))}</span>
            ${item.unread > 0 ? `<span class="badge-count">${item.unread}</span>` : ''}
          </div>
        </div>
      `;
      if (/^(?:[^:]+: )?(SALENC[23]:|🔒 Verschlüsselte Nachricht)/.test(item.preview)) {
        const account=Number(state.me.id), node=btn.querySelector('.chat-row-preview');
        if(localPrefs().preview) queueMicrotask(()=>fillEncryptedPreview(item,node,account));
      } else if (!localPrefs().preview && item.last_id) {
        btn.querySelector('.chat-row-preview').textContent='Nachricht';
      }
      btn.onclick = () => openConversation(item.scope, item.id);
      return btn;
    }));
  }

  // -------------------------------------------------------------------------
  // Active Conversation, Messages, Inline Editing, Reactions & Replies
  // -------------------------------------------------------------------------
  function getActiveEntity() {
    if (!state.activeConv) return null;
    if (state.activeConv.scope === 'room') {
      return state.rooms.find(r => r.id === state.activeConv.id) || null;
    }
    return state.contacts.find(c => c.id === state.activeConv.id) || null;
  }

  async function openConversation(scope, id) {
    historyGeneration++;
    closeMedia();releaseMedia();state.pendingAttachment=null;el('attachmentPreviewBar').hidden=true;
    state.activeConv = { scope, id: Number(id) };
    state.messages = [];
    state.replyTo = null;
    state.editingMessageId = null;
    state.activeThread = null;
    el('replyPreviewBar').hidden = true;

    const entity = getActiveEntity();
    if (entity) entity.unread = 0;

    if (['whatsapp', 'addressbook', 'email', 'phone'].includes(state.railMode)) {
      window.SALPhone?.close();
      state.railMode = 'all';
      renderNavRail();
    }
    el('emptyState').hidden = true;
    el('whatsappStage').hidden = true;
    if (el('addressBookStage')) el('addressBookStage').hidden = true;
    if (el('emailStage')) el('emailStage').hidden = true;
    el('conversationView').hidden = false;
    el('appWorkspace').classList.remove('is-overview-stage');
    el('appWorkspace').classList.add('is-chat-open');

    updateConversationHeader();
    updateActiveCallBanner();
    renderSidebarList();

    await loadMessages(false);
    if (state.drawerOpen) {
      state.drawerProfileMode = 'conv';
      await renderRightDrawer();
    }
    el('composerInput').focus();
  }

  function closeConversation() {
    historyGeneration++;
    closeMedia();releaseMedia();state.pendingAttachment=null;el('attachmentPreviewBar').hidden=true;
    state.activeConv = null;
    if (state.drawerOpen) el('closeDrawerBtn').click();
    el('drawerHistoryPane').replaceChildren();
    el('drawerMediaPane').replaceChildren();
    el('conversationView').hidden = true;
    el('emptyState').hidden = false;
    el('appWorkspace').classList.remove('is-chat-open','is-overview-stage');
    renderSidebarList();
  }

  function updateConversationHeader() {
    const entity = getActiveEntity();
    if (!entity || !state.activeConv) return;
    const isRoom = state.activeConv.scope === 'room';

    el('convAvatarWrap').innerHTML = avatarHtml(entity, '', isRoom);
    el('convTitle').textContent = isRoom ? entity.name : (window.SALContactLinks?.name(entity) || entity.name);
    el('convTitle').hidden = false;
    document.getElementById('salTrustBtn')?.remove();
    if (!isRoom) {
      const btn=document.createElement('button');btn.id='salTrustBtn';btn.type='button';btn.textContent='🔑';btn.title='Geräteschlüssel';btn.setAttribute('aria-label',btn.title);btn.className='icon-btn icon-btn-sm';
      btn.onclick=async()=>{const account=Number(state.me.id), target=Number(state.activeConv.id);try{await window.SALCryptoText.inspect(account,target,api,()=>Number(state.me?.id)===account&&state.activeConv?.scope==='direct'&&Number(state.activeConv.id)===target);}catch(e){toast(e.message,true);}};
      el('convTitle').after(btn);
    }
    if(isRoom){const btn=document.createElement('button');btn.id='salTrustBtn';btn.type='button';btn.className='icon-btn icon-btn-sm';btn.textContent='🔑';btn.title='Gruppenschlüssel';btn.setAttribute('aria-label',btn.title);btn.onclick=async()=>{const account=Number(state.me.id),room=Number(state.activeConv.id);try{await window.SALCryptoText.inspectRoom(account,room,api,()=>Number(state.me?.id)===account&&state.activeConv?.scope==='room'&&Number(state.activeConv.id)===room);}catch(e){toast(e.message,true);}};el('convTitle').after(btn);}
    el('convTitleInlineInput').hidden = true;
    el('convInlineRenameBtn').hidden = !isRoom;

    if (isRoom) {
      el('convSubtitle').textContent = `${entity.member_count} Mitglieder${entity.description ? ' · ' + entity.description : ''}`;
    } else {
      const parts = [];
      if (entity.online) parts.push('🟢 Online');
      else if (entity.last_seen && !isNaN(Date.parse(entity.last_seen))) parts.push('Zuletzt online: ' + new Date(entity.last_seen).toLocaleString('de-DE')); 
      if (entity.former_name) parts.push(`Früher: ${entity.former_name}`);
      if (entity.handle) parts.push(`@${entity.handle}`);
      const sub=el('convSubtitle');sub.textContent=parts.join(' · ') || 'Direktnachricht';
      for(const badge of entity.badges||[]){const ids=entity.platform_links||{};const id=Number(badge==='Artist'?ids.music:badge==='Channel'?ids.video:badge==='Fanpage'?ids.social:0);const url=id>0&&Number.isSafeInteger(id)?(badge==='Artist'?'https://example.local/artists/':badge==='Fanpage'?'https://example.local/fanpage/':'https://example.local/channel/')+id:null;sub.append(document.createTextNode(' · '));if(url){const a=document.createElement('a');a.href=url;a.target='_blank';a.rel='noopener noreferrer';a.textContent=badge;a.onclick=e=>e.stopPropagation();sub.append(a);}else sub.append(document.createTextNode(badge));}
    }

    el('toggleFavoriteConvBtn').textContent = entity.is_favorite ? '★' : '☆';
  }

  function updateActiveCallBanner() {
    const banner = el('convActiveCallBanner');
    if (!state.activeConv || !window.SALCalls) {
      banner.hidden = true;
      return;
    }
    const openCall = window.SALCalls.getOpenCallFor(state.activeConv.scope, state.activeConv.id);
    if (!openCall || window.SALCalls.isJoinedInCall(openCall.id)) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    const count = (openCall.participants || []).length;
    el('acbLabel').textContent = openCall.call_type === 'video' ? '🎥 Laufender Video-Anruf' : '📞 Laufender Audio-Anruf';
    el('acbParticipants').textContent = `· ${count} Teilnehmer aktiv`;
    el('acbJoinAudioBtn').onclick = () => window.SALCalls.joinCall(openCall.id, false);
    el('acbJoinVideoBtn').onclick = () => window.SALCalls.joinCall(openCall.id, true);
  }

  async function loadMessages(older = false) {
    if (!state.activeConv) return;
    const { scope, id } = state.activeConv;
    const before = older && state.messages.length ? state.messages[0].id : 0;
    try {
      const data = await api(`/api/messages?scope=${scope}&target_id=${id}&before=${before}&mark_read=${!document.hidden && document.hasFocus()}`);
      state.hasMoreMessages = Boolean(data.has_more);
      el('loadOlderWrap').hidden = !state.hasMoreMessages;
      const account = Number(state.me.id);
      const incoming = await Promise.all((data.messages || []).map(m => window.SALCryptoText.open(m, account, api)));
      if (Number(state.me?.id) !== account || state.activeConv?.id !== id || state.activeConv?.scope !== scope) return;
      if (older) {
        const vp = el('messagesViewport');
        const prevHeight = vp.scrollHeight;
        state.messages = [...incoming, ...state.messages];
        renderMessages(false);
        vp.scrollTop = vp.scrollHeight - prevHeight;
      } else {
        state.messages = incoming;
        renderMessages(true);
        
      }
    } catch (err) {
      toast(err.message, true);
    }
  }

  function renderMessages(scrollToBottom = false) {
    const vp = el('messagesViewport');
    const wasNearBottom = vp.scrollHeight - vp.scrollTop - vp.clientHeight < 90;
    const list = el('messagesList');

    if (!state.messages.length) {
      list.innerHTML = `<div class="muted" style="text-align:center;padding:32px 12px;">Noch keine Nachrichten. Schreib die erste Nachricht oder starte oben einen Audio-/Video-Call!</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    let lastDateKey = '';
    let prevSender = null;
    let prevTime = 0;

    state.messages.forEach(m => {
      const msgTime = new Date(m.sent_at).getTime();
      const dateKey = new Date(m.sent_at).toDateString();
      if (dateKey !== lastDateKey) {
        lastDateKey = dateKey;
        const sep = document.createElement('div');
        sep.className = 'date-separator';
        sep.textContent = formatDateLabel(m.sent_at);
        frag.append(sep);
        prevSender = null;
      }

      if (m.msg_type === 'call') {
        const row = document.createElement('div');
        row.className = 'msg-row is-call-event';
        row.dataset.msgId = String(m.id);
        row.innerHTML = `<div class="msg-call-pill">${esc(m.body)} · <small>${esc(formatShortTime(m.sent_at))}</small></div>`;
        frag.append(row);
        prevSender = null;
        return;
      }

      if (m.msg_type === 'system') {
        const row = document.createElement('div');
        row.className = 'msg-row is-system-event';
        row.dataset.msgId = String(m.id);
        row.innerHTML = `<div class="msg-system-pill">${esc(m.body)} · <small>${esc(formatShortTime(m.sent_at))}</small></div>`;
        frag.append(row);
        prevSender = null;
        return;
      }

      const grouped = prevSender === m.sender_id && (msgTime - prevTime) < 300_000 && !m.parent;
      prevSender = m.sender_id;
      prevTime = msgTime;

      const row = document.createElement('div');
      row.className = `msg-row ${m.is_mine ? 'is-mine' : 'is-theirs'}${grouped ? ' is-grouped' : ''}`;
      row.dataset.msgId = String(m.id);

      // Avatar Column
      const avCol = document.createElement('div');
      avCol.className = 'msg-avatar-col';
      if (!grouped && !m.is_mine) {
        avCol.innerHTML = avatarHtml(m.sender, 'avatar-sm');
      }

      // Content Column
      const contentCol = document.createElement('div');
      contentCol.className = 'msg-content-col';

      if (!grouped && !m.is_mine) {
        const authorBar = document.createElement('div');
        authorBar.className = 'msg-author-bar';
        const via = (m.source_platform && m.source_platform !== 'sal-chat')
          ? `<span class="msg-platform-via">via SAL ${esc(m.source_platform)}</span>`
          : '';
        const badgeTag = m.sender?.badges?.[0] && m.sender.badges[0] !== 'Benutzer'
          ? `<span class="role-mini-tag">${esc(m.sender.badges[0])}</span>`
          : '';
        authorBar.innerHTML = `<span class="msg-author-name">${esc(m.sender?.name || '')}</span>${badgeTag}${via}`;
        contentCol.append(authorBar);
      }

      const bubbleWrap = document.createElement('div');
      bubbleWrap.className = 'msg-bubble-wrap';

      const bubble = document.createElement('div');
      bubble.className = 'msg-bubble' + (m.deleted ? ' msg-deleted' : '');

      if (m.deleted) {
        bubble.textContent = '🗑 Diese Nachricht wurde gelöscht.';
      } else if (state.editingMessageId === m.id) {
        // Inline Direct Editing without Reload!
        const editBox = document.createElement('div');
        editBox.className = 'inline-edit-box';
        const ta = document.createElement('textarea');
        ta.rows = Math.min(6, Math.max(2, m.body.split('\n').length));
        ta.value = m.body;
        const actions = document.createElement('div');
        actions.className = 'inline-edit-actions';
        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'btn-secondary btn-sm';
        cancelBtn.textContent = 'Abbrechen';
        cancelBtn.onclick = () => { state.editingMessageId = null; renderMessages(false); };

        const saveBtn = document.createElement('button');
        saveBtn.type = 'button';
        saveBtn.className = 'btn-primary btn-sm';
        saveBtn.textContent = 'Speichern';
        saveBtn.onclick = () => saveInlineMessageEdit(m.id, ta.value);

        ta.onkeydown = ev => {
          if (ev.key === 'Escape') { state.editingMessageId = null; renderMessages(false); }
          if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); saveInlineMessageEdit(m.id, ta.value); }
        };
        actions.append(cancelBtn, saveBtn);
        editBox.append(ta, actions);
        bubble.append(editBox);
        setTimeout(() => ta.focus(), 0);
      } else {
        if (m.parent) {
          const quote = document.createElement('div');
          quote.className = 'msg-reply-quote';
          quote.innerHTML = `<strong>↩ ${esc(m.parent.sender_name)}</strong><span>${esc(m.parent.body)}</span>`;
          quote.onclick = () => {
            const targetRow = document.querySelector(`.msg-row[data-msg-id="${m.parent.id}"]`);
            if (targetRow) targetRow.scrollIntoView({ behavior: 'smooth', block: 'center' });
          };
          bubble.append(quote);
        }

        if (m.attachment) {
          const attDiv = document.createElement('div');
          attDiv.className = 'msg-attachment';
          if (isVisualMedia(m.attachment)) {
            attDiv.append(mediaButton(m.attachment));
          } else if (m.attachment.encryptedFile) {
            const button=document.createElement('button');button.type='button';button.textContent='🔒 '+m.attachment.filename+' öffnen';
            button.onclick=()=>window.SALCryptoFiles.display(m.attachment,attDiv,button).catch(e=>toast(e.message,true));attDiv.append(button);
          } else if (m.attachment.mime.startsWith('image/')) {
            attDiv.innerHTML = `<a href="${esc(m.attachment.url)}" target="_blank" rel="noopener"><img src="${esc(m.attachment.url)}" alt="${esc(m.attachment.filename)}" loading="lazy"></a>`;
          } else if (m.attachment.mime.startsWith('audio/')) {
            attDiv.append(createVoicePlayer(m));
          } else {
            attDiv.innerHTML = `<a class="msg-file-card" href="${esc(m.attachment.url)}" target="_blank" rel="noopener">📎 ${esc(m.attachment.filename)}</a>`;
          }
          bubble.append(attDiv);
        }

        if (m.body && !(m.attachment && m.body === `📎 ${m.attachment.filename}`)) {
          const txt = document.createElement('div');
          txt.className = 'msg-text';
          txt.innerHTML = linkify(m.body);
          bubble.append(txt);
          const firstUrl = extractFirstUrl(m.body);
          if(firstUrl){if(!m.salEncrypted)attachLinkPreview(bubble,firstUrl,txt);else{try{const u=new URL(firstUrl);const a=document.createElement('a');a.className='link-preview-card sal-local-link';a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';a.textContent='🔗 '+u.hostname;bubble.append(a);}catch(_){}}}
        }

        const meta = document.createElement('div');
        meta.className = 'msg-meta';
        meta.innerHTML = `${m.salEncrypted ? `<span title="${m.salDecryptFailed ? "Verschlüsselt – nicht entschlüsselbar" : "Verschlüsselt – experimentell, Geräte nicht verifiziert"}" aria-label="Verschlüsselte Nachricht">🔒</span>` : ""}${m.edited_at ? '<span>(bearbeitet)</span>' : ''}<span>${esc(formatShortTime(m.sent_at))}</span>${m.is_mine ? (m.read_at ? '<span class="sal-read" title="Gelesen">✓✓</span>' : '<span title="Beim Server angekommen">✓</span>') : ''}`;
        if(m.pinned){const pin=document.createElement('span');pin.textContent='📌';pin.title='Angepinnt';meta.prepend(pin);}
        bubble.append(meta);
      }

      bubbleWrap.append(bubble);

      // Hover Floating Action Bar (Decluttered!)
      if (!m.deleted && state.editingMessageId !== m.id) {
        const bar = document.createElement('div');
        bar.className = 'msg-actions-bar';
        REACTION_BAR.forEach(emoji => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'act-btn';
          b.textContent = emoji;
          b.title = `Reagieren mit ${emoji}`;
          b.onclick = () => toggleReaction(m.id, emoji);
          bar.append(b);
        });

        const replyBtn = document.createElement('button');
        replyBtn.type = 'button';
        replyBtn.className = 'act-btn';
        replyBtn.textContent = '↩';
        replyBtn.title = 'Antworten';
        replyBtn.onclick = () => startReply(m);
        bar.append(replyBtn);
        const pinBtn=document.createElement('button');pinBtn.type='button';pinBtn.className='act-btn';pinBtn.textContent='📌';pinBtn.title=m.pinned?'Anpinnung entfernen':'Nachricht anpinnen';pinBtn.onclick=()=>setMessagePin(m,!m.pinned);bar.append(pinBtn);

        const threadBtn = document.createElement('button');
        threadBtn.type = 'button';
        threadBtn.className = 'act-btn';
        threadBtn.textContent = '🧵';
        threadBtn.title = 'Thread öffnen / starten';
        threadBtn.onclick = () => openOrCreateMessageThread(m);
        bar.append(threadBtn);

        if (m.is_mine) {
          const editBtn = document.createElement('button');
          editBtn.type = 'button';
          editBtn.className = 'act-btn';
          editBtn.textContent = '✏️';
          editBtn.title = 'Direkt bearbeiten';
          editBtn.onclick = () => { state.editingMessageId = m.id; renderMessages(false); };
          bar.append(editBtn);
        }

        if (m.is_mine || state.me?.chat_admin) {
          const delBtn = document.createElement('button');
          delBtn.type = 'button';
          delBtn.className = 'act-btn';
          delBtn.textContent = '🗑️';
          delBtn.title = 'Löschen';
          delBtn.onclick = () => deleteMessageAjax(m.id);
          bar.append(delBtn);
        }
        bubbleWrap.append(bar);
      }

      contentCol.append(bubbleWrap);

      // Compact Reaction & Thread Chips
      if (!m.deleted && ((m.reactions && m.reactions.length) || m.thread)) {
        const chips = document.createElement('div');
        chips.className = 'msg-chips-row';
        (m.reactions || []).forEach(r => {
          const c = document.createElement('button');
          c.type = 'button';
          c.className = 'react-chip' + (r.mine ? ' is-mine' : '');
          c.textContent = `${r.emoji} ${r.count}`;
          c.title = (r.names || []).join(', ');
          c.onclick = () => { if (state.activeConv?.scope === 'room') { const d = document.createElement('dialog'); d.className='sal-media-dialog'; const t=document.createElement('p'); t.textContent=r.emoji+' · '+((r.names || []).join(', ') || 'Keine Namen verfügbar'); const b=document.createElement('button'); b.textContent='Schließen'; b.onclick=()=>d.close(); const toggle=document.createElement('button'); toggle.textContent=r.mine?'Reaktion entfernen':'Reagieren'; toggle.onclick=()=>{d.close();toggleReaction(m.id,r.emoji);}; d.append(t,toggle,b);document.body.append(d);d.addEventListener('close',()=>d.remove(),{once:true});d.showModal(); } else toggleReaction(m.id, r.emoji); };
          chips.append(c);
        });
        if (m.thread) {
          const tc = document.createElement('button');
          tc.type = 'button';
          tc.className = 'thread-chip';
          tc.textContent = `🧵 ${m.thread.title} (${m.thread.reply_count})`;
          tc.onclick = () => openThreadInDrawer(m.thread.id);
          chips.append(tc);
        }
        contentCol.append(chips);
      }

      row.append(avCol, contentCol);
      frag.append(row);
    });

    list.replaceChildren(frag);
    
    if (scrollToBottom || wasNearBottom) {
      vp.scrollTop = vp.scrollHeight;
    }
  }

  async function saveInlineMessageEdit(messageId, newBody) {
    if (state.messages.find(m => m.id === messageId)?.salEncrypted) { toast("Bearbeiten verschlüsselter Nachrichten folgt später.", true); return; }
    const trimmed = newBody.trim();
    if (!trimmed) return;
    try {
      const res = await api(`/api/messages/${messageId}`, { method: 'PATCH', body: { body: trimmed } });
      const idx = state.messages.findIndex(m => m.id === messageId);
      if (idx !== -1) state.messages[idx] = res.message;
      state.editingMessageId = null;
      renderMessages(false);
      toast('Nachricht aktualisiert.');
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function deleteMessageAjax(messageId) {
    try {
      await api(`/api/messages/${messageId}`, { method: 'DELETE' });
      const msg = state.messages.find(m => m.id === messageId);
      if (msg) {
        msg.deleted = true;
        msg.body = '';
      }
      renderMessages(false);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function toggleReaction(messageId, emoji) {
    try {
      const res = await api(`/api/messages/${messageId}/react`, { method: 'POST', body: { emoji } });
      const msg = state.messages.find(m => m.id === messageId);
      if (msg) {
        msg.reactions = res.reactions;
        renderMessages(false);
      }
    } catch (err) {
      toast(err.message, true);
    }
  }

  function startReply(m) {
    if (m.salEncrypted) { toast("Verschlüsselte Antworten folgen später.", true); return; }
    state.replyTo = {
      id: m.id,
      sender_name: m.sender?.name || 'Kontakt',
      body: (m.body || '').slice(0, 100),
    };
    el('replyTargetName').textContent = state.replyTo.sender_name;
    el('replyTargetSnippet').textContent = state.replyTo.body;
    el('replyPreviewBar').hidden = false;
    el('composerInput').focus();
  }

  // -------------------------------------------------------------------------
  // Right Drawer: Inline Profile Editor, Inline Group Editor & Threads
  // -------------------------------------------------------------------------
  async function openDrawer(tab = 'info', profileMode = 'conv') {
    state.drawerOpen = true;
    state.drawerTab = tab;
    state.drawerProfileMode = profileMode;
    el('rightDrawer').hidden = false;
    const drwResizer = el('drawerResizer');
    if (drwResizer) drwResizer.hidden = false;
    await renderRightDrawer();
  }

  function isVisualMedia(att){return !att?.largeFile && /^(image|video)\//i.test(att?.metadata?.mime || att?.mime || '');}
  const mediaUrls=new Map();
  function releaseMedia(){for(const url of mediaUrls.values())URL.revokeObjectURL(url);mediaUrls.clear();}
  async function mediaSource(att){if(!att.encryptedFile)return att.url;const ctx=historyContext(),key=ctx+':'+att.url;if(mediaUrls.has(key))return mediaUrls.get(key);const blob=await window.SALCryptoFiles.decryptBlob(att);if(ctx!==historyContext())throw Error('Chat gewechselt.');if(mediaUrls.has(key))return mediaUrls.get(key);const url=URL.createObjectURL(blob);mediaUrls.set(key,url);return url;}
  function mediaButton(att){
    const b=document.createElement('button');b.type='button';b.className='sal-media-tile';b.title=att.filename;b.textContent='Medien laden …';b._salAttachment=att;
    const load=async()=>{try{const src=await mediaSource(att);if(!b.isConnected)return;const video=(att.metadata?.mime||att.mime).startsWith('video/');const n=document.createElement(video?'video':'img');n.src=src;n.alt=att.filename;if(video){n.muted=true;n.preload='metadata';n.playsInline=true;}b.replaceChildren(n);if(video){const play=document.createElement('span');play.className='sal-play-overlay';play.textContent='▶';b.append(play);}}catch(e){if(b.isConnected)b.textContent='🔒 '+att.filename;}};
    const observer=new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)){observer.disconnect();load();}});observer.observe(b);
    b.onclick=()=>openMedia(att,[...document.querySelectorAll('.sal-media-tile')].map(n=>n._salAttachment).filter(Boolean));return b;
  }
  function openMedia(att,items=[att]){
    items=[...new Map(items.map(x=>[x.url,x])).values()];let index=Math.max(0,items.findIndex(x=>x.url===att.url)),generation=0;
    const d=document.createElement('dialog');d.className='sal-media-dialog';d.dataset.salMedia='1';const bar=document.createElement('div');bar.className='sal-media-toolbar';const title=document.createElement('span');const download=document.createElement('a');download.textContent='⇩';download.title='Herunterladen';download.setAttribute('aria-label','Herunterladen');const close=document.createElement('button');close.textContent='✕';close.onclick=()=>d.close();const prev=document.createElement('button'),next=document.createElement('button');prev.textContent='‹';next.textContent='›';prev.onclick=()=>{index--;show();};next.onclick=()=>{index++;show();};bar.append(title,prev,next,download,close);const root=document.createElement('div');root.className='sal-media-content';d.append(bar,root);document.body.append(d);d.addEventListener('close',()=>{generation++;d.remove();},{once:true});d.showModal();
    async function show(){const g=++generation,a=items[index];title.textContent=`${index+1}/${items.length} · ${a.filename}`;prev.disabled=index===0;next.disabled=index===items.length-1;download.removeAttribute('href');root.textContent='Medien laden …';try{const src=await mediaSource(a);if(g!==generation||!d.isConnected)return;const n=document.createElement((a.metadata?.mime||a.mime).startsWith('video/')?'video':'img');n.src=src;n.controls=true;n.alt=a.filename;root.replaceChildren(n);download.href=src;download.download=a.filename;}catch(e){if(g===generation)root.textContent=e.message;}}show();
  }
  let historyGeneration=0;
  function historyContext(){return `${state.me?.id}:${state.activeConv?.scope}:${state.activeConv?.id}`;}
  async function historyPage(conv,before,pins=false){
    const account=Number(state.me.id), ctx=historyContext();
    const data=await api(`/api/messages?scope=${conv.scope}&target_id=${conv.id}&before=${before}&mark_read=false&pinned_only=${pins}`);
    if(ctx!==historyContext()) throw new Error('Chat gewechselt.');
    const messages=await Promise.all((data.messages||[]).map(m=>window.SALCryptoText.open(m,account,api)));
    if(ctx!==historyContext()) throw new Error('Chat gewechselt.');
    return {messages,more:data.has_more};
  }
  async function setMessagePin(m,pinned){
    const ctx=historyContext();
    try{await api(`/api/messages/${m.id}/pin?pinned=${pinned}`,{method:'PUT'});if(ctx!==historyContext())return;m.pinned=pinned;renderMessages(false);if(state.drawerOpen&&state.drawerTab==='pins')renderHistoryDrawer('pins');}catch(e){toast(e.message,true);}
  }
  async function jumpHistory(m){
    const ctx=historyContext(),conv={...state.activeConv};
    try{
      let row=el('messagesList').querySelector(`[data-msg-id="${Number(m.id)}"]`);
      if(!row){const page=await historyPage(conv,Number(m.id)+1);if(ctx!==historyContext())return;const found=page.messages.find(x=>Number(x.id)===Number(m.id));if(!found||found.deleted){toast('Nachricht nicht mehr verfügbar.',true);return;}const d=document.createElement('dialog');d.dataset.salMedia='1';d.className='sal-media-dialog';const close=document.createElement('button');close.type='button';close.textContent='Schließen';close.onclick=()=>d.close();const body=document.createElement('div');body.className='sal-history-results';for(const item of page.messages.slice(-12)){if(item.deleted)continue;const line=document.createElement('p');line.textContent=`${item.sender?.name||''} · ${item.body||item.attachment?.filename||''}`;if(item.id===found.id)line.style.fontWeight='bold';body.append(line);}d.append(close,body);document.body.append(d);d.addEventListener('close',()=>d.remove(),{once:true});d.showModal();return;}
      if(row){row.scrollIntoView({block:'center',behavior:'smooth'});row.classList.add('sal-history-highlight');setTimeout(()=>row.classList.remove('sal-history-highlight'),2000);}
    }catch(e){toast(e.message,true);}
  }
  function renderMediaDrawer(){renderHistoryDrawer('media');}
  function renderHistoryDrawer(mode){
    const root=el(mode==='media'?'drawerMediaPane':'drawerHistoryPane');root.replaceChildren();
    const gen=++historyGeneration,ctx=historyContext(),conv=state.activeConv&&{...state.activeConv};
    if(!conv){root.textContent='Bitte zuerst einen Chat öffnen.';return;}
    const input=document.createElement('input');input.type='search';input.placeholder='Nachricht suchen …';input.setAttribute('aria-label','Nachricht suchen');input.className='sal-history-input';
    const start=document.createElement('button');start.type='button';start.textContent='Suchen';start.className='btn-primary btn-sm';
    const status=document.createElement('p');status.className='muted';const results=document.createElement('div');results.className=mode==='media'?'sal-media-grid':'sal-history-results';
    const more=document.createElement('button');more.type='button';more.textContent='Weitere ältere Nachrichten durchsuchen';more.className='btn-secondary btn-sm';more.hidden=true;
    if(mode==='search')root.append(input,start);root.append(status,results,more);
    let cursor=0,count=0,run=0,query='';
    const valid=(n)=>gen===historyGeneration&&ctx===historyContext()&&state.drawerOpen&&state.drawerTab===mode&&n===run;
    async function scan(reset){
      const n=++run;if(reset){cursor=0;count=0;results.replaceChildren();query=input.value.trim().toLocaleLowerCase();}
      if(mode==='search'&&!query){status.textContent='Suchbegriff eingeben.';more.hidden=true;return;}
      more.disabled=true;status.textContent='Nachrichten werden geladen …';
      try{let hasMore=true;for(let i=0;i<5&&hasMore;i++){
        const page=await historyPage(conv,cursor,mode==='pins');if(!valid(n))return;
        hasMore=page.more&&page.messages.length>0;if(page.messages.length)cursor=Number(page.messages[0].id);
        for(const m of [...page.messages].reverse()){
          if(m.deleted)continue;
          if(mode==='media'){if(!isVisualMedia(m.attachment))continue;results.append(mediaButton(m.attachment));}
          else{if(mode==='search'&&(m.salDecryptFailed||!`${m.body||''} ${m.attachment?.filename||''}`.toLocaleLowerCase().includes(query)))continue;
            const item=document.createElement('div');item.className='sal-history-result';const b=document.createElement('button');b.type='button';b.textContent=`${m.sender?.name||''} · ${new Date(m.sent_at).toLocaleString('de-DE')}\n${m.body||m.attachment?.filename||'Nachricht'}`;b.onclick=()=>jumpHistory(m);item.append(b);
            if(mode==='pins'){const un=document.createElement('button');un.type='button';un.textContent='✕';un.title='Anpinnung entfernen';un.onclick=()=>setMessagePin(m,false);item.append(un);}results.append(item);}
          count++;
        }
      }if(valid(n)){status.textContent=`${count} Treffer${hasMore?' · weitere ältere Nachrichten verfügbar':''}`;more.hidden=!hasMore;}}
      catch(e){if(valid(n))status.textContent=e.message;}finally{if(valid(n))more.disabled=false;}
    }
    start.onclick=()=>scan(true);input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();scan(true);}};more.onclick=()=>scan(false);
    if(mode==='search'){status.textContent='Suche im aktuellen Chat. Entschlüsselung erfolgt lokal.';input.focus();}else scan(true);
  }
  function closeMedia(){document.querySelectorAll('dialog[data-sal-media]').forEach(d=>d.close());releaseMedia();}

  async function renderRightDrawer() {
    document.querySelectorAll('.drawer-tab').forEach(b => {
      b.classList.toggle('is-active', b.dataset.dtab === state.drawerTab);
      b.onclick = () => {
        state.drawerTab = b.dataset.dtab;
        renderRightDrawer();
      };
    });

    const infoPane = el('drawerInfoPane');
    const threadsPane = el('drawerThreadsPane');
    infoPane.hidden = state.drawerTab !== 'info';
    threadsPane.hidden = state.drawerTab !== 'threads';
    const mediaPane=el('drawerMediaPane'); mediaPane.hidden=state.drawerTab !== 'media';
    historyGeneration++;
    el('drawerHistoryPane').hidden=!['search','pins'].includes(state.drawerTab);
    if(['media','search','pins'].includes(state.drawerTab)){renderHistoryDrawer(state.drawerTab);return;}

    if (state.drawerTab === 'info') {
      if (state.drawerProfileMode === 'me' || !state.activeConv) {
        renderOwnProfileEditor(infoPane);
      } else if (state.activeConv.scope === 'room') {
        renderGroupInfoEditor(infoPane);
      } else {
        renderDirectContactDetails(infoPane);
      }
    } else {
      await renderThreadsDrawer(threadsPane);
    }
  }

  function renderOwnProfileEditor(root) {
    const me = state.me;
    if (!me) return;
    root.innerHTML = `
      <div class="profile-hero">
        ${me.banner ? `<img class="banner-img" src="${esc(me.banner)}" alt="">` : ''}
      </div>
      <div class="drawer-avatar-center">
        ${avatarHtml(me, 'avatar-lg')}
        <strong style="font-size:16px;margin-top:6px;">${esc(me.name)}</strong>
        ${me.former_name ? `<span class="former-alias" style="margin-top:4px;">Früher: ${esc(me.former_name)}</span>` : ''}
        <div class="badge-list">${(me.badges || []).map(b => `<span class="badge-pill">${esc(b)}</span>`).join('')}</div>
      </div>

      <div class="drawer-section">
        <h4>Bilder direkt ändern</h4>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <label class="btn-secondary btn-sm" style="cursor:pointer;">
            📷 Profilbild<input type="file" id="myAvatarUpload" accept="image/png,image/jpeg,image/webp" hidden>
          </label>
          <label class="btn-secondary btn-sm" style="cursor:pointer;">
            🖼 Titelbild<input type="file" id="myBannerUpload" accept="image/png,image/jpeg,image/webp" hidden>
          </label>
        </div>
      </div>

      <form id="inlineMyProfileForm" class="drawer-section">
        <h4>Profil direkt bearbeiten</h4>
        <label><small class="muted">Anzeigename / Kanal-Titel</small>
          <input type="text" name="title" value="${esc(me.name)}" maxlength="120">
        </label>
        <label><small class="muted">@Handle</small>
          <input type="text" name="handle" value="${esc(me.handle || '')}" placeholder="z. B. empathic_leon">
        </label>
        <label><small class="muted">Telefonnummer (für Auffindbarkeit)</small>
          <input type="text" name="phone" value="${esc(me.phone || '')}" placeholder="z. B. +49 176 12345678">
        </label>
        <label><small class="muted">E-Mail im Profil (für Auffindbarkeit)</small>
          <input type="email" name="contact_email" value="${esc(me.contact_email || '')}" placeholder="admin@example.local">
        </label>
        <label><small class="muted">Über mich / Bio</small>
          <textarea name="bio" rows="3" maxlength="600" placeholder="Kurze Beschreibung …">${esc(me.bio || '')}</textarea>
        </label>
        <label><small class="muted">Websites (eine pro Zeile)</small>
          <textarea name="links" rows="2">${esc((me.links || []).join('\n'))}</textarea>
        </label>
        <button type="submit" class="btn-primary btn-sm">✓ Änderungen sofort speichern</button>
      </form>
    `;

    root.querySelector('#myAvatarUpload').onchange = async e => uploadMyImage('avatar', e.target.files[0]);
    root.querySelector('#myBannerUpload').onchange = async e => uploadMyImage('banner', e.target.files[0]);
    root.querySelector('#inlineMyProfileForm').onsubmit = async ev => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      try {
        const updated = await api('/api/profile', {
          method: 'PATCH',
          body: {
            title: String(fd.get('title') || ''),
            handle: String(fd.get('handle') || ''),
            phone: String(fd.get('phone') || ''),
            contact_email: String(fd.get('contact_email') || ''),
            bio: String(fd.get('bio') || ''),
            links: String(fd.get('links') || '').split(/\s+/).filter(Boolean),
          },
        });
        state.me = { ...state.me, ...updated };
        await loadBootstrap(true);
        toast('Profil direkt gespeichert.');
      } catch (err) {
        toast(err.message, true);
      }
    };
  }

  async function uploadMyImage(slot, file) {
    if (!file) return;
    try {
      const b64 = await fileToBase64(file);
      await api('/api/profile/image', { method: 'POST', body: { slot, image: b64 } });
      await loadBootstrap(true);
      renderRightDrawer();
      toast('Bild aktualisiert.');
    } catch (err) {
      toast(err.message, true);
    }
  }

  function renderDirectContactDetails(root) {
    const c = getActiveEntity();
    if (!c) return;
    root.innerHTML = `
      <div class="profile-hero">
        ${c.banner ? `<img class="banner-img" src="${esc(c.banner)}" alt="">` : ''}
      </div>
      <div class="drawer-avatar-center">
        ${avatarHtml(c, 'avatar-lg')}
        <strong style="font-size:17px;margin-top:8px;">${esc(c.name)}</strong>
        ${c.former_name ? `<span class="former-alias" style="margin-top:4px;">Früher: ${esc(c.former_name)}</span>` : ''}
        ${c.handle ? `<span class="muted">@${esc(c.handle)}</span>` : ''}
        <div class="badge-list">${(c.badges || []).map(b => `<span class="badge-pill">${esc(b)}</span>`).join('')}</div>
      </div>

      <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;">
        <button type="button" class="btn-secondary btn-sm" id="drwAudioBtn">📞 Audio-Call</button>
        <button type="button" class="btn-primary btn-sm" id="drwVideoBtn">🎥 Video-Call</button>
        <button type="button" class="btn-secondary btn-sm" id="drwSaveAbBtn">📇 Ins Adressbuch</button>
      </div>

      ${(c.phone || c.contact_email) ? `
        <div class="drawer-section">
          <h4>Kontaktdaten</h4>
          ${c.phone ? `<div style="font-size:13px;">📱 ${esc(c.phone)}</div>` : ''}
          ${c.contact_email ? `<div style="font-size:13px;">✉️ <a href="#" id="drwMailContactLink" style="color:var(--accent);">${esc(c.contact_email)}</a></div>` : ''}
        </div>` : ''}

      ${c.bio ? `<div class="drawer-section"><h4>Info</h4><p style="margin:0;white-space:pre-wrap;">${esc(c.bio)}</p></div>` : ''}

      ${(c.links && c.links.length) ? `
        <div class="drawer-section">
          <h4>Links</h4>
          ${c.links.map(u => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);overflow-wrap:anywhere;">${esc(u)}</a>`).join('')}
        </div>` : ''}

      <div class="drawer-section">
        <h4>Ordner / Spaces</h4>
        <div id="drwSpacesChecks"></div>
      </div>
    `;

    root.querySelector('#drwAudioBtn').onclick = () => window.SALCalls?.startCall('direct', c.id, 'audio');
    root.querySelector('#drwVideoBtn').onclick = () => window.SALCalls?.startCall('direct', c.id, 'video');
    const saveAbBtn = root.querySelector('#drwSaveAbBtn');
    if (saveAbBtn) {
      saveAbBtn.onclick = async () => {
        try {
          await api('/api/addressbook/contacts', {
            method: 'POST',
            body: {
              display_name: c.name,
              phone: c.phone || '',
              email: c.contact_email || '',
              notes: c.handle ? `@${c.handle}` : '',
            },
          });
          toast(`„${c.name}“ im Adressbuch gespeichert.`);
        } catch (err) { toast(err.message, true); }
      };
    }
    const mailLink = root.querySelector('#drwMailContactLink');
    if (mailLink) {
      mailLink.onclick = e => {
        e.preventDefault();
        activateRailMode('email', { composeTo: c.contact_email, composeName: c.name });
      };
    }
    renderSpaceCheckboxes(root.querySelector('#drwSpacesChecks'), 'direct', c.id);
  }

  function renderGroupInfoEditor(root) {
    const room = getActiveEntity();
    if (!room) return;
    const existingIds = new Set((room.members || []).map(m => m.id));
    const addCandidates = state.contacts.filter(c => !existingIds.has(c.id));

    root.innerHTML = `
      <div class="drawer-avatar-center" style="margin-top:4px;">
        ${avatarHtml(room, 'avatar-lg', true)}
        <label class="link-btn" style="font-size:12px;margin-top:4px;">
          📷 Gruppenbild ändern<input type="file" id="grpAvatarInput" accept="image/png,image/jpeg,image/webp" hidden>
        </label>
      </div>

      <div style="display:flex;gap:8px;justify-content:center;">
        <button type="button" class="btn-secondary btn-sm" id="grpAudioCallBtn">📞 Gruppen-Anruf</button>
        <button type="button" class="btn-primary btn-sm" id="grpVideoCallBtn">🎥 Gruppen-Video</button>
      </div>

      <form id="inlineGroupEditForm" class="drawer-section">
        <h4>Gruppe direkt bearbeiten</h4>
        <label><small class="muted">Gruppenname</small>
          <input type="text" name="name" value="${esc(room.name)}" maxlength="80" required>
        </label>
        <label><small class="muted">Beschreibung / Thema</small>
          <textarea name="description" rows="2" maxlength="400" placeholder="Beschreibung der Gruppe …">${esc(room.description || '')}</textarea>
        </label>
        <button type="submit" class="btn-primary btn-sm">✓ Sofort speichern</button>
      </form>

      <div class="drawer-section">
        <h4>Mitglieder (${room.member_count})</h4>
        ${addCandidates.length ? `
          <div style="display:flex;gap:6px;">
            <select id="grpAddMemberSelect">
              ${addCandidates.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}
            </select>
            <button type="button" class="btn-secondary btn-sm" id="grpAddMemberBtn">＋</button>
          </div>` : ''}
        <div id="grpMembersList" style="display:grid;gap:6px;"></div>
      </div>

      <div class="drawer-section">
        <h4>Ordner / Spaces</h4>
        <div id="grpSpacesChecks"></div>
      </div>

      <div class="drawer-section">
        <button type="button" class="ghost-btn btn-sm danger-text" id="leaveGroupBtn">Gruppe verlassen</button>
      </div>
    `;

    root.querySelector('#grpAudioCallBtn').onclick = () => window.SALCalls?.startCall('room', room.id, 'audio');
    root.querySelector('#grpVideoCallBtn').onclick = () => window.SALCalls?.startCall('room', room.id, 'video');

    root.querySelector('#grpAvatarInput').onchange = async e => {
      const f = e.target.files[0];
      if (!f) return;
      try {
        const b64 = await fileToBase64(f);
        const updated = await api(`/api/rooms/${room.id}`, { method: 'PATCH', body: { avatar_image: b64 } });
        replaceRoomInState(updated);
        toast('Gruppenbild gespeichert.');
      } catch (err) { toast(err.message, true); }
    };

    root.querySelector('#inlineGroupEditForm').onsubmit = async ev => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      try {
        const updated = await api(`/api/rooms/${room.id}`, {
          method: 'PATCH',
          body: { name: String(fd.get('name') || ''), description: String(fd.get('description') || '') },
        });
        replaceRoomInState(updated);
        toast('Gruppe aktualisiert.');
      } catch (err) { toast(err.message, true); }
    };

    const addBtn = root.querySelector('#grpAddMemberBtn');
    if (addBtn) {
      addBtn.onclick = async () => {
        const sel = root.querySelector('#grpAddMemberSelect');
        if (!sel?.value) return;
        try {
          const updated = await api(`/api/rooms/${room.id}/members`, {
            method: 'POST',
            body: { account_ids: [Number(sel.value)] },
          });
          replaceRoomInState(updated);
          toast('Mitglied hinzugefügt.');
        } catch (err) { toast(err.message, true); }
      };
    }

    const memList = root.querySelector('#grpMembersList');
    (room.members || []).forEach(m => {
      const div = document.createElement('div');
      div.className = 'member-row';
      const canRemove = (room.my_role === 'admin' || state.me?.chat_admin) && m.id !== state.me?.id;
      div.innerHTML = `
        <div class="member-row-info">
          ${avatarHtml(m, 'avatar-xs')}
          <strong>${esc(m.name)}</strong>
          ${m.role === 'admin' ? '<span class="role-mini-tag">Admin</span>' : ''}
        </div>
        ${canRemove ? `<button type="button" class="icon-btn icon-btn-xs danger-text" title="Entfernen">✕</button>` : ''}
      `;
      if (canRemove) {
        div.querySelector('button').onclick = async () => {
          try {
            await api(`/api/rooms/${room.id}/members/${m.id}`, { method: 'DELETE' });
            await loadBootstrap(true);
            toast(`${m.name} entfernt.`);
          } catch (err) { toast(err.message, true); }
        };
      }
      memList.append(div);
    });

    root.querySelector('#leaveGroupBtn').onclick = async () => {
      if (!confirm(`Gruppe „${room.name}“ wirklich verlassen?`)) return;
      try {
        await api(`/api/rooms/${room.id}/members/${state.me.id}`, { method: 'DELETE' });
        closeConversation();
        el('rightDrawer').hidden = true;
        state.drawerOpen = false;
        await loadBootstrap(false);
        toast('Gruppe verlassen.');
      } catch (err) { toast(err.message, true); }
    };

    renderSpaceCheckboxes(root.querySelector('#grpSpacesChecks'), 'room', room.id);
  }

  function replaceRoomInState(updated) {
    const idx = state.rooms.findIndex(r => r.id === updated.id);
    if (idx !== -1) state.rooms[idx] = updated;
    else state.rooms.unshift(updated);
    updateConversationHeader();
    renderSidebarList();
    if (state.drawerOpen) renderRightDrawer();
  }

  function renderSpaceCheckboxes(container, scope, targetId) {
    if (!state.spaces.length) {
      container.innerHTML = `<small class="muted">Noch keine eigenen Ordner angelegt (links über „＋“ erstellen).</small>`;
      return;
    }
    container.replaceChildren(...state.spaces.map(sp => {
      const lbl = document.createElement('label');
      lbl.className = 'check-item';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = scope === 'room' ? sp.rooms.includes(targetId) : sp.peers.includes(targetId);
      cb.onchange = async () => {
        const nextPeers = scope === 'direct'
          ? (cb.checked ? [...sp.peers, targetId] : sp.peers.filter(x => x !== targetId))
          : sp.peers;
        const nextRooms = scope === 'room'
          ? (cb.checked ? [...sp.rooms, targetId] : sp.rooms.filter(x => x !== targetId))
          : sp.rooms;
        try {
          const res = await api(`/api/spaces/${sp.id}`, {
            method: 'PATCH',
            body: { peers: nextPeers, rooms: nextRooms },
          });
          state.spaces = res.spaces;
          renderSidebarList();
        } catch (err) { toast(err.message, true); }
      };
      lbl.append(cb, document.createTextNode(sp.name));
      return lbl;
    }));
  }

  // -------------------------------------------------------------------------
  // Threads in Right Drawer
  // -------------------------------------------------------------------------
  async function openOrCreateMessageThread(m) {
    if (m.salEncrypted) { toast("Verschlüsselte Threads folgen später.", true); return; }
    if (m.thread) {
      await openThreadInDrawer(m.thread.id);
      return;
    }
    if (!state.activeConv) return;
    const defaultTitle = (m.body || 'Thread').slice(0, 48);
    try {
      const res = await api('/api/threads', {
        method: 'POST',
        body: {
          scope: state.activeConv.scope,
          target_id: state.activeConv.id,
          title: defaultTitle,
          root_message_id: m.id,
        },
      });
      m.thread = { id: res.thread.id, title: res.thread.title, reply_count: 0 };
      renderMessages(false);
      await openThreadInDrawer(res.thread.id);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function openThreadInDrawer(threadId) {
    state.activeThread = Number(threadId);
    await openDrawer('threads', 'conv');
  }

  async function renderThreadsDrawer(root) {
    if (!state.activeConv) {
      root.innerHTML = `<p class="muted">Wähle zuerst einen Chat oder eine Gruppe.</p>`;
      return;
    }

    if (state.activeThread) {
      try {
        const data = await api(`/api/messages?thread_id=${state.activeThread}`);
        state.threadMessages = data.messages || [];
        root.innerHTML = `
          <div class="thread-head-bar">
            <button type="button" class="icon-btn icon-btn-sm" id="backToThreadsBtn" title="Zurück">‹</button>
            <input type="text" id="threadTitleInline" class="inline-input" style="font-weight:700;" value="${esc(data.thread.title)}">
          </div>
          ${data.root_message ? `<div class="thread-root-quote"><small class="muted">${esc(data.root_message.sender?.name || '')}</small><div style="margin-top:2px;">${esc(data.root_message.body)}</div></div>` : ''}
          <div id="threadMsgStream" class="thread-stream"></div>
          <form id="threadSendForm" class="thread-composer">
            <input type="text" id="threadInput" placeholder="Nachricht senden …" autocomplete="off" required>
            <button type="submit" class="btn-primary btn-sm" title="Senden">➤</button>
          </form>
        `;
        root.querySelector('#backToThreadsBtn').onclick = () => {
          state.activeThread = null;
          renderThreadsDrawer(root);
        };
        const titleInp = root.querySelector('#threadTitleInline');
        titleInp.onblur = async () => {
          const val = titleInp.value.trim();
          if (val && val !== data.thread.title) {
            await api(`/api/threads/${state.activeThread}`, { method: 'PATCH', body: { title: val } }).catch(() => {});
          }
        };
        const stream = root.querySelector('#threadMsgStream');
        const meId = Number(state.me?.id || 0);
        if (state.threadMessages.length) {
          let lastDate = '';
          stream.replaceChildren();
          state.threadMessages.forEach(tm => {
            const mine = Boolean(tm.is_mine || (tm.sender && Number(tm.sender.id) === meId));
            const dl = formatDateLabel(tm.sent_at);
            if (dl && dl !== lastDate) {
              lastDate = dl;
              const div = document.createElement('div');
              div.className = 'date-divider';
              div.innerHTML = `<span>${esc(dl)}</span>`;
              stream.append(div);
            }
            const row = document.createElement('div');
            row.className = `msg-row ${mine ? 'is-mine' : 'is-theirs'}`;
            const av = tm.sender?.avatar
              ? `<img class="avatar avatar-sm" src="${esc(tm.sender.avatar)}" alt="">`
              : `<span class="avatar avatar-sm">${esc((tm.sender?.name || 'U').slice(0, 2).toUpperCase())}</span>`;
            row.innerHTML = `
              ${!mine ? av : ''}
              <div class="msg-bubble-wrap">
                <div class="msg-bubble" style="padding:8px 12px;">
                  ${!mine ? `<div class="msg-sender" style="font-size:11px;">${esc(tm.sender?.name || '')}</div>` : ''}
                  <div class="msg-text">${linkify(tm.body)}</div>
                  <div class="msg-meta"><span>${esc(formatShortTime(tm.sent_at))}</span></div>
                </div>
              </div>
              ${mine ? av : ''}
            `;
            stream.append(row);
          });
        } else {
          stream.innerHTML = `<small class="muted" style="margin:auto;">Noch keine Antworten in diesem Thread.</small>`;
        }
        stream.scrollTop = stream.scrollHeight;

        root.querySelector('#threadSendForm').onsubmit = async ev => {
          ev.preventDefault();
          const inp = root.querySelector('#threadInput');
          const txt = inp.value.trim();
          if (!txt) return;
          inp.value = '';
          try {
            await api('/api/messages', {
              method: 'POST',
              body: {
                scope: state.activeConv.scope,
                target_id: state.activeConv.id,
                thread_id: state.activeThread,
                body: txt,
              },
            });
            await renderThreadsDrawer(root);
            await loadMessages(false);
          } catch (err) { toast(err.message, true); }
        };
        return;
      } catch (err) {
        state.activeThread = null;
      }
    }

    const res = await api(`/api/threads?scope=${state.activeConv.scope}&target_id=${state.activeConv.id}`);
    state.threads = res.threads || [];
    root.innerHTML = `
      <form id="newThreadForm" style="display:flex;gap:6px;">
        <input type="text" id="newThreadTitle" placeholder="＋ Neuer Thread-Titel …" maxlength="120" required>
        <button type="submit" class="btn-primary btn-sm">Erstellen</button>
      </form>
      <div id="threadsListWrap" style="display:grid;gap:8px;"></div>
    `;
    root.querySelector('#newThreadForm').onsubmit = async ev => {
      ev.preventDefault();
      const title = root.querySelector('#newThreadTitle').value.trim();
      if (!title) return;
      try {
        const created = await api('/api/threads', {
          method: 'POST',
          body: { scope: state.activeConv.scope, target_id: state.activeConv.id, title },
        });
        state.activeThread = created.thread.id;
        renderThreadsDrawer(root);
      } catch (err) { toast(err.message, true); }
    };

    const listWrap = root.querySelector('#threadsListWrap');
    if (!state.threads.length) {
      listWrap.innerHTML = `<p class="muted" style="text-align:center;">Noch keine Threads in dieser Unterhaltung.</p>`;
      return;
    }
    listWrap.replaceChildren(...state.threads.map(t => {
      const card = document.createElement('div');
      card.className = 'thread-card';
      card.innerHTML = `
        <div>
          <strong>🧵 ${esc(t.title)}</strong>
          <div class="muted" style="font-size:11.5px;">${t.reply_count} Antworten</div>
        </div>
        <span>→</span>
      `;
      card.onclick = () => { state.activeThread = t.id; renderThreadsDrawer(root); };
      return card;
    }));
  }

  // -------------------------------------------------------------------------
  // Modals: New Direct Chat / New Group Chat & Space Assignment
  // -------------------------------------------------------------------------
  function openModal(title, renderFn) {
    el('modalTitle').textContent = title;
    const body = el('modalBody');
    el('modalCard').classList.remove('security-wide');
    body.replaceChildren();
    renderFn(body);
    el('modalBackdrop').hidden = false;
  }

  function closeModal() {
    el('modalBackdrop').hidden = true;
  }

  // -------------------------------------------------------------------------
  // Spacious Profile, Unified Platform-Linking & Live Design Studio Modal
  // -------------------------------------------------------------------------
  function openStudioModal(tab = 'profile') {
    studioTab = tab;
    el('studioBackdrop').hidden = false;
    renderStudioModal();
  }

  function closeStudioModal() {
    el('studioBackdrop').hidden = true;
  }

  async function renderStudioModal() {
    document.querySelectorAll('#studioTabs [data-stab]').forEach(b => {
      b.classList.toggle('is-active', b.dataset.stab === studioTab);
      b.onclick = () => { studioTab = b.dataset.stab; renderStudioModal(); };
    });
    const body = el('studioBody');
    el('studioTabs').querySelector('[data-stab=appsecurity]').hidden = !window.SALAppSecurity;
    if (studioTab === 'appsecurity') { renderAppSecurity(body); return; }
    if (studioTab === 'profile') {
      renderStudioProfileTab(body);
    } else if (studioTab === 'platforms') {
      await renderStudioPlatformsTab(body);
    } else {
      renderStudioDesignTab(body);
    }
  }

  function renderAppSecurity(root) {
    root.innerHTML = `<div class="studio-card"><h4>App-Sicherheit</h4><p class="muted">Diese Einstellung gilt nur auf diesem Smartphone.</p><label>Sperrmethode<select id="appLockMode"><option value="off">Ohne App-Sperre</option><option value="bio">Biometrie oder Gerätecode</option><option value="pin">Nur Geräte-PIN / Passwort</option></select></label><label>Automatisch sperren nach<select id="appLockDelay"><option value="0">Sofort</option><option value="30000">30 Sekunden</option><option value="60000">1 Minute</option><option value="300000">5 Minuten</option></select></label><label><input type="checkbox" id="appScreenshots"> Screenshots erlauben (auch bei aktivierter App-Sperre)</label><button class="pill" id="appLockSave" disabled>Speichern</button><button class="pill" id="appLockNow" disabled>Jetzt sperren</button><p class="muted" id="appLockStatus" role="status">Einstellungen werden geladen …</p></div>`;
    const bridge=window.SALAppSecurity, mode=root.querySelector('#appLockMode'), delay=root.querySelector('#appLockDelay'), save=root.querySelector('#appLockSave'), lock=root.querySelector('#appLockNow'), status=root.querySelector('#appLockStatus');
    if(!bridge){status.textContent='Nur in der aktuellen Android-App verfügbar.';return;}
    let timer;
    const send=(data)=>{clearTimeout(timer);status.textContent='Bitte warten …';save.disabled=true;bridge.postMessage(JSON.stringify(data));timer=setTimeout(()=>{if(save.isConnected){status.textContent='Keine Bestätigung erhalten. Bitte erneut versuchen.';save.disabled=false;}},30000);};
    bridge.onmessage=e=>{clearTimeout(timer);if(!mode.isConnected)return;try{const p=JSON.parse(e.data);mode.value=p.mode;root.querySelector('#appScreenshots').checked=p.screenshots===true;delay.value=String(p.delay);mode.querySelector('[value=pin]').disabled=!p.pinSupported;delay.disabled=mode.value==='off';save.disabled=false;lock.disabled=p.mode==='off';status.textContent=p.ok?'Einstellungen aktuell.':'Änderung nicht übernommen.';}catch(_){status.textContent='Einstellungen konnten nicht gelesen werden.';}};
    mode.onchange=()=>{delay.disabled=mode.value==='off';};
    save.onclick=()=>send({action:'save',mode:mode.value,delay:Number(delay.value),screenshots:root.querySelector('#appScreenshots').checked});
    lock.onclick=()=>send({action:'lock'});
    send({action:'get'});
  }

  function renderStudioProfileTab(root) {
    const me = state.me;
    if (!me) return;
    root.innerHTML = `
      <div class="studio-grid-2">
        <div class="studio-card">
          <h4>Vorschau &amp; Bilder</h4>
          <div class="profile-hero" style="min-height:115px;">
            ${me.banner ? `<img class="banner-img" style="height:115px;" src="${esc(me.banner)}" alt="">` : ''}
          </div>
          <div class="drawer-avatar-center">
            ${avatarHtml(me, 'avatar-lg')}
            <strong style="font-size:18px;margin-top:8px;">${esc(me.name)}</strong>
            ${me.former_name ? `<span class="former-alias" style="margin-top:4px;">Früher: ${esc(me.former_name)}</span>` : ''}
            ${me.handle ? `<span class="muted">@${esc(me.handle)}</span>` : ''}
            <div class="badge-list">${(me.badges || []).map(b => `<span class="badge-pill">${esc(b)}</span>`).join('')}</div>
          </div>
          <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:6px;">
            <label class="btn-secondary btn-sm" style="cursor:pointer;">
              📷 Profilbild<input type="file" id="stAvatarFile" accept="image/png,image/jpeg,image/webp" hidden>
            </label>
            ${me.avatar ? `<button type="button" class="ghost-btn btn-sm danger-text" id="stAvatarRem">✕</button>` : ''}
            <label class="btn-secondary btn-sm" style="cursor:pointer;">
              🖼 Titelbild<input type="file" id="stBannerFile" accept="image/png,image/jpeg,image/webp" hidden>
            </label>
            ${me.banner ? `<button type="button" class="ghost-btn btn-sm danger-text" id="stBannerRem">✕</button>` : ''}
          </div>
        </div>

        <form id="studioProfileForm" class="studio-card">
          <h4>Profil-Angaben direkt bearbeiten</h4>
          <label><small class="muted">Anzeigename / Kanal-Titel</small>
            <input type="text" name="title" value="${esc(me.name)}" maxlength="120" required>
          </label>
          <label><small class="muted">@Handle (eindeutige Adresse)</small>
            <input type="text" name="handle" value="${esc(me.handle || '')}" placeholder="z. B. empathic_leon">
          </label>
          <label><small class="muted">Telefonnummer (damit Kontakte dich über Nummer finden)</small>
            <input type="text" name="phone" value="${esc(me.phone || '')}" placeholder="z. B. +49 176 12345678">
          </label>
          <label><small class="muted">E-Mail im Profil (damit Kontakte dich über E-Mail finden)</small>
            <input type="email" name="contact_email" value="${esc(me.contact_email || '')}" placeholder="admin@example.local">
          </label>
          <label><small class="muted">Über mich / Bio</small>
            <textarea name="bio" rows="3" maxlength="600" placeholder="Kurze Beschreibung …">${esc(me.bio || '')}</textarea>
          </label>
          <label><small class="muted">Website-Links (eine Adresse pro Zeile)</small>
            <textarea name="links" rows="3">${esc((me.links || []).join('\n'))}</textarea>
          </label>
          <button type="submit" class="btn-primary">✓ Profil sofort speichern</button>
        </form>
      </div>
    `;
    root.querySelector('#stAvatarFile').onchange = async e => { await uploadMyImage('avatar', e.target.files[0]); renderStudioModal(); };
    root.querySelector('#stBannerFile').onchange = async e => { await uploadMyImage('banner', e.target.files[0]); renderStudioModal(); };
    const remAv = root.querySelector('#stAvatarRem');
    if (remAv) remAv.onclick = async () => { await api('/api/profile/image', { method: 'POST', body: { slot: 'avatar', remove: true } }); await loadBootstrap(true); renderStudioModal(); toast('Profilbild entfernt.'); };
    const remBn = root.querySelector('#stBannerRem');
    if (remBn) remBn.onclick = async () => { await api('/api/profile/image', { method: 'POST', body: { slot: 'banner', remove: true } }); await loadBootstrap(true); renderStudioModal(); toast('Titelbild entfernt.'); };
    root.querySelector('#studioProfileForm').onsubmit = async ev => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      try {
        await api('/api/profile', {
          method: 'PATCH',
          body: {
            title: String(fd.get('title') || ''),
            handle: String(fd.get('handle') || ''),
            phone: String(fd.get('phone') || ''),
            contact_email: String(fd.get('contact_email') || ''),
            bio: String(fd.get('bio') || ''),
            links: String(fd.get('links') || '').split(/\s+/).filter(Boolean),
          },
        });
        await loadBootstrap(true);
        renderStudioModal();
        toast('Profil gespeichert.');
      } catch (err) { toast(err.message, true); }
    };
  }

  async function renderStudioPlatformsTab(root) {
    const me = state.me;
    if (!me) return;
    const links = me.platform_links || {};
    const mergeCandidates = state.contacts.filter(c => c.id !== me.id && (c.is_own_channel || me.chat_admin));

    root.innerHTML = `
      <div class="studio-card" style="border-color:var(--accent);">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
          <div>
            <h4>✨ Plattform-Profile als EIN gemeinsames Profil verknüpfen</h4>
            <p class="muted" style="margin:4px 0 0;font-size:13px;">
              Verknüpfte Profile aus <strong>SAL Music (Artist)</strong>, <strong>SAL Videos (Channel)</strong> und <strong>SAL Social (Fanpage)</strong> schreiben und empfangen als ein gemeinsamer Chat-Kontakt – egal von welcher Plattform.
            </p>
          </div>
          <button type="button" class="btn-primary" id="autoMergeBtn">⚡ Gleiche Namen automatisch zusammenführen</button>
        </div>
      </div>

      <div class="studio-grid-2">
        <div class="studio-card">
          <h4>Verknüpfte Plattformen für „${esc(me.name)}“</h4>
          <div id="platformLinksList" style="display:grid;gap:10px;"></div>
        </div>

        <div class="studio-card">
          <h4>Profilbild &amp; Bio synchronisieren</h4>
          <p class="muted" style="margin:0;font-size:13px;">Übernimmt Titel, Beschreibung, Profilbild und Titelbild direkt von einer verknüpften Plattform.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn-secondary btn-sm" data-sync="video">📺 Von SAL Videos laden</button>
            <button type="button" class="btn-secondary btn-sm" data-sync="music">🎵 Von SAL Music laden</button>
          </div>

          <h4 style="margin-top:8px;">Doppeltes Profil direkt zusammenführen</h4>
          ${mergeCandidates.length ? `
            <div style="display:flex;gap:8px;">
              <select id="manualMergeSelect">
                ${mergeCandidates.map(c => `<option value="${c.id}">${esc(c.name)} (${esc((c.badges || []).join(', '))})</option>`).join('')}
              </select>
              <button type="button" class="btn-primary btn-sm" id="manualMergeBtn">Verknüpfen</button>
            </div>
          ` : '<small class="muted">Keine weiteren unverbundenen eigenen Profile gefunden.</small>'}

          ${(me.linked_profiles && me.linked_profiles.length) ? `
            <div style="display:grid;gap:6px;margin-top:6px;">
              <small class="muted">Bereits in „${esc(me.name)}“ zusammengeführt:</small>
              ${me.linked_profiles.map(lp => `
                <div class="member-row">
                  <span><strong>${esc(lp.name)}</strong> <span class="role-mini-tag">${esc((lp.badges || []).join(' · '))}</span></span>
                  <button type="button" class="ghost-btn btn-sm danger-text" data-unmerge="${lp.id}">Trennen</button>
                </div>
              `).join('')}
            </div>
          ` : ''}
        </div>
      </div>
    `;

    root.querySelector('#autoMergeBtn').onclick = async () => {
      try {
        const res = await api('/api/profile/auto-merge', { method: 'POST' });
        await loadBootstrap(true);
        renderStudioModal();
        toast(res.merged_count > 0 ? `${res.merged_count} doppelte Plattform-Profile zusammengeführt!` : 'Alle passenden Profile sind bereits verknüpft.');
      } catch (err) { toast(err.message, true); }
    };

    root.querySelectorAll('[data-sync]').forEach(btn => {
      btn.onclick = async () => {
        try {
          await api('/api/profile/platform-sync', { method: 'POST', body: { source: btn.dataset.sync } });
          await loadBootstrap(true);
          renderStudioModal();
          toast('Profildaten erfolgreich synchronisiert.');
        } catch (err) { toast(err.message, true); }
      };
    });

    const mergeBtn = root.querySelector('#manualMergeBtn');
    if (mergeBtn) {
      mergeBtn.onclick = async () => {
        const sel = root.querySelector('#manualMergeSelect');
        if (!sel?.value) return;
        try {
          await api('/api/profile/merge', { method: 'POST', body: { source_account_id: Number(sel.value) } });
          await loadBootstrap(true);
          renderStudioModal();
          toast('Profile zu einer Identität verknüpft.');
        } catch (err) { toast(err.message, true); }
      };
    }

    root.querySelectorAll('[data-unmerge]').forEach(btn => {
      btn.onclick = async () => {
        try {
          await api('/api/profile/merge', { method: 'POST', body: { source_account_id: Number(btn.dataset.unmerge), unmerge: true } });
          await loadBootstrap(true);
          renderStudioModal();
          toast('Verknüpfung gelöst.');
        } catch (err) { toast(err.message, true); }
      };
    });

    // Populate platform link controls (Music, Videos, Social)
    const pWrap = root.querySelector('#platformLinksList');
    const specs = [
      ['music', '🎵 SAL Music (Artist)'],
      ['video', '📺 SAL Videos (Channel)'],
      ['social', '💜 SAL Social (Fanpage)'],
    ];
    for (const [plat, label] of specs) {
      const box = document.createElement('div');
      box.className = 'member-row';
      box.style.flexWrap = 'wrap';
      const linkedId = links[plat];
      box.innerHTML = `
        <div>
          <strong>${label}</strong>
          <div class="muted" style="font-size:12px;">${linkedId ? `Verbunden (ID #${linkedId})` : 'Noch nicht verknüpft'}</div>
        </div>
        <div style="display:flex;gap:6px;">
          <button type="button" class="btn-secondary btn-sm" data-pick-plat="${plat}">${linkedId ? 'Ändern' : 'Verknüpfen'}</button>
          ${linkedId ? `<button type="button" class="ghost-btn btn-sm danger-text" data-unlink-plat="${plat}">Lösen</button>` : ''}
        </div>
      `;
      box.querySelector(`[data-pick-plat="${plat}"]`).onclick = async () => {
        try {
          const res = await api(`/api/profile/platform-choices?platform=${plat}`);
          const choices = res.choices || [];
          openModal(`${label} auswählen`, mBody => {
            if (!choices.length) {
              mBody.innerHTML = `<p class="muted">Keine Profile gefunden. Prüfe ggf. in der Verwaltung unter „SAL Plattform-APIs“, ob URL und API-Key hinterlegt sind.</p>`;
              return;
            }
            mBody.replaceChildren(...choices.map(ch => {
              const b = document.createElement('button');
              b.type = 'button';
              b.className = 'chat-row';
              b.innerHTML = `<strong>${esc(ch.title)}</strong><span class="muted">#${ch.id}</span>`;
              b.onclick = async () => {
                await api('/api/profile/platform-link', { method: 'POST', body: { platform: plat, external_id: ch.id } });
                closeModal();
                await loadBootstrap(true);
                renderStudioModal();
                toast(`${ch.title} verknüpft.`);
              };
              return b;
            }));
          });
        } catch (err) { toast(err.message, true); }
      };
      const unlinkBtn = box.querySelector(`[data-unlink-plat="${plat}"]`);
      if (unlinkBtn) {
        unlinkBtn.onclick = async () => {
          await api('/api/profile/platform-unlink', { method: 'POST', body: { platform: plat } });
          await loadBootstrap(true);
          renderStudioModal();
          toast('Verknüpfung entfernt.');
        };
      }
      pWrap.append(box);
    }
  }

  function renderStudioDesignTab(root) {
    const swatches = ['#2563eb', '#059669', '#7c3aed', '#e11d48', '#d97706', '#0284c7'];
    root.innerHTML = `
      <div class="studio-grid-2">
        <div class="studio-card">
          <h4>📏 Größen &amp; Layout (sofort live)</h4>
          <label>Linke Seitenleiste <select id="salRailMode">${[['auto','Automatisch'],['manual','Einklappbar'],['always','Immer sichtbar']].map(([k,l])=>`<option value="${k}" ${railPreference()===k?'selected':''}>${l}</option>`).join('')}</select></label>
          <label>Chat-Darstellung <select id="salLayoutSelect">${[['bubble','Sprechblasen'],['classic','Klassisch'],['modern','Modern'],['compact','Kompakt'],['minimal','Minimalistisch']].map(([k,l])=>`<option value="${k}" ${localPrefs().layout===k?'selected':''}>${l}</option>`).join('')}</select></label>
          <label style="display:block;margin:10px 0"><input type="checkbox" id="salAvatarToggle" ${localPrefs().avatars?'checked':''}> Profilbilder neben Nachrichten</label>
          <div class="range-row">
            <div class="range-row-head"><span>Schriftgröße / Skalierung</span><span id="lblFontScale">${uiPrefs.font_scale} %</span></div>
            <input type="range" id="rngFontScale" min="85" max="135" step="5" value="${uiPrefs.font_scale}">
          </div>
          <div class="range-row">
            <div class="range-row-head"><span>Breite der Chatliste</span><span id="lblSidebarW">${uiPrefs.sidebar_width} px</span></div>
            <input type="range" id="rngSidebarW" min="280" max="460" step="10" value="${uiPrefs.sidebar_width}">
          </div>
          <div>
            <small class="muted" style="font-weight:600;display:block;margin-bottom:6px;">Nachrichten-Abstand</small>
            <div class="filter-pills" style="padding:0;">
              ${[['compact', 'Kompakt'], ['standard', 'Standard'], ['spacious', 'Großzügig']].map(([k, l]) =>
                `<button type="button" class="pill ${uiPrefs.density === k ? 'is-active' : ''}" data-dens="${k}">${l}</button>`
              ).join('')}
            </div>
          </div>
          <div>
            <small class="muted" style="font-weight:600;display:block;margin-bottom:6px;">Sprechblasen-Stil</small>
            <div class="filter-pills" style="padding:0;">
              ${[['rounded', 'Modern'], ['sharp', 'Kantig'], ['wide', 'Breit'], ['pill', 'Extra rund']].map(([k, l]) =>
                `<button type="button" class="pill ${uiPrefs.bubble_style === k ? 'is-active' : ''}" data-bub="${k}">${l}</button>`
              ).join('')}
            </div>
          </div>
        </div>

        <div class="studio-card">
          <h4>🎨 Farben &amp; Design-Modus</h4>
          <div>
            <small class="muted" style="font-weight:600;display:block;margin-bottom:6px;">Farbschema</small>
            <div class="filter-pills" style="padding:0;">
              ${[['light', '☀️ Hell'], ['dark', '🌙 Dunkel'], ['midnight', '🌌 Mitternacht'], ['system', '⚙️ System']].map(([k, l]) =>
                `<button type="button" class="pill ${uiPrefs.theme === k ? 'is-active' : ''}" data-thm="${k}">${l}</button>`
              ).join('')}
            </div>
          </div>
          <div>
            <small class="muted" style="font-weight:600;display:block;margin-bottom:6px;">Akzentfarbe</small>
            <div class="swatch-row">
              ${swatches.map(hex => `<button type="button" class="swatch-btn ${uiPrefs.accent === hex ? 'is-active' : ''}" style="background:${hex};" data-acc="${hex}" title="${hex}"></button>`).join('')}
              <input type="color" id="customAccentPicker" value="${esc(uiPrefs.accent)}" style="width:36px;height:32px;padding:2px;cursor:pointer;">
            </div>
          </div>
          <div>
            <label for="salChatBackground">Chat-Hintergrund</label>
            <select id="salChatBackground">${[['plain','Einfarbig'],['dots','Punkte'],['grid','Raster'],['waves','Diagonal']].map(([k,l]) => `<option value="${k}" ${uiPrefs.chat_background===k?'selected':''}>${l}</option>`).join('')}</select>
          </div>
          <div>
            <label for="salBubbleColor">Eigene Nachrichten</label>
            <select id="salBubbleColor"><option value="accent" ${uiPrefs.bubble_color==='accent'?'selected':''}>Akzentfarbe</option><option value="neutral" ${uiPrefs.bubble_color==='neutral'?'selected':''}>Neutral</option></select>
          </div>
          <div style="margin-top:8px;">
            <button type="button" class="btn-secondary btn-sm" id="resetUiPrefsBtn">↺ Auf Standard zurücksetzen</button>
          </div>
        </div>
      </div>
    `;

    root.querySelector('#salRailMode').onchange = e => { try { localStorage.setItem('sal-rail-mode',e.target.value); } catch (_) {} railOverride=null; updateSmartRail(); };
    root.querySelector('#rngFontScale').oninput = e => {
      el('lblFontScale').textContent = e.target.value + ' %';
      applyUiPrefs({ font_scale: Number(e.target.value) }, true);
    };
    root.querySelector('#rngSidebarW').oninput = e => {
      el('lblSidebarW').textContent = e.target.value + ' px';
      applyUiPrefs({ sidebar_width: Number(e.target.value) }, true);
    };
    root.querySelectorAll('[data-dens]').forEach(b => {
      b.onclick = () => { applyUiPrefs({ density: b.dataset.dens }, true); renderStudioDesignTab(root); };
    });
    root.querySelectorAll('[data-bub]').forEach(b => {
      b.onclick = () => { applyUiPrefs({ bubble_style: b.dataset.bub }, true); renderStudioDesignTab(root); };
    });
    root.querySelector('#salLayoutSelect').onchange=e=>saveLocalPrefs({layout:e.target.value});
    root.querySelector('#salAvatarToggle').onchange=e=>saveLocalPrefs({avatars:e.target.checked});
    root.querySelectorAll('[data-thm]').forEach(b => {
      b.onclick = () => { applyUiPrefs({ theme: b.dataset.thm }, true); renderStudioDesignTab(root); };
    });
    root.querySelectorAll('[data-acc]').forEach(b => {
      b.onclick = () => { applyUiPrefs({ accent: b.dataset.acc }, true); renderStudioDesignTab(root); };
    });
    root.querySelector('#customAccentPicker').oninput = e => {
      applyUiPrefs({ accent: e.target.value }, true);
    };
    root.querySelector('#salChatBackground').onchange = e => applyUiPrefs({chat_background:e.target.value}, true);
    root.querySelector('#salBubbleColor').onchange = e => applyUiPrefs({bubble_color:e.target.value}, true);
    root.querySelector('#resetUiPrefsBtn').onclick = () => {
      applyUiPrefs({ ...DEFAULT_UI_PREFS }, true);
      saveLocalPrefs({layout:localDefaults.layout,avatars:localDefaults.avatars});
      renderStudioDesignTab(root);
      toast('Design auf Standard zurückgesetzt.');
    };
  }

  function openNewChatOrGroupModal(defaultMode = 'group') {
    openModal('Neue Unterhaltung / Gruppe', body => {
      body.innerHTML = `
        <div class="filter-pills" style="padding:0;">
          <button type="button" class="pill ${defaultMode === 'group' ? 'is-active' : ''}" data-m="group">👥 Neuer Gruppenchat</button>
          <button type="button" class="pill ${defaultMode === 'direct' ? 'is-active' : ''}" data-m="direct">💬 Einzelchat starten</button>
        </div>
        <div id="modalDynamicPane"></div>
      `;
      const pane = body.querySelector('#modalDynamicPane');
      const renderPane = mode => {
        body.querySelectorAll('[data-m]').forEach(b => b.classList.toggle('is-active', b.dataset.m === mode));
        if (mode === 'direct') {
          pane.innerHTML = `
            <div style="margin-bottom:8px;">
              <input type="search" id="directContactSearch" placeholder="Name, früherer Name, Telefonnummer oder E-Mail suchen …" autocomplete="off">
            </div>
            <div class="check-list" id="directContactResults"></div>
          `;
          const resBox = pane.querySelector('#directContactResults');
          const drawDirectList = list => {
            resBox.innerHTML = list.map(c => `
              <button type="button" class="chat-row" data-pick="${c.id}">
                ${avatarHtml(c, 'avatar-sm')}
                <div class="chat-row-body">
                  <div class="chat-row-name">
                    ${esc(window.SALContactLinks?.name(c) || c.name)}
                    ${c.former_name ? `<span class="former-alias" style="margin-left:4px;">Früher: ${esc(c.former_name)}</span>` : ''}
                  </div>
                  <div class="chat-row-preview">${esc([c.handle ? '@' + c.handle : '', c.phone || '', c.contact_email || ''].filter(Boolean).join(' · ') || 'Chat starten')}</div>
                </div>
              </button>
            `).join('') || '<p class="muted" style="padding:12px;">Kein Nutzer gefunden.</p>';
            resBox.querySelectorAll('[data-pick]').forEach(btn => {
              btn.onclick = () => {
                closeModal();
                openConversation('direct', Number(btn.dataset.pick));
              };
            });
            window.SALContactLinks?.appendResults(resBox, pane.querySelector('#directContactSearch').value, state.contacts);
          };
          drawDirectList(state.contacts);
          window.SALContactLinks?.load().then(() => { if (pane.isConnected && pane.querySelector('#directContactSearch')) pane.querySelector('#directContactSearch').dispatchEvent(new Event('input')); }).catch(e => toast(e.message,true));
          const sInp = pane.querySelector('#directContactSearch');
          let searchTimer = null;
          sInp.oninput = () => {
            const q = sInp.value.trim().toLowerCase();
            clearTimeout(searchTimer);
            if (!q) { drawDirectList(state.contacts); return; }
            const qDig = q.replace(/[^0-9]/g, '');
            const localMatches = state.contacts.filter(c => {
              const fn = Array.isArray(c.former_names) ? c.former_names.join(' ') : (c.former_name || '');
              const hay = `${c.name} ${c.handle || ''} ${fn} ${c.phone || ''} ${c.contact_email || ''}`.toLowerCase();
              if (hay.includes(q)) return true;
              if (qDig.length >= 3 && c.phone && String(c.phone).replace(/[^0-9]/g, '').includes(qDig)) return true;
              return false;
            });
            drawDirectList(localMatches);
            clearTimeout(searchTimer);
            if (q.length >= 2) {
              searchTimer = setTimeout(async () => {
                try {
                  const srv = await api(`/api/users/search?q=${encodeURIComponent(q)}`);
                  if (!sInp.isConnected || sInp.value.trim().toLowerCase() !== q) return;
                  const merged = [...localMatches];
                  (srv.users || []).forEach(u => {
                    if (!state.contacts.some(x => x.id === u.id)) state.contacts.push(u);
                    if (!merged.some(x => x.id === u.id)) merged.push(u);
                  });
                  drawDirectList(merged);
                } catch (_) {}
              }, 220);
            }
          };
          setTimeout(() => sInp.focus(), 20);
        } else {
          pane.innerHTML = `
            <form id="createGroupForm" class="stack-form">
              <label><span>Gruppenname</span><input name="name" required maxlength="80" placeholder="z. B. Label-Team / Produktion"></label>
              <label><span>Beschreibung (optional)</span><input name="description" maxlength="400" placeholder="Thema der Gruppe …"></label>
              <div>
                <small style="font-weight:600;">Teilnehmer auswählen</small>
                <div class="check-list" style="margin-top:5px;">
                  ${state.contacts.map(c => `
                    <label class="check-item">
                      <input type="checkbox" value="${c.id}">
                      ${avatarHtml(c, 'avatar-xs')}
                      <span>${esc(c.name)}</span>
                    </label>
                  `).join('') || '<small class="muted">Noch keine Kontakte vorhanden.</small>'}
                </div>
              </div>
              <button type="submit" class="btn-primary">Gruppenchat erstellen</button>
            </form>
          `;
          pane.querySelector('#createGroupForm').onsubmit = async ev => {
            ev.preventDefault();
            const fd = new FormData(ev.target);
            const members = [...pane.querySelectorAll('input[type="checkbox"]:checked')].map(i => Number(i.value));
            try {
              const room = await api('/api/rooms', {
                method: 'POST',
                body: {
                  name: String(fd.get('name') || ''),
                  description: String(fd.get('description') || ''),
                  member_ids: members,
                },
              });
              state.rooms.unshift(room);
              closeModal();
              renderSidebarList();
              openConversation('room', room.id);
              toast(`Gruppe „${room.name}“ erstellt.`);
            } catch (err) { toast(err.message, true); }
          };
        }
      };
      body.querySelectorAll('[data-m]').forEach(b => { b.onclick = () => renderPane(b.dataset.m); });
      renderPane(defaultMode);
    });
  }

  function openSpaceAssignModal(sp) {
    openModal(`Ordner „${sp.name}“ zuordnen`, body => {
      body.innerHTML = `
        <div class="check-list">
          ${state.rooms.map(r => `
            <label class="check-item">
              <input type="checkbox" data-kind="room" value="${r.id}" ${sp.rooms.includes(r.id) ? 'checked' : ''}>
              <span>👥 ${esc(r.name)}</span>
            </label>
          `).join('')}
          ${state.contacts.map(c => `
            <label class="check-item">
              <input type="checkbox" data-kind="peer" value="${c.id}" ${sp.peers.includes(c.id) ? 'checked' : ''}>
              <span>💬 ${esc(c.name)}</span>
            </label>
          `).join('')}
        </div>
        <button type="button" class="btn-primary" id="saveSpaceAssignBtn">Zuordnung speichern</button>
      `;
      body.querySelector('#saveSpaceAssignBtn').onclick = async () => {
        const peers = [...body.querySelectorAll('input[data-kind="peer"]:checked')].map(i => Number(i.value));
        const rooms = [...body.querySelectorAll('input[data-kind="room"]:checked')].map(i => Number(i.value));
        try {
          const res = await api(`/api/spaces/${sp.id}`, { method: 'PATCH', body: { peers, rooms } });
          state.spaces = res.spaces;
          closeModal();
          renderSidebarList();
          toast('Ordner aktualisiert.');
        } catch (err) { toast(err.message, true); }
      };
    });
  }

  // -------------------------------------------------------------------------
  // Centered AJAX Admin Popup (Left Sidebar Navigation)
  // -------------------------------------------------------------------------
  const ADMIN_TITLES = {
    overview: '📊 System-Übersicht',
    users: '👥 Benutzerverwaltung',
    groups: '🛡️ Rechtegruppen',
    general: '🎨 Branding & Registrierung',
    calls: '📞 Audio/Video Calls & TURN-Server',
    platforms: '🔌 SAL Plattform-APIs',
    whatsapp: '💬 WhatsApp Multi-Device Bridge',
    smtp: '📧 E-Mail / SMTP-Server',
    seo: '🔍 SEO, Open Graph & Wachstum',
  };

  async function renderAdminDrawer() {
    const content = el('adminDrawerContent');
    el('adminSectionTitle').textContent = ADMIN_TITLES[state.adminTab] || 'Verwaltung';
    document.querySelectorAll('#adminTabs [data-atab]').forEach(b => {
      b.classList.toggle('is-active', b.dataset.atab === state.adminTab);
      b.onclick = () => { state.adminTab = b.dataset.atab; renderAdminDrawer(); };
    });

    try {
      const data = await api('/api/admin/overview');
      const cfg = data.settings || {};
      const stats = data.stats || {};

      if (state.adminTab === 'overview') {
        content.innerHTML = `
          <div class="stats-grid">
            <div class="stat-tile"><strong>${stats.users ?? 0}</strong><span>Benutzerkonten</span></div>
            <div class="stat-tile"><strong>${stats.sessions ?? 0}</strong><span>Aktive Sitzungen</span></div>
            <div class="stat-tile"><strong>${stats.messages ?? 0}</strong><span>Nachrichten</span></div>
            <div class="stat-tile"><strong>${stats.rooms ?? 0}</strong><span>Gruppenchats</span></div>
            <div class="stat-tile"><strong>${stats.active_calls ?? 0}</strong><span>Laufende Calls</span></div>
            <div class="stat-tile"><strong>${stats.active_statuses ?? 0}</strong><span>24h Status aktiv</span></div>
          </div>
          <div class="admin-card">
            <h3>Schnellaktionen</h3>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn-primary btn-sm" id="admQuickNewUser">＋ Benutzer anlegen</button>
              <button type="button" class="btn-secondary btn-sm" id="admQuickAutoMerge">⚡ Plattform-Profile zusammenführen</button>
              <button type="button" class="btn-secondary btn-sm" id="admQuickWa">💬 WhatsApp verbinden</button>
            </div>
          </div>
        `;
        content.querySelector('#admQuickNewUser').onclick = () => { state.adminTab = 'users'; renderAdminDrawer(); };
        content.querySelector('#admQuickAutoMerge').onclick = async () => {
          const r = await api('/api/profile/auto-merge', { method: 'POST' });
          await loadBootstrap(true);
          toast(`${r.merged_count || 0} Profile zusammengeführt.`);
        };
        content.querySelector('#admQuickWa').onclick = () => { el('adminDrawer').hidden = true; state.railMode = 'whatsapp'; openWhatsAppStage(); renderNavRail(); };
      } else if (state.adminTab === 'general') {
        content.innerHTML = `
          <form id="admSettingsForm" class="admin-card">
            <h3>Branding, Registrierung &amp; Rechtliches</h3>
            <label><small>App-Name</small><input name="app_name" value="${esc(cfg.app_name || 'SAL Chat')}"></label>
            <label><small>Öffentliche Chat-URL</small><input name="public_url" value="${esc(cfg.public_url || '')}" placeholder="https://example.local"></label>
            <label><small>Logo-URL (optional)</small><input name="logo" value="${esc(cfg.logo || '')}"></label>
            <label><small>Einladungscode für Selbstregistrierung</small><input name="invite_code" value="${esc(cfg.invite_code || '')}" placeholder="z. B. SAL-2026"></label>
            <label class="check-item"><input type="checkbox" id="admOpenReg" ${cfg.open_registration === 'true' ? 'checked' : ''}> Offene Registrierung ohne Einladungscode erlauben</label>
            <label><small>Kontakt-Hinweis</small><textarea name="contact" rows="2">${esc(cfg.contact || '')}</textarea></label>
            <label><small>Impressum</small><textarea name="imprint" rows="2">${esc(cfg.imprint || '')}</textarea></label>
            <button type="submit" class="btn-primary btn-sm" style="justify-self:start;">✓ Speichern</button>
          </form>
        `;
        content.querySelector('#admSettingsForm').onsubmit = async ev => {
          ev.preventDefault();
          const body = Object.fromEntries(new FormData(ev.target));
          body.open_registration = content.querySelector('#admOpenReg').checked ? 'true' : 'false';
          try {
            await api('/api/admin/settings', { method: 'PATCH', body });
            toast('Einstellungen gespeichert.');
          } catch (err) { toast(err.message, true); }
        };
      } else if (state.adminTab === 'calls') {
        content.innerHTML = `
          <form id="admCallsForm" class="admin-card">
            <h3>WebRTC TURN-Server (optional für strenge Firewalls / Mobilfunk)</h3>
            <p class="muted" style="margin:0;font-size:13px;">Standardmäßig nutzt SAL Chat direkte P2P-Verbindungen + STUN. Für perfekte Stabilität in Mobilfunknetzen kannst du hier deinen eigenen TURN-Server hinterlegen.</p>
            <label><small>TURN-Server URL</small><input name="turn_url" value="${esc(cfg.turn_url || '')}" placeholder="turn:turn.example.local:3478"></label>
            <label><small>TURN-Benutzer</small><input name="turn_user" value="${esc(cfg.turn_user || '')}"></label>
            <label><small>TURN-Passwort</small><input type="password" name="turn_password" placeholder="${cfg.has_turn_password ? 'Gespeichert – leer lassen' : ''}"></label>
            <button type="submit" class="btn-primary btn-sm" style="justify-self:start;">✓ Call-Einstellungen speichern</button>
          </form>
        `;
        content.querySelector('#admCallsForm').onsubmit = async ev => {
          ev.preventDefault();
          await api('/api/admin/settings', { method: 'PATCH', body: Object.fromEntries(new FormData(ev.target)) });
          toast('TURN-Einstellungen gespeichert.');
        };
      } else if (state.adminTab === 'whatsapp') {
        const waStat = await api('/api/whatsapp/status').catch(() => ({ bridge_available: false, status: 'offline' }));
        content.innerHTML = `
          <form id="admWaForm" class="admin-card">
            <h3>WhatsApp Multi-Device Bridge</h3>
            <p class="muted" style="margin:0;font-size:13px;">Status: <strong>${waStat.bridge_available ? esc(waStat.status) : 'Bridge noch nicht gestartet (sal-chat-wa)'}</strong></p>
            <label><small>Interne Bridge-URL</small><input name="wa_bridge_url" value="${esc(cfg.wa_bridge_url || 'http://sal-chat-wa:3001')}"></label>
            <div style="display:flex;gap:8px;">
              <button type="submit" class="btn-primary btn-sm">✓ Speichern</button>
              <button type="button" class="btn-secondary btn-sm" id="admOpenWaTab">WhatsApp-Verbindung öffnen →</button>
            </div>
          </form>
        `;
        content.querySelector('#admWaForm').onsubmit = async ev => {
          ev.preventDefault();
          await api('/api/admin/settings', { method: 'PATCH', body: Object.fromEntries(new FormData(ev.target)) });
          toast('WhatsApp-Bridge URL gespeichert.');
        };
        content.querySelector('#admOpenWaTab').onclick = () => { el('adminDrawer').hidden = true; state.railMode = 'whatsapp'; openWhatsAppStage(); renderNavRail(); };
      } else if (state.adminTab === 'seo') {
        content.innerHTML = `<iframe title="SAL Chat SEO &amp; Wachstum" src="./admin/seo" style="width:100%;min-height:760px;border:0;border-radius:12px;display:block"></iframe>`;
      } else if (state.adminTab === 'smtp') {
        content.innerHTML = `
          <form id="admSmtpForm" class="admin-card">
            <h3>E-Mail-Versand (SMTP)</h3>
            <label><small>SMTP-Host</small><input name="smtp_host" value="${esc(cfg.smtp_host || '')}"></label>
            <label><small>SMTP-Port</small><input name="port" value="${esc(cfg.port || '587')}"></label>
            <label><small>Verschlüsselung</small>
              <select name="tls">
                <option value="tls" ${(cfg.tls || 'tls') === 'tls' ? 'selected' : ''}>STARTTLS (587)</option>
                <option value="ssl" ${cfg.tls === 'ssl' ? 'selected' : ''}>SSL/TLS direkt (465)</option>
              </select>
            </label>
            <label><small>SMTP-Benutzer</small><input name="smtp_user" value="${esc(cfg.smtp_user || '')}"></label>
            <label><small>SMTP-Passwort</small><input type="password" name="smtp_password" placeholder="${cfg.has_smtp_password ? 'Gespeichert – leer lassen' : ''}"></label>
            <label><small>Absenderadresse</small><input name="from" value="${esc(cfg.from || '')}"></label>
            <button type="submit" class="btn-primary btn-sm" style="justify-self:start;">✓ SMTP speichern</button>
          </form>
          <form id="admTestMailForm" class="admin-card" style="display:flex;gap:8px;align-items:end;">
            <label style="flex:1;"><small>Testmail senden an</small><input type="email" name="email" required placeholder="admin@example.local"></label>
            <button type="submit" class="btn-secondary btn-sm">Testmail senden</button>
          </form>
        `;
        content.querySelector('#admSmtpForm').onsubmit = async ev => {
          ev.preventDefault();
          await api('/api/admin/settings', { method: 'PATCH', body: Object.fromEntries(new FormData(ev.target)) });
          toast('SMTP gespeichert.');
        };
        content.querySelector('#admTestMailForm').onsubmit = async ev => {
          ev.preventDefault();
          try {
            await api('/api/admin/test-mail', { method: 'POST', body: { email: new FormData(ev.target).get('email') } });
            toast('Testmail erfolgreich gesendet!');
          } catch (err) { toast(err.message, true); }
        };
      } else if (state.adminTab === 'users') {
        content.innerHTML = `
          <form id="admCreateUserForm" class="admin-card" style="border-color:var(--accent);">
            <h3>＋ Neuen Benutzer direkt anlegen</h3>
            <div class="studio-grid-2" style="gap:10px;">
              <label><small>Benutzername (Login)</small><input name="name" required pattern="[a-zA-Z0-9._\\-]{3,32}" placeholder="z. B. max.muster"></label>
              <label><small>Anzeigename (optional)</small><input name="display_name" maxlength="80" placeholder="z. B. Max Mustermann"></label>
              <label><small>Passwort (mind. 6 Zeichen)</small>
                <div style="display:flex;gap:6px;">
                  <input type="text" name="password" id="admNewPwInput" required minlength="6" placeholder="Passwort …">
                  <button type="button" class="btn-secondary btn-sm" id="admGenPwBtn" title="Zufälliges Passwort erzeugen">🎲</button>
                </div>
              </label>
              <label><small>E-Mail (optional)</small><input type="email" name="email" placeholder="admin@example.local"></label>
              <label><small>Rechtegruppe</small>
                <select name="group_id">
                  <option value="">Standard (Lesen &amp; Senden)</option>
                  ${(data.groups || []).map(g => `<option value="${g.id}">${esc(g.name)}</option>`).join('')}
                </select>
              </label>
              <label class="check-item" style="align-self:end;"><input type="checkbox" name="is_admin" value="1"> Adminrechte gewähren</label>
            </div>
            <button type="submit" class="btn-primary btn-sm" style="justify-self:start;">＋ Benutzer sofort anlegen</button>
          </form>
          <div id="admUsersList" style="display:grid;gap:10px;"></div>
        `;

        content.querySelector('#admGenPwBtn').onclick = () => {
          const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789!@#';
          let pw = '';
          for (let i = 0; i < 14; i++) pw += chars[Math.floor(Math.random() * chars.length)];
          content.querySelector('#admNewPwInput').value = pw;
        };

        content.querySelector('#admCreateUserForm').onsubmit = async ev => {
          ev.preventDefault();
          const fd = new FormData(ev.target);
          try {
            await api('/api/admin/users', {
              method: 'POST',
              body: {
                name: String(fd.get('name') || ''),
                display_name: String(fd.get('display_name') || ''),
                password: String(fd.get('password') || ''),
                email: String(fd.get('email') || ''),
                group_id: fd.get('group_id') || null,
                is_admin: Boolean(fd.get('is_admin')),
              },
            });
            ev.target.reset();
            await loadBootstrap(true);
            await renderAdminDrawer();
            toast('Benutzer erfolgreich angelegt!');
          } catch (err) { toast(err.message, true); }
        };

        const listWrap = content.querySelector('#admUsersList');
        listWrap.replaceChildren(...(data.users || []).map(u => {
          const isMeOwner = Number(u.id) === Number(state.me?.owner_id);
          const isAdm = Boolean(u.is_admin || u.suite_admin);
          const card = document.createElement('div');
          card.className = 'admin-card';
          card.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div>
                <strong>${esc(u.name)}</strong>
                ${isAdm ? '<span class="badge-pill" style="margin-left:6px;">Admin</span>' : ''}
                <span class="role-mini-tag">${esc(u.source)}</span>
                ${u.referral ? `<div class="muted">Geworben von: ${esc(u.referral.referrer || 'Gelöschtes Konto')} · ${esc(String(u.referral.created_at || '').slice(0,10))}</div>` : ''}
              </div>
              <small class="muted">${u.sessions} aktive Sitzung(en)</small>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
              <select data-ug="${u.id}" style="flex:1;min-width:160px;">
                <option value="">Standard (Lesen &amp; Senden)</option>
                ${(data.groups || []).map(g => `<option value="${g.id}" ${Number(u.group_id) === Number(g.id) ? 'selected' : ''}>${esc(g.name)}</option>`).join('')}
              </select>
              ${!isMeOwner ? `
                <label class="check-item" style="padding:4px 8px;">
                  <input type="checkbox" data-uadm="${u.id}" ${isAdm ? 'checked' : ''} ${u.suite_admin ? 'disabled' : ''}> Admin
                </label>
                <button type="button" class="btn-secondary btn-sm" data-upw="${u.id}" title="Neues Passwort setzen">🔑 Passwort</button>
                ${u.sessions > 0 ? `<button type="button" class="btn-secondary btn-sm" data-rev="${u.id}">Abmelden</button>` : ''}
                <button type="button" class="ghost-btn btn-sm danger-text" data-udel="${u.id}">🗑 Löschen</button>
              ` : '<small class="muted">(Dein aktives Admin-Konto)</small>'}
            </div>
          `;
          card.querySelector(`[data-ug="${u.id}"]`).onchange = async e => {
            await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { group_id: e.target.value || null } });
            toast('Gruppe zugewiesen.');
          };
          const admCheck = card.querySelector(`[data-uadm="${u.id}"]`);
          if (admCheck) {
            admCheck.onchange = async e => {
              try {
                await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { is_admin: e.target.checked } });
                renderAdminDrawer();
                toast('Adminrechte aktualisiert.');
              } catch (err) { toast(err.message, true); }
            };
          }
          const pwBtn = card.querySelector(`[data-upw="${u.id}"]`);
          if (pwBtn) {
            pwBtn.onclick = async () => {
              const nextPw = prompt(`Neues Passwort für „${u.name}“ (mind. 6 Zeichen):`);
              if (!nextPw) return;
              try {
                await api(`/api/admin/users/${u.id}`, { method: 'PATCH', body: { password: nextPw } });
                toast(`Passwort für ${u.name} geändert.`);
              } catch (err) { toast(err.message, true); }
            };
          }
          const rev = card.querySelector(`[data-rev="${u.id}"]`);
          if (rev) {
            rev.onclick = async () => {
              await api(`/api/admin/users/${u.id}/revoke`, { method: 'POST' });
              renderAdminDrawer();
              toast('Sitzungen beendet.');
            };
          }
          const delBtn = card.querySelector(`[data-udel="${u.id}"]`);
          if (delBtn) {
            delBtn.onclick = async () => {
              if (!confirm(`Benutzer „${u.name}“ wirklich dauerhaft löschen?`)) return;
              try {
                await api(`/api/admin/users/${u.id}`, { method: 'DELETE' });
                await loadBootstrap(true);
                renderAdminDrawer();
                toast(`Benutzer ${u.name} gelöscht.`);
              } catch (err) { toast(err.message, true); }
            };
          }
          return card;
        }));
      } else if (state.adminTab === 'groups') {
        content.innerHTML = `
          <form id="admNewGrp" class="admin-card" style="display:flex;gap:8px;">
            <input name="name" placeholder="Neue Rechtegruppe …" required>
            <button class="btn-primary btn-sm">Erstellen</button>
          </form>
          <div id="admGrpList" style="display:grid;gap:10px;"></div>
        `;
        content.querySelector('#admNewGrp').onsubmit = async ev => {
          ev.preventDefault();
          const nm = new FormData(ev.target).get('name');
          await api('/api/admin/groups', { method: 'POST', body: { name: nm } });
          renderAdminDrawer();
        };
        const gl = content.querySelector('#admGrpList');
        (data.groups || []).forEach(g => {
          const c = document.createElement('div');
          c.className = 'admin-card';
          c.innerHTML = `
            <input type="text" value="${esc(g.name)}" data-gn="${g.id}">
            <label class="check-item"><input type="checkbox" data-gs="${g.id}" ${g.can_send ? 'checked' : ''}> Nachrichten senden erlaubt</label>
          `;
          c.querySelector(`[data-gn="${g.id}"]`).onblur = async e => {
            await api(`/api/admin/groups/${g.id}`, { method: 'PATCH', body: { name: e.target.value } });
            toast('Gruppenname gespeichert.');
          };
          c.querySelector(`[data-gs="${g.id}"]`).onchange = async e => {
            await api(`/api/admin/groups/${g.id}`, { method: 'PATCH', body: { can_send: e.target.checked } });
            toast('Rechte gespeichert.');
          };
          gl.append(c);
        });
      } else if (state.adminTab === 'platforms') {
        content.replaceChildren(...[['music', 'SAL Music'], ['video', 'SAL Videos'], ['social', 'SAL Social']].map(([p, label]) => {
          const card = document.createElement('form');
          card.className = 'admin-card';
          card.innerHTML = `
            <h3>${label} API-Verbindung</h3>
            <label><small>Interne oder öffentliche Basis-URL</small><input name="url" value="${esc(cfg[`platform_${p}_url`] || '')}"></label>
            <label><small>Bearer API-Key</small><input type="password" name="key" placeholder="${cfg[`platform_${p}_has_key`] ? 'Gespeichert – leer lassen zum Behalten' : 'API-Key eintragen'}"></label>
            <button type="submit" class="btn-primary btn-sm">Verbindung speichern</button>
          `;
          card.onsubmit = async ev => {
            ev.preventDefault();
            const fd = new FormData(card);
            await api('/api/admin/platforms', { method: 'POST', body: { platform: p, url: fd.get('url'), key: fd.get('key') } });
            toast(`${label} gespeichert.`);
          };
          return card;
        }));
      }
    } catch (err) {
      content.innerHTML = `<p class="danger-text">${esc(err.message)}</p>`;
    }
  }

  // -------------------------------------------------------------------------
  // 24h WhatsApp-Style Status / Stories (Strip, Creator & Story Viewer)
  // -------------------------------------------------------------------------
  let statusGroups = [];

  async function loadStatuses() {
    if (!state.authenticated) return;
    try {
      const res = await api('/api/statuses');
      statusGroups = res.groups || [];
      renderStatusStrip();
    } catch (_) {}
  }

  function renderStatusStrip() {
    const strip = el('statusStrip');
    if (!strip) return;
    const nodes = [];

    const addBtn = document.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'status-ring-btn is-add';
    addBtn.innerHTML = `<span class="status-ring-circle">＋</span><span class="status-ring-name">Status</span>`;
    addBtn.onclick = openCreateStatusModal;
    nodes.push(addBtn);

    statusGroups.forEach(g => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'status-ring-btn' + (g.has_unseen ? ' is-unseen' : '');
      btn.innerHTML = `<span class="status-ring-circle">${avatarHtml(g, 'avatar-sm')}</span><span class="status-ring-name">${esc(g.is_mine ? 'Mein Status' : g.name)}</span>`;
      btn.onclick = () => openStatusViewer(g);
      nodes.push(btn);
    });
    strip.replaceChildren(...nodes);
  }

  function openCreateStatusModal() {
    const gradients = ['#1e40af', '#059669', '#7c3aed', '#be123c', '#b45309', '#0f172a'];
    let pickedColor = gradients[0];
    let pickedImg = '';

    openModal('⭕ Neuen 24h-Status posten', body => {
      body.innerHTML = `
        <form id="createStatusForm" class="stack-form">
          <div id="stPreviewBox" style="min-height:130px;border-radius:14px;background:${pickedColor};color:#fff;display:grid;place-items:center;padding:18px;text-align:center;font-size:18px;font-weight:700;">
            Vorschau deines Status
          </div>
          <label><span>Text / Bildunterschrift</span>
            <textarea name="text" id="stTextInput" rows="3" maxlength="600" placeholder="Was gibt's Neues? (24 Stunden sichtbar)"></textarea>
          </label>
          <div>
            <small class="muted" style="font-weight:600;">Hintergrundfarbe (für Text-Status)</small>
            <div class="swatch-row" style="margin-top:6px;">
              ${gradients.map(c => `<button type="button" class="swatch-btn ${c === pickedColor ? 'is-active' : ''}" style="background:${c};" data-sc="${c}"></button>`).join('')}
            </div>
          </div>
          <label class="btn-secondary btn-sm" style="cursor:pointer;justify-self:start;">
            📷 Optional: Foto-Status auswählen<input type="file" id="stPhotoInput" accept="image/png,image/jpeg,image/webp" hidden>
          </label>
          <button type="submit" class="btn-primary">Status veröffentlichen</button>
        </form>
      `;
      const prev = body.querySelector('#stPreviewBox');
      const txtInp = body.querySelector('#stTextInput');
      txtInp.oninput = () => { if (!pickedImg) prev.textContent = txtInp.value.trim() || 'Vorschau deines Status'; };
      body.querySelectorAll('[data-sc]').forEach(b => {
        b.onclick = () => {
          pickedColor = b.dataset.sc;
          body.querySelectorAll('[data-sc]').forEach(x => x.classList.toggle('is-active', x === b));
          prev.style.background = pickedColor;
        };
      });
      body.querySelector('#stPhotoInput').onchange = async e => {
        const f = e.target.files[0];
        if (!f) return;
        pickedImg = await fileToBase64(f);
        prev.innerHTML = `<img src="${pickedImg}" style="max-height:160px;border-radius:10px;">`;
      };
      body.querySelector('#createStatusForm').onsubmit = async ev => {
        ev.preventDefault();
        try {
          await api('/api/statuses', {
            method: 'POST',
            body: { kind: pickedImg ? 'image' : 'text', text: txtInp.value.trim(), bg_color: pickedColor, image_b64: pickedImg },
          });
          closeModal();
          await loadStatuses();
          toast('Status für 24 Stunden veröffentlicht!');
        } catch (err) { toast(err.message, true); }
      };
    });
  }

  function openStatusViewer(group) {
    const overlay = el('statusViewerOverlay');
    let idx = 0;
    const renderSlide = () => {
      const item = group.items[idx];
      if (!item) { overlay.hidden = true; return; }
      api(`/api/statuses/${item.id}/view`, { method: 'POST' }).catch(() => {});
      item.viewed = true;

      overlay.hidden = false;
      overlay.innerHTML = `
        <div class="status-viewer-card" style="background:${esc(item.bg_color || '#0f172a')};">
          <div class="sv-bars">
            ${group.items.map((_, i) => `<div class="sv-bar ${i < idx ? 'is-done' : i === idx ? 'is-active' : ''}"></div>`).join('')}
          </div>
          <div class="sv-head">
            <div style="display:flex;align-items:center;gap:9px;">
              ${avatarHtml(group, 'avatar-sm')}
              <div>
                <strong>${esc(group.name)}</strong>
                <div style="font-size:11px;opacity:.8;">${esc(formatShortTime(item.created_at))} · 👁 ${item.views_count}</div>
              </div>
            </div>
            <div style="display:flex;gap:6px;">
              ${group.is_mine ? `<button type="button" class="icon-btn icon-btn-sm" id="svDeleteBtn" title="Status löschen">🗑</button>` : ''}
              <button type="button" class="icon-btn icon-btn-sm" id="svCloseBtn">✕</button>
            </div>
          </div>
          <div class="sv-content" id="svTapArea">
            ${item.media_url ? (item.kind === "video" ? `<video controls playsinline preload="metadata" style="max-width:100%;max-height:65vh" src="${esc(item.media_url)}"></video>` : `<img src="${esc(item.media_url)}" alt="">`) : ''}
            ${item.text ? `<div class="${item.media_url ? '' : 'sv-text-big'}" style="margin-top:${item.media_url ? '12px' : '0'};">${esc(item.text)}</div>` : ''}
          </div>
          ${!group.is_mine ? `
            <form id="svReplyForm" class="sv-footer">
              <input type="text" id="svReplyInput" placeholder="Auf Status antworten …" required>
              <button type="submit" class="btn-primary btn-sm">➤</button>
            </form>
          ` : ''}
        </div>
      `;
      overlay.querySelector('#svCloseBtn').onclick = () => { overlay.hidden = true; loadStatuses(); };
      overlay.querySelector('#svTapArea').onclick = ev => {
        const rect = ev.currentTarget.getBoundingClientRect();
        if (ev.clientX - rect.left < rect.width * 0.32 && idx > 0) idx--;
        else if (idx < group.items.length - 1) idx++;
        else { overlay.hidden = true; loadStatuses(); return; }
        renderSlide();
      };
      const del = overlay.querySelector('#svDeleteBtn');
      if (del) {
        del.onclick = async () => {
          await api(`/api/statuses/${item.id}`, { method: 'DELETE' });
          overlay.hidden = true;
          await loadStatuses();
          toast('Status gelöscht.');
        };
      }
      const rForm = overlay.querySelector('#svReplyForm');
      if (rForm) {
        rForm.onsubmit = async ev => {
          ev.preventDefault();
          const txt = overlay.querySelector('#svReplyInput').value.trim();
          if (!txt) return;
          await api('/api/messages', {
            method: 'POST',
            body: { scope: 'direct', target_id: group.account_id, body: `⭕ Antwort auf Status: ${txt}` },
          });
          overlay.hidden = true;
          toast('Antwort gesendet!');
          loadStatuses();
        };
      }
    };
    renderSlide();
  }

  // -------------------------------------------------------------------------
  // WhatsApp Multi-Device Mode (Uses Main Left Sidebar + Full-Width Right Stage!)
  // -------------------------------------------------------------------------
  let waPollTimer = null;
  let waActiveJid = '';
  let waStatusCache = { bridge_available: false, status: 'offline' };
  let waChatsCache = [];

  function hideWhatsAppStage() {
    el('whatsappStage').hidden = true;
    if (waPollTimer) { clearInterval(waPollTimer); waPollTimer = null; }
    el('sidebarFilterPills').hidden = false;
    el('statusStrip').hidden = false;
    if (!state.activeConv) el('emptyState').hidden = false;
  }

  function renderWhatsAppSidebar() {
    if (state.railMode !== 'whatsapp') return;
    el('sidebarHeading').textContent = 'WhatsApp';
    el('activeSpaceBar').hidden = true;
    el('sidebarFilterPills').hidden = true;
    el('statusStrip').hidden = true;
    el('totalUnreadBadge').hidden = true;

    const listEl = el('chatList');
    if (waStatusCache.status !== 'connected') {
      listEl.innerHTML = `<div class="muted" style="padding:20px 12px;text-align:center;">WhatsApp nicht verbunden.<br><small>Rechts per QR-Code oder Telefonnummer koppeln.</small></div>`;
      return;
    }

    const q = state.searchQuery.toLowerCase();
    const filtered = waChatsCache.filter(c => {
      if (!q) return true;
      return `${c.name || ''} ${c.jid || ''} ${c.lastText || ''}`.toLowerCase().includes(q);
    });

    const headerActions = document.createElement('div');
    headerActions.style.cssText = 'display:flex;gap:6px;padding:4px 4px 10px;';
    headerActions.innerHTML = `
      <button type="button" class="btn-secondary btn-sm" id="waSbNewBtn" style="flex:1;">＋ Nummer</button>
      <button type="button" class="ghost-btn btn-sm danger-text" id="waSbLogoutBtn">Trennen</button>
    `;

    const rows = filtered.map(c => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chat-row' + (c.jid === waActiveJid ? ' is-active' : '') + (c.unread > 0 ? ' has-unread' : '');
      const initials = (c.name || '?').trim().slice(0, 2).toUpperCase();
      btn.innerHTML = `
        <span class="avatar" style="background:linear-gradient(135deg,#10b981,#059669);position:relative;overflow:hidden;">${esc(initials)}<img src="./api/whatsapp/avatar?jid=${encodeURIComponent(c.jid)}" alt="" loading="lazy" style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:inherit;" onerror="this.remove()"></span>
        <div class="chat-row-body">
          <div class="chat-row-top">
            <span class="chat-row-name">${esc(c.name)}</span>
            <span class="chat-row-time">${c.lastTs ? esc(formatShortTime(new Date(c.lastTs).toISOString())) : ''}</span>
          </div>
          <div class="chat-row-bottom">
            <span class="chat-row-preview">${esc(c.lastText || 'WhatsApp-Chat')}</span>
            ${c.unread > 0 ? `<span class="badge-count">${c.unread}</span>` : ''}
          </div>
        </div>
      `;
      btn.onclick = () => {
        waActiveJid = c.jid;
        const ws = el('appWorkspace');
        ws.classList.add('is-chat-open');
        ws.classList.remove('is-overview-stage');
        renderWhatsAppSidebar();
        renderWhatsAppStage();
      };
      return btn;
    });

    if (!rows.length) {
      const empty = document.createElement('div');
      empty.className = 'muted';
      empty.style.cssText = 'padding:20px 12px;text-align:center;';
      empty.textContent = q ? 'Kein WhatsApp-Chat gefunden.' : 'Synchronisiere Chats … oder oben „＋ Nummer“ nutzen.';
      listEl.replaceChildren(headerActions, empty);
    } else {
      listEl.replaceChildren(headerActions, ...rows);
    }

    headerActions.querySelector('#waSbNewBtn').onclick = () => {
      const num = prompt('WhatsApp-Nummer mit Ländervorwahl eingeben (z. B. 4917612345678):');
      if (!num) return;
      const clean = num.replace(/[^0-9]/g, '');
      if (clean.length < 8) { toast('Ungültige Nummer.', true); return; }
      waActiveJid = clean + '@s.whatsapp.net';
      const ws = el('appWorkspace');
      ws.classList.add('is-chat-open');
      ws.classList.remove('is-overview-stage');
      renderWhatsAppSidebar();
      renderWhatsAppStage();
    };
    headerActions.querySelector('#waSbLogoutBtn').onclick = async () => {
      await api('/api/whatsapp/logout', { method: 'POST' });
      waActiveJid = '';
      waChatsCache = [];
      await renderWhatsAppStage();
      toast('WhatsApp getrennt.');
    };
  }

  async function openWhatsAppStage() {
    el('emptyState').hidden = true;
    el('conversationView').hidden = true;
    const stage = el('whatsappStage');
    stage.hidden = false;
    await renderWhatsAppStage();
    if (waPollTimer) clearInterval(waPollTimer);
    waPollTimer = setInterval(() => {
      if (state.railMode === 'whatsapp' && !stage.hidden) renderWhatsAppStage(true);
    }, 3000);
  }

  async function renderWhatsAppStage(silent = false) {
    const stage = el('whatsappStage');
    const ws = el('appWorkspace');
    const prevStatus = waStatusCache.status;
    waStatusCache = await api('/api/whatsapp/status').catch(() => ({ bridge_available: false, status: 'offline' }));

    if (waStatusCache.status === 'connected') {
      if (prevStatus !== 'connected' && ws.classList.contains('is-overview-stage')) {
        ws.classList.remove('is-chat-open', 'is-overview-stage');
      }
      const chatsRes = await api('/api/whatsapp/chats').catch(() => ({ chats: [] }));
      waChatsCache = chatsRes.chats || [];
      renderWhatsAppSidebar();

      if (!waActiveJid && waChatsCache.length) {
        waActiveJid = waChatsCache[0].jid;
        renderWhatsAppSidebar();
      }
      const activeChat = waChatsCache.find(c => c.jid === waActiveJid) || (waActiveJid ? { jid: waActiveJid, name: waActiveJid.split('@')[0] } : null);
      const msgsRes = waActiveJid
        ? await api(`/api/whatsapp/messages?jid=${encodeURIComponent(waActiveJid)}`).catch(() => ({ messages: [] }))
        : { messages: [] };

      if (silent && stage.querySelector('#waSendInput') === document.activeElement) {
        const list = stage.querySelector('#waMsgList');
        if (list) {
          list.innerHTML = (msgsRes.messages || []).map(m => `
            <div class="msg-row ${m.fromMe ? 'is-mine' : 'is-theirs'}">
              <div class="msg-bubble">${esc(m.body)}<div class="msg-meta">${m.ts ? esc(formatShortTime(new Date(m.ts).toISOString())) : ''}</div></div>
            </div>
          `).join('') || '<p class="muted" style="margin:auto;">Noch keine Nachrichten in diesem WhatsApp-Chat.</p>';
        }
        return;
      }

      stage.style.padding = '0';
      stage.innerHTML = `
        <header class="conv-header wa-conv-header">
          <button type="button" class="ghost-btn btn-sm mobile-back wa-mobile-back" id="waMobileBackBtn" aria-label="Zurück zur WhatsApp-Liste">← Zurück</button>
          <div class="conv-peer">
            <span class="avatar" style="background:linear-gradient(135deg,#10b981,#059669);position:relative;overflow:hidden;">${esc((activeChat?.name || 'WA').slice(0, 2).toUpperCase())}${activeChat?.jid ? `<img src="./api/whatsapp/avatar?jid=${encodeURIComponent(activeChat.jid)}" alt="" style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:inherit;" onerror="this.remove()">` : ''}</span>
            <div class="conv-peer-meta">
              <h3 class="conv-title">${esc(activeChat ? activeChat.name : 'WhatsApp verbunden')}</h3>
              <div class="conv-subtitle">🟢 WhatsApp · ${esc(waStatusCache.name || waStatusCache.phone || 'Verbunden')}</div>
            </div>
          </div>
        </header>
        <div id="waMsgList" class="messages-viewport" style="gap:6px;">
          ${(msgsRes.messages || []).map(m => `
            <div class="msg-row ${m.fromMe ? 'is-mine' : 'is-theirs'}">
              <div class="msg-bubble">${esc(m.body)}<div class="msg-meta">${m.ts ? esc(formatShortTime(new Date(m.ts).toISOString())) : ''}</div></div>
            </div>
          `).join('') || `<p class="muted" style="margin:auto;">${activeChat ? 'Noch keine Nachrichten in diesem WhatsApp-Chat.' : 'Wähle links einen WhatsApp-Chat oder klicke auf „＋ Nummer“.'}</p>`}
        </div>
        <form id="waSendForm" class="composer wa-composer">
          <input type="text" id="waSendInput" placeholder="WhatsApp-Nachricht schreiben …" required ${!waActiveJid ? 'disabled' : ''}>
          <button type="submit" class="btn-primary send-btn" ${!waActiveJid ? 'disabled' : ''}>Senden ➤</button>
        </form>
      `;
      const waBackBtn = stage.querySelector('#waMobileBackBtn');
      if (waBackBtn) {
        waBackBtn.onclick = () => {
          ws.classList.remove('is-chat-open', 'is-overview-stage');
        };
      }
      const msgBox = stage.querySelector('#waMsgList');
      if (msgBox) msgBox.scrollTop = msgBox.scrollHeight;
      const form = stage.querySelector('#waSendForm');
      if (form) {
        form.onsubmit = async ev => {
          ev.preventDefault();
          const inp = stage.querySelector('#waSendInput');
          const txt = inp.value.trim();
          if (!txt || !waActiveJid) return;
          inp.value = '';
          try {
            await api('/api/whatsapp/send', { method: 'POST', body: { jid: waActiveJid, body: txt } });
            await renderWhatsAppStage();
          } catch (err) { toast(err.message, true); }
        };
      }
      return;
    }

    ws.classList.add('is-chat-open', 'is-overview-stage');
    renderWhatsAppSidebar();
    if (silent && stage.querySelector('#waPhoneInput') === document.activeElement) return;
    stage.style.padding = '';

    const statusBadge = !waStatusCache.bridge_available
      ? '<span class="wa-status-pill is-offline">🔴 Bridge nicht erreichbar</span>'
      : waStatusCache.qr_data_url || waStatusCache.pairing_code
        ? '<span class="wa-status-pill is-waiting">🟡 Bereit zum Koppeln</span>'
        : '<span class="wa-status-pill is-idle">⚪ Nicht verbunden</span>';

    stage.innerHTML = `
      <div class="wa-connect-card">
        <div class="wa-connect-head">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <h2 style="margin:0;">💬 WhatsApp verbinden</h2>
            ${statusBadge}
          </div>
          <p class="muted" style="margin:0;">Scanne den QR-Code mit deinem Handy (<em>WhatsApp → Verknüpfte Geräte → Gerät verknüpfen</em>) oder kopple dich per <strong>Telefonnummer &amp; 8-stelligem Code</strong>.</p>
        </div>

        ${!waStatusCache.bridge_available ? `
          <div class="admin-card" style="border-color:var(--warning);">
            <strong>WhatsApp-Bridge noch nicht gestartet</strong>
            <small class="muted">Starte den Bridge-Container einmalig auf dem Server mit <code>docker compose up -d --build sal-chat-wa</code>.</small>
          </div>
        ` : `
          <div class="studio-grid-2">
            <div class="studio-card">
              <h4>📷 Methode 1: QR-Code scannen</h4>
              <div class="wa-qr-box">
                ${waStatusCache.qr_data_url
                  ? `<img src="${waStatusCache.qr_data_url}" alt="WhatsApp QR Code">`
                  : `<button type="button" class="btn-primary" id="waStartQrBtn">QR-Code jetzt laden</button>`}
              </div>
              <small class="muted">Aktualisiert sich automatisch alle paar Sekunden.</small>
            </div>

            <form id="waPairCodeForm" class="studio-card">
              <h4>📱 Methode 2: Telefonnummer / Code</h4>
              <p class="muted" style="margin:0;font-size:13px;">Gib deine Handynummer inkl. Ländervorwahl ohne + ein (z. B. <code>4917612345678</code>). Du erhältst den offiziellen 8-stelligen WhatsApp-Kopplungscode für dein Handy.</p>
              <input type="tel" inputmode="numeric" id="waPhoneInput" name="phone" placeholder="4917612345678" required>
              <button type="submit" class="btn-primary btn-sm">8-stelligen Code anfordern</button>
              ${waStatusCache.pairing_code ? `<div class="wa-pair-code">${esc(waStatusCache.pairing_code)}</div><small class="muted">In WhatsApp auf dem Handy unter <em>Verknüpfte Geräte → Stattdessen mit Telefonnummer verknüpfen</em> eingeben.</small>` : ''}
            </form>
          </div>
        `}
      </div>
    `;
    const qrBtn = stage.querySelector('#waStartQrBtn');
    if (qrBtn) {
      qrBtn.onclick = async () => {
        qrBtn.disabled = true;
        qrBtn.textContent = 'Lade QR-Code …';
        try {
          await api('/api/whatsapp/connect', { method: 'POST' });
          await renderWhatsAppStage();
        } catch (err) { toast(err.message, true); }
      };
    }
    const pairForm = stage.querySelector('#waPairCodeForm');
    if (pairForm) {
      pairForm.onsubmit = async ev => {
        ev.preventDefault();
        const phone = stage.querySelector('#waPhoneInput').value.trim();
        try {
          const res = await api('/api/whatsapp/pair-code', { method: 'POST', body: { phone } });
          await renderWhatsAppStage();
          if (res.pairing_code) toast(`Kopplungscode: ${res.pairing_code}`);
        } catch (err) { toast(err.message, true); }
      };
    }
  }

  // -------------------------------------------------------------------------
  // Realtime WebSocket & Reliable Safety Delta Sync
  // -------------------------------------------------------------------------
  let wsPingTimer = null;

  function connectWebSocket() {
    if (!state.authenticated) return;
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;

    try {
      const url = new URL('./ws', location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(url);
      state.ws = ws;

      ws.onopen = () => {
        state.wsConnected = true;
        el('connStatus').classList.remove('is-polling');
        el('connLabel').textContent = 'Live';
        if (wsPingTimer) clearInterval(wsPingTimer);
        wsPingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'ping' }));
        }, 20000);
      };

      ws.onmessage = ev => {
        try {
          const data = JSON.parse(ev.data);
          if (data.seq) state.seq = Math.max(state.seq, Number(data.seq));
          processRealtimeEvent(data);
        } catch (_) {}
      };

      ws.onclose = () => {
        state.wsConnected = false;
        state.ws = null;
        if (wsPingTimer) { clearInterval(wsPingTimer); wsPingTimer = null; }
        el('connStatus').classList.add('is-polling');
        el('connLabel').textContent = 'AJAX';
        if (state.authenticated) {
          setTimeout(connectWebSocket, 3500);
        }
      };
    } catch (_) {}
  }

  let liveStatusBusy=false;
  async function refreshLiveStatus(){
    if(liveStatusBusy||!state.authenticated||!state.activeConv||document.hidden)return;
    liveStatusBusy=true;const ctx=historyContext(),conv={...state.activeConv};
    try{
      if(conv.scope==='direct'){
        const presence=await api(`/api/chat-presence/${conv.id}`);if(ctx!==historyContext())return;
        const entity=getActiveEntity();if(entity&&(entity.online!==presence.online||entity.last_seen!==presence.last_seen)){Object.assign(entity,presence);updateConversationHeader();}
        const data=await api(`/api/messages?scope=direct&target_id=${conv.id}&mark_read=${document.hasFocus()}`);if(ctx!==historyContext())return;
        const receipts=new Map((data.messages||[]).map(m=>[Number(m.id),m.read_at]));let changed=false;
        for(const m of state.messages){const at=receipts.get(Number(m.id));if(m.is_mine&&at&&!m.read_at){m.read_at=at;changed=true;}}
        if(changed)renderMessages(false);
      }
    }catch(_){}finally{liveStatusBusy=false;}
  }
  function startEventPolling() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      if (!state.authenticated || document.hidden) return;
      try {
        const res = await api(`/api/events?since=${state.seq}`);
        if (res.events && res.events.length) {
          for (const ev of res.events) {
            await processRealtimeEvent(ev);
          }
        }
        if (res.seq) state.seq = Math.max(state.seq, Number(res.seq));
      } catch (_) {}
    }, 2800);
  }

  async function processRealtimeEvent(ev) {
    if (!ev || !ev.type) return;

    if (ev.type.startsWith('call:')) {
      window.SALCalls?.handleRealtimeEvent(ev);
      return;
    }

    if (ev.type === 'status:new') {
      loadStatuses();
      return;
    }

    if (ev.type === 'wa:message') {
      if (!el('whatsappStage').hidden) renderWhatsAppStage(true);
      return;
    }

    if (ev.type === 'message:new') {
      let msg = ev.message ? { ...ev.message, is_mine: Number(ev.message.sender_id) === Number(state.me?.id) } : null;
      const inCurrent =
        state.activeConv &&
        ((ev.scope === 'room' && state.activeConv.scope === 'room' && Number(ev.target_id) === state.activeConv.id) ||
         (ev.scope === 'direct' && state.activeConv.scope === 'direct' &&
           msg && (Number(msg.sender_id) === state.activeConv.id || Number(msg.recipient_id) === state.activeConv.id)));

      if (ev.thread_id) {
        if (state.drawerOpen && state.drawerTab === 'threads' && state.activeThread === Number(ev.thread_id)) {
          renderRightDrawer();
        }
        if (inCurrent) loadMessages(false);
        return;
      }

      if (inCurrent) {
        const account = Number(state.me.id);
        if (msg) msg = await window.SALCryptoText.open(msg, account, api);
        if (Number(state.me?.id) !== account) return;
        if (msg && !state.messages.some(m => m.id === msg.id)) {
          state.messages.push(msg);
          renderMessages(true);
          if(!msg.is_mine && !document.hidden && document.hasFocus()) loadMessages(false);
        } else if (!msg) {
          await loadMessages(false);
        }
      } else if (msg && !msg.is_mine && 'Notification' in window && Notification.permission === 'granted' && document.hidden) {
        try {
          const account=Number(state.me.id);
          const encrypted=/^SALENC[23]:/.test(msg.body || '') || msg.salEncrypted;
          if(localPrefs().desktop && encrypted) msg=await window.SALCryptoText.open(msg,account,api);
          if(Number(state.me?.id)!==account || !document.hidden) return;
          const p=localPrefs();
          new Notification(p.sender?(msg.sender?.name || 'SAL Chat'):'SAL Chat', {body:p.desktop && (!encrypted || (msg.salEncrypted && !msg.salDecryptFailed))?msg.body:encrypted?'🔒 Verschlüsselte Nachricht':'Neue Nachricht',icon:'./icon-192.png'});
        } catch (_) {}
      }
      const boot = await api('/api/bootstrap').catch(() => null);
      if (boot?.authenticated) {
        state.contacts = boot.contacts || state.contacts;
        state.rooms = boot.rooms || state.rooms;
        renderSidebarList();
      }
    } else if (ev.type === 'message:edit') {
      const m = state.messages.find(x => x.id === Number(ev.message_id));
      if (m) {
        m.body = ev.body;
        if (ev.edited_at) m.edited_at = ev.edited_at;
        if (ev.metadata) m.metadata = ev.metadata;
        renderMessages(false);
      }
    } else if (ev.type === 'message:delete') {
      const m = state.messages.find(x => x.id === Number(ev.message_id));
      if (m) {
        m.deleted = true;
        m.body = '';
        renderMessages(false);
      }
    } else if (ev.type === 'message:pin') {
      const m=state.messages.find(x=>Number(x.id)===Number(ev.message_id));if(m){m.pinned=Boolean(ev.pinned);renderMessages(false);}
      if(state.drawerOpen&&state.drawerTab==='pins')renderHistoryDrawer('pins');
    } else if (ev.type === 'message:read') {
      let changed=false; const ids=new Set((ev.message_ids||[]).map(Number));
      for(const m of state.messages) if(m.is_mine && ids.has(Number(m.id)) && !m.read_at){m.read_at=ev.read_at;changed=true;}
      if(changed) renderMessages(false);
    } else if (ev.type === 'reaction:update') {
      if (state.activeConv) loadMessages(false);
    } else if (ev.type === 'room:update') {
      await loadBootstrap(true);
    } else if (ev.type === 'profile:updated') {
      const p = ev.account;
      if (p && p.id) {
        if (state.me && Number(state.me.id) === Number(p.id)) {
          state.me = { ...state.me, ...p };
          renderTopIdentityBar();
        }
        const c = state.contacts.find(x => Number(x.id) === Number(p.id));
        if (c) Object.assign(c, p);
        state.rooms.forEach(r => {
          (r.members || []).forEach(m => {
            if (Number(m.id) === Number(p.id)) Object.assign(m, p);
          });
        });
        renderSidebarList();
        updateConversationHeader();
        if (state.drawerOpen) renderRightDrawer();
      }
    } else if (ev.type === 'typing') {
      if (
        state.activeConv &&
        ev.scope === state.activeConv.scope &&
        ((ev.scope === 'room' && Number(ev.target_id) === state.activeConv.id) ||
         (ev.scope === 'direct' && Number(ev.sender_id) === state.activeConv.id))
      ) {
        const bar = el('typingBar');
        bar.textContent = `${ev.sender_name} schreibt gerade …`;
        bar.hidden = false;
        clearTimeout(state.typingClearTimer);
        state.typingClearTimer = setTimeout(() => { bar.hidden = true; }, 3000);
      }
    }
  }

  // -------------------------------------------------------------------------
  // Event Listeners Binding
  // -------------------------------------------------------------------------
  // Smart Sidebar: local presentation preference, independent of encryption.
  const railMedia = window.matchMedia('(max-width: 740px)');
  let railOverride = null;
  function railPreference() {
    try { const v = localStorage.getItem('sal-rail-mode'); return ['auto','manual','always'].includes(v) ? v : 'auto'; } catch (_) { return 'auto'; }
  }
  function updateSmartRail() {
    const ws = el('appWorkspace'), nav = el('salNavRail'), toggle = el('mobileSidebarToggle'), edge = el('salRailEdge');
    const embedded = document.documentElement.classList.contains('is-embed');
    const mode = railPreference();
    const open = mode === 'always' || (railOverride ?? (mode === 'auto' && !railMedia.matches));
    ws.classList.toggle('sal-rail-closed', !open);
    ws.classList.toggle('sal-rail-open', open);
    toggle.hidden = ws.hidden || embedded || mode === 'always';
    edge.hidden = embedded || mode === 'always' || open;
    nav.inert = !open && !embedded;
    for (const b of [toggle,edge]) { b.setAttribute('aria-expanded', String(open)); b.setAttribute('aria-label', open ? 'Seitenleiste einklappen' : 'Seitenleiste öffnen'); }
  }
  function setSmartRail(open) {
    if (railPreference() === 'always' || document.documentElement.classList.contains('is-embed')) return;
    railOverride = open; updateSmartRail();
  }
  function bindSmartRail() {
    const ws = el('appWorkspace'), nav = el('salNavRail');
    el('mobileSidebarToggle').onclick = () => setSmartRail(ws.classList.contains('sal-rail-closed'));
    el('salRailEdge').onclick = () => setSmartRail(true);
    nav.addEventListener('click', e => { if (railMedia.matches && e.target.closest('.rail-btn')) setSmartRail(false); });
    let start = null;
    ws.addEventListener('touchstart', e => {
      const t = e.touches[0]; start = e.touches.length === 1 && (t.clientX <= 24 || nav.contains(e.target)) ? [t.clientX,t.clientY] : null;
    }, {passive:true});
    ws.addEventListener('touchcancel', () => { start = null; });
    ws.addEventListener('touchend', e => {
      if (!start) return; const t = e.changedTouches[0], dx = t.clientX-start[0], dy = t.clientY-start[1]; start = null;
      if (Math.abs(dx)>55 && Math.abs(dx)>Math.abs(dy)*1.5) setSmartRail(dx>0);
    }, {passive:true});
    railMedia.addEventListener('change', () => { railOverride = null; updateSmartRail(); });
    new MutationObserver(updateSmartRail).observe(ws,{attributes:true,attributeFilter:['hidden']});
    updateSmartRail();
  }

  function bindEvents() {
    bindSmartRail();
    el('mobileBottomNav').addEventListener('click', e => {
      const mode = e.target.closest('[data-mobile-nav]')?.dataset.mobileNav;
      if (!mode) return;
      if (mode === 'services') {
        const ws = el('appWorkspace');
        ws.classList.remove('is-chat-open', 'is-overview-stage');
        setSmartRail(true);
        return;
      }
      if (mode === 'status') { el('openStatusRailBtn').click(); return; }
      if (state.drawerOpen) el('closeDrawerBtn').click();
      closeConversation();
      activateRailMode(mode);
      if (mode === 'addressbook') el('appWorkspace').classList.add('is-chat-open', 'is-overview-stage');
      setSmartRail(false);
    });
    // Auth Switch & Submit (Zero Reload!)
    el('authModeSwitch').onclick = () => {
      state.registering = !state.registering;
      el('authInviteWrap').hidden = !state.registering || Boolean(state.publicSettings.open_registration);
      el('authEmailWrap').hidden = !state.registering || !state.publicSettings.mail_enabled;
      el('authSubmitBtn').textContent = state.registering ? 'Konto erstellen' : 'Anmelden';
      el('authModeSwitch').textContent = state.registering ? 'Zurück zur Anmeldung' : 'Neues Konto erstellen';
    };

    el('authForm').onsubmit = async ev => {
      ev.preventDefault();
      const btn = el('authSubmitBtn');
      btn.disabled = true;
      const fd = Object.fromEntries(new FormData(ev.target));
      try {
        if (state.registering) fd.referral = new URLSearchParams(location.search).get('ref') || '';
        const path = state.registering ? '/api/auth/register' : '/api/auth/login';
        const res = await api(path, { method: 'POST', body: fd });
        if (res.activation) {
          toast('Aktivierungslink wurde per E-Mail gesendet.');
          el('authModeSwitch').click();
        } else {
          ev.target.reset();
          await loadBootstrap(false);
          toast('Willkommen in SAL Chat!');
        }
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    };

    el('logoutBtn').onclick = async () => {
      try { await api('/api/auth/logout', { method: 'POST' }); } catch (err) { toast(err.message, true); return; }
      handleLoggedOut();
      toast('Abgemeldet.');
    };

    // Search & Filter Pills
    let sidebarSearchTimer = null;
    el('chatSearchInput').oninput = e => {
      state.searchQuery = e.target.value.trim();
      renderSidebarList();
      clearTimeout(sidebarSearchTimer);
      if (state.searchQuery.length >= 2 && !['whatsapp', 'email', 'addressbook', 'phone'].includes(state.railMode)) {
        sidebarSearchTimer = setTimeout(async () => {
          try {
            const res = await api(`/api/users/search?q=${encodeURIComponent(state.searchQuery)}`);
            let added = false;
            (res.users || []).forEach(u => {
              if (!state.contacts.some(c => c.id === u.id)) {
                state.contacts.push(u);
                added = true;
              }
            });
            if (added) renderSidebarList();
          } catch (_) {}
        }, 250);
      }
    };

    document.querySelectorAll('#sidebarFilterPills [data-filter]').forEach(btn => {
      btn.onclick = () => {
        state.filterPill = btn.dataset.filter;
        document.querySelectorAll('#sidebarFilterPills [data-filter]').forEach(b => b.classList.toggle('is-active', b === btn));
        renderSidebarList();
      };
    });

    // Spaces / Folders quick create
    el('newSpaceBtn').onclick = () => {
      openModal('Neuen Ordner erstellen', body => {
        body.innerHTML = `
          <form id="newSpaceForm" class="stack-form">
            <label><span>Ordnername (z. B. CSD, Label, VIP)</span><input name="name" maxlength="60" required></label>
            <button type="submit" class="btn-primary">Ordner anlegen</button>
          </form>
        `;
        body.querySelector('#newSpaceForm').onsubmit = async ev => {
          ev.preventDefault();
          const nm = String(new FormData(ev.target).get('name') || '');
          try {
            const sp = await api('/api/spaces', { method: 'POST', body: { name: nm } });
            state.spaces.push(sp);
            state.railMode = `space:${sp.id}`;
            closeModal();
            renderNavRail();
            renderSidebarList();
            toast(`Ordner „${sp.name}“ erstellt.`);
          } catch (err) { toast(err.message, true); }
        };
      });
    };

    // New Chat / Group / Profile Menu & Design Studio Modal triggers
    el('newChatModalBtn').onclick = () => state.railMode === 'email' ? openMailSettings() : openNewChatOrGroupModal('group');
    el('emptyNewGroupBtn').onclick = () => openNewChatOrGroupModal('group');
    el('emptyEditProfileBtn').onclick = () => openStudioModal('profile');
    el('myProfileBtn').onclick = e => {
      e.stopPropagation();
      toggleProfileDropdown();
    };
    document.addEventListener('click', e => {
      if (!el('profileDropdown').hidden && !e.target.closest('#profileMenuWrap')) {
        toggleProfileDropdown(false);
      }
    });
    el('designBtn').onclick = () => openStudioModal('design');
    el('closeStudioBtn').onclick = closeStudioModal;
    el('studioBackdrop').onclick = e => { if (e.target === el('studioBackdrop')) closeStudioModal(); };

    // Browser Notifications permission
    el('pushPermBtn').onclick = async () => {
      if (!('Notification' in window)) {
        toast('Browser unterstützt keine Benachrichtigungen.', true);
        return;
      }
      const perm = await Notification.requestPermission();
      toast(perm === 'granted' ? 'Benachrichtigungen aktiviert.' : 'Benachrichtigungen blockiert.');
    };

    // Conversation Header actions
    el('mobileBackBtn').onclick = closeConversation;
    el('convPeerClick').onclick = e => {
      if (e.target.closest('#convInlineRenameBtn') || e.target.closest('#convTitleInlineInput')) return;
      openDrawer('info', 'conv');
    };

    // Direct Inline Group Title Rename in Header!
    el('convInlineRenameBtn').onclick = () => {
      if (!state.activeConv || state.activeConv.scope !== 'room') return;
      const room = getActiveEntity();
      if (!room) return;
      const inp = el('convTitleInlineInput');
      el('convTitle').hidden = true;
      inp.hidden = false;
      inp.value = room.name;
      inp.focus();
      inp.select();

      const commit = async () => {
        const val = inp.value.trim();
        inp.hidden = true;
        el('convTitle').hidden = false;
        if (!val || val === room.name) return;
        try {
          const updated = await api(`/api/rooms/${room.id}`, { method: 'PATCH', body: { name: val } });
          replaceRoomInState(updated);
          toast('Gruppenname geändert.');
        } catch (err) { toast(err.message, true); }
      };
      inp.onblur = commit;
      inp.onkeydown = ev => {
        if (ev.key === 'Enter') { ev.preventDefault(); inp.blur(); }
        if (ev.key === 'Escape') { inp.value = room.name; inp.blur(); }
      };
    };

    // Audio & Video Call Triggers (1:1 AND Group Chats!)
    el('startAudioCallBtn').onclick = () => {
      if (!state.activeConv) return;
      window.SALCalls?.startCall(state.activeConv.scope, state.activeConv.id, 'audio');
    };
    el('startVideoCallBtn').onclick = () => {
      if (!state.activeConv) return;
      window.SALCalls?.startCall(state.activeConv.scope, state.activeConv.id, 'video');
    };

    el('toggleFavoriteConvBtn').onclick = async () => {
      if (!state.activeConv) return;
      const entity = getActiveEntity();
      if (!entity) return;
      try {
        const res = await api('/api/favorites/toggle', {
          method: 'POST',
          body: { target_type: state.activeConv.scope, target_id: state.activeConv.id },
        });
        entity.is_favorite = res.is_favorite;
        updateConversationHeader();
        renderSidebarList();
      } catch (err) { toast(err.message, true); }
    };

    el('openSearchBtn').onclick = () => openDrawer('search','conv');
    el('openInfoBtn').onclick = () => openDrawer('info', 'conv');
    el('openThreadsBtn').onclick = () => openDrawer('threads', 'conv');
    el('closeDrawerBtn').onclick = () => {
      historyGeneration++;
      el('drawerHistoryPane').replaceChildren();
      el('drawerMediaPane').replaceChildren();
      state.drawerOpen = false;
      el('rightDrawer').hidden = true;
      const drwResizer = el('drawerResizer');
      if (drwResizer) drwResizer.hidden = true;
    };

    // Verschiebbare Spalten (Kontaktliste & rechter Info-/Thread-Bereich)
    function attachSplitResizer(resizerId, cssVar, minW, maxW, storageKey, invert) {
      const bar = el(resizerId);
      if (!bar) return;
      try {
        const saved = Number(localStorage.getItem(storageKey));
        if (saved >= minW && saved <= maxW) {
          document.documentElement.style.setProperty(cssVar, `${saved}px`);
        }
      } catch (_) {}
      bar.addEventListener('pointerdown', ev => {
        ev.preventDefault();
        bar.classList.add('is-dragging');
        const startX = ev.clientX;
        const rawCur = getComputedStyle(document.documentElement).getPropertyValue(cssVar).trim();
        const startW = parseInt(rawCur, 10) || (invert ? 340 : 330);
        const onMove = mv => {
          const delta = invert ? (startX - mv.clientX) : (mv.clientX - startX);
          const next = Math.max(minW, Math.min(maxW, startW + delta));
          document.documentElement.style.setProperty(cssVar, `${next}px`);
          try { localStorage.setItem(storageKey, String(Math.round(next))); } catch (_) {}
        };
        const onUp = () => {
          bar.classList.remove('is-dragging');
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
        };
        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
      });
    }
    attachSplitResizer('sidebarResizer', '--sidebar-w', 220, 560, 'sal_chat_sidebar_w', false);
    attachSplitResizer('drawerResizer', '--drawer-w', 260, 640, 'sal_chat_drawer_w', true);

    // Admin Popup (click backdrop to close)
    el('adminToggleBtn').onclick = () => {
      const drw = el('adminDrawer');
      drw.hidden = !drw.hidden;
      if (!drw.hidden) renderAdminDrawer();
    };
    el('closeAdminDrawerBtn').onclick = () => { el('adminDrawer').hidden = true; };
    el('adminDrawer').onclick = e => { if (e.target === el('adminDrawer')) el('adminDrawer').hidden = true; };

    // Left Rail Status Button
    el('openStatusRailBtn').onclick = () => {
      if (statusGroups.length) openStatusViewer(statusGroups[0]);
      else openCreateStatusModal();
    };

    // Modal Backdrop close
    el('closeModalBtn').onclick = closeModal;
    el('modalBackdrop').onclick = e => { if (e.target === el('modalBackdrop')) closeModal(); };

    // Older messages
    el('loadOlderBtn').onclick = () => loadMessages(true);

    // Reply & Attachment bars
    el('cancelReplyBtn').onclick = () => { state.replyTo = null; el('replyPreviewBar').hidden = true; };
    el('cancelAttachmentBtn').onclick = () => {
      state.pendingAttachment = null;
      el('fileAttachmentInput').value = '';
      el('attachmentPreviewBar').hidden = true;
    };

    el('attachFileBtn').onclick = () => el('fileAttachmentInput').click();
    function renderPending(){const root=el('attachmentNameLabel');root.replaceChildren();const list=Array.isArray(state.pendingAttachment)?state.pendingAttachment:state.pendingAttachment?[state.pendingAttachment]:[];for(const f of list){const tile=document.createElement('span');tile.className='sal-pending-tile';if(f.content_b64&&/^image\/(png|jpeg|gif|webp)$/.test(f.mime)){const img=document.createElement('img');img.src='data:'+f.mime+';base64,'+f.content_b64.split(',').pop();tile.append(img);}const name=document.createElement('span');name.textContent=f.filename;const remove=document.createElement('button');remove.type='button';remove.textContent='✕';remove.onclick=()=>{state.pendingAttachment=list.filter(x=>x!==f);if(!state.pendingAttachment.length)state.pendingAttachment=null;renderPending();};tile.append(name,remove);root.append(tile);}el('attachmentPreviewBar').hidden=!list.length;}
    async function addFiles(files){const ctx=historyContext();const list=Array.isArray(state.pendingAttachment)?[...state.pendingAttachment]:state.pendingAttachment?[state.pendingAttachment]:[];for(const f of files){if(list.length>=10){toast('Maximal 10 Dateien.',true);break;}if(f.size>2000000000){toast(f.name+': maximal 2 GB.',true);continue;}if(f.size>8000000){list.push({filename:f.name,mime:f.type||'application/octet-stream',file:f});continue;}const b64=await fileToBase64(f);if(ctx!==historyContext())return;list.push({filename:f.name,mime:f.type||'application/octet-stream',content_b64:b64});}state.pendingAttachment=list.length?list:null;renderPending();}
    el('fileAttachmentInput').onchange=async e=>{const files=[...e.target.files];e.target.value='';try{await addFiles(files);}catch(e){toast(e.message,true);}};
    el('composerForm').addEventListener('dragover',e=>{if(e.dataTransfer.types.includes('Files'))e.preventDefault();});el('composerForm').addEventListener('drop',e=>{if(e.dataTransfer.files.length){e.preventDefault();addFiles([...e.dataTransfer.files]).catch(e=>toast(e.message,true));}});

    // Emoji Picker
    const pop = el('emojiPickerPopover');
    QUICK_EMOJIS.forEach(em => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = em;
      b.onclick = () => {
        const inp = el('composerInput');
        inp.value += em;
        pop.hidden = true;
        inp.focus();
      };
      pop.append(b);
    });
    el('emojiToggleBtn').onclick = () => { pop.hidden = !pop.hidden; };

    // Voice Note Recorder
    el('voiceRecordBtn').onclick = async () => {
      const btn = el('voiceRecordBtn');
      if (state.mediaRecorder && state.mediaRecorder.state === 'recording') {
        state.mediaRecorder.stop();
        btn.classList.remove('is-recording');
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
        toast('Sprachaufnahme wird hier nicht unterstützt.', true);
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        state.audioChunks = [];
        const rec = new MediaRecorder(stream);
        state.mediaRecorder = rec;
        rec.ondataavailable = ev => { if (ev.data.size > 0) state.audioChunks.push(ev.data); };
        rec.onstop = async () => {
          stream.getTracks().forEach(t => t.stop());
          const blob = new Blob(state.audioChunks, { type: rec.mimeType || 'audio/webm' });
          const b64 = await fileToBase64(blob);
          state.pendingAttachment = { filename: `sprachnachricht-${Date.now()}.webm`, mime: blob.type || 'audio/webm', content_b64: b64 };
          el('attachmentNameLabel').textContent = '🎤 Sprachnachricht';
          el('attachmentPreviewBar').hidden = false;
        };
        rec.start();
        btn.classList.add('is-recording');
        toast('Aufnahme läuft … Erneut klicken zum Beenden.');
      } catch (_) {
        toast('Mikrofonzugriff verweigert.', true);
      }
    };

    // Composer Auto-Grow, Typing Indicator & Submit
    const compInput = el('composerInput');
    compInput.oninput = () => {
      compInput.style.height = 'auto';
      compInput.style.height = Math.min(140, compInput.scrollHeight) + 'px';
      if (state.activeConv && Date.now() - state.lastTypingSent > 2500) {
        state.lastTypingSent = Date.now();
        api('/api/typing', {
          method: 'POST',
          body: { scope: state.activeConv.scope, target_id: state.activeConv.id },
        }).catch(() => {});
      }
    };
    compInput.onkeydown = ev => {
      if (ev.key === 'Enter' && !ev.shiftKey) {
        ev.preventDefault();
        el('composerForm').requestSubmit();
      }
    };

    el('composerForm').onsubmit = async ev => {
      ev.preventDefault();
      if (!state.activeConv || el('sendMessageBtn').disabled) return;
      const body = compInput.value.trim();
      if (!body && !state.pendingAttachment) return;

      const sendBtn = el('sendMessageBtn');
      sendBtn.disabled = true;
      const payload = {
        scope: state.activeConv.scope,
        target_id: state.activeConv.id,
        body,
        parent_id: state.replyTo?.id || null,
        attachment: state.pendingAttachment,
      };

      compInput.value = '';
      compInput.style.height = 'auto';
      state.replyTo = null;
      state.pendingAttachment = null;
      el('replyPreviewBar').hidden = true;
      el('attachmentPreviewBar').hidden = true;

      const attachments=Array.isArray(payload.attachment)?payload.attachment:[payload.attachment];let sent=0;const ctx=historyContext();
      try {
        const account = Number(state.me.id);
        for(const [i,attachment] of attachments.entries()){
        if(ctx!==historyContext())throw Error('Chat gewechselt.');
        payload.attachment=attachment;payload.body=i===0?body:'';sendBtn.title=`Sende ${i+1}/${attachments.length}`;el('attachmentNameLabel').textContent=sendBtn.title;el('attachmentPreviewBar').hidden=false;
        if(payload.attachment){
          if(payload.parent_id) throw Error('Verschlüsselte Antworten folgen später.');
          const encrypted=payload.attachment.file?await window.SALCryptoFiles.sealLarge(payload.attachment,payload.body,api,`${state.me.owner_id}:${state.me.id}`,(done,total)=>{if(ctx!==historyContext())throw Error('Chat gewechselt.');el('attachmentNameLabel').textContent=`Upload ${Math.floor(done*100/total)} % (${(done/1048576).toFixed(1)} / ${(total/1048576).toFixed(1)} MiB)`;}):await window.SALCryptoFiles.seal(payload.attachment,payload.body);
          payload.attachment=encrypted.attachment;
          payload.body=payload.scope==='room'?await window.SALCryptoText.sealRoom(encrypted.metadata,account,Number(payload.target_id),api):await window.SALCryptoText.seal(encrypted.metadata,account,Number(payload.target_id),api);
        }
        if (payload.scope === 'direct' && !payload.attachment) {
          if (payload.parent_id) throw Error('Verschlüsselte Antworten folgen später.');
          payload.body = await window.SALCryptoText.seal(body, account, Number(payload.target_id), api);
        }
        if (payload.scope === 'room' && !payload.attachment) {
          if(payload.parent_id) throw Error('Verschlüsselte Antworten folgen später.');
          payload.body=await window.SALCryptoText.sealRoom(body,account,Number(payload.target_id),api);
        }
        if (ctx!==historyContext()) throw Error('Profil oder Chat gewechselt.');
        const res = await api('/api/messages', { method: 'POST', body: payload });
        sent++;
        if (res.message) res.message = await window.SALCryptoText.open(res.message, account, api);
        if (ctx!==historyContext()) return;
        if (res.message && !state.messages.some(m => m.id === res.message.id)) {
          state.messages.push(res.message);
          renderMessages(true);
        }
        const entity = getActiveEntity();
        if (entity && res.message) {
          entity.preview = res.message.salEncrypted ? "🔒 Verschlüsselte Nachricht" : res.message.body;
          entity.last_at = res.message.sent_at;
          entity.last_id = res.message.id;
          entity.last_mine = true;
          renderSidebarList();
        }
        }
      } catch (err) {
        if(ctx===historyContext()){compInput.value=sent?'':body;state.pendingAttachment=attachments.slice(sent).filter(Boolean);if(!state.pendingAttachment.length)state.pendingAttachment=null;renderPending();}
        toast(err.message, true);
      } finally {
        sendBtn.disabled = false;sendBtn.title="Senden";if(!state.pendingAttachment)el('attachmentPreviewBar').hidden=true;
        compInput.focus();
      }
    };

    // PWA Install
    window.addEventListener('beforeinstallprompt', e => {
      e.preventDefault();
      state.installPrompt = e;
      el('installBtn').hidden = false;
    });
    el('installBtn').onclick = async () => {
      if (!state.installPrompt) return;
      await state.installPrompt.prompt();
      state.installPrompt = null;
      el('installBtn').hidden = true;
    };
  }

  // -------------------------------------------------------------------------
  // Startup
  // -------------------------------------------------------------------------
  let contextChecking = false, contextReloading = false;
  function reloadProfileContext() {
    if (contextReloading) return;
    contextReloading = true;
    closeMedia();
    el('appWorkspace').hidden = true;
    if (state.pollTimer) clearInterval(state.pollTimer);
    if (wsPingTimer) clearInterval(wsPingTimer);
    if (state.ws) { state.ws.onclose = null; state.ws.onmessage = null; state.ws.close(); }
    location.reload();
  }
  async function checkSessionContext() {
    if (contextChecking || contextReloading || document.hidden) return;
    contextChecking = true;
    try {
      const r = await fetch('./api/session-context', {credentials:'same-origin', cache:'no-store'});
      if (!r.ok) return;
      const d = await r.json();
      if (typeof d.authenticated !== "boolean") return;
      if (!!d.authenticated !== !!state.authenticated || (d.authenticated &&
          (Number(d.id) !== Number(state.me?.id) || Number(d.owner_id) !== Number(state.me?.owner_id)))) {
        reloadProfileContext();
      }
    } catch (_) {} finally { contextChecking = false; }
  }

  async function offerSharedStorage() {
    if (window.parent === window || !document.hasStorageAccess || !document.requestStorageAccess) return;
    try {
      if (await document.hasStorageAccess()) return;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Gemeinsamen Chat-Speicher erlauben';
      button.title = 'Optional: Browserfreigabe für eingebetteten Chat. Keine Schlüsselfreigabe.';
      button.style.cssText = 'position:fixed;bottom:12px;left:12px;z-index:9999;max-width:90%;padding:8px';
      button.onclick = async () => {
        try { await document.requestStorageAccess(); reloadProfileContext(); }
        catch (_) { toast('Browserfreigabe nicht verfügbar. SAL Chat direkt öffnen.', true); }
      };
      document.body.append(button);
    } catch (_) {}
  }
  async function boot() {
    const notice = el("startupNotice");
    if (notice) notice.hidden = false;
    initTheme();
    bindEvents();
    offerSharedStorage();
    if (notice) notice.textContent = "SAL Suite Anmeldung wird geprüft …";
    let ssoError = null;
    try { await finishSuiteSsoIfPresent(); } catch (err) { ssoError = err; console.warn("[SAL Chat] SSO", err.message); }
    try {
      if (notice) notice.textContent = "Chats und Profile werden geladen …";
      await loadBootstrap(false);
      if (notice) {
        notice.hidden = !ssoError || state.authenticated;
        if (!notice.hidden) {
          notice.textContent = ssoError.message + " ";
          const login = document.createElement("a"); login.href = "./api/auth/suite-start"; login.textContent = "Neu anmelden"; notice.append(login);
        }
      }
      if (!state.authenticated && new URLSearchParams(location.search).has('ref') && !state.registering) el('authModeSwitch').click();
    } catch (err) {
      throw err;
    }
    window.addEventListener('focus', checkSessionContext);
    document.addEventListener('visibilitychange', checkSessionContext);
    setInterval(checkSessionContext, 5000);
    setInterval(refreshLiveStatus, 8000);
    window.addEventListener('focus',refreshLiveStatus);
    window.addEventListener('focus',()=>{if(state.authenticated && state.activeConv && !contextReloading) loadMessages(false);});
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('./sw.js').catch(() => {});
    }
  }

  // Expose bridge for modular features.js (Address Book / CardDAV & 3-Pane Email Client)
  window.SALAppBridge = {
    api,
    toast,
    esc,
    avatarHtml,
    formatShortTime,
    openModal,
    closeModal,
    getMe: () => state.me,
    getContacts: () => state.contacts,
    getSearchQuery: () => state.searchQuery,
    openDirectChat: id => openConversation('direct', Number(id)),
    activateRailMode,
  };

  function start() {
    boot().catch(err => {
      console.error('[SAL Chat] Start fehlgeschlagen', err);
      const n = el('startupNotice');
      if (n) {
        n.hidden = false;
        n.textContent = 'SAL Chat konnte nicht geladen werden: ' + (err?.message || 'Unbekannter Fehler');
        const retry = document.createElement('button');
        retry.textContent = 'Erneut laden'; retry.onclick = () => location.reload(); n.append(' ', retry);
        const login = document.createElement('a'); login.href = "./api/auth/suite-start"; login.textContent = ' Zur Anmeldung'; n.append(login);
      }
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
