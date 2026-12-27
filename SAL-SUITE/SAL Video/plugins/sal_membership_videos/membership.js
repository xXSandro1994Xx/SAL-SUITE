(() => {
  if (window.__salMembershipVideosLoaded) return;
  window.__salMembershipVideosLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function getWatchVideoId() {
    const holder = document.querySelector('[data-watch-video-id]');
    if (holder && holder.dataset.watchVideoId) return holder.dataset.watchVideoId;
    const m = location.pathname.match(/\/watch\/([a-f0-9]{32})/);
    return m ? m[1] : '';
  }

  function mountBanner(text) {
    const main = document.querySelector('main');
    if (!main || document.querySelector('[data-sal-mv-banner]')) return;
    const b = document.createElement('div');
    b.className = 'sal-mv-notice';
    b.setAttribute('data-sal-mv-banner', '1');
    b.textContent = text;
    const h1 = main.querySelector('h1');
    if (h1 && h1.nextSibling) main.insertBefore(b, h1.nextSibling);
    else main.prepend(b);
  }

  function mountIsolatedPlayer(videoId) {
    document.documentElement.setAttribute('data-sal-mv-unlock', '1');
    const streamUrl = `${prefix}/api/membership-videos/media/${encodeURIComponent(videoId)}`;

    const apply = () => {
      const origVid = document.getElementById('main-player') || document.querySelector('.watch-player video:not(.sal-mv-player):not(#ad-player)');
      const playerBox = origVid
        ? (origVid.closest('#watch-player, .watch-player, .video-player') || origVid.parentElement)
        : document.querySelector('#watch-player, .watch-player, .video-player');
      if (!playerBox) return;

      if (origVid) {
        origVid.pause();
        origVid.muted = true;
        origVid.style.setProperty('display', 'none', 'important');
      }

      Array.from(playerBox.children).forEach(child => {
        if (child.classList && child.classList.contains('sal-mv-player')) return;
        const txt = (child.textContent || '').toUpperCase();
        if (
          txt.includes('PREMIERE') ||
          txt.includes('COUNTDOWN') ||
          txt.includes('STARTET AM') ||
          txt.includes('WOCHEN') ||
          txt.includes('TAGE') ||
          txt.includes('STUNDEN')
        ) {
          child.style.setProperty('display', 'none', 'important');
        }
      });

      if (!playerBox.querySelector('video.sal-mv-player')) {
        const v = document.createElement('video');
        v.className = 'sal-mv-player';
        v.controls = true;
        v.playsInline = true;
        v.preload = 'metadata';
        if (origVid && origVid.poster) v.poster = origVid.poster;
        v.src = streamUrl;
        playerBox.prepend(v);
      }
    };

    apply();
    new MutationObserver(apply).observe(document.body || document.documentElement, { childList: true, subtree: true });
  }

  function mountLockOverlay(tierLabel, releaseMode) {
    const origVid = document.getElementById('main-player') || document.querySelector('.watch-player video');
    const playerBox = origVid
      ? (origVid.closest('#watch-player, .watch-player, .video-player') || origVid.parentElement)
      : document.querySelector('#watch-player, .watch-player, .video-player');
    if (!playerBox || playerBox.querySelector('[data-sal-mv-lock]')) return;

    if (origVid) {
      origVid.pause();
      origVid.removeAttribute('src');
      origVid.style.setProperty('display', 'none', 'important');
    }

    const box = document.createElement('div');
    box.className = 'sal-mv-lock-box';
    box.setAttribute('data-sal-mv-lock', '1');
    const sub = releaseMode === 'public_early_access'
      ? 'Dieses geplante Video steht aktuell vorab nur für Kanal-Mitglieder bereit.'
      : 'Dieses Video ist exklusiv für Kanal-Mitglieder freigegeben.';
    box.innerHTML = `
      <div style="font-size:28px;margin-bottom:6px">👑</div>
      <h3 style="margin:0 0 6px">Kanal-Mitgliedschaft erforderlich</h3>
      <p style="margin:0 0 8px;opacity:.85;font-size:13.5px">${esc(sub)}</p>
      <span class="sal-mv-badge">Stufe: ${esc(tierLabel || 'Alle Kanal-Mitglieder')}</span>
    `;
    playerBox.prepend(box);
  }

  async function initWatchPage() {
    const vid = getWatchVideoId();
    if (!vid) return;
    try {
      const res = await fetch(`${prefix}/api/membership-videos/status/${encodeURIComponent(vid)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const st = await res.json();
      if (!st.ok || !st.enabled) return;

      const tierLabel = st.tier_name || 'Alle Kanal-Mitglieder';

      if (st.can_watch_now) {
        if (st.bypass_countdown) {
          // Öffentlicher Release geplant -> Mitglieder dürfen bereits vor Release schauen
          mountIsolatedPlayer(vid);
          mountBanner(`👑 Mitglieder-Vorabzugang (${tierLabel}) — du kannst dieses geplante Video bereits vor dem öffentlichen Release ansehen.`);
        } else if (st.release_mode === 'members_only_release') {
          // Exklusives Mitglieder-Video nach Release -> über eigenen Media-Stream abspielen
          mountIsolatedPlayer(vid);
          mountBanner(`👑 Exklusives Mitglieder-Video (${tierLabel})`);
        }
      } else if (st.show_countdown_only) {
        // Exklusives Mitglieder-Video vor Release -> auch Mitglieder sehen nur den Countdown
        mountBanner(`⏳ Exklusive Mitglieder-Premiere (${tierLabel}) — der Countdown gilt für den Mitglieder-Release.`);
      } else {
        // Kein Mitglied -> Sperr-Hinweis anzeigen (bei Exklusiv immer, bei Vorabzugang nur vor Release)
        mountLockOverlay(tierLabel, st.release_mode);
      }
    } catch (_) {}
  }

  // Kanal-Raum: Mitglieder-Videos automatisch auf Kanal- & Mitgliedschafts-Seiten einblenden
  function detectChannelRef() {
    const holder = document.querySelector('[data-channel-id], [data-channel-slug], [data-channel-name]');
    if (holder) {
      return holder.dataset.channelId || holder.dataset.channelSlug || holder.dataset.channelName || '';
    }
    const path = location.pathname;
    const mAt = path.match(/\/@([^/?#]+)/);
    if (mAt) return decodeURIComponent(mAt[1]);
    const mStd = path.match(/\/(?:channel|c|u|raum|channel-room|members|membership|mitglied)\/([^/?#]+)/i);
    if (mStd) return decodeURIComponent(mStd[1]);
    const q = new URLSearchParams(location.search);
    if (q.get('channel') || q.get('channel_id')) return (q.get('channel') || q.get('channel_id') || '').trim();
    // Fallback: Link "← Zurück zu ..." auf der Mitglied-werden-Seite oder Kanal-Überschrift
    const backLink = Array.from(document.querySelectorAll('a[href]')).find(a => /\/(?:@|channel\/|c\/)/.test(a.getAttribute('href') || ''));
    if (backLink) {
      const href = backLink.getAttribute('href') || '';
      const mb = href.match(/\/(?:@|channel\/|c\/)([^/?#]+)/);
      if (mb) return decodeURIComponent(mb[1]);
    }
    const h1 = document.querySelector('main h1, h1');
    if (h1 && /Mitglied werden\s*[·\-–]\s*(.+)/i.test(h1.textContent || '')) {
      return (h1.textContent || '').replace(/.*Mitglied werden\s*[·\-–]\s*/i, '').trim();
    }
    return '';
  }

  async function initChannelRoom() {
    if (getWatchVideoId()) return;
    const ref = detectChannelRef();
    if (!ref) return;

    try {
      const res = await fetch(`${prefix}/api/membership-videos/channel/${encodeURIComponent(ref)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!res.ok) return;
      const data = await res.json();
      if (!data.ok || !Array.isArray(data.videos) || data.videos.length === 0) return;

      const main = document.querySelector('main') || document.body;
      if (!main || document.querySelector('[data-sal-mv-room]')) return;

      const sec = document.createElement('section');
      sec.className = 'sal-mv-room-section';
      sec.setAttribute('data-sal-mv-room', '1');

      const cards = data.videos.map(v => {
        const badge = v.release_mode === 'public_early_access'
          ? `👑 Vorab-Zugang · ${v.tier_name || 'Mitglieder'}`
          : `👑 Exklusiv · ${v.tier_name || 'Mitglieder'}`;
        const thumb = v.thumbnail
          ? `<img class="sal-mv-card-thumb" src="${esc(v.thumbnail)}" alt="" loading="lazy">`
          : `<div class="sal-mv-card-thumb"></div>`;
        return `
          <a class="sal-mv-card" href="${prefix}/watch/${encodeURIComponent(v.id)}">
            ${thumb}
            <div class="sal-mv-card-body">
              <span class="sal-mv-badge">${esc(badge)}</span>
              <strong style="font-size:13.5px;line-height:1.3">${esc(v.title || 'Mitglieder-Video')}</strong>
            </div>
          </a>
        `;
      }).join('');

      sec.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
          <h3 style="margin:0">👑 Mitglieder-Videos im Kanal-Raum</h3>
          <span style="font-size:12px;opacity:.75">${data.videos.length} Video(s)</span>
        </div>
        <div class="sal-mv-room-grid">${cards}</div>
      `;

      const anchor = main.querySelector('.channel-room, #channel-room, .video-grid, .videos-grid, .grid');
      if (anchor && anchor.parentElement) anchor.parentElement.insertBefore(sec, anchor);
      else main.appendChild(sec);
    } catch (_) {}
  }

  // Studio-Popup zum Verwalten der Mitgliedschafts-Regel pro Video
  let dlg = null;
  function ensureDialog() {
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.className = 'sal-mv-dialog';
    dlg.innerHTML = `
      <div class="sal-mv-head">
        <span data-mv-title>👑 Kanal-Mitgliedschaft</span>
        <button type="button" class="sal-mv-btn" data-mv-close>✕</button>
      </div>
      <div class="sal-mv-body" data-mv-body>Lade …</div>
    `;
    document.body.appendChild(dlg);
    dlg.querySelector('[data-mv-close]').addEventListener('click', () => dlg.close());
    dlg.addEventListener('click', ev => { if (ev.target === dlg) dlg.close(); });
    return dlg;
  }

  async function openMembershipManager(videoId, title) {
    const dialog = ensureDialog();
    const titleEl = dialog.querySelector('[data-mv-title]');
    const bodyEl = dialog.querySelector('[data-mv-body]');
    titleEl.textContent = `👑 Mitgliedschaft · ${title || videoId}`;
    bodyEl.innerHTML = '<div style="padding:14px;text-align:center;opacity:.75">Lade Einstellungen …</div>';
    dialog.showModal();

    async function loadAndRender() {
      const r = await fetch(`${prefix}/api/membership-videos/rule/${encodeURIComponent(videoId)}`, {
        cache: 'no-store',
        credentials: 'same-origin',
      });
      if (!r.ok) {
        bodyEl.innerHTML = '<div style="color:#b91c1c;font-weight:700">Keine Berechtigung oder Video nicht gefunden.</div>';
        return;
      }
      const d = await r.json();
      const rule = d.rule || {};
      const tiers = d.tiers || [];
      const enabled = !!rule.enabled;
      const mode = rule.release_mode || 'public_early_access';
      const showInRoom = rule.show_in_channel_room !== 0;

      const tierOpts = [
        `<option value="0" ${!rule.tier_id ? 'selected' : ''}>Alle Kanal-Mitglieder</option>`,
        ...tiers.map(t => `<option value="${t.id}" ${Number(rule.tier_id) === Number(t.id) ? 'selected' : ''}>${esc(t.name)} (Stufe ${t.level})</option>`)
      ].join('');

      bodyEl.innerHTML = `
        <form data-mv-form style="display:flex;flex-direction:column;gap:12px">
          <label style="display:flex;align-items:center;gap:8px;font-weight:700">
            <input type="checkbox" name="enabled" ${enabled ? 'checked' : ''} style="width:auto">
            Mitgliedschafts-Freigabe für dieses Video aktivieren
          </label>

          <div class="sal-mv-field">
            <label>Berechtigte Kanal-Mitgliedschaft</label>
            <select name="tier_id">${tierOpts}</select>
          </div>

          <div class="sal-mv-field">
            <label>Verhalten bei geplantem Release / Premiere</label>
            <label class="sal-mv-radio-card">
              <input type="radio" name="release_mode" value="public_early_access" ${mode === 'public_early_access' ? 'checked' : ''}>
              <span>
                <strong>Öffentlicher Release (Vorab-Zugang für Mitglieder)</strong><br>
                <small style="opacity:.8">Das Video wird später öffentlich. Berechtigte Mitglieder dürfen es <strong>schon vor Release</strong> ansehen (Countdown wird für sie übersprungen).</small>
              </span>
            </label>
            <label class="sal-mv-radio-card">
              <input type="radio" name="release_mode" value="members_only_release" ${mode === 'members_only_release' ? 'checked' : ''}>
              <span>
                <strong>Mitglieder-Release (Exklusiv &amp; Countdown gilt für Mitglieder)</strong><br>
                <small style="opacity:.8">Das Video bleibt nur für diese Mitglieder. Bis zum Release-Zeitpunkt sehen <strong>auch Mitglieder nur den Countdown</strong>.</small>
              </span>
            </label>
          </div>

          <label style="display:flex;align-items:center;gap:8px;font-weight:600;font-size:13px">
            <input type="checkbox" name="show_in_channel_room" ${showInRoom ? 'checked' : ''} style="width:auto">
            Video im Kanal-Raum unter „Mitglieder-Videos“ anzeigen
          </label>

          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <button type="submit" class="sal-mv-btn is-primary">💾 Speichern</button>
            <span data-mv-status style="font-size:12.5px;font-weight:700;color:#15803d"></span>
          </div>
        </form>

        <hr style="border:none;border-top:1px solid rgba(148,163,184,.25);margin:4px 0">
        <details>
          <summary style="cursor:pointer;font-weight:700;font-size:13px">⚙️ Mitgliedschafts-Stufen für diesen Kanal anlegen</summary>
          <form data-mv-tier-form style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
            <input type="text" name="name" placeholder="z. B. VIP / Supporter" required style="flex:1;min-width:140px;margin:0">
            <input type="number" name="level" value="1" min="1" max="99" style="width:74px;margin:0" title="Stufe">
            <button type="submit" class="sal-mv-btn">+ Stufe</button>
          </form>
        </details>
      `;

      const form = bodyEl.querySelector('[data-mv-form]');
      const stEl = bodyEl.querySelector('[data-mv-status]');
      form.addEventListener('submit', async ev => {
        ev.preventDefault();
        const fd = new FormData(form);
        const payload = {
          enabled: form.querySelector('[name="enabled"]').checked,
          tier_id: Number(fd.get('tier_id') || 0),
          release_mode: String(fd.get('release_mode') || 'public_early_access'),
          show_in_channel_room: form.querySelector('[name="show_in_channel_room"]').checked,
        };
        const res = await fetch(`${prefix}/api/membership-videos/rule/${encodeURIComponent(videoId)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          stEl.textContent = '✓ Gespeichert!';
          setTimeout(() => { stEl.textContent = ''; }, 2500);
        } else {
          stEl.style.color = '#b91c1c';
          stEl.textContent = 'Fehler beim Speichern.';
        }
      });

      const tierForm = bodyEl.querySelector('[data-mv-tier-form]');
      tierForm.addEventListener('submit', async ev => {
        ev.preventDefault();
        const fd = new FormData(tierForm);
        const res = await fetch(`${prefix}/api/membership-videos/tiers/${encodeURIComponent(videoId)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({
            name: String(fd.get('name') || '').trim(),
            level: Number(fd.get('level') || 1),
          }),
        });
        if (res.ok) await loadAndRender();
      });
    }

    try {
      await loadAndRender();
    } catch (_) {
      bodyEl.innerHTML = '<div style="color:#b91c1c;font-weight:700">Verbindungsfehler.</div>';
    }
  }

  function mountStudioButtons() {
    document.querySelectorAll('.studio-row-actions').forEach(actions => {
      if (actions.querySelector('[data-sal-mv-btn]')) return;
      const editBtn = actions.querySelector('button.edit-video[data-id]');
      const vid = editBtn ? editBtn.dataset.id : '';
      if (!vid) return;
      const rowTitle = (actions.closest('tr')?.querySelector('td:nth-child(3) strong')?.textContent || '').trim();

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sal-mv-btn';
      btn.setAttribute('data-sal-mv-btn', '1');
      btn.textContent = '👑 Mitglied';
      btn.title = 'Kanal-Mitgliedschaft & Vorab-Release konfigurieren';
      btn.addEventListener('click', ev => {
        ev.preventDefault();
        openMembershipManager(vid, rowTitle);
      });
      actions.appendChild(btn);
    });
  }

  function boot() {
    mountStudioButtons();
    initWatchPage();
    initChannelRoom();
    const main = document.querySelector('main');
    if (main) {
      new MutationObserver(mountStudioButtons).observe(main, { childList: true, subtree: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
