/* SAL Videos Shorts — SPA-kompatibel, zuverlässiges Autoplay, Inline-Kommentare direkt am Video */
(() => {
  const apiBase = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  let soundUnlocked = false;
  let activeObserver = null;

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
      const btnCount = card.querySelector('[data-short-comments] span');
      if (btnCount) btnCount.textContent = data.comments.length;
      const headCount = card.querySelector('[data-comment-count]');
      if (headCount) headCount.textContent = data.comments.length;
      card.dataset.commentsLoaded = 'true';
    } catch (error) {
      status.textContent = error.message;
    }
  }

  async function playShortVideo(video) {
    if (!video) return;
    const frame = video.closest('.short-frame');
    const soundBtn = frame ? frame.querySelector('.short-sound') : null;
    if (video.readyState === 0) {
      video.preload = 'auto';
      try { video.load(); } catch (_) {}
    }
    video.muted = !soundUnlocked;
    try {
      await video.play();
      if (soundBtn) soundBtn.hidden = !video.muted;
    } catch (_) {
      // Browser blockiert Autoplay mit Ton -> sofort stumm abspielen, damit kein schwarzes Bild bleibt
      video.muted = true;
      try {
        await video.play();
      } catch (__) {}
      if (soundBtn) {
        soundBtn.hidden = false;
        soundBtn.textContent = '🔇 Ton einschalten';
      }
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
        const card = entry.target;
        const video = card.querySelector('video');
        if (entry.isIntersecting) {
          playShortVideo(video);
          try {
            const url = new URL(location.href);
            if (url.searchParams.get('start') !== card.dataset.shortId) {
              url.searchParams.set('start', card.dataset.shortId);
              history.replaceState(history.state, '', url.href);
            }
          } catch (_) {}
        } else if (video) {
          try { video.pause(); } catch (_) {}
        }
      }
    }, {root: feed, threshold: 0.6});

    cards.forEach(card => {
      const video = card.querySelector('video');
      const soundBtn = card.querySelector('.short-sound');
      if (video && !video.dataset.shortBound) {
        video.dataset.shortBound = '1';
        video.volume = 1;
        video.addEventListener('volumechange', () => {
          if (!video.muted) soundUnlocked = true;
          if (soundBtn) soundBtn.hidden = !video.muted;
        });
        video.addEventListener('error', () => {
          // Fallback falls /SALVideos/media/... auf Subdomain abweicht
          if (video.src.includes('/SALVideos/media/') && !video.dataset.retriedRoot) {
            video.dataset.retriedRoot = '1';
            video.src = video.src.replace('/SALVideos/media/', '/media/');
            video.load();
            playShortVideo(video);
          }
        });
      }
      if (soundBtn && !soundBtn.dataset.shortBound) {
        soundBtn.dataset.shortBound = '1';
        soundBtn.addEventListener('click', () => {
          soundUnlocked = true;
          if (video) {
            video.muted = false;
            video.play().catch(() => {});
          }
          soundBtn.hidden = true;
        });
      }
      activeObserver.observe(card);
    });

    // Erstes Short sofort anspielen
    const firstVideo = cards[0]?.querySelector('video');
    if (firstVideo) playShortVideo(firstVideo);
  }

  if (!window.__salShortDelegationBound) {
    window.__salShortDelegationBound = true;

    document.addEventListener('click', async event => {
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
          item.querySelector('span').textContent = item.dataset.shortVote === '1' ? result.likes : result.dislikes;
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
