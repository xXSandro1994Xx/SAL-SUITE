/* ================================================================
   SAL AI Video Studio – Modular SPA Controller (10 Modules)
   ================================================================ */
(() => {
  const view = $("#videoView");
  if (!view) return;

  const statusEl = $("#vsStatusBar");
  const tabs = [...document.querySelectorAll(".vs-tab[data-vs-tab]")];
  const panels = [...document.querySelectorAll(".vs-panel[data-vs-panel]")];

  // State
  let activeTab = "editor";
  let modelsCache = [];
  let mediaCache = [];
  let projectsCache = [];
  let curProject = null;
  let selectedClipRef = null; // { trackIdx, clipIdx }
  let undoStack = [];
  let redoStack = [];
  let edZoomPx = 22;
  let edPlaySec = 0;
  let edPlaying = false;
  let edRaf = 0;
  let edLastTs = 0;
  let saveTimer = 0;
  let sseSource = null;
  let queuePollTimer = 0;

  function setStatus(msg, kind = "") {
    statusEl.textContent = msg;
    statusEl.className = "daw-status-bar" + (kind ? ` ${kind}` : "");
  }

  function fmtT(sec) {
    if (!isFinite(sec) || sec < 0) sec = 0;
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    const d = Math.floor((sec % 1) * 10);
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${d}`;
  }

  function switchTab(name) {
    activeTab = name;
    for (const t of tabs) t.classList.toggle("active", t.dataset.vsTab === name);
    for (const p of panels) p.hidden = p.dataset.vsPanel !== name;
    if (name === "editor") { loadProjects(); loadMedia(); }
    if (name === "videogen") { loadModels(); loadMedia(); }
    if (name === "musicvideo") { loadMusicSongs(); loadModels(); }
    if (name === "storyboard") { loadProjects(); }
    if (name === "media") { loadMedia(); }
    if (name === "queue") { loadQueue(); }
    if (name === "models") { loadModels(); }
    if (name === "resources") { loadResourcesOnce(); }
    if (name === "settings") { loadSettings(); }
  }

  for (const t of tabs) t.addEventListener("click", () => switchTab(t.dataset.vsTab));

  // ---- Live SSE Resource Monitor ----
  function renderLiveResources(snap) {
    if (!snap) return;
    const g = snap.gpu || {};
    const s = snap.system || {};
    const a = snap.active || {};
    $("#vsStripGpu").textContent = g.available ? `GPU: ${g.gpu_util_pct}% · ${g.temp_c}°C` : "GPU: CPU-Modus";
    $("#vsStripVram").textContent = g.available
      ? `VRAM: ${(g.vram_used_mb / 1024).toFixed(1)}/${(g.vram_total_mb / 1024).toFixed(1)} GB`
      : "VRAM: –";
    $("#vsStripRam").textContent = `RAM: ${s.ram_used_gb}/${s.ram_total_gb} GB · SSD frei: ${s.ssd_free_gb} GB`;
    $("#vsStripJob").textContent = a.active_job_title
      ? `⚡ ${a.active_job_title.slice(0, 32)} (${a.active_job_progress}%)`
      : "Bereit";

    const grid = $("#vsResCards");
    if (grid) {
      grid.innerHTML = `
        <article class="card vs-res-card">
          <h4>🎮 GPU &amp; VRAM</h4>
          <strong>${esc(g.name || "–")}</strong>
          <p class="small">VRAM: ${(g.vram_used_mb / 1024).toFixed(2)} GB belegt · ${(g.vram_free_mb / 1024).toFixed(2)} GB frei (${(g.vram_total_mb / 1024).toFixed(1)} GB gesamt)</p>
          <p class="small">Auslastung: ${g.gpu_util_pct}% · Temperatur: ${g.temp_c} °C · Compute: ${esc(g.compute_capability || "–")} · Native FP8: ${g.native_fp8 ? "Ja" : "Nein (Ampere/Casting)"}</p>
        </article>
        <article class="card vs-res-card">
          <h4>💻 CPU &amp; Arbeitsspeicher</h4>
          <strong>CPU: ${s.cpu_pct}%</strong>
          <p class="small">RAM: ${s.ram_used_gb} GB belegt · ${s.ram_free_gb} GB frei (${s.ram_total_gb} GB gesamt)</p>
        </article>
        <article class="card vs-res-card">
          <h4>💾 NVMe SSD &amp; Offloading</h4>
          <strong>SSD frei: ${s.ssd_free_gb} GB (${s.ssd_used_pct}% belegt)</strong>
          <p class="small">Lesen: ${s.ssd_read_mb_s} MB/s · Schreiben: ${s.ssd_write_mb_s} MB/s · Offload-Ordner: ${s.offload_used_mb} MB</p>
          <p class="small">Pfad: <code>${esc(s.ssd_path || "")}</code></p>
        </article>
        <article class="card vs-res-card">
          <h4>⚡ Aktiver KI-Auftrag</h4>
          <strong>${esc(a.active_job_title || "Kein laufender Auftrag")}</strong>
          <p class="small">Modell: ${esc(a.active_model || "–")} · Fortschritt: ${a.active_job_progress || 0}% ${a.eta_sec ? `· Restzeit ca. ${Math.round(a.eta_sec)} s` : ""}</p>
        </article>`;
    }
  }

  async function loadResourcesOnce() {
    try {
      const data = await api("/api/video/resources");
      renderLiveResources(data);
      const enc = data.encoders || {};
      const encEl = $("#vsEncodersInfo");
      if (encEl) {
        encEl.textContent = `FFmpeg: ${enc.ffmpeg ? "OK" : "Nicht gefunden"} · NVENC: ${enc.nvenc_ready ? "Verfügbar (H.264/HEVC)" : "Software (x264/x265/VP9)"}`;
      }
    } catch { /* ignore */ }
  }

  function startSseMonitor() {
    if (sseSource) return;
    try {
      sseSource = new EventSource("/api/video/resources/stream");
      sseSource.onmessage = (ev) => {
        try { renderLiveResources(JSON.parse(ev.data)); } catch {}
      };
      sseSource.onerror = () => {
        sseSource?.close();
        sseSource = null;
      };
    } catch { /* ignore */ }
  }

  // ---- Models Manager ----
  async function loadModels() {
    try {
      const data = await api("/api/video/models");
      modelsCache = data.models || [];
      const rt = data.runtime || {};
      const banner = $("#vsRuntimeBanner");
      if (banner) {
        banner.innerHTML = rt.ready
          ? `<strong>✅ Isolierte Video-KI-Laufzeit bereit</strong> <span class="small">(${esc(rt.runtime_dir)} · PyTorch: ${rt.libs?.torch ? "OK" : "fehlt"} · CUDA: ${rt.libs?.cuda ? "Aktiv" : "CPU"} · Diffusers: ${rt.libs?.diffusers ? "OK" : "fehlt"})</span>`
          : `<strong>⚠️ Isolierte Video-KI-Laufzeit noch nicht eingerichtet</strong> <p class="small">Auf dem RTX-3080-Server einmalig ausführen: <code>${esc(rt.install_command)}</code> (konfliktfrei getrennt von Musik-KI).</p>`;
      }

      // Video Generator model dropdown
      const vgSel = $("#vsVgModel");
      if (vgSel) {
        const prev = vgSel.value;
        const vidModels = modelsCache.filter((m) => m.category === "video");
        vgSel.replaceChildren(...vidModels.map((m) => new Option(`${m.name}${m.installed ? " ✓" : " (nicht geladen)"}`, m.id)));
        if (vidModels.some((m) => m.id === prev)) vgSel.value = prev;
        syncVideoGenConstraints();
      }

      const grid = $("#vsModelsGrid");
      if (grid) {
        grid.replaceChildren(...modelsCache.map((m) => {
          const card = document.createElement("article");
          card.className = "card vs-model-card";
          const dl = m.download_state || {};
          const compat = m.compatibility || {};
          card.innerHTML = `
            <div class="vs-model-head">
              <strong>${esc(m.name)}</strong>
              <span class="daw-badge ${m.installed ? "ai" : ""}">${m.installed ? `Installiert (${m.local_size_gb} GB)` : `~${m.size_gb} GB`}</span>
            </div>
            <p class="small">${esc(m.rtx3080_note)}</p>
            <p class="small">VRAM ab ${m.vram_min_gb} GB · RAM ab ${m.ram_min_gb} GB · Lizenz: ${esc(m.license)} · Format: ${esc(m.format)}</p>
            <p class="small">Funktionen: <strong>${esc((m.modes || []).join(", "))}</strong> · Hardware: <strong>${esc(compat.label || "–")}</strong> (${esc(compat.recommended_profile || "auto")})</p>
            ${dl.running ? `<p class="small" style="color:var(--accent)">⏳ ${esc(dl.progress)}</p>` : ""}
            ${dl.error ? `<p class="small" style="color:var(--error)">Fehler: ${esc(dl.error)}</p>` : ""}
            <div class="vs-insp-btns">
              <button type="button" class="aktion mini" data-m-act="install" data-mid="${esc(m.id)}" ${dl.running ? "disabled" : ""}>${m.installed ? "↻ Aktualisieren" : "⬇ Herunterladen & Installieren"}</button>
              ${m.installed && ["video", "image"].includes(m.category) ? `<button type="button" class="sek mini" data-m-act="test" data-mid="${esc(m.id)}">🧪 Test-Generierung</button>` : ""}
              ${m.installed ? `<button type="button" class="sek mini danger" data-m-act="remove" data-mid="${esc(m.id)}">Entfernen</button>` : ""}
            </div>`;
          return card;
        }));
      }
      if (modelsCache.some((m) => m.download_state?.running) && !view.hidden && activeTab === "models") {
        setTimeout(loadModels, 3000);
      }
    } catch (err) { setStatus(err.message, "error"); }
  }

  $("#vsModelsGrid")?.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-m-act]");
    if (!btn) return;
    const mid = btn.dataset.mid;
    const act = btn.dataset.mAct;
    try {
      if (act === "install") {
        await api(`/api/video/models/${encodeURIComponent(mid)}/install`, { method: "POST" });
        setStatus(`Download für Modell ${mid} gestartet (Safetensors).`);
        setTimeout(loadModels, 1500);
      } else if (act === "remove") {
        if (!confirm(`Modell „${mid}“ wirklich von der Festplatte entfernen?`)) return;
        await api(`/api/video/models/${encodeURIComponent(mid)}`, { method: "DELETE" });
        setStatus(`Modell ${mid} entfernt.`);
        loadModels();
      } else if (act === "test") {
        await api(`/api/video/models/${encodeURIComponent(mid)}/test`, { method: "POST" });
        setStatus(`Test-Generierung für ${mid} in die Warteschlange eingereiht!`);
        switchTab("queue");
      }
    } catch (err) { setStatus(err.message, "error"); }
  });

  function syncVideoGenConstraints() {
    const mid = $("#vsVgModel")?.value;
    const spec = modelsCache.find((m) => m.id === mid);
    if (!spec) return;
    $("#vsVgModelNote").textContent = `${spec.rtx3080_note} · Unterstützte Modi: ${(spec.modes || []).join(", ")}`;
    const ar = $("#vsVgAspect").value;
    const resOpts = (spec.resolutions && spec.resolutions[ar]) || [[832, 480]];
    const resSel = $("#vsVgRes");
    resSel.replaceChildren(...resOpts.map(([w, h]) => new Option(`${w} × ${h}`, `${w}x${h}`)));
    const fpsSel = $("#vsVgFps");
    fpsSel.replaceChildren(...(spec.fps_options || [16]).map((f) => new Option(`${f} FPS`, String(f))));
    const frIn = $("#vsVgFrames");
    frIn.max = String(spec.max_frames || 81);
    if (Number(frIn.value) > Number(frIn.max)) frIn.value = String(spec.default_frames || 49);
  }
  $("#vsVgModel")?.addEventListener("change", syncVideoGenConstraints);
  $("#vsVgAspect")?.addEventListener("change", syncVideoGenConstraints);

  // ---- Video & Image Generators ----
  $("#vsVideoGenForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    const [w, h] = ($("#vsVgRes").value || "832x480").split("x").map(Number);
    try {
      await api("/api/video/generate", {
        method: "POST",
        body: JSON.stringify({
          mode: f.elements.mode.value,
          model_id: f.elements.model_id.value,
          title: f.elements.title.value,
          prompt: f.elements.prompt.value,
          negative_prompt: f.elements.negative_prompt.value,
          aspect_ratio: f.elements.aspect_ratio.value,
          width: w,
          height: h,
          fps: Number(f.elements.fps.value),
          num_frames: Number(f.elements.num_frames.value),
          steps: Number(f.elements.steps.value),
          guidance_scale: Number(f.elements.guidance_scale.value),
          seed: Number(f.elements.seed.value),
          camera_motion: f.elements.camera_motion.value,
          memory_profile: f.elements.memory_profile.value,
          init_media_id: f.elements.init_media_id.value || null,
          project_id: curProject?.id || null,
        }),
      });
      setStatus("✅ KI-Videogenerierung in die Warteschlange eingereiht!");
      switchTab("queue");
    } catch (err) { setStatus(err.message, "error"); }
  });

  $("#vsImgGenForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    try {
      await api("/api/video/generate-image", {
        method: "POST",
        body: JSON.stringify({
          model_id: "sdxl-base",
          title: f.elements.title.value,
          prompt: f.elements.prompt.value,
          negative_prompt: f.elements.negative_prompt.value,
          width: Number(f.elements.width.value),
          height: Number(f.elements.height.value),
          steps: Number(f.elements.steps.value),
          guidance_scale: Number(f.elements.guidance_scale.value),
          seed: Number(f.elements.seed.value),
          memory_profile: f.elements.memory_profile.value,
        }),
      });
      setStatus("✅ KI-Bildgenerierung (SDXL) in die Warteschlange eingereiht!");
      switchTab("queue");
    } catch (err) { setStatus(err.message, "error"); }
  });

  // ---- Music Video Generator & Storyboard ----
  async function loadMusicSongs() {
    const sel = $("#vsMvSongSelect");
    if (!sel) return;
    try {
      const list = await api("/api/songs");
      const done = list.filter((s) => s.status === "done" && s.file);
      const prev = sel.value;
      sel.replaceChildren(
        new Option(done.length ? "Song aus Musikbibliothek wählen …" : "Noch keine fertigen Songs", ""),
        ...done.map((s) => new Option(s.title || s.caption.split(",")[0] || s.id, s.id)),
      );
      if (done.some((s) => s.id === prev)) sel.value = prev;
    } catch { /* ignore */ }
  }

  $("#vsMusicVideoForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    if (!f.elements.song_id.value) return;
    setStatus("🎵 Analysiere Song & erstelle beat-synchrones Storyboard …");
    try {
      const res = await api("/api/video/music-video/storyboard", {
        method: "POST",
        body: JSON.stringify({
          song_id: f.elements.song_id.value,
          title: f.elements.title.value,
          style: f.elements.style.value,
          aspect_ratio: f.elements.aspect_ratio.value,
          scene_length_sec: Number(f.elements.scene_length_sec.value),
          model_id: f.elements.model_id.value,
          character_desc: f.elements.character_desc.value,
          color_palette: f.elements.color_palette.value,
        }),
      });
      curProject = { ...res.project, scenes: res.scenes };
      await loadProjects();
      $("#vsSbProjectSelect").value = curProject.id;
      renderStoryboard();
      switchTab("storyboard");
      setStatus(`🎞️ Storyboard mit ${res.scenes.length} beat-synchronen Szenen erstellt! Du kannst jede Szene bearbeiten und generieren.`);
    } catch (err) { setStatus(err.message, "error"); }
  });

  function renderStoryboard() {
    const grid = $("#vsStoryboardList");
    const scenes = curProject?.scenes || [];
    $("#vsSbGenAllBtn").disabled = !scenes.length;
    $("#vsSbOpenEdBtn").disabled = !curProject;
    $("#vsSbRenderBtn").disabled = !curProject;
    if (!scenes.length) {
      grid.innerHTML = '<p class="small">Wähle oben ein Musikvideo-Projekt oder erstelle eines im Tab „🎵 Musikvideo Generator“.</p>';
      return;
    }
    grid.replaceChildren(...scenes.map((sc) => {
      const card = document.createElement("article");
      card.className = "card vs-scene-card";
      const media = mediaCache.find((m) => m.id === sc.media_id);
      card.innerHTML = `
        <div class="vs-model-head">
          <strong>Szene ${sc.idx + 1} · ${esc(sc.section)}</strong>
          <span class="daw-badge ${sc.status === "done" ? "ai" : ""}">${fmtT(sc.start_sec)}–${fmtT(sc.end_sec)} · ${esc(sc.status)}</span>
        </div>
        ${sc.lyrics_snippet ? `<p class="small"><em>„${esc(sc.lyrics_snippet)}“</em></p>` : ""}
        ${media ? `<video controls preload="metadata" src="${media.proxy_url}" style="width:100%;border-radius:8px;max-height:160px;background:#000"></video>` : ""}
        <label class="field">Szenen-Prompt <textarea rows="3" data-sc-prompt="${esc(sc.id)}">${esc(sc.prompt)}</textarea></label>
        <label class="field">Kamera <input data-sc-cam="${esc(sc.id)}" value="${esc(sc.camera_motion || "")}"></label>
        ${sc.error_msg ? `<p class="small" style="color:var(--error)">${esc(sc.error_msg)}</p>` : ""}
        <div class="vs-insp-btns">
          <button type="button" class="sek mini" data-sc-save="${esc(sc.id)}">Speichern</button>
          <button type="button" class="aktion mini" data-sc-gen="${esc(sc.id)}">${sc.status === "done" ? "↻ Neu generieren" : "🎥 Szene generieren"}</button>
        </div>`;
      return card;
    }));
  }

  $("#vsStoryboardList")?.addEventListener("click", async (ev) => {
    const saveBtn = ev.target.closest("[data-sc-save]");
    const genBtn = ev.target.closest("[data-sc-gen]");
    if (saveBtn) {
      const sid = saveBtn.dataset.scSave;
      const prompt = document.querySelector(`[data-sc-prompt="${sid}"]`)?.value || "";
      const camera_motion = document.querySelector(`[data-sc-cam="${sid}"]`)?.value || "";
      await api(`/api/video/scenes/${encodeURIComponent(sid)}`, { method: "PATCH", body: JSON.stringify({ prompt, camera_motion }) });
      setStatus("Szene gespeichert.");
    } else if (genBtn) {
      const sid = genBtn.dataset.scGen;
      const prompt = document.querySelector(`[data-sc-prompt="${sid}"]`)?.value || "";
      await api(`/api/video/scenes/${encodeURIComponent(sid)}`, { method: "PATCH", body: JSON.stringify({ prompt }) });
      await api(`/api/video/scenes/${encodeURIComponent(sid)}/generate`, { method: "POST" });
      setStatus("Szene in die GPU-Warteschlange eingereiht!");
      switchTab("queue");
    }
  });

  $("#vsSbGenAllBtn")?.addEventListener("click", async () => {
    if (!curProject) return;
    try {
      const res = await api(`/api/video/projects/${encodeURIComponent(curProject.id)}/generate-all-scenes`, { method: "POST" });
      setStatus(`🚀 ${res.queued} Szenen als unabhängige Hintergrund-Jobs eingereiht (laufen auch bei geschlossenem Browser weiter).`);
      switchTab("queue");
    } catch (err) { setStatus(err.message, "error"); }
  });
  $("#vsSbOpenEdBtn")?.addEventListener("click", () => { if (curProject) { openProjectInEditor(curProject.id); switchTab("editor"); } });
  $("#vsSbRenderBtn")?.addEventListener("click", () => { if (curProject) submitRender(curProject.id); });

  // ---- Media Library ----
  async function loadMedia() {
    try {
      const filter = $("#vsMediaFilter")?.value || "";
      const data = await api(`/api/video/media${filter ? `?kind=${encodeURIComponent(filter)}` : ""}`);
      mediaCache = data.items || [];
      $("#vsQuotaLabel").textContent = `Speicher: ${data.used_gb} GB / ${data.quota_gb} GB`;

      // Init image selector for I2V
      const initSel = $("#vsVgInitMedia");
      if (initSel) {
        const imgs = mediaCache.filter((m) => m.kind === "image" || m.kind === "video");
        initSel.replaceChildren(new Option("Kein Referenzbild", ""), ...imgs.map((m) => new Option(`${m.title} (${m.kind})`, m.id)));
      }

      // Editor media bin
      const bin = $("#vsEdMediaList");
      if (bin) {
        bin.replaceChildren(...mediaCache.map((m) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "vs-bin-item";
          btn.textContent = `${m.kind === "image" ? "🖼️" : m.kind === "audio" ? "🎵" : "🎬"} ${m.title}`;
          btn.title = "In aktive Timeline einfügen";
          btn.onclick = () => addMediaToTimeline(m);
          return btn;
        }));
      }

      const grid = $("#vsMediaGrid");
      if (grid) {
        if (!mediaCache.length) {
          grid.innerHTML = '<p class="small">Noch keine Medien in der Videobibliothek.</p>';
          return;
        }
        grid.replaceChildren(...mediaCache.map((m) => {
          const card = document.createElement("article");
          card.className = "card vs-media-card";
          const prev = m.kind === "image"
            ? `<img src="${m.url}" alt="" style="width:100%;height:140px;object-fit:cover;border-radius:8px">`
            : m.kind === "audio"
              ? `<audio controls src="${m.url}" style="width:100%"></audio>`
              : `<video controls preload="metadata" src="${m.proxy_url}" style="width:100%;height:140px;background:#000;border-radius:8px"></video>`;
          card.innerHTML = `
            ${prev}
            <strong>${esc(m.title)} ${m.upscaled ? '<span class="daw-badge ai">Hochskaliert</span>' : ""}</strong>
            <span class="small">${esc(m.kind)} · ${m.width}×${m.height} · ${m.duration ? fmtT(m.duration) : ""} · ${m.size_mb} MB</span>
            <div class="vs-insp-btns">
              <button type="button" class="sek mini" data-med-ed="${esc(m.id)}">＋ Editor</button>
              ${["video", "render"].includes(m.kind) ? `<button type="button" class="sek mini" data-med-up="${esc(m.id)}">⬆ 1080p</button><button type="button" class="sek mini" data-med-fps="${esc(m.id)}">⚡ 60 FPS</button>` : ""}
              <a class="download mini" download href="${m.url}">Laden</a>
              <button type="button" class="sek mini danger" data-med-del="${esc(m.id)}">✕</button>
            </div>`;
          return card;
        }));
      }
      if (modelsCache.some((m) => m.download_state?.running) && !view.hidden && activeTab === "models") {
        setTimeout(loadModels, 3000);
      }
    } catch (err) { setStatus(err.message, "error"); }
  }

  $("#vsMediaFilter")?.addEventListener("change", loadMedia);
  $("#vsMediaUploadInput")?.addEventListener("change", async (ev) => {
    const f = ev.target.files?.[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    setStatus(`Lade „${f.name}“ hoch & erstelle Proxy …`);
    try {
      await api("/api/video/media/upload", { method: "POST", body: fd });
      setStatus(`✅ „${f.name}“ in der Medienbibliothek gespeichert.`);
      ev.target.value = "";
      loadMedia();
    } catch (err) { setStatus(err.message, "error"); }
  });

  $("#vsMediaGrid")?.addEventListener("click", async (ev) => {
    const ed = ev.target.closest("[data-med-ed]");
    const up = ev.target.closest("[data-med-up]");
    const fps = ev.target.closest("[data-med-fps]");
    const del = ev.target.closest("[data-med-del]");
    if (ed) {
      const m = mediaCache.find((x) => x.id === ed.dataset.medEd);
      if (m) { switchTab("editor"); addMediaToTimeline(m); }
    } else if (up) {
      await api("/api/video/postprocess", { method: "POST", body: JSON.stringify({ media_id: up.dataset.medUp, target_height: 1080, sharpen: true }) });
      setStatus("⬆ 1080p Upscaling in Warteschlange eingereiht!");
      switchTab("queue");
    } else if (fps) {
      await api("/api/video/postprocess", { method: "POST", body: JSON.stringify({ media_id: fps.dataset.medFps, target_fps: 60 }) });
      setStatus("⚡ 60-FPS Frame Interpolation in Warteschlange eingereiht!");
      switchTab("queue");
    } else if (del) {
      if (!confirm("Medium dauerhaft löschen?")) return;
      await api(`/api/video/media/${encodeURIComponent(del.dataset.medDel)}`, { method: "DELETE" });
      loadMedia();
    }
  });

  // ---- Projects & Vegas-Style Multi-Track Video Editor ----
  async function loadProjects() {
    try {
      projectsCache = await api("/api/video/projects");
      for (const selId of ["#vsEdProjectSelect", "#vsSbProjectSelect"]) {
        const sel = $(selId);
        if (!sel) continue;
        const prev = curProject?.id || sel.value;
        sel.replaceChildren(
          new Option(projectsCache.length ? "Projekt wählen …" : "Noch kein Projekt", ""),
          ...projectsCache.map((p) => new Option(`${p.title} (${p.aspect_ratio})`, p.id)),
        );
        if (projectsCache.some((p) => p.id === prev)) sel.value = prev;
      }
      if (!curProject && projectsCache.length) {
        await openProjectInEditor(projectsCache[0].id);
      }
    } catch { /* ignore */ }
  }

  async function openProjectInEditor(pid) {
    if (!pid) return;
    curProject = await api(`/api/video/projects/${encodeURIComponent(pid)}`);
    undoStack = [];
    redoStack = [];
    selectedClipRef = null;
    $("#vsEdProjectSelect").value = curProject.id;
    $("#vsSbProjectSelect").value = curProject.id;
    renderTimeline();
    renderStoryboard();
    updateInspector();
  }

  $("#vsEdProjectSelect")?.addEventListener("change", (e) => openProjectInEditor(e.target.value));
  $("#vsSbProjectSelect")?.addEventListener("change", (e) => openProjectInEditor(e.target.value));
  $("#vsEdNewProjBtn")?.addEventListener("click", async () => {
    const title = prompt("Name für das neue Videoprojekt:")?.trim();
    if (!title) return;
    const proj = await api("/api/video/projects", { method: "POST", body: JSON.stringify({ title, aspect_ratio: "16:9", fps: 24 }) });
    curProject = proj;
    await loadProjects();
    renderTimeline();
    setStatus(`Projekt „${title}“ erstellt.`);
  });

  function pushUndo() {
    if (!curProject) return;
    undoStack.push(JSON.stringify(curProject.timeline));
    if (undoStack.length > 30) undoStack.shift();
    redoStack = [];
    scheduleAutoSave();
  }

  function scheduleAutoSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      if (!curProject) return;
      try {
        await api(`/api/video/projects/${encodeURIComponent(curProject.id)}`, {
          method: "PUT",
          body: JSON.stringify({ timeline: curProject.timeline }),
        });
      } catch {}
    }, 650);
  }

  $("#vsEdUndoBtn")?.addEventListener("click", () => {
    if (!undoStack.length || !curProject) return;
    redoStack.push(JSON.stringify(curProject.timeline));
    curProject.timeline = JSON.parse(undoStack.pop());
    renderTimeline(); updateInspector(); scheduleAutoSave();
  });
  $("#vsEdRedoBtn")?.addEventListener("click", () => {
    if (!redoStack.length || !curProject) return;
    undoStack.push(JSON.stringify(curProject.timeline));
    curProject.timeline = JSON.parse(redoStack.pop());
    renderTimeline(); updateInspector(); scheduleAutoSave();
  });

  function addMediaToTimeline(m) {
    if (!curProject) { setStatus("Bitte zuerst ein Projekt erstellen oder auswählen.", "error"); return; }
    pushUndo();
    const targetType = m.kind === "image" ? "image" : (m.kind === "audio" ? "audio" : "video");
    const trk = (curProject.timeline.tracks || []).find((t) => t.type === targetType) || curProject.timeline.tracks[0];
    const endSec = (trk.clips || []).reduce((mx, c) => Math.max(mx, (c.start || 0) + (c.duration || 5)), 0);
    trk.clips.push({
      id: "c_" + Math.random().toString(36).slice(2, 9),
      media_id: m.id,
      title: m.title,
      start: Number(endSec.toFixed(2)),
      duration: Number((m.duration || 5).toFixed(2)),
      trim_start: 0,
      speed: 1.0,
      opacity: 1.0,
      volume: 1.0,
      brightness: 0.0,
      contrast: 1.0,
      saturation: 1.0,
    });
    renderTimeline();
    setStatus(`Clip „${m.title}“ zur Spur „${trk.name}“ hinzugefügt.`);
  }

  $("#vsEdAddTextBtn")?.addEventListener("click", () => {
    if (!curProject) return;
    const text = prompt("Text / Untertitel eingeben:")?.trim();
    if (!text) return;
    pushUndo();
    const trk = (curProject.timeline.tracks || []).find((t) => t.type === "text");
    if (!trk) return;
    trk.clips.push({ id: "t_" + Math.random().toString(36).slice(2, 9), title: text.slice(0, 24), text, start: Number(edPlaySec.toFixed(1)), duration: 4.0 });
    renderTimeline();
  });

  function renderTimeline() {
    const wrap = $("#vsTimelineTracks");
    if (!wrap) return;
    if (!curProject?.timeline?.tracks) {
      wrap.innerHTML = '<p class="small" style="padding:12px">Erstelle ein Projekt oder öffne ein Musikvideo-Storyboard.</p>';
      return;
    }
    wrap.replaceChildren(...curProject.timeline.tracks.map((trk, tIdx) => {
      const row = document.createElement("div");
      row.className = "vs-tl-row";
      const head = document.createElement("div");
      head.className = "vs-tl-head";
      head.innerHTML = `<strong>${esc(trk.name)}</strong><button type="button" class="daw-pill" data-tl-mute="${tIdx}" aria-pressed="${Boolean(trk.muted)}">${trk.muted ? "Stumm" : "Aktiv"}</button>`;
      const lane = document.createElement("div");
      lane.className = "vs-tl-lane";
      lane.onclick = (e) => {
        if (e.target !== lane) return;
        const rect = lane.getBoundingClientRect();
        edPlaySec = Math.max(0, (e.clientX - rect.left) / edZoomPx);
        updateEditorPreview();
      };
      for (let cIdx = 0; cIdx < (trk.clips || []).length; cIdx++) {
        const c = trk.clips[cIdx];
        const el = document.createElement("div");
        const isSel = selectedClipRef && selectedClipRef.trackIdx === tIdx && selectedClipRef.clipIdx === cIdx;
        el.className = `vs-clip vs-clip-${trk.type}${isSel ? " selected" : ""}`;
        el.style.left = `${(c.start || 0) * edZoomPx}px`;
        el.style.width = `${Math.max(26, (c.duration || 4) * edZoomPx)}px`;
        el.textContent = c.title || c.text || "Clip";
        el.onclick = (ev) => {
          ev.stopPropagation();
          selectedClipRef = { trackIdx: tIdx, clipIdx: cIdx };
          edPlaySec = c.start || 0;
          renderTimeline();
          updateInspector();
          updateEditorPreview();
        };
        lane.append(el);
      }
      const ph = document.createElement("div");
      ph.className = "vs-tl-playhead";
      ph.style.left = `${edPlaySec * edZoomPx}px`;
      lane.append(ph);
      row.append(head, lane);
      return row;
    }));
  }

  $("#vsTimelineTracks")?.addEventListener("click", (ev) => {
    const mBtn = ev.target.closest("[data-tl-mute]");
    if (!mBtn || !curProject) return;
    pushUndo();
    const trk = curProject.timeline.tracks[Number(mBtn.dataset.tlMute)];
    if (trk) trk.muted = !trk.muted;
    renderTimeline();
  });

  function currentClip() {
    if (!curProject || !selectedClipRef) return null;
    return curProject.timeline.tracks[selectedClipRef.trackIdx]?.clips?.[selectedClipRef.clipIdx] || null;
  }

  function updateInspector() {
    const c = currentClip();
    $("#vsInspHint").hidden = Boolean(c);
    $("#vsInspFields").hidden = !c;
    if (!c) return;
    $("#vsClipStart").value = c.start ?? 0;
    $("#vsClipDur").value = c.duration ?? 4;
    $("#vsClipSpeed").value = c.speed ?? 1;
    $("#vsClipOpacity").value = c.opacity ?? 1;
    $("#vsClipVol").value = c.volume ?? 1;
    $("#vsClipBright").value = c.brightness ?? 0;
    $("#vsClipContrast").value = c.contrast ?? 1;
    $("#vsClipSat").value = c.saturation ?? 1;
    const isText = curProject.timeline.tracks[selectedClipRef.trackIdx]?.type === "text";
    $("#vsClipTextWrap").hidden = !isText;
    if (isText) $("#vsClipText").value = c.text || "";
  }

  for (const [id, prop, num] of [
    ["#vsClipStart", "start", true], ["#vsClipDur", "duration", true], ["#vsClipSpeed", "speed", true],
    ["#vsClipOpacity", "opacity", true], ["#vsClipVol", "volume", true], ["#vsClipBright", "brightness", true],
    ["#vsClipContrast", "contrast", true], ["#vsClipSat", "saturation", true], ["#vsClipText", "text", false],
  ]) {
    $(id)?.addEventListener("input", (ev) => {
      const c = currentClip();
      if (!c) return;
      c[prop] = num ? Number(ev.target.value) : ev.target.value;
      if (prop === "text") c.title = ev.target.value.slice(0, 24);
      renderTimeline();
      updateEditorPreview();
      scheduleAutoSave();
    });
  }

  $("#vsClipSplitBtn")?.addEventListener("click", () => {
    const c = currentClip();
    if (!c || (c.duration || 0) < 1) return;
    pushUndo();
    const half = Number((c.duration / 2).toFixed(2));
    const clone = { ...c, id: "c_" + Math.random().toString(36).slice(2, 9), start: Number((c.start + half).toFixed(2)), duration: half, trim_start: (c.trim_start || 0) + half };
    c.duration = half;
    curProject.timeline.tracks[selectedClipRef.trackIdx].clips.splice(selectedClipRef.clipIdx + 1, 0, clone);
    renderTimeline(); updateInspector();
  });
  $("#vsClipCopyBtn")?.addEventListener("click", () => {
    const c = currentClip();
    if (!c) return;
    pushUndo();
    const clone = { ...c, id: "c_" + Math.random().toString(36).slice(2, 9), start: Number((c.start + c.duration).toFixed(2)) };
    curProject.timeline.tracks[selectedClipRef.trackIdx].clips.push(clone);
    renderTimeline();
  });
  $("#vsClipDelBtn")?.addEventListener("click", () => {
    if (!currentClip()) return;
    pushUndo();
    curProject.timeline.tracks[selectedClipRef.trackIdx].clips.splice(selectedClipRef.clipIdx, 1);
    selectedClipRef = null;
    renderTimeline(); updateInspector();
  });

  function updateEditorPreview() {
    $("#vsEdTimecode").textContent = fmtT(edPlaySec);
    document.querySelectorAll(".vs-tl-playhead").forEach((el) => { el.style.left = `${edPlaySec * edZoomPx}px`; });
    if (!curProject?.timeline?.tracks) return;
    const vEl = $("#vsPreviewVideo");
    const iEl = $("#vsPreviewImg");
    const tEl = $("#vsPreviewTextOverlay");
    let activeVis = null;
    let activeTxt = "";
    for (const trk of curProject.timeline.tracks) {
      if (trk.muted) continue;
      for (const c of trk.clips || []) {
        if (edPlaySec >= (c.start || 0) && edPlaySec <= (c.start || 0) + (c.duration || 4)) {
          if (trk.type === "video" || trk.type === "image") activeVis = { c, type: trk.type };
          if (trk.type === "text") activeTxt = c.text || "";
        }
      }
    }
    tEl.textContent = activeTxt;
    if (activeVis) {
      const m = mediaCache.find((x) => x.id === activeVis.c.media_id);
      if (m && activeVis.type === "image") {
        vEl.hidden = true; iEl.hidden = false;
        if (iEl.getAttribute("src") !== m.url) iEl.src = m.url;
      } else if (m) {
        iEl.hidden = true; vEl.hidden = false;
        if (vEl.getAttribute("src") !== m.proxy_url) vEl.src = m.proxy_url;
        const targetT = Math.max(0, edPlaySec - (activeVis.c.start || 0) + (activeVis.c.trim_start || 0));
        if (Math.abs((vEl.currentTime || 0) - targetT) > 0.35) vEl.currentTime = targetT;
      }
    }
  }

  $("#vsEdPlayBtn")?.addEventListener("click", () => {
    edPlaying = !edPlaying;
    $("#vsEdPlayBtn").textContent = edPlaying ? "❚❚" : "▶";
    if (edPlaying) {
      edLastTs = performance.now();
      const step = (ts) => {
        if (!edPlaying) return;
        edPlaySec += (ts - edLastTs) / 1000;
        edLastTs = ts;
        updateEditorPreview();
        edRaf = requestAnimationFrame(step);
      };
      edRaf = requestAnimationFrame(step);
    } else cancelAnimationFrame(edRaf);
  });
  $("#vsEdStopBtn")?.addEventListener("click", () => { edPlaying = false; $("#vsEdPlayBtn").textContent = "▶"; edPlaySec = 0; updateEditorPreview(); });
  $("#vsEdZoomIn")?.addEventListener("click", () => { edZoomPx = Math.min(80, edZoomPx * 1.3); renderTimeline(); });
  $("#vsEdZoomOut")?.addEventListener("click", () => { edZoomPx = Math.max(6, edZoomPx / 1.3); renderTimeline(); });
  $("#vsEdFullscreenBtn")?.addEventListener("click", () => { $("#vsPreviewVideo")?.parentElement?.requestFullscreen?.().catch(() => {}); });

  async function submitRender(pid) {
    try {
      await api(`/api/video/projects/${encodeURIComponent(pid)}/render`, {
        method: "POST",
        body: JSON.stringify({
          format: $("#vsExportFmt").value,
          resolution: $("#vsExportRes").value,
          fps: Number($("#vsExportFps").value),
          codec: $("#vsExportCodec").value,
        }),
      });
      setStatus("🚀 Export-Auftrag in die Render-Warteschlange eingereiht (Originaldateien via FFmpeg)!");
      switchTab("queue");
    } catch (err) { setStatus(err.message, "error"); }
  }
  $("#vsEdRenderBtn")?.addEventListener("click", () => { if (curProject) submitRender(curProject.id); });

  // ---- Render Queue ----
  async function loadQueue() {
    clearTimeout(queuePollTimer);
    try {
      const jobs = await api("/api/video/jobs");
      const wrap = $("#vsQueueList");
      if (!jobs.length) {
        wrap.innerHTML = '<p class="small">Noch keine Aufträge in der Warteschlange.</p>';
        return;
      }
      wrap.replaceChildren(...jobs.map((j) => {
        const row = document.createElement("article");
        row.className = "card vs-job-row";
        row.innerHTML = `
          <div class="vs-model-head">
            <strong>${esc(j.title)}</strong>
            <span class="daw-badge ${j.status === "done" ? "ai" : ""}">${esc(j.status)} · ${Math.round(j.progress || 0)}%</span>
          </div>
          <p class="small">${esc(j.message || "")} ${j.vram_peak_mb ? `· Peak VRAM: ${Math.round(j.vram_peak_mb)} MB` : ""} ${j.duration_sec ? `· Dauer: ${j.duration_sec}s` : ""}</p>
          <div class="daw-cat-bar"><div class="daw-cat-fill" style="width:${Math.max(2, Math.min(100, j.progress || 0))}%"></div></div>
          <div class="vs-insp-btns">
            ${["queued", "running"].includes(j.status) ? `<button type="button" class="sek mini danger" data-j-cancel="${esc(j.id)}">Abbrechen</button>` : ""}
            ${["error", "cancelled"].includes(j.status) ? `<button type="button" class="sek mini" data-j-retry="${esc(j.id)}">↻ Wiederholen</button>` : ""}
            ${j.result?.media?.url ? `<a class="download mini" download href="${j.result.media.url}">Ergebnis laden</a>` : ""}
          </div>`;
        return row;
      }));
      if (jobs.some((j) => ["queued", "running"].includes(j.status)) && !view.hidden && activeTab === "queue") {
        queuePollTimer = setTimeout(loadQueue, 2500);
      }
    } catch (err) { setStatus(err.message, "error"); }
  }
  $("#vsQueueRefreshBtn")?.addEventListener("click", loadQueue);
  $("#vsQueueList")?.addEventListener("click", async (ev) => {
    const cBtn = ev.target.closest("[data-j-cancel]");
    const rBtn = ev.target.closest("[data-j-retry]");
    if (cBtn) { await api(`/api/video/jobs/${encodeURIComponent(cBtn.dataset.jCancel)}/cancel`, { method: "POST" }); loadQueue(); }
    if (rBtn) { await api(`/api/video/jobs/${encodeURIComponent(rBtn.dataset.jRetry)}/retry`, { method: "POST" }); loadQueue(); }
  });

  // ---- Settings ----
  async function loadSettings() {
    try {
      const s = await api("/api/video/settings");
      const f = $("#vsSettingsForm");
      for (const [k, v] of Object.entries(s)) {
        const el = f.elements[k];
        if (!el) continue;
        if (el.type === "checkbox") el.checked = Boolean(v);
        else el.value = v ?? "";
      }
      loadResourcesOnce();
    } catch {}
  }
  $("#vsSettingsForm")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = ev.currentTarget;
    const payload = {
      memory_profile: f.elements.memory_profile.value,
      ssd_offload_path: f.elements.ssd_offload_path.value,
      vram_buffer_gb: Number(f.elements.vram_buffer_gb.value),
      max_vram_gb: Number(f.elements.max_vram_gb.value),
      max_ram_gb: Number(f.elements.max_ram_gb.value),
      max_ssd_offload_gb: Number(f.elements.max_ssd_offload_gb.value),
      max_concurrent_gpu_jobs: Number(f.elements.max_concurrent_gpu_jobs.value),
      user_quota_gb: Number(f.elements.user_quota_gb.value),
      allow_auto_oom_fallback: f.elements.allow_auto_oom_fallback.checked,
      allow_auto_downscale: f.elements.allow_auto_downscale.checked,
      proxy_enabled: f.elements.proxy_enabled.checked,
    };
    await api("/api/video/settings", { method: "PUT", body: JSON.stringify(payload) });
    setStatus("✅ Video-Studio-Einstellungen gespeichert.");
  });
  $("#vsCleanupBtn")?.addEventListener("click", async () => {
    const res = await api("/api/video/cleanup", { method: "POST" });
    setStatus(`🧹 ${res.removed} temporäre Einträge entfernt (${res.freed_mb} MB freigegeben).`);
    loadResourcesOnce();
  });

  // ---- Global Hooks ----
  window.onVideoStudioShown = () => {
    startSseMonitor();
    loadResourcesOnce();
    switchTab(activeTab);
  };

  window.openInVideoStudioForSong = async (song) => {
    window.switchSalAppView?.("video");
    switchTab("musicvideo");
    await loadMusicSongs();
    if (song?.id) {
      $("#vsMvSongSelect").value = song.id;
      setStatus(`Song „${song.title || song.id}“ ausgewählt — wähle einen Stil und klicke auf „🎞️ Storyboard aus Song erstellen“.`);
    }
  };
})();
