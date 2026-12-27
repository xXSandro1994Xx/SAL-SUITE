(() => {
  if (window.__salSmartCommentsLoaded) return;
  window.__salSmartCommentsLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  const vidHolder = document.querySelector('[data-watch-video-id]');
  const videoId = vidHolder ? vidHolder.dataset.watchVideoId : '';
  const video = document.getElementById('main-player');

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function formatClock(sec) {
    const t = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(t / 3600);
    const m = Math.floor((t % 3600) / 60);
    const s = t % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function parseClockToSeconds(str) {
    const parts = str.split(':').map(n => parseInt(n, 10));
    if (parts.some(Number.isNaN)) return null;
    if (parts.length === 2) {
      const [m, s] = parts;
      if (s >= 60) return null;
      return m * 60 + s;
    }
    if (parts.length === 3) {
      const [h, m, s] = parts;
      if (m >= 60 || s >= 60) return null;
      return h * 3600 + m * 60 + s;
    }
    return null;
  }

  function jumpToTime(sec) {
    if (!video) return;
    if (Number.isFinite(video.duration) && video.duration > 0) {
      video.currentTime = Math.min(sec, Math.max(0, video.duration - 0.3));
    } else {
      video.currentTime = sec;
    }
    video.play().catch(() => {});
    const wrap = document.getElementById('watch-player') || video;
    wrap.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // =========================================================================
  // 1. Zeitstempel (MM:SS / HH:MM:SS) & @Mentions in Textknoten verlinken
  // =========================================================================
  const TOKEN_RE = /(\b(?:\d{1,2}:)?\d{1,2}:\d{2}\b|@[A-Za-z0-9_.-]{2,40})/g;

  function enhanceElement(root) {
    if (!root) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const p = node.parentNode;
        if (!p) return NodeFilter.FILTER_REJECT;
        const tag = p.nodeName;
        if (tag === 'A' || tag === 'BUTTON' || tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'SMALL' || tag === 'TIME') {
          return NodeFilter.FILTER_REJECT;
        }
        if (p.closest && p.closest('.sal-sc-ts, .sal-sc-mention')) {
          return NodeFilter.FILTER_REJECT;
        }
        if (!TOKEN_RE.test(node.nodeValue || '')) {
          TOKEN_RE.lastIndex = 0;
          return NodeFilter.FILTER_REJECT;
        }
        TOKEN_RE.lastIndex = 0;
        return NodeFilter.FILTER_ACCEPT;
      },
    });

    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);

    nodes.forEach(textNode => {
      const text = textNode.nodeValue || '';
      TOKEN_RE.lastIndex = 0;
      const frag = document.createDocumentFragment();
      let lastIdx = 0;
      let m;
      while ((m = TOKEN_RE.exec(text)) !== null) {
        if (m.index > lastIdx) {
          frag.appendChild(document.createTextNode(text.slice(lastIdx, m.index)));
        }
        const token = m[0];
        if (token.startsWith('@')) {
          const handle = token.slice(1).replace(/[.,!?;:]+$/, '');
          const trailing = token.slice(1 + handle.length);
          const a = document.createElement('a');
          a.className = 'sal-sc-mention';
          a.href = `${prefix}/@${encodeURIComponent(handle)}`;
          a.textContent = '@' + handle;
          a.dataset.mentionHandle = handle;
          frag.appendChild(a);
          if (trailing) frag.appendChild(document.createTextNode(trailing));
        } else {
          const sec = parseClockToSeconds(token);
          if (sec !== null && video) {
            const btn = document.createElement('a');
            btn.className = 'sal-sc-ts';
            btn.href = `#t=${sec}`;
            btn.textContent = token;
            btn.title = `Zu ${token} im Video springen`;
            btn.addEventListener('click', ev => {
              ev.preventDefault();
              jumpToTime(sec);
            });
            frag.appendChild(btn);
          } else {
            frag.appendChild(document.createTextNode(token));
          }
        }
        lastIdx = m.index + token.length;
      }
      if (lastIdx < text.length) {
        frag.appendChild(document.createTextNode(text.slice(lastIdx)));
      }
      if (textNode.parentNode) {
        textNode.parentNode.replaceChild(frag, textNode);
      }
    });
  }

  function enhanceAllContent() {
    enhanceElement(document.getElementById('watch-desc-text'));
    enhanceElement(document.getElementById('comment-list'));
  }

  // =========================================================================
  // 2. "Aktuelle Zeit einfügen"-Button am Kommentar-Formular
  // =========================================================================
  function mountCommentToolbars() {
    const forms = document.querySelectorAll('#comments form');
    forms.forEach(form => {
      if (form.dataset.salScReady === '1') return;
      const ta = form.querySelector('textarea[name="body"], input[name="body"]');
      if (!ta) return;
      form.dataset.salScReady = '1';

      if (video) {
        const bar = document.createElement('div');
        bar.className = 'sal-sc-toolbar';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'sal-sc-insert-btn';
        btn.textContent = '⏱ Aktuelle Zeit einfügen';
        btn.addEventListener('click', () => {
          const ts = formatClock(video.currentTime || 0);
          insertAtCursor(ta, ts + ' ');
        });
        const hint = document.createElement('span');
        hint.className = 'sal-sc-hint';
        hint.textContent = 'Tipp: Tippe @Name zum Markieren von Channels/Accounts';
        bar.append(btn, hint);
        ta.parentNode.insertBefore(bar, ta.nextSibling);
      }

      // Bei Absenden: @Mentions an das Backend melden (für Benachrichtigungen)
      form.addEventListener('submit', () => {
        if (!videoId) return;
        const bodyTxt = ta.value || '';
        const mentions = bodyTxt.match(/@[A-Za-z0-9_.-]{2,40}/g);
        if (mentions && mentions.length) {
          fetch(`${prefix}/api/smart-comments/notify-mentions`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            keepalive: true,
            body: JSON.stringify({ video_id: videoId, text: bodyTxt }),
          }).catch(() => {});
        }
      });
    });
  }

  function insertAtCursor(el, text) {
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? el.value.length;
    el.value = el.value.slice(0, start) + text + el.value.slice(end);
    const pos = start + text.length;
    el.selectionStart = el.selectionEnd = pos;
    el.focus();
  }

  // =========================================================================
  // 3. @Mention-Autocomplete für Kommentare & Videobeschreibung (#video-description)
  // =========================================================================
  const popup = document.createElement('div');
  popup.className = 'sal-sc-popup';
  popup.hidden = true;
  document.body.appendChild(popup);

  let activeInput = null;
  let activeRange = null;
  let suggestions = [];
  let selectedIdx = 0;
  let fetchTimer = null;

  function hidePopup() {
    popup.hidden = true;
    suggestions = [];
    selectedIdx = 0;
  }

  function positionPopup(el) {
    const rect = el.getBoundingClientRect();
    const top = Math.min(window.innerHeight - 250, rect.bottom + 6);
    const left = Math.min(window.innerWidth - 310, Math.max(8, rect.left));
    popup.style.top = Math.max(8, top) + 'px';
    popup.style.left = left + 'px';
  }

  function applySuggestion(item) {
    if (!activeInput || !activeRange) return;
    const val = activeInput.value;
    const insertTxt = '@' + item.handle + ' ';
    activeInput.value = val.slice(0, activeRange.start) + insertTxt + val.slice(activeRange.end);
    const pos = activeRange.start + insertTxt.length;
    activeInput.selectionStart = activeInput.selectionEnd = pos;
    activeInput.focus();
    hidePopup();
  }

  function renderPopup() {
    if (!suggestions.length || !activeInput) {
      hidePopup();
      return;
    }
    positionPopup(activeInput);
    popup.replaceChildren(...suggestions.map((item, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sal-sc-opt' + (idx === selectedIdx ? ' is-selected' : '');
      const letter = (item.title || item.handle || '?').charAt(0).toUpperCase();
      const avHtml = item.avatar_url
        ? `<span class="sal-sc-opt-av"><img src="${esc(item.avatar_url)}" alt="" onerror="this.parentNode.textContent='${esc(letter)}'"></span>`
        : `<span class="sal-sc-opt-av">${esc(letter)}</span>`;
      btn.innerHTML = `
        ${avHtml}
        <div class="sal-sc-opt-meta">
          <div class="sal-sc-opt-title">${esc(item.title)}</div>
          <div class="sal-sc-opt-sub">@${esc(item.handle)} · ${item.kind === 'channel' ? 'Channel' : 'Account'}</div>
        </div>
      `;
      btn.addEventListener('mousedown', ev => {
        ev.preventDefault();
        applySuggestion(item);
      });
      return btn;
    }));
    popup.hidden = false;
  }

  function isMentionTarget(el) {
    if (!el) return false;
    if (el.id === 'video-description') return true;
    if (el.matches && el.matches('#comments textarea[name="body"], #comments input[name="body"]')) return true;
    return false;
  }

  document.addEventListener('input', ev => {
    const el = ev.target;
    if (!isMentionTarget(el)) return;
    const pos = el.selectionStart ?? 0;
    const before = el.value.slice(0, pos);
    const m = before.match(/(?:^|\s)@([A-Za-z0-9_.-]{1,30})$/);
    if (!m) {
      hidePopup();
      return;
    }
    activeInput = el;
    activeRange = { start: pos - m[1].length - 1, end: pos };
    const q = m[1];
    clearTimeout(fetchTimer);
    fetchTimer = setTimeout(async () => {
      try {
        const res = await fetch(`${prefix}/api/smart-comments/suggest?q=${encodeURIComponent(q)}`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const data = await res.json();
        suggestions = Array.isArray(data.items) ? data.items : [];
        selectedIdx = 0;
        renderPopup();
      } catch (_) {}
    }, 120);
  });

  document.addEventListener('keydown', ev => {
    if (popup.hidden || !suggestions.length) return;
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      selectedIdx = (selectedIdx + 1) % suggestions.length;
      renderPopup();
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      selectedIdx = (selectedIdx - 1 + suggestions.length) % suggestions.length;
      renderPopup();
    } else if (ev.key === 'Enter' || ev.key === 'Tab') {
      ev.preventDefault();
      applySuggestion(suggestions[selectedIdx]);
    } else if (ev.key === 'Escape') {
      hidePopup();
    }
  });

  document.addEventListener('click', ev => {
    if (!popup.hidden && !popup.contains(ev.target) && ev.target !== activeInput) {
      hidePopup();
    }
  });


  // =========================================================================
  // 4. Hover-Vorschau-Tooltip (Profilbild & Kurzbeschreibung) für @Mentions
  // =========================================================================
  const hoverCard = document.createElement('div');
  hoverCard.className = 'sal-sc-hovercard';
  hoverCard.hidden = true;
  document.body.appendChild(hoverCard);

  const profileCache = new Map();
  let hoverShowTimer = null;
  let hoverHideTimer = null;
  let currentHoverAnchor = null;

  function positionHoverCard(anchor) {
    const rect = anchor.getBoundingClientRect();
    const cardW = 310;
    const left = Math.min(window.innerWidth - cardW - 10, Math.max(10, rect.left));
    const spaceAbove = rect.top;
    const top = spaceAbove > 170 ? (rect.top - 10) : (rect.bottom + 8);
    hoverCard.style.left = left + 'px';
    if (spaceAbove > 170) {
      hoverCard.style.top = 'auto';
      hoverCard.style.bottom = (window.innerHeight - rect.top + 8) + 'px';
    } else {
      hoverCard.style.bottom = 'auto';
      hoverCard.style.top = top + 'px';
    }
  }

  function renderHoverCard(data, handle) {
    if (!data || !data.found) {
      hoverCard.innerHTML = `<div style="font-size:12.5px;opacity:.75">@${esc(handle)} · Kein Kanalprofil gefunden</div>`;
      return;
    }
    const letter = (data.title || data.handle || '?').trim().charAt(0).toUpperCase() || '?';
    const avHtml = data.avatar_url
      ? `<span class="sal-sc-hc-av"><img src="${esc(data.avatar_url)}" alt="" onerror="this.parentNode.textContent='${esc(letter)}'"></span>`
      : `<span class="sal-sc-hc-av">${esc(letter)}</span>`;
    const descHtml = data.description
      ? `<div class="sal-sc-hc-desc">${esc(data.description)}</div>`
      : `<div class="sal-sc-hc-desc" style="opacity:.6">Keine Kanalbeschreibung hinterlegt.</div>`;
    const statsHtml = data.kind === 'channel'
      ? `<div class="sal-sc-hc-stats"><span>👥 ${data.subscribers} Abos</span><span>🎬 ${data.videos_count} Videos</span></div>`
      : `<div class="sal-sc-hc-stats"><span>👤 Account</span></div>`;

    hoverCard.innerHTML = `
      <div class="sal-sc-hc-top">
        ${avHtml}
        <div class="sal-sc-hc-ident">
          <div class="sal-sc-hc-title">${esc(data.title)}</div>
          <div class="sal-sc-hc-handle">@${esc(data.handle)}</div>
        </div>
      </div>
      ${descHtml}
      ${statsHtml}
    `;
  }

  async function showHoverFor(anchor) {
    const handle = anchor.dataset.mentionHandle || (anchor.textContent || '').replace(/^@/, '').trim();
    if (!handle) return;
    currentHoverAnchor = anchor;
    positionHoverCard(anchor);

    const key = handle.toLowerCase();
    if (profileCache.has(key)) {
      renderHoverCard(profileCache.get(key), handle);
      hoverCard.hidden = false;
      return;
    }

    hoverCard.innerHTML = `<div style="font-size:12.5px;opacity:.7">Lade Vorschau für @${esc(handle)} …</div>`;
    hoverCard.hidden = false;
    try {
      const res = await fetch(`${prefix}/api/smart-comments/profile/${encodeURIComponent(handle)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      const data = res.ok ? await res.json() : { found: false };
      profileCache.set(key, data);
      if (currentHoverAnchor === anchor && !hoverCard.hidden) {
        renderHoverCard(data, handle);
        positionHoverCard(anchor);
      }
    } catch (_) {
      if (currentHoverAnchor === anchor) hoverCard.hidden = true;
    }
  }

  function scheduleHideHover() {
    clearTimeout(hoverShowTimer);
    clearTimeout(hoverHideTimer);
    hoverHideTimer = setTimeout(() => {
      hoverCard.hidden = true;
      currentHoverAnchor = null;
    }, 180);
  }

  document.addEventListener('mouseover', ev => {
    const mention = ev.target.closest && ev.target.closest('.sal-sc-mention');
    if (mention) {
      clearTimeout(hoverHideTimer);
      clearTimeout(hoverShowTimer);
      hoverShowTimer = setTimeout(() => showHoverFor(mention), 160);
    }
  });

  document.addEventListener('mouseout', ev => {
    const mention = ev.target.closest && ev.target.closest('.sal-sc-mention');
    if (mention) {
      scheduleHideHover();
    }
  });

  hoverCard.addEventListener('mouseenter', () => {
    clearTimeout(hoverHideTimer);
  });

  hoverCard.addEventListener('mouseleave', () => {
    scheduleHideHover();
  });

  function boot() {
    enhanceAllContent();
    mountCommentToolbars();
    const commentList = document.getElementById('comment-list');
    if (commentList) {
      new MutationObserver(() => {
        enhanceElement(commentList);
        mountCommentToolbars();
      }).observe(commentList, { childList: true, subtree: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
