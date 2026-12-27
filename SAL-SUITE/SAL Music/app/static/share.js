(() => {
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-share-url]");
    if (!button) return;
    const status = button.closest(".share-control").querySelector("[data-share-status]");
    const url = new URL(button.dataset.shareUrl, location.href).href;
    status.textContent = "";
    try {
      if (navigator.share) {
        await navigator.share({ title: button.dataset.shareTitle, url });
      } else if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(url);
        status.textContent = "Link kopiert.";
      } else {
        status.textContent = "Link zum Kopieren: " + url;
      }
    } catch (error) {
      if (error.name !== "AbortError") status.textContent = "Teilen fehlgeschlagen. Link zum Kopieren: " + url;
    }
  });
})();
