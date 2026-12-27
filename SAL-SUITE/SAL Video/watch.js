(() => {
  async function share(url, title, status) {
    status.textContent = '';
    try {
      if (navigator.share) {
        await navigator.share({ title, url });
      } else if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(url);
        status.textContent = 'Link kopiert.';
      } else {
        status.textContent = 'Link zum Kopieren: ' + url;
      }
    } catch (error) {
      if (error.name !== 'AbortError') status.textContent = 'Teilen fehlgeschlagen. Link zum Kopieren: ' + url;
    }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-share-url]');
    if (!button) return;
    const url = new URL(button.dataset.shareUrl, location.href).href;
    share(url, button.dataset.shareTitle, button.closest('.share-control').querySelector('[data-share-status]'));
  });
  const menu = document.getElementById('channel-video-menu');
  if (menu) {
    let url = '';
    let title = '';
    document.addEventListener('click', event => {
      const button = event.target.closest('.channel-video-menu-button');
      if (!button) return;
      url = new URL(button.dataset.url, location.href).href;
      title = button.dataset.title;
      document.getElementById('channel-menu-open').href = url;
      document.getElementById('channel-menu-status').textContent = '';
      menu.showModal();
    });
    document.getElementById('channel-menu-close').addEventListener('click', () => menu.close());
    document.getElementById('channel-menu-share').addEventListener('click', async () => {
      const status = document.getElementById('channel-menu-status');
      await share(url, title, status);
    });
  }

  const embed = document.querySelector('[data-embed-id]');
  if (embed) {
    const id = embed.dataset.embedId;
    const base = location.origin + '/SALVideos/';
    const iframe = embed.querySelector('[data-embed-iframe]');
    const html = embed.querySelector('[data-embed-html]');
    iframe.value = `<iframe src="${base}embed/${id}" title="SAL Videos Player" width="560" height="315" loading="lazy" allow="fullscreen; picture-in-picture" allowfullscreen></iframe>`;
    html.value = `<video controls playsinline preload="metadata" poster="${base}api/videos/${id}/thumbnail" src="${base}media/${id}" style="width:100%;max-width:560px;"></video>`;
    embed.querySelectorAll('[data-embed-copy]').forEach(button => button.addEventListener('click', async () => {
      const field = button.dataset.embedCopy === 'iframe' ? iframe : html;
      const status = embed.querySelector('[data-embed-status]');
      try {
        if (!navigator.clipboard || !window.isSecureContext) throw new Error('Clipboard unavailable');
        await navigator.clipboard.writeText(field.value);
        status.textContent = 'Code kopiert.';
      } catch (_) {
        field.focus(); field.select();
        status.textContent = 'Code markieren und kopieren.';
      }
    }));
  }

  const selectedVideos = document.querySelector('[data-playlist-selected]');
  const availableVideos = document.querySelector('[data-playlist-available]');
  if (selectedVideos && availableVideos) {
    document.addEventListener('change', event => {
      const checkbox = event.target;
      if (!checkbox.matches('input[name="videos"]')) return;
      const item = checkbox.closest('[data-order-item]');
      if (!item || !(selectedVideos.contains(item) || availableVideos.contains(item))) return;
      if (checkbox.checked) {
        const position = checkbox.form.querySelector('[name="add_position"]');
        if (position && position.value === 'top') selectedVideos.prepend(item);
        else selectedVideos.append(item);
      } else availableVideos.append(item);
    });
  }

  const recommendations = document.querySelector('.watch-recommendations');
  if (recommendations) {
    const words = text => new Set(text.toLocaleLowerCase().match(/[\p{L}\p{N}]{4,}/gu) || []);
    const sourceWords = words(recommendations.dataset.currentTitle);
    recommendations.querySelectorAll('[data-recommend-filter]').forEach(button => button.addEventListener('click', () => {
      const filter = button.dataset.recommendFilter;
      recommendations.querySelectorAll('[data-recommend-filter]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
      let visible = 0;
      recommendations.querySelectorAll('.recommended-video').forEach(card => {
        const sameChannel = card.dataset.recommendChannel === recommendations.dataset.currentChannel;
        const similar = [...words(card.dataset.recommendTitle)].some(word => sourceWords.has(word));
        card.hidden = filter === 'channel' ? !sameChannel : filter === 'similar' ? !similar : false;
        if (!card.hidden) visible++;
      });
      recommendations.querySelector('[data-recommend-empty]').hidden = visible > 0;
    }));
  }

  const main = document.getElementById('main-player');
  if (!main) return;
  const ad = document.getElementById('ad-player');
  const adBox = document.getElementById('advertisement');
  const player = document.getElementById('watch-player');
  const controls = document.getElementById('player-controls');
  const play = document.getElementById('player-play');
  const mute = document.getElementById('player-mute');
  const volume = document.getElementById('player-volume');
  const progress = document.getElementById('player-progress');
  const clock = document.getElementById('player-time');
  const theater = document.getElementById('player-theater');
  const status = document.getElementById('watch-status');
  main.volume = 1;
  main.muted = false;
  ad.volume = 1;
  ad.muted = false;
  const skipBtn = document.getElementById('ad-skip');
  const adTitleEl = document.getElementById('ad-title');
  let adPlan = { before_clips: [], after_clips: [], during_pool: [], midroll: { mode: 'off' } };
  try {
    const planEl = document.getElementById('watch-ad-plan');
    if (planEl && planEl.textContent) adPlan = JSON.parse(planEl.textContent);
  } catch (_) {}

  let adPhase = 'none'; // 'before' | 'midroll' | 'after' | 'none'
  let adQueue = [];
  let adQueueIndex = 0;
  let postDone = false;
  let pending = false;
  let adNotice = '';
  let midrollCuePoints = [];
  const playedCuePoints = new Set();
  const recordedImpressions = new Set();

  function trackAdImpression(clip) {
    if (!clip || !clip.impression_token || recordedImpressions.has(clip.impression_token)) return;
    recordedImpressions.add(clip.impression_token);
    const basePrefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
    const fd = new FormData();
    fd.set('token', clip.impression_token);
    fetch(basePrefix + '/api/ads/impression', { method: 'POST', body: fd, credentials: 'same-origin' }).catch(() => {});
  }

  function pickClipsFromPool(pool, count, mode) {
    if (!Array.isArray(pool) || !pool.length || count <= 0) return [];
    const chosen = [];
    if (mode === 'priority') {
      const sorted = [...pool].sort((a, b) => (b.priority || 10) - (a.priority || 10));
      for (let i = 0; i < count; i++) chosen.push(sorted[i % sorted.length]);
      return chosen;
    }
    let remaining = [...pool];
    while (chosen.length < count) {
      if (!remaining.length) remaining = [...pool];
      let idx = 0;
      if (mode === 'random') {
        idx = Math.floor(Math.random() * remaining.length);
      } else {
        const total = remaining.reduce((sum, item) => sum + Math.max(1, Number(item.priority || 10)), 0);
        let roll = Math.random() * total;
        idx = remaining.length - 1;
        for (let i = 0; i < remaining.length; i++) {
          roll -= Math.max(1, Number(remaining[i].priority || 10));
          if (roll <= 0) { idx = i; break; }
        }
      }
      chosen.push(remaining[idx]);
      remaining.splice(idx, 1);
    }
    return chosen;
  }

  function computeMidrollCuePoints(duration) {
    const cfg = adPlan.midroll || {};
    if (!Number.isFinite(duration) || duration < 45 || !adPlan.during_pool || !adPlan.during_pool.length) return [];
    const points = [];
    if (cfg.mode === 'interval') {
      const step = Math.max(30, Number(cfg.interval_sec || 300));
      for (let t = step; t < duration - 12; t += step) points.push(t);
    } else if (cfg.mode === 'percent') {
      const pct = Math.max(5, Math.min(50, Number(cfg.percent || 25)));
      for (let p = pct; p < 96; p += pct) points.push((duration * p) / 100);
    } else if (cfg.mode === 'even_count') {
      const breaks = Math.max(1, Math.min(10, Number(cfg.breaks || 2)));
      for (let i = 1; i <= breaks; i++) points.push((duration * i) / (breaks + 1));
    }
    return points;
  }

  function showAdNotice(message) {
    adNotice = message;
    status.textContent = message;
  }

  function updateSkipLock() {
    const clip = adQueue[adQueueIndex];
    const limit = clip ? Math.max(0, Number(clip.skip_after || 0)) : 0;
    if (!limit || ad.currentTime >= limit) {
      skipBtn.disabled = false;
      skipBtn.textContent = adQueueIndex + 1 < adQueue.length ? 'Nächsten Spot / Überspringen' : 'Werbung überspringen';
    } else {
      skipBtn.disabled = true;
      skipBtn.textContent = `Überspringen in ${Math.ceil(limit - ad.currentTime)}s`;
    }
  }

  function finishAdSequence() {
    ad.pause();
    adBox.hidden = true;
    main.hidden = false;
    controls.hidden = false;
    if (adNotice && status.textContent === adNotice) status.textContent = '';
    adNotice = '';
    const endedPhase = adPhase;
    adPhase = 'none';
    adQueue = [];
    adQueueIndex = 0;
    if (endedPhase === 'after') {
      advancePlaylist();
    } else {
      main.play().catch(() => { status.textContent = 'Video starten: Wiedergabetaste drücken.'; });
    }
  }

  function playCurrentAdClip() {
    const clip = adQueue[adQueueIndex];
    if (!clip) {
      finishAdSequence();
      return;
    }
    const counter = adQueue.length > 1 ? ` (${adQueueIndex + 1}/${adQueue.length})` : '';
    adTitleEl.textContent = `Werbung${counter}: ${clip.title}`;
    ad.dataset.clickUrl = clip.click_url || '';
    ad.src = clip.url;
    ad.muted = main.muted;
    ad.volume = main.volume;
    updateSkipLock();
    startAd();
  }

  function startAdSequence(phase, clips) {
    if (!clips || !clips.length) {
      if (phase === 'after') advancePlaylist();
      return;
    }
    main.pause();
    adPhase = phase;
    adQueue = clips;
    adQueueIndex = 0;
    main.hidden = true;
    controls.hidden = true;
    adBox.hidden = false;
    playCurrentAdClip();
  }

  function nextAdOrFinish() {
    if (adBox.hidden) return;
    if (adQueueIndex + 1 < adQueue.length) {
      adQueueIndex++;
      playCurrentAdClip();
    } else {
      finishAdSequence();
    }
  }

  async function startAd() {
    try {
      await ad.play();
    } catch (error) {
      if (adBox.hidden) return;
      if (error.name !== 'NotAllowedError') {
        showAdNotice('Werbung konnte nicht gestartet werden. Du kannst sie überspringen.');
        skipBtn.disabled = false;
        skipBtn.textContent = 'Werbung überspringen';
        return;
      }
      showAdNotice('Werbung mit Ton starten: Wiedergabetaste drücken.');
    }
  }
  ad.addEventListener('click', () => { if (ad.dataset.clickUrl) window.open(ad.dataset.clickUrl, '_blank', 'noopener,noreferrer'); });
  ad.addEventListener('timeupdate', () => {
    updateSkipLock();
    if (ad.currentTime >= 2 && adQueue[adQueueIndex]) trackAdImpression(adQueue[adQueueIndex]);
  });
  skipBtn.addEventListener('click', () => { if (!skipBtn.disabled) nextAdOrFinish(); });
  ad.addEventListener('ended', () => {
    if (adQueue[adQueueIndex]) trackAdImpression(adQueue[adQueueIndex]);
    nextAdOrFinish();
  });
  ad.addEventListener('error', nextAdOrFinish);

  main.addEventListener('loadedmetadata', () => { midrollCuePoints = computeMidrollCuePoints(main.duration); });
  main.addEventListener('durationchange', () => { midrollCuePoints = computeMidrollCuePoints(main.duration); });
  main.addEventListener('timeupdate', () => {
    if (adPhase !== 'none' || !midrollCuePoints.length || main.paused) return;
    for (let i = 0; i < midrollCuePoints.length; i++) {
      const cue = midrollCuePoints[i];
      if (!playedCuePoints.has(i) && main.currentTime >= cue && main.currentTime < cue + 4) {
        playedCuePoints.add(i);
        const cfg = adPlan.midroll || {};
        const clips = pickClipsFromPool(adPlan.during_pool, Number(cfg.clips_per_break || 1), cfg.selection_mode || 'weighted');
        if (clips.length) {
          startAdSequence('midroll', clips);
          return;
        }
      }
    }
  });

  main.addEventListener('ended', () => {
    if (!postDone) {
      const afterClips = (adPlan.after_clips && adPlan.after_clips.length)
        ? adPlan.after_clips
        : (ad.dataset.after ? [{ url: ad.dataset.after, title: ad.dataset.afterTitle || '', click_url: ad.dataset.afterClick || '', skip_after: 0 }] : []);
      if (afterClips.length) {
        postDone = true;
        startAdSequence('after', afterClips);
        return;
      }
    }
    advancePlaylist();
  });

  const playlistPanel = document.getElementById('watch-playlist');
  let playlistLoading = false;

  function syncPlaylistPanelHeight() {
    if (!playlistPanel || !player) return;
    if (window.innerWidth > 950 && !document.body.classList.contains('watch-theater')) {
      const h = player.offsetHeight;
      if (h > 200) playlistPanel.style.height = h + 'px';
    } else {
      playlistPanel.style.height = '';
    }
  }
  if (playlistPanel && player) {
    syncPlaylistPanelHeight();
    if (typeof ResizeObserver === 'function') {
      new ResizeObserver(syncPlaylistPanelHeight).observe(player);
    }
    window.addEventListener('resize', syncPlaylistPanelHeight);
  }

  function playlistRoutePrefix() {
    return location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  }

  function playlistRefCode() {
    return (playlistPanel?.dataset.playlistCode || playlistPanel?.dataset.playlistId || '').trim();
  }

  function cleanPlaylistPageUrl() {
    if (!playlistPanel) return location.pathname;
    const baseUrl = (playlistPanel.dataset.playlistUrl || `${playlistRoutePrefix()}/playlist/${encodeURIComponent(playlistRefCode())}`).trim();
    const params = new URLSearchParams();
    if (playlistPanel.dataset.playlistKind === 'podcast' && playlistPanel.dataset.currentVideo) {
      const items = getPlaylistItems();
      if (!items.length || items[0].dataset.playlistItem !== playlistPanel.dataset.currentVideo) {
        params.set('v', playlistPanel.dataset.currentVideo);
      }
    }
    if (playlistPanel.dataset.playlistToken) params.set('token', playlistPanel.dataset.playlistToken);
    if (playlistPanel.dataset.loop === '1') params.set('loop', '1');
    if (playlistPanel.dataset.shuffle === '1') params.set('shuffle', '1');
    const qs = params.toString();
    return qs ? `${baseUrl}?${qs}` : baseUrl;
  }

  function getPlaylistItems() {
    if (!playlistPanel) return [];
    return [...playlistPanel.querySelectorAll('[data-playlist-item]')];
  }

  function syncPlaylistControls() {
    if (!playlistPanel) return;
    const items = getPlaylistItems();
    const curId = playlistPanel.dataset.currentVideo;
    const curIdx = items.findIndex(el => el.dataset.playlistItem === curId);
    const loopOn = playlistPanel.dataset.loop === '1';
    const shuffleOn = playlistPanel.dataset.shuffle === '1';

    items.forEach((el, i) => {
      const active = el.dataset.playlistItem === curId;
      el.classList.toggle('active', active);
      if (active) el.setAttribute('aria-current', 'true');
      else el.removeAttribute('aria-current');
      const idxEl = el.querySelector('.pl-panel-idx');
      if (idxEl) idxEl.textContent = active ? '▶' : String(i + 1);
    });

    const prevBtn = document.getElementById('pl-prev');
    const nextBtn = document.getElementById('pl-next');
    const prevItem = curIdx > 0 ? items[curIdx - 1] : (loopOn && items.length > 1 ? items[items.length - 1] : null);
    const nextItem = curIdx >= 0 && curIdx + 1 < items.length ? items[curIdx + 1] : (loopOn && items.length > 1 ? items[0] : null);
    if (prevBtn) {
      prevBtn.dataset.videoId = prevItem ? prevItem.dataset.playlistItem : '';
      prevBtn.disabled = !prevItem;
    }
    if (nextBtn) {
      nextBtn.dataset.videoId = nextItem ? nextItem.dataset.playlistItem : '';
      nextBtn.disabled = !nextItem && !shuffleOn;
    }
    // URL immer sauber auf Playlist-/Podcast-URL halten
    if (location.pathname.includes('/playlist/') || location.pathname.includes('/podcasts/')) {
      history.replaceState(null, '', cleanPlaylistPageUrl());
    }
  }

  async function loadPlaylistVideo(targetVideoId) {
    if (!playlistPanel || !targetVideoId || playlistLoading) return;
    const apiBase = (playlistPanel.dataset.apiBase || `${playlistRoutePrefix()}/api/playlists/${encodeURIComponent(playlistRefCode())}/video`).trim();
    playlistLoading = true;
    status.textContent = 'Lade Video …';
    try {
      const qs = playlistPanel.dataset.playlistToken ? ('?token=' + encodeURIComponent(playlistPanel.dataset.playlistToken)) : '';
      const response = await fetch(`${apiBase}/${encodeURIComponent(targetVideoId)}${qs}`, { credentials: 'same-origin' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();

      // Laufende Werbung sauber beenden & neues Video direkt in den Player legen (kein Seiten-Reload!)
      ad.pause();
      adBox.hidden = true;
      adPhase = 'none';
      adQueue = [];
      adQueueIndex = 0;
      postDone = false;
      playedCuePoints.clear();
      midrollCuePoints = [];
      main.hidden = false;
      controls.hidden = false;

      main.pause();
      if (data.poster_url) main.poster = data.poster_url;
      else main.removeAttribute('poster');
      main.src = data.media_url;
      main.load();
      main.play().catch(() => { status.textContent = 'Wiedergabe starten: Wiedergabetaste drücken.'; });
      loadSubtitlesAndLyrics(data.id);

      // Metadaten, Titel, Beschreibung, Likes, Kommentare & Playlist-Zähler aktualisieren
      playlistPanel.dataset.currentVideo = data.id;
      const titleEl = document.getElementById('watch-title');
      if (titleEl) titleEl.textContent = data.title;
      const pageH1 = document.querySelector('main > h1');
      if (pageH1) pageH1.textContent = `${data.playlist_title} · ${data.title}`;
      const watchPageTitle = document.querySelector('.watch-page-title');
      if (watchPageTitle) watchPageTitle.textContent = data.title;
      document.title = `${data.playlist_title} · ${data.title} - SAL Videos`;
      const descMeta = document.getElementById('watch-desc-meta');
      if (descMeta) descMeta.textContent = `${data.views} Aufrufe · ${data.created_at}`;
      const descText = document.getElementById('watch-desc-text');
      if (descText) descText.textContent = data.description;
      syncDescriptionToggle(true);
      const counterEl = document.getElementById('pl-panel-counter');
      if (counterEl) counterEl.textContent = `${data.channel_title} · ${data.index}/${data.total}`;
      const chLink = document.getElementById('watch-channel-link');
      if (chLink) {
        chLink.href = chLink.href.replace(/\/@[^/]+$/, '/@' + encodeURIComponent(data.channel_name));
        const strong = chLink.querySelector('strong');
        if (strong) strong.textContent = data.channel_title;
      }

      const voteGroup = document.getElementById('watch-vote-group');
      if (voteGroup) {
        voteGroup.querySelectorAll('form.async-vote').forEach(f => {
          f.action = data.vote_action;
          const btn = f.querySelector('button');
          if (!btn) return;
          const val = Number(btn.value);
          const span = btn.querySelector('span');
          if (span) span.textContent = val === 1 ? data.likes : data.dislikes;
          btn.setAttribute('aria-pressed', String(val === data.my_vote));
        });
      }
      const commentForm = document.querySelector('#comments form.async-comment');
      if (commentForm) commentForm.action = data.comment_action;
      const commentCount = document.getElementById('comment-count');
      if (commentCount) commentCount.textContent = String(data.comment_count);
      const commentList = document.getElementById('comment-list');
      if (commentList) commentList.innerHTML = data.comments_html || '';
      const noComments = document.getElementById('no-comments');
      if (noComments) noComments.hidden = Boolean(data.comments_html);

      syncPlaylistControls();
      const activeItem = playlistPanel.querySelector('.pl-panel-item.active');
      if (activeItem) activeItem.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      status.textContent = '';
    } catch (err) {
      status.textContent = 'Video konnte nicht geladen werden.';
    } finally {
      playlistLoading = false;
    }
  }

  function advancePlaylist() {
    if (!playlistPanel) return;
    const items = getPlaylistItems();
    if (items.length < 2 && playlistPanel.dataset.loop !== '1') return;
    const curId = playlistPanel.dataset.currentVideo;
    const curIdx = items.findIndex(el => el.dataset.playlistItem === curId);
    const loopOn = playlistPanel.dataset.loop === '1';
    const shuffleOn = playlistPanel.dataset.shuffle === '1';
    let targetId = '';
    if (shuffleOn && items.length > 1) {
      const others = items.filter(el => el.dataset.playlistItem !== curId);
      targetId = others[Math.floor(Math.random() * others.length)].dataset.playlistItem;
    } else if (curIdx >= 0 && curIdx + 1 < items.length) {
      targetId = items[curIdx + 1].dataset.playlistItem;
    } else if (loopOn && items.length > 0) {
      targetId = items[0].dataset.playlistItem;
    }
    if (targetId) {
      loadPlaylistVideo(targetId);
    }
  }

  if (playlistPanel) {
    syncPlaylistControls();
    const activeItem = playlistPanel.querySelector('.pl-panel-item.active');
    if (activeItem) activeItem.scrollIntoView({ block: 'nearest' });

    playlistPanel.addEventListener('click', event => {
      const link = event.target.closest('[data-playlist-item]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      loadPlaylistVideo(link.dataset.playlistItem);
    });

    const loopBtn = document.getElementById('pl-toggle-loop');
    const shuffleBtn = document.getElementById('pl-toggle-shuffle');
    const prevBtn = document.getElementById('pl-prev');
    const nextBtn = document.getElementById('pl-next');
    if (loopBtn) {
      loopBtn.addEventListener('click', () => {
        const next = playlistPanel.dataset.loop === '1' ? '0' : '1';
        playlistPanel.dataset.loop = next;
        loopBtn.setAttribute('aria-pressed', String(next === '1'));
        syncPlaylistControls();
      });
    }
    if (shuffleBtn) {
      shuffleBtn.addEventListener('click', () => {
        const next = playlistPanel.dataset.shuffle === '1' ? '0' : '1';
        playlistPanel.dataset.shuffle = next;
        shuffleBtn.setAttribute('aria-pressed', String(next === '1'));
        syncPlaylistControls();
      });
    }
    if (prevBtn) {
      prevBtn.addEventListener('click', () => { if (prevBtn.dataset.videoId) loadPlaylistVideo(prevBtn.dataset.videoId); });
    }
    if (nextBtn) {
      nextBtn.addEventListener('click', () => {
        if (playlistPanel.dataset.shuffle === '1') advancePlaylist();
        else if (nextBtn.dataset.videoId) loadPlaylistVideo(nextBtn.dataset.videoId);
      });
    }
  }
  function time(value) {
    if (!Number.isFinite(value)) return '0:00';
    const seconds = Math.floor(value);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds / 60) % 60;
    return (hours ? hours + ':' + String(minutes).padStart(2, '0') : String(minutes)) + ':' + String(seconds % 60).padStart(2, '0');
  }
  function update() {
    play.textContent = main.paused ? '▶' : '❚❚';
    play.setAttribute('aria-label', main.paused ? 'Wiedergabe' : 'Pause');
    mute.textContent = main.muted || main.volume === 0 ? '🔇' : '🔊';
    mute.setAttribute('aria-label', main.muted ? 'Ton einschalten' : 'Ton ausschalten');
    volume.value = main.muted ? 0 : main.volume;
    progress.value = main.duration && Number.isFinite(main.duration) ? main.currentTime / main.duration * 1000 : 0;
    clock.textContent = time(main.currentTime) + ' / ' + time(main.duration);
  }
  ['play', 'pause', 'timeupdate', 'durationchange', 'volumechange'].forEach(event => main.addEventListener(event, update));
  main.addEventListener('error', () => {
    const code = main.error ? main.error.code : 0;
    const msg = code === 4
      ? 'Mediendatei konnte nicht geladen werden (Format nicht unterstützt oder Datei fehlt auf dem Server).'
      : 'Das Video konnte nicht geladen werden. Bitte erneut auf Play klicken oder Seite neu laden.';
    status.textContent = msg;
  });
  play.addEventListener('click', () => {
    if (main.paused) {
      if (main.error || main.networkState === 3) {
        main.load();
      }
      main.play().catch(() => { status.textContent = 'Das Video konnte nicht abgespielt werden.'; });
    } else {
      main.pause();
    }
  });
  main.addEventListener('click', () => play.click());
  main.addEventListener('keydown', event => {
    if (event.key === ' ' || event.key === 'k') { event.preventDefault(); play.click(); }
    if (event.key === 'm') mute.click();
    if (Number.isFinite(main.duration) && event.key === 'ArrowRight') { event.preventDefault(); main.currentTime = Math.min(main.duration, main.currentTime + 5); }
    if (Number.isFinite(main.duration) && event.key === 'ArrowLeft') { event.preventDefault(); main.currentTime = Math.max(0, main.currentTime - 5); }
  });
  mute.addEventListener('click', () => { main.muted = !main.muted; });
  volume.addEventListener('input', () => { main.volume = Number(volume.value); main.muted = false; });
  document.getElementById('player-speed').addEventListener('change', event => { main.playbackRate = Number(event.target.value); });
  progress.addEventListener('input', () => { if (Number.isFinite(main.duration)) main.currentTime = Number(progress.value) / 1000 * main.duration; });
  theater.addEventListener('click', () => {
    const active = document.body.classList.toggle('watch-theater');
    theater.setAttribute('aria-pressed', String(active));
    theater.setAttribute('aria-label', active ? 'Kinomodus deaktivieren' : 'Kinomodus aktivieren');
  });
  document.getElementById('player-fullscreen').addEventListener('click', async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await player.requestFullscreen();
    } catch (error) {
      status.textContent = 'Vollbild ist in diesem Browser nicht verfügbar.';
    }
  });
  const descBody = document.getElementById('watch-desc-body');
  const descTextEl = document.getElementById('watch-desc-text');
  const descToggle = document.getElementById('watch-desc-toggle');
  function syncDescriptionToggle(resetCollapsed) {
    if (!descBody || !descTextEl || !descToggle) return;
    if (resetCollapsed) {
      descBody.classList.add('collapsed');
      descToggle.setAttribute('aria-expanded', 'false');
      descToggle.textContent = '… mehr anzeigen';
    }
    const text = (descTextEl.textContent || '').trim();
    if (!text) {
      descToggle.hidden = true;
      return;
    }
    const wasCollapsed = descBody.classList.contains('collapsed');
    if (!wasCollapsed) descBody.classList.add('collapsed');
    const overflows = descTextEl.scrollHeight > descTextEl.clientHeight + 2 || text.length > 160 || text.split('\n').length > 2;
    if (!wasCollapsed) descBody.classList.remove('collapsed');
    descToggle.hidden = !overflows;
  }
  if (descBody && descToggle) {
    descToggle.addEventListener('click', () => {
      const collapsed = descBody.classList.toggle('collapsed');
      descToggle.setAttribute('aria-expanded', String(!collapsed));
      descToggle.textContent = collapsed ? '… mehr anzeigen' : 'Weniger anzeigen';
    });
    syncDescriptionToggle(true);
    window.addEventListener('resize', () => syncDescriptionToggle(false));
  }

  main.controls = false;
  controls.hidden = !adBox.hidden;

  // --- Untertitel (CC DE) & synchrone Musik-Lyrics ---
  const ccBtn = document.getElementById('player-cc');
  const lyricsBtn = document.getElementById('player-lyrics-btn');
  const lyricsPanel = document.getElementById('watch-lyrics-panel');
  const lyricsListEl = document.getElementById('watch-lyrics-list');
  const lyricsCloseBtn = document.getElementById('watch-lyrics-close');
  let watchLyrics = [];
  let activeLyricIdx = -1;
  let ccEnabled = false;
  try { ccEnabled = localStorage.getItem('sal_video_cc_de') === '1'; } catch (_) {}

  function applySubtitleTrackMode() {
    const tracks = main.textTracks;
    if (!tracks || !tracks.length) return;
    for (let i = 0; i < tracks.length; i++) {
      tracks[i].mode = ccEnabled ? 'showing' : 'disabled';
    }
    if (ccBtn) {
      ccBtn.setAttribute('aria-pressed', String(ccEnabled));
      ccBtn.title = ccEnabled ? 'Untertitel (Deutsch) ausschalten' : 'Untertitel (Deutsch) einschalten';
    }
  }

  function renderWatchLyrics() {
    if (!lyricsListEl) return;
    activeLyricIdx = -1;
    lyricsListEl.innerHTML = '';
    watchLyrics.forEach((ln, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'watch-lyrics-line';
      btn.dataset.idx = String(idx);
      btn.dataset.time = String(Number(ln.time) || 0);
      btn.textContent = String(ln.text || '');
      btn.addEventListener('click', () => {
        const targetTime = Number(ln.time) || 0;
        if (Number.isFinite(targetTime)) {
          main.currentTime = targetTime;
          if (main.paused) main.play().catch(() => {});
        }
      });
      lyricsListEl.appendChild(btn);
    });
  }

  function syncActiveLyricLine() {
    if (!lyricsPanel || lyricsPanel.hidden || !watchLyrics.length || !lyricsListEl) return;
    const t = main.currentTime || 0;
    let idx = -1;
    for (let i = 0; i < watchLyrics.length; i++) {
      if (t >= (Number(watchLyrics[i].time) || 0)) idx = i;
      else break;
    }
    if (idx === activeLyricIdx) return;
    activeLyricIdx = idx;
    const nodes = lyricsListEl.querySelectorAll('.watch-lyrics-line');
    nodes.forEach((el, i) => {
      el.classList.toggle('active', i === idx);
      el.classList.toggle('past', idx >= 0 && i < idx);
    });
    if (idx >= 0 && nodes[idx]) {
      nodes[idx].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  }

  async function loadSubtitlesAndLyrics(vid) {
    if (!vid) return;
    const basePrefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
    try {
      const r = await fetch(`${basePrefix}/api/videos/${encodeURIComponent(vid)}/lyrics`, { credentials: 'same-origin', cache: 'no-store' });
      if (!r.ok) return;
      const d = await r.json();
      const existingTrack = document.getElementById('player-track-de');
      if (d.has_subtitles_de && d.subtitles_de_url) {
        if (!existingTrack) {
          const tr = document.createElement('track');
          tr.id = 'player-track-de';
          tr.kind = 'subtitles';
          tr.srclang = 'de';
          tr.label = 'Deutsch';
          tr.src = d.subtitles_de_url;
          main.appendChild(tr);
        } else if (existingTrack.getAttribute('src') !== d.subtitles_de_url) {
          existingTrack.setAttribute('src', d.subtitles_de_url);
        }
        if (ccBtn) ccBtn.hidden = false;
        applySubtitleTrackMode();
      } else {
        if (existingTrack) existingTrack.remove();
        if (ccBtn) ccBtn.hidden = true;
      }
      watchLyrics = Array.isArray(d.lyrics) ? d.lyrics : [];
      if (lyricsBtn) {
        lyricsBtn.hidden = !watchLyrics.length;
        if (!watchLyrics.length) {
          lyricsBtn.setAttribute('aria-pressed', 'false');
          if (lyricsPanel) lyricsPanel.hidden = true;
        }
      }
      renderWatchLyrics();
      syncActiveLyricLine();
    } catch (_) {}
  }

  if (ccBtn) {
    ccBtn.addEventListener('click', () => {
      ccEnabled = !ccEnabled;
      try { localStorage.setItem('sal_video_cc_de', ccEnabled ? '1' : '0'); } catch (_) {}
      applySubtitleTrackMode();
    });
  }
  if (lyricsBtn && lyricsPanel) {
    lyricsBtn.addEventListener('click', () => {
      const show = lyricsPanel.hidden;
      lyricsPanel.hidden = !show;
      lyricsBtn.setAttribute('aria-pressed', String(show));
      if (show) syncActiveLyricLine();
    });
  }
  if (lyricsCloseBtn && lyricsPanel && lyricsBtn) {
    lyricsCloseBtn.addEventListener('click', () => {
      lyricsPanel.hidden = true;
      lyricsBtn.setAttribute('aria-pressed', 'false');
    });
  }
  main.addEventListener('timeupdate', syncActiveLyricLine);
  main.addEventListener('loadedmetadata', applySubtitleTrackMode);
  const initialVideoId = document.querySelector('[data-watch-video-id]')?.dataset?.watchVideoId || '';
  if (initialVideoId) loadSubtitlesAndLyrics(initialVideoId);

  update();
  if (adPlan.before_clips && adPlan.before_clips.length) {
    adPhase = 'before';
    adQueue = adPlan.before_clips;
    adQueueIndex = 0;
    playCurrentAdClip();
  } else if (!adBox.hidden) {
    startAd();
  } else {
    main.play().catch(() => { status.textContent = 'Wiedergabe mit Ton starten: Wiedergabetaste druecken.'; });
  }

  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('.async-vote, .async-comment')) return;
    event.preventDefault();
    if (pending) return;
    const data = new FormData(form);
    if (event.submitter && event.submitter.name) data.set(event.submitter.name, event.submitter.value);
    pending = true;
    status.textContent = '';
    const buttons = form.querySelectorAll('button');
    buttons.forEach(button => { button.disabled = true; });
    try {
      const response = await fetch(form.action, { method: 'POST', body: data, headers: { Accept: 'application/json' } });
      if (!response.ok) {
        let detail = '';
        try { const result = await response.json(); if (typeof result.detail === 'string') detail = result.detail; } catch (error) { console.error(error); }
        throw new Error(detail || 'HTTP ' + response.status);
      }
      const result = await response.json();
      if (form.matches('.async-vote')) {
        form.parentElement.querySelectorAll(':scope > .async-vote button').forEach(button => {
          const value = Number(button.value);
          button.querySelector('span').textContent = value === 1 ? result.likes : result.dislikes;
          button.setAttribute('aria-pressed', String(value === result.selected));
        });
      } else {
        const template = document.createElement('template');
        template.innerHTML = result.html;
        const target = result.parent_id ? document.querySelector('#comment-' + result.parent_id + ' > .comment-body > .comment-replies') : document.getElementById('comment-list');
        if (!target) throw new Error('Der übergeordnete Kommentar wurde nicht gefunden.');
        if (result.parent_id) target.append(template.content); else target.prepend(template.content);
        document.getElementById('comment-count').textContent = Number(document.getElementById('comment-count').textContent) + 1;
        document.getElementById('no-comments').hidden = true;
        form.reset();
        const details = form.closest('details');
        if (details) details.open = false;
        status.textContent = 'Kommentar veröffentlicht.';
      }
    } catch (error) {
      status.textContent = 'Aktion fehlgeschlagen: ' + error.message;
    } finally {
      buttons.forEach(button => { button.disabled = false; });
      pending = false;
    }
  });
})();
