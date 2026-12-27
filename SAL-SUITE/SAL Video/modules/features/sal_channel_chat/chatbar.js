/* SAL Videos — Modernes SAL Chat Dock (Vollfunktion: Audio/Video Calls, Gruppen, Emoji, Dateien, Status) */
(() => {
  if (window.__salChannelChatLoaded) return;
  window.__salChannelChatLoaded = true;

  const STORAGE_KEY = 'sal_video_chat_dock_collapsed_v2';
  const WIDE_KEY = 'sal_video_chat_dock_wide_v2';

  function resolveChatBaseUrl() {
    const sc = document.currentScript || document.querySelector('script[data-chat-url]');
    const cfg = (sc && sc.dataset && sc.dataset.chatUrl) || '';
    if (cfg) return cfg.replace(/\/*$/, '/');
    return 'https://example.local/';
  }

  function currentTheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  }

  function buildEmbedUrl() {
    const base = resolveChatBaseUrl();
    const qs = new URLSearchParams({ embed: '1', platform: 'video', theme: currentTheme() });
    return `${base}?${qs.toString()}`;
  }

  let collapsed = true;
  let wide = false;
  try {
    collapsed = localStorage.getItem(STORAGE_KEY) !== '0';
    wide = localStorage.getItem(WIDE_KEY) === '1';
  } catch (_) {}

  const edgeTab = document.createElement('button');
  edgeTab.type = 'button';
  edgeTab.className = 'sal-cc-tab';
  edgeTab.setAttribute('aria-label', 'SAL Chat öffnen');
  edgeTab.innerHTML = `<span style="font-size:18px;">💬</span><span>Chat</span><span class="sal-cc-tab-badge" data-cc-badge hidden>0</span>`;

  const panel = document.createElement('aside');
  panel.className = 'sal-cc-panel';
  panel.setAttribute('aria-label', 'SAL Chat');
  panel.innerHTML = `
    <div class="sal-cc-dock-head">
      <div class="sal-cc-dock-title"><span>💬</span><span>SAL Chat</span></div>
      <div class="sal-cc-dock-actions">
        <button type="button" class="sal-cc-icon-btn" data-cc-wide title="Breiter Modus (ideal für Video-Calls)">⤢</button>
        <a class="sal-cc-icon-btn" href="${resolveChatBaseUrl()}" target="_blank" rel="noopener" title="In eigenem Tab öffnen">↗</a>
        <button type="button" class="sal-cc-icon-btn" data-cc-close title="Leiste ausblenden">❯</button>
      </div>
    </div>
    <iframe class="sal-cc-frame" data-cc-frame allow="camera; microphone; display-capture; autoplay; fullscreen; clipboard-write" referrerpolicy="strict-origin-when-cross-origin" title="SAL Chat"></iframe>
  `;

  const frame = panel.querySelector('[data-cc-frame]');
  let frameLoaded = false;

  function resolveApiPrefix() {
    return location.pathname.startsWith('/SALVideos') ? '/SALVideos' : '';
  }

  async function ensureLoaded() {
    if (frameLoaded) return;
    frameLoaded = true;
    try {
      const res = await fetch(`${resolveApiPrefix()}/api/channel-chat/sso-token`, {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (res.ok) {
        const data = await res.json();
        if (data && data.authenticated && data.token) {
          const base = resolveChatBaseUrl();
          const qs = new URLSearchParams({ token: data.token, platform: 'video', theme: currentTheme() });
          frame.src = `${base}embed-sso?${qs.toString()}`;
          return;
        }
      }
    } catch (_) {}
    frame.src = buildEmbedUrl();
  }

  function syncState() {
    panel.classList.toggle('is-collapsed', collapsed);
    panel.classList.toggle('is-wide', wide);
    edgeTab.hidden = !collapsed;
    if (!collapsed) ensureLoaded();
    try {
      localStorage.setItem(STORAGE_KEY, collapsed ? '1' : '0');
      localStorage.setItem(WIDE_KEY, wide ? '1' : '0');
    } catch (_) {}
  }

  edgeTab.onclick = () => { collapsed = false; syncState(); };
  panel.querySelector('[data-cc-close]').onclick = () => { collapsed = true; syncState(); };
  panel.querySelector('[data-cc-wide]').onclick = () => { wide = !wide; syncState(); };

  // Live Unread Badge from embedded SAL Chat
  window.addEventListener('message', ev => {
    if (!ev.data || ev.data.type !== 'sal-chat-unread') return;
    const count = Number(ev.data.count || 0);
    const badge = edgeTab.querySelector('[data-cc-badge]');
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.hidden = count <= 0;
  });

  // Sync Dark/Light Theme changes live into embedded SAL Chat
  const obs = new MutationObserver(() => {
    if (frameLoaded && frame.contentWindow) {
      try {
        frame.contentWindow.postMessage({ type: 'sal-chat-theme', theme: currentTheme() }, '*');
      } catch (_) {}
    }
  });
  obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function mount() {
    document.body.append(edgeTab, panel);
    syncState();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount);
  } else {
    mount();
  }
})();
