(() => {
    function showStatus(element, text) {
        element.textContent = text;
        element.hidden = !text;
    }

    function setBusy(form, busy) {
        form.setAttribute("aria-busy", String(busy));
        form.querySelectorAll("button, input").forEach((control) => {
            if (busy) {
                if (!control.disabled) {
                    control.disabled = true;
                    control.dataset.cloudBusy = "";
                }
            } else if ("cloudBusy" in control.dataset) {
                control.disabled = false;
                delete control.dataset.cloudBusy;
            }
        });
    }

    for (const dialog of document.querySelectorAll(".cloud-dialog")) {
        dialog.querySelector("[data-cloud-close]").addEventListener("click", () => dialog.close());
        dialog.addEventListener("cancel", (event) => {
            if (dialog.querySelector('form[aria-busy="true"]')) event.preventDefault();
        });
    }

    const audioBar = document.querySelector("#cloud-audio-bar");
    const audioPlayer = audioBar?.querySelector("audio");
    if (audioBar && audioPlayer) {
        const audioStatus = audioBar.querySelector("[data-cloud-audio-status]");
        audioBar.querySelector("[data-cloud-audio-close]").addEventListener("click", () => {
            audioPlayer.pause();
            audioPlayer.removeAttribute("src");
            audioPlayer.load();
            audioBar.hidden = true;
            document.body.classList.remove("cloud-audio-open");
            audioStatus.textContent = "";
        });
        audioPlayer.addEventListener("error", () => {
            if (audioPlayer.getAttribute("src")) audioStatus.textContent = "Die Datei kann nicht abgespielt werden.";
        });
    }

    const previewDialog = document.querySelector("#cloud-preview-dialog");
    if (previewDialog) {
        const content = previewDialog.querySelector("[data-cloud-preview-content]");
        const status = previewDialog.querySelector("[data-cloud-preview-status]");
        let activeRequest;
        previewDialog.addEventListener("close", () => {
            activeRequest?.abort();
            const media = content.querySelector("audio, video");
            if (media) {
                media.pause();
                media.removeAttribute("src");
                media.load();
            }
            content.replaceChildren();
        });
        document.addEventListener("click", async (event) => {
            const link = event.target.closest("a[data-cloud-preview]");
            if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            const {cloudName, cloudPreview} = link.dataset;
            if (cloudPreview === "audio" && audioBar && audioPlayer) {
                audioBar.querySelector("[data-cloud-audio-title]").textContent = cloudName;
                audioBar.querySelector("[data-cloud-audio-status]").textContent = "";
                audioBar.hidden = false;
                document.body.classList.add("cloud-audio-open");
                audioPlayer.src = link.href;
                audioPlayer.play().catch((error) => {
                    if (error.name !== "AbortError") audioBar.querySelector("[data-cloud-audio-status]").textContent = "Bitte Wiedergabe starten.";
                });
                return;
            }
            previewDialog.querySelector("h2").textContent = cloudName;
            showStatus(status, "");
            previewDialog.showModal();
            if (cloudPreview !== "pdf") {
                const player = document.createElement(cloudPreview);
                player.controls = true;
                player.src = link.href;
                content.replaceChildren(player);
                const mediaError = () => {
                    if (player.isConnected) showStatus(status, "Die Datei kann gerade nicht abgespielt werden.");
                };
                player.addEventListener("error", mediaError);
                player.play().catch((error) => {
                    if (error.name !== "NotAllowedError" && error.name !== "AbortError") mediaError();
                });
                return;
            }
            const request = new AbortController();
            activeRequest = request;
            showStatus(status, "PDF wird geladen …");
            try {
                const response = await fetch(link.href, {method: "HEAD", signal: request.signal});
                if (!response.ok || !response.headers.get("content-type")?.startsWith("application/pdf")) {
                    throw new Error();
                }
                if (request.signal.aborted) return;
                const frame = document.createElement("iframe");
                frame.title = cloudName;
                frame.src = link.href;
                content.replaceChildren(frame);
                showStatus(status, "");
            } catch (error) {
                if (error.name !== "AbortError") showStatus(status, "Die PDF-Datei konnte nicht geöffnet werden.");
            }
        });
    }

    const uploadDialog = document.querySelector("#cloud-upload-dialog");
    if (uploadDialog) {
        const form = uploadDialog.querySelector("form");
        const input = form.elements.files;
        const submit = form.querySelector('button[type="submit"]');
        const dropZone = form.querySelector(".cloud-drop");
        const status = form.querySelector("[role=status]");
        const progress = form.querySelector("progress");
        const list = form.querySelector(".cloud-files");
        const pageStatus = document.querySelector("#cloud-status");
        let files = [];

        function showFiles() {
            list.replaceChildren();
            files.forEach((file) => {
                const item = document.createElement("li");
                item.textContent = file.name;
                list.append(item);
            });
            list.hidden = !files.length;
            submit.disabled = !files.length;
        }

        document.querySelector("#cloud-upload-open").addEventListener("click", () => {
            showStatus(status, "");
            uploadDialog.showModal();
        });
        uploadDialog.addEventListener("close", () => {
            files = [];
            input.value = "";
            showFiles();
        });
        input.addEventListener("change", () => {
            files = Array.from(input.files);
            showFiles();
        });
        for (const eventName of ["dragenter", "dragover", "dragleave", "drop"]) {
            dropZone.addEventListener(eventName, (event) => {
                event.preventDefault();
                if (form.getAttribute("aria-busy") === "true") return;
                const dragging = eventName === "dragenter" || eventName === "dragover";
                dropZone.toggleAttribute("data-dragging", dragging);
                if (eventName === "drop") {
                    input.value = "";
                    files = Array.from(event.dataTransfer.files);
                    showFiles();
                }
            });
        }
        form.addEventListener("submit", (event) => {
            event.preventDefault();
            if (!files.length || form.getAttribute("aria-busy") === "true") return;
            const payload = new FormData();
            payload.append("parent_id", form.elements.parent_id.value);
            files.forEach((file) => payload.append("files", file));

            setBusy(form, true);
            showStatus(status, "Dateien werden hochgeladen …");
            progress.hidden = false;
            progress.removeAttribute("value");
            const request = new XMLHttpRequest();
            request.open("POST", form.action);
            request.responseType = "json";
            request.setRequestHeader("Accept", "application/json");
            request.upload.onprogress = (upload) => {
                if (upload.lengthComputable) progress.value = 100 * upload.loaded / upload.total;
            };
            request.onloadend = () => {
                setBusy(form, false);
                progress.hidden = true;
                const result = request.response;
                if (request.status === 413) {
                    showStatus(status, "Die Dateien sind für einen Upload zusammen zu groß. Bitte auf mehrere Uploads aufteilen.");
                } else if (request.status < 200 || request.status >= 300 || !result?.listing) {
                    showStatus(status, result?.message || "Der Upload konnte nicht abgeschlossen werden.");
                } else {
                    document.querySelector("#cloud-listing").outerHTML = result.listing;
                    showStatus(pageStatus, result.message);
                    uploadDialog.close();
                }
            };
            request.send(payload);
        });
    }

    const shareDialog = document.querySelector("#cloud-share-dialog");
    if (shareDialog) {
        const form = shareDialog.querySelector("form");
        const status = form.querySelector("[role=status]");
        const links = form.querySelector(".cloud-share-links");

        function suggestCode() {
            if (globalThis.crypto?.getRandomValues) {
                const bytes = crypto.getRandomValues(new Uint8Array(16));
                form.elements.custom_code.value = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
            }
        }

        function addLink(link) {
            const row = document.createElement("div");
            const anchor = document.createElement("a");
            anchor.href = link.path;
            anchor.textContent = link.path;
            anchor.target = "_blank";
            anchor.rel = "noopener noreferrer";
            const label = document.createElement("small");
            label.textContent = link.view_only ? "Nur ansehen" : "Download erlaubt";
            const description = document.createElement("div");
            description.append(anchor, document.createElement("br"), label);
            const copy = document.createElement("button");
            copy.type = "button";
            copy.className = "btn-secondary";
            copy.textContent = "Kopieren";
            copy.setAttribute("aria-label", link.view_only ? "Ansichtslink kopieren" : "Freigabelink kopieren");
            copy.addEventListener("click", async () => {
                try {
                    await navigator.clipboard.writeText(anchor.href);
                    showStatus(status, "Link kopiert.");
                } catch {
                    showStatus(status, "Kopieren fehlgeschlagen. Bitte den Link manuell kopieren.");
                }
            });
            row.append(description, copy);
            links.append(row);
        }

        document.addEventListener("click", async (event) => {
            const button = event.target.closest("[data-cloud-share-id]");
            if (!button) return;
            form.reset();
            suggestCode();
            links.replaceChildren();
            const {cloudShareId, cloudShareName, cloudCanView} = button.dataset;
            form.elements.item_id.value = cloudShareId;
            form.elements.view_only.checked = cloudCanView === "1";
            form.elements.view_only.disabled = cloudCanView !== "1";
            document.querySelector("#cloud-share-view-hint").hidden = cloudCanView === "1";
            document.querySelector("#cloud-share-heading").textContent = `Teilen: ${cloudShareName}`;
            showStatus(status, "");
            shareDialog.showModal();
            setBusy(form, true);
            try {
                const response = await fetch(`/cloud/share_links/${cloudShareId}`);
                const result = await response.json();
                if (!response.ok) throw new Error(result.message);
                result.links.forEach(addLink);
            } catch (error) {
                showStatus(status, error.message || "Vorhandene Freigabelinks konnten nicht geladen werden.");
            } finally {
                setBusy(form, false);
            }
        });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (form.getAttribute("aria-busy") === "true") return;
            const payload = new FormData(form);
            setBusy(form, true);
            showStatus(status, "Freigabelink wird erstellt …");
            try {
                const response = await fetch(form.action, {method: "POST", body: payload, headers: {Accept: "application/json"}});
                const result = await response.json();
                if (!response.ok) throw new Error(result.message);
                addLink(result.link);
                suggestCode();
                showStatus(status, "Freigabelink erstellt.");
            } catch (error) {
                showStatus(status, error.message || "Der Freigabelink konnte nicht erstellt werden.");
            } finally {
                setBusy(form, false);
            }
        });
    }

    function formatTime(value) {
        if (!Number.isFinite(value)) return "–";
        const seconds = Math.floor(value);
        const minutes = Math.floor(seconds / 60);
        return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
    }

    for (const player of document.querySelectorAll("[data-cloud-player]")) {
        const media = player.querySelector("audio, video");
        const play = player.querySelector("[data-cloud-play]");
        const seek = player.querySelector("[data-cloud-seek]");
        const time = player.querySelector("[data-cloud-time]");
        const volume = player.querySelector("[data-cloud-volume]");
        const fullscreen = player.querySelector("[data-cloud-fullscreen]");
        const status = player.querySelector("[role=status]");
        function showTime() {
            const duration = media.duration;
            seek.disabled = !Number.isFinite(duration) || duration <= 0;
            seek.max = seek.disabled ? 0 : duration;
            seek.value = media.currentTime;
            time.textContent = `${formatTime(media.currentTime)} / ${formatTime(duration)}`;
        }
        function showUnsupported() {
            showStatus(status, "Die Datei lässt sich in diesem Browser nicht abspielen. Bitte um eine MP3- oder MP4-Version bitten.");
        }
        play.addEventListener("click", () => {
            if (media.paused) media.play().catch(showUnsupported);
            else media.pause();
        });
        media.addEventListener("play", () => { play.textContent = "Pause"; showStatus(status, ""); });
        media.addEventListener("pause", () => { play.textContent = "Abspielen"; });
        media.addEventListener("ended", () => { play.textContent = "Abspielen"; });
        media.addEventListener("error", showUnsupported);
        media.addEventListener("contextmenu", (event) => event.preventDefault());
        for (const type of ["loadedmetadata", "durationchange", "timeupdate"]) {
            media.addEventListener(type, showTime);
        }
        seek.addEventListener("input", () => { media.currentTime = Number(seek.value); });
        volume.addEventListener("input", () => { media.volume = Number(volume.value); });
        if (fullscreen) {
            if (player.requestFullscreen) {
                fullscreen.addEventListener("click", () => {
                    if (document.fullscreenElement) document.exitFullscreen();
                    else player.requestFullscreen().catch(() => {});
                });
            } else fullscreen.hidden = true;
        }
    }
})();
