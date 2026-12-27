(() => {
  const form = document.getElementById('video-bulk-form');
  if (!form) return;
  const boxes = Array.from(document.querySelectorAll('input[form="video-bulk-form"][name="video_ids"]'));
  const selectPage = document.querySelector('[data-select-page]');
  const count = form.querySelector('[data-bulk-count]');
  const action = form.querySelector('[name="action"]');
  const playlist = form.querySelector('[name="playlist_id"]');
  const podcast = form.querySelector('[name="podcast_id"]');
  const quick = form.querySelector('[data-bulk-quick]');
  const update = () => {
    const selected = boxes.filter(box => box.checked).length;
    if (quick) quick.hidden = selected === 0;
    if (count) count.textContent = `${selected} Videos ausgewählt`;
    if (selectPage) {
      selectPage.checked = boxes.length > 0 && selected === boxes.length;
      selectPage.indeterminate = selected > 0 && selected < boxes.length;
    }
  };
  selectPage?.addEventListener('change', () => {
    boxes.forEach(box => { box.checked = selectPage.checked; });
    update();
  });
  boxes.forEach(box => box.addEventListener('change', update));
  quick?.querySelectorAll('[data-bulk-action]').forEach(button => button.addEventListener('click', () => {
    action.value = button.dataset.bulkAction;
    form.requestSubmit();
  }));
  form.addEventListener('submit', event => {
    const selected = boxes.filter(box => box.checked).length;
    if (!selected) {
      event.preventDefault();
      alert('Bitte mindestens ein Video auswählen.');
    } else if (action.value === 'playlist' && (!playlist.value || playlist.value === '0')) {
      event.preventDefault();
      alert('Bitte eine Playlist auswählen.');
      playlist.focus();
    } else if (action.value === 'podcast' && (!podcast || !podcast.value || podcast.value === '0')) {
      event.preventDefault();
      alert('Bitte einen Podcast auswählen.');
      podcast?.focus();
    } else if (action.value === 'delete' && !confirm(`${selected} ausgewählte Videos wirklich löschen?`)) {
      event.preventDefault();
    }
  });
  document.querySelectorAll('[data-youtube-upload]').forEach(button => button.addEventListener('click', async () => {
    const id = button.dataset.youtubeUpload;
    const status = document.querySelector(`[data-youtube-status="${id}"]`);
    if (!confirm('Dieses Video mit Titel, Beschreibung und Schlagwoertern privat zu YouTube hochladen?')) return;
    button.disabled = true;
    status.textContent = 'Upload wird gestartet ...';
    try {
      const response = await fetch('/SALVideos/youtube/videos/' + encodeURIComponent(id) + '/upload', {method:'POST', credentials:'same-origin'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Upload konnte nicht gestartet werden.');
      const poll = async () => {
        try {
          const result = await fetch('/SALVideos/youtube/uploads/' + encodeURIComponent(data.id), {credentials:'same-origin'});
          const info = await result.json();
          if (!result.ok) throw new Error(info.detail || 'Status nicht verfuegbar.');
          status.textContent = info.message;
          if (info.status === 'running' || info.status === 'queued') setTimeout(poll, 3000);
          else if (info.status === 'failed') button.disabled = false;
          else if (info.status === 'completed') {
            const link = document.createElement('a'); link.href = 'https://www.youtube.com/watch?v=' + encodeURIComponent(info.youtube_id); link.target = '_blank'; link.rel = 'noopener noreferrer'; link.textContent = ' Auf YouTube ansehen'; status.append(link);
          }
        } catch (error) { status.textContent = error.message + ' Bitte YouTube Studio pruefen.'; }
      };
      poll();
    } catch (error) { status.textContent = error.message; button.disabled = false; }
  }));
  update();
})();

