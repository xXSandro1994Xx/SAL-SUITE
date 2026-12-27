(() => {
const sortableList = document.querySelector("[data-sortable-tracks]");

if (sortableList) {
  let movingItem = null;
  const status = document.querySelector("[data-sort-status]");

  sortableList.addEventListener("dragstart", (event) => {
    const item = event.target.closest(".sortable-track");
    if (!item) return;
    movingItem = item;
    item.classList.add("is-dragging");
    event.dataTransfer.effectAllowed = "move";
  });
  sortableList.addEventListener("dragend", async () => {
    if (!movingItem) return;
    movingItem.classList.remove("is-dragging");
    movingItem = null;
    const body = new URLSearchParams({
      csrf_token: sortableList.dataset.csrfToken,
      track_ids: JSON.stringify(Array.from(sortableList.querySelectorAll("[data-track-id]"), (item) => Number(item.dataset.trackId))),
    });
    if (sortableList.dataset.albumId) body.set("album_id", sortableList.dataset.albumId);
    status.textContent = "Reihenfolge wird gespeichert …";
    try {
      const response = await fetch(sortableList.dataset.saveUrl, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body,
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      status.textContent = "Reihenfolge gespeichert.";
    } catch (error) {
      status.textContent = "Reihenfolge konnte nicht gespeichert werden. Bitte Seite neu laden und erneut versuchen.";
      console.error("Track-Reihenfolge konnte nicht gespeichert werden:", error);
    }
  });
  sortableList.addEventListener("dragover", (event) => {
    const target = event.target.closest(".sortable-track");
    if (!movingItem || !target || target === movingItem) return;
    event.preventDefault();
    const bounds = target.getBoundingClientRect();
    const after = event.clientY > bounds.top + bounds.height / 2;
    sortableList.insertBefore(movingItem, after ? target.nextSibling : target);
  });
}
})();
