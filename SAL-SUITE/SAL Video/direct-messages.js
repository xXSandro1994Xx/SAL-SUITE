(() => {
  const popup = document.querySelector('[data-dm-popup]');
  if (!popup || !document.currentScript) return;
  const summary = popup.querySelector('summary');
  const badge = popup.querySelector('[data-dm-badge]');
  const list = popup.querySelector('[data-dm-list]');
  const status = popup.querySelector('[data-dm-status]');
  const more = popup.querySelector('[data-dm-more]');
  const base = new URL('.', document.currentScript.src);
  const unread = new URL('api/messages/unread', base);
  let cursor = null;
  let loading = false;
  let generation = 0;

  function updateCount(count) {
    document.querySelectorAll('[data-dm-count]').forEach(node => { node.textContent = count; });
    badge.textContent = count > 99 ? '99+' : count;
    badge.hidden = count === 0;
    summary.setAttribute('aria-label', 'Ungelesene Nachrichten (' + count + ')');
  }

  async function loadMessages(append = false) {
    const requestId = ++generation;
    loading = true;
    more.disabled = true;
    if (!append) {
      list.replaceChildren();
      cursor = null;
      more.hidden = true;
      status.textContent = 'Nachrichten werden geladen …';
    }
    try {
      const url = new URL(unread);
      if (append && cursor) url.searchParams.set('before', cursor);
      const response = await fetch(url, {cache:'no-store'});
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (requestId !== generation) return;
      updateCount(data.count);
      const entries = data.messages.map(message => {
        const row = document.createElement('li');
        const link = document.createElement('a');
        link.href = message.url && message.url.startsWith('/') ? message.url : new URL('messages/' + message.url.split('/').pop(), base);
        const sender = document.createElement('strong');
        sender.textContent = message.sender;
        const preview = document.createElement('span');
        preview.textContent = message.preview;
        const date = document.createElement('small');
        date.textContent = message.date;
        link.append(sender, preview, date);
        row.append(link);
        return row;
      });
      list.append(...entries);
      cursor = data.next;
      more.hidden = !cursor;
      status.textContent = list.childElementCount ? '' : 'Keine ungelesenen Nachrichten.';
    } catch (_) {
      if (requestId === generation) status.textContent = 'Nachrichten konnten nicht geladen werden.';
    } finally {
      if (requestId === generation) { loading = false; more.disabled = false; }
    }
  }

  async function refreshCount() {
    if (document.hidden || popup.open || loading) return;
    const requestId = generation;
    try {
      const url = new URL(unread);
      url.searchParams.set('count_only', '1');
      const response = await fetch(url, {cache:'no-store'});
      if (!response.ok) return;
      const data = await response.json();
      if (requestId === generation) updateCount(data.count);
    } catch (_) {}
  }

  popup.addEventListener('toggle', () => { if (popup.open) loadMessages(); });
  more.onclick = () => { if (!loading && cursor) loadMessages(true); };
  document.addEventListener('click', event => { if (popup.open && !popup.contains(event.target)) popup.open = false; });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && popup.open) { popup.open = false; summary.focus(); }
  });
  document.addEventListener('visibilitychange', refreshCount);
  window.addEventListener('pageshow', refreshCount);
  setInterval(refreshCount, 20000);

  const readForm = document.querySelector('[data-dm-read]');
  if (readForm) {
    const form = new FormData(readForm);
    form.set('ajax', 'true');
    fetch(readForm.action, {method:'POST', body:form}).then(async response => {
      if (!response.ok) return;
      const data = await response.json();
      updateCount(data.count);
      readForm.hidden = true;
    }).catch(() => {});
  }

  document.querySelectorAll('form[data-dm-send]').forEach(form => {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = form.querySelector('button[type="submit"],button:not([type])');
      const statusNode = form.querySelector('[data-dm-send-status]') || (() => {
        const node = document.createElement('p');
        node.dataset.dmSendStatus = '1';
        node.setAttribute('role', 'status');
        node.style.cssText = 'margin:0;color:#be123c;font-size:13px;font-weight:650';
        form.append(node);
        return node;
      })();
      if (button) button.disabled = true;
      statusNode.textContent = 'Wird gesendet …';
      try {
        const response = await fetch(form.action, {
          method: 'POST', body: new FormData(form),
          headers: {Accept: 'application/json'}, credentials: 'same-origin'
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || 'Senden fehlgeschlagen.');
        statusNode.textContent = data.message || 'Nachricht gesendet.';
        const bodyField = form.querySelector('textarea[name="body"]');
        if (bodyField) bodyField.value = '';
        if (location.pathname.endsWith('/messages') || location.pathname.includes('/messages/email/')) setTimeout(() => location.reload(), 250);
      } catch (error) {
        statusNode.textContent = error.message || 'Nachricht konnte nicht gesendet werden.';
      } finally {
        if (button) button.disabled = false;
      }
    });
  });

  document.querySelectorAll('[data-dm-channel-search]').forEach(input => {
    const list = document.getElementById(input.getAttribute('list'));
    let timer;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      const query = input.value.trim();
      if (!list || !query) { if (list) list.replaceChildren(); return; }
      timer = setTimeout(async () => {
        try {
          const response = await fetch('/SALVideos/api/messages/channels/search?q=' + encodeURIComponent(query), {cache:'no-store'});
          if (!response.ok) return;
          const data = await response.json();
          list.replaceChildren(...(data.channels || []).map(channel => {
            const option = document.createElement('option');
            option.value = channel.name;
            option.label = channel.title + ' · @' + channel.name;
            return option;
          }));
        } catch (_) {}
      }, 120);
    });
  });

  let threadDialog;
  async function openThread(url) {
    if (!threadDialog) {
      threadDialog = document.createElement('dialog');
      threadDialog.className = 'dm-thread-dialog';
      threadDialog.style.cssText = 'width:min(720px,calc(100vw - 28px));max-height:88vh;padding:0;border:0;border-radius:20px;box-shadow:0 24px 80px #0f172a55;background:#fff';
      document.body.append(threadDialog);
      threadDialog.addEventListener('click', event => { if (event.target === threadDialog) threadDialog.close(); });
    }
    threadDialog.innerHTML = '<div style="padding:28px;color:#64748b">Nachrichten werden geladen …</div>';
    threadDialog.showModal();
    try {
      const response = await fetch(url, {headers:{Accept:'text/html'}, credentials:'same-origin', cache:'no-store'});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const html = await response.text();
      const parsed = new DOMParser().parseFromString(html, 'text/html');
      const box = parsed.querySelector('.dm-box');
      if (!box) throw new Error();
      threadDialog.innerHTML = '<button type="button" aria-label="Schließen" data-dm-thread-close style="position:absolute;right:14px;top:12px;border:0;background:#f1f5f9;border-radius:9px;padding:7px 10px;font-size:18px;cursor:pointer">×</button>' + box.innerHTML;
      threadDialog.querySelector('[data-dm-thread-close]').onclick = () => threadDialog.close();
      const form = threadDialog.querySelector('form[data-dm-send]');
      if (form) form.addEventListener('submit', async event => {
        event.preventDefault();
        const button = form.querySelector('button');
        if (button) button.disabled = true;
        try {
          const sent = await fetch(form.action, {method:'POST', body:new FormData(form), headers:{Accept:'application/json'}, credentials:'same-origin'});
          if (!sent.ok) throw new Error();
          await openThread(url);
        } catch (_) {
          if (button) button.disabled = false;
          alert('Nachricht konnte nicht gesendet werden.');
        }
      });
    } catch (_) {
      threadDialog.innerHTML = '<div style="padding:28px;color:#b91c1c">Chat konnte nicht geladen werden.</div>';
    }
  }
  document.addEventListener('click', event => {
    const copyBtn = event.target.closest?.('[data-copy-mail]');
    if (copyBtn) {
      const addr = copyBtn.getAttribute('data-copy-mail') || '';
      if (addr && navigator.clipboard) {
        navigator.clipboard.writeText(addr).then(() => {
          const orig = copyBtn.textContent;
          copyBtn.textContent = '✓ Kopiert!';
          setTimeout(() => { copyBtn.textContent = orig; }, 1600);
        }).catch(() => {});
      }
      return;
    }
    const link = event.target.closest?.('[data-dm-thread]');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    openThread(link.href);
  });
})();
