(() => {
  const DB_NAME = 'sal-video-offline-db';
  const STORE_META = 'videos';
  const STORE_BLOBS = 'blobs';
  const CACHE_NAME = 'sal-video-offline-v1';

  function openDb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_META)) db.createObjectStore(STORE_META, { keyPath: 'id' });
        if (!db.objectStoreNames.contains(STORE_BLOBS)) db.createObjectStore(STORE_BLOBS, { keyPath: 'id' });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbGet(store, key) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, 'readonly');
      const req = tx.objectStore(store).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbPut(store, value) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, 'readwrite');
      tx.objectStore(store).put(value);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function idbDelete(store, key) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, 'readwrite');
      tx.objectStore(store).delete(key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function idbAll(store) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(store, 'readonly');
      const req = tx.objectStore(store).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  }

  function cacheKeyFor(id) {
    return new URL('/__sal_offline_video__/' + encodeURIComponent(id), location.origin).href;
  }

  async function putMediaBlob(id, blob, contentType) {
    if ('caches' in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.put(cacheKeyFor(id), new Response(blob, { headers: { 'Content-Type': contentType || 'video/mp4' } }));
        await idbDelete(STORE_BLOBS, id).catch(() => {});
        return;
      } catch (_) {}
    }
    await idbPut(STORE_BLOBS, { id, blob, contentType: contentType || 'video/mp4' });
  }

  async function getMediaBlob(id) {
    if ('caches' in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        const match = await cache.match(cacheKeyFor(id));
        if (match) return await match.blob();
      } catch (_) {}
    }
    const rec = await idbGet(STORE_BLOBS, id);
    return rec?.blob || null;
  }

  async function removeOfflineVideo(id) {
    if ('caches' in window) {
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.delete(cacheKeyFor(id));
      } catch (_) {}
    }
    await idbDelete(STORE_BLOBS, id).catch(() => {});
    await idbDelete(STORE_META, id).catch(() => {});
  }

  function formatMb(bytes) {
    const b = Number(bytes) || 0;
    if (b >= 1024 * 1024 * 1024) return (b / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
    return (b / (1024 * 1024)).toFixed(1) + ' MB';
  }

  async function saveVideoToCache(meta, onProgress, signal) {
    const res = await fetch(meta.mediaUrl, { credentials: 'same-origin', signal });
    if (!res.ok) throw new Error('Video konnte nicht geladen werden (HTTP ' + res.status + ').');
    const contentType = res.headers.get('Content-Type') || 'video/mp4';
    const total = Number(res.headers.get('Content-Length') || 0);

    // Speicherplatz im Browser/App vorab prüfen, damit große Videos den Browser nicht einfrieren
    if (total > 0 && navigator.storage && navigator.storage.estimate) {
      try {
        const est = await navigator.storage.estimate();
        const avail = Math.max(0, (est.quota || 0) - (est.usage || 0));
        if (avail > 0 && total > avail * 0.9) {
          throw new Error('Nicht genug freier Browser-/App-Cache (' + formatMb(total) + ' benötigt, ' + formatMb(avail) + ' frei).');
        }
      } catch (e) {
        if (e && e.message && e.message.includes('Nicht genug')) throw e;
      }
    }

    let blob;
    if (res.body && res.body.getReader) {
      const reader = res.body.getReader();
      const chunks = [];
      let received = 0;
      let lastReport = 0;
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          chunks.push(value);
          received += value.byteLength;
          const now = Date.now();
          if (onProgress && (now - lastReport >= 200 || (total > 0 && received >= total))) {
            lastReport = now;
            onProgress(received, total);
          }
        }
      } catch (readErr) {
        try { reader.cancel(); } catch (_) {}
        throw readErr;
      }
      blob = new Blob(chunks, { type: contentType });
    } else {
      blob = await res.blob();
      if (onProgress) onProgress(blob.size, blob.size);
    }

    let thumbDataUrl = '';
    if (meta.thumbUrl) {
      try {
        const tr = await fetch(meta.thumbUrl, { credentials: 'same-origin' });
        if (tr.ok) {
          const tb = await tr.blob();
          thumbDataUrl = await new Promise((resolve) => {
            const fr = new FileReader();
            fr.onload = () => resolve(String(fr.result || ''));
            fr.onerror = () => resolve('');
            fr.readAsDataURL(tb);
          });
        }
      } catch (_) {}
    }

    await putMediaBlob(meta.id, blob, contentType);
    await idbPut(STORE_META, {
      id: meta.id,
      title: meta.title || 'Video',
      channel: meta.channel || '',
      watchUrl: meta.watchUrl || '',
      thumbDataUrl,
      size: blob.size,
      savedAt: Date.now(),
    });
    return blob;
  }

  // 1. Watch-Page Button + Automatisches Abspielen aus lokalem Cache
  const saveBtn = document.querySelector('[data-offline-save]');
  if (saveBtn) {
    const meta = {
      id: saveBtn.dataset.videoId || '',
      title: saveBtn.dataset.videoTitle || '',
      channel: saveBtn.dataset.videoChannel || '',
      mediaUrl: saveBtn.dataset.mediaUrl || '',
      thumbUrl: saveBtn.dataset.thumbUrl || '',
      watchUrl: location.pathname,
    };
    const statusEl = document.getElementById('watch-status');
    const mainPlayer = document.getElementById('main-player');
    let isSaved = false;
    let busy = false;
    let activeBlobUrl = '';
    let activeAbort = null;

    async function refreshState(attachIfCached) {
      if (!meta.id) return;
      try {
        const rec = await idbGet(STORE_META, meta.id);
        isSaved = Boolean(rec);
        saveBtn.textContent = isSaved ? '✅ Offline gespeichert (Entfernen)' : '⬇ Offline speichern';
        saveBtn.setAttribute('aria-pressed', String(isSaved));
        if (isSaved && attachIfCached && mainPlayer) {
          const blob = await getMediaBlob(meta.id);
          if (blob) {
            if (activeBlobUrl) URL.revokeObjectURL(activeBlobUrl);
            activeBlobUrl = URL.createObjectURL(blob);
            const curT = mainPlayer.currentTime || 0;
            const wasPaused = mainPlayer.paused;
            mainPlayer.src = activeBlobUrl;
            if (curT > 0) mainPlayer.currentTime = curT;
            if (!wasPaused) mainPlayer.play().catch(() => {});
            if (statusEl && !statusEl.textContent) statusEl.textContent = '📥 Wiedergabe direkt aus deinem lokalen Offline-Cache.';
          }
        }
      } catch (_) {}
    }
    refreshState(true);

    saveBtn.addEventListener('click', async () => {
      if (!meta.id) return;
      // Erneuter Klick während laufendem Download bricht sauber ab
      if (busy && activeAbort) {
        activeAbort.abort();
        return;
      }
      busy = true;
      try {
        if (isSaved) {
          saveBtn.disabled = true;
          await removeOfflineVideo(meta.id);
          isSaved = false;
          saveBtn.textContent = '⬇ Offline speichern';
          saveBtn.setAttribute('aria-pressed', 'false');
          if (statusEl) statusEl.textContent = 'Video wurde aus dem Offline-Cache entfernt.';
        } else {
          activeAbort = new AbortController();
          saveBtn.textContent = '✕ Lädt in Cache … (Klick = Abbrechen)';
          const blob = await saveVideoToCache(meta, (got, total) => {
            if (total > 0) {
              saveBtn.textContent = '✕ Lädt … ' + Math.min(100, Math.round((got / total) * 100)) + ' % (Abbrechen)';
            } else {
              saveBtn.textContent = '✕ Lädt … ' + formatMb(got) + ' (Abbrechen)';
            }
          }, activeAbort.signal);
          isSaved = true;
          saveBtn.textContent = '✅ Offline gespeichert (Entfernen)';
          saveBtn.setAttribute('aria-pressed', 'true');
          if (statusEl) statusEl.textContent = '✅ Video im Browser-/App-Cache gespeichert (' + formatMb(blob.size) + '). Abrufbar unter „Meine Offline-Videos“.';
        }
      } catch (err) {
        saveBtn.textContent = isSaved ? '✅ Offline gespeichert (Entfernen)' : '⬇ Offline speichern';
        if (err && err.name === 'AbortError') {
          if (statusEl) statusEl.textContent = 'Offline-Download abgebrochen.';
        } else {
          if (statusEl) statusEl.textContent = 'Offline-Download fehlgeschlagen: ' + (err?.message || 'Speicher voll oder nicht unterstützt.');
        }
      } finally {
        activeAbort = null;
        busy = false;
        saveBtn.disabled = false;
      }
    });
  }

  // 2. /offline Mediathek-Seite
  const libRoot = document.querySelector('[data-offline-library]');
  if (libRoot) {
    const listEl = libRoot.querySelector('[data-offline-list]');
    const summaryEl = libRoot.querySelector('[data-offline-summary]');
    const playerBox = libRoot.querySelector('[data-offline-player-box]');
    const playerEl = libRoot.querySelector('[data-offline-player]');
    const playerTitle = libRoot.querySelector('[data-offline-player-title]');
    let playUrl = '';

    async function renderLibrary() {
      if (!listEl) return;
      try {
        const items = (await idbAll(STORE_META)).sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0));
        const totalSize = items.reduce((acc, x) => acc + (Number(x.size) || 0), 0);
        if (summaryEl) {
          summaryEl.textContent = items.length
            ? items.length + ' Video(s) im lokalen Browser-/App-Cache gespeichert · ' + formatMb(totalSize)
            : 'Noch keine Videos im lokalen Browser-/App-Cache gespeichert.';
        }
        listEl.replaceChildren();
        if (!items.length) {
          const p = document.createElement('p');
          p.textContent = 'Öffne ein beliebiges Video und klicke auf „⬇ Offline speichern“, um es direkt im Browser-Cache (PC) oder in der App zu sichern.';
          listEl.append(p);
          return;
        }
        items.forEach(item => {
          const card = document.createElement('article');
          card.style.cssText = 'border:1px solid rgba(128,128,128,.3);border-radius:12px;padding:12px;display:grid;gap:8px';
          if (item.thumbDataUrl) {
            const img = document.createElement('img');
            img.src = item.thumbDataUrl;
            img.alt = '';
            img.style.cssText = 'width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:8px;background:#111';
            card.append(img);
          }
          const h = document.createElement('strong');
          h.textContent = item.title || 'Video';
          const sub = document.createElement('small');
          sub.style.opacity = '0.78';
          sub.textContent = (item.channel ? item.channel + ' · ' : '') + formatMb(item.size);
          const actions = document.createElement('div');
          actions.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
          const btnPlay = document.createElement('button');
          btnPlay.type = 'button';
          btnPlay.textContent = '▶ Offline abspielen';
          btnPlay.addEventListener('click', async () => {
            const blob = await getMediaBlob(item.id);
            if (!blob) { alert('Videodatei nicht mehr im Cache vorhanden.'); return; }
            if (playUrl) URL.revokeObjectURL(playUrl);
            playUrl = URL.createObjectURL(blob);
            if (playerEl) { playerEl.src = playUrl; playerEl.play().catch(() => {}); }
            if (playerTitle) playerTitle.textContent = item.title || 'Offline-Video';
            if (playerBox) { playerBox.hidden = false; playerBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }
          });
          const btnDel = document.createElement('button');
          btnDel.type = 'button';
          btnDel.textContent = '🗑 Entfernen';
          btnDel.addEventListener('click', async () => {
            await removeOfflineVideo(item.id);
            renderLibrary();
          });
          actions.append(btnPlay, btnDel);
          card.append(h, sub, actions);
          listEl.append(card);
        });
      } catch (err) {
        if (summaryEl) summaryEl.textContent = 'Lokaler Offline-Cache wird in diesem Browsermodus nicht unterstützt.';
      }
    }
    renderLibrary();
  }
})();
