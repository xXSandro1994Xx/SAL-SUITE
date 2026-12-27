/* SAL Passwortmanager – Content Script (Autofill, Inline-Icon & Login-Speichern) */
(() => {
  if (window.__salPasswordManagerInjected) return;
  window.__salPasswordManagerInjected = true;

  const api = typeof browser !== 'undefined' ? browser : chrome;
  let cachedItems = [];
  let config = { inlineIcon: true, savePrompt: true, serverUrl: '' };
  let activeDropdown = null;
  let activeInput = null;
  let scanTimer = null;
  let fetchedForHref = '';

  function isVisible(el) {
    if (!el || el.disabled || el.readOnly) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 20 && rect.height > 12;
  }

  function setNativeValue(input, value) {
    if (!input) return;
    const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
    if (proto && proto.set) {
      proto.set.call(input, value);
    } else {
      input.value = value;
    }
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new Event('blur', { bubbles: true }));
  }

  function isUsernameCandidate(el) {
    if (!el || el.tagName !== 'INPUT' || !isVisible(el)) return false;
    const type = (el.type || 'text').toLowerCase();
    if (!['text', 'email', 'tel', ''].includes(type)) return false;
    const meta = [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label')]
      .filter(Boolean)
      .join(' ')
      .toLowerCase();
    if (/search|suche|query|filter|captcha|otp|code|2fa|totp/.test(meta)) return false;
    return true;
  }

  function findUsernameForPassword(pwInput) {
    const scope = pwInput.form || pwInput.closest('section, main, [role="dialog"], div') || document;
    const allInputs = [...scope.querySelectorAll('input')].filter(isVisible);
    const pwIndex = allInputs.indexOf(pwInput);
    const before = pwIndex > 0 ? allInputs.slice(0, pwIndex).reverse() : allInputs;

    // Prefer explicit email / username fields first
    for (const el of before) {
      if (!isUsernameCandidate(el)) continue;
      const meta = [el.type, el.name, el.id, el.autocomplete, el.placeholder].join(' ').toLowerCase();
      if (/email|e-mail|user|login|account|benutzer|kennung|name/.test(meta)) {
        return el;
      }
    }
    for (const el of before) {
      if (isUsernameCandidate(el)) return el;
    }
    return null;
  }

  function findLoginPairs() {
    const pwInputs = [...document.querySelectorAll('input[type="password"]')].filter(isVisible);
    return pwInputs.map((pw) => ({
      passwordInput: pw,
      usernameInput: findUsernameForPassword(pw),
    }));
  }

  function fillCredentials(username, password, targetInput = null) {
    const pairs = findLoginPairs();
    let chosen = null;

    if (targetInput) {
      chosen = pairs.find((p) => p.passwordInput === targetInput || p.usernameInput === targetInput) || null;
    }
    if (!chosen && pairs.length) {
      chosen = pairs[0];
    }

    if (chosen) {
      if (chosen.usernameInput && username) {
        chosen.usernameInput.focus();
        setNativeValue(chosen.usernameInput, username);
      }
      if (chosen.passwordInput && password) {
        chosen.passwordInput.focus();
        setNativeValue(chosen.passwordInput, password);
      }
      return { filled: true, hasUsername: Boolean(chosen.usernameInput), hasPassword: Boolean(chosen.passwordInput) };
    }

    // Fallback: username-only step (e.g. Microsoft / Google 2-step login)
    const fallbackUser = [...document.querySelectorAll('input')].find((el) => {
      if (!isUsernameCandidate(el)) return false;
      const meta = [el.type, el.name, el.id, el.autocomplete, el.placeholder].join(' ').toLowerCase();
      return /email|e-mail|user|login|account|benutzer|identifier/.test(meta);
    });
    if (fallbackUser && username) {
      fallbackUser.focus();
      setNativeValue(fallbackUser, username);
      return { filled: true, hasUsername: true, hasPassword: false };
    }
    return { filled: false };
  }

  function closeDropdown() {
    if (activeDropdown) {
      activeDropdown.remove();
      activeDropdown = null;
      activeInput = null;
    }
  }

  function openDropdownFor(input) {
    closeDropdown();
    if (!cachedItems.length) return;

    const rect = input.getBoundingClientRect();
    const box = document.createElement('div');
    box.id = 'sal-pw-inline-dropdown';
    box.style.cssText = [
      'position:fixed',
      `top:${Math.min(window.innerHeight - 60, rect.bottom + 4)}px`,
      `left:${Math.max(8, Math.min(window.innerWidth - 308, rect.left))}px`,
      `width:${Math.max(260, Math.min(340, rect.width))}px`,
      'max-height:260px',
      'overflow:auto',
      'z-index:2147483647',
      'background:#ffffff',
      'color:#0f172a',
      'border:1px solid #cbd5e1',
      'border-radius:10px',
      'box-shadow:0 12px 32px rgba(15,23,42,0.22)',
      'font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif',
      'font-size:13px',
      'padding:6px',
    ].join(';');

    const header = document.createElement('div');
    header.textContent = 'SAL Passwortmanager';
    header.style.cssText = 'font-size:11px;font-weight:700;color:#2563eb;padding:4px 8px 6px;border-bottom:1px solid #e2e8f0;margin-bottom:4px';
    box.appendChild(header);

    for (const item of cachedItems) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.style.cssText = 'display:block;width:100%;text-align:left;padding:8px;border:0;border-radius:7px;background:transparent;color:#0f172a;cursor:pointer;font:inherit';
      btn.addEventListener('mouseenter', () => { btn.style.background = '#eff6ff'; });
      btn.addEventListener('mouseleave', () => { btn.style.background = 'transparent'; });

      const title = document.createElement('div');
      title.textContent = item.name || 'Account';
      title.style.cssText = 'font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis';

      const sub = document.createElement('div');
      sub.textContent = item.username || item.host || '';
      sub.style.cssText = 'font-size:11px;color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis';

      btn.append(title, sub);
      btn.addEventListener('mousedown', (ev) => {
        ev.preventDefault();
        fillCredentials(item.username || '', item.password || '', input);
        closeDropdown();
      });
      box.appendChild(btn);
    }

    document.documentElement.appendChild(box);
    activeDropdown = box;
    activeInput = input;
  }

  function attachInlineTrigger(input) {
    if (!input || input.dataset.salPwBound === '1') return;
    input.dataset.salPwBound = '1';

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.title = 'Mit SAL Passwortmanager ausfüllen';
    btn.setAttribute('aria-label', 'Mit SAL Passwortmanager ausfüllen');
    btn.textContent = '🔑';
    btn.style.cssText = [
      'position:fixed',
      'z-index:2147483646',
      'width:24px',
      'height:24px',
      'padding:0',
      'border:1px solid #bfdbfe',
      'border-radius:6px',
      'background:#eff6ff',
      'color:#1d4ed8',
      'font-size:13px',
      'line-height:22px',
      'text-align:center',
      'cursor:pointer',
      'box-shadow:0 1px 4px rgba(15,23,42,0.12)',
      'display:none',
    ].join(';');

    function positionButton() {
      if (!cachedItems.length || !config.inlineIcon || !isVisible(input)) {
        btn.style.display = 'none';
        return;
      }
      const rect = input.getBoundingClientRect();
      btn.style.top = (rect.top + (rect.height - 24) / 2) + 'px';
      btn.style.left = (rect.right - 30) + 'px';
      btn.style.display = 'block';
    }

    btn.addEventListener('mousedown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (activeDropdown && activeInput === input) {
        closeDropdown();
      } else {
        openDropdownFor(input);
      }
    });

    input.addEventListener('focus', positionButton);
    window.addEventListener('scroll', positionButton, true);
    window.addEventListener('resize', positionButton);
    document.documentElement.appendChild(btn);
    positionButton();
  }

  function showSaveBanner(username, password) {
    if (!config.savePrompt || !password) return;
    const alreadyExists = cachedItems.some(
      (item) => (item.username || '').toLowerCase() === (username || '').toLowerCase() && item.password === password
    );
    if (alreadyExists) return;

    const existing = document.getElementById('sal-pw-save-banner');
    if (existing) existing.remove();

    const banner = document.createElement('div');
    banner.id = 'sal-pw-save-banner';
    banner.style.cssText = [
      'position:fixed',
      'top:14px',
      'right:14px',
      'z-index:2147483647',
      'width:320px',
      'background:#0f172a',
      'color:#f8fafc',
      'border:1px solid #334155',
      'border-radius:12px',
      'padding:14px',
      'box-shadow:0 16px 40px rgba(0,0,0,0.35)',
      'font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif',
      'font-size:13px',
    ].join(';');

    const title = document.createElement('div');
    title.textContent = '🔑 In SAL Passwortmanager speichern?';
    title.style.cssText = 'font-weight:700;margin-bottom:6px';

    const info = document.createElement('div');
    info.textContent = (username || 'Benutzer') + ' · ' + location.hostname;
    info.style.cssText = 'font-size:12px;color:#cbd5e1;margin-bottom:10px;word-break:break-all';

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;gap:8px;justify-content:flex-end';

    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = 'Nicht jetzt';
    cancel.style.cssText = 'padding:6px 10px;border:1px solid #475569;border-radius:7px;background:transparent;color:#e2e8f0;cursor:pointer';
    cancel.onclick = () => banner.remove();

    const save = document.createElement('button');
    save.type = 'button';
    save.textContent = 'Speichern';
    save.style.cssText = 'padding:6px 12px;border:0;border-radius:7px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer';
    save.onclick = async () => {
      save.disabled = true;
      save.textContent = 'Speichere …';
      const resp = await api.runtime.sendMessage({
        type: 'CREATE_ITEM',
        payload: {
          name: document.title.trim().slice(0, 100) || location.hostname,
          username,
          password,
          uri: location.origin + location.pathname,
        },
      });
      if (resp?.ok) {
        if (resp.item) cachedItems.unshift(resp.item);
        save.textContent = 'Gespeichert ✓';
        setTimeout(() => banner.remove(), 1100);
      } else {
        save.disabled = false;
        save.textContent = 'Fehler – erneut versuchen';
      }
    };

    actions.append(cancel, save);
    banner.append(title, info, actions);
    document.documentElement.appendChild(banner);
    setTimeout(() => banner.remove(), 25000);
  }

  document.addEventListener('submit', (ev) => {
    const form = ev.target;
    if (!(form instanceof HTMLFormElement)) return;
    const pw = form.querySelector('input[type="password"]');
    if (!pw || !pw.value) return;
    const userField = findUsernameForPassword(pw);
    const username = userField ? userField.value.trim() : '';
    showSaveBanner(username, pw.value);
  }, true);

  document.addEventListener('click', (ev) => {
    if (activeDropdown && !activeDropdown.contains(ev.target) && ev.target !== activeInput) {
      closeDropdown();
    }
  });

  async function scanPage() {
    const pairs = findLoginPairs();
    if (!pairs.length) return;

    if (fetchedForHref !== location.origin) {
      fetchedForHref = location.origin;
      try {
        const cfgResp = await api.runtime.sendMessage({ type: 'GET_CONFIG' });
        if (cfgResp?.ok && cfgResp.config) config = cfgResp.config;
        const resp = await api.runtime.sendMessage({ type: 'GET_ITEMS_FOR_URL', url: location.href });
        cachedItems = resp?.ok && Array.isArray(resp.items) ? resp.items : [];
      } catch {
        cachedItems = [];
      }
    }

    if (!config.inlineIcon || !cachedItems.length) return;
    for (const pair of pairs) {
      if (pair.usernameInput) attachInlineTrigger(pair.usernameInput);
      if (pair.passwordInput) attachInlineTrigger(pair.passwordInput);
    }
  }

  function scheduleScan() {
    clearTimeout(scanTimer);
    scanTimer = setTimeout(scanPage, 400);
  }

  api.runtime.onMessage.addListener((message) => {
    if (message?.type === 'SAL_FILL_CREDENTIALS') {
      const result = fillCredentials(message.username || '', message.password || '');
      return Promise.resolve({ ok: result.filled, ...result });
    }
    return undefined;
  });

  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  scheduleScan();
})();
