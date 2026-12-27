(() => {
  const dialog = document.querySelector('#review-dialog');
  const audio = document.querySelector('#review-audio');
  const form = document.querySelector('#review-form');
  const status = document.querySelector('#review-status');
  let row;
  document.querySelectorAll('[data-review-open]').forEach(button => button.addEventListener('click', () => {
    row = button.closest('[data-review-row]');
    document.querySelector('#review-title').textContent = button.dataset.title;
    document.querySelector('#review-artist').textContent = button.dataset.artist;
    audio.src = button.dataset.preview;
    form.action = button.dataset.action;
    form.reason.value = '';
    status.textContent = '';
    dialog.showModal();
  }));
  document.querySelector('#review-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { audio.pause(); audio.removeAttribute('src'); audio.load(); });
  window.addEventListener('music:before-navigate', () => {
    if (dialog.open) dialog.close();
  }, { once: true });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const decision = event.submitter && event.submitter.value;
    if (decision === 'reject' && !form.reason.value.trim()) { status.textContent = 'Bitte einen Ablehnungsgrund angeben.'; return; }
    const data = new FormData(form); data.set('action', decision);
    form.querySelectorAll('button').forEach(button => button.disabled = true);
    try {
      const response = await fetch(form.action, {method:'POST', body:data, headers:{'X-Requested-With':'XMLHttpRequest'}});
      if (!response.ok || response.redirected || !(await response.json()).ok) throw new Error('Die Entscheidung konnte nicht gespeichert werden (HTTP ' + response.status + ').');
      row.remove(); dialog.close();
      if (!document.querySelector('[data-review-row]')) document.querySelector('#moderation-list').textContent = 'Keine offenen Uploads.';
    } catch (error) { status.textContent = error.message; }
    finally { form.querySelectorAll('button').forEach(button => button.disabled = false); }
  });
})();
