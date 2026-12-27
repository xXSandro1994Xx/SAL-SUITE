(() => {
    const videoDialog = document.querySelector("[data-artist-video-dialog]");
    if (videoDialog) {
        const title = videoDialog.querySelector("h2");
        const status = videoDialog.querySelector("[role=status]");
        const player = videoDialog.querySelector("[data-artist-video-player]");
        let pending;
        let playerSize;

        videoDialog.addEventListener("close", () => {
            pending?.abort();
            playerSize?.disconnect();
            player.replaceChildren();
        });

        document.querySelectorAll("[data-artist-video]").forEach((tile) => {
            tile.addEventListener("click", async () => {
                const request = new AbortController();
                pending = request;
                title.textContent = tile.querySelector(".media-folder-body").textContent;
                status.textContent = "Video wird geladen …";
                status.hidden = false;
                videoDialog.showModal();
                videoDialog.scrollTop = 0;
                try {
                    const response = await fetch(tile.dataset.artistVideo, { signal: request.signal });
                    if (!response.ok) throw new Error("Video nicht verfügbar");
                    const video = await response.json();
                    if (!videoDialog.open || request.signal.aborted) return;
                    title.textContent = video.title || title.textContent;
                    const media = document.createElement(video.kind === "direct" ? "video" : "iframe");
                    if (video.kind === "direct") {
                        media.controls = true;
                        media.playsInline = true;
                        media.preload = "metadata";
                        media.setAttribute("aria-label", title.textContent);
                    } else {
                        media.title = title.textContent;
                        media.allowFullscreen = true;
                    }
                    if (video.kind === "sal_video") {
                        media.addEventListener("load", () => {
                            playerSize?.disconnect();
                            media.style.removeProperty("height");
                            const body = media.contentDocument?.body;
                            // An iframe load does not indicate whether its video is playable.
                            // Only resize the known embed; leave other responses visible.
                            if (!body?.querySelector("#em-vid")) return;
                            const resize = () => { media.style.height = Math.ceil(body.getBoundingClientRect().height) + "px"; };
                            playerSize = new ResizeObserver(resize);
                            playerSize.observe(body);
                            resize();
                        });
                    }
                    media.src = video.source;
                    player.replaceChildren(media);
                    status.hidden = true;
                } catch (error) {
                    if (request.signal.aborted) return;
                    status.textContent = "Video konnte nicht geladen werden. Bitte versuche es erneut.";
                }
            });
        });
    }

    const menuEditor = document.querySelector("[data-menu-editor]");
    if (menuEditor) {
        const list = menuEditor.querySelector("[data-menu-list]");
        const order = menuEditor.querySelector("[name=order]");
        const status = menuEditor.querySelector("[data-menu-status]");
        let dragging;
        let dropTarget;

        function syncMenu(row) {
            const rows = Array.from(list.children);
            order.value = rows.map((item) => item.dataset.menuKey).join(",");
            for (const [index, item] of rows.entries()) {
                item.querySelector('[data-menu-move="up"]').setAttribute("aria-disabled", index === 0);
                item.querySelector('[data-menu-move="down"]').setAttribute("aria-disabled", index === rows.length - 1);
            }
            if (row) {
                const label = row.querySelector(".menu-label").textContent;
                status.textContent = `${label} an Position ${rows.indexOf(row) + 1}.`;
            }
        }

        function clearDropMarker() {
            list.querySelector(".menu-drop-before, .menu-drop-after")
                ?.classList.remove("menu-drop-before", "menu-drop-after");
        }

        syncMenu();
        list.addEventListener("dragstart", (event) => {
            const row = event.target.closest("[data-menu-key]");
            if (!row || event.target.closest("button")) {
                event.preventDefault();
                return;
            }
            dragging = row;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", row.dataset.menuKey);
            row.classList.add("is-dragging");
        });
        list.addEventListener("dragover", (event) => {
            if (!dragging) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            const rows = Array.from(list.children).filter((row) => row !== dragging);
            const next = rows.find((row) => {
                const bounds = row.getBoundingClientRect();
                return event.clientY < bounds.top + bounds.height / 2;
            });
            dropTarget = next || null;
            clearDropMarker();
            if (next) next.classList.add("menu-drop-before");
            else rows.at(-1)?.classList.add("menu-drop-after");
        });
        list.addEventListener("drop", (event) => {
            if (!dragging) return;
            event.preventDefault();
            if (dropTarget !== undefined && dragging.nextElementSibling !== dropTarget) {
                list.insertBefore(dragging, dropTarget);
            }
            syncMenu(dragging);
            clearDropMarker();
        });
        list.addEventListener("dragleave", (event) => {
            if (list.contains(event.relatedTarget)) return;
            clearDropMarker();
            dropTarget = undefined;
        });
        list.addEventListener("dragend", () => {
            if (!dragging) return;
            clearDropMarker();
            dragging.classList.remove("is-dragging");
            dragging = null;
            dropTarget = undefined;
        });
        list.addEventListener("click", (event) => {
            const button = event.target.closest("[data-menu-move]");
            if (!button || button.getAttribute("aria-disabled") === "true") return;
            const row = button.closest("[data-menu-key]");
            if (button.dataset.menuMove === "up") {
                row.previousElementSibling.before(row);
            } else {
                row.nextElementSibling.after(row);
            }
            button.focus();
            syncMenu(row);
        });
    }

    const editor = document.querySelector("[data-page-editor]");

    if (editor && typeof document.execCommand === "function") {
        const field = editor.querySelector("textarea");
        const surface = editor.querySelector("[contenteditable]");
        const tools = editor.querySelector(".artist-editor-tools");
        const block = tools.querySelector("[data-format-block]");
        const form = editor.closest("form");
        let selectionRange;

        function rememberSelection() {
            const selection = window.getSelection();
            if (selection.rangeCount && surface.contains(selection.getRangeAt(0).commonAncestorContainer)) {
                selectionRange = selection.getRangeAt(0).cloneRange();
            }
        }

        function restoreSelection() {
            surface.focus();
            if (selectionRange && surface.contains(selectionRange.commonAncestorContainer)) {
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(selectionRange);
            }
        }

        function syncContent() {
            field.value = surface.innerHTML;
        }

        surface.innerHTML = field.value;
        surface.hidden = false;
        tools.hidden = false;
        field.hidden = true;
        field.labels[0].hidden = true;
        document.addEventListener("selectionchange", rememberSelection);
        surface.addEventListener("input", syncContent);
        surface.addEventListener("paste", (event) => {
            event.preventDefault();
            document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
            syncContent();
        });
        surface.addEventListener("drop", (event) => event.preventDefault());
        tools.addEventListener("mousedown", (event) => {
            if (event.target.closest("button")) event.preventDefault();
        });
        tools.addEventListener("click", (event) => {
            const button = event.target.closest("[data-format]");
            if (!button) return;
            const command = button.dataset.format;
            let value;
            if (command === "createLink") {
                value = window.prompt("HTTPS-Adresse eingeben")?.trim();
                if (!value) return;
                try {
                    const url = new URL(value);
                    if (url.protocol !== "https:" || url.username || url.password) throw new Error();
                    value = url.href;
                } catch {
                    window.alert("Bitte eine gültige HTTPS-Adresse eingeben.");
                    return;
                }
            }
            restoreSelection();
            document.execCommand("styleWithCSS", false, false);
            document.execCommand(command, false, value);
            rememberSelection();
            syncContent();
        });
        block.addEventListener("change", () => {
            if (!block.value) return;
            restoreSelection();
            document.execCommand("formatBlock", false, block.value);
            block.value = "";
            rememberSelection();
            syncContent();
        });
        form.addEventListener("submit", syncContent);
    }

    const name = document.querySelector("[data-artist-name]");

    if (name) {
        const sizeProperty = "--artist-name-size";
        const text = document.createRange();
        text.selectNodeContents(name);
        let pending = false;

        function fitName() {
            name.style.removeProperty(sizeProperty);
            const style = getComputedStyle(name);
            const available = name.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            const limit = available - 0.5;
            if (limit <= 0 || text.getBoundingClientRect().width <= limit) return;

            let low = 0;
            let high = parseFloat(style.fontSize);
            // Measure the rendered text so letter spacing, font changes and wide characters count.
            for (let step = 0; step < 12; step += 1) {
                const size = (low + high) / 2;
                name.style.setProperty(sizeProperty, size + "px");
                if (text.getBoundingClientRect().width <= limit) {
                    low = size;
                } else {
                    high = size;
                }
            }
            name.style.setProperty(sizeProperty, low + "px");
        }

        function queueFit() {
            if (pending) return;
            pending = true;
            requestAnimationFrame(() => {
                pending = false;
                fitName();
            });
        }

        window.addEventListener("resize", queueFit, { passive: true });
        if ("ResizeObserver" in window) {
            let lastWidth;
            const observer = new ResizeObserver(([entry]) => {
                const width = entry.contentRect.width;
                if (width !== lastWidth) {
                    lastWidth = width;
                    queueFit();
                }
            });
            observer.observe(name);
        }
        if (document.fonts) {
            document.fonts.ready.then(queueFit);
            document.fonts.addEventListener("loadingdone", queueFit);
        }
        queueFit();
    }

    const trackSelector = "audio[data-artist-track]";

    function isTrack(element) {
        return element instanceof HTMLAudioElement && element.matches(trackSelector);
    }

    document.addEventListener("contextmenu", (event) => {
        if (isTrack(event.target)) event.preventDefault();
    });

    document.addEventListener("play", (event) => {
        const playing = event.target;
        if (!isTrack(playing) || playing.paused) return;
        document.querySelectorAll(trackSelector).forEach((track) => {
            if (track !== playing && !track.paused) track.pause();
        });
    }, true);

    function setTrackStatus(track, failed) {
        const status = track.parentElement.querySelector("[data-artist-track-status]");
        if (!status) return;
        status.textContent = failed ? "Die Hörprobe konnte nicht geladen werden." : "";
        status.hidden = !failed;
    }

    function updateTrackStatus(event) {
        if (isTrack(event.target)) setTrackStatus(event.target, event.type === "error");
    }

    document.addEventListener("error", updateTrackStatus, true);
    document.addEventListener("loadeddata", updateTrackStatus, true);
    document.querySelectorAll(trackSelector).forEach((track) => {
        if (track.error) setTrackStatus(track, true);
    });

    // Foto-Galerie Lightbox
    const lightbox = document.querySelector("[data-photo-lightbox]");
    if (lightbox) {
        const imgEl = lightbox.querySelector("[data-lb-img]");
        const capEl = lightbox.querySelector("[data-lb-caption]");
        const countEl = lightbox.querySelector("[data-lb-count]");
        const items = Array.from(document.querySelectorAll("[data-gallery-item]"));
        let currentIndex = -1;

        async function showIndex(idx) {
            if (!items.length) return;
            currentIndex = (idx + items.length) % items.length;
            const item = items[currentIndex];
            const reqIdx = currentIndex;
            imgEl.src = item.dataset.src || "";
            imgEl.alt = item.dataset.caption || "Foto";
            capEl.textContent = item.dataset.caption || "";
            countEl.textContent = `${currentIndex + 1} / ${items.length}`;
            lightbox.hidden = false;
            if (item.dataset.ajaxUrl) {
                try {
                    const res = await fetch(item.dataset.ajaxUrl, { headers: { "Accept": "application/json" } });
                    if (res.ok && currentIndex === reqIdx) {
                        const data = await res.json();
                        if (data.src) imgEl.src = data.src;
                        if (data.caption) {
                            capEl.textContent = data.caption;
                            imgEl.alt = data.caption;
                        }
                    }
                } catch (_) {}
            }
        }

        function closeLb() {
            lightbox.hidden = true;
            imgEl.src = "";
        }

        items.forEach((btn, idx) => {
            btn.addEventListener("click", () => showIndex(idx));
        });
        lightbox.querySelector("[data-lb-close]")?.addEventListener("click", closeLb);
        lightbox.querySelector("[data-lb-prev]")?.addEventListener("click", () => showIndex(currentIndex - 1));
        lightbox.querySelector("[data-lb-next]")?.addEventListener("click", () => showIndex(currentIndex + 1));
        lightbox.addEventListener("click", (event) => {
            if (event.target === lightbox) closeLb();
        });
        document.addEventListener("keydown", (event) => {
            if (lightbox.hidden) return;
            if (event.key === "Escape") closeLb();
            else if (event.key === "ArrowLeft") showIndex(currentIndex - 1);
            else if (event.key === "ArrowRight") showIndex(currentIndex + 1);
        });
    }

    // Video-Kategorie-Filter auf öffentlicher Videos-Seite
    const videoFilterBar = document.querySelector("[data-video-cat-bar]");
    if (videoFilterBar) {
        const buttons = Array.from(videoFilterBar.querySelectorAll("[data-video-cat]"));
        const cards = Array.from(document.querySelectorAll("[data-video-card]"));
        buttons.forEach((btn) => {
            btn.addEventListener("click", () => {
                const chosen = btn.dataset.videoCat;
                buttons.forEach((b) => b.classList.toggle("is-active", b === btn));
                cards.forEach((card) => {
                    card.hidden = chosen !== "all" && card.dataset.videoCatId !== chosen;
                });
            });
        });
    }
})();
