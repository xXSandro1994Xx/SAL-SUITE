(() => {
  if (window.__salChannelChatLoaded) return;
  window.__salChannelChatLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  const state = {
    me: null,
    sessionKey: '',
    channels: [],
    filterTab: 'all',
    search: '',
    activePeer: null,
    messages: [],
    collapsed: false,
    pollTimer: null,
    ws: null,
    wsConnected: false,
    wsRetryTimer: null,
  };

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function avatarHtml(ch) {
    const letter = ((ch && (ch.title || ch.name)) || '?').trim().charAt(0).toUpperCase() || '?';
    if (ch && ch.avatar_url) {
      return `<span class="sal-cc-avatar"><img src="${esc(ch.avatar_url)}" alt="" loading="lazy" onerror="this.parentNode.textContent='${esc(letter)}'"></span>`;
    }
    return `<span class="sal-cc-avatar">${esc(letter)}</span>`;
  }

  function storageKey(sessionKey) {
    return 'sal_cc_collapsed_' + (sessionKey || 'default');
  }

  function readCollapsed(sessionKey) {
    try {
      return localStorage.getItem(storageKey(sessionKey)) === '1';
    } catch (_) {
      return false;
    }
  }

  function writeCollapsed(sessionKey, val) {
    try {
      localStorage.setItem(storageKey(sessionKey), val ? '1' : '0');
    } catch (_) {}
  }

  let panel = null;
  let edgeTab = null;

  function buildUI() {
    edgeTab = document.createElement('button');
    edgeTab.type = 'button';
    edgeTab.className = 'sal-cc-tab';
    edgeTab.hidden = true;
    edgeTab.setAttribute('aria-label', 'Chat-Leiste einblenden');
    edgeTab.innerHTML = `<span>💬</span><span>Chats</span><span class="sal-cc-tab-badge" data-cc-tab-badge hidden>0</span>`;
    edgeTab.addEventListener('click', () => setCollapsed(false));

    panel = document.createElement('aside');
    panel.className = 'sal-cc-panel';
    panel.setAttribute('aria-label', 'SAL ChannelChat');
    panel.innerHTML = `
      <div class="sal-cc-overview" data-cc-overview>
        <div class="sal-cc-head">
          <h2 class="sal-cc-head-title">Chats</h2>
          <div class="sal-cc-head-actions">
            <button type="button" class="sal-cc-icon-btn" data-cc-refresh title="Aktualisieren">↻</button>
            <button type="button" class="sal-cc-icon-btn" data-cc-collapse title="Leiste ausblenden">❯</button>
          </div>
        </div>
        <div class="sal-cc-me" data-cc-me></div>
        <div class="sal-cc-search-wrap">
          <input type="search" class="sal-cc-search" data-cc-search placeholder="Channels durchsuchen …" autocomplete="off">
        </div>
        <div class="sal-cc-tabs">
          <button type="button" class="sal-cc-pill is-active" data-cc-tab="all">Alle</button>
          <button type="button" class="sal-cc-pill" data-cc-tab="unread">Ungelesen</button>
        </div>
        <div class="sal-cc-list" data-cc-list></div>
      </div>

      <div class="sal-cc-thread" data-cc-thread hidden>
        <div class="sal-cc-thread-head">
          <button type="button" class="sal-cc-icon-btn" data-cc-back title="Zurück zu allen Chats">←</button>
          <div data-cc-peer-avatar></div>
          <div class="sal-cc-thread-peer">
            <strong data-cc-peer-title></strong>
            <span data-cc-peer-handle></span>
          </div>
          <button type="button" class="sal-cc-icon-btn" data-cc-collapse-2 title="Leiste ausblenden">❯</button>
        </div>
        <div class="sal-cc-messages" data-cc-messages></div>
        <form class="sal-cc-compose" data-cc-form>
          <input type="text" data-cc-input placeholder="Nachricht schreiben …" maxlength="2000" autocomplete="off" required>
          <button type="submit" class="sal-cc-send">Senden</button>
        </form>
      </div>
    `;

    document.body.append(edgeTab, panel);

    panel.querySelector('[data-cc-collapse]').addEventListener('click', () => setCollapsed(true));
    panel.querySelector('[data-cc-collapse-2]').addEventListener('click', () => setCollapsed(true));
    panel.querySelector('[data-cc-refresh]').addEventListener('click', () => loadBootstrap());
    panel.querySelector('[data-cc-back]').addEventListener('click', () => {
      state.activePeer = null;
      panel.querySelector('[data-cc-thread]').hidden = true;
      panel.querySelector('[data-cc-overview]').hidden = false;
      loadBootstrap();
    });

    const searchInput = panel.querySelector('[data-cc-search]');
    searchInput.addEventListener('input', () => {
      state.search = searchInput.value.trim().toLowerCase();
      renderChannelList();
    });

    panel.querySelectorAll('[data-cc-tab]').forEach(btn => {
      btn.addEventListener('click', () => {
        state.filterTab = btn.dataset.ccTab;
        panel.querySelectorAll('[data-cc-tab]').forEach(b => b.classList.toggle('is-active', b === btn));
        renderChannelList();
      });
    });

    const form = panel.querySelector('[data-cc-form]');
    const input = panel.querySelector('[data-cc-input]');
    form.addEventListener('submit', async ev => {
      ev.preventDefault();
      if (!state.activePeer) return;
      const text = input.value.trim();
      if (!text) return;

      const peerId = state.activePeer.id;
      const now = new Date();
      const timeLabel = String(now.getHours()).padStart(2, '0') + ':' + String(now.getMinutes()).padStart(2, '0');
      const tempId = 'tmp_' + Date.now() + '_' + Math.random().toString(36).slice(2, 6);

      // Optimistic UI: Nachricht sofort anzeigen (0 ms Verzögerung)
      input.value = '';
      appendMessage({ id: tempId, is_mine: true, body: text, time_label: timeLabel }, true);
      updateChannelPreview(peerId, text, timeLabel, true, 0);

      try {
        const res = await fetch(`${prefix}/api/channel-chat/messages/${peerId}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ body: text }),
        });
        if (res.ok) {
          const data = await res.json().catch(() => null);
          if (data && data.message) {
            const idx = state.messages.findIndex(m => m.id === tempId);
            if (idx !== -1) state.messages[idx] = data.message;
          }
        }
      } catch (_) {}
      input.focus();
    });
  }

  function setCollapsed(val) {
    state.collapsed = Boolean(val);
    writeCollapsed(state.sessionKey, state.collapsed);
    if (!panel || !edgeTab) return;
    panel.classList.toggle('is-collapsed', state.collapsed);
    edgeTab.hidden = !state.collapsed;
    document.body.classList.toggle('sal-cc-open', !state.collapsed);
  }

  function updateUnreadBadge() {
    if (!edgeTab) return;
    const totalUnread = state.channels.reduce((acc, ch) => acc + (Number(ch.unread_count) || 0), 0);
    const badge = edgeTab.querySelector('[data-cc-tab-badge]');
    badge.textContent = totalUnread > 99 ? '99+' : String(totalUnread);
    badge.hidden = totalUnread <= 0;
  }

  function updateChannelPreview(peerId, body, timeLabel, isMine, unreadDelta) {
    const ch = state.channels.find(c => c.id === peerId);
    if (!ch) return;
    ch.last_message = String(body || '').slice(0, 80);
    ch.last_time = timeLabel || '';
    ch.last_is_mine = Boolean(isMine);
    ch.last_id = Math.max(Number(ch.last_id) || 0, Date.now());
    if (unreadDelta) {
      ch.unread_count = Math.max(0, (Number(ch.unread_count) || 0) + unreadDelta);
    }
    state.channels.sort((a, b) => (b.unread_count - a.unread_count) || (b.last_id - a.last_id) || a.title.localeCompare(b.title));
    updateUnreadBadge();
    if (!state.activePeer) renderChannelList();
  }

  function renderChannelList() {
    if (!panel) return;
    const listEl = panel.querySelector('[data-cc-list]');
    const q = state.search;
    const filtered = state.channels.filter(ch => {
      if (state.filterTab === 'unread' && !(ch.unread_count > 0)) return false;
      if (!q) return true;
      const hay = `${ch.title || ''} ${ch.name || ''} ${ch.last_message || ''}`.toLowerCase();
      return hay.includes(q);
    });

    if (!filtered.length) {
      listEl.innerHTML = `<div class="sal-cc-empty">${
        q ? 'Kein Channel passt zu deiner Suche.' : (state.filterTab === 'unread' ? 'Keine ungelesenen Nachrichten.' : 'Noch keine weiteren Channels vorhanden.')
      }</div>`;
      return;
    }

    listEl.replaceChildren(...filtered.map(ch => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sal-cc-item' + (ch.unread_count > 0 ? ' has-unread' : '');
      const previewText = ch.last_message
        ? `${ch.last_is_mine ? 'Du: ' : ''}${ch.last_message}${ch.last_time ? ' · ' + ch.last_time : ''}`
        : `@${ch.name}`;
      btn.innerHTML = `
        ${avatarHtml(ch)}
        <div class="sal-cc-item-main">
          <div class="sal-cc-item-name">${esc(ch.title || ch.name)}</div>
          <div class="sal-cc-item-preview">${esc(previewText)}</div>
        </div>
        ${ch.unread_count > 0 ? '<span class="sal-cc-unread-dot" aria-label="Ungelesen"></span>' : ''}
      `;
      btn.addEventListener('click', () => openThread(ch));
      return btn;
    }));
  }

  function renderMessages(scrollBottom = false) {
    const wrap = panel.querySelector('[data-cc-messages]');
    const wasNearBottom = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 60;
    if (!state.messages.length) {
      wrap.innerHTML = '<div class="sal-cc-empty">Starte jetzt die Unterhaltung als dein aktiver Channel.</div>';
      return;
    }
    wrap.replaceChildren(...state.messages.map(m => {
      const div = document.createElement('div');
      div.className = 'sal-cc-msg ' + (m.is_mine ? 'is-mine' : 'is-theirs');
      div.innerHTML = `${esc(m.body)}<span class="sal-cc-msg-time">${esc(m.time_label || '')}</span>`;
      return div;
    }));
    if (scrollBottom || wasNearBottom) {
      wrap.scrollTop = wrap.scrollHeight;
    }
  }

  function appendMessage(msg, scrollBottom = true) {
    if (msg.id && state.messages.some(m => m.id === msg.id)) return;
    state.messages.push(msg);
    renderMessages(scrollBottom);
  }

  async function openThread(ch) {
    state.activePeer = ch;
    ch.unread_count = 0;
    updateUnreadBadge();
    panel.querySelector('[data-cc-overview]').hidden = true;
    panel.querySelector('[data-cc-thread]').hidden = false;
    panel.querySelector('[data-cc-peer-avatar]').innerHTML = avatarHtml(ch);
    panel.querySelector('[data-cc-peer-title]').textContent = ch.title || ch.name;
    panel.querySelector('[data-cc-peer-handle]').textContent = '@' + ch.name;
    await loadMessages(ch.id, true);
    panel.querySelector('[data-cc-input]').focus();
  }

  async function loadMessages(peerId, scrollBottom = false) {
    try {
      const res = await fetch(`${prefix}/api/channel-chat/messages/${peerId}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const data = await res.json();
      state.messages = Array.isArray(data.messages) ? data.messages : [];
      renderMessages(scrollBottom);
    } catch (_) {}
  }

  function connectWebSocket() {
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
    try {
      const url = new URL(`${prefix}/api/channel-chat/ws`, location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(url);
      state.ws = ws;
      ws.onopen = () => {
        state.wsConnected = true;
      };
      ws.onmessage = ({ data }) => {
        try {
          const ev = JSON.parse(data);
          if (ev.type !== 'message') return;
          const isMine = Number(ev.sender_channel_id) === Number(state.me?.id);
          const peerId = isMine ? Number(ev.recipient_channel_id) : Number(ev.sender_channel_id);
          const msgObj = {
            id: ev.id,
            is_mine: isMine,
            body: ev.body,
            time_label: ev.time_label || '',
          };
          const inThisThread = state.activePeer && Number(state.activePeer.id) === peerId && !state.collapsed;
          if (inThisThread) {
            appendMessage(msgObj, true);
            updateChannelPreview(peerId, ev.body, ev.time_label, isMine, 0);
            if (!isMine) {
              // Als gelesen markieren
              fetch(`${prefix}/api/channel-chat/messages/${peerId}`, { cache: 'no-store', credentials: 'same-origin' }).catch(() => {});
            }
          } else {
            updateChannelPreview(peerId, ev.body, ev.time_label, isMine, isMine ? 0 : 1);
          }
        } catch (_) {}
      };
      ws.onclose = () => {
        state.wsConnected = false;
        state.ws = null;
        clearTimeout(state.wsRetryTimer);
        state.wsRetryTimer = setTimeout(connectWebSocket, 3000);
      };
      ws.onerror = () => {
        try { ws.close(); } catch (_) {}
      };
    } catch (_) {
      state.wsConnected = false;
    }
  }

  async function loadBootstrap(silent = false) {
    try {
      const res = await fetch(`${prefix}/api/channel-chat/bootstrap`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return false;
      const data = await res.json();
      if (!data.authenticated || !data.me) return false;
      state.me = data.me;
      state.sessionKey = data.session_key || '';
      state.channels = Array.isArray(data.channels) ? data.channels : [];
      if (!panel) {
        buildUI();
        setCollapsed(readCollapsed(state.sessionKey));
      }
      panel.querySelector('[data-cc-me]').innerHTML = `${avatarHtml(state.me)}<span>Aktiv als <strong>${esc(state.me.title || state.me.name)}</strong></span>`;
      updateUnreadBadge();
      if (!silent || !state.activePeer) {
        renderChannelList();
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  async function init() {
    const ok = await loadBootstrap();
    if (!ok) return;
    connectWebSocket();
    // Schnelles Fallback-Polling nur aktiv, wenn WebSocket nicht verbunden ist
    state.pollTimer = setInterval(() => {
      if (document.hidden || state.wsConnected) return;
      if (state.activePeer && !state.collapsed) {
        loadMessages(state.activePeer.id, false);
      } else {
        loadBootstrap(true);
      }
    }, 1500);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
