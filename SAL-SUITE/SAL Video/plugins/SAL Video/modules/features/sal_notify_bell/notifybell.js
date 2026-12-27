(() => {
  if (window.__salNotifyBellLoaded) return;
  window.__salNotifyBellLoaded = true;

  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  const state = {
    items: [],
    unreadCount: 0,
    filter: 'all',
  };

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function mountBell() {
    if (document.querySelector('[data-sal-nb]')) return null;

    // Direkt neben dem Mail-Symbol (.dm-mail) einfügen, sonst vor dem Profil-Avatar
    const mailMenu = document.querySelector('details.dm-mail[data-dm-popup]');
    const avatarSummary = document.getElementById('current-avatar');
    const avatarMenu = avatarSummary ? avatarSummary.closest('details.menu') : null;
    const anchor = mailMenu || avatarMenu;
    if (!anchor || !anchor.parentNode) return null;

    const details = document.createElement('details');
    details.className = 'menu sal-nb-menu';
    details.setAttribute('data-sal-nb', '1');
    details.innerHTML = `
      <summary aria-label="Benachrichtigungen" title="Benachrichtigungen">
        <span aria-hidden="true">🔔</span>
        <span class="sal-nb-badge" data-nb-badge hidden>0</span>
      </summary>
      <div class="dropdown sal-nb-panel">
        <div class="sal-nb-head">
          <strong>🔔 Benachrichtigungen</strong>
          <button type="button" class="sal-nb-readall" data-nb-readall hidden>✓ Alle als gelesen</button>
        </div>
        <div class="sal-nb-tabs">
          <button type="button" class="sal-nb-tab is-active" data-nb-filter="all">Alle</button>
          <button type="button" class="sal-nb-tab" data-nb-filter="unread">Ungelesen (<span data-nb-unread-tab>0</span>)</button>
        </div>
        <p class="sal-nb-status" data-nb-status role="status" aria-live="polite"></p>
        <ul class="sal-nb-list" data-nb-list>
          <li class="sal-nb-empty">Lade Benachrichtigungen …</li>
        </ul>
        <div class="sal-nb-foot">
          <a href="${esc(prefix)}/notifications">Alle Benachrichtigungen öffnen ↗</a>
        </div>
      </div>
    `;

    // Direkt rechts neben dem Mail-Symbol platzieren (bzw. direkt vor dem Avatar)
    if (mailMenu && mailMenu.nextSibling) {
      mailMenu.parentNode.insertBefore(details, mailMenu.nextSibling);
    } else if (avatarMenu) {
      avatarMenu.parentNode.insertBefore(details, avatarMenu);
    } else {
      anchor.parentNode.appendChild(details);
    }

    const badgeEl = details.querySelector('[data-nb-badge]');
    const unreadTabEl = details.querySelector('[data-nb-unread-tab]');
    const readAllBtn = details.querySelector('[data-nb-readall]');
    const statusEl = details.querySelector('[data-nb-status]');
    const listEl = details.querySelector('[data-nb-list]');

    function showStatus(msg) {
      statusEl.textContent = msg;
      if (msg) {
        setTimeout(() => {
          if (statusEl.textContent === msg) statusEl.textContent = '';
        }, 2500);
      }
    }

    function updateBadges() {
      const count = Math.max(0, Number(state.unreadCount) || 0);
      badgeEl.textContent = count > 99 ? '99+' : String(count);
      badgeEl.hidden = count <= 0;
      unreadTabEl.textContent = String(count);
      readAllBtn.hidden = count <= 0;
      details.querySelector('summary').setAttribute(
        'aria-label',
        count > 0 ? `Ungelesene Benachrichtigungen (${count})` : 'Benachrichtigungen'
      );
      // Optional auch den Text im Profilmenü synchronisieren
      document.querySelectorAll('a[href$="/notifications"]').forEach(a => {
        if (a.textContent.includes('Benachrichtigungen (')) {
          a.textContent = `🔔 Benachrichtigungen (${count})`;
        }
      });
    }

    function renderList() {
      updateBadges();
      const filtered = state.filter === 'unread'
        ? state.items.filter(it => !it.is_read)
        : state.items;

      if (!filtered.length) {
        listEl.innerHTML = `<li class="sal-nb-empty">${
          state.filter === 'unread'
            ? 'Alle Benachrichtigungen sind gelesen.'
            : 'Noch keine Benachrichtigungen vorhanden.'
        }</li>`;
        return;
      }

      listEl.replaceChildren(...filtered.map(item => {
        const li = document.createElement('li');
        li.className = 'sal-nb-item' + (item.is_read ? '' : ' is-unread');
        const linkHtml = item.target_url
          ? `<a class="sal-nb-link" href="${esc(item.target_url)}">Öffnen ↗</a>`
          : '';
        const markBtnHtml = !item.is_read
          ? `<button type="button" class="sal-nb-mark-btn" data-nb-mark="${item.id}">✓ Als gelesen markieren</button>`
          : `<span style="font-size:11px;opacity:.7">✓ Gelesen</span>`;
        li.innerHTML = `
          <div class="sal-nb-msg">${esc(item.message)}</div>
          <div class="sal-nb-meta">
            <span>${esc(item.created_at || '')}</span>
            <div class="sal-nb-actions">${linkHtml}${markBtnHtml}</div>
          </div>
        `;
        const markBtn = li.querySelector('[data-nb-mark]');
        if (markBtn) {
          markBtn.addEventListener('click', () => markOneRead(item.id));
        }
        return li;
      }));
    }

    async function loadNotifications() {
      try {
        const res = await fetch(`${prefix}/api/notify-bell/list`, {
          cache: 'no-store',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const data = await res.json();
        if (!data.ok) return;
        state.items = Array.isArray(data.items) ? data.items : [];
        state.unreadCount = Number(data.unread_count) || 0;
        renderList();
      } catch (_) {}
    }

    async function markOneRead(id) {
      try {
        const res = await fetch(`${prefix}/api/notify-bell/read/${id}`, {
          method: 'POST',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const item = state.items.find(x => x.id === id);
        if (item && !item.is_read) {
          item.is_read = true;
          state.unreadCount = Math.max(0, state.unreadCount - 1);
        }
        renderList();
        showStatus('✓ Als gelesen markiert.');
      } catch (_) {}
    }

    readAllBtn.addEventListener('click', async () => {
      try {
        const res = await fetch(`${prefix}/api/notify-bell/read-all`, {
          method: 'POST',
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        state.items.forEach(it => { it.is_read = true; });
        state.unreadCount = 0;
        renderList();
        showStatus('✓ Alle Benachrichtigungen als gelesen markiert.');
      } catch (_) {}
    });

    details.querySelectorAll('[data-nb-filter]').forEach(btn => {
      btn.addEventListener('click', () => {
        state.filter = btn.dataset.nbFilter;
        details.querySelectorAll('[data-nb-filter]').forEach(b => b.classList.toggle('is-active', b === btn));
        renderList();
      });
    });

    details.addEventListener('toggle', () => {
      if (details.open) {
        loadNotifications();
      }
    });

    document.addEventListener('click', ev => {
      if (details.open && !details.contains(ev.target)) {
        details.open = false;
      }
    });

    document.addEventListener('keydown', ev => {
      if (ev.key === 'Escape' && details.open) {
        details.open = false;
      }
    });

    loadNotifications();
    setInterval(() => {
      if (!document.hidden) loadNotifications();
    }, 15000);

    return details;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountBell);
  } else {
    mountBell();
  }
})();
