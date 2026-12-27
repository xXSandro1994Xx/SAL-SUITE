(() => {
    const player = document.querySelector('[data-site-player]');
    if (!player) return;
    const audio = player.querySelector('audio');
    const title = player.querySelector('[data-player-title]');
    const status = player.querySelector('[data-player-status]');
    const rootMatch = location.pathname.match(/^\/@[^/]+/);
    const root = rootMatch ? rootMatch[0] : '';
    let playlist = [];
    let index = -1;
    let repeat = 'off';
    const previous = player.querySelector('[data-player-prev]');
    const next = player.querySelector('[data-player-next]');
    const repeatButton = player.querySelector('[data-player-repeat]');

    function syncControls() {
        previous.disabled = index < 0;
        next.disabled = index < 0 || (index >= playlist.length - 1 && repeat !== 'all');
        const label = {off: 'Wiederholung aus', all: 'Alle Titel wiederholen', one: 'Diesen Titel wiederholen'}[repeat];
        repeatButton.setAttribute('aria-label', label);
        repeatButton.setAttribute('title', label);
        repeatButton.setAttribute('aria-pressed', String(repeat !== 'off'));
        repeatButton.textContent = repeat === 'one' ? '↻¹' : '↻';
    }

    function highlightCurrentTrack() {
        const currentSrc = playlist[index]?.src || '';
        document.querySelectorAll('[data-player-src]').forEach(button => {
            button.setAttribute('aria-current', String(Boolean(currentSrc) && button.dataset.playerSrc === currentSrc));
        });
    }

    function playTrack(position) {
        const track = playlist[position];
        if (!track) return;
        index = position;
        title.textContent = track.name;
        status.textContent = '';
        player.hidden = false;
        audio.src = track.src;
        syncControls();
        highlightCurrentTrack();
        audio.play().catch(() => { status.textContent = 'Bitte Wiedergabe starten.'; });
    }

    function getReleasesData() {
        const script = document.querySelector('[data-releases-json]');
        if (!script) return [];
        try { return JSON.parse(script.textContent || '[]'); } catch { return []; }
    }

    let modalTracks = [];
    let countdownTimer;
    function renderDescription(el, raw) {
        el.replaceChildren();
        if (!raw) return;
        const heading = document.createElement('h4');
        heading.textContent = 'Über das Release';
        el.append(heading);
        for (const part of String(raw).split(/(\*\*[^*]+\*\*)/g)) {
            if (part.startsWith('**') && part.endsWith('**')) {
                const strong = document.createElement('strong');
                strong.textContent = part.slice(2, -2); el.append(strong);
            } else el.append(document.createTextNode(part));
        }
    }
    function openReleaseModal(relIdx) {
        const releases = getReleasesData();
        const rel = releases[relIdx];
        const modal = document.querySelector('[data-release-modal]');
        if (!rel || !modal) return;
        const coverBox = modal.querySelector('[data-rm-cover]');
        const metaEl = modal.querySelector('[data-rm-meta]');
        const titleEl = modal.querySelector('[data-rm-title]');
        const extEl = modal.querySelector('[data-rm-ext]');
        const tracksEl = modal.querySelector('[data-rm-tracks]');
        const playAllBtn = modal.querySelector('[data-rm-play-all]');

        coverBox.innerHTML = '';
        if (rel.cover) {
            const img = document.createElement('img');
            img.src = rel.cover;
            img.alt = rel.title || '';
            coverBox.append(img);
        } else {
            const sp = document.createElement('span');
            sp.setAttribute('aria-hidden', 'true');
            sp.textContent = '♫';
            coverBox.append(sp);
        }
        metaEl.textContent = [rel.label, rel.date, rel.tracks?.length ? `${rel.tracks.length} Titel` : ''].filter(Boolean).join(' · ');
        titleEl.textContent = rel.title || '';
        if (rel.link) {
            extEl.href = rel.link;
            extEl.hidden = false;
        } else {
            extEl.hidden = true;
        }

        clearInterval(countdownTimer);
        renderDescription(modal.querySelector('[data-rm-description]'), rel.description);
        const countdown = modal.querySelector('[data-rm-countdown]');
        const deadline = Date.parse(rel.release_at);
        const pending = deadline > Date.now();
        countdown.hidden = !pending;
        if (pending) {
            const tick = () => {
                const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
                countdown.textContent = seconds ? `Veröffentlichung in ${Math.floor(seconds / 86400)} T · ${Math.floor(seconds / 3600) % 24} Std · ${Math.floor(seconds / 60) % 60} Min · ${seconds % 60} Sek` : 'Release verfügbar – Seite bitte aktualisieren.';
                if (!seconds) clearInterval(countdownTimer);
            };
            tick(); countdownTimer = setInterval(tick, 1000);
        }
        tracksEl.innerHTML = '';
        modalTracks = (rel.tracks || []).filter(t => t.src && !pending && !(Date.parse(t.release_at) > Date.now())).map(t => ({src: t.src, name: t.title}));
        (rel.tracks || []).forEach((raw, idx) => {
            const t = {src: raw.src, name: raw.title};
            const locked = pending || !t.src || Date.parse(raw.release_at) > Date.now();
            const li = document.createElement('li');
            li.className = 'release-track';
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'track-play';
            btn.disabled = locked;
            if (!locked) {
                btn.dataset.playerSrc = t.src;
                btn.dataset.playerName = t.name;
            }
            btn.textContent = `${idx + 1}. ${locked ? '🔒' : '▶'} ${t.name}`;
            li.append(btn);
            tracksEl.append(li);
        });
        if (playAllBtn) playAllBtn.hidden = !modalTracks.length;
        highlightCurrentTrack();
        modal.hidden = false;
    }

    function closeReleaseModal() {
        const modal = document.querySelector('[data-release-modal]');
        clearInterval(countdownTimer);
        if (modal) modal.hidden = true;
    }

    document.addEventListener('click', event => {
        const openCard = event.target.closest('[data-release-open]');
        if (openCard) {
            openReleaseModal(Number(openCard.dataset.releaseOpen));
            return;
        }
        if (event.target.closest('[data-rm-close]') || event.target.matches('[data-release-modal]')) {
            closeReleaseModal();
            return;
        }
        if (event.target.closest('[data-rm-play-all]')) {
            if (modalTracks.length) {
                playlist = modalTracks.slice();
                playTrack(0);
            }
            return;
        }
        const button = event.target.closest('[data-player-src]');
        if (!button) return;
        const container = button.closest('[data-rm-tracks], .release');
        const tracks = container ? Array.from(container.querySelectorAll('[data-player-src]')) : [button];
        playlist = tracks.map(item => ({src: item.dataset.playerSrc, name: item.dataset.playerName}));
        playTrack(Math.max(0, tracks.indexOf(button)));
    });

    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') closeReleaseModal();
    });

    previous.addEventListener('click', () => {
        if (audio.currentTime > 3 || index === 0) { audio.currentTime = 0; return; }
        playTrack(index - 1);
    });
    next.addEventListener('click', () => playTrack(index + 1 < playlist.length ? index + 1 : 0));
    player.querySelector('[data-player-back]').addEventListener('click', () => {
        if (Number.isFinite(audio.currentTime)) audio.currentTime = Math.max(0, audio.currentTime - 10);
    });
    player.querySelector('[data-player-forward]').addEventListener('click', () => {
        if (Number.isFinite(audio.duration)) audio.currentTime = Math.min(audio.duration, audio.currentTime + 10);
    });
    repeatButton.addEventListener('click', () => {
        repeat = repeat === 'off' ? 'all' : repeat === 'all' ? 'one' : 'off';
        syncControls();
    });
    audio.addEventListener('ended', () => {
        if (repeat === 'one') { audio.currentTime = 0; audio.play().catch(() => {}); }
        else if (index + 1 < playlist.length) playTrack(index + 1);
        else if (repeat === 'all') playTrack(0);
    });
    audio.addEventListener('error', () => { if (audio.getAttribute('src')) status.textContent = 'Die Hörprobe konnte nicht geladen werden.'; });
    player.querySelector('[data-player-close]').addEventListener('click', () => {
        audio.pause(); audio.removeAttribute('src'); audio.load();
        player.hidden = true; status.textContent = ''; playlist = []; index = -1;
        highlightCurrentTrack();
    });

    let controller;
    async function navigate(url, push) {
        controller?.abort();
        controller = new AbortController();
        try {
            const response = await fetch(url, {signal: controller.signal, credentials: 'same-origin'});
            if (!response.ok || response.redirected || !response.headers.get('content-type')?.includes('text/html')) throw new Error();
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const main = page.querySelector('main');
            const nav = page.querySelector('.site-nav nav');
            if (!main || !nav) throw new Error();
            document.querySelector('main').replaceWith(main);
            document.querySelector('.site-nav nav').replaceWith(nav);
            const curBanner = document.querySelector('.sal-hb-hero');
            const newBanner = page.querySelector('.sal-hb-hero');
            const curHeader = document.querySelector('header.site-nav');
            if (newBanner) {
                if (curBanner) curBanner.replaceWith(newBanner);
                else if (curHeader) curHeader.before(newBanner);
                curHeader?.classList.add('has-header-banner');
            } else if (curBanner) {
                curBanner.remove();
                curHeader?.classList.remove('has-header-banner');
            }
            document.title = page.title;
            if (push) history.pushState({artistNavigation: true}, '', url);
            window.scrollTo(0, 0);
            highlightCurrentTrack();
        } catch (error) {
            if (error.name !== 'AbortError') location.assign(url);
        }
    }
    document.addEventListener('click', event => {
        const link = event.target.closest('.site-nav a');
        if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || link.target || link.hasAttribute('download')) return;
        const url = new URL(link.href, location.href);
        if (url.origin !== location.origin || url.hash) return;
        if (root && url.pathname !== root && !url.pathname.startsWith(root + '/')) return;
        if (!root && (url.pathname.startsWith('/@') || url.pathname.startsWith('/agency/'))) return;
        event.preventDefault();
        navigate(url.href, true);
    });
    window.addEventListener('popstate', () => navigate(location.href, false));
})();
