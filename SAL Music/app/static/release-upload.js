(() => {
const releaseForm = document.querySelector("[data-progress-upload]");

if (releaseForm) {
  const fileInput = releaseForm.querySelector('input[name="audios"]');
  const orderList = releaseForm.querySelector("[data-upload-order]");
  const progress = releaseForm.querySelector("[data-upload-progress]");
  const status = releaseForm.querySelector("[data-upload-status]");
  const submitButton = releaseForm.querySelector("[data-upload-submit]");
  let orderedFiles = [];
  let dragIndex = null;
  let draggedItem = null;
  const dropZone = releaseForm.querySelector('[data-audio-drop]');
  if (dropZone) {
    const opener = document.createElement('button');
    opener.type = 'button'; opener.textContent = 'Upload-Fenster öffnen'; opener.className = 'button';
    const dialog = document.createElement('dialog'); dialog.className = 'about-dialog release-upload-dialog';
    const heading = document.createElement('div'); heading.className = 'dialog-heading';
    const title = document.createElement('h2'); title.textContent = 'Veröffentlichung hochladen';
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '✕'; close.setAttribute('aria-label', 'Schließen');
    heading.append(title, close); releaseForm.before(opener); releaseForm.before(dialog); dialog.append(heading, releaseForm);
    opener.addEventListener('click', () => dialog.showModal()); close.addEventListener('click', () => { if (!submitButton.disabled) dialog.close(); });
    dialog.addEventListener('cancel', e => { if (submitButton.disabled) e.preventDefault(); });
    for (const name of ['dragenter', 'dragover']) dropZone.addEventListener(name, event => { event.preventDefault(); dropZone.classList.add('is-dragging'); });
    for (const name of ['dragleave', 'drop']) dropZone.addEventListener(name, event => { event.preventDefault(); dropZone.classList.remove('is-dragging'); });
    dropZone.addEventListener('drop', event => {
      const files = Array.from(event.dataTransfer.files || []);
      if (!files.length) return;
      const allowed = /\.(mp3|m4a|ogg|opus|wav|flac)$/i;
      if (files.some(file => !allowed.test(file.name)) || (!fileInput.multiple && files.length !== 1)) { status.textContent = 'Bitte passende Audiodateien auswählen.'; return; }
      const transfer = new DataTransfer(); files.forEach(file => transfer.items.add(file)); fileInput.files = transfer.files;
      fileInput.dispatchEvent(new Event('change', {bubbles:true}));
    });
  }
  const fileItems = new Map();

  const drawFiles = () => {
    orderList.replaceChildren();
    fileItems.clear();
    orderedFiles.forEach((file, index) => {
      const item = document.createElement("li");
      item.className = "upload-order-item";
      item.draggable = orderedFiles.length > 1;
      item.dataset.index = String(index);
      item.textContent = `${index + 1}. ${file.name}`;
      if (item.draggable) item.title = "Ziehen, um die Titelreihenfolge anzupassen";
      fileItems.set(file, item);
      orderList.append(item);
    });
  };

  fileInput.addEventListener("change", () => {
    orderedFiles = Array.from(fileInput.files || []);
    drawFiles();
    status.textContent = orderedFiles.length
      ? `${orderedFiles.length} Titel ausgewählt. Reihenfolge bei mehreren Titeln per Drag-and-drop ändern.`
      : "";
  });

  orderList.addEventListener("dragstart", (event) => {
    const item = event.target.closest("[data-index]");
    if (!item) return;
    dragIndex = Number(item.dataset.index);
    draggedItem = item;
    event.dataTransfer.effectAllowed = "move";
    item.classList.add("is-dragging");
  });
  orderList.addEventListener("dragover", (event) => {
    const item = event.target.closest("[data-index]");
    if (!item || !draggedItem || item === draggedItem || dragIndex === null) return;
    event.preventDefault();
    const targetIndex = Number(item.dataset.index);
    const bounds = item.getBoundingClientRect();
    const after = event.clientY > bounds.top + bounds.height / 2;
    const [moving] = orderedFiles.splice(dragIndex, 1);
    let insertionIndex = targetIndex + Number(after);
    if (dragIndex < targetIndex) insertionIndex -= 1;
    orderedFiles.splice(insertionIndex, 0, moving);
    orderedFiles.forEach((file, index) => {
      const child = fileItems.get(file);
      child.dataset.index = String(index);
      child.textContent = `${index + 1}. ${file.name}`;
      orderList.append(child);
    });
    dragIndex = insertionIndex;
  });
  orderList.addEventListener("dragend", () => {
    if (draggedItem) draggedItem.classList.remove("is-dragging");
    dragIndex = null;
    draggedItem = null;
  });

  releaseForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!orderedFiles.length) {
      status.textContent = "Bitte wähle mindestens eine Audiodatei aus.";
      return;
    }
    const videoInput = releaseForm.querySelector('input[name="video"]');
    const mediaFiles = [...orderedFiles, ...(videoInput ? Array.from(videoInput.files) : [])];
    const maxBytes = 24 * 1024 ** 3;
    if (mediaFiles.some((file) => file.size > maxBytes) || mediaFiles.reduce((sum, file) => sum + file.size, 0) > maxBytes) {
      status.textContent = "Audio und Video dürfen pro Datei und insgesamt höchstens 24 GiB groß sein.";
      return;
    }
    const formData = new FormData(releaseForm);
    formData.delete("audios");
    orderedFiles.forEach((file) => formData.append("audios", file, file.name));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", releaseForm.action);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    xhr.responseType = "text";
    progress.hidden = false;
    progress.value = 0;
    submitButton.disabled = true;
    status.textContent = `Upload startet: ${orderedFiles.length} Titel werden übertragen …`;
    xhr.upload.addEventListener("progress", (uploadEvent) => {
      if (!uploadEvent.lengthComputable) {
        status.textContent = "Dateien werden übertragen …";
        return;
      }
      const percent = Math.floor((uploadEvent.loaded / uploadEvent.total) * 100);
      progress.value = percent;
      status.textContent = `Upload: ${percent}% (${orderedFiles.length} Titel)`;
    });
    xhr.addEventListener("load", () => {
      if (xhr.status >= 200 && xhr.status < 400) {
        progress.value = 100;
        status.textContent = "Upload erfolgreich. Die Veröffentlichungen werden verarbeitet …";
        try {
          const result = JSON.parse(xhr.responseText);
          if (typeof result.redirect !== "string" || !result.redirect.startsWith("/")) throw new Error("Ungültiges Upload-Ergebnis");
          if (window.salMusicNavigate) window.salMusicNavigate(result.redirect);
          else window.location.assign(result.redirect);
        } catch (error) {
          status.textContent = "Upload-Ergebnis konnte nicht gelesen werden. Bitte prüfe deine Veröffentlichungen, bevor du erneut hochlädst.";
          console.error(error);
          submitButton.disabled = false;
        }
        return;
      }
      let message = `Upload fehlgeschlagen (HTTP ${xhr.status}).`;
      try {
        message = JSON.parse(xhr.responseText).detail || message;
      } catch {
        if (xhr.status === 413) message = "Der Upload ist zu groß. Prüfe die Upload-Grenze von 24 GiB.";
      }
      status.textContent = message;
      submitButton.disabled = false;
    });
    xhr.addEventListener("error", () => {
      status.textContent = "Verbindung unterbrochen. Bitte prüfe deine Verbindung und versuche es erneut.";
      submitButton.disabled = false;
    });
    xhr.addEventListener("abort", () => {
      status.textContent = "Upload abgebrochen.";
      submitButton.disabled = false;
    });
    xhr.send(formData);
  });
}
})();
