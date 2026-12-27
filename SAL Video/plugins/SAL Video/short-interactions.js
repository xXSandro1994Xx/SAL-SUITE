(() => {
  const cards = [...document.querySelectorAll('.short-feed-item[data-short-id]')];
  if (!cards.length) return;
  async function loadComments(card) {
    const list = card.querySelector('[data-comment-list]');
    const status = card.querySelector('[data-comment-status]');
    try {
      const response = await fetch('/SALVideos/api/shorts/' + card.dataset.shortId + '/comments', {credentials:'same-origin'});
      if (!response.ok) throw new Error('Kommentare konnten nicht geladen werden.');
      const data = await response.json();
      list.replaceChildren();
      status.textContent = data.comments.length ? '' : 'Noch keine Kommentare.';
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
        avatar.style.cssText = 'width:36px;height:36px;border-radius:50%;object-fit:cover;display:inline-grid;place-items:center;background:#e2e8f0;color:#334155;flex:none;font-weight:700';
        if (comment.avatar_url) { avatar.src = comment.avatar_url; avatar.alt = ''; avatar.onerror = () => { avatar.hidden = true; }; }
        else avatar.textContent = (comment.author || '?').slice(0, 1).toUpperCase();
        head.append(avatar, author);
        article.append(head, body);
        if (card.querySelector('[data-short-comment-form]')) {
          const reply = document.createElement('button');
          reply.type = 'button'; reply.textContent = 'Antworten';
          reply.dataset.shortReply = comment.id; reply.dataset.author = comment.author;
          article.append(reply);
        }
        article.append(replies);
        nodes.set(comment.id, replies);
        (nodes.get(comment.parent_id) || list).append(article);
      }
      card.querySelector('[data-short-comments] span').textContent = data.comments.length;
      card.dataset.commentsLoaded = 'true';
    } catch (error) { status.textContent = error.message; }
  }
  const feed = document.querySelector('.short-feed');
  const observer = new IntersectionObserver(entries => entries.forEach(entry => {
    if (entry.isIntersecting && !entry.target.dataset.commentsLoaded && !entry.target.dataset.commentsLoading) {
      entry.target.dataset.commentsLoading = 'true';
      loadComments(entry.target).finally(() => { delete entry.target.dataset.commentsLoading; });
    }
  }), {root:feed, threshold:0.2});
  cards.forEach(card => observer.observe(card));
  document.addEventListener('click', async event => {
    const openComments = event.target.closest('[data-short-comments]');
    const closeComments = event.target.closest('[data-short-comments-close]');
    if (openComments || closeComments) {
      const card = (openComments || closeComments).closest('[data-short-id]');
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
    if (event.target.closest('[data-share-close]')) { dialog.close(); return; }
    if (event.target.closest('[data-share-copy]')) {
      const input = dialog.querySelector('[data-share-url]');
      try { await navigator.clipboard.writeText(input.value); dialog.querySelector('[data-share-status]').textContent = 'Link kopiert.'; }
      catch (_) { input.focus(); input.select(); dialog.querySelector('[data-share-status]').textContent = 'Bitte den markierten Link kopieren.'; }
      return;
    }
    const reply = event.target.closest('[data-short-reply]');
    const cancel = event.target.closest('[data-reply-cancel]');
    if (reply || cancel) {
      const card = (reply || cancel).closest('[data-short-id]');
      const form = card.querySelector('[data-short-comment-form]');
      form.elements.parent_id.value = reply ? reply.dataset.shortReply : '0';
      const target = form.querySelector('[data-reply-target]');
      target.textContent = reply ? 'Antwort an ' + reply.dataset.author : '';
      target.hidden = !reply;
      form.querySelector('[data-reply-cancel]').hidden = !reply;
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
      const data = new FormData(); data.set('value', button.dataset.shortVote);
      const response = await fetch('/SALVideos/interactions/video/' + card.dataset.shortId + '/vote', {method:'POST', body:data, credentials:'same-origin', headers:{Accept:'application/json'}});
      if (!response.ok) throw new Error(response.status === 401 ? 'Bitte erneut anmelden.' : 'Bewertung konnte nicht gespeichert werden.');
      const result = await response.json();
      buttons.forEach(item => { item.setAttribute('aria-pressed', String(Number(item.dataset.shortVote) === result.selected)); item.querySelector('span').textContent = item.dataset.shortVote === '1' ? result.likes : result.dislikes; });
      message.textContent = '';
    } catch (error) { message.textContent = error.message; }
    finally { buttons.forEach(item => item.disabled = false); }
  });
  document.addEventListener('submit', async event => {
    const form = event.target.closest('[data-short-comment-form]');
    if (!form) return;
    event.preventDefault();
    const button = form.querySelector('button');
    if (button.disabled) return;
    const card = form.closest('[data-short-id]');
    button.disabled = true;
    try {
      const response = await fetch('/SALVideos/watch/' + card.dataset.shortId + '/comments', {method:'POST', body:new FormData(form), credentials:'same-origin', headers:{Accept:'application/json'}});
      if (!response.ok) throw new Error(response.status === 401 ? 'Bitte erneut anmelden.' : 'Kommentar konnte nicht gespeichert werden.');
      form.reset(); form.elements.parent_id.value = '0';
      form.querySelector('[data-reply-target]').hidden = true;
      form.querySelector('[data-reply-cancel]').hidden = true;
      await loadComments(card);
    } catch (error) { card.querySelector('[data-comment-status]').textContent = error.message; }
    finally { button.disabled = false; }
  });
})();
