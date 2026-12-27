/* SAL Video – Artist Music Studio Frontend */
(() => {
  const root = document.getElementById('artist-music-studio-root');
  if (!root) return;

  const prefix = (root.dataset.prefix || '').replace(/\/$/, '');
  const apiBase = `${prefix}/studio/music-studio/api`;
  const defaultArtist = root.dataset.channelTitle || '';

  root.innerHTML = `<style>
    .ams-wrap{display:grid;grid-template-columns:290px minmax(0,1fr);gap:18px;align-items:start}
    .ams-side,.ams-main{background:var(--video-card,#fff);border:1px solid var(--video-line,#dbe3ec);border-radius:14px;padding:16px;min-width:0}
    .ams-side-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px}
    .ams-proj-list{display:grid;gap:8px}
    .ams-proj{display:flex;gap:10px;align-items:center;width:100%;text-align:left;padding:10px;border:1px solid var(--video-line,#dbe3ec);border-radius:10px;background:transparent;color:inherit;cursor:pointer;font:inherit}
    .ams-proj:hover,.ams-proj.active{border-color:#2563eb;background:#eff6ff22}
    .ams-proj img,.ams-proj-ph{width:44px;height:44px;border-radius:8px;object-fit:cover;flex:none;background:#1e293b;color:#fff;display:grid;place-items:center;font-weight:700}
    .ams-proj-meta{min-width:0;flex:1}
    .ams-proj-meta strong{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .ams-proj-meta small{display:block;color:#64748b;font-size:12px}
    .ams-badges{display:flex;gap:4px;flex-wrap:wrap;margin-top:4px}
    .ams-badge{font-size:11px;padding:1px 6px;border-radius:999px;background:#e2e8f0;color:#1e293b;font-weight:600}
    .ams-badge.ok{background:#dcfce7;color:#166534}
    .ams-badge.blue{background:#dbeafe;color:#1e40af}
    .ams-tabs{display:flex;gap:8px;flex-wrap:wrap;border-bottom:1px solid var(--video-line,#dbe3ec);padding-bottom:12px;margin-bottom:16px}
    .ams-tab{padding:8px 14px;border-radius:8px;border:1px solid var(--video-line,#dbe3ec);background:transparent;color:inherit;cursor:pointer;font-weight:600}
    .ams-tab.active{background:#2563eb;color:#fff;border-color:#2563eb}
    .ams-grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
    .ams-box{border:1px solid var(--video-line,#dbe3ec);border-radius:12px;padding:14px;margin-bottom:14px}
    .ams-box h3{margin:0 0 8px}
    .ams-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
    .ams-progress{width:100%;height:10px;border-radius:999px;background:#e2e8f0;overflow:hidden;margin:8px 0}
    .ams-progress > span{display:block;height:100%;background:#2563eb;transition:width .3s}
    .ams-mixer{display:grid;gap:10px;background:#0f172a;color:#f8fafc;padding:14px;border-radius:12px}
    .ams-mixer label{display:grid;gap:4px;font-size:13px}
    .ams-mixer input[type="range"]{width:100%}
    .ams-tap-box{background:#0f172a;color:#f8fafc;border-radius:12px;padding:14px;margin:10px 0}
    .ams-tap-line{font-size:18px;font-weight:700;color:#38bdf8;margin:6px 0}
    .ams-tap-next{font-size:13px;color:#94a3b8}
    .ams-lrc{width:100%;min-height:240px;font-family:ui-monospace,Consolas,monospace;font-size:13px;padding:10px;border-radius:8px;border:1px solid var(--video-line,#dbe3ec)}
    .ams-render-card{display:grid;grid-template-columns:220px minmax(0,1fr);gap:14px;align-items:center;border:1px solid var(--video-line,#dbe3ec);border-radius:12px;padding:12px;margin-top:10px}
    .ams-render-card video{width:100%;max-height:180px;border-radius:8px;background:#000}
    .ams-lufs{display:flex;gap:16px;flex-wrap:wrap;align-items:center;background:#f8fafc;color:#0f172a;border-radius:10px;padding:10px 14px;border:1px solid #cbd5e1}
    dialog.ams-dialog{width:min(620px,95vw);border:0;border-radius:14px;padding:22px}
    dialog.ams-dialog::backdrop{background:#0f172a99}
    dialog.ams-dialog form{display:grid;gap:10px}
    dialog.ams-dialog input,dialog.ams-dialog select{width:100%;box-sizing:border-box}
    @media(max-width:900px){.ams-wrap,.ams-render-card{grid-template-columns:1fr}}
  </style>
  <div class="ams-wrap">
    <aside class="ams-side">
      <div class="ams-side-head">
        <strong>Meine Songs</strong>
        <button type="button" id="ams-new-btn">+ Neuer Song</button>
      </div>
      <div id="ams-proj-list" class="ams-proj-list"><p class="muted">Lade Projekte …</p></div>
    </aside>
    <section class="ams-main" id="ams-workspace">
      <p>Wähle links einen Song aus oder lege mit <strong>„+ Neuer Song“</strong> dein erstes Projekt an.</p>
    </section>
  </div>

  <dialog id="ams-create-dialog" class="ams-dialog">
    <form id="ams-create-form">
      <h2 style="margin:0">Neues Song-Projekt anlegen</h2>
      <label>Songtitel<input name="title" required maxlength="180" placeholder="z. B. Sommernacht"></label>
      <label>Künstlername<input name="artist_name" maxlength="140" value="${defaultArtist.replaceAll('"', '&quot;')}"></label>
      <label>Album / Release (optional)<input name="album" maxlength="140"></label>
      <label>Audiodatei hochladen (MP3, WAV, FLAC, M4A, MP4 – max. 250 MB)
        <input type="file" name="audio" accept=".mp3,.wav,.flac,.m4a,.aac,.ogg,.opus,.mp4,.webm,audio/*,video/mp4">
      </label>
      <label>… ODER Audio aus vorhandenem Kanalvideo übernehmen
        <select name="source_video_id" id="ams-channel-videos"><option value="">Kein Kanalvideo (Upload nutzen)</option></select>
      </label>
      <label>Cover-Bild (optional – JPG, PNG, WebP)
        <input type="file" name="cover" accept=".jpg,.jpeg,.png,.webp,image/*">
      </label>
      <p id="ams-create-err" style="color:#b91c1c;margin:0"></p>
      <div class="ams-row" style="justify-content:flex-end">
        <button type="button" id="ams-create-cancel">Abbrechen</button>
        <button type="submit" id="ams-create-submit">Projekt anlegen &amp; analysieren</button>
      </div>
    </form>
  </dialog>`;

  const projListEl = root.querySelector('#ams-proj-list');
  const workspaceEl = root.querySelector('#ams-workspace');
  const createDialog = root.querySelector('#ams-create-dialog');
  const createForm = root.querySelector('#ams-create-form');
  const createErr = root.querySelector('#ams-create-err');
  const channelVideoSelect = root.querySelector('#ams-channel-videos');

  let projects = [];
  let capabilities = { ai_stems: false, ai_lyrics: false };
  let engines = { light: 'FFmpeg' };
  let selectedId = null;
  let activeTab = 'stems';
  let pollTimer = null;

  // Stem mixer audio handles
  let mixInst = null;
  let mixVoc = null;
  let mixPlaying = false;

  // Tap-Sync state
  let tapLines = [];
  let tapIndex = 0;
  let tapAudio = null;

  function fmtTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const r = Math.floor(s % 60);
    return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  }

  function fmtLrc(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const r = (s % 60).toFixed(2).padStart(5, '0');
    return `[${String(m).padStart(2, '0')}:${r}]`;
  }

  function linesToLrc(lines) {
    return (lines || []).map((ln) => `${fmtLrc(ln.time)} ${ln.text}`).join('\n');
  }

  function stopMixer() {
    if (mixInst) { mixInst.pause(); mixInst = null; }
    if (mixVoc) { mixVoc.pause(); mixVoc = null; }
    mixPlaying = false;
  }

  async function apiJson(path, options = {}) {
    const res = await fetch(apiBase + path, { credentials: 'same-origin', ...options });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  function renderProjectList() {
    projListEl.replaceChildren();
    if (!projects.length) {
      projListEl.innerHTML = '<p class="muted">Noch keine Song-Projekte vorhanden.</p>';
      return;
    }
    for (const p of projects) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ams-proj' + (p.id === selectedId ? ' active' : '');
      if (p.has_cover) {
        const img = document.createElement('img');
        img.src = `${apiBase}/projects/${encodeURIComponent(p.id)}/media/cover`;
        img.alt = '';
        btn.append(img);
      } else {
        const ph = document.createElement('div');
        ph.className = 'ams-proj-ph';
        ph.textContent = '🎵';
        btn.append(ph);
      }
      const meta = document.createElement('div');
      meta.className = 'ams-proj-meta';
      const t = document.createElement('strong');
      t.textContent = p.title;
      const sub = document.createElement('small');
      sub.textContent = `${p.artist_name || 'Artist'} · ${fmtTime(p.duration_sec)}`;
      const badges = document.createElement('div');
      badges.className = 'ams-badges';
      if (p.has_stems) badges.innerHTML += '<span class="ams-badge ok">Stems ✓</span>';
      if (p.lyrics_count > 0) badges.innerHTML += `<span class="ams-badge blue">${p.lyrics_count} Zeilen</span>`;
      if (p.renders?.length) badges.innerHTML += `<span class="ams-badge">${p.renders.length} Video(s)</span>`;
      meta.append(t, sub, badges);
      btn.append(meta);
      btn.onclick = () => {
        stopMixer();
        selectedId = p.id;
        renderProjectList();
        renderWorkspace();
      };
      projListEl.append(btn);
    }
  }

  function currentProject() {
    return projects.find((p) => p.id === selectedId) || null;
  }

  function needsPolling(p) {
    if (!p) return false;
    return ['queued', 'processing'].includes(p.stems_status?.status)
      || ['queued', 'processing'].includes(p.lyrics_status?.status)
      || ['queued', 'processing'].includes(p.render_status?.status);
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    const p = currentProject();
    if (!needsPolling(p)) return;
    pollTimer = setTimeout(async () => {
      try {
        const data = await apiJson(`/projects/${encodeURIComponent(p.id)}`);
        const idx = projects.findIndex((x) => x.id === p.id);
        if (idx >= 0) projects[idx] = data.project;
        renderProjectList();
        renderWorkspace();
      } catch {}
    }, 2200);
  }

  function renderWorkspace() {
    const p = currentProject();
    if (!p) {
      workspaceEl.innerHTML = '<p>Wähle links einen Song aus oder lege mit <strong>„+ Neuer Song“</strong> ein neues Projekt an.</p>';
      return;
    }

    const lufsText = typeof p.lufs === 'number'
      ? `<strong>${p.lufs} LUFS</strong> (Peak: ${p.true_peak ?? '–'} dBFS) · ${p.lufs_hint || ''}`
      : 'Lautheits-Analyse nicht verfügbar';

    workspaceEl.innerHTML = `
      <div class="ams-row" style="justify-content:space-between;margin-bottom:12px">
        <div>
          <h2 style="margin:0">${p.title.replace(/</g, '&lt;')}</h2>
          <small style="color:#64748b">${(p.artist_name || '').replace(/</g, '&lt;')}${p.album ? ' · ' + p.album.replace(/</g, '&lt;') : ''} · Dauer: ${fmtTime(p.duration_sec)}</small>
        </div>
        <div class="ams-row">
          <label class="button" style="cursor:pointer;margin:0">🖼️ Cover ändern<input type="file" id="ams-cover-upload" accept=".jpg,.jpeg,.png,.webp,image/*" hidden></label>
          <button type="button" id="ams-delete-proj" style="color:#b91c1c">Projekt löschen</button>
        </div>
      </div>

      <div class="ams-lufs" style="margin-bottom:14px">
        <span>🎚️ <strong>Mastering-Check:</strong> ${lufsText}</span>
      </div>

      <div class="ams-tabs">
        <button type="button" class="ams-tab ${activeTab === 'stems' ? 'active' : ''}" data-tab="stems">🎛️ Instrumental &amp; Gesang</button>
        <button type="button" class="ams-tab ${activeTab === 'lyrics' ? 'active' : ''}" data-tab="lyrics">📝 Lyrics &amp; Takt-Sync</button>
        <button type="button" class="ams-tab ${activeTab === 'video' ? 'active' : ''}" data-tab="video">🎬 Lyric-Video erstellen</button>
      </div>

      <div id="ams-tab-content"></div>
    `;

    workspaceEl.querySelectorAll('.ams-tab').forEach((btn) => {
      btn.onclick = () => {
        stopMixer();
        activeTab = btn.dataset.tab;
        renderWorkspace();
      };
    });

    workspaceEl.querySelector('#ams-cover-upload').onchange = async (ev) => {
      const file = ev.target.files?.[0];
      if (!file) return;
      const fd = new FormData();
      fd.append('cover', file);
      await apiJson(`/projects/${encodeURIComponent(p.id)}/cover`, { method: 'POST', body: fd });
      await loadProjects(p.id);
    };

    workspaceEl.querySelector('#ams-delete-proj').onclick = async () => {
      if (!confirm(`Song-Projekt „${p.title}“ inklusive aller Stems und gerenderten Videos löschen?`)) return;
      stopMixer();
      await apiJson(`/projects/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
      selectedId = null;
      await loadProjects();
    };

    const content = workspaceEl.querySelector('#ams-tab-content');
    if (activeTab === 'stems') renderStemsTab(content, p);
    else if (activeTab === 'lyrics') renderLyricsTab(content, p);
    else renderVideoTab(content, p);

    schedulePoll();
  }

  function renderStemsTab(container, p) {
    const st = p.stems_status || { status: 'none' };
    const busy = ['queued', 'processing'].includes(st.status);
    const engineOpts = Object.entries(engines)
      .filter(([k]) => k === 'light' || capabilities.ai_stems)
      .map(([k, label]) => `<option value="${k}" ${k === (capabilities.ai_stems ? 'ai' : 'light') ? 'selected' : ''}>${label}</option>`)
      .join('');

    container.innerHTML = `
      <div class="ams-box">
        <h3>KI-Stem-Trennung (Instrumental &amp; Gesang)</h3>
        <p class="muted">Trenne deinen Song sauber in eine reine Instrumental-Spur (für Karaoke / Live-Backings / Remixe) und eine isolierte Gesangsspur (Acapella / Whisper-Texterkennung).</p>
        <div class="ams-row">
          <select id="ams-sep-engine" style="max-width:260px">${engineOpts}</select>
          <button type="button" id="ams-sep-start" ${busy ? 'disabled' : ''}>${busy ? 'Trennung läuft …' : (p.has_stems ? '↻ Erneut trennen' : '✨ Instrumental & Gesang trennen')}</button>
        </div>
        ${st.status && st.status !== 'none' ? `
          <div class="ams-progress"><span style="width:${st.progress || 0}%"></span></div>
          <small>${st.stage || ''} · ${st.message || ''}${st.eta_seconds ? ` (ca. ${st.eta_seconds}s)` : ''}</small>
        ` : ''}
      </div>

      ${p.has_stems ? `
        <div class="ams-box">
          <h3>🎧 Interaktiver Stem-Mixer</h3>
          <div class="ams-mixer">
            <div class="ams-row">
              <button type="button" id="mix-play">▶ Abspielen</button>
              <button type="button" id="mix-preset-full">Full Mix</button>
              <button type="button" id="mix-preset-inst">Nur Instrumental</button>
              <button type="button" id="mix-preset-voc">Nur Gesang</button>
              <span id="mix-time" style="margin-left:auto;font-variant-numeric:tabular-nums">00:00 / ${fmtTime(p.duration_sec)}</span>
            </div>
            <input type="range" id="mix-seek" min="0" max="${Math.max(1, Math.floor(p.duration_sec || 100))}" value="0" step="0.5">
            <div class="ams-grid2">
              <label>🎹 Instrumental (<span id="mix-inst-val">100</span>%)
                <input type="range" id="mix-inst-vol" min="0" max="100" value="100">
              </label>
              <label>🎤 Gesang / Vocals (<span id="mix-voc-val">100</span>%)
                <input type="range" id="mix-voc-vol" min="0" max="100" value="100">
              </label>
            </div>
          </div>
          <div class="ams-row" style="margin-top:12px">
            <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/media/instrumental?download=1">⬇ Instrumental herunterladen (.m4a)</a>
            <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/media/vocals?download=1">⬇ Gesang / Acapella herunterladen (.m4a)</a>
            <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/media/original?download=1">⬇ Original herunterladen</a>
          </div>
        </div>
      ` : `
        <div class="ams-box">
          <h3>Original-Audio anhören</h3>
          <audio controls style="width:100%" src="${apiBase}/projects/${encodeURIComponent(p.id)}/media/original"></audio>
        </div>
      `}
    `;

    container.querySelector('#ams-sep-start').onclick = async () => {
      const fd = new FormData();
      fd.append('mode', container.querySelector('#ams-sep-engine').value);
      await apiJson(`/projects/${encodeURIComponent(p.id)}/separate`, { method: 'POST', body: fd });
      const refreshed = await apiJson(`/projects/${encodeURIComponent(p.id)}`);
      const idx = projects.findIndex((x) => x.id === p.id);
      if (idx >= 0) projects[idx] = refreshed.project;
      renderWorkspace();
    };

    if (p.has_stems) {
      const playBtn = container.querySelector('#mix-play');
      const seek = container.querySelector('#mix-seek');
      const instVol = container.querySelector('#mix-inst-vol');
      const vocVol = container.querySelector('#mix-voc-vol');
      const timeLabel = container.querySelector('#mix-time');

      function ensureMixer() {
        if (!mixInst) {
          mixInst = new Audio(`${apiBase}/projects/${encodeURIComponent(p.id)}/media/instrumental`);
          mixVoc = new Audio(`${apiBase}/projects/${encodeURIComponent(p.id)}/media/vocals`);
          mixInst.ontimeupdate = () => {
            if (!mixInst) return;
            seek.value = mixInst.currentTime;
            timeLabel.textContent = `${fmtTime(mixInst.currentTime)} / ${fmtTime(mixInst.duration || p.duration_sec)}`;
          };
          mixInst.onended = () => { mixPlaying = false; playBtn.textContent = '▶ Abspielen'; };
        }
      }

      function applyVolumes() {
        container.querySelector('#mix-inst-val').textContent = instVol.value;
        container.querySelector('#mix-voc-val').textContent = vocVol.value;
        if (mixInst) mixInst.volume = Number(instVol.value) / 100;
        if (mixVoc) mixVoc.volume = Number(vocVol.value) / 100;
      }

      playBtn.onclick = async () => {
        ensureMixer();
        applyVolumes();
        if (mixPlaying) {
          mixInst.pause(); mixVoc.pause(); mixPlaying = false; playBtn.textContent = '▶ Abspielen';
        } else {
          mixVoc.currentTime = mixInst.currentTime;
          await Promise.all([mixInst.play(), mixVoc.play()]);
          mixPlaying = true; playBtn.textContent = '⏸ Pause';
        }
      };
      seek.oninput = () => {
        ensureMixer();
        const t = Number(seek.value);
        mixInst.currentTime = t; mixVoc.currentTime = t;
      };
      instVol.oninput = applyVolumes;
      vocVol.oninput = applyVolumes;
      container.querySelector('#mix-preset-full').onclick = () => { instVol.value = 100; vocVol.value = 100; applyVolumes(); };
      container.querySelector('#mix-preset-inst').onclick = () => { instVol.value = 100; vocVol.value = 0; applyVolumes(); };
      container.querySelector('#mix-preset-voc').onclick = () => { instVol.value = 0; vocVol.value = 100; applyVolumes(); };
    }
  }

  function renderLyricsTab(container, p) {
    const lst = p.lyrics_status || { status: 'none' };
    const busy = ['queued', 'processing'].includes(lst.status);

    container.innerHTML = `
      <div class="ams-box">
        <h3>Automatische Lyrics-Erkennung</h3>
        <div class="ams-row">
          <button type="button" id="ams-lyr-whisper" ${busy || !capabilities.ai_lyrics ? 'disabled' : ''}>✨ Per KI (Whisper) transkribieren</button>
          <button type="button" id="ams-lyr-lrclib" ${busy ? 'disabled' : ''}>🌐 In LRCLIB suchen</button>
          <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/lyrics.lrc">⬇ .LRC exportieren</a>
          <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/lyrics.srt">⬇ .SRT exportieren</a>
        </div>
        ${lst.status && lst.status !== 'none' ? `<p style="margin:8px 0 0"><small>${lst.stage || ''} · ${lst.message || ''}</small></p>` : ''}
      </div>

      <div class="ams-box">
        <h3>⏱️ Live-Takt-Sync (Eigenen Songtext im Takt synchronisieren)</h3>
        <p class="muted">Füge unten deinen Songtext ein (eine Zeile pro Zeile, auch ohne Zeitstempel), drücke <strong>Takt-Sync starten</strong> und tippe beim Mitsingen auf <strong>„Zeile markieren“</strong> (oder <kbd>Leertaste</kbd>).</p>
        <audio id="ams-tap-audio" controls style="width:100%;margin-bottom:8px" src="${apiBase}/projects/${encodeURIComponent(p.id)}/media/original"></audio>
        <div class="ams-tap-box" id="ams-tap-box" hidden>
          <div class="ams-row" style="justify-content:space-between">
            <small>Aktuelle Zeile (<span id="ams-tap-counter">0/0</span>)</small>
            <button type="button" id="ams-tap-mark">⏱️ Zeile jetzt markieren (Leertaste)</button>
          </div>
          <div class="ams-tap-line" id="ams-tap-current">–</div>
          <div class="ams-tap-next" id="ams-tap-next"></div>
        </div>
        <div class="ams-row" style="margin-bottom:8px">
          <button type="button" id="ams-tap-start">▶ Takt-Sync starten</button>
          <button type="button" id="ams-tap-stop" hidden>⏹ Takt-Sync beenden</button>
        </div>
        <textarea id="ams-lrc-input" class="ams-lrc" placeholder="[00:12.50] Erste Zeile meines Songs&#10;[00:16.20] Zweite Zeile meines Songs&#10;&#10;Oder einfach reinen Text ohne Zeitstempel einfügen …">${linesToLrc(p.lyrics).replace(/</g, '&lt;')}</textarea>
        <div class="ams-row" style="margin-top:8px">
          <button type="button" id="ams-lyr-save">💾 Songtext speichern</button>
          <span id="ams-lyr-msg" style="font-size:13px"></span>
        </div>
      </div>
    `;

    const lrcArea = container.querySelector('#ams-lrc-input');
    const msgEl = container.querySelector('#ams-lyr-msg');
    tapAudio = container.querySelector('#ams-tap-audio');

    container.querySelector('#ams-lyr-whisper').onclick = async () => {
      const fd = new FormData(); fd.append('engine', 'whisper');
      await apiJson(`/projects/${encodeURIComponent(p.id)}/lyrics/auto`, { method: 'POST', body: fd });
      await loadProjects(p.id);
    };
    container.querySelector('#ams-lyr-lrclib').onclick = async () => {
      const fd = new FormData(); fd.append('engine', 'lrclib');
      await apiJson(`/projects/${encodeURIComponent(p.id)}/lyrics/auto`, { method: 'POST', body: fd });
      await loadProjects(p.id);
    };
    container.querySelector('#ams-lyr-save').onclick = async () => {
      msgEl.textContent = 'Speichere …';
      try {
        const res = await apiJson(`/projects/${encodeURIComponent(p.id)}/lyrics`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ lrc: lrcArea.value }),
        });
        p.lyrics = res.lyrics;
        p.lyrics_count = res.count;
        lrcArea.value = linesToLrc(res.lyrics);
        msgEl.textContent = `✅ ${res.count} Zeilen gespeichert.`;
        renderProjectList();
      } catch (err) {
        msgEl.textContent = 'Fehler: ' + err.message;
      }
    };

    // Tap-Sync logic
    const tapBox = container.querySelector('#ams-tap-box');
    const tapStart = container.querySelector('#ams-tap-start');
    const tapStop = container.querySelector('#ams-tap-stop');
    const tapMark = container.querySelector('#ams-tap-mark');
    const tapCur = container.querySelector('#ams-tap-current');
    const tapNext = container.querySelector('#ams-tap-next');
    const tapCounter = container.querySelector('#ams-tap-counter');

    function updateTapDisplay() {
      tapCounter.textContent = `${Math.min(tapIndex + 1, tapLines.length)} / ${tapLines.length}`;
      tapCur.textContent = tapLines[tapIndex]?.text || 'Alle Zeilen markiert! Jetzt unten speichern.';
      tapNext.textContent = tapLines[tapIndex + 1] ? ('Nächste: ' + tapLines[tapIndex + 1].text) : '';
    }

    function stampCurrentLine() {
      if (tapIndex >= tapLines.length) return;
      const now = Math.round((tapAudio.currentTime || 0) * 100) / 100;
      tapLines[tapIndex].time = now;
      if (tapIndex > 0) tapLines[tapIndex - 1].end = Math.max(tapLines[tapIndex - 1].time + 0.5, now);
      tapLines[tapIndex].end = now + 4.0;
      tapIndex++;
      lrcArea.value = linesToLrc(tapLines);
      updateTapDisplay();
    }

    function onTapKey(ev) {
      if (tapBox.hidden) return;
      if (ev.code === 'Space' && document.activeElement !== lrcArea) {
        ev.preventDefault();
        stampCurrentLine();
      }
    }

    tapStart.onclick = () => {
      const raw = lrcArea.value.split(/\r?\n/)
        .map((ln) => ln.replace(/\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]/g, '').trim())
        .filter(Boolean);
      if (!raw.length) {
        msgEl.textContent = 'Bitte zuerst Songtext-Zeilen in das Textfeld einfügen.';
        return;
      }
      tapLines = raw.map((text, i) => ({ time: i * 4, end: (i + 1) * 4, text }));
      tapIndex = 0;
      tapBox.hidden = false;
      tapStart.hidden = true;
      tapStop.hidden = false;
      updateTapDisplay();
      tapAudio.currentTime = 0;
      tapAudio.play();
      window.addEventListener('keydown', onTapKey);
    };

    tapStop.onclick = () => {
      tapBox.hidden = true;
      tapStart.hidden = false;
      tapStop.hidden = true;
      tapAudio.pause();
      window.removeEventListener('keydown', onTapKey);
    };

    tapMark.onclick = stampCurrentLine;
  }

  function renderVideoTab(container, p) {
    const rst = p.render_status || { status: 'none' };
    const busy = ['queued', 'processing'].includes(rst.status);

    const rendersHtml = (p.renders || []).map((r) => `
      <div class="ams-render-card">
        <video controls preload="metadata" src="${apiBase}/projects/${encodeURIComponent(p.id)}/renders/${encodeURIComponent(r.id)}.mp4"></video>
        <div>
          <strong>${(r.title || p.title).replace(/</g, '&lt;')}</strong>
          <div style="font-size:12px;color:#64748b;margin:4px 0">
            Format: <strong>${r.aspect}</strong> · Audio: <strong>${r.audio_mode}</strong> · Dauer: ${fmtTime(r.duration)} · ${(r.size_bytes / 1024 / 1024).toFixed(1)} MB
          </div>
          <div class="ams-row" style="margin-top:8px">
            <a class="button" href="${apiBase}/projects/${encodeURIComponent(p.id)}/renders/${encodeURIComponent(r.id)}.mp4?download=1">⬇ MP4 herunterladen</a>
            ${r.published_video_id
              ? `<a class="button" href="${prefix}/watch/${encodeURIComponent(r.published_video_id)}">✅ Im Kanal ansehen</a>`
              : `<button type="button" class="ams-pub-btn" data-rid="${r.id}" data-vis="private">📺 Als Entwurf (Privat) in Kanal</button>
                 <button type="button" class="ams-pub-btn" data-rid="${r.id}" data-vis="public">🚀 Direkt öffentlich posten</button>`}
          </div>
        </div>
      </div>
    `).join('');

    container.innerHTML = `
      <div class="ams-box">
        <h3>🎬 Lyric-Video / Karaoke-Video / Short-Teaser rendern</h3>
        <div class="ams-grid2">
          <label>Format
            <select id="rnd-aspect">
              <option value="16:9">16:9 Musikvideo (HD 1280×720)</option>
              <option value="9:16">9:16 SAL Short / TikTok / Reels (720×1280)</option>
              <option value="1:1">1:1 Quadrat Social-Teaser (1080×1080)</option>
            </select>
          </label>
          <label>Audiospur
            <select id="rnd-audio">
              <option value="original">Original-Song (Lyric Video)</option>
              <option value="instrumental" ${p.has_stems ? '' : 'disabled'}>Nur Instrumental (Karaoke-Video)${p.has_stems ? '' : ' – erst Stems trennen'}</option>
              <option value="vocals" ${p.has_stems ? '' : 'disabled'}>Nur Gesang / Acapella${p.has_stems ? '' : ' – erst Stems trennen'}</option>
            </select>
          </label>
          <label>Design-Theme
            <select id="rnd-theme">
              <option value="cover_blur" ${p.has_cover ? 'selected' : ''}>Cover-Blur Glow (mit Artwork)</option>
              <option value="neon" ${!p.has_cover ? 'selected' : ''}>Neon Stage (Dunkelblau)</option>
              <option value="sunset">Sunset Studio (Violett)</option>
              <option value="minimal">Minimal Clean (Slate)</option>
            </select>
          </label>
          <label>Schriftgröße
            <select id="rnd-font">
              <option value="small">Kompakt</option>
              <option value="medium" selected>Standard</option>
              <option value="large">Groß (für Shorts/Karaoke)</option>
            </select>
          </label>
          <label>Akzentfarbe (Visualizer &amp; Artist)
            <input type="color" id="rnd-accent" value="#38bdf8" style="height:38px">
          </label>
          <label>Teaser / Ausschnitt (Sekunden – leer = ganzer Song)
            <div class="ams-row">
              <input type="number" id="rnd-start" min="0" step="1" placeholder="Start (0)" style="width:95px">
              <span>bis</span>
              <input type="number" id="rnd-end" min="0" step="1" placeholder="Ende" style="width:95px">
              <button type="button" id="rnd-hook30">30s Hook</button>
            </div>
          </label>
        </div>
        <div class="ams-row" style="margin:12px 0">
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="rnd-vis" checked style="width:auto"> Live-Audio-Visualizer (Wellenform)</label>
          <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="rnd-next" checked style="width:auto"> Nächste Textzeile vorschauen</label>
        </div>
        <button type="button" id="ams-render-start" ${busy ? 'disabled' : ''}>${busy ? 'Video wird gerendert …' : '🎬 Lyric-Video jetzt rendern'}</button>
        ${rst.status && rst.status !== 'none' ? `
          <div class="ams-progress"><span style="width:${rst.progress || 0}%"></span></div>
          <small>${rst.stage || ''} · ${rst.message || ''}</small>
        ` : ''}
      </div>

      <div class="ams-box">
        <h3>Gerenderte Videos (${p.renders?.length || 0})</h3>
        ${rendersHtml || '<p class="muted">Noch kein Lyric-Video für diesen Song gerendert.</p>'}
      </div>
    `;

    container.querySelector('#rnd-hook30').onclick = () => {
      const start = Math.max(0, Math.floor((p.duration_sec || 90) * 0.25));
      container.querySelector('#rnd-start').value = start;
      container.querySelector('#rnd-end').value = start + 30;
      container.querySelector('#rnd-aspect').value = '9:16';
    };

    container.querySelector('#ams-render-start').onclick = async () => {
      const payload = {
        aspect: container.querySelector('#rnd-aspect').value,
        audio_mode: container.querySelector('#rnd-audio').value,
        theme: container.querySelector('#rnd-theme').value,
        font_scale: container.querySelector('#rnd-font').value,
        accent: container.querySelector('#rnd-accent').value,
        visualizer: container.querySelector('#rnd-vis').checked,
        show_next_line: container.querySelector('#rnd-next').checked,
        clip_start: Number(container.querySelector('#rnd-start').value || 0),
        clip_end: Number(container.querySelector('#rnd-end').value || 0),
      };
      await apiJson(`/projects/${encodeURIComponent(p.id)}/render`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      await loadProjects(p.id);
    };

    container.querySelectorAll('.ams-pub-btn').forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        const orig = btn.textContent;
        btn.textContent = 'Veröffentliche …';
        try {
          const res = await apiJson(`/projects/${encodeURIComponent(p.id)}/renders/${encodeURIComponent(btn.dataset.rid)}/publish`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ visibility: btn.dataset.vis }),
          });
          if (res.watch_url) {
            await loadProjects(p.id);
          }
        } catch (err) {
          alert('Veröffentlichung fehlgeschlagen: ' + err.message);
          btn.disabled = false;
          btn.textContent = orig;
        }
      };
    });
  }

  async function loadProjects(keepId = null) {
    try {
      const data = await apiJson('/projects');
      projects = data.projects || [];
      capabilities = data.capabilities || capabilities;
      engines = data.engines || engines;
      channelVideoSelect.replaceChildren(new Option('Kein Kanalvideo (Upload nutzen)', ''));
      for (const v of data.channel_videos || []) {
        channelVideoSelect.append(new Option(v.title, v.id));
      }
      if (keepId && projects.some((p) => p.id === keepId)) selectedId = keepId;
      else if (!selectedId || !projects.some((p) => p.id === selectedId)) selectedId = projects[0]?.id || null;
      renderProjectList();
      renderWorkspace();
    } catch (err) {
      workspaceEl.innerHTML = `<p style="color:#b91c1c">Music Studio konnte nicht geladen werden: ${err.message}</p>`;
    }
  }

  root.querySelector('#ams-new-btn').onclick = () => {
    createForm.reset();
    createForm.elements.artist_name.value = defaultArtist;
    createErr.textContent = '';
    createDialog.showModal();
  };
  root.querySelector('#ams-create-cancel').onclick = () => createDialog.close();
  createForm.onsubmit = async (ev) => {
    ev.preventDefault();
    const submitBtn = root.querySelector('#ams-create-submit');
    submitBtn.disabled = true;
    createErr.textContent = 'Lade hoch & analysiere Audio …';
    try {
      const fd = new FormData(createForm);
      const res = await apiJson('/projects', { method: 'POST', body: fd });
      createDialog.close();
      await loadProjects(res.project?.id);
    } catch (err) {
      createErr.textContent = err.message;
    } finally {
      submitBtn.disabled = false;
    }
  };

  loadProjects();
})();
