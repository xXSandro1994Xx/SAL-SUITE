(() => {
  document.addEventListener('click', event => {
    const dialog = document.querySelector('#library-create-dialog');
    if (event.target.closest('[data-library-create]') && dialog) {
      dialog.showModal(); dialog.querySelector('input[name=name]').focus();
    }
    if (event.target.closest('[data-library-close]')) dialog?.close();
  });
  document.addEventListener('change', event => {
    if (event.target.matches('[data-library-sort]')) event.target.form.requestSubmit();
  });
  document.addEventListener('music:playlists-changed', async () => {
    try {
      const response = await fetch('/library?view=playlists', {credentials:'same-origin', cache:'no-store'});
      if (!response.ok) return;
      const next = new DOMParser().parseFromString(await response.text(), 'text/html');
      const list = next.querySelector('[data-sidebar-playlists]');
      if (list) document.querySelector('[data-sidebar-playlists]')?.replaceChildren(...list.childNodes);
    } catch (_) { /* next navigation refreshes the list */ }
  });
})();
