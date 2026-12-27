(() => {
  const dialog = document.querySelector('#youtube-import-dialog');
  if (!dialog) return;
  const uploadDialog = document.querySelector('#upload-dialog');
  const form = dialog.querySelector('form');
  const status = dialog.querySelector('#youtube-import-status');
  const heading = dialog.querySelector('#youtube-import-title');
  const hint = dialog.querySelector('#youtube-import-hint');
  const link = dialog.querySelector('#youtube-import-link');
  let kind = 'video', timer = null, job = sessionStorage.getItem('sal-youtube-import') || '';
  async function poll() {
    if (!job) return;
    try {
      const response = await fetch('/SALVideos/api/youtube-import/' + encodeURIComponent(job), {credentials:'same-origin'});
      if (!response.ok) throw new Error('Status konnte nicht geladen werden.');
      const data = await response.json();
      status.textContent = `${data.message} Importiert: ${data.imported}, bereits vorhanden: ${data.skipped}, fehlgeschlagen: ${data.failed}.`;
      if (data.status === 'running' || data.status === 'queued') timer = setTimeout(poll, 2000);
      else { job = ''; sessionStorage.removeItem('sal-youtube-import'); form.querySelector('button').disabled = false; }
    } catch (error) { status.textContent = error.message; form.querySelector('button').disabled = false; }
  }
  function open(type) {
    if (uploadDialog?.open) uploadDialog.close();
    kind = type;
    heading.textContent = type === 'channel'
      ? 'YouTube-Kanal importieren'
      : (type === 'short' ? 'YouTube-Short importieren' : 'YouTube-Video importieren');
    if (hint) {
      hint.textContent = type === 'short'
        ? 'YouTube-Shorts werden lokal gespeichert und direkt als Short Video (zunächst privat) angelegt.'
        : (type === 'channel'
          ? 'Videos und Shorts des Kanals werden lokal gespeichert und automatisch in Videos bzw. Short Videos (zunächst privat) einsortiert.'
          : 'Videos werden lokal gespeichert und zunächst privat angelegt.');
    }
    if (link) {
      link.href = type === 'short' ? '/SALVideos/studio?tab=shorts' : '/SALVideos/studio?tab=videos';
      link.textContent = type === 'short' ? 'Meine Short Videos' : 'Meine Videos';
    }
    const urlInput = form.querySelector('input[name=url]');
    if (urlInput) {
      urlInput.placeholder = type === 'short'
        ? 'https://www.youtube.com/shorts/...'
        : (type === 'channel' ? 'https://www.youtube.com/@Kanalname' : 'https://www.youtube.com/watch?v=...');
    }
    if (!job) { form.reset(); status.textContent = ''; }
    form.querySelector('button').disabled = Boolean(job);
    if (!dialog.open) dialog.showModal();
    if (job && !timer) poll();
  }
  document.querySelector('#open-youtube-import')?.addEventListener('click', () => open('video'));
  document.querySelector('#open-youtube-channel-import')?.addEventListener('click', () => open('channel'));
  document.querySelector('#open-youtube-short-import')?.addEventListener('click', () => open('short'));
  dialog.querySelector('#youtube-import-close')?.addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault();
    form.querySelector('button').disabled = true;
    status.textContent = 'Import wird gestartet ...';
    try {
      const data = new FormData(form); data.set('kind', kind);
      const response = await fetch('/SALVideos/api/youtube-import', {method:'POST', body:data, credentials:'same-origin'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Import konnte nicht gestartet werden.');
      job = result.id; sessionStorage.setItem('sal-youtube-import', job); poll();
    } catch (error) { status.textContent = error.message; form.querySelector('button').disabled = false; }
  });
})();
