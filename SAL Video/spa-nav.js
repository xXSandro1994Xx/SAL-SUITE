/* SAL Videos — Leichtgewichtige SPA-Navigation (tauscht <main>, hält Chat-Dock & Calls aktiv) */
(() => {
  if (window.__salVideoSpaLoaded || !window.fetch || !window.DOMParser || !history.pushState) return;
  window.__salVideoSpaLoaded = true;

  let controller = null;
  let bar = null;

  function ensureBar() {
    if (bar) return bar;
    bar = document.createElement('div');
    bar.id = 'sal-spa-progress';
    bar.style.cssText = 'position:fixed;top:0;left:0;height:3px;width:0;z-index:99999;background:linear-gradient(90deg,#e11d48,#fb7185);transition:width .25s ease,opacity .2s ease;opacity:0;pointer-events:none;';
    document.body.appendChild(bar);
    return bar;
  }

  function startBar() {
    const b = ensureBar();
    b.style.opacity = '1';
    b.style.width = '35%';
    requestAnimationFrame(() => { if (b.style.opacity === '1') b.style.width = '78%'; });
  }

  function stopBar() {
    if (!bar) return;
    bar.style.width = '100%';
    setTimeout(() => {
      if (!bar) return;
      bar.style.opacity = '0';
      setTimeout(() => { if (bar) bar.style.width = '0'; }, 220);
    }, 120);
  }

  function isExcludedUrl(url) {
    if (url.origin !== location.origin) return true;
    const p = url.pathname;
    if (/^\/SAL(?:Music|MUSIC|Social|Chat|Mail|Calendar)(?:\/|$)/i.test(p)) return true;
    if (/\/(?:login|logout|register|sso|auth|api|internal|media|download|studio\/live|live|embed)(?:\/|$)/i.test(p)) return true;
    if (/\.(?:mp4|webm|mkv|mp3|wav|jpg|jpeg|png|webp|gif|pdf|zip|apk)$/i.test(p)) return true;
    return false;
  }

  async function runScripts(container) {
    const scripts = Array.from(container.querySelectorAll('script'));
    for (const old of scripts) {
      if (old.src && /(?:chatbar|spa-nav|site-offline|mini-player)\.js/i.test(old.src)) continue;
      const s = document.createElement('script');
      for (const attr of old.attributes) s.setAttribute(attr.name, attr.value);
      s.removeAttribute('defer');
      if (old.src) {
        await new Promise(resolve => {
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

  function updateSidebarActive(targetUrl) {
    const norm = p => p.replace(/\/+$/, '') || '/';
    const cur = norm(targetUrl.pathname);
    document.querySelectorAll('aside a[href]').forEach(a => {
      try {
        const u = new URL(a.href, location.origin);
        const active = norm(u.pathname) === cur && (!u.search || u.search === targetUrl.search);
        a.classList.toggle('selected', active);
      } catch (_) {}
    });
  }

  async function navigate(rawUrl, push = true) {
    const targetUrl = new URL(rawUrl, location.href);
    if (isExcludedUrl(targetUrl)) {
      location.assign(targetUrl.href);
      return;
    }
    if (controller) controller.abort();
    controller = new AbortController();
    startBar();
    try {
      const res = await fetch(targetUrl.href, {
        credentials: 'same-origin',
        headers: { 'X-SAL-SPA': '1' },
        signal: controller.signal,
      });
      const ct = (res.headers.get('content-type') || '').toLowerCase();
      if (!res.ok || !ct.includes('text/html')) {
        location.assign(targetUrl.href);
        return;
      }
      const finalUrl = new URL(res.url || targetUrl.href, location.origin);
      if (isExcludedUrl(finalUrl)) {
        location.assign(finalUrl.href);
        return;
      }
      const html = await res.text();
      const doc = new DOMParser().parseFromString(html, 'text/html');
      const nextMain = doc.querySelector('main');
      const curMain = document.querySelector('main');
      if (!nextMain || !curMain) {
        location.assign(finalUrl.href);
        return;
      }

      // Pause any currently playing <video>/<audio> inside old <main>
      curMain.querySelectorAll('video, audio').forEach(m => { try { m.pause(); } catch (_) {} });

      document.title = doc.title || document.title;
      const samePath = finalUrl.pathname === location.pathname;
      const savedScroll = (!push && history.state && typeof history.state.scrollY === 'number') ? history.state.scrollY : null;
      if (push) {
        try { history.replaceState({ ...(history.state || {}), spa: true, scrollY: window.scrollY }, '', location.href); } catch (_) {}
        history.pushState({ spa: true, scrollY: 0 }, '', finalUrl.href);
      }
      curMain.innerHTML = nextMain.innerHTML;
      updateSidebarActive(finalUrl);
      await runScripts(curMain);

      if (savedScroll !== null) {
        window.scrollTo(0, savedScroll);
      } else if (finalUrl.hash) {
        const target = document.getElementById(finalUrl.hash.slice(1));
        if (target) target.scrollIntoView();
      } else if (!samePath) {
        window.scrollTo(0, 0);
      }
      window.dispatchEvent(new CustomEvent('sal:spa-navigated', { detail: { url: finalUrl.href } }));
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      location.assign(targetUrl.href);
    } finally {
      stopBar();
    }
  }

  document.addEventListener('click', ev => {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (!a) return;
    if (a.target && a.target !== '_self') return;
    if (a.hasAttribute('download') || a.hasAttribute('data-no-spa') || a.hasAttribute('data-site-info')) return;
    const href = a.getAttribute('href') || '';
    if (!href || href.startsWith('#') || href.startsWith('javascript:') || href.startsWith('mailto:')) return;
    let url;
    try { url = new URL(a.href, location.href); } catch (_) { return; }
    if (isExcludedUrl(url)) return;
    if (url.pathname === location.pathname && url.search === location.search && url.hash) return;
    ev.preventDefault();
    navigate(url.href, true);
  });

  document.addEventListener('submit', ev => {
    const form = ev.target;
    if (!form || form.tagName !== 'FORM') return;
    if ((form.method || 'get').toLowerCase() !== 'get') return;
    if (form.target && form.target !== '_self') return;
    if (form.hasAttribute('data-no-spa')) return;
    let actionUrl;
    try { actionUrl = new URL(form.getAttribute('action') || location.href, location.href); } catch (_) { return; }
    if (isExcludedUrl(actionUrl)) return;
    const qs = new URLSearchParams(new FormData(form));
    actionUrl.search = qs.toString();
    ev.preventDefault();
    navigate(actionUrl.href, true);
  });

  window.addEventListener('popstate', () => {
    navigate(location.href, false);
  });
})();
