(() => {
  const menu = document.querySelector("#track-action-menu");
  if (!menu) return;
  const root = new URL(document.querySelector(".brand").href);
  const main = menu.querySelector("[data-menu-main]");
  const panel = menu.querySelector("[data-menu-playlist-panel]");
  const list = menu.querySelector("[data-menu-playlist-list]");
  const status = menu.querySelector("[data-menu-status]");
  const form = menu.querySelector("[data-menu-create-playlist]");
  let trigger = null;
  let trackId = "";
  let csrf = "";
  let generation = 0;
  let busy = false;

  function positionMenu() {
    if (!trigger || menu.hidden) return;
    const anchor = trigger.getBoundingClientRect();
    const rect = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(anchor.right - rect.width, innerWidth - rect.width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min((anchor.bottom + rect.height + 5 > innerHeight ? anchor.top - rect.height - 5 : anchor.bottom + 5), innerHeight - rect.height - 8))}px`;
  }
  function closeMenu(restoreFocus = false) {
    generation++;
    menu.hidden = true;
    if (trigger) {
      trigger.setAttribute("aria-expanded", "false");
      if (restoreFocus && trigger.isConnected) trigger.focus();
    }
    trigger = null;
  }
  function openMenu(button) {
    if (trigger === button && !menu.hidden) { closeMenu(); return; }
    closeMenu();
    trigger = button;
    trackId = button.dataset.trackMenu;
    menu.querySelector("[data-menu-detail]").href = `/tracks/${encodeURIComponent(trackId)}`;
    csrf = "";
    busy = false;
    menu.querySelectorAll("button, input").forEach((element) => { element.disabled = false; });
    form.reset();
    form.hidden = false;
    list.replaceChildren();
    status.textContent = "";
    main.hidden = false;
    panel.hidden = true;
    menu.querySelector("[data-menu-title]").textContent = button.dataset.trackTitle;
    const share = menu.querySelector("[data-menu-share]");
    share.dataset.shareUrl = new URL("tracks/" + trackId, root).href;
    share.dataset.shareTitle = button.dataset.trackTitle;
    menu.querySelector("[data-share-status]").textContent = "";
    menu.querySelectorAll("[data-queue-track]").forEach((item) => { item.dataset.queueTrack = trackId; });
    const current = button.hasAttribute("data-player-menu");
    const player = document.querySelector("#global-player");
    const stage = document.querySelector("#player-stage");
    for (const key of ["like", "offline", "comments", "collapse"]) menu.querySelector(`[data-menu-${key}]`).hidden = !current || (key === "collapse" && stage.hidden);
    const like = player.querySelector('[data-player-reaction="like"]');
    menu.querySelector('[data-menu-like] span').textContent = like.getAttribute('aria-pressed') === 'true' ? 'Aus Favoriten entfernen' : 'Zu Favoriten hinzufügen';
    menu.querySelector('[data-menu-like]').disabled = like.disabled;
    menu.querySelector('[data-menu-offline] span').textContent = player.querySelector('[data-player-offline]').getAttribute('aria-pressed') === 'true' ? 'Offline-Kopie entfernen' : 'Offline speichern';
    const release = menu.querySelector('[data-menu-release]');
    const artist = menu.querySelector('[data-menu-artist]');
    release.hidden = artist.hidden = true;
    const applyMetadata = (data) => {
      for (const [link, url] of [[release,data.release_url],[artist,data.artist_url]]) {
        if (url && new URL(url,root).origin === root.origin) { link.href = url; link.hidden = false; }
      }
      if (data.track_url) { menu.querySelector('[data-menu-detail]').href = data.track_url; share.dataset.shareUrl = new URL(data.track_url,root).href; }
      positionMenu();
    };
    if (current) applyMetadata({release_url:player.querySelector('#player-release a')?.href,artist_url:player.querySelector('#player-artist a')?.href,track_url:player.querySelector('#player-title-link')?.href});
    else { const request = generation; fetch(new URL(`tracks/${encodeURIComponent(trackId)}/metadata`,root),{credentials:'same-origin'}).then(responseData).then(data=>{if(request===generation) applyMetadata(data);}).catch(()=>{}); }
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    positionMenu();
    main.querySelector("button").focus();
  }
  async function responseData(response) {
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${response.status}`);
    return data;
  }
  async function showPlaylists() {
    main.hidden = true;
    panel.hidden = false;
    form.hidden = true;
    list.replaceChildren();
    status.textContent = "Playlisten werden geladen …";
    positionMenu();
    const request = generation;
    try {
      const data = await responseData(await fetch(new URL("api/playlists", root), { credentials: "same-origin" }));
      if (request !== generation) return;
      csrf = data.csrf_token;
      status.textContent = data.playlists.length ? "" : "Noch keine Playlisten vorhanden.";
      data.playlists.forEach((playlist) => {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.playlistId = playlist.id;
        button.textContent = playlist.name;
        list.append(button);
      });
      form.hidden = false;
    } catch (error) {
      if (request !== generation) return;
      status.textContent = error.message === "Bitte zuerst anmelden."
        ? "Bitte melde dich an, um Playlisten zu verwenden." : `Playlisten konnten nicht geladen werden: ${error.message}`;
      if (error.message === "Bitte zuerst anmelden.") {
        const link = document.createElement("a");
        link.href = new URL("login", root).href;
        link.textContent = "Anmelden";
        list.append(link);
      }
    }
    positionMenu();
  }
  async function submitPlaylist(path, values, creating) {
    if (busy) return;
    busy = true;
    const request = generation;
    menu.querySelectorAll("button, input").forEach((element) => { element.disabled = true; });
    status.textContent = "Wird gespeichert …";
    try {
      const body = new URLSearchParams({ ...values, track_id: trackId, csrf_token: csrf });
      const data = await responseData(await fetch(new URL(path, root), {
        method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, body,
      }));
      if (request !== generation) return;
      status.textContent = creating ? `Playlist „${data.name}“ erstellt und Titel hinzugefügt.`
        : data.added ? `Titel zu „${data.playlist}“ hinzugefügt.` : `Titel ist bereits in „${data.playlist}“.`;
      if (creating) { form.reset(); document.dispatchEvent(new Event("music:playlists-changed")); }
    } catch (error) {
      if (request !== generation) return;
      status.textContent = `Aktion fehlgeschlagen: ${error.message}`;
    } finally {
      if (request === generation) {
        busy = false;
        menu.querySelectorAll("button, input").forEach((element) => { element.disabled = false; });
        positionMenu();
      }
    }
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-track-menu]");
    if (button) { openMenu(button); return; }
    if (menu.hidden) return;
    if (!menu.contains(event.target)) { closeMenu(); return; }
    if (event.target.closest("[data-menu-close]")) closeMenu(true);
    else if (event.target.closest("[data-queue-track]")) closeMenu(true);
    else if (event.target.closest("[data-menu-play]")) { const b = document.createElement('button'); b.dataset.playTrack = trackId; b.hidden = true; document.body.append(b); closeMenu(true); b.click(); b.remove(); }
    else if (event.target.closest("[data-menu-like], [data-menu-offline], [data-menu-comments], [data-menu-collapse]")) {
      const target = event.target.closest('button');
      const selector = target.hasAttribute('data-menu-like') ? '[data-player-reaction="like"]' : target.hasAttribute('data-menu-offline') ? '[data-player-offline]' : target.hasAttribute('data-menu-comments') ? '[data-player-comments]' : '[data-player-close]';
      closeMenu(true); document.querySelector(selector)?.click();
    }
    else if (event.target.closest("[data-menu-playlists]")) showPlaylists();
    else if (event.target.closest("[data-menu-back]")) {
      generation++;
      panel.hidden = true;
      main.hidden = false;
      status.textContent = "";
      positionMenu();
      menu.querySelector("[data-menu-playlists]").focus();
    } else {
      const playlist = event.target.closest("[data-playlist-id]");
      if (playlist) submitPlaylist("playlists/add", { playlist_id: playlist.dataset.playlistId }, false);
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submitPlaylist("playlists", { name: form.elements.namedItem("name").value }, true);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !menu.hidden) { event.preventDefault(); closeMenu(true); }
  });
  window.addEventListener("music:before-navigate", () => closeMenu());
  window.addEventListener("resize", positionMenu);
  window.addEventListener("scroll", positionMenu, true);
})();
