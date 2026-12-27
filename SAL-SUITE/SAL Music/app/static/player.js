const player = document.querySelector("#global-player");

if (player) {
  const audio = player.querySelector("#global-audio");
  const video = document.querySelector("#global-video");
  const stage = document.querySelector("#player-stage");
  const largeCover = document.querySelector("#player-large-cover");
  const toggle = player.querySelector("[data-player-toggle]");
  const modeButton = player.querySelector("[data-player-mode]");
  const seek = player.querySelector("#player-seek");
  const time = player.querySelector("#player-time");
  const title = player.querySelector("#player-title");
  const artist = player.querySelector("#player-artist");
  const cover = player.querySelector("#player-cover");
  const errorMessage = player.querySelector("#player-error");
  const queueStatus = player.querySelector("#player-queue-status");
  const volume = player.querySelector("#player-volume");
  const queueDialog = document.querySelector("#player-queue-dialog");
  const queueList = document.querySelector("#player-queue-list");
  const queueButton = player.querySelector("[data-queue-open]");
  const repeatButton = player.querySelector("[data-player-repeat]");

  // Synced & under-video lyrics DOM
  const nowLyricsEl = document.querySelector("#now-lyrics");
  const videoLyricsBar = document.querySelector("#video-lyrics-bar");
  const videoLyricsToggle = videoLyricsBar?.querySelector("[data-video-lyrics-toggle]");
  const videoLyricsBadge = videoLyricsBar?.querySelector("[data-video-lyrics-badge]");
  const videoLyricsBody = videoLyricsBar?.querySelector("[data-video-lyrics-body]");
  const videoLyricsSynced = videoLyricsBar?.querySelector("[data-video-lyrics-synced]");
  const videoLyricsPlain = videoLyricsBar?.querySelector("[data-video-lyrics-plain]");
  const videoLyricPrev = videoLyricsBar?.querySelector("[data-video-lyric-prev]");
  const videoLyricCurrent = videoLyricsBar?.querySelector("[data-video-lyric-current]");
  const videoLyricNext = videoLyricsBar?.querySelector("[data-video-lyric-next]");

  let queue = [];
  let queueName = "";
  const nowList = document.querySelector("#now-queue-list");
  let currentIndex = -1;
  let mode = "audio";
  let repeat = "off";
  let requestNumber = 0;
  let queueLoad = Promise.resolve();
  let appendChain = Promise.resolve();
  let switchNumber = 0;

  // Lyrics state
  let parsedLrc = [];
  let activeLyricIdx = -1;
  let userManualScrollUntil = 0;
  let videoLyricsCollapsed = false;
  let currentPlainLyrics = "";

  // Gentle next-track preload state
  let preloadedTrackId = null;
  const preloadAudio = document.createElement("audio");
  preloadAudio.preload = "metadata";

  audio.volume = video.volume = Number(volume.value);

  const activeMedia = () => mode === "video" ? video : audio;
  const formatTime = (seconds) => {
    if (!Number.isFinite(seconds)) return "0:00";
    const value = Math.floor(seconds);
    return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
  };

  // --- LRC Parser & Synced Lyrics ---
  const LRC_LINE_RE = /\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
  const LRC_META_RE = /^\[(ti|ar|al|by|offset|re|ve|length):[^\]]*\]$/i;

  function parseLrc(raw) {
    if (!raw) return [];
    const entries = [];
    for (const rawLine of String(raw).split(/\r?\n/)) {
      const trimmed = rawLine.trim();
      if (!trimmed || LRC_META_RE.test(trimmed)) continue;
      const times = [];
      let match;
      LRC_LINE_RE.lastIndex = 0;
      while ((match = LRC_LINE_RE.exec(trimmed)) !== null) {
        const min = parseInt(match[1], 10) || 0;
        const sec = parseInt(match[2], 10) || 0;
        const fracRaw = match[3] || "0";
        const frac = fracRaw.length === 3 ? parseInt(fracRaw, 10) / 1000 : parseInt(fracRaw.padEnd(2, "0"), 10) / 100;
        times.push(min * 60 + sec + frac);
      }
      if (!times.length) continue;
      const text = trimmed.replace(LRC_LINE_RE, "").trim();
      if (!text) continue;
      for (const t of times) {
        entries.push({ time: t, text });
      }
    }
    entries.sort((a, b) => a.time - b.time);
    return entries;
  }

  function stripLrcTags(raw) {
    if (!raw) return "";
    return String(raw)
      .split(/\r?\n/)
      .filter((line) => !LRC_META_RE.test(line.trim()))
      .map((line) => line.replace(LRC_LINE_RE, "").trim())
      .join("\n")
      .trim();
  }

  function renderLyricsForItem(item) {
    parsedLrc = [];
    activeLyricIdx = -1;
    const rawSynced = (item?.lyrics_synced || "").trim();
    const rawPlain = (item?.lyrics || "").trim();
    const lrcCandidate = rawSynced || rawPlain;
    parsedLrc = parseLrc(lrcCandidate);
    currentPlainLyrics = stripLrcTags(rawPlain || rawSynced);

    if (nowLyricsEl) {
      nowLyricsEl.replaceChildren();
      if (parsedLrc.length) {
        const header = document.createElement("div");
        header.className = "lyrics-meta-header";
        const badge = document.createElement("span");
        badge.className = "lyrics-sync-badge";
        badge.textContent = item?.lyrics_source === "ai" ? "✨ KI-synchronisiert" : "✨ Synchronisiert";
        const hint = document.createElement("small");
        hint.className = "muted";
        hint.textContent = "Zeile antippen zum Springen";
        header.append(badge, hint);
        nowLyricsEl.append(header);

        const list = document.createElement("div");
        list.className = "lyrics-synced-list";
        parsedLrc.forEach((entry, idx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "lyric-line";
          btn.dataset.lyricIndex = String(idx);
          btn.textContent = entry.text;
          btn.addEventListener("click", () => {
            const media = activeMedia();
            if (Number.isFinite(media.duration) || media.readyState >= 1) {
              media.currentTime = Math.max(0, entry.time);
              updateLyricsSync(entry.time, true);
              if (media.paused) play(media);
            }
          });
          list.append(btn);
        });
        nowLyricsEl.append(list);
      } else if (currentPlainLyrics) {
        const stanzas = currentPlainLyrics.split(/\n{2,}/);
        stanzas.forEach((stanza) => {
          const p = document.createElement("p");
          p.className = "lyric-stanza";
          p.textContent = stanza.trim();
          nowLyricsEl.append(p);
        });
      } else {
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = "Kein Songtext verfügbar.";
        nowLyricsEl.append(empty);
      }
    }

    updateVideoLyricsVisibility();
    updateLyricsSync(activeMedia().currentTime || 0, true);
  }

  function updateVideoLyricsVisibility() {
    if (!videoLyricsBar) return;
    const hasAny = parsedLrc.length > 0 || Boolean(currentPlainLyrics);
    const shouldShow = mode === "video" && hasAny;
    videoLyricsBar.hidden = !shouldShow;
    if (!shouldShow) return;

    if (videoLyricsBadge) videoLyricsBadge.hidden = parsedLrc.length === 0;
    if (videoLyricsBody) videoLyricsBody.hidden = videoLyricsCollapsed;
    if (videoLyricsToggle) videoLyricsToggle.setAttribute("aria-expanded", String(!videoLyricsCollapsed));

    if (parsedLrc.length > 0) {
      if (videoLyricsSynced) videoLyricsSynced.hidden = false;
      if (videoLyricsPlain) videoLyricsPlain.hidden = true;
    } else {
      if (videoLyricsSynced) videoLyricsSynced.hidden = true;
      if (videoLyricsPlain) {
        videoLyricsPlain.hidden = false;
        videoLyricsPlain.textContent = currentPlainLyrics;
      }
    }
  }

  function updateLyricsSync(currentSec, force = false) {
    if (!parsedLrc.length) return;
    let idx = -1;
    for (let i = 0; i < parsedLrc.length; i++) {
      if (parsedLrc[i].time <= currentSec + 0.15) idx = i;
      else break;
    }
    if (idx === activeLyricIdx && !force) return;
    activeLyricIdx = idx;

    if (nowLyricsEl) {
      const nodes = nowLyricsEl.querySelectorAll(".lyric-line");
      nodes.forEach((node, i) => {
        node.classList.toggle("is-active", i === idx);
        node.classList.toggle("is-past", idx >= 0 && i < idx);
      });
      if (idx >= 0 && !nowLyricsEl.hidden && Date.now() > userManualScrollUntil) {
        const activeNode = nodes[idx];
        if (activeNode && typeof activeNode.scrollIntoView === "function") {
          activeNode.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }
    }

    if (videoLyricsSynced && !videoLyricsSynced.hidden) {
      if (videoLyricPrev) videoLyricPrev.textContent = idx > 0 ? parsedLrc[idx - 1].text : "";
      if (videoLyricCurrent) videoLyricCurrent.textContent = idx >= 0 ? parsedLrc[idx].text : (parsedLrc[0]?.text || "♪");
      if (videoLyricNext) videoLyricNext.textContent = idx + 1 < parsedLrc.length ? parsedLrc[idx + 1].text : "";
    }
  }

  const nowDetails = document.querySelector(".now-playing-details");
  const pauseAutoScroll = () => { userManualScrollUntil = Date.now() + 4000; };
  nowDetails?.addEventListener("wheel", pauseAutoScroll, { passive: true });
  nowDetails?.addEventListener("touchstart", pauseAutoScroll, { passive: true });

  videoLyricsToggle?.addEventListener("click", () => {
    videoLyricsCollapsed = !videoLyricsCollapsed;
    updateVideoLyricsVisibility();
  });

  // --- Media Session API ---
  function updateMediaSessionMetadata(item) {
    if (!("mediaSession" in navigator) || typeof MediaMetadata === "undefined" || !item) return;
    try {
      const artwork = item.cover ? [{ src: new URL(item.cover, location.href).href, sizes: "512x512", type: "image/webp" }] : [];
      navigator.mediaSession.metadata = new MediaMetadata({
        title: item.title || "SAL Music",
        artist: item.artist || "",
        album: item.release_title || "",
        artwork,
      });
    } catch (_) {}
  }

  function updateMediaSessionPosition(media) {
    if (!("mediaSession" in navigator) || typeof navigator.mediaSession.setPositionState !== "function") return;
    if (!Number.isFinite(media.duration) || media.duration <= 0) return;
    try {
      navigator.mediaSession.setPositionState({
        duration: media.duration,
        playbackRate: media.playbackRate || 1,
        position: Math.min(media.currentTime || 0, media.duration),
      });
    } catch (_) {}
  }

  if ("mediaSession" in navigator) {
    try {
      navigator.mediaSession.setActionHandler("play", () => {
        const m = activeMedia();
        if (currentIndex >= 0) play(m);
      });
      navigator.mediaSession.setActionHandler("pause", () => { activeMedia().pause(); });
      navigator.mediaSession.setActionHandler("previoustrack", () => {
        if (currentIndex > 0) loadTrack(currentIndex - 1, mode);
        else if (currentIndex === 0) { activeMedia().currentTime = 0; }
      });
      navigator.mediaSession.setActionHandler("nexttrack", () => {
        if (currentIndex + 1 < queue.length) loadTrack(currentIndex + 1, mode);
        else if (repeat === "all" && queue.length) loadTrack(0, mode);
      });
      navigator.mediaSession.setActionHandler("seekto", (details) => {
        const m = activeMedia();
        if (details && Number.isFinite(details.seekTime) && Number.isFinite(m.duration)) {
          m.currentTime = Math.max(0, Math.min(details.seekTime, m.duration));
          updateTime();
        }
      });
    } catch (_) {}
  }

  function maybePreloadNextTrack(media) {
    if (!Number.isFinite(media.duration) || media.duration <= 10) return;
    if (media.currentTime / media.duration < 0.7) return;
    const nextItem = queue[currentIndex + 1];
    if (!nextItem || preloadedTrackId === nextItem.id) return;
    preloadedTrackId = nextItem.id;
    if (navigator.onLine === false) return;
    (async () => {
      try {
        const cached = window.salMusicOffline ? await window.salMusicOffline.isCached(nextItem.id) : false;
        if (!cached) {
          preloadAudio.src = `/stream/${nextItem.id}`;
          preloadAudio.load();
        }
      } catch (_) {}
    })();
  }

  const updateTime = () => {
    const media = activeMedia();
    time.textContent = `${formatTime(media.currentTime)} / ${formatTime(media.duration)}`;
    seek.value = Number.isFinite(media.duration) && media.duration > 0
      ? String(Math.round((media.currentTime / media.duration) * 1000)) : "0";
    updateLyricsSync(media.currentTime || 0);
    maybePreloadNextTrack(media);
  };
  const showError = (message, error) => {
    errorMessage.textContent = message;
    if (error) console.error(message, error);
  };
  const play = async (media) => {
    try {
      await media.play();
      showError("");
    } catch (error) {
      if (media === activeMedia()) showError("Wiedergabe fehlgeschlagen. Bitte erneut versuchen.", error);
    }
  };
  const setQueueOpen = (open) => {
    queueDialog.hidden = !open;
    queueButton.setAttribute("aria-expanded", String(open));
    queueButton.setAttribute("aria-label", open ? "Warteschlange schließen" : "Warteschlange öffnen");
  };
  const renderQueue = () => {
    queueList.replaceChildren();
    nowList.replaceChildren();
    document.querySelector("#now-source").textContent = "Wiedergabe über: " + (queueName || queue[currentIndex]?.release_title || "Warteschlange");
    queue.forEach((item, index) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = `${index + 1}. ${item.title} – ${item.artist}`;
      if (index === currentIndex) button.setAttribute("aria-current", "true");
      button.addEventListener("click", () => {
        setQueueOpen(false);
        loadTrack(index);
      });
      li.append(button);
      queueList.append(li);
      const row = document.createElement("li");
      const control = document.createElement("button"); control.type = "button";
      if (index === currentIndex) control.setAttribute("aria-current", "true");
      const art = document.createElement("span"); art.className = "now-thumb"; setCover(art, item.cover);
      const info = document.createElement("span"); const name = document.createElement("strong"); name.textContent = item.title;
      const by = document.createElement("small"); by.textContent = item.artist; info.append(name, by);
      control.append(art, info); control.addEventListener("click", () => loadTrack(index)); row.append(control); nowList.append(row);
    });
    if (!queue.length) {
      const li = document.createElement("li");
      li.textContent = "Die Warteschlange ist leer.";
      queueList.append(li);
    }
  };
  const setCover = (container, url) => {
    if (!url) {
      container.replaceChildren(document.createTextNode("♫"));
      return;
    }
    const image = document.createElement("img");
    image.src = url;
    image.alt = "";
    image.addEventListener("error", () => container.replaceChildren(document.createTextNode("♫")), { once: true });
    container.replaceChildren(image);
  };
  const renderMode = () => {
    const hasVideo = Boolean(queue[currentIndex]?.video);
    modeButton.hidden = !hasVideo;
    modeButton.textContent = mode === "audio" ? "Video" : "Song";
    modeButton.setAttribute("aria-label", mode === "audio" ? "Zum Musikvideo wechseln" : "Zum Song wechseln");
    video.hidden = mode !== "video";
    largeCover.hidden = mode === "video";
    updateVideoLyricsVisibility();
  };
  const reactionButtons = [...player.querySelectorAll("[data-player-reaction]")];
  const musicRoot = new URL(document.querySelector(".brand").href);
  let reactionRequest = 0;
  let reactionBusy = false;
  function renderReaction(value) {
    reactionButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.playerReaction === value)));
  }
  async function loadReaction(id) {
    const request = ++reactionRequest;
    renderReaction(null);
    reactionButtons.forEach((button) => { button.disabled = true; });
    if (navigator.onLine === false) return;
    try {
      const response = await fetch(new URL(`tracks/${id}/reaction`, musicRoot), { credentials: "same-origin" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (request !== reactionRequest) return;
      renderReaction(data.reaction);
      reactionButtons.forEach((button) => { button.disabled = false; });
    } catch (_) {
      if (request === reactionRequest && navigator.onLine !== false) showError("Bewertung konnte nicht geladen werden.");
    }
  }
  reactionButtons.forEach((button) => button.addEventListener("click", async () => {
    if (reactionBusy || currentIndex < 0) return;
    if (!document.body.dataset.userId) { window.salMusicNavigate(new URL("login", musicRoot).href); return; }
    const id = queue[currentIndex].id;
    const request = reactionRequest;
    reactionBusy = true;
    reactionButtons.forEach((item) => { item.disabled = true; });
    try {
      const body = new URLSearchParams({reaction: button.dataset.playerReaction, csrf_token: player.dataset.csrfToken});
      const response = await fetch(new URL(`tracks/${id}/reaction`, musicRoot), {method: "POST", body, credentials: "same-origin", headers: {Accept: "application/json"}});
      if (!response.ok) throw new Error();
      const data = await response.json();
      document.querySelectorAll(`[data-track-like-count="${id}"]`).forEach((item) => { item.textContent = data.likes; });
      if (request === reactionRequest) renderReaction(data.reaction);
    } catch (_) {
      if (request === reactionRequest) showError("Bewertung konnte nicht gespeichert werden.");
    } finally {
      reactionBusy = false;
      if (request === reactionRequest) reactionButtons.forEach((item) => { item.disabled = false; });
    }
  }));

  async function fetchTrackMetadataWithOfflineFallback(id) {
    if (navigator.onLine !== false) {
      try {
        const metaUrl = new URL(`tracks/${encodeURIComponent(id)}/metadata`, musicRoot);
        const response = await fetch(metaUrl, { credentials: "same-origin", cache: "no-store" });
        if (response.ok) return await response.json();
      } catch (_) {}
    }
    if (window.salMusicOffline && typeof window.salMusicOffline.getTrackMeta === "function") {
      const offlineMeta = await window.salMusicOffline.getTrackMeta(id);
      if (offlineMeta) return offlineMeta;
    }
    throw new Error(`Titel ${id} nicht verfügbar`);
  }

  const loadTrack = async (index, initialMode = "audio") => {
    if (index < 0 || index >= queue.length) return;
    switchNumber++;
    preloadedTrackId = null;
    audio.pause();
    video.pause();
    currentIndex = index;
    const item = queue[index];
    const commentsButton = player.querySelector("[data-player-comments]");
    commentsButton.disabled = false;
    commentsButton.dataset.commentsTrack = item.id;
    document.dispatchEvent(new CustomEvent("sal:current-track", {detail: {id: item.id}}));
    const offlineButton = player.querySelector("[data-player-offline]");
    if (offlineButton) {
      const canOffline = document.body.dataset.canOffline === "1";
      offlineButton.disabled = false;
      offlineButton.dataset.trackId = String(item.id);
      offlineButton.dataset.trackTitle = item.title || "";
      offlineButton.dataset.trackArtist = item.artist || "";
      offlineButton.dataset.trackCover = item.cover || "";
      if (!canOffline) {
        offlineButton.textContent = "🔒";
        offlineButton.title = "Offline-Download ab Premium (klicken für Mitgliedschaften)";
      } else if (window.salMusicOffline) {
        window.salMusicOffline.isCached(item.id).then((saved) => {
          if (queue[currentIndex]?.id === item.id) {
            offlineButton.textContent = saved ? "✅" : "⬇";
            offlineButton.title = saved ? "Im Offline-Cache gespeichert (klicken zum Entfernen)" : "Im Browser-/App-Cache offline speichern";
            offlineButton.setAttribute("aria-pressed", String(saved));
          }
        });
      }
    }
    const menuButton = player.querySelector("[data-player-menu]");
    menuButton.dataset.trackMenu = item.id;
    menuButton.dataset.trackTitle = item.title;
    menuButton.disabled = false;
    loadReaction(item.id);
    mode = initialMode === "video" && item.video && navigator.onLine !== false ? "video" : "audio";
    title.textContent = document.querySelector("#player-large-title").textContent = item.title;
    const titleLink = document.querySelector("#player-title-link");
    titleLink.href = item.track_url || new URL(`tracks/${encodeURIComponent(item.id)}`, musicRoot).href;
    titleLink.hidden = false;
    document.querySelector("#player-large-artist").textContent = item.artist;
    const linkText = (node, label, href) => { const a = document.createElement("a"); a.textContent = label || ""; a.href = href || "#"; node.replaceChildren(a); };
    linkText(artist, item.artist, item.artist_url);
    linkText(document.querySelector("#player-release"), item.release_title, item.release_url);

    renderLyricsForItem(item);
    // If lyrics weren't present on the queued item yet, refresh metadata from server while online
    if (navigator.onLine !== false && !((item.lyrics_synced || "").trim()) && !((item.lyrics || "").trim())) {
      const refreshSwitch = switchNumber;
      fetchTrackMetadataWithOfflineFallback(item.id).then((fresh) => {
        if (refreshSwitch !== switchNumber || !fresh) return;
        if ((fresh.lyrics_synced || "").trim() || (fresh.lyrics || "").trim()) {
          item.lyrics = fresh.lyrics || item.lyrics || "";
          item.lyrics_synced = fresh.lyrics_synced || item.lyrics_synced || "";
          item.lyrics_source = fresh.lyrics_source || item.lyrics_source || "";
          renderLyricsForItem(item);
        }
      }).catch(() => {});
    }

    const loadingSwitch = switchNumber;
    const cachedUrl = window.salMusicOffline ? await window.salMusicOffline.getCachedAudioUrl(item.id) : "";
    const cachedCover = (!item.cover || navigator.onLine === false) && window.salMusicOffline?.getCachedCoverUrl
      ? await window.salMusicOffline.getCachedCoverUrl(item.id)
      : "";
    if (loadingSwitch !== switchNumber) return;

    const effectiveCover = cachedCover || item.cover;
    setCover(cover, effectiveCover);
    setCover(largeCover, effectiveCover);
    updateMediaSessionMetadata({ ...item, cover: effectiveCover });

    audio.src = cachedUrl || `/stream/${item.id}`;
    if (item.video && navigator.onLine !== false) video.src = item.video;
    else { video.removeAttribute("src"); video.load(); }
    if (mode === "video") { stage.hidden = false; document.dispatchEvent(new Event("sal:stage-change")); }
    renderMode();
    renderQueue();
    updateTime();
    showError("");
    await play(activeMedia());
  };

  window.salMusicPlayOfflineQueue = async (tracks, startIndex = 0, name = "Offline-Musik") => {
    if (!Array.isArray(tracks) || !tracks.length) return;
    requestNumber++;
    queueName = name || "Offline-Musik";
    queue = tracks;
    const idx = Math.max(0, Math.min(Number(startIndex) || 0, queue.length - 1));
    await loadTrack(idx, "audio");
  };

  const offlineBtn = player.querySelector("[data-player-offline]");
  offlineBtn?.addEventListener("click", async () => {
    if (currentIndex < 0) return;
    if (document.body.dataset.canOffline !== "1") {
      window.location.href = new URL("memberships", musicRoot).href;
      return;
    }
    if (!window.salMusicOffline) return;
    const item = queue[currentIndex];
    offlineBtn.disabled = true;
    try {
      const saved = await window.salMusicOffline.isCached(item.id);
      if (saved) {
        await window.salMusicOffline.removeTrack(item.id);
        offlineBtn.textContent = "⬇";
        offlineBtn.setAttribute("aria-pressed", "false");
        offlineBtn.title = "Im Browser-/App-Cache offline speichern";
        queueStatus.textContent = "Aus Offline-Cache entfernt.";
      } else {
        offlineBtn.textContent = "⏳";
        const bytes = await window.salMusicOffline.saveTrack(item);
        offlineBtn.textContent = "✅";
        offlineBtn.setAttribute("aria-pressed", "true");
        offlineBtn.title = "Im Offline-Cache gespeichert (klicken zum Entfernen)";
        queueStatus.textContent = "Offline im Cache gespeichert (" + window.salMusicOffline.formatMb(bytes) + ").";
      }
    } catch (err) {
      offlineBtn.textContent = "⬇";
      showError(err?.message || "Offline-Speichern fehlgeschlagen.");
    } finally {
      offlineBtn.disabled = false;
    }
  });

  const makeQueue = (ids, initialMode = "audio", startId = null) => {
    const request = ++requestNumber;
    showError("");
    queueLoad = (async () => {
     try {
      const items = [];
      for (let offset = 0; offset < ids.length; offset += 4) {
        if (request !== requestNumber) return;
        const batch = await Promise.allSettled(ids.slice(offset, offset + 4).map((id) => fetchTrackMetadataWithOfflineFallback(id)));
        items.push(...batch.filter(x => x.status === "fulfilled").map(x => x.value));
      }
      if (request !== requestNumber) return;
      if (!items.length || (startId !== null && !items.some(x => String(x.id) === String(startId)))) throw new Error("Titel nicht verfügbar");
      queue = items;
      if (queue.length) {
        const index = startId === null ? 0 : queue.findIndex((item) => String(item.id) === String(startId));
        await loadTrack(Math.max(0, index), initialMode);
      }
      else renderQueue();
     } catch (error) {
      if (request === requestNumber) showError("Warteschlange konnte nicht geladen werden.", error);
     }
    })();
    return queueLoad;
  };
  const addToQueue = (id, playNext) => {
    const request = requestNumber;
    const pendingLoad = queueLoad;
    appendChain = appendChain.then(async () => {
      await pendingLoad;
      if (request !== requestNumber) throw new Error("Die Warteschlange wurde inzwischen geändert.");
      const item = await fetchTrackMetadataWithOfflineFallback(id);
      if (request !== requestNumber) throw new Error("Die Warteschlange wurde inzwischen geändert.");
      if (playNext && currentIndex >= 0) queue.splice(currentIndex + 1, 0, item);
      else queue.push(item);
      renderQueue();
      queueStatus.textContent = `${item.title} ${playNext && currentIndex >= 0 ? "spielt als Nächstes" : "zur Warteschlange hinzugefügt"}.`;
    }).catch((error) => {
      console.error("Hinzufügen zur Warteschlange fehlgeschlagen:", error);
      queueStatus.textContent = `Titel konnte nicht zur Warteschlange hinzugefügt werden: ${error.message}`;
    });
  };
  document.addEventListener("click", (event) => {
    const addButton = event.target.closest("[data-queue-track]");
    const queueButton = event.target.closest("[data-play-queue]");
    const trackButton = event.target.closest("[data-play-track]");
    if (addButton) addToQueue(addButton.dataset.queueTrack, addButton.hasAttribute("data-queue-next"));
    else if (queueButton) { queueName = queueButton.dataset.queueName || ""; makeQueue(queueButton.dataset.playQueue.split(",").filter(Boolean)); }
    else if (trackButton) {
      if (trackButton.matches("a") && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)) return;
      event.preventDefault();
      const context = trackButton.closest("[data-context-queue]");
      queueName = context?.dataset.queueName || "";
      const ids = context ? context.dataset.contextQueue.split(",").filter(Boolean) : [trackButton.dataset.playTrack];
      makeQueue(ids, trackButton.hasAttribute("data-play-video") ? "video" : "audio", trackButton.dataset.playTrack);
    }
  });
  toggle.addEventListener("click", () => {
    const media = activeMedia();
    if (currentIndex < 0) { if (queue.length) loadTrack(0); return; }
    if (media.paused) play(media);
    else media.pause();
  });
  player.querySelector("[data-player-previous]").addEventListener("click", () => loadTrack(Math.max(0, currentIndex - 1), mode));
  player.querySelector("[data-player-next]").addEventListener("click", () => loadTrack(currentIndex + 1, mode));
  modeButton.addEventListener("click", () => {
    if (!queue[currentIndex]?.video) return;
    const source = activeMedia();
    const position = source.currentTime;
    const wasPlaying = !source.paused;
    source.pause();
    mode = mode === "audio" ? "video" : "audio";
    const target = activeMedia();
    const currentSwitch = ++switchNumber;
    const seekAndPlay = () => {
      if (currentSwitch !== switchNumber || target !== activeMedia()) return;
      target.currentTime = Number.isFinite(target.duration) ? Math.min(position, target.duration) : position;
      updateTime();
      if (wasPlaying) play(target);
    };
    if (target.readyState >= 1) seekAndPlay();
    else target.addEventListener("loadedmetadata", seekAndPlay, { once: true });
    if (mode === "video") { stage.hidden = false; document.dispatchEvent(new Event("sal:stage-change")); }
    renderMode();
    updateTime();
  });
  for (const media of [audio, video]) {
    media.addEventListener("ended", () => {
      if (media !== activeMedia()) return;
      if (repeat === "one") { media.currentTime = 0; play(media); }
      else if (currentIndex + 1 < queue.length) loadTrack(currentIndex + 1, mode);
      else if (repeat === "all" && queue.length) loadTrack(0, mode);
    });
    media.addEventListener("play", () => {
      if (media === activeMedia()) {
        toggle.textContent = "⏸";
        toggle.setAttribute("aria-label", "Pause");
        if ("mediaSession" in navigator) navigator.mediaSession.playbackState = "playing";
        updateMediaSessionPosition(media);
      }
    });
    media.addEventListener("pause", () => {
      if (media === activeMedia()) {
        toggle.textContent = "▶";
        toggle.setAttribute("aria-label", "Abspielen");
        if ("mediaSession" in navigator) navigator.mediaSession.playbackState = "paused";
        updateMediaSessionPosition(media);
      }
    });
    media.addEventListener("timeupdate", () => { if (media === activeMedia()) updateTime(); });
    media.addEventListener("loadedmetadata", () => {
      if (media === activeMedia()) {
        updateTime();
        updateMediaSessionPosition(media);
      }
    });
    media.addEventListener("error", () => { if (media === activeMedia() && media.getAttribute("src")) showError("Mediendatei konnte nicht geladen werden."); });
  }
  seek.addEventListener("input", () => {
    const media = activeMedia();
    if (Number.isFinite(media.duration)) {
      media.currentTime = (Number(seek.value) / 1000) * media.duration;
      updateLyricsSync(media.currentTime, true);
      updateMediaSessionPosition(media);
    }
  });
  volume.addEventListener("input", () => { audio.volume = video.volume = Number(volume.value); });
  const toggleStage = () => { stage.hidden = !stage.hidden; setQueueOpen(false); document.dispatchEvent(new Event("sal:stage-change")); };
  player.querySelectorAll("[data-player-expand]").forEach(button => button.addEventListener("click", toggleStage));
  player.addEventListener("click", event => { if (!event.target.closest("button,a,input,label") && currentIndex >= 0) toggleStage(); });
  stage.querySelectorAll("[data-now-tab]").forEach(button => button.addEventListener("click", () => {
    stage.querySelectorAll("[data-now-tab]").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    document.querySelector("#now-queue").hidden = button.dataset.nowTab !== "queue";
    document.querySelector("#now-lyrics").hidden = button.dataset.nowTab !== "lyrics";
    document.querySelector("#now-comments").hidden = button.dataset.nowTab !== "comments";
    if (button.dataset.nowTab === "lyrics") {
      const curItem = queue[currentIndex];
      if (curItem && navigator.onLine !== false && !parsedLrc.length && !currentPlainLyrics) {
        const refreshSwitch = switchNumber;
        fetchTrackMetadataWithOfflineFallback(curItem.id).then((fresh) => {
          if (refreshSwitch !== switchNumber || !fresh) return;
          if ((fresh.lyrics_synced || "").trim() || (fresh.lyrics || "").trim()) {
            curItem.lyrics = fresh.lyrics || curItem.lyrics || "";
            curItem.lyrics_synced = fresh.lyrics_synced || curItem.lyrics_synced || "";
            curItem.lyrics_source = fresh.lyrics_source || curItem.lyrics_source || "";
            renderLyricsForItem(curItem);
          }
        }).catch(() => {});
      } else {
        updateLyricsSync(activeMedia().currentTime || 0, true);
      }
    }
    document.dispatchEvent(new Event("sal:stage-change"));
  }));

  stage.querySelector("[data-player-fullscreen]").addEventListener("click", async () => {
    try {
      if (document.fullscreenElement === document.documentElement) await document.exitFullscreen();
      else if (document.documentElement.requestFullscreen) await document.documentElement.requestFullscreen();
      else showError("Vollbild wird von diesem Browser nicht unterstützt.");
    } catch (error) {
      showError("Vollbild konnte nicht geöffnet werden.", error);
    }
  });
  document.addEventListener("fullscreenchange", () => {
    stage.querySelector("[data-player-fullscreen]").textContent =
      document.fullscreenElement === document.documentElement ? "Vollbild beenden" : "Vollbild";
  });
  stage.querySelector("[data-player-close]").addEventListener("click", async () => {
    stage.hidden = true;
    document.dispatchEvent(new Event("sal:stage-change"));
    if (document.fullscreenElement === document.documentElement) {
      try { await document.exitFullscreen(); }
      catch (error) { showError("Vollbild konnte nicht beendet werden.", error); }
    }
  });
  repeatButton.addEventListener("click", () => {
    repeat = repeat === "off" ? "all" : repeat === "all" ? "one" : "off";
    const label = repeat === "all" ? "Wiederholung: alle Titel" : repeat === "one" ? "Wiederholung: ein Titel" : "Wiederholung: aus";
    repeatButton.textContent = repeat === "one" ? "↻¹" : "↻";
    repeatButton.setAttribute("aria-label", label);
    repeatButton.title = label;
    repeatButton.setAttribute("aria-pressed", String(repeat !== "off"));
  });
  queueButton.addEventListener("click", () => {
    setQueueOpen(queueDialog.hidden);
    if (!queueDialog.hidden) renderQueue();
  });
  queueDialog.querySelector("[data-queue-close]").addEventListener("click", () => {
    setQueueOpen(false);
    queueButton.focus();
  });
}
