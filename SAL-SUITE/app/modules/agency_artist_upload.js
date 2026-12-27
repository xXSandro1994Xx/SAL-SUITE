(() => {
    const maxFileSize = 100 * 1024 * 1024;

    function uploadId() {
        return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
            byte.toString(16).padStart(2, "0")).join("");
    }

    function uploadFile(action, entry) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            const data = new FormData();
            data.append("audio", entry.file);
            data.append("upload_id", entry.id);
            xhr.open("POST", action);
            xhr.responseType = "json";
            xhr.upload.addEventListener("progress", (event) => {
                if (!event.lengthComputable) return;
                entry.progress.value = Math.round(100 * event.loaded / event.total);
                entry.message.textContent = `${entry.progress.value} %`;
            });
            xhr.upload.addEventListener("load", () => {
                entry.progress.value = 100;
                entry.message.textContent = "Streamingfassung wird erstellt …";
            });
            xhr.addEventListener("load", () => {
                const result = xhr.response;
                if (xhr.status >= 200 && xhr.status < 300 && Number.isInteger(result?.id)) {
                    resolve(result);
                    return;
                }
                const detail = typeof result?.detail === "string" ? result.detail : "";
                const fallback = xhr.status === 413 ? "Die Datei ist zu groß." : "Upload fehlgeschlagen.";
                reject(new Error(detail || fallback));
            });
            xhr.addEventListener("error", () => reject(new Error("Verbindung unterbrochen.")));
            xhr.send(data);
        });
    }

    for (const form of document.querySelectorAll("[data-wav-upload]")) {
        const drop = form.querySelector("[data-wav-drop]");
        const input = drop.querySelector("input");
        const queue = form.querySelector("[data-wav-queue]");
        const summary = form.querySelector("[data-wav-status]");
        const submit = form.querySelector('button[type="submit"]');
        const release = form.closest("[data-release-editor]");
        const trackList = release.querySelector("[data-track-list]");
        const nextPosition = release.querySelector("[data-single-track] [name=position]");
        const entries = [];
        let uploading = false;

        function updateControls() {
            submit.disabled = uploading || !entries.some((entry) => !entry.done);
            input.disabled = uploading;
            for (const entry of entries) entry.remove.disabled = uploading;
        }

        function appendFiles(files) {
            if (uploading) return;
            const skipped = [];
            for (const file of files) {
                if (!/\.wav$/i.test(file.name) || !file.size || file.size > maxFileSize) {
                    skipped.push(file.name);
                    continue;
                }
                const row = document.createElement("li");
                const progress = document.createElement("progress");
                progress.max = 100;
                progress.value = 0;
                progress.setAttribute("aria-label", file.name);
                const message = document.createElement("span");
                message.textContent = "Bereit";
                const remove = document.createElement("button");
                remove.type = "button";
                remove.textContent = "Aus Liste entfernen";
                const entry = {file, id: uploadId(), progress, message, remove, done: false};
                remove.addEventListener("click", () => {
                    entries.splice(entries.indexOf(entry), 1);
                    row.remove();
                    updateControls();
                });
                row.append(file.name, progress, message, " ", remove);
                queue.append(row);
                entries.push(entry);
            }
            summary.textContent = skipped.length ? `Ausgelassen (nur WAV bis 100 MiB): ${skipped.join(", ")}` : "";
            updateControls();
        }

        input.addEventListener("change", () => {
            appendFiles(input.files);
            input.value = "";
        });
        drop.addEventListener("dragover", (event) => {
            if (!event.dataTransfer.types.includes("Files")) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = uploading ? "none" : "copy";
            drop.classList.toggle("is-dragging", !uploading);
        });
        drop.addEventListener("dragleave", (event) => {
            if (!drop.contains(event.relatedTarget)) drop.classList.remove("is-dragging");
        });
        drop.addEventListener("drop", (event) => {
            event.preventDefault();
            drop.classList.remove("is-dragging");
            appendFiles(event.dataTransfer.files);
        });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (uploading) return;
            uploading = true;
            updateControls();
            let saved = 0;
            let failed = 0;
            for (const entry of entries.filter((item) => !item.done)) {
                summary.textContent = `Upload läuft: ${entry.file.name}`;
                entry.progress.value = 0;
                entry.message.textContent = "Wird hochgeladen …";
                try {
                    const track = await uploadFile(form.action, entry);
                    if (!trackList.querySelector(`[data-track-id="${track.id}"]`)) {
                        trackList.insertAdjacentHTML("beforeend", track.html);
                    }
                    nextPosition.value = Math.min(9999, Math.max(Number(nextPosition.value), track.position + 1));
                    entry.done = true;
                    entry.message.textContent = "Gespeichert";
                    saved += 1;
                } catch (error) {
                    entry.message.textContent = error.message;
                    failed += 1;
                }
            }
            summary.textContent = `${saved} gespeichert.` + (failed ? ` ${failed} fehlgeschlagen. Erneut hochladen möglich.` : "");
            uploading = false;
            updateControls();
        });
    }
})();
