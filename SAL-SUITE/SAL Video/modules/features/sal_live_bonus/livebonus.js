(() => {
  if (window.__salLiveBonusLoaded) return;
  window.__salLiveBonusLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function ensureStageLayer(container) {
    if (!container) return null;
    let stage = container.querySelector('[data-sal-lb-stage]');
    if (stage) return stage;
    if (getComputedStyle(container).position === 'static') {
      container.style.position = 'relative';
    }
    stage = document.createElement('div');
    stage.className = 'sal-lb-stage-layer';
    stage.setAttribute('data-sal-lb-stage', '1');
    stage.innerHTML = `
      <div class="sal-lb-countdown-ov" data-lb-cd hidden></div>
      <div class="sal-lb-ticker" data-lb-ticker hidden>
        <span class="sal-lb-ticker-track" data-lb-ticker-txt></span>
      </div>
    `;
    container.appendChild(stage);
    return stage;
  }

  function renderStage(stage, d) {
    if (!stage || !d) return;
    window.__salLiveBonusState = d;

    const wrap = stage.parentElement;
    const cv = wrap ? wrap.querySelector('[data-live-canvas]') : null;
    const canvasActive = Boolean(cv && !cv.hidden);

    // 1. Live Ticker (im Studio bei aktivem Canvas direkt im Videobild gezeichnet -> YouTube/Restream!)
    const tkrEl = stage.querySelector('[data-lb-ticker]');
    const tkrTxt = stage.querySelector('[data-lb-ticker-txt]');
    if (tkrEl && tkrTxt) {
      const txt = (d.ticker || '').trim();
      if (txt && !canvasActive) {
        tkrEl.hidden = false;
        if (tkrTxt.textContent !== txt) tkrTxt.textContent = txt;
      } else {
        tkrEl.hidden = true;
      }
    }

    // 2. Countdown
    const cdEl = stage.querySelector('[data-lb-cd]');
    if (cdEl) {
      const rem = Math.max(0, Math.floor((Number(d.countdown_ends_at || 0) * 1000 - Date.now()) / 1000));
      if (rem > 0 && !canvasActive) {
        cdEl.hidden = false;
        const imgHtml = d.countdown_image
          ? `<img src="${esc(d.countdown_image)}" alt="" style="max-height:105px;border-radius:10px">`
          : '';
        const label = esc(d.countdown_text || 'STREAM STARTET IN');
        const guestHtml = d.countdown_guest_url
          ? `<a class="sal-lb-guest-cta" href="${esc(d.countdown_guest_url)}" target="_blank" rel="noopener">🎙️ Als Gast beitreten ↗</a>`
          : '';
        const clock = `${Math.floor(rem / 60)}:${String(rem % 60).padStart(2, '0')}`;
        cdEl.innerHTML = `${imgHtml}<div style="font-size:14px;font-weight:800;letter-spacing:.04em">${label}</div><div style="font-size:40px;font-weight:900;font-variant-numeric:tabular-nums">${clock}</div>${guestHtml}`;
      } else {
        cdEl.hidden = true;
      }
    }
  }

  // =========================================================================
  // TEIL 1: SAL Studio (/studio/live) — Einklappbares "Live Bonus"-Menü + AJAX-Popups
  // =========================================================================
  function mountStudioBonus() {
    const studio = document.querySelector('[data-live-studio]');
    if (!studio || document.querySelector('[data-sal-lb-studio]')) return;
    const channelId = studio.dataset.channelId;
    if (!channelId) return;

    const card = studio;
    if (!card.querySelector('[data-lb-open]')) return;
    card.dataset.salLbStudio = '1';
    const stEl = card.querySelector('[data-lb-st]');

    const popup = document.createElement('dialog');
    popup.className = 'sal-lb-popup';
    popup.innerHTML = `
      <div class="sal-lb-pop-head">
        <span data-lb-pop-title>Live Bonus</span>
        <button type="button" class="sal-lb-btn" data-lb-pop-close>✕</button>
      </div>
      <div class="sal-lb-pop-body" data-lb-pop-body></div>
    `;
    document.body.appendChild(popup);

    const popTitle = popup.querySelector('[data-lb-pop-title]');
    const popBody = popup.querySelector('[data-lb-pop-body]');
    popup.querySelector('[data-lb-pop-close]').addEventListener('click', () => popup.close());
    popup.addEventListener('click', ev => { if (ev.target === popup) popup.close(); });

    const studioStage = ensureStageLayer(
      studio.querySelector('[data-live-preview-wrap]')
    );

    let currentState = {};

    async function fetchState() {
      try {
        const res = await fetch(`${prefix}/api/live-bonus/${channelId}/state`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (res.ok) {
          currentState = await res.json();
          if (studioStage) renderStage(studioStage, currentState);
        }
      } catch (_) {}
      return currentState;
    }

    async function postAction(action, payload) {
      try {
        const res = await fetch(`${prefix}/api/live-bonus/${channelId}/${action}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          stEl.textContent = '✓ Gespeichert';
          setTimeout(() => { stEl.textContent = ''; }, 2000);
          await fetchState();
        }
      } catch (_) {}
    }

    async function openPopup(kind) {
      popTitle.textContent = kind === 'countdown' ? '⏳ Countdown einstellen' : '📢 Live Ticker einstellen';
      popBody.innerHTML = '<div style="padding:16px;text-align:center;opacity:.75">Lade Daten per AJAX …</div>';
      popup.showModal();
      const d = await fetchState();

      if (kind === 'countdown') {
        const rem = Math.max(0, Math.floor((Number(d.countdown_ends_at || 0) * 1000 - Date.now()) / 1000));
        popBody.innerHTML = `
          <label>Dauer in Sekunden
            <input type="number" min="5" max="7200" value="${rem > 0 ? rem : 300}" data-cd-sec>
          </label>
          <label>Anzeigetext im Countdown
            <input type="text" value="${esc(d.countdown_text || 'STREAM STARTET IN')}" data-cd-txt maxlength="120">
          </label>
          <label>Link zum Beitreten als Gast (optional)
            <input type="text" value="${esc(d.countdown_guest_url || '')}" data-cd-guest placeholder="https://... oder /SALVideos/...">
          </label>
          <label>Bild-URL (optional)
            <input type="text" value="${esc(d.countdown_image || '')}" data-cd-img placeholder="https://.../site-logo">
          </label>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px">
            <button type="button" class="sal-lb-btn is-primary" data-cd-start>Countdown starten</button>
            <button type="button" class="sal-lb-btn" data-cd-stop>Stoppen</button>
          </div>
        `;
        popBody.querySelector('[data-cd-start]').addEventListener('click', async () => {
          await postAction('countdown', {
            seconds: Number(popBody.querySelector('[data-cd-sec]').value) || 60,
            text: popBody.querySelector('[data-cd-txt]').value.trim(),
            guest_url: popBody.querySelector('[data-cd-guest]').value.trim(),
            image_url: popBody.querySelector('[data-cd-img]').value.trim(),
          });
          popup.close();
        });
        popBody.querySelector('[data-cd-stop]').addEventListener('click', async () => {
          await postAction('countdown', { seconds: 0 });
          popup.close();
        });
      } else {
        popBody.innerHTML = `
          <label>Laufende Ticker-Nachricht im Stream
            <input type="text" value="${esc(d.ticker || '')}" data-tkr-txt maxlength="240" placeholder="Willkommen im Livestream! Gleich geht's los …">
          </label>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px">
            <button type="button" class="sal-lb-btn is-primary" data-tkr-save>Ticker anzeigen</button>
            <button type="button" class="sal-lb-btn" data-tkr-clear>Ticker ausblenden</button>
          </div>
        `;
        popBody.querySelector('[data-tkr-save]').addEventListener('click', async () => {
          await postAction('ticker', { text: popBody.querySelector('[data-tkr-txt]').value.trim() });
          popup.close();
        });
        popBody.querySelector('[data-tkr-clear]').addEventListener('click', async () => {
          await postAction('ticker', { text: '' });
          popup.close();
        });
      }
    }

    studio.querySelectorAll('[data-lb-open]').forEach(btn => {
      btn.addEventListener('click', () => openPopup(btn.dataset.lbOpen));
    });

    fetchState();
    setInterval(() => {
      if (studioStage && currentState.countdown_ends_at) renderStage(studioStage, currentState);
    }, 1000);
  }

  // =========================================================================
  // TEIL 2: Zuschauer-Live-Seite (/@name/live) — Countdown & Live Ticker Overlay
  // =========================================================================
  function mountViewerBonus() {
    const chatEl = document.querySelector('[data-live-chat]');
    if (!chatEl || document.querySelector('[data-live-studio]')) return;
    const channelId = chatEl.dataset.channelId;
    if (!channelId) return;

    const playerWrap = document.querySelector('.live-player-wrap, .watch-player, video')?.parentNode;
    const stage = ensureStageLayer(playerWrap);
    if (!stage) return;

    let latest = {};
    async function poll() {
      try {
        const res = await fetch(`${prefix}/api/live-bonus/${channelId}/state`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        latest = await res.json();
        renderStage(stage, latest);
      } catch (_) {}
    }

    poll();
    setInterval(poll, 2500);
    setInterval(() => {
      if (latest.countdown_ends_at) renderStage(stage, latest);
    }, 1000);
  }

  function boot() {
    mountStudioBonus();
    mountViewerBonus();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
