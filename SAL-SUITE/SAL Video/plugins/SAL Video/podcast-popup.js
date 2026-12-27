(() => {
  const dialog = document.querySelector('#podcast-create-dialog');
  if (!dialog) return;
  const status = dialog.querySelector('[data-podcast-status]');
  const content = dialog.querySelector('[data-podcast-content]');
  document.addEventListener('click', async event => {
    const link = event.target.closest('[data-podcast-create]');
    if (!link) return;
    event.preventDefault(); content.replaceChildren(); status.textContent = 'Formular wird geladen ...';
    if (!dialog.open) dialog.showModal();
    try {
      const response = await fetch(link.href, {credentials: 'same-origin'});
      if (!response.ok) throw new Error('Das Formular konnte nicht geladen werden.');
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const form = doc.querySelector('form[action$="/studio/podcasts"]');
      if (!form) throw new Error('Das Formular ist nicht verfuegbar. Bitte Kanal und Anmeldung pruefen.');
      content.append(form); status.textContent = '';
    } catch (error) { status.textContent = error.message; }
  });
  dialog.querySelector('[data-podcast-close]').addEventListener('click', () => dialog.close());
  async function check(response) {
    if (!response.ok) {
      let detail = ''; try { detail = (await response.json()).detail || ''; } catch (_) {}
      throw new Error(detail || 'Aktion fehlgeschlagen (HTTP ' + response.status + ').');
    }
    return response;
  }
  let dragged = null;
  document.addEventListener('dragstart', event => { const item = event.target.closest('[data-order-item]'); if (item) dragged = item; });
  document.addEventListener('dragover', event => { const item = event.target.closest('[data-order-item]'); if (dragged && item && item.parentElement === dragged.parentElement) { event.preventDefault(); const after = event.clientY > item.getBoundingClientRect().top + item.offsetHeight / 2; item.parentElement.insertBefore(dragged, after ? item.nextSibling : item); } });
  document.addEventListener('dragend', () => { dragged = null; });
  document.addEventListener('change', event => {
    if (!event.target.matches('[data-order-sort]')) return;
    const list = event.target.closest('form').querySelector('[data-order-list]');
    const items = [...list.querySelectorAll('[data-order-item]')];
    const mode = event.target.value;
    if (mode === 'az' || mode === 'za') items.sort((a,b) => a.dataset.title.localeCompare(b.dataset.title, 'de') * (mode === 'az' ? 1 : -1));
    else if (mode === 'date') items.sort((a,b) => b.dataset.date.localeCompare(a.dataset.date));
    else if (mode === 'added') items.reverse();
    items.forEach(item => list.append(item));
  });
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('form:has([data-podcast-files])')) return;
    event.preventDefault();
    const button = form.querySelector('button[type=submit],button:not([type])');
    if (button.disabled) return;
    const progress = form.querySelector('[data-podcast-progress]');
    const files = [...form.querySelector('[data-podcast-files]').files];
    const playlist = form.querySelector('[data-podcast-youtube]').value.trim();
    let target = '';
    button.disabled = true;
    try {
      progress.textContent = 'Podcast wird gespeichert ...';
      const response = await check(await fetch(form.action, {method:'POST', body:new FormData(form), credentials:'same-origin'}));
      target = response.url;
      const match = new URL(target).pathname.match(/\/studio\/podcasts\/(\d+)$/);
      if (!match) throw new Error('Podcast wurde gespeichert, aber die Podcast-ID fehlt.');
      const id = match[1];
      const cover = form.querySelector('[data-podcast-cover]').files[0];
      if (cover) { const image = new FormData(); image.set('image', cover); await check(await fetch('/SALVideos/api/podcasts/' + id + '/cover', {method:'POST', body:image, credentials:'same-origin'})); }
      form.action = target;
      for (let i = 0; i < files.length; i++) {
        const file = files[i], ext = file.name.split('.').pop().toLowerCase();
        if (!['mp4','webm'].includes(ext) || file.size > 2 * 1024 ** 3) throw new Error('Bitte MP4- oder WebM-Dateien bis 2 GiB auswaehlen.');
        progress.textContent = `Folge ${i + 1} von ${files.length} wird hochgeladen ...`;
        const result = await (await check(await fetch('/SALVideos/api/videos/upload?ext=' + ext, {method:'POST', body:file, credentials:'same-origin'}))).json();
        const details = new FormData(); details.set('title', file.name.replace(/\.[^.]+$/, '').slice(0,100) || 'Folge'); details.set('description', ''); details.set('visibility', 'private');
        await check(await fetch('/SALVideos/api/videos/' + result.id + '/details', {method:'POST', body:details, credentials:'same-origin'}));
        const assignment = new FormData(); assignment.set('video_id', result.id);
        await check(await fetch('/SALVideos/api/podcasts/' + id + '/episodes', {method:'POST', body:assignment, credentials:'same-origin'}));
      }
      if (playlist) {
        const data = new FormData(); data.set('kind','playlist'); data.set('url',playlist); data.set('podcast_id',id); data.set('import_playlist_info', String(form.querySelector('[data-podcast-youtube-info]').checked));
        const job = await (await check(await fetch('/SALVideos/api/youtube-import', {method:'POST', body:data, credentials:'same-origin'}))).json();
        while (true) {
          const state = await (await check(await fetch('/SALVideos/api/youtube-import/' + job.id, {credentials:'same-origin'}))).json();
          progress.textContent = `${state.message} Importiert: ${state.imported}, vorhanden: ${state.skipped}, fehlgeschlagen: ${state.failed}.`;
          if (state.status === 'failed') throw new Error(state.message);
          if (state.status === 'completed') {
            if (state.failed) throw new Error(progress.textContent + ' Bitte Ergebnis pruefen.');
            break;
          }
          await new Promise(resolve => setTimeout(resolve,2000));
        }
      }
      location.assign(target);
    } catch (error) {
      progress.textContent = error.message;
      if (target) {
        const link = document.createElement('a'); link.href = target; link.textContent = ' Gespeicherten Podcast oeffnen'; progress.append(link);
      }
      button.disabled = Boolean(target);
    }
  });
})();
