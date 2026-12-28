/* ================================================================
   SAL AI Studio (Audacity-Style Multi-Track Vocal DAW)
   ================================================================ */
(() => {
  const sidebarButtons = [...document.querySelectorAll(".sidebar-item[data-view]")];
  const generatorView = $("#generatorView");
  const dawView = $("#dawView");
  if (!generatorView || !dawView) return;

  // ---- DOM references ----
  const elTitle = $("#dawProjectTitle");
  const elBadges = $("#dawMetaBadges");
  const elStatus = $("#dawStatusBar");
  const elBusyBar = $("#dawBusyBar");
  const elBusyText = $("#dawBusyText");
  const elBusyTimer = $("#dawBusyTimer");
  const elSongSelect = $("#dawSongSelect");
  const elProjectSelect = $("#dawProjectSelect");
  const elFileInput = $("#dawFileInput");
  const elSeparateBtn = $("#dawSeparateBtn");
  const elMasterToggleBtn = $("#dawMasterToggleBtn");
  const elAnalyzeMixBtn = $("#dawAnalyzeMixBtn");
  const elHistoryBtn = $("#dawHistoryBtn");
  const elAnalysisDlg = $("#dawAnalysisDlg");
  const elAnalysisBody = $("#dawAnalysisBody");
  const elAnPdfBtn = $("#dawAnPdfBtn");
  const elAnShareBtn = $("#dawAnShareBtn");
  const elAnUnshareBtn = $("#dawAnUnshareBtn");
  const elAnShareBox = $("#dawAnShareBox");
  const elAnShareUrl = $("#dawAnShareUrl");
  const elAnCopyBtn = $("#dawAnCopyBtn");
  const elHistoryDlg = $("#dawHistoryDlg");
  const elHistTabAn = $("#dawHistTabAn");
  const elHistTabLinks = $("#dawHistTabLinks");
  const elHistAnPanel = $("#dawHistAnPanel");
  const elHistLinksPanel = $("#dawHistLinksPanel");
  const elHistStatus = $("#dawHistStatus");
  let currentAnalysisItem = null;
  const elShareDemoBtn = $("#dawShareDemoBtn");
  const elSaveLibBtn = $("#dawSaveLibBtn");
  const elDownloadBtn = $("#dawDownloadBtn");
  const elChorusMode = $("#dawChorusMode");
  const btnOrigChorusOnly = $("#dawOrigChorusOnlyBtn");
  const btnUserChorusOnly = $("#dawUserChorusOnlyBtn");
  const btnApplyImprovements = $("#dawAnApplyImprovementsBtn");
  const elApplyImpStatus = $("#dawAnApplyStatus");
  let origVoxChorusOnly = false;
  let userVoxChorusOnly = false;
  let chorusIntervals = [];

  async function ensureChorusIntervals() {
    if (!project?.id) return [];
    if (chorusIntervals.length) return chorusIntervals;
    try {
      const res = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/chorus-curve`);
      chorusIntervals = res.intervals || [];
    } catch { chorusIntervals = []; }
    return chorusIntervals;
  }

  function updateChorusOnlyButtons() {
    if (btnOrigChorusOnly) {
      btnOrigChorusOnly.classList.toggle("active", origVoxChorusOnly);
      btnOrigChorusOnly.setAttribute("aria-pressed", String(origVoxChorusOnly));
      btnOrigChorusOnly.textContent = origVoxChorusOnly ? "🎵 Nur im Chorus: AN" : "🎵 Nur im Chorus laut";
    }
    if (btnUserChorusOnly) {
      btnUserChorusOnly.classList.toggle("active", userVoxChorusOnly);
      btnUserChorusOnly.setAttribute("aria-pressed", String(userVoxChorusOnly));
      btnUserChorusOnly.textContent = userVoxChorusOnly ? "🎵 Nur im Chorus: AN" : "🎵 Nur im Chorus laut";
    }
  }

  btnOrigChorusOnly?.addEventListener("click", async () => {
    origVoxChorusOnly = !origVoxChorusOnly;
    updateChorusOnlyButtons();
    if (origVoxChorusOnly) {
      const ivs = await ensureChorusIntervals();
      setStatus(`🎵 Original-Vocals: Nur im Chorus laut aktiviert (${ivs.length} Chorus-Bereiche erkannt — Verse werden ausgeblendet).`);
    } else {
      setStatus("Original-Vocals: Normale Lautstärke über den gesamten Song.");
    }
  });

  btnUserChorusOnly?.addEventListener("click", async () => {
    userVoxChorusOnly = !userVoxChorusOnly;
    updateChorusOnlyButtons();
    if (userVoxChorusOnly) {
      const ivs = await ensureChorusIntervals();
      setStatus(`🎵 Meine Stimme: Nur im Chorus laut aktiviert (${ivs.length} Chorus-Bereiche erkannt).`);
    } else {
      setStatus("Meine Stimme: Normale Lautstärke über den gesamten Song.");
    }
  });

  btnApplyImprovements?.addEventListener("click", async () => {
    if (!project?.id) return;
    btnApplyImprovements.disabled = true;
    if (elApplyImpStatus) elApplyImpStatus.textContent = "⚡ Wende KI-Timing-Sync, geglättetes GPU-Auto-Tune, seidige Höhen & Mastering an …";
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/apply-improvements`, {
        method: "POST",
      });
      // Empfohlene Mixer- & Mastering-Werte übernehmen
      const rec = updated.recommended_mix || {};
      if (elOffsetMs && rec.offset_ms !== undefined) elOffsetMs.value = Math.round(rec.offset_ms);
      if (typeof applyMastering !== "undefined") {
        applyMastering = true;
        if (elMasterToggleBtn) {
          elMasterToggleBtn.classList.add("active");
          elMasterToggleBtn.setAttribute("aria-pressed", "true");
          elMasterToggleBtn.textContent = "🎚️ KI-Mastering: AN";
        }
      }
      const origSlider = document.querySelector('[data-gain="origVocals"]');
      if (origSlider && rec.orig_vox_gain !== undefined) {
        origSlider.value = String(Math.round(rec.orig_vox_gain * 100));
        origSlider.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (typeof loadProject === "function") await loadProject(updated);
      if (elApplyImpStatus) elApplyImpStatus.textContent = `✓ Umgesetzt: ${(updated.applied_improvements || []).join(" · ")} — aktualisiere Analyse …`;
      // Direkt Analyse neu berechnen, damit das neue Ergebnis sichtbar wird
      if (elAnalyzeMixBtn) elAnalyzeMixBtn.click();
    } catch (err) {
      if (elApplyImpStatus) elApplyImpStatus.textContent = `⚠ ${err.message}`;
    } finally {
      btnApplyImprovements.disabled = false;
    }
  });

  const btnPause = $("#dawPauseBtn");
  const btnPlay = $("#dawPlayBtn");
  const btnStop = $("#dawStopBtn");
  const btnStart = $("#dawStartBtn");
  const btnEnd = $("#dawEndBtn");
  const btnRec = $("#dawRecBtn");
  const btnLoop = $("#dawLoopBtn");
  const elTimeCur = $("#dawTimeCur");
  const elTimeDur = $("#dawTimeDur");

  const btnZoomIn = $("#dawZoomInBtn");
  const btnZoomOut = $("#dawZoomOutBtn");
  const btnZoomFit = $("#dawZoomFitBtn");
  const elMicSelect = $("#dawMicSelect");
  const elOffsetMs = $("#dawOffsetMs");
  const elMicMeter = $("#dawMicMeterFill");
  const elOutMeter = $("#dawOutMeterFill");
  const btnQuickAiFx = $("#dawQuickAiFxBtn");
  const btnQuickAiMix = $("#dawQuickAiMixBtn");
  const btnAutoSync = $("#dawAutoSyncBtn");
  const elModelStatus = $("#dawModelStatus");
  const btnInstallModels = $("#dawInstallModelsBtn");
  const btnReseparate = $("#dawReseparateBtn");

  // Lyrics teleprompter
  const elLyricsSource = $("#dawLyricsSource");
  const elLyricsPrev = $("#dawLyricsPrev");
  const elLyricsCur = $("#dawLyricsCur");
  const elLyricsNext = $("#dawLyricsNext");
  const btnDetectLyrics = $("#dawDetectLyricsBtn");
  const btnEditLyrics = $("#dawEditLyricsBtn");
  const elLyricsEditorWrap = $("#dawLyricsEditorWrap");
  const elLyricsTextarea = $("#dawLyricsTextarea");
  const btnSaveLyrics = $("#dawSaveLyricsBtn");
  const btnCancelLyrics = $("#dawCancelLyricsBtn");

  const elRulerScroll = $("#dawRulerScroll");
  const elTracksScroll = $("#dawTracksScroll");
  const elTracksInner = $("#dawTracksInner");
  const elPlayhead = $("#dawPlayhead");
  const rulerCanvas = $("#dawRulerCanvas");
  const waveCanvases = {
    userVocal: $("#dawWaveUser"),
    userVocal2: $("#dawWaveUser2"),
    origVocals: $("#dawWaveOrigVox"),
    instrumental: $("#dawWaveInst"),
  };

  const elGapsBar = $("#dawGapsBar");
  const elGapsList = $("#dawGapsList");
  const elUserClipHeader = $("#dawUserClipHeader");
  const elUser2ClipHeader = $("#dawUser2ClipHeader");
  const elOrigVoxClipHeader = $("#dawOrigVoxClipHeader");
  const elInstClipHeader = $("#dawInstClipHeader");
  const btnArm1 = $("#dawArm1Btn");
  const btnArm2 = $("#dawArm2Btn");
  const btnClearRec = $("#dawClearRecBtn");
  const btnClearRec2 = $("#dawClearRec2Btn");
  const btnOpenFxPanel = $("#dawOpenFxPanelBtn");
  const elAbRow = $("#dawAbRow");
  const btnAbFx = $("#dawAbFxBtn");
  const btnAbRaw = $("#dawAbRawBtn");
  const elAb2Row = $("#dawAb2Row");
  const btnAb2Fx = $("#dawAb2FxBtn");
  const btnAb2Raw = $("#dawAb2RawBtn");

  const elAiRecBadge = $("#dawAiRecBadge");
  const elAiSliderMarker = $("#dawAiSliderMarker");
  const btnApplyRecInline = $("#dawApplyRecInlineBtn");
  const elFxSummary = $("#dawFxSummary");
  const btnRunAutoFx = $("#dawRunAutoFxBtn");
  const btnRunCustomFx = $("#dawRunCustomFxBtn");
  const elMixHeadline = $("#dawMixHeadline");
  const elMixReason = $("#dawMixReason");
  const btnApplyMixRec = $("#dawApplyMixRecBtn");
  const elMixPresets = $("#dawMixPresets");

  // FX sliders
  const fxAutotune = $("#fxAutotune");
  const fxKeyRoot = $("#fxKeyRoot");
  const fxKeyMode = $("#fxKeyMode");
  const fxEchoMix = $("#fxEchoMix");
  const fxDelayMs = $("#fxDelayMs");
  const fxReverbMix = $("#fxReverbMix");
  const fxReverbDecay = $("#fxReverbDecay");
  const fxEqPres = $("#fxEqPres");
  const fxEqAir = $("#fxEqAir");
  const fxMudCut = $("#fxMudCut");
  const fxNoiseGate = $("#fxNoiseGate");
  const fxVocalRider = $("#fxVocalRider");
  const fxDeesser = $("#fxDeesser");
  const fxWarmth = $("#fxWarmth");
  const fxDoubler = $("#fxDoubler");
  const fxSidechain = $("#fxSidechain");
  const fxAutoSync = $("#fxAutoSync");

  // ---- State ----
  const HEADER_W = 205;
  let audioCtx = null;
  let masterAnalyser = null;
  let project = null;
  let buffers = {
    instrumental: null,
    origVocals: null,
    userVocalRaw: null,
    userVocalFx: null,
    userVocal2Raw: null,
    userVocal2Fx: null,
  };
  let trackState = {
    userVocal: { gain: 1.0, pan: 0.0, mute: false, solo: false },
    userVocal2: { gain: 1.0, pan: 0.0, mute: false, solo: false },
    origVocals: { gain: 1.0, pan: 0.0, mute: false, solo: false },
    instrumental: { gain: 1.0, pan: 0.0, mute: false, solo: false },
  };
  let armedRecTrack = 1; // 1 = Audio 1 (Hauptspur), 2 = Audio 2 (Chorus / Overdub)
  let useFxVocal = true;
  let useFxVocal2 = true;
  let applyMastering = true;
  let duration = 0;
  let cursorSec = 0;
  let pxPerSec = 14;
  let loopEnabled = false;
  let isPlaying = false;
  let isRecording = false;
  let playStartCtxTime = 0;
  let playStartOffset = 0;
  let activeNodes = {};
  let rafId = 0;

  // Mic recording state
  let micStream = null;
  let micSource = null;
  let micAnalyser = null;
  let micProcessor = null;
  let micSilentGain = null;
  let recChunks = [];
  let recSampleRate = 44100;
  let recStartOffsetSec = 0;
  let livePeaks = [];
  let liveDrawnCount = 0;
  let pendingUploadFile = null;

  // ---- Helpers ----
  let busyInterval = 0;
  let busyStartedAt = 0;
  function setBusy(active, label = "") {
    clearInterval(busyInterval);
    if (!active) {
      elBusyBar.hidden = true;
      return;
    }
    busyStartedAt = Date.now();
    elBusyText.textContent = label || "Arbeite …";
    elBusyTimer.textContent = "0:00";
    elBusyBar.hidden = false;
    busyInterval = setInterval(() => {
      const sec = Math.floor((Date.now() - busyStartedAt) / 1000);
      elBusyTimer.textContent = `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
    }, 500);
  }

  function setStatus(text, kind = "") {
    elStatus.textContent = text;
    elStatus.className = "daw-status-bar" + (kind ? ` ${kind}` : "");
  }

  function fmtTimecode(sec) {
    if (!isFinite(sec) || sec < 0) sec = 0;
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    const d = Math.floor((sec % 1) * 10);
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${d}`;
  }

  function ensureAudioCtx() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new Ctx();
      masterAnalyser = audioCtx.createAnalyser();
      masterAnalyser.fftSize = 256;
      masterAnalyser.connect(audioCtx.destination);
    }
    if (audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return audioCtx;
  }

  function effectiveGain(name) {
    const anySolo = Object.values(trackState).some((t) => t.solo);
    const st = trackState[name];
    if (st.mute) return 0;
    if (anySolo && !st.solo) return 0;
    return st.gain;
  }

  function updateLiveTrackGains() {
    if (!audioCtx) return;
    const now = audioCtx.currentTime;
    for (const key of ["userVocal", "userVocal2", "origVocals", "instrumental"]) {
      const node = activeNodes[key];
      if (!node) continue;
      node.gainNode.gain.setTargetAtTime(effectiveGain(key), now, 0.015);
      if (node.panNode) node.panNode.pan.setTargetAtTime(trackState[key].pan, now, 0.015);
    }
  }

  function activeUserBuffer() {
    if (useFxVocal && buffers.userVocalFx) return buffers.userVocalFx;
    return buffers.userVocalRaw;
  }

  function activeUser2Buffer() {
    if (useFxVocal2 && buffers.userVocal2Fx) return buffers.userVocal2Fx;
    return buffers.userVocal2Raw;
  }

  function setArmedTrack(num) {
    armedRecTrack = num === 2 ? 2 : 1;
    btnArm1.classList.toggle("active", armedRecTrack === 1);
    btnArm1.setAttribute("aria-pressed", String(armedRecTrack === 1));
    btnArm2.classList.toggle("active", armedRecTrack === 2);
    btnArm2.setAttribute("aria-pressed", String(armedRecTrack === 2));
  }

  // ---- Sidebar View Switcher ----
  function switchAppView(view) {
    const videoView = $("#videoView");
    const chatView = $("#chatView");
    const codingView = $("#codingView");
    const adminView = $("#adminView");
    const profileView = $("#profileView");
    const mediathekView = $("#mediathekView");
    const isChat = view === "chat";
    const isGen = view === "generator";
    const isStudio = view === "studio";
    const isVideo = view === "video";
    const isCoding = view === "coding";
    const isAdmin = view === "admin";
    const isProfile = view === "profile";
    const isMediathek = view === "mediathek";

    if (chatView) chatView.hidden = !isChat;
    generatorView.hidden = !isGen;
    dawView.hidden = !isStudio;
    if (videoView) videoView.hidden = !isVideo;
    if (codingView) codingView.hidden = !isCoding;
    if (adminView) adminView.hidden = !isAdmin;
    if (profileView) profileView.hidden = !isProfile;
    if (mediathekView) mediathekView.hidden = !isMediathek;

    const footerPlayer = $("#player");
    if (footerPlayer && !isGen) {
      try { if (typeof ws !== "undefined" && ws?.isPlaying?.()) ws.pause(); } catch {}
    }
    if (!isStudio) {
      if (isRecording) stopRecording();
      if (isPlaying) stopPlayback(false);
    }
    for (const btn of sidebarButtons) {
      const on = btn.dataset.view === view;
      btn.classList.toggle("active", on);
      if (on) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    }
    try { localStorage.setItem("sal_active_view", view); } catch {}
    if (isStudio) {
      refreshDawSongList();
      refreshDawProjects();
      refreshMicDevices();
      refreshModelStatus();
      requestAnimationFrame(() => {
        fitZoom();
        drawAllWaveforms();
        updatePlayheadUI();
      });
    }
    if (isVideo) window.onVideoStudioShown?.();
    if (isChat) window.onIntelligenceShown?.("chat");
    if (isCoding) window.onIntelligenceShown?.("coding");
    if (isAdmin) window.onAdminViewShown?.();
    if (isProfile) window.onProfileViewShown?.();
    if (isMediathek) window.onMediathekViewShown?.();
  }
  window.switchSalAppView = switchAppView;

  for (const btn of sidebarButtons) {
    btn.addEventListener("click", () => switchAppView(btn.dataset.view));
  }

  window.openInDawStudio = async (song) => {
    switchAppView("studio");
    await refreshDawSongList();
    if (song?.id) {
      elSongSelect.value = song.id;
      pendingUploadFile = null;
      await runSeparation();
    }
  };

  // ---- Load Songs & Saved Projects ----
  async function refreshDawSongList() {
    try {
      const list = await api("/api/songs");
      const done = list.filter((s) => s.status === "done" && s.file);
      const prev = elSongSelect.value;
      elSongSelect.replaceChildren(
        new Option(done.length ? "Song aus Bibliothek wählen …" : "Keine fertigen Songs in Bibliothek", ""),
        ...done.map((s) => new Option(s.title || s.caption.split(",")[0] || s.id, s.id)),
      );
      if (done.some((s) => s.id === prev)) elSongSelect.value = prev;
    } catch { /* ignore */ }
  }

  async function refreshDawProjects() {
    try {
      const list = await api("/api/daw/projects");
      const prev = project?.id || elProjectSelect.value;
      elProjectSelect.replaceChildren(
        new Option(list.length ? `Gespeicherte Projekte (${list.length})` : "Noch keine Studio-Projekte", ""),
        ...list.map((p) => new Option(`${p.title} (${fmtTimecode(p.duration)})`, p.id)),
      );
      if (list.some((p) => p.id === prev)) elProjectSelect.value = prev;
    } catch { /* ignore */ }
  }

  async function refreshMicDevices() {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const devs = await navigator.mediaDevices.enumerateDevices();
      const mics = devs.filter((d) => d.kind === "audioinput");
      if (!mics.length) return;
      const prev = elMicSelect.value;
      elMicSelect.replaceChildren(
        new Option("Standard-Mikrofon", ""),
        ...mics.map((m, i) => new Option(m.label || `Mikrofon ${i + 1}`, m.deviceId)),
      );
      if (mics.some((m) => m.deviceId === prev)) elMicSelect.value = prev;
    } catch { /* ignore */ }
  }

  let modelPollTimer = 0;
  async function refreshModelStatus() {
    try {
      const st = await api("/api/daw/models/status");
      const hasAiSep = st.audio_separator || st.demucs;
      const sepShort = st.audio_separator ? "KI: MDX-Net/RoFormer" : (st.demucs ? "KI: Demucs" : "Spektral-Fallback");
      const lyrShort = st.whisper ? " + Whisper" : "";
      elModelStatus.textContent = `${sepShort}${lyrShort}`;
      elModelStatus.title = `${st.active_separator_label} · Lyrics: ${st.active_lyrics_label}`;
      elModelStatus.classList.toggle("ready", hasAiSep);

      const inst = st.install || {};
      if (inst.running) {
        btnInstallModels.hidden = false;
        btnInstallModels.disabled = true;
        btnInstallModels.textContent = "⏳ Lädt …";
        if (inst.progress) setStatus(`⏳ ${inst.progress}`);
        clearTimeout(modelPollTimer);
        modelPollTimer = setTimeout(refreshModelStatus, 2500);
      } else {
        btnInstallModels.disabled = false;
        btnInstallModels.hidden = Boolean(st.audio_separator && st.whisper);
        btnInstallModels.textContent = st.audio_separator ? "⬇ Whisper-Lyrics laden" : "⬇ KI-Modelle laden";
        btnReseparate.hidden = !(project && hasAiSep && project.separation_mode === "dsp_spectral");
        if (inst.error) setStatus(`KI-Modell-Installation: ${inst.error}`, "error");
        else if (inst.done && inst.progress) setStatus(`✅ ${inst.progress}`);
      }
    } catch { /* ignore */ }
  }

  btnReseparate.addEventListener("click", async () => {
    if (!project) return;
    btnReseparate.disabled = true;
    setBusy(true, "🔄 Trenne Song erneut mit KI-Modell (UVR-MDX-NET / Demucs) — Aufnahmen bleiben erhalten …");
    setStatus("🔄 Trenne Song erneut mit KI-Modell (UVR-MDX-NET / Demucs) — deine Aufnahmen bleiben erhalten …");
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/reseparate`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      await loadProject(updated, true);
      btnReseparate.hidden = updated.separation_mode !== "dsp_spectral";
      setStatus("✅ Song erfolgreich mit dem KI-Modell neu getrennt!");
    } catch (err) {
      setStatus(`Neu-Trennung fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      btnReseparate.disabled = false;
    }
  });

  btnInstallModels.addEventListener("click", async () => {
    btnInstallModels.disabled = true;
    btnInstallModels.textContent = "⏳ Startet …";
    setStatus("Starte Download & Installation der KI-Modelle (UVR-MDX-NET + Faster-Whisper) …");
    try {
      await api("/api/daw/models/install", { method: "POST", body: JSON.stringify({}) });
      refreshModelStatus();
    } catch (err) {
      setStatus(`Installation fehlgeschlagen: ${err.message}`, "error");
      btnInstallModels.disabled = false;
    }
  });

  // ---- Decode Audio URL ----
  async function fetchAudioBuffer(url) {
    const ctx = ensureAudioCtx();
    const r = await fetch(url, { headers: { "X-Music-Request": "1" } });
    if (!r.ok) throw new Error(`Audiospur konnte nicht geladen werden (${r.status})`);
    const ab = await r.arrayBuffer();
    return ctx.decodeAudioData(ab);
  }

  // ---- Load Project into UI ----
  async function loadProject(proj, keepFaders = false) {
    stopPlayback(false);
    project = proj;
    elProjectSelect.value = proj.id;
    elTitle.textContent = `SAL AI Studio · ${proj.title}`;

    const a = proj.analysis || {};
    const sepLabels = {
      roformer_ai: "KI: BS-RoFormer",
      mdx_ai: "KI: UVR-MDX-NET",
      demucs_ai: "KI: Demucs",
      dsp_spectral: "Spektral-Fallback",
    };
    const sepLabel = sepLabels[proj.separation_mode] || "Spektral-Trennung";
    elBadges.innerHTML = [
      a.bpm ? `<span class="daw-badge">${esc(a.bpm)} BPM</span>` : "",
      a.key_label ? `<span class="daw-badge">${esc(a.key_label)}</span>` : "",
      `<span class="daw-badge ai">${esc(sepLabel)}</span>`,
    ].join("");

    elOrigVoxClipHeader.textContent = `${proj.title} – Original-Vocals.1`;
    elInstClipHeader.textContent = `${proj.title} – Instrumental.1`;

    // Sync FX form to detected song key/tempo
    if (a.key_root !== undefined) fxKeyRoot.value = String(a.key_root);
    if (a.key_mode) fxKeyMode.value = a.key_mode;
    if (a.bpm) {
      const dMs = Math.round((60000 / a.bpm) * 0.5);
      fxDelayMs.value = String(Math.max(80, Math.min(750, dMs)));
      $("#fxDelayVal").textContent = `${fxDelayMs.value} ms`;
    }

    setStatus("Lade Audiospuren in den Mehrspur-Editor …");
    const tasks = [
      fetchAudioBuffer(proj.tracks.instrumental).then((b) => { buffers.instrumental = b; }),
      fetchAudioBuffer(proj.tracks.vocals).then((b) => { buffers.origVocals = b; }),
    ];
    buffers.userVocalRaw = null;
    buffers.userVocalFx = null;
    buffers.userVocal2Raw = null;
    buffers.userVocal2Fx = null;
    if (proj.tracks.user_vocal_raw) {
      tasks.push(fetchAudioBuffer(proj.tracks.user_vocal_raw).then((b) => { buffers.userVocalRaw = b; }));
    }
    if (proj.tracks.user_vocal_fx) {
      tasks.push(fetchAudioBuffer(proj.tracks.user_vocal_fx).then((b) => { buffers.userVocalFx = b; }));
    }
    if (proj.tracks.user_vocal2_raw) {
      tasks.push(fetchAudioBuffer(proj.tracks.user_vocal2_raw).then((b) => { buffers.userVocal2Raw = b; }));
    }
    if (proj.tracks.user_vocal2_fx) {
      tasks.push(fetchAudioBuffer(proj.tracks.user_vocal2_fx).then((b) => { buffers.userVocal2Fx = b; }));
    }
    await Promise.all(tasks);

    duration = Math.max(
      buffers.instrumental?.duration || 0,
      buffers.origVocals?.duration || 0,
      buffers.userVocalRaw?.duration || 0,
      buffers.userVocal2Raw?.duration || 0,
      proj.duration || 0,
    );
    cursorSec = 0;
    elTimeDur.textContent = fmtTimecode(duration);
    elTimeCur.textContent = fmtTimecode(0);

    if (!keepFaders) {
      setTrackGainUI("instrumental", 100);
      setTrackGainUI("origVocals", 100);
      setTrackGainUI("userVocal", 100);
      setTrackGainUI("userVocal2", 100);
    }

    if (proj.recording_meta?.offset_ms !== undefined) {
      elOffsetMs.value = String(Math.round(proj.recording_meta.offset_ms));
    }

    if (proj.recording_meta?.chorus_mode && elChorusMode) {
      elChorusMode.value = proj.recording_meta.chorus_mode;
    }

    enableTransport(true);
    updateVocalFxUI();
    updateMixRecommendationUI();
    updateGapsUI();
    updateLyricsUI(0);
    refreshModelStatus();
    fitZoom();
    drawAllWaveforms();
    updatePlayheadUI();

    if (buffers.userVocalFx) {
      setStatus("Projekt geladen · KI-bearbeitete Stimme aktiv. Du kannst jetzt die Original-Vocals nach KI-Empfehlung herunterdrehen.");
    } else if (buffers.userVocalRaw) {
      setStatus("Aufnahme geladen · Klicke auf „✨ KI-Automatik anwenden“, um Auto-Tune, Echo & Hall passend zum Song anzuwenden.");
    } else {
      setStatus("Song erfolgreich in Instrumental & Original-Vocals zerlegt! Drücke ● (Aufnehmen), um über Kopfhörer einzusingen.");
    }
  }

  function enableTransport(ready) {
    for (const b of [btnPause, btnPlay, btnStop, btnStart, btnEnd, btnRec, btnLoop, elMasterToggleBtn, elAnalyzeMixBtn, elShareDemoBtn, elSaveLibBtn, elDownloadBtn]) {
      b.disabled = !ready;
    }
    const hasRec1 = Boolean(buffers.userVocalRaw);
    const hasRec2 = Boolean(buffers.userVocal2Raw);
    const hasAnyRec = hasRec1 || hasRec2;
    btnRunAutoFx.disabled = !hasAnyRec;
    btnRunCustomFx.disabled = !hasAnyRec;
    btnOpenFxPanel.disabled = !hasAnyRec;
    btnQuickAiFx.disabled = !hasAnyRec;
    btnAutoSync.disabled = !hasAnyRec;
    btnClearRec.hidden = !hasRec1;
    btnClearRec2.hidden = !hasRec2;
    btnApplyMixRec.disabled = !ready;
    btnQuickAiMix.disabled = !ready;
    btnDetectLyrics.disabled = !ready;
    btnEditLyrics.disabled = !ready;
  }

  function updateVocalFxUI() {
    const hasRaw = Boolean(buffers.userVocalRaw);
    const hasFx = Boolean(buffers.userVocalFx);
    const hasRaw2 = Boolean(buffers.userVocal2Raw);
    const hasFx2 = Boolean(buffers.userVocal2Fx);
    elAbRow.hidden = !hasFx;
    btnAbFx.classList.toggle("active", useFxVocal && hasFx);
    btnAbRaw.classList.toggle("active", !useFxVocal || !hasFx);
    elAb2Row.hidden = !hasFx2;
    btnAb2Fx.classList.toggle("active", useFxVocal2 && hasFx2);
    btnAb2Raw.classList.toggle("active", !useFxVocal2 || !hasFx2);

    if (hasFx2) {
      elUser2ClipHeader.textContent = useFxVocal2
        ? "Audio 2.1 · Chorus / 2. Spur (✨ KI-bearbeitet)"
        : "Audio 2.1 · Chorus / 2. Spur (Original-Aufnahme)";
    } else if (hasRaw2) {
      elUser2ClipHeader.textContent = "Audio 2.1 · Chorus / 2. Spur aufgenommen (bereit für ✨ KI-Überarbeitung)";
    } else {
      elUser2ClipHeader.textContent = "Audio 2.1 · 2. Spur für schnelle Chorus-Übergänge & Overdubs (Spur 1 läuft beim Einsingen mit!)";
    }

    if (hasFx && project?.fx) {
      elFxSummary.textContent = project.fx.summary || "KI-Vocal-Effekte wurden erfolgreich angewendet.";
      elUserClipHeader.textContent = useFxVocal
        ? "Audio 1.1 · Meine Stimme (✨ KI-bearbeitet: Auto-Tune, Echo, Hall & EQ)"
        : "Audio 1.1 · Meine Stimme (Original-Mikrofonaufnahme)";
      // Sync sliders to applied FX
      fxAutotune.value = String(Math.round((project.fx.autotune_strength ?? 0.65) * 100));
      $("#fxAtVal").textContent = `${fxAutotune.value} %`;
      fxKeyRoot.value = String(project.fx.key_root ?? 0);
      fxKeyMode.value = project.fx.key_mode || "major";
      fxEchoMix.value = String(Math.round((project.fx.echo_mix ?? 0.16) * 100));
      $("#fxEchoVal").textContent = `${fxEchoMix.value} %`;
      fxDelayMs.value = String(Math.round(project.fx.echo_delay_ms ?? 250));
      $("#fxDelayVal").textContent = `${fxDelayMs.value} ms`;
      fxReverbMix.value = String(Math.round((project.fx.reverb_mix ?? 0.22) * 100));
      $("#fxRevVal").textContent = `${fxReverbMix.value} %`;
      fxReverbDecay.value = String(Number(project.fx.reverb_decay ?? 1.5).toFixed(1));
      $("#fxRevDecVal").textContent = `${fxReverbDecay.value} s`;
      fxEqPres.value = String(Number(project.fx.eq_presence_db ?? 2.5).toFixed(1));
      $("#fxEqVal").textContent = `${Number(fxEqPres.value) >= 0 ? "+" : ""}${fxEqPres.value} dB`;
      if (fxEqAir) {
        fxEqAir.value = String(Number(project.fx.eq_air_db ?? 2.0).toFixed(1));
        if ($("#fxAirVal")) $("#fxAirVal").textContent = `${Number(fxEqAir.value) >= 0 ? "+" : ""}${fxEqAir.value} dB`;
      }
      if (fxMudCut) {
        fxMudCut.value = String(Number(project.fx.mud_cut_db ?? 2.0).toFixed(1));
        if ($("#fxMudVal")) $("#fxMudVal").textContent = `-${fxMudCut.value} dB`;
      }
      if (fxNoiseGate) {
        fxNoiseGate.value = String(Math.round((project.fx.noise_gate ?? 0.35) * 100));
        if ($("#fxGateVal")) $("#fxGateVal").textContent = `${fxNoiseGate.value} %`;
      }
      if (fxVocalRider) {
        fxVocalRider.value = String(Math.round((project.fx.vocal_rider ?? 0.55) * 100));
        if ($("#fxRiderVal")) $("#fxRiderVal").textContent = `${fxVocalRider.value} %`;
      }
      if (fxDeesser) {
        fxDeesser.value = String(Math.round((project.fx.deesser ?? 0.42) * 100));
        if ($("#fxDeessVal")) $("#fxDeessVal").textContent = `${fxDeesser.value} %`;
      }
      if (fxWarmth) {
        fxWarmth.value = String(Math.round((project.fx.warmth ?? 0.30) * 100));
        if ($("#fxWarmthVal")) $("#fxWarmthVal").textContent = `${fxWarmth.value} %`;
      }
      if (fxDoubler) {
        fxDoubler.value = String(Math.round((project.fx.doubler ?? 0.28) * 100));
        if ($("#fxDoublerVal")) $("#fxDoublerVal").textContent = `${fxDoubler.value} %`;
      }
      if (fxSidechain) {
        fxSidechain.value = String(Math.round((project.fx.fx_sidechain ?? 0.55) * 100));
        if ($("#fxSidechainVal")) $("#fxSidechainVal").textContent = `${fxSidechain.value} %`;
      }
    } else if (hasRaw) {
      elUserClipHeader.textContent = "Audio 1.1 · Meine Aufnahme (bereit für ✨ KI-Überarbeitung)";
      elFxSummary.textContent = "Aufnahme bereit! Klicke auf „✨ KI-Automatik anwenden“ für automatisches Auto-Tune, Echo, Hall & EQ passend zum Song.";
    } else {
      elUserClipHeader.textContent = "Audio 1.1 · Bereit zur Mikrofon-Aufnahme (● drücken — Song läuft normal auf Kopfhörern)";
      elFxSummary.textContent = "Nimm zuerst deine Stimme auf — danach passt die KI Auto-Tune, Tempo-Echo, Hall, EQ & Kompressor automatisch an Tonart und Tempo des Songs an.";
    }
    enableTransport(Boolean(project));
  }

  function updateGapsUI() {
    const gaps = project?.gaps || [];
    if (!gaps.length) {
      elGapsBar.hidden = true;
      elGapsList.replaceChildren();
      return;
    }
    elGapsBar.hidden = false;
    elGapsList.replaceChildren(
      ...gaps.map((g) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "daw-gap-pill";
        btn.innerHTML = `<strong>${fmtTimecode(g.start)}–${fmtTimecode(g.end)}</strong> <span>${esc(g.label)} · auf Spur 2 einsingen</span>`;
        btn.onclick = () => {
          if (isRecording) return; // Während der Aufnahme niemals unterbrechen!
          setArmedTrack(2);
          cursorSec = Math.max(0, Number(g.preroll ?? Math.max(0, g.start - 3)));
          updatePlayheadUI();
          // Sichtbereich zur Stelle scrollen
          elTracksScroll.scrollLeft = Math.max(0, cursorSec * pxPerSec - 80);
          setStatus(`🎯 Spur 2 (Chorus) scharfgeschaltet bei ${fmtTimecode(cursorSec)} (3 s Vorlauf vor ${fmtTimecode(g.start)}). Drücke jetzt ● Aufnehmen!`);
        };
        return btn;
      }),
    );
  }

  function updateMixRecommendationUI() {
    const rec = project?.mix_recommendation;
    if (!rec) {
      elAiRecBadge.hidden = true;
      elAiSliderMarker.hidden = true;
      btnApplyRecInline.hidden = true;
      elMixPresets.replaceChildren();
      return;
    }

    elMixHeadline.textContent = `🎛️ ${rec.headline}`;
    elMixReason.textContent = rec.reason;

    const pct = Math.max(0, Math.min(150, Number(rec.recommended_original_vocal_pct ?? 16)));
    elAiRecBadge.hidden = false;
    elAiRecBadge.title = rec.headline;
    elAiSliderMarker.hidden = false;
    elAiSliderMarker.style.left = `${(pct / 150) * 100}%`;
    elAiSliderMarker.title = `KI-Empfehlung: ${pct} % (${rec.recommended_original_vocal_db} dB)`;
    btnApplyRecInline.hidden = false;
    btnApplyRecInline.textContent = `✨ KI: auf ${pct} % senken`;

    elMixPresets.replaceChildren(
      ...(rec.presets || []).map((preset) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "daw-preset-btn" + (preset.id === "ai" ? " recommended" : "");
        btn.textContent = preset.label;
        btn.onclick = () => {
          setTrackGainUI("origVocals", preset.orig_vox_pct);
          setTrackGainUI("userVocal", preset.user_vox_pct);
          setTrackGainUI("instrumental", preset.inst_pct);
          setStatus(`Mix-Preset „${preset.label}“ angewendet (Original-Vocals: ${preset.orig_vox_pct} %).`);
        };
        return btn;
      }),
    );
  }

  function setTrackGainUI(track, pct) {
    const clamped = Math.max(0, Math.min(150, Math.round(pct)));
    trackState[track].gain = clamped / 100;
    const slider = document.querySelector(`.daw-gain[data-gain="${track}"]`);
    const out = document.querySelector(`.daw-fader-val[data-gain-val="${track}"]`);
    if (slider) slider.value = String(clamped);
    if (out) out.textContent = `${clamped}%`;
    updateLiveTrackGains();
  }

  // ---- Stem Separation ----
  async function runSeparation() {
    const songId = elSongSelect.value;
    if (!songId && !pendingUploadFile) {
      setStatus("Bitte zuerst einen Song aus der Bibliothek wählen oder eine Audiodatei hochladen.", "error");
      return;
    }
    elSeparateBtn.disabled = true;
    setBusy(true, "🎛️ KI zerlegt Song in Instrumental-Spur & Vocal-Spur und analysiert Tonart & Tempo …");
    setStatus("Zerlege Song in Instrumental-Spur & Vocal-Spur und analysiere Tonart & Tempo …");
    try {
      const fd = new FormData();
      if (pendingUploadFile) {
        fd.append("file", pendingUploadFile);
      } else {
        fd.append("song_id", songId);
      }
      const proj = await api("/api/daw/separate", { method: "POST", body: fd });
      pendingUploadFile = null;
      elFileInput.value = "";
      await refreshDawProjects();
      await loadProject(proj, false);
    } catch (err) {
      setStatus(`Fehler bei der Trennung: ${err.message}`, "error");
    } finally {
      setBusy(false);
      elSeparateBtn.disabled = false;
    }
  }

  elFileInput.addEventListener("change", () => {
    const f = elFileInput.files?.[0];
    if (!f) return;
    pendingUploadFile = f;
    elSongSelect.value = "";
    setStatus(`Datei „${f.name}“ ausgewählt — klicke auf „Spuren zerlegen“ oder wir starten direkt …`);
    runSeparation();
  });

  elSeparateBtn.addEventListener("click", runSeparation);

  elProjectSelect.addEventListener("change", async () => {
    const pid = elProjectSelect.value;
    if (!pid) return;
    setBusy(true, "📂 Lade gespeichertes Studio-Projekt & Audiospuren …");
    try {
      setStatus("Lade gespeichertes Studio-Projekt …");
      const proj = await api(`/api/daw/projects/${encodeURIComponent(pid)}`);
      await loadProject(proj, false);
    } catch (err) {
      setStatus(err.message, "error");
    } finally {
      setBusy(false);
    }
  });

  // ---- Multi-Track Synchronized Playback ----
  function stopPlaybackNodes() {
    for (const key of Object.keys(activeNodes)) {
      try { activeNodes[key].source.stop(); } catch {}
      try { activeNodes[key].source.disconnect(); } catch {}
    }
    activeNodes = {};
  }

  function startPlayback(fromSec = cursorSec, skipTrackNum = 0) {
    if (!project || duration <= 0) return;
    const ctx = ensureAudioCtx();
    stopPlaybackNodes();

    const offset = Math.max(0, Math.min(fromSec, Math.max(0, duration - 0.05)));
    playStartOffset = offset;
    playStartCtxTime = ctx.currentTime + 0.03;

    const scheduleTrack = (name, buf, extraOffsetSec = 0) => {
      if (!buf) return;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      const gainNode = ctx.createGain();
      gainNode.gain.value = effectiveGain(name);
      const panNode = ctx.createStereoPanner ? ctx.createStereoPanner() : null;
      if (panNode) {
        panNode.pan.value = trackState[name].pan;
        src.connect(panNode);
        panNode.connect(gainNode);
      } else {
        src.connect(gainNode);
      }
      gainNode.connect(masterAnalyser);

      const trackTime = offset - extraOffsetSec;
      if (trackTime >= 0) {
        if (trackTime < buf.duration) {
          src.start(playStartCtxTime, trackTime);
          activeNodes[name] = { source: src, gainNode, panNode };
        }
      } else {
        src.start(playStartCtxTime + (-trackTime), 0);
        activeNodes[name] = { source: src, gainNode, panNode };
      }
    };

    scheduleTrack("instrumental", buffers.instrumental, 0);
    scheduleTrack("origVocals", buffers.origVocals, 0);
    if (skipTrackNum !== 1) {
      const userBuf = activeUserBuffer();
      const userOffsetSec = (Number(elOffsetMs.value) || 0) / 1000;
      scheduleTrack("userVocal", userBuf, userOffsetSec);
    }
    if (skipTrackNum !== 2) {
      const user2Buf = activeUser2Buffer();
      const user2OffsetSec = (Number(project?.recording_meta?.offset2_ms) || 0) / 1000;
      scheduleTrack("userVocal2", user2Buf, user2OffsetSec);
    }

    isPlaying = true;
    btnPlay.classList.add("active");
    startRafLoop();
  }

  function pausePlayback() {
    if (isRecording) return; // Aufnahme niemals versehentlich durch Pause unterbrechen
    if (!isPlaying) return;
    cursorSec = currentPlaySec();
    stopPlaybackNodes();
    isPlaying = false;
    btnPlay.classList.remove("active");
    updatePlayheadUI();
  }

  function stopPlayback(resetToZero = true) {
    if (isRecording) {
      stopRecording();
      return;
    }
    stopPlaybackNodes();
    isPlaying = false;
    btnPlay.classList.remove("active");
    if (resetToZero) cursorSec = 0;
    elOutMeter.style.width = "0%";
    updatePlayheadUI();
  }

  function currentPlaySec() {
    if (!isPlaying || !audioCtx) return cursorSec;
    return Math.max(0, playStartOffset + (audioCtx.currentTime - playStartCtxTime));
  }

  // ---- Microphone Recording (Song plays normally on headphones!) ----
  function encodeWavMono16(chunks, sampleRate, prependSilenceSec = 0) {
    const silenceSamples = Math.max(0, Math.round(prependSilenceSec * sampleRate));
    let total = silenceSamples;
    for (const c of chunks) total += c.length;

    const buffer = new ArrayBuffer(44 + total * 2);
    const view = new DataView(buffer);
    const writeStr = (off, str) => { for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i)); };

    writeStr(0, "RIFF");
    view.setUint32(4, 36 + total * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // Mono
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, total * 2, true);

    let offset = 44 + silenceSamples * 2;
    for (const chunk of chunks) {
      for (let i = 0; i < chunk.length; i++) {
        const s = Math.max(-1, Math.min(1, chunk[i]));
        view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
        offset += 2;
      }
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  async function startRecording() {
    if (!project) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      setStatus("Mikrofon-Zugriff wird von diesem Browser nicht unterstützt (HTTPS oder localhost erforderlich).", "error");
      return;
    }

    try {
      const ctx = ensureAudioCtx();
      const deviceId = elMicSelect.value;
      const audioConstraints = {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      };
      if (deviceId) audioConstraints.deviceId = { exact: deviceId };

      micStream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
      refreshMicDevices();

      micSource = ctx.createMediaStreamSource(micStream);
      micAnalyser = ctx.createAnalyser();
      micAnalyser.fftSize = 256;
      micProcessor = ctx.createScriptProcessor(4096, 1, 1);
      // Stumm auf Destination verbinden, damit ScriptProcessor läuft OHNE dass die eigene Stimme als Echo zurückkommt
      micSilentGain = ctx.createGain();
      micSilentGain.gain.value = 0;

      recChunks = [];
      livePeaks = [];
      liveDrawnCount = 0;
      recSampleRate = ctx.sampleRate;
      recStartOffsetSec = cursorSec >= duration - 0.5 ? 0 : cursorSec;
      cursorSec = recStartOffsetSec;
      // Referenz auf window halten, damit Chrome/Edge den ScriptProcessor niemals mitten im Song per GC abbricht!
      window.__salDawRecProcessor = micProcessor;

      // Aufnahme-Canvas einmalig sauber vorbereiten (nicht 60x/Sek. neu skalieren)
      const targetRecCanvas = armedRecTrack === 2 ? waveCanvases.userVocal2 : waveCanvases.userVocal;
      drawWaveform(targetRecCanvas, armedRecTrack === 2 ? activeUser2Buffer() : activeUserBuffer(), "#9aa3c7", "#9aa3c7", null, true);

      micProcessor.onaudioprocess = (ev) => {
        if (!isRecording) return;
        const input = ev.inputBuffer.getChannelData(0);
        const copy = new Float32Array(input.length);
        copy.set(input);
        recChunks.push(copy);
        let pk = 0;
        for (let i = 0; i < input.length; i++) {
          const a = Math.abs(input[i]);
          if (a > pk) pk = a;
        }
        livePeaks.push(pk);
      };

      micSource.connect(micAnalyser);
      micAnalyser.connect(micProcessor);
      micProcessor.connect(micSilentGain);
      micSilentGain.connect(ctx.destination);

      isRecording = true;
      btnRec.classList.add("recording");
      const trkLabel = armedRecTrack === 2
        ? "Spur 2 (Chorus / Overdub — Spur 1 & Song laufen auf Kopfhörern mit!)"
        : "Spur 1 (Hauptstimme — Song läuft normal auf Kopfhörern)";
      setStatus(`🔴 Aufnahme läuft auf ${trkLabel}. Zum Beenden ■ Stopp drücken.`, "recording");

      // Beim Aufnehmen auf Spur 2 läuft Spur 1 normal mit (perfekt für schnelle Chorus-Übergänge!)
      startPlayback(recStartOffsetSec, armedRecTrack);
    } catch (err) {
      setStatus(`Mikrofon konnte nicht gestartet werden: ${err.message}`, "error");
      cleanupMic();
    }
  }

  function cleanupMic() {
    try { micProcessor?.disconnect(); } catch {}
    try { micAnalyser?.disconnect(); } catch {}
    try { micSource?.disconnect(); } catch {}
    try { micSilentGain?.disconnect(); } catch {}
    if (micStream) {
      for (const t of micStream.getTracks()) t.stop();
    }
    micProcessor = micAnalyser = micSource = micSilentGain = micStream = null;
    window.__salDawRecProcessor = null;
    elMicMeter.style.width = "0%";
  }

  async function stopRecording() {
    if (!isRecording) return;
    isRecording = false;
    btnRec.classList.remove("recording");
    stopPlaybackNodes();
    isPlaying = false;
    btnPlay.classList.remove("active");
    cleanupMic();

    if (!recChunks.length) {
      setStatus("Aufnahme war leer.", "error");
      return;
    }

    setStatus(`Speichere Aufnahme (Spur ${armedRecTrack}) und prüfe Timing & Gesangslücken per KI …`);
    try {
      const wavBlob = encodeWavMono16(recChunks, recSampleRate, recStartOffsetSec);
      const fd = new FormData();
      fd.append("file", wavBlob, `vocal_take_${armedRecTrack}.wav`);
      fd.append("offset_ms", String(armedRecTrack === 1 ? (Number(elOffsetMs.value) || 0) : 0));
      fd.append("track", String(armedRecTrack));

      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/recording`, {
        method: "POST",
        body: fd,
      });
      if (armedRecTrack === 1) useFxVocal = false;
      else useFxVocal2 = false;
      await loadProject(updated, true);
      const detMs = armedRecTrack === 1
        ? updated.recording_meta?.auto_detected_offset_ms
        : updated.recording_meta?.auto_detected_offset2_ms;
      const syncHint = detMs && Math.abs(detMs) >= 12
        ? ` KI-Timing-Sync: ${Math.round(detMs)} ms ausgeglichen.`
        : "";
      const gapCount = (updated.gaps || []).length;
      const gapHint = gapCount
        ? ` ⚠️ KI hat ${gapCount} offene Stelle(n)/Übergänge gefunden — du kannst sie oben direkt für Spur 2 anklicken!`
        : "";
      setStatus(`Spur ${armedRecTrack} gespeichert!${syncHint}${gapHint}`);
    } catch (err) {
      setStatus(`Aufnahme konnte nicht gespeichert werden: ${err.message}`, "error");
    }
  }

  // ---- AI Vocal FX ----
  async function runVocalFx(autoMode = true) {
    if (!project || !buffers.userVocalRaw) return;
    btnRunAutoFx.disabled = true;
    btnRunCustomFx.disabled = true;
    btnQuickAiFx.disabled = true;
    setBusy(true, autoMode
      ? "✨ KI berechnet Auto-Tune, Timing-Sync, Tempo-Echo, Hall & Vocal-EQ …"
      : "✨ Berechne angepasste Vocal-Effekte neu …");
    setStatus(autoMode
      ? "✨ KI analysiert deine Stimme & den Song und berechnet Auto-Tune, Tempo-Echo, Hall & EQ …"
      : "Berechne angepasste Vocal-Effekte neu …");
    try {
      const payload = autoMode
        ? { auto: true, auto_timing_sync: Boolean(fxAutoSync?.checked ?? true), chorus_mode: elChorusMode?.value || "fuse" }
        : {
            auto: false,
            auto_timing_sync: Boolean(fxAutoSync?.checked ?? true),
            chorus_mode: elChorusMode?.value || "fuse",
            autotune_strength: Number(fxAutotune.value) / 100,
            key_root: Number(fxKeyRoot.value),
            key_mode: fxKeyMode.value,
            echo_mix: Number(fxEchoMix.value) / 100,
            echo_delay_ms: Number(fxDelayMs.value),
            reverb_mix: Number(fxReverbMix.value) / 100,
            reverb_decay: Number(fxReverbDecay.value),
            eq_presence_db: Number(fxEqPres.value),
            eq_air_db: fxEqAir ? Number(fxEqAir.value) : undefined,
            mud_cut_db: fxMudCut ? Number(fxMudCut.value) : undefined,
            noise_gate: fxNoiseGate ? Number(fxNoiseGate.value) / 100 : undefined,
            vocal_rider: fxVocalRider ? Number(fxVocalRider.value) / 100 : undefined,
            deesser: fxDeesser ? Number(fxDeesser.value) / 100 : undefined,
            warmth: fxWarmth ? Number(fxWarmth.value) / 100 : undefined,
            doubler: fxDoubler ? Number(fxDoubler.value) / 100 : undefined,
            fx_sidechain: fxSidechain ? Number(fxSidechain.value) / 100 : undefined,
          };
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/ai-vocal-fx`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      useFxVocal = true;
      useFxVocal2 = true;
      await loadProject(updated, true);
      setStatus("✨ KI-Überarbeitung fertig! Hör dir das Ergebnis an und wende rechts die KI-Empfehlung für die Original-Vocals an.");
    } catch (err) {
      setStatus(`KI-Effekte fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      enableTransport(Boolean(project));
    }
  }

  function currentMixPayload(titleSuffix, saveToLibrary = false) {
    return {
      title: `${project.title} ${titleSuffix}`.trim(),
      inst_gain: effectiveGain("instrumental"),
      inst_pan: trackState.instrumental.pan,
      inst_mute: effectiveGain("instrumental") <= 0,
      orig_vox_gain: effectiveGain("origVocals"),
      orig_vox_pan: trackState.origVocals.pan,
      orig_vox_mute: effectiveGain("origVocals") <= 0,
      user_vox_gain: effectiveGain("userVocal"),
      user_vox_pan: trackState.userVocal.pan,
      user_vox_mute: effectiveGain("userVocal") <= 0,
      use_fx_vocal: useFxVocal,
      offset_ms: Number(elOffsetMs.value) || 0,
      user_vox2_gain: effectiveGain("userVocal2"),
      user_vox2_pan: trackState.userVocal2.pan,
      user_vox2_mute: effectiveGain("userVocal2") <= 0,
      use_fx_vocal2: useFxVocal2,
      offset2_ms: Number(project?.recording_meta?.offset2_ms) || 0,
      orig_vox_chorus_only: origVoxChorusOnly,
      user_vox_chorus_only: userVoxChorusOnly,
      chorus_mode: elChorusMode?.value || "fuse",
      apply_mastering: applyMastering,
      save_to_library: saveToLibrary,
    };
  }

  // ---- Export / Save Mix ----
  async function exportMix(saveToLibrary) {
    if (!project) return;
    const btn = saveToLibrary ? elSaveLibBtn : elDownloadBtn;
    btn.disabled = true;
    const mLabel = applyMastering ? "inkl. KI-Mastering (−14 LUFS)" : "ohne Mastering";
    setBusy(true, saveToLibrary
      ? `🎚️ Rendere Mixdown (${mLabel}) und speichere in Bibliothek …`
      : `🎚️ Rendere WAV-Mixdown (${mLabel}) …`);
    setStatus(saveToLibrary ? `Rendere Mixdown (${mLabel}) und speichere in deiner Bibliothek …` : `Rendere WAV-Mixdown (${mLabel}) …`);
    try {
      const body = currentMixPayload("(Studio Vocal Mix)", saveToLibrary);
      if (saveToLibrary) {
        const res = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/export`, {
          method: "POST",
          body: JSON.stringify(body),
        });
        setStatus(`✅ „${res.title}“ wurde in deiner Musik-Bibliothek gespeichert!`);
        if (typeof refresh === "function") refresh();
      } else {
        const resp = await fetch(`/api/daw/projects/${encodeURIComponent(project.id)}/export`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Music-Request": "1", "X-Lang": typeof LANG !== "undefined" ? LANG : "de" },
          body: JSON.stringify(body),
        });
        if (!resp.ok) throw new Error(`Export fehlgeschlagen (${resp.status})`);
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${project.title.replace(/[^\w\- ]+/g, "_")}_Studio_Mix.wav`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
        setStatus("✅ Studio-Mix als WAV heruntergeladen!");
      }
    } catch (err) {
      setStatus(`Export fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      btn.disabled = false;
    }
  }

  // ---- Audacity Timeline Ruler & Waveform Drawing ----
  function timelineWidthPx() {
    const viewW = Math.max(480, (elTracksScroll.clientWidth || 800) - HEADER_W);
    if (duration <= 0) return viewW;
    return Math.max(viewW, Math.ceil(duration * pxPerSec) + 40);
  }

  function fitZoom() {
    const viewW = Math.max(480, (elTracksScroll.clientWidth || 800) - HEADER_W - 24);
    if (duration > 0) {
      pxPerSec = Math.max(4, Math.min(80, viewW / duration));
    }
  }

  function drawRuler() {
    const w = timelineWidthPx();
    const h = 26;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    rulerCanvas.width = Math.round(w * dpr);
    rulerCanvas.height = Math.round(h * dpr);
    rulerCanvas.style.width = `${w}px`;
    const g = rulerCanvas.getContext("2d");
    g.scale(dpr, dpr);

    g.fillStyle = "#dfe3ec";
    g.fillRect(0, 0, w, h);
    g.strokeStyle = "#8a92a6";
    g.fillStyle = "#2b3242";
    g.font = "10px ui-monospace, Consolas, monospace";

    const step = pxPerSec < 8 ? 15 : pxPerSec < 18 ? 10 : pxPerSec < 36 ? 5 : 2;
    const maxSec = Math.max(duration, w / pxPerSec);
    for (let s = 0; s <= maxSec; s += step) {
      const x = Math.round(s * pxPerSec) + 0.5;
      g.beginPath();
      g.moveTo(x, h);
      g.lineTo(x, h - 10);
      g.stroke();
      const lbl = `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
      g.fillText(lbl, x + 3, 12);

      // Minor ticks
      const sub = step / 5;
      for (let m = 1; m < 5; m++) {
        const mx = Math.round((s + sub * m) * pxPerSec) + 0.5;
        g.beginPath();
        g.moveTo(mx, h);
        g.lineTo(mx, h - 5);
        g.stroke();
      }
    }
  }

  function drawWaveform(canvas, audioBuf, colorFill, colorStroke, liveArr = null, showGaps = false) {
    const w = timelineWidthPx();
    const h = 112;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;

    const g = canvas.getContext("2d");
    g.scale(dpr, dpr);
    g.fillStyle = "#ffffff";
    g.fillRect(0, 0, w, h);

    // KI-erkannte Lücken / schnelle Chorus-Übergänge als orange Markierung im Hintergrund
    if (showGaps && project?.gaps?.length) {
      for (const gap of project.gaps) {
        const gx = gap.start * pxPerSec;
        const gw = Math.max(4, (gap.end - gap.start) * pxPerSec);
        g.fillStyle = "rgba(245, 166, 35, 0.22)";
        g.fillRect(gx, 0, gw, h);
        g.fillStyle = "rgba(217, 119, 6, 0.85)";
        g.fillRect(gx, 0, gw, 3);
      }
    }

    // Audacity horizontal center & ±0.5 guide lines
    g.strokeStyle = "#e6eaf2";
    g.lineWidth = 1;
    for (const frac of [0.25, 0.5, 0.75]) {
      const y = Math.round(h * frac) + 0.5;
      g.beginPath();
      g.moveTo(0, y);
      g.lineTo(w, y);
      g.stroke();
    }
    g.strokeStyle = "#bcc5d8";
    g.beginPath();
    g.moveTo(0, h / 2 + 0.5);
    g.lineTo(w, h / 2 + 0.5);
    g.stroke();

    if (liveArr && liveArr.length) {
      const startX = recStartOffsetSec * pxPerSec;
      const secPerChunk = 4096 / recSampleRate;
      const mid = h / 2;
      g.fillStyle = "#d92638";
      for (let i = 0; i < liveArr.length; i++) {
        const x = startX + i * secPerChunk * pxPerSec;
        const amp = Math.max(1, liveArr[i] * (mid - 4));
        g.fillRect(x, mid - amp, Math.max(1.5, secPerChunk * pxPerSec), amp * 2);
      }
      return;
    }

    if (!audioBuf) return;
    const channels = Math.min(2, audioBuf.numberOfChannels);
    const clipW = Math.min(w, Math.ceil(audioBuf.duration * pxPerSec));
    const totalSamples = audioBuf.length;
    const samplesPerPx = Math.max(1, totalSamples / Math.max(1, clipW));

    for (let ch = 0; ch < channels; ch++) {
      const data = audioBuf.getChannelData(ch);
      const laneH = h / channels;
      const mid = laneH * ch + laneH * 0.5;
      const scaleY = laneH * 0.45;

      g.fillStyle = colorFill;
      for (let x = 0; x < clipW; x++) {
        const s0 = Math.floor(x * samplesPerPx);
        const s1 = Math.min(totalSamples, Math.floor((x + 1) * samplesPerPx));
        let minV = 0;
        let maxV = 0;
        const step = Math.max(1, Math.floor((s1 - s0) / 24));
        for (let i = s0; i < s1; i += step) {
          const v = data[i];
          if (v < minV) minV = v;
          if (v > maxV) maxV = v;
        }
        const yTop = mid - maxV * scaleY;
        const yBot = mid - minV * scaleY;
        g.fillRect(x, yTop, 1, Math.max(1, yBot - yTop));
      }
      if (channels === 2 && ch === 0) {
        g.strokeStyle = "#d2d8e8";
        g.beginPath();
        g.moveTo(0, laneH + 0.5);
        g.lineTo(w, laneH + 0.5);
        g.stroke();
      }
    }
  }

  function drawAllWaveforms() {
    drawRuler();
    const userBuf = activeUserBuffer();
    const user2Buf = activeUser2Buffer();
    const userColor = isRecording && armedRecTrack === 1 ? "#d92638" : (useFxVocal && buffers.userVocalFx ? "#2f6ad9" : "#4452c7");
    const user2Color = isRecording && armedRecTrack === 2 ? "#d92638" : (useFxVocal2 && buffers.userVocal2Fx ? "#1f8a5b" : "#3a7d68");
    drawWaveform(waveCanvases.userVocal, userBuf, userColor, userColor, isRecording && armedRecTrack === 1 ? livePeaks : null, true);
    drawWaveform(waveCanvases.userVocal2, user2Buf, user2Color, user2Color, isRecording && armedRecTrack === 2 ? livePeaks : null, true);
    drawWaveform(waveCanvases.origVocals, buffers.origVocals, "#4d5bd1", "#3441a8");
    drawWaveform(waveCanvases.instrumental, buffers.instrumental, "#5b6ad8", "#3e4cb5");
  }

  function updateLyricsUI(sec) {
    const lyr = project?.lyrics;
    const segs = lyr?.segments || [];
    const srcMap = {
      whisper_local: "Automatisch erkannt (Lokale Whisper-KI)",
      whisper_openai: "Automatisch erkannt (OpenAI Whisper)",
      ace_understand: "Automatisch erkannt (Lokale ACE-Step KI)",
      song_metadata: "Aus Song-Text geladen",
      manual: "Manuell bearbeitet",
      none: "Noch keine Lyrics erkannt",
    };
    elLyricsSource.textContent = project ? (srcMap[lyr?.source] || "") : "";
    if (!segs.length) {
      elLyricsPrev.textContent = "";
      elLyricsCur.textContent = project
        ? "Noch keine Lyrics geladen — klicke auf „✨ Lyrics mit KI erkennen“ oder „Text bearbeiten“."
        : "Song zerlegen oder auf „✨ Lyrics mit KI erkennen“ klicken — der Text läuft beim Einsingen live mit.";
      elLyricsNext.textContent = "";
      return;
    }

    let idx = segs.findIndex((s) => sec >= s.start && sec <= s.end);
    if (idx < 0) {
      idx = segs.findIndex((s) => s.start > sec);
      if (idx < 0) idx = segs.length - 1;
      else if (idx > 0) idx = idx - 1;
    }
    elLyricsPrev.textContent = idx > 0 ? segs[idx - 1].text : "";
    elLyricsCur.textContent = segs[idx]?.text || "";
    elLyricsNext.textContent = idx + 1 < segs.length ? segs[idx + 1].text : "";
  }

  function updatePlayheadUI() {
    const sec = currentPlaySec();
    elTimeCur.textContent = fmtTimecode(sec);
    updateLyricsUI(sec);
    if (duration <= 0) {
      elPlayhead.hidden = true;
      return;
    }
    elPlayhead.hidden = false;
    elPlayhead.style.left = `${HEADER_W + sec * pxPerSec}px`;
  }

  function meterLevelFromAnalyser(analyser) {
    if (!analyser) return 0;
    const arr = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteTimeDomainData(arr);
    let peak = 0;
    for (let i = 0; i < arr.length; i++) {
      const v = Math.abs((arr[i] - 128) / 128);
      if (v > peak) peak = v;
    }
    const db = 20 * Math.log10(Math.max(peak, 0.0018));
    return Math.max(0, Math.min(100, ((db + 54) / 54) * 100));
  }

  function startRafLoop() {
    cancelAnimationFrame(rafId);
    const tick = () => {
      if (!isPlaying && !isRecording) return;
      const cur = currentPlaySec();
      updatePlayheadUI();

      if (masterAnalyser) {
        elOutMeter.style.width = `${meterLevelFromAnalyser(masterAnalyser).toFixed(1)}%`;
      }
      if (isRecording && micAnalyser) {
        elMicMeter.style.width = `${meterLevelFromAnalyser(micAnalyser).toFixed(1)}%`;
        // Inkrementell nur neue Live-Balken zeichnen (ohne Canvas-Resize -> keine Audio-Aussetzer!)
        if (livePeaks.length > liveDrawnCount) {
          const recCanvas = armedRecTrack === 2 ? waveCanvases.userVocal2 : waveCanvases.userVocal;
          const g = recCanvas.getContext("2d");
          const dpr = Math.min(window.devicePixelRatio || 1, 2);
          const h = 112;
          const mid = h / 2;
          const startX = recStartOffsetSec * pxPerSec;
          const secPerChunk = 4096 / recSampleRate;
          g.save();
          g.setTransform(dpr, 0, 0, dpr, 0, 0);
          g.fillStyle = "#d92638";
          for (let i = liveDrawnCount; i < livePeaks.length; i++) {
            const x = startX + i * secPerChunk * pxPerSec;
            const amp = Math.max(1.5, livePeaks[i] * (mid - 4));
            g.fillRect(x, mid - amp, Math.max(1.8, secPerChunk * pxPerSec), amp * 2);
          }
          g.restore();
          liveDrawnCount = livePeaks.length;
        }
      }

      if (duration > 0 && cur >= duration) {
        if (isRecording) {
          stopRecording();
          return;
        }
        if (loopEnabled) {
          cursorSec = 0;
          startPlayback(0);
          return;
        }
        stopPlayback(true);
        return;
      }
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
  }

  // ---- Event Wiring ----
  elTracksScroll.addEventListener("scroll", () => {
    elRulerScroll.scrollLeft = elTracksScroll.scrollLeft;
  });

  function seekFromEvent(ev, isRuler = false) {
    if (duration <= 0 || isRecording) return;
    const rect = ev.currentTarget.getBoundingClientRect();
    const x = ev.clientX - rect.left + (isRuler ? elTracksScroll.scrollLeft : 0);
    const newSec = Math.max(0, Math.min(duration, x / pxPerSec));
    cursorSec = newSec;
    if (isPlaying) {
      startPlayback(newSec);
    } else {
      updatePlayheadUI();
    }
  }

  rulerCanvas.addEventListener("click", (e) => seekFromEvent(e, true));
  for (const canvas of Object.values(waveCanvases)) {
    canvas.addEventListener("click", (e) => seekFromEvent(e, false));
  }

  btnPlay.addEventListener("click", () => {
    if (isRecording) return;
    if (isPlaying) pausePlayback();
    else startPlayback(cursorSec >= duration - 0.1 ? 0 : cursorSec);
  });
  btnPause.addEventListener("click", pausePlayback);
  btnStop.addEventListener("click", () => stopPlayback(true));
  btnStart.addEventListener("click", () => {
    cursorSec = 0;
    if (isPlaying) startPlayback(0);
    else updatePlayheadUI();
  });
  btnEnd.addEventListener("click", () => {
    cursorSec = Math.max(0, duration - 0.05);
    stopPlayback(false);
    updatePlayheadUI();
  });
  btnRec.addEventListener("click", () => {
    if (isRecording) stopRecording();
    else startRecording();
  });
  btnLoop.addEventListener("click", () => {
    loopEnabled = !loopEnabled;
    btnLoop.setAttribute("aria-pressed", String(loopEnabled));
  });

  btnZoomIn.addEventListener("click", () => { pxPerSec = Math.min(100, pxPerSec * 1.45); drawAllWaveforms(); updatePlayheadUI(); });
  btnZoomOut.addEventListener("click", () => { pxPerSec = Math.max(3, pxPerSec / 1.45); drawAllWaveforms(); updatePlayheadUI(); });
  btnZoomFit.addEventListener("click", () => { fitZoom(); drawAllWaveforms(); updatePlayheadUI(); });

  // Track Arm / Mute / Solo / Gain / Pan
  dawView.addEventListener("click", (ev) => {
    const armBtn = ev.target.closest("[data-arm-track]");
    if (armBtn) {
      setArmedTrack(Number(armBtn.dataset.armTrack));
      setStatus(armedRecTrack === 2
        ? "🎯 Spur 2 (Chorus / Overdub) für Aufnahme ausgewählt — Spur 1 läuft beim Einsingen mit."
        : "🎯 Spur 1 (Hauptstimme) für Aufnahme ausgewählt.");
      return;
    }
    const muteBtn = ev.target.closest("[data-mute]");
    if (muteBtn) {
      const k = muteBtn.dataset.mute;
      trackState[k].mute = !trackState[k].mute;
      muteBtn.setAttribute("aria-pressed", String(trackState[k].mute));
      updateLiveTrackGains();
      return;
    }
    const soloBtn = ev.target.closest("[data-solo]");
    if (soloBtn) {
      const k = soloBtn.dataset.solo;
      trackState[k].solo = !trackState[k].solo;
      soloBtn.setAttribute("aria-pressed", String(trackState[k].solo));
      updateLiveTrackGains();
    }
  });

  dawView.addEventListener("input", (ev) => {
    const gSlider = ev.target.closest(".daw-gain[data-gain]");
    if (gSlider) {
      const k = gSlider.dataset.gain;
      const pct = Number(gSlider.value);
      trackState[k].gain = pct / 100;
      const out = document.querySelector(`.daw-fader-val[data-gain-val="${k}"]`);
      if (out) out.textContent = `${pct}%`;
      updateLiveTrackGains();
      return;
    }
    const pSlider = ev.target.closest(".daw-pan[data-pan]");
    if (pSlider) {
      const k = pSlider.dataset.pan;
      trackState[k].pan = Number(pSlider.value) / 100;
      updateLiveTrackGains();
    }
  });

  // A/B Original vs AI-FX
  btnAbFx.addEventListener("click", () => {
    if (!buffers.userVocalFx) return;
    useFxVocal = true;
    updateVocalFxUI();
    drawAllWaveforms();
    if (isPlaying) startPlayback(currentPlaySec());
  });
  btnAbRaw.addEventListener("click", () => {
    useFxVocal = false;
    updateVocalFxUI();
    drawAllWaveforms();
    if (isPlaying) startPlayback(currentPlaySec());
  });

  btnAb2Fx.addEventListener("click", () => {
    if (!buffers.userVocal2Fx) return;
    useFxVocal2 = true;
    updateVocalFxUI();
    drawAllWaveforms();
    if (isPlaying) startPlayback(currentPlaySec());
  });
  btnAb2Raw.addEventListener("click", () => {
    useFxVocal2 = false;
    updateVocalFxUI();
    drawAllWaveforms();
    if (isPlaying) startPlayback(currentPlaySec());
  });

  btnClearRec.addEventListener("click", async () => {
    if (!confirm("Aufnahme auf Spur 1 entfernen?")) return;
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/recording/1`, { method: "DELETE" });
      await loadProject(updated, true);
      setStatus("Spur 1 entfernt. Du kannst jederzeit neu aufnehmen (●).");
    } catch (err) { setStatus(err.message, "error"); }
  });

  btnClearRec2.addEventListener("click", async () => {
    if (!confirm("Aufnahme auf Spur 2 (Chorus) entfernen?")) return;
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/recording/2`, { method: "DELETE" });
      await loadProject(updated, true);
      setStatus("Spur 2 entfernt.");
    } catch (err) { setStatus(err.message, "error"); }
  });

  // AI FX buttons & slider live readouts
  btnAutoSync.addEventListener("click", async () => {
    if (!project || !buffers.userVocalRaw) return;
    btnAutoSync.disabled = true;
    setStatus("⏱️ KI analysiert Timing & Latenz deiner Stimme im Vergleich zum Song …");
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/auto-sync`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      project = updated;
      const ms = Math.round(updated.recording_meta?.offset_ms || 0);
      elOffsetMs.value = String(ms);
      if (isPlaying) startPlayback(currentPlaySec());
      setStatus(`⏱️ KI-Timing-Sync fertig: Aufnahme um ${ms >= 0 ? "+" : ""}${ms} ms an den Song angepasst.`);
    } catch (err) {
      setStatus(`Timing-Sync fehlgeschlagen: ${err.message}`, "error");
    } finally {
      btnAutoSync.disabled = !buffers.userVocalRaw;
    }
  });

  btnDetectLyrics.addEventListener("click", async () => {
    if (!project) return;
    btnDetectLyrics.disabled = true;
    setBusy(true, "🎤 KI erkennt Gesangstext & Zeitstempel aus der Vocal-Spur …");
    setStatus("🎤 KI erkennt Gesangstext & Zeitstempel aus der Original-Vocal-Spur …");
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/lyrics/detect`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      project = updated;
      updateLyricsUI(currentPlaySec());
      const count = updated.lyrics?.segments?.length || 0;
      setStatus(count
        ? `🎤 ${count} Lyrics-Zeilen automatisch erkannt! Beim Abspielen & Einsingen läuft der Text live mit.`
        : "Keine klaren Lyrics erkannt (Halluzinationen werden automatisch gefiltert). Nutze Whisper über „⬇ KI-Modelle laden“ oder „Text bearbeiten“.");
    } catch (err) {
      setStatus(`Lyrics-Erkennung fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      btnDetectLyrics.disabled = !project;
    }
  });

  btnEditLyrics.addEventListener("click", () => {
    if (!project) return;
    const segs = project.lyrics?.segments || [];
    elLyricsTextarea.value = segs.map((s) => s.text).join("\n");
    elLyricsEditorWrap.hidden = !elLyricsEditorWrap.hidden;
  });

  btnCancelLyrics.addEventListener("click", () => {
    elLyricsEditorWrap.hidden = true;
  });

  btnSaveLyrics.addEventListener("click", async () => {
    if (!project) return;
    btnSaveLyrics.disabled = true;
    try {
      const updated = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/lyrics`, {
        method: "PUT",
        body: JSON.stringify({ text: elLyricsTextarea.value }),
      });
      project = updated;
      elLyricsEditorWrap.hidden = true;
      updateLyricsUI(currentPlaySec());
      setStatus("🎤 Lyrics gespeichert und auf die Songlänge verteilt.");
    } catch (err) {
      setStatus(`Lyrics konnten nicht gespeichert werden: ${err.message}`, "error");
    } finally {
      btnSaveLyrics.disabled = false;
    }
  });

  btnRunAutoFx.addEventListener("click", () => runVocalFx(true));
  btnRunCustomFx.addEventListener("click", () => runVocalFx(false));
  btnOpenFxPanel.addEventListener("click", () => {
    $("#dawFxCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
    $("#dawFxDetails").open = true;
  });
  btnQuickAiFx.addEventListener("click", () => runVocalFx(true));

  const applyAiMixRec = () => {
    const rec = project?.mix_recommendation;
    if (!rec) return;
    setTrackGainUI("origVocals", rec.recommended_original_vocal_pct ?? 16);
    setTrackGainUI("userVocal", rec.recommended_user_vocal_pct ?? 100);
    setTrackGainUI("instrumental", rec.recommended_instrumental_pct ?? 92);
    setStatus(`✨ KI-Empfehlung angewendet: Original-Vocals auf ${rec.recommended_original_vocal_pct} % (${rec.recommended_original_vocal_db} dB) gesenkt.`);
  };
  btnApplyMixRec.addEventListener("click", applyAiMixRec);
  btnApplyRecInline.addEventListener("click", applyAiMixRec);
  btnQuickAiMix.addEventListener("click", applyAiMixRec);

  fxAutotune.oninput = () => { $("#fxAtVal").textContent = `${fxAutotune.value} %`; };
  fxEchoMix.oninput = () => { $("#fxEchoVal").textContent = `${fxEchoMix.value} %`; };
  fxDelayMs.oninput = () => { $("#fxDelayVal").textContent = `${fxDelayMs.value} ms`; };
  fxReverbMix.oninput = () => { $("#fxRevVal").textContent = `${fxReverbMix.value} %`; };
  fxReverbDecay.oninput = () => { $("#fxRevDecVal").textContent = `${Number(fxReverbDecay.value).toFixed(1)} s`; };
  fxEqPres.oninput = () => { $("#fxEqVal").textContent = `${Number(fxEqPres.value) >= 0 ? "+" : ""}${Number(fxEqPres.value).toFixed(1)} dB`; };
  if (fxEqAir) fxEqAir.oninput = () => { if ($("#fxAirVal")) $("#fxAirVal").textContent = `${Number(fxEqAir.value) >= 0 ? "+" : ""}${Number(fxEqAir.value).toFixed(1)} dB`; };
  if (fxMudCut) fxMudCut.oninput = () => { if ($("#fxMudVal")) $("#fxMudVal").textContent = `-${Number(fxMudCut.value).toFixed(1)} dB`; };
  if (fxNoiseGate) fxNoiseGate.oninput = () => { if ($("#fxGateVal")) $("#fxGateVal").textContent = `${fxNoiseGate.value} %`; };
  if (fxVocalRider) fxVocalRider.oninput = () => { if ($("#fxRiderVal")) $("#fxRiderVal").textContent = `${fxVocalRider.value} %`; };
  if (fxDeesser) fxDeesser.oninput = () => { if ($("#fxDeessVal")) $("#fxDeessVal").textContent = `${fxDeesser.value} %`; };
  if (fxWarmth) fxWarmth.oninput = () => { if ($("#fxWarmthVal")) $("#fxWarmthVal").textContent = `${fxWarmth.value} %`; };
  if (fxDoubler) fxDoubler.oninput = () => { if ($("#fxDoublerVal")) $("#fxDoublerVal").textContent = `${fxDoubler.value} %`; };
  if (fxSidechain) fxSidechain.oninput = () => { if ($("#fxSidechainVal")) $("#fxSidechainVal").textContent = `${fxSidechain.value} %`; };

  elMasterToggleBtn?.addEventListener("click", () => {
    applyMastering = !applyMastering;
    elMasterToggleBtn.setAttribute("aria-pressed", String(applyMastering));
    elMasterToggleBtn.classList.toggle("daw-master-on", applyMastering);
    elMasterToggleBtn.textContent = applyMastering ? "🎚️ KI-Mastering: AN" : "🎚️ KI-Mastering: AUS";
    setStatus(applyMastering
      ? "🎚️ KI-Mastering aktiviert (Bus-Kompressor, Master-EQ, Stereo-Polish, −14 LUFS & Limiter beim Export & Demo-Teilen)."
      : "🎚️ KI-Mastering deaktiviert (roher Mixdown ohne Summen-Bearbeitung).");
  });

  function renderAnalysisDialog(item) {
    currentAnalysisItem = item;
    const rep = item.report || item;
    const m = rep.metrics || {};
    const soc = rep.social || {};
    const txt = rep.text_analysis || {};

    const shareUrl = item.share_path ? new URL(item.share_path, location.origin).href : "";
    elAnShareBox.hidden = !shareUrl;
    elAnShareUrl.value = shareUrl;
    elAnUnshareBtn.hidden = !shareUrl;
    elAnShareBtn.textContent = shareUrl ? "🔗 Link öffnen" : "🔗 Link teilen";

    const cats = (rep.categories || []).map((c) => `
      <div class="daw-cat-row">
        <span>${esc(c.name)}</span>
        <div class="daw-cat-bar"><div class="daw-cat-fill" style="width:${Math.max(4, Math.min(100, c.score))}%"></div></div>
        <span>${c.score}</span>
      </div>`).join("");
    const socBars = (soc.platforms || []).map((p) => `
      <div class="daw-cat-row">
        <span>${esc(p.name)}</span>
        <div class="daw-cat-bar"><div class="daw-cat-fill" style="width:${Math.max(4, Math.min(100, p.score))}%"></div></div>
        <span>${p.score}</span>
      </div>`).join("");
    const socNotes = (soc.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
    const txtTips = (txt.tips || []).map((t) => `<li>${esc(t)}</li>`).join("");
    const strengths = (rep.strengths || []).map((s) => `<li>${esc(s)}</li>`).join("") || "<li>Noch keine Stärken erfasst.</li>";
    const tips = (rep.tips || []).map((t) => `<li>${esc(t)}</li>`).join("") || "<li>Alles sitzt bereits sehr sauber — bereit für den Release!</li>";

    elAnalysisBody.innerHTML = `
      <div class="daw-score-hero">
        <div class="daw-score-circle">${rep.overall_score}</div>
        <div class="daw-score-meta">
          <h3>${esc(item.title || project?.title || "Song")} · ${esc(rep.grade)}</h3>
          <p>${esc(rep.verdict)}</p>
        </div>
      </div>
      <div class="daw-cat-list">${cats}</div>
      <div class="daw-metrics-grid">
        <div class="daw-metric-box">Lautheit (LUFS)<strong>${m.lufs ?? "–"} LUFS</strong></div>
        <div class="daw-metric-box">Dynamik (Crest)<strong>${m.crest_db ?? "–"} dB</strong></div>
        <div class="daw-metric-box">Tonart / Tempo<strong>${esc(m.key_label || "–")} · ${m.bpm || "–"} BPM</strong></div>
        <div class="daw-metric-box">Bass / Mitten / Höhen<strong>${m.low_pct}% / ${m.mid_pct}% / ${m.hi_pct}%</strong></div>
        <div class="daw-metric-box">Stereo-Korrelation<strong>${m.stereo_corr ?? "–"}</strong></div>
      </div>
      <div class="daw-fb-box">
        <h4>📱 Social-Media-Algorithmus-Check (${soc.overall_social_score ?? 0}/100)</h4>
        <p class="small">${esc(soc.push_rating || "")} · Bester 15s-Viral-Ausschnitt: <strong>${esc(soc.best_clip_window || "–")}</strong></p>
        <div class="daw-cat-list" style="margin:8px 0">${socBars}</div>
        <ul>${socNotes}</ul>
      </div>
      <div class="daw-fb-box">
        <h4>📝 Textliche Analyse ${txt.has_lyrics ? `(${txt.score}/100)` : ""}</h4>
        <p class="small">${esc(txt.summary || "")}</p>
        <ul>${txtTips}</ul>
      </div>
      <div class="daw-feedback-cols">
        <div class="daw-fb-box"><h4>✅ Stärken</h4><ul>${strengths}</ul></div>
        <div class="daw-fb-box"><h4>💡 KI-Verbesserungstipps</h4><ul>${tips}</ul></div>
      </div>`;
    if (!elAnalysisDlg.open) elAnalysisDlg.showModal();
  }

  function exportAnalysisAsPdf(item) {
    if (!item) return;
    const rep = item.report || item;
    const win = window.open("", "_blank", "width=840,height=960");
    if (!win) { alert("Bitte Pop-ups erlauben, um das PDF zu erstellen."); return; }
    const title = esc(item.title || "KI-Song-Analyse");
    win.document.write(`<!doctype html><html lang="de"><head><meta charset="utf-8"><title>${title} · KI-Analyse PDF</title>
      <link rel="stylesheet" href="/static/style.css">
      <style>body{background:#fff;padding:24px;max-width:780px;margin:0 auto} .daw-score-hero{-webkit-print-color-adjust:exact;print-color-adjust:exact} .daw-cat-fill{-webkit-print-color-adjust:exact;print-color-adjust:exact}</style>
      </head><body><h1>📊 KI-Song-Analyse: ${title}</h1><p class="small">Erstellt am ${esc((item.created_at || "").replace("T", " "))}</p>
      <div class="daw-analysis-body">${elAnalysisBody.innerHTML}</div>
      <script>setTimeout(() => { window.print(); }, 350);<\/script></body></html>`);
    win.document.close();
  }

  elAnPdfBtn?.addEventListener("click", () => exportAnalysisAsPdf(currentAnalysisItem));

  elAnShareBtn?.addEventListener("click", async () => {
    if (!currentAnalysisItem?.id) return;
    if (currentAnalysisItem.share_path) {
      window.open(currentAnalysisItem.share_path, "_blank", "noopener");
      return;
    }
    try {
      const updated = await api(`/api/daw/analyses/${encodeURIComponent(currentAnalysisItem.id)}/share`, { method: "POST" });
      renderAnalysisDialog(updated);
      setStatus("🔗 Öffentlicher Analyse-Link erstellt!");
    } catch (err) { setStatus(err.message, "error"); }
  });

  elAnUnshareBtn?.addEventListener("click", async () => {
    if (!currentAnalysisItem?.id) return;
    try {
      const updated = await api(`/api/daw/analyses/${encodeURIComponent(currentAnalysisItem.id)}/share`, { method: "DELETE" });
      renderAnalysisDialog(updated);
      setStatus("Analyse-Freigabelink gelöscht.");
    } catch (err) { setStatus(err.message, "error"); }
  });

  elAnCopyBtn?.addEventListener("click", async () => {
    elAnShareUrl.select();
    try { await navigator.clipboard.writeText(elAnShareUrl.value); setStatus("Analyse-Link kopiert!"); } catch {}
  });

  elAnalyzeMixBtn?.addEventListener("click", async () => {
    if (!project) return;
    elAnalyzeMixBtn.disabled = true;
    setBusy(true, "📊 KI analysiert Audio, Social-Media-Algorithmus & Lyrics …");
    try {
      const saved = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/analyze-mix`, {
        method: "POST",
        body: JSON.stringify(currentMixPayload("(Analyse)", false)),
      });
      renderAnalysisDialog(saved);
      setStatus(`📊 KI-Song-Analyse gespeichert: ${saved.overall_score}/100 Punkte (${saved.grade}).`);
    } catch (err) {
      setStatus(`KI-Analyse fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      elAnalyzeMixBtn.disabled = false;
    }
  });

  // ---- History & Share Links Manager ----
  async function loadHistoryAnalyses() {
    elHistAnPanel.innerHTML = '<p class="small">Lade vergangene Analysen …</p>';
    try {
      const list = await api("/api/daw/analyses");
      if (!list.length) {
        elHistAnPanel.innerHTML = '<p class="small">Noch keine gespeicherten KI-Analysen vorhanden.</p>';
        return;
      }
      elHistAnPanel.replaceChildren(...list.map((item) => {
        const row = document.createElement("div");
        row.className = "daw-hist-item";
        const info = document.createElement("div");
        info.className = "daw-hist-info";
        info.innerHTML = `<strong>${esc(item.title)} · ${item.overall_score}/100 (${esc(item.grade)})</strong>
          <span>${esc((item.created_at || "").replace("T", " "))}${item.share_path ? " · 🔗 Freigabelink aktiv" : ""}</span>`;
        const btns = document.createElement("div");
        btns.className = "daw-hist-btns";
        const viewBtn = document.createElement("button");
        viewBtn.type = "button"; viewBtn.className = "sek mini"; viewBtn.textContent = "Ansehen / PDF";
        viewBtn.onclick = () => { elHistoryDlg.close(); renderAnalysisDialog(item); };
        const delBtn = document.createElement("button");
        delBtn.type = "button"; delBtn.className = "sek mini danger"; delBtn.textContent = "Löschen";
        delBtn.onclick = async () => {
          if (!confirm("Diese gespeicherte Analyse löschen?")) return;
          await api(`/api/daw/analyses/${encodeURIComponent(item.id)}`, { method: "DELETE" });
          loadHistoryAnalyses();
        };
        btns.append(viewBtn, delBtn);
        row.append(info, btns);
        return row;
      }));
    } catch (err) { elHistStatus.textContent = err.message; }
  }

  async function loadAllShareLinks() {
    elHistLinksPanel.innerHTML = '<p class="small">Lade aktive Freigabelinks …</p>';
    try {
      const list = await api("/api/daw/share-links");
      if (!list.length) {
        elHistLinksPanel.innerHTML = '<p class="small">Aktuell sind keine öffentlichen Freigabelinks aktiv.</p>';
        return;
      }
      elHistLinksPanel.replaceChildren(...list.map((lk) => {
        const fullUrl = new URL(lk.path, location.origin).href;
        const row = document.createElement("div");
        row.className = "daw-hist-item";
        const info = document.createElement("div");
        info.className = "daw-hist-info";
        info.innerHTML = `<strong>${lk.kind === "demo" ? "🎵" : "📊"} ${esc(lk.title)}</strong>
          <span>${esc(lk.meta)} · ${esc(fullUrl)}</span>`;
        const btns = document.createElement("div");
        btns.className = "daw-hist-btns";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button"; copyBtn.className = "sek mini"; copyBtn.textContent = "Kopieren";
        copyBtn.onclick = async () => { try { await navigator.clipboard.writeText(fullUrl); elHistStatus.textContent = "Link kopiert!"; } catch {} };
        const openBtn = document.createElement("a");
        openBtn.className = "sek mini"; openBtn.href = fullUrl; openBtn.target = "_blank"; openBtn.rel = "noopener"; openBtn.textContent = "Öffnen";
        const delBtn = document.createElement("button");
        delBtn.type = "button"; delBtn.className = "sek mini danger"; delBtn.textContent = "Link löschen";
        delBtn.onclick = async () => {
          if (!confirm("Diesen Freigabelink sofort deaktivieren/löschen?")) return;
          const url = lk.kind === "demo"
            ? `/api/songs/${encodeURIComponent(lk.id)}/public-link`
            : `/api/daw/analyses/${encodeURIComponent(lk.id)}/share`;
          await api(url, { method: "DELETE" });
          elHistStatus.textContent = "Freigabelink gelöscht.";
          loadAllShareLinks();
        };
        btns.append(copyBtn, openBtn, delBtn);
        row.append(info, btns);
        return row;
      }));
    } catch (err) { elHistStatus.textContent = err.message; }
  }

  function showHistTab(tab) {
    const isAn = tab === "an";
    elHistTabAn.classList.toggle("active", isAn);
    elHistTabLinks.classList.toggle("active", !isAn);
    elHistAnPanel.hidden = !isAn;
    elHistLinksPanel.hidden = isAn;
    elHistStatus.textContent = "";
    if (isAn) loadHistoryAnalyses();
    else loadAllShareLinks();
  }

  elHistTabAn?.addEventListener("click", () => showHistTab("an"));
  elHistTabLinks?.addEventListener("click", () => showHistTab("links"));
  elHistoryBtn?.addEventListener("click", () => {
    elHistoryDlg.showModal();
    showHistTab("an");
  });

  elChorusMode?.addEventListener("change", () => {
    if (buffers.userVocalRaw && buffers.userVocal2Raw) {
      runVocalFx(true);
    }
  });

  elShareDemoBtn?.addEventListener("click", async () => {
    if (!project) return;
    elShareDemoBtn.disabled = true;
    setBusy(true, "🔗 Erstelle Demo-Mix & öffentlichen Feedback-Link (nur anhören, ohne Download) …");
    try {
      const saved = await api(`/api/daw/projects/${encodeURIComponent(project.id)}/export`, {
        method: "POST",
        body: JSON.stringify(currentMixPayload("(Demo)", true)),
      });
      await api(`/api/songs/${encodeURIComponent(saved.song_id)}/public-link`, { method: "POST" });
      if (typeof refresh === "function") refresh();
      if (typeof openSharing === "function") {
        openSharing({ id: saved.song_id, title: saved.title, caption: saved.title });
      }
      setStatus("✅ Demo-Link erstellt! Du kannst den Link jetzt kopieren und Feedback im Chat sammeln.");
    } catch (err) {
      setStatus(`Demo-Freigabe fehlgeschlagen: ${err.message}`, "error");
    } finally {
      setBusy(false);
      elShareDemoBtn.disabled = false;
    }
  });

  elSaveLibBtn.addEventListener("click", () => exportMix(true));
  elDownloadBtn.addEventListener("click", () => exportMix(false));

  // Spacebar play/pause inside Studio
  document.addEventListener("keydown", (ev) => {
    if (dawView.hidden) return;
    if (ev.code !== "Space") return;
    if (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(document.activeElement?.tagName)) return;
    if (!project) return;
    ev.preventDefault();
    if (isRecording) return; // Leertaste bricht laufende Aufnahme nicht ab (nur ■ Stopp oder ● Rec)
    if (isPlaying) pausePlayback();
    else startPlayback(cursorSec >= duration - 0.1 ? 0 : cursorSec);
  });

  window.addEventListener("resize", () => {
    if (!dawView.hidden) {
      drawAllWaveforms();
      updatePlayheadUI();
    }
  });

  // Restore last view (default: chat — zentrale Startseite der SAL AI Intelligence Suite)
  let savedView = "chat";
  try { savedView = localStorage.getItem("sal_active_view") || "chat"; } catch {}
  switchAppView(["chat", "generator", "studio", "video", "coding"].includes(savedView) ? savedView : "chat");
})();
