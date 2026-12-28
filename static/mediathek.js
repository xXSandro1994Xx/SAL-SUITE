/* SAL AI Mediathek – Ordner & Unterordner, Musik-Metadaten (Cover, Label, Album, Nummerierung, Titel, Artist),
   Ordner an SAL Agency / SAL Music senden & Tab für bereits veröffentlichte Songs über die API. */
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
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Fehler (HTTP ${res.status})`);
    return data;
  }

  let foldersCache = [];
  let itemsCache = [];
  let activeFolderId = "";
  let agencyArtistsCache = [];

  function fmtDur(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  function folderById(fid) {
    return foldersCache.find((f) => f.id === fid) || null;
  }

  function folderPathChain(fid) {
    const chain = [];
    let cur = folderById(fid);
    const seen = new Set();
    while (cur && !seen.has(cur.id)) {
      seen.add(cur.id);
      chain.unshift(cur);
      cur = cur.parent_id ? folderById(cur.parent_id) : null;
    }
    return chain;
  }

  function renderFolderTree() {
    const treeEl = $("#medFolderTree");
    if (!treeEl) return;

    const childrenOf = (pid) => foldersCache.filter((f) => (f.parent_id || "") === (pid || ""));
    const rows = [];

    rows.push(`
      <button type="button" class="med-tree-item ${activeFolderId === "" ? "active" : ""}" data-med-open-folder="">
        <span>📂 Alle Aufnahmen</span>
      </button>
    `);

    function walk(pid, depth) {
      for (const f of childrenOf(pid)) {
        const pad = 8 + depth * 14;
        rows.push(`
          <div style="display:flex;align-items:center;gap:2px">
            <button type="button" class="med-tree-item ${activeFolderId === f.id ? "active" : ""}" style="padding-left:${pad}px;flex:1;min-width:0" data-med-open-folder="${esc(f.id)}">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${depth > 0 ? "↳ 📁 " : "📁 "}${esc(f.name)}</span>
              <span class="small" style="opacity:0.7">${f.item_count || 0}</span>
            </button>
            <button type="button" class="sek mini" style="padding:2px 5px" title="Unterordner anlegen" data-med-add-sub="${esc(f.id)}">＋</button>
            <button type="button" class="sek mini danger" style="padding:2px 5px" title="Ordner löschen" data-med-del-folder="${esc(f.id)}">✕</button>
          </div>
        `);
        walk(f.id, depth + 1);
      }
    }
    walk("", 0);
    treeEl.innerHTML = rows.join("");
  }

  function renderBreadcrumbsAndSubfolders() {
    const bcEl = $("#medBreadcrumbs");
    const titleEl = $("#medCurrentFolderTitle");
    const subBar = $("#medSubfoldersBar");
    const sendBtn = $("#medSendFolderBtn");
    const chain = activeFolderId ? folderPathChain(activeFolderId) : [];

    if (bcEl) {
      const parts = [`<button type="button" class="sek mini" data-med-open-folder="">📁 Alle</button>`];
      for (const c of chain) {
        parts.push(`<span>/</span><button type="button" class="sek mini" data-med-open-folder="${esc(c.id)}">${esc(c.name)}</button>`);
      }
      bcEl.innerHTML = parts.join(" ");
    }
    if (titleEl) {
      titleEl.textContent = chain.length ? `📁 ${chain[chain.length - 1].name}` : "Mediathek · Alle Aufnahmen";
    }
    if (sendBtn) {
      sendBtn.hidden = !activeFolderId;
    }
    if (subBar) {
      const subs = foldersCache.filter((f) => (f.parent_id || "") === activeFolderId);
      subBar.innerHTML = subs.length
        ? subs.map((s) => `
          <button type="button" class="sek mini" data-med-open-folder="${esc(s.id)}">
            📁 ${esc(s.name)} <span style="opacity:0.7">(${s.item_count || 0})</span>
          </button>`).join("")
        : "";
    }
  }

  function renderItems() {
    const listEl = $("#medItemsList");
    if (!listEl) return;
    if (!itemsCache.length) {
      listEl.innerHTML = `<p class="small" style="opacity:0.75">In diesem Ordner sind noch keine Aufnahmen. Lade oben Dateien hoch oder übernimm Songs aus dem Generator/Studio!</p>`;
      return;
    }
    listEl.innerHTML = itemsCache.map((it) => `
      <div class="med-track-row">
        ${it.cover_url
          ? `<img class="med-track-cover" src="${esc(it.cover_url)}?v=${encodeURIComponent(it.updated_at || "")}" alt="">`
          : `<div class="med-track-cover">🎵</div>`}
        <div style="flex:1;min-width:210px">
          <div>
            ${it.track_number ? `<span class="acp-badge">#${it.track_number}</span> ` : ""}
            <strong>${esc(it.title)}</strong>
            ${it.artist ? `<span style="opacity:0.8"> · ${esc(it.artist)}</span>` : ""}
          </div>
          <div class="small" style="opacity:0.8;margin-top:2px">
            ${it.album ? `💿 ${esc(it.album)} · ` : ""}
            ${it.label ? `🏷️ ${esc(it.label)} · ` : ""}
            ${it.genre ? `${esc(it.genre)} · ` : ""}
            ${fmtDur(it.duration)}
          </div>
          <audio controls preload="none" src="${esc(it.audio_url)}" style="width:100%;max-width:360px;height:32px;margin-top:6px"></audio>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <button type="button" class="aktion mini" data-med-edit-meta="${esc(it.id)}">🏷️ Metadaten &amp; Cover</button>
          <a class="sek mini" href="${esc(it.download_url)}" style="text-decoration:none">⬇ Export</a>
          <button type="button" class="sek mini danger" data-med-del-item="${esc(it.id)}">🗑️</button>
        </div>
      </div>
    `).join("");
  }

  async function refreshMediathek() {
    const st = $("#medStatus");
    try {
      const [fData, iData] = await Promise.all([
        req("/api/mediathek/folders"),
        req(`/api/mediathek/items${activeFolderId ? "?folder_id=" + encodeURIComponent(activeFolderId) : ""}`),
      ]);
      foldersCache = fData.folders || [];
      itemsCache = iData.items || [];
      if (activeFolderId && !folderById(activeFolderId)) activeFolderId = "";
      renderFolderTree();
      renderBreadcrumbsAndSubfolders();
      renderItems();
      if (st) st.textContent = `${itemsCache.length} Aufnahme(n) in dieser Ansicht.`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    }
  }

  // ---- Tab-Wechsel (Lokal vs. Veröffentlichte Songs aus SAL Music API) ----

  function switchMedTab(tab) {
    const isPub = tab === "published";
    $("#medTabLocalBtn")?.classList.toggle("active", !isPub);
    $("#medTabPublishedBtn")?.classList.toggle("active", isPub);
    if ($("#medLocalPanel")) $("#medLocalPanel").hidden = isPub;
    if ($("#medPublishedPanel")) $("#medPublishedPanel").hidden = !isPub;
    if (isPub) loadPublishedSongs();
  }

  $("#medTabLocalBtn")?.addEventListener("click", () => switchMedTab("local"));
  $("#medTabPublishedBtn")?.addEventListener("click", () => switchMedTab("published"));

  let publishedDataCache = null;
  let pubFilterType = "all";
  let pubSearchQuery = "";
  let pubOpenAlbumKey = "";

  function renderPublishedReleases() {
    const listEl = $("#medPublishedList");
    const st = $("#medPublishedStatus");
    if (!listEl || !publishedDataCache) return;

    const base = (publishedDataCache.sal_music_url || "https://music.sal-sys.de").replace(/\/$/, "");
    const allArtists = publishedDataCache.artists || [];
    if (!allArtists.length) {
      listEl.innerHTML = `<p class="small" style="opacity:0.75">Keine veröffentlichten Künstler oder Songs für dieses SAL-SSO-Konto gefunden.</p>`;
      return;
    }

    // Strikte Filterung auf das oben rechts gewählte Artist-Profil (wie auf sal-sys.de/agency/artists/{id}/releases)
    const ap = window.salActiveProfile || {};
    let activeArtist = null;
    if (ap.kind === "artist" && ap.id) {
      activeArtist = allArtists.find((a) => String(a.id) === String(ap.id)) || null;
    }
    if (!activeArtist && ap.name) {
      activeArtist = allArtists.find((a) => String(a.name || "").toLowerCase() === String(ap.name).toLowerCase()) || null;
    }
    if (!activeArtist) activeArtist = allArtists[0];

    const tracks = activeArtist.tracks || [];
    const albumsRaw = activeArtist.albums || [];
    const releaseMap = new Map();

    // Alben aus albumsRaw initialisieren
    for (const alb of albumsRaw) {
      const key = `alb:${alb.id}`;
      releaseMap.set(key, {
        key,
        id: alb.id,
        title: alb.title || "Album",
        release_type: (alb.release_type || "album").toLowerCase(),
        release_date: alb.release_date || "",
        genre: alb.genre || "",
        cover_url: alb.cover_filename ? `${base}/media/${encodeURIComponent(alb.cover_filename)}` : "",
        tracks: [],
      });
    }

    // Tracks den jeweiligen Alben / Singles zuordnen
    for (const t of tracks) {
      const aid = t.album_id;
      const key = aid ? `alb:${aid}` : `single:${t.id}`;
      if (!releaseMap.has(key)) {
        releaseMap.set(key, {
          key,
          id: aid || t.id,
          title: t.album_title || t.title || "Single",
          release_type: (t.release_type || (aid ? "album" : "single")).toLowerCase(),
          release_date: t.release_date || "",
          genre: t.genre || "",
          cover_url: "",
          tracks: [],
        });
      }
      const rel = releaseMap.get(key);
      rel.tracks.push(t);
      if (!rel.cover_url && (t.cover || t.cover_url)) {
        rel.cover_url = t.cover_url
          ? (t.cover_url.startsWith("http") ? t.cover_url : `${base}${t.cover_url}`)
          : `${base}/tracks/${t.id}/cover`;
      }
    }

    const allReleases = [...releaseMap.values()];
    const countAll = allReleases.length;
    const countAlb = allReleases.filter((r) => r.release_type === "album").length;
    const countEp = allReleases.filter((r) => r.release_type === "ep").length;
    const countSin = allReleases.filter((r) => r.release_type === "single").length;

    const q = pubSearchQuery.trim().toLowerCase();
    const filtered = allReleases.filter((r) => {
      if (pubFilterType !== "all" && r.release_type !== pubFilterType) return false;
      if (!q) return true;
      if (r.title.toLowerCase().includes(q)) return true;
      return r.tracks.some((t) => String(t.title || "").toLowerCase().includes(q));
    });

    const openRel = pubOpenAlbumKey ? allReleases.find((r) => r.key === pubOpenAlbumKey) : null;

    let html = `
      <div style="margin-bottom:14px">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">
          <div>
            <strong style="font-size:15px">Veröffentlichungen · ${esc(activeArtist.name)}</strong>
            <div class="small" style="opacity:0.8">Verknüpftes Artist-Profil: ${esc(activeArtist.name)} · ${countAll} Alben/EPs · ${tracks.length} Tracks</div>
          </div>
          <a class="aktion mini" href="${esc(base)}" target="_blank" rel="noopener" style="text-decoration:none">🎵 Auf SAL Music öffnen</a>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
          <button type="button" class="acp-tab ${pubFilterType === "all" ? "active" : ""}" data-pub-filter="all">Alle (${countAll})</button>
          <button type="button" class="acp-tab ${pubFilterType === "album" ? "active" : ""}" data-pub-filter="album">Alben (${countAlb})</button>
          <button type="button" class="acp-tab ${pubFilterType === "ep" ? "active" : ""}" data-pub-filter="ep">EPs (${countEp})</button>
          <button type="button" class="acp-tab ${pubFilterType === "single" ? "active" : ""}" data-pub-filter="single">Singles (${countSin})</button>
        </div>
        <input type="search" id="medPubSearchInput" value="${esc(pubSearchQuery)}" placeholder="Album, EP, Single oder Track suchen …" style="max-width:340px">
      </div>
    `;

    if (openRel) {
      html += `
        <div style="margin-bottom:16px;padding:14px;border-radius:14px;border:1px solid #7dd3fc;background:#f0f9ff">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px">
            <strong>💿 ${esc(openRel.title)} (${openRel.tracks.length} Tracks)</strong>
            <button type="button" class="sek mini" data-pub-close-rel="1">✕ Schließen</button>
          </div>
          ${openRel.tracks.map((t, idx) => `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:8px;background:#ffffff;border:1px solid #e2e8f0;margin-bottom:6px;flex-wrap:wrap">
              <div>
                <span class="acp-badge">#${t.track_number || (idx + 1)}</span>
                <strong>${esc(t.title)}</strong>
                <span class="acp-badge sso">${esc(t.status || "Öffentlich")}</span>
              </div>
              <div style="display:flex;gap:6px;align-items:center">
                <a class="sek mini" href="${esc(base + (t.page_url || "/tracks/" + t.id))}" target="_blank" rel="noopener" style="text-decoration:none">▶ In SAL Music</a>
              </div>
            </div>
          `).join("")}
        </div>
      `;
    }

    html += filtered.length
      ? `<div class="med-release-grid">${filtered.map((r) => `
          <article class="med-release-card">
            <div class="med-release-cover-wrap">
              ${r.cover_url
                ? `<img src="${esc(r.cover_url)}" alt="${esc(r.title)}" loading="lazy" onerror="this.style.display='none'">`
                : `<div class="med-release-ph">💿</div>`}
              <span class="med-release-type-badge">${esc(r.release_type.toUpperCase())}</span>
            </div>
            <div class="med-release-body">
              <strong title="${esc(r.title)}">${esc(r.title)}</strong>
              <div class="small" style="opacity:0.75">${r.tracks.length} Tracks${r.release_date ? " · " + esc(r.release_date) : ""}</div>
              <div><span class="acp-badge sso">Öffentlich</span></div>
              <button type="button" class="aktion mini" style="width:100%;margin-top:6px" data-pub-open-rel="${esc(r.key)}">Tracks öffnen →</button>
            </div>
          </article>
        `).join("")}</div>`
      : `<p class="small" style="opacity:0.75">Keine passenden Releases für diesen Filter gefunden.</p>`;

    listEl.innerHTML = html;
    if (st) st.textContent = `✓ Live aus SAL Music (${base}) geladen · Profil: ${activeArtist.name}`;

    $("#medPubSearchInput")?.addEventListener("input", (e) => {
      pubSearchQuery = e.target.value || "";
      renderPublishedReleases();
      const inp = $("#medPubSearchInput");
      if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
    });
  }

  $("#medPublishedList")?.addEventListener("click", (e) => {
    const fBtn = e.target.closest?.("[data-pub-filter]");
    const oBtn = e.target.closest?.("[data-pub-open-rel]");
    const cBtn = e.target.closest?.("[data-pub-close-rel]");
    if (fBtn) {
      pubFilterType = fBtn.dataset.pubFilter || "all";
      renderPublishedReleases();
    } else if (oBtn) {
      pubOpenAlbumKey = oBtn.dataset.pubOpenRel || "";
      renderPublishedReleases();
    } else if (cBtn) {
      pubOpenAlbumKey = "";
      renderPublishedReleases();
    }
  });

  async function loadPublishedSongs() {
    const listEl = $("#medPublishedList");
    const st = $("#medPublishedStatus");
    if (!listEl) return;
    listEl.innerHTML = `<p class="small">Lade veröffentlichte Releases aus SAL Music …</p>`;
    try {
      publishedDataCache = await req("/api/mediathek/published");
      pubOpenAlbumKey = "";
      renderPublishedReleases();
    } catch (err) {
      listEl.innerHTML = `<p class="small" style="color:#be123c">⚠ ${esc(err.message)}</p>`;
      if (st) st.textContent = "";
    }
  }
  $("#medRefreshPublishedBtn")?.addEventListener("click", () => loadPublishedSongs());

  // ---- Ordner- & Datei-Aktionen ----

  function openFolderDialog(parentId) {
    const dlg = $("#medFolderDlg");
    const f = $("#medFolderForm");
    if (!dlg || !f) return;
    f.reset();
    f.elements.parent_id.value = parentId || "";
    $("#medFolderDlgTitle").textContent = parentId ? "📁 Neuen Unterordner anlegen" : "📁 Neuen Hauptordner anlegen";
    if ($("#medFolderStatus")) $("#medFolderStatus").textContent = "";
    dlg.showModal();
  }

  $("#medNewRootFolderBtn")?.addEventListener("click", () => openFolderDialog(""));
  $("#medNewSubfolderBtn")?.addEventListener("click", () => openFolderDialog(activeFolderId));

  $("#medFolderForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#medFolderStatus");
    try {
      const created = await req("/api/mediathek/folders", {
        method: "POST",
        body: JSON.stringify({ name: f.elements.name.value.trim(), parent_id: f.elements.parent_id.value || null }),
      });
      $("#medFolderDlg")?.close();
      activeFolderId = created.id;
      await refreshMediathek();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#mediathekView")?.addEventListener("click", async (e) => {
    const openBtn = e.target.closest?.("[data-med-open-folder]");
    const addSubBtn = e.target.closest?.("[data-med-add-sub]");
    const delFolderBtn = e.target.closest?.("[data-med-del-folder]");
    const editMetaBtn = e.target.closest?.("[data-med-edit-meta]");
    const delItemBtn = e.target.closest?.("[data-med-del-item]");

    if (openBtn) {
      activeFolderId = openBtn.dataset.medOpenFolder || "";
      switchMedTab("local");
      await refreshMediathek();
    } else if (addSubBtn) {
      openFolderDialog(addSubBtn.dataset.medAddSub || "");
    } else if (delFolderBtn) {
      if (!confirm("Ordner löschen? Enthaltene Aufnahmen und Unterordner bleiben erhalten und werden eine Ebene höher verschoben.")) return;
      await req(`/api/mediathek/folders/${encodeURIComponent(delFolderBtn.dataset.medDelFolder)}`, { method: "DELETE" });
      await refreshMediathek();
    } else if (editMetaBtn) {
      openMetadataDialog(editMetaBtn.dataset.medEditMeta);
    } else if (delItemBtn) {
      if (!confirm("Diese Aufnahme aus der Mediathek endgültig löschen?")) return;
      await req(`/api/mediathek/items/${encodeURIComponent(delItemBtn.dataset.medDelItem)}`, { method: "DELETE" });
      await refreshMediathek();
    }
  });

  // ---- Upload Dialog ----

  $("#medUploadBtn")?.addEventListener("click", () => {
    $("#medUploadForm")?.reset();
    if ($("#medUploadStatus")) $("#medUploadStatus").textContent = "";
    $("#medUploadDlg")?.showModal();
  });

  $("#medUploadForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#medUploadStatus");
    if (st) st.textContent = "⏳ Lade Aufnahmen hoch …";
    try {
      const fd = new FormData(f);
      fd.append("folder_id", activeFolderId || "");
      await req("/api/mediathek/upload", { method: "POST", body: fd });
      $("#medUploadDlg")?.close();
      await refreshMediathek();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  // ---- Import aus Generator / DAW Studio ----

  $("#medImportBtn")?.addEventListener("click", async () => {
    const dlg = $("#medImportDlg");
    const sel = $("#medImportSourceSelect");
    const st = $("#medImportStatus");
    if (!dlg || !sel) return;
    $("#medImportForm")?.reset();
    if (st) st.textContent = "Lade verfügbare Songs & Studio-Aufnahmen …";
    dlg.showModal();
    try {
      const [songs, recs] = await Promise.all([req("/api/songs"), req("/api/daw/recordings")]);
      const opts = [];
      for (const s of (songs || []).filter((x) => x.status === "done" && x.file)) {
        opts.push(`<option value="song:${esc(s.id)}">🎵 Song: ${esc(s.title || s.caption.slice(0, 50))}</option>`);
      }
      for (const r of (recs || [])) {
        opts.push(`<option value="rec:${esc(r.id)}">🎙️ Studio-Aufnahme: ${esc(r.name)}</option>`);
      }
      sel.innerHTML = opts.length ? opts.join("") : `<option value="">Keine Songs/Aufnahmen gefunden</option>`;
      if (st) st.textContent = "";
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#medImportForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const st = $("#medImportStatus");
    if (!f.elements.source_key.value) return;
    if (st) st.textContent = "Übernehme in Mediathek …";
    try {
      await req("/api/mediathek/import", {
        method: "POST",
        body: JSON.stringify({
          source_key: f.elements.source_key.value,
          folder_id: activeFolderId || "",
          title: f.elements.title.value.trim(),
          artist: f.elements.artist.value.trim(),
          album: f.elements.album.value.trim(),
          label: f.elements.label.value.trim(),
        }),
      });
      $("#medImportDlg")?.close();
      await refreshMediathek();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  // ---- Metadaten & Cover Editor Popup ----

  function openMetadataDialog(itemId) {
    const it = itemsCache.find((x) => x.id === itemId);
    const dlg = $("#medMetaDlg");
    const f = $("#medMetaForm");
    if (!it || !dlg || !f) return;
    f.reset();
    f.elements.item_id.value = it.id;
    f.elements.title.value = it.title || "";
    f.elements.artist.value = it.artist || "";
    f.elements.album.value = it.album || "";
    f.elements.label.value = it.label || "";
    f.elements.track_number.value = it.track_number ?? 1;
    f.elements.genre.value = it.genre || "";
    f.elements.release_date.value = it.release_date || "";
    f.elements.lyrics.value = it.lyrics || "";

    const covImg = $("#medMetaCoverPreview");
    if (covImg) {
      covImg.hidden = !it.cover_url;
      if (it.cover_url) covImg.src = `${it.cover_url}?v=${Date.now()}`;
    }

    const fsel = $("#medMetaFolderSelect");
    if (fsel) {
      fsel.innerHTML = `<option value="">(Kein Ordner / Hauptebene)</option>` +
        foldersCache.map((fld) => `<option value="${esc(fld.id)}" ${fld.id === it.folder_id ? "selected" : ""}>📁 ${esc(fld.name)}</option>`).join("");
    }
    if ($("#medMetaStatus")) $("#medMetaStatus").textContent = "";
    dlg.showModal();
  }

  $("#medMetaForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const iid = f.elements.item_id.value;
    const st = $("#medMetaStatus");
    if (st) st.textContent = "Speichere Metadaten …";
    try {
      await req(`/api/mediathek/items/${encodeURIComponent(iid)}`, {
        method: "PUT",
        body: new FormData(f),
      });
      $("#medMetaDlg")?.close();
      await refreshMediathek();
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  // ---- Ordner an SAL Agency / SAL Music senden ----

  function populateAgencyAlbums(artistId) {
    const albSel = $("#medSendAlbumSelect");
    if (!albSel) return;
    const art = agencyArtistsCache.find((a) => String(a.id) === String(artistId));
    const albs = art ? (art.albums || []) : [];
    albSel.innerHTML =
      `<option value="__new__">＋ Neues Album mit Ordnernamen erstellen</option>` +
      `<option value="">(Als einzelne Singles ohne Album hochladen)</option>` +
      albs.map((alb) => `<option value="${esc(alb.id)}">💿 ${esc(alb.title)} (${alb.track_count} Tracks)</option>`).join("");
  }

  $("#medSendArtistSelect")?.addEventListener("change", (e) => populateAgencyAlbums(e.target.value));
  $("#medSendAlbumSelect")?.addEventListener("change", (e) => {
    const fld = $("#medSendNewAlbumTitleField");
    if (fld) fld.hidden = e.target.value !== "__new__";
  });

  $("#medSendFolderBtn")?.addEventListener("click", async () => {
    if (!activeFolderId) return;
    const folder = folderById(activeFolderId);
    const dlg = $("#medSendAgencyDlg");
    const f = $("#medSendAgencyForm");
    const artSel = $("#medSendArtistSelect");
    const st = $("#medSendAgencyStatus");
    if (!dlg || !f || !artSel) return;
    f.reset();
    f.elements.folder_id.value = activeFolderId;
    f.elements.new_album_title.value = folder?.name || "";
    $("#medSendNewAlbumTitleField").hidden = false;
    $("#medSendAgencyInfo").textContent = `Ordner „${folder?.name || ""}“ (${itemsCache.length} Aufnahme(n)) wird inkl. Cover, Titel, Nummerierung & Metadaten übertragen.`;
    if (st) st.textContent = "Lade Künstler & Alben aus SAL Music / Agency …";
    dlg.showModal();
    try {
      const data = await req("/api/sal-music/albums");
      agencyArtistsCache = data.artists || [];
      if (!agencyArtistsCache.length) {
        if (st) st.textContent = "⚠ Keine Künstler gefunden. Bitte zuerst im Benutzer CP mit SAL Suite SSO verknüpfen.";
        return;
      }
      artSel.innerHTML = agencyArtistsCache.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("");
      const activeProf = window.salActiveProfile || {};
      const preferredArtist = (activeProf.kind === "artist" && agencyArtistsCache.find((a) => String(a.id) === String(activeProf.id)))
        ? activeProf.id
        : agencyArtistsCache[0].id;
      artSel.value = String(preferredArtist);
      populateAgencyAlbums(preferredArtist);
      if (st) st.textContent = "";
    } catch (err) { if (st) st.textContent = `⚠ ${err.message}`; }
  });

  $("#medSendAgencyForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const fid = f.elements.folder_id.value;
    const st = $("#medSendAgencyStatus");
    const btn = $("#medSendAgencySubmitBtn");
    if (!fid || !f.elements.artist_id.value) return;
    if (btn) btn.disabled = true;
    if (st) st.textContent = "⏳ Übertrage kompletten Ordner an SAL Agency / SAL Music …";
    try {
      const res = await req(`/api/mediathek/folders/${encodeURIComponent(fid)}/send-to-agency`, {
        method: "POST",
        body: JSON.stringify({
          artist_id: Number(f.elements.artist_id.value),
          album_id: f.elements.album_id.value,
          new_album_title: f.elements.new_album_title.value.trim(),
          release_type: f.elements.release_type.value,
          genre: f.elements.genre.value.trim(),
        }),
      });
      const errTxt = (res.errors || []).length ? ` · Hinweise: ${res.errors.join("; ")}` : "";
      if (st) st.textContent = `✓ ${res.uploaded_count} Track(s) erfolgreich an SAL Agency / SAL Music übertragen!${errTxt}`;
    } catch (err) {
      if (st) st.textContent = `⚠ ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  window.onMediathekViewShown = () => {
    const tEl = $("#globalTopbarTitle");
    if (tEl) tEl.textContent = "📁 Mediathek";
    refreshMediathek();
    // Veröffentlichte Songs im Hintergrund vorladen, damit der Musik-Bereich automatisch verknüpft ist
    if (!$("#medPublishedPanel")?.hidden) loadPublishedSongs();
  };

  // Bei Profilwechsel oben rechts Mediathek automatisch synchronisieren
  window.addEventListener("sal:profile-changed", () => {
    if (!$("#mediathekView")?.hidden && !$("#medPublishedPanel")?.hidden) {
      loadPublishedSongs();
    }
  });
})();
