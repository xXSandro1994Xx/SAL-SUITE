(() => {
  const root = new URL(document.querySelector(".brand").href);
  let videoRoot = new URL(document.currentScript.dataset.videoBase || "https://example.local/", location.origin);
  let timer;
  let controller;
  let generation = 0;
  let activeInput = null;
  let selected = -1;
  let results = { artists: [], tracks: [], channels: [] };
  let errors = [];
  let loading = false;

  function close() {
    clearTimeout(timer);
    if (controller) controller.abort();
    generation++;
    if (activeInput) {
      activeInput.setAttribute("aria-expanded", "false");
      activeInput.removeAttribute("aria-activedescendant");
      const box = activeInput.closest(".top-search")?.querySelector(".music-search-suggestions");
      if (box) box.hidden = true;
    }
    activeInput = null;
    selected = -1;
  }
  function render(input) {
    if (input !== activeInput || !input.isConnected) return;
    const box = input.closest(".top-search").querySelector(".music-search-suggestions");
    box.replaceChildren();
    const entries = [
      ...results.tracks.map((item) => ({ kind: "Titel", title: item.title, subtitle: item.artist,
        href: new URL(`tracks/${item.id}`, root), image: item.image ? new URL(`tracks/${item.id}/cover`, root) : null })),
      ...results.artists.map((item) => ({ kind: "Artist", title: item.name, subtitle: item.linked ? "SAL Music & SAL Videos" : "SAL Music Artist",
        href: new URL(item.handle ? `@${encodeURIComponent(item.handle)}` : `artists/${item.id}`, root), image: item.image ? new URL(`media/${encodeURIComponent(item.image)}`, root) : null })),
      ...results.channels.map((item) => ({ kind: "Video-Channel", title: item.title, subtitle: `@${item.name}`,
        href: new URL(`@${encodeURIComponent(item.name)}`, videoRoot), image: item.image ? new URL(`channels/${item.id}/avatar`, videoRoot) : null })),
    ];
    const options = document.createElement("div");
    options.setAttribute("role", "listbox");
    options.id = "music-search-options";
    entries.forEach((entry, index) => {
      const link = document.createElement("a");
      link.href = entry.href;
      link.id = `music-search-option-${index}`;
      link.className = "music-search-result";
      link.setAttribute("role", "option");
      link.setAttribute("aria-selected", String(index === selected));
      const image = document.createElement("span");
      image.className = "music-search-image";
      image.textContent = entry.kind === "Video-Channel" ? "▶" : "♫";
      if (entry.image) {
        const img = document.createElement("img");
        img.src = entry.image;
        img.alt = "";
        img.addEventListener("error", () => img.remove(), { once: true });
        image.append(img);
      }
      const description = document.createElement("span");
      const title = document.createElement("strong");
      const subtitle = document.createElement("small");
      title.textContent = entry.title;
      subtitle.textContent = `${entry.kind} · ${entry.subtitle}`;
      description.append(title, subtitle);
      link.append(image, description);
      options.append(link);
    });
    box.append(options);
    const message = document.createElement("p");
    message.className = "music-search-message";
    message.setAttribute("role", "status");
    message.textContent = errors.join(" ") || (loading ? "Suche läuft …" : entries.length ? "" : "Keine Ergebnisse gefunden.");
    if (message.textContent) box.append(message);
    box.hidden = false;
    input.setAttribute("aria-expanded", "true");
    if (selected >= 0 && selected < entries.length) {
      input.setAttribute("aria-activedescendant", `music-search-option-${selected}`);
    } else input.removeAttribute("aria-activedescendant");
  }
  async function search(input, query, request) {
    controller = new AbortController();
    loading = true;
    render(input);
    const get = async (path) => {
      const url = new URL(path, root);
      url.searchParams.set("q", query);
      const response = await fetch(url, { credentials: "same-origin", signal: controller.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    };
    const catalog = get("api/search/suggestions").then((data) => {
      if (request !== generation) return;
      results.artists = data.artists;
      results.tracks = data.tracks;
    }).catch((error) => {
      if (request === generation && error.name !== "AbortError") errors.push("Music-Suche derzeit nicht verfügbar.");
    }).finally(() => {
      if (request === generation) { loading = false; render(input); }
    });
    const channels = get("api/search/channel-suggestions").then((data) => {
      if (request === generation) {
        if (data.video_base) videoRoot = new URL(`${data.video_base}${String.fromCharCode(47)}`);
        results.channels = data.channels;
        render(input);
      }
    }).catch((error) => {
      if (request === generation && error.name !== "AbortError") { errors.push("Video-Channels derzeit nicht verfügbar."); render(input); }
    });
    await Promise.all([catalog, channels]);
  }
  document.addEventListener("input", (event) => {
    const input = event.target;
    if (!input.matches(".top-search input[name=q]")) return;
    close();
    const query = input.value.trim();
    if (!query) return;
    activeInput = input;
    results = { artists: [], tracks: [], channels: [] };
    errors = [];
    loading = true;
    render(input);
    const request = generation;
    timer = setTimeout(() => search(input, query, request), 250);
  });
  document.addEventListener("keydown", (event) => {
    if (!activeInput) return;
    if (event.key === "Escape" && event.target.closest(".top-search")) {
      event.preventDefault();
      activeInput.focus();
      close();
      return;
    }
    if (event.target !== activeInput) return;
    const box = activeInput.closest(".top-search").querySelector(".music-search-suggestions");
    const options = box.querySelectorAll("[role=option]");
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && options.length) {
      event.preventDefault();
      selected = event.key === "ArrowDown" ? (selected + 1) % options.length : (selected <= 0 ? options.length - 1 : selected - 1);
      render(activeInput);
      activeInput.closest(".top-search").querySelectorAll("[role=option]")[selected].scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter" && selected >= 0 && options[selected]) {
      event.preventDefault();
      options[selected].click();
      close();
    }
  });
  document.addEventListener("click", (event) => {
    if (activeInput && !event.target.closest(".top-search")) close();
  });
  document.addEventListener("focusin", (event) => {
    if (activeInput && !event.target.closest(".top-search")) close();
  });
  document.addEventListener("submit", (event) => {
    if (event.target.matches(".top-search")) close();
  });
  window.addEventListener("music:before-navigate", close);
})();
