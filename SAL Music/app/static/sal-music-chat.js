/* SAL Music — Modernes SAL Chat Dock (Electric Cyan Theme, sitzt sauber über dem Global-Player) */
(() => {
  if (window.__salMusicChatDock) return;
  window.__salMusicChatDock = true;

  const K = 'sal_music_chat_collapsed_v1';
  const W = 'sal_music_chat_wide_v1';

  const SL = String.fromCharCode(47);
  const seg = location.pathname.split(SL)[1] || '';
  const apiPrefix = /^SALMUSIC$/i.test(seg) ? (SL + seg) : '';
  const scriptEl = document.currentScript || document.querySelector('script[data-chat-url]');
  const configuredUrl = (scriptEl && scriptEl.dataset && scriptEl.dataset.chatUrl) || '';
  const base = (configuredUrl || 'https://example.local').replace(/\/*$/, SL);

  const style = document.createElement('style');
  style.textContent = `
    .sal-mc-panel {
      position: fixed;
      top: 0;
      right: 0;
      width: min(410px, 96vw);
      height: calc(100dvh - 86px);
      z-index: 985;
      background: #0b1220;
      border-left: 1px solid rgba(11, 182, 250, 0.28);
      border-bottom: 1px solid rgba(11, 182, 250, 0.24);
      border-bottom-left-radius: 14px;
      box-shadow: -10px 0 36px rgba(0, 0, 0, 0.58);
      display: flex;
      flex-direction: column;
      overflow: hidden;
      transform: translateX(0);
      transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1), width 0.2s ease;
    }
    .sal-mc-panel.is-wide { width: min(760px, 96vw); }
    .sal-mc-panel.is-collapsed { transform: translateX(102%); box-shadow: none; }
    .sal-mc-head {
      height: 48px;
      padding: 0 12px;
      background: linear-gradient(135deg, #063952 0%, #087da9 60%, #0bb6fa 100%);
      color: #ffffff;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-shrink: 0;
    }
    .sal-mc-title { display: flex; align-items: center; gap: 7px; font-weight: 800; font-size: 14px; }
    .sal-mc-actions { display: flex; align-items: center; gap: 6px; }
    .sal-mc-btn {
      width: 30px;
      height: 30px;
      border-radius: 9px;
      border: 1px solid rgba(255, 255, 255, 0.25);
      background: rgba(255, 255, 255, 0.14);
      color: #ffffff;
      cursor: pointer;
      display: inline-grid;
      place-items: center;
      font-size: 13px;
      text-decoration: none;
      padding: 0;
    }
    .sal-mc-btn:hover { background: rgba(255, 255, 255, 0.28); }
    .sal-mc-frame { flex: 1; width: 100%; border: 0; background: #0b1220; }
    .sal-mc-tab {
      position: fixed;
      right: 18px;
      bottom: 98px;
      z-index: 984;
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 11px 18px;
      border: 1px solid rgba(11, 182, 250, 0.45);
      border-radius: 999px;
      background: linear-gradient(135deg, #063952 0%, #087da9 60%, #0bb6fa 100%);
      color: #ffffff;
      font-weight: 800;
      font-size: 13.5px;
      box-shadow: 0 10px 28px rgba(8, 125, 169, 0.45);
      cursor: pointer;
      transition: transform 0.15s, filter 0.15s;
    }
    .sal-mc-tab:hover { transform: translateY(-2px); filter: brightness(1.08); }
    .sal-mc-tab[hidden] { display: none !important; }
    .sal-mc-badge {
      min-width: 20px;
      height: 20px;
      padding: 0 6px;
      border-radius: 999px;
      background: #ffffff;
      color: #063952;
      font-size: 11px;
      font-weight: 800;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .sal-mc-badge[hidden] { display: none !important; }
  `;
  document.head.append(style);

  let collapsed = true;
  let wide = false;
  try {
    collapsed = localStorage.getItem(K) !== '0';
    wide = localStorage.getItem(W) === '1';
  } catch (_) {}

  const tab = document.createElement('button');
  tab.type = 'button';
  tab.className = 'sal-mc-tab';
  tab.innerHTML = '<span>🎵</span><span>SAL Chat</span><span class="sal-mc-badge" data-mc-b hidden>0</span>';

  const panel = document.createElement('aside');
  panel.className = 'sal-mc-panel';
  panel.setAttribute('aria-label', 'SAL Chat');
  panel.innerHTML = `
    <div class="sal-mc-head">
      <div class="sal-mc-title"><span>🎵</span><span>SAL Chat</span></div>
      <div class="sal-mc-actions">
        <button type="button" class="sal-mc-btn" data-mc-w title="Breiter Modus für Video-Calls">⤢</button>
        <a class="sal-mc-btn" href="${base}" target="_blank" rel="noopener" title="Im neuen Tab öffnen">↗</a>
        <button type="button" class="sal-mc-btn" data-mc-c title="Ausblenden">✕</button>
      </div>
    </div>
    <iframe class="sal-mc-frame" data-mc-f allow="camera; microphone; display-capture; autoplay; fullscreen; clipboard-write; storage-access" title="SAL Chat"></iframe>
  `;

  const frame = panel.querySelector('[data-mc-f]');
  let loaded = false;
  let generation = 0;
  const currentProfile = () => document.querySelector('.topbar')?.dataset.chatProfile || '';
  let profile = currentProfile();
  const errorNote = document.createElement('p');
  errorNote.hidden = true;
  const retry = document.createElement('button');
  retry.textContent = 'Erneut versuchen';
  retry.onclick = () => loadFrame();
  errorNote.append('Chat für dieses Profil nicht verfügbar. ', retry);
  panel.append(errorNote);

  function changeProfile(force) {
    const next = currentProfile();
    if (!force && next === profile) return;
    profile = next;
    generation++;
    loaded = false;
    frame.src = 'about:blank';
    errorNote.hidden = true;
    tab.querySelector('[data-mc-b]').hidden = true;
    loadFrame();
  }
  window.addEventListener('focus', () => changeProfile(false));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) changeProfile(false); });
  window.addEventListener('music:chat-context', () => changeProfile(false));
  window.addEventListener('music:profile-selected', () => changeProfile(true));

  async function loadFrame() {
    if (loaded) return;
    loaded = true;
    const version = generation;
    errorNote.hidden = true;
    try {
      const res = await fetch(apiPrefix + SL + 'api' + SL + 'chat-sso-token', {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (res.ok) {
        const data = await res.json();
        if (version !== generation) return;
        if (data && data.authenticated && data.token) {
          const qs = new URLSearchParams({ token: data.token, platform: 'music', theme: 'dark' });
          frame.src = base + 'embed-sso?' + qs.toString();
          return;
        }
      }
    } catch (_) {}
    if (version === generation) {
      loaded = false;
      errorNote.hidden = false;
    }
  }

  function sync() {
    panel.classList.toggle('is-collapsed', collapsed);
    panel.classList.toggle('is-wide', wide);
    tab.hidden = !collapsed;
    loadFrame();
    try {
      localStorage.setItem(K, collapsed ? '1' : '0');
      localStorage.setItem(W, wide ? '1' : '0');
    } catch (_) {}
  }

  tab.onclick = () => { collapsed = false; sync(); };
  panel.querySelector('[data-mc-c]').onclick = () => { collapsed = true; sync(); };
  panel.querySelector('[data-mc-w]').onclick = () => { wide = !wide; sync(); };

  window.addEventListener('message', ev => {
    if (ev.source !== frame.contentWindow || ev.origin !== new URL(base, location.href).origin || !ev.data || ev.data.type !== 'sal-chat-unread') return;
    const n = Number(ev.data.count || 0);
    const b = tab.querySelector('[data-mc-b]');
    b.textContent = n > 99 ? '99+' : String(n);
    b.hidden = n <= 0;
  });

  function mount() {
    document.body.append(tab, panel);
    sync();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
})();
