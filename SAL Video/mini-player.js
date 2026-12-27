(() => {
  if (window.__salMiniPlayerLoaded) return;
  window.__salMiniPlayerLoaded = true;

  const KEY = 'sal_mini_player_v1';
  const apiPrefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  const watchMatch = location.pathname.match(/\/watch\/([a-f0-9]{32})(?:\/|$)/i);
  const playlist = document.getElementById('watch-playlist');
  const playlistPage = /\/playlist\/[^/]+\/?$/.test(location.pathname);
  const videoId = () => playlist?.dataset.currentVideo
    || document.querySelector('[data-watch-video-id]')?.dataset.watchVideoId || watchMatch?.[1];

  function readState() {
    try {
      const raw = sessionStorage.getItem(KEY);
      if (!raw) return null;
      const d = JSON.parse(raw);
      if (!d || !d.id || !d.mediaUrl) return null;
      if (d.savedAt && Date.now() - d.savedAt > 6 * 3600 * 1000) {
        sessionStorage.removeItem(KEY);
        return null;
      }
      return d;
    } catch (_) {
      return null;
    }
  }

  function writeState(st) {
    try {
      sessionStorage.setItem(KEY, JSON.stringify({ ...st, savedAt: Date.now() }));
    } catch (_) {}
  }

  function clearState() {
    try { sessionStorage.removeItem(KEY); } catch (_) {}
  }

  // 1. Auf der Watch-Seite: Zustand bei Seitenwechsel speichern + Resume aus Mini-Player + Mini-Player-Button
  if (watchMatch || playlistPage) {
    const vidId = videoId();
    const mainVideo = document.getElementById('main-player');
    if (!mainVideo) return;

    // Falls der Nutzer aus dem Mini-Player zurück zum großen Player gewechselt ist -> exakte Position übernehmen
    const prev = readState();
    if (prev && prev.id === vidId) {
      const targetTime = Number(prev.time || 0);
      const wantPlay = Boolean(prev.playing);
      clearState();
      const applyResume = () => {
        try {
          if (targetTime > 0.5 && isFinite(mainVideo.duration || 0) && targetTime < mainVideo.duration - 1) {
            mainVideo.currentTime = targetTime;
          }
          if (typeof prev.volume === 'number') mainVideo.volume = Math.max(0, Math.min(1, prev.volume));
          if (typeof prev.muted === 'boolean') mainVideo.muted = prev.muted;
          if (wantPlay) mainVideo.play().catch(() => {});
        } catch (_) {}
      };
      if (mainVideo.readyState >= 1) applyResume();
      else mainVideo.addEventListener('loadedmetadata', applyResume, { once: true });
    } else {
      // Anderes Video geöffnet -> alten Mini-Player beenden
      clearState();
    }

    function captureWatchState(forcePlaying = null) {
      const currentId = videoId();
      if (!currentId) return false;
      const watchUrl = new URL(location.href);
      if (playlistPage) watchUrl.searchParams.set('v', currentId);
      const titleEl = document.getElementById('watch-title');
      const chEl = document.getElementById('watch-channel-link');
      const curTime = Number(mainVideo.currentTime || 0);
      const isPlaying = forcePlaying !== null ? Boolean(forcePlaying) : !mainVideo.paused;
      if (!isPlaying && curTime < 0.5) return false;
      if (mainVideo.ended) return false;
      writeState({
        id: currentId,
        title: (titleEl?.textContent || document.title || 'Video').trim().slice(0, 140),
        channel: (chEl?.textContent || '').trim().slice(0, 80),
        channelUrl: chEl?.getAttribute('href') || '',
        mediaUrl: mainVideo.getAttribute('src') || (apiPrefix + '/media/' + currentId),
        posterUrl: mainVideo.getAttribute('poster') || (apiPrefix + '/api/videos/' + currentId + '/thumbnail'),
        watchUrl: watchUrl.pathname + watchUrl.search,
        time: curTime,
        playing: isPlaying,
        volume: Number(mainVideo.volume ?? 1),
        muted: Boolean(mainVideo.muted),
      });
      return true;
    }

    // Mini-Player-Button in die Video-Aktionsleiste einfügen
    const voteGroup = document.getElementById('watch-vote-group');
    if (voteGroup && !voteGroup.querySelector('[data-open-mini-player]')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.openMiniPlayer = '1';
      btn.title = playlistPage ? 'Playlist im Mini-Player weiter abspielen' : 'Als Mini-Player unten rechts weiterlaufen lassen';
      btn.textContent = '⧉ Mini-Player';
      if (playlistPage) {
        const player = document.getElementById('watch-player');
        const placeholder = document.createElement('div');
        placeholder.className = 'watch-mini-placeholder';
        placeholder.hidden = true;
        const restore = document.createElement('button');
        restore.type = 'button';
        restore.textContent = 'Zum großen Player';
        placeholder.append(restore);
        player.before(placeholder);
        const actions = document.createElement('div');
        actions.className = 'watch-mini-actions';
        actions.innerHTML = '<button type="button" aria-label="Player vergrößern">⤢</button><button type="button" aria-label="Mini-Player schließen">✕</button>';
        player.append(actions);
        function undock() {
          delete player.dataset.miniDocked;
          placeholder.hidden = true;
          btn.setAttribute('aria-pressed', 'false');
          btn.focus({preventScroll: true});
        }
        restore.onclick = actions.firstElementChild.onclick = undock;
        actions.lastElementChild.onclick = () => {
          mainVideo.pause();
          document.getElementById('ad-player')?.pause();
          undock();
        };
        btn.setAttribute('aria-pressed', 'false');
        btn.onclick = () => {
          if (player.hasAttribute('data-mini-docked')) return undock();
          player.dataset.miniDocked = '';
          placeholder.hidden = false;
          btn.setAttribute('aria-pressed', 'true');
          actions.firstElementChild.focus({preventScroll: true});
        };
      } else {
        btn.addEventListener('click', () => {
          captureWatchState(true);
          location.href = (apiPrefix || '') + '/';
        });
      }
      voteGroup.append(btn);
    }

    // Beim Klick auf interne Links (außer anderes Video / Dialoge) automatisch als Mini-Player mitnehmen
    document.addEventListener('click', ev => {
      const a = ev.target?.closest?.('a[href]');
      if (!a || ev.defaultPrevented || a.target === '_blank' || a.hasAttribute('download') || a.matches('[data-site-info], [data-sal-rm-footer-link]')) return;
      if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0) return;
      let u;
      try { u = new URL(a.href, location.href); } catch (_) { return; }
      if (u.origin !== location.origin) return;
      if (u.pathname === location.pathname && u.search === location.search) return;
      if (/\/(?:watch|playlist|live|shorts)(?:\/|$)/i.test(u.pathname)) return;
      captureWatchState();
    }, true);
    return;
  }

  // 2. Auf allen anderen Seiten (nicht auf /live oder /admin-embeds): Mini-Player unten rechts anzeigen
  if (/\/live(\/|$)/i.test(location.pathname) || /\/embed(\/|$)/i.test(location.pathname)) return;
  const st = readState();
  if (!st) return;

  if (!document.querySelector('link[href*="/watch.css"]')) {
    const stylesheet = document.createElement('link');
    stylesheet.rel = 'stylesheet';
    stylesheet.href = apiPrefix + '/watch.css?v=20261208';
    document.head.append(stylesheet);
  }
  const style = document.createElement('style');
  style.textContent = `
    .sal-mini-player{position:fixed;right:18px;bottom:18px;z-index:9990;width:min(360px,calc(100vw - 24px));background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:14px;overflow:hidden;box-shadow:0 18px 46px rgba(0,0,0,.55);font-family:system-ui,-apple-system,sans-serif}
    .sal-mini-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;background:#111827;border-bottom:1px solid #1e293b}
    .sal-mini-meta{min-width:0;flex:1}
    .sal-mini-title{display:block;font-size:12.5px;font-weight:800;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-decoration:none}
    .sal-mini-title:hover{text-decoration:underline}
    .sal-mini-ch{display:block;font-size:11px;color:#94a3b8;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .sal-mini-btns{display:flex;gap:4px;flex:none}
    .sal-mini-btns button,.sal-mini-btns a{appearance:none;background:#1e293b!important;color:#fff!important;border:1px solid #334155!important;border-radius:8px!important;padding:4px 8px!important;font-size:12px!important;font-weight:700!important;line-height:1.2!important;cursor:pointer;text-decoration:none!important;display:inline-flex;align-items:center}
    .sal-mini-btns button:hover,.sal-mini-btns a:hover{background:#be123c!important;border-color:#fb7185!important}
    .sal-mini-video{display:block;width:100%;aspect-ratio:16/9;background:#000;object-fit:contain}
    @media(max-width:600px){.sal-mini-player{right:10px;bottom:10px;width:min(290px,calc(100vw - 20px))}}
  `;
  document.head.append(style);

  const box = document.createElement('aside');
  box.className = 'sal-mini-player';
  box.setAttribute('aria-label', 'Mini-Player');
  box.innerHTML = `
    <div class="sal-mini-head">
      <div class="sal-mini-meta">
        <a class="sal-mini-title" data-mp-expand href="#"></a>
        <span class="sal-mini-ch" data-mp-ch></span>
      </div>
      <div class="sal-mini-btns">
        <a data-mp-expand-btn href="#" title="Im großen Player öffnen">⤢</a>
        <button type="button" data-mp-close title="Mini-Player schließen" aria-label="Mini-Player schließen">✕</button>
      </div>
    </div>
    <div class="watch-player sal-mini-frame">
      <video class="sal-mini-video" playsinline preload="metadata"></video>
      <div class="player-controls">
        <label class="player-progress-label"><span class="sr-only">Position</span><input type="range" min="0" max="1000" value="0" data-mp-progress></label>
        <div class="player-buttons">
          <button type="button" data-mp-play aria-label="Wiedergabe">▶</button>
          <button type="button" data-mp-mute aria-label="Ton ausschalten">🔊</button>
          <span data-mp-time>0:00</span>
          <span class="player-spacer"></span>
          <button type="button" data-mp-fullscreen aria-label="Vollbild">⛶</button>
        </div>
      </div>
    </div>
  `;
  document.body.append(box);

  const titleA = box.querySelector('[data-mp-expand]');
  const expandA = box.querySelector('[data-mp-expand-btn]');
  const chSpan = box.querySelector('[data-mp-ch]');
  const closeBtn = box.querySelector('[data-mp-close]');
  const vid = box.querySelector('video');
  const frame = box.querySelector('.sal-mini-frame');
  const progress = box.querySelector('[data-mp-progress]');
  const play = box.querySelector('[data-mp-play]');
  const mute = box.querySelector('[data-mp-mute]');
  const time = box.querySelector('[data-mp-time]');
  const formatTime = seconds => {
    const total = Math.floor(seconds || 0);
    return Math.floor(total / 60) + ':' + String(total % 60).padStart(2, '0');
  };
  function updateControls() {
    const seekable = Number.isFinite(vid.duration) && vid.duration > 0;
    progress.disabled = !seekable;
    progress.value = seekable ? Math.round(1000 * vid.currentTime / vid.duration) : 0;
    play.textContent = vid.paused ? '▶' : '❚❚';
    play.setAttribute('aria-label', vid.paused ? 'Wiedergabe' : 'Pause');
    mute.textContent = vid.muted ? '🔇' : '🔊';
    mute.setAttribute('aria-label', vid.muted ? 'Ton einschalten' : 'Ton ausschalten');
    time.textContent = formatTime(vid.currentTime) + (seekable ? ' / ' + formatTime(vid.duration) : '');
  }
  for (const event of ['timeupdate', 'loadedmetadata', 'play', 'pause', 'volumechange', 'ended']) {
    vid.addEventListener(event, updateControls);
  }
  play.onclick = () => { if (vid.paused) vid.play().catch(() => {}); else vid.pause(); };
  mute.onclick = () => { vid.muted = !vid.muted; };
  progress.oninput = () => { if (!progress.disabled) vid.currentTime = vid.duration * progress.value / 1000; };
  const fullscreen = box.querySelector('[data-mp-fullscreen]');
  fullscreen.hidden = !frame.requestFullscreen;
  fullscreen.onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else frame.requestFullscreen().catch(() => {});
  };
  updateControls();

  const watchHref = st.watchUrl || (apiPrefix + '/watch/' + st.id);
  titleA.textContent = st.title || 'Video';
  titleA.href = watchHref;
  expandA.href = watchHref;
  chSpan.textContent = st.channel || '';
  vid.src = st.mediaUrl;
  if (st.posterUrl) vid.poster = st.posterUrl;

  let closed = false;
  function persistNow() {
    if (closed) return;
    writeState({
      ...st,
      time: Number(vid.currentTime || st.time || 0),
      playing: !vid.paused && !vid.ended,
      volume: Number(vid.volume ?? 1),
      muted: Boolean(vid.muted),
    });
  }

  vid.addEventListener('loadedmetadata', () => {
    try {
      if (st.time > 0.5 && isFinite(vid.duration || 0) && st.time < vid.duration - 1) {
        vid.currentTime = st.time;
      }
      if (typeof st.volume === 'number') vid.volume = Math.max(0, Math.min(1, st.volume));
      if (typeof st.muted === 'boolean') vid.muted = st.muted;
      if (st.playing) {
        vid.play().catch(() => {
          vid.muted = true;
          vid.play().catch(() => {});
        });
      }
    } catch (_) {}
  }, { once: true });

  const saveTimer = setInterval(persistNow, 600);
  vid.addEventListener('pause', persistNow);
  vid.addEventListener('play', persistNow);
  vid.addEventListener('ended', () => { closed = true; clearInterval(saveTimer); clearState(); });
  window.addEventListener('pagehide', persistNow);

  [titleA, expandA].forEach(a => a.addEventListener('click', () => persistNow()));
  closeBtn.addEventListener('click', () => {
    closed = true;
    clearInterval(saveTimer);
    try { vid.pause(); } catch (_) {}
    clearState();
    box.remove();
  });
})();
