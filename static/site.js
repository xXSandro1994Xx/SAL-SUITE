(() => {
  const $ = (selector) => document.querySelector(selector);

  function appendText(parent, text) {
    const fragments = text.split(/(\*\*[^*]+\*\*)/g);
    for (const fragment of fragments) {
      if (fragment.startsWith("**") && fragment.endsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = fragment.slice(2, -2);
        parent.append(strong);
      } else parent.append(document.createTextNode(fragment));
    }
  }

  function renderMarkdown(target, markdown) {
    target.replaceChildren();
    let list;
    for (const raw of markdown.replace(/\r/g, "").split("\n")) {
      const heading = raw.match(/^(#{1,3})\s+(.+)$/);
      const item = raw.match(/^\s*-\s+(?:\[([ xX])\]\s+)?(.+)$/);
      if (heading) {
        list = null;
        const node = document.createElement(`h${Math.min(heading[1].length + 1, 4)}`);
        appendText(node, heading[2]);
        target.append(node);
      } else if (item) {
        if (!list) { list = document.createElement("ul"); target.append(list); }
        const node = document.createElement("li");
        if (item[1] !== undefined) {
          const check = document.createElement("input");
          check.type = "checkbox"; check.disabled = true; check.checked = item[1].toLowerCase() === "x";
          node.append(check);
        }
        appendText(node, item[2]);
        list.append(node);
      } else if (raw.trim()) {
        list = null;
        const node = document.createElement("p");
        appendText(node, raw.trim());
        target.append(node);
      } else list = null;
    }
  }

  function progress(target, markdown, manual) {
    const checks = [...markdown.matchAll(/^\s*-\s+\[([ xX])\]/gm)];
    if (!checks.length) { target.hidden = true; return; }
    const complete = checks.filter((match) => match[1].toLowerCase() === "x").length;
    const percent = Number.isInteger(manual) ? manual : Math.round(complete / checks.length * 100);
    target.hidden = false;
    target.querySelector("span").style.width = `${percent}%`;
    target.querySelector("output").textContent = `${percent} % abgeschlossen (${complete}/${checks.length})`;
  }

  async function load(path) {
    const response = await fetch(path, { headers: { "X-Music-Request": "1" } });
    if (!response.ok) throw new Error("Inhalt konnte nicht geladen werden.");
    return response.json();
  }

  async function init() {
    try {
      const [change, roadmap, links, branding] = await Promise.all([
        load("/api/site/changelog"),
        load("/api/site/roadmap"),
        load("/api/site/footer"),
        load("/api/site/branding").catch(() => null),
      ]);
      if (branding?.app_name) {
        const isLogin = location.pathname.startsWith("/login");
        document.title = isLogin ? `Anmelden · ${branding.app_name}` : branding.app_name;
        document.querySelectorAll(".brand-title h1, .login-brand h1").forEach((el) => { el.textContent = branding.app_name; });
      }
      if (branding?.icon_url) {
        document.querySelectorAll('link[rel="icon"]').forEach((el) => { el.href = branding.icon_url; });
      }
      document.querySelectorAll("[data-changelog]").forEach((target) => renderMarkdown(target, change.markdown));
      document.querySelectorAll("[data-roadmap]").forEach((target) => renderMarkdown(target, roadmap.markdown));
      document.querySelectorAll("[data-roadmap-progress]").forEach((target) => progress(target, roadmap.markdown, roadmap.progress));
      const map = { fork: links.fork_url, source: links.source_url, coffee: links.coffee_url };
      for (const [name, url] of Object.entries(map)) {
        document.querySelectorAll(`[data-footer-link="${name}"]`).forEach((link) => {
          link.hidden = !url;
          if (url) link.href = url;
        });
      }
    } catch (error) {
      document.querySelectorAll("[data-site-error]").forEach((node) => { node.textContent = error.message; });
    }
  }

  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-site-dialog]");
    if (!opener) return;
    const dialog = $(`#${opener.dataset.siteDialog}`);
    if (dialog) dialog.showModal();
  });
  init();
})();
