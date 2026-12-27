(() => {
  const DB_NAME = "sal-music-offline-db";
  const DB_VERSION = 2;
  const STORE_META = "tracks";
  const STORE_BLOBS = "blobs";
  const STORE_PLAYLISTS = "playlists";
  const CACHE_NAME = "sal-music-offline-v1";
  const blobUrlCache = new Map();
  const coverUrlCache = new Map();

  function openDb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_META)) db.createObjectStore(STORE_META, { keyPath: "id" });
        if (!db.objectStoreNames.contains(STORE_BLOBS)) db.createObjectStore(STORE_BLOBS, { keyPath: "id" });
        if (!db.objectStoreNames.contains(STORE_PLAYLISTS)) db.createObjectStore(STORE_PLAYLISTS, { keyPath: "id" });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbGet(store, key) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, "readonly");
      const req = tx.objectStore(store).get(String(key));
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbPut(store, val) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, "readwrite");
      tx.objectStore(store).put(val);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function idbDelete(store, key) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, "readwrite");
      tx.objectStore(store).delete(String(key));
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function idbAll(store) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, "readonly");
      const req = tx.objectStore(store).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  }

  function cacheKeyFor(id) {
    return new URL("/__sal_offline_track__/" + encodeURIComponent(String(id)), location.origin).href;
  }

  function coverCacheKeyFor(id) {
    return new URL("/__sal_offline_cover__/" + encodeURIComponent(String(id)), location.origin).href;
  }

  async function putBlob(id, blob, contentType) {
    if ("caches" in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.put(cacheKeyFor(id), new Response(blob, { headers: { "Content-Type": contentType || "audio/mpeg" } }));
        await idbDelete(STORE_BLOBS, id).catch(() => {});
        return;
      } catch (_) {}
    }
    await idbPut(STORE_BLOBS, { id: String(id), blob, contentType: contentType || "audio/mpeg" });
  }

  async function getBlob(id) {
    if ("caches" in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        const match = await cache.match(cacheKeyFor(id));
        if (match) return await match.blob();
      } catch (_) {}
    }
    const rec = await idbGet(STORE_BLOBS, id);
    return rec?.blob || null;
  }

  async function cacheCoverImage(id, coverUrl) {
    if (!coverUrl || !("caches" in window)) return;
    try {
      const res = await fetch(coverUrl, { credentials: "same-origin" });
      if (!res.ok) return;
      const blob = await res.blob();
      const cache = await caches.open(CACHE_NAME);
      await cache.put(coverCacheKeyFor(id), new Response(blob, { headers: { "Content-Type": res.headers.get("Content-Type") || "image/webp" } }));
      if (coverUrlCache.has(String(id))) {
        URL.revokeObjectURL(coverUrlCache.get(String(id)));
        coverUrlCache.delete(String(id));
      }
    } catch (_) {}
  }

  async function getCachedCoverUrl(id) {
    const key = String(id);
    if (coverUrlCache.has(key)) return coverUrlCache.get(key);
    if (!("caches" in window)) return "";
    try {
      const cache = await caches.open(CACHE_NAME);
      const match = await cache.match(coverCacheKeyFor(key));
      if (!match) return "";
      const blob = await match.blob();
      const url = URL.createObjectURL(blob);
      coverUrlCache.set(key, url);
      return url;
    } catch (_) {
      return "";
    }
  }

  async function getCachedAudioUrl(id) {
    const key = String(id);
    if (blobUrlCache.has(key)) return blobUrlCache.get(key);
    try {
      const blob = await getBlob(key);
      if (!blob) return "";
      const url = URL.createObjectURL(blob);
      blobUrlCache.set(key, url);
      return url;
    } catch (_) {
      return "";
    }
  }

  async function isCached(id) {
    try {
      return Boolean(await idbGet(STORE_META, id));
    } catch (_) {
      return false;
    }
  }

  async function getTrackMeta(id) {
    try {
      const rec = await idbGet(STORE_META, id);
      if (!rec) return null;
      const cachedCover = await getCachedCoverUrl(id);
      return {
        ...rec,
        id: Number(rec.id) || rec.id,
        cover: cachedCover || rec.cover || null,
        artist_url: rec.artist_url || "/",
        track_url: rec.track_url || `/tracks/${rec.id}`,
        release_title: rec.release_title || rec.title || "Offline-Titel",
        release_url: rec.release_url || rec.track_url || `/tracks/${rec.id}`,
        release_type: rec.release_type || "single",
        lyrics: rec.lyrics || "",
        lyrics_synced: rec.lyrics_synced || "",
        lyrics_source: rec.lyrics_source || "",
        video: null,
        offline: true,
      };
    } catch (_) {
      return null;
    }
  }

  async function saveTrack(meta, signal) {
    const id = String(meta.id);
    const streamUrl = meta.stream_url || ("/stream/" + encodeURIComponent(id));
    const res = await fetch(streamUrl, { credentials: "same-origin", signal });
    if (!res.ok) throw new Error("Titel konnte nicht gespeichert werden (HTTP " + res.status + ").");
    const contentType = res.headers.get("Content-Type") || "audio/mpeg";
    const blob = await res.blob();
    await putBlob(id, blob, contentType);
    if (meta.cover) {
      await cacheCoverImage(id, meta.cover);
    }
    await idbPut(STORE_META, {
      id,
      title: meta.title || "Titel",
      artist: meta.artist || "",
      artist_url: meta.artist_url || "/",
      track_url: meta.track_url || `/tracks/${id}`,
      release_title: meta.release_title || meta.title || "",
      release_url: meta.release_url || meta.track_url || `/tracks/${id}`,
      release_type: meta.release_type || "single",
      cover: meta.cover || "",
      lyrics: meta.lyrics || "",
      lyrics_synced: meta.lyrics_synced || "",
      lyrics_source: meta.lyrics_source || "",
      size: blob.size,
      savedAt: Date.now(),
    });
    if (blobUrlCache.has(id)) {
      URL.revokeObjectURL(blobUrlCache.get(id));
      blobUrlCache.delete(id);
    }
    return blob.size;
  }

  async function removeTrack(id) {
    const key = String(id);
    if ("caches" in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.delete(cacheKeyFor(key));
        await cache.delete(coverCacheKeyFor(key));
      } catch (_) {}
    }
    await idbDelete(STORE_BLOBS, key).catch(() => {});
    await idbDelete(STORE_META, key).catch(() => {});
    if (blobUrlCache.has(key)) {
      URL.revokeObjectURL(blobUrlCache.get(key));
      blobUrlCache.delete(key);
    }
    if (coverUrlCache.has(key)) {
      URL.revokeObjectURL(coverUrlCache.get(key));
      coverUrlCache.delete(key);
    }
  }

  async function listTracks() {
    return (await idbAll(STORE_META)).sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0));
  }

  async function listPlaylists() {
    return (await idbAll(STORE_PLAYLISTS)).sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0));
  }

  async function getPlaylist(playlistId) {
    return idbGet(STORE_PLAYLISTS, String(playlistId));
  }

  async function savePlaylistCollection({ id, name, cover, tracks }, onProgress, signal) {
    const key = String(id);
    const total = tracks.length;
    let done = 0;
    let downloaded = 0;
    let skipped = 0;
    const savedIds = [];

    if (typeof onProgress === "function") {
      onProgress({ done: 0, total, currentTitle: "", phase: "start" });
    }

    for (const track of tracks) {
      if (signal?.aborted) {
        const err = new Error("Abgebrochen");
        err.name = "AbortError";
        throw err;
      }
      const tid = String(track.id);
      const already = await isCached(tid);
      if (already) {
        skipped++;
        // Update metadata if lyrics/cover improved
        const existing = await idbGet(STORE_META, tid);
        if (existing && (track.lyrics_synced || track.lyrics) && !existing.lyrics_synced) {
          await idbPut(STORE_META, {
            ...existing,
            lyrics: track.lyrics || existing.lyrics || "",
            lyrics_synced: track.lyrics_synced || existing.lyrics_synced || "",
            lyrics_source: track.lyrics_source || existing.lyrics_source || "",
          });
        }
      } else {
        if (typeof onProgress === "function") {
          onProgress({ done, total, currentTitle: track.title || "", phase: "downloading" });
        }
        await saveTrack(track, signal);
        downloaded++;
      }
      savedIds.push(tid);
      done++;
      if (typeof onProgress === "function") {
        onProgress({ done, total, currentTitle: track.title || "", phase: "progress" });
      }
    }

    await idbPut(STORE_PLAYLISTS, {
      id: key,
      name: name || "Playlist",
      trackIds: savedIds,
      cover: cover || tracks.find((t) => t.cover)?.cover || "",
      savedAt: Date.now(),
    });

    if (typeof onProgress === "function") {
      onProgress({ done: total, total, currentTitle: "", phase: "done", downloaded, skipped });
    }
    return { id: key, total, downloaded, skipped };
  }

  async function savePlaylist(playlistId, onProgress, signal) {
    const res = await fetch("/api/playlists/" + encodeURIComponent(String(playlistId)) + "/tracks", {
      credentials: "same-origin",
      signal,
    });
    if (!res.ok) throw new Error("Playlist konnte nicht geladen werden (HTTP " + res.status + ").");
    const data = await res.json();
    const tracks = Array.isArray(data.tracks) ? data.tracks : [];
    if (!tracks.length) throw new Error("Diese Playlist enthält keine abspielbaren Titel.");
    return savePlaylistCollection(
      { id: String(data.id), name: data.name, cover: data.cover || "", tracks },
      onProgress,
      signal
    );
  }

  async function saveAlbum(albumId, albumName, trackIds, albumCover, onProgress, signal) {
    const tracks = [];
    for (const tid of trackIds) {
      if (signal?.aborted) {
        const err = new Error("Abgebrochen");
        err.name = "AbortError";
        throw err;
      }
      const res = await fetch("/tracks/" + encodeURIComponent(String(tid)) + "/metadata", {
        credentials: "same-origin",
        signal,
      });
      if (res.ok) {
        const meta = await res.json();
        tracks.push({ ...meta, stream_url: `/stream/${meta.id}` });
      }
    }
    if (!tracks.length) throw new Error("Keine abspielbaren Titel im Release gefunden.");
    return savePlaylistCollection(
      { id: "album:" + String(albumId), name: albumName || "Album", cover: albumCover || "", tracks },
      onProgress,
      signal
    );
  }

  async function removePlaylist(playlistId) {
    const key = String(playlistId);
    const target = await idbGet(STORE_PLAYLISTS, key);
    if (!target) return;
    await idbDelete(STORE_PLAYLISTS, key);
    const remaining = await listPlaylists();
    const referenced = new Set();
    for (const pl of remaining) {
      for (const tid of pl.trackIds || []) referenced.add(String(tid));
    }
    for (const tid of target.trackIds || []) {
      if (!referenced.has(String(tid))) {
        await removeTrack(tid);
      }
    }
  }

  async function getStorageStats() {
    const [tracks, playlists] = await Promise.all([listTracks(), listPlaylists()]);
    const totalBytes = tracks.reduce((sum, t) => sum + (Number(t.size) || 0), 0);
    let quota = 0;
    let usage = 0;
    if (navigator.storage && typeof navigator.storage.estimate === "function") {
      try {
        const est = await navigator.storage.estimate();
        quota = Number(est.quota) || 0;
        usage = Number(est.usage) || 0;
      } catch (_) {}
    }
    return {
      trackCount: tracks.length,
      playlistCount: playlists.length,
      totalBytes,
      quota,
      usage,
    };
  }

  function formatMb(bytes) {
    return ((Number(bytes) || 0) / (1024 * 1024)).toFixed(1) + " MB";
  }

  window.salMusicOffline = {
    isCached,
    getCachedAudioUrl,
    getCachedCoverUrl,
    getTrackMeta,
    saveTrack,
    removeTrack,
    listTracks,
    listPlaylists,
    getPlaylist,
    savePlaylist,
    saveAlbum,
    removePlaylist,
    getStorageStats,
    formatMb,
  };

  // Helper: bind playlist / album offline download buttons on playlist.html & album.html
  async function initCollectionOfflineButtons() {
    const canOffline = document.body.dataset.canOffline === "1";
    const plButtons = document.querySelectorAll("[data-offline-playlist-btn]");
    for (const btn of plButtons) {
      if (btn.dataset.boundOffline === "1") continue;
      btn.dataset.boundOffline = "1";
      const pid = btn.dataset.offlinePlaylistBtn;
      const wrap = btn.closest("[data-offline-collection-wrap]") || btn.parentElement;
      const progressWrap = wrap?.querySelector("[data-offline-progress-wrap]");
      const progressFill = wrap?.querySelector("[data-offline-progress-fill]");
      const progressLabel = wrap?.querySelector("[data-offline-progress-label]");
      const cancelBtn = wrap?.querySelector("[data-offline-cancel]");

      const refreshState = async () => {
        if (!canOffline) {
          btn.textContent = "🔒 Offline speichern (Premium)";
          return;
        }
        const saved = await getPlaylist(pid);
        if (saved) {
          btn.textContent = "✅ Offline verfügbar";
          btn.dataset.offlineSaved = "1";
          btn.title = "Playlist ist offline gespeichert (klicken zum Aktualisieren)";
        } else {
          btn.textContent = "⬇ Offline speichern";
          btn.dataset.offlineSaved = "0";
        }
      };
      refreshState();

      let controller = null;
      cancelBtn?.addEventListener("click", () => {
        if (controller) controller.abort();
      });

      btn.addEventListener("click", async () => {
        if (!canOffline) {
          window.location.href = "/memberships";
          return;
        }
        if (controller) return;
        controller = new AbortController();
        btn.disabled = true;
        if (progressWrap) progressWrap.hidden = false;
        if (cancelBtn) cancelBtn.hidden = false;
        try {
          await savePlaylist(
            pid,
            ({ done, total, currentTitle }) => {
              const pct = total ? Math.round((done / total) * 100) : 0;
              if (progressFill) progressFill.style.width = pct + "%";
              if (progressLabel) {
                progressLabel.textContent = currentTitle
                  ? `Speichere ${done}/${total}: ${currentTitle}`
                  : `${done}/${total} Titel gespeichert`;
              }
            },
            controller.signal
          );
          if (progressLabel) progressLabel.textContent = "✅ Alle Titel offline verfügbar.";
          await refreshState();
          renderMusicOfflineLibrary();
        } catch (err) {
          if (progressLabel) {
            progressLabel.textContent = err?.name === "AbortError" ? "Abgebrochen." : (err?.message || "Fehler beim Speichern.");
          }
        } finally {
          controller = null;
          btn.disabled = false;
          if (cancelBtn) cancelBtn.hidden = true;
        }
      });
    }

    const albumButtons = document.querySelectorAll("[data-offline-album-btn]");
    for (const btn of albumButtons) {
      if (btn.dataset.boundOffline === "1") continue;
      btn.dataset.boundOffline = "1";
      const aid = btn.dataset.offlineAlbumBtn;
      const albumName = btn.dataset.albumName || "Album";
      const albumCover = btn.dataset.albumCover || "";
      const trackIds = (btn.dataset.albumTracks || "").split(",").filter(Boolean);
      const wrap = btn.closest("[data-offline-collection-wrap]") || btn.parentElement;
      const progressWrap = wrap?.querySelector("[data-offline-progress-wrap]");
      const progressFill = wrap?.querySelector("[data-offline-progress-fill]");
      const progressLabel = wrap?.querySelector("[data-offline-progress-label]");
      const cancelBtn = wrap?.querySelector("[data-offline-cancel]");

      const refreshState = async () => {
        if (!canOffline) {
          btn.textContent = "🔒 Offline speichern (Premium)";
          return;
        }
        const saved = await getPlaylist("album:" + aid);
        btn.textContent = saved ? "✅ Offline verfügbar" : "⬇ Offline speichern";
      };
      refreshState();

      let controller = null;
      cancelBtn?.addEventListener("click", () => {
        if (controller) controller.abort();
      });

      btn.addEventListener("click", async () => {
        if (!canOffline) {
          window.location.href = "/memberships";
          return;
        }
        if (controller) return;
        controller = new AbortController();
        btn.disabled = true;
        if (progressWrap) progressWrap.hidden = false;
        if (cancelBtn) cancelBtn.hidden = false;
        try {
          await saveAlbum(
            aid,
            albumName,
            trackIds,
            albumCover,
            ({ done, total, currentTitle }) => {
              const pct = total ? Math.round((done / total) * 100) : 0;
              if (progressFill) progressFill.style.width = pct + "%";
              if (progressLabel) {
                progressLabel.textContent = currentTitle
                  ? `Speichere ${done}/${total}: ${currentTitle}`
                  : `${done}/${total} Titel gespeichert`;
              }
            },
            controller.signal
          );
          if (progressLabel) progressLabel.textContent = "✅ Album offline verfügbar.";
          await refreshState();
        } catch (err) {
          if (progressLabel) {
            progressLabel.textContent = err?.name === "AbortError" ? "Abgebrochen." : (err?.message || "Fehler beim Speichern.");
          }
        } finally {
          controller = null;
          btn.disabled = false;
          if (cancelBtn) cancelBtn.hidden = true;
        }
      });
    }
  }

  function playTracksInGlobalPlayer(tracks, startIndex = 0, name = "Offline-Musik") {
    if (typeof window.salMusicPlayOfflineQueue === "function") {
      window.salMusicPlayOfflineQueue(tracks, startIndex, name);
      return true;
    }
    return false;
  }

  // /downloads Offline-Cache-Mediathek rendern (funktioniert auch nach SPA-Navigation)
  async function renderMusicOfflineLibrary() {
    initCollectionOfflineButtons();
    const root = document.querySelector("[data-music-offline-lib]");
    if (!root) return;

    const netBadge = root.querySelector("[data-offline-net-badge]");
    const summaryEl = root.querySelector("[data-music-offline-summary]");
    const storageEl = root.querySelector("[data-offline-storage-info]");
    const playAllBtn = root.querySelector("[data-offline-play-all]");
    const playlistsEl = root.querySelector("[data-music-offline-playlists]");
    const playlistsEmpty = root.querySelector("[data-music-offline-playlists-empty]");
    const listEl = root.querySelector("[data-music-offline-list]");
    const audioBox = root.querySelector("[data-music-offline-player]");

    const updateNetBadge = () => {
      if (!netBadge) return;
      const online = navigator.onLine !== false;
      netBadge.textContent = online ? "🟢 Online" : "🟠 Offline-Modus aktiv";
      netBadge.className = "offline-pill " + (online ? "is-online" : "is-offline");
    };
    updateNetBadge();

    try {
      const [tracks, playlists, stats] = await Promise.all([listTracks(), listPlaylists(), getStorageStats()]);
      const trackMap = new Map(tracks.map((t) => [String(t.id), t]));

      if (summaryEl) {
        summaryEl.textContent = tracks.length
          ? `${tracks.length} Titel · ${playlists.length} Playlisten offline · ${formatMb(stats.totalBytes)}`
          : "Noch keine Titel im lokalen Offline-Cache gespeichert. Speichere eine Playlist oder tippe im Player auf ⬇.";
      }
      if (storageEl) {
        storageEl.textContent = stats.quota
          ? `Gerätespeicher: ${formatMb(stats.totalBytes)} genutzt (frei verfügbar: ${formatMb(Math.max(0, stats.quota - stats.usage))})`
          : `Offline-Speicher: ${formatMb(stats.totalBytes)}`;
      }
      if (playAllBtn) {
        playAllBtn.hidden = tracks.length === 0;
        playAllBtn.onclick = async () => {
          const metas = (await Promise.all(tracks.map((t) => getTrackMeta(t.id)))).filter(Boolean);
          if (metas.length) playTracksInGlobalPlayer(metas, 0, "Alle Offline-Titel");
        };
      }

      // Render offline playlists
      if (playlistsEl) {
        playlistsEl.replaceChildren();
        if (playlistsEmpty) playlistsEmpty.hidden = playlists.length > 0;
        for (const pl of playlists) {
          const ids = Array.isArray(pl.trackIds) ? pl.trackIds : [];
          const cachedTracks = ids.map((id) => trackMap.get(String(id))).filter(Boolean);
          const plBytes = cachedTracks.reduce((sum, t) => sum + (Number(t.size) || 0), 0);

          const card = document.createElement("article");
          card.className = "offline-pl-card";

          const head = document.createElement("div");
          head.className = "offline-pl-head";
          const cov = document.createElement("div");
          cov.className = "offline-pl-cover";
          const firstId = cachedTracks[0]?.id;
          const covUrl = firstId ? await getCachedCoverUrl(firstId) : "";
          if (covUrl || pl.cover) {
            const img = document.createElement("img");
            img.src = covUrl || pl.cover;
            img.alt = "";
            img.onerror = () => cov.replaceChildren(document.createTextNode("♫"));
            cov.append(img);
          } else {
            cov.textContent = "♫";
          }
          const meta = document.createElement("div");
          meta.className = "offline-pl-meta";
          const titleEl = document.createElement("strong");
          titleEl.textContent = pl.name || "Playlist";
          const subEl = document.createElement("small");
          subEl.textContent = `${cachedTracks.length} / ${ids.length} Titel offline · ${formatMb(plBytes)}`;
          meta.append(titleEl, subEl);
          head.append(cov, meta);

          const actions = document.createElement("div");
          actions.className = "offline-pl-actions";

          const playBtn = document.createElement("button");
          playBtn.type = "button";
          playBtn.textContent = "▶ Offline abspielen";
          playBtn.disabled = cachedTracks.length === 0;
          playBtn.addEventListener("click", async () => {
            const metas = (await Promise.all(cachedTracks.map((t) => getTrackMeta(t.id)))).filter(Boolean);
            if (metas.length) playTracksInGlobalPlayer(metas, 0, pl.name || "Offline-Playlist");
          });
          actions.append(playBtn);

          if (!String(pl.id).startsWith("album:") && navigator.onLine !== false) {
            const syncBtn = document.createElement("button");
            syncBtn.type = "button";
            syncBtn.className = "secondary";
            syncBtn.textContent = "🔄 Sync";
            syncBtn.title = "Neue Titel aus dieser Playlist herunterladen";
            syncBtn.addEventListener("click", async () => {
              syncBtn.disabled = true;
              syncBtn.textContent = "⏳ …";
              try {
                await savePlaylist(pl.id);
                renderMusicOfflineLibrary();
              } catch (_) {
                syncBtn.disabled = false;
                syncBtn.textContent = "🔄 Sync";
              }
            });
            actions.append(syncBtn);
          }

          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "secondary";
          delBtn.textContent = "🗑 Entfernen";
          delBtn.addEventListener("click", async () => {
            await removePlaylist(pl.id);
            renderMusicOfflineLibrary();
          });
          actions.append(delBtn);

          card.append(head, actions);
          playlistsEl.append(card);
        }
      }

      // Render individual offline tracks
      if (listEl) {
        listEl.replaceChildren();
        tracks.forEach((item, idx) => {
          const row = document.createElement("article");
          row.className = "track";
          const info = document.createElement("div");
          info.className = "track-info";
          const strong = document.createElement("strong");
          strong.textContent = item.title || "Titel";
          const span = document.createElement("span");
          span.textContent = (item.artist ? item.artist + " · " : "") + formatMb(item.size) + (item.lyrics_synced ? " · ✨ Sync-Lyrics" : "");
          info.append(strong, span);

          const actions = document.createElement("div");
          actions.style.cssText = "display:flex;gap:8px;flex-wrap:wrap";
          const playBtn = document.createElement("button");
          playBtn.type = "button";
          playBtn.textContent = "▶ Abspielen";
          playBtn.addEventListener("click", async () => {
            const metas = (await Promise.all(tracks.map((t) => getTrackMeta(t.id)))).filter(Boolean);
            if (!playTracksInGlobalPlayer(metas, idx, "Offline-Titel")) {
              const url = await getCachedAudioUrl(item.id);
              if (url && audioBox) {
                audioBox.src = url;
                audioBox.hidden = false;
                audioBox.play().catch(() => {});
              }
            }
          });
          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "secondary";
          delBtn.textContent = "🗑 Entfernen";
          delBtn.addEventListener("click", async () => {
            await removeTrack(item.id);
            renderMusicOfflineLibrary();
          });
          actions.append(playBtn, delBtn);
          row.append(info, actions);
          listEl.append(row);
        });
      }
    } catch (_) {
      if (summaryEl) summaryEl.textContent = "Offline-Cache in diesem Browser nicht verfügbar.";
    }
  }

  window.addEventListener("online", renderMusicOfflineLibrary);
  window.addEventListener("offline", renderMusicOfflineLibrary);
  document.addEventListener("DOMContentLoaded", renderMusicOfflineLibrary);
  window.addEventListener("sal:music-navigated", renderMusicOfflineLibrary);
  if (document.readyState !== "loading") renderMusicOfflineLibrary();
})();
