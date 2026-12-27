(() => {
  if (window.__salAcctMenuInit) return;
  window.__salAcctMenuInit = true;

  function setMode(modal, mode) {
    const isRegister = mode === 'register';
    const heading = modal.querySelector('[data-acct-modal-heading]');
    const loginForm = modal.querySelector('[data-acct-login-form]');
    const registerForm = modal.querySelector('[data-acct-register-form]');
    if (heading) heading.textContent = isRegister ? 'Konto registrieren' : 'Login';
    if (loginForm) loginForm.toggleAttribute('hidden', isRegister);
    if (registerForm) registerForm.toggleAttribute('hidden', !isRegister);
  }

  document.addEventListener('click', (event) => {
    const salLogin = event.target.closest('.sal-acct-sal-btn');
    if (salLogin) {
      // Der Backend-Login soll nach erfolgreicher Anmeldung auf genau diese
      // Künstlerseite zurückkehren, auch bei Alias-/Custom-Domains.
      const target = new URL(salLogin.href, window.location.href);
      const current = new URL(window.location.href);
      const accountPath = current.pathname.match(/^\/@[^/]+/)?.[0] || '';
      const returnPage = new URL((accountPath || '') + '/konto', current.origin);
      target.searchParams.set('return_to', returnPage.toString());
      salLogin.href = target.toString();
    }

    const toggle = event.target.closest('[data-sal-acct-toggle]');
    if (toggle) {
      event.stopPropagation();
      const menu = toggle.closest('[data-sal-acct-wrap]')?.querySelector('[data-sal-acct-menu]');
      if (menu) {
        const open = menu.hasAttribute('hidden');
        document.querySelectorAll('[data-sal-acct-menu]').forEach((item) => item.setAttribute('hidden', ''));
        document.querySelectorAll('[data-sal-acct-toggle]').forEach((button) => button.setAttribute('aria-expanded', 'false'));
        if (open) {
          menu.removeAttribute('hidden');
          toggle.setAttribute('aria-expanded', 'true');
        }
      }
      return;
    }

    if (!event.target.closest('[data-sal-acct-wrap]')) {
      document.querySelectorAll('[data-sal-acct-menu]').forEach((item) => item.setAttribute('hidden', ''));
      document.querySelectorAll('[data-sal-acct-toggle]').forEach((button) => button.setAttribute('aria-expanded', 'false'));
    }

    const modal = document.querySelector('[data-sal-acct-modal]');
    const openButton = event.target.closest('[data-open-acct-modal]');
    if (openButton && modal) {
      event.preventDefault();
      setMode(modal, openButton.dataset.openAcctModal === 'register' ? 'register' : 'login');
      const error = modal.querySelector('[data-acct-modal-err]');
      if (error) {
        error.textContent = '';
        error.setAttribute('hidden', '');
      }
      modal.removeAttribute('hidden');
      return;
    }

    const switchButton = event.target.closest('[data-switch-acct-mode]');
    if (switchButton && modal) {
      event.preventDefault();
      setMode(modal, switchButton.dataset.switchAcctMode === 'register' ? 'register' : 'login');
      return;
    }
    if (modal && (event.target.closest('[data-close-acct-modal]') || event.target === modal)) {
      modal.setAttribute('hidden', '');
    }
  });

  document.addEventListener('submit', async (event) => {
    const form = event.target.closest('[data-acct-login-form], [data-acct-register-form]');
    if (!form) return;
    event.preventDefault();
    const modal = form.closest('[data-sal-acct-modal]');
    const error = modal?.querySelector('[data-acct-modal-err]');
    const submit = form.querySelector('button[type="submit"]');
    if (error) {
      error.textContent = '';
      error.setAttribute('hidden', '');
    }
    if (submit) submit.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST',
        body: new FormData(form),
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
      });
      const result = await response.json().catch(() => ({}));
      if (response.ok && result.ok) {
        window.location.href = result.redirect || window.location.href;
      } else if (error) {
        error.textContent = result.detail || 'Anmeldung oder Registrierung fehlgeschlagen.';
        error.removeAttribute('hidden');
      }
    } catch (_) {
      if (error) {
        error.textContent = 'Verbindungsfehler. Bitte erneut versuchen.';
        error.removeAttribute('hidden');
      }
    } finally {
      if (submit) submit.disabled = false;
    }
  });
})();
