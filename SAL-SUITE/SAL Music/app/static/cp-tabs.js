(() => {
const cpPanelList = () => Array.from(document.querySelectorAll("[data-cp-panel]"));
const cpLinks = Array.from(document.querySelectorAll(".management-menu a, .management-sidebar a, .admin-menu a"))
  .filter((link) => link.getAttribute("href").startsWith("#"));

if (cpPanelList().length) {
  const showPanel = () => {
    const cpPanels = cpPanelList();
    const requested = decodeURIComponent(window.location.hash.slice(1));
    const selected = cpPanels.some((panel) => panel.dataset.cpPanel === requested)
      ? requested : cpPanels[0].dataset.cpPanel;
    cpPanels.forEach((panel) => { panel.hidden = panel.dataset.cpPanel !== selected; });
    cpLinks.forEach((link) => {
      if (link.getAttribute("href") === `#${selected}`) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  };
  window.addEventListener("hashchange", showPanel);
  window.addEventListener("music:before-navigate", () => window.removeEventListener("hashchange", showPanel), { once: true });
  showPanel();
}
})();
