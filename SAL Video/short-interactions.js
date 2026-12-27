/* SAL Videos Shorts — Strict Lazy-Loading (max 1-2 Streams), eigenes SAL-Videos Player-Design, SPA-kompatibel */
(() => {
  const apiBase = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  let soundUnlocked = false;
  let activeObserver = null;
  let activeIndex = 0;

  function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '0:00';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function resolveMediaUrl(video) {
    let raw = video.getAttribute('data-src') || '';
    if (!raw) return '';
    if (apiBase === '' && raw.startsWith('/SALVideos/')) {
      raw = raw.slice('/SALVideos'.length);
    }
    return raw;
  }

  function unloadVideo(video) {
    if (!video) return;
    try { video.pause(); } catch (_) {}
    if (video.getAttribute('src')) {
      video.removeAttribute('src');
      try { video.load(); } catch (_) {}
    }
    const frame = video.closest('.short-frame');
    if (frame) {
      frame.classList.remove('is-paused');
      const loader = frame.querySelector('[data-short-loader]');
      if (loader) loader.hidden = true;
    }
  }

  function syncPlayerUI(card) {
    const video = card.querySelector('video');
    const frame = card.querySelector('.short-frame');
    if (!video || !frame) return;
    const playBtn = frame.querySelector('[data-short-playbtn]');
    const muteBtn = frame.querySelector('[data-short-mutebtn]');
    const soundBtn = frame.querySelector('.short-sound');
    const timeEl = frame.querySelector('[data-short-time]');
    const seekEl = frame.querySelector('[data-short-seek]');
    const paused = video.paused;
    frame.classList.toggle('is-paused', paused);
    if (playBtn) playBtn.textContent = paused ? '▶' : '⏸';
    if (muteBtn) muteBtn.textContent = video.muted ? '🔇' : '🔊';
    if (soundBtn) soundBtn.hidden = !video.muted;
    if (timeEl) timeEl.textContent = fmtTime(video.currentTime) + ' / ' + fmtTime(video.duration || 0);
    if (seekEl && Number.isFinite(video.duration) && video.duration > 0 && document.activeElement !== seekEl) {
      seekEl.value = String(Math.round((video.currentTime / video.duration) * 1000));
    }
  }

  async function activateCard(cards, targetIdx) {
    activeIndex = targetIdx;
    // Alle weiter entfernten Videos entladen -> maximal 1 aktiver Stream, kein Hängen oder Container-Absturz!
    cards.forEach((c, i) => {
      const v = c.querySelector('video');
      if (!v) return;
      if (i === targetIdx) {
        const wanted = resolveMediaUrl(v);
        if (wanted && v.getAttribute('src') !== wanted) {
          v.preload = 'auto';
          v.src = wanted;
          try { v.load(); } catch (_) {}
        }
        v.muted = !soundUnlocked;
        const loader = c.querySelector('[data-short-loader]');
        if (loader && v.readyState < 3) loader.hidden = false;
        v.play().then(() => {
          syncPlayerUI(c);
        }).catch(() => {
          v.muted = true;
          v.play().catch(() => {}).finally(() => syncPlayerUI(c));
        });
      } else if (i === targetIdx + 1) {
        // Nur nächstes Short pausieren (ohne komplettes Auto-Streamen)
        try { v.pause(); } catch (_) {}
        syncPlayerUI(c);
      } else {
        unloadVideo(v);
      }
    });
  }

  async function loadComments(card) {
    const list = card.querySelector('[data-comment-list]');
    const status = card.querySelector('[data-comment-status]');
    if (!list || !status) return;
    try {
      const response = await fetch(apiBase + '/api/shorts/' + card.dataset.shortId + '/comments', {credentials: 'same-origin', cache: 'no-store'});
      if (!response.ok) throw new Error('Kommentare konnten nicht geladen werden.');
      const data = await response.json();
      list.replaceChildren();
      status.textContent = data.comments.length ? '' : 'Noch keine Kommentare. Schreib den ersten!';
      const nodes = new Map();
      for (const comment of data.comments) {
        const article = document.createElement('article');
        const author = document.createElement('strong');
        const body = document.createElement('p');
        const replies = document.createElement('div');
        replies.className = 'short-replies';
        author.textContent = comment.author;
        body.textContent = comment.body;
        const head = document.createElement('div');
        head.style.cssText = 'display:flex;align-items:center;gap:8px';
        const avatar = document.createElement(comment.avatar_url ? 'img' : 'span');
        avatar.style.cssText = 'width:32px;height:32px;border-radius:50%;object-fit:cover;display:inline-grid;place-items:center;background:#e2e8f0;color:#334155;flex:none;font-weight:700;font-size:13px';
        if (comment.avatar_url) { avatar.src = comment.avatar_url; avatar.alt = ''; avatar.onerror = () => { avatar.hidden = true; }; }
        else avatar.textContent = (comment.author || '?').slice(0, 1).toUpperCase();
        head.append(avatar, author);
        article.append(head, body);
        if (card.querySelector('[data-short-comment-form]')) {
          const reply = document.createElement('button');
          reply.type = 'button';
          reply.textContent = 'Antworten';
          reply.dataset.shortReply = comment.id;
          reply.dataset.author = comment.author;
          article.append(reply);
        }
        article.append(replies);
        nodes.set(comment.id, replies);
        (nodes.get(comment.parent_id) || list).append(article);
      }
      const btnCount = card.querySelector('[data-short-comments] .sa-lbl');
      if (btnCount) btnCount.textContent = data.comments.length;
      const headCount = card.querySelector('[data-comment-count]');
      if (headCount) headCount.textContent = data.comments.length;
      card.dataset.commentsLoaded = 'true';
    } catch (error) {
      status.textContent = error.message;
    }
  }

  function initShortsFeed() {
    if (activeObserver) {
      try { activeObserver.disconnect(); } catch (_) {}
      activeObserver = null;
    }
    const feed = document.querySelector('.short-feed');
    const cards = [...document.querySelectorAll('.short-feed-item[data-short-id]')];
    if (!feed || !cards.length) return;

    activeObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const card = entry.target;
        const idx = cards.indexOf(card);
        if (idx >= 0) {
          activateCard(cards, idx);
          try {
            const url = new URL(location.href);
            if (url.searchParams.get('start') !== card.dataset.shortId) {
              url.searchParams.set('start', card.dataset.shortId);
              history.replaceState(history.state, '', url.href);
            }
          } catch (_) {}
        }
      }
    }, {root: feed, threshold: 0.65});

    cards.forEach((card, idx) => {
      const video = card.querySelector('video');
      const frame = card.querySelector('.short-frame');
      const loader = card.querySelector('[data-short-loader]');
      const seekEl = card.querySelector('[data-short-seek]');
      if (video && !video.dataset.shortBound) {
        video.dataset.shortBound = '1';
        video.volume = 1;
        video.addEventListener('waiting', () => { if (loader) loader.hidden = false; });
        video.addEventListener('canplay', () => { if (loader) loader.hidden = true; syncPlayerUI(card); });
        video.addEventListener('playing', () => { if (loader) loader.hidden = true; syncPlayerUI(card); });
        video.addEventListener('pause', () => syncPlayerUI(card));
        video.addEventListener('timeupdate', () => syncPlayerUI(card));
        video.addEventListener('loadedmetadata', () => syncPlayerUI(card));
        video.addEventListener('volumechange', () => {
          if (!video.muted) soundUnlocked = true;
          syncPlayerUI(card);
        });
        video.addEventListener('error', () => {
          if (loader) loader.hidden = true;
          if (video.src && video.src.includes('/SALVideos/media/') && !video.dataset.retriedRoot) {
            video.dataset.retriedRoot = '1';
            video.src = video.src.replace('/SALVideos/media/', '/media/');
            video.load();
            video.play().catch(() => {});
          }
        });
      }
      if (seekEl && !seekEl.dataset.shortBound) {
        seekEl.dataset.shortBound = '1';
        seekEl.addEventListener('input', () => {
          if (video && Number.isFinite(video.duration) && video.duration > 0) {
            video.currentTime = (Number(seekEl.value) / 1000) * video.duration;
            syncPlayerUI(card);
          }
        });
      }
      activeObserver.observe(card);
    });

    activateCard(cards, 0);
  }

  function scrollToShort(delta) {
    const cards = [...document.querySelectorAll('.short-feed-item[data-short-id]')];
    if (!cards.length) return;
    const next = Math.max(0, Math.min(cards.length - 1, activeIndex + delta));
    if (cards[next]) cards[next].scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  if (!window.__salShortDelegationBound) {
    window.__salShortDelegationBound = true;

    document.addEventListener('keydown', e => {
      if (!document.querySelector('.short-feed')) return;
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes((e.target && e.target.tagName) || '')) return;
      if (e.key === 'ArrowDown') { e.preventDefault(); scrollToShort(1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); scrollToShort(-1); }
      else if (e.key === ' ') {
        e.preventDefault();
        const cards = [...document.querySelectorAll('.short-feed-item[data-short-id]')];
        const v = cards[activeIndex]?.querySelector('video');
        if (v) { if (v.paused) v.play().catch(() => {}); else v.pause(); }
      } else if (e.key === 'm' || e.key === 'M') {
        const cards = [...document.querySelectorAll('.short-feed-item[data-short-id]')];
        const v = cards[activeIndex]?.querySelector('video');
        if (v) { v.muted = !v.muted; soundUnlocked = !v.muted; }
      }
    });

    document.addEventListener('click', async event => {
      const prevBtn = event.target.closest('[data-short-prev]');
      if (prevBtn) { scrollToShort(-1); return; }
      const nextBtn = event.target.closest('[data-short-next]');
      if (nextBtn) { scrollToShort(1); return; }

      const togglePlay = event.target.closest('[data-short-toggle], [data-short-playbtn]');
      if (togglePlay) {
        const card = togglePlay.closest('[data-short-id]');
        const video = card?.querySelector('video');
        if (video) {
          if (video.paused) video.play().catch(() => {});
          else video.pause();
          syncPlayerUI(card);
        }
        return;
      }

      const muteToggle = event.target.closest('[data-short-mutebtn], .short-sound');
      if (muteToggle) {
        const card = muteToggle.closest('[data-short-id]');
        const video = card?.querySelector('video');
        if (video) {
          video.muted = muteToggle.classList.contains('short-sound') ? false : !video.muted;
          soundUnlocked = !video.muted;
          if (video.paused) video.play().catch(() => {});
          syncPlayerUI(card);
        }
        return;
      }

      const fsBtn = event.target.closest('[data-short-fs]');
      if (fsBtn) {
        const frame = fsBtn.closest('.short-frame');
        if (frame) {
          if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
          else frame.requestFullscreen?.().catch(() => {});
        }
        return;
      }

      const openComments = event.target.closest('[data-short-comments]');
      const closeComments = event.target.closest('[data-short-comments-close]');
      if (openComments || closeComments) {
        const card = (openComments || closeComments).closest('[data-short-id]');
        if (!card) return;
        const panel = card.querySelector('.short-comment-panel');
        const opening = !!openComments && panel.hidden;
        document.querySelectorAll('.short-comment-panel').forEach(item => { item.hidden = true; });
        panel.hidden = !opening;
        if (opening && !card.dataset.commentsLoading) {
          card.dataset.commentsLoading = 'true';
          loadComments(card).finally(() => { delete card.dataset.commentsLoading; });
        }
        return;
      }

      const share = event.target.closest('[data-short-share]');
      const dialog = document.getElementById('short-share-dialog');
      if (share && dialog) {
        const url = new URL(location.pathname, location.origin);
        url.searchParams.set('start', share.closest('[data-short-id]').dataset.shortId);
        const value = url.href, encoded = encodeURIComponent(value);
        dialog.querySelector('[data-share-url]').value = value;
        dialog.querySelector('[data-share-whatsapp]').href = 'https://wa.me/?text=' + encoded;
        dialog.querySelector('[data-share-facebook]').href = 'https://www.facebook.com/sharer/sharer.php?u=' + encoded;
        dialog.querySelector('[data-share-x]').href = 'https://twitter.com/intent/tweet?url=' + encoded;
        dialog.querySelector('[data-share-email]').href = 'mailto:?body=' + encoded;
        dialog.querySelector('[data-share-status]').textContent = '';
        dialog.showModal();
        return;
      }
      if (dialog && event.target.closest('[data-share-close]')) { dialog.close(); return; }
      if (dialog && event.target.closest('[data-share-copy]')) {
        const input = dialog.querySelector('[data-share-url]');
        try { await navigator.clipboard.writeText(input.value); dialog.querySelector('[data-share-status]').textContent = '✓ Link kopiert.'; }
        catch (_) { input.focus(); input.select(); dialog.querySelector('[data-share-status]').textContent = 'Bitte den markierten Link kopieren.'; }
        return;
      }

      const reply = event.target.closest('[data-short-reply]');
      const cancel = event.target.closest('[data-reply-cancel]');
      if (reply || cancel) {
        const card = (reply || cancel).closest('[data-short-id]');
        const form = card?.querySelector('[data-short-comment-form]');
        if (!form) return;
        form.elements.parent_id.value = reply ? reply.dataset.shortReply : '0';
        const bar = form.querySelector('[data-reply-bar]');
        const target = form.querySelector('[data-reply-target]');
        if (target) target.textContent = reply ? 'Antwort an ' + reply.dataset.author : '';
        if (bar) bar.hidden = !reply;
        form.elements.body.focus();
        return;
      }

      const button = event.target.closest('[data-short-vote]');
      if (!button || button.disabled) return;
      const card = button.closest('[data-short-id]');
      const buttons = [...card.querySelectorAll('[data-short-vote]')];
      const message = card.querySelector('[data-short-status]');
      buttons.forEach(item => item.disabled = true);
      try {
        const data = new FormData();
        data.set('value', button.dataset.shortVote);
        const response = await fetch(apiBase + '/interactions/video/' + card.dataset.shortId + '/vote', {
          method: 'POST', body: data, credentials: 'same-origin', headers: {Accept: 'application/json'}
        });
        if (!response.ok) throw new Error(response.status === 401 ? 'Bitte anmelden.' : 'Fehler beim Speichern.');
        const result = await response.json();
        buttons.forEach(item => {
          item.setAttribute('aria-pressed', String(Number(item.dataset.shortVote) === result.selected));
          const lbl = item.querySelector('.sa-lbl');
          if (lbl) lbl.textContent = item.dataset.shortVote === '1' ? result.likes : result.dislikes;
        });
        if (message) message.textContent = '';
      } catch (error) {
        if (message) message.textContent = error.message;
      } finally {
        buttons.forEach(item => item.disabled = false);
      }
    });

    document.addEventListener('submit', async event => {
      const form = event.target.closest('[data-short-comment-form]');
      if (!form) return;
      event.preventDefault();
      const button = form.querySelector('button[type="submit"],button:not([type])');
      if (button && button.disabled) return;
      const card = form.closest('[data-short-id]');
      if (button) button.disabled = true;
      try {
        const response = await fetch(apiBase + '/watch/' + card.dataset.shortId + '/comments', {
          method: 'POST', body: new FormData(form), credentials: 'same-origin', headers: {Accept: 'application/json'}
        });
        if (!response.ok) throw new Error(response.status === 401 ? 'Bitte anmelden.' : 'Kommentar konnte nicht gespeichert werden.');
        form.reset();
        form.elements.parent_id.value = '0';
        const bar = form.querySelector('[data-reply-bar]');
        if (bar) bar.hidden = true;
        await loadComments(card);
      } catch (error) {
        const st = card.querySelector('[data-comment-status]');
        if (st) st.textContent = error.message;
      } finally {
        if (button) button.disabled = false;
      }
    });

    window.addEventListener('sal:spa-navigated', initShortsFeed);
  }

  initShortsFeed();
})();
