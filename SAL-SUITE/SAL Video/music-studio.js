(() => {
  const panel = document.querySelector('#music-studio');
  if (!panel) return;
  const artistId = panel.dataset.artistId;
  const musicBase = panel.dataset.musicBase.replace(/\/$/, "");
  const base = `${musicBase}/artists/${artistId}`;
  const categories = panel.querySelector('[data-release-categories]');
  const status = panel.querySelector('[data-music-status]');
  const releaseDialog = panel.querySelector('#music-release-dialog');
  const trackDialog = panel.querySelector('#music-track-dialog');
  const trackList = panel.querySelector('[data-release-tracks]');
  const trackStatus = panel.querySelector('[data-track-status]');
  const forms = panel.querySelector('[data-music-forms]');
  const login = panel.querySelector('[data-music-login]');
  const linkForm = panel.querySelector('[data-music-link]');
  const uploadForm = panel.querySelector('[data-music-upload]');
  let tracks = [], videos = [], csrf = '', canEdit = false, currentTrack = null;
  const labels = {approved:'Veröffentlicht',pending:'Wartet auf Freigabe',rejected:'Abgelehnt'};
  const option = (select, value, text) => { const el = document.createElement('option'); el.value = value; el.textContent = text; select.append(el); };
  const normalized = track => ({...track, album: track.album ?? track.album_title ?? '', has_video: track.has_video ?? track.has_music_video ?? false, status: track.status || 'approved'});
  function showTrack(track) {
    currentTrack = track;
    panel.querySelector('#music-track-title').textContent = track.title;
    trackStatus.textContent = canEdit ? (labels[track.status] || track.status) : 'Bitte mit einem berechtigten SAL-Music-Konto anmelden, um Videos zuzuweisen.';
    forms.hidden = !canEdit; login.hidden = canEdit;
    if (canEdit) {
      for (const form of [linkForm, uploadForm]) { form.elements.track_id.value = track.id; form.elements.csrf_token.value = csrf; }
      uploadForm.elements.video.value = '';
      const select = linkForm.elements.video_id;
      select.replaceChildren(); option(select, '', 'Video-Verknüpfung entfernen');
      videos.forEach(video => option(select, video.id, video.title));
      if (track.video_external_id && !videos.some(video => video.id === track.video_external_id)) option(select, track.video_external_id, 'Verknüpftes Video nicht mehr öffentlich verfügbar');
      select.value = track.video_external_id || '';
    }
    trackDialog.showModal();
  }
  function showRelease(release) {
    panel.querySelector('#music-release-title').textContent = release.title;
    trackList.replaceChildren();
    release.tracks.sort((a,b) => (a.sort_order || 0) - (b.sort_order || 0) || a.id-b.id).forEach(track => {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'music-track-choice';
      const name = document.createElement('strong'); name.textContent = track.title;
      const meta = document.createElement('small'); meta.textContent = `${labels[track.status] || track.status} · ${track.has_video ? 'Musikvideo vorhanden' : 'Kein Musikvideo'}`;
      button.append(name, meta); button.addEventListener('click', () => showTrack(track)); trackList.append(button);
    });
    const first = release.tracks[0];
    if (first.status === 'approved') {
      const link = document.createElement('a'); link.className = 'button'; link.textContent = 'Release und Playlist öffnen';
      link.href = `/SALVideos/music-playlist/${encodeURIComponent(artistId)}/${release.id || 0}?track=${encodeURIComponent(first.id)}`;
      trackList.prepend(link);
    }
    releaseDialog.showModal();
  }
  function render() {
    categories.replaceChildren();
    const groups = new Map();
    const albumCounts = new Map();
    tracks.forEach(track => { if (track.album_id) albumCounts.set(String(track.album_id), (albumCounts.get(String(track.album_id)) || 0) + 1); });
    for (const track of tracks) {
      if (String(track.status || 'approved').toLowerCase() !== 'approved') continue;
      const releaseType = String(track.release_type || '').toLowerCase();
      const type = track.album_id && ['album', 'ep'].includes(releaseType) ? releaseType :
        track.album_id && albumCounts.get(String(track.album_id)) > 1 ? 'album' : 'single';
      const key = track.album_id ? `release:${track.album_id}` : `single:${track.id}`;
      if (!groups.has(key)) groups.set(key, {type, id: track.album_id || 0, title: track.album_id ? (track.album || track.title) : track.title, tracks: []});
      groups.get(key).tracks.push(track);
    }
    for (const [type,label] of [['album','Alben'],['ep','EPs'],['single','Singles']]) {
      const releases = [...groups.values()].filter(item => item.type === type);

      const section = document.createElement('section'); const h = document.createElement('h3'); h.textContent = label;
      const grid = document.createElement('div'); grid.className = 'music-release-grid';
      releases.forEach(release => {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'music-release-tile';
        const image = document.createElement('img'); image.alt = ''; image.loading = 'lazy';
        const cover = release.tracks.find(track => track.has_cover || track.cover_filename) || release.tracks[0];
        image.src = `${musicBase}/tracks/${encodeURIComponent(cover.id)}/cover`;
        image.addEventListener('error', () => { image.hidden = true; });
        const title = document.createElement('strong'); title.textContent = release.title;
        const count = document.createElement('small'); count.textContent = `${release.tracks.length} ${release.tracks.length === 1 ? 'Titel' : 'Titel'}`;
        button.append(image, title, count); button.addEventListener('click', () => showRelease(release)); grid.append(button);
      });
      if (!releases.length) { const empty = document.createElement('p'); empty.textContent = 'Noch keine Veröffentlichungen.'; section.append(h, empty); } else { section.append(h, grid); } categories.append(section);
    }
    if (!groups.size) categories.textContent = 'Noch keine Titel vorhanden.';
  }
  panel.querySelector('[data-release-close]').addEventListener('click', () => releaseDialog.close());
  panel.querySelector('[data-track-close]').addEventListener('click', () => trackDialog.close());
  try { tracks = JSON.parse(panel.querySelector('#music-public-data').textContent).map(normalized); } catch (_) { tracks = []; }
  render();
  fetch(`${base}/video-studio`, {credentials:'include'}).then(async response => {
    if (!response.ok) {
      let detail = ''; try { detail = (await response.json()).detail || ''; } catch (_) {}
      status.textContent = response.status === 401 ? 'Bitte bei SAL Music anmelden, um Titel zu bearbeiten.' : `Music-Verwaltung nicht verfügbar: ${detail || 'HTTP ' + response.status}. Öffentliche Releases bleiben sichtbar.`;
      return;
    }
    const data = await response.json();
    if (!Array.isArray(data.tracks) || !Array.isArray(data.videos)) throw new Error('Ungültige Music-Studio-Daten');
    // Older Music Studio responses can omit release fields that are present
    // in the public catalogue; keep them when enriching editing information.
    const publicById = new Map(tracks.map(track => [String(track.id), track]));
    tracks = data.tracks.map(track => {
      const existing = publicById.get(String(track.id)) || {};
      const merged = {...existing, ...track};
      for (const key of ['album_id', 'album', 'album_title', 'release_type', 'sort_order']) {
        if (track[key] == null || track[key] === '') merged[key] = existing[key] ?? track[key];
      }
      return normalized(merged);
    });
    videos = data.videos; csrf = data.csrf_token; canEdit = true;
    status.textContent = videos.length ? '' : 'Kein öffentliches Kanalvideo vorhanden; ein Musikvideo kann hochgeladen werden.';
    render();
  }).catch(() => { status.textContent = 'SAL Music ist nicht erreichbar. Öffentliche Releases bleiben sichtbar.'; });
  linkForm.addEventListener('submit', async event => {
    event.preventDefault(); const button = linkForm.querySelector('button'); button.disabled = true; trackStatus.textContent = 'Verknüpfung wird gespeichert …';
    try {
      const response = await fetch(`${base}/videos/link`, {method:'POST', body:new FormData(linkForm), credentials:'include'});
      if (!response.ok) { let detail = ''; try { detail = (await response.json()).detail || ''; } catch (_) {} throw new Error(detail || `HTTP ${response.status}`); }
      currentTrack.video_external_id = linkForm.elements.video_id.value;
      currentTrack.has_video = Boolean(currentTrack.video_external_id);
      trackStatus.textContent = 'Verknüpfung gespeichert. Falls eine Freigabe erforderlich ist, wird der Titel erneut geprüft.';
    } catch (error) { trackStatus.textContent = `Speichern fehlgeschlagen: ${error.message}`; }
    finally { button.disabled = false; }
  });
  uploadForm.addEventListener('submit', event => {
    event.preventDefault(); const file = uploadForm.elements.video.files[0];
    if (!file || file.size > 24 * 1024 ** 3) { trackStatus.textContent = 'Bitte ein Video mit höchstens 24 GiB auswählen.'; return; }
    const button = uploadForm.querySelector('button'), progress = uploadForm.querySelector('progress'), xhr = new XMLHttpRequest();
    xhr.open('POST', `${base}/videos`); xhr.withCredentials = true; xhr.setRequestHeader('X-Requested-With','XMLHttpRequest'); button.disabled = true; progress.hidden = false;
    xhr.upload.onprogress = e => { if (e.lengthComputable) { progress.value = Math.floor(e.loaded / e.total * 100); trackStatus.textContent = `Upload: ${progress.value}%`; } };
    xhr.onload = () => { if (xhr.status >= 200 && xhr.status < 300) location.reload(); else { let detail = `HTTP ${xhr.status}`; try { detail = JSON.parse(xhr.responseText).detail || detail; } catch (_) {} trackStatus.textContent = `Upload fehlgeschlagen: ${detail}`; button.disabled = false; } };
    xhr.onerror = () => { trackStatus.textContent = 'Verbindung unterbrochen. Bitte vor einem erneuten Upload den Titel in SAL Music prüfen.'; button.disabled = false; };
    xhr.send(new FormData(uploadForm));
  });
})();
