(() => {
  const panel = document.querySelector('#track-comments-panel');
  const inline = document.querySelector('#now-comments');
  const stage = document.querySelector('#player-stage');
  const closeButton = panel.querySelector('[data-comments-close]');
  const placeholder = document.createComment('comments panel home');
  panel.before(placeholder);
  let embedded = false;
  const list = panel.querySelector('[data-comments-list]');
  const heading = panel.querySelector('[data-comments-title]');
  const status = panel.querySelector('[data-comments-status]');
  const form = panel.querySelector('[data-comments-form]');
  const root = new URL(document.querySelector('.brand').href);
  let trackId = '', generation = 0, trigger = null, submitting = false;
  const url = (path) => new URL(path.replace(/^\//, ''), root).href;
  function close() {
    if (embedded) return;
    generation++;
    panel.hidden = true;
    if (trigger?.isConnected) trigger.focus();
  }
  async function load(id) {
    const request = ++generation;
    status.textContent = 'Kommentare werden geladen …';
    list.replaceChildren();
    try {
      const response = await fetch(url(`tracks/${id}/comments.json`), {credentials: 'same-origin'});
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (request !== generation) return;
      heading.textContent = `Kommentare · ${data.title}`;
      status.textContent = '';
      if (!data.comments.length) list.textContent = 'Noch keine Kommentare.';
      for (const comment of data.comments) {
        const article = document.createElement('article');
        article.className = 'review-item';
        const header = document.createElement('div');
        header.className = 'track-comment-author';
        const avatar = document.createElement('span');
        avatar.className = 'track-comment-avatar';
        avatar.textContent = (comment.user || '?').trim().charAt(0).toUpperCase() || '?';
        if (typeof comment.avatar_url === 'string' && /^\/(?:SALVideos\/channels\/\d+\/avatar|SALMusic\/media\/[a-f0-9]{32}\.webp)$/.test(comment.avatar_url)) {
          const image = document.createElement('img');
          image.src = comment.avatar_url;
          image.alt = '';
          image.addEventListener('error', () => image.remove(), {once: true});
          avatar.append(image);
        }
        const author = document.createElement('strong');
        const body = document.createElement('p');
        author.textContent = comment.user;
        body.textContent = comment.body;
        body.style.whiteSpace = 'pre-wrap';
        header.append(avatar, author);
        article.append(header, body);
        list.append(article);
      }
    } catch (_) {
      if (request === generation) status.textContent = 'Kommentare konnten nicht geladen werden. Bitte erneut versuchen.';
    }
  }
  function syncInline() {
    const active = !stage.hidden && !inline.hidden;
    if (!active) {
      if (embedded) {
        generation++;
        embedded = false;
        panel.hidden = true;
        placeholder.after(panel);
        panel.classList.remove('comments-embedded');
        closeButton.hidden = false;
        trackId = '';
      }
      return;
    }
    const id = document.querySelector('[data-player-comments]').dataset.commentsTrack || '';
    const changed = !embedded || trackId !== id;
    if (!embedded) {
      embedded = true;
      inline.append(panel);
      panel.classList.add('comments-embedded');
      closeButton.hidden = true;
      panel.hidden = false;
    }
    if (!changed) return;
    trackId = id;
    if (form) form.reset();
    heading.textContent = 'Kommentare';
    if (id) load(id);
    else { generation++; list.replaceChildren(); status.textContent = 'Wähle zuerst einen Titel aus.'; }
  }
  document.addEventListener('sal:stage-change', syncInline);
  document.addEventListener('sal:current-track', syncInline);
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-comments-track]');
    if (!button || button.disabled) return;
    if (!stage.hidden && button.matches('[data-player-comments]')) {
      stage.querySelector('[data-now-tab="comments"]').click();
      return;
    }
    if (embedded) return;
    trigger = button;
    trackId = button.dataset.commentsTrack;
    panel.hidden = false;
    if (form) form.reset();
    load(trackId);
  });
  panel.querySelector('[data-comments-close]').addEventListener('click', close);
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && !panel.hidden) close(); });
  if (form) form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submitting || !trackId) return;
    const id = trackId, request = generation;
    const payload = new FormData(form);
    payload.set('csrf_token', document.querySelector('#global-player').dataset.csrfToken);
    submitting = true;
    form.querySelector('button').disabled = true;
    try {
      try {
        const response = await fetch('/SALVideos/api/channels', {credentials: 'same-origin'});
        if (response.ok) {
          const channels = await response.json();
          if (Number.isInteger(channels.selected) && channels.selected > 0) payload.set('video_channel_id', String(channels.selected));
        }
      } catch (_) { /* Posting remains available without the video service. */ }
      const response = await fetch(url(`tracks/${id}/comments`), {method: 'POST', body: payload, credentials: 'same-origin', headers: {'Accept': 'application/json'}});
      if (!response.ok) throw new Error();
      document.querySelectorAll(`[data-comments-track="${id}"]`).forEach((button) => {
        if (button.closest('.track-engagement')) {
          const count = Number(button.textContent.match(/\d+/)?.[0] || 0) + 1;
          button.textContent = `💬 ${count}`;
        }
      });
      if (request === generation) { form.reset(); await load(id); }
    } catch (_) {
      if (request === generation) status.textContent = 'Kommentar konnte nicht gespeichert werden. Bitte erneut versuchen.';
    } finally {
      submitting = false;
      form.querySelector('button').disabled = false;
    }
  });
})();
