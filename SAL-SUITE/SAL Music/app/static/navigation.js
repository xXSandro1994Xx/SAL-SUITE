(() => {
  const brand = document.querySelector(".brand");
  if (!brand || !window.fetch || !window.DOMParser) return;
  const slash = String.fromCharCode(47);
  const root = new URL(brand.href).pathname.replace(/\/?$/, slash);
  let generation = 0;
  let pendingGet = null;
  let submitting = false;
  let renderedPath = location.pathname + location.search;

  const inMusic = (url) => url.origin === location.origin &&
    (root === slash ? !/^\/SAL(?:Videos|Social|Mail|Calendar|Chat)(?:\/|$)/i.test(url.pathname) :
      url.pathname === root.slice(0, -1) || url.pathname.startsWith(root));

  const authRoute = (url) => /\/(?:login|logout|register|sso(?:\/.*)?)\/?$/.test(url.pathname);

  function showError(message, directUrl = null) {
    let status = document.getElementById("navigation-error");
    if (!status) {
      status = document.createElement("p");
      status.id = "navigation-error";
      status.className = "alert";
      status.setAttribute("role", "alert");
      document.querySelector("main").prepend(status);
    }
    status.replaceChildren(document.createTextNode(message));
    if (directUrl) {
      const link = document.createElement("a");
      link.href = directUrl;
      link.dataset.navigationDirect = "";
      link.textContent = "Seite direkt öffnen";
      status.append(" ", link);
    }
  }

  async function runScript(source) {
    const script = document.createElement("script");
    for (const attr of source.attributes) script.setAttribute(attr.name, attr.value);
    script.removeAttribute("defer");
    if (!source.src) {
      script.textContent = source.textContent;
      document.body.append(script);
      script.remove();
      return;
    }
    script.async = false;
    await new Promise((resolve, reject) => {
      script.onload = resolve;
      script.onerror = () => reject(new Error(`Skript konnte nicht geladen werden: ${source.src}`));
      document.body.append(script);
    });
    script.remove();
  }

  async function render(response, requested, historyMode, sequence) {
    const type = response.headers.get("content-type") || "";
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      if (type.includes("application/json")) {
        const data = await response.json();
        if (typeof data.detail === "string") detail = data.detail;
      }
      throw new Error(detail);
    }
    const finalUrl = new URL(response.url || requested.href, location.href);
    if (!inMusic(finalUrl) || !type.includes("text/html")) {
      location.assign(finalUrl.href);
      return;
    }
    const html = await response.text();
    if (sequence !== generation) return;
    const next = new DOMParser().parseFromString(html, "text/html");
    const main = next.querySelector("main");
    const header = next.querySelector(".topbar");
    if (!main || !header) throw new Error("Die angeforderte Seite ist unvollständig.");
    if (next.body.dataset.userId !== document.body.dataset.userId) {
      location.assign(finalUrl.href);
      return;
    }
    if (requested.hash && !finalUrl.hash && requested.pathname === finalUrl.pathname) finalUrl.hash = requested.hash;
    window.dispatchEvent(new Event("music:before-navigate"));
    main.inert = true;
    header.inert = true;
    document.querySelector("main").replaceWith(main);
    document.querySelector(".topbar").replaceWith(header);
    window.dispatchEvent(new Event("music:chat-context"));
    const oldList = document.querySelector('[data-sidebar-playlists]');
    const newList = next.querySelector('[data-sidebar-playlists]');
    if (oldList && newList) oldList.replaceChildren(...newList.childNodes);
    const sidebar = document.querySelector('#music-sidebar');
    sidebar?.querySelectorAll('[aria-current]').forEach(a => a.removeAttribute('aria-current'));
    if (/^\/(library|playlists|downloads)(\/|$)/.test(finalUrl.pathname)) sidebar?.querySelector('a[href="/library"]')?.setAttribute('aria-current', 'page');
    document.querySelector('#library-create-dialog')?.close();
    document.title = next.title;
    if (historyMode === "push") history.pushState(null, "", finalUrl.href);
    else if (historyMode === "replace") history.replaceState(null, "", finalUrl.href);
    renderedPath = finalUrl.pathname + finalUrl.search;
    const scripts = [...main.querySelectorAll("script"), ...next.querySelectorAll("#page-scripts script")];
    try {
      for (const script of scripts) {
        if (sequence !== generation) return;
        await runScript(script);
      }
    } finally {
      main.inert = false;
      header.inert = false;
    }
    window.dispatchEvent(new CustomEvent("sal:music-navigated", { detail: { url: finalUrl.href } }));
    if (finalUrl.hash) document.getElementById(decodeURIComponent(finalUrl.hash.slice(1)))?.scrollIntoView();
    else window.scrollTo(0, 0);
  }

  async function navigate(url, historyMode = "push", options = {}) {
    const target = new URL(url, location.href);
    if (!inMusic(target) || authRoute(target)) { location.assign(target.href); return; }
    const sequence = ++generation;
    if (pendingGet) pendingGet.abort();
    const controller = new AbortController();
    if (!options.method || options.method === "GET") pendingGet = controller;
    try {
      const response = await fetch(target.href, { credentials: "same-origin", ...options, signal: controller.signal });
      if (pendingGet === controller) pendingGet = null;
      await render(response, target, historyMode, sequence);
    } catch (error) {
      if (error.name === "AbortError") return;
      console.error("Navigation fehlgeschlagen:", error);
      const isGet = !options.method || options.method === "GET";
      const message = isGet
        ? `Die Seite konnte nicht geladen werden: ${error.message}`
        : `Die Aktion konnte nicht abgeschlossen werden: ${error.message}. Bitte vor einem erneuten Absenden das Ergebnis prüfen.`;
      showError(message, isGet && error instanceof TypeError ? target.href : null);
      if (historyMode === "pop") location.assign(target.href);
    }
  }
  window.salMusicNavigate = navigate;

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("a[href]");
    if (!link || link.hasAttribute("data-play-track") || link.hasAttribute("download") || link.hasAttribute("data-navigation-direct") || (link.target && link.target !== "_self")) return;
    const target = new URL(link.href, location.href);
    if (!inMusic(target) || authRoute(target)) return;
    if (submitting) { event.preventDefault(); showError("Bitte warte, bis die aktuelle Aktion abgeschlossen ist."); return; }
    if (target.pathname === location.pathname && target.search === location.search && target.hash) return;
    event.preventDefault();
    navigate(target.href);
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (event.defaultPrevented || !(form instanceof HTMLFormElement)) return;
    if (submitting) { event.preventDefault(); showError("Bitte warte, bis die aktuelle Aktion abgeschlossen ist."); return; }
    const submitter = event.submitter;
    const method = (submitter?.hasAttribute("formmethod") ? submitter.formMethod : form.getAttribute("method") || "get").toUpperCase();
    const action = submitter?.hasAttribute("formaction") ? submitter.getAttribute("formaction") : form.getAttribute("action");
    const target = new URL(action || location.href, location.href);
    const destination = submitter?.hasAttribute("formtarget") ? submitter.getAttribute("formtarget") : form.getAttribute("target");
    if (!inMusic(target) || authRoute(target) || (destination && destination !== "_self") || !["GET", "POST"].includes(method)) return;
    if (form.matches("[data-progress-upload], [data-video-upload]")) return;
    if (method === "POST" && /\/(?:login|logout|register)$/.test(target.pathname)) return;
    const data = new FormData(form, submitter || undefined);
    event.preventDefault();
    if (method === "GET") {
      target.search = new URLSearchParams(data).toString();
      navigate(target.href);
      return;
    }
    submitting = true;
    if (submitter) submitter.disabled = true;
    const encoding = (submitter?.hasAttribute("formenctype") ? submitter.formEnctype : form.getAttribute("enctype") || "").toLowerCase();
    const body = encoding === "multipart/form-data" ? data : new URLSearchParams(data);
    try { await navigate(target.href, "push", { method, body }); }
    finally { submitting = false; if (submitter) submitter.disabled = false; }
  });

  window.addEventListener("popstate", () => {
    if (renderedPath !== location.pathname + location.search) navigate(location.href, "pop");
  });
})();
