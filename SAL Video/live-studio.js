(() => {
  const apiPrefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  const styles = document.createElement('style');
  styles.textContent = `.live-chat [data-live-chat-form]{display:flex!important;align-items:center;gap:6px;position:relative;min-width:0}.live-chat [data-live-chat-form] input[name=body]{flex:1;min-width:0;width:1px;margin:0;padding:9px;border-radius:20px}.live-chat .chat-attachment{display:inline-flex!important;align-items:center;justify-content:center;flex:none;margin:0;width:34px;height:34px;cursor:pointer;border-radius:50%;font-size:18px}.live-chat .chat-attachment input{position:absolute!important;width:1px!important;height:1px!important;opacity:0;overflow:hidden}.live-chat .chat-icon{flex:none!important;width:34px!important;height:34px!important;min-width:34px!important;padding:0!important;border-radius:50%!important;display:inline-grid!important;place-items:center;font-size:17px!important}.live-chat .chat-send{flex:none;padding:8px 10px!important}.live-chat [data-live-emoji]{position:relative}.live-chat .chat-emoji-menu{position:absolute;bottom:8px;right:0;z-index:10;display:grid;grid-template-columns:repeat(4,36px);gap:4px;padding:8px;background:#303030;border:1px solid #666;border-radius:10px;box-shadow:0 6px 20px #0008}.live-chat .chat-emoji-menu[hidden]{display:none}.live-chat .chat-emoji-menu button{width:36px!important;height:36px!important;padding:0!important;border-radius:8px!important}.chat-badge,.live-chat .chat-badge,.live-overlay .chat-badge,.live-stream-overlay .chat-badge{display:inline-flex!important;align-items:center;width:auto!important;margin:0 5px 0 3px!important;padding:2px 7px!important;border-radius:999px!important;background:#a82650!important;color:#fff!important;font-size:10px!important;font-weight:700!important;line-height:1.25!important;white-space:nowrap;vertical-align:middle;text-shadow:none!important}.chat-badge.is-guest,.live-chat .chat-badge.is-guest,.live-overlay .chat-badge.is-guest,.live-stream-overlay .chat-badge.is-guest{background:#475569!important}.chat-platform-icon{display:inline-flex!important;align-items:center;justify-content:center;width:16px!important;height:16px!important;border-radius:4px!important;margin-right:5px!important;vertical-align:text-bottom;flex:none}.chat-platform-icon svg{width:12px!important;height:12px!important;display:block!important}.chat-platform-icon.is-youtube{background:#ff0033!important;color:#fff!important}.chat-platform-icon.is-facebook{background:#1877f2!important;color:#fff!important}.chat-platform-icon.is-twitch{background:#9146ff!important;color:#fff!important}.chat-platform-icon.is-tiktok{background:#111!important;border:1px solid #3f3f46;color:#fff!important}.chat-bridge-box{border:1px solid #3f3f46;background:#121216;border-radius:10px;padding:12px;margin-top:12px;display:grid;gap:8px}.chat-bookmarklet-btn{display:inline-flex!important;align-items:center;gap:6px;padding:8px 13px!important;border-radius:8px!important;background:#1877f2!important;color:#fff!important;font-weight:700;text-decoration:none;width:fit-content;cursor:grab}.live-chat .guest-name-bar{display:flex;align-items:center;gap:6px;margin:4px 0 6px;padding:6px 8px;border-radius:10px;background:rgba(128,128,128,.12);font-size:12.5px;flex-wrap:wrap}.live-chat .guest-name-label{white-space:nowrap;font-weight:600;opacity:.88}.live-chat .guest-name-bar input{flex:1 1 110px;min-width:90px;width:auto!important;margin:0!important;padding:5px 8px!important;border-radius:8px!important;font-size:13px!important}.live-chat .guest-name-bar button{flex:none;padding:5px 10px!important;border-radius:8px!important;font-size:12px!important;background:#be123c!important;color:#fff!important}.live-chat .guest-login-link{font-size:12px;opacity:.85;white-space:nowrap;text-decoration:underline;margin-left:auto}.live-chat .chat-rename-btn{display:inline-flex!important;align-items:center;justify-content:center;margin:0 0 0 4px!important;padding:1px 5px!important;border:0!important;border-radius:6px!important;background:rgba(128,128,128,.18)!important;color:inherit!important;font-size:11px!important;line-height:1.2;cursor:pointer;vertical-align:middle}.live-chat .chat-rename-btn:hover{background:rgba(190,18,60,.28)!important}.live-chat .chat-inline-rename{display:inline-flex;align-items:center;gap:4px;margin-right:4px;vertical-align:middle}.live-chat .chat-inline-rename input{width:130px!important;margin:0!important;padding:3px 7px!important;border-radius:6px!important;font-size:12px!important}.live-chat .chat-inline-rename button{padding:3px 7px!important;border-radius:6px!important;font-size:11px!important}.live-invite-banner{background:linear-gradient(120deg,#9f1239,#be123c);color:#fff;border-radius:12px;padding:12px 14px;margin-bottom:10px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;box-shadow:0 8px 20px #be123c44}.live-invite-banner a{background:#fff!important;color:#9f1239!important;padding:8px 14px;border-radius:8px;font-weight:800;text-decoration:none;font-size:13px}`;
  document.head.append(styles);

  // --- 1. Live-Chat (Zuschauer & Studio) ---
  const studioOverlayList = document.querySelector('[data-studio-chat-overlay-list]');
  const studioOverlayNames = new Map(); // messageId -> <strong> element
  const chatUnreadBadge = document.querySelector('[data-chat-unread]');
  const chatUnreadDrawerBadge = document.querySelector('[data-chat-unread-drawer]');
  let studioUnreadCount = 0;
  const canvasChatMessages = []; // Neueste Nachrichten für Live-Canvas (Restream + Zuschauer + Gäste)
  let viewerManualOverlayOverride = false;

  function pinScrollBottom(el) {
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
  }

  function createPlatformIcon(platform) {
    const p = String(platform || 'sal').toLowerCase();
    if (!p || p === 'sal') return null;
    const wrap = document.createElement('span');
    wrap.className = 'chat-platform-icon is-' + p;
    const meta = {
      youtube: { label: 'YouTube', svg: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12a31 31 0 0 0 .5 5.8 3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12a31 31 0 0 0-.5-5.8zM9.6 15.6V8.4l6.3 3.6-6.3 3.6z"/></svg>' },
      facebook: { label: 'Facebook', svg: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M14 13.5h2.5l1-4H14v-2c0-1.03 0-2 2-2h1.5V2.14c-.33-.04-1.56-.14-2.86-.14-2.72 0-4.64 1.66-4.64 4.7v2.8H7v4h3V22h4v-8.5z"/></svg>' },
      twitch: { label: 'Twitch', svg: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M4.3 2L2 6v14h5v3h3l3-3h4l5-5V2H4.3zm15.7 12l-3 3h-5l-3 3v-3H5V4h15v10zm-4-7h-2v5h2V7zm-5 0H9v5h2V7z"/></svg>' },
      tiktok: { label: 'TikTok', svg: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M16.6 5.8A4.8 4.8 0 0 1 15 2h-3.2v12.8a2.7 2.7 0 1 1-1.9-2.6V9a6 6 0 1 0 5.1 5.9V8.4a8 8 0 0 0 4.6 1.5V6.7a4.9 4.9 0 0 1-3-.9z"/></svg>' }
    }[p];
    if (!meta) return null;
    wrap.title = meta.label;
    wrap.setAttribute('aria-label', meta.label);
    wrap.innerHTML = meta.svg;
    return wrap;
  }

  function appendStudioOverlayMsg(message) {
    if (!studioOverlayList) return;
    const row = document.createElement('div');
    row.className = 'live-overlay-msg';
    row.dataset.msgId = String(message.id);
    const platIcon = createPlatformIcon(message.source_platform);
    if (platIcon) row.append(platIcon);
    const name = document.createElement('strong');
    name.textContent = message.username || 'Zuschauer';
    studioOverlayNames.set(message.id, name);
    row.append(name);
    const explicitBadge = message.display_badge_explicit ? (message.display_badge || '') : null;
    const highest = explicitBadge !== null
      ? (explicitBadge ? ['explicit', explicitBadge] : null)
      : [['is_artist', 'Artist'], ['is_label', 'Label'], ['is_vip', 'VIP'], ['is_premium', 'Premium']].find(([flag]) => message[flag]);
    if (highest) {
      const badge = document.createElement('span');
      badge.className = 'chat-badge';
      badge.textContent = highest[1];
      row.append(badge);
    } else if (message.is_guest) {
      const badge = document.createElement('span');
      badge.className = 'chat-badge is-guest';
      badge.textContent = 'Gast';
      row.append(badge);
    }
    const text = (message.body || '').trim() || (message.media_url ? '📎 Medienanhang' : '');
    row.append(document.createTextNode(text));
    studioOverlayList.append(row);
    while (studioOverlayList.children.length > 10) {
      const removed = studioOverlayList.firstElementChild;
      if (removed?.dataset?.msgId) studioOverlayNames.delete(Number(removed.dataset.msgId));
      removed.remove();
    }
    pinScrollBottom(studioOverlayList);

    // Auch für Canvas-Einblendung (Restream, öffentliche Links & Gäste-Rückbild) merken
    const plat = String(message.source_platform || 'sal').toLowerCase();
    canvasChatMessages.push({
      id: message.id,
      platform: plat,
      username: message.username || 'Zuschauer',
      badge: highest ? highest[1] : (message.is_guest ? 'Gast' : ''),
      isGuest: Boolean(!highest && message.is_guest),
      text: text
    });
    while (canvasChatMessages.length > 7) canvasChatMessages.shift();
  }

  const seenGiftEventIds = new Set();
  function showLiveGiftToast(ev) {
    if (!ev || !ev.id || seenGiftEventIds.has(ev.id)) return;
    seenGiftEventIds.add(ev.id);
    const stageBar = document.querySelector('[data-live-gift-stage]');
    if (!stageBar) return;
    const toast = document.createElement('div');
    toast.className = 'live-gift-toast';
    const ico = document.createElement('span');
    ico.className = 'live-gift-toast-ico';
    ico.textContent = ev.gift_emoji || '🎁';
    const txt = document.createElement('div');
    txt.className = 'live-gift-toast-txt';
    const who = document.createElement('strong');
    who.textContent = (ev.sender_name || 'Zuschauer') + ' sendet ' + (ev.gift_name || 'Geschenk');
    const sub = document.createElement('span');
    const cVal = Number(ev.coins_cents || 0);
    const cFmt = Math.floor(cVal / 100) + ',' + String(cVal % 100).padStart(2, '0') + ' SAL Coins';
    sub.textContent = cFmt + (ev.message ? ' · ' + ev.message : '');
    txt.append(who, sub);
    toast.append(ico, txt);
    stageBar.append(toast);
    while (stageBar.children.length > 3) stageBar.firstElementChild.remove();
    setTimeout(() => toast.remove(), 5300);
  }

  function updateLiveMetricsUI(views, likes) {
    if (typeof views === 'number') {
      document.querySelectorAll('[data-live-views-count]').forEach(el => {
        el.textContent = String(views);
      });
    }
    if (typeof likes === 'number') {
      document.querySelectorAll('[data-live-likes-count]').forEach(el => {
        el.textContent = String(likes);
      });
    }
  }

  // TikTok-Style Herz-Button (mit Rapid-Tap Batching & schwebenden Herzen)
  document.querySelectorAll('[data-live-like-btn]').forEach(btn => {
    const cid = btn.dataset.channelId;
    if (!cid) return;
    let pendingTaps = 0;
    let flushTimer = null;
    function spawnFloatHeart() {
      const h = document.createElement('span');
      h.className = 'sal-float-heart';
      h.textContent = ['❤️', '💖', '💗', '💕'][Math.floor(Math.random() * 4)];
      h.style.left = (28 + Math.random() * 44) + '%';
      btn.append(h);
      setTimeout(() => h.remove(), 900);
    }
    async function flushTaps() {
      flushTimer = null;
      if (!pendingTaps) return;
      const sendCount = Math.min(15, pendingTaps);
      pendingTaps = Math.max(0, pendingTaps - sendCount);
      try {
        const fd = new FormData();
        fd.set('count', String(sendCount));
        const r = await fetch(apiPrefix + '/api/live/' + cid + '/like', { method: 'POST', credentials: 'same-origin', body: fd });
        if (r.ok) {
          const d = await r.json();
          updateLiveMetricsUI(d.live_views, d.live_likes);
        }
      } catch (_) {}
      if (pendingTaps > 0) flushTimer = setTimeout(flushTaps, 350);
    }
    btn.addEventListener('click', () => {
      pendingTaps++;
      spawnFloatHeart();
      const cntEl = btn.querySelector('[data-live-likes-count]');
      if (cntEl) cntEl.textContent = String((Number(cntEl.textContent || 0) || 0) + 1);
      if (!flushTimer) flushTimer = setTimeout(flushTaps, 350);
    });
  });

  // Host: Zähler, Chat & alte Gäste-Einladungen manuell für ein neues Live zurücksetzen
  document.querySelectorAll('[data-reset-live-metrics]').forEach(btn => {
    btn.addEventListener('click', async () => {
      if (!confirm('Neues Live starten: Aufrufe & Herzen auf 0 setzen, alten Live-Chat leeren und alte Gäste-Einladungen widerrufen?')) return;
      btn.disabled = true;
      try {
        const r = await fetch(apiPrefix + '/studio/live/reset-metrics', { method: 'POST', credentials: 'same-origin' });
        if (r.ok) {
          const d = await r.json();
          updateLiveMetricsUI(d.live_views, d.live_likes);
        }
      } finally { btn.disabled = false; }
    });
  });

  // TikTok-Style Geschenk- & SAL-Coins-Menü über dem Live-Chat
  document.querySelectorAll('[data-live-gift-bar]').forEach(bar => {
    const cid = bar.dataset.channelId;
    const chatBox = bar.closest('.live-chat');
    const pop = chatBox ? chatBox.querySelector('[data-gift-popover]') : null;
    const toggleBtn = bar.querySelector('[data-gift-menu-toggle]');
    const balBadge = bar.querySelector('[data-wallet-balance-badge]');
    if (!cid || !pop || !toggleBtn) return;

    const closeBtn = pop.querySelector('[data-gift-close]');
    const tabBtns = pop.querySelectorAll('[data-gift-tab]');
    const paneGift = pop.querySelector('[data-gift-pane="gift"]');
    const paneCoins = pop.querySelector('[data-gift-pane="coins"]');
    const grid = pop.querySelector('[data-gift-grid]');
    const giftMsgInp = pop.querySelector('[data-gift-msg]');
    const giftSendBtn = pop.querySelector('[data-gift-send-btn]');
    const coinsInp = pop.querySelector('[data-coins-input]');
    const coinsMsgInp = pop.querySelector('[data-coins-msg]');
    const coinsSendBtn = pop.querySelector('[data-coins-send-btn]');
    const giftStatus = pop.querySelector('[data-gift-status]');
    let selectedSlug = 'rose';
    let catalogLoaded = false;
    let sourceSel = pop.querySelector('[data-gift-source-sel]');
    if (!sourceSel) {
      sourceSel = document.createElement('select');
      sourceSel.dataset.giftSourceSel = '1';
      sourceSel.style.cssText = 'margin:0;background:#1e293b;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:6px 8px;font-size:12px;width:100%';
      sourceSel.hidden = true;
      const tabsRow = pop.querySelector('.live-gift-tabs');
      if (tabsRow) tabsRow.before(sourceSel);
    }

    function updateBal(fmt) {
      if (balBadge && fmt) balBadge.textContent = '🪙 ' + fmt;
    }

    function syncSourceOptions(d) {
      if (!sourceSel) return;
      if (d.logged_in && d.active_channel_id && d.active_channel_title) {
        const prev = sourceSel.value || (d.channel_balance_cents > 0 ? 'channel' : 'account');
        sourceSel.replaceChildren();
        const oCh = document.createElement('option');
        oCh.value = 'channel';
        oCh.textContent = '📺 Channel-Konto (' + d.active_channel_title + '): ' + (d.channel_balance_formatted || '0,00 SAL Coins');
        const oAcc = document.createElement('option');
        oAcc.value = 'account';
        oAcc.textContent = '🏠 Haupt-Account: ' + (d.account_balance_formatted || '0,00 SAL Coins');
        sourceSel.append(oCh, oAcc);
        sourceSel.value = (prev === 'channel' || prev === 'account') ? prev : 'account';
        sourceSel.hidden = false;
      } else {
        sourceSel.hidden = true;
      }
    }

    async function loadGiftCatalog() {
      try {
        const r = await fetch(apiPrefix + '/api/live/' + cid + '/gifts', { credentials: 'same-origin' });
        if (!r.ok) return;
        const d = await r.json();
        if (d.logged_in) {
          updateBal(d.balance_formatted);
          syncSourceOptions(d);
        }
        if (grid && Array.isArray(d.gifts)) {
          grid.replaceChildren();
          d.gifts.forEach((g, idx) => {
            if (idx === 0 && !selectedSlug) selectedSlug = g.slug;
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'live-gift-item' + (g.slug === selectedSlug ? ' is-selected' : '');
            b.dataset.slug = g.slug;
            b.innerHTML = '<span class="g-ico">' + g.emoji + '</span><span class="g-name"></span><span class="g-price"></span>';
            b.querySelector('.g-name').textContent = g.name;
            b.querySelector('.g-price').textContent = g.price_formatted.replace(' SAL Coins', ' Coins');
            b.addEventListener('click', () => {
              selectedSlug = g.slug;
              grid.querySelectorAll('.live-gift-item').forEach(el => el.classList.toggle('is-selected', el === b));
              if (giftSendBtn) giftSendBtn.textContent = '🎁 ' + g.emoji + ' ' + g.name + ' senden (' + g.price_formatted + ')';
            });
            grid.append(b);
            if (g.slug === selectedSlug && giftSendBtn) {
              giftSendBtn.textContent = '🎁 ' + g.emoji + ' ' + g.name + ' senden (' + g.price_formatted + ')';
            }
          });
        }
        catalogLoaded = true;
      } catch (_) {}
    }

    toggleBtn.addEventListener('click', () => {
      pop.hidden = !pop.hidden;
      toggleBtn.setAttribute('aria-expanded', String(!pop.hidden));
      if (!pop.hidden) loadGiftCatalog();
    });
    closeBtn?.addEventListener('click', () => {
      pop.hidden = true;
      toggleBtn.setAttribute('aria-expanded', 'false');
    });
    tabBtns.forEach(tb => tb.addEventListener('click', () => {
      const mode = tb.dataset.giftTab;
      tabBtns.forEach(x => x.setAttribute('aria-selected', String(x === tb)));
      if (paneGift) paneGift.hidden = mode !== 'gift';
      if (paneCoins) paneCoins.hidden = mode !== 'coins';
    }));
    pop.querySelectorAll('[data-coins-quick]').forEach(qb => qb.addEventListener('click', () => {
      if (coinsInp) coinsInp.value = qb.dataset.coinsQuick || '1,00';
    }));

    async function sendGiftOrCoins(mode) {
      const btn = mode === 'gift' ? giftSendBtn : coinsSendBtn;
      if (btn) btn.disabled = true;
      if (giftStatus) giftStatus.textContent = 'Wird gesendet …';
      try {
        const fd = new FormData();
        fd.set('mode', mode);
        if (sourceSel && !sourceSel.hidden && sourceSel.value) {
          fd.set('source', sourceSel.value);
        }
        if (mode === 'gift') {
          fd.set('gift_slug', selectedSlug || 'rose');
          fd.set('message', (giftMsgInp?.value || '').trim());
        } else {
          fd.set('coins_amount', (coinsInp?.value || '').trim());
          fd.set('message', (coinsMsgInp?.value || '').trim());
        }
        const r = await fetch(apiPrefix + '/api/live/' + cid + '/gifts/send', { method: 'POST', credentials: 'same-origin', body: fd });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) {
          if (giftStatus) {
            giftStatus.textContent = d.detail || 'Senden fehlgeschlagen.';
          }
          return;
        }
        if (d.balance_formatted) updateBal(d.balance_formatted);
        loadGiftCatalog();
        updateLiveMetricsUI(d.live_views, d.live_likes);
        if (giftMsgInp) giftMsgInp.value = '';
        if (coinsMsgInp) coinsMsgInp.value = '';
        if (giftStatus) giftStatus.textContent = '✅ ' + (d.message || 'Gesendet!');
      } catch (_) {
        if (giftStatus) giftStatus.textContent = 'Netzwerkfehler beim Senden.';
      } finally {
        if (btn) btn.disabled = false;
      }
    }
    giftSendBtn?.addEventListener('click', () => sendGiftOrCoins('gift'));
    coinsSendBtn?.addEventListener('click', () => sendGiftOrCoins('coins'));
    if (!catalogLoaded) loadGiftCatalog();
  });

  const liveTabs = new Map();
  function privateLink(room,peer,name) {
    const button=document.createElement('button');
    button.type='button';button.textContent='Privat schreiben';
    button.onclick=()=>liveTabs.get(String(room))?.select(peer,name);
    return button;
  }
  function updateLiveViewersUI(count, viewers, channelId) {
    document.querySelectorAll('[data-viewer-count]').forEach(el => {
      el.textContent = String(typeof count === 'number' ? count : 0);
    });
    document.querySelectorAll('[data-viewer-list]').forEach(container => {
      container.replaceChildren();
      const list = Array.isArray(viewers) ? viewers : [];
      if (!list.length) {
        const empty = document.createElement('span');
        empty.style.cssText = 'font-size:12px;color:#a1a1aa;padding:4px 6px';
        empty.textContent = 'Noch keine Zuschauer aktiv';
        container.append(empty);
        return;
      }
      list.forEach(v => {
        const row = document.createElement('div');
        row.className = 'live-viewer-row';
        const nameSpan = document.createElement('span');
        nameSpan.textContent = v.name || 'Gast';
        row.append(nameSpan);
        const room = channelId;
        if (v.private_peer && room) row.append(privateLink(room,v.private_peer,v.name));
        const tag = v.is_stage ? { text: '🎙 Bühne', cls: 'is-stage' }
          : (v.badge ? { text: v.badge, cls: '' }
          : (v.is_guest ? { text: 'Gast', cls: 'is-guest' } : null));
        if (tag) {
          const pill = document.createElement('span');
          pill.className = 'live-viewer-tag' + (tag.cls ? ' ' + tag.cls : '');
          pill.textContent = tag.text;
          row.append(pill);
        }
        container.append(row);
      });
    });
  }

  document.querySelectorAll('[data-live-chat]').forEach(chat => {
    const channelId = chat.dataset.channelId;
    const url = apiPrefix + '/api/live/' + channelId + '/chat';
    const renameUrl = url + '/guest-name';
    const list = chat.querySelector('[data-live-chat-list]');
    const status = chat.querySelector('[data-live-chat-status]');
    const guestNameInput = chat.querySelector('[data-guest-name-input]');
    const guestNameSave = chat.querySelector('[data-guest-name-save]');
    const inStudio = Boolean(chat.closest('[data-live-studio]'));
    const inOverlay = chat.matches('[data-live-overlay]') || location.pathname.endsWith('/chat/embed');
    const readUrl = url + (inStudio ? '?studio=1' : (inOverlay ? '?overlay=1' : ''));
    const privateTabs = list && !inOverlay && window.createLiveChatTabs ? createLiveChatTabs(list,channelId,apiPrefix) : null;
    if(privateTabs) liveTabs.set(String(channelId),privateTabs);
    let lastId = 0;
    let initialLoaded = false;
    let inviteBanner = null;
    let lastInviteUrl = '';
    let watchModBar = null;
    let watchModLoaded = false;
    let currentGuestName = guestNameInput ? guestNameInput.value.trim() : '';
    const renderedById = new Map(); // id -> { author, avatar, content, modBadge, modBtn, isSelf, isGuest, hasImgAvatar, msgData }

    async function syncWatchModBar(canModerate) {
      if (inStudio || inOverlay) return;
      if (!canModerate) {
        if (watchModBar) { watchModBar.remove(); watchModBar = null; watchModLoaded = false; }
        return;
      }
      if (!watchModBar) {
        watchModBar = document.createElement('details');
        watchModBar.style.cssText = 'margin:0 0 8px;padding:7px 10px;border-radius:10px;background:#1e1b4b;border:1px solid #4c1d95;color:#ede9fe;font-size:12.5px';
        watchModBar.innerHTML = '<summary style="cursor:pointer;font-weight:700;list-style:none;display:flex;align-items:center;justify-content:space-between;gap:8px"><span>🛡️ Moderatoren-Modus aktiv · Sperren &amp; Banns verwalten</span><span style="opacity:.8">▾</span></summary><div data-watch-mod-list style="display:grid;gap:6px;margin-top:8px"></div>';
        list.before(watchModBar);
        watchModBar.addEventListener('toggle', () => { if (watchModBar.open) loadWatchMods(); });
        document.addEventListener('sal:live-mod-updated', () => { if (watchModBar && watchModBar.open) loadWatchMods(); });
      }
      if (!watchModLoaded) {
        watchModLoaded = true;
      }
    }

    async function loadWatchMods() {
      if (!watchModBar) return;
      const box = watchModBar.querySelector('[data-watch-mod-list]');
      if (!box) return;
      box.textContent = 'Lade aktive Sperren …';
      try {
        const r = await fetch(apiPrefix + '/studio/live/moderation/' + channelId, { credentials: 'same-origin' });
        if (!r.ok) { box.textContent = 'Sperrliste konnte nicht geladen werden.'; return; }
        const d = await r.json();
        const entries = d.entries || [];
        box.replaceChildren();
        if (!entries.length) {
          box.textContent = 'Aktuell keine aktiven Sperren oder Banns.';
          return;
        }
        for (const item of entries) {
          const row = document.createElement('div');
          row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border-radius:8px;background:#0f172a;border:1px solid #334155';
          const txt = document.createElement('span');
          txt.textContent = (item.action === 'stream_ban' ? '⛔ ' : '🔇 ') + item.target_name + ' (' + item.remaining + ')';
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.textContent = '✓ Aufheben';
          btn.style.cssText = 'padding:3px 8px;font-size:11px;border-radius:7px;background:#047857;color:#fff;border:none;cursor:pointer';
          btn.addEventListener('click', async () => {
            btn.disabled = true;
            try {
              const rev = await fetch(apiPrefix + '/studio/live/moderation/' + item.id + '/revoke', { method: 'POST', credentials: 'same-origin' });
              if (rev.ok) {
                if (status) status.textContent = 'Sperre für ' + item.target_name + ' wurde aufgehoben.';
                loadWatchMods();
              }
            } finally { btn.disabled = false; }
          });
          row.append(txt, btn);
          box.append(row);
        }
      } catch (_) {
        box.textContent = 'Fehler beim Laden der Sperrliste.';
      }
    }

    function applySelfNameLocally(newName) {
      currentGuestName = newName;
      if (guestNameInput && document.activeElement !== guestNameInput) guestNameInput.value = newName;
      renderedById.forEach(entry => {
        if (entry.isSelf && entry.isGuest) {
          entry.author.textContent = newName + ' ';
          if (!entry.hasImgAvatar) entry.avatar.textContent = (newName || 'G').slice(0, 1).toUpperCase();
        }
      });
    }

    async function saveGuestName(rawName) {
      const trimmed = (rawName || '').trim().slice(0, 32);
      if (!trimmed) {
        if (guestNameInput) guestNameInput.value = currentGuestName;
        return currentGuestName;
      }
      if (trimmed === currentGuestName) return currentGuestName;
      const fd = new FormData();
      fd.set('name', trimmed);
      const response = await fetch(renameUrl, { method: 'POST', credentials: 'same-origin', body: fd });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw Error(data.detail || 'Name konnte nicht gespeichert werden.');
      const saved = data.guest_name || trimmed;
      applySelfNameLocally(saved);
      if (guestNameInput) guestNameInput.value = saved;
      if (status) status.textContent = 'Name geändert zu „' + saved + '“.';
      return saved;
    }

    if (guestNameInput) {
      const commitBarName = async () => {
        try { await saveGuestName(guestNameInput.value); }
        catch (err) { if (status) status.textContent = err.message; }
      };
      guestNameSave?.addEventListener('click', commitBarName);
      guestNameInput.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); commitBarName(); }
      });
      guestNameInput.addEventListener('blur', () => {
        if (guestNameInput.value.trim() && guestNameInput.value.trim() !== currentGuestName) commitBarName();
      });
    }

    function openInlineRename(authorEl, pencilBtn) {
      if (authorEl.dataset.editing === '1') return;
      authorEl.dataset.editing = '1';
      pencilBtn.hidden = true;
      const prevName = currentGuestName || authorEl.textContent.trim();
      const wrap = document.createElement('span');
      wrap.className = 'chat-inline-rename';
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.maxLength = 32;
      inp.value = prevName;
      inp.setAttribute('aria-label', 'Gast-Name bearbeiten');
      const okBtn = document.createElement('button');
      okBtn.type = 'button';
      okBtn.textContent = '✓';
      okBtn.title = 'Speichern';
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.textContent = '✕';
      cancelBtn.title = 'Abbrechen';
      wrap.append(inp, okBtn, cancelBtn);
      authorEl.hidden = true;
      authorEl.after(wrap);
      inp.focus();
      inp.select();

      let closed = false;
      const close = () => {
        if (closed) return;
        closed = true;
        wrap.remove();
        authorEl.hidden = false;
        authorEl.dataset.editing = '';
        pencilBtn.hidden = false;
      };
      const submit = async () => {
        okBtn.disabled = true;
        try {
          await saveGuestName(inp.value);
          close();
        } catch (err) {
          if (status) status.textContent = err.message;
          okBtn.disabled = false;
        }
      };
      okBtn.addEventListener('click', submit);
      cancelBtn.addEventListener('click', close);
      inp.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); submit(); }
        else if (e.key === 'Escape') { e.preventDefault(); close(); }
      });
    }

    function renderInviteBanner(inviteUrl) {
      if (inStudio || inOverlay) return;
      if (!inviteUrl) {
        if (inviteBanner) { inviteBanner.remove(); inviteBanner = null; lastInviteUrl = ''; }
        return;
      }
      const resolved = inviteUrl.startsWith('/SALVideos/') && !apiPrefix ? inviteUrl.slice('/SALVideos'.length) : inviteUrl;
      if (lastInviteUrl === resolved && inviteBanner) return;
      lastInviteUrl = resolved;
      if (!inviteBanner) {
        inviteBanner = document.createElement('div');
        inviteBanner.className = 'live-invite-banner';
        list.before(inviteBanner);
      }
      inviteBanner.replaceChildren();
      const txt = document.createElement('span');
      txt.innerHTML = '<strong>🎙 Du wurdest ins Live eingeladen!</strong>';
      const joinLink = document.createElement('a');
      joinLink.href = resolved;
      joinLink.target = '_blank';
      joinLink.rel = 'noopener noreferrer';
      joinLink.textContent = '🎥 Mit Kamera beitreten';
      joinLink.addEventListener('click', () => {
        const player = document.getElementById('live-player');
        if (player) { player.muted = true; player.pause(); }
        if (status) status.textContent = 'Zuschauer-Ton wurde automatisch stummgeschaltet, damit auf der Live-Bühne kein Echo entsteht.';
      });
      inviteBanner.append(txt, joinLink);
    }

    if (!inStudio && !inOverlay) {
      window.addEventListener('storage', ev => {
        if (ev.key === 'sal-live-stage-joined:' + channelId && ev.newValue) {
          const player = document.getElementById('live-player');
          if (player) { player.muted = true; player.pause(); }
          if (status) status.textContent = 'Zuschauer-Ton wurde automatisch stummgeschaltet (du bist auf der Live-Bühne aktiv).';
        }
      });
    }

    async function refresh() {
      try {
        const response = await fetch(readUrl, { credentials: 'same-origin' });
        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          throw new Error(errData.detail || 'Chat nicht verfügbar.');
        }
        const data = await response.json();
        if (!inOverlay && !inStudio && formEl) {
          const mutedNow = Boolean(data.my_chat_muted);
          const inp = formEl.querySelector('input[name=body]');
          const sub = formEl.querySelector('button[type=submit],button.chat-send');
          if (inp) inp.disabled = mutedNow;
          if (sub) sub.disabled = mutedNow;
          if (mutedNow && status) status.textContent = data.my_chat_mute_message || 'Du bist im Live-Chat gesperrt.';
        }
        const liveMsgIds = new Set((data.messages || []).map(m => String(m.id)));
        if (data.messages) {
          list.querySelectorAll('p[data-msg-id]').forEach(el => {
            if (!liveMsgIds.has(el.dataset.msgId)) {
              el.remove();
              renderedById.delete(Number(el.dataset.msgId));
            }
          });
        }
        if (!inOverlay && typeof data.viewer_count === 'number') {
          updateLiveViewersUI(data.viewer_count, data.viewers || [], channelId);
          privateTabs?.update(data.private_inbox);
        }
        if (!inOverlay && (typeof data.live_views === 'number' || typeof data.live_likes === 'number')) {
          updateLiveMetricsUI(data.live_views, data.live_likes);
        }
        if (!inOverlay && Array.isArray(data.recent_gifts)) {
          data.recent_gifts.forEach(ev => showLiveGiftToast(ev));
        }
        if (data.viewer_is_guest && data.guest_name) {
          currentGuestName = data.guest_name;
          if (guestNameInput && document.activeElement !== guestNameInput && !guestNameInput.value.trim()) {
            guestNameInput.value = data.guest_name;
          }
        }
        renderInviteBanner(data.my_invite_url || '');
        syncWatchModBar(Boolean(data.can_moderate));
        let added = false;
        const makeModBadge = () => {
          const b = document.createElement('span');
          b.className = 'chat-badge is-mod';
          b.textContent = '🛡️ Mod';
          b.style.cssText = 'background:#6d28d9;color:#fff;margin-right:4px';
          return b;
        };
        const attachModButton = (entry, msg) => {
          const canOpen = Boolean(!inOverlay && !msg.is_self && (msg.can_be_moderated || msg.can_promote_mod));
          if (!canOpen) {
            if (entry.modBtn) { entry.modBtn.remove(); entry.modBtn = null; }
            return;
          }
          entry.msgData = msg;
          if (!entry.modBtn) {
            const modBtn = document.createElement('button');
            modBtn.type = 'button';
            modBtn.textContent = '🛡️ Mod';
            modBtn.title = 'Moderieren: Sperren, Bannen, Nachricht löschen oder Moderator ernennen';
            modBtn.style.cssText = 'font-size:11px;padding:3px 8px;margin-left:4px;border-radius:10px;background:#334155;color:#fff';
            modBtn.addEventListener('click', () => {
              const curMsg = entry.msgData || msg;
              openLiveModerationDialog({
                messageId: curMsg.id,
                targetName: entry.author.textContent.trim() || curMsg.username || 'Gast',
                isGuest: Boolean(curMsg.is_guest),
                canModerateTarget: Boolean(curMsg.can_be_moderated),
                canPromoteMod: Boolean(curMsg.can_promote_mod),
                authorIsMod: Boolean(curMsg.author_is_mod),
                authorRole: curMsg.author_role || '',
              }, status, refresh);
            });
            const br = entry.content.querySelector('br');
            if (br) br.before(modBtn); else entry.content.append(modBtn);
            entry.modBtn = modBtn;
          }
        };
        for (const message of data.messages || []) {
          if (message.id <= lastId) {
            const existing = renderedById.get(message.id);
            if (existing) {
              if (existing.author.dataset.editing !== '1') {
                const targetLabel = (message.username || 'Gast') + ' ';
                if (existing.author.textContent !== targetLabel) {
                  existing.author.textContent = targetLabel;
                  if (!existing.hasImgAvatar) existing.avatar.textContent = (message.username || '?').slice(0, 1).toUpperCase();
                }
              }
              if (message.author_is_mod && !existing.modBadge) {
                const mb = makeModBadge();
                existing.author.after(mb);
                existing.modBadge = mb;
              } else if (!message.author_is_mod && existing.modBadge) {
                existing.modBadge.remove();
                existing.modBadge = null;
              }
              attachModButton(existing, message);
            }
            const ovName = studioOverlayNames.get(message.id);
            if (ovName && ovName.textContent !== (message.username || 'Gast')) {
              ovName.textContent = message.username || 'Gast';
            }
            continue;
          }
          const item = document.createElement('p'), author = document.createElement('strong');
          item.dataset.msgId = String(message.id);
          item.style.cssText = 'display:flex;gap:8px;align-items:flex-start;color:inherit;white-space:pre-wrap;overflow-wrap:anywhere';
          const isExternal = Boolean(message.source_platform && message.source_platform !== 'sal');
          const hasImgAvatar = Boolean((message.avatar && message.author_channel_id) || (isExternal && message.source_avatar_url));
          const avatar = document.createElement('img');
          avatar.style.cssText = 'width:30px;height:30px;border-radius:50%;object-fit:cover;flex:none;background:#555;color:#fff;text-align:center;line-height:30px';
          if (message.avatar && message.author_channel_id) { avatar.src = apiPrefix + '/channels/' + message.author_channel_id + '/avatar'; avatar.alt = ''; }
          else if (isExternal && message.source_avatar_url) { avatar.src = message.source_avatar_url; avatar.alt = ''; avatar.referrerPolicy = 'no-referrer'; }
          else avatar.src = apiPrefix + '/live/chat/default-avatar.svg';
          avatar.alt = '';
          avatar.onerror = () => {avatar.onerror=null; avatar.src=apiPrefix+'/live/chat/default-avatar.svg';};
          const content = document.createElement('span');
          const platIcon = createPlatformIcon(message.source_platform);
          if (platIcon) content.append(platIcon);
          author.textContent = message.username + ' '; content.append(author);
          if (!inOverlay && message.private_peer) content.append(privateLink(channelId,message.private_peer,message.username));
          let modBadge = null;
          if (message.author_is_mod) {
            modBadge = makeModBadge();
            content.append(modBadge);
          }
          const entryRef = { author, avatar, content, modBadge, modBtn: null, isSelf: Boolean(message.is_self), isGuest: Boolean(message.is_guest), hasImgAvatar, msgData: message };
          renderedById.set(message.id, entryRef);
          if (message.is_self && message.is_guest && !isExternal && !inOverlay && !inStudio) {
            const pencil = document.createElement('button');
            pencil.type = 'button';
            pencil.className = 'chat-rename-btn';
            pencil.dataset.guestRenameTrigger = '1';
            pencil.textContent = '✏️';
            pencil.title = 'Deinen Namen anpassen';
            pencil.setAttribute('aria-label', 'Deinen Namen anpassen');
            pencil.addEventListener('click', () => openInlineRename(author, pencil));
            content.append(pencil);
          }
          const explicitBadge = message.display_badge_explicit ? (message.display_badge || '') : null;
    const highest = explicitBadge !== null
      ? (explicitBadge ? ['explicit', explicitBadge] : null)
      : [['is_artist', 'Artist'], ['is_label', 'Label'], ['is_vip', 'VIP'], ['is_premium', 'Premium']].find(([flag]) => message[flag]);
          if (highest) { const badge = document.createElement('span'); badge.className = 'chat-badge'; badge.textContent = highest[1]; content.append(badge); }
          else if (message.is_guest) { const badge = document.createElement('span'); badge.className = 'chat-badge is-guest'; badge.textContent = 'Gast'; content.append(badge); }
          if (inStudio && !isExternal) {
            const invite = document.createElement('button');
            invite.type = 'button';
            invite.textContent = '🎙 Ins Live einladen';
            invite.style.cssText = 'font-size:11px;padding:3px 8px;margin-left:6px;border-radius:10px;background:#be123c;color:#fff';
            invite.addEventListener('click', async () => {
              invite.disabled = true;
              invite.textContent = 'Sende …';
              try {
                const result = await fetch(apiPrefix + '/studio/live/guests/invite/' + message.id, { method: 'POST', credentials: 'same-origin' });
                if (!result.ok) {
                  const errData = await result.json().catch(() => ({}));
                  throw Error(errData.detail || 'Einladung fehlgeschlagen.');
                }
                status.textContent = 'Einladung an ' + (author.textContent.trim() || message.username) + ' gesendet! Die Person sieht direkt ein Beitritts-Banner im Live-Chat.';
                invite.textContent = '✓ Eingeladen';
              } catch (error) {
                status.textContent = error.message;
                invite.textContent = 'Erneut einladen';
              } finally {
                invite.disabled = false;
              }
            });
            content.append(invite);
          }
          content.append(document.createElement('br'));
          attachModButton(entryRef, message);
          const parts = (message.body || '').split(/(https?:\/\/[^\s<>]+)/g);
          parts.forEach(part => {
            if (/^https?:\/\//i.test(part)) {
              const a = document.createElement('a'); a.href = part; a.textContent = part; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.style.color = '#8fc5ff'; content.append(a);
            } else {
              content.append(document.createTextNode(part));
            }
          });
          const firstLink = parts.find(part => /^https?:\/\//i.test(part));
          if (firstLink) {
            try {
              const target = new URL(firstLink);
              const card = document.createElement('a'); card.href = target.href; card.target = '_blank'; card.rel = 'noopener noreferrer';
              card.textContent = '🔗 ' + target.hostname + (target.pathname !== '/' ? target.pathname.slice(0, 80) : '');
              card.style.cssText = 'display:block;padding:8px;margin-top:6px;border:1px solid #666;border-radius:8px;color:#a8d1ff;overflow-wrap:anywhere';
              content.append(card);
            } catch (_) {}
          }
          if (message.media_url) {
            const mediaUrl = message.media_url.startsWith('/SALVideos/') && !apiPrefix ? message.media_url.slice('/SALVideos'.length) : message.media_url;
            const media = document.createElement(message.media_kind === 'video' ? 'video' : 'img');
            media.src = mediaUrl;
            media.style.cssText = 'display:block;max-width:100%;max-height:200px;border-radius:8px;margin-top:6px';
            if (message.media_kind === 'video') { media.controls = true; media.preload = 'metadata'; } else media.alt = 'Geteiltes Bild';
            content.append(media);
          }
          item.append(avatar, content);
          list.append(item);
          if (inStudio && !inOverlay) {
            appendStudioOverlayMsg(message);
            const studioEl = chat.closest('[data-live-studio]');
            const chatOpenNow = studioEl && (studioEl.classList.contains('chat-drawer-open') || studioEl.dataset.mobileTab === 'chat');
            if (initialLoaded && studioEl && !chatOpenNow) {
              studioUnreadCount++;
              const txt = studioUnreadCount > 99 ? '99+' : String(studioUnreadCount);
              if (chatUnreadBadge) { chatUnreadBadge.textContent = txt; chatUnreadBadge.hidden = false; }
              if (chatUnreadDrawerBadge) { chatUnreadDrawerBadge.textContent = txt; chatUnreadDrawerBadge.hidden = false; }
            }
          }
          added = true;
          item.querySelectorAll('img,video').forEach(media => media.addEventListener(media.tagName === 'IMG' ? 'load' : 'loadedmetadata', () => { list.scrollTop = list.scrollHeight; }, { once: true }));
          lastId = message.id;
        }
        initialLoaded = true;
        const maxItems = inOverlay ? 10 : 100;
        while (list.children.length > maxItems) {
          const removed = list.firstElementChild;
          if (removed?.dataset?.msgId) renderedById.delete(Number(removed.dataset.msgId));
          removed.remove();
        }
        if (added || inOverlay) pinScrollBottom(list);

        // Persönliches Chat-Overlay rechts im Video (vom Zuschauer selbst umschaltbar – links bleibt der eingebrannte Stream-Chat)
        if (!inStudio && typeof data.chat_overlay_enabled === 'boolean' && !viewerManualOverlayOverride) {
          const ov = document.querySelector('[data-live-overlay]');
          if (ov) {
            ov.hidden = !data.chat_overlay_enabled;
            const vis = !ov.hidden;
            if (vis) pinScrollBottom(ov.querySelector('[data-live-chat-list]'));
            overlayToggles.forEach(btn => {
              btn.setAttribute('aria-pressed', String(vis));
              if (btn.closest('.live-video-tools')) btn.textContent = vis ? '💬 Chat aus' : '💬 Chat im Stream';
              else btn.textContent = vis ? '💬 Chat im Stream ausblenden' : '💬 Chat im Stream einblenden';
            });
          }
        }
      } catch (err) {
        if (status) status.textContent = err?.message || 'Chat derzeit nicht verfügbar.';
      }
    }
    const formEl = chat.querySelector('[data-live-chat-form]');
    formEl?.addEventListener('submit', async event => {
      event.preventDefault();
      const form = event.currentTarget;
      try {
        const fd = new FormData(form);
        if (guestNameInput && guestNameInput.value.trim()) {
          fd.set('guest_name', guestNameInput.value.trim());
        }
        const response = await fetch(url, { method: 'POST', credentials: 'same-origin', body: fd });
        const respData = await response.json().catch(() => ({}));
        if (!response.ok) throw Error(respData.detail || 'Nachricht konnte nicht gesendet werden.');
        if (respData.guest_name) {
          applySelfNameLocally(respData.guest_name);
        }
        form.reset();
        if (status) status.textContent = '';
        await refresh();
      } catch (error) {
        if (status) status.textContent = error.message;
      }
    });
    const emoji = chat.querySelector('[data-live-emoji]'), form = chat.querySelector('[data-live-chat-form]');
    if (emoji && form) {
      const attachment = form.querySelector('input[type=file]');
      if (attachment) { attachment.parentElement.classList.add('chat-attachment'); attachment.parentElement.setAttribute('title', 'Bild oder Video anhängen'); attachment.setAttribute('aria-label', 'Bild oder Video anhängen'); }
      form.querySelector('button[type=submit],button:not([type])')?.classList.add('chat-send');
      const toggle = document.createElement('button'); toggle.type = 'button'; toggle.className = 'chat-icon'; toggle.textContent = '☺'; toggle.setAttribute('aria-label', 'Emojis öffnen'); toggle.setAttribute('aria-expanded', 'false');
      form.insertBefore(toggle, form.querySelector('button.chat-send'));
      const menu = document.createElement('div'); menu.className = 'chat-emoji-menu'; menu.hidden = true; emoji.append(menu);
      toggle.addEventListener('click', () => { menu.hidden = !menu.hidden; toggle.setAttribute('aria-expanded', String(!menu.hidden)); });
      ['😀', '😂', '❤️', '👍', '🎉', '🔥', '👏', '🎵'].forEach(symbol => {
        const button = document.createElement('button'); button.type = 'button'; button.textContent = symbol; button.setAttribute('aria-label', 'Emoji ' + symbol);
        button.addEventListener('click', () => { const input = chat.querySelector('[name=body]'); input.value += symbol; input.focus(); menu.hidden = true; toggle.setAttribute('aria-expanded', 'false'); });
        menu.append(button);
      });
      document.addEventListener('click', event => { if (!emoji.contains(event.target) && event.target !== toggle) { menu.hidden = true; toggle.setAttribute('aria-expanded', 'false'); } });
    }
    refresh();
    const timer = setInterval(refresh, 4000);
    window.addEventListener('pagehide', () => {
      clearInterval(timer);
      if (!inStudio && !inOverlay) {
        fetch(apiPrefix + '/api/live/' + channelId + '/viewers/leave', { method: 'POST', keepalive: true, credentials: 'same-origin' }).catch(() => {});
      }
    });
  });

  function toggleFullscreen(el) {
    if (!el) return;
    const active = document.fullscreenElement || document.webkitFullscreenElement;
    if (active) {
      (document.exitFullscreen || document.webkitExitFullscreen || (() => {})).call(document);
    } else if (el.requestFullscreen) {
      el.requestFullscreen().catch(() => {});
    } else if (el.webkitRequestFullscreen) {
      el.webkitRequestFullscreen();
    }
  }

  const overlayToggles = Array.from(document.querySelectorAll('[data-overlay-toggle]'));
  overlayToggles.forEach(button => button.addEventListener('click', () => {
    const overlay = document.querySelector('[data-live-overlay]');
    if (!overlay) return;
    viewerManualOverlayOverride = true;
    overlay.hidden = !overlay.hidden;
    const isVisible = !overlay.hidden;
    if (isVisible) pinScrollBottom(overlay.querySelector('[data-live-chat-list]'));
    overlayToggles.forEach(btn => {
      btn.setAttribute('aria-pressed', String(isVisible));
      if (btn.closest('.live-video-tools')) {
        btn.textContent = isVisible ? '💬 Chat aus' : '💬 Chat im Stream';
      } else {
        btn.textContent = isVisible ? '💬 Chat im Stream ausblenden' : '💬 Chat im Stream einblenden';
      }
    });
  }));

  document.addEventListener('fullscreenchange', () => {
    pinScrollBottom(document.querySelector('[data-live-overlay] [data-live-chat-list]'));
    pinScrollBottom(studioOverlayList);
  });

  document.querySelectorAll('[data-watch-fullscreen]').forEach(btn => btn.addEventListener('click', () => {
    toggleFullscreen(document.querySelector('[data-live-video-wrap]'));
  }));

  // --- 1b. Live-Chat- & Stream-Moderation Dialog (Sperren auf Zeit/dauerhaft, Bannen, Nachricht löschen, Moderator ernennen/entfernen) ---
  let modDialog = null;
  let modCallback = null;
  function ensureModDialog() {
    if (modDialog) return modDialog;
    modDialog = document.createElement('dialog');
    modDialog.id = 'sal-live-mod-dialog';
    modDialog.style.cssText = 'width:min(460px,94vw);border:1px solid #334155;border-radius:16px;padding:0;background:#111827;color:#f8fafc';
    modDialog.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;padding:14px 18px;border-bottom:1px solid #243045"><strong data-mod-title style="font-size:16px">🛡️ Chat-Moderation</strong><button type="button" data-mod-close style="background:#1e293b;color:#fff;padding:5px 10px;border-radius:8px">✕</button></div><form data-mod-form style="padding:18px;display:grid;gap:12px"><input type="hidden" name="message_id"><label style="margin:0;display:grid;gap:5px;font-size:13.5px">Maßnahme<select name="action" style="background:#0b1020;color:#fff;border:1px solid #334155;border-radius:8px;padding:9px"></select></label><label data-mod-dur-wrap style="margin:0;display:grid;gap:5px;font-size:13.5px">Dauer<select name="duration_seconds" style="background:#0b1020;color:#fff;border:1px solid #334155;border-radius:8px;padding:9px"><option value="300">5 Minuten</option><option value="600" selected>10 Minuten</option><option value="1800">30 Minuten</option><option value="3600">1 Stunde</option><option value="86400">24 Stunden</option><option value="604800">7 Tage</option><option value="0">∞ Dauerhaft / Unbefristet</option></select></label><label data-mod-reason-wrap style="margin:0;display:grid;gap:5px;font-size:13.5px">Grund (optional)<input name="reason" maxlength="200" placeholder="z. B. Spam oder Beleidigung" style="background:#0b1020;color:#fff;border:1px solid #334155;border-radius:8px;padding:9px"></label><label data-mod-del-wrap style="margin:0;display:flex;align-items:center;gap:8px;font-size:13.5px"><input type="checkbox" name="delete_message" value="1" checked style="width:auto"><span>Chat-Nachricht ebenfalls löschen</span></label><p data-mod-status role="status" style="margin:0;font-size:13px;color:#fda4af"></p><div style="display:flex;gap:8px;justify-content:flex-end"><button type="button" data-mod-cancel style="background:#334155;color:#fff">Abbrechen</button><button type="submit" data-mod-submit style="background:#be123c;color:#fff;font-weight:700">Ausführen</button></div></form>`;
    document.body.append(modDialog);
    const form = modDialog.querySelector('[data-mod-form]');
    const actSel = form.querySelector('[name=action]');
    const durWrap = modDialog.querySelector('[data-mod-dur-wrap]');
    const reasonWrap = modDialog.querySelector('[data-mod-reason-wrap]');
    const delWrap = modDialog.querySelector('[data-mod-del-wrap]');
    const submitBtn = modDialog.querySelector('[data-mod-submit]');
    const mStatus = modDialog.querySelector('[data-mod-status]');
    const syncFields = () => {
      const val = actSel.value;
      const isRoleAction = val === 'promote_mod' || val === 'demote_mod';
      const delOnly = val === 'delete_only';
      durWrap.hidden = delOnly || isRoleAction;
      reasonWrap.hidden = isRoleAction;
      delWrap.hidden = delOnly || isRoleAction;
      if (val === 'promote_mod') {
        submitBtn.textContent = '🛡️ Zum Moderator ernennen';
        submitBtn.style.background = '#6d28d9';
      } else if (val === 'demote_mod') {
        submitBtn.textContent = 'Moderator entfernen';
        submitBtn.style.background = '#475569';
      } else {
        submitBtn.textContent = 'Ausführen';
        submitBtn.style.background = '#be123c';
      }
    };
    modDialog._syncFields = syncFields;
    actSel.addEventListener('change', syncFields);
    modDialog.querySelector('[data-mod-close]').addEventListener('click', () => modDialog.close());
    modDialog.querySelector('[data-mod-cancel]').addEventListener('click', () => modDialog.close());
    form.addEventListener('submit', async ev => {
      ev.preventDefault();
      mStatus.textContent = 'Wird ausgeführt …';
      const msgId = form.querySelector('[name=message_id]').value;
      const fd = new FormData(form);
      if (!form.querySelector('[name=delete_message]').checked) fd.set('delete_message', '0');
      try {
        const res = await fetch(apiPrefix + '/studio/live/moderation/message/' + encodeURIComponent(msgId), { method: 'POST', body: fd, credentials: 'same-origin' });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) throw Error(d.detail || ('HTTP ' + res.status));
        modDialog.close();
        if (modCallback) modCallback(d.message || 'Moderation gespeichert.');
        document.dispatchEvent(new CustomEvent('sal:live-mod-updated'));
      } catch (err) {
        mStatus.textContent = err.message || 'Fehler bei der Moderation.';
      }
    });
    return modDialog;
  }
  function openLiveModerationDialog(opts, statusEl, refreshFn) {
    const dlg = ensureModDialog();
    const form = dlg.querySelector('[data-mod-form]');
    const actSel = form.querySelector('[name=action]');
    const targetName = opts.targetName || 'Gast';
    const isGuest = Boolean(opts.isGuest);
    dlg.querySelector('[data-mod-title]').textContent = '🛡️ Moderieren: ' + targetName + (isGuest ? ' (Gast)' : '');
    form.querySelector('[name=message_id]').value = String(opts.messageId);
    actSel.replaceChildren();
    const addOpt = (val, label) => {
      const o = document.createElement('option');
      o.value = val;
      o.textContent = label;
      actSel.append(o);
    };
    if (opts.canModerateTarget) {
      addOpt('chat_mute', '🔇 Chat sperren (Timeout / dauerhaft)');
      addOpt('stream_ban', '⛔ Gast/User komplett vom Livestream bannen');
      addOpt('delete_only', '🗑️ Nur diese Chat-Nachricht löschen');
    }
    if (opts.canPromoteMod && !isGuest && opts.authorRole !== 'admin') {
      if (opts.authorIsMod && opts.authorRole === 'moderator') {
        addOpt('demote_mod', '🛡️ Moderator-Status entziehen');
      } else if (!opts.authorIsMod) {
        addOpt('promote_mod', '🛡️ Benutzer zum Moderator ernennen');
      }
    }
    if (!actSel.options.length) return;
    form.querySelector('[name=duration_seconds]').value = '600';
    form.querySelector('[name=reason]').value = '';
    form.querySelector('[name=delete_message]').checked = true;
    dlg.querySelector('[data-mod-status]').textContent = '';
    if (dlg._syncFields) dlg._syncFields();
    modCallback = (msg) => {
      if (statusEl) statusEl.textContent = msg;
      if (refreshFn) refreshFn();
    };
    dlg.showModal();
  }

  // --- 2. Live-Studio ---
  const root = document.querySelector('[data-live-studio]');
  if (!root) return;
  window.addEventListener('beforeunload',event=>{
    event.preventDefault();
    event.returnValue='';
  });
  for(const form of root.querySelectorAll('.live-settings form[action]')){
    const path=new URL(form.action).pathname;
    if(path!==apiPrefix+'/studio/live' && path!==apiPrefix+'/studio/live/visibility' && path!==apiPrefix+'/studio/live/player-domains')continue;
    const message=document.createElement('p');message.setAttribute('role','status');form.after(message);
    form.addEventListener('submit',async event=>{
      event.preventDefault();
      if(form.dataset.saving)return;
      form.dataset.saving='1';message.textContent='Wird gespeichert …';
      try{
        const data=new FormData(form);
        if(event.submitter?.name)data.set(event.submitter.name,event.submitter.value);
        const res=await fetch(form.action,{method:'POST',body:data,headers:{Accept:'application/json'}});
        const result=await res.json();
        if(!res.ok)throw Error(result.detail||'Speichern fehlgeschlagen.');
        if(typeof result.visible==='boolean'){
          const pill=root.querySelector('[data-visibility-pill]');
          pill.textContent=result.visible?'● Freigegeben':'● Nicht öffentlich';
          pill.className='live-status-pill '+(result.visible?'is-live':'is-private');
        }
        message.textContent='Gespeichert.';
      }catch(err){message.textContent='Nicht gespeichert: '+err.message}
      finally{delete form.dataset.saving}
    });
  }
  const coLink = root.querySelector('[data-open-cohost]');
  const coPanel = root.querySelector('[data-cohost-panel]');
  if (coLink && coPanel) {
    const content = coPanel.querySelector('[data-co-content]');
    const status = coPanel.querySelector('[data-co-status]');
    const refresh = coPanel.querySelector('[data-co-refresh]');
    let busy = false;
    async function load(url = coLink.href, body = null) {
      if (busy) return;
      busy = true;
      refresh.disabled = true;
      content.inert = true;
      status.textContent = body ? 'Wird gespeichert …' : 'Wird geladen …';
      try {
        const response = await fetch(url, {method: body ? 'POST' : 'GET', body,
          headers: {'X-SAL-CoHost':'panel'}, credentials:'same-origin', cache:'no-store'});
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.html) throw new Error(typeof data.detail === 'string' ? data.detail : 'Verwaltung konnte nicht geladen werden.');
        content.innerHTML = data.html;
        const field = content.querySelector('[data-co-link]');
        if (field) {
          field.value = response.url;
          const copy = document.createElement('button');
          copy.type = 'button'; copy.textContent = 'Einladungslink kopieren';
          copy.onclick = async () => {
            try { await navigator.clipboard.writeText(field.value); status.textContent = 'Link kopiert.'; }
            catch { field.select(); status.textContent = 'Link zum Kopieren markiert.'; }
          };
          field.after(copy);
        }
        status.textContent = body ? 'Änderung gespeichert.' : '';
      } catch (error) {status.textContent = error.message;}
      finally {busy = false; refresh.disabled = false; content.inert = false;}
    }
    coLink.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault(); coPanel.showModal(); load();
    });
    content.addEventListener('submit', event => {
      event.preventDefault();
      const data = new FormData(event.target);
      const button = event.submitter;
      if (button?.name) data.set(button.name, button.value);
      if (data.get('action') === 'end' && !confirm('Diese Co-Streaming-Verbindung oder Einladung wirklich beenden?')) return;
      load(event.target.action, data);
    });
    refresh.onclick = () => load();
    coPanel.querySelector('[data-co-close]').onclick = () => coPanel.close();
  }
  const channelId = root.dataset.channelId;
  const channelHandle = (root.dataset.channelHandle || '').trim();
  const channelTitle = root.dataset.channelTitle || 'Host';

  // Studio Chat-Overlay (synchronisiert an alle Zuschauer, Gäste & Restream-Canvas) + Vollbild + Mobile Drawer
  const studioOverlay = root.querySelector('[data-studio-chat-overlay]');
  const studioOverlayBtn = root.querySelector('[data-studio-overlay-toggle]');
  let hostChatOverlayEnabled = root.dataset.chatOverlayEnabled !== '0';

  function syncStudioOverlayVisuals() {
    const cv = root.querySelector('[data-live-canvas]');
    const canvasActive = Boolean(cv && !cv.hidden);
    // Wenn das Canvas sichtbar ist, zeichnet es den Chat direkt ins Videobild (für Host, Gäste, Zuschauer & Restream) -> kein doppeltes HTML-Overlay!
    if (studioOverlay) {
      studioOverlay.hidden = canvasActive ? true : !hostChatOverlayEnabled;
      if (!studioOverlay.hidden) pinScrollBottom(studioOverlayList);
    }
    if (studioOverlayBtn) {
      studioOverlayBtn.setAttribute('aria-pressed', String(hostChatOverlayEnabled));
      studioOverlayBtn.textContent = hostChatOverlayEnabled ? '💬 Chat im Stream: An' : '💬 Chat im Stream: Aus';
    }
  }

  function pushHostChatOverlayState(enabled, burnedIn = -1) {
    const fd = new FormData();
    fd.set('enabled', enabled ? '1' : '0');
    fd.set('burned_in', String(burnedIn));
    fetch(apiPrefix + '/studio/live/chat-overlay', { method: 'POST', credentials: 'same-origin', body: fd, keepalive: true }).catch(() => {});
  }

  if (studioOverlayBtn) {
    studioOverlayBtn.addEventListener('click', () => {
      hostChatOverlayEnabled = !hostChatOverlayEnabled;
      syncStudioOverlayVisuals();
      const cv = root.querySelector('[data-live-canvas]');
      const burned = (peer && cv && !cv.hidden) ? (hostChatOverlayEnabled ? 1 : 0) : -1;
      pushHostChatOverlayState(hostChatOverlayEnabled, burned);
      if (cv && !cv.hidden) drawComposite();
    });
  }
  syncStudioOverlayVisuals();

  // Mobile: Einklappbare Bereiche standardmäßig zugeklappt, damit auf dem Handy alles kompakt bleibt
  if (window.innerWidth <= 768) {
    root.querySelectorAll('[data-mobile-collapse]').forEach(d => { d.open = false; });
  }

  // Mobile Chat-Seitenleiste direkt über dem Video öffnen/schließen
  function clearUnreadCounters() {
    studioUnreadCount = 0;
    if (chatUnreadBadge) { chatUnreadBadge.textContent = '0'; chatUnreadBadge.hidden = true; }
    if (chatUnreadDrawerBadge) { chatUnreadDrawerBadge.textContent = '0'; chatUnreadDrawerBadge.hidden = true; }
  }
  function setChatDrawerOpen(open) {
    root.classList.toggle('chat-drawer-open', Boolean(open));
    if (open) {
      clearUnreadCounters();
      pinScrollBottom(root.querySelector('.live-chat [data-live-chat-list]'));
    }
  }
  root.querySelectorAll('[data-mobile-chat-drawer-toggle]').forEach(btn => {
    btn.addEventListener('click', () => setChatDrawerOpen(!root.classList.contains('chat-drawer-open')));
  });
  root.querySelector('[data-mobile-chat-close]')?.addEventListener('click', () => setChatDrawerOpen(false));
  root.querySelector('[data-mobile-chat-backdrop]')?.addEventListener('click', () => setChatDrawerOpen(false));

  // Mobiles 3-Punkte-Menü (⋮) für sekundäre Studio-Aktionen
  const moreToggle = root.querySelector('[data-mobile-more-toggle]');
  const moreMenu = root.querySelector('[data-mobile-more-menu]');
  if (moreToggle && moreMenu) {
    moreToggle.addEventListener('click', ev => {
      ev.stopPropagation();
      const willOpen = moreMenu.hidden;
      moreMenu.hidden = !willOpen;
      moreToggle.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });
    moreMenu.addEventListener('click', ev => {
      if (ev.target && ev.target.closest('button, a')) {
        moreMenu.hidden = true;
        moreToggle.setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('click', ev => {
      if (!moreMenu.hidden && !moreMenu.contains(ev.target) && ev.target !== moreToggle) {
        moreMenu.hidden = true;
        moreToggle.setAttribute('aria-expanded', 'false');
      }
    });
  }

  const previewWrap = root.querySelector('[data-live-preview-wrap]');
  root.querySelector('[data-preview-fullscreen]')?.addEventListener('click', () => toggleFullscreen(previewWrap));

  // Detail-Tabs (inkl. mobiler Chat-Tab; Webcam-Leiste bleibt direkt unter dem Video!)
  const tabBar = root.querySelector('[data-detail-tabs]');
  let activeDetailTab = 'stream';
  if (tabBar) {
    const groups = {
      stream: [root.querySelector('[data-encoder-accordion]'), root.querySelector('[data-share-accordion]')],
      settings: [root.querySelector('.live-settings')],
      restream: [root.querySelector('[data-restream]')],
      chat_sources: [root.querySelector('[data-chat-sources]')],
      guests: [root.querySelector('[data-guests]')]
    };
    const panels = {};
    Object.entries(groups).forEach(([name, nodes]) => {
      const panel = document.createElement('div'); panel.dataset.detailPanel = name;
      panel.hidden = name !== 'stream'; panel.style.cssText = 'display:grid;gap:12px;min-width:0';
      tabBar.after(panel); nodes.filter(Boolean).forEach(node => panel.append(node)); panels[name] = panel;
    });
    function selectTab(name) {
      activeDetailTab = name;
      root.dataset.mobileTab = name;
      if (name === 'chat') clearUnreadCounters();
      Object.entries(panels).forEach(([key, panel]) => { panel.hidden = key !== name; });
      tabBar.querySelectorAll('[data-detail-tab]').forEach(button => button.setAttribute('aria-selected', String(button.dataset.detailTab === name)));
    }
    root.querySelector('[data-quick-open-guests]')?.addEventListener('click', () => {
      setChatDrawerOpen(false);
      selectTab('guests');
      tabBar.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    tabBar.querySelectorAll('[data-detail-tab]').forEach(button => button.addEventListener('click', () => selectTab(button.dataset.detailTab)));
    root.querySelectorAll('[data-mode]').forEach(button => button.addEventListener('click', () => {
      if (activeDetailTab !== 'chat' || window.innerWidth > 768) selectTab('stream');
    }));
  }

  // --- 2b. Externe Live-Chats (mehrere YouTube- & Facebook-Chats + 1-Klick Browser-Bridge) ---
  const chatSourcesCard = root.querySelector('[data-chat-sources]');
  if (chatSourcesCard) {
    chatSourcesCard.innerHTML = `
      <h2>🌐 Externe Chats (mehrere YouTube- &amp; Facebook-Chats)</h2>
      <p class="live-note" style="margin-bottom:12px">Füge <b>beliebig viele YouTube- und Facebook-Livestreams</b> gleichzeitig hinzu – alle Nachrichten erscheinen gebündelt mit Plattform-Icon im SAL-Chat und im Video-Overlay.</p>
      <div data-chat-sources-list style="display:grid;gap:10px;margin-bottom:14px">
        <p class="live-note">Chat-Quellen werden geladen …</p>
      </div>
      <form data-chat-source-add-form class="chat-bridge-box" style="display:grid;gap:10px;margin-bottom:14px">
        <strong>＋ Neuen YouTube- oder Facebook-Chat hinzufügen</strong>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px">
          <label style="margin:0">Plattform
            <select name="platform" data-src-add-plat>
              <option value="youtube">▶ YouTube Live</option>
              <option value="facebook">📘 Facebook Live</option>
            </select>
          </label>
          <label style="margin:0">Bezeichnung (optional)
            <input name="label" data-src-add-label maxlength="80" placeholder="z. B. Hauptkanal, Zweit-Seite, Gruppe …">
          </label>
        </div>
        <label style="margin:0">Live-Link oder Video-ID <span class="live-note" data-src-add-hint></span>
          <input name="source_url" data-src-add-url placeholder="https://www.youtube.com/watch?v=... oder https://www.facebook.com/... / fb.watch/...">
        </label>
        <label style="margin:0" data-src-add-tok-wrap hidden>Facebook Page-/User-Access-Token (optional – für direkte Graph API; ohne Token einfach die 1-Klick Browser-Bridge unten nutzen)
          <input name="access_token" type="password" autocomplete="off" data-src-add-tok placeholder="Optional – nur für Meta Graph API nötig">
        </label>
        <div class="live-field-actions">
          <button type="submit" class="is-primary">＋ Chat-Quelle hinzufügen &amp; verbinden</button>
          <span class="live-note" data-src-save-status role="status"></span>
        </div>
      </form>
      <div class="chat-bridge-box">
        <strong>🧲 1-Klick Browser-Bridge (funktioniert für ALLE Facebook-Profile, Seiten, Gruppen &amp; YouTube-Tabs ohne Meta-API-Token!)</strong>
        <p class="live-note">Ziehe diesen Button in deine <b>Lesezeichenleiste</b>. Öffne danach einen oder <b>mehrere Facebook- / YouTube-Livestreams in eigenen Tabs</b> und klicke in jedem Tab einmal auf das Lesezeichen – alle Live-Kommentare landen sofort sicher über HTTPS im SAL-Chat!</p>
        <div class="live-field-actions">
          <a class="chat-bookmarklet-btn" href="#" data-src-bookmarklet>🧲 SAL Chat-Bridge</a>
          <button type="button" data-src-copy-script>Skript kopieren (F12-Konsole)</button>
          <button type="button" data-src-copy-url>HTTPS-Webhook kopieren</button>
          <button type="button" data-src-rotate-token>Token erneuern</button>
        </div>
        <p class="live-note" data-src-bridge-status role="status"></p>
      </div>`;

    const listEl = chatSourcesCard.querySelector('[data-chat-sources-list]');
    const addForm = chatSourcesCard.querySelector('[data-chat-source-add-form]');
    const addPlat = chatSourcesCard.querySelector('[data-src-add-plat]');
    const addLabel = chatSourcesCard.querySelector('[data-src-add-label]');
    const addUrl = chatSourcesCard.querySelector('[data-src-add-url]');
    const addHint = chatSourcesCard.querySelector('[data-src-add-hint]');
    const addTokWrap = chatSourcesCard.querySelector('[data-src-add-tok-wrap]');
    const addTok = chatSourcesCard.querySelector('[data-src-add-tok]');
    const saveStatus = chatSourcesCard.querySelector('[data-src-save-status]');
    const bmLink = chatSourcesCard.querySelector('[data-src-bookmarklet]');
    const bridgeStatus = chatSourcesCard.querySelector('[data-src-bridge-status]');
    let latestBridge = { bridge_url: '', bridge_script: '', bookmarklet: '', youtube_connected_title: '' };

    function updateAddFormHints() {
      const isFb = addPlat?.value === 'facebook';
      if (addTokWrap) addTokWrap.hidden = !isFb;
      if (addUrl) {
        addUrl.placeholder = isFb
          ? 'https://www.facebook.com/.../videos/... oder https://fb.watch/... oder Video-ID'
          : 'https://www.youtube.com/watch?v=... (leer lassen = verbundener YouTube-Kanal)';
      }
      if (addHint) {
        addHint.textContent = !isFb && latestBridge.youtube_connected_title
          ? '(Verbunden: ' + latestBridge.youtube_connected_title + ')'
          : (isFb ? '(Facebook-Kurzlinks & Live-URLs werden automatisch erkannt)' : '');
      }
    }
    addPlat?.addEventListener('change', updateAddFormHints);

    function renderSourceItems(items) {
      if (!listEl) return;
      listEl.replaceChildren();
      if (!items || !items.length) {
        const empty = document.createElement('p');
        empty.className = 'live-note';
        empty.style.margin = '0';
        empty.textContent = 'Noch keine externen Chat-Quellen angelegt. Füge unten beliebig viele YouTube- und Facebook-Livestreams hinzu.';
        listEl.append(empty);
        return;
      }
      items.forEach(it => {
        const row = document.createElement('div');
        row.className = 'chat-bridge-box';
        row.style.cssText = 'display:grid;gap:6px;padding:10px 12px';

        const top = document.createElement('div');
        top.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap';

        const titleWrap = document.createElement('div');
        titleWrap.style.cssText = 'display:flex;align-items:center;gap:8px;flex-wrap:wrap';
        const pill = document.createElement('span');
        pill.style.cssText = 'padding:2px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#fff;background:' + (it.platform === 'facebook' ? '#1877f2' : '#ff0000');
        pill.textContent = it.platform === 'facebook' ? '📘 Facebook' : '▶ YouTube';
        const nameEl = document.createElement('strong');
        nameEl.textContent = it.label || (it.platform === 'facebook' ? 'Facebook Live' : 'YouTube Live');
        titleWrap.append(pill, nameEl);
        if (it.video_id) {
          const idTag = document.createElement('code');
          idTag.style.cssText = 'font-size:11px;opacity:.85;background:rgba(255,255,255,.08);padding:2px 6px;border-radius:6px';
          idTag.textContent = it.video_id;
          titleWrap.append(idTag);
        }
        if (it.platform === 'facebook' && it.has_token) {
          const tkTag = document.createElement('span');
          tkTag.style.cssText = 'font-size:11px;color:#86efac;font-weight:700';
          tkTag.textContent = '🔑 API-Token';
          titleWrap.append(tkTag);
        }

        const acts = document.createElement('div');
        acts.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap';
        if (it.source_url && /^https?:\/\//i.test(it.source_url)) {
          const openA = document.createElement('a');
          openA.href = it.source_url;
          openA.target = '_blank';
          openA.rel = 'noopener noreferrer';
          openA.className = 'button';
          openA.style.cssText = 'padding:4px 9px;font-size:12px';
          openA.textContent = '↗ Tab öffnen';
          acts.append(openA);
        }
        const toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.style.cssText = 'padding:4px 9px;font-size:12px';
        toggleBtn.textContent = it.enabled ? '⏸ Pausieren' : '▶ Aktivieren';
        toggleBtn.addEventListener('click', async () => {
          toggleBtn.disabled = true;
          try {
            const r = await fetch(apiPrefix + '/studio/live/chat-sources/items/' + it.id + '/toggle', { method: 'POST', credentials: 'same-origin' });
            if (r.ok) applySourcesData(await r.json());
          } finally { toggleBtn.disabled = false; }
        });
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'is-danger';
        delBtn.style.cssText = 'padding:4px 9px;font-size:12px';
        delBtn.textContent = '🗑 Entfernen';
        delBtn.addEventListener('click', async () => {
          delBtn.disabled = true;
          try {
            const r = await fetch(apiPrefix + '/studio/live/chat-sources/items/' + it.id + '/delete', { method: 'POST', credentials: 'same-origin' });
            if (r.ok) applySourcesData(await r.json());
          } finally { delBtn.disabled = false; }
        });
        acts.append(toggleBtn, delBtn);
        top.append(titleWrap, acts);

        const st = document.createElement('p');
        st.className = 'live-note';
        st.style.margin = '0';
        st.textContent = 'Status: ' + (it.status || (it.enabled ? 'Aktiv' : 'Pausiert'));

        row.append(top, st);
        listEl.append(row);
      });
    }

    function applySourcesData(d) {
      if (!d) return;
      latestBridge = d;
      renderSourceItems(d.items || []);
      updateAddFormHints();
      if (bmLink && d.bookmarklet) bmLink.setAttribute('href', d.bookmarklet);
    }

    async function loadSources() {
      try {
        const r = await fetch(apiPrefix + '/studio/live/chat-sources', { credentials: 'same-origin' });
        if (r.ok) applySourcesData(await r.json());
      } catch (_) {}
    }
    loadSources();
    setInterval(loadSources, 10000);

    addForm?.addEventListener('submit', async ev => {
      ev.preventDefault();
      if (saveStatus) saveStatus.textContent = 'Wird hinzugefügt …';
      try {
        const fd = new FormData();
        fd.set('platform', addPlat?.value || 'youtube');
        fd.set('label', (addLabel?.value || '').trim());
        fd.set('source_url', (addUrl?.value || '').trim());
        if (addTok?.value.trim()) fd.set('access_token', addTok.value.trim());
        const r = await fetch(apiPrefix + '/studio/live/chat-sources/items', { method: 'POST', credentials: 'same-origin', body: fd });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || 'Hinzufügen fehlgeschlagen.');
        if (addLabel) addLabel.value = '';
        if (addUrl) addUrl.value = '';
        if (addTok) addTok.value = '';
        applySourcesData(data);
        if (saveStatus) saveStatus.textContent = 'Chat-Quelle hinzugefügt!';
      } catch (err) {
        if (saveStatus) saveStatus.textContent = err.message || 'Fehler beim Hinzufügen.';
      }
    });

    bmLink?.addEventListener('click', ev => {
      ev.preventDefault();
      if (bridgeStatus) bridgeStatus.textContent = 'Ziehe diesen Button per Drag & Drop in deine Lesezeichenleiste und klicke ihn in jedem offenen Facebook-/YouTube-Livestream-Tab an.';
    });
    chatSourcesCard.querySelector('[data-src-copy-script]')?.addEventListener('click', async () => {
      if (!latestBridge.bridge_script) return;
      try { await navigator.clipboard.writeText(latestBridge.bridge_script); if (bridgeStatus) bridgeStatus.textContent = 'Bridge-Skript kopiert! Im Facebook-/YouTube-Tab in der Browser-Konsole (F12) einfügen & Enter drücken.'; }
      catch (_) { if (bridgeStatus) bridgeStatus.textContent = 'Kopieren fehlgeschlagen.'; }
    });
    chatSourcesCard.querySelector('[data-src-copy-url]')?.addEventListener('click', async () => {
      if (!latestBridge.bridge_url) return;
      try { await navigator.clipboard.writeText(latestBridge.bridge_url); if (bridgeStatus) bridgeStatus.textContent = 'HTTPS-Webhook-URL kopiert: ' + latestBridge.bridge_url; }
      catch (_) { if (bridgeStatus) bridgeStatus.textContent = 'Kopieren fehlgeschlagen.'; }
    });
    chatSourcesCard.querySelector('[data-src-rotate-token]')?.addEventListener('click', async () => {
      try {
        const r = await fetch(apiPrefix + '/studio/live/chat-sources/rotate-token', { method: 'POST', credentials: 'same-origin' });
        if (r.ok) {
          applySourcesData(await r.json());
          if (bridgeStatus) bridgeStatus.textContent = 'Neuer Bridge-Token erzeugt – Lesezeichen bitte neu speichern.';
        }
      } catch (_) {}
    });
  }

  // --- 3. Gäste-Tab (Multi-Gast Einladungslink für bis zu 20 Personen + direkte Integration) ---
  const guestsCard = root.querySelector('[data-guests]');
  if (guestsCard) {
    guestsCard.innerHTML = `<h2>Gäste im Live-Stream (bis zu 20 Personen)</h2><p>Du kannst beliebig viele Zuschauer <strong>direkt im Live-Chat mit „🎙 Ins Live einladen“</strong> holen (auch Gäste ohne Account) – oder hier <strong>einen gemeinsamen Multi-Gast-Link</strong> erstellen, den bis zu <b>20 Personen gleichzeitig</b> öffnen können. Alle verbundenen Gäste erscheinen automatisch in deiner Kamera-Ansicht und können oben über <b>Grid / Host groß / Teilnehmer groß</b> arrangiert werden.</p><div class="live-toolbar"><button type="button" class="is-primary" data-guest-create>Multi-Gast-Link erstellen / erneuern</button> <button type="button" class="is-danger" data-guest-close>Gäste-Raum schließen</button></div><p class="live-note" data-guest-status role="status"></p><div data-guest-room hidden><label>Multi-Gast-Einladungslink (für bis zu 20 Gäste gleichzeitig)<input readonly data-guest-invite></label><div class="live-field-actions" style="margin-bottom:10px"><button type="button" data-guest-copy="invite">Einladungslink kopieren</button></div><label>OBS-Browserquelle (optional)<input readonly data-guest-obs></label><div class="live-field-actions"><button type="button" data-guest-copy="obs">OBS-Link kopieren</button></div></div><div data-own-channels-invite style="margin-top:14px;padding-top:14px;border-top:1px solid #2b354a" hidden><h3 style="margin:0 0 6px;font-size:15px">📱 Eigenen anderen Kanal als Gast einladen</h3><p class="live-note" style="margin:0 0 10px">Wenn du z. B. am Handy mit demselben Account, aber einem anderen Kanal angemeldet bist, kannst du ihn hier direkt einladen – oder dort auf der Live-Seite direkt auf „Als Gast beitreten“ tippen.</p><div data-own-channels-list style="display:grid;gap:8px"></div></div><div data-live-mod-panel style="margin-top:14px;padding-top:14px;border-top:1px solid #2b354a"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px"><h3 style="margin:0;font-size:15px">🛡️ Chat- &amp; Stream-Moderation (Aktive Sperren &amp; Banns)</h3><div style="display:flex;gap:6px;flex-wrap:wrap"><a class="button" href="${apiPrefix}/studio?tab=moderators" style="padding:5px 10px;font-size:12px">👥 Moderatoren verwalten</a><button type="button" data-mod-refresh style="padding:5px 10px;font-size:12px">↻ Aktualisieren</button></div></div><p class="live-note" style="margin:0 0 10px">Nutze im Live-Chat den Button <b>„🛡️ Mod“</b> neben einer Nachricht, um Benutzer oder Gäste zu sperren/bannen, Nachrichten zu löschen oder Benutzer direkt <b>zum Moderator zu ernennen</b>.</p><div data-live-mod-list style="display:grid;gap:8px"></div></div>`;
    const gStatus = guestsCard.querySelector('[data-guest-status]');
    const gRoom = guestsCard.querySelector('[data-guest-room]');
    const domainForm = document.createElement('form');
    domainForm.innerHTML = '<label>Eigene Domain für Gäste-Einladungen<input name="domain" placeholder="empathic-room.de" maxlength="261"></label><button type="submit">Gast-Domain speichern</button>';
    guestsCard.insertBefore(domainForm, guestsCard.querySelector('.live-toolbar'));
    const domainInput = domainForm.elements.domain;
    let originalInvite = null;
    function showGuestInvite(domain) {
      if (!originalInvite) return;
      const link = new URL(originalInvite);
      if (domain) {
        link.protocol = 'https:';
        link.host = domain;
        link.port = '';
      }
      guestsCard.querySelector('[data-guest-invite]').value = link.href;
    }
    fetch(apiPrefix + '/studio/live/guest-domain').then(response => {
      if (!response.ok) throw Error();
      return response.json();
    }).then(data => { if (!domainInput.matches(':focus') && !domainInput.value) domainInput.value = data.domain; })
      .catch(() => { gStatus.textContent = 'Gast-Domain konnte nicht geladen werden.'; });
    domainForm.addEventListener('submit', async event => {
      event.preventDefault();
      try {
        const response = await fetch(apiPrefix + '/studio/live/guest-domain', {method: 'POST', body: new FormData(domainForm)});
        const data = await response.json();
        if (!response.ok) throw Error(data.detail || 'Speichern fehlgeschlagen.');
        domainInput.value = data.domain;
        showGuestInvite(data.domain);
        gStatus.textContent = 'Gast-Domain gespeichert.';
      } catch (error) { gStatus.textContent = error.message; }
    });
    const ownBox = guestsCard.querySelector('[data-own-channels-invite]');
    const ownList = guestsCard.querySelector('[data-own-channels-list]');
    const modList = guestsCard.querySelector('[data-live-mod-list]');
    async function loadLiveModList() {
      if (!modList) return;
      try {
        const res = await fetch(apiPrefix + '/studio/live/moderation/' + channelId, { credentials: 'same-origin' });
        if (!res.ok) return;
        const d = await res.json();
        const entries = d.entries || [];
        modList.replaceChildren();
        if (!entries.length) {
          const empty = document.createElement('p');
          empty.className = 'live-note';
          empty.style.margin = '0';
          empty.textContent = 'Aktuell sind keine Benutzer oder Gäste gesperrt oder gebannt.';
          modList.append(empty);
          return;
        }
        for (const item of entries) {
          const row = document.createElement('div');
          row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:9px 12px;border-radius:10px;background:#0d1320;border:1px solid #263147';
          const info = document.createElement('div');
          info.style.cssText = 'display:grid;gap:2px;min-width:0';
          const top = document.createElement('strong');
          top.textContent = (item.action === 'stream_ban' ? '⛔ Stream-Bann: ' : '🔇 Chat-Sperre: ') + item.target_name + (item.is_guest ? ' (Gast)' : '');
          const sub = document.createElement('small');
          sub.style.color = '#94a3b8';
          sub.textContent = 'Dauer: ' + item.remaining + (item.reason ? (' · Grund: ' + item.reason) : '');
          info.append(top, sub);
          const revBtn = document.createElement('button');
          revBtn.type = 'button';
          revBtn.style.cssText = 'padding:6px 11px;font-size:12px;background:#047857;color:#fff';
          revBtn.textContent = '✓ Aufheben';
          revBtn.addEventListener('click', async () => {
            revBtn.disabled = true;
            try {
              const r = await fetch(apiPrefix + '/studio/live/moderation/' + item.id + '/revoke', { method: 'POST', credentials: 'same-origin' });
              if (r.ok) {
                gStatus.textContent = 'Sperre für ' + item.target_name + ' wurde aufgehoben.';
                loadLiveModList();
              }
            } finally { revBtn.disabled = false; }
          });
          row.append(info, revBtn);
          modList.append(row);
        }
      } catch (_) {}
    }
    guestsCard.querySelector('[data-mod-refresh]')?.addEventListener('click', loadLiveModList);
    document.addEventListener('sal:live-mod-updated', loadLiveModList);
    loadLiveModList();
    (async () => {
      try {
        const res = await fetch(apiPrefix + '/api/channels', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        if (!res.ok) return;
        const chData = await res.json();
        const others = (chData.channels || []).filter(c => String(c.id) !== String(channelId));
        if (!others.length) return;
        ownBox.hidden = false;
        ownList.replaceChildren();
        for (const ch of others) {
          const row = document.createElement('div');
          row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:9px 12px;border-radius:10px;background:#0d1320;border:1px solid #263147';
          const info = document.createElement('div');
          info.style.cssText = 'display:flex;align-items:center;gap:8px;min-width:0';
          const titleEl = document.createElement('strong');
          titleEl.textContent = (ch.is_profile_channel ? '👤 ' : '📺 ') + ch.title;
          const handleEl = document.createElement('small');
          handleEl.style.color = '#94a3b8';
          handleEl.textContent = '@' + ch.name;
          info.append(titleEl, handleEl);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'is-primary';
          btn.style.cssText = 'padding:6px 12px;font-size:12.5px';
          btn.textContent = '🎙 Als Gast einladen';
          btn.addEventListener('click', async () => {
            btn.disabled = true;
            btn.textContent = 'Sende …';
            try {
              const r = await fetch(apiPrefix + '/studio/live/guests/invite-channel/' + ch.id, { method: 'POST', credentials: 'same-origin' });
              const d = await r.json().catch(() => ({}));
              if (!r.ok) throw Error(d.detail || 'Einladung fehlgeschlagen.');
              gStatus.textContent = 'Einladung an deinen Kanal ' + ch.title + ' gesendet! Öffne den Stream am Handy mit diesem Kanal, um direkt beizutreten.';
              btn.textContent = '✓ Eingeladen';
            } catch (err) {
              gStatus.textContent = err.message;
              btn.textContent = 'Erneut einladen';
            } finally {
              btn.disabled = false;
            }
          });
          row.append(info, btn);
          ownList.append(row);
        }
      } catch (_) {}
    })();
    guestsCard.querySelector('[data-guest-create]').addEventListener('click', async () => {
      try {
        const response = await fetch(apiPrefix + '/studio/live/guests', { method: 'POST', credentials: 'same-origin' });
        if (!response.ok) throw Error('Gäste-Raum konnte nicht erstellt werden.');
        const data = await response.json();
        const invitePath = data.invite.startsWith('/SALVideos/') && !apiPrefix ? data.invite.slice('/SALVideos'.length) : data.invite;
        originalInvite = new URL(invitePath, location.origin).href;
        showGuestInvite(data.guest_domain);
        guestsCard.querySelector('[data-guest-obs]').value = data.obs;
        gRoom.hidden = false;
        gStatus.textContent = 'Multi-Gast-Link aktiv (6 Stunden gültig, bis zu ' + (data.max_guests || 20) + ' gleichzeitige Gäste). Bereits gesendete Chat-Einladungen bleiben gültig!';
      } catch (error) { gStatus.textContent = error.message; }
    });
    guestsCard.querySelector('[data-guest-close]').addEventListener('click', async () => {
      try {
        const response = await fetch(apiPrefix + '/studio/live/guests/close', { method: 'POST', credentials: 'same-origin' });
        if (!response.ok) throw Error();
        gRoom.hidden = true;
        gStatus.textContent = 'Gäste-Raum geschlossen. Neue Einladungen sind ungültig.';
      } catch (_) { gStatus.textContent = 'Raum konnte nicht geschlossen werden.'; }
    });
    guestsCard.querySelectorAll('[data-guest-copy]').forEach(button => button.addEventListener('click', async () => {
      const input = guestsCard.querySelector(button.dataset.guestCopy === 'invite' ? '[data-guest-invite]' : '[data-guest-obs]');
      try { await navigator.clipboard.writeText(input.value); gStatus.textContent = 'Link kopiert.'; }
      catch (_) { input.focus(); input.select(); gStatus.textContent = 'Bitte markierten Link kopieren.'; }
    }));
  }

  // --- 4. Restream (1-Klick YouTube-Connect + Facebook/YouTube/Twitch RTMP) ---
  const restream = root.querySelector('[data-restream]');
  if (restream) {
    const api = apiPrefix + '/studio/live/restream';
    const list = restream.querySelector('[data-restream-list]');
    const rState = restream.querySelector('[data-restream-status]');
    const ytBox = restream.querySelector('[data-yt-restream]');
    const targetForm = restream.querySelector('[data-restream-form]');
    const radioForm = document.createElement('form');
    radioForm.innerHTML = `<h3>Webradio · nur Audio</h3>
      <input type="hidden" name="kind" value="radio">
      <label>Name<input name="name" maxlength="100" required></label>
      <label>Icecast-/AzuraCast-Quelladresse mit Mountpoint
        <input type="url" name="address" placeholder="https://radio.example.org:8000/live" required>
      </label>
      <label>Quellbenutzer<input name="radio_user" maxlength="80" value="source" required></label>
      <label>Quellpasswort<input name="radio_password" type="password" maxlength="200" autocomplete="new-password" required></label>
      <button class="is-primary">Audio-Ziel hinzufügen</button>`;
    restream.append(radioForm);
    const nameField = targetForm.querySelector('[name=name]');
    const addressField = targetForm.querySelector('[name=address]');
    addressField.parentElement.firstChild.textContent = 'RTMP-/RTMPS-Server oder vollständige Zieladresse';
    addressField.placeholder = 'rtmps://a.rtmps.youtube.com/live2/ oder rtmps://live-api-s.facebook.com:443/rtmp/';
    const keyLabel = document.createElement('label');
    keyLabel.textContent = 'Streamschlüssel (optional, wenn bereits in der Adresse enthalten)';
    const targetKey = document.createElement('input');
    targetKey.type = 'password'; targetKey.name = 'stream_key'; targetKey.maxLength = 1000; targetKey.autocomplete = 'off'; targetKey.placeholder = 'Streamschlüssel hier einfügen';
    keyLabel.append(targetKey);
    addressField.parentElement.after(keyLabel);

    const presets = {
      youtube: { name: 'YouTube Live', address: 'rtmps://a.rtmps.youtube.com/live2/' },
      facebook: { name: 'Facebook Live', address: 'rtmps://live-api-s.facebook.com:443/rtmp/' },
      twitch: { name: 'Twitch Live', address: 'rtmps://live.twitch.tv/app/' }
    };
    restream.querySelectorAll('[data-rtmp-preset]').forEach(btn => btn.addEventListener('click', () => {
      const p = presets[btn.dataset.rtmpPreset];
      if (!p) return;
      nameField.value = p.name;
      addressField.type = 'text';
      addressField.value = p.address;
      targetKey.focus();
      rState.textContent = p.name + ' Server vorausgefüllt – bitte nur noch den Streamschlüssel einfügen.';
    }));

    async function loadYoutubeStatus() {
      if (!ytBox) return;
      try {
        const res = await fetch(apiPrefix + '/studio/live/youtube-status', { credentials: 'same-origin' });
        if (!res.ok) throw Error();
        const data = await res.json();
        const connectHref = data.connect_url.startsWith('/SALVideos/') && !apiPrefix ? data.connect_url.slice('/SALVideos'.length) : data.connect_url;
        ytBox.replaceChildren();
        const heading = document.createElement('strong');
        heading.textContent = '🔴 1-Klick YouTube-Restream';
        ytBox.append(heading);
        if (data.connected) {
          const info = document.createElement('p');
          info.style.margin = '0';
          info.innerHTML = 'Verknüpfter YouTube-Kanal: <strong>' + (data.youtube_title || 'YouTube').replace(/</g, '&lt;') + '</strong>';
          const row = document.createElement('div');
          row.className = 'live-toolbar';
          const sel = document.createElement('select');
          sel.style.cssText = 'width:auto;padding:8px 10px';
          [['public', 'Öffentlich'], ['unlisted', 'Nicht gelistet'], ['private', 'Privat']].forEach(([val, lbl]) => {
            const opt = document.createElement('option'); opt.value = val; opt.textContent = lbl; if (val === 'unlisted') opt.selected = true; sel.append(opt);
          });
          const btnAuto = document.createElement('button');
          btnAuto.type = 'button';
          btnAuto.className = 'yt-btn';
          btnAuto.textContent = '📡 YouTube-Livestream automatisch verbinden';
          const reconnect = document.createElement('a');
          reconnect.href = connectHref;
          reconnect.textContent = 'Kanal neu verknüpfen';
          reconnect.style.fontSize = '13px';
          btnAuto.addEventListener('click', async () => {
            btnAuto.disabled = true;
            btnAuto.textContent = 'Verbinde mit YouTube …';
            try {
              const fd = new FormData();
              fd.set('privacy', sel.value);
              const r = await fetch(apiPrefix + '/studio/live/youtube-auto-restream', { method: 'POST', credentials: 'same-origin', body: fd });
              const d = await r.json().catch(() => ({}));
              if (!r.ok) throw Error(d.detail || 'Automatische YouTube-Verbindung fehlgeschlagen.');
              rState.textContent = 'YouTube-Restream „' + (d.name || 'YouTube') + '“ wurde angelegt! Jetzt unten einfach per Haken einschalten.';
              await refreshTargets();
            } catch (err) {
              rState.textContent = err.message;
            } finally {
              btnAuto.disabled = false;
              btnAuto.textContent = '📡 YouTube-Livestream automatisch verbinden';
            }
          });
          row.append(sel, btnAuto, reconnect);
          ytBox.append(info, row);
        } else if (data.oauth_configured) {
          const info = document.createElement('p');
          info.style.margin = '0';
          info.textContent = 'Verknüpfe deinen YouTube-Kanal mit einem Klick – dann wird dein YouTube-Livestream automatisch ohne manuellen Stream-Key eingerichtet.';
          const link = document.createElement('a');
          link.className = 'yt-btn';
          link.href = connectHref;
          link.textContent = '🔴 Mit YouTube-Kanal verknüpfen';
          ytBox.append(info, link);
        } else {
          const info = document.createElement('p');
          info.style.margin = '0';
          info.textContent = 'Für 1-Klick YouTube bitte im Admin CP → YouTube-Schnittstelle die Google Client-ID & Secret hinterlegen. Alternativ kannst du unten jederzeit den YouTube- oder Facebook-RTMP(S)-Link nutzen.';
          ytBox.append(info);
        }
      } catch (_) {
        ytBox.textContent = 'YouTube-Status konnte nicht geladen werden. Nutze alternativ das RTMP(S)-Formular unten.';
      }
    }

    async function refreshTargets() {
      try {
        const response = await fetch(api, { credentials: 'same-origin' });
        if (!response.ok) throw Error('Restream-Ziele sind derzeit nicht erreichbar.');
        const data = await response.json();
        list.replaceChildren();
        if (!data.targets.length) list.textContent = 'Noch keine Restream-Ziele eingerichtet.';
        data.targets.forEach(target => {
          const row = document.createElement('div');
          row.style.cssText = 'display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid #444;flex-wrap:wrap';
          const infoWrap = document.createElement('div');
          infoWrap.style.flex = '1';
          const label = document.createElement('label');
          label.style.cssText = 'display:flex;align-items:center;gap:8px;margin:0;cursor:pointer';
          const toggle = document.createElement('input');
          toggle.type = 'checkbox'; toggle.checked = target.enabled; toggle.style.width = 'auto';
          toggle.setAttribute('aria-label', target.name + ' aktivieren');
          const badge = target.status === 'running' ? '🟢 Aktiv' : (target.status === 'starting' ? '🟡 Startet …' : '⚪ ' + target.status);
          label.append(toggle, document.createTextNode(target.name + ' · ' + badge));
          infoWrap.append(label);
          if (target.last_log && target.status !== 'running') {
            const logEl = document.createElement('span');
            logEl.className = 'restream-log';
            logEl.textContent = target.last_log;
            infoWrap.append(logEl);
          }
          const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = 'Entfernen';
          async function command(value) {
            const fd = new FormData(); fd.set('command', value);
            const result = await fetch(api + '/' + encodeURIComponent(target.id), { method: 'POST', credentials: 'same-origin', body: fd });
            if (!result.ok) throw Error('Aktion konnte nicht ausgeführt werden.');
            await refreshTargets();
          }
          toggle.addEventListener('change', async () => {
            toggle.disabled = true;
            try { await command(toggle.checked ? 'start' : 'stop'); rState.textContent = ''; }
            catch (error) { toggle.checked = !toggle.checked; toggle.disabled = false; rState.textContent = error.message; }
          });
          remove.addEventListener('click', async () => {
            if (!confirm('Restream-Ziel entfernen?')) return;
            try { await command('remove'); } catch (error) { rState.textContent = error.message; }
          });
          row.append(infoWrap, remove);
          list.append(row);
        });
      } catch (error) { rState.textContent = error.message; }
    }

    const addRestreamTarget = async event => {
      event.preventDefault();
      const form = event.currentTarget, button = form.querySelector('button');
      button.disabled = true;
      try {
        const response = await fetch(api, { method: 'POST', credentials: 'same-origin', body: new FormData(form) });
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw Error(data.detail || 'Ziel konnte nicht hinzugefügt werden.');
        }
        form.reset();
        rState.textContent = 'Restream-Ziel hinzugefügt. Aktiviere es oben per Checkbox, sobald dein Stream läuft.';
        await refreshTargets();
      } catch (error) { rState.textContent = error.message; }
      finally { button.disabled = false; }
    };
    targetForm.addEventListener('submit', addRestreamTarget);
    radioForm.addEventListener('submit', addRestreamTarget);
    loadYoutubeStatus();
    refreshTargets();
    const restreamPoll = setInterval(() => { if (activeDetailTab === 'restream') refreshTargets(); }, 8000);
    window.addEventListener('pagehide', () => clearInterval(restreamPoll));
  }

  // --- 5. Share-Links & Encoder-Keys ---
  const chatUrl = location.origin + apiPrefix + '/live/' + channelId + '/chat/embed';
  root.querySelector('[data-chat-link]').value = chatUrl;
  root.querySelector('[data-chat-embed]').value = '<iframe src="' + chatUrl + '" width="360" height="600" title="SAL Videos Live-Chat"></iframe>';
  const liveBase = channelHandle
    ? (location.origin + apiPrefix + '/@' + encodeURIComponent(channelHandle) + '/live')
    : (location.origin + apiPrefix + '/live/' + channelId);
  const liveEmbedBase = location.origin + apiPrefix + '/live/' + channelId;
  const shareFields = { url: root.querySelector('[data-live-share-url]'), nochat: root.querySelector('[data-live-share-nochat]'), chat: root.querySelector('[data-live-share-chat]') };
  shareFields.url.value = liveBase;
  shareFields.nochat.value = '<iframe src="' + liveEmbedBase + '/embed" width="960" height="540" title="SAL Videos Livestream" allow="autoplay; fullscreen" allowfullscreen></iframe>';
  shareFields.chat.value = '<iframe src="' + liveEmbedBase + '/embed?chat=1" width="1200" height="650" title="SAL Videos Livestream mit Chat" allow="autoplay; fullscreen" allowfullscreen></iframe>';
  root.querySelectorAll('[data-copy-live]').forEach(button => button.addEventListener('click', async () => {
    const field = shareFields[button.dataset.copyLive], s = root.querySelector('[data-live-share-status]');
    try { await navigator.clipboard.writeText(field.value); s.textContent = 'Kopiert.'; }
    catch (_) { field.focus(); field.select(); s.textContent = 'Bitte den markierten Text kopieren.'; }
  }));

  const keyInput = root.querySelector('[data-encoder-key]');
  const rtmpKey = root.querySelector('[data-rtmp-key]');
  root.querySelector('[data-whip-url]').value = location.origin + '/media-webrtc/video-' + channelId + '/whip';
  root.querySelector('[data-key-toggle]').addEventListener('click', () => { keyInput.type = keyInput.type === 'password' ? 'text' : 'password'; rtmpKey.type = keyInput.type; });
  root.querySelector('[data-key-copy]').addEventListener('click', async () => { if (!keyInput.value) return; try { await navigator.clipboard.writeText(keyInput.value); root.querySelector('[data-key-status]').textContent = 'Schlüssel kopiert.'; } catch (_) { keyInput.focus(); keyInput.select(); root.querySelector('[data-key-status]').textContent = 'Bitte markierten Schlüssel kopieren.'; } });
  root.querySelector('[data-rtmp-copy]').addEventListener('click', async () => { if (!rtmpKey.value) return; try { await navigator.clipboard.writeText(rtmpKey.value); root.querySelector('[data-key-status]').textContent = 'RTMP-Schlüssel kopiert.'; } catch (_) { rtmpKey.focus(); rtmpKey.select(); root.querySelector('[data-key-status]').textContent = 'Bitte markierten RTMP-Schlüssel kopieren.'; } });
  root.querySelector('[data-key-generate]').addEventListener('click', async () => {
    if (!confirm('Neuen Schlüssel erstellen? Der bisherige Schlüssel wird ungültig.')) return;
    try {
      const response = await fetch(apiPrefix + '/studio/live/key', { method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (!response.ok) throw Error('Schlüssel konnte nicht erstellt werden.');
      const data = await response.json();
      keyInput.value = data.key;
      rtmpKey.value = 'video-' + channelId + '?user=obs&pass=' + encodeURIComponent(data.key);
      keyInput.type = rtmpKey.type = 'password';
      root.querySelector('[data-whip-url]').value = data.whip_url;
      root.querySelector('[data-key-status]').textContent = 'Neuer Schlüssel erstellt. Er wird nur jetzt angezeigt.';
    } catch (error) { root.querySelector('[data-key-status]').textContent = error.message; }
  });

  // --- 6. Live-Stage Compositor (Canvas Split-Screen für bis zu 20 Gäste + Mix-Minus Audio + WebRTC) ---
  const preview = root.querySelector('[data-live-preview]');
  const canvas = root.querySelector('[data-live-canvas]');
  const ctx = canvas ? canvas.getContext('2d') : null;
  const placeholder = root.querySelector('[data-live-placeholder]');
  const status = root.querySelector('[data-live-status]');
  const start = root.querySelector('[data-camera-start]');
  const stop = root.querySelector('[data-camera-stop]');
  const previewButton = root.querySelector('[data-camera-preview]');
  let screenShare=null,screenVersion=0;
  const screenButton = root.querySelector('[data-camera-screen]');
  const flipButton = root.querySelector('[data-camera-flip]');
  const hostMicMuteBtn = root.querySelector('[data-host-mic-mute]');
  const hostVideoHideBtn = root.querySelector('[data-host-video-hide]');
  const hostCamSelect = root.querySelector('[data-host-camera-select]');
  const hostMicSelect = root.querySelector('[data-host-mic-select]');
  const hostMicGainInput = root.querySelector('[data-host-mic-gain]');
  const hostMicGainLabel = root.querySelector('[data-host-mic-gain-label]');
  const hostMicVuFill = root.querySelector('[data-host-mic-vu]');
  const hostMonitorVolInput = root.querySelector('[data-host-monitor-vol]');
  const hostMonitorVolLabel = root.querySelector('[data-host-monitor-vol-label]');
  const hostSpeakerMuteBtn = root.querySelector('[data-host-speaker-mute]');
  const participantsBar = root.querySelector('[data-stage-participants]');
  const stageCountChip = root.querySelector('[data-stage-count]');
  const layoutButtons = root.querySelectorAll('[data-layout-btn]');
  const layoutMenuToggle = root.querySelector('[data-layout-menu-toggle]');
  const layoutMenu = root.querySelector('[data-layout-menu]');
  const layoutActiveLabel = root.querySelector('[data-layout-active-label]');
  const sceneEditorOpenBtn = root.querySelector('[data-scene-editor-open]');
  const sceneEditorDialog = root.querySelector('[data-scene-editor-dialog]');
  const sceneEditorCloseBtn = root.querySelector('[data-scene-editor-close]');
  const camSettingsDialog = root.querySelector('[data-cam-settings-dialog]');
  const camSettingsCloseBtn = root.querySelector('[data-cam-settings-close]');

  root.querySelectorAll('[data-cam-settings-open]').forEach(btn => {
    btn.addEventListener('click', () => {
      if (moreMenu) { moreMenu.hidden = true; moreBtn?.setAttribute('aria-expanded', 'false'); }
      if (camSettingsDialog && !camSettingsDialog.open) camSettingsDialog.showModal();
    });
  });
  camSettingsCloseBtn?.addEventListener('click', () => camSettingsDialog?.close());
  camSettingsDialog?.addEventListener('click', e => { if (e.target === camSettingsDialog) camSettingsDialog.close(); });

  const LAYOUT_LABELS = {
    grid: '⊞ Grid',
    host_focus: '⭐ Host groß',
    duo_bottom: '👥 2 Groß · Unten',
    duo_right: '👥 2 Groß · Rechts',
    spotlight: '🎯 Teilnehmer groß',
    stage_solo: '🎭 Talk · Hauptfenster',
    stage_duo: '🎭 Talk · Doppelstudio',
    stage_light: '🎭 Talk · Interview',
  };
  function isTwoLargeLayout(mode = layoutMode) {
    return mode === 'duo_bottom' || mode === 'duo_right' || mode === 'stage_duo' || mode === 'stage_light';
  }
  function updateLayoutUiLabel() {
    if (layoutActiveLabel) layoutActiveLabel.textContent = LAYOUT_LABELS[layoutMode] || layoutMode;
    if (sceneEditorOpenBtn) sceneEditorOpenBtn.hidden = !sceneOptions[layoutMode];
  }
  layoutMenuToggle?.addEventListener('click', e => {
    e.stopPropagation();
    if (!layoutMenu) return;
    const next = layoutMenu.hidden;
    layoutMenu.hidden = !next;
    layoutMenuToggle.setAttribute('aria-expanded', String(next));
  });
  document.addEventListener('click', e => {
    if (layoutMenu && !layoutMenu.hidden && !e.target.closest('.live-layout-drop-wrap')) {
      layoutMenu.hidden = true;
      layoutMenuToggle?.setAttribute('aria-expanded', 'false');
    }
  });
  sceneEditorOpenBtn?.addEventListener('click', () => {
    if (sceneEditorDialog && !sceneEditorDialog.open) sceneEditorDialog.showModal();
  });
  sceneEditorCloseBtn?.addEventListener('click', () => sceneEditorDialog?.close());
  sceneEditorDialog?.addEventListener('click', e => { if (e.target === sceneEditorDialog) sceneEditorDialog.close(); });

  const MAX_STAGE_GUESTS = 20;
  let stream = null, peer = null, sessionUrl = '', busy = false, generation = 0;
  let hostMuted = false, hostVideoHidden = false, hostSpeakerMuted = false;
  let hostMicGainVal = 0.5, hostMonitorVolVal = 1.0;
  let facingMode = 'user'; // 'user' (Front) | 'environment' (Rückkamera)
  let layoutMode = 'grid'; // 'grid' | 'host_focus' | 'spotlight' | ...
  let spotlightId = '';
  let largeIds = ['host']; // Bis zu 2 ausgewählte Teilnehmer für die großen Flächen oben
  let smallShuffleSeed = Math.floor(Math.random() * 100000);
  let drawTimer = null;
  let stageReturnStream = null;
  let musicMonitor=null;
  let audioCtx = null, audioDest = null, hostAudioNode = null, hostMicGainNode = null, hostAnalyser = null, hostAnalyserBuf = null, silentCarrier = null, echoGateTimer = null;
  const guestsMap = new Map(); // id -> { id, name, pc, stream, video, monitorAudio, muted, selfMuted, selfVideoHidden, hostVideoHidden, echoGuard, volume, gainNode, audioNode, analyser, analyserBuf, lastSpokeMs, outDest, hostReturnGain, guestsReturnGain, pendingIce, remoteReady, missCount }
  const earlyIceByGuest = new Map();
  let lastStageSigId = 0;
  let stagePollTimer = null;

  // Mikrofon-Pegel standardmäßig immer sauber auf 50 % starten
  if (hostMicGainInput) hostMicGainInput.value = '50';
  if (hostMicGainLabel) hostMicGainLabel.textContent = '50 %';
  try {
    const rawMon = localStorage.getItem('sal-live-host-monitor-vol');
    if (rawMon !== null && rawMon !== '') {
      const savedMon = Number(rawMon);
      if (Number.isFinite(savedMon) && savedMon >= 0 && savedMon <= 100) {
        hostMonitorVolVal = savedMon / 100;
        if (hostMonitorVolInput) hostMonitorVolInput.value = String(savedMon);
        if (hostMonitorVolLabel) hostMonitorVolLabel.textContent = savedMon + ' %';
      }
    }
  } catch (_) {}

  hostMicGainInput?.addEventListener('input', () => {
    const pct = Math.max(0, Math.min(200, Number(hostMicGainInput.value) || 0));
    hostMicGainVal = pct / 100;
    if (hostMicGainLabel) hostMicGainLabel.textContent = pct + ' %';
    if (hostMicGainNode && audioCtx) hostMicGainNode.gain.setTargetAtTime(hostMuted ? 0 : hostMicGainVal, audioCtx.currentTime, 0.02);
  });

  function applyHostSpeakerVolume() {
    const effective = hostSpeakerMuted ? 0 : hostMonitorVolVal;
    if(musicMonitor)musicMonitor.gain.value=effective;
    guestsMap.forEach(g => {
      if (g.monitorAudio) {
        g.monitorAudio.muted = Boolean(g.muted) || hostSpeakerMuted;
        g.monitorAudio.volume = Math.max(0, Math.min(1, (g.volume ?? 1) * effective));
      }
    });
    if (phoneMix) {
      phoneMix.monitor.muted = hostSpeakerMuted;
      phoneMix.monitor.volume = effective;
    }
    if (hostSpeakerMuteBtn) {
      hostSpeakerMuteBtn.setAttribute('aria-pressed', String(hostSpeakerMuted));
      hostSpeakerMuteBtn.textContent = hostSpeakerMuted || hostMonitorVolVal === 0 ? '🔇' : '🔊';
    }
  }

  hostMonitorVolInput?.addEventListener('input', () => {
    const pct = Math.max(0, Math.min(100, Number(hostMonitorVolInput.value) || 0));
    hostMonitorVolVal = pct / 100;
    if (pct > 0 && hostSpeakerMuted) hostSpeakerMuted = false;
    if (hostMonitorVolLabel) hostMonitorVolLabel.textContent = pct + ' %';
    applyHostSpeakerVolume();
    try { localStorage.setItem('sal-live-host-monitor-vol', String(pct)); } catch (_) {}
  });

  hostSpeakerMuteBtn?.addEventListener('click', () => {
    hostSpeakerMuted = !hostSpeakerMuted;
    applyHostSpeakerVolume();
  });

  function ensureAudioMixer() {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      audioCtx = new AC();
      audioCtx.onstatechange = () => {
        if (audioCtx && audioCtx.state !== 'running') audioCtx.resume().catch(() => {});
      };
      audioDest = audioCtx.createMediaStreamDestination();
      // Leises Grundsignal damit YouTube/Facebook und Mix-Minus-Rückkanäle immer aktiv bleiben
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      gain.gain.value = 0.00001;
      osc.connect(gain);
      gain.connect(audioDest);
      osc.start();
      silentCarrier = gain;
    }
    if (audioCtx.state !== 'running') audioCtx.resume().catch(() => {});
    if (!echoGateTimer) {
      echoGateTimer = setInterval(runMixMinusEchoGate, 40);
    }
    return audioDest;
  }

  let hostAudioRecovering = false;
  async function recoverHostAudio(forceReacquire = false) {
    if (audioCtx && audioCtx.state !== 'running') {
      await audioCtx.resume().catch(() => {});
    }
    guestsMap.forEach(g => {
      if (g.monitorAudio && g.monitorAudio.srcObject) g.monitorAudio.play().catch(() => {});
    });
    if (!stream || hostAudioRecovering) return;
    const curAudio = stream.getAudioTracks()[0];
    const dead = forceReacquire || !curAudio || curAudio.readyState === 'ended';
    if (!dead) {
      if (!hostMuted && !curAudio.enabled) curAudio.enabled = true;
      if (hostMicGainNode && audioCtx) {
        hostMicGainNode.gain.setTargetAtTime(hostMuted ? 0 : hostMicGainVal, audioCtx.currentTime, 0.02);
      }
      return;
    }
    hostAudioRecovering = true;
    try {
      const micId = hostMicSelect?.value || '';
      const audioConstraint = micId
        ? { deviceId: { exact: micId }, echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
        : { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };
      const fresh = await navigator.mediaDevices.getUserMedia({ video: false, audio: audioConstraint });
      const newTrack = fresh.getAudioTracks()[0];
      if (!newTrack) return;
      newTrack.enabled = !hostMuted;
      stream.getAudioTracks().forEach(t => { try { stream.removeTrack(t); t.stop(); } catch (_) {} });
      stream.addTrack(newTrack);
      connectHostAudio();
    } catch (_) {
    } finally {
      hostAudioRecovering = false;
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') recoverHostAudio(false);
  });
  window.addEventListener('focus', () => recoverHostAudio(false));
  window.addEventListener('pageshow', () => recoverHostAudio(false));
  document.addEventListener('pointerdown', () => {
    if (audioCtx && audioCtx.state !== 'running') audioCtx.resume().catch(() => {});
  }, { passive: true });

  function runMixMinusEchoGate() {
    if (!audioCtx) return;
    if (hostAnalyser && hostAnalyserBuf && hostMicVuFill) {
      if (hostMuted || !stream || !stream.getAudioTracks().some(tr => tr.enabled)) {
        hostMicVuFill.style.width = '0%';
      } else {
        hostAnalyser.getFloatTimeDomainData(hostAnalyserBuf);
        let hSum = 0;
        for (let i = 0; i < hostAnalyserBuf.length; i++) hSum += hostAnalyserBuf[i] * hostAnalyserBuf[i];
        const hRms = Math.sqrt(hSum / hostAnalyserBuf.length);
        const pct = Math.min(100, Math.round(hRms * hostMicGainVal * 320));
        hostMicVuFill.style.width = pct + '%';
      }
    }
    if (!guestsMap.size) return;
    const nowMs = Date.now();
    const t = audioCtx.currentTime;
    guestsMap.forEach(g => {
      if (!g.analyser || !g.analyserBuf || !g.guestsReturnGain || !g.hostReturnGain) return;
      if (g.echoGuard === false || g.muted || g.selfMuted) {
        g.guestsReturnGain.gain.setTargetAtTime(1.0, t, 0.05);
        g.hostReturnGain.gain.setTargetAtTime(1.0, t, 0.05);
        return;
      }
      g.analyser.getFloatTimeDomainData(g.analyserBuf);
      let sum = 0;
      for (let i = 0; i < g.analyserBuf.length; i++) sum += g.analyserBuf[i] * g.analyserBuf[i];
      const rms = Math.sqrt(sum / g.analyserBuf.length);
      if (rms > 0.022) g.lastSpokeMs = nowMs;
      const speaking = (nowMs - (g.lastSpokeMs || 0)) < 650;
      // Host-seitiges Mix-Minus Echo-Gate: dämpft Rückkopplungen von fremden Lautsprechern, solange dieser Gast spricht
      g.guestsReturnGain.gain.setTargetAtTime(speaking ? 0.01 : 1.0, t, speaking ? 0.015 : 0.07);
      g.hostReturnGain.gain.setTargetAtTime(speaking ? 0.12 : 1.0, t, speaking ? 0.02 : 0.07);
    });
  }

  const phonePanel = root.querySelector('[data-studio-phone]');
  let phoneSocket = null;
  let phoneMix = null;
  let homePhone=null, homeDesk=null;
  let privatePhoneMic = false;

  function stopPhoneMix(returnToQueue = false) {
    if (!phoneMix) return;
    const mix = phoneMix;
    phoneMix = null;
    if (returnToQueue && phoneSocket?.readyState === WebSocket.OPEN) {
      phoneSocket.send('hold ' + mix.id);
    }
    mix.incoming.disconnect();
    mix.returnInput.disconnect();
    mix.processor.disconnect();
    mix.processor.onaudioprocess = null;
    mix.silentOutput.disconnect();
    mix.monitor.pause();
    mix.monitor.srcObject = null;
    rebuildAudioRouting();
  }

  function startPhoneMix(id) {
    stopPhoneMix();
    if (!ensureAudioMixer()) return;
    const incoming = audioCtx.createGain();
    const returnInput = audioCtx.createGain();
    const monitorDest = audioCtx.createMediaStreamDestination();
    const monitor = new Audio();
    monitor.srcObject = monitorDest.stream;
    monitor.muted = hostSpeakerMuted;
    monitor.volume = hostMonitorVolVal;
    monitor.play().catch(() => {});
    const processor = audioCtx.createScriptProcessor(1024, 1, 1);
    const silentOutput = audioCtx.createGain();
    silentOutput.gain.value = 0;
    returnInput.connect(processor);
    processor.connect(silentOutput);
    silentOutput.connect(audioCtx.destination);
    const idBytes = Uint8Array.from(id.match(/../g), hex => parseInt(hex, 16));
    let phase = 0;
    let sum = 0;
    let count = 0;
    processor.onaudioprocess = event => {
      if (phoneSocket?.readyState !== WebSocket.OPEN || phoneSocket.bufferedAmount > 8192) return;
      const input = event.inputBuffer.getChannelData(0);
      const output = new Int16Array(Math.ceil(input.length * 8000 / audioCtx.sampleRate) + 1);
      let written = 0;
      for (const sample of input) {
        sum += sample;
        count++;
        phase += 8000;
        if (phase >= audioCtx.sampleRate) {
          phase -= audioCtx.sampleRate;
          output[written++] = Math.round(Math.max(-1, Math.min(1, sum / count)) * 32767);
          sum = 0;
          count = 0;
        }
      }
      if (!written) return;
      const packet = new Uint8Array(16 + written * 2);
      packet.set(idBytes);
      const view = new DataView(packet.buffer);
      for (let i = 0; i < written; i++) view.setInt16(16 + i * 2, output[i], true);
      phoneSocket.send(packet);
    };
    phoneMix = {id, idBytes, incoming, returnInput, processor, silentOutput, monitorDest, monitor, nextTime: 0};
    rebuildAudioRouting();
  }

  if (phonePanel) {
    root.querySelector('[data-open-phone-desk]')?.addEventListener('click', () => phonePanel.showModal());
    phonePanel.querySelector('[data-phone-close]')?.addEventListener('click', () => phonePanel.close());
    const homeBox = document.createElement('div');
    homeDesk = window.setupHomeStudio(homeBox, apiPrefix, () => peer?.connectionState === 'connected' && !phoneMix, () => {
      if (!ensureAudioMixer()) throw Error('Audiomixer nicht verfügbar.');
      const incoming = audioCtx.createGain(), returnBus = audioCtx.createMediaStreamDestination();
      const monitorDest = audioCtx.createMediaStreamDestination(), monitor = new Audio();
      monitor.srcObject = monitorDest.stream;
      homePhone = {incoming, returnBus, monitorDest, monitor};
      rebuildAudioRouting();
      monitor.play().catch(() => {});
      return {
        outgoing: returnBus.stream,
        receive(track) {
          const source = audioCtx.createMediaStreamSource(new MediaStream([track]));
          source.connect(incoming);
          this.source = source;
        },
        close() {
          this.source?.disconnect();
          incoming.disconnect();
          monitor.pause();
          monitor.srcObject = null;
          returnBus.stream.getTracks().forEach(t => t.stop());
          homePhone = null;
          rebuildAudioRouting();
        },
      };
    });
    phonePanel.querySelector('[data-phone-content]').replaceChildren(homeBox);
  }

  function rebuildAudioRouting() {
    if (!audioCtx || !audioDest) return;
    if (silentCarrier) {
      guestsMap.forEach(target => {
        if (target.outDest) {
          try { silentCarrier.connect(target.outDest); } catch (_) {}
        }
      });
    }
    if (hostAudioNode) {
      if (!hostMicGainNode) hostMicGainNode = audioCtx.createGain();
      hostMicGainNode.gain.setTargetAtTime(hostMuted || privatePhoneMic ? 0 : hostMicGainVal, audioCtx.currentTime, 0.02);
      try { hostAudioNode.disconnect(); } catch (_) {}
      try { hostMicGainNode.disconnect(); } catch (_) {}
      try { hostAudioNode.connect(hostMicGainNode); } catch (_) {}
      if (hostAnalyser) { try { hostAudioNode.connect(hostAnalyser); } catch (_) {} }
      if (!hostMuted && !privatePhoneMic) {
        try { hostMicGainNode.connect(audioDest); } catch (_) {}
        if (homePhone) hostMicGainNode.connect(homePhone.returnBus);
        if (phoneMix) hostMicGainNode.connect(phoneMix.returnInput);
        guestsMap.forEach(target => {
          const destNode = target.hostReturnGain || target.outDest;
          if (destNode) {
            try { hostMicGainNode.connect(destNode); } catch (_) {}
          }
        });
      }
    }
    guestsMap.forEach(src => {
      // Host-Monitoring läuft über echtes <audio>-Element (aktiviert Hardware-Echo-Cancellation im Browser!)
      if (src.monitorAudio) {
        src.monitorAudio.muted = Boolean(src.muted) || hostSpeakerMuted;
        src.monitorAudio.volume = Math.max(0, Math.min(1, (src.volume ?? 1) * (hostSpeakerMuted ? 0 : hostMonitorVolVal)));
      }
      if (!src.audioNode) return;
      if (!src.gainNode) src.gainNode = audioCtx.createGain();
      src.gainNode.gain.setTargetAtTime(src.muted ? 0 : (src.volume ?? 1), audioCtx.currentTime, 0.02);
      try { src.audioNode.disconnect(); } catch (_) {}
      try { src.gainNode.disconnect(); } catch (_) {}
      if (src.analyser) {
        try { src.audioNode.connect(src.analyser); } catch (_) {}
      }
      if (src.muted) return;
      try { src.audioNode.connect(src.gainNode); } catch (_) {}
      if (!src.offAir) {
        try { src.gainNode.connect(audioDest); } catch (_) {}
      }
      if (homePhone && !src.offAir) src.gainNode.connect(homePhone.returnBus);
      if (phoneMix) src.gainNode.connect(phoneMix.returnInput);
      // Striktes Mix-Minus: jeder andere Gast hört diesen Gast über guestsReturnGain, aber NIEMALS sich selbst
      guestsMap.forEach(target => {
        const destNode = target.guestsReturnGain || target.outDest;
        if (target.id !== src.id && destNode) {
          try { src.gainNode.connect(destNode); } catch (_) {}
        }
      });
    });
    if(homePhone){
      const {incoming,monitorDest,monitor}=homePhone;
      incoming.disconnect();incoming.connect(audioDest);incoming.connect(monitorDest);
      monitor.muted=hostSpeakerMuted;monitor.volume=hostMonitorVolVal;
      guestsMap.forEach(target=>{const dest=target.guestsReturnGain||target.outDest;if(dest)incoming.connect(dest)});
    }
    if (phoneMix) {
      phoneMix.incoming.disconnect();
      phoneMix.incoming.connect(audioDest);
      phoneMix.incoming.connect(phoneMix.monitorDest);
      phoneMix.monitor.muted = hostSpeakerMuted;
      phoneMix.monitor.volume = hostMonitorVolVal;
      guestsMap.forEach(target => {
        const destNode = target.guestsReturnGain || target.outDest;
        if (destNode) phoneMix.incoming.connect(destNode);
      });
    }
  }

  function connectHostAudio() {
    if (!stream || !stream.getAudioTracks().length) return;
    if (!ensureAudioMixer()) return;
    try {
      const aTrack = stream.getAudioTracks()[0];
      if (aTrack) {
        aTrack.onended = () => { if (stream) recoverHostAudio(true); };
      }
      if (hostAudioNode) hostAudioNode.disconnect();
      hostAudioNode = audioCtx.createMediaStreamSource(new MediaStream(stream.getAudioTracks()));
      if (!hostMicGainNode) hostMicGainNode = audioCtx.createGain();
      if (!hostAnalyser) {
        hostAnalyser = audioCtx.createAnalyser();
        hostAnalyser.fftSize = 256;
        hostAnalyserBuf = new Float32Array(hostAnalyser.fftSize);
      }
      rebuildAudioRouting();
    } catch (_) {}
  }

  function connectGuestAudio(guest) {
    if (!guest.stream || !guest.stream.getAudioTracks().length) return;
    if (!ensureAudioMixer()) return;
    try {
      if (guest.audioNode) guest.audioNode.disconnect();
      guest.audioNode = audioCtx.createMediaStreamSource(new MediaStream(guest.stream.getAudioTracks()));
      if (!guest.gainNode) guest.gainNode = audioCtx.createGain();
      if (!guest.analyser) {
        guest.analyser = audioCtx.createAnalyser();
        guest.analyser.fftSize = 256;
        guest.analyserBuf = new Float32Array(guest.analyser.fftSize);
      }
      rebuildAudioRouting();
    } catch (_) {}
  }

  function getStageReturnVideoTrack() {
    if (!canvas || !canvas.captureStream) return null;
    try {
      drawComposite();
      if (!stageReturnStream || !stageReturnStream.getVideoTracks().some(t => t.readyState === 'live')) {
        stageReturnStream = canvas.captureStream(25);
      }
      return stageReturnStream.getVideoTracks()[0] || null;
    } catch (_) {
      return null;
    }
  }

  function drawCover(videoEl, x, y, w, h, label, isMuted, isVideoHidden = false) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    ctx.fillStyle = '#0f172a';
    ctx.fillRect(x, y, w, h);

    const isCanvasSrc = Boolean(videoEl && videoEl.tagName === 'CANVAS');
    const srcW = isCanvasSrc ? (videoEl.width || 0) : (videoEl ? (videoEl.videoWidth || 0) : 0);
    const srcH = isCanvasSrc ? (videoEl.height || 0) : (videoEl ? (videoEl.videoHeight || 0) : 0);
    const hasVideoFrame = !isVideoHidden && Boolean(videoEl && srcW > 0 && srcH > 0 && (isCanvasSrc || videoEl.readyState >= 2));
    if (isVideoHidden) {
      const grad = ctx.createLinearGradient(x, y, x + w, y + h);
      grad.addColorStop(0, '#1e1b2e');
      grad.addColorStop(1, '#09090f');
      ctx.fillStyle = grad;
      ctx.fillRect(x, y, w, h);
      const compactCard = w < 300 || h < 200;
      const cx = x + w / 2, cy = y + h / 2;
      const iconR = Math.max(18, Math.min(w, h) * 0.13);
      ctx.beginPath();
      ctx.arc(cx, cy - iconR * 0.85, iconR, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(190, 18, 60, 0.25)';
      ctx.fill();
      ctx.strokeStyle = 'rgba(244, 63, 94, 0.65)';
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.font = Math.max(16, Math.round(iconR * 0.95)) + 'px system-ui, sans-serif';
      ctx.fillText('☕', cx, cy - iconR * 0.82);
      ctx.font = '700 ' + (compactCard ? 14 : (w < 460 ? 19 : 26)) + 'px system-ui, sans-serif';
      ctx.fillText('Ich bin gleich zurück', cx, cy + iconR * 0.65);
      ctx.textBaseline = 'alphabetic';
      ctx.textAlign = 'left';
    } else if (hasVideoFrame) {
      const vw = srcW, vh = srcH;
      const tileRatio = w / Math.max(1, h);
      const vidRatio = vw / Math.max(1, vh);
      const mismatch = Math.max(tileRatio / vidRatio, vidRatio / tileRatio);
      // Wenn Hochformat oder anderes Seitenverhältnis: vollständig einpassen statt unten/oben abschneiden!
      const scale = mismatch > 1.18 ? Math.min(w / vw, h / vh) : Math.max(w / vw, h / vh);
      const dw = vw * scale, dh = vh * scale;
      const dx = x + (w - dw) / 2, dy = y + (h - dh) / 2;
      ctx.drawImage(videoEl, dx, dy, dw, dh);
    } else {
      const grad = ctx.createLinearGradient(x, y, x + w, y + h);
      grad.addColorStop(0, '#1e293b');
      grad.addColorStop(1, '#0f172a');
      ctx.fillStyle = grad;
      ctx.fillRect(x, y, w, h);
      const radius = Math.max(18, Math.min(w, h) * 0.18);
      const cx = x + w / 2, cy = y + h / 2 - Math.min(10, h * 0.04);
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.fillStyle = isMuted ? '#334155' : '#9f1239';
      ctx.fill();
      const initial = (label.replace(/^Host\s*·\s*/i, '').trim() || 'G').slice(0, 1).toUpperCase();
      ctx.fillStyle = '#ffffff';
      ctx.font = 'bold ' + Math.max(16, Math.round(radius * 0.95)) + 'px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(initial, cx, cy);
      ctx.textBaseline = 'alphabetic';
      ctx.textAlign = 'left';
    }

    // Dynamisches Namensschild passend zur Kachelgröße (auch bei 16–20 Gästen gut lesbar)
    const compact = w < 300 || h < 200;
    const fontSize = compact ? 13 : (w < 460 ? 16 : 20);
    const padX = compact ? 7 : 11;
    const badgeH = compact ? 22 : (w < 460 ? 27 : 34);
    const margin = compact ? 6 : 12;
    const badgeText = (isMuted ? '🔇 ' : (isVideoHidden ? '☕ ' : (hasVideoFrame ? '' : '🎙 '))) + label;
    ctx.font = '600 ' + fontSize + 'px system-ui, sans-serif';
    const maxW = Math.max(40, w - margin * 2);
    const boxW = Math.min(ctx.measureText(badgeText).width + padX * 2, maxW);
    const bx = x + margin, by = y + h - badgeH - margin;
    ctx.fillStyle = 'rgba(15, 23, 42, 0.8)';
    ctx.fillRect(bx, by, boxW, badgeH);
    ctx.fillStyle = '#ffffff';
    ctx.save();
    ctx.beginPath();
    ctx.rect(bx + padX, by, Math.max(10, boxW - padX * 2), badgeH);
    ctx.clip();
    ctx.fillText(badgeText, bx + padX, by + Math.round(badgeH * 0.7));
    ctx.restore();

    // Feiner Trennrahmen
    ctx.strokeStyle = '#09090b';
    ctx.lineWidth = compact ? 2 : 4;
    ctx.strokeRect(x, y, w, h);
    ctx.restore();
  }

  // --- 3b. Client-seitige Kamera-Effekte für den Host (Spiegeln, Greenscreen Chroma-Key, KI-Segmentierung, Blur & eigener Hintergrund) ---
  const hostMirrorChk = root.querySelector('[data-host-cam-mirror]');
  const hostBgModeSel = root.querySelector('[data-host-bg-mode]');
  const hostBgPresetWrap = root.querySelector('[data-host-bg-preset-wrap]');
  const hostBgPresetSel = root.querySelector('[data-host-bg-preset]');
  const hostBgCustomWrap = root.querySelector('[data-host-bg-custom-wrap]');
  const hostBgFileInp = root.querySelector('[data-host-bg-file]');
  const hostChromaWrap = root.querySelector('[data-host-chroma-wrap]');
  const hostChromaTolInp = root.querySelector('[data-host-chroma-tol]');
  const hostChromaTolLbl = root.querySelector('[data-host-chroma-tol-label]');
  const hostFxStatusEl = root.querySelector('[data-host-fx-status]');

  let hostCamMirror = false;
  let hostBgMode = 'none'; // 'none' | 'chroma' | 'ai' | 'blur'
  let hostBgPreset = 'sal_dark';
  let hostChromaTol = 48;
  let hostCustomBgImg = null;

  const hostFxCanvas = document.createElement('canvas');
  const hostFxCtx = hostFxCanvas.getContext('2d', { willReadFrequently: false });
  const hostTmpCanvas = document.createElement('canvas');
  const hostTmpCtx = hostTmpCanvas.getContext('2d', { willReadFrequently: true });
  const hostFgCanvas = document.createElement('canvas');
  const hostFgCtx = hostFgCanvas.getContext('2d', { willReadFrequently: false });
  let hostAiSeg = null;
  let hostAiLoading = false;
  let hostAiBusy = false;
  let hostAiMask = null;
  let hostAiLastRun = 0;

  function drawPresetBackground(targetCtx, w, h, preset, customImg) {
    if (preset === 'custom' && customImg && customImg.naturalWidth > 0) {
      const s = Math.max(w / customImg.naturalWidth, h / customImg.naturalHeight);
      const dw = customImg.naturalWidth * s;
      const dh = customImg.naturalHeight * s;
      targetCtx.drawImage(customImg, (w - dw) / 2, (h - dh) / 2, dw, dh);
      return;
    }
    if (preset === 'black') {
      targetCtx.fillStyle = '#05070c';
      targetCtx.fillRect(0, 0, w, h);
      return;
    }
    if (preset === 'neon') {
      const g = targetCtx.createLinearGradient(0, 0, w, h);
      g.addColorStop(0, '#0f172a');
      g.addColorStop(0.45, '#4c1d95');
      g.addColorStop(1, '#be123c');
      targetCtx.fillStyle = g;
      targetCtx.fillRect(0, 0, w, h);
      return;
    }
    if (preset === 'warm') {
      const g = targetCtx.createLinearGradient(0, 0, w, h);
      g.addColorStop(0, '#1c1917');
      g.addColorStop(0.55, '#451a03');
      g.addColorStop(1, '#78350f');
      targetCtx.fillStyle = g;
      targetCtx.fillRect(0, 0, w, h);
      return;
    }
    // Standard: SAL Studio Dunkel
    const g = targetCtx.createLinearGradient(0, 0, w, h);
    g.addColorStop(0, '#090d1a');
    g.addColorStop(0.55, '#172038');
    g.addColorStop(1, '#2d1124');
    targetCtx.fillStyle = g;
    targetCtx.fillRect(0, 0, w, h);
    const glow = targetCtx.createRadialGradient(w * 0.25, h * 0.25, 10, w * 0.25, h * 0.25, w * 0.65);
    glow.addColorStop(0, 'rgba(225, 29, 72, 0.24)');
    glow.addColorStop(1, 'rgba(225, 29, 72, 0)');
    targetCtx.fillStyle = glow;
    targetCtx.fillRect(0, 0, w, h);
  }

  function loadMediaPipeSelfieSeg() {
    if (hostAiSeg) return Promise.resolve(hostAiSeg);
    if (hostAiLoading) return Promise.resolve(null);
    hostAiLoading = true;
    if (hostFxStatusEl) hostFxStatusEl.textContent = '🤖 Lade Client-KI-Modell für Hintergrund-Segmentierung im Browser …';
    return new Promise(resolve => {
      const finish = () => {
        try {
          if (typeof window.SelfieSegmentation !== 'function') throw new Error('Nicht verfügbar');
          const seg = new window.SelfieSegmentation({
            locateFile: f => 'https://cdn.jsdelivr.net/npm/@mediapipe/selfie_segmentation/' + f
          });
          seg.setOptions({ modelSelection: 1 });
          seg.onResults(res => {
            if (res && res.segmentationMask) hostAiMask = res.segmentationMask;
            hostAiBusy = false;
          });
          hostAiSeg = seg;
          hostAiLoading = false;
          if (hostFxStatusEl) hostFxStatusEl.textContent = '✅ KI-Hintergrund aktiv (100 % Client-seitig im Browser · 0 % Server-Last).';
          resolve(seg);
        } catch (_) {
          hostAiLoading = false;
          if (hostFxStatusEl) hostFxStatusEl.textContent = '⚠ KI-Modell konnte nicht geladen werden (ggf. Adblocker/Offline). Nutze „Greenscreen (Chroma-Key)“ – funktioniert 100 % lokal!';
          resolve(null);
        }
      };
      if (typeof window.SelfieSegmentation === 'function') { finish(); return; }
      const s = document.createElement('script');
      s.src = 'https://cdn.jsdelivr.net/npm/@mediapipe/selfie_segmentation/selfie_segmentation.js';
      s.crossOrigin = 'anonymous';
      s.onload = finish;
      s.onerror = () => {
        hostAiLoading = false;
        if (hostFxStatusEl) hostFxStatusEl.textContent = '⚠ KI-Modell offline nicht erreichbar. Tipp: „Greenscreen (Chroma-Key)“ läuft 100 % ohne externes Skript!';
        resolve(null);
      };
      document.head.appendChild(s);
    });
  }

  function syncHostFxUi() {
    const needsBgChoice = hostBgMode === 'chroma' || hostBgMode === 'ai';
    if (hostBgPresetWrap) hostBgPresetWrap.hidden = !needsBgChoice;
    if (hostBgCustomWrap) hostBgCustomWrap.hidden = !(needsBgChoice && hostBgPreset === 'custom');
    if (hostChromaWrap) hostChromaWrap.hidden = hostBgMode !== 'chroma';
    if (hostChromaTolLbl) hostChromaTolLbl.textContent = String(hostChromaTol);
    if (hostBgMode === 'ai' || hostBgMode === 'blur') {
      loadMediaPipeSelfieSeg();
    } else if (hostFxStatusEl) {
      if (hostBgMode === 'chroma') {
        hostFxStatusEl.textContent = '🟩 Greenscreen (Chroma-Key) aktiv – extrem sparsam direkt auf deinem Gerät (0 % Server-Last).';
      } else if (hostCamMirror) {
        hostFxStatusEl.textContent = '🪞 Kamera-Spiegelung aktiv (0 % Zusatzlast).';
      } else {
        hostFxStatusEl.textContent = 'Spiegeln & Hintergrund-Effekte laufen direkt auf deinem Gerät – der Server wird dadurch nicht belastet.';
      }
    }
  }

  hostMirrorChk?.addEventListener('change', () => { hostCamMirror = Boolean(hostMirrorChk.checked); syncHostFxUi(); });
  hostBgModeSel?.addEventListener('change', () => { hostBgMode = hostBgModeSel.value || 'none'; syncHostFxUi(); });
  hostBgPresetSel?.addEventListener('change', () => { hostBgPreset = hostBgPresetSel.value || 'sal_dark'; syncHostFxUi(); });
  hostChromaTolInp?.addEventListener('input', () => { hostChromaTol = Number(hostChromaTolInp.value || 48); if (hostChromaTolLbl) hostChromaTolLbl.textContent = String(hostChromaTol); });
  hostBgFileInp?.addEventListener('change', () => {
    const f = hostBgFileInp.files && hostBgFileInp.files[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        hostCustomBgImg = img;
        if (hostFxStatusEl) hostFxStatusEl.textContent = '🖼 Eigenes Hintergrundbild lokal geladen (' + img.naturalWidth + '×' + img.naturalHeight + ').';
      };
      img.src = String(reader.result || '');
    };
    reader.readAsDataURL(f);
  });

  function drawVideoMirrored(targetCtx, videoEl, w, h, mirror) {
    targetCtx.save();
    if (mirror) {
      targetCtx.translate(w, 0);
      targetCtx.scale(-1, 1);
    }
    targetCtx.drawImage(videoEl, 0, 0, w, h);
    targetCtx.restore();
  }

  function getProcessedHostSource() {
    if (!preview || preview.readyState < 2 || !preview.videoWidth || !preview.videoHeight) return preview;
    if (!hostCamMirror && hostBgMode === 'none') return preview;
    if (!hostFxCtx || !hostTmpCtx) return preview;

    // Nur Spiegeln: volle Auflösung (max 1280x720), praktisch 0 % CPU-Last
    if (hostBgMode === 'none' && hostCamMirror) {
      const fw = Math.min(1280, preview.videoWidth);
      const fh = Math.max(180, Math.round(fw * (preview.videoHeight / preview.videoWidth)));
      if (hostFxCanvas.width !== fw || hostFxCanvas.height !== fh) {
        hostFxCanvas.width = fw; hostFxCanvas.height = fh;
      }
      drawVideoMirrored(hostFxCtx, preview, fw, fh, true);
      return hostFxCanvas;
    }

    // Hintergrund-Verarbeitung in flüssiger 640px-Breite (scharf im Stream, sehr sparsam für Client-CPU)
    const fw = 640;
    const fh = Math.max(180, Math.round(fw * (preview.videoHeight / preview.videoWidth)));
    if (hostFxCanvas.width !== fw || hostFxCanvas.height !== fh) {
      hostFxCanvas.width = fw; hostFxCanvas.height = fh;
      hostTmpCanvas.width = fw; hostTmpCanvas.height = fh;
      hostFgCanvas.width = fw; hostFgCanvas.height = fh;
    }

    if (hostBgMode === 'chroma') {
      drawVideoMirrored(hostTmpCtx, preview, fw, fh, hostCamMirror);
      const imgData = hostTmpCtx.getImageData(0, 0, fw, fh);
      const d = imgData.data;
      const low = Math.max(10, 76 - hostChromaTol * 0.72);
      const high = low + 34;
      const minG = Math.max(32, 112 - hostChromaTol * 0.72);
      for (let i = 0; i < d.length; i += 4) {
        const r = d[i], g = d[i + 1], b = d[i + 2];
        const maxRB = r > b ? r : b;
        const diff = g - maxRB;
        if (g > minG && diff > low) {
          if (diff >= high) {
            d[i + 3] = 0;
          } else {
            const ratio = (diff - low) / (high - low);
            d[i + 3] = Math.round(255 * (1 - ratio));
            d[i + 1] = Math.min(g, maxRB + 6);
          }
        } else if (g > minG && diff > low * 0.65) {
          d[i + 1] = Math.round(g - (diff - low * 0.65) * 0.48);
        }
      }
      hostTmpCtx.putImageData(imgData, 0, 0);
      drawPresetBackground(hostFxCtx, fw, fh, hostBgPreset, hostCustomBgImg);
      hostFxCtx.drawImage(hostTmpCanvas, 0, 0);
      return hostFxCanvas;
    }

    // KI-Segmentierung / Blur (Client-seitig via MediaPipe)
    if (hostAiSeg && !hostAiBusy && (performance.now() - hostAiLastRun) > 65) {
      hostAiBusy = true;
      hostAiLastRun = performance.now();
      hostAiSeg.send({ image: preview }).catch(() => { hostAiBusy = false; });
    }
    if (hostBgMode === 'blur') {
      hostFxCtx.save();
      hostFxCtx.filter = 'blur(14px)';
      drawVideoMirrored(hostFxCtx, preview, fw, fh, hostCamMirror);
      hostFxCtx.restore();
    } else {
      drawPresetBackground(hostFxCtx, fw, fh, hostBgPreset, hostCustomBgImg);
    }
    if (hostAiMask && hostFgCtx) {
      hostFgCtx.clearRect(0, 0, fw, fh);
      hostFgCtx.save();
      if (hostCamMirror) { hostFgCtx.translate(fw, 0); hostFgCtx.scale(-1, 1); }
      hostFgCtx.drawImage(hostAiMask, 0, 0, fw, fh);
      hostFgCtx.globalCompositeOperation = 'source-in';
      hostFgCtx.drawImage(preview, 0, 0, fw, fh);
      hostFgCtx.restore();
      hostFxCtx.drawImage(hostFgCanvas, 0, 0);
    } else {
      drawVideoMirrored(hostFxCtx, preview, fw, fh, hostCamMirror);
    }
    return hostFxCanvas;
  }

  function getActiveTiles() {
    const tiles = [];
    if (stream) {
      tiles.push({ id: 'host', name: 'Host · ' + channelTitle, video: hostVideoHidden ? preview : getProcessedHostSource(), muted: hostMuted, videoHidden: hostVideoHidden });
    }
    if(screenShare)tiles.push({id:'host-screen',name:'Bildschirmfreigabe',video:screenShare.video,muted:!screenShare.audio,videoHidden:false});
    guestsMap.forEach(g => {
      if (g.offAir) return;
      tiles.push({
        id: g.id,
        name: g.name,
        video: g.video,
        muted: Boolean(g.muted || g.selfMuted),
        videoHidden: Boolean(g.selfVideoHidden || g.hostVideoHidden)
      });
    });
    return tiles;
  }

  function drawGridBlock(tileList, ox, oy, W, H) {
    const count = tileList.length;
    if (!count) return;
    let cols = 1;
    if (count === 1) cols = 1;
    else if (count === 2) cols = 2;
    else if (count <= 4) cols = 2;
    else if (count <= 6) cols = 3;
    else if (count <= 9) cols = 3;
    else if (count <= 12) cols = 4;
    else if (count <= 16) cols = 4;
    else cols = 5;
    const rows = Math.ceil(count / cols);
    const cellH = H / rows;
    tileList.forEach((tile, i) => {
      const row = Math.floor(i / cols);
      const col = i % cols;
      const isLastRow = row === rows - 1;
      const itemsInRow = isLastRow ? (count - row * cols) : cols;
      const rowCellW = W / cols;
      const rowOffsetX = isLastRow && itemsInRow < cols ? (W - itemsInRow * rowCellW) / 2 : 0;
      drawCover(tile.video, ox + rowOffsetX + col * rowCellW, oy + row * cellH, rowCellW, cellH, tile.name, tile.muted, tile.videoHidden);
    });
  }

  function drawRoundedRect(x, y, w, h, r) {
    const rad = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }

  function wrapCanvasText(text, maxW, maxLines) {
    const words = String(text || '').split(/\s+/).filter(Boolean);
    const lines = [];
    let cur = '';
    for (const word of words) {
      const test = cur ? (cur + ' ' + word) : word;
      if (ctx.measureText(test).width <= maxW) {
        cur = test;
      } else {
        if (cur) lines.push(cur);
        cur = word;
        if (lines.length >= maxLines - 1) break;
      }
    }
    if (cur && lines.length < maxLines) lines.push(cur);
    return lines;
  }

  const recordButton = root.querySelector('[data-webm-record]');
  const recordStatus = root.querySelector('[data-webm-status]');
  let webmRecorder;
  const recordingLimit = 256 * 1024 * 1024;
  recordButton?.addEventListener('click', async () => {
    if (webmRecorder) {
      if (webmRecorder.state === 'recording') webmRecorder.stop();
      return;
    }
    if (peer?.connectionState !== 'connected' || !canvas?.captureStream) {
      recordStatus.textContent = 'Starte zuerst die Browser-Übertragung.';
      return;
    }
    const mimeType = ['video/webm;codecs=vp8,opus', 'video/webm'].find(
      type => window.MediaRecorder?.isTypeSupported(type));
    if (!mimeType || !audioDest) {
      recordStatus.textContent = 'WebM-Aufnahme ist in diesem Browser nicht verfügbar.';
      return;
    }
    const track = canvas.captureStream(20).getVideoTracks()[0];
    const input = new MediaStream([track, ...audioDest.stream.getAudioTracks()]);
    const chunks = [];
    let bytes = 0;
    let failed = false;
    try {
      const recorder = new MediaRecorder(input, {mimeType, videoBitsPerSecond: 850000, audioBitsPerSecond: 64000});
      webmRecorder = recorder;
      recorder.ondataavailable = ({data}) => {
        if (!data.size) return;
        chunks.push(data);
        bytes += data.size;
        if (bytes >= recordingLimit && recorder.state === 'recording') recorder.stop();
      };
      recorder.onerror = () => { failed = true; };
      recorder.onstop = async () => {
        track.stop();
        recordButton.disabled = true;
        recordButton.textContent = '⏺ WebM';
        const recording = new Blob(chunks, {type: 'video/webm'});
        chunks.length = 0;
        try {
          if (failed || !recording.size) throw new Error('Die Aufnahme wurde unterbrochen.');
          recordStatus.textContent = 'Aufnahme wird privat gespeichert …';
          const response = await fetch(apiPrefix + '/api/videos/upload?ext=webm&livestream=1&channel_id=' + channelId,
            {method: 'POST', body: recording});
          if (!response.ok) {
            const result = await response.json().catch(() => ({}));
            throw new Error(result.detail || 'Upload fehlgeschlagen (HTTP ' + response.status + ').');
          }
          const archive = document.createElement('a');
          archive.href = apiPrefix + '/studio?tab=livestreams';
          archive.textContent = 'Livestreams';
          recordStatus.replaceChildren('Privat gespeichert unter ', archive, '.');
        } catch (error) {
          recordStatus.textContent = error.message + ' ';
          if (recording.size) {
            const download = document.createElement('a');
            download.href = URL.createObjectURL(recording);
            download.download = 'livestream.webm';
            download.textContent = 'WebM herunterladen';
            recordStatus.append(download);
          }
        } finally {
          webmRecorder = null;
          recordButton.disabled = false;
        }
      };
      recorder.start(1000);
      const previousDownload = recordStatus.querySelector('a[download]');
      if (previousDownload) URL.revokeObjectURL(previousDownload.href);
      recordButton.textContent = '⏹ Aufnahme';
      recordStatus.textContent = 'WebM-Aufnahme läuft.';
    } catch (error) {
      track.stop();
      webmRecorder = null;
      recordStatus.textContent = 'Aufnahme konnte nicht gestartet werden.';
    }
  });

  const musicPanel=document.createElement('dialog');
  musicPanel.setAttribute('aria-label','Hintergrundmusik');
  musicPanel.style.cssText='position:fixed;inset:0 0 0 auto;margin:0;width:min(420px,100vw);height:100dvh;max-height:100dvh;box-sizing:border-box;padding:22px;border:1px solid #455065;background:#171c27;color:white;overflow:auto';
  musicPanel.innerHTML='<header class="dialog-head"><h2>Hintergrundmusik</h2><button type="button" aria-label="Schließen" data-close>✕</button></header><label>Titel hochladen<input type="file" multiple accept=".mp3,.wav,.ogg,.m4a"></label><p data-upload-state role="status"></p><label>SAL Music durchsuchen<input type="search" data-track-search maxlength="100" placeholder="Titel oder Künstler"></label><div data-track-results aria-live="polite"></div><label>Playlist<select size="7" style="width:100%" aria-label="Musiktitel"></select></label><div class="live-toolbar"><button type="button" data-prev>⏮ Zurück</button><button type="button" data-play>▶ Play</button><button type="button" data-next>Weiter ⏭</button><button type="button" data-clear>Playlist leeren</button></div><label>Wiederholen<select data-repeat><option value="none">Aus</option><option value="one">Loop · Titel</option><option value="all">Loop · Playlist</option></select></label><label>Musiklautstärke<input type="range" min="0" max="100" value="25"></label><p data-state role="status"></p>';
  root.append(musicPanel);
  const musicGet=s=>musicPanel.querySelector(s),musicList=musicGet('select[size]'),musicPlayer=new Audio();
  const musicApi=apiPrefix+'/studio/live/music/'+channelId;
  let musicSource=null,musicGain=null,currentMusic='';
  function musicStatus(text){musicGet('[data-state]').textContent=text}
  const musicDock = root.querySelector('[data-music-dock]');
  function syncMusicControls(){
    const available=musicList.options.length>0;
    for(const selector of ['[data-prev]','[data-next]','[data-play]','[data-clear]'])musicGet(selector).disabled=!available;
    const isPlaying = !musicPlayer.paused;
    musicGet('[data-play]').textContent = isPlaying ? '⏸ Pause' : '▶ Play';
    if (musicDock) {
      const showDock = available || isPlaying || Boolean(currentMusic);
      musicDock.hidden = !showDock;
      const selTitle = musicList.selectedOptions[0]?.textContent || 'Kein Titel ausgewählt';
      const titleEl = musicDock.querySelector('[data-music-dock-title]');
      if (titleEl) titleEl.textContent = isPlaying ? ('▶ ' + selTitle) : selTitle;
      const dPlay = musicDock.querySelector('[data-music-dock-play]');
      if (dPlay) { dPlay.textContent = isPlaying ? '⏸' : '▶'; dPlay.disabled = !available; }
      const dPrev = musicDock.querySelector('[data-music-dock-prev]');
      if (dPrev) dPrev.disabled = !available;
      const dNext = musicDock.querySelector('[data-music-dock-next]');
      if (dNext) dNext.disabled = !available;
      const dVol = musicDock.querySelector('[data-music-dock-vol]');
      if (dVol) dVol.value = musicGet('[type=range]').value;
    }
  }
  async function loadMusic(){
    const res=await fetch(musicApi,{cache:'no-store'});if(!res.ok)throw Error('Playlist nicht verfügbar.');
    const {tracks}=await res.json(),selected=musicList.value;
    musicList.replaceChildren(...tracks.map(t=>new Option(t.title,t.track_key)));
    if(tracks.length)musicList.value=tracks.some(t=>t.track_key===selected)?selected:tracks[0].track_key;
    syncMusicControls();
  }
  async function playMusic(){
    if(!musicList.value)return;
    try{
      if(!ensureAudioMixer())throw Error('Audiomixer nicht verfügbar.');
      if(!musicSource){
        musicSource=audioCtx.createMediaElementSource(musicPlayer);musicGain=audioCtx.createGain();musicMonitor=audioCtx.createGain();
        musicSource.connect(musicGain);musicGain.connect(audioDest);musicGain.connect(musicMonitor);musicMonitor.connect(audioCtx.destination);
      }
      musicGain.gain.value=Number(musicGet('[type=range]').value)/100;
      musicMonitor.gain.value=hostSpeakerMuted?0:hostMonitorVolVal;
      if(currentMusic!==musicList.value){currentMusic=musicList.value;musicPlayer.src=musicApi+'/'+encodeURIComponent(currentMusic)}
      await musicPlayer.play();musicStatus('Läuft: '+musicList.selectedOptions[0].textContent);
    }catch(err){musicStatus(err.message)}
    syncMusicControls();
  }
  function skipMusic(step,automatic=false){
    const count=musicList.length;if(!count)return;
    const i=Array.from(musicList.options).findIndex(opt=>opt.value===currentMusic);
    const next=i+step;
    if(automatic && next>=count && musicGet('[data-repeat]').value!=='all'){musicStatus('Playlist beendet.');syncMusicControls();return}
    musicList.selectedIndex=(next+count)%count;playMusic();
  }
  root.querySelectorAll('[data-studio-music-open]').forEach(btn => {
    btn.onclick = async () => {
      musicPanel.showModal(); try { await loadMusic(); } catch (err) { musicStatus(err.message); }
    };
  });
  if (musicDock) {
    musicDock.querySelector('[data-music-dock-play]')?.addEventListener('click', () => {
      if (!musicPlayer.paused && musicList.value === currentMusic) { musicPlayer.pause(); musicStatus('Pausiert.'); syncMusicControls(); }
      else playMusic();
    });
    musicDock.querySelector('[data-music-dock-prev]')?.addEventListener('click', () => skipMusic(-1));
    musicDock.querySelector('[data-music-dock-next]')?.addEventListener('click', () => skipMusic(1));
    musicDock.querySelector('[data-music-dock-vol]')?.addEventListener('input', e => {
      const val = Number(e.target.value);
      musicGet('[type=range]').value = String(val);
      if (musicGain) musicGain.gain.value = val / 100;
    });
  }
  loadMusic().catch(() => {});
  musicGet('[data-close]').onclick=()=>musicPanel.close();
  musicGet('[data-play]').onclick=()=>{if(!musicPlayer.paused && musicList.value===currentMusic){musicPlayer.pause();musicStatus('Pausiert.')}else playMusic()};
  musicGet('[data-prev]').onclick=()=>skipMusic(-1);
  musicGet('[data-next]').onclick=()=>skipMusic(1);
  musicGet('[data-clear]').onclick = async () => {
    if (!confirm('Alle Titel aus dieser Studio-Playlist entfernen?')) return;
    try {
      const response = await fetch(musicApi, {method: 'DELETE'});
      if (!response.ok) throw Error();
      musicPlayer.pause();
      musicPlayer.removeAttribute('src');
      musicPlayer.load();
      currentMusic = '';
      await loadMusic();
      musicStatus('Playlist geleert.');
    } catch { musicStatus('Playlist konnte nicht geleert oder aktualisiert werden.'); }
  };
  const searchResults = musicGet('[data-track-results]');
  let searchTimer, searchVersion = 0;
  musicGet('[data-track-search]').oninput = event => {
    const query = event.target.value.trim(), version = ++searchVersion;
    clearTimeout(searchTimer);
    searchResults.replaceChildren();
    if (!query) return;
    searchTimer = setTimeout(async () => {
      try {
        const response = await fetch('/SALMUSIC/api/search/studio-tracks?q=' + encodeURIComponent(query));
        if (!response.ok) throw Error();
        const tracks = await response.json();
        if (version !== searchVersion) return;
        if (!tracks.length) searchResults.textContent = 'Keine passenden Titel.';
        for (const track of tracks) {
          const label = track.artist + ' – ' + track.title;
          const row = document.createElement('div');
          row.className = 'live-toolbar';
          row.append(document.createTextNode(label));
          for (const play of [false, true]) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = play ? 'Hinzufügen & abspielen' : '+ Hinzufügen';
            button.onclick = async () => {
              button.disabled = true;
              try {
                const body = new URLSearchParams({track_id: track.id, title: label.slice(0,200)});
                const saved = await fetch(musicApi + '/catalog', {method: 'POST', body});
                if (!saved.ok) throw Error();
                const item = await saved.json();
                await loadMusic();
                if (play) { musicList.value = item.track_key; await playMusic(); }
                else musicStatus('Hinzugefügt: ' + label);
              } catch { musicStatus('Titel konnte nicht hinzugefügt oder geladen werden.'); }
              finally { button.disabled = false; }
            };
            row.append(button);
          }
          searchResults.append(row);
        }
      } catch { if (version === searchVersion) searchResults.textContent = 'SAL Music ist nicht erreichbar.'; }
    }, 250);
  };
  musicList.ondblclick=playMusic;
  musicGet('[data-repeat]').onchange=e=>{musicPlayer.loop=e.target.value==='one'};
  musicGet('[type=range]').oninput=e=>{if(musicGain)musicGain.gain.value=Number(e.target.value)/100};
  musicPlayer.onended=()=>skipMusic(1,true);
  musicPlayer.onpause=syncMusicControls;
  musicPlayer.onerror=()=>musicStatus('Dieser Titel konnte nicht abgespielt werden.');
  musicGet('[type=file]').onchange=async e=>{
    const input=e.target,status=musicGet('[data-upload-state]');input.disabled=true;
    try{
      for(const file of input.files){
        status.textContent='Lade '+file.name+' …';const data=new FormData();data.append('file',file);
        const res=await fetch(musicApi,{method:'POST',body:data});
        if(!res.ok)throw Error((await res.json()).detail||'Upload fehlgeschlagen.');
      }
      status.textContent='Upload abgeschlossen.';
    }catch(err){status.textContent=err.message}finally{input.value='';input.disabled=false;try{await loadMusic()}catch(err){musicStatus(err.message)}}
  };
  const contactOverlay = document.createElement('fieldset');
  contactOverlay.innerHTML = `<legend>Einblendung im Browser-Stream</legend>
    <label><input type="checkbox" name="enabled" style="width:auto"> Einblendung anzeigen</label>
    <label>Vorlage<select name="template"><option value="classic">Klassisch · Goldrahmen</option><option value="portrait">Talk-Banner mit Porträt</option><option value="type">Freistehende Schrift</option><option value="card">Talk-Karte</option></select></label>
    <label>Position<select name="position"><option value="0-0">Oben · links</option><option value="1-0">Oben · zentriert</option><option value="2-0">Oben · rechts</option><option value="0-1">Mitte · links</option><option value="1-1">Mitte · zentriert</option><option value="2-1">Mitte · rechts</option><option value="0-2">Unten · links</option><option value="1-2" selected>Unten · zentriert</option><option value="2-2">Unten · rechts</option></select></label>
    <label>Textausrichtung<select name="alignment"><option value="auto">Wie Vorlage</option><option value="left">Linksbündig</option><option value="center">Zentriert</option><option value="right">Rechtsbündig</option></select></label>
    <div data-portrait-options hidden><label>Eigenes rundes Logo<input name="portraitFile" type="file" accept="image/png,image/jpeg,image/webp"></label><button type="button" data-original>Originalporträt verwenden</button><span data-logo-status role="status"></span></div>
    <label>Größe <output data-scale></output><input name="scale" type="range" min="25" max="100" value="100"></label>
    <label>Transparenz <output data-transparency></output><input name="transparency" type="range" min="0" max="100" value="0"></label>
    <canvas aria-label="Gestaltungsvorschau der Einblendung" width="640" height="360" style="width:100%;height:auto;background:repeating-conic-gradient(#293240 0 25%,#364252 0 50%) 0 0/24px 24px"></canvas>
    <label data-brand-field hidden>Künstlername<input name="artist" maxlength="100" value="Empathic Leon"></label>
    <label>Sendungsname<input name="title" maxlength="100" value="Empathic Leon"></label>
    <label>Öffentliche Einwahlnummer<input name="phone" type="tel" maxlength="40" value="030 - 914 586 94"></label>
    <label>Öffentliche E-Mail (optional)<input name="email" type="email" maxlength="100" value="office@empathic-leon.de"></label>
    <label>Webseite<input name="website" maxlength="100" value="www.empathic-leon.de"></label>
    <label>Gäste-Link<input name="guestSite" maxlength="100" value="empathic-room.de"></label>
    <label>Akzentfarbe<input name="color" type="color" value="#ffc46a"></label>`;
  root.querySelector('.live-settings')?.append(contactOverlay);
  const overlayField = name => contactOverlay.querySelector('[name="' + name + '"]');
  const overlayKey = 'sal-contact-overlay:' + channelId;
  const keys=['title','phone','email','color','website','guestSite','template','artist','scale','transparency','position','alignment'];
  const controls=Object.fromEntries(keys.map(key=>[key,overlayField(key)]));
  try {
    const saved = JSON.parse(localStorage.getItem(overlayKey) || '{}');
    for (const key of keys) {
      if (typeof saved[key] === 'string') overlayField(key).value = saved[key];
    }
    if(!controls.template.value)controls.template.value='classic';
    overlayField('enabled').checked = saved.enabled === true;
  } catch (_) {}
  contactOverlay.addEventListener('change', () => {
    try {
      localStorage.setItem(overlayKey, JSON.stringify({
        enabled: overlayField('enabled').checked,
        ...Object.fromEntries(keys.map(key => [key, overlayField(key).value])),
      }));
    } catch (_) {}
  });

  const portraitLogoKey=overlayKey+':portrait';
  let portraitLogo=null,logoVersion=0;
  const logoStatus=contactOverlay.querySelector('[data-logo-status]');
  async function loadPortraitLogo(src,version){
    const image=new Image();image.src=src;await image.decode();
    if(version!==logoVersion)return false;
    portraitLogo=image;refreshDesign();return true;
  }
  overlayField('portraitFile').onchange=async e=>{
    const file=e.target.files[0];if(!file)return;
    const version=++logoVersion;
    try{
      const bitmap=await createImageBitmap(file),thumb=document.createElement('canvas');
      thumb.width=thumb.height=256;const side=Math.min(bitmap.width,bitmap.height);
      thumb.getContext('2d').drawImage(bitmap,(bitmap.width-side)/2,(bitmap.height-side)/2,side,side,0,0,256,256);
      bitmap.close();const src=thumb.toDataURL('image/png');
      if(await loadPortraitLogo(src,version)){
        try{localStorage.setItem(portraitLogoKey,src);logoStatus.textContent='Logo gespeichert.'}
        catch(_){logoStatus.textContent='Logo nur für diese Sitzung übernommen.'}
      }
    }catch(_){if(version===logoVersion)logoStatus.textContent='Bild konnte nicht geladen werden.'}
    e.target.value='';
  };
  contactOverlay.querySelector('[data-original]').onclick=()=>{
    ++logoVersion;portraitLogo=null;refreshDesign();
    try{localStorage.removeItem(portraitLogoKey);logoStatus.textContent='Originalporträt aktiv.'}catch(_){logoStatus.textContent='Originalporträt nur für diese Sitzung aktiv.'}
  };
  const contactArt = new Image();
  contactArt.src = apiPrefix + '/live-contact-overlay.png';
  const portraitArt=new Image();
  portraitArt.src=apiPrefix+'/live-contact-portrait.png';
  const designPreview=contactOverlay.querySelector('canvas');
  function refreshDesign(){
    contactOverlay.querySelector('[data-scale]').value=controls.scale.value+' %';
    contactOverlay.querySelector('[data-transparency]').value=controls.transparency.value+' %';
    contactOverlay.querySelector('[data-brand-field]').hidden=controls.template.value==='classic';
    contactOverlay.querySelector('[data-portrait-options]').hidden=controls.template.value!=='portrait';
    const pen=designPreview.getContext('2d');
    pen.clearRect(0,0,designPreview.width,designPreview.height);
    drawContactOverlay(designPreview.width,designPreview.height,pen,true);
  }
  function drawContactOverlay(W,H,ctx2,previewOnly=false) {
    if(!previewOnly && !overlayField('enabled').checked)return;
    const pen=ctx2||ctx;
    const template=controls.template.value, classic=template==='classic';
    if(classic && !contactArt.naturalWidth)return;
    const w=classic?416:400, h=classic?104:template==='portrait'?173:232;
    const scale=Math.min(W*.96/w,H*(classic ? .95 : .63)/h)*Number(controls.scale.value)/100;
    pen.save();pen.globalAlpha*=1-Number(controls.transparency.value)/100;
    const [col,row]=(controls.position.value||'1-2').split('-').map(Number);
    pen.translate(W*.02+(W*.96-w*scale)*col/2,H*.025+(H*.95-h*scale)*row/2);pen.scale(scale,scale);
    if(!classic){
      const accent=controls.color.value;
      function text(key,y,size,x=200,width=380,color=accent){
        pen.fillStyle=color;pen.textAlign=controls.alignment.value==='auto'?'center':controls.alignment.value;pen.textBaseline='middle';
        if(pen.textAlign==='left')x-=width/2;
        if(pen.textAlign==='right')x+=width/2;
        pen.font='bold '+size+'px "Arial Narrow", sans-serif';
        pen.fillText(controls[key].value.trim(),x,y,width);
      }
      if(template==='portrait'){
        pen.fillStyle=accent;pen.fillRect(44,0,356,38);
        pen.fillStyle='#073552';pen.fillRect(44,38,356,33);
        text('artist',20,27,246,294,'#102537');text('title',55,23,246,294,'white');
        if(portraitLogo || portraitArt.naturalWidth){
          pen.save();pen.beginPath();pen.arc(45,40,40,0,2*Math.PI);pen.clip();
          const unit=portraitArt.naturalWidth/768;
          if(portraitLogo)pen.drawImage(portraitLogo,5,0,80,80);
          else pen.drawImage(portraitArt,23*unit,280*unit,245*unit,245*unit,5,0,80,80);pen.restore();
        }
        pen.shadowColor='#182536';pen.shadowBlur=3;
        text('phone',96,37,200,390,'white');text('email',124,19,200,390,'white');
        text('website',146,20,200,390,'white');text('guestSite',165,15);
      }else if(template==='card'){
        pen.fillStyle=accent;pen.beginPath();pen.roundRect(0,0,w,h,14);pen.fill();
        pen.fillStyle='#eef3f6';pen.fillRect(5,45,390,69);
        text('artist',23,26,200,376,'#112434');text('title',80,43,200,376,'#193b50');
        text('phone',141,34,200,380,'#112434');text('email',174,19,200,378,'#112434');
        text('website',198,19,200,378,'#112434');text('guestSite',218,15,200,378,'#112434');
      }else{
        pen.shadowColor='#142638';pen.shadowBlur=3;
        text('artist',22,38);text('title',66,40);text('phone',119,48);
        text('email',161,23);text('website',192,27);text('guestSite',219,19);
      }
      pen.restore();return;
    }
    const sx=contactArt.naturalWidth/450, sy=contactArt.naturalHeight/252;
    pen.drawImage(contactArt,17*sx,125*sy,416*sx,104*sy,0,0,416,104);
    function field(key,x,y,w,h,size,bold=false,align='left') {
      pen.drawImage(contactArt,(key==='guestSite'?426:219)*sx,(125+y)*sy,2*sx,h*sy,x,y,w,h);
      if(controls.alignment.value!=='auto')align=controls.alignment.value;
      pen.font=(bold?'bold ':'')+size+'px system-ui';pen.textBaseline='middle';pen.textAlign=align;
      pen.fillStyle=overlayField('color').value;
      pen.fillText(overlayField(key).value.trim(),align==='right'?x+w:align==='center'?x+w/2:x,y+h/2,w);
    }
    field('title',45,8,157,24,17,true);
    field('email',9,35,188,16,11,false,'right');
    field('website',9,51,188,16,11,false,'right');
    field('phone',36,70,163,25,19,true);
    field('guestSite',218,72,187,24,17,true);
    pen.restore();
  }

  contactOverlay.addEventListener('input',refreshDesign);
  contactOverlay.addEventListener('change',refreshDesign);
  contactArt.addEventListener('load',refreshDesign);
  portraitArt.addEventListener('load',refreshDesign);
  try{const savedLogo=localStorage.getItem(portraitLogoKey);if(savedLogo)loadPortraitLogo(savedLogo,logoVersion).catch(()=>{})}catch(_){}
  refreshDesign();

  function drawCanvasChatOverlay(W, H) {
    drawContactOverlay(W, H);
    if (!hostChatOverlayEnabled || !canvasChatMessages.length) return;
    ctx.save();
    const maxBoxW = Math.min(660, Math.round(W * 0.52));
    const leftX = 8;
    let cursorY = H - 56; // Platz lassen für das Namensschild unten links
    const minY = Math.round(H * 0.12);
    const platStyles = {
      youtube: { tag: 'YT', bg: '#ff0033' },
      facebook: { tag: 'FB', bg: '#1877f2' },
      twitch: { tag: 'TW', bg: '#9146ff' },
      tiktok: { tag: 'TT', bg: '#18181b' }
    };

    for (let idx = canvasChatMessages.length - 1; idx >= 0; idx--) {
      const m = canvasChatMessages[idx];
      ctx.font = '700 22px system-ui, sans-serif';
      const headerName = (m.username || 'Zuschauer').slice(0, 26);
      const pMeta = platStyles[m.platform] || null;
      const platW = pMeta ? 42 : 0;
      const nameW = ctx.measureText(headerName).width;
      ctx.font = '700 15px system-ui, sans-serif';
      const badgeW = m.badge ? (ctx.measureText(m.badge).width + 20) : 0;
      ctx.font = '600 24px system-ui, sans-serif';
      const innerMaxW = maxBoxW - 32;
      const bodyLines = wrapCanvasText(m.text, innerMaxW, 3);
      const headerW = platW + nameW + (badgeW ? badgeW + 10 : 0);
      const maxLineW = bodyLines.reduce((acc, l) => Math.max(acc, ctx.measureText(l).width), 0);
      const boxW = Math.min(maxBoxW, Math.max(headerW, maxLineW) + 32);
      const lineH = 30;
      const boxH = 14 + 28 + (bodyLines.length * lineH) + 10;
      const boxY = cursorY - boxH;
      if (boxY < minY) break;

      drawRoundedRect(leftX, boxY, boxW, boxH, 14);
      ctx.fillStyle = 'rgba(8, 10, 18, 0.80)';
      ctx.fill();
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.18)';
      ctx.lineWidth = 1.25;
      ctx.stroke();

      let hx = leftX + 16;
      const hy = boxY + 31;
      if (pMeta) {
        drawRoundedRect(hx, boxY + 11, 34, 24, 6);
        ctx.fillStyle = pMeta.bg;
        ctx.fill();
        ctx.fillStyle = '#ffffff';
        ctx.font = '800 13px system-ui, sans-serif';
        ctx.fillText(pMeta.tag, hx + 7, boxY + 28);
        hx += 42;
      }
      ctx.font = '700 22px system-ui, sans-serif';
      ctx.fillStyle = '#fda4af';
      ctx.fillText(headerName, hx, hy);
      hx += nameW + 10;

      if (m.badge) {
        ctx.font = '700 15px system-ui, sans-serif';
        drawRoundedRect(hx, boxY + 11, badgeW, 24, 11);
        ctx.fillStyle = m.isGuest ? '#475569' : '#a82650';
        ctx.fill();
        ctx.fillStyle = '#ffffff';
        ctx.fillText(m.badge, hx + 10, boxY + 28);
      }

      ctx.font = '600 24px system-ui, sans-serif';
      ctx.fillStyle = '#ffffff';
      bodyLines.forEach((line, li) => {
        ctx.fillText(line, leftX + 16, boxY + 62 + li * lineH);
      });

      cursorY = boxY - 10;
    }
    ctx.restore();
  }

  // Coordinates use the output canvas, not the size of the studio preview.
  const sceneOptions={
    stage_solo:{image:'solo',large:1,small:5,light:false},
    stage_duo:{image:'duo',large:2,small:7,light:false},
    stage_light:{image:'light',large:2,small:0,light:true}
  };
  const sceneEditor=document.createElement('details');
  sceneEditor.innerHTML='<summary>Bühnenbild &amp; Fenster bearbeiten</summary><label>Sendungstitel<input data-title maxlength="100"></label><label data-footer-label>Fußzeile<input data-footer maxlength="120"></label><label>Hintergrundbild<input data-background type="file" accept="image/png,image/jpeg,image/webp"></label><button type="button" data-reset="background">Vorlagenhintergrund</button><label>Rundes Logo<input data-logo type="file" accept="image/png,image/jpeg,image/webp"></label><button type="button" data-reset="logo">Vorlagenlogo</button><p role="status"></p><div data-slots></div>';
  root.querySelector('.live-stage-layouts').after(sceneEditor);
  const sceneKey='sal-stage-design:'+channelId;
  let scenePrefs={};
  try{scenePrefs=JSON.parse(localStorage.getItem(sceneKey))||{}}catch(_){}
  const sceneFind=s=>sceneEditor.querySelector(s);
  function saveScenePrefs(){
    try{localStorage.setItem(sceneKey,JSON.stringify(scenePrefs))}
    catch(_){sceneFind('p').textContent='Speicher voll: Änderung gilt nur in diesem Tab.'}
  }
  const sceneImages=new Map();
  function sceneImage(src){
    if(!src)return null;
    if(!sceneImages.has(src)){const image=new Image();image.src=src;sceneImages.set(src,image)}
    const image=sceneImages.get(src);return image.naturalWidth?image:null;
  }
  function sceneSettings(){return scenePrefs[layoutMode]||=( {title:'EMPATHIC TALK',footer:'Schon dabei waren:',slots:[]} )}
  let editorSignature='';
  function updateSceneEditor(tiles){
    const design=sceneOptions[layoutMode];
    sceneEditor.hidden=!design;if(!design){editorSignature='';return}
    const settings=sceneSettings();
    const signature=JSON.stringify([layoutMode,tiles.map(t=>[t.id,t.name]),settings.slots]);
    if(signature===editorSignature)return;editorSignature=signature;
    sceneFind('[data-title]').value=settings.title;sceneFind('[data-footer]').value=settings.footer;
    sceneFind('[data-footer-label]').hidden=!design.light;
    const slots=sceneFind('[data-slots]');slots.replaceChildren();
    for(let i=0;i<design.large+design.small;i++){
      const label=document.createElement('label');
      label.textContent=(i<design.large?'Hauptfenster ':'Gastfenster ')+(i<design.large?i+1:i-design.large+1);
      const select=document.createElement('select');
      select.add(new Option('Automatisch',''));select.add(new Option('Leer lassen','empty'));
      for(const tile of tiles)select.add(new Option(tile.name,tile.id));
      const id=settings.slots[i]||'';
      if(id&&!Array.from(select.options).some(opt=>opt.value===id))select.add(new Option('Teilnehmer offline',id));
      select.value=id;
      select.onchange=()=>{
        if(select.value && select.value!=='empty'){
          const previous=settings.slots.indexOf(select.value);
          if(previous>=0)settings.slots[previous]=id;
        }
        settings.slots[i]=select.value;saveScenePrefs();updateSceneEditor(getActiveTiles());
      };
      label.append(select);slots.append(label);
    }
  }
  for(const key of ['title','footer'])sceneFind('[data-'+key+']').oninput=e=>{sceneSettings()[key]=e.target.value;saveScenePrefs()};
  for(const key of ['background','logo']){
    sceneFind('[data-'+key+']').onchange=async e=>{
      const file=e.target.files[0],settings=sceneSettings();if(!file)return;
      try{
        const bitmap=await createImageBitmap(file),size=key==='logo'?320:1280;
        const ratio=Math.min(1,size/Math.max(bitmap.width,bitmap.height));
        const buffer=document.createElement('canvas');buffer.width=Math.max(1,Math.round(bitmap.width*ratio));buffer.height=Math.max(1,Math.round(bitmap.height*ratio));
        buffer.getContext('2d').drawImage(bitmap,0,0,buffer.width,buffer.height);bitmap.close();
        sceneImages.delete(settings[key]);settings[key]=buffer.toDataURL('image/webp',.84);saveScenePrefs();
      }catch(_){sceneFind('p').textContent='Bild konnte nicht geladen werden.'}
      e.target.value='';
    };
    sceneFind('[data-reset="'+key+'"]').onclick=()=>{const settings=sceneSettings();sceneImages.delete(settings[key]);delete settings[key];saveScenePrefs()};
  }
  function drawStudioScene(W,H,tiles,design){
    const settings=sceneSettings();
    const art=sceneImage(apiPrefix+'/studio/layout-image/'+design.image);
    const background=sceneImage(settings.background);
    ctx.save();
    ctx.fillStyle=design.light?'#9abaca':'#152f40';ctx.fillRect(0,0,W,H);
    if(background){
      const ratio=Math.max(W/background.width,H/background.height);
      ctx.drawImage(background,(W-background.width*ratio)/2,(H-background.height*ratio)/2,background.width*ratio,background.height*ratio);
    }else if(art){
      // Sample an unlettered band of the original artwork for an editable backdrop.
      ctx.drawImage(art,0,0,art.width,art.height*.012,0,0,W,H);
    }
    const header=H*.18,r=header*.41,cx=W*.09,cy=header*.53;
    ctx.fillStyle=design.light?'#10394f':'rgba(8,28,40,.75)';ctx.fillRect(0,0,W,header);
    const logo=sceneImage(settings.logo);
    ctx.save();ctx.beginPath();ctx.arc(cx,cy,r,0,Math.PI*2);ctx.clip();
    if(logo){
      const side=Math.min(logo.width,logo.height);
      ctx.drawImage(logo,(logo.width-side)/2,(logo.height-side)/2,side,side,cx-r,cy-r,2*r,2*r);
    }else if(art){
      const [x,y,size,ref]=design.light?[146,27,125,1152]:design.large===1?[63,11,179,768]:[157,32,120,768];
      const k=art.width/ref;ctx.drawImage(art,x*k,y*k,size*k,size*k,cx-r,cy-r,2*r,2*r);
    }
    ctx.restore();ctx.font='800 '+Math.round(header*.49)+'px system-ui';ctx.textBaseline='middle';ctx.textAlign='left';ctx.fillStyle='#f2f8fb';
    ctx.fillText(settings.title,cx+r+W*.025,cy,W-cx-r-W*.06);
    const automatic=tiles.filter(t=>!settings.slots.includes(t.id)).sort((a,b)=>rank(a)-rank(b));
    function rank(t){return t.id==='host-screen'?-1:t.id==='host'?0:t.id.startsWith('guest-co-')?1:2}
    function slot(i,x,y,w,h){
      const chosen=settings.slots[i];
      const tile=chosen?tiles.find(t=>t.id===chosen):automatic.shift();
      ctx.fillStyle=design.light?'#1a3948':'#7ba7bb';ctx.fillRect(x-2,y-2,w+4,h+4);
      ctx.fillStyle=design.light?'#c6d6de':'#10212c';ctx.fillRect(x,y,w,h);
      if(tile)drawCover(tile.video,x,y,w,h,tile.name,tile.muted,tile.videoHidden);
    }
    const margin=W*.032,gap=W*.015,mainW=(W-2*margin-gap*(design.large-1))/design.large;
    for(let i=0;i<design.large;i++)slot(i,margin+i*(mainW+gap),H*.21,mainW,H*.54);
    const smallW=(W-2*margin-gap*(design.small-1))/Math.max(1,design.small);
    for(let i=0;i<design.small;i++)slot(design.large+i,margin+i*(smallW+gap),H*.79,smallW,H*.18);
    if(design.light){ctx.fillStyle='#173443';ctx.fillRect(margin,H*.8,W-margin*2,H*.15);ctx.fillStyle='#fff';ctx.textAlign='center';ctx.font='600 '+Math.round(H*.055)+'px system-ui';ctx.fillText(settings.footer,W/2,H*.875,W*.89)}
    ctx.restore();
  }
  const clipPanel=root.querySelector('[data-clips-panel]');
  const clip=clipPanel.querySelector('[data-clip-player]'), clips=clipPanel.querySelector('[data-clip-list]');
  const clipGuest=clipPanel.querySelector('[data-clip-guest]'), clipStatus=clipPanel.querySelector('[data-clip-status]');
  let clipAir=false,clipSource,clipGain,clipSearchTimer,clipSearchVersion=0,blackout=false,warning='',overlayImage=null;
  root.querySelector('[data-open-clips]').onclick=()=>{
    clipGuest.replaceChildren(...Array.from(guestsMap,([id,g])=>new Option(g.name,id)));
    clipPanel.showModal();
  };
  function clearClip(){clipAir=false;clip.pause();if(clipGain)clipGain.gain.value=0;clipStatus.textContent='Kamerabild im Programm.'}
  function chooseClip(){clearClip();clip.src=apiPrefix+'/media/'+encodeURIComponent(clips.value)}
  clips.onchange=chooseClip;
  clipPanel.querySelector('[data-clip-search]').oninput=e=>{
    const q=e.target.value.trim(),version=++clipSearchVersion,results=clipPanel.querySelector('[data-clip-results]');
    clearTimeout(clipSearchTimer);results.replaceChildren();if(!q)return;
    clipSearchTimer=setTimeout(async()=>{
      try{
        const res=await fetch(apiPrefix+'/api/search/suggestions?q='+encodeURIComponent(q));
        if(!res.ok)throw Error('Suche nicht verfügbar.');
        const data=await res.json();if(version!==clipSearchVersion)return;
        if(!data.videos.length)results.textContent='Keine Treffer.';
        for(const v of data.videos){
          const b=document.createElement('button');b.type='button';
          if(v.image){const img=document.createElement('img');img.src=v.image;img.width=72;img.alt='';b.append(img)}
          b.append(document.createTextNode(v.title+' · '+v.description));
          b.onclick=()=>{if(!Array.from(clips.options).some(o=>o.value===v.id))clips.add(new Option(v.title,v.id));clips.value=v.id;chooseClip()};
          results.append(b);
        }
      }catch(err){clipStatus.textContent=err.message}
    },200);
  };
  clipPanel.querySelector('[data-clip-air]').onclick=async()=>{
    try{
      if(!clips.value || !ensureAudioMixer())throw Error('Zuerst ein Video wählen und den Audiomixer starten.');
      if(!clipSource){clipSource=audioCtx.createMediaElementSource(clip);clipGain=audioCtx.createGain();clipGain.gain.value=0;clipSource.connect(clipGain);clipGain.connect(audioDest);clipSource.connect(audioCtx.destination)}
      await audioCtx.resume();await clip.play();clipGain.gain.value=1;clipAir=true;clipStatus.textContent='Video im Programm.';
    }catch(err){clipStatus.textContent=err.message}
  };
  clip.onended=clearClip;
  clipPanel.querySelector('[data-clip-clear]').onclick=clearClip;
  clipPanel.querySelector('[data-clip-share]').onclick=async()=>{
    try{if(!clips.value || !guestsMap.has(clipGuest.value))throw Error('Video und verbundenen Gast auswählen.');
      await sendHostSignal(clipGuest.value,'clip',{id:clips.value});clipStatus.textContent='Video an den Gast gesendet.';
    }catch(err){clipStatus.textContent=err.message}
  };
  const bonusImageCache = new Map();
  function getBonusImage(src) {
    if (!src) return null;
    if (bonusImageCache.has(src)) {
      const entry = bonusImageCache.get(src);
      return entry && entry.complete && entry.naturalWidth > 0 ? entry : null;
    }
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.src = src;
    bonusImageCache.set(src, img);
    return null;
  }

  function drawCanvasBonusOverlays(W, H) {
    const st = window.__salLiveBonusState;
    if (!st) return;

    // 1. Countdown direkt ins Video-Canvas zeichnen (sichtbar auf YouTube, Facebook, Gäste & Zuschauer)
    const rem = Math.max(0, Math.floor((Number(st.countdown_ends_at || 0) * 1000 - Date.now()) / 1000));
    if (rem > 0) {
      ctx.save();
      const cardW = Math.min(440, Math.round(W * 0.44));
      const img = getBonusImage(st.countdown_image || '');
      const cardH = img ? 240 : 148;
      const cx = (W - cardW) / 2;
      const cy = (H - cardH) / 2;
      drawRoundedRect(cx, cy, cardW, cardH, 16);
      ctx.fillStyle = 'rgba(10, 12, 18, 0.86)';
      ctx.fill();
      ctx.strokeStyle = 'rgba(225, 29, 72, 0.72)';
      ctx.lineWidth = 2.5;
      ctx.stroke();

      let ty = cy + 28;
      if (img) {
        const iw = Math.min(cardW - 40, 150);
        const ih = Math.round((img.naturalHeight / Math.max(1, img.naturalWidth)) * iw);
        const drawH = Math.min(86, ih);
        const drawW = Math.round((img.naturalWidth / Math.max(1, img.naturalHeight)) * drawH);
        ctx.drawImage(img, (W - drawW) / 2, cy + 16, drawW, drawH);
        ty = cy + drawH + 38;
      }
      ctx.fillStyle = '#fda4af';
      ctx.font = '800 18px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText((st.countdown_text || 'STREAM STARTET IN').slice(0, 44), W / 2, ty, cardW - 30);

      const clock = `${Math.floor(rem / 60)}:${String(rem % 60).padStart(2, '0')}`;
      ctx.fillStyle = '#ffffff';
      ctx.font = '900 54px system-ui, sans-serif';
      ctx.fillText(clock, W / 2, ty + 62);
      ctx.restore();
    }

    // 2. Live-Ticker als flüssige Laufschrift unten im Videobild (für YouTube & Restream)
    const tickerText = String(st.ticker || '').trim();
    if (tickerText) {
      ctx.save();
      const barH = 38;
      const by = H - barH;
      ctx.fillStyle = 'rgba(12, 14, 22, 0.88)';
      ctx.fillRect(0, by, W, barH);
      ctx.fillStyle = '#e11d48';
      ctx.fillRect(0, by, W, 2.5);

      ctx.font = '700 20px system-ui, sans-serif';
      const label = 'LIVE · ';
      const fullText = label + tickerText + '     •     ';
      const textW = Math.max(240, ctx.measureText(fullText).width);
      const speedPxPerSec = 115;
      const offset = ((performance.now() / 1000) * speedPxPerSec) % textW;

      ctx.beginPath();
      ctx.rect(0, by, W, barH);
      ctx.clip();
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      for (let x = -offset; x < W + textW; x += textW) {
        ctx.fillText(fullText, x, by + barH / 2 + 1);
      }
      ctx.restore();
    }
  }

  function drawComposite(){
    if(!ctx||!canvas)return;
    const w=canvas.width,h=canvas.height;
    if(blackout||clipAir){
      ctx.fillStyle='black';ctx.fillRect(0,0,w,h);
      if(!blackout && clip.videoWidth){const scale=Math.min(w/clip.videoWidth,h/clip.videoHeight),vw=clip.videoWidth*scale,vh=clip.videoHeight*scale;ctx.drawImage(clip,(w-vw)/2,(h-vh)/2,vw,vh)}
    }else drawBaseComposite();
    if(overlayImage?.naturalWidth){const size=Math.min(w/4/overlayImage.width,h/4/overlayImage.height);ctx.drawImage(overlayImage,16,16,overlayImage.width*size,overlayImage.height*size)}
    if(warning){ctx.save();ctx.fillStyle='#141414';ctx.fillRect(0,h*.78,w,h*.15);ctx.fillStyle='white';ctx.font='bold '+Math.round(h*.05)+'px sans-serif';ctx.fillText(warning,24,h*.88,w-48);ctx.restore()}
    drawCanvasBonusOverlays(w, h);
  }
  function drawBaseComposite() {
    if (!ctx || !canvas) return;
    const W = canvas.width, H = canvas.height;
    ctx.fillStyle = '#050505';
    ctx.fillRect(0, 0, W, H);

    const tiles = getActiveTiles();
    if(sceneOptions[layoutMode]){drawStudioScene(W,H,tiles,sceneOptions[layoutMode]);drawCanvasChatOverlay(W,H);return}
    if (!tiles.length) return;

    if (tiles.length === 1) {
      drawCover(tiles[0].video, 0, 0, W, H, tiles[0].name, tiles[0].muted, tiles[0].videoHidden);
      drawCanvasChatOverlay(W, H);
      return;
    }

    if (layoutMode === 'duo_bottom' || layoutMode === 'duo_right') {
      const leads = tiles.filter(tile => tile.id === 'host' || tile.id.startsWith('guest-co-'));
      const others = tiles.filter(tile => !leads.includes(tile));
      const side = layoutMode === 'duo_right';
      const width = side && others.length ? W * .73 : W;
      const height = !side && others.length ? H * .72 : H;
      drawGridBlock(leads, 0, 0, width, height);
      if (side) drawGridBlock(others, width, 0, W - width, H);
      else drawGridBlock(others, 0, height, W, H - height);
      drawCanvasChatOverlay(W, H);
      return;
    }
    if (layoutMode === 'host_focus' || layoutMode === 'spotlight') {
      let mainIdx = 0;
      if (layoutMode === 'spotlight' && spotlightId) {
        const idx = tiles.findIndex(t => t.id === spotlightId);
        if (idx >= 0) mainIdx = idx;
      } else if (layoutMode === 'host_focus') {
        const idx = tiles.findIndex(t => t.id === 'host');
        if (idx >= 0) mainIdx = idx;
      }
      const mainTile = tiles[mainIdx];
      const sideTiles = tiles.filter((_, i) => i !== mainIdx);
      const sideCount = sideTiles.length;
      const mainRatio = sideCount <= 4 ? 0.74 : (sideCount <= 8 ? 0.65 : 0.56);
      const mainW = Math.round(W * mainRatio);
      const sideW = W - mainW;
      drawCover(mainTile.video, 0, 0, mainW, H, mainTile.name, mainTile.muted, mainTile.videoHidden);
      if (sideCount <= 4) {
        const slotH = H / sideCount;
        sideTiles.forEach((tile, idx) => {
          drawCover(tile.video, mainW, idx * slotH, sideW, slotH, tile.name, tile.muted, tile.videoHidden);
        });
      } else {
        const sideCols = sideCount <= 8 ? 2 : 3;
        const sideRows = Math.ceil(sideCount / sideCols);
        const cellW = sideW / sideCols;
        const cellH = H / sideRows;
        sideTiles.forEach((tile, idx) => {
          const r = Math.floor(idx / sideCols);
          const c = idx % sideCols;
          drawCover(tile.video, mainW + c * cellW, r * cellH, cellW, cellH, tile.name, tile.muted, tile.videoHidden);
        });
      }
      drawCanvasChatOverlay(W, H);
      return;
    }

    // Standard: Grid (skaliert sauber von 2 bis 21 Kacheln)
    drawGridBlock(tiles, 0, 0, W, H);
    drawCanvasChatOverlay(W, H);
  }

  function syncCanvasVisibility() {
    const hasTiles = Boolean(stream || screenShare) || guestsMap.size > 0;
    if (canvas && hasTiles) {
      placeholder.hidden = true;
      if (stream) {
        preview.hidden = false;
        preview.style.cssText = 'position:fixed;left:-9999px;top:0;width:32px;height:32px;opacity:0.01;pointer-events:none';
      } else {
        preview.hidden = true;
        preview.style.cssText = '';
      }
      canvas.hidden = false;
      if (!drawTimer) drawTimer = setInterval(drawComposite, 40);
      if (start && !peer && !busy) start.disabled = false;
    } else {
      if (drawTimer) { clearInterval(drawTimer); drawTimer = null; }
      if (canvas) canvas.hidden = true;
      preview.hidden = true;
      preview.style.cssText = '';
      placeholder.hidden = false;
      if (start && !stream) start.disabled = true;
    }
    syncStudioOverlayVisuals();
  }

  async function saveLayoutState(mode, spotId) {
    layoutMode = mode;
    if (spotId !== undefined) spotlightId = spotId;
    layoutButtons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.layoutBtn === layoutMode)));
    renderParticipantsBar();
    const fd = new FormData();
    fd.set('layout_mode', layoutMode);
    fd.set('spotlight_id', spotlightId);
    fetch(apiPrefix + '/studio/live/stage/layout', { method: 'POST', credentials: 'same-origin', body: fd }).catch(() => {});
  }

  layoutButtons.forEach(btn => btn.addEventListener('click', () => {
    const mode = btn.dataset.layoutBtn;
    if (mode === 'spotlight' && !spotlightId) {
      const firstGuest = guestsMap.values().next().value;
      spotlightId = firstGuest ? firstGuest.id : 'host';
    }
    saveLayoutState(mode, spotlightId);
  }));

  function syncHostControlButtons() {
    if (hostMicMuteBtn) {
      const hasAudio = Boolean(stream && stream.getAudioTracks().length);
      hostMicMuteBtn.disabled = !hasAudio;
      const micIco = hostMicMuteBtn.querySelector('.live-btn-ico');
      const micLbl = hostMicMuteBtn.querySelector('.live-btn-lbl');
      if (micIco && micLbl) {
        micIco.textContent = hostMuted ? '🔇' : '🎤';
        micLbl.textContent = hostMuted ? 'Stumm' : 'Mikro';
      } else {
        hostMicMuteBtn.textContent = hostMuted ? '🔇 Mikro stumm' : '🎤 Mikro an';
      }
    }
    if (hostVideoHideBtn) {
      hostVideoHideBtn.disabled = !stream;
      const vidIco = hostVideoHideBtn.querySelector('.live-btn-ico');
      const vidLbl = hostVideoHideBtn.querySelector('.live-btn-lbl');
      if (vidIco && vidLbl) {
        vidIco.textContent = hostVideoHidden ? '☕' : '🎥';
        vidLbl.textContent = hostVideoHidden ? 'Pause' : 'Bild';
      } else {
        hostVideoHideBtn.textContent = hostVideoHidden ? '☕ Gleich zurück (Bild aus)' : '📷 Bild an';
      }
    }
  }

  function toggleHostMute() {
    if (!stream || !stream.getAudioTracks().length) return;
    hostMuted = !hostMuted;
    stream.getAudioTracks().forEach(t => { t.enabled = !hostMuted; });
    rebuildAudioRouting();
    syncHostControlButtons();
    renderParticipantsBar();
    drawComposite();
  }

  function toggleHostVideoHidden() {
    if (!stream) return;
    hostVideoHidden = !hostVideoHidden;
    syncHostControlButtons();
    renderParticipantsBar();
    drawComposite();
  }

  function renderParticipantsBar() {
    updateSceneEditor(getActiveTiles());
    if (stageCountChip) {
      stageCountChip.textContent = '👥 ' + guestsMap.size + ' / ' + MAX_STAGE_GUESTS + ' Gäste';
    }
    const stageSummary = root.querySelector('[data-stage-count-summary]');
    if (stageSummary) stageSummary.textContent = guestsMap.size + ' / ' + MAX_STAGE_GUESTS;
    if (!participantsBar) return;
    participantsBar.replaceChildren();

    // Host-Chip mit Selbst-Stummschalten & „Ich bin gleich zurück“ (Bild ausblenden ohne Kamera zu deaktivieren)
    const hostChip = document.createElement('span');
    hostChip.className = 'stage-chip' + (layoutMode === 'spotlight' && spotlightId === 'host' ? ' is-spot' : '');
    const hostTxt = document.createElement('span');
    hostTxt.textContent = '🎙 Host (' + channelTitle + ')';
    const hostSpot = document.createElement('button');
    hostSpot.type = 'button';
    hostSpot.textContent = '🎯 Groß';
    hostSpot.title = 'Host groß anzeigen';
    hostSpot.addEventListener('click', () => saveLayoutState('spotlight', 'host'));
    const hostMuteChipBtn = document.createElement('button');
    hostMuteChipBtn.type = 'button';
    hostMuteChipBtn.textContent = hostMuted ? '🔇' : '🔊';
    hostMuteChipBtn.title = hostMuted ? 'Eigenes Mikrofon wieder einschalten' : 'Dich selbst stummschalten';
    hostMuteChipBtn.disabled = !stream || !stream.getAudioTracks().length;
    hostMuteChipBtn.addEventListener('click', toggleHostMute);
    const hostBrbChipBtn = document.createElement('button');
    hostBrbChipBtn.type = 'button';
    hostBrbChipBtn.textContent = hostVideoHidden ? '☕' : '📷';
    hostBrbChipBtn.title = hostVideoHidden ? 'Eigenes Bild wieder einblenden' : 'Bild ausblenden (Ich bin gleich zurück)';
    hostBrbChipBtn.disabled = !stream;
    hostBrbChipBtn.addEventListener('click', toggleHostVideoHidden);
    hostChip.append(hostTxt, hostSpot, hostMuteChipBtn, hostBrbChipBtn);
    participantsBar.append(hostChip);

    if (!guestsMap.size) {
      const hint = document.createElement('span');
      hint.style.cssText = 'color:#a1a1aa;font-size:12.5px';
      hint.innerHTML = 'Lade bis zu <b>20 Zuschauer</b> im Chat mit <b>„🎙 Ins Live einladen“</b> oder über den <b>Gäste-Tab</b> ein – das Bild teilt sich automatisch.';
      participantsBar.append(hint);
      return;
    }

    if (guestsMap.size >= 2) {
      const allMuted = Array.from(guestsMap.values()).every(g => g.muted);
      const muteAllBtn = document.createElement('button');
      muteAllBtn.type = 'button';
      muteAllBtn.textContent = allMuted ? '🔊 Alle laut' : '🔇 Alle stumm';
      muteAllBtn.style.cssText = 'padding:4px 9px!important;font-size:11.5px!important;border-radius:999px!important';
      muteAllBtn.addEventListener('click', () => {
        const nextMuted = !allMuted;
        guestsMap.forEach(g => { g.muted = nextMuted; });
        rebuildAudioRouting();
        renderParticipantsBar();
      });
      participantsBar.append(muteAllBtn);
    }

    guestsMap.forEach(g => {
      const chip = document.createElement('span');
      chip.className = 'stage-chip' + (layoutMode === 'spotlight' && spotlightId === g.id ? ' is-spot' : '');
      const nameEl = document.createElement('span');
      nameEl.textContent = '👤 ' + g.name;

      const btnSpot = document.createElement('button');
      btnSpot.type = 'button';
      btnSpot.textContent = '🎯 Groß';
      btnSpot.title = g.name + ' groß im Vordergrund zeigen';
      btnSpot.addEventListener('click', () => saveLayoutState('spotlight', g.id));

      const btnMute = document.createElement('button');
      btnMute.type = 'button';
      btnMute.textContent = (g.muted || g.selfMuted) ? '🔇' : '🔊';
      btnMute.title = g.muted ? 'Ton einschalten' : 'Stummschalten';
      btnMute.addEventListener('click', () => {
        g.muted = !g.muted;
        rebuildAudioRouting();
        renderParticipantsBar();
      });

      const volWrap = document.createElement('span');
      volWrap.className = 'stage-chip-vol';
      const volSlider = document.createElement('input');
      volSlider.type = 'range';
      volSlider.min = '0';
      volSlider.max = '200';
      volSlider.step = '5';
      volSlider.value = String(Math.round((g.volume ?? 1) * 100));
      volSlider.title = 'Lautstärke für ' + g.name;
      volSlider.setAttribute('aria-label', 'Lautstärke für ' + g.name);
      const volLbl = document.createElement('span');
      volLbl.textContent = volSlider.value + '%';
      volSlider.addEventListener('input', () => {
        const pct = Math.max(0, Math.min(200, Number(volSlider.value) || 0));
        g.volume = pct / 100;
        volLbl.textContent = pct + '%';
        if (g.gainNode && audioCtx) g.gainNode.gain.setTargetAtTime(g.muted ? 0 : g.volume, audioCtx.currentTime, 0.02);
        if (g.monitorAudio) g.monitorAudio.volume = Math.max(0, Math.min(1, g.volume * (hostSpeakerMuted ? 0 : hostMonitorVolVal)));
      });
      volWrap.append(volSlider, volLbl);

      const btnHide = document.createElement('button');
      btnHide.type = 'button';
      btnHide.textContent = (g.hostVideoHidden || g.selfVideoHidden) ? '☕' : '📷';
      btnHide.title = g.hostVideoHidden ? 'Gast-Bild wieder einblenden' : 'Gast-Bild ausblenden (Ich bin gleich zurück)';
      btnHide.addEventListener('click', () => {
        g.hostVideoHidden = !g.hostVideoHidden;
        renderParticipantsBar();
        drawComposite();
      });

      const btnKick = document.createElement('button');
      btnKick.type = 'button';
      btnKick.textContent = '✕';
      btnKick.title = 'Aus dem Live entfernen';
      btnKick.addEventListener('click', async () => {
        removeGuest(g.id);
        fetch(apiPrefix + '/studio/live/stage/kick/' + encodeURIComponent(g.id), { method: 'POST', credentials: 'same-origin' }).catch(() => {});
      });

      chip.append(nameEl, btnSpot, btnMute, volWrap, btnHide, btnKick);
      participantsBar.append(chip);
    });
  }

  function removeGuest(guestId) {
    const g = guestsMap.get(guestId);
    if (!g) return;
    if (g.audioNode) try { g.audioNode.disconnect(); } catch (_) {}
    if (g.gainNode) try { g.gainNode.disconnect(); } catch (_) {}
    if (g.hostReturnGain) try { g.hostReturnGain.disconnect(); } catch (_) {}
    if (g.guestsReturnGain) try { g.guestsReturnGain.disconnect(); } catch (_) {}
    if (g.pc) try { g.pc.close(); } catch (_) {}
    if (g.video) { g.video.srcObject = null; g.video.remove(); }
    if (g.monitorAudio) { g.monitorAudio.srcObject = null; g.monitorAudio.remove(); }
    guestsMap.delete(guestId);
    earlyIceByGuest.delete(guestId);
    if (spotlightId === guestId) spotlightId = '';
    rebuildAudioRouting();
    renderParticipantsBar();
    syncCanvasVisibility();
  }

  async function sendHostSignal(toId, kind, payload) {
    const fd = new FormData();
    fd.set('participant_id', 'host');
    fd.set('to_id', toId);
    fd.set('kind', kind);
    fd.set('payload', JSON.stringify(payload));
    const res = await fetch(apiPrefix + '/api/live/' + channelId + '/stage/signal', { method: 'POST', credentials: 'same-origin', body: fd });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.detail || ('Host-Signal HTTP ' + res.status));
    }
  }

  const STAGE_ICE_SERVERS = [
    { urls: 'stun:stun.l.google.com:19302' },
    { urls: 'stun:stun1.l.google.com:19302' },
    { urls: 'stun:stun.cloudflare.com:3478' }
  ];

  function waitIceGathering(pc, maxMs = 500) {
    return new Promise(resolve => {
      if (pc.iceGatheringState === 'complete') return resolve();
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener('icegatheringstatechange', onState);
        pc.removeEventListener('icecandidate', onCand);
        resolve();
      };
      const timer = setTimeout(finish, maxMs);
      const onState = () => { if (pc.iceGatheringState === 'complete') finish(); };
      const onCand = ev => {
        if (!ev.candidate || (ev.candidate.candidate && ev.candidate.candidate.includes('typ srflx'))) finish();
      };
      pc.addEventListener('icegatheringstatechange', onState);
      pc.addEventListener('icecandidate', onCand);
    });
  }

  async function handleGuestOffer(guestId, guestName, sdpPayload) {
    removeGuest(guestId);
    ensureAudioMixer();
    const pc = new RTCPeerConnection({ iceServers: STAGE_ICE_SERVERS });
    const videoEl = document.createElement('video');
    videoEl.autoplay = true;
    videoEl.muted = true; // Gemuted damit Autoplay für 2..20 Gäste niemals blockiert wird
    videoEl.playsInline = true;
    // WICHTIG: NIEMALS display:none! Browser pausieren sonst den Video-Decoder (videoWidth bleibt 0).
    videoEl.style.cssText = 'position:fixed;left:-9999px;top:0;width:32px;height:32px;opacity:0.01;pointer-events:none';
    document.body.append(videoEl);

    // Separates <audio>-Element für Host-Monitoring -> aktiviert Hardware-Echo-Cancellation im Browser!
    const monitorAudio = document.createElement('audio');
    monitorAudio.autoplay = true;
    monitorAudio.playsInline = true;
    monitorAudio.style.display = 'none';
    document.body.append(monitorAudio);

    const outDest = audioCtx ? audioCtx.createMediaStreamDestination() : null;
    const hostReturnGain = audioCtx && outDest ? audioCtx.createGain() : null;
    const guestsReturnGain = audioCtx && outDest ? audioCtx.createGain() : null;
    if (hostReturnGain && outDest) hostReturnGain.connect(outDest);
    if (guestsReturnGain && outDest) guestsReturnGain.connect(outDest);
    const queuedEarly = earlyIceByGuest.get(guestId) || [];
    earlyIceByGuest.delete(guestId);
    const guest = {
      id: guestId,
      name: guestName || 'Gast',
      pc,
      stream: new MediaStream(),
      video: videoEl,
      monitorAudio,
      muted: false,
      selfMuted: false,
      selfVideoHidden: false,
      hostVideoHidden: false,
      echoGuard: true,
      volume: 1.0,
      gainNode: null,
      audioNode: null,
      analyser: null,
      analyserBuf: null,
      lastSpokeMs: 0,
      outDest,
      hostReturnGain,
      guestsReturnGain,
      pendingIce: queuedEarly,
      remoteReady: false,
      missCount: 0
    };
    guestsMap.set(guestId, guest);
    syncCanvasVisibility();

    pc.ontrack = ev => {
      const track = ev.track;
      if (!track) return;
      if (!guest.stream.getTracks().includes(track)) {
        guest.stream.addTrack(track);
      }
      if (track.kind === 'video') {
        videoEl.srcObject = new MediaStream([track]);
        const playVideo = () => videoEl.play().catch(() => {});
        videoEl.onloadedmetadata = playVideo;
        videoEl.onloadeddata = playVideo;
        track.onunmute = playVideo;
        playVideo();
      } else if (track.kind === 'audio') {
        monitorAudio.srcObject = new MediaStream([track]);
        monitorAudio.muted = Boolean(guest.muted) || hostSpeakerMuted;
        monitorAudio.volume = Math.max(0, Math.min(1, (guest.volume ?? 1) * (hostSpeakerMuted ? 0 : hostMonitorVolVal)));
        monitorAudio.play().catch(() => {});
        connectGuestAudio(guest);
      }
      syncCanvasVisibility();
      renderParticipantsBar();
    };
    pc.onicecandidate = ev => {
      if (ev.candidate) sendHostSignal(guestId, 'ice', ev.candidate.toJSON()).catch(() => {});
    };
    pc.onconnectionstatechange = () => {
      if (pc.connectionState === 'connected') {
        status.textContent = guest.name + ' ist live verbunden (' + guestsMap.size + ' / ' + MAX_STAGE_GUESTS + ' Gäste)!';
        if (videoEl.srcObject) videoEl.play().catch(() => {});
        if (monitorAudio.srcObject) monitorAudio.play().catch(() => {});
        drawComposite();
      } else if (pc.connectionState === 'closed') {
        removeGuest(guestId);
      }
    };

    // 1. ZUERST Remote Offer setzen (Unified Plan: erstellt passende Transceiver für Video & Audio!)
    await pc.setRemoteDescription(sdpPayload);
    guest.remoteReady = true;
    while (guest.pendingIce.length) {
      const cand = guest.pendingIce.shift();
      await pc.addIceCandidate(cand).catch(() => {});
    }

    // 2. DANACH Rückkanal (Split-Screen Canvas + Mix-Minus Audio) sauber an die vorhandenen Transceiver binden
    const returnStream = new MediaStream();
    const stageVTrack = getStageReturnVideoTrack() || (stream && stream.getVideoTracks()[0]) || null;
    const mixMinusTrack = (outDest && outDest.stream.getAudioTracks()[0]) || null;
    const transceivers = pc.getTransceivers();

    if (stageVTrack) {
      returnStream.addTrack(stageVTrack);
      const vTrans = transceivers.find(t => (t.receiver?.track?.kind || t.sender?.track?.kind) === 'video');
      if (vTrans) {
        if (vTrans.direction === 'recvonly') vTrans.direction = 'sendrecv';
        else if (vTrans.direction === 'inactive') vTrans.direction = 'sendonly';
        await vTrans.sender.replaceTrack(stageVTrack).catch(() => {});
      } else {
        pc.addTrack(stageVTrack, returnStream);
      }
    }
    if (mixMinusTrack) {
      returnStream.addTrack(mixMinusTrack);
      const aTrans = transceivers.find(t => (t.receiver?.track?.kind || t.sender?.track?.kind) === 'audio');
      if (aTrans) {
        if (aTrans.direction === 'recvonly') aTrans.direction = 'sendrecv';
        else if (aTrans.direction === 'inactive') aTrans.direction = 'sendonly';
        await aTrans.sender.replaceTrack(mixMinusTrack).catch(() => {});
      } else {
        pc.addTrack(mixMinusTrack, returnStream);
      }
    }
    rebuildAudioRouting();

    // 3. Answer erstellen & kurz auf ICE-Kandidaten warten (sofort weiter sobald srflx bereit, max 200ms – Rest kommt per Trickle-ICE)
    const answer = await pc.createAnswer();
    await pc.setLocalDescription(answer);
    await waitIceGathering(pc, 200);
    const finalAnswer = pc.localDescription || answer;
    await sendHostSignal(guestId, 'answer', { type: finalAnswer.type, sdp: finalAnswer.sdp });
    renderParticipantsBar();
    syncCanvasVisibility();
    status.textContent = guest.name + ' verbindet sich (' + guestsMap.size + ' / ' + MAX_STAGE_GUESTS + ' Gäste) …';
  }

  async function pollStageSignals() {
    try {
      const res = await fetch(apiPrefix + '/api/live/' + channelId + '/stage/signals?participant_id=host&since=' + lastStageSigId, { credentials: 'same-origin' });
      if (res.ok) {
        const data = await res.json();
        const participantsById = new Map((data.participants || []).map(p => [p.id, p]));
        const namesById = new Map((data.participants || []).map(p => [p.id, p.display_name]));
        const activeIds = new Set((data.participants || []).map(p => p.id));

        // Abgemeldete Gäste nach 3 fehlenden Polls aufräumen (verhindert voreiliges Rauswerfen beim Verbinden)
        for (const [existingId, g] of Array.from(guestsMap.entries())) {
          if (activeIds.has(existingId)) {
            g.missCount = 0;
            const info = participantsById.get(existingId);
            let changed = false;
            if (info && info.display_name && info.display_name !== g.name) { g.name = info.display_name; changed = true; }
            if (info && typeof info.video_hidden === 'number' && Boolean(info.video_hidden) !== g.selfVideoHidden) {
              g.selfVideoHidden = Boolean(info.video_hidden); changed = true;
            }
            if (info && typeof info.self_muted === 'number' && Boolean(info.self_muted) !== g.selfMuted) {
              g.selfMuted = Boolean(info.self_muted); changed = true;
            }
            if (changed) { renderParticipantsBar(); drawComposite(); }
          } else {
            g.missCount = (g.missCount || 0) + 1;
            if (g.missCount >= 3) removeGuest(existingId);
          }
        }

        const latestOfferByGuest = new Map();
        const nonOfferSignals = [];
        for (const sig of data.signals || []) {
          lastStageSigId = Math.max(lastStageSigId, sig.id);
          const payload = JSON.parse(sig.payload || '{}');
          if (sig.kind === 'offer' && payload.sdp) {
            latestOfferByGuest.set(sig.from_id, payload);
          } else {
            nonOfferSignals.push({ sig, payload });
          }
        }
        for (const [fromId, offerPayload] of latestOfferByGuest.entries()) {
          handleGuestOffer(fromId, namesById.get(fromId) || 'Live-Gast', offerPayload).catch(err => {
            if (status) status.textContent = 'Gast-Verbindung fehlgeschlagen: ' + (err?.message || 'Fehler');
          });
        }
        for (const { sig, payload } of nonOfferSignals) {
          if (sig.kind === 'state') {
            const g = guestsMap.get(sig.from_id);
            if (g) {
              if (typeof payload.display_name === 'string' && payload.display_name.trim()) {
                g.name = payload.display_name.trim().slice(0, 60);
              }
              if (typeof payload.video_hidden === 'boolean') g.selfVideoHidden = payload.video_hidden;
              if (typeof payload.self_muted === 'boolean') g.selfMuted = payload.self_muted;
              if (typeof payload.echo_guard === 'boolean') g.echoGuard = payload.echo_guard;
              renderParticipantsBar();
              drawComposite();
            }
          } else if (sig.kind === 'ice' && payload.candidate) {
            const g = guestsMap.get(sig.from_id);
            if (g && g.pc) {
              if (g.remoteReady) g.pc.addIceCandidate(payload).catch(() => {});
              else g.pendingIce.push(payload);
            } else {
              const arr = earlyIceByGuest.get(sig.from_id) || [];
              arr.push(payload);
              earlyIceByGuest.set(sig.from_id, arr);
            }
          }
        }
      } else if (res.status === 401 || res.status === 403) {
        if (status) status.textContent = 'Bühnen-Signaling blockiert (HTTP ' + res.status + ') – bitte Live-Studio neu laden.';
      }
    } catch (_) {}
    stagePollTimer = setTimeout(pollStageSignals, 300);
  }

  // Initiales Layout aus Backend laden & Signaling starten
  fetch(apiPrefix + '/api/live/' + channelId + '/stage/state', { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : null)
    .then(d => {
      if (d && d.layout) {
        layoutMode = d.layout.layout_mode || 'grid';
        updateSceneEditor(getActiveTiles());
        spotlightId = d.layout.spotlight_id || '';
        layoutButtons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.layoutBtn === layoutMode)));
      }
    }).catch(() => {});
  renderParticipantsBar();
  pollStageSignals();

  // --- 7. Webcam-Vorschau, Bildschirm teilen & WHIP-Publishing (sendet zusammengemischtes Canvas + Audio!) ---
  const quotaPill = root.querySelector('[data-live-quota-pill]');
  let quotaTimer = null;

  function renderQuotaPill(q) {
    if (!quotaPill || !q) return;
    if (q.unlimited) {
      quotaPill.textContent = '⏱ Kontingent: Unbegrenzt';
      quotaPill.className = 'live-status-pill is-live';
      return;
    }
    const remMin = Math.floor((q.remaining_seconds || 0) / 60);
    const limMin = Math.floor((q.limit_seconds || 0) / 60);
    quotaPill.textContent = '⏱ ' + remMin + '/' + limMin + ' Min. frei · ' + (q.window_label || '');
    quotaPill.className = 'live-status-pill ' + (q.allowed ? 'is-live' : 'is-private');
  }

  function stopQuotaHeartbeat(sendFinal = false) {
    if (quotaTimer) { clearInterval(quotaTimer); quotaTimer = null; }
    if (sendFinal) {
      const fd = new FormData();
      fd.set('stop', '1');
      fetch(apiPrefix + '/api/live/' + channelId + '/quota/heartbeat', { method: 'POST', body: fd, keepalive: true, credentials: 'same-origin' }).catch(() => {});
    }
  }

  function startQuotaHeartbeat() {
    stopQuotaHeartbeat(false);
    quotaTimer = setInterval(async () => {
      if (!peer) { stopQuotaHeartbeat(false); return; }
      try {
        const res = await fetch(apiPrefix + '/api/live/' + channelId + '/quota/heartbeat', { method: 'POST', credentials: 'same-origin' });
        if (res.status === 401 || res.status === 403) {
          stopAll();
          status.textContent = 'Deine Livestream-Freigabe ist abgelaufen.';
          return;
        }
        if (!res.ok) return;
        const q = await res.json();
        renderQuotaPill(q);
        if (!q.allowed) {
          stopAll();
          status.textContent = q.reason || 'Livestream automatisch beendet (Kontingent oder Zeitfenster abgelaufen).';
        } else if (!q.unlimited && q.remaining_seconds <= 300) {
          status.textContent = '⚠️ Noch ca. ' + Math.max(1, Math.ceil(q.remaining_seconds / 60)) + ' Min. ' +
            (q.free_window_ends_at ? 'im Gratis-Live-Zeitfenster.' : 'Livestream-Kontingent in dieser Woche frei.');
        }
      } catch (_) {}
    }, 30000);
  }

  function closePeer() {
    if (webmRecorder?.state === 'recording') webmRecorder.stop();
    homeDesk?.release();
    stopPhoneMix(true);
    if (peer) pushHostChatOverlayState(hostChatOverlayEnabled, 0);
    stopQuotaHeartbeat(Boolean(peer));
    generation++;
    if (peer) peer.close();
    peer = null;
    if (sessionUrl) fetch(sessionUrl, { method: 'DELETE', keepalive: true }).catch(() => {});
    sessionUrl = '';
  }

  function stopAll() {
    clearClip();blackout=false;warning='';overlayImage=null;
    audioDest?.stream.getAudioTracks().forEach(track=>track.enabled=true);
    endScreenShare();
    musicPlayer.pause();
    closePeer();
    if (hostAudioNode) { try { hostAudioNode.disconnect(); } catch (_) {} hostAudioNode = null; }
    if (stream) stream.getTracks().forEach(track => track.stop());
    stream = null;
    hostMuted = false;
    hostVideoHidden = false;
    preview.srcObject = null;
    start.disabled = guestsMap.size === 0;
    stop.disabled = true;
    previewButton.disabled = false;
    if (screenButton) screenButton.disabled = false;
    syncHostControlButtons();
    rebuildAudioRouting();
    renderParticipantsBar();
    syncCanvasVisibility();
  }

  function setStudioMode(modeName) {
    if (modeName === 'encoder') {
      if(peer && !confirm('Der Wechsel zur Streamingsoftware beendet deinen Browser-Livestream. Fortfahren?'))return;
      stopAll();
    }
    root.querySelectorAll('[data-mode]').forEach(item => item.setAttribute('aria-pressed', String(item.dataset.mode === modeName)));
    root.querySelectorAll('[data-pane]').forEach(item => { item.hidden = item.dataset.pane !== modeName; });
    status.textContent = modeName === 'webcam' ? 'Webcam- & Split-Screen-Modus ausgewählt.' : 'Streamingsoftware-Modus ausgewählt.';
  }
  root.querySelectorAll('[data-mode]').forEach(button => button.addEventListener('click', () => setStudioMode(button.dataset.mode)));
  if (window.innerWidth <= 768 || document.documentElement.classList.contains('sal-video-app')) {
    setStudioMode('webcam');
  }

  const HOST_AUDIO_CONSTRAINTS = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };

  function getHostAudioConstraint() {
    const micId = hostMicSelect?.value || '';
    return micId ? Object.assign({ deviceId: { exact: micId } }, HOST_AUDIO_CONSTRAINTS) : HOST_AUDIO_CONSTRAINTS;
  }

  function getHostVideoConstraint() {
    const camId = hostCamSelect?.value || '';
    return camId
      ? { deviceId: { exact: camId }, width: { ideal: 1280 }, height: { ideal: 720 } }
      : { facingMode: { ideal: facingMode }, width: { ideal: 1280 }, height: { ideal: 720 } };
  }

  async function refreshHostDevices() {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const savedCam = hostCamSelect?.value || (() => { try { return localStorage.getItem('sal-live-host-cam') || ''; } catch (_) { return ''; } })();
      const savedMic = hostMicSelect?.value || (() => { try { return localStorage.getItem('sal-live-host-mic') || ''; } catch (_) { return ''; } })();
      if (hostCamSelect) {
        hostCamSelect.innerHTML = '<option value="">Automatisch (Standardkamera)</option>';
        let idx = 1;
        devices.filter(d => d.kind === 'videoinput').forEach(d => {
          const opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Kamera ' + idx++);
          hostCamSelect.append(opt);
        });
        if (savedCam && Array.from(hostCamSelect.options).some(o => o.value === savedCam)) hostCamSelect.value = savedCam;
      }
      if (hostMicSelect) {
        hostMicSelect.innerHTML = '<option value="">Automatisch (Standardmikrofon)</option>';
        let idx = 1;
        devices.filter(d => d.kind === 'audioinput').forEach(d => {
          const opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Mikrofon ' + idx++);
          hostMicSelect.append(opt);
        });
        if (savedMic && Array.from(hostMicSelect.options).some(o => o.value === savedMic)) hostMicSelect.value = savedMic;
      }
    } catch (_) {}
  }
  refreshHostDevices();
  navigator.mediaDevices?.addEventListener?.('devicechange', refreshHostDevices);

  async function acquireHostCamera() {
    const audioReq = getHostAudioConstraint();
    const videoReq = getHostVideoConstraint();
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: videoReq, audio: audioReq });
      return { media: s, audioOnlyFallback: false };
    } catch (_) {
      try {
        const fbVideo = hostCamSelect?.value ? { deviceId: { exact: hostCamSelect.value } } : true;
        const s = await navigator.mediaDevices.getUserMedia({ video: fbVideo, audio: audioReq });
        return { media: s, audioOnlyFallback: false };
      } catch (err2) {
        try {
          const s = await navigator.mediaDevices.getUserMedia({ video: false, audio: audioReq });
          return { media: s, audioOnlyFallback: true, reason: err2?.message || 'Kamera belegt' };
        } catch (_) {
          const s = await navigator.mediaDevices.getUserMedia({ video: false, audio: HOST_AUDIO_CONSTRAINTS });
          return { media: s, audioOnlyFallback: true, reason: err2?.message || 'Kamera belegt' };
        }
      }
    }
  }

  previewButton.addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    previewButton.disabled = true;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Kamera und Mikrofon benötigen HTTPS und einen unterstützten Browser.');
      const res = await acquireHostCamera();
      stream = res.media;
      preview.srcObject = stream;
      if (stream.getVideoTracks().length) await preview.play().catch(() => {});
      refreshHostDevices();
      connectHostAudio();
      syncCanvasVisibility();
      start.disabled = false;
      stop.disabled = false;
      hostMuted = false;
      hostVideoHidden = false;
      syncHostControlButtons();
      renderParticipantsBar();
      status.textContent = res.audioOnlyFallback
        ? 'Kamera ist belegt (' + res.reason + ') – Mikrofon-Vorschau aktiv! Nutze alternativ „🖥 Bildschirm“ oder wähle eine andere Kamera.'
        : 'Kamera-Vorschau aktiv. Du sendest noch nicht. Eingeladene Gäste werden direkt im Bild gemischt.';
    } catch (error) {
      stopAll();
      status.textContent = 'Kamera oder Mikrofon nicht verfügbar: ' + (error.message || 'Berechtigung prüfen.');
    } finally { busy = false; }
  });

  function endScreenShare(){
    ++screenVersion;
    if(!screenShare)return;
    const share=screenShare;screenShare=null;
    share.audio?.disconnect();
    share.media.getTracks().forEach(t=>t.stop());
    share.video.srcObject=null;share.video.remove();
    screenButton.setAttribute('aria-pressed','false');
    screenButton.title='Bildschirm zusätzlich freigeben';
    renderParticipantsBar();syncCanvasVisibility();
  }
  if(screenButton){
    screenButton.addEventListener('click',async()=>{
      if(screenShare){endScreenShare();status.textContent='Bildschirmfreigabe beendet.';return}
      const version=++screenVersion;screenButton.disabled=true;
      try{
        const media=await navigator.mediaDevices.getDisplayMedia({video:{frameRate:{ideal:30}},audio:true});
        if(version!==screenVersion){media.getTracks().forEach(t=>t.stop());return}
        const video=document.createElement('video');video.muted=true;video.playsInline=true;
        video.style.cssText='position:fixed;left:-9999px;width:32px;height:32px;pointer-events:none';
        root.append(video);video.srcObject=media;
        screenShare={media,video,audio:null};
        media.getVideoTracks()[0].addEventListener('ended',()=>{if(screenShare?.media===media)endScreenShare()},{once:true});
        await video.play();
        if(version!==screenVersion)return;
        if(media.getAudioTracks().length && ensureAudioMixer()){
          screenShare.audio=audioCtx.createMediaStreamSource(new MediaStream(media.getAudioTracks()));
          screenShare.audio.connect(audioDest);
        }
        screenButton.setAttribute('aria-pressed','true');screenButton.title='Bildschirmfreigabe beenden';
        if(!sceneOptions[layoutMode])await saveLayoutState('stage_solo');
        renderParticipantsBar();syncCanvasVisibility();stop.disabled=false;
        status.textContent=screenShare?.audio?'Bildschirm und Freigabeton auf der Bühne.':'Bildschirm auf der Bühne (ohne Freigabeton).';
      }catch(err){
        if(version===screenVersion){endScreenShare();status.textContent='Bildschirmfreigabe nicht gestartet: '+err.message}
      }finally{screenButton.disabled=false}
    });
  }

  hostCamSelect?.addEventListener('change', async () => {
    try { localStorage.setItem('sal-live-host-cam', hostCamSelect.value); } catch (_) {}
    if (!stream || busy) return;
    busy = true;
    try {
      const next = await navigator.mediaDevices.getUserMedia({ video: getHostVideoConstraint(), audio: false });
      const newTrack = next.getVideoTracks()[0];
      if (!newTrack) throw new Error('Kamera liefert kein Bild.');
      stream.getVideoTracks().forEach(t => { stream.removeTrack(t); t.stop(); });
      stream.addTrack(newTrack);
      preview.srcObject = stream;
      await preview.play().catch(() => {});
      drawComposite();
      status.textContent = 'Kamera live gewechselt: ' + (hostCamSelect.selectedOptions[0]?.textContent || 'Kamera');
    } catch (error) {
      status.textContent = 'Kamerawechsel fehlgeschlagen: ' + (error.message || 'Kamera evtl. belegt.');
    } finally { busy = false; }
  });

  hostMicSelect?.addEventListener('change', async () => {
    try { localStorage.setItem('sal-live-host-mic', hostMicSelect.value); } catch (_) {}
    if (!stream || busy) return;
    busy = true;
    try {
      const wasMuted = stream.getAudioTracks().length > 0 && stream.getAudioTracks().every(t => !t.enabled);
      const next = await navigator.mediaDevices.getUserMedia({ video: false, audio: getHostAudioConstraint() });
      const newTrack = next.getAudioTracks()[0];
      if (!newTrack) throw new Error('Mikrofon nicht verfügbar.');
      newTrack.enabled = !hostMuted;
      stream.getAudioTracks().forEach(t => { stream.removeTrack(t); t.stop(); });
      stream.addTrack(newTrack);
      connectHostAudio();
      syncHostControlButtons();
      renderParticipantsBar();
      status.textContent = 'Mikrofon live gewechselt: ' + (hostMicSelect.selectedOptions[0]?.textContent || 'Mikrofon');
    } catch (error) {
      status.textContent = 'Mikrofonwechsel fehlgeschlagen: ' + (error.message || 'Berechtigung prüfen.');
    } finally { busy = false; }
  });

  hostMicMuteBtn?.addEventListener('click', toggleHostMute);
  hostVideoHideBtn?.addEventListener('click', toggleHostVideoHidden);

  if (flipButton) {
    flipButton.addEventListener('click', async () => {
      facingMode = facingMode === 'user' ? 'environment' : 'user';
      if (!stream) {
        status.textContent = (facingMode === 'environment' ? 'Rückkamera' : 'Frontkamera') + ' gewählt – starte jetzt die Vorschau.';
        return;
      }
      if (busy) return;
      busy = true;
      flipButton.disabled = true;
      try {
        const nextCam = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: facingMode }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
        const newVideoTrack = nextCam.getVideoTracks()[0];
        if (!newVideoTrack) throw new Error('Keine zweite Kamera gefunden.');
        const oldTracks = stream.getVideoTracks();
        oldTracks.forEach(t => { stream.removeTrack(t); t.stop(); });
        stream.addTrack(newVideoTrack);
        preview.srcObject = stream;
        await preview.play().catch(() => {});
        status.textContent = 'Kamera gewechselt (' + (facingMode === 'environment' ? 'Rückkamera' : 'Frontkamera') + ').';
      } catch (error) {
        facingMode = facingMode === 'user' ? 'environment' : 'user';
        status.textContent = 'Kamerawechsel nicht möglich: ' + (error.message || 'Nur eine Kamera verfügbar.');
      } finally {
        flipButton.disabled = false;
        busy = false;
      }
    });
  }

  start.addEventListener('click', async () => {
    if ((!stream && !screenShare && !guestsMap.size) || busy) return;
    busy = true;
    start.disabled = true;
    const currentGen = ++generation;
    try {
      const response = await fetch(apiPrefix + '/studio/live/webcam-token', { method: 'POST', credentials: 'same-origin' });
      const tokenData = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(tokenData.detail || 'Webcam-Übertragung konnte nicht autorisiert werden.');
      const { token, path, quota } = tokenData;
      if (quota) renderQuotaPill(quota);
      if (currentGen !== generation) return;

      const connection = new RTCPeerConnection();
      peer = connection;

      // Zusammengemischtes Canvas-Video (inkl. Split-Screen & Layout-Wechsel) + gemischtes Stereo-Audio senden
      let outgoingVideo = null;
      if (canvas && canvas.captureStream) {
        drawComposite();
        const cap = canvas.captureStream(30);
        outgoingVideo = cap.getVideoTracks()[0] || null;
      }
      const vTrack = outgoingVideo || (stream && stream.getVideoTracks()[0]);
      const dest = ensureAudioMixer();
      connectHostAudio();
      guestsMap.forEach(g => connectGuestAudio(g));
      const aTrack = (dest && dest.stream.getAudioTracks()[0]) || (stream && stream.getAudioTracks()[0]);

      const outStream = new MediaStream();
      if (vTrack) {
        outStream.addTrack(vTrack);
        const vSender = connection.addTrack(vTrack, outStream);
        // H.264 bevorzugen, damit MediaMTX sofort HLS für YouTube/Facebook-Restream erzeugen kann
        try {
          const trans = connection.getTransceivers().find(t => t.sender === vSender);
          const caps = RTCRtpSender.getCapabilities && RTCRtpSender.getCapabilities('video');
          if (trans && trans.setCodecPreferences && caps && caps.codecs) {
            const h264 = caps.codecs.filter(c => /h264/i.test(c.mimeType));
            const rest = caps.codecs.filter(c => !/h264/i.test(c.mimeType));
            if (h264.length) trans.setCodecPreferences([...h264, ...rest]);
          }
        } catch (_) {}
      }
      if (aTrack) {
        outStream.addTrack(aTrack);
        connection.addTrack(aTrack, outStream);
      }

      connection.onconnectionstatechange = () => {
        if (currentGen !== generation) return;
        if (connection.connectionState === 'connected') {
          status.textContent = 'Live-Stream aktiv (Split-Screen & Layout-Steuerung live).';
          pushHostChatOverlayState(hostChatOverlayEnabled, hostChatOverlayEnabled ? 1 : 0);
          startQuotaHeartbeat();
        }
        if (['failed', 'disconnected'].includes(connection.connectionState)) {
          stopQuotaHeartbeat(true);
          status.textContent = 'Webcam-Verbindung unterbrochen. Bitte neu starten.';
        }
      };
      await connection.setLocalDescription(await connection.createOffer());
      await new Promise(resolve => {
        if (connection.iceGatheringState === 'complete') return resolve();
        const timer = setTimeout(resolve, 5000);
        connection.addEventListener('icegatheringstatechange', () => { if (connection.iceGatheringState === 'complete') { clearTimeout(timer); resolve(); } });
      });
      if (currentGen !== generation) return;
      const publish = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/sdp', Authorization: 'Bearer ' + token }, body: connection.localDescription.sdp });
      if (!publish.ok) throw new Error('Streamingserver hat die Verbindung abgelehnt (HTTP ' + publish.status + ').');
      const locationHeader = publish.headers.get('Location');
      const createdUrl = locationHeader ? new URL(locationHeader, publish.url).href : '';
      if (currentGen !== generation) { if (createdUrl) fetch(createdUrl, { method: 'DELETE' }).catch(() => {}); return; }
      sessionUrl = createdUrl;
      await connection.setRemoteDescription({ type: 'answer', sdp: await publish.text() });
      status.textContent = 'Webcam verbindet sich …';
    } catch (error) {
      closePeer();
      if (stream || guestsMap.size) start.disabled = false;
      status.textContent = error.message || 'Webcam-Stream fehlgeschlagen.';
    } finally { busy = false; }
  });

  stop.addEventListener('click', () => { if(peer && !confirm('Browser-Livestream wirklich beenden?'))return; stopAll(); status.textContent = 'Webcam und Mikrofon beendet.'; });
  let crewBusy = false;
  const crewTimer = setInterval(async () => {
    if (crewBusy || peer?.connectionState !== 'connected') return;
    crewBusy = true;
    try {
      const invite = guestsCard?.querySelector('[data-guest-invite]')?.value;
      const response = await fetch(apiPrefix + '/api/live/crew/' + channelId + '/exchange', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({guests: Object.fromEntries([...guestsMap].slice(0, 20).map(([id, guest]) => [id, guest.name || id])),
          invite: invite ? new URL(invite, location.origin).pathname : ''}),
      });
      if (!response.ok || peer?.connectionState !== 'connected') return;
      const {commands} = await response.json();
      for (const {action, value} of commands) {
        if(action==='release_host'){stopAll();status.textContent='Die Regie hat die Übertragung beendet.';break}
        if(action==='program_mute'||action==='program_sound'){peer?.getSenders().filter(s=>s.track?.kind==='audio').forEach(s=>s.track.enabled=action==='program_sound');continue}
        if(action==='blackout'||action==='restore_picture'){blackout=action==='blackout';continue}
        if(action==='warning'){warning=value;continue}
        if(action==='image_overlay'){
          overlayImage=null;if(value){const img=new Image();img.crossOrigin='anonymous';img.src=value;overlayImage=img}continue;
        }
        if (['grid','host_focus','duo_bottom','duo_right'].includes(action)) await saveLayoutState(action);
        else if (action === 'focus' && guestsMap.has(value)) await saveLayoutState('spotlight', value);
        else if (['mute','unmute','hide_video','show_video'].includes(action) && guestsMap.has(value)) {
          const guest = guestsMap.get(value);
          if (action === 'mute' || action === 'unmute') guest.muted = action === 'mute';
          else guest.hostVideoHidden = action === 'hide_video';
          rebuildAudioRouting();
          renderParticipantsBar();
          drawComposite();
        }
        else if (action === 'camera') {
          const cameras = [...(hostCamSelect?.options || [])].map(option => option.value).filter(Boolean);
          if (cameras.length > 1 && !busy) {
            const currentCamera = stream?.getVideoTracks()[0]?.getSettings().deviceId || hostCamSelect.value;
            hostCamSelect.value = cameras[(cameras.indexOf(currentCamera) + 1) % cameras.length];
            hostCamSelect.dispatchEvent(new Event('change'));
          } else if (!busy) flipButton?.click();
        }
        else if (action === 'invite') guestsCard?.querySelector('[data-guest-create]')?.click();
        else if ((action === 'guest_on' || action === 'guest_off') && guestsMap.has(value)) {
          guestsMap.get(value).offAir = action === 'guest_off';
          rebuildAudioRouting();
          drawComposite();
        }
        else if (action === 'overlay_on' || action === 'overlay_off') {
          if (hostChatOverlayEnabled !== (action === 'overlay_on')) studioOverlayBtn?.click();
        } else if (action === 'contact_on' || action === 'contact_off') {
          overlayField('enabled').checked = action === 'contact_on';
          drawComposite();
        } else if (action === 'kick' && guestsMap.has(value)) {
          const result = await fetch(apiPrefix + '/studio/live/stage/kick/' + encodeURIComponent(value), {method: 'POST'});
          if (result.ok) removeGuest(value);
        }
      }
    } catch (_) {
      // The local studio remains usable if the control channel is temporarily unavailable.
    } finally { crewBusy = false; }
  }, 2000);
  window.addEventListener('pagehide', () => {
    clearInterval(crewTimer);
    if (stagePollTimer) clearTimeout(stagePollTimer);
    if (echoGateTimer) clearInterval(echoGateTimer);
    guestsMap.forEach(g => { if (g.pc) g.pc.close(); });
    stopAll();
  });
})();
