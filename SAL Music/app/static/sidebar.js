(() => {
  const sidebar = document.querySelector('#music-sidebar');
  const mobile = matchMedia('(max-width: 700px)');
  let expanded = false;
  function render() {
    document.body.classList.toggle('sidebar-open', expanded);
    const button = document.querySelector('[data-sidebar-toggle]');
    if (button) {
      button.setAttribute('aria-expanded', String(expanded));
      button.setAttribute('aria-label', expanded ? 'Men\u00fc schlie\u00dfen' : 'Men\u00fc \u00f6ffnen');
    }
    sidebar.inert = mobile.matches && !expanded;
  }
  document.addEventListener('click', (event) => {
    if (event.target.closest('[data-sidebar-toggle]')) { expanded = !expanded; render(); return; }
    if (mobile.matches && expanded && (!sidebar.contains(event.target) || event.target.closest('a'))) { expanded = false; render(); }
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && expanded) { expanded = false; render(); document.querySelector('[data-sidebar-toggle]')?.focus(); }
  });
  mobile.addEventListener('change', () => { expanded = false; render(); });
  window.addEventListener('music:before-navigate', () => { if (mobile.matches) expanded = false; });
  const observer = new MutationObserver(render);
  observer.observe(document.body, {childList: true});
  render();
})();
