const musicBase = document.querySelector('meta[name="sal-music-base"]')?.content || (location.origin + "/SALMUSIC");
(() => {
  const items = [...document.querySelectorAll('.music-playlist-item')];
  if (!items.length) return;
  const video = document.getElementById('music-playlist-video');
  const videoFrame = document.getElementById('music-playlist-video-frame');
  const audio = document.getElementById('music-playlist-audio');
  const image = document.getElementById('music-playlist-cover');
  const placeholder = document.getElementById('music-playlist-placeholder');
  const title = document.getElementById('music-playlist-title');
  const status = document.getElementById('music-playlist-status');
  for (const media of [video, audio]) { if (media) { media.volume = 1; media.muted = false; } }
  let active = items.findIndex(item => item.classList.contains('is-active'));
  let generation = 0;

  async function loadComments(trackId, current) {
    const container = document.getElementById('music-track-comments');
    if (!container) return;
    container.textContent = 'Kommentare werden geladen …';
    try {
      const response = await fetch(musicBase + '/tracks/' + encodeURIComponent(trackId) + '/comments.json');
      if (!response.ok) throw new Error('Kommentare nicht verfügbar');
      const data = await response.json();
      if (current !== generation) return;
      container.replaceChildren();
      for (const comment of data.comments) {
        const article = document.createElement('article');
        const author = document.createElement('strong');
        const text = document.createElement('p');
        author.textContent = comment.user;
        text.textContent = comment.body;
        const head = document.createElement('div');
        head.style.cssText = 'display:flex;align-items:center;gap:8px';
        const avatar = document.createElement(comment.avatar_url ? 'img' : 'span');
        avatar.style.cssText = 'width:36px;height:36px;border-radius:50%;object-fit:cover;display:inline-grid;place-items:center;background:#e2e8f0;color:#334155;flex:none;font-weight:700';
        if (comment.avatar_url && /^\/SAL(?:Music\/media\/[0-9a-f]{32}\.webp|Videos\/channels\/[0-9]+\/avatar)$/.test(comment.avatar_url)) { avatar.src = comment.avatar_url; avatar.alt = ''; avatar.onerror = () => { avatar.hidden = true; }; }
        else if (avatar.tagName === 'SPAN') avatar.textContent = (comment.user || '?').slice(0, 1).toUpperCase();
        head.append(avatar, author);
        article.append(head, text);
        container.append(article);
      }
      if (!data.comments.length) container.textContent = 'Noch keine Kommentare auf SAL Music.';
    } catch (error) {
      if (current === generation) container.textContent = 'SAL-Music-Kommentare sind derzeit nicht verfügbar.';
    }
  }

  function play(media, current) {
    media.play().catch(() => {
      if (current === generation && !media.hidden && !media.error) status.textContent = 'Wiedergabe starten: Bitte die Wiedergabetaste drücken.';
    });
  }
  function showAudio(item, start, current) {
    video.pause();
    video.hidden = true;
    videoFrame.hidden = true;
    audio.hidden = false;
    image.hidden = !item.dataset.trackCover;
    placeholder.hidden = Boolean(item.dataset.trackCover);
    if (item.dataset.trackCover) image.src = item.dataset.trackCover;
    audio.src = musicBase + '/stream/public/' + item.dataset.trackId;
    if (start) play(audio, current);
  }
  function select(index, start) {
    active = index;
    const current = ++generation;
    const item = items[index];
    loadComments(item.dataset.trackId, current);
    audio.pause();
    video.pause();
    video.removeAttribute('src');
    video.load();
    title.textContent = item.dataset.trackTitle;
    status.textContent = '';
    items.forEach((row, i) => {
      row.classList.toggle('is-active', i === index);
      row.setAttribute('aria-current', String(i === index));
    });
    const url = new URL(location.href);
    url.searchParams.set('track', item.dataset.trackId);
    history.replaceState(null, '', url);
    if (item.dataset.trackVideo === 'true') {
      audio.hidden = true;
      image.hidden = true;
      placeholder.hidden = true;
      video.hidden = false;
      videoFrame.hidden = false;
      video.poster = item.dataset.trackCover;
      video.src = musicBase + '/tracks/' + item.dataset.trackId + '/video/public';
      if (start) play(video, current);
    } else {
      showAudio(item, start, current);
    }
  }
  items.forEach((item, index) => item.addEventListener('click', () => select(index, true)));
  [audio, video].forEach(media => media.addEventListener('ended', () => {
    if (active + 1 < items.length) select(active + 1, true);
  }));
  video.addEventListener('error', () => {
    if (video.hidden || !video.getAttribute('src')) return;
    status.textContent = 'Das Musikvideo ist nicht verfügbar; stattdessen wird der Song abgespielt.';
    showAudio(items[active], true, generation);
  });
  audio.addEventListener('error', () => {
    if (!audio.hidden) status.textContent = 'Der Song konnte nicht geladen werden.';
  });
  select(active < 0 ? 0 : active, true);
})();
