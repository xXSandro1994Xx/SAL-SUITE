const siteInfoDialog = document.querySelector("#site-info-dialog");
if (siteInfoDialog && typeof siteInfoDialog.showModal === "function") {
  const heading = siteInfoDialog.querySelector("#site-info-title");
  const content = siteInfoDialog.querySelector("#site-info-content");
  const progressWrap = siteInfoDialog.querySelector("#roadmap-progress-wrap");
  const progress = siteInfoDialog.querySelector("#roadmap-progress");
  const progressLabel = siteInfoDialog.querySelector("#roadmap-progress-label");
  document.addEventListener("click", async (event) => {
      const link = event.target.closest("a[data-site-info]");
      if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      const page = link.dataset.siteInfo;
      heading.textContent = link.textContent;
      content.textContent = "Wird geladen …";
      progressWrap.hidden = true;
      if (!siteInfoDialog.open) siteInfoDialog.showModal();
      try {
        const prefix = location.pathname.startsWith("/SALMusic/") ? "/SALMusic" : (location.pathname.startsWith("/SALMUSIC/") ? "/SALMUSIC" : "");
        const response = await fetch(`${prefix}/info/${page}.json`, { credentials: "same-origin" });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        heading.textContent = data.title;
        if (data.html) content.innerHTML = data.html;
        else { content.textContent = data.content || "Noch keine Einträge vorhanden."; content.style.whiteSpace = "pre-wrap"; }
        if (page === "roadmap" && data.progress) {
          progress.value = data.progress || 0;
          progressLabel.textContent = `${progress.value}%`;
          progressWrap.hidden = false;
        }
      } catch (error) {
        content.textContent = "Inhalt konnte nicht geladen werden. Bitte versuche es erneut.";
        console.error("Seiteninhalt konnte nicht geladen werden:", error);
      }
  }, true);
  siteInfoDialog.querySelector("[data-close-site-info]").addEventListener("click", () => siteInfoDialog.close());
}
