/* SAL Operation Suite — SPA Navigation & AJAX Form Submissions (hält Chat, Audio-Player & Topbar aktiv) */
(() => {
  if (window.__salSuiteSpaLoaded || !window.fetch || !window.DOMParser || !history.pushState) return;
  window.__salSuiteSpaLoaded = true;

  let navController = null;
  let progressBar = null;
  const prefetchCache = new Map(); // url -> { ts, html, finalUrl }
  const PREFETCH_TTL_MS = 8000;
  const PREFETCH_MAX = 16;

  function ensureBar() {
    if (progressBar) return progressBar;
    progressBar = document.createElement("div");
    progressBar.id = "sal-suite-spa-bar";
    progressBar.style.cssText =
      "position:fixed;top:0;left:0;height:3px;width:0;z-index:99999;" +
      "background:linear-gradient(90deg,#2563eb,#38bdf8);transition:width .22s ease,opacity .18s ease;" +
      "opacity:0;pointer-events:none;";
    document.body.appendChild(progressBar);
    return progressBar;
  }

  function startBar() {
    const b = ensureBar();
    b.style.opacity = "1";
    b.style.width = "30%";
    requestAnimationFrame(() => {
      if (b.style.opacity === "1") b.style.width = "76%";
    });
  }

  function stopBar() {
    if (!progressBar) return;
    progressBar.style.width = "100%";
    setTimeout(() => {
      if (!progressBar) return;
      progressBar.style.opacity = "0";
      setTimeout(() => {
        if (progressBar) progressBar.style.width = "0";
      }, 200);
    }, 100);
  }

  function showToast(message, isError = false) {
    if (!message) return;
    let box = document.getElementById("sal-admin-toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "sal-admin-toast";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      box.style.cssText =
        "position:fixed;right:20px;bottom:20px;z-index:99998;padding:10px 16px;border-radius:10px;" +
        "color:#fff;font-size:13px;font-weight:600;box-shadow:0 10px 26px rgba(15,23,42,.35);" +
        "transition:opacity .2s,transform .2s;";
      document.body.appendChild(box);
    }
    box.textContent = (isError ? "⚠️ " : "✅ ") + message;
    box.dataset.state = isError ? "error" : "ok";
    box.style.background = isError ? "#dc2626" : "#15803d";
    box.style.opacity = "1";
    box.style.transform = "translateY(0)";
    box.classList.add("visible");
    clearTimeout(box._spaTimer);
    box._spaTimer = setTimeout(() => {
      box.classList.remove("visible");
      box.style.opacity = "0";
    }, 3600);
  }

  function isExcludedUrl(url, isPost = false) {
    if (url.origin !== location.origin) return true;
    const p = url.pathname;
    if (/^\/SAL(?:Video|Videos|Music|MUSIC|Social|Chat|Mail|Calendar)(?:\/|$)/i.test(p)) return true;
    if (/^\/(?:login|logout|auth|api|internal|uploads|profile-images|chat_media|payroll|downloads)(?:\/|$)/i.test(p)) return true;
    if (/^\/profile\/contract(?:\/|$)/i.test(p)) return true;
    if (/^\/agency\/(?:video-login|music-login|social-login|chat-login)(?:\/|$)/i.test(p)) return true;
    if (/^\/sso(?:\/|$)/i.test(p)) {
      if (isPost && /^\/sso\/(?:profile|linked)\//i.test(p)) return false;
      return true;
    }
    if (/\.(?:pdf|zip|mp4|webm|mkv|mp3|wav|m4a|ogg|flac|jpg|jpeg|png|webp|gif|csv|xlsx|apk)$/i.test(p)) return true;
    return false;
  }

  function clearPrefetch() {
    prefetchCache.clear();
  }

  async function runScripts(container) {
    const scripts = Array.from(container.querySelectorAll("script"));
    for (const old of scripts) {
      if (old.src && /(?:suite-spa|admin-ajax|profile-switch|media-picker)\.js/i.test(old.src)) continue;
      const s = document.createElement("script");
      for (const attr of old.attributes) s.setAttribute(attr.name, attr.value);
      s.removeAttribute("defer");
      if (old.src) {
        await new Promise((resolve) => {
          s.onload = resolve;
          s.onerror = resolve;
          old.replaceWith(s);
        });
      } else {
        s.textContent = old.textContent;
        old.replaceWith(s);
      }
    }
  }

  async function applyHtml(htmlText, finalUrl, pushState, preserveScroll = false) {
    const doc = new DOMParser().parseFromString(htmlText, "text/html");
    const nextMain = doc.querySelector(".main-area");
    const curMain = document.querySelector(".main-area");
    if (!nextMain || !curMain) {
      location.assign(finalUrl.href);
      return false;
    }

    const nextLayout = doc.querySelector(".layout");
    const curLayout = document.querySelector(".layout");
    if (nextLayout && curLayout && curLayout.className !== nextLayout.className) {
      curLayout.className = nextLayout.className;
    }

    const nextNav = doc.querySelector(".topbar .nav");
    const curNav = document.querySelector(".topbar .nav");
    if (nextNav && curNav) {
      curNav.innerHTML = nextNav.innerHTML;
    }

    const nextLeft = doc.querySelector(".left-sidebar");
    const curLeft = document.querySelector(".left-sidebar");
    if (nextLeft && curLeft && curLeft.innerHTML !== nextLeft.innerHTML) {
      curLeft.innerHTML = nextLeft.innerHTML;
    }

    // Offenes Profil-Dropdown schließen
    document.querySelectorAll(".topbar details[open]").forEach((d) => {
      d.open = false;
    });

    document.title = doc.title || document.title;
    const prevScroll = window.scrollY;
    const savedScroll =
      !pushState && history.state && typeof history.state.scrollY === "number"
        ? history.state.scrollY
        : null;

    if (pushState) {
      try {
        history.replaceState({ ...(history.state || {}), spa: true, scrollY: prevScroll }, "", location.href);
      } catch (_) {}
      history.pushState({ spa: true, scrollY: 0 }, "", finalUrl.href);
    } else if (finalUrl.href !== location.href) {
      try {
        history.replaceState({ ...(history.state || {}), spa: true, scrollY: prevScroll }, "", finalUrl.href);
      } catch (_) {}
    }

    curMain.innerHTML = nextMain.innerHTML;
    await runScripts(curMain);

    if (typeof window.initializeTaskBox === "function") {
      try { window.initializeTaskBox(); } catch (_) {}
    }
    if (typeof window.snapshotSelectValues === "function") {
      try { window.snapshotSelectValues(curMain); } catch (_) {}
    }

    if (preserveScroll) {
      window.scrollTo(0, prevScroll);
    } else if (savedScroll !== null) {
      window.scrollTo(0, savedScroll);
    } else if (finalUrl.hash) {
      const el = document.getElementById(finalUrl.hash.slice(1));
      if (el) el.scrollIntoView();
    } else {
      window.scrollTo(0, 0);
    }

    const params = finalUrl.searchParams;
    const errMsg = params.get("err") || params.get("error");
    const okMsg = params.get("msg") || params.get("notice");
    if (errMsg) showToast(errMsg, true);
    else if (okMsg) showToast(okMsg, false);

    window.dispatchEvent(new CustomEvent("sal:spa-navigated", { detail: { url: finalUrl.href } }));
    return true;
  }

  async function navigate(rawUrl, push = true) {
    const targetUrl = new URL(rawUrl, location.href);
    if (isExcludedUrl(targetUrl, false)) {
      location.assign(targetUrl.href);
      return;
    }

    const cached = prefetchCache.get(targetUrl.href);
    if (cached && Date.now() - cached.ts < PREFETCH_TTL_MS) {
      prefetchCache.delete(targetUrl.href);
      await applyHtml(cached.html, new URL(cached.finalUrl, location.origin), push);
      return;
    }

    if (navController) navController.abort();
    navController = new AbortController();
    startBar();
    try {
      const res = await fetch(targetUrl.href, {
        credentials: "same-origin",
        headers: { "X-SAL-SPA": "1" },
        signal: navController.signal,
      });
      const ct = (res.headers.get("content-type") || "").toLowerCase();
      if (!res.ok || !ct.includes("text/html")) {
        location.assign(targetUrl.href);
        return;
      }
      const finalUrl = new URL(res.url || targetUrl.href, location.origin);
      if (isExcludedUrl(finalUrl, false)) {
        location.assign(finalUrl.href);
        return;
      }
      const htmlText = await res.text();
      await applyHtml(htmlText, finalUrl, push);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      location.assign(targetUrl.href);
    } finally {
      stopBar();
    }
  }

  // Hover-Prefetch für schnelle Menüwechsel
  document.addEventListener(
    "pointerenter",
    (ev) => {
      const a = ev.target && ev.target.closest
        ? ev.target.closest(".topbar .nav a[href], .admin-subnav a[href], .profile-nav a[href], .agency-section-menu a[href]")
        : null;
      if (!a || a.target || a.hasAttribute("data-no-spa") || a.hasAttribute("download")) return;
      let url;
      try { url = new URL(a.href, location.href); } catch (_) { return; }
      if (url.href === location.href || isExcludedUrl(url, false)) return;
      const existing = prefetchCache.get(url.href);
      if (existing && Date.now() - existing.ts < PREFETCH_TTL_MS) return;
      if (prefetchCache.size >= PREFETCH_MAX) {
        const firstKey = prefetchCache.keys().next().value;
        if (firstKey) prefetchCache.delete(firstKey);
      }
      fetch(url.href, { credentials: "same-origin", headers: { "X-SAL-SPA": "1" } })
        .then(async (res) => {
          const ct = (res.headers.get("content-type") || "").toLowerCase();
          if (!res.ok || !ct.includes("text/html")) return;
          const htmlText = await res.text();
          prefetchCache.set(url.href, { ts: Date.now(), html: htmlText, finalUrl: res.url || url.href });
        })
        .catch(() => {});
    },
    true
  );

  // Link-Klicks abfangen
  document.addEventListener("click", (ev) => {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!a) return;
    if (a.target && a.target !== "_self") return;
    if (a.hasAttribute("download") || a.hasAttribute("data-no-spa")) return;
    const href = a.getAttribute("href") || "";
    if (!href || href.startsWith("#") || href.startsWith("javascript:") || href.startsWith("mailto:")) return;
    let url;
    try { url = new URL(a.href, location.href); } catch (_) { return; }
    if (isExcludedUrl(url, false)) return;
    if (url.pathname === location.pathname && url.search === location.search && url.hash) return;
    ev.preventDefault();
    navigate(url.href, true);
  });

  // Formulare (GET & POST Bearbeitung) ohne Seiten-Reload absenden
  document.addEventListener("submit", async (ev) => {
    if (ev.defaultPrevented) return;
    const form = ev.target;
    if (!form || form.tagName !== "FORM") return;
    if (form.hasAttribute("data-no-spa") || form.hasAttribute("data-admin-ajax")) return;
    if (form.target && form.target !== "_self") return;
    if (!form.closest(".main-area")) return;

    const method = (form.getAttribute("method") || "get").toLowerCase();
    let actionUrl;
    try { actionUrl = new URL(form.getAttribute("action") || location.href, location.href); } catch (_) { return; }
    if (isExcludedUrl(actionUrl, method === "post")) return;

    ev.preventDefault();

    if (method === "get") {
      const fd = new FormData(form);
      if (ev.submitter && ev.submitter.name) fd.append(ev.submitter.name, ev.submitter.value || "");
      actionUrl.search = new URLSearchParams(fd).toString();
      navigate(actionUrl.href, true);
      return;
    }

    if (method !== "post") return;

    clearPrefetch();
    const fd = new FormData(form);
    if (ev.submitter && ev.submitter.name) {
      fd.append(ev.submitter.name, ev.submitter.value || "");
    }
    const submitBtn = ev.submitter && ev.submitter.tagName === "BUTTON" ? ev.submitter : form.querySelector('button[type="submit"], button:not([type])');
    if (submitBtn) submitBtn.disabled = true;
    startBar();
    try {
      const res = await fetch(actionUrl.href, {
        method: "POST",
        body: fd,
        credentials: "same-origin",
        headers: { "X-SAL-SPA": "1" },
      });
      const ct = (res.headers.get("content-type") || "").toLowerCase();
      if (ct.includes("application/json")) {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.detail || data.message || "Speichern fehlgeschlagen.", true);
        } else {
          showToast(data.message || "Gespeichert.", false);
          await navigate(location.href, false);
        }
        return;
      }
      if (!ct.includes("text/html")) {
        location.assign(res.url || location.href);
        return;
      }
      const finalUrl = new URL(res.url || location.href, location.origin);
      if (isExcludedUrl(finalUrl, false)) {
        location.assign(finalUrl.href);
        return;
      }
      const htmlText = await res.text();
      await applyHtml(htmlText, finalUrl, false, true);
    } catch (_) {
      form.submit();
    } finally {
      if (submitBtn) submitBtn.disabled = false;
      stopBar();
    }
  });

  window.addEventListener("popstate", () => {
    navigate(location.href, false);
  });

  window.salSuiteNavigate = navigate;
})();
