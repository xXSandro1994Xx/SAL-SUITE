(() => {
  if (window.__salTimeShareLoaded) return;
  window.__salTimeShareLoaded = true;

  const video = document.getElementById('main-player')
    || document.querySelector('.watch-player video:not(#ad-player)');
  const voteGroup = document.getElementById('watch-vote-group');
  if (!video || !voteGroup) return;

  function parseTimestamp(raw) {
    if (!raw) return 0;
    const s = String(raw).trim().toLowerCase();
    if (/^\d+$/.test(s)) return Math.max(0, parseInt(s, 10));
    const m = s.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$/);
    if (!m || (!m[1] && !m[2] && !m[3])) return 0;
    return Math.max(0, parseInt(m[1] || '0', 10) * 3600 + parseInt(m[2] || '0', 10) * 60 + parseInt(m[3] || '0', 10));
  }

  function formatParam(totalSec) {
    const t = Math.max(0, Math.floor(totalSec));
    const m = Math.floor(t / 60);
    const s = t % 60;
    if (m > 0 && s > 0) return `${m}m${s}s`;
    if (m > 0) return `${m}m`;
    return `${s}s`;
  }

  function formatClock(totalSec) {
    const t = Math.max(0, Math.floor(totalSec));
    const m = Math.floor(t / 60);
    const s = t % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  // 1. Beim Öffnen eines Zeitstempel-Links (?t=... oder #t=...) automatisch an die Stelle springen
  function applyInitialSeek() {
    const u = new URL(location.href);
    let rawT = u.searchParams.get('t') || u.searchParams.get('start') || '';
    if (!rawT && location.hash) {
      const hm = location.hash.match(/t=([0-9hms]+)/i);
      if (hm) rawT = hm[1];
    }
    const target = parseTimestamp(rawT);
    if (!target) return;

    let done = false;
    const seekNow = () => {
      if (done) return;
      if (Number.isFinite(video.duration) && video.duration > 0) {
        video.currentTime = Math.min(target, Math.max(0, video.duration - 0.5));
        done = true;
      } else if (video.readyState >= 1) {
        video.currentTime = target;
        done = true;
      }
    };
    if (video.readyState >= 1) seekNow();
    else {
      video.addEventListener('loadedmetadata', seekNow, { once: true });
      video.addEventListener('canplay', seekNow, { once: true });
    }
    video.addEventListener('play', () => { if (!done) seekNow(); }, { once: true });
  }

  // 2. UI unter dem Video einhängen
  let autoSync = true;
  let lastSecond = -1;

  const triggerBtn = document.createElement('button');
  triggerBtn.type = 'button';
  triggerBtn.className = 'sal-ts-trigger';
  triggerBtn.innerHTML = `<span>⏱</span><span>Ab <span data-ts-btn-clock>0:00</span> teilen</span>`;
  voteGroup.appendChild(triggerBtn);

  const box = document.createElement('section');
  box.className = 'sal-ts-box';
  box.hidden = true;
  box.setAttribute('aria-label', 'Video ab Zeitpunkt teilen');
  box.innerHTML = `
    <div class="sal-ts-head">
      <div class="sal-ts-title">
        <span>⏱ Video ab Zeitpunkt teilen</span>
        <span class="sal-ts-mode-pill" data-ts-pill>● Live-Zeit aktiv</span>
      </div>
      <button type="button" class="sal-ts-sync-btn" data-ts-close>✕ Schließen</button>
    </div>
    <div class="sal-ts-controls">
      <label class="sal-ts-field">
        Minuten
        <input type="number" min="0" max="999" value="0" data-ts-min>
      </label>
      <label class="sal-ts-field">
        Sekunden
        <input type="number" min="0" max="59" value="0" data-ts-sec>
      </label>
      <button type="button" class="sal-ts-sync-btn is-live" data-ts-live-btn title="Zeitpunkt automatisch mit dem Video mitlaufen lassen">
        🔄 Mit Video synchronisieren
      </button>
    </div>
    <div class="sal-ts-link-row">
      <input type="text" readonly class="sal-ts-link-input" data-ts-link aria-label="Teilen-Link mit Zeitpunkt">
      <button type="button" class="sal-ts-copy-btn" data-ts-copy>📋 Link kopieren</button>
      ${navigator.share ? '<button type="button" class="sal-ts-sync-btn" data-ts-native>📤 Teilen</button>' : ''}
    </div>
    <p class="sal-ts-status" data-ts-status role="status" aria-live="polite"></p>
  `;

  const watchActions = document.querySelector('.watch-actions');
  if (watchActions && watchActions.parentNode) {
    watchActions.parentNode.insertBefore(box, watchActions.nextSibling);
  } else {
    voteGroup.parentNode.appendChild(box);
  }

  const btnClockEl = triggerBtn.querySelector('[data-ts-btn-clock]');
  const pillEl = box.querySelector('[data-ts-pill]');
  const minInput = box.querySelector('[data-ts-min]');
  const secInput = box.querySelector('[data-ts-sec]');
  const liveBtn = box.querySelector('[data-ts-live-btn]');
  const linkInput = box.querySelector('[data-ts-link]');
  const copyBtn = box.querySelector('[data-ts-copy]');
  const nativeBtn = box.querySelector('[data-ts-native]');
  const closeBtn = box.querySelector('[data-ts-close]');
  const statusEl = box.querySelector('[data-ts-status]');

  function currentSelectedSeconds() {
    const m = Math.max(0, parseInt(minInput.value || '0', 10) || 0);
    const s = Math.max(0, parseInt(secInput.value || '0', 10) || 0);
    return m * 60 + s;
  }

  function buildTimedUrl(totalSec) {
    const u = new URL(location.href);
    u.searchParams.delete('t');
    u.searchParams.delete('start');
    if (totalSec > 0) {
      u.searchParams.set('t', formatParam(totalSec));
    }
    return u.href;
  }

  function updateLinkOutput() {
    const sec = currentSelectedSeconds();
    linkInput.value = buildTimedUrl(sec);
    btnClockEl.textContent = formatClock(sec);
  }

  function setAutoSync(enabled) {
    autoSync = Boolean(enabled);
    pillEl.textContent = autoSync ? '● Live-Zeit aktiv' : '✎ Manuell angepasst';
    pillEl.classList.toggle('is-manual', !autoSync);
    liveBtn.classList.toggle('is-live', autoSync);
    if (autoSync) {
      syncFromVideo(true);
    }
  }

  function syncFromVideo(force = false) {
    if (!autoSync && !force) return;
    const cur = Math.max(0, Math.floor(video.currentTime || 0));
    if (!force && cur === lastSecond) return;
    lastSecond = cur;
    minInput.value = String(Math.floor(cur / 60));
    secInput.value = String(cur % 60);
    updateLinkOutput();
  }

  // Automatische Aktualisierung bei Wiedergabe und beim Spulen
  video.addEventListener('timeupdate', () => syncFromVideo(false));
  video.addEventListener('seeked', () => syncFromVideo(true));

  // Manuelle Anpassung von Minuten und Sekunden
  minInput.addEventListener('input', () => {
    if (Number(minInput.value) < 0) minInput.value = '0';
    setAutoSync(false);
    updateLinkOutput();
  });

  secInput.addEventListener('input', () => {
    let v = Number(secInput.value) || 0;
    if (v < 0) v = 0;
    if (v >= 60) {
      const extraM = Math.floor(v / 60);
      minInput.value = String((Number(minInput.value) || 0) + extraM);
      v = v % 60;
    }
    secInput.value = String(v);
    setAutoSync(false);
    updateLinkOutput();
  });

  liveBtn.addEventListener('click', () => {
    setAutoSync(true);
    statusEl.textContent = '✓ Zeitpunkt läuft wieder live mit dem Video mit.';
    setTimeout(() => { statusEl.textContent = ''; }, 2000);
  });

  triggerBtn.addEventListener('click', () => {
    const willOpen = box.hidden;
    box.hidden = !willOpen;
    triggerBtn.classList.toggle('is-open', willOpen);
    if (willOpen && autoSync) {
      syncFromVideo(true);
    }
  });

  closeBtn.addEventListener('click', () => {
    box.hidden = true;
    triggerBtn.classList.remove('is-open');
  });

  async function copyUrl() {
    const url = linkInput.value;
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(url);
        ok = true;
      }
    } catch (_) {}
    if (!ok) {
      linkInput.select();
      try { ok = document.execCommand('copy'); } catch (_) {}
    }
    statusEl.textContent = ok
      ? `✓ Link ab ${formatClock(currentSelectedSeconds())} kopiert!`
      : 'Bitte Link manuell kopieren.';
    setTimeout(() => { statusEl.textContent = ''; }, 2500);
  }

  copyBtn.addEventListener('click', copyUrl);

  if (nativeBtn) {
    nativeBtn.addEventListener('click', async () => {
      const title = document.getElementById('watch-title')?.textContent || document.title;
      try {
        await navigator.share({ title, url: linkInput.value });
      } catch (_) {}
    });
  }

  applyInitialSeek();
  syncFromVideo(true);
})();
