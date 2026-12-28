/* SAL AI Music Studio Pro – KI-Lyrics, GPU-DSP-Status, DAW-Dateiverwaltung,
   Künstler-KI-Training, Eigene-Stimme-Analyse & SAL Music SSO Album-Publishing. */
(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function req(url, opts = {}) {
    const headers = { "X-Music-Request": "1", ...(opts.headers || {}) };
    if (opts.body && !(opts.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(url, { ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(typeof data.detail === "string" ? data.detail : `Fehler (HTTP ${res.status})`);
    }
    return data;
  }

  // ==================================================================== 1) KI-Songtext-Generierung

  async function generateAiLyrics(targetForm = null, statusEl = null) {
    const genForm = targetForm || $("#genForm");
    if (!genForm) return;
    const st = statusEl || $("#aiLyricsGenStatus");
    const btn = targetForm ? $("#remixAiLyricsBtn") : $("#aiLyricsGenBtn");
    const promptVal = (genForm.elements.prompt?.value || "").trim();
    const styleVal = (genForm.elements.style?.value || "").trim();
    const titleVal = (genForm.elements.title?.value || "").trim();
    const langVal = (genForm.elements.vocal_language?.value || "de").trim();

    if (st) st.textContent = "✨ KI schreibt Songtext …";
    if (btn) btn.disabled = true;
    try {
      const res = await req("/api/lyrics/generate", {
        method: "POST",
        body: JSON.stringify({
          prompt: promptVal,
          style: styleVal,
          title: titleVal,
          vocal_language: langVal,
          use_artist_profile: $("#useArtistProfileCb") ? $("#useArtistProfileCb").checked : true,
        }),
      });
      if (genForm.elements.instrumental) genForm.elements.instrumental.checked = false;
      if (genForm.elements.lyrics) {
        genForm.elements.lyrics.value = res.lyrics || "";
        genForm.elements.lyrics.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (!targetForm && $("#lyricsBox")) $("#lyricsBox").open = true;
      if (st) st.textContent = `✓ Songtext erstellt (${res.provider || "KI"})`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  window.generateAiLyrics = () => generateAiLyrics(null, $("#aiLyricsGenStatus"));
  $("#aiLyricsGenBtn")?.addEventListener("click", () => generateAiLyrics(null, $("#aiLyricsGenStatus")));
  $("#remixAiLyricsBtn")?.addEventListener("click", () => generateAiLyrics($("#remixStudioForm"), $("#remixStudioStatus")));
  $("#openProfileAiShortcut")?.addEventListener("click", () => {
    if (window.openUserControlPanel) {
      window.openUserControlPanel("melody");
      return;
    }
    $("#viewProfile")?.click();
  });

  // ==================================================================== 2) DAW GPU-Status & Gespeicherte Daten

  async function refreshDawGpuBadge() {
    const badge = $("#dawGpuBadge");
    if (!badge) return;
    try {
      const st = await req("/api/daw/models/status");
      const g = st.gpu_dsp || {};
      if (g.available) {
        badge.textContent = `⚡ GPU-DSP: ${g.gpu_name || "CUDA"}`;
        badge.style.background = "rgba(16,185,129,0.18)";
        badge.style.color = "#047857";
      } else {
        badge.textContent = "CPU-DSP (keine CUDA-GPU aktiv)";
      }
    } catch {
      badge.textContent = "DSP-Status unbekannt";
    }
  }
  refreshDawGpuBadge();

  function activeDawProjectId() {
    return $("#dawProjectSelect")?.value || "";
  }

  async function refreshDawFilesDialog() {
    const recBox = $("#dawSavedRecordingsList");
    const projBox = $("#dawSavedProjectsList");
    const anaBox = $("#dawSavedAnalysesList");
    const st = $("#dawFilesStatus");
    if (!recBox || !projBox || !anaBox) return;
    if (st) st.textContent = "Lade gespeicherte Daten …";
    try {
      const [recs, projs, anas] = await Promise.all([
        req("/api/daw/recordings"),
        req("/api/daw/projects"),
        req("/api/daw/analyses"),
      ]);
      const curPid = activeDawProjectId();

      recBox.innerHTML = recs.length
        ? recs.map((r) => `
          <div style="display:flex;gap:6px;align-items:center;justify-content:space-between;padding:6px 0;border-bottom:1px solid rgba(127,127,127,0.15);flex-wrap:wrap">
            <div><strong>${esc(r.name)}</strong> <span style="opacity:0.7">(${r.duration || 0}s · Spur ${r.track_num || 1})</span></div>
            <div style="display:flex;gap:4px;flex-wrap:wrap">
              ${curPid ? `<button type="button" class="sek mini" data-rec-load="${esc(r.id)}" data-track="1">Spur 1 öffnen</button>` : ""}
              ${curPid ? `<button type="button" class="sek mini" data-rec-load="${esc(r.id)}" data-track="2">Spur 2 öffnen</button>` : ""}
              <a class="sek mini" href="${esc(r.audio_url)}?download=1" style="text-decoration:none">⬇ WAV</a>
              <button type="button" class="sek mini" data-rec-rename="${esc(r.id)}" data-old="${esc(r.name)}">✏️ Umbenennen</button>
              <button type="button" class="sek mini danger" data-rec-del="${esc(r.id)}">🗑️ Löschen</button>
            </div>
          </div>`).join("")
        : "<p style='opacity:0.7'>Noch keine gespeicherten Aufnahmen vorhanden.</p>";

      projBox.innerHTML = projs.length
        ? projs.map((p) => `
          <div style="display:flex;gap:6px;align-items:center;justify-content:space-between;padding:6px 0;border-bottom:1px solid rgba(127,127,127,0.15);flex-wrap:wrap">
            <div><strong>${esc(p.title)}</strong> <span style="opacity:0.7">(${Math.round(p.duration || 0)}s)</span></div>
            <div style="display:flex;gap:4px;flex-wrap:wrap">
              <button type="button" class="sek mini" data-proj-open="${esc(p.id)}">📂 Öffnen</button>
              <button type="button" class="sek mini" data-proj-rename="${esc(p.id)}" data-old="${esc(p.title)}">✏️ Umbenennen</button>
              <button type="button" class="sek mini" data-proj-saveas="${esc(p.id)}" data-old="${esc(p.title)}">💾 Speichern unter …</button>
              <button type="button" class="sek mini danger" data-proj-del="${esc(p.id)}">🗑️ Löschen</button>
            </div>
          </div>`).join("")
        : "<p style='opacity:0.7'>Noch keine gespeicherten Studio-Projekte vorhanden.</p>";

      anaBox.innerHTML = anas.length
        ? anas.map((a) => `
          <div style="display:flex;gap:6px;align-items:center;justify-content:space-between;padding:6px 0;border-bottom:1px solid rgba(127,127,127,0.15);flex-wrap:wrap">
            <div><strong>${esc(a.title)}</strong> <span style="opacity:0.7">(Score: ${a.overall_score}/100 · ${esc(a.grade)})</span></div>
            <div style="display:flex;gap:4px;flex-wrap:wrap">
              <button type="button" class="sek mini" data-ana-rename="${esc(a.id)}" data-old="${esc(a.title)}">✏️ Umbenennen</button>
              <button type="button" class="sek mini danger" data-ana-del="${esc(a.id)}">🗑️ Löschen</button>
            </div>
          </div>`).join("")
        : "<p style='opacity:0.7'>Noch keine gespeicherten KI-Analysen vorhanden.</p>";

      if (st) st.textContent = "";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  }

  $("#dawFilesManagerBtn")?.addEventListener("click", () => {
    const dlg = $("#dawFilesDlg");
    if (!dlg) return;
    dlg.showModal();
    refreshDawFilesDialog();
  });

  $("#dawSaveRecAsBtn")?.addEventListener("click", async () => {
    const pid = activeDawProjectId();
    if (!pid) return alert("Bitte zuerst ein Studio-Projekt öffnen.");
    const trackStr = prompt("Welche Gesangsspur soll gespeichert werden? (1 = Lead-Spur, 2 = Chorus-Spur)", "1");
    if (!trackStr) return;
    const track = trackStr.trim() === "2" ? 2 : 1;
    const name = prompt("Neuer Name für die Aufnahme:", `Take Spur ${track}`);
    if (!name || !name.trim()) return;
    try {
      await req(`/api/daw/projects/${encodeURIComponent(pid)}/recordings/save-as`, {
        method: "POST",
        body: JSON.stringify({ track, name: name.trim(), use_fx: false }),
      });
      alert(`Aufnahme „${name.trim()}“ wurde erfolgreich gespeichert!`);
    } catch (err) {
      alert(`Fehler: ${err.message}`);
    }
  });

  $("#dawFilesDlg")?.addEventListener("click", async (e) => {
    const t = e.target;
    const st = $("#dawFilesStatus");
    if (!(t instanceof HTMLElement)) return;
    try {
      if (t.dataset.recRename) {
        const name = prompt("Neuer Name für die Aufnahme:", t.dataset.old || "");
        if (!name || !name.trim()) return;
        await req(`/api/daw/recordings/${encodeURIComponent(t.dataset.recRename)}`, {
          method: "PATCH",
          body: JSON.stringify({ name: name.trim() }),
        });
        await refreshDawFilesDialog();
      } else if (t.dataset.recDel) {
        if (!confirm("Diese gespeicherte Aufnahme endgültig löschen?")) return;
        await req(`/api/daw/recordings/${encodeURIComponent(t.dataset.recDel)}`, { method: "DELETE" });
        await refreshDawFilesDialog();
      } else if (t.dataset.recLoad) {
        const pid = activeDawProjectId();
        if (!pid) return;
        const track = Number(t.dataset.track || 1);
        await req(`/api/daw/projects/${encodeURIComponent(pid)}/recordings/${encodeURIComponent(t.dataset.recLoad)}/load`, {
          method: "POST",
          body: JSON.stringify({ track }),
        });
        if (st) st.textContent = `✓ Aufnahme in Spur ${track} geladen!`;
        const sel = $("#dawProjectSelect");
        if (sel) sel.dispatchEvent(new Event("change"));
      } else if (t.dataset.projOpen) {
        const sel = $("#dawProjectSelect");
        if (sel) {
          sel.value = t.dataset.projOpen;
          sel.dispatchEvent(new Event("change"));
        }
        $("#dawFilesDlg").close();
      } else if (t.dataset.projRename) {
        const title = prompt("Neuer Projektname:", t.dataset.old || "");
        if (!title || !title.trim()) return;
        await req(`/api/daw/projects/${encodeURIComponent(t.dataset.projRename)}`, {
          method: "PATCH",
          body: JSON.stringify({ title: title.trim() }),
        });
        await refreshDawFilesDialog();
      } else if (t.dataset.projSaveas) {
        const title = prompt("Projekt unter neuem Namen speichern:", `${t.dataset.old || "Projekt"} (Kopie)`);
        if (!title || !title.trim()) return;
        await req(`/api/daw/projects/${encodeURIComponent(t.dataset.projSaveas)}/save-as`, {
          method: "POST",
          body: JSON.stringify({ title: title.trim() }),
        });
        await refreshDawFilesDialog();
      } else if (t.dataset.projDel) {
        if (!confirm("Dieses Studio-Projekt inkl. aller Spuren endgültig löschen?")) return;
        await req(`/api/daw/projects/${encodeURIComponent(t.dataset.projDel)}`, { method: "DELETE" });
        await refreshDawFilesDialog();
      } else if (t.dataset.anaRename) {
        const title = prompt("Neuer Titel für die Analyse:", t.dataset.old || "");
        if (!title || !title.trim()) return;
        await req(`/api/daw/analyses/${encodeURIComponent(t.dataset.anaRename)}`, {
          method: "PATCH",
          body: JSON.stringify({ title: title.trim() }),
        });
        await refreshDawFilesDialog();
      } else if (t.dataset.anaDel) {
        if (!confirm("Diese Analyse endgültig löschen?")) return;
        await req(`/api/daw/analyses/${encodeURIComponent(t.dataset.anaDel)}`, { method: "DELETE" });
        await refreshDawFilesDialog();
      }
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  // ==================================================================== 3) Profil: KI-Training, Stimme & SAL SSO

  async function loadProfileAiAndSso() {
    // A) Bibliothek-Songs für Training-Dropdown
    try {
      const lib = await req("/api/songs");
      const sel = $("#trainLibSongSelect");
      if (sel) {
        const done = (lib || []).filter((s) => s.status === "done" && s.file);
        sel.innerHTML = `<option value="">Song aus Bibliothek hinzufügen …</option>` +
          done.map((s) => `<option value="${esc(s.id)}">${esc(s.title || s.caption.slice(0, 50))}</option>`).join("");
      }
    } catch { /* ignore */ }

    // B) Trainings-Songs & Stilprofil
    try {
      const data = await req("/api/profile/ai-training");
      const list = $("#trainSongsList");
      const box = $("#trainProfileBox");
      if (list) {
        list.innerHTML = (data.songs || []).length
          ? data.songs.map((s) => `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:4px 0;border-bottom:1px solid rgba(127,127,127,0.12)">
              <span>🎵 <strong>${esc(s.title)}</strong> · ${Math.round(s.bpm || 0)} BPM · ${esc(s.keyscale || "–")}</span>
              <button type="button" class="sek mini danger" data-train-del="${esc(s.id)}">✕</button>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine Trainings-Songs hinzugefügt.</span>";
      }
      if (box) {
        const p = data.profile;
        if (p && p.song_count > 0) {
          box.hidden = false;
          box.innerHTML = `
            <strong>✓ Trainiertes Stilprofil (${p.song_count} Songs · ${esc(p.bpm_range)} · Tonarten: ${esc(p.dominant_keys)})</strong><br>
            <span><b>Melodie:</b> ${esc(p.melody_profile)}</span><br>
            <span><b>Beat:</b> ${esc(p.beat_profile)}</span><br>
            <span><b>Stimme:</b> ${esc(p.vocal_style_profile)}</span><br>
            <span style="opacity:0.8"><b>KI-DNA:</b> ${esc(p.prompt_prefix)}</span>
          `;
        } else {
          box.hidden = true;
        }
      }
    } catch { /* ignore */ }

    // C) Eigene Stimmprofile
    try {
      const vdata = await req("/api/profile/voice");
      const vlist = $("#voiceProfilesList");
      if (vlist) {
        const voices = vdata.voices || [];
        vlist.innerHTML = voices.length
          ? voices.map((v) => `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:6px 0;border-bottom:1px solid rgba(127,127,127,0.12);flex-wrap:wrap">
              <div>
                <strong>${v.is_active ? "★ " : ""}${esc(v.name)}</strong><br>
                <span style="opacity:0.8">${esc(v.timbre_desc)}</span>
              </div>
              <div style="display:flex;gap:4px">
                ${v.is_active
                  ? `<span class="sek mini" style="opacity:0.8">Aktiv</span>`
                  : `<button type="button" class="sek mini" data-voice-act="${esc(v.id)}">Aktivieren</button>`}
                <button type="button" class="sek mini danger" data-voice-del="${esc(v.id)}">🗑️</button>
              </div>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine Stimmprobe analysiert.</span>";
      }
    } catch { /* ignore */ }

    // D) SAL Music & SSO Status
    try {
      const sst = await req("/api/sal-music/status");
      const txt = $("#salSsoStatusText");
      const linkBtn = $("#salSsoLinkBtn");
      const unlinkBtn = $("#salSsoUnlinkBtn");
      const refBtn = $("#salSsoRefreshAlbumsBtn");
      if (txt) {
        if (sst.linked) {
          txt.textContent = `✓ Verbunden mit SAL Suite SSO (${sst.sso_name || "Konto #" + sst.agency_user_id})${sst.sal_music_configured ? "" : " · SAL Music URL/API-Key noch in Admin-Einstellungen eintragen"}`;
        } else if (sst.sso_enabled) {
          txt.textContent = "Noch nicht mit SAL Suite SSO verknüpft. Verknüpfe dein Konto, um fertige Songs direkt in deine SAL Music Alben zu speichern.";
        } else {
          txt.textContent = "SAL Suite SSO ist auf diesem Server noch nicht konfiguriert (SAL_MUSIC_SSO_SECRET / Admin-Einstellungen).";
        }
      }
      if (linkBtn) linkBtn.hidden = !!sst.linked;
      if (unlinkBtn) unlinkBtn.hidden = !sst.linked;
      if (refBtn) refBtn.hidden = !(sst.linked && sst.sal_music_configured);
      // Auch direkt im "Profil bearbeiten"-Formular aktualisieren (immer sichtbar!)
      const editSsoSt = $("#profileEditSsoStatus");
      const editSsoLink = $("#profileEditSsoLinkBtn");
      const editSsoUnlink = $("#profileEditSsoUnlinkBtn");
      if (editSsoSt) {
        if (sst.linked) {
          editSsoSt.textContent = `✓ Verknüpft mit SAL Suite SSO (${sst.sso_name || "Konto #" + sst.agency_user_id})`;
        } else if (sst.sso_enabled) {
          editSsoSt.textContent = "Dieses Konto ist noch nicht mit SAL Suite SSO verknüpft.";
        } else {
          editSsoSt.textContent = "Hinweis: Bitte im Admin CP → SAL SSO & API zuerst SAL_MUSIC_SSO_SECRET speichern.";
        }
      }
      if (editSsoLink) editSsoLink.hidden = !!sst.linked;
      if (editSsoUnlink) editSsoUnlink.hidden = !sst.linked;
    } catch { /* ignore */ }

    // E) Bild-KI Training (ChatGPT-Stilbilder & Eigenes Aussehen)
    try {
      const vt = await req("/api/profile/visual-training");
      const renderThumbs = (items) => items.length
        ? items.map((it) => `
          <div style="position:relative;width:82px;text-align:center">
            <img src="${esc(it.thumb_url)}" alt="${esc(it.title)}" style="width:82px;height:82px;object-fit:cover;border-radius:8px;border:1px solid rgba(127,127,127,0.25)">
            <button type="button" data-vis-del="${esc(it.id)}" title="Löschen" style="position:absolute;top:2px;right:2px;border:0;border-radius:50%;width:20px;height:20px;background:rgba(0,0,0,0.68);color:#fff;cursor:pointer;font-size:11px;line-height:20px;padding:0">✕</button>
            <div style="font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(it.title)}</div>
          </div>`).join("")
        : "<span class='small' style='opacity:0.65'>Noch keine Bilder hochgeladen.</span>";
      const sList = $("#visualStyleRefsList");
      const pList = $("#visualPersonRefsList");
      if (sList) sList.innerHTML = renderThumbs(vt.style_refs || []);
      if (pList) pList.innerHTML = renderThumbs(vt.person_refs || []);
      const vp = vt.profile;
      if (vp) {
        if ($("#visualPersonDesc") && !$("#visualPersonDesc").value) $("#visualPersonDesc").value = vp.person_description || "";
        if ($("#visualUseAvatarCb")) $("#visualUseAvatarCb").checked = !!vp.use_profile_avatar;
        const vbox = $("#visualProfileBox");
        if (vbox) {
          vbox.hidden = false;
          vbox.innerHTML = `
            <strong>✓ Trainiertes Bild-KI Profil (${vp.style_count} Stilbilder · ${vp.person_count} Personen-Referenzen)</strong><br>
            <span><b>Farben &amp; Licht:</b> ${esc(vp.color_palette_desc)} · ${esc(vp.lighting_desc)}</span><br>
            ${vp.style_prompt_prefix ? `<span><b>Bildstil-DNA:</b> ${esc(vp.style_prompt_prefix)}</span><br>` : ""}
            ${vp.person_prompt_prefix ? `<span><b>Aussehen:</b> ${esc(vp.person_prompt_prefix)}</span>` : ""}
          `;
        }
      }
    } catch { /* ignore */ }

    // F) Externe API-Schlüssel laden
    try {
      const kdata = await req("/api/v1/keys");
      const klist = $("#apiKeysList");
      if (klist) {
        const keys = kdata.keys || [];
        klist.innerHTML = keys.length
          ? keys.map((k) => `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:5px 0;border-bottom:1px solid rgba(127,127,127,0.14);flex-wrap:wrap">
              <div><strong>${esc(k.name)}</strong> · <code>${esc(k.key_prefix)}</code> <span style="opacity:0.7">(${esc(k.scopes)}${k.last_used_at ? " · genutzt: " + esc(k.last_used_at) : ""})</span></div>
              <button type="button" class="sek mini danger" data-apikey-del="${esc(k.id)}">🗑️ Widerrufen</button>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine API-Schlüssel angelegt.</span>";
      }
    } catch { /* ignore */ }
  }

  // Bei jedem Öffnen des Profil-Dialogs aktualisieren
  $("#viewProfile")?.addEventListener("click", () => setTimeout(loadProfileAiAndSso, 80));
  $("#editProfile")?.addEventListener("click", () => setTimeout(loadProfileAiAndSso, 80));

  $("#trainAddLibBtn")?.addEventListener("click", async () => {
    const sid = $("#trainLibSongSelect")?.value;
    const st = $("#trainStatus");
    if (!sid) return;
    if (st) st.textContent = "Analysiere Song …";
    try {
      await req("/api/profile/ai-training/add-library-song", { method: "POST", body: JSON.stringify({ song_id: sid }) });
      if (st) st.textContent = "✓ Song hinzugefügt!";
      await loadProfileAiAndSso();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#trainUploadForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#trainStatus");
    if (st) st.textContent = "Lade & analysiere Song …";
    try {
      await req("/api/profile/ai-training/upload", { method: "POST", body: new FormData(formEl) });
      formEl.reset();
      if (st) st.textContent = "✓ Song analysiert & hinzugefügt!";
      await loadProfileAiAndSso();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#trainRunBtn")?.addEventListener("click", async () => {
    const st = $("#trainStatus");
    if (st) st.textContent = "🚀 Trainiere KI-Stilprofil auf deine Songs …";
    try {
      await req("/api/profile/ai-training/train", { method: "POST" });
      if (st) st.textContent = "✓ KI-Stilprofil erfolgreich trainiert!";
      await loadProfileAiAndSso();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#trainSongsList")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-train-del]");
    if (!btn) return;
    await req(`/api/profile/ai-training/songs/${encodeURIComponent(btn.dataset.trainDel)}`, { method: "DELETE" });
    await loadProfileAiAndSso();
  });

  $("#voiceUploadForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#voiceStatus");
    if (st) st.textContent = "🎤 Analysiere Stimmprobe …";
    try {
      await req("/api/profile/voice/analyze", { method: "POST", body: new FormData(formEl) });
      formEl.reset();
      if (st) st.textContent = "✓ Stimme analysiert & aktiviert!";
      await loadProfileAiAndSso();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  // Live Mikrofon-Stimmprobe im Profil
  let voiceRec = null;
  let voiceChunks = [];
  $("#voiceMicRecBtn")?.addEventListener("click", async () => {
    const btn = $("#voiceMicRecBtn");
    const st = $("#voiceStatus");
    if (voiceRec && voiceRec.state === "recording") {
      voiceRec.stop();
      btn.textContent = "🔴 Stimmprobe per Mikrofon aufnehmen";
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      voiceChunks = [];
      voiceRec = new MediaRecorder(stream);
      voiceRec.ondataavailable = (ev) => { if (ev.data.size > 0) voiceChunks.push(ev.data); };
      voiceRec.onstop = async () => {
        stream.getTracks().forEach((tr) => tr.stop());
        const blob = new Blob(voiceChunks, { type: voiceRec.mimeType || "audio/webm" });
        const fd = new FormData();
        fd.append("file", blob, "mic_voice.webm");
        fd.append("name", "Meine Mikrofon-Stimme");
        if (st) st.textContent = "🎤 Analysiere Aufnahme …";
        try {
          await req("/api/profile/voice/analyze", { method: "POST", body: fd });
          if (st) st.textContent = "✓ Eigene Stimme analysiert & aktiviert!";
          await loadProfileAiAndSso();
        } catch (err) {
          if (st) st.textContent = `⚠ ${err.message}`;
        }
      };
      voiceRec.start();
      btn.textContent = "⏹ Aufnahme stoppen & analysieren";
      if (st) st.textContent = "🔴 Sprich oder singe 10–20 Sekunden deutlich ins Mikrofon …";
    } catch (err) {
      if (st) st.textContent = `⚠ Mikrofon nicht verfügbar: ${err.message}`;
    }
  });

  $("#voiceProfilesList")?.addEventListener("click", async (e) => {
    const act = e.target.closest("[data-voice-act]");
    const del = e.target.closest("[data-voice-del]");
    if (act) {
      await req(`/api/profile/voice/${encodeURIComponent(act.dataset.voiceAct)}/activate`, { method: "PUT" });
      await loadProfileAiAndSso();
    } else if (del) {
      if (!confirm("Dieses Stimmprofil löschen?")) return;
      await req(`/api/profile/voice/${encodeURIComponent(del.dataset.voiceDel)}`, { method: "DELETE" });
      await loadProfileAiAndSso();
    }
  });

  $("#salSsoUnlinkBtn")?.addEventListener("click", async () => {
    if (!confirm("SAL Suite SSO wirklich von diesem Konto trennen?")) return;
    await req("/api/sal-music/unlink", { method: "POST" });
    await loadProfileAiAndSso();
  });
  $("#profileEditSsoUnlinkBtn")?.addEventListener("click", async () => {
    if (!confirm("SAL Suite SSO wirklich von diesem Konto trennen?")) return;
    await req("/api/sal-music/unlink", { method: "POST" });
    await loadProfileAiAndSso();
  });

  // Bild-KI Training Events (ChatGPT-Stilbilder & Personenfotos)
  for (const formId of ["#visualStyleUploadForm", "#visualPersonUploadForm"]) {
    $(formId)?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const formEl = e.currentTarget;
      const st = $("#visualTrainStatus");
      if (st) st.textContent = "Lade & analysiere Bild …";
      try {
        await req("/api/profile/visual-training/upload", { method: "POST", body: new FormData(formEl) });
        formEl.reset();
        if (st) st.textContent = "✓ Bild gespeichert!";
        await loadProfileAiAndSso();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    });
  }

  $("#profileVisualAiSection")?.addEventListener("click", async (e) => {
    const del = e.target.closest("[data-vis-del]");
    if (!del) return;
    await req(`/api/profile/visual-training/refs/${encodeURIComponent(del.dataset.visDel)}`, { method: "DELETE" });
    await loadProfileAiAndSso();
  });

  $("#visualTrainRunBtn")?.addEventListener("click", async () => {
    const st = $("#visualTrainStatus");
    if (st) st.textContent = "🚀 Trainiere Bild-KI auf deinen Stil & dein Aussehen …";
    try {
      await req("/api/profile/visual-training/train", {
        method: "POST",
        body: JSON.stringify({
          person_description: ($("#visualPersonDesc")?.value || "").trim(),
          use_profile_avatar: $("#visualUseAvatarCb") ? $("#visualUseAvatarCb").checked : true,
          use_by_default: true,
        }),
      });
      if (st) st.textContent = "✓ Bild-KI Profil erfolgreich trainiert!";
      await loadProfileAiAndSso();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  // Admin CP: SAL Suite SSO & SAL Music Konfiguration laden & speichern
  async function loadSalSsoAdminConfig() {
    const f = $("#salSsoAdminForm");
    const st = $("#salSsoAdminStatus");
    if (!f) return;
    try {
      const cfg = await req("/api/admin/sal-music-config");
      f.elements.sal_suite_url.value = cfg.sal_suite_url || "";
      f.elements.sal_music_url.value = cfg.sal_music_url || "";
      if (st) {
        st.textContent = `Status: SSO-Secret ${cfg.has_sso_secret ? "✓ hinterlegt" : "✕ fehlt"} · Agency API-Key ${cfg.has_agency_api_key ? "✓ hinterlegt" : "✕ fehlt"}`;
      }
    } catch { /* nicht Admin */ }
  }
  $("#usersDlg")?.addEventListener("toggle", loadSalSsoAdminConfig);
  $("#openAdminCp")?.addEventListener("click", () => setTimeout(loadSalSsoAdminConfig, 120));
  loadSalSsoAdminConfig();

  $("#salSsoAdminForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#salSsoAdminStatus");
    if (st) st.textContent = "Speichere …";
    try {
      const res = await req("/api/admin/sal-music-config", {
        method: "PUT",
        body: JSON.stringify({
          sal_suite_url: f.elements.sal_suite_url.value.trim(),
          sal_music_url: f.elements.sal_music_url.value.trim(),
          sal_sso_secret: f.elements.sal_sso_secret.value.trim(),
          sal_agency_api_key: f.elements.sal_agency_api_key.value.trim(),
        }),
      });
      f.elements.sal_sso_secret.value = "";
      f.elements.sal_agency_api_key.value = "";
      if (st) st.textContent = `✓ Gespeichert! SSO-Secret ${res.has_sso_secret ? "✓ aktiv" : "✕ fehlt"} · API-Key ${res.has_agency_api_key ? "✓ aktiv" : "✕ fehlt"}`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#salSsoRefreshAlbumsBtn")?.addEventListener("click", async () => {
    const prev = $("#salSsoAlbumsPreview");
    if (!prev) return;
    prev.textContent = "Lade Künstler-Alben von SAL Music …";
    try {
      const data = await req("/api/sal-music/albums");
      const artists = data.artists || [];
      if (!artists.length) {
        prev.textContent = "Keine Künstlerprofile auf SAL Music für dieses SSO-Konto gefunden.";
        return;
      }
      prev.innerHTML = artists.map((a) => `
        <div style="margin-bottom:6px">
          <strong>🎤 ${esc(a.name)}</strong> (${(a.albums || []).length} Alben):
          ${(a.albums || []).map((alb) => `<span style="display:inline-block;margin:2px 4px;padding:2px 6px;border-radius:6px;background:rgba(127,127,127,0.14)">💿 ${esc(alb.title)} (${alb.track_count})</span>`).join("") || "<em>noch keine Alben</em>"}
        </div>`).join("");
    } catch (err) {
      prev.textContent = `⚠ ${err.message}`;
    }
  });

  // ==================================================================== 4) SAL Music Album Publish Dialog

  let salPublishSong = null;
  let salArtistsCache = [];

  function populateSalAlbumsForArtist(artistId) {
    const albSel = $("#salPubAlbumSelect");
    if (!albSel) return;
    const artist = salArtistsCache.find((a) => String(a.id) === String(artistId));
    const albums = artist ? (artist.albums || []) : [];
    albSel.innerHTML = `<option value="">(Als Single ohne Album speichern)</option>` +
      albums.map((alb) => `<option value="${esc(alb.id)}">💿 ${esc(alb.title)} (${esc(alb.release_type)} · ${alb.track_count} Titel)</option>`).join("");
  }

  window.openSalMusicPublish = async (song) => {
    salPublishSong = song;
    const dlg = $("#salMusicPublishDlg");
    const st = $("#salPubStatus");
    const artSel = $("#salPubArtistSelect");
    if (!dlg || !artSel) return;
    $("#salPubSongInfo").textContent = `Song: ${song.title || song.caption.slice(0, 60)}`;
    $("#salPubTitle").value = song.title || song.caption.slice(0, 80);
    $("#salPubGenre").value = (song.params?.style || "").split(",")[0].trim();
    if (st) st.textContent = "Lade deine SAL Music Künstler & Alben …";
    artSel.innerHTML = "";
    dlg.showModal();
    try {
      const data = await req("/api/sal-music/albums");
      salArtistsCache = data.artists || [];
      if (!salArtistsCache.length) {
        if (st) st.textContent = "⚠ Keine Künstler auf SAL Music gefunden. Verknüpfe zuerst dein Konto mit SAL SSO im Profil.";
        return;
      }
      artSel.innerHTML = salArtistsCache.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("");
      populateSalAlbumsForArtist(salArtistsCache[0].id);
      if (st) st.textContent = "";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  };

  $("#salPubArtistSelect")?.addEventListener("change", (e) => populateSalAlbumsForArtist(e.target.value));

  $("#salCreateAlbumBtn")?.addEventListener("click", async () => {
    const artistId = Number($("#salPubArtistSelect")?.value || 0);
    const title = ($("#salNewAlbumTitle")?.value || "").trim();
    const release_type = $("#salNewAlbumType")?.value || "album";
    const st = $("#salPubStatus");
    if (!artistId || !title) return;
    if (st) st.textContent = "Erstelle Album auf SAL Music …";
    try {
      const created = await req("/api/sal-music/albums", {
        method: "POST",
        body: JSON.stringify({ artist_id: artistId, title, release_type }),
      });
      const art = salArtistsCache.find((a) => a.id === artistId);
      if (art) {
        art.albums = [created, ...(art.albums || [])];
        populateSalAlbumsForArtist(artistId);
        $("#salPubAlbumSelect").value = String(created.id);
      }
      $("#salNewAlbumTitle").value = "";
      if (st) st.textContent = `✓ Album „${created.title}“ erstellt!`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#salPubForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!salPublishSong) return;
    const btn = $("#salPubSubmitBtn");
    const st = $("#salPubStatus");
    const artistId = Number($("#salPubArtistSelect")?.value || 0);
    const albVal = $("#salPubAlbumSelect")?.value || "";
    if (!artistId) return;
    btn.disabled = true;
    if (st) st.textContent = "⏳ Übertrage Song & Cover zu SAL Music …";
    try {
      const res = await req(`/api/sal-music/publish/${encodeURIComponent(salPublishSong.id)}`, {
        method: "POST",
        body: JSON.stringify({
          artist_id: artistId,
          album_id: albVal ? Number(albVal) : null,
          title: $("#salPubTitle").value.trim(),
          genre: $("#salPubGenre").value.trim(),
        }),
      });
      if (st) st.textContent = `✓ Erfolgreich in SAL Music gespeichert! (Track #${res.track_id}, Status: ${res.status})`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
  $("#apiKeyCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const box = $("#apiKeyCreatedBox");
    const name = (formEl.elements.name?.value || "").trim();
    const scopes = (formEl.elements.scopes?.value || "*").trim();
    if (!name) return;
    try {
      const created = await req("/api/v1/keys", { method: "POST", body: JSON.stringify({ name, scopes }) });
      formEl.reset();
      if (box) {
        box.hidden = false;
        box.innerHTML = `
          <strong>✓ Neuer API-Key für „${esc(created.name)}“ (nur einmal sichtbar!):</strong><br>
          <div style="display:flex;gap:6px;align-items:center;margin-top:6px;flex-wrap:wrap">
            <code id="newApiKeyVal" style="padding:4px 8px;background:rgba(0,0,0,0.08);border-radius:6px;word-break:break-all">${esc(created.api_key)}</code>
            <button type="button" class="sek mini" id="copyNewApiKeyBtn">📋 Kopieren</button>
          </div>
        `;
        $("#copyNewApiKeyBtn")?.addEventListener("click", () => {
          navigator.clipboard?.writeText(created.api_key);
          $("#copyNewApiKeyBtn").textContent = "✓ Kopiert!";
        });
      }
      await loadProfileAiAndSso();
    } catch (err) {
      if (box) { box.hidden = false; box.textContent = `⚠ ${err.message}`; }
    }
  });

  $("#apiKeysList")?.addEventListener("click", async (e) => {
    const del = e.target.closest("[data-apikey-del]");
    if (!del) return;
    if (!confirm("Diesen API-Schlüssel dauerhaft widerrufen? Verbundene Dienste verlieren sofort den Zugriff.")) return;
    await req(`/api/v1/keys/${encodeURIComponent(del.dataset.apikeyDel)}`, { method: "DELETE" });
    await loadProfileAiAndSso();
  });

  // ==================================================================== 5) Vollbild Admin Control Panel (#adminView)

  let acpEditingOrigUsername = null;
  let acpUsersCache = [];

  function selectAcpSection(secName) {
    document.querySelectorAll(".acp-side-btn[data-acp-section]").forEach((b) => {
      b.classList.toggle("active", b.dataset.acpSection === secName);
    });
    document.querySelectorAll(".acp-section[data-acp-panel]").forEach((p) => {
      p.hidden = p.dataset.acpPanel !== secName;
    });
    if (secName === "users") loadAcpUsers();
    if (secName === "sso") loadAcpSsoConfig();
    if (secName === "ai") loadAcpAiSettings();
    if (secName === "project") loadAcpSiteSettings();
    if (secName === "system") loadAcpSystemStatus();
  }

  document.querySelectorAll(".acp-side-btn[data-acp-section]").forEach((btn) => {
    btn.addEventListener("click", () => selectAcpSection(btn.dataset.acpSection));
  });

  $("#adminView")?.addEventListener("click", (e) => {
    const tab = e.target.closest?.(".acp-tab[data-acp-tab]");
    if (!tab) return;
    const sec = tab.closest(".acp-section");
    if (!sec) return;
    const targetSub = tab.dataset.acpTab;
    sec.querySelectorAll(".acp-tab[data-acp-tab]").forEach((t) => t.classList.toggle("active", t === tab));
    sec.querySelectorAll(".acp-subpanel[data-acp-sub]").forEach((sp) => {
      sp.hidden = sp.dataset.acpSub !== targetSub;
    });
  });

  async function loadAcpUsers() {
    const listEl = $("#acpUsersList");
    const st = $("#acpUsersStatus");
    if (!listEl) return;
    const q = ($("#acpUserSearch")?.value || "").trim();
    try {
      const users = await req(`/api/users${q ? "?q=" + encodeURIComponent(q) : ""}`);
      acpUsersCache = users || [];
      listEl.innerHTML = acpUsersCache.length
        ? acpUsersCache.map((u) => `
          <div class="acp-user-row">
            <div>
              <strong>@${esc(u.username)}</strong>
              ${u.display_name ? `<span style="opacity:0.8"> (${esc(u.display_name)})</span>` : ""}
              <span class="acp-badge ${u.role === "admin" ? "admin" : ""}">${esc(u.role)}</span>
              ${u.sal_agency_user_id ? `<span class="acp-badge sso">🔗 SAL SSO #${esc(u.sal_agency_user_id)}</span>` : ""}
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="sek mini" data-acp-edit-user="${esc(u.username)}">✏️ Bearbeiten</button>
              <button type="button" class="sek mini danger" data-acp-del-user="${esc(u.username)}">🗑️ Löschen</button>
            </div>
          </div>`).join("")
        : "<p class='small' style='opacity:0.7'>Keine Benutzer gefunden.</p>";
      if (st) st.textContent = `${acpUsersCache.length} Benutzer geladen.`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  }

  $("#acpUserSearch")?.addEventListener("input", () => loadAcpUsers());
  $("#acpUserRefreshBtn")?.addEventListener("click", () => loadAcpUsers());

  $("#acpUsersList")?.addEventListener("click", async (e) => {
    const editBtn = e.target.closest?.("[data-acp-edit-user]");
    const delBtn = e.target.closest?.("[data-acp-del-user]");
    const st = $("#acpUsersStatus");
    if (editBtn) {
      const uname = editBtn.dataset.acpEditUser;
      const u = acpUsersCache.find((x) => x.username === uname);
      if (!u) return;
      acpEditingOrigUsername = u.username;
      const dlg = $("#acpUserEditDlg");
      const formEl = $("#acpUserEditForm");
      $("#acpEditOrigName").textContent = `@${u.username}`;
      formEl.elements.username.value = u.username;
      formEl.elements.display_name.value = u.display_name || "";
      formEl.elements.role.value = u.role || "user";
      formEl.elements.password.value = "";
      if ($("#acpUserEditStatus")) $("#acpUserEditStatus").textContent = "";
      dlg?.showModal();
    } else if (delBtn) {
      const uname = delBtn.dataset.acpDelUser;
      if (!confirm(`Benutzer „@${uname}“ wirklich dauerhaft löschen?`)) return;
      try {
        await req(`/api/users/${encodeURIComponent(uname)}`, { method: "DELETE" });
        if (st) st.textContent = `✓ Benutzer @${uname} wurde gelöscht.`;
        await loadAcpUsers();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    }
  });

  $("#acpOpenCreateUserPopupBtn")?.addEventListener("click", () => {
    const dlg = $("#acpUserCreateDlg");
    $("#acpUserCreateForm")?.reset();
    if ($("#acpUserCreateStatus")) $("#acpUserCreateStatus").textContent = "";
    dlg?.showModal();
  });

  $("#acpUserEditForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!acpEditingOrigUsername) return;
    const formEl = e.currentTarget;
    const st = $("#acpUserEditStatus") || $("#acpUsersStatus");
    const payload = {
      username: formEl.elements.username.value.trim(),
      display_name: formEl.elements.display_name.value.trim(),
      role: formEl.elements.role.value,
    };
    const pw = formEl.elements.password.value;
    if (pw) payload.password = pw;
    try {
      const res = await req(`/api/users/${encodeURIComponent(acpEditingOrigUsername)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      acpEditingOrigUsername = null;
      $("#acpUserEditDlg")?.close();
      if ($("#acpUsersStatus")) $("#acpUsersStatus").textContent = `✓ Benutzer @${res.username} erfolgreich aktualisiert!`;
      await loadAcpUsers();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#acpUserCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#acpUserCreateStatus");
    if (st) st.textContent = "Erstelle Benutzer …";
    try {
      const res = await req("/api/users", {
        method: "POST",
        body: JSON.stringify({
          username: formEl.elements.username.value.trim(),
          display_name: formEl.elements.display_name.value.trim(),
          password: formEl.elements.password.value,
          role: formEl.elements.role.value,
        }),
      });
      formEl.reset();
      $("#acpUserCreateDlg")?.close();
      if ($("#acpUsersStatus")) $("#acpUsersStatus").textContent = `✓ Benutzer @${res.username} (${res.role}) erfolgreich erstellt!`;
      await loadAcpUsers();
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  async function loadAcpSsoConfig() {
    const f = $("#acpSalSsoForm");
    const st = $("#acpSalSsoStatus");
    if (!f) return;
    try {
      const cfg = await req("/api/admin/sal-music-config");
      f.elements.sal_suite_url.value = cfg.sal_suite_url || "";
      f.elements.sal_music_url.value = cfg.sal_music_url || "";
      if (st) st.textContent = `Status: SSO-Secret ${cfg.has_sso_secret ? "✓ aktiv" : "✕ fehlt"} · Agency API-Key ${cfg.has_agency_api_key ? "✓ aktiv" : "✕ fehlt"}`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  }

  $("#acpSalSsoForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#acpSalSsoStatus");
    try {
      const res = await req("/api/admin/sal-music-config", {
        method: "PUT",
        body: JSON.stringify({
          sal_suite_url: formEl.elements.sal_suite_url.value.trim(),
          sal_music_url: formEl.elements.sal_music_url.value.trim(),
          sal_sso_secret: formEl.elements.sal_sso_secret.value.trim(),
          sal_agency_api_key: formEl.elements.sal_agency_api_key.value.trim(),
        }),
      });
      formEl.elements.sal_sso_secret.value = "";
      formEl.elements.sal_agency_api_key.value = "";
      if (st) st.textContent = `✓ Gespeichert! SSO-Secret ${res.has_sso_secret ? "✓ aktiv" : "✕ fehlt"} · API-Key ${res.has_agency_api_key ? "✓ aktiv" : "✕ fehlt"}`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#acpOpenProfileApiBtn")?.addEventListener("click", () => {
    if (window.openUserControlPanel) {
      window.openUserControlPanel("connections", "conn-api");
      return;
    }
    $("#viewProfile")?.click();
  });

  async function loadAcpAiSettings() {
    const f = $("#acpImageForm");
    const hEl = $("#acpMusicHealthText");
    try {
      const img = await req("/api/admin/image-settings");
      if (f) {
        f.elements.mode.value = img.mode || "both";
        f.elements.hardware_profile.value = img.hardware_profile || "balanced";
        f.elements.fp8_enabled.checked = !!img.fp8_enabled;
        f.elements.fast_disk.checked = !!img.fast_disk;
        f.elements.fallback_cover.checked = !!img.fallback_cover;
      }
    } catch { /* ignore */ }
    if (hEl) {
      try {
        const h = await req("/api/health");
        hEl.textContent = h.ok ? "✓ ACE-Step Musik-Server ist ONLINE und bereit." : `⚠ ACE-Step Musik-Server OFFLINE (${h.error || "nicht erreichbar"}) – auf dem LXC mit './sal-ai-ctl.sh status' & './sal-ai-ctl.sh logs' prüfen.`;
      } catch {
        hEl.textContent = "⚠ Musik-Server Status konnte nicht abgefragt werden.";
      }
    }
    await loadMusicModelsUi();
    await loadImageModelsUi();
  }

  async function loadImageModelsUi() {
    const listEl = $("#acpImageModelsList");
    if (!listEl) return;
    try {
      const data = await req("/api/image/models");
      const models = data.models || [];
      const activeId = data.active_model_id || "";
      listEl.innerHTML = models.map((m) => {
        const isActive = m.active || m.id === activeId;
        const sizeLabel = m.size_gb ? `${Number(m.size_gb).toFixed(1)} GB` : "";
        return `
          <div class="acp-user-row">
            <div style="flex:1;min-width:240px">
              <strong>${esc(m.name)}</strong>
              <span class="acp-badge ${m.recommended ? "sso" : ""}">${esc(m.badge || "Lokal")}</span>
              ${sizeLabel ? `<span class="small" style="opacity:0.7">(${esc(sizeLabel)}${m.vram_min_gb ? ` · ab ${esc(m.vram_min_gb)} GB VRAM` : ""})</span>` : ""}
              <div class="small" style="margin-top:3px;opacity:0.85">${esc(m.recommendation || "")}</div>
              ${m.downloading ? `<div class="small" style="color:#0369a1;margin-top:2px">⏳ ${esc(m.progress || "Lädt …")}</div>` : ""}
              ${m.error ? `<div class="small" style="color:#be123c;margin-top:2px">⚠ ${esc(m.error)}</div>` : ""}
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
              ${m.installed
                ? (isActive
                  ? `<span class="acp-badge sso">✓ Aktiv</span>`
                  : `<button type="button" class="sek mini" data-img-set-default="${esc(m.id)}">Als Standard setzen</button>`)
                : `<button type="button" class="aktion mini" data-img-install="${esc(m.id)}" ${m.downloading ? "disabled" : ""}>${m.downloading ? "Lädt …" : "⬇️ Herunterladen"}</button>`}
            </div>
          </div>`;
      }).join("");
    } catch { /* ignore */ }
  }

  $("#acpImageModelsList")?.addEventListener("click", async (e) => {
    const instBtn = e.target.closest?.("[data-img-install]");
    const defBtn = e.target.closest?.("[data-img-set-default]");
    const st = $("#acpImageModelsStatus");
    if (instBtn) {
      const mid = instBtn.dataset.imgInstall;
      if (st) st.textContent = `Starte Download für ${mid} …`;
      try {
        const res = await req(`/api/image/models/${encodeURIComponent(mid)}/install`, { method: "POST" });
        if (st) st.textContent = res.progress || "Download gestartet!";
        await loadImageModelsUi();
        setTimeout(loadImageModelsUi, 5000);
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    } else if (defBtn) {
      const mid = defBtn.dataset.imgSetDefault;
      try {
        await req("/api/image/models/select", { method: "PUT", body: JSON.stringify({ model_id: mid }) });
        if (st) st.textContent = "✓ Aktives Bildmodell umgestellt!";
        await loadImageModelsUi();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    }
  });

  let musicModelsCache = [];
  async function loadMusicModelsUi() {
    try {
      const data = await req("/api/music/models");
      musicModelsCache = data.models || [];
      const ditModels = musicModelsCache.filter((m) => m.kind === "dit");
      const lmModels = musicModelsCache.filter((m) => m.kind === "lm");

      // 1) Generator Dropdowns + Empfehlungstext aktualisieren
      const ditSel = $("#genDitModel");
      const lmSel = $("#genLmModel");
      if (ditSel && ditModels.length) {
        const prev = ditSel.value || data.active_dit || "standard";
        ditSel.innerHTML = ditModels.map((m) =>
          `<option value="${esc(m.id)}" ${m.installed ? "" : "data-missing='1'"}>${esc(m.name)} · ${esc(m.badge)}${m.installed ? "" : " (nicht geladen)"}</option>`
        ).join("");
        ditSel.value = ditModels.some((m) => m.id === prev) ? prev : "standard";
        const curDit = ditModels.find((m) => m.id === ditSel.value);
        if ($("#genDitRec") && curDit) $("#genDitRec").textContent = `${curDit.badge}: ${curDit.recommendation}${curDit.installed ? "" : " (Bitte im Admin CP → Bild- & Musik-KI laden)"}`;
      }
      if (lmSel && lmModels.length) {
        const prev = lmSel.value || data.active_lm || "";
        lmSel.innerHTML = `<option value="">Auto (Server-Standard)</option>` + lmModels.map((m) =>
          `<option value="${esc(m.filename)}">${esc(m.name)} · ${esc(m.badge)}${m.installed ? "" : " (nicht geladen)"}</option>`
        ).join("");
        lmSel.value = prev;
      }

      // 2) Admin CP Modell-Liste mit Empfehlung & 1-Klick-Download
      const acpList = $("#acpMusicModelsList");
      if (acpList) {
        acpList.innerHTML = musicModelsCache.map((m) => {
          const isActive = (m.kind === "dit" && data.active_dit === m.id) || (m.kind === "lm" && data.active_lm === m.filename);
          return `
            <div class="acp-user-row">
              <div style="flex:1;min-width:240px">
                <strong>${esc(m.name)}</strong>
                <span class="acp-badge ${m.recommended ? "sso" : ""}">${esc(m.badge)}</span>
                <span class="small" style="opacity:0.7">(${(m.size_mb / 1000).toFixed(1)} GB · ${m.kind === "dit" ? "Klangmodell" : "Song-Planer"})</span>
                <div class="small" style="margin-top:3px;opacity:0.85">${esc(m.recommendation)}</div>
                ${m.downloading ? `<div class="small" style="color:#0369a1;margin-top:2px">⏳ ${esc(m.progress || "Lädt …")}</div>` : ""}
                ${m.error ? `<div class="small" style="color:#be123c;margin-top:2px">⚠ ${esc(m.error)}</div>` : ""}
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
                ${m.installed
                  ? (isActive
                    ? `<span class="acp-badge sso">✓ Standard aktiv</span>`
                    : `<button type="button" class="sek mini" data-music-set-default="${esc(m.id)}" data-kind="${esc(m.kind)}" data-file="${esc(m.filename)}">Als Standard setzen</button>`)
                  : `<button type="button" class="aktion mini" data-music-install="${esc(m.id)}" ${m.downloading ? "disabled" : ""}>${m.downloading ? "Lädt …" : "⬇️ Herunterladen"}</button>`}
              </div>
            </div>`;
        }).join("");
      }
    } catch { /* ignore */ }
  }

  $("#genDitModel")?.addEventListener("change", (e) => {
    const m = musicModelsCache.find((x) => x.id === e.target.value);
    if (m && $("#genDitRec")) {
      $("#genDitRec").textContent = `${m.badge}: ${m.recommendation}${m.installed ? "" : " (Bitte im Admin CP → Bild- & Musik-KI laden)"}`;
    }
  });
  $("#genLmModel")?.addEventListener("change", (e) => {
    const m = musicModelsCache.find((x) => x.filename === e.target.value);
    if ($("#genLmRec")) {
      $("#genLmRec").textContent = m
        ? `${m.badge}: ${m.recommendation}${m.installed ? "" : " (Bitte im Admin CP → Bild- & Musik-KI laden)"}`
        : "⭐ Empfohlen: LM 1.7B für Allrounder, LM 4B im Split-Modus für maximale Songstruktur.";
    }
  });

  $("#acpMusicModelsList")?.addEventListener("click", async (e) => {
    const instBtn = e.target.closest?.("[data-music-install]");
    const defBtn = e.target.closest?.("[data-music-set-default]");
    const st = $("#acpMusicModelsStatus");
    if (instBtn) {
      const mid = instBtn.dataset.musicInstall;
      if (st) st.textContent = `Starte Download für ${mid} …`;
      try {
        const res = await req(`/api/music/models/${encodeURIComponent(mid)}/install`, { method: "POST" });
        if (st) st.textContent = res.progress || "Download gestartet!";
        await loadMusicModelsUi();
        setTimeout(loadMusicModelsUi, 4000);
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    } else if (defBtn) {
      const kind = defBtn.dataset.kind;
      const body = kind === "dit" ? { dit: defBtn.dataset.musicSetDefault } : { lm_model: defBtn.dataset.file };
      try {
        await req("/api/settings", { method: "PUT", body: JSON.stringify(body) });
        if (st) st.textContent = "✓ Standard-Musikmodell aktualisiert!";
        await loadMusicModelsUi();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    }
  });

  loadMusicModelsUi();

  $("#acpImageForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#acpImageStatus");
    try {
      await req("/api/admin/image-settings", {
        method: "PUT",
        body: JSON.stringify({
          mode: formEl.elements.mode.value,
          hardware_profile: formEl.elements.hardware_profile.value,
          fp8_enabled: formEl.elements.fp8_enabled.checked,
          fast_disk: formEl.elements.fast_disk.checked,
          fallback_cover: formEl.elements.fallback_cover.checked,
          api_key: formEl.elements.api_key.value.trim(),
        }),
      });
      formEl.elements.api_key.value = "";
      if (st) st.textContent = "✓ Bild-Einstellungen gespeichert!";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#acpOpenMusicSettingsBtn")?.addEventListener("click", () => $("#settingsBtn")?.click());

  async function loadAcpSiteSettings() {
    const f = $("#acpSiteForm");
    if (!f) return;
    try {
      const d = await req("/api/admin/site-settings");
      f.elements.fork_url.value = d.fork_url || "";
      f.elements.source_url.value = d.source_url || "";
      f.elements.coffee_url.value = d.coffee_url || "";
      f.elements.roadmap_progress.value = d.roadmap_progress ?? 0;
      f.elements.changelog.value = d.changelog || "";
      f.elements.roadmap.value = d.roadmap || "";
    } catch { /* ignore */ }
  }

  $("#acpSiteForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#acpSiteStatus");
    try {
      await req("/api/admin/site-settings", {
        method: "PUT",
        body: JSON.stringify({
          fork_url: formEl.elements.fork_url.value.trim(),
          source_url: formEl.elements.source_url.value.trim(),
          coffee_url: formEl.elements.coffee_url.value.trim(),
          roadmap_progress: Number(formEl.elements.roadmap_progress.value || 0),
          changelog: formEl.elements.changelog.value,
          roadmap: formEl.elements.roadmap.value,
        }),
      });
      if (st) st.textContent = "✓ Projekt-Dokumentation gespeichert!";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  async function loadAcpSystemStatus() {
    const box = $("#acpSystemStatusBox");
    if (!box) return;
    box.textContent = "Lade Live-Systemstatus …";
    try {
      const h = await req("/api/v1/health");
      const dbInfo = h.database || {};
      const gpu = h.gpu_dsp || {};
      const mus = h.music_engine || {};
      const img = h.image_providers || {};
      box.innerHTML = `
        <div><strong>Datenbank:</strong> ${esc(dbInfo.backend || "?")} (${esc(dbInfo.driver || "")}) · <code>${esc(dbInfo.target || "")}</code></div>
        <div><strong>Musik-KI (ACE-Step):</strong> ${mus.ok ? "🟢 ONLINE" : "🔴 OFFLINE"} (${esc(mus.url || "")})</div>
        <div><strong>GPU Audio-DSP (CUDA):</strong> ${gpu.available ? "🟢 AKTIV · " + esc(gpu.gpu_name || "CUDA") : "🟡 CPU-Modus"}</div>
        <div><strong>Bild-KI Provider:</strong> FLUX.2 Lokal: ${img.native ? "🟢" : "⚪"} · ComfyUI: ${img.local ? "🟢" : "⚪"} · OpenAI: ${img.openai ? "🟢" : "⚪"}</div>
      `;
    } catch (err) {
      box.textContent = `⚠ Status konnte nicht geladen werden: ${err.message}`;
    }
  }
  $("#acpRefreshSysBtn")?.addEventListener("click", () => loadAcpSystemStatus());
  $("#acpShutdownBtn")?.addEventListener("click", async () => {
    if (!confirm("SAL AI Studio Server jetzt wirklich stoppen?")) return;
    const st = $("#acpControlStatus");
    try {
      await req("/api/shutdown", { method: "POST" });
      if (st) st.textContent = "Server wird gestoppt …";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  window.onAdminViewShown = () => {
    const tEl = $("#globalTopbarTitle");
    if (tEl) tEl.textContent = "🛡️ Admin Control Panel";
    loadAcpUsers();
    loadAcpSsoConfig();
    loadStyleProfilesAll();
  };

  // ==================================================================== 6) Generische AJAX-Dialog-Schließen-Buttons
  document.addEventListener("click", (e) => {
    const closeBtn = e.target.closest?.("[data-close-dlg]");
    if (!closeBtn) return;
    const dlg = document.getElementById(closeBtn.dataset.closeDlg);
    if (dlg && typeof dlg.close === "function") dlg.close();
  });

  // ==================================================================== 7) Zuweisbare Stil- & Melodie-Profile + User Control Panel (#profileView)

  let styleProfilesCache = [];

  function renderStyleProfileCard(p, allowAssign) {
    const userOptions = acpUsersCache.length
      ? [`<option value="">(Alle / Global)</option>`, ...acpUsersCache.map((u) =>
          `<option value="${esc(u.username)}" ${p.assigned_username === u.username ? "selected" : ""}>@${esc(u.username)}${u.display_name ? " (" + esc(u.display_name) + ")" : ""}</option>`
        )].join("")
      : `<option value="${esc(p.assigned_username)}">${p.assigned_username ? "@" + esc(p.assigned_username) : "Eigenes Profil"}</option>`;

    const songsHtml = (p.songs || []).length
      ? p.songs.map((s) => `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:3px 0;font-size:12px;border-bottom:1px dashed rgba(127,127,127,0.16)">
          <span>🎵 ${esc(s.title)} · ${Math.round(s.bpm || 0)} BPM · ${esc(s.keyscale || "–")}</span>
          <button type="button" class="sek mini danger" data-sp-del-song="${esc(p.id)}" data-song-id="${esc(s.id)}">✕</button>
        </div>`).join("")
      : `<div class="small" style="opacity:0.7">Noch keine Songs hochgeladen – lade unten 1–10 deiner Songs hoch!</div>`;

    return `
      <div class="acp-user-row" style="flex-direction:column;align-items:stretch;gap:8px;padding:14px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div>
            <strong>🎯 ${esc(p.name)}</strong>
            ${p.is_default ? `<span class="acp-badge sso">★ Standard aktiv</span>` : ""}
            ${p.assigned_username ? `<span class="acp-badge">👤 @${esc(p.assigned_username)}</span>` : `<span class="acp-badge">🌐 Global</span>`}
            <span class="small" style="opacity:0.75"> · ${p.song_count || 0} Songs ${p.bpm_range ? "· " + esc(p.bpm_range) : ""} ${p.dominant_keys ? "· " + esc(p.dominant_keys) : ""}</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
            ${!p.is_default ? `<button type="button" class="sek mini" data-sp-set-default="${esc(p.id)}">★ Als Standard</button>` : ""}
            <button type="button" class="sek mini" data-sp-retrain="${esc(p.id)}">🔄 Neu trainieren</button>
            <button type="button" class="sek mini danger" data-sp-del="${esc(p.id)}">🗑️ Löschen</button>
          </div>
        </div>
        ${p.description ? `<div class="small">${esc(p.description)}</div>` : ""}
        ${p.prompt_prefix ? `<div class="small" style="padding:8px 10px;border-radius:8px;background:rgba(14,165,233,0.09)"><b>Melodie- &amp; Stil-DNA:</b> ${esc(p.melody_profile || "")} · ${esc(p.beat_profile || "")}<br><span style="opacity:0.8">${esc(p.prompt_prefix)}</span></div>` : ""}
        ${allowAssign ? `
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <span class="small"><b>Benutzer zuweisen:</b></span>
            <select class="mini" style="width:auto" data-sp-assign="${esc(p.id)}">${userOptions}</select>
          </div>` : ""}
        <div>${songsHtml}</div>
        <form data-sp-upload-form="${esc(p.id)}" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px">
          <input type="file" name="files" multiple accept="audio/*,.wav,.mp3,.flac,.m4a,.ogg" required style="flex:1;min-width:190px">
          <button type="submit" class="aktion mini">⬆ Songs reinladen &amp; automatisch trainieren</button>
        </form>
      </div>`;
  }

  async function loadStyleProfilesAll() {
    try {
      const data = await req("/api/style-profiles");
      styleProfilesCache = data.profiles || [];

      // Generator-Dropdown aktualisieren
      const genSel = $("#genStyleProfileSelect");
      if (genSel) {
        const curVal = genSel.value || "";
        genSel.innerHTML = `<option value="">Auto (Zugewiesenes Standard-Profil)</option>` +
          styleProfilesCache.map((p) =>
            `<option value="${esc(p.id)}">🎯 ${esc(p.name)} (${p.song_count || 0} Songs${p.is_default ? " · ★" : ""})</option>`
          ).join("");
        if (curVal && styleProfilesCache.some((p) => p.id === curVal)) genSel.value = curVal;
      }

      // Admin CP Liste
      const acpBox = $("#acpStyleProfilesList");
      if (acpBox) {
        acpBox.innerHTML = styleProfilesCache.length
          ? styleProfilesCache.map((p) => renderStyleProfileCard(p, true)).join("")
          : `<p class="small" style="opacity:0.75">Noch keine Stil-/Melodie-Profile angelegt. Klicke rechts auf „＋ Neues Stil-/Melodie-Profil“ und lade deine Songs hoch!</p>`;
      }

      // User CP Liste
      const ucpBox = $("#ucpStyleProfilesList");
      if (ucpBox) {
        ucpBox.innerHTML = styleProfilesCache.length
          ? styleProfilesCache.map((p) => renderStyleProfileCard(p, false)).join("")
          : `<p class="small" style="opacity:0.75">Noch keine Melodie-Profile vorhanden. Klicke rechts auf „＋ Neues Melodie-Profil“ und lade deine Songs hoch!</p>`;
      }
    } catch { /* ignore */ }
  }
  loadStyleProfilesAll();

  async function openCreateStyleProfilePopup(isAdminContext) {
    const dlg = $("#styleProfileCreateDlg");
    const form = $("#styleProfileCreateForm");
    const assignField = $("#styleProfileAssignUserField");
    const assignSel = $("#styleProfileAssignUserSelect");
    if (!dlg || !form) return;
    form.reset();
    if ($("#styleProfileCreateStatus")) $("#styleProfileCreateStatus").textContent = "";
    if (isAdminContext) {
      if (!acpUsersCache.length) {
        try { acpUsersCache = await req("/api/users"); } catch {}
      }
      if (assignField) assignField.hidden = false;
      if (assignSel) {
        assignSel.innerHTML = `<option value="">Mir selbst zuweisen</option>` +
          acpUsersCache.map((u) => `<option value="${esc(u.username)}">@${esc(u.username)}${u.display_name ? " (" + esc(u.display_name) + ")" : ""}</option>`).join("");
      }
    } else {
      if (assignField) assignField.hidden = true;
    }
    dlg.showModal();
  }

  $("#acpOpenCreateStyleProfileBtn")?.addEventListener("click", () => openCreateStyleProfilePopup(true));
  $("#ucpOpenCreateStyleProfileBtn")?.addEventListener("click", () => openCreateStyleProfilePopup(false));

  $("#styleProfileCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const formEl = e.currentTarget;
    const st = $("#styleProfileCreateStatus");
    const submitBtn = formEl.querySelector("button[type='submit']");
    if (submitBtn) submitBtn.disabled = true;
    if (st) st.textContent = "Erstelle Profil …";
    try {
      const created = await req("/api/style-profiles", {
        method: "POST",
        body: JSON.stringify({
          name: formEl.elements.name.value.trim(),
          description: formEl.elements.description.value.trim(),
          assigned_username: formEl.elements.assigned_username?.value || "",
          is_default: !!formEl.elements.is_default?.checked,
        }),
      });
      const files = formEl.elements.songs?.files;
      if (files && files.length > 0) {
        if (st) st.textContent = `Analysiere & trainiere ${files.length} Song(s) …`;
        const fd = new FormData();
        for (const f of files) fd.append("files", f);
        await req(`/api/style-profiles/${encodeURIComponent(created.id)}/upload-songs`, { method: "POST", body: fd });
      }
      $("#styleProfileCreateDlg")?.close();
      await loadStyleProfilesAll();
      if ($("#ucpStyleProfilesStatus")) $("#ucpStyleProfilesStatus").textContent = `✓ Profil „${created.name}“ erstellt & bereit!`;
      if ($("#acpStyleProfilesStatus")) $("#acpStyleProfilesStatus").textContent = `✓ Profil „${created.name}“ erstellt & zugewiesen!`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  // Delegierte Aktionen für Style-Profile (Upload, Assign, Set-Default, Retrain, Delete)
  for (const listId of ["#acpStyleProfilesList", "#ucpStyleProfilesList"]) {
    $(listId)?.addEventListener("submit", async (e) => {
      const formEl = e.target.closest?.("[data-sp-upload-form]");
      if (!formEl) return;
      e.preventDefault();
      const pid = formEl.dataset.spUploadForm;
      const st = listId.startsWith("#acp") ? $("#acpStyleProfilesStatus") : $("#ucpStyleProfilesStatus");
      if (st) st.textContent = "⏳ Analysiere Songs & trainiere Melodie-DNA …";
      try {
        await req(`/api/style-profiles/${encodeURIComponent(pid)}/upload-songs`, {
          method: "POST",
          body: new FormData(formEl),
        });
        if (st) st.textContent = "✓ Songs analysiert & Melodie-Profil automatisch trainiert!";
        await loadStyleProfilesAll();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    });

    $(listId)?.addEventListener("change", async (e) => {
      const sel = e.target.closest?.("[data-sp-assign]");
      if (!sel) return;
      const pid = sel.dataset.spAssign;
      const st = $("#acpStyleProfilesStatus");
      try {
        await req(`/api/style-profiles/${encodeURIComponent(pid)}`, {
          method: "PATCH",
          body: JSON.stringify({ assigned_username: sel.value }),
        });
        if (st) st.textContent = "✓ Benutzer-Zuweisung aktualisiert!";
        await loadStyleProfilesAll();
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    });

    $(listId)?.addEventListener("click", async (e) => {
      const defBtn = e.target.closest?.("[data-sp-set-default]");
      const retBtn = e.target.closest?.("[data-sp-retrain]");
      const delBtn = e.target.closest?.("[data-sp-del]");
      const delSongBtn = e.target.closest?.("[data-sp-del-song]");
      const st = listId.startsWith("#acp") ? $("#acpStyleProfilesStatus") : $("#ucpStyleProfilesStatus");
      try {
        if (defBtn) {
          await req(`/api/style-profiles/${encodeURIComponent(defBtn.dataset.spSetDefault)}`, {
            method: "PATCH",
            body: JSON.stringify({ is_default: true }),
          });
          if (st) st.textContent = "✓ Als Standard-Melodieprofil aktiviert!";
          await loadStyleProfilesAll();
        } else if (retBtn) {
          if (st) st.textContent = "🔄 Trainiere Melodie-Profil neu …";
          await req(`/api/style-profiles/${encodeURIComponent(retBtn.dataset.spRetrain)}/train`, { method: "POST" });
          if (st) st.textContent = "✓ Melodie-Profil neu trainiert!";
          await loadStyleProfilesAll();
        } else if (delBtn) {
          if (!confirm("Dieses Melodie-/Stil-Profil inkl. Trainings-Songs wirklich löschen?")) return;
          await req(`/api/style-profiles/${encodeURIComponent(delBtn.dataset.spDel)}`, { method: "DELETE" });
          await loadStyleProfilesAll();
        } else if (delSongBtn) {
          await req(`/api/style-profiles/${encodeURIComponent(delSongBtn.dataset.spDelSong)}/songs/${encodeURIComponent(delSongBtn.dataset.songId)}`, { method: "DELETE" });
          await loadStyleProfilesAll();
        }
      } catch (err) {
        if (st) st.textContent = `⚠ ${err.message}`;
      }
    });
  }

  // ---- User Control Panel (#profileView) Steuerung ----

  function selectUcpSection(secName, subTab = null) {
    document.querySelectorAll(".acp-side-btn[data-ucp-section]").forEach((b) => {
      b.classList.toggle("active", b.dataset.ucpSection === secName);
    });
    document.querySelectorAll(".ucp-section[data-ucp-panel]").forEach((p) => {
      p.hidden = p.dataset.ucpPanel !== secName;
    });
    if (subTab) {
      const sec = document.querySelector(`.ucp-section[data-ucp-panel="${secName}"]`);
      if (sec) {
        sec.querySelectorAll(".acp-tab[data-ucp-tab]").forEach((t) => t.classList.toggle("active", t.dataset.ucpTab === subTab));
        sec.querySelectorAll(".ucp-subpanel[data-ucp-sub]").forEach((sp) => { sp.hidden = sp.dataset.ucpSub !== subTab; });
      }
    }
    loadUcpData();
  }

  document.querySelectorAll(".acp-side-btn[data-ucp-section]").forEach((btn) => {
    btn.addEventListener("click", () => selectUcpSection(btn.dataset.ucpSection));
  });

  $("#profileView")?.addEventListener("click", (e) => {
    const tab = e.target.closest?.(".acp-tab[data-ucp-tab]");
    if (!tab) return;
    const sec = tab.closest(".ucp-section");
    if (!sec) return;
    const targetSub = tab.dataset.ucpTab;
    sec.querySelectorAll(".acp-tab[data-ucp-tab]").forEach((t) => t.classList.toggle("active", t === tab));
    sec.querySelectorAll(".ucp-subpanel[data-ucp-sub]").forEach((sp) => { sp.hidden = sp.dataset.ucpSub !== targetSub; });
  });

  async function loadUcpData() {
    // 1) Profil-Daten
    try {
      const prof = await req("/api/profile");
      const name = prof.display_name || prof.username;
      if ($("#ucpDisplayNameHeading")) $("#ucpDisplayNameHeading").textContent = prof.display_name ? `${name} (@${prof.username})` : `@${prof.username}`;
      if ($("#ucpBioPreview")) $("#ucpBioPreview").textContent = prof.bio || "Noch keine Beschreibung hinterlegt.";
      const av = $("#ucpAvatarImg");
      if (av) {
        av.hidden = !prof.has_avatar;
        if (prof.has_avatar) av.src = `/api/profile/avatar?v=${Date.now()}`;
      }
      const f = $("#ucpProfileForm");
      if (f) {
        f.elements.display_name.value = prof.display_name || "";
        f.elements.bio.value = prof.bio || "";
      }
    } catch {}

    // 2) Stil- & Melodie-Profile
    await loadStyleProfilesAll();

    // 3) Schnell-Training + Bibliothek-Dropdown
    try {
      const [lib, data] = await Promise.all([req("/api/songs"), req("/api/profile/ai-training")]);
      const sel = $("#ucpTrainLibSongSelect");
      if (sel) {
        const done = (lib || []).filter((s) => s.status === "done" && s.file);
        sel.innerHTML = `<option value="">Song aus Bibliothek hinzufügen …</option>` +
          done.map((s) => `<option value="${esc(s.id)}">${esc(s.title || s.caption.slice(0, 50))}</option>`).join("");
      }
      const list = $("#ucpTrainSongsList");
      if (list) {
        list.innerHTML = (data.songs || []).length
          ? data.songs.map((s) => `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:4px 0;border-bottom:1px solid rgba(127,127,127,0.12)">
              <span>🎵 <strong>${esc(s.title)}</strong> · ${Math.round(s.bpm || 0)} BPM · ${esc(s.keyscale || "–")}</span>
              <button type="button" class="sek mini danger" data-ucp-train-del="${esc(s.id)}">✕</button>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine Schnell-Trainings-Songs hinzugefügt.</span>";
      }
      const box = $("#ucpTrainProfileBox");
      const p = data.profile;
      if (box) {
        if (p && p.song_count > 0) {
          box.hidden = false;
          box.innerHTML = `<strong>✓ Trainiertes Stilprofil (${p.song_count} Songs · ${esc(p.bpm_range)} · ${esc(p.dominant_keys)})</strong><br>${esc(p.melody_profile)} · ${esc(p.beat_profile)}<br><span style="opacity:0.8">${esc(p.prompt_prefix)}</span>`;
        } else {
          box.hidden = true;
        }
      }
    } catch {}

    // 4) Stimmprofile & Voice-Cloning Status
    try {
      const vdata = await req("/api/profile/voice");
      const vlist = $("#ucpVoiceProfilesList");
      const voices = vdata.voices || [];
      const cl = vdata.cloning || {};
      const badge = $("#ucpVoiceCloneStatusBadge");
      if (badge) {
        if (cl.tts_available && cl.svc_available) {
          badge.textContent = `✅ Voice-Cloning + Gesang bereit (${(cl.device || "cpu").toUpperCase()})`;
          badge.className = "acp-badge sso";
        } else if (cl.tts_available) {
          badge.textContent = `✅ Sprach-Kloning bereit (${(cl.device || "cpu").toUpperCase()})`;
          badge.className = "acp-badge sso";
        } else {
          badge.textContent = "⚠ Voice-Cloning-Modell nicht installiert";
          badge.className = "acp-badge";
        }
      }
      const activeVoice = voices.find((v) => v.is_active) || voices[0] || null;
      const testCard = $("#ucpVoiceTestCard");
      if (testCard && activeVoice) {
        testCard.hidden = false;
        testCard.dataset.voiceId = activeVoice.id;
        if ($("#ucpVoiceTestProfileLabel")) {
          const qTxt = activeVoice.quality_score ? ` · Qualität ${Math.round(activeVoice.quality_score)}% (${activeVoice.voiced_seconds || 0}s Sprache)` : "";
          $("#ucpVoiceTestProfileLabel").textContent = `Aktives Profil: ${activeVoice.name} (${activeVoice.voice_type}${qTxt})`;
        }
        if (activeVoice.has_test_audio && activeVoice.test_audio_url) {
          if ($("#ucpVoiceTestSpokenBox")) $("#ucpVoiceTestSpokenBox").hidden = false;
          if ($("#ucpVoiceTestSpokenText")) $("#ucpVoiceTestSpokenText").textContent = `„${activeVoice.test_text || ""}“`;
          const au = $("#ucpVoiceTestAudio");
          if (au && !au.dataset.loadedFor) {
            au.src = activeVoice.test_audio_url;
            au.dataset.loadedFor = activeVoice.id;
          }
        }
      } else if (testCard) {
        testCard.hidden = true;
      }

      if (vlist) {
        vlist.innerHTML = voices.length
          ? voices.map((v) => `
            <div class="acp-user-row">
              <div>
                <strong>${v.is_active ? "★ " : ""}${esc(v.name)}</strong><br>
                <span class="small" style="opacity:0.8">${esc(v.timbre_desc)}${v.quality_score ? ` · Qualität ${Math.round(v.quality_score)}%` : ""}</span>
              </div>
              <div style="display:flex;gap:4px;flex-wrap:wrap">
                <button type="button" class="sek mini" data-ucp-voice-test="${esc(v.id)}">🔊 Testen</button>
                ${v.is_active ? `<span class="acp-badge sso">Aktiv</span>` : `<button type="button" class="sek mini" data-ucp-voice-act="${esc(v.id)}">Aktivieren</button>`}
                <button type="button" class="sek mini danger" data-ucp-voice-del="${esc(v.id)}">🗑️</button>
              </div>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine Stimmprobe analysiert.</span>";
      }
    } catch {}

    // 5) Bild-KI Training
    try {
      const vt = await req("/api/profile/visual-training");
      const renderT = (items) => items.length
        ? items.map((it) => `
          <div style="position:relative;width:82px;text-align:center">
            <img src="${esc(it.thumb_url)}" alt="${esc(it.title)}" style="width:82px;height:82px;object-fit:cover;border-radius:8px;border:1px solid rgba(127,127,127,0.25)">
            <button type="button" data-ucp-vis-del="${esc(it.id)}" title="Löschen" style="position:absolute;top:2px;right:2px;border:0;border-radius:50%;width:20px;height:20px;background:rgba(0,0,0,0.68);color:#fff;cursor:pointer;font-size:11px;line-height:20px;padding:0">✕</button>
            <div style="font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(it.title)}</div>
          </div>`).join("")
        : "<span class='small' style='opacity:0.65'>Noch keine Bilder hochgeladen.</span>";
      if ($("#ucpVisualStyleRefsList")) $("#ucpVisualStyleRefsList").innerHTML = renderT(vt.style_refs || []);
      if ($("#ucpVisualPersonRefsList")) $("#ucpVisualPersonRefsList").innerHTML = renderT(vt.person_refs || []);
      const vp = vt.profile;
      if (vp) {
        if ($("#ucpVisualPersonDesc") && !$("#ucpVisualPersonDesc").value) $("#ucpVisualPersonDesc").value = vp.person_description || "";
        if ($("#ucpVisualUseAvatarCb")) $("#ucpVisualUseAvatarCb").checked = !!vp.use_profile_avatar;
        const vbox = $("#ucpVisualProfileBox");
        if (vbox) {
          vbox.hidden = false;
          vbox.innerHTML = `<strong>✓ Trainiertes Bild-KI Profil (${vp.style_count} Stilbilder · ${vp.person_count} Personen-Referenzen)</strong><br>${esc(vp.color_palette_desc)} · ${esc(vp.lighting_desc)}`;
        }
      }
    } catch {}

    // 6) SAL SSO & API-Keys
    try {
      const sst = await req("/api/sal-music/status");
      const stTxt = sst.linked
        ? `✓ Verbunden mit SAL Suite SSO (${sst.sso_name || "Konto #" + sst.agency_user_id})`
        : (sst.sso_enabled ? "Noch nicht mit SAL Suite SSO verknüpft." : "SAL Suite SSO ist im Admin CP noch nicht konfiguriert.");
      if ($("#ucpSsoStatus")) $("#ucpSsoStatus").textContent = stTxt;
      if ($("#ucpSalMusicStatus")) $("#ucpSalMusicStatus").textContent = stTxt + (sst.sal_music_configured ? " · SAL Music API aktiv" : " · SAL Music URL/API-Key noch im Admin CP eintragen");
      if ($("#ucpSsoLinkBtn")) $("#ucpSsoLinkBtn").hidden = !!sst.linked;
      if ($("#ucpSsoUnlinkBtn")) $("#ucpSsoUnlinkBtn").hidden = !sst.linked;
    } catch {}

    try {
      const kdata = await req("/api/v1/keys");
      const klist = $("#ucpApiKeysList");
      if (klist) {
        const keys = kdata.keys || [];
        klist.innerHTML = keys.length
          ? keys.map((k) => `
            <div class="acp-user-row">
              <div><strong>${esc(k.name)}</strong> · <code>${esc(k.key_prefix)}</code> <span class="small">(${esc(k.scopes)})</span></div>
              <button type="button" class="sek mini danger" data-ucp-apikey-del="${esc(k.id)}">🗑️ Widerrufen</button>
            </div>`).join("")
          : "<span style='opacity:0.7'>Noch keine API-Schlüssel angelegt.</span>";
      }
    } catch {}
  }

  $("#ucpProfileForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#ucpProfileStatus");
    if (st) st.textContent = "Speichere Profil …";
    try {
      const prof = await req("/api/profile", { method: "PUT", body: new FormData(f) });
      f.elements.avatar.value = "";
      f.elements.remove_avatar.checked = false;
      if (st) st.textContent = "✓ Profil gespeichert!";
      await loadUcpData();
      // Auch Header-Avatar aktualisieren
      const avMenu = $("#profileMenuAvatar");
      if (avMenu && prof.has_avatar) {
        avMenu.hidden = false;
        avMenu.src = `/api/profile/avatar?v=${Date.now()}`;
        if ($("#profileInitials")) $("#profileInitials").hidden = true;
      }
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  });

  $("#ucpSsoUnlinkBtn")?.addEventListener("click", async () => {
    if (!confirm("SAL Suite SSO wirklich trennen?")) return;
    await req("/api/sal-music/unlink", { method: "POST" });
    await loadUcpData();
  });

  $("#ucpTrainAddLibBtn")?.addEventListener("click", async () => {
    const sid = $("#ucpTrainLibSongSelect")?.value;
    if (!sid) return;
    const st = $("#ucpTrainStatus");
    if (st) st.textContent = "Analysiere Song …";
    try {
      await req("/api/profile/ai-training/add-library-song", { method: "POST", body: JSON.stringify({ song_id: sid }) });
      if (st) st.textContent = "✓ Song hinzugefügt!";
      await loadUcpData();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#ucpTrainUploadForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#ucpTrainStatus");
    if (st) st.textContent = "Lade & analysiere Song …";
    try {
      await req("/api/profile/ai-training/upload", { method: "POST", body: new FormData(f) });
      f.reset();
      if (st) st.textContent = "✓ Song analysiert!";
      await loadUcpData();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#ucpTrainRunBtn")?.addEventListener("click", async () => {
    const st = $("#ucpTrainStatus");
    if (st) st.textContent = "🚀 Trainiere Stilprofil …";
    try {
      await req("/api/profile/ai-training/train", { method: "POST" });
      if (st) st.textContent = "✓ Trainiert!";
      await loadUcpData();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#ucpTrainSongsList")?.addEventListener("click", async (e) => {
    const b = e.target.closest?.("[data-ucp-train-del]");
    if (!b) return;
    await req(`/api/profile/ai-training/songs/${encodeURIComponent(b.dataset.ucpTrainDel)}`, { method: "DELETE" });
    await loadUcpData();
  });

  $("#ucpVoiceUploadForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#ucpVoiceStatus");
    if (st) st.textContent = "🎤 Analysiere Stimmprobe …";
    try {
      const res = await req("/api/profile/voice/analyze", { method: "POST", body: new FormData(f) });
      f.reset();
      if (st) st.textContent = "✓ Stimme analysiert & aktiviert – starte Stimm-Test …";
      await loadUcpData();
      if (res?.id) await runVoiceTestSpeech(res.id, "");
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  let ucpVoiceRec = null;
  let ucpVoiceChunks = [];
  $("#ucpVoiceMicRecBtn")?.addEventListener("click", async () => {
    const btn = $("#ucpVoiceMicRecBtn");
    const st = $("#ucpVoiceStatus");
    if (ucpVoiceRec && ucpVoiceRec.state === "recording") {
      ucpVoiceRec.stop();
      btn.textContent = "🔴 Stimmprobe per Mikrofon aufnehmen";
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      ucpVoiceChunks = [];
      ucpVoiceRec = new MediaRecorder(stream);
      ucpVoiceRec.ondataavailable = (ev) => { if (ev.data.size > 0) ucpVoiceChunks.push(ev.data); };
      ucpVoiceRec.onstop = async () => {
        stream.getTracks().forEach((tr) => tr.stop());
        const blob = new Blob(ucpVoiceChunks, { type: ucpVoiceRec.mimeType || "audio/webm" });
        const fd = new FormData();
        fd.append("file", blob, "mic_voice.webm");
        fd.append("name", "Meine Mikrofon-Stimme");
        if (st) st.textContent = "🎤 Analysiere Aufnahme …";
        try {
          const res = await req("/api/profile/voice/analyze", { method: "POST", body: fd });
          if (st) st.textContent = "✓ Eigene Stimme analysiert & aktiviert – starte Stimm-Test …";
          await loadUcpData();
          if (res?.id) await runVoiceTestSpeech(res.id, "");
        } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
      };
      ucpVoiceRec.start();
      btn.textContent = "⏹ Aufnahme stoppen & analysieren";
      if (st) st.textContent = "🔴 Sprich oder singe 10–20 Sekunden deutlich ins Mikrofon …";
    } catch (err) { if (st) st.textContent = `⚠ Mikrofon nicht verfügbar: ${err.message}`; }
  });

  async function runVoiceTestSpeech(vid, customText = "") {
    const card = $("#ucpVoiceTestCard");
    const st = $("#ucpVoiceTestStatus");
    const box = $("#ucpVoiceTestSpokenBox");
    const txtEl = $("#ucpVoiceTestSpokenText");
    const audioEl = $("#ucpVoiceTestAudio");
    const btn1 = $("#ucpVoiceTestSpeakBtn");
    const btn2 = $("#ucpVoiceTestNewBtn");
    if (!vid) return;
    if (card) {
      card.hidden = false;
      card.dataset.voiceId = vid;
    }
    if (btn1) btn1.disabled = true;
    if (btn2) btn2.disabled = true;
    if (st) st.textContent = "🔊 Generiere neuen Test-Text mit deiner analysierten Stimme … (erster Durchlauf lädt ggf. das Modell)";
    try {
      const res = await req(`/api/profile/voice/${encodeURIComponent(vid)}/test-speech`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: customText || "", language: "de" }),
      });
      if (box) box.hidden = false;
      if (txtEl) txtEl.textContent = `„${res.text || ""}“`;
      if (audioEl && res.audio_url) {
        audioEl.src = res.audio_url;
        audioEl.dataset.loadedFor = vid;
        audioEl.play().catch(() => {});
      }
      if (st) st.textContent = `✅ Neuer Test-Text wurde mit deiner Stimme gesprochen (${res.engine || "Voice-Cloning"} · ${(res.device || "cpu").toUpperCase()})!`;
    } catch (err) {
      if (st) st.textContent = `⚠ Stimm-Test nicht möglich: ${err.message}`;
    } finally {
      if (btn1) btn1.disabled = false;
      if (btn2) btn2.disabled = false;
    }
  }

  $("#ucpVoiceTestSpeakBtn")?.addEventListener("click", () => {
    const vid = $("#ucpVoiceTestCard")?.dataset.voiceId;
    const custom = ($("#ucpVoiceTestCustomText")?.value || "").trim();
    if (vid) runVoiceTestSpeech(vid, custom);
  });

  $("#ucpVoiceTestNewBtn")?.addEventListener("click", () => {
    const vid = $("#ucpVoiceTestCard")?.dataset.voiceId;
    if ($("#ucpVoiceTestCustomText")) $("#ucpVoiceTestCustomText").value = "";
    if (vid) runVoiceTestSpeech(vid, "");
  });

  $("#ucpVoiceProfilesList")?.addEventListener("click", async (e) => {
    const tst = e.target.closest?.("[data-ucp-voice-test]");
    const act = e.target.closest?.("[data-ucp-voice-act]");
    const del = e.target.closest?.("[data-ucp-voice-del]");
    if (tst) {
      await runVoiceTestSpeech(tst.dataset.ucpVoiceTest, "");
    } else if (act) {
      await req(`/api/profile/voice/${encodeURIComponent(act.dataset.ucpVoiceAct)}/activate`, { method: "PUT" });
      await loadUcpData();
    } else if (del) {
      if (!confirm("Dieses Stimmprofil löschen?")) return;
      await req(`/api/profile/voice/${encodeURIComponent(del.dataset.ucpVoiceDel)}`, { method: "DELETE" });
      await loadUcpData();
    }
  });

  // ---- Geführter 5-Schritte Stimm-Trainings-Assistent (ab 1:15 Min) ----
  const VOICE_WIZ_STEPS = [
    {
      short: "1. Sprechstimme",
      badge: "Schritt 1 von 5 · Natürliche Sprechstimme & alle Vokale (~15 Sek.)",
      hint: "Lies ruhig, deutlich und in deiner ganz normalen Stimmlage vor:",
      text: "„Hallo, ich bin bereit für meine Musik. Heute strahlt ein klares, goldenes Licht über weite Straßen, während tiefe Bässe und helle Melodien ruhig durch den Raum schweben. Jeder einzelne Klang, jedes Wort und jede Gefühlslage macht meine Stimme unverwechselbar.“",
    },
    {
      short: "2. Vokale",
      badge: "Schritt 2 von 5 · Gehaltene Vokale für Klangfarbe & Formanten (~15 Sek.)",
      hint: "Singe jeden Vokal auf einem angenehmen, geraden Ton jeweils ca. 2–3 Sekunden lang:",
      text: "„Aaaaaaaaah …  Eeeeeeee…  Iiiiiiiiih …  Ooooooooh …  Uuuuuuuuh“",
    },
    {
      short: "3. Tonumfang",
      badge: "Schritt 3 von 5 · Stimmumfang von tief nach hoch (~15 Sek.)",
      hint: "So erkennt die KI dein genaues Stimmfach (tiefster bis höchster sauberer Ton):",
      text: "Singe langsam auf „La – La – La – La – La“ von deinem bequemsten tiefen Ton stufenweise hinauf zu deinem höchsten klaren Ton – und entspannt wieder nach unten.",
    },
    {
      short: "4. Strophe & Refrain",
      badge: "Schritt 4 von 5 · Dynamik & Emotion: Leise → Kraftvoll (~20 Sek.)",
      hint: "Erst sanft und gefühlvoll (Strophe), dann offen und kraftvoll wie im Refrain:",
      text: "Sanft: „Wenn die Nacht sich legt und die Lichter leis’ verglüh’n, hörst du mein Herz in jedem Takt.“\n\nKraftvoll: „Keine Grenzen mehr, wir öffnen jede Tür – diese Nacht gehört nur uns, laut und frei!“",
    },
    {
      short: "5. Artikulation",
      badge: "Schritt 5 von 5 · Konsonanten, Rhythmus & Deutlichkeit (~15 Sek.)",
      hint: "Sprich oder rappe klar und rhythmisch (für saubere S-, T-, K- und P-Laute in Songs):",
      text: "„Klare Kanten, starker Takt, Schritt für Schritt im Scheinwerferlicht – zwischen Schatten, Traum und Wahrheit bleibt mein Klang glasklar und echt.“",
    },
  ];

  let wizRec = null;
  let wizStream = null;
  let wizChunks = [];
  let wizStepIdx = 0;
  let wizTimerId = null;
  let wizVuRaf = null;
  let wizAudioCtx = null;
  let wizStartMs = 0;
  let wizCancelled = false;

  function renderVoiceWizStep() {
    const step = VOICE_WIZ_STEPS[wizStepIdx] || VOICE_WIZ_STEPS[0];
    const pills = $("#ucpVoiceWizSteps");
    if (pills) {
      pills.innerHTML = VOICE_WIZ_STEPS.map((s, idx) =>
        `<span class="voice-wiz-pill ${idx < wizStepIdx ? "done" : idx === wizStepIdx ? "active" : ""}">${idx < wizStepIdx ? "✓ " : ""}${esc(s.short)}</span>`
      ).join("");
    }
    if ($("#ucpVoiceWizStepBadge")) $("#ucpVoiceWizStepBadge").textContent = step.badge;
    if ($("#ucpVoiceWizHint")) $("#ucpVoiceWizHint").textContent = step.hint;
    if ($("#ucpVoiceWizText")) {
      $("#ucpVoiceWizText").innerHTML = esc(step.text).replace(/\n/g, "<br>");
    }
    if ($("#ucpVoiceWizPrevBtn")) $("#ucpVoiceWizPrevBtn").disabled = wizStepIdx === 0;
    const isLast = wizStepIdx === VOICE_WIZ_STEPS.length - 1;
    if ($("#ucpVoiceWizNextBtn")) $("#ucpVoiceWizNextBtn").hidden = isLast;
    if ($("#ucpVoiceWizFinishBtn")) $("#ucpVoiceWizFinishBtn").hidden = !isLast;
  }

  function cleanupVoiceWizMedia() {
    if (wizTimerId) { clearInterval(wizTimerId); wizTimerId = null; }
    if (wizVuRaf) { cancelAnimationFrame(wizVuRaf); wizVuRaf = null; }
    if (wizAudioCtx) { wizAudioCtx.close().catch(() => {}); wizAudioCtx = null; }
    if (wizStream) { wizStream.getTracks().forEach((tr) => tr.stop()); wizStream = null; }
    if ($("#ucpVoiceWizVu")) $("#ucpVoiceWizVu").style.width = "0%";
  }

  $("#ucpVoiceWizStartBtn")?.addEventListener("click", async () => {
    const st = $("#ucpVoiceWizStatus");
    const body = $("#ucpVoiceWizBody");
    const startBtn = $("#ucpVoiceWizStartBtn");
    if (wizRec && wizRec.state === "recording") return;
    try {
      wizStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: true, autoGainControl: true },
      });
      wizChunks = [];
      wizCancelled = false;
      wizStepIdx = 0;
      wizStartMs = Date.now();
      wizRec = new MediaRecorder(wizStream);
      wizRec.ondataavailable = (ev) => { if (ev.data.size > 0) wizChunks.push(ev.data); };
      wizRec.onstop = async () => {
        const elapsedSec = Math.round((Date.now() - wizStartMs) / 1000);
        const mime = wizRec?.mimeType || "audio/webm";
        cleanupVoiceWizMedia();
        wizRec = null;
        if (body) body.hidden = true;
        if (startBtn) startBtn.disabled = false;
        if (wizCancelled) {
          if (st) st.textContent = "Aufnahme abgebrochen.";
          return;
        }
        const blob = new Blob(wizChunks, { type: mime });
        const profName = ($("#ucpVoiceWizName")?.value || "").trim() || "Meine Studio-Stimme";
        const fd = new FormData();
        fd.append("file", blob, "guided_voice_training.webm");
        fd.append("name", profName);
        if (st) st.textContent = `🎤 Analysiere deine ${elapsedSec}s Stimmaufnahme (Stimmfach, Tonumfang, Formanten & Klangfarbe) …`;
        try {
          const res = await req("/api/profile/voice/analyze", { method: "POST", body: fd });
          if (st) {
            st.textContent = `✅ Stimmprofil „${res.name}“ gespeichert & aktiviert! (${res.voice_type}, ${Math.round(res.f0_min_hz)}–${Math.round(res.f0_max_hz)} Hz, ${res.voiced_seconds || Math.round(res.duration)}s Sprache, Qualität ${Math.round(res.quality_score || 0)}%) – starte jetzt Stimm-Test mit neuem Text …`;
          }
          await loadUcpData();
          await runVoiceTestSpeech(res.id, "");
        } catch (err) {
          if (st) st.textContent = `⚠ Analyse fehlgeschlagen: ${err.message}`;
        }
      };

      // Live VU-Meter
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        wizAudioCtx = new AC();
        const src = wizAudioCtx.createMediaStreamSource(wizStream);
        const analyser = wizAudioCtx.createAnalyser();
        analyser.fftSize = 256;
        src.connect(analyser);
        const buf = new Uint8Array(analyser.frequencyBinCount);
        const tickVu = () => {
          if (!wizAudioCtx) return;
          analyser.getByteTimeDomainData(buf);
          let peak = 0;
          for (let i = 0; i < buf.length; i++) {
            const v = Math.abs(buf[i] - 128) / 128;
            if (v > peak) peak = v;
          }
          const pct = Math.min(100, Math.round(peak * 220));
          const vuEl = $("#ucpVoiceWizVu");
          if (vuEl) vuEl.style.width = `${pct}%`;
          wizVuRaf = requestAnimationFrame(tickVu);
        };
        tickVu();
      } catch { /* ignore */ }

      wizRec.start(500);
      renderVoiceWizStep();
      if (body) body.hidden = false;
      if (startBtn) startBtn.disabled = true;
      if (st) st.textContent = "🔴 Aufnahme läuft! Lies/singe jeden Schritt entspannt ein und klicke dann auf „Nächster Schritt →“.";

      wizTimerId = setInterval(() => {
        const sec = Math.floor((Date.now() - wizStartMs) / 1000);
        const mm = String(Math.floor(sec / 60)).padStart(2, "0");
        const ss = String(sec % 60).padStart(2, "0");
        const tEl = $("#ucpVoiceWizTimer");
        if (tEl) {
          tEl.textContent = `${mm}:${ss}`;
          tEl.style.color = sec >= 60 ? "#16a34a" : "#0284c7";
        }
      }, 250);
    } catch (err) {
      cleanupVoiceWizMedia();
      if (st) st.textContent = `⚠ Mikrofon konnte nicht gestartet werden: ${err.message}`;
    }
  });

  $("#ucpVoiceWizPrevBtn")?.addEventListener("click", () => {
    if (wizStepIdx > 0) { wizStepIdx--; renderVoiceWizStep(); }
  });
  $("#ucpVoiceWizNextBtn")?.addEventListener("click", () => {
    if (wizStepIdx < VOICE_WIZ_STEPS.length - 1) { wizStepIdx++; renderVoiceWizStep(); }
  });
  $("#ucpVoiceWizFinishBtn")?.addEventListener("click", () => {
    if (wizRec && wizRec.state === "recording") wizRec.stop();
  });
  $("#ucpVoiceWizCancelBtn")?.addEventListener("click", () => {
    wizCancelled = true;
    if (wizRec && wizRec.state === "recording") {
      wizRec.stop();
    } else {
      cleanupVoiceWizMedia();
      if ($("#ucpVoiceWizBody")) $("#ucpVoiceWizBody").hidden = true;
      if ($("#ucpVoiceWizStartBtn")) $("#ucpVoiceWizStartBtn").disabled = false;
    }
  });

  for (const fid of ["#ucpVisualStyleUploadForm", "#ucpVisualPersonUploadForm"]) {
    $(fid)?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = e.currentTarget;
      const st = $("#ucpVisualTrainStatus");
      if (st) st.textContent = "Lade Bild …";
      try {
        await req("/api/profile/visual-training/upload", { method: "POST", body: new FormData(f) });
        f.reset();
        if (st) st.textContent = "✓ Bild gespeichert!";
        await loadUcpData();
      } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
    });
  }

  $("#profileView")?.addEventListener("click", async (e) => {
    const del = e.target.closest?.("[data-ucp-vis-del]");
    if (!del) return;
    await req(`/api/profile/visual-training/refs/${encodeURIComponent(del.dataset.ucpVisDel)}`, { method: "DELETE" });
    await loadUcpData();
  });

  $("#ucpVisualTrainRunBtn")?.addEventListener("click", async () => {
    const st = $("#ucpVisualTrainStatus");
    if (st) st.textContent = "🚀 Trainiere Bild-KI …";
    try {
      await req("/api/profile/visual-training/train", {
        method: "POST",
        body: JSON.stringify({
          person_description: ($("#ucpVisualPersonDesc")?.value || "").trim(),
          use_profile_avatar: $("#ucpVisualUseAvatarCb") ? $("#ucpVisualUseAvatarCb").checked : true,
          use_by_default: true,
        }),
      });
      if (st) st.textContent = "✓ Bild-KI Profil trainiert!";
      await loadUcpData();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#ucpRefreshSalAlbumsBtn")?.addEventListener("click", async () => {
    const prev = $("#ucpSalAlbumsPreview");
    if (!prev) return;
    prev.textContent = "Lade Künstler-Alben …";
    try {
      const data = await req("/api/sal-music/albums");
      const artists = data.artists || [];
      prev.innerHTML = artists.length
        ? artists.map((a) => `<div style="margin-bottom:6px"><strong>🎤 ${esc(a.name)}</strong>: ${(a.albums || []).map((alb) => `<span class="acp-badge" style="margin:2px">💿 ${esc(alb.title)} (${alb.track_count})</span>`).join("") || "<em>keine Alben</em>"}</div>`).join("")
        : "Keine Künstlerprofile gefunden.";
    } catch (err) { prev.textContent = `⚠ ${err.message}`; }
  });

  $("#ucpApiKeyCreateForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const box = $("#ucpApiKeyCreatedBox");
    try {
      const created = await req("/api/v1/keys", {
        method: "POST",
        body: JSON.stringify({ name: f.elements.name.value.trim(), scopes: f.elements.scopes.value }),
      });
      f.reset();
      if (box) {
        box.hidden = false;
        box.innerHTML = `<strong>✓ Neuer API-Key für „${esc(created.name)}“:</strong> <code>${esc(created.api_key)}</code>`;
      }
      await loadUcpData();
    } catch (err) {
      if (box) { box.hidden = false; box.textContent = `⚠ ${err.message}`; }
    }
  });

  $("#ucpApiKeysList")?.addEventListener("click", async (e) => {
    const del = e.target.closest?.("[data-ucp-apikey-del]");
    if (!del) return;
    if (!confirm("API-Key wirklich widerrufen?")) return;
    await req(`/api/v1/keys/${encodeURIComponent(del.dataset.ucpApikeyDel)}`, { method: "DELETE" });
    await loadUcpData();
  });

  window.openUserControlPanel = (section = "profile", subTab = null) => {
    window.switchSalAppView?.("profile");
    selectUcpSection(section, subTab);
  };

  window.onProfileViewShown = () => {
    const tEl = $("#globalTopbarTitle");
    if (tEl) tEl.textContent = "👤 Benutzer Control Panel & KI-Training";
    loadUcpData();
  };

  // Globale Topbar: Seitentitel beim Seitenwechsel aktualisieren
  const VIEW_TITLES = {
    chat: "💬 KI Chat",
    generator: "🎵 Music Generator & Bild-KI",
    studio: "🎛️ Audio Studio (DAW)",
    video: "🎬 Video Studio",
    mediathek: "📁 Mediathek",
    profile: "👤 Benutzer Control Panel & KI-Training",
    coding: "💻 Coding KI",
    admin: "🛡️ Admin Control Panel",
  };
  document.addEventListener("click", (e) => {
    const nav = e.target.closest?.(".sidebar-item[data-view]");
    if (!nav) return;
    const tEl = $("#globalTopbarTitle");
    if (tEl) tEl.textContent = VIEW_TITLES[nav.dataset.view] || "SAL AI Studio";
  });

  // ==================================================================== 8) SAL Suite Profil-/Kanal-Wechsler oben rechts
  window.salActiveProfile = { kind: "account", id: "", name: "" };

  function updateTopbarProfileHeader(data) {
    const ap = data.active_profile || { kind: "account", id: "", name: "" };
    window.salActiveProfile = ap;
    const nameEl = $("#profileMenuActiveName");
    const roleEl = $("#profileMenuActiveRole");
    const initEl = $("#profileInitials");
    const displayName = ap.kind !== "account" && ap.name ? ap.name : (data.sso_name || data.username || "Mein Konto");
    const kindLabels = {
      account: "Account-Profil",
      artist: "🎤 Artist-Profil (SAL Music)",
      channel: "🎬 Video-Channel (SAL Videos)",
      fanpage: "📣 Fanseite (SAL Social)",
      label: "🏷️ Label-Profil",
    };
    if (nameEl) nameEl.textContent = displayName;
    if (roleEl) roleEl.textContent = kindLabels[ap.kind] || "Account-Profil";
    const menuAv = $("#profileMenuAvatar");
    if (ap.avatar_url && menuAv) {
      menuAv.src = ap.avatar_url;
      menuAv.hidden = false;
      if (initEl) initEl.hidden = true;
    } else if (ap.kind === "account" && menuAv) {
      // Zurück zum lokalen Profilbild (falls vorhanden) oder Initialen
      menuAv.src = `/api/profile/avatar?v=${Date.now()}`;
      menuAv.onerror = () => { menuAv.hidden = true; if (initEl) initEl.hidden = false; };
      menuAv.onload = () => { menuAv.hidden = false; if (initEl) initEl.hidden = true; };
    } else if (initEl && displayName) {
      initEl.hidden = false;
      if (menuAv) menuAv.hidden = true;
      initEl.textContent = [...displayName].slice(0, 2).join("").toUpperCase();
    }
    // Cover-Dialog Künstlername automatisch vorausfüllen, wenn ein Artist aktiv ist
    const coverArtInput = document.querySelector("#coverForm input[name='artist_name']");
    if (coverArtInput && !coverArtInput.value && ap.kind === "artist" && ap.name) {
      coverArtInput.value = ap.name;
    }
  }

  async function tryFetchCrossOriginProfiles(urls) {
    const extra = { artists: [], labels: [], channels: [], fanpages: [], account_profile: null };
    const musicBase = (urls.music || "https://music.sal-sys.de").replace(/\/$/, "");
    const videoBase = (urls.video || "https://videos.sal-sys.de").replace(/\/$/, "");
    const socialBase = (urls.social || "https://sal-sys.de/SALSocial").replace(/\/$/, "");
    const fetches = [
      fetch(`${musicBase}/api/profile/artist-choices`, { credentials: "include", headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (d?.artists) extra.artists = d.artists;
          if (d?.labels) extra.labels = d.labels;
          if (d?.account_profile) extra.account_profile = d.account_profile;
        })
        .catch(() => {}),
      fetch(`${videoBase}/api/channels`, { credentials: "include", headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => { if (d?.channels) extra.channels = d.channels; })
        .catch(() => {}),
      fetch(`${socialBase}/api/profile/fanpage-choices`, { credentials: "include", headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => { if (d?.pages) extra.fanpages = d.pages; })
        .catch(() => {}),
    ];
    await Promise.allSettled(fetches);
    return extra;
  }

  function normProfileKey(s) {
    return String(s || "").trim().toLowerCase().replace(/^@+/, "").replace(/[^a-z0-9äöüß]+/g, "");
  }

  function buildGroupedProfiles(artists, labels, channels, fanpages) {
    const usedCh = new Set();
    const groups = [];
    for (const a of (artists || [])) {
      const ch = (channels || []).find((c) => !usedCh.has(c.id) && !c.is_profile_channel && (
        (a.video_channel_id && c.id === a.video_channel_id) ||
        (c.music_artist_id && c.music_artist_id === a.id) ||
        (normProfileKey(c.title || c.name) && normProfileKey(c.title || c.name) === normProfileKey(a.name))
      ));
      if (ch) usedCh.add(ch.id);
      groups.push({ artist: a, label: null, channel: ch || null, pages: [] });
    }
    for (const l of (labels || [])) {
      const ch = (channels || []).find((c) => !usedCh.has(c.id) && !c.is_profile_channel && (
        (l.video_channel_id && c.id === l.video_channel_id) ||
        (normProfileKey(c.title || c.name) && normProfileKey(c.title || c.name) === normProfileKey(l.name))
      ));
      if (ch) usedCh.add(ch.id);
      groups.push({ artist: null, label: l, channel: ch || null, pages: [] });
    }
    for (const c of (channels || [])) {
      if (!c.is_profile_channel && !usedCh.has(c.id)) {
        groups.push({ artist: null, label: null, channel: c, pages: [] });
      }
    }
    for (const p of (fanpages || [])) {
      const pk = normProfileKey(p.name || p.nickname);
      const g = groups.find((it) =>
        (p.music_artist_id && it.artist?.id === p.music_artist_id) ||
        (p.music_label_id && it.label?.id === p.music_label_id) ||
        (p.video_channel_id && it.channel?.id === p.video_channel_id) ||
        (pk && pk === normProfileKey(it.artist?.name || it.label?.name || it.channel?.title))
      );
      if (g) g.pages.push(p);
      else groups.push({ artist: null, label: null, channel: null, pages: [p] });
    }
    return groups;
  }

  async function loadSalProfileSwitcher() {
    const listEl = $("#salProfileSwitchList");
    const stEl = $("#salProfileSwitchStatus");
    if (!listEl) return;
    try {
      const data = await req("/api/sal-suite/profiles");
      updateTopbarProfileHeader(data);
      const urls = data.urls || {};
      const musicBase = (urls.music || "https://music.sal-sys.de").replace(/\/$/, "");
      const socialBase = (urls.social || "https://sal-sys.de/SALSocial").replace(/\/$/, "");
      const cross = await tryFetchCrossOriginProfiles(urls);

      // Server-seitige & Browser-Cookie-Profile zusammenführen (ohne Duplikate)
      const artists = (data.artists && data.artists.length) ? data.artists : (cross.artists || []);
      const labels = (data.labels && data.labels.length) ? data.labels : (cross.labels || []);
      const channels = [...(data.channels || []), ...(cross.channels || [])];
      const fanpages = [...(data.fanpages || []), ...(cross.fanpages || [])];
      const ap = data.active_profile || { kind: "account", id: "" };
      const profCh = channels.find((c) => c.is_profile_channel);
      const accName = profCh?.title || cross.account_profile?.username || data.sso_name || data.username || "Account";

      const rows = [];
      // 1) Account-Profil Zeile (wie in SAL Music / SAL Videos)
      rows.push(`
        <div style="display:flex;align-items:center;gap:8px;padding:7px 8px;border-radius:10px;background:rgba(14,165,233,0.1);border:1px solid #bae6fd;margin-bottom:4px">
          ${profCh?.avatar_url
            ? `<img src="${esc(profCh.avatar_url)}" alt="" style="width:30px;height:30px;border-radius:50%;object-fit:cover;flex:none">`
            : `<span style="width:30px;height:30px;border-radius:50%;background:#0284c7;color:#fff;display:grid;place-items:center;font-weight:800;font-size:12px;flex:none">${esc(accName.slice(0, 1).toUpperCase())}</span>`}
          <div style="flex:1;min-width:0;line-height:1.2">
            <strong style="display:block;font-size:12.5px;color:#0f172a">${esc(accName)}</strong>
            <small style="font-size:10.5px;color:#475569">Account-Profil</small>
          </div>
          <button type="button" class="${ap.kind === "account" ? "active" : ""}" style="width:auto!important;flex:none" data-sal-switch-kind="account" data-sal-switch-id="" data-sal-switch-name="">👤 Profil${ap.kind === "account" ? " ✓" : ""}</button>
        </div>
      `);

      // 2) Gruppierte Artist / Label / Channel / Fanpage Zeilen (wie Screenshot!)
      const groups = buildGroupedProfiles(artists, labels, channels, fanpages);
      for (const g of groups) {
        const title = g.label?.name || g.artist?.name || g.channel?.title || g.pages[0]?.name || "Profil";
        const imgUrl = g.artist?.avatar_url
          || ((g.label?.profile_image_filename || g.artist?.profile_image_filename)
            ? `${musicBase}/media/${encodeURIComponent(g.label?.profile_image_filename || g.artist.profile_image_filename)}`
            : (g.channel?.avatar_url || (g.pages[0]?.avatar ? `${socialBase}/static/uploads/${encodeURIComponent(g.pages[0].avatar)}` : "")));
        const btns = [];
        if (g.artist) {
          const on = ap.kind === "artist" && String(ap.id) === String(g.artist.id);
          btns.push(`<button type="button" class="${on ? "active" : ""}" style="width:auto!important" data-sal-switch-kind="artist" data-sal-switch-id="${esc(g.artist.id)}" data-sal-switch-name="${esc(g.artist.name)}">Artist${on ? " ✓" : ""}</button>`);
        }
        if (g.label) {
          const lid = g.label.id || g.label.label_id || "";
          const on = ap.kind === "label" && String(ap.id) === String(lid);
          btns.push(`<button type="button" class="${on ? "active" : ""}" style="width:auto!important" data-sal-switch-kind="label" data-sal-switch-id="${esc(lid)}" data-sal-switch-name="${esc(g.label.name)}">Label${on ? " ✓" : ""}</button>`);
        }
        if (g.channel) {
          const on = ap.kind === "channel" && String(ap.id) === String(g.channel.id);
          btns.push(`<button type="button" class="${on ? "active" : ""}" style="width:auto!important" data-sal-switch-kind="channel" data-sal-switch-id="${esc(g.channel.id)}" data-sal-switch-name="${esc(g.channel.title || g.channel.name)}">Channel${on ? " ✓" : ""}</button>`);
        }
        for (const fp of g.pages) {
          const on = ap.kind === "fanpage" && String(ap.id) === String(fp.id);
          btns.push(`<button type="button" class="${on ? "active" : ""}" style="width:auto!important" data-sal-switch-kind="fanpage" data-sal-switch-id="${esc(fp.id)}" data-sal-switch-name="${esc(fp.name || fp.nickname)}">Fanpage${on ? " ✓" : ""}</button>`);
        }
        rows.push(`
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 4px;border-bottom:1px solid #e2e8f0">
            ${imgUrl
              ? `<img src="${esc(imgUrl)}" alt="" style="width:30px;height:30px;border-radius:50%;object-fit:cover;flex:none">`
              : `<span style="width:30px;height:30px;border-radius:50%;background:#0ea5e9;color:#fff;display:grid;place-items:center;font-weight:800;font-size:12px;flex:none">${esc(title.slice(0, 1).toUpperCase())}</span>`}
            <strong style="font-size:12.5px;color:#0f172a;flex:1 1 90px;min-width:0">${esc(title)}</strong>
            <div style="display:flex;gap:4px;flex-wrap:wrap">${btns.join("")}</div>
          </div>
        `);
      }

      if (!data.linked) {
        rows.push(`<a href="/sso/start?link=1" class="aktion mini" style="text-align:center;text-decoration:none;margin-top:4px">🔗 Mit SAL SSO verknüpfen</a>`);
      }
      listEl.innerHTML = rows.join("");
      if (stEl) stEl.textContent = (data.warnings || []).join(" · ");
    } catch (err) {
      if (stEl) stEl.textContent = `⚠ ${err.message}`;
    }
  }

  $("#salProfileSwitchList")?.addEventListener("click", async (e) => {
    const btn = e.target.closest?.("[data-sal-switch-kind]");
    if (!btn) return;
    e.stopPropagation();
    const kind = btn.dataset.salSwitchKind;
    const profile_id = btn.dataset.salSwitchId || "";
    const name = btn.dataset.salSwitchName || "";
    const stEl = $("#salProfileSwitchStatus");
    if (stEl) stEl.textContent = "Wechsle Profil …";
    try {
      await req("/api/sal-suite/profiles/select", {
        method: "POST",
        body: JSON.stringify({ kind, profile_id, name }),
      });
      await loadSalProfileSwitcher();
      if (stEl) stEl.textContent = `✓ Gewechselt zu ${name || "Account-Profil"}`;
      window.dispatchEvent(new CustomEvent("sal:profile-changed", { detail: { kind, id: profile_id, name } }));
    } catch (err) {
      if (stEl) stEl.textContent = `⚠ ${err.message}`;
    }
  });

  $("#salProfileSwitchBox")?.addEventListener("toggle", (e) => {
    if (e.currentTarget.open) loadSalProfileSwitcher();
  });
  loadSalProfileSwitcher();

  // ==================================================================== 9) Sofort-Text-Layer-Generator im Cover-Dialog
  $("#coverRestyleTextBtn")?.addEventListener("click", async () => {
    const formEl = $("#coverForm");
    const st = $("#coverStatus");
    const prev = $("#coverPreview");
    const dl = $("#coverDownload");
    if (!formEl) return;
    // Song-ID aus dem aktuellen Cover-Preview-URL oder Formular-Action ableiten
    const match = (prev?.getAttribute("src") || "").match(/\/api\/songs\/([^/?]+)/);
    const sid = match ? match[1] : (window.currentCoverSongId || "");
    if (!sid) {
      if (st) st.textContent = "⚠ Bitte erstelle zuerst einmal ein Cover für diesen Song.";
      return;
    }
    const btn = $("#coverRestyleTextBtn");
    if (btn) btn.disabled = true;
    if (st) st.textContent = "🎨 Aktualisiere Text-Layer & Farben …";
    try {
      const fd = new FormData(formEl);
      const res = await req(`/api/songs/${encodeURIComponent(sid)}/cover/restyle`, { method: "POST", body: fd });
      if (prev && res.cover_url) {
        prev.src = res.cover_url;
        prev.hidden = false;
      }
      if (dl && res.cover_url) {
        dl.href = `${res.cover_url}&download=1`;
        dl.hidden = false;
      }
      if (st) st.textContent = "✓ Text-Layer & Farben sofort aktualisiert!";
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  // ==================================================================== 10) Automatisches Musikvideo aus Song Generator
  let currentAutoVideoSong = null;

  window.openSongAutoVideoPopup = (song) => {
    if (!song) return;
    currentAutoVideoSong = song;
    const dlg = $("#songAutoVideoDlg");
    const f = $("#songAutoVideoForm");
    if (!dlg || !f) return window.openInVideoStudioForSong?.(song);
    f.reset();
    f.elements.song_id.value = song.id;
    const sub = $("#songAutoVideoSub");
    if (sub) {
      sub.textContent = `Song: „${song.title || song.id}“ – Animiert dein Referenzbild (oder automatisch dein Profil-Foto) singend zum Song und passt den Hintergrund an.`;
    }
    const st = $("#songAutoVideoStatus");
    if (st) st.textContent = "";
    dlg.showModal();
  };

  $("#songAutoVideoStoryboardBtn")?.addEventListener("click", () => {
    const dlg = $("#songAutoVideoDlg");
    if (dlg?.open) dlg.close();
    if (currentAutoVideoSong) window.openInVideoStudioForSong?.(currentAutoVideoSong);
  });

  $("#songAutoVideoForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const sid = f.elements.song_id.value;
    const st = $("#songAutoVideoStatus");
    const btn = $("#songAutoVideoSubmitBtn");
    if (!sid) return;
    if (btn) btn.disabled = true;
    if (st) st.textContent = "🎬 Starte Musikvideo-Generierung …";
    try {
      const fd = new FormData(f);
      const res = await req(`/api/songs/${encodeURIComponent(sid)}/auto-musicvideo`, {
        method: "POST",
        body: fd,
      });
      if (st) st.textContent = `✓ ${res.message || "Musikvideo-Job in der Warteschlange gestartet!"}`;
      setTimeout(() => {
        const dlg = $("#songAutoVideoDlg");
        if (dlg?.open) dlg.close();
        window.switchSalAppView?.("video");
      }, 900);
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  });
})();
