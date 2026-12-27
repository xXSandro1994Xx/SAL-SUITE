(() => {
  const script = document.currentScript;
  const status = document.querySelector('[data-site-offline]');
  if (!script || !status) return;
  const base = new URL('.', script.src);
  const root = document.documentElement;
  let offline = root.dataset.salOfflineSnapshot === '1';
  const nativeLibrary = document.querySelector('[data-native-offline-library]');
  if (nativeLibrary && window.SalVideoApp?.openOfflineLibrary) {
    nativeLibrary.hidden = false;
    nativeLibrary.onclick = () => window.SalVideoApp.openOfflineLibrary();
  }

  function render() {
    const nativeBar = window.SalVideoApp?.isOnline?.() === false;
    const disconnected = offline || !navigator.onLine;
    root.toggleAttribute('data-site-disconnected', disconnected && !nativeBar);
    status.hidden = !disconnected || nativeBar;
  }

  addEventListener('offline', () => { offline = true; render(); });
  addEventListener('online', () => {
    offline = false;
    render();
  });
  document.addEventListener('submit', event => {
    if (event.target.method === 'post' && (offline || !navigator.onLine)) {
      event.preventDefault();
      alert('Diese Aktion ist erst mit Internetverbindung verfügbar.');
    }
  });
  render();
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(new URL('site-offline-worker.js', base), {scope: base.pathname})
      .catch(() => {});
  }
})();
