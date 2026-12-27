const scope = new URL(self.registration.scope);
const prefix = scope.pathname.replace(/\/$/, '');
const version = 'sal-video-site-v1:' + prefix + ':';
const pages = version + 'pages';
const assets = version + 'assets';
const shell = new URL('offline-shell', scope);
const staticFiles = new Set([
  '/offline-cache.js', '/site-offline.js', '/watch.css', '/watch.js', '/search.js',
  '/short-interactions.js', '/mini-player.js', '/live-studio.js', '/watermark.css',
  '/watermark.js', '/ui.js', '/music-playlist.js', '/podcast-popup.js',
]);

function isPage(url) {
  const path = url.pathname.slice(prefix.length);
  if ([...url.searchParams.keys()].some(key => !['view', 'v', 'page_num', 'shuffle', 'loop'].includes(key))) return false;
  return /^\/(?:shorts\/?|explore\/channels\/?|@[\w.-]+\/?|watch\/[a-f0-9]{32}\/?|playlists\/public\/\d+\/?|playlist\/[a-f0-9]{1,16}\/?|roadmap\/?|changelog\/?|impressum\/?|datenschutz\/?|agb\/?)?$/.test(path);
}

async function save(cacheName, key, response, maxEntries) {
  const cache = await caches.open(cacheName);
  await cache.put(key, response);
  const keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - maxEntries)).filter(
    request => request.url !== shell.href,
  ).map(request => cache.delete(request)));
}

async function snapshot(url) {
  const response = await fetch(url, {credentials: 'omit', cache: 'no-store', redirect: 'error'});
  const type = response.headers.get('Content-Type') || '';
  if (response.ok && type.includes('text/html') && response.headers.get('X-SAL-Offline-Public') === '1') {
    await save(pages, url, response, 40);
  }
}

async function refreshAsset(url) {
  const response = await fetch(url, {credentials: 'omit', redirect: 'error'});
  const type = response.headers.get('Content-Type') || '';
  const length = Number(response.headers.get('Content-Length') || 0);
  if (response.ok && length <= 2 * 1024 * 1024 && /(?:javascript|text\/css|image\/)/i.test(type)) {
    await save(assets, url, response, 150);
  }
}

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    await snapshot(shell.href);
    if (!(await (await caches.open(pages)).match(shell.href))) throw new Error('Offline shell unavailable');
    await Promise.allSettled([
      ...['', 'shorts', 'explore/channels'].map(path => snapshot(new URL(path, scope).href)),
      ...[...staticFiles].map(path => refreshAsset(new URL(path.slice(1), scope).href)),
    ]);
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

async function offlineMedia(request, id) {
  const cache = await caches.open('sal-video-offline-v1');
  const saved = await cache.match(new URL('/__sal_offline_video__/' + id, scope.origin));
  if (!saved) return Response.error();
  const range = request.headers.get('Range');
  if (!range) return saved;
  const blob = await saved.blob();
  const match = /^bytes=(\d*)-(\d*)$/.exec(range);
  const start = match?.[1] ? Number(match[1]) : Math.max(0, blob.size - Number(match?.[2]));
  const end = match?.[1] && match[2] ? Math.min(blob.size - 1, Number(match[2])) : blob.size - 1;
  if (!match || !Number.isSafeInteger(start) || start > end) {
    return new Response(null, {status: 416, headers: {'Content-Range': 'bytes */' + blob.size}});
  }
  return new Response(blob.slice(start, end + 1), {status: 206, headers: {
    'Content-Type': saved.headers.get('Content-Type') || 'video/mp4',
    'Content-Range': `bytes ${start}-${end}/${blob.size}`,
    'Content-Length': String(end - start + 1),
    'Accept-Ranges': 'bytes',
  }});
}

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
  const path = url.pathname.slice(prefix.length);
  const media = /^\/media\/([a-f0-9]{32})$/.exec(path);
  if (media && !url.search) {
    event.respondWith(fetch(request).catch(() => offlineMedia(request, media[1])));
    return;
  }
  if (request.mode === 'navigate') {
    const cacheable = isPage(url);
    const network = fetch(request);
    if (cacheable) {
      event.waitUntil(network.then(response => {
        if (response.ok && !response.redirected) return snapshot(url.href);
      }).catch(() => {}));
    }
    event.respondWith((async () => {
      try {
        const response = await network;
        if (![502, 503, 504].includes(response.status)) return response;
      } catch (_) {}
      const cache = await caches.open(pages);
      const cached = cacheable ? await cache.match(url.href) : null;
      const fallback = cached || await cache.match(shell.href);
      if (fallback) {
        // Retain the requested URL so app links and Service Worker scope remain consistent.
        const html = await fallback.text();
        return new Response(html.replace(/<html(?=\s|>)/i, '<html data-sal-offline-snapshot="1"'), {
          headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'},
        });
      }
      return new Response('Offline. Öffne SAL Videos einmal mit Internetverbindung.', {status: 503});
    })());
    return;
  }
  const image = request.destination === 'image' && !url.search
    && /^\/api\/videos\/[a-f0-9]{32}\/thumbnail$/.test(path);
  if (!staticFiles.has(path) && !image) return;
  const network = fetch(request);
  event.waitUntil(network.then(response => {
    if (!response.ok) return;
    if (image) return refreshAsset(url.href);
    return save(assets, url.href, response.clone(), 150);
  }).catch(() => {}));
  event.respondWith((async () => {
    let response;
    try {
      response = await network;
      if (![502, 503, 504].includes(response.status)) return response;
    } catch (_) {}
    const cache = await caches.open(assets);
    return (await cache.match(url.href)) || (!image && await cache.match(url.origin + url.pathname))
      || response || Response.error();
  })());
});
