(() => {
  function tick() {
    document.querySelectorAll('[data-release-countdown]').forEach(node => {
      const target = Date.parse(node.dataset.releaseCountdown);
      if (!Number.isFinite(target)) return;
      const seconds = Math.max(0, Math.ceil((target - Date.now()) / 1000));
      const out = node.querySelector('[data-release-remaining]');
      if (!out) return;
      out.textContent = seconds ? `${Math.floor(seconds/86400)} Tage · ${Math.floor(seconds/3600)%24} Std. · ${Math.floor(seconds/60)%60} Min. · ${seconds%60} Sek.` : 'Release erreicht – Seite aktualisieren';
    });
  }
  tick(); setInterval(tick, 1000);
})();
