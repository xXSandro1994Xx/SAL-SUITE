const trailerForm = $("#trailerForm");
const trailerStatus = $("#trailerStatus");
const trailerSource = $("#trailerMusicSource");
const studioImageForm = $("#studioImageForm");
const studioImageStatus = $("#studioImageStatus");
let renderingTrailer = false;
let renderingImage = false;

async function loadStudioFolders(kind) {
  const select = kind === "image" ? $("#imageFolder") : $("#trailerFolder");
  const current = select.value;
  try {
    const folders = await api(`/api/studio/folders?kind=${kind}`);
    select.replaceChildren(new Option("Ohne Ordner", ""), ...folders.map((folder) => new Option(folder.name, folder.id)));
    if (folders.some((folder) => folder.id === current)) select.value = current;
  } catch { /* Die Generierung bleibt auch ohne Ordnerdienst nutzbar. */ }
}

async function createStudioFolder(kind) {
  const name = prompt(`Name für den ${kind === "image" ? "Bild" : "Trailer"}-Ordner:`)?.trim();
  if (!name) return;
  try {
    const folder = await api(`/api/studio/folders?kind=${kind}`, { method: "POST", body: JSON.stringify({ name }) });
    await loadStudioFolders(kind);
    (kind === "image" ? $("#imageFolder") : $("#trailerFolder")).value = folder.id;
  } catch (error) {
    (kind === "image" ? studioImageStatus : trailerStatus).textContent = error.message;
  }
}

$("#newImageFolder").onclick = () => createStudioFolder("image");
$("#newTrailerFolder").onclick = () => createStudioFolder("trailer");

function wireTabs(tablist, onChange) {
  const tabs = [...tablist.querySelectorAll('[role="tab"]')];
  function select(tab) {
    for (const item of tabs) {
      const active = item === tab;
      item.setAttribute("aria-selected", String(active));
      item.tabIndex = active ? 0 : -1;
      document.getElementById(item.getAttribute("aria-controls")).hidden = !active;
    }
    onChange(tab.id);
  }

  for (const tab of tabs) tab.onclick = () => select(tab);
  tablist.addEventListener("keydown", (event) => {
    const position = tabs.indexOf(event.target);
    const last = tabs.length - 1;
    if (position < 0) return;
    const next = { ArrowLeft: (position + last) % tabs.length,
      ArrowRight: (position + 1) % tabs.length, Home: 0, End: last }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    tabs[next].focus();
    select(tabs[next]);
  });
  return select;
}

wireTabs($("#studioTabs"), (id) => {
  if (id === "remixTab") { loadRemixStudioSongs(); return; }
  if (id !== "musicTab") refreshStudio(id);
});

const mediaPanels = {
  image: { tab: $("#libraryImagesTab"), list: $("#imageLibraryList"), status: $("#imageLibraryStatus") },
  trailer: { tab: $("#libraryTrailersTab"), list: $("#trailerLibraryList"), status: $("#trailerLibraryStatus") },
};
const selectLibraryTab = wireTabs($("#libraryTabs"), (id) => {
  for (const [kind, { tab }] of Object.entries(mediaPanels)) {
    if (id === tab.id) loadMedia(kind);
  }
});

function mediaUrl(item, download = false) {
  return `/api/studio/media/${encodeURIComponent(item.id)}${download ? "?download=1" : ""}`;
}

function previewImage(item) {
  $("#mediaPreviewTitle").textContent = item.title;
  $("#mediaPreviewImage").src = mediaUrl(item);
  $("#mediaPreviewImage").alt = item.title;
  $("#mediaPreviewDownload").href = mediaUrl(item, true);
  $("#mediaPreviewDlg").showModal();
}

function mediaCard(item, panel) {
  const card = document.createElement("article");
  card.className = "media-entry";
  if (item.kind === "image") {
    const open = document.createElement("button");
    open.type = "button";
    open.className = "media-open";
    open.setAttribute("aria-label", item.title + " ansehen");
    const image = document.createElement("img");
    image.src = mediaUrl(item);
    image.alt = "";
    image.loading = "lazy";
    open.append(image);
    open.onclick = () => previewImage(item);
    card.append(open);
  }
  const name = document.createElement("h3");
  name.textContent = item.title;
  card.append(name);
  if (item.kind === "trailer") {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.src = mediaUrl(item);
    card.append(audio);
  }
  const controls = document.createElement("div");
  controls.className = "media-actions";
  const reuse = document.createElement("button");
  reuse.type = "button";
  reuse.className = "sek mini";
  reuse.textContent = "Neu ins Formular";
  reuse.onclick = async () => {
    try {
      const details = await api(`${mediaUrl(item)}?details=1`);
      const values = details.input_data || {};
      if (item.kind === "image") {
        $("#imageTab").click();
        studioImageForm.elements.title.value = values.title || item.title.replace(/\s+V\d+$/i, "");
        studioImageForm.elements.description.value = values.description || "";
        if (values.provider) studioImageForm.elements.provider.value = values.provider;
      } else {
        $("#trailerTab").click();
        trailerForm.elements.title.value = values.title || item.title;
        trailerForm.elements.script.value = values.script || "";
        trailerForm.elements.volume.value = values.volume ?? 18;
        trailerForm.elements.voice_style.value = values.voice_style || "trailer";
        trailerForm.elements.target_seconds.value = values.target_seconds ?? 60;
        $("#trailerLength").value = `${trailerForm.elements.target_seconds.value} Sek.`;
      }
    } catch (error) { panel.status.textContent = error.message; }
  };
  const download = document.createElement("a");
  download.className = "download mini";
  download.href = mediaUrl(item, true);
  download.textContent = item.kind === "image" ? "PNG laden" : "WAV laden";
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "sek mini danger";
  remove.textContent = "Löschen";
  remove.onclick = async () => {
    if (!confirm(`„${item.title}“ aus der Mediathek löschen?`)) return;
    try {
      await api(mediaUrl(item), { method: "DELETE" });
      const result = item.kind === "image" ? $("#studioImageResult") : $("#trailerResult");
      const preview = item.kind === "image" ? $("#studioImagePreview") : $("#trailerAudio");
      if (preview.getAttribute("src") === mediaUrl(item)) {
        preview.removeAttribute("src");
        if (preview instanceof HTMLMediaElement) preview.load();
        result.hidden = true;
      }
      loadMedia(item.kind);
    } catch (error) {
      panel.status.textContent = error.message;
    }
  };
  controls.append(reuse, download, remove);
  card.append(controls);
  return card;
}

async function loadMedia(kind) {
  const panel = mediaPanels[kind];
  const current = Symbol();
  panel.request = current;
  if (!panel.list.childElementCount) panel.status.textContent = "Mediathek wird geladen …";
  try {
    const items = await api(`/api/studio/media?kind=${kind}`);
    if (panel.request !== current) return;
    panel.list.replaceChildren(...items.map(item => mediaCard(item, panel)));
    panel.status.textContent = items.length ? "" :
      kind === "image" ? "Noch keine Bilder gespeichert." : "Noch keine Trailer gespeichert.";
  } catch (error) {
    if (panel.request === current) panel.status.textContent = error.message;
  }
}

async function refreshStudio(tabId) {
  if (tabId === "newsTab") return;
  const status = tabId === "trailerTab" ? trailerStatus : studioImageStatus;
  try {
    const studioSettings = await api("/api/studio");
    if (tabId === "trailerTab") {
      loadStudioFolders("trailer");
      $("#trailerDraftFields").hidden = !studioSettings.draft_ready;
      $("#renderTrailer").disabled = renderingTrailer || !studioSettings.narration_ready;
      if (!studioSettings.narration_ready) {
        status.textContent = "Die lokale Stimme ist noch nicht eingerichtet. Auf dem Server: bash scripts/install-studio-models.sh --voice";
      } else if ($("#trailerResult").hidden) {
        status.textContent = "";
      }
      return;
    }

    loadStudioFolders("image");
    const list = studioImageForm.elements.provider;
    const previous = list.value;
    const options = imageProviders
      .filter(([key]) => studioSettings.image_providers[key])
      .map(([key, name]) => new Option(name, key));
    list.replaceChildren(...options);
    if (options.some(option => option.value === previous)) list.value = previous;
    updateStudioImageNotice();
    $("#renderStudioImage").disabled = renderingImage || !options.length;
    if (!options.length) status.textContent = "Für die Bildgenerierung ist noch kein Bilddienst eingerichtet.";
  } catch (error) {
    status.textContent = error.message;
  }
}

async function updateTrailerSource() {
  const fromLibrary = trailerSource.value === "library";
  const upload = trailerSource.value === "upload";
  const track = trailerForm.elements.song_id;
  const file = trailerForm.elements.music;
  $("#trailerTrackField").hidden = track.disabled = !fromLibrary;
  $("#trailerUploadField").hidden = file.disabled = !upload;
  $("#trailerVolumeField").hidden = !fromLibrary && !upload;
  track.required = fromLibrary;
  file.required = upload;
  if (!fromLibrary) return;

  const selected = track.value;
  track.replaceChildren(new Option("Songs werden geladen …", ""));
  try {
    const tracks = await api("/api/trailers/tracks");
    track.replaceChildren(
      new Option(tracks.length ? "Song auswählen" : "Keine fertigen eigenen Songs", ""),
      ...tracks.map(song => new Option(song.title, song.id)),
    );
    if (tracks.some(song => song.id === selected)) track.value = selected;
  } catch (error) {
    track.replaceChildren(new Option("Keine Songliste verfügbar", ""));
    trailerStatus.textContent = error.message;
  }
}
trailerSource.onchange = updateTrailerSource;
trailerForm.elements.volume.oninput = (event) => { $("#trailerVolume").value = `${event.target.value} %`; };
trailerForm.elements.target_seconds.oninput = (event) => { $("#trailerLength").value = `${event.target.value} Sek.`; };

$("#draftTrailer").onclick = async () => {
  const brief = trailerForm.elements.brief.value.trim();
  if (brief.length < 3) {
    trailerStatus.textContent = "Bitte beschreibe zuerst kurz, worum es im Trailer geht.";
    return;
  }
  const button = $("#draftTrailer");
  button.disabled = true;
  trailerStatus.textContent = "Sprechertext wird geschrieben …";
  try {
    const { text } = await api("/api/trailers/draft", { method: "POST", body: JSON.stringify({ brief, target_seconds: Number(trailerForm.elements.target_seconds.value) }) });
    trailerForm.elements.script.value = text;
    trailerStatus.textContent = "Entwurf ist im Feld Sprechertext. Du kannst ihn noch bearbeiten.";
  } catch (error) {
    trailerStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

function showStudioOutput(result, preview, download, item) {
  preview.src = mediaUrl(item);
  download.href = mediaUrl(item, true);
  result.hidden = false;
  selectLibraryTab(mediaPanels[item.kind].tab);
}

trailerForm.onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#renderTrailer");
  if (button.disabled) return;
  if (trailerForm.elements.music.files[0]?.size > 40 * 1024 * 1024 && trailerSource.value === "upload") {
    trailerStatus.textContent = "Die Audiodatei darf höchstens 40 MB groß sein.";
    return;
  }
  const body = new FormData(trailerForm);
  body.delete("brief");
  renderingTrailer = true;
  button.disabled = true;
  trailerStatus.textContent = "Ansage wird gesprochen und gemischt …";
  try {
    const item = await api("/api/trailers/render", { method: "POST", headers: { Accept: "application/json" }, body });
    showStudioOutput($("#trailerResult"), $("#trailerAudio"), $("#trailerDownload"), item);
    trailerStatus.textContent = "Ansage in der Mediathek gespeichert.";
  } catch (error) {
    trailerStatus.textContent = error.message;
  } finally {
    renderingTrailer = false;
    button.disabled = false;
  }
};

function updateStudioImageNotice() {
  $("#studioImageCloud").hidden = studioImageForm.elements.provider.value !== "openai";
}
studioImageForm.elements.provider.onchange = updateStudioImageNotice;
studioImageForm.onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#renderStudioImage");
  if (button.disabled) return;
  const files = [...studioImageForm.elements.images.files];
  if (!files.length || files.length > 3 || files.some(file => file.size > 10 * 1024 * 1024)) {
    studioImageStatus.textContent = "Wähle ein bis drei Referenzbilder mit jeweils höchstens 10 MB.";
    return;
  }

  renderingImage = true;
  button.disabled = true;
  studioImageStatus.textContent = "Bild wird erstellt …";
  try {
    const item = await api("/api/studio/images", {
      method: "POST", headers: { Accept: "application/json" }, body: new FormData(studioImageForm),
    });
    showStudioOutput($("#studioImageResult"), $("#studioImagePreview"), $("#studioImageDownload"), item);
    studioImageStatus.textContent = item.warning ? item.warning : "Bild in der Mediathek gespeichert.";
  } catch (error) {
    studioImageStatus.textContent = error.message;
  } finally {
    renderingImage = false;
    button.disabled = false;
  }
};

// ---------------------------------------------------------------- Remix-Studio-Tab
const remixStudioForm = $("#remixStudioForm");
const remixBeatSource = $("#remixBeatSource");
const remixStudioSong = $("#remixStudioSong");
const remixStudioStatus = $("#remixStudioStatus");

function syncRemixSource() {
  if (!remixBeatSource || !remixStudioForm) return;
  const upload = remixBeatSource.value === "upload";
  $("#remixLibraryField").hidden = upload;
  $("#remixUploadField").hidden = !upload;
  remixStudioSong.disabled = upload;
  remixStudioForm.elements.beat_file.disabled = !upload;
  remixStudioForm.elements.beat_file.required = upload;
}

async function loadRemixStudioSongs() {
  if (!remixStudioSong) return;
  syncRemixSource();
  const prev = remixStudioSong.value;
  try {
    const tracks = await api("/api/trailers/tracks");
    remixStudioSong.replaceChildren(
      new Option(tracks.length ? "Song auswählen …" : "Noch keine fertigen Songs – oder oben Beat hochladen", ""),
      ...tracks.map((s) => new Option(s.title, s.id)),
    );
    if (tracks.some((s) => s.id === prev)) remixStudioSong.value = prev;
  } catch (err) {
    remixStudioStatus.textContent = err.message;
  }
}

remixBeatSource?.addEventListener("change", syncRemixSource);

remixStudioForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const btn = $("#remixStudioSubmit");
  btn.disabled = true;
  remixStudioStatus.textContent = "Remix wird gestartet …";
  try {
    const isUpload = remixBeatSource.value === "upload";
    const body = new FormData(remixStudioForm);
    body.set("extract_beat", remixStudioForm.elements.extract_beat.checked ? "true" : "false");
    let created;
    if (isUpload) {
      if (!remixStudioForm.elements.beat_file.files[0]) {
        throw new Error("Bitte eine Beat-/Song-Datei auswählen.");
      }
      created = await api("/api/remix/upload", { method: "POST", body });
    } else {
      const sid = remixStudioSong.value;
      if (!sid) throw new Error("Bitte zuerst einen Song aus der Bibliothek wählen (oder auf „Beat hochladen“ umstellen).");
      created = await api(`/api/songs/${encodeURIComponent(sid)}/remix`, { method: "POST", body });
    }
    remixStudioStatus.textContent = `Remix „${created.title || created.id}“ in die Warteschlange eingereiht!`;
    announce(t("an_queued", 1));
    if (typeof refresh === "function") refresh();
  } catch (err) {
    remixStudioStatus.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});
