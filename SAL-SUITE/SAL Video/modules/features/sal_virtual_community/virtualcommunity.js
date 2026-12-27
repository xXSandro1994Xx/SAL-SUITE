(() => {
  if (window.__salVirtualCommunityLoaded) return;
  window.__salVirtualCommunityLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function styleVirtualAuthors(memberMap) {
    if (!memberMap || !memberMap.size) return;

    // 1. Kommentare (.watch-comment)
    document.querySelectorAll('article.watch-comment, .watch-comment, .comment-item').forEach(article => {
      const head = article.querySelector('.comment-head') || article;
      const st = head.querySelector('strong');
      if (!st) return;
      const rawName = (st.textContent || '').replace(/^@/, '').trim();
      const info = memberMap.get(rawName.toLowerCase());
      if (!info) return;

      // Benutzernamen schön als Vornamen darstellen
      if (st.dataset.salVcNamed !== '1') {
        st.dataset.salVcNamed = '1';
        st.textContent = info.first_name;
      }

      // Badge "Virtuelles Mitglied" ergänzen
      if (!head.querySelector('[data-sal-vc-tag]')) {
        const b = document.createElement('span');
        b.className = 'sal-vc-badge';
        b.setAttribute('data-sal-vc-tag', '1');
        b.textContent = '🤖 Virtuelles Mitglied';
        st.insertAdjacentElement('afterend', b);
      }

      // Lokalen SVG-Avatar einsetzen, falls ein Buchstaben-Kreis / Standard-Avatar gerendert wird
      if (info.avatar_url && article.dataset.salVcAv !== '1') {
        article.dataset.salVcAv = '1';
        const av = article.querySelector('.comment-avatar, .avatar, .user-avatar');
        if (av) {
          av.innerHTML = `<img src="${esc(info.avatar_url)}" alt="" style="width:100%;height:100%;object-fit:cover;border-radius:999px;display:block">`;
          av.style.padding = '0';
          av.style.overflow = 'hidden';
        }
      }
    });

    // 2. Live-Chat-Nachrichten
    document.querySelectorAll('[data-live-chat-list] > div, [data-studio-chat-overlay-list] > div').forEach(row => {
      if (row.querySelector('[data-sal-vc-tag]')) return;
      const st = row.querySelector('strong');
      if (!st) return;
      const txt = (st.textContent || '').replace(/:$/, '').replace(/^@/, '').trim();
      const info = memberMap.get(txt.toLowerCase());
      if (!info) return;
      st.textContent = info.first_name + ':';
      const b = document.createElement('span');
      b.className = 'sal-vc-badge';
      b.setAttribute('data-sal-vc-tag', '1');
      b.textContent = 'Virtuelles Mitglied';
      st.insertAdjacentElement('afterend', b);
    });
  }

  function mountVirtualPosts(posts) {
    if (!Array.isArray(posts) || !posts.length) return;
    const main = document.querySelector('main');
    if (!main || document.querySelector('[data-sal-vc-posts]')) return;

    const wrap = document.createElement('section');
    wrap.className = 'sal-vc-posts';
    wrap.setAttribute('data-sal-vc-posts', '1');
    wrap.innerHTML = posts.map(p => `
      <article class="sal-vc-post-card">
        <div style="display:flex;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap">
          <strong>${esc(p.author_title)}</strong>
          <span class="sal-vc-badge">🤖 Virtuelles Mitglied</span>
          <span style="font-size:12px;opacity:.7">· ${esc(p.created_at || '')}</span>
        </div>
        <div style="font-size:14px;line-height:1.45">${esc(p.body)}</div>
      </article>
    `).join('');

    const footer = main.querySelector('footer');
    if (footer) main.insertBefore(wrap, footer);
    else main.appendChild(wrap);
  }

  async function init() {
    const vidHolder = document.querySelector('[data-watch-video-id]');
    const videoId = vidHolder ? vidHolder.dataset.watchVideoId : '';
    const liveChatEl = document.querySelector('[data-live-chat]');
    const channelId = liveChatEl ? (liveChatEl.dataset.channelId || '') : '';

    const params = new URLSearchParams();
    if (videoId) params.set('video_id', videoId);
    if (channelId) params.set('channel_id', channelId);
    if (location.pathname === prefix + '/' || location.pathname === '/') params.set('home', '1');

    try {
      const res = await fetch(`${prefix}/api/virtual-community/tick?${params.toString()}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ok) return;

      const memberMap = new Map();
      if (Array.isArray(data.members)) {
        data.members.forEach(m => {
          const entry = {
            first_name: m.first_name || m.username,
            username: m.username || '',
            avatar_url: m.avatar_file ? `${prefix}/virtual-community/avatars/${encodeURIComponent(m.avatar_file)}` : '',
          };
          if (m.username) memberMap.set(String(m.username).toLowerCase(), entry);
        });
      }

      styleVirtualAuthors(memberMap);
      if (Array.isArray(data.posts) && data.posts.length) {
        mountVirtualPosts(data.posts);
      }

      new MutationObserver(() => styleVirtualAuthors(memberMap)).observe(document.body, {
        childList: true,
        subtree: true,
      });
    } catch (_) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
