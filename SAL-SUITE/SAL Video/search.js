(() => {
  const form = document.querySelector('.video-global-search');
  if (!form) return;
  const input = form.querySelector('input[name="q"]');
  const suggestions = document.querySelector('#video-search-suggestions');
  let timer;
  let request;
  let sequence = 0;

  function close() {
    suggestions.hidden = true;
    input.setAttribute('aria-expanded', 'false');
  }

  function invalidate() {
    clearTimeout(timer);
    sequence++;
    if (request) request.abort();
    close();
  }

  function imageFor(item, fallback) {
    const placeholder = document.createElement('span');
    placeholder.className = 'video-search-placeholder';
    placeholder.textContent = fallback;
    if (!item.image) return placeholder;
    const image = document.createElement('img');
    image.src = item.image;
    image.alt = '';
    image.addEventListener('error', () => image.replaceWith(placeholder), { once: true });
    return image;
  }

  function render(data) {
    suggestions.replaceChildren();
    const groups = [
      ['channel', '📺 Kanäle', data.channels || []],
      ['video', '🎬 Videos', data.videos || []],
    ];
    for (const [type, heading, items] of groups) {
      if (!items.length) continue;
      const label = document.createElement('div');
      label.style.cssText = 'padding:6px 12px 3px;font-size:11px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;color:#64748b';
      label.textContent = heading;
      suggestions.append(label);
      for (const item of items) {
        const link = document.createElement('a');
        link.href = item.url;
        if (type === 'channel') link.className = 'channel-suggestion';
        const text = document.createElement('span');
        const title = document.createElement('strong');
        title.textContent = item.title;
        const subtitle = document.createElement('small');
        subtitle.textContent = type === 'video' ? item.channel : '@' + item.name;
        text.append(title, subtitle);
        link.append(imageFor(item, type === 'video' ? '▶' : item.title.slice(0, 1).toUpperCase()), text);
        suggestions.append(link);
      }
    }
    if (!suggestions.childElementCount) {
      const message = document.createElement('p');
      message.className = 'video-search-message';
      message.textContent = 'Keine passenden Videos oder Kanäle gefunden.';
      suggestions.append(message);
    }
    suggestions.hidden = false;
    input.setAttribute('aria-expanded', 'true');
  }

  function search() {
    invalidate();
    const query = input.value.trim().slice(0, 100);
    if (!query) return;
    const current = sequence;
    timer = setTimeout(async () => {
      request = new AbortController();
      try {
        const url = new URL(form.action);
        url.pathname = url.pathname.replace(/\/search$/, '/api/search/suggestions');
        url.searchParams.set('q', query);
        const response = await fetch(url, { signal: request.signal });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const data = await response.json();
        if (current === sequence && document.activeElement === input) render(data);
      } catch (error) {
        if (error.name === 'AbortError' || current !== sequence) return;
        console.error('Suchvorschläge konnten nicht geladen werden:', error);
        suggestions.replaceChildren();
        const message = document.createElement('p');
        message.className = 'video-search-message';
        message.textContent = 'Suchvorschläge konnten nicht geladen werden. Die Suche mit Enter bleibt verfügbar.';
        suggestions.append(message);
        suggestions.hidden = false;
        input.setAttribute('aria-expanded', 'true');
      }
    }, 150);
  }

  // Live-Filter für alle weiteren Suchfelder im User-Bereich (z. B. Labels, Filme, Serien, Kanäle)
  document.addEventListener('input', (event) => {
    const el = event.target;
    if (!el || el === input || !el.matches('input[type="search"], form:not(.video-global-search):not([data-admin-filter]) input[name="q"]')) return;
    if (el.closest('form[data-admin-filter]') || el.dataset.adminSearch || el.dataset.clipSearch !== undefined || el.closest('#karaokeAdminApp')) return;
    const q = el.value.trim().toLocaleLowerCase();
    const scope = el.closest('main, section, .card') || document;
    const items = scope.querySelectorAll('article.card, .video-card, .channel-card, .label-artist-card, tbody tr');
    if (!items.length) return;
    items.forEach((node) => {
      if (node.contains(el)) return;
      node.hidden = Boolean(q) && !node.textContent.toLocaleLowerCase().includes(q);
    });
  });

  input.addEventListener('input', search);
  input.addEventListener('focus', () => { if (input.value.trim() && suggestions.hidden) search(); });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') invalidate();
    if (event.key === 'ArrowDown' && !suggestions.hidden) {
      const first = suggestions.querySelector('a');
      if (first) { event.preventDefault(); first.focus(); }
    }
  });
  suggestions.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') { input.focus(); invalidate(); }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      const links = [...suggestions.querySelectorAll('a')];
      const index = links.indexOf(document.activeElement);
      const next = index + (event.key === 'ArrowDown' ? 1 : -1);
      if (next >= 0 && next < links.length) { event.preventDefault(); links[next].focus(); }
      else if (event.key === 'ArrowUp' && index === 0) { event.preventDefault(); input.focus(); }
    }
  });
  form.addEventListener('focusout', (event) => { if (!form.contains(event.relatedTarget)) invalidate(); });
  document.addEventListener('click', (event) => { if (!form.contains(event.target)) invalidate(); });
  form.addEventListener('submit', invalidate);
})();
