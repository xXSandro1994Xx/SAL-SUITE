(() => {
  if (window.__salPremieresLoaded) return;
  window.__salPremieresLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // =========================================================================
  // TEIL 1: Uploader-Integration (#upload-dialog)
  // =========================================================================
  function mountUploaderHook() {
    const dialog = document.getElementById('upload-dialog');
    const visSelect = document.getElementById('video-visibility');
    if (!dialog || !visSelect || visSelect.dataset.salPremiereReady === '1') return;
    visSelect.dataset.salPremiereReady = '1';

    // Option "Premiere (geplant)" neben Privat & Öffentlich einfügen
    const opt = document.createElement('option');
    opt.value = 'premiere';
    opt.textContent = '🎬 Premiere (geplant mit Countdown & Livechat)';
    visSelect.appendChild(opt);

    const box = document.createElement('div');
    box.className = 'sal-pr-upload-box';
    box.hidden = true;

    const now = new Date(Date.now() + 3600 * 1000);
    now.setSeconds(0, 0);
    const pad = n => String(n).padStart(2, '0');
    const defaultDt = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;

    box.innerHTML = `
      <label>🎬 Premiere-Startzeitpunkt (Datum &amp; Uhrzeit)
        <input type="datetime-local" id="sal-premiere-datetime" value="${defaultDt}">
      </label>
      <label class="sal-pr-check">
        <input type="checkbox" id="sal-premiere-chat" checked>
        <span>💬 Premiere-Livechat vor &amp; während der Veröffentlichung aktivieren</span>
      </label>
      <small style="opacity:.8">Das Video ist bis zum Startzeitpunkt gesperrt und zeigt Besuchern automatisch den Live-Countdown.</small>
    `;

    const visLabel = visSelect.closest('label') || visSelect;
    visLabel.parentNode.insertBefore(box, visLabel.nextSibling);

    const dtInput = box.querySelector('#sal-premiere-datetime');
    const chatCb = box.querySelector('#sal-premiere-chat');

    function syncBox() {
      box.hidden = visSelect.value !== 'premiere';
    }
    visSelect.addEventListener('change', syncBox);

    // Fetch-Interceptor für /api/videos/{id}/details & /api/videos/{id}/edit
    const origFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
      const detailsMatch = urlStr.match(/\/api\/videos\/([a-f0-9]{32})\/details\b/);
      if (detailsMatch && init && init.method && init.method.toUpperCase() === 'POST') {
        const vidId = detailsMatch[1];
        const isPremiere = visSelect.value === 'premiere';
        if (isPremiere && init.body instanceof FormData) {
          // Für die Kern-App als 'public' speichern, damit /watch/{id} für die Premiere-Lobby erreichbar ist
          init.body.set('visibility', 'public');
        }
        const resp = await origFetch(input, init);
        if (resp.ok) {
          try {
            if (isPremiere) {
              await origFetch(`${prefix}/api/premieres/${vidId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'same-origin',
                body: JSON.stringify({
                  starts_at: dtInput.value,
                  chat_enabled: Boolean(chatCb.checked),
                }),
              });
            } else {
              // Falls vorher eine Premiere geplant war, wieder entfernen
              await origFetch(`${prefix}/api/premieres/${vidId}`, {
                method: 'DELETE',
                credentials: 'same-origin',
              });
            }
          } catch (_) {}
        }
        return resp;
      }

      const editMatch = urlStr.match(/\/api\/videos\/([a-f0-9]{32})\/edit\b/);
      const resp = await origFetch(input, init);
      if (editMatch && resp.ok) {
        const vidId = editMatch[1];
        origFetch(`${prefix}/api/premieres/${vidId}`, { cache: 'no-store', credentials: 'same-origin' })
          .then(r => r.ok ? r.json() : null)
          .then(data => {
            if (data && data.premiere && data.premiere.active) {
              visSelect.value = 'premiere';
              if (data.premiere.starts_at_local) dtInput.value = data.premiere.starts_at_local;
              chatCb.checked = Boolean(data.premiere.chat_enabled);
              syncBox();
            } else {
              syncBox();
            }
          })
          .catch(() => {});
      }
      return resp;
    };
  }

  // =========================================================================
  // TEIL 2: Watch-Seite (/watch/{video_id}) — Gestufter Countdown & Livechat
  // =========================================================================
  async function mountWatchPremiere() {
    const holder = document.querySelector('[data-watch-video-id]');
    const videoId = holder ? holder.dataset.watchVideoId : '';
    const playerWrap = document.getElementById('watch-player');
    const mainVideo = document.getElementById('main-player');
    if (!videoId || !playerWrap || !mainVideo) return;
    if (playerWrap.dataset.salPrMounted === videoId) return;
    playerWrap.dataset.salPrMounted = videoId;

    let data = null;
    try {
      const res = await fetch(`${prefix}/api/premieres/${encodeURIComponent(videoId)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      data = await res.json();
    } catch (_) {
      return;
    }

    if (!data || !data.premiere) return;
    const pr = data.premiere;
    const startsAtMs = Number(pr.starts_at_ts) * 1000;
    const serverOffsetMs = (Number(data.server_now_ts) * 1000) - Date.now();

    function nowMs() {
      return Date.now() + serverOffsetMs;
    }

    // 1. Livechat einblenden (falls aktiviert)
    if (pr.chat_enabled) {
      mountPremiereChat(videoId, Boolean(data.authenticated));
    }

    // 2. Countdown-Overlay nur solange Premiere noch nicht gestartet ist
    if (nowMs() >= startsAtMs) return;

    playerWrap.style.position = 'relative';
    mainVideo.pause();
    mainVideo.controls = false;
    const prevPlay = () => {
      if (nowMs() < startsAtMs) mainVideo.pause();
    };
    mainVideo.addEventListener('play', prevPlay);

    const overlay = document.createElement('div');
    overlay.className = 'sal-pr-overlay';
    overlay.innerHTML = `
      <span class="sal-pr-pill">🎬 Video-Premiere</span>
      <div class="sal-pr-date">Startet am <strong>${esc(pr.starts_at_label)}</strong></div>
      <div class="sal-pr-countdown" data-pr-clock></div>
      <div class="sal-pr-sub">Der Countdown zählt automatisch herunter. Sobald er 0 erreicht, startet das Video live für alle gleichzeitig.</div>
    `;
    playerWrap.appendChild(overlay);
    const clockEl = overlay.querySelector('[data-pr-clock]');

    function unitBox(val, label) {
      return `<div class="sal-pr-unit"><span class="sal-pr-num">${String(val).padStart(2, '0')}</span><span class="sal-pr-lbl">${label}</span></div>`;
    }

    function renderCountdown() {
      const remSec = Math.max(0, Math.ceil((startsAtMs - nowMs()) / 1000));
      if (remSec <= 0) {
        clearInterval(timer);
        mainVideo.removeEventListener('play', prevPlay);
        overlay.hidden = true;
        mainVideo.controls = true;
        mainVideo.currentTime = 0;
        mainVideo.play().catch(() => {});
        return;
      }

      const weeks = Math.floor(remSec / 604800);
      const days = Math.floor((remSec % 604800) / 86400);
      const hours = Math.floor((remSec % 86400) / 3600);
      const mins = Math.floor((remSec % 3600) / 60);
      const secs = remSec % 60;

      // Gestufte Anzeige: erst Wochen, dann Tage, dann Stunden, dann Minuten & Sekunden bis zur letzten Sekunde
      let htmlParts = [];
      if (weeks > 0) {
        htmlParts.push(unitBox(weeks, weeks === 1 ? 'Woche' : 'Wochen'));
        htmlParts.push(unitBox(days, days === 1 ? 'Tag' : 'Tage'));
        htmlParts.push(unitBox(hours, hours === 1 ? 'Stunde' : 'Stunden'));
      } else if (days > 0) {
        htmlParts.push(unitBox(days, days === 1 ? 'Tag' : 'Tage'));
        htmlParts.push(unitBox(hours, hours === 1 ? 'Stunde' : 'Stunden'));
        htmlParts.push(unitBox(mins, 'Min'));
      } else if (hours > 0) {
        htmlParts.push(unitBox(hours, hours === 1 ? 'Stunde' : 'Stunden'));
        htmlParts.push(unitBox(mins, 'Min'));
        htmlParts.push(unitBox(secs, 'Sek'));
      } else if (mins > 0) {
        htmlParts.push(unitBox(mins, 'Min'));
        htmlParts.push(unitBox(secs, 'Sek'));
      } else {
        htmlParts.push(unitBox(secs, secs === 1 ? 'Sekunde' : 'Sekunden'));
      }

      overlay.classList.toggle('is-final', remSec <= 10);
      clockEl.innerHTML = htmlParts.join('');
    }

    renderCountdown();
    const timer = setInterval(renderCountdown, 250);
  }

  function mountPremiereChat(videoId, isAuth) {
    const recCol = document.querySelector('.watch-recommendations');
    const targetParent = recCol || document.querySelector('.watch-main');
    if (!targetParent || document.querySelector('[data-sal-pr-chat]')) return;

    const chat = document.createElement('section');
    chat.className = 'sal-pr-chat';
    chat.setAttribute('data-sal-pr-chat', '1');
    chat.innerHTML = `
      <div class="sal-pr-chat-head">
        <span>💬 Premiere-Livechat</span>
        <span style="font-size:12px;opacity:.7" data-pr-chat-status>Live</span>
      </div>
      <div class="sal-pr-chat-msgs" data-pr-chat-msgs>
        <div style="opacity:.65;font-size:13px;text-align:center;padding:18px">Lade Livechat …</div>
      </div>
      ${isAuth ? `
      <form class="sal-pr-chat-form" data-pr-chat-form>
        <input type="text" data-pr-chat-input placeholder="Nachricht in den Premiere-Chat …" maxlength="500" autocomplete="off" required>
        <button type="submit">Senden</button>
      </form>` : `
      <div style="padding:10px 12px;font-size:12.5px;text-align:center;border-top:1px solid var(--sal-pr-border,#e2e8f0)">
        <a href="${esc(prefix)}/login" style="color:#be123c;font-weight:700">Anmelden</a>, um im Premiere-Chat mitzuschreiben.
      </div>`}
    `;

    targetParent.prepend(chat);

    const msgsEl = chat.querySelector('[data-pr-chat-msgs]');
    const seenIds = new Set();

    function appendMsg(m) {
      if (m.id && seenIds.has(m.id)) return;
      if (m.id) seenIds.add(m.id);
      if (msgsEl.querySelector('[data-pr-empty]')) msgsEl.innerHTML = '';
      const row = document.createElement('div');
      row.className = 'sal-pr-chat-msg';
      row.innerHTML = `<span class="sal-pr-chat-author">${esc(m.author)}</span><span>${esc(m.body)}</span><span class="sal-pr-chat-time">${esc(m.time_label || '')}</span>`;
      const nearBottom = msgsEl.scrollHeight - msgsEl.scrollTop - msgsEl.clientHeight < 60;
      msgsEl.appendChild(row);
      if (nearBottom) msgsEl.scrollTop = msgsEl.scrollHeight;
    }

    async function loadHistory() {
      try {
        const res = await fetch(`${prefix}/api/premieres/${encodeURIComponent(videoId)}/chat`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const data = await res.json();
        const items = Array.isArray(data.messages) ? data.messages : [];
        if (!items.length && !seenIds.size) {
          msgsEl.innerHTML = '<div data-pr-empty="1" style="opacity:.65;font-size:13px;text-align:center;padding:18px">Noch keine Nachrichten. Schreib die erste Nachricht zur Premiere!</div>';
          return;
        }
        if (seenIds.size === 0) msgsEl.innerHTML = '';
        items.forEach(appendMsg);
        msgsEl.scrollTop = msgsEl.scrollHeight;
      } catch (_) {}
    }

    // WebSocket für Echtzeit-Premiere-Chat
    let wsConnected = false;
    function connectWs() {
      try {
        const url = new URL(`${prefix}/api/premieres/${encodeURIComponent(videoId)}/ws`, location.href);
        url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
        const ws = new WebSocket(url);
        ws.onopen = () => { wsConnected = true; };
        ws.onmessage = ({ data }) => {
          try {
            const ev = JSON.parse(data);
            if (ev.type === 'chat' && ev.message) appendMsg(ev.message);
          } catch (_) {}
        };
        ws.onclose = () => {
          wsConnected = false;
          setTimeout(connectWs, 3500);
        };
      } catch (_) {}
    }

    const form = chat.querySelector('[data-pr-chat-form]');
    if (form) {
      const input = chat.querySelector('[data-pr-chat-input]');
      form.addEventListener('submit', async ev => {
        ev.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        input.value = '';
        try {
          const res = await fetch(`${prefix}/api/premieres/${encodeURIComponent(videoId)}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify({ body: text }),
          });
          if (res.ok) {
            const d = await res.json().catch(() => null);
            if (d && d.message) appendMsg(d.message);
          }
        } catch (_) {}
        input.focus();
      });
    }

    loadHistory();
    connectWs();
    setInterval(() => {
      if (!document.hidden && !wsConnected) loadHistory();
    }, 2500);
  }

  function boot() {
    mountUploaderHook();
    mountWatchPremiere();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
  window.addEventListener('sal:spa-navigated', boot);
})();
