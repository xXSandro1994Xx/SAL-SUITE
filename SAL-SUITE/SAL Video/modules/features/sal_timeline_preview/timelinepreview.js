(() => {
  if (window.__salTimelinePreviewLoaded) return;
  window.__salTimelinePreviewLoaded = true;

  function formatClock(totalSec) {
    const t = Math.max(0, Math.floor(Number(totalSec) || 0));
    const h = Math.floor(t / 3600);
    const m = Math.floor((t % 3600) / 60);
    const s = t % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function attachToPlayer(mainVideo) {
    if (!mainVideo || mainVideo.dataset.salTpAttached === '1') return;
    const playerWrap = mainVideo.closest('#watch-player, .watch-player, .sal-vp-player-box') || mainVideo.parentElement;
    if (!playerWrap) return;

    // Seekbar finden (Custom Player #player-seek oder Range-Slider in #player-controls)
    const seekEl = playerWrap.querySelector('#player-seek, input[type="range"], .player-seek, .seek-bar');
    if (!seekEl) return;
    mainVideo.dataset.salTpAttached = '1';

    // Verstecktes Vorschau-Video mit derselben Quelle erzeugen (lädt nur Metadaten + gesuchte Frames)
    const ghostVideo = document.createElement('video');
    ghostVideo.muted = true;
    ghostVideo.playsInline = true;
    ghostVideo.preload = 'metadata';
    ghostVideo.crossOrigin = mainVideo.crossOrigin || 'anonymous';
    ghostVideo.style.display = 'none';
    document.body.appendChild(ghostVideo);

    function syncSource() {
      const src = mainVideo.currentSrc || mainVideo.getAttribute('src') || '';
      if (src && ghostVideo.src !== src) {
        ghostVideo.src = src;
      }
    }
    syncSource();
    mainVideo.addEventListener('loadedmetadata', syncSource);
    new MutationObserver(syncSource).observe(mainVideo, { attributes: true, attributeFilter: ['src'] });

    // Schwebendes Vorschau-Popup
    const box = document.createElement('div');
    box.className = 'sal-tp-box';
    box.hidden = true;
    box.innerHTML = `
      <div class="sal-tp-frame">
        <canvas width="320" height="180"></canvas>
        <div class="sal-tp-loading" data-tp-load>Vorschau …</div>
      </div>
      <div class="sal-tp-time" data-tp-time>0:00</div>
    `;
    document.body.appendChild(box);

    const canvas = box.querySelector('canvas');
    const ctx = canvas.getContext('2d');
    const loadEl = box.querySelector('[data-tp-load]');
    const timeEl = box.querySelector('[data-tp-time]');

    // Frame-Cache (sekundengenau), damit wiederholtes Überfahren sofort ohne Nachladen reagiert
    const frameCache = new Map();
    let pendingTarget = null;
    let isSeeking = false;
    let activeHover = false;

    function drawCurrentGhostFrame(secKey) {
      if (!ctx || ghostVideo.videoWidth === 0 || ghostVideo.videoHeight === 0) return;
      canvas.width = 320;
      canvas.height = Math.max(120, Math.round(320 * (ghostVideo.videoHeight / ghostVideo.videoWidth)));
      ctx.drawImage(ghostVideo, 0, 0, canvas.width, canvas.height);
      loadEl.hidden = true;
      try {
        if (frameCache.size < 180) {
          frameCache.set(secKey, canvas.toDataURL('image/jpeg', 0.72));
        }
      } catch (_) {}
    }

    function requestFrame(targetSec) {
      const secKey = Math.max(0, Math.floor(targetSec));
      if (frameCache.has(secKey)) {
        const img = new Image();
        img.onload = () => {
          if (!activeHover) return;
          canvas.width = img.width || 320;
          canvas.height = img.height || 180;
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          loadEl.hidden = true;
        };
        img.src = frameCache.get(secKey);
        return;
      }

      syncSource();
      if (!ghostVideo.src) return;
      pendingTarget = secKey;
      if (!isSeeking) {
        pumpSeek();
      }
    }

    function pumpSeek() {
      if (pendingTarget === null) {
        isSeeking = false;
        return;
      }
      const nextSec = pendingTarget;
      pendingTarget = null;
      isSeeking = true;
      loadEl.hidden = false;

      const doSeek = () => {
        try {
          const dur = Number.isFinite(ghostVideo.duration) && ghostVideo.duration > 0 ? ghostVideo.duration : 0;
          ghostVideo.currentTime = dur > 0 ? Math.min(nextSec, Math.max(0, dur - 0.1)) : nextSec;
        } catch (_) {
          isSeeking = false;
        }
      };

      if (ghostVideo.readyState >= 1) {
        doSeek();
      } else {
        ghostVideo.addEventListener('loadedmetadata', doSeek, { once: true });
      }
    }

    ghostVideo.addEventListener('seeked', () => {
      const snapped = Math.max(0, Math.floor(ghostVideo.currentTime || 0));
      drawCurrentGhostFrame(snapped);
      isSeeking = false;
      if (pendingTarget !== null) {
        pumpSeek();
      }
    });

    ghostVideo.addEventListener('error', () => {
      isSeeking = false;
      pendingTarget = null;
      loadEl.textContent = 'Keine Vorschau';
    });

    function handlePointer(clientX) {
      const duration = Number.isFinite(mainVideo.duration) && mainVideo.duration > 0 ? mainVideo.duration : 0;
      if (!duration) return;
      const rect = seekEl.getBoundingClientRect();
      if (rect.width <= 0) return;

      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const hoverSec = ratio * duration;

      activeHover = true;
      box.hidden = false;
      timeEl.textContent = formatClock(hoverSec);

      const halfW = 104;
      const clampedX = Math.max(halfW + 8, Math.min(window.innerWidth - halfW - 8, clientX));
      box.style.left = `${clampedX}px`;
      box.style.top = `${Math.max(10, rect.top - (box.offsetHeight || 138) - 12)}px`;

      requestFrame(hoverSec);
    }

    seekEl.addEventListener('mousemove', ev => handlePointer(ev.clientX));
    seekEl.addEventListener('touchmove', ev => {
      if (ev.touches && ev.touches[0]) handlePointer(ev.touches[0].clientX);
    }, { passive: true });

    const hide = () => {
      activeHover = false;
      box.hidden = true;
    };
    seekEl.addEventListener('mouseleave', hide);
    seekEl.addEventListener('touchend', hide);
  }

  function scanPlayers() {
    document.querySelectorAll('video#main-player, .watch-player video:not(#ad-player), .sal-vp-player-box video').forEach(attachToPlayer);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      scanPlayers();
      new MutationObserver(scanPlayers).observe(document.body, { childList: true, subtree: true });
    });
  } else {
    scanPlayers();
    new MutationObserver(scanPlayers).observe(document.body, { childList: true, subtree: true });
  }
})();
