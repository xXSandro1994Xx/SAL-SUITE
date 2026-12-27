document.querySelectorAll("[data-video-upload]").forEach((form) => {
  const status = form.querySelector("[data-video-status]");
  const progress = form.querySelector("[data-video-progress]");
  const button = form.querySelector('button[type="submit"]');
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const file = form.elements.video.files[0];
    if (!file || file.size > 24 * 1024 ** 3) {
      status.textContent = "Bitte ein Video mit höchstens 24 GiB auswählen.";
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", form.action);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    button.disabled = true;
    progress.hidden = false;
    progress.value = 0;
    status.textContent = "Video wird hochgeladen …";
    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        progress.value = Math.floor(event.loaded / event.total * 100);
        status.textContent = `Upload: ${progress.value}%`;
      }
    });
    xhr.addEventListener("load", () => {
      try {
        const result = JSON.parse(xhr.responseText);
        if (xhr.status >= 200 && xhr.status < 300 && typeof result.redirect === "string" && result.redirect.startsWith("/")) {
          const destination = new URL(result.redirect, window.location.href);
          if (window.salMusicNavigate) window.salMusicNavigate(destination.href);
          else window.location.assign(destination.href);
          return;
        }
        status.textContent = result.detail || `Upload fehlgeschlagen (HTTP ${xhr.status}).`;
      } catch {
        status.textContent = xhr.status >= 200 && xhr.status < 300
          ? "Upload-Ergebnis unlesbar. Bitte den Titel prüfen, bevor du erneut hochlädst."
          : `Upload fehlgeschlagen (HTTP ${xhr.status}).`;
      }
      button.disabled = false;
    });
    xhr.addEventListener("error", () => {
      status.textContent = "Verbindung unterbrochen. Bitte prüfe vor einem erneuten Upload den Titel.";
      button.disabled = false;
    });
    xhr.send(new FormData(form));
  });
});
