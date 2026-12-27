(() => {
  for (const root of document.querySelectorAll('[data-platform-content]')) {
    if (root.dataset.platformInitialized) continue;
    root.dataset.platformInitialized = 'true';
    const kind = root.dataset.platformContent;
    const base = `/agency/artists/${root.dataset.artistId}/platform-content/${kind}`;
    const status = root.querySelector('[data-platform-status]');
    const headActions = root.querySelector('[data-platform-head-actions]');
    const toolbar = root.querySelector('[data-platform-toolbar]');
    const list = root.querySelector('[data-platform-list]');
    const dialog = root.querySelector('[data-platform-dialog]');
    const form = root.querySelector('[data-platform-form]');
    const fields = root.querySelector('[data-dialog-fields]');
    const dialogStatus = root.querySelector('[data-dialog-status]');

    // Upload & Review dialogs (music only)
    const uploadDialog = root.querySelector('[data-upload-dialog]');
    const uploadForm = root.querySelector('[data-upload-form]');
    const uploadTitleEl = root.querySelector('[data-upload-title]');
    const uploadReleaseFields = root.querySelector('[data-upload-release-fields]');
    const uploadDropzone = root.querySelector('[data-upload-dropzone]');
    const uploadFilesInput = root.querySelector('[data-upload-files]');
    const uploadCoverInput = root.querySelector('[data-upload-cover]');
    const coverPreview = root.querySelector('[data-cover-preview]');
    const uploadQueueEl = root.querySelector('[data-upload-queue]');
    const uploadStatusEl = root.querySelector('[data-upload-status]');
    const uploadSubmitBtn = root.querySelector('[data-upload-submit]');

    const reviewDialog = root.querySelector('[data-review-dialog]');
    const reviewForm = root.querySelector('[data-review-form]');
    const reviewTitleEl = root.querySelector('[data-review-title]');
    const reviewDescEl = root.querySelector('[data-review-desc]');
    const reviewStatusEl = root.querySelector('[data-review-status]');

    let catalogue = null;
    let selected = null;
    let musicFilter = 'all';
    let musicQuery = '';
    let openReleaseKey = null;
    let videoTab = 'videos';
    let videoQuery = '';

    let uploadTargetAlbum = null; // null = create new release, object = upload tracks into existing album
    let uploadQueue = [];         // [{file, title, progressEl, stateEl}]
    let uploadBusy = false;
    let reviewTarget = null;      // {album_id?, track_id?, label}

    async function api(url, options) {
      const response = await fetch(url, {credentials: 'same-origin', ...options});
      if (response.redirected || response.status === 401) throw new Error('Sitzung abgelaufen. Bitte erneut anmelden.');
      let data;
      try {
        data = await response.json();
      } catch {
        throw new Error('Ungültige Antwort vom Server.');
      }
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Anfrage fehlgeschlagen.');
      return data;
    }

    function el(tag, attrs = {}, ...children) {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(attrs || {})) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      }
      for (const child of children) {
        if (child == null || child === false) continue;
        node.append(typeof child === 'string' ? document.createTextNode(child) : child);
      }
      return node;
    }

    function fmtDate(raw) {
      if (!raw) return '—';
      const m = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})/);
      return m ? `${m[3]}.${m[2]}.${m[1]}` : String(raw).slice(0, 10);
    }

    function fmtBytes(bytes) {
      if (!bytes) return '0 B';
      const units = ['B', 'KB', 'MB', 'GB'];
      let idx = 0;
      let val = bytes;
      while (val >= 1024 && idx < units.length - 1) { val /= 1024; idx += 1; }
      return `${val.toFixed(idx === 0 ? 0 : 1).replace('.', ',')} ${units[idx]}`;
    }

    function statusClass(val) {
      if (val === 'approved' || val === 'public') return 'is-public';
      if (val === 'private') return 'is-private';
      return 'is-pending';
    }

    function flashToast(anchor, text) {
      const existing = anchor.parentElement?.querySelector('.pc-toast');
      if (existing) existing.remove();
      const span = el('span', {class: 'pc-toast', text});
      anchor.after(span);
      setTimeout(() => span.remove(), 2400);
    }

    // ------------------------------------------------------------------
    // MUSIC: AJAX RELEASE & TRACK UPLOAD POPUP + ADMIN REVIEW POPUP
    // ------------------------------------------------------------------
    function renderUploadQueue() {
      if (!uploadQueueEl) return;
      uploadQueueEl.replaceChildren();
      if (!uploadQueue.length) {
        uploadQueueEl.append(el('p', {style: 'margin:0;color:#64748b;font-size:.86rem', text: 'Noch keine Audiodateien ausgewählt.'}));
        return;
      }
      uploadQueue.forEach((entry, idx) => {
        const titleInput = el('input', {
          type: 'text',
          value: entry.title,
          maxlength: '200',
          placeholder: 'Track-Titel',
          style: 'margin:0;padding:6px 8px;font-size:.9rem',
        });
        titleInput.addEventListener('input', () => { entry.title = titleInput.value; });
        const prog = el('progress', {value: String(entry.percent || 0), max: '100'});
        const stateText = el('span', {text: entry.state || 'Bereit zum Hochladen'});
        entry.progressEl = prog;
        entry.stateEl = stateText;

        const rmBtn = el('button', {
          type: 'button',
          class: 'pc-btn',
          text: '✕',
          title: 'Entfernen',
          disabled: uploadBusy,
          onClick: () => {
            if (uploadBusy) return;
            uploadQueue.splice(idx, 1);
            renderUploadQueue();
          },
        });
        const left = el('div', {},
          titleInput,
          prog,
          el('div', {class: 'pc-q-meta'},
            el('span', {text: `${idx + 1}. ${entry.file.name} (${fmtBytes(entry.file.size)})`}),
            stateText,
          ),
        );
        uploadQueueEl.append(el('div', {class: 'pc-q-item'}, left, rmBtn));
      });
    }

    function addFilesToQueue(fileList) {
      if (!fileList || !fileList.length) return;
      for (const file of Array.from(fileList)) {
        const stem = file.name.replace(/\.[^.]+$/, '').replace(/[_]+/g, ' ').trim() || 'Neuer Track';
        uploadQueue.push({file, title: stem, percent: 0, state: 'Bereit zum Hochladen'});
      }
      renderUploadQueue();
    }

    function openUploadDialog(targetAlbum = null) {
      if (!uploadDialog || !uploadForm) return;
      uploadTargetAlbum = targetAlbum;
      uploadQueue = [];
      uploadBusy = false;
      uploadForm.reset();
      if (coverPreview) coverPreview.hidden = true;
      uploadStatusEl.textContent = '';
      uploadSubmitBtn.disabled = false;

      const relTitleInput = uploadForm.querySelector('[name=release_title]');
      if (targetAlbum) {
        uploadTitleEl.textContent = `Tracks hochladen · ${targetAlbum.title}`;
        uploadReleaseFields.hidden = true;
        if (relTitleInput) relTitleInput.required = false;
        uploadSubmitBtn.textContent = '⬆ Tracks hochladen & zur Prüfung einreichen';
      } else {
        uploadTitleEl.textContent = 'Neues Release anlegen & Tracks hochladen';
        uploadReleaseFields.hidden = false;
        if (relTitleInput) relTitleInput.required = true;
        uploadSubmitBtn.textContent = '🚀 Release anlegen & zur Prüfung einreichen';
      }
      renderUploadQueue();
      uploadDialog.showModal();
    }

    function uploadSingleTrackXHR(url, formData, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', url, true);
        xhr.withCredentials = true;
        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable && typeof onProgress === 'function') {
            onProgress(ev.loaded, ev.total);
          }
        };
        xhr.onload = () => {
          let data = {};
          try { data = JSON.parse(xhr.responseText || '{}'); } catch {}
          if (xhr.status >= 200 && xhr.status < 300) resolve(data);
          else reject(new Error(typeof data.detail === 'string' ? data.detail : `Upload fehlgeschlagen (HTTP ${xhr.status}).`));
        };
        xhr.onerror = () => reject(new Error('Netzwerkfehler beim Track-Upload.'));
        xhr.send(formData);
      });
    }

    async function uploadTrackSmart(item, meta, onProgress) {
      const CHUNK_THRESHOLD = 16 * 1024 * 1024;
      const file = item.file;
      if (file.size <= CHUNK_THRESHOLD) {
        const trackFd = new FormData();
        trackFd.append('audio', file);
        if (meta.replaceId) trackFd.append('replace_track_id', String(meta.replaceId));
        trackFd.append('title', meta.title);
        if (meta.albumId) trackFd.append('album_id', String(meta.albumId));
        trackFd.append('genre', meta.genre);
        trackFd.append('release_date', meta.relDate);
        trackFd.append('download_allowed', meta.dlAllowed);
        trackFd.append('is_technical', meta.isTechnical || 'false');
        trackFd.append('technical_vip_only', meta.vipOnly || 'false');
        trackFd.append('sort_order', String(meta.sortOrder));
        if (meta.coverFile) trackFd.append('cover', meta.coverFile);
        return uploadSingleTrackXHR(`${base}/tracks/upload`, trackFd, (loaded, total) => {
          const pct = total > 0 ? Math.min(99, Math.round((loaded / total) * 100)) : 0;
          onProgress(pct, pct < 99 ? `Upload ${pct}% …` : 'Wird an SAL Music übergeben …');
        });
      }

      // Große Dateien (> 16 MB, z. B. 300 MB WAV) automatisch in 16-MB-Chunks hochladen
      // -> umgeht Proxy-Upload-Limits (Cloudflare/Nginx) und schont RAM.
      onProgress(0, 'Upload wird vorbereitet …');
      const initRes = await api(`${base}/tracks/upload/init`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          filename: file.name,
          size: file.size,
          content_type: file.type || 'application/octet-stream',
        }),
      });
      const uploadId = initRes.upload_id;
      const chunkSize = Math.max(2 * 1024 * 1024, Number(initRes.chunk_size) || CHUNK_THRESHOLD);
      const totalChunks = Math.ceil(file.size / chunkSize);

      for (let cIdx = 0; cIdx < totalChunks; cIdx++) {
        const start = cIdx * chunkSize;
        const end = Math.min(file.size, start + chunkSize);
        const blob = file.slice(start, end);
        let sent = false;
        let lastErr = null;
        for (let attempt = 0; attempt < 3 && !sent; attempt++) {
          try {
            const cfd = new FormData();
            cfd.append('upload_id', uploadId);
            cfd.append('chunk_index', String(cIdx));
            cfd.append('chunk', blob, `${file.name}.part${cIdx}`);
            await uploadSingleTrackXHR(`${base}/tracks/upload/chunk`, cfd, (loaded) => {
              const overall = Math.min(file.size, start + loaded);
              const pct = Math.min(98, Math.round((overall / file.size) * 98));
              onProgress(pct, `Upload ${pct}% (Teil ${cIdx + 1}/${totalChunks}) …`);
            });
            sent = true;
          } catch (err) {
            lastErr = err;
            if (attempt < 2) {
              onProgress(Math.round((start / file.size) * 98), `Wiederhole Teil ${cIdx + 1}/${totalChunks} …`);
              await new Promise(r => setTimeout(r, 900 * (attempt + 1)));
            }
          }
        }
        if (!sent) throw lastErr || new Error(`Teil ${cIdx + 1}/${totalChunks} fehlgeschlagen.`);
      }

      onProgress(99, 'Wird an SAL Music übertragen & verarbeitet …');
      const doneFd = new FormData();
      doneFd.append('upload_id', uploadId);
      if (meta.replaceId) doneFd.append('replace_track_id', String(meta.replaceId));
      doneFd.append('title', meta.title);
      if (meta.albumId) doneFd.append('album_id', String(meta.albumId));
      doneFd.append('genre', meta.genre);
      doneFd.append('release_date', meta.relDate);
      doneFd.append('download_allowed', meta.dlAllowed);
      doneFd.append('is_technical', meta.isTechnical || 'false');
      doneFd.append('technical_vip_only', meta.vipOnly || 'false');
      doneFd.append('sort_order', String(meta.sortOrder));
      if (meta.coverFile) doneFd.append('cover', meta.coverFile);
      return uploadSingleTrackXHR(`${base}/tracks/upload/complete`, doneFd);
    }

    if (uploadDialog && uploadForm) {
      uploadDialog.querySelectorAll('[data-upload-close]').forEach(btn => {
        btn.addEventListener('click', () => { if (!uploadBusy) uploadDialog.close(); });
      });
      if (uploadFilesInput) {
        uploadFilesInput.addEventListener('change', () => {
          addFilesToQueue(uploadFilesInput.files);
          uploadFilesInput.value = '';
        });
      }
      if (uploadDropzone) {
        uploadDropzone.addEventListener('dragover', ev => { ev.preventDefault(); uploadDropzone.classList.add('is-drag'); });
        uploadDropzone.addEventListener('dragleave', () => uploadDropzone.classList.remove('is-drag'));
        uploadDropzone.addEventListener('drop', ev => {
          ev.preventDefault();
          uploadDropzone.classList.remove('is-drag');
          if (ev.dataTransfer?.files?.length) addFilesToQueue(ev.dataTransfer.files);
        });
      }
      if (uploadCoverInput && coverPreview) {
        uploadCoverInput.addEventListener('change', () => {
          const file = uploadCoverInput.files?.[0];
          if (!file) { coverPreview.hidden = true; return; }
          const img = coverPreview.querySelector('img');
          const nameEl = coverPreview.querySelector('[data-cover-name]');
          img.src = URL.createObjectURL(file);
          nameEl.textContent = `${file.name} (${fmtBytes(file.size)})`;
          coverPreview.hidden = false;
        });
      }
      uploadForm.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        if (uploadBusy || !catalogue) return;
        const fd = new FormData(uploadForm);
        const relTitle = String(fd.get('release_title') || '').trim();
        const relType = String(fd.get('release_type') || 'single').trim();
        const genre = String(fd.get('genre') || '').trim();
        const relDate = String(fd.get('release_date') || '').trim();
        const relDesc = String(fd.get('description') || '').trim();
        const dlAllowed = fd.has('download_allowed') ? 'true' : 'false';
        const coverFile = uploadCoverInput?.files?.[0] || null;

        if (!uploadTargetAlbum && !relTitle) {
          uploadStatusEl.textContent = 'Bitte einen Release-Titel eingeben.';
          return;
        }
        if (uploadTargetAlbum && !uploadQueue.length) {
          uploadStatusEl.textContent = 'Bitte mindestens eine Audiodatei auswählen.';
          return;
        }

        uploadBusy = true;
        uploadSubmitBtn.disabled = true;
        try {
          let albumId = uploadTargetAlbum ? uploadTargetAlbum.id : null;
          if (!albumId) {
            uploadStatusEl.textContent = 'Release wird angelegt …';
            const created = await api(`${base}/albums`, {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({
                artist_id: catalogue.artist_id,
                title: relTitle,
                release_type: relType,
                release_date: relDate,
                description: relDesc,
                version: String(fd.get('version') || '').trim(),
                original_release_date: String(fd.get('original_release_date') || '').trim(),
                upc_ean: String(fd.get('upc_ean') || '').trim(),
                label_name: String(fd.get('label_name') || '').trim(),
                c_line: String(fd.get('c_line') || '').trim(),
                p_line: String(fd.get('p_line') || '').trim(),
                primary_genre: genre,
                secondary_genre: String(fd.get('secondary_genre') || '').trim(),
                language: String(fd.get('language') || 'Deutsch').trim() || 'Deutsch',
              }),
            });
            albumId = created.id;
            uploadTargetAlbum = { id: albumId, title: relTitle };
            if (coverFile) {
              uploadStatusEl.textContent = 'Album-Cover wird hochgeladen …';
              const covFd = new FormData();
              covFd.append('cover', coverFile);
              const covResp = await fetch(`${base}/albums/${albumId}/cover`, {
                method: 'POST',
                body: covFd,
                credentials: 'same-origin',
              });
              if (!covResp.ok) {
                const errD = await covResp.json().catch(() => ({}));
                throw new Error(errD.detail || 'Album-Cover konnte nicht hochgeladen werden.');
              }
            }
          }

          let uploadedCount = 0;
          let coverSent = uploadQueue.some(x => x.done);
          for (let i = 0; i < uploadQueue.length; i++) {
            const item = uploadQueue[i];
            if (item.done) {
              uploadedCount += 1;
              continue;
            }
            uploadStatusEl.textContent = `Track ${i + 1} von ${uploadQueue.length} wird hochgeladen …`;
            if (item.stateEl) item.stateEl.textContent = 'Wird hochgeladen …';
            await uploadTrackSmart(item, {
              title: (item.title || '').trim() || item.file.name.replace(/\.[^.]+$/, ''),
              albumId,
              genre,
              relDate,
              dlAllowed,
              isTechnical: fd.has('is_technical') ? 'true' : 'false',
              vipOnly: fd.has('technical_vip_only') ? 'true' : 'false',
              sortOrder: i + 1,
              coverFile: (!coverSent && coverFile) ? coverFile : null,
            }, (pct, label) => {
              item.percent = pct;
              if (item.progressEl) item.progressEl.value = pct;
              if (item.stateEl) item.stateEl.textContent = label || (pct < 100 ? `Upload ${pct}% …` : 'Wird verarbeitet …');
            });
            item.done = true;
            coverSent = true;
            item.percent = 100;
            if (item.progressEl) item.progressEl.value = 100;
            if (item.stateEl) item.stateEl.textContent = '✓ Zur Prüfung eingereicht';
            uploadedCount += 1;
          }

          uploadStatusEl.textContent = uploadedCount > 0
            ? `✅ Fertig! ${uploadedCount} Track(s) wurden zur Admin-Prüfung eingereicht.`
            : '✅ Release wurde angelegt! Du kannst jetzt jederzeit Tracks hochladen.';
          uploadBusy = false;
          if (albumId) openReleaseKey = `album:${albumId}`;
          setTimeout(async () => {
            uploadDialog.close();
            await load();
          }, 650);
        } catch (err) {
          uploadBusy = false;
          uploadSubmitBtn.disabled = false;
          uploadStatusEl.textContent = `⚠️ ${err.message || 'Upload fehlgeschlagen.'}`;
        }
      });
    }

    // Admin Review Helper
    async function submitReview(action, {album_id = null, track_id = null, reason = ''}) {
      return api(`${base}/review`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          artist_id: catalogue.artist_id,
          action,
          album_id,
          track_id,
          reason,
        }),
      });
    }

    function openRequestChangesDialog(target) {
      if (!reviewDialog || !reviewForm) return;
      reviewTarget = target;
      reviewForm.reset();
      reviewTitleEl.textContent = `Nachbesserung fordern · ${target.label}`;
      reviewDescEl.textContent = 'Beschreibe genau, was der Künstler nachbessern muss. Der Hinweis wird beim Release und am Track angezeigt.';
      reviewStatusEl.textContent = '';
      reviewDialog.showModal();
    }

    if (reviewDialog && reviewForm) {
      reviewDialog.querySelectorAll('[data-review-close]').forEach(btn => {
        btn.addEventListener('click', () => reviewDialog.close());
      });
      reviewForm.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        if (!reviewTarget) return;
        const reason = String(new FormData(reviewForm).get('reason') || '').trim();
        if (!reason) {
          reviewStatusEl.textContent = 'Bitte einen Nachbesserungshinweis eingeben.';
          return;
        }
        reviewStatusEl.textContent = 'Wird gespeichert …';
        try {
          await submitReview('request_changes', {
            album_id: reviewTarget.album_id || null,
            track_id: reviewTarget.track_id || null,
            reason,
          });
          reviewDialog.close();
          await load();
        } catch (err) {
          reviewStatusEl.textContent = err.message || 'Konnte nicht gespeichert werden.';
        }
      });
    }

    // ------------------------------------------------------------------
    // MUSIC: GRID VIEW + RELEASE DETAIL TRACK TABLE
    // ------------------------------------------------------------------
    function buildMusicReleases() {
      const releases = [];
      const tracksByAlbum = new Map();
      const orphanTracks = [];
      for (const t of (catalogue.tracks || [])) {
        if (t.album_id) {
          if (!tracksByAlbum.has(t.album_id)) tracksByAlbum.set(t.album_id, []);
          tracksByAlbum.get(t.album_id).push(t);
        } else {
          orphanTracks.push(t);
        }
      }
      for (const a of (catalogue.albums || [])) {
        const aTracks = tracksByAlbum.get(a.id) || [];
        const type = (a.type || 'album').toLowerCase();
        releases.push({
          key: `album:${a.id}`,
          kind: 'album',
          type,
          id: a.id,
          title: a.title,
          coverTrackId: a.cover_track_id || (aTracks.find(t => t.has_cover)?.id ?? null),
          releaseDate: a.release_date || (aTracks.find(t => t.release_date)?.release_date ?? ''),
          agencySource: Boolean(a.agency_source),
          tracks: aTracks,
          raw: a,
        });
      }
      for (const t of orphanTracks) {
        releases.push({
          key: `single:${t.id}`,
          kind: 'single',
          type: 'single',
          id: t.id,
          title: t.title,
          coverTrackId: t.has_cover ? t.id : null,
          releaseDate: t.release_date || '',
          agencySource: Boolean(t.agency_source),
          tracks: [t],
          raw: t,
        });
      }
      return releases;
    }

    function renderMusic() {
      headActions.replaceChildren();
      toolbar.replaceChildren();
      list.replaceChildren();

      const releases = buildMusicReleases();
      if (openReleaseKey) {
        const rel = releases.find(r => r.key === openReleaseKey);
        if (rel) {
          renderMusicReleaseDetail(rel);
          return;
        }
        openReleaseKey = null;
      }

      headActions.append(el('button', {
        type: 'button',
        class: 'pc-btn primary',
        text: '＋ Neues Release anlegen',
        onClick: () => openUploadDialog(null),
      }));

      const pendingCount = releases.filter(r => r.tracks.some(t => t.status === 'pending')).length;
      const rejectedCount = releases.filter(r => r.tracks.some(t => t.status === 'rejected')).length;
      const counts = {
        all: releases.length,
        album: releases.filter(r => r.type === 'album').length,
        ep: releases.filter(r => r.type === 'ep').length,
        single: releases.filter(r => r.type === 'single').length,
        pending: pendingCount,
        rejected: rejectedCount,
      };
      const tabs = el('div', {class: 'pc-tabs'});
      const tabDefs = [
        ['all', 'Alle'],
        ['album', 'Alben'],
        ['ep', 'EPs'],
        ['single', 'Singles'],
        ['pending', '⏳ Zur Prüfung'],
      ];
      if (rejectedCount > 0 || musicFilter === 'rejected') {
        tabDefs.push(['rejected', '⚠️ Nachbesserung']);
      }
      for (const [key, label] of tabDefs) {
        tabs.append(el('button', {
          type: 'button',
          class: `pc-tab${musicFilter === key ? ' is-active' : ''}`,
          onClick: () => { musicFilter = key; renderMusic(); },
        }, label, el('span', {class: 'pc-badge', text: String(counts[key])})));
      }
      const search = el('input', {
        type: 'search',
        class: 'pc-search',
        placeholder: 'Album, EP, Single oder Track suchen …',
        value: musicQuery,
      });
      search.addEventListener('input', () => { musicQuery = search.value; renderMusicGridOnly(releases); });
      toolbar.append(tabs, search);
      renderMusicGridOnly(releases);
    }

    function renderMusicGridOnly(releases) {
      list.replaceChildren();
      const q = musicQuery.trim().toLowerCase();
      const filtered = releases.filter(r => {
        if (musicFilter === 'pending') {
          if (!r.tracks.some(t => t.status === 'pending')) return false;
        } else if (musicFilter === 'rejected') {
          if (!r.tracks.some(t => t.status === 'rejected')) return false;
        } else if (musicFilter !== 'all' && r.type !== musicFilter) {
          return false;
        }
        if (!q) return true;
        if (r.title.toLowerCase().includes(q)) return true;
        return r.tracks.some(t => (t.title || '').toLowerCase().includes(q));
      });
      if (!filtered.length) {
        list.append(el('div', {class: 'pc-empty', text: 'Keine Veröffentlichungen in dieser Ansicht gefunden.'}));
        return;
      }
      const grid = el('div', {class: 'pc-grid'});
      const typeLabels = {album: 'ALBUM', ep: 'EP', single: 'SINGLE'};
      for (const rel of filtered) {
        const cover = el('div', {class: 'pc-cover'});
        if (rel.kind === 'album' && rel.raw && rel.raw.has_album_cover) {
          const img = el('img', {
            src: `${base}/albums/${rel.id}/cover?t=${Date.now()}`,
            alt: rel.title,
            loading: 'lazy',
          });
          img.addEventListener('error', () => {
            img.remove();
            cover.append(el('span', {'aria-hidden': 'true', text: '♫'}));
          });
          cover.append(img);
        } else if (rel.coverTrackId) {
          const img = el('img', {
            src: `${base}/tracks/${rel.coverTrackId}/cover`,
            alt: rel.title,
            loading: 'lazy',
          });
          img.addEventListener('error', () => {
            img.remove();
            cover.append(el('span', {'aria-hidden': 'true', text: '♫'}));
          });
          cover.append(img);
        } else {
          cover.append(el('span', {'aria-hidden': 'true', text: '♫'}));
        }
        cover.append(el('span', {class: 'pc-cover-type', text: typeLabels[rel.type] || rel.type.toUpperCase()}));

        const pubCount = rel.tracks.filter(t => t.status === 'approved').length;
        const privCount = rel.tracks.filter(t => t.status === 'private').length;
        const pendCount = rel.tracks.filter(t => t.status === 'pending').length;
        const rejCount = rel.tracks.filter(t => t.status === 'rejected').length;

        let statusChip;
        if (rejCount > 0) statusChip = el('span', {class: 'pc-chip err', text: `⚠️ Nachbesserung (${rejCount})`});
        else if (pendCount > 0) statusChip = el('span', {class: 'pc-chip warn', text: `⏳ Zur Prüfung (${pendCount})`});
        else if (pubCount > 0 && rel.releaseDate && rel.releaseDate > new Intl.DateTimeFormat('sv-SE', {timeZone: 'Europe/Berlin'}).format(new Date())) statusChip = el('span', {class: 'pc-chip warn', text: `Release am ${fmtDate(rel.releaseDate)}`});
        else if (pubCount === rel.tracks.length && rel.tracks.length > 0) statusChip = el('span', {class: 'pc-chip ok', text: 'Öffentlich'});
        else if (privCount === rel.tracks.length && rel.tracks.length > 0) statusChip = el('span', {class: 'pc-chip priv', text: 'Privat'});
        else if (rel.tracks.length === 0) statusChip = el('span', {class: 'pc-chip priv', text: 'Noch keine Tracks'});
        else statusChip = el('span', {class: 'pc-chip warn', text: `${pubCount}/${rel.tracks.length} Öffentlich`});

        const card = el('article', {
          class: 'pc-card',
          onClick: () => { openReleaseKey = rel.key; renderMusic(); },
        },
          cover,
          el('div', {class: 'pc-card-body'},
            el('div', {class: 'pc-card-title', title: rel.title, text: rel.title}),
            el('div', {class: 'pc-card-meta'},
              el('span', {text: `${rel.tracks.length} ${rel.tracks.length === 1 ? 'Track' : 'Tracks'}`}),
              rel.releaseDate ? el('span', {text: `· ${fmtDate(rel.releaseDate)}`}) : null,
            ),
            el('div', {class: 'pc-card-meta'}, statusChip),
          ),
          el('div', {class: 'pc-card-foot'},
            el('button', {
              type: 'button',
              class: 'pc-btn primary',
              text: 'Tracks öffnen →',
              onClick: (ev) => { ev.stopPropagation(); openReleaseKey = rel.key; renderMusic(); },
            }),
          ),
        );
        grid.append(card);
      }
      list.append(grid);
    }

    function renderMusicReleaseDetail(rel) {
      const isAdmin = Boolean(catalogue.is_admin);
      headActions.append(el('button', {
        type: 'button',
        class: 'pc-btn',
        text: '← Zurück zur Übersicht',
        onClick: () => { openReleaseKey = null; renderMusic(); },
      }));
      if (rel.kind === 'album') {
        headActions.append(el('button', {
          type: 'button',
          class: 'pc-btn primary',
          text: '⬆ Tracks hochladen',
          onClick: () => openUploadDialog(rel.raw),
        }));
        headActions.append(el('button', {
          type: 'button',
          class: 'pc-btn',
          text: '✏️ Release, Datum, Beschreibung & Cover bearbeiten',
          onClick: () => openEditor(rel.raw, 'albums'),
        }));
        if (isAdmin) {
          headActions.append(el('a', {
            class: 'pc-btn primary',
            href: `${base}/albums/${rel.id}/export-recordjet`,
            text: '📦 Für recordJet exportieren (ZIP)',
          }));
        }
      }

      const thumb = el('div', {class: 'pc-detail-thumb'});
      if (rel.kind === 'album' && rel.raw && rel.raw.has_album_cover) {
        const img = el('img', {src: `${base}/albums/${rel.id}/cover?t=${Date.now()}`, alt: rel.title});
        img.addEventListener('error', () => { img.remove(); thumb.textContent = '♫'; });
        thumb.append(img);
      } else if (rel.coverTrackId) {
        const img = el('img', {src: `${base}/tracks/${rel.coverTrackId}/cover`, alt: rel.title});
        img.addEventListener('error', () => { img.remove(); thumb.textContent = '♫'; });
        thumb.append(img);
      } else {
        thumb.textContent = '♫';
      }

      const pendingTracks = rel.tracks.filter(t => t.status === 'pending');
      const rejectedTracks = rel.tracks.filter(t => t.status === 'rejected');
      const adminReleaseBtns = el('div', {class: 'pc-row-actions'});
      if (isAdmin && rel.tracks.length > 0 && (pendingTracks.length > 0 || rejectedTracks.length > 0)) {
        adminReleaseBtns.append(el('button', {
          type: 'button',
          class: 'pc-btn ok',
          text: '✅ Release freigeben',
          onClick: async () => {
            try {
              await submitReview('approve', rel.kind === 'album' ? {album_id: rel.id} : {track_id: rel.id});
              await load();
            } catch (err) { alert(err.message); }
          },
        }));
        adminReleaseBtns.append(el('button', {
          type: 'button',
          class: 'pc-btn warn',
          text: '⚠️ Nachbesserung fordern',
          onClick: () => openRequestChangesDialog(
            rel.kind === 'album' ? {album_id: rel.id, label: rel.title} : {track_id: rel.id, label: rel.title}
          ),
        }));
      }

      const typeLabel = {album: 'Album', ep: 'EP', single: 'Single'}[rel.type] || rel.type;
      list.append(
        el('div', {class: 'pc-detail-head'},
          el('div', {class: 'pc-detail-info'},
            thumb,
            el('div', {},
              el('span', {class: 'pc-chip', text: typeLabel}),
              el('h3', {style: 'margin:4px 0 2px;font-size:1.18rem', text: rel.title}),
              el('div', {class: 'pc-card-meta'},
                el('span', {text: `${rel.tracks.length} ${rel.tracks.length === 1 ? 'Track' : 'Tracks'}`}),
                rel.releaseDate ? el('span', {text: `· Release: ${fmtDate(rel.releaseDate)}`}) : null,
              ),
              (rel.raw && rel.raw.description)
                ? el('p', {style: 'margin:6px 0 0;color:#334155;font-size:.9rem;white-space:pre-line', text: rel.raw.description})
                : null,
            ),
          ),
          adminReleaseBtns,
        ),
      );

      if (isAdmin && rel.kind === 'album' && rel.raw && rel.raw.recordjet_preflight) {
        const pf = rel.raw.recordjet_preflight;
        const pfItems = [];
        if (pf.cover_info) pfItems.push(el('div', {style: 'font-size:.82rem;color:#475569;margin-bottom:4px', text: `Cover: ${pf.cover_info}`}));
        for (const err of (pf.errors || [])) pfItems.push(el('div', {style: 'font-size:.84rem;color:#991b1b', text: `❗ ${err}`}));
        for (const warn of (pf.warnings || [])) pfItems.push(el('div', {style: 'font-size:.84rem;color:#92400e', text: `⚠️ ${warn}`}));
        if (pf.ok && !(pf.warnings || []).length) {
          pfItems.push(el('div', {style: 'font-size:.84rem;color:#166534;font-weight:700', text: '✅ Alle recordJet Preflight-Checks bestanden.'}));
        }
        list.append(
          el('div', {
            class: `pc-review-banner ${pf.errors && pf.errors.length ? 'is-rejected' : (pf.warnings && pf.warnings.length ? 'is-pending' : '')}`,
            style: (!pf.errors?.length && !pf.warnings?.length) ? 'background:#f0fdf4;border:1px solid #86efac;color:#166534' : '',
          },
            el('div', {},
              el('strong', {text: '📦 recordJet Preflight-Check (Admin)'}),
              ...pfItems,
            ),
            el('a', {
              class: 'pc-btn primary',
              href: `${base}/albums/${rel.id}/export-recordjet`,
              text: '📦 Für recordJet exportieren (ZIP)',
            }),
          ),
        );
      }

      if (rejectedTracks.length > 0) {
        const firstReason = rejectedTracks.find(t => t.rejection_reason)?.rejection_reason || 'Bitte prüfe die Hinweise an den markierten Tracks.';
        list.append(
          el('div', {class: 'pc-review-banner is-rejected'},
            el('div', {},
              el('strong', {text: `⚠️ Nachbesserung gefordert (${rejectedTracks.length} Track${rejectedTracks.length === 1 ? '' : 's'})`}),
              el('div', {style: 'margin-top:3px;font-size:.9rem', text: firstReason}),
            ),
            el('button', {
              type: 'button',
              class: 'pc-btn primary',
              text: '📤 Nachgebessert – erneut einreichen',
              onClick: async () => {
                try {
                  await submitReview('resubmit', rel.kind === 'album' ? {album_id: rel.id} : {track_id: rel.id});
                  await load();
                } catch (err) { alert(err.message); }
              },
            }),
          ),
        );
      } else if (pendingTracks.length > 0) {
        list.append(
          el('div', {class: 'pc-review-banner is-pending'},
            el('div', {},
              el('strong', {text: `⏳ ${pendingTracks.length} Track${pendingTracks.length === 1 ? '' : 's'} zur Prüfung eingereicht`}),
              el('div', {style: 'margin-top:3px;font-size:.88rem', text: isAdmin ? 'Du bist Admin und kannst dieses Release direkt oben oder pro Track freigeben oder Nachbesserung fordern.' : 'Ein Administrator prüft diese Veröffentlichung vor der Freigabe.'}),
            ),
          ),
        );
      }

      if (!rel.tracks.length) {
        list.append(
          el('div', {class: 'pc-empty'},
            el('p', {style: 'margin:0 0 12px', text: 'In dieser Veröffentlichung sind noch keine Tracks vorhanden.'}),
            rel.kind === 'album'
              ? el('button', {type: 'button', class: 'pc-btn primary', text: '⬆ Jetzt Tracks hochladen', onClick: () => openUploadDialog(rel.raw)})
              : null,
          ),
        );
        return;
      }

      const tbody = el('tbody');
      const chosen = new Set();
      const boxes = [];
      const count = el('span', {text: '0 ausgewählt'});
      const all = el('input', {type: 'checkbox', 'aria-label': 'Alle Titel auswählen'});
      const action = el('select', {'aria-label': 'Aktion'},
        ...(isAdmin ? [el('option', {value:'approved', text:'Öffentlich'}), el('option', {value:'planned', text:'Geplant'}), el('option', {value:'date', text:'Release-Datum ändern'})] : []),
        el('option', {value:'private', text:'Privat'}), el('option', {value:'pending', text:'Zur Prüfung'}), el('option', {value:'rename', text:'Titel umbenennen'}), el('option', {value:'delete', text:'Löschen'}));
      const day = el('input', {type:'date', 'aria-label':'Neues Release-Datum'});
      const apply = el('button', {type:'button', class:'pc-btn primary', text:'Anwenden', disabled:true});
      const refreshSelection = () => {
        count.textContent = `${chosen.size} ausgewählt`;
        all.checked = chosen.size === rel.tracks.length;
        all.indeterminate = chosen.size > 0 && !all.checked;
        apply.disabled = !chosen.size;
      };
      all.addEventListener('change', () => {
        chosen.clear();
        for (const [box, id] of boxes) { box.checked = all.checked; if (box.checked) chosen.add(id); }
        refreshSelection();
      });
      const batch = async (ids, op, releaseDate = '') => {
        if (op === 'delete' && !confirm(`${ids.length} Titel endgültig aus SAL Music löschen? Auch Likes und Playlist-Einträge gehen verloren.`)) return;
        if (['planned','date'].includes(op) && !releaseDate) throw new Error('Bitte ein Release-Datum auswählen.');
        await api(`${base}/track-batch`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({artist_id:catalogue.artist_id, ids, action:op, release_date:releaseDate})});
        await load();
      };
      const openBatchRename = () => {
        const selected = rel.tracks.filter(t => chosen.has(t.id));
        if (!selected.length) return;
        const prefix = el('input', {type:'text', placeholder:'z. B. Empathic Leon - '});
        const replacement = el('input', {type:'text', placeholder:'Leer lassen zum Entfernen'});
        const numbers = el('input', {type:'checkbox'});
        const preview = el('div', {style:'max-height:300px;overflow:auto;overflow-wrap:anywhere'});
        const status = el('p', {role:'status'});
        const save = el('button', {type:'button', class:'pc-btn primary', text:'Titel umbenennen'});
        const cancel = el('button', {type:'button', class:'pc-btn', text:'Abbrechen'});
        const dialog = el('dialog', {class:'pc-upload-dialog'},
          el('h3', {text:`${selected.length} Titel umbenennen`}),
          el('label', {}, 'Präfix entfernen oder ersetzen', prefix),
          el('label', {}, 'Ersetzen durch', replacement),
          el('label', {class:'pc-check'}, numbers, ' Führende Tracknummern entfernen (auch nach dem Präfix)'),
          el('h4', {text:'Vorschau'}), preview, status,
          el('div', {class:'pc-row-actions'}, save, cancel));
        let changes = [];
        const stripNumber = t => t.replace(/^\d+\s*[-.]\s*/, '');
        const update = () => {
          changes = []; preview.replaceChildren(); let invalid = false;
          for (const t of selected) {
            let title = numbers.checked ? stripNumber(t.title) : t.title;
            if (prefix.value && title.startsWith(prefix.value)) title = replacement.value + title.slice(prefix.value.length);
            if (numbers.checked) title = stripNumber(title);
            title = title.trim();
            if (!title || title.length > 200) invalid = true;
            if (title !== t.title) changes.push({id:t.id, old_title:t.title, title});
            preview.append(el('div', {style:'padding:8px 0;border-bottom:1px solid #ddd'},
              el('small', {text:t.title}), el('div', {text:title || '(Leerer Titel)'})));
          }
          status.textContent = invalid ? 'Titel müssen 1 bis 200 Zeichen enthalten.' : `${changes.length} Änderungen`;
          save.disabled = invalid || !changes.length;
        };
        for (const input of [prefix,replacement,numbers]) input.addEventListener('input', update);
        cancel.addEventListener('click', () => dialog.close());
        dialog.addEventListener('close', () => dialog.remove());
        save.addEventListener('click', async () => {
          save.disabled = true; cancel.disabled = true;
          for (const input of [prefix,replacement,numbers]) input.disabled = true;
          try {
            await api(`${base}/track-batch`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({artist_id:catalogue.artist_id, ids:changes.map(t=>t.id), action:'rename', changes})});
            dialog.close(); await load();
          } catch(err) { status.textContent = err.message; save.disabled = false; cancel.disabled = false; for (const input of [prefix,replacement,numbers]) input.disabled = false; }
        });
        document.body.append(dialog); update(); dialog.showModal();
      };
      const updateDay = () => { day.hidden = !['planned','date'].includes(action.value); };
      action.addEventListener('change', updateDay); updateDay();
      apply.addEventListener('click', async () => {
        if (action.value === 'rename') { openBatchRename(); return; }
        apply.disabled = true;
        try { await batch([...chosen], action.value, day.value); } catch(err) { alert(err.message); } finally { refreshSelection(); }
      });
      list.append(el('div', {class:'pc-row-actions', style:'display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0'}, count, action, day, apply));
      rel.tracks.forEach((track, idx) => {
        const pick = el('input', {type:'checkbox', 'aria-label':`Titel auswählen: ${track.title}`});
        boxes.push([pick, track.id]);
        pick.addEventListener('change', () => { if (pick.checked) chosen.add(track.id); else chosen.delete(track.id); refreshSelection(); });
        const statusCell = el('td');
        if (!isAdmin && (track.status === 'pending' || track.status === 'rejected')) {
          statusCell.append(
            track.status === 'rejected'
              ? el('span', {class: 'pc-chip err', text: '⚠️ Nachbesserung'})
              : el('span', {class: 'pc-chip warn', text: '⏳ Zur Prüfung'})
          );
        } else {
          const statusSel = el('select', {class: `pc-inline-select ${statusClass(track.status)}`},
            el('option', {value: 'approved', text: '🌐 Öffentlich'}),
            el('option', {value: 'private', text: '🔒 Privat'}),
            el('option', {value: 'pending', text: '⏳ Zur Prüfung'}),
          );
          if (track.status === 'rejected') {
            statusSel.append(el('option', {value: 'rejected', text: '⚠️ Nachbesserung'}));
          }
          statusSel.value = ['approved', 'private', 'pending', 'rejected'].includes(track.status) ? track.status : 'pending';
          statusSel.addEventListener('change', async () => {
            const nextStatus = statusSel.value;
            if (nextStatus === 'rejected') {
              statusSel.value = track.status;
              openRequestChangesDialog({track_id: track.id, label: track.title});
              return;
            }
            statusSel.disabled = true;
            try {
              const full = await api(`${base}/tracks/${track.id}`);
              await api(`${base}/tracks/${track.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  artist_id: catalogue.artist_id,
                  title: full.title,
                  genre: full.genre || '',
                  lyrics: full.lyrics || '',
                  release_date: full.release_date || '',
                  album_id: full.album_id,
                  download_allowed: Boolean(full.download_allowed),
                  status: nextStatus,
                }),
              });
              track.status = nextStatus;
              statusSel.className = `pc-inline-select ${statusClass(nextStatus)}`;
              flashToast(statusSel, 'Gespeichert ✓');
            } catch (err) {
              alert(err.message || 'Status konnte nicht gespeichert werden.');
              statusSel.value = track.status;
            } finally {
              statusSel.disabled = false;
            }
          });
          statusCell.append(statusSel);
          const effectiveDate = [track.release_date, rel.raw?.release_date].filter(Boolean).sort().pop();
          const today = new Intl.DateTimeFormat('sv-SE', {timeZone:'Europe/Berlin'}).format(new Date());
          if (track.status === 'approved' && effectiveDate > today) statusCell.append(el('div', {class:'pc-chip warn', text:`Release am ${fmtDate(effectiveDate)}`}));
        }

        const titleCell = el('td');
        const titleStrong = el('strong', {text: track.title});
        const quickRenameBtn = el('button', {
          type: 'button',
          class: 'pc-btn',
          style: 'margin-left:8px;padding:3px 8px;font-size:.78rem',
          title: 'Titel schnell umbenennen',
          text: '✏️ Titel',
          onClick: async () => {
            const nextTitle = window.prompt('Neuer Track-Titel:', track.title);
            if (!nextTitle || !nextTitle.trim() || nextTitle.trim() === track.title) return;
            quickRenameBtn.disabled = true;
            try {
              const full = await api(`${base}/tracks/${track.id}`);
              await api(`${base}/tracks/${track.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  artist_id: catalogue.artist_id,
                  title: nextTitle.trim(),
                  genre: full.genre || '',
                  lyrics: full.lyrics || '',
                  release_date: full.release_date || '',
                  album_id: full.album_id,
                  download_allowed: Boolean(full.download_allowed),
                  status: full.status || track.status || 'pending',
                }),
              });
              track.title = nextTitle.trim();
              titleStrong.textContent = track.title;
              flashToast(quickRenameBtn, 'Umbenannt ✓');
            } catch (err) {
              alert(err.message || 'Titel konnte nicht geändert werden.');
            } finally {
              quickRenameBtn.disabled = false;
            }
          },
        });
        titleCell.append(titleStrong, quickRenameBtn);
        if (track.status === 'rejected' && track.rejection_reason) {
          titleCell.append(el('div', {class: 'pc-reject-note', text: `Nachbesserung: ${track.rejection_reason}`}));
        }

        const actionsWrap = el('div', {class: 'pc-row-actions'});
        if (isAdmin && (track.status === 'pending' || track.status === 'rejected')) {
          actionsWrap.append(el('button', {
            type: 'button',
            class: 'pc-btn ok',
            text: '✅ Freigeben',
            onClick: async () => {
              try {
                await submitReview('approve', {track_id: track.id});
                await load();
              } catch (err) { alert(err.message); }
            },
          }));
          actionsWrap.append(el('button', {
            type: 'button',
            class: 'pc-btn warn',
            text: '⚠️ Nachbesserung',
            onClick: () => openRequestChangesDialog({track_id: track.id, label: track.title}),
          }));
        } else if (!isAdmin && track.status === 'rejected') {
          actionsWrap.append(el('button', {
            type: 'button',
            class: 'pc-btn primary',
            text: '📤 Erneut einreichen',
            onClick: async () => {
              try {
                await submitReview('resubmit', {track_id: track.id});
                await load();
              } catch (err) { alert(err.message); }
            },
          }));
        }
        actionsWrap.append(
          el('a', {class: 'pc-btn', href: `${base}/tracks/${track.id}/download`, download: '', text: '⬇ Download'}),
          el('button', {type: 'button', class: 'pc-btn primary', text: 'Bearbeiten', onClick: () => openEditor(track, 'tracks')}),
        );

        const replaceInput = el('input', {type:'file', accept:'audio/*,.flac,.opus,.m4a,.wav,.mp3,.ogg', hidden:true});
        const replaceBtn = el('button', {type:'button', class:'pc-btn', text:'⬆ Version ersetzen', onClick:()=>replaceInput.click()});
        replaceInput.addEventListener('change', async () => {
          const file = replaceInput.files[0];
          if (!file || !confirm(`Audiodatei von „${track.title}“ ersetzen?`)) { replaceInput.value=''; return; }
          replaceBtn.disabled=true;
          try {
            await uploadTrackSmart({file}, {replaceId:track.id,title:track.title,genre:'',relDate:'',dlAllowed:'',sortOrder:0}, (pct,msg)=>{replaceBtn.textContent=msg;});
            await load();
          } catch(err) { alert(err.message); } finally { replaceBtn.disabled=false; replaceBtn.textContent='⬆ Version ersetzen'; replaceInput.value=''; }
        });
        if (isAdmin && !track.agency_source) actionsWrap.append(replaceInput, replaceBtn);
        if (!track.agency_source) actionsWrap.append(el('button', {type:'button', class:'pc-btn warn', text:'Löschen', onClick:async(e)=>{e.currentTarget.disabled=true; try {await batch([track.id],'delete');} catch(err){alert(err.message);} finally {e.target.disabled=false;} }}));
        tbody.append(el('tr', {},
          el('td', {}, pick),
          el('td', {text: String(idx + 1)}),
          titleCell,
          el('td', {text: [track.genre || '', track.release_date ? fmtDate(track.release_date) : ''].filter(Boolean).join(' · ') || '—'}),
          statusCell,
          el('td', {}, actionsWrap),
        ));
      });

      list.append(
        el('div', {class: 'pc-table-wrap'},
          el('table', {class: 'pc-table'},
            el('thead', {}, el('tr', {},
              el('th', {}, all),
              el('th', {text: '#'}),
              el('th', {text: 'Titel'}),
              el('th', {text: 'Genre / Datum'}),
              el('th', {text: 'Status'}),
              el('th', {text: 'Aktionen'}),
            )),
            tbody,
          ),
        ),
      );
    }

    // ------------------------------------------------------------------
    // VIDEO: TABLE VIEW WITH TABS (Videos, Shorts, Podcasts, Playlists)
    // ------------------------------------------------------------------
    function renderVideo() {
      headActions.replaceChildren();
      toolbar.replaceChildren();
      list.replaceChildren();

      const allVideos = catalogue.videos || [];
      const normalVideos = allVideos.filter(v => !v.is_short);
      const shorts = allVideos.filter(v => v.is_short);
      const podcasts = catalogue.podcasts || [];
      const playlists = catalogue.playlists || [];

      if (videoTab === 'podcasts') {
        headActions.append(el('button', {
          type: 'button',
          class: 'pc-btn primary',
          text: '＋ Neuer Podcast',
          onClick: () => openCreateDialog('podcast'),
        }));
      } else if (videoTab === 'playlists') {
        headActions.append(el('button', {
          type: 'button',
          class: 'pc-btn primary',
          text: '＋ Neue Playlist',
          onClick: () => openCreateDialog('playlist'),
        }));
      }

      const tabs = el('div', {class: 'pc-tabs'});
      for (const [key, label, count] of [
        ['videos', '🎬 Videos', normalVideos.length],
        ['shorts', '📱 Shorts', shorts.length],
        ['podcasts', '🎙️ Podcasts', podcasts.length],
        ['playlists', '📑 Playlists', playlists.length],
      ]) {
        tabs.append(el('button', {
          type: 'button',
          class: `pc-tab${videoTab === key ? ' is-active' : ''}`,
          onClick: () => { videoTab = key; renderVideo(); },
        }, label, el('span', {class: 'pc-badge', text: String(count)})));
      }
      const search = el('input', {
        type: 'search',
        class: 'pc-search',
        placeholder: 'In diesem Tab suchen …',
        value: videoQuery,
      });
      search.addEventListener('input', () => { videoQuery = search.value; renderVideoTableOnly(normalVideos, shorts, podcasts, playlists); });
      toolbar.append(tabs, search);
      renderVideoTableOnly(normalVideos, shorts, podcasts, playlists);
    }

    function renderVideoTableOnly(normalVideos, shorts, podcasts, playlists) {
      list.replaceChildren();
      const q = videoQuery.trim().toLowerCase();
      const match = (item) => !q || (item.title || '').toLowerCase().includes(q) || (item.description || '').toLowerCase().includes(q);

      if (videoTab === 'videos' || videoTab === 'shorts') {
        const items = (videoTab === 'videos' ? normalVideos : shorts).filter(match);
        if (!items.length) {
          list.append(el('div', {class: 'pc-empty', text: videoTab === 'videos' ? 'Keine Videos in diesem Kanal gefunden.' : 'Keine Shorts in diesem Kanal gefunden.'}));
          return;
        }
        const tbody = el('tbody');
        for (const v of items) {
          const thumbCell = el('td');
          if (v.thumbnail) {
            const img = el('img', {class: 'pc-vthumb', src: `${base}/thumb/${v.id}`, alt: v.title, loading: 'lazy'});
            img.addEventListener('error', () => { img.replaceWith(el('div', {class: 'pc-vthumb-ph', text: videoTab === 'shorts' ? '📱' : '🎬'})); });
            thumbCell.append(img);
          } else {
            thumbCell.append(el('div', {class: 'pc-vthumb-ph', text: videoTab === 'shorts' ? '📱' : '🎬'}));
          }

          const visSel = el('select', {class: `pc-inline-select ${statusClass(v.visibility)}`},
            el('option', {value: 'public', text: '🌐 Öffentlich'}),
            el('option', {value: 'private', text: '🔒 Privat'}),
          );
          visSel.value = v.visibility === 'public' ? 'public' : 'private';
          visSel.addEventListener('change', async () => {
            const nextVis = visSel.value;
            visSel.disabled = true;
            try {
              const full = await api(`${base}/${v.id}`);
              await api(`${base}/${v.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  channel_id: catalogue.channel_id,
                  title: full.title,
                  description: full.description || '',
                  visibility: nextVis,
                }),
              });
              v.visibility = nextVis;
              visSel.className = `pc-inline-select ${statusClass(nextVis)}`;
              flashToast(visSel, 'Gespeichert ✓');
            } catch (err) {
              alert(err.message || 'Status konnte nicht gespeichert werden.');
              visSel.value = v.visibility;
            } finally {
              visSel.disabled = false;
            }
          });

          const descShort = (v.description || '').trim();
          const titleCell = el('td', {},
            el('strong', {text: v.title}),
            descShort ? el('div', {style: 'font-size:.8rem;color:#64748b;margin-top:2px', text: descShort.slice(0, 90) + (descShort.length > 90 ? '…' : '')}) : null,
          );

          tbody.append(el('tr', {},
            thumbCell,
            titleCell,
            el('td', {}, visSel),
            el('td', {text: String(v.views ?? 0)}),
            el('td', {text: fmtDate(v.created_at)}),
            el('td', {}, el('div', {class: 'pc-row-actions'},
              el('button', {type: 'button', class: 'pc-btn primary', text: '✏️ Bearbeiten', onClick: () => openEditor(v, 'videos')}),
            )),
          ));
        }
        list.append(
          el('div', {class: 'pc-table-wrap'},
            el('table', {class: 'pc-table'},
              el('thead', {}, el('tr', {},
                el('th', {text: 'Vorschau'}),
                el('th', {text: 'Titel'}),
                el('th', {text: 'Sichtbarkeit'}),
                el('th', {text: 'Aufrufe'}),
                el('th', {text: 'Datum'}),
                el('th', {text: 'Aktionen'}),
              )),
              tbody,
            ),
          ),
        );
        return;
      }

      if (videoTab === 'podcasts') {
        const items = podcasts.filter(match);
        if (!items.length) {
          list.append(el('div', {class: 'pc-empty', text: 'Noch keine Podcasts im verknüpften Kanal angelegt.'}));
          return;
        }
        const tbody = el('tbody');
        for (const p of items) {
          const visSel = el('select', {class: `pc-inline-select ${statusClass(p.visibility)}`},
            el('option', {value: 'public', text: '🌐 Öffentlich'}),
            el('option', {value: 'private', text: '🔒 Privat'}),
          );
          visSel.value = p.visibility === 'public' ? 'public' : 'private';
          visSel.addEventListener('change', async () => {
            const nextVis = visSel.value;
            visSel.disabled = true;
            try {
              await api(`${base}/podcasts/${p.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  channel_id: catalogue.channel_id,
                  title: p.title,
                  description: p.description || '',
                  visibility: nextVis,
                }),
              });
              p.visibility = nextVis;
              visSel.className = `pc-inline-select ${statusClass(nextVis)}`;
              flashToast(visSel, 'Gespeichert ✓');
            } catch (err) {
              alert(err.message || 'Status konnte nicht gespeichert werden.');
              visSel.value = p.visibility;
            } finally {
              visSel.disabled = false;
            }
          });
          tbody.append(el('tr', {},
            el('td', {},
              el('strong', {text: p.title}),
              p.description ? el('div', {style: 'font-size:.8rem;color:#64748b;margin-top:2px', text: p.description.slice(0, 100)}) : null,
            ),
            el('td', {text: String(p.episode_count ?? 0)}),
            el('td', {}, visSel),
            el('td', {text: fmtDate(p.created_at)}),
            el('td', {}, el('button', {type: 'button', class: 'pc-btn primary', text: '✏️ Bearbeiten', onClick: () => openEditor(p, 'podcasts')})),
          ));
        }
        list.append(
          el('div', {class: 'pc-table-wrap'},
            el('table', {class: 'pc-table'},
              el('thead', {}, el('tr', {},
                el('th', {text: 'Podcast'}),
                el('th', {text: 'Episoden'}),
                el('th', {text: 'Sichtbarkeit'}),
                el('th', {text: 'Erstellt'}),
                el('th', {text: 'Aktionen'}),
              )),
              tbody,
            ),
          ),
        );
        return;
      }

      const items = playlists.filter(match);
      if (!items.length) {
        list.append(el('div', {class: 'pc-empty', text: 'Noch keine Playlists im verknüpften Kanal angelegt.'}));
        return;
      }
      const tbody = el('tbody');
      for (const pl of items) {
        const homeSel = el('select', {class: `pc-inline-select ${pl.show_on_home ? 'is-public' : 'is-private'}`},
          el('option', {value: '1', text: '⭐ Auf Startseite'}),
          el('option', {value: '0', text: 'Versteckt'}),
        );
        homeSel.value = pl.show_on_home ? '1' : '0';
        homeSel.addEventListener('change', async () => {
          const nextHome = homeSel.value === '1';
          homeSel.disabled = true;
          try {
            await api(`${base}/playlists/${pl.id}`, {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({
                channel_id: catalogue.channel_id,
                title: pl.title,
                description: pl.description || '',
                show_on_home: nextHome,
              }),
            });
            pl.show_on_home = nextHome;
            homeSel.className = `pc-inline-select ${nextHome ? 'is-public' : 'is-private'}`;
            flashToast(homeSel, 'Gespeichert ✓');
          } catch (err) {
            alert(err.message || 'Konnte nicht gespeichert werden.');
            homeSel.value = pl.show_on_home ? '1' : '0';
          } finally {
            homeSel.disabled = false;
          }
        });
        tbody.append(el('tr', {},
          el('td', {},
            el('strong', {text: pl.title}),
            pl.description ? el('div', {style: 'font-size:.8rem;color:#64748b;margin-top:2px', text: pl.description.slice(0, 100)}) : null,
          ),
          el('td', {text: String(pl.video_count ?? 0)}),
          el('td', {}, homeSel),
          el('td', {}, el('button', {type: 'button', class: 'pc-btn primary', text: '✏️ Bearbeiten', onClick: () => openEditor(pl, 'playlists')})),
        ));
      }
      list.append(
        el('div', {class: 'pc-table-wrap'},
          el('table', {class: 'pc-table'},
            el('thead', {}, el('tr', {},
              el('th', {text: 'Playlist'}),
              el('th', {text: 'Videos'}),
              el('th', {text: 'Kanal-Startseite'}),
              el('th', {text: 'Aktionen'}),
            )),
            tbody,
          ),
        ),
      );
    }

    // ------------------------------------------------------------------
    // LOAD & MODAL EDITORS
    // ------------------------------------------------------------------
    async function load() {
      status.textContent = 'Inhalte werden geladen …';
      list.replaceChildren();
      try {
        catalogue = await api(base);
        if (kind === 'music') {
          const totalTracks = (catalogue.tracks || []).length;
          const totalAlbums = (catalogue.albums || []).length;
          const pendingCnt = (catalogue.tracks || []).filter(t => t.status === 'pending').length;
          status.textContent = `Verknüpftes Artist-Profil: ${catalogue.name} · ${totalAlbums} Alben/EPs · ${totalTracks} Tracks` + (pendingCnt ? ` · ${pendingCnt} zur Prüfung` : '');
          renderMusic();
        } else {
          const totalV = (catalogue.videos || []).length;
          const totalP = (catalogue.podcasts || []).length;
          const totalPl = (catalogue.playlists || []).length;
          status.textContent = `Verknüpfter Kanal: ${catalogue.name}${catalogue.channel_handle ? ' (@' + catalogue.channel_handle + ')' : ''} · ${totalV} Videos/Shorts · ${totalP} Podcasts · ${totalPl} Playlists`;
          renderVideo();
        }
      } catch (error) {
        catalogue = null;
        headActions.replaceChildren();
        toolbar.replaceChildren();
        status.textContent = error.message || 'Inhalte konnten nicht geladen werden.';
      }
    }

    function field(label, name, value, options = {}) {
      const wrapper = document.createElement('label');
      wrapper.textContent = label;
      const input = document.createElement(options.multiline ? 'textarea' : 'input');
      input.name = name;
      if (options.type) input.type = options.type;
      if (options.maxLength) input.maxLength = options.maxLength;
      if (options.required) input.required = true;
      if (options.type === 'checkbox') input.checked = Boolean(value);
      else input.value = value || '';
      if (options.multiline) input.rows = options.rows || 4;
      wrapper.append(input);
      fields.append(wrapper);
      return input;
    }

    function selectField(label, name, entries, value) {
      const wrapper = document.createElement('label');
      wrapper.textContent = label;
      const input = document.createElement('select');
      input.name = name;
      for (const [id, title] of entries) input.add(new Option(title, String(id)));
      input.value = value == null ? '' : String(value);
      wrapper.append(input);
      fields.append(wrapper);
    }

    function openCreateDialog(createKind) {
      selected = {item: null, type: `create_${createKind}`};
      fields.replaceChildren();
      dialogStatus.textContent = '';
      form.querySelector('button[type=submit]').disabled = false;
      root.querySelector('[data-dialog-title]').textContent = createKind === 'podcast' ? 'Neuen Podcast anlegen' : 'Neue Playlist anlegen';
      field('Titel', 'title', '', {maxLength: createKind === 'podcast' ? 120 : 100, required: true});
      field('Beschreibung', 'description', '', {multiline: true, maxLength: 3000});
      if (createKind === 'podcast') {
        selectField('Sichtbarkeit', 'visibility', [['public', '🌐 Öffentlich'], ['private', '🔒 Privat']], 'public');
      } else {
        field('Auf der Kanal-Startseite anzeigen ', 'show_on_home', true, {type: 'checkbox'});
      }
      dialog.showModal();
    }

    async function openEditor(item, type) {
      selected = {item, type};
      fields.replaceChildren();
      dialogStatus.textContent = 'Lädt …';
      form.querySelector('button[type=submit]').disabled = true;
      const titles = {
        tracks: 'Track bearbeiten',
        albums: 'Veröffentlichung bearbeiten',
        videos: 'Video bearbeiten',
        podcasts: 'Podcast bearbeiten',
        playlists: 'Playlist bearbeiten',
      };
      root.querySelector('[data-dialog-title]').textContent = titles[type] || 'Inhalt bearbeiten';
      dialog.showModal();
      try {
        const data = type === 'tracks' ? await api(`${base}/tracks/${item.id}`) :
          type === 'videos' ? await api(`${base}/${item.id}`) : item;
        if (type === 'tracks' && data.artist_id !== catalogue.artist_id) throw new Error('Die Verknüpfung wurde geändert. Bitte die Liste neu laden.');
        if (type === 'videos' && data.channel_id !== catalogue.channel_id) throw new Error('Die Verknüpfung wurde geändert. Bitte die Liste neu laden.');
        field('Titel', 'title', data.title, {maxLength: type === 'videos' || type === 'playlists' ? 100 : 200, required: true});
        if (type === 'tracks') {
          if (catalogue.is_admin || (data.status !== 'pending' && data.status !== 'rejected')) {
            selectField('Status / Sichtbarkeit', 'status', [['approved', '🌐 Öffentlich'], ['private', '🔒 Privat'], ['pending', '⏳ Zur Prüfung']], data.status || 'pending');
          }
          selectField('Veröffentlichung', 'album_id', [['', 'Single ohne Album'], ...(catalogue.albums || []).map(a => [a.id, a.title])], data.album_id);
          field('Genre', 'genre', data.genre, {maxLength: 100});
          field('Veröffentlichungsdatum', 'release_date', data.release_date, {type: 'date'});
          field('Version (optional, z. B. Radio Edit)', 'version', data.version || '', {maxLength: 120});
          field('Track-Nr.', 'track_number', data.track_number ?? 0, {type: 'number'});
          field('Disc-Nr.', 'disc_number', data.disc_number ?? 1, {type: 'number'});
          field('ISRC (optional)', 'isrc', data.isrc || '', {maxLength: 32});
          field('Sprache', 'language', data.language || 'Deutsch', {maxLength: 40});
          field('Hörprobe Start in Sek. (TikTok/IG/Stores)', 'preview_start_sec', data.preview_start_sec ?? 0, {type: 'number'});
          field('Komponisten (bürgerliche Namen)', 'composers', data.composers || '', {maxLength: 300});
          field('Texter / Lyricists (bürgerliche Namen)', 'lyricists', data.lyricists || '', {maxLength: 300});
          field('Featuring Artists (optional)', 'featuring_artists', data.featuring_artists || '', {maxLength: 300});
          field('Explicit Content (explizite Inhalte)', 'explicit_content', Boolean(data.explicit_content), {type: 'checkbox'});
          field('Instrumental (kein Gesang/Text)', 'is_instrumental', Boolean(data.is_instrumental), {type: 'checkbox'});
          field('KI-Unterstützung verwendet (Hinweis)', 'ai_used', Boolean(data.ai_used), {type: 'checkbox'});
          field('Liedtext', 'lyrics', data.lyrics, {multiline: true, maxLength: 30000});
          field('Als Technik-Version (KI-Ursprungsversion) kennzeichnen', 'is_technical', data.is_technical, {type: 'checkbox'});
          field('Nur VIP (sonst Premium & VIP)', 'technical_vip_only', data.technical_vip_only, {type: 'checkbox'});
          field('Downloads für Hörer erlauben ', 'download_allowed', data.download_allowed, {type: 'checkbox'});
        } else if (type === 'videos' || type === 'podcasts') {
          field('Beschreibung', 'description', data.description, {multiline: true, maxLength: type === 'videos' ? 5000 : 3000});
          selectField('Sichtbarkeit', 'visibility', [['public', '🌐 Öffentlich'], ['private', '🔒 Privat']], data.visibility || 'private');
        } else if (type === 'albums') {
          const officialName = (catalogue.real_name || catalogue.name || '').trim();
          const relYear = ((data.release_date || '').slice(0, 4)) || String(new Date().getFullYear());
          const defaultRightsLine = officialName ? `${relYear} ${officialName}` : '';
          selectField('Veröffentlichungsart', 'release_type', [['album', 'Album'], ['ep', 'EP'], ['single', 'Single']], data.type || 'album');
          field('Version (optional, z. B. Deluxe / Live)', 'version', data.version || '', {maxLength: 120});
          field('Veröffentlichungsdatum', 'release_date', data.release_date || '', {type: 'date'});
          field('Ursprüngliches VÖ-Datum (optional)', 'original_release_date', data.original_release_date || '', {type: 'date'});
          field('UPC / EAN (optional)', 'upc_ean', data.upc_ean || '', {maxLength: 32});
          field('Label-Name (optional)', 'label_name', data.label_name || '', {maxLength: 150});
          field('Haupt-Genre', 'primary_genre', data.primary_genre || '', {maxLength: 100});
          field('Neben-Genre (optional)', 'secondary_genre', data.secondary_genre || '', {maxLength: 100});
          field('Sprache', 'language', data.language || 'Deutsch', {maxLength: 40});
          field('© C-Line (Jahr + Inhaber)', 'c_line', data.c_line || defaultRightsLine, {maxLength: 200});
          field('℗ P-Line (Jahr + Inhaber)', 'p_line', data.p_line || defaultRightsLine, {maxLength: 200});
          field('Beschreibung', 'description', data.description || '', {multiline: true, maxLength: 5000});
          field('Neues Album-Cover (für recordJet mind. 3000×3000 px, RGB)', 'album_cover', '', {type: 'file', accept: 'image/*'});
          fields.append(el('div', {style: 'margin:12px 0 4px;padding:10px 12px;border-radius:10px;background:#f8fafc;border:1px solid #cbd5e1'},
            el('strong', {style: 'display:block;font-size:.9rem;color:#0f172a', text: '🎛️ Für alle Songs dieses Releases übernehmen (recordJet Bulk)'}),
            el('small', {style: 'color:#475569', text: `Übernimmt Haupt-Genre, Sprache, Tracknummern (1..N) sowie die folgenden Credits auf alle Tracks. Vorausgefüllt mit: ${officialName || 'Künstlername'}`}),
          ));
          field('Metadaten auf alle Songs dieses Albums anwenden', 'apply_track_metadata', true, {type: 'checkbox'});
          field('Auch bereits ausgefüllte Song-Felder überschreiben (sonst nur leere füllen)', 'bulk_overwrite_existing', false, {type: 'checkbox'});
          field('Komponist(en) für alle Songs', 'bulk_composers', officialName, {maxLength: 300});
          field('Texter / Lyricists für alle Songs', 'bulk_lyricists', officialName, {maxLength: 300});
          field('Featuring Artists für alle Songs (optional)', 'bulk_featuring_artists', '', {maxLength: 300});
          field('Hörprobe Start in Sek. für alle Songs (z. B. 30)', 'bulk_preview_start_sec', 30, {type: 'number'});
          field('Explicit Content für alle Songs', 'bulk_explicit_content', false, {type: 'checkbox'});
          field('Instrumental für alle Songs', 'bulk_is_instrumental', false, {type: 'checkbox'});
          field('KI-Unterstützung verwendet (alle Songs)', 'bulk_ai_used', false, {type: 'checkbox'});
        } else if (type === 'playlists') {
          field('Beschreibung', 'description', data.description, {multiline: true, maxLength: 3000});
          field('Auf der Kanal-Startseite anzeigen ', 'show_on_home', Boolean(data.show_on_home), {type: 'checkbox'});
        }
        if (type === 'tracks' || type === 'albums') {
          if (type === 'albums') field('Zugangsregeln auf alle vorhandenen Tracks anwenden', 'apply_access', false, {type: 'checkbox'});
          if (type === 'albums') {
            field('Als Technik-Version kennzeichnen', 'is_technical', data.is_technical, {type: 'checkbox'});
            field('Technik-Version nur VIP', 'technical_vip_only', data.technical_vip_only, {type: 'checkbox'});
          }
          selectField('Dauerhafter Zugang', 'access_level', [['public','Öffentlich'],['premium','Premium & VIP'],['vip','Nur VIP']], data.access_level || 'public');
          field('Vorabzugang in Tagen (0 = aus, max. 366)', 'early_days', data.early_days ?? 0, {type:'number'});
          selectField('Vorabzugang für', 'early_group', [['premium','Premium & VIP'],['vip','Nur VIP']], data.early_group || 'premium');
        }
        dialogStatus.textContent = '';
        form.querySelector('button[type=submit]').disabled = false;
      } catch (error) {
        dialogStatus.textContent = error.message;
      }
    }

    root.querySelector('[data-dialog-close]').addEventListener('click', () => dialog.close());
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const submit = form.querySelector('button[type=submit]');
      submit.disabled = true;
      dialogStatus.textContent = 'Speichert …';
      const values = new FormData(form);
      let payload;
      let url;
      if (kind === 'music') {
        payload = {artist_id: catalogue.artist_id, title: values.get('title')};
        if (selected.type === 'albums') {
          Object.assign(payload, {
            release_type: values.get('release_type'),
            release_date: values.get('release_date') || '',
            description: values.get('description') || '',
          });
        }
        if (selected.type === 'tracks') {
          Object.assign(payload, {
            genre: values.get('genre'),
            lyrics: values.get('lyrics'),
            release_date: values.get('release_date'),
            album_id: values.get('album_id') ? Number(values.get('album_id')) : null,
            download_allowed: values.has('download_allowed'),
            is_technical: values.has('is_technical'),
            technical_vip_only: values.has('technical_vip_only'),
            version: values.get('version') || '',
            track_number: Number(values.get('track_number') || 0),
            disc_number: Math.max(1, Number(values.get('disc_number') || 1)),
            isrc: values.get('isrc') || '',
            language: values.get('language') || 'Deutsch',
            preview_start_sec: Math.max(0, Number(values.get('preview_start_sec') || 0)),
            composers: values.get('composers') || '',
            lyricists: values.get('lyricists') || '',
            featuring_artists: values.get('featuring_artists') || '',
            explicit_content: values.has('explicit_content'),
            is_instrumental: values.has('is_instrumental'),
            ai_used: values.has('ai_used'),
          });
          if (values.has('status')) payload.status = values.get('status');
        } else if (selected.type === 'albums') {
          Object.assign(payload, {
            version: values.get('version') || '',
            original_release_date: values.get('original_release_date') || '',
            upc_ean: values.get('upc_ean') || '',
            label_name: values.get('label_name') || '',
            primary_genre: values.get('primary_genre') || '',
            secondary_genre: values.get('secondary_genre') || '',
            language: values.get('language') || 'Deutsch',
            c_line: values.get('c_line') || '',
            p_line: values.get('p_line') || '',
            apply_track_metadata: values.has('apply_track_metadata'),
            bulk_overwrite_existing: values.has('bulk_overwrite_existing'),
          });
          if (values.has('apply_track_metadata')) {
            Object.assign(payload, {
              bulk_composers: values.get('bulk_composers') || '',
              bulk_lyricists: values.get('bulk_lyricists') || '',
              bulk_featuring_artists: values.get('bulk_featuring_artists') || '',
              bulk_preview_start_sec: Math.max(0, Number(values.get('bulk_preview_start_sec') || 0)),
              bulk_explicit_content: values.has('bulk_explicit_content'),
              bulk_is_instrumental: values.has('bulk_is_instrumental'),
              bulk_ai_used: values.has('bulk_ai_used'),
            });
          }
        }
        if (selected.type === 'tracks' || (selected.type === 'albums' && values.has('apply_access'))) {
          const days = Number(values.get('early_days') || 0);
          if (!Number.isInteger(days) || days < 0 || days > 366) { dialogStatus.textContent = 'Bitte 0 bis 366 ganze Tage eingeben.'; submit.disabled = false; return; }
          Object.assign(payload, {is_technical: values.has('is_technical'), technical_vip_only: values.has('technical_vip_only'), access_level: values.get('access_level'), early_days: days, early_group: values.get('early_group')});
        }
        url = `${base}/${selected.type}/${selected.item.id}`;
      } else if (selected.type === 'create_podcast') {
        payload = {
          channel_id: catalogue.channel_id,
          title: values.get('title'),
          description: values.get('description'),
          visibility: values.get('visibility') || 'public',
        };
        url = `${base}/podcasts`;
      } else if (selected.type === 'create_playlist') {
        payload = {
          channel_id: catalogue.channel_id,
          title: values.get('title'),
          description: values.get('description'),
          show_on_home: values.has('show_on_home'),
        };
        url = `${base}/playlists`;
      } else if (selected.type === 'podcasts') {
        payload = {
          channel_id: catalogue.channel_id,
          title: values.get('title'),
          description: values.get('description'),
          visibility: values.get('visibility') || 'private',
        };
        url = `${base}/podcasts/${selected.item.id}`;
      } else if (selected.type === 'playlists') {
        payload = {
          channel_id: catalogue.channel_id,
          title: values.get('title'),
          description: values.get('description'),
          show_on_home: values.has('show_on_home'),
        };
        url = `${base}/playlists/${selected.item.id}`;
      } else {
        payload = {
          channel_id: catalogue.channel_id,
          title: values.get('title'),
          description: values.get('description'),
          visibility: values.get('visibility') || 'private',
        };
        url = `${base}/${selected.item.id}`;
      }
      try {
        await api(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
        const covInp = form.querySelector('input[name="album_cover"]');
        const covFile = covInp && covInp.files && covInp.files[0];
        if (kind === 'music' && selected.type === 'albums' && covFile) {
          const cFd = new FormData();
          cFd.append('cover', covFile);
          const cResp = await fetch(`${base}/albums/${selected.item.id}/cover`, {
            method: 'POST',
            body: cFd,
            credentials: 'same-origin',
          });
          if (!cResp.ok) {
            const cErr = await cResp.json().catch(() => ({}));
            throw new Error(cErr.detail || 'Album-Cover konnte nicht hochgeladen werden.');
          }
        }
        dialog.close();
        await load();
      } catch (error) {
        dialogStatus.textContent = error.message || 'Speichern fehlgeschlagen.';
        submit.disabled = false;
      }
    });
    load();
  }
})();
