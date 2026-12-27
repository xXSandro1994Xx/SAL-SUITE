(() => {
  const dialog = document.querySelector('#upload-dialog');
  if (!dialog) return;
  const input = dialog.querySelector('#video-file');
  const drop = dialog.querySelector('#drop-zone');
  const details = dialog.querySelector('#video-details');
  const title = dialog.querySelector('#video-title');
  const description = dialog.querySelector('#video-description');
  const visibility = dialog.querySelector('#video-visibility');
  const tags = dialog.querySelector('#video-tags');
  const progress = dialog.querySelector('#upload-progress');
  const status = dialog.querySelector('#upload-status');
  const save = dialog.querySelector('#save-video');
  let uploadedId = null, uploading = false;
  const cloudButton = document.createElement('button');
  cloudButton.type = 'button'; cloudButton.textContent = 'Aus SAL Cloud auswählen';
  dialog.querySelector('#choose-video').after(cloudButton);
  const cloudPanel = document.createElement('div'); cloudPanel.hidden = true; cloudPanel.style.cssText = 'text-align:left;max-height:35vh;overflow:auto';
  drop.append(cloudPanel);
  let cloudIntent = '';
  async function cloudFolder(folderId = null) {
    cloudPanel.replaceChildren();
    const response = await fetch('/cloud/media-picker/items' + (folderId === null ? '' : '?folder_id=' + folderId), {credentials:'same-origin'});
    if (!response.ok) throw new Error('Bitte auch im SAL-Suite-Backend anmelden und die Cloud-Berechtigung prüfen.');
    const data = await response.json();
    const heading = document.createElement('p'); heading.textContent = 'SAL Cloud · ' + data.folder; cloudPanel.append(heading);
    if (!data.at_root) { const back = document.createElement('button'); back.type = 'button'; back.textContent = '← Zurück'; back.onclick = () => cloudFolder(data.parent_id).catch(e => status.textContent = e.message); cloudPanel.append(back); }
    for (const item of data.items) {
      if (!item.is_folder && !/\.(mp4|webm)$/i.test(item.name)) continue;
      const button = document.createElement('button'); button.type = 'button'; button.style.cssText = 'display:block;margin:5px 0'; button.textContent = (item.is_folder ? '📁 ' : '🎬 ') + item.name;
      button.onclick = () => item.is_folder ? cloudFolder(item.id).catch(e => status.textContent = e.message) : chooseCloud(item);
      cloudPanel.append(button);
    }
  }
  async function chooseCloud(item) {
    save.disabled = true; status.textContent = 'Cloud-Datei wird verknüpft …';
    try {
      const form = new FormData(); form.set('item_id', item.id); form.set('intent', cloudIntent);
      const linked = await fetch('/cloud/video-link', {method:'POST', body:form, credentials:'same-origin'});
      if (!linked.ok) throw new Error('Cloud-Datei konnte nicht verknüpft werden. Bitte Anmeldungen und Rechte prüfen.');
      const attach = new FormData(); attach.set('ticket', (await linked.json()).ticket);
      const response = await fetch('/SALVideos/api/cloud/attach', {method:'POST', body:attach, credentials:'same-origin'});
      if (!response.ok) throw new Error('Die Video-Zuordnung konnte nicht abgeschlossen werden.');
      const video = await response.json();
      drop.hidden = true; details.hidden = false; progress.hidden = true;
      title.value = item.name.replace(/\.[^.]+$/, '').slice(0, 100); dialog.querySelector('#file-label').textContent = 'SAL Cloud: ' + item.name;
      await loadDetails(video.id, false); save.disabled = false;
      status.textContent = 'Cloud-Datei verknüpft. Bei öffentlicher Sichtbarkeit wird das Video öffentlich abspielbar.';
    } catch (error) { status.textContent = error.message; }
  }
  cloudButton.addEventListener('click', async () => {
    try {
      const response = await fetch('/SALVideos/api/cloud/intent', {method:'POST', credentials:'same-origin'});
      if (!response.ok) throw new Error('Bitte mit dem SAL-Suite-Konto bei SAL Videos anmelden.');
      cloudIntent = (await response.json()).intent; cloudPanel.hidden = false; await cloudFolder(); status.textContent = '';
    } catch (error) { status.textContent = error.message; }
  });
  let selectedThumbnail = '';
  const thumbnailOptions = dialog.querySelector('#thumbnail-options');
  const manualInput = dialog.querySelector('#thumbnail-file');
  async function loadDetails(id, fill) {
    const response = await fetch('/SALVideos/api/videos/' + id + '/edit');
    if (!response.ok) throw new Error('Videodetails konnten nicht geladen werden.');
    const data = await response.json();
    uploadedId = id; selectedThumbnail = data.thumbnail || '';
    if (fill) { try { tags.value = JSON.parse(data.tags || '[]').join(', '); } catch (_) { tags.value = ''; } shortUpload = !!data.is_short; title.value = data.title; description.value = data.description; visibility.value = data.visibility; }
    thumbnailOptions.replaceChildren();
    for (const name of data.candidates) {
      const label = document.createElement('label'); label.style.cssText = 'display:inline-block;margin:4px';
      const radio = document.createElement('input'); radio.type = 'radio'; radio.name = 'thumb'; radio.value = name; radio.checked = name === selectedThumbnail; radio.style.width = 'auto';
      radio.addEventListener('change', () => { selectedThumbnail = name; });
      const image = document.createElement('img'); image.width = 140; image.alt = 'Vorschaubild'; image.src = '/SALVideos/api/videos/' + id + '/thumbnail?candidate=' + encodeURIComponent(name);
      label.append(radio, image); thumbnailOptions.append(label);
    }
    if (!data.candidates.length) thumbnailOptions.textContent = 'Kein automatisches Vorschaubild verfügbar. Du kannst ein Bild hochladen.';
  }
  document.addEventListener('click', async ev => {
    const button = ev.target && ev.target.closest ? ev.target.closest('.edit-video') : null;
    if (!button) return;
    dialog.showModal(); drop.hidden = true; details.hidden = false; progress.hidden = true; save.disabled = true; status.textContent = 'Details werden geladen …';
    try { await loadDetails(button.dataset.id, true); save.disabled = false; status.textContent = ''; } catch (error) { status.textContent = error.message; }
  });
  dialog.querySelector('#generate-thumbnails').addEventListener('click', async () => {
    if (!uploadedId) { status.textContent = 'Bitte zuerst ein Video auswählen.'; return; }
    status.textContent = 'Vorschaubilder werden erzeugt …';
    try {
      const response = await fetch('/SALVideos/api/videos/' + uploadedId + '/generate-thumbnails', {method:'POST'});
      if (!response.ok) throw new Error('Vorschaubilder konnten nicht erzeugt werden.');
      await loadDetails(uploadedId, false);
      status.textContent = 'Automatische Vorschaubilder wurden aktualisiert.';
    } catch (error) { status.textContent = error.message; }
  });
  async function uploadManualThumbnails() {
    const files = Array.from(manualInput.files || []);
    if (files.length > 8) throw new Error('Bitte höchstens acht Bilder gleichzeitig auswählen.');
    for (const file of files) {
      const image = new FormData(); image.set('image', file);
      const result = await fetch('/SALVideos/api/videos/' + uploadedId + '/thumbnail', {method:'POST', body:image});
      if (!result.ok) throw new Error('Ein Vorschaubild konnte nicht gespeichert werden.');
      selectedThumbnail = (await result.json()).thumbnail;
    }
    manualInput.value = '';
    if (files.length) await loadDetails(uploadedId, false);
  }
  manualInput.addEventListener('change', async () => {
    if (!uploadedId) { status.textContent = 'Die Bilder werden nach Abschluss des Video-Uploads gespeichert.'; return; }
    save.disabled = true;
    try { await uploadManualThumbnails(); status.textContent = 'Bilder gespeichert. Wähle ein Vorschaubild aus.'; }
    catch (error) { status.textContent = error.message; }
    finally { save.disabled = false; }
  });
  let shortUpload = false;
  function openUpload(isShort = false) {
    shortUpload = isShort === true;
    cloudButton.hidden = shortUpload;
    dialog.querySelectorAll('[data-upload-video-only]').forEach(el => { el.hidden = shortUpload; });
    dialog.querySelectorAll('[data-upload-short-only]').forEach(el => { el.hidden = !shortUpload; });
    dialog.querySelector('.dialog-head strong').textContent = shortUpload ? 'Short Video hochladen (max. 180 Sekunden)' : 'Videodetails';
    uploadedId = null; selectedThumbnail = ''; input.value = ''; manualInput.value = '';
    title.value = ''; description.value = ''; tags.value = ''; visibility.value = 'private';
    thumbnailOptions.replaceChildren(); dialog.querySelector('#file-label').textContent = '';
    cloudPanel.hidden = true; cloudIntent = ''; drop.hidden = false; details.hidden = true;
    progress.hidden = true; save.disabled = true; status.textContent = '';
    dialog.showModal();
  }
  document.querySelector('#open-upload').addEventListener('click', () => openUpload(false));
  document.querySelector('#open-short-upload')?.addEventListener('click', () => openUpload(true));
  document.querySelector('#studio-open-upload')?.addEventListener('click', () => openUpload(false));
  function cancelUpload() {
    if (uploading && !confirm('Der Upload läuft noch. Möchtest du ihn abbrechen?')) return;
    if (uploading && xhr) xhr.abort();
    dialog.close();
  }
  dialog.querySelector('#close-upload').addEventListener('click', cancelUpload);
  dialog.addEventListener('cancel', (event) => { event.preventDefault(); cancelUpload(); });
  dialog.querySelector('#choose-video').addEventListener('click', () => input.click());
  drop.addEventListener('dragover', event => { event.preventDefault(); });
  drop.addEventListener('drop', event => { event.preventDefault(); if (event.dataTransfer.files.length) start(event.dataTransfer.files[0]); });
  input.addEventListener('change', () => { if (input.files.length) start(input.files[0]); });
  let xhr;
  function uploadError(request) {
    let detail = '';
    try {
      const data = JSON.parse(request.responseText);
      if (typeof data.detail === 'string') detail = data.detail;
    } catch (error) {
      // Reverse proxies may return HTML rather than the application's JSON error.
    }
    if (detail) return `Upload fehlgeschlagen (HTTP ${request.status}): ${detail}`;
    if (request.status === 413) return 'Upload fehlgeschlagen (HTTP 413): Das Video überschreitet das Größenlimit des Servers.';
    if (request.status >= 500) return `Serverfehler beim Upload (HTTP ${request.status}). Bitte vor einem erneuten Versuch unter „Videos“ prüfen, ob das Video bereits gespeichert wurde.`;
    return `Upload fehlgeschlagen (HTTP ${request.status}). Bitte Anmeldung, Kanal und Serverprotokoll prüfen.`;
  }
  function start(file) {
    const ext = file.name.split('.').pop().toLowerCase();
    if (!['mp4', 'webm'].includes(ext) || file.size > 2 * 1024 ** 3) { status.textContent = 'Bitte eine MP4- oder WebM-Datei mit höchstens 2 GiB auswählen.'; return; }
    uploadedId = null; save.disabled = true; uploading = true;
    drop.hidden = true; details.hidden = false; progress.hidden = false; progress.value = 0;
    title.value = file.name.replace(/\.[^.]+$/, '').slice(0, 100);
    dialog.querySelector('#file-label').textContent = file.name;
    status.textContent = 'Video wird hochgeladen …';
    xhr = new XMLHttpRequest();
    xhr.open('POST', '/SALVideos/api/videos/upload?ext=' + encodeURIComponent(ext) + '&short=' + (shortUpload ? '1' : '0'));
    xhr.upload.onprogress = e => { if (e.lengthComputable) { progress.value = e.loaded / e.total * 100; status.textContent = 'Wird hochgeladen: ' + Math.round(progress.value) + ' %'; } };
    xhr.onload = async () => {
      uploading = false;
      if (xhr.status < 200 || xhr.status >= 300) { status.textContent = uploadError(xhr); return; }
      try {
        const result = JSON.parse(xhr.responseText);
        if (typeof result.id !== 'string') throw new Error('Video-ID fehlt.');
        await loadDetails(result.id, false);
        save.disabled = false;
        status.textContent = result.warning || 'Upload abgeschlossen. Bitte die Details speichern.';
      } catch (error) {
        console.error('Gespeichertes Video konnte nicht geöffnet werden.', error);
        status.textContent = 'Der Upload wurde angenommen, aber die Videodetails konnten nicht geladen werden. Bitte unter „Videos“ nachsehen, bevor du erneut hochlädst.';
      }
    };
    xhr.onerror = () => { uploading = false; status.textContent = 'Verbindung unterbrochen. Bitte vor einem erneuten Versuch unter „Videos“ prüfen, ob das Video bereits gespeichert wurde.'; };
    xhr.onabort = () => { uploading = false; status.textContent = 'Upload abgebrochen.'; };
    xhr.send(file);
  }
  save.addEventListener('click', async () => {
    if (!uploadedId || !title.value.trim()) { status.textContent = 'Bitte einen Titel eingeben.'; return; }
    save.disabled = true;
    try {
      if (manualInput.files.length) await uploadManualThumbnails();
      const form = new FormData(); form.set('title', title.value); form.set('description', description.value); form.set('tags', tags.value); form.set('visibility', visibility.value); form.set('thumbnail', selectedThumbnail);
      const karaokeChk = dialog.querySelector('#video-karaoke-prepare');
      if (karaokeChk && karaokeChk.checked) form.set('karaoke_prepare', '1');
      const response = await fetch('/SALVideos/api/videos/' + uploadedId + '/details', {method:'POST', body:form});
      if (!response.ok) {
        let detail = '';
        try { const data = await response.json(); if (typeof data.detail === 'string') detail = data.detail; } catch (_) {}
        throw new Error(detail || `Speichern fehlgeschlagen (HTTP ${response.status}).`);
      }
      location.href = '/SALVideos/studio?tab=' + (shortUpload ? 'shorts' : 'videos');
    } catch (error) { status.textContent = error.message; save.disabled = false; }
  });
})();
