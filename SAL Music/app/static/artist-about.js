(() => {
const aboutLink = document.querySelector("[data-about-url]");
const aboutDialog = document.querySelector("#artist-about-dialog");

if (aboutLink && aboutDialog && typeof aboutDialog.showModal === "function") {
  aboutLink.addEventListener("click", async (event) => {
    event.preventDefault();
    const text = document.querySelector("#about-dialog-text");
    const title = document.querySelector("#about-dialog-title");
    text.textContent = "Wird geladen …";
    aboutDialog.showModal();
    try {
      const response = await fetch(aboutLink.dataset.aboutUrl);
      if (!response.ok) throw new Error("Anfrage fehlgeschlagen");
      const data = await response.json();
      title.textContent = `Über ${data.name}`;
      text.textContent = data.about || "Noch keine ausführliche Beschreibung vorhanden.";
    } catch (error) {
      text.textContent = "Beschreibung konnte nicht geladen werden. Bitte versuche es erneut.";
      console.error("Beschreibung konnte nicht geladen werden:", error);
    }
  });
  aboutDialog.querySelector("[data-close-dialog]").addEventListener("click", () => aboutDialog.close());
}
})();
