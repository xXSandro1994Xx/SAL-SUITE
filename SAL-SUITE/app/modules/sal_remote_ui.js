/* SAL Remote – Supporter Web Console (Remotely-Style: Live-Desktop, SSO-Geräte, Chat, Dateiübertragung, Konsole) */
(() => {
  const root = document.getElementById('sal-remote-root');
  if (!root) return;

  const mode = root.dataset.mode || 'embedded';
  const isStandalone = mode === 'standalone';
  const apiBase = (root.dataset.apiBase || '/agency/remote').replace(/\/+$/, '');
  const wsBase = (root.dataset.wsBase || `${apiBase}/ws`).replace(/\/+$/, '');
  const primaryUrl = root.dataset.primaryUrl || 'https://example.local';
  const backupUrl = root.dataset.backupUrl || 'https://example.local/RDP';
  const supporterName = root.dataset.supporter || 'Supporter';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  const cardBg = isStandalone ? '#0f172a' : '#ffffff';
  const cardBorder = isStandalone ? '#1e293b' : '#dbe3ec';
  const textMain = isStandalone ? '#f1f5f9' : '#0f172a';
  const textMuted = isStandalone ? '#94a3b8' : '#64748b';
  const itemBg = isStandalone ? '#1e293b' : '#f8fafc';
  const itemBorder = isStandalone ? '#334155' : '#e2e8f0';
  const inputBg = isStandalone ? '#020617' : '#ffffff';
  const inputBorder = isStandalone ? '#475569' : '#cbd5e1';

  root.innerHTML = `<style>
    .sr-grid{display:grid;gap:16px;color:${textMain}}
    .sr-banner{display:flex;gap:12px;flex-wrap:wrap;align-items:center;justify-content:space-between;background:${cardBg};border:1px solid ${cardBorder};border-radius:12px;padding:12px 16px;font-size:13px}
    .sr-banner-urls{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
    .sr-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:${itemBg};border:1px solid ${itemBorder};color:${textMain};text-decoration:none;font-size:12.5px}
    .sr-pill:hover{border-color:#3b82f6}
    .sr-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
    .sr-card{background:${cardBg};border:1px solid ${cardBorder};border-radius:12px;padding:16px}
    .sr-card h3{margin:0 0 8px;color:${textMain}}
    .sr-muted{color:${textMuted};font-size:13.5px;margin:0 0 12px;line-height:1.5}
    .sr-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
    .sr-input{padding:8px 11px;border-radius:8px;border:1px solid ${inputBorder};background:${inputBg};color:${textMain};font:inherit;font-size:13.5px}
    .sr-code-input{font-family:ui-monospace,Consolas,monospace;font-size:1.15rem;letter-spacing:.12em;max-width:210px}
    .sr-btn{display:inline-flex;align-items:center;gap:6px;padding:8px 13px;border-radius:8px;border:1px solid transparent;background:#2563eb;color:#fff;font:inherit;font-size:13px;font-weight:600;cursor:pointer;text-decoration:none}
    .sr-btn:hover{background:#1d4ed8}
    .sr-btn.sec{background:${itemBg};color:${textMain};border-color:${itemBorder}}
    .sr-btn.sec:hover{border-color:#3b82f6}
    .sr-btn.danger{background:#b91c1c;color:#fff}
    .sr-dev{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding:11px 12px;background:${itemBg};border:1px solid ${itemBorder};border-radius:10px;margin:8px 0}
    .sr-dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;background:#64748b}
    .sr-dot.on{background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.28)}
    .sr-tag{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;background:#1e3a8a;color:#bfdbfe;margin-left:6px}
    .sr-viewer{display:none;background:#020617;color:#f8fafc;border-radius:14px;overflow:hidden;border:1px solid #334155}
    .sr-viewer.active{display:grid;grid-template-rows:auto minmax(520px,78vh)}
    .sr-vbar{display:flex;gap:7px;flex-wrap:wrap;align-items:center;padding:9px 12px;background:#0f172a;border-bottom:1px solid #1e293b}
    .sr-vbar strong{margin-right:auto;font-size:13.5px}
    .sr-vbar select,.sr-vbar button{padding:5px 9px;border-radius:7px;border:1px solid #334155;background:#1e293b;color:#f8fafc;cursor:pointer;font:inherit;font-size:12px}
    .sr-vbar button:hover{background:#334155}
    .sr-vbar button.active{background:#2563eb;border-color:#3b82f6}
    .sr-vbar button.danger{background:#b91c1c;border-color:#dc2626}
    .sr-stats{font-size:11.5px;color:#94a3b8;font-family:ui-monospace,Consolas,monospace;padding:0 4px}
    .sr-vbody{display:grid;grid-template-columns:minmax(0,1fr) 330px;min-height:0}
    .sr-vbody.chat-hidden{grid-template-columns:minmax(0,1fr)}
    .sr-vbody.chat-hidden .sr-side{display:none}
    .sr-stage{position:relative;display:grid;place-items:center;background:#020617;overflow:auto;outline:none}
    .sr-stage canvas{max-width:100%;max-height:100%;width:auto;height:auto;cursor:crosshair;user-select:none}
    .sr-stage.orig canvas{max-width:none;max-height:none}
    .sr-overlay-msg{position:absolute;padding:10px 16px;background:#0f172aee;border:1px solid #334155;border-radius:10px;color:#e2e8f0;font-size:13px;pointer-events:none}
    .sr-side{display:flex;flex-direction:column;background:#0f172a;border-left:1px solid #1e293b;min-height:0}
    .sr-tabs{display:flex;border-bottom:1px solid #1e293b}
    .sr-tabs button{flex:1;padding:10px 8px;border:0;background:transparent;color:#94a3b8;font-weight:700;font-size:12.5px;cursor:pointer;border-bottom:2px solid transparent}
    .sr-tabs button.active{color:#fff;border-bottom-color:#3b82f6;background:#1e293b55}
    .sr-pane{display:none;flex:1;flex-direction:column;min-height:0}
    .sr-pane.active{display:flex}
    .sr-chat-log{flex:1;overflow-y:auto;padding:10px;display:flex;flex-direction:column;gap:8px}
    .sr-msg{padding:8px 10px;border-radius:10px;max-width:92%;font-size:12.5px;line-height:1.4;word-break:break-word}
    .sr-msg.supporter{align-self:flex-end;background:#2563eb;color:#fff}
    .sr-msg.client{align-self:flex-start;background:#1e293b;color:#f8fafc;border:1px solid #334155}
    .sr-msg.system{align-self:center;background:#0b1120;color:#94a3b8;border:1px solid #1e293b;font-size:11.5px;max-width:100%}
    .sr-msg small{display:block;font-size:10.5px;opacity:.75;margin-bottom:2px}
    .sr-chat-form{display:flex;gap:6px;padding:10px;border-top:1px solid #1e293b}
    .sr-chat-form input{flex:1;min-width:0;padding:8px 9px;border-radius:7px;border:1px solid #334155;background:#020617;color:#fff;font:inherit;font-size:13px}
    .sr-chat-form button{padding:8px 12px;border:0;border-radius:7px;background:#2563eb;color:#fff;font-weight:600;cursor:pointer}
    .sr-term-log{flex:1;overflow-y:auto;padding:10px;margin:0;background:#020617;color:#86efac;font-family:ui-monospace,Consolas,monospace;font-size:12px;white-space:pre-wrap;word-break:break-word}
    .sr-info-box{padding:12px;font-size:12.5px;color:#cbd5e1;display:grid;gap:8px;overflow-y:auto}
    .sr-info-row{display:flex;justify-content:space-between;gap:8px;padding-bottom:6px;border-bottom:1px solid #1e293b}
    .sr-badge-unread{display:inline-block;min-width:16px;padding:0 5px;border-radius:999px;background:#ef4444;color:#fff;font-size:10.5px;margin-left:4px}
    .sr-mob-bar{display:none;gap:6px;flex-wrap:wrap;align-items:center;justify-content:center;padding:8px 10px;background:#0f172a;border-top:1px solid #1e293b}
    .sr-mob-bar button{padding:7px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#f8fafc;font:inherit;font-size:12px;font-weight:600;cursor:pointer;touch-action:manipulation}
    .sr-mob-bar button.active{background:#2563eb;border-color:#3b82f6;color:#fff}
    .sr-mob-kbd{position:fixed;left:-9999px;top:0;width:1px;height:1px;opacity:0;font-size:16px}
    .sr-stage canvas{touch-action:none}
    @media(max-width:980px),(pointer:coarse){
      .sr-vbody{grid-template-columns:1fr;grid-template-rows:minmax(300px,1fr) auto 260px}
      .sr-vbody.chat-hidden{grid-template-columns:1fr;grid-template-rows:minmax(300px,1fr) auto}
      .sr-side{border-left:0;border-top:1px solid #1e293b}
      .sr-mob-bar{display:flex}
    }
  </style>

  <div class="sr-grid">
    <!-- Domain & Quick-Link Banner -->
    <div class="sr-banner">
      <div class="sr-banner-urls">
        <strong>🌐 Web-Ansicht:</strong>
        <a class="sr-pill" href="${esc(primaryUrl)}/" target="_blank" rel="noopener">Hauptdomain: ${esc(primaryUrl.replace(/^https?:\/\//, ''))}</a>
        <a class="sr-pill" href="${esc(backupUrl)}/" target="_blank" rel="noopener">Backup: ${esc(backupUrl.replace(/^https?:\/\//, ''))}/</a>
      </div>
      <div class="sr-row">
        <button type="button" id="sr-copy-support" class="sr-btn sec">🔗 Kunden-Downloadlink kopieren</button>
      </div>
    </div>

    <!-- Active Remote Viewer + Chat + Console -->
    <section id="sr-viewer" class="sr-viewer">
      <div class="sr-vbar">
        <strong id="sr-vtitle">Fernwartung</strong>
        <span id="sr-stats" class="sr-stats"></span>
        <select id="sr-monitor" title="Monitor wählen"></select>
        <select id="sr-quality" title="Bildqualität">
          <option value="low">Sparsam (45% / 6 FPS)</option>
          <option value="med" selected>Standard (65% / 12 FPS)</option>
          <option value="high">Hoch (80% / 16 FPS)</option>
          <option value="ultra">Ultra (90% / 20 FPS)</option>
        </select>
        <select id="sr-hotkey" title="Sondertaste senden">
          <option value="">⌨️ Sondertaste …</option>
          <option value="ctrl_shift_esc">Task-Manager (Strg+Umschalt+Esc)</option>
          <option value="alt_tab">Fenster wechseln (Alt+Tab)</option>
          <option value="win_r">Ausführen (Win+R)</option>
          <option value="win_d">Desktop zeigen (Win+D)</option>
          <option value="win_l">Sperren (Win+L)</option>
          <option value="ctrl_c">Kopieren (Strg+C)</option>
          <option value="ctrl_v">Einfügen (Strg+V)</option>
        </select>
        <button type="button" id="sr-scale">🔍 Einpassen</button>
        <button type="button" id="sr-viewonly">🖱️ Steuerung: AN</button>
        <button type="button" id="sr-send-clip">📋 Zwischenablage</button>
        <button type="button" id="sr-send-file">📁 Datei senden</button>
        <input type="file" id="sr-file-input" hidden>
        <button type="button" id="sr-toggle-side">💬 Seitenleiste</button>
        <button type="button" id="sr-fullscreen">⛶ Vollbild</button>
        <button type="button" id="sr-disconnect" class="danger">Trennen</button>
      </div>
      <div id="sr-vbody" class="sr-vbody">
        <div class="sr-stage" id="sr-stage" tabindex="0">
          <canvas id="sr-canvas" width="1280" height="720"></canvas>
          <div id="sr-overlay" class="sr-overlay-msg">Verbinde mit entferntem Gerät …</div>
          <input id="sr-mob-kbd" class="sr-mob-kbd" type="text" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" aria-label="Mobile Tastatur">
        </div>
        <div id="sr-mob-bar" class="sr-mob-bar">
          <button type="button" id="sr-mob-btn-kbd">⌨️ Tastatur</button>
          <button type="button" id="sr-mob-btn-rclick">🖱️ Rechtsklick</button>
          <button type="button" id="sr-mob-btn-chat">💬 Chat</button>
          <button type="button" data-mob-key="ctrl_shift_esc">⌘ Task-Mgr</button>
          <button type="button" data-mob-key="alt_tab">⌘ Alt+Tab</button>
          <button type="button" data-mob-key="home">🏠 Home</button>
          <button type="button" data-mob-key="back">⬅️ Zurück</button>
        </div>
        <aside class="sr-side">
          <div class="sr-tabs">
            <button type="button" data-tab="chat" class="active">💬 Chat <span id="sr-unread" class="sr-badge-unread" hidden>0</span></button>
            <button type="button" data-tab="shell">💻 Konsole</button>
            <button type="button" data-tab="info">ℹ️ Info</button>
          </div>
          <div id="sr-pane-chat" class="sr-pane active">
            <div id="sr-chat-log" class="sr-chat-log"></div>
            <form id="sr-chat-form" class="sr-chat-form">
              <input id="sr-chat-input" maxlength="2000" placeholder="Nachricht an Kunden …" autocomplete="off">
              <button type="submit">Senden</button>
            </form>
          </div>
          <div id="sr-pane-shell" class="sr-pane">
            <pre id="sr-term-log" class="sr-term-log">SAL Remote Konsole bereit.\nBefehl unten eingeben (PowerShell/CMD unter Windows, Bash unter Linux).\n</pre>
            <form id="sr-shell-form" class="sr-chat-form">
              <input id="sr-shell-input" maxlength="1000" placeholder="z. B. ipconfig /all oder uname -a" autocomplete="off">
              <button type="submit">Ausführen</button>
            </form>
          </div>
          <div id="sr-pane-info" class="sr-pane">
            <div id="sr-info-box" class="sr-info-box"></div>
          </div>
        </aside>
      </div>
    </section>

    <!-- Dashboard -->
    <div id="sr-dashboard" class="sr-grid">
      <div class="sr-cards">
        <section class="sr-card">
          <h3>🤝 Fremdgeräte &amp; Spontan-Support (ID)</h3>
          <p class="sr-muted">Verbinde dich per 9-stelliger Support-ID oder wähle unten ein verbundenes Fremdgerät bzw. eine Support-Anfrage.</p>
          <form id="sr-connect-form" class="sr-row">
            <input id="sr-code-input" class="sr-input sr-code-input" maxlength="14" placeholder="123 456 789" required>
            <button type="submit" class="sr-btn">Verbinden</button>
          </form>
          <div id="sr-attended-list" style="margin-top:12px"></div>
          <div id="sr-foreign-list" style="margin-top:12px"></div>
        </section>

        <section class="sr-card">
          <h3>⬇️ SAL Remote Client (SSO + Live-Chat)</h3>
          <p class="sr-muted">Hauptserver (<code>example.local</code>) und Backup (<code>example.local/RDP</code>) sind mit automatischem Failover vorkonfiguriert. Ohne Login für Spontan-Support nutzbar oder per <strong>SAL SSO</strong> anmelden.</p>
          <div class="sr-row">
            <a class="sr-btn" href="${apiBase}/download/windows">🪟 SAL-Remote.exe (Windows)</a>
            <a class="sr-btn sec" href="${apiBase}/download/android">📱 Android App (APK)</a>
            <a class="sr-btn sec" href="${apiBase}/download/linux">🐧 Linux-Client (.zip)</a>
          </div>
          <p class="sr-muted" style="margin:10px 0 0;font-size:.82rem">Direkt ausführbare Windows-EXE ohne Python-Installation.</p>
        </section>
      </div>

      <div class="sr-cards">
        <section class="sr-card">
          <div class="sr-row" style="justify-content:space-between;margin-bottom:8px">
            <h3 style="margin:0">🖥️ Eigene Geräte</h3>
            <input id="sr-device-filter" class="sr-input" placeholder="Eigene Geräte filtern …" style="min-width:180px">
          </div>
          <p class="sr-muted">Nur deine eigenen per SAL SSO oder Schlüssel verknüpften Geräte.</p>
          <form id="sr-add-device" class="sr-row" style="margin-bottom:12px">
            <input name="name" class="sr-input" maxlength="100" placeholder="z. B. Büro-PC oder Notebook" required style="flex:1;min-width:190px">
            <button type="submit" class="sr-btn">+ Eigenes Gerät</button>
          </form>
          <div id="sr-new-device-box" hidden style="background:#052e16;color:#dcfce7;border:1px solid #22c55e;border-radius:10px;padding:12px;margin-bottom:12px"></div>
          <div id="sr-devices-list"><p class="sr-muted">Lade eigene Geräte …</p></div>
        </section>

        <section class="sr-card">
          <h3>👥 Kontakte &amp; 💬 Live-Chat</h3>
          <div id="sr-contacts-list" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px"><span class="sr-muted">Lade Kontakte …</span></div>
          <div id="sr-team-chat-log" style="height:220px;overflow-y:auto;background:${inputBg};border:1px solid ${itemBorder};border-radius:10px;padding:10px;display:flex;flex-direction:column;gap:6px;margin-bottom:8px"></div>
          <form id="sr-team-chat-form" class="sr-row">
            <select id="sr-team-chat-to" class="sr-input" style="max-width:150px"><option value="Alle">An: Alle</option></select>
            <input id="sr-team-chat-input" class="sr-input" style="flex:1;min-width:140px" maxlength="1000" placeholder="Nachricht an Kontakt / Team …" autocomplete="off">
            <button type="submit" class="sr-btn">Senden</button>
          </form>
        </section>
      </div>
    </div>
  </div>`;

  const viewerEl = root.querySelector('#sr-viewer');
  const vbodyEl = root.querySelector('#sr-vbody');
  const dashboardEl = root.querySelector('#sr-dashboard');
  const vTitleEl = root.querySelector('#sr-vtitle');
  const statsEl = root.querySelector('#sr-stats');
  const monitorSelect = root.querySelector('#sr-monitor');
  const qualitySelect = root.querySelector('#sr-quality');
  const hotkeySelect = root.querySelector('#sr-hotkey');
  const scaleBtn = root.querySelector('#sr-scale');
  const viewOnlyBtn = root.querySelector('#sr-viewonly');
  const fileInput = root.querySelector('#sr-file-input');
  const stageEl = root.querySelector('#sr-stage');
  const canvas = root.querySelector('#sr-canvas');
  const ctx = canvas.getContext('2d');
  const overlayEl = root.querySelector('#sr-overlay');
  const mobKbdInput = root.querySelector('#sr-mob-kbd');
  const mobRClickBtn = root.querySelector('#sr-mob-btn-rclick');
  const mobChatBtn = root.querySelector('#sr-mob-btn-chat');
  const chatLogEl = root.querySelector('#sr-chat-log');
  const chatForm = root.querySelector('#sr-chat-form');
  const chatInput = root.querySelector('#sr-chat-input');
  const unreadEl = root.querySelector('#sr-unread');
  const termLogEl = root.querySelector('#sr-term-log');
  const shellForm = root.querySelector('#sr-shell-form');
  const shellInput = root.querySelector('#sr-shell-input');
  const infoBoxEl = root.querySelector('#sr-info-box');
  const devicesListEl = root.querySelector('#sr-devices-list');
  const foreignListEl = root.querySelector('#sr-foreign-list');
  const contactsListEl = root.querySelector('#sr-contacts-list');
  const teamChatLogEl = root.querySelector('#sr-team-chat-log');
  const teamChatFormEl = root.querySelector('#sr-team-chat-form');
  const teamChatInputEl = root.querySelector('#sr-team-chat-input');
  const teamChatToEl = root.querySelector('#sr-team-chat-to');
  const deviceFilterEl = root.querySelector('#sr-device-filter');
  const attendedListEl = root.querySelector('#sr-attended-list');
  const newDeviceBox = root.querySelector('#sr-new-device-box');

  let ws = null;
  let viewOnly = false;
  let lastMoveSent = 0;
  let activeTab = 'chat';
  let unreadCount = 0;
  let frameCount = 0;
  let fpsTimer = null;
  let lastDevices = [];
  let decodingFrame = false;

  // Sidebar tabs
  root.querySelectorAll('.sr-tabs button').forEach((btn) => {
    btn.onclick = () => {
      activeTab = btn.dataset.tab;
      root.querySelectorAll('.sr-tabs button').forEach((b) => b.classList.toggle('active', b === btn));
      root.querySelectorAll('.sr-pane').forEach((p) => p.classList.toggle('active', p.id === `sr-pane-${activeTab}`));
      if (activeTab === 'chat') {
        unreadCount = 0;
        unreadEl.hidden = true;
      }
    };
  });

  root.querySelector('#sr-toggle-side').onclick = () => {
    vbodyEl.classList.toggle('chat-hidden');
  };

  root.querySelector('#sr-copy-support').onclick = async () => {
    const link = `${primaryUrl}/RDP/support`;
    try {
      await navigator.clipboard.writeText(link);
      const btn = root.querySelector('#sr-copy-support');
      btn.textContent = '✓ Link kopiert!';
      setTimeout(() => { btn.textContent = '🔗 Kunden-Downloadlink kopieren'; }, 1800);
    } catch {
      prompt('Kunden-Downloadlink:', link);
    }
  };

  function appendChat(msg) {
    const kind = msg.sender === 'supporter' ? 'supporter' : (msg.sender === 'system' ? 'system' : 'client');
    const div = document.createElement('div');
    div.className = 'sr-msg ' + kind;
    if (kind !== 'system') {
      const head = document.createElement('small');
      head.textContent = `${msg.name || (kind === 'supporter' ? supporterName : 'Kunde')} · ${msg.time || ''}`;
      div.append(head);
    }
    const body = document.createElement('div');
    body.textContent = msg.text || '';
    div.append(body);
    chatLogEl.append(div);
    chatLogEl.scrollTop = chatLogEl.scrollHeight;
    if (kind === 'client' && (activeTab !== 'chat' || vbodyEl.classList.contains('chat-hidden'))) {
      unreadCount += 1;
      unreadEl.textContent = String(unreadCount);
      unreadEl.hidden = false;
    }
  }

  function renderSessionInfo(s) {
    const si = s.system_info || {};
    const rows = [
      ['Gerät', s.device_name || s.hostname || '—'],
      ['Hostname', s.hostname || '—'],
      ['Betriebssystem', s.os || '—'],
      ['PC-Benutzer', s.client_user || '—'],
      ['SAL SSO-Konto', s.sso_user || 'Spontan-Support'],
      ['IP-Adresse', s.remote_ip || '—'],
      ['Modus', s.unattended ? 'Unattended (SSO)' : 'Spontan-Support'],
      ['Remote-Konsole', s.shell_allowed ? 'Aktiviert' : 'Deaktiviert'],
      ['Client-Version', s.client_version || '—'],
      ['CPU / Kerne', si.cpu || '—'],
      ['Arbeitsspeicher', si.ram || '—'],
    ];
    infoBoxEl.innerHTML = rows.map(([k, v]) => `<div class="sr-info-row"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('');
  }

  function sendJson(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
    }
  }

  function canvasCoords(ev) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const x = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
    return { x, y };
  }

  function closeSession() {
    if (fpsTimer) { clearInterval(fpsTimer); fpsTimer = null; }
    if (ws) {
      try { ws.close(); } catch {}
      ws = null;
    }
    viewerEl.classList.remove('active');
    dashboardEl.style.display = '';
    statsEl.textContent = '';
    if (document.fullscreenElement === viewerEl) {
      document.exitFullscreen().catch(() => {});
    }
    loadOverview();
  }

  function connectSession(rawCode) {
    const code = String(rawCode || '').replace(/\D+/g, '');
    if (code.length !== 9) {
      alert('Bitte eine gültige 9-stellige Support-ID eingeben.');
      return;
    }
    if (ws) {
      try { ws.close(); } catch {}
    }

    chatLogEl.replaceChildren();
    termLogEl.textContent = 'SAL Remote Konsole bereit.\n';
    unreadCount = 0;
    unreadEl.hidden = true;
    frameCount = 0;
    overlayEl.textContent = `Verbinde mit ${code.slice(0, 3)} ${code.slice(3, 6)} ${code.slice(6)} …`;
    overlayEl.style.display = '';
    dashboardEl.style.display = 'none';
    viewerEl.classList.add('active');

    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${location.host}${wsBase}/viewer/${code}`);
    ws.binaryType = 'blob';

    if (fpsTimer) clearInterval(fpsTimer);
    fpsTimer = setInterval(() => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        statsEl.textContent = `${canvas.width}×${canvas.height} · ${frameCount} FPS`;
        frameCount = 0;
      }
    }, 1000);

    ws.onmessage = async (ev) => {
      if (ev.data instanceof Blob) {
        if (decodingFrame) return;
        decodingFrame = true;
        try {
          const bmp = await createImageBitmap(ev.data);
          if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          ctx.drawImage(bmp, 0, 0);
          bmp.close();
          frameCount += 1;
          overlayEl.style.display = 'none';
        } catch {}
        decodingFrame = false;
        return;
      }

      let data;
      try { data = JSON.parse(ev.data); } catch { return; }

      if (data.type === 'session_info') {
        const s = data.session || {};
        vTitleEl.textContent = `🖥️ ${s.device_name || s.hostname || 'PC'} (${s.os || 'Desktop'}) · ID ${s.code_formatted || code}`;
        updateMonitors(s.monitors || []);
        renderSessionInfo(s);
        for (const m of data.chat_history || []) appendChat(m);
        appendChat({ sender: 'system', text: `Verbunden mit ${s.device_name || s.hostname || code}` });
        sendJson({ type: 'request_frame' });
        stageEl.focus();
      } else if (data.type === 'monitors') {
        updateMonitors(data.monitors || []);
      } else if (data.type === 'chat' && data.message) {
        appendChat(data.message);
      } else if (data.type === 'control_state') {
        overlayEl.textContent = data.allowed ? '' : 'Kunde hat Fernsteuerung vorübergehend pausiert (Nur ansehen).';
        overlayEl.style.display = data.allowed ? 'none' : '';
      } else if (data.type === 'clipboard' && data.text) {
        navigator.clipboard?.writeText(data.text).catch(() => {});
        appendChat({ sender: 'system', text: '📋 Zwischenablage vom entfernten PC empfangen.' });
      } else if (data.type === 'shell_output') {
        termLogEl.textContent += (data.output || '') + '\n';
        termLogEl.scrollTop = termLogEl.scrollHeight;
      } else if (data.type === 'file_ack') {
        appendChat({ sender: 'system', text: data.ok ? `📁 Datei übertragen: ${data.path || data.filename}` : `⚠️ Dateiübertragung fehlgeschlagen: ${data.error || ''}` });
      } else if (data.type === 'capture_error') {
        overlayEl.textContent = `Bildschirmaufnahme-Hinweis: ${data.message || 'Kein Bild verfügbar'}`;
        overlayEl.style.display = '';
      } else if (data.type === 'error' || data.type === 'agent_disconnected' || data.type === 'access_denied') {
        overlayEl.textContent = data.message || 'Verbindung beendet.';
        overlayEl.style.display = '';
      }
    };

    ws.onclose = () => {
      if (viewerEl.classList.contains('active') && overlayEl.style.display === 'none') {
        overlayEl.textContent = 'Verbindung getrennt.';
        overlayEl.style.display = '';
      }
    };
  }

  function updateMonitors(monitors) {
    monitorSelect.replaceChildren();
    if (!monitors.length) {
      monitorSelect.append(new Option('Monitor 1', '1'));
      return;
    }
    for (const m of monitors) {
      monitorSelect.append(new Option(`Monitor ${m.index} (${m.width}×${m.height})`, String(m.index)));
    }
  }

  // Pointer & Keyboard events on canvas
  canvas.addEventListener('mousemove', (ev) => {
    if (viewOnly) return;
    const now = performance.now();
    if (now - lastMoveSent < 25) return;
    lastMoveSent = now;
    const pt = canvasCoords(ev);
    if (pt) sendJson({ type: 'mouse_move', x: pt.x, y: pt.y });
  });
  canvas.addEventListener('mousedown', (ev) => {
    stageEl.focus();
    if (viewOnly) return;
    ev.preventDefault();
    const pt = canvasCoords(ev);
    const btn = ev.button === 2 ? 'right' : (ev.button === 1 ? 'middle' : 'left');
    if (pt) sendJson({ type: 'mouse_down', x: pt.x, y: pt.y, button: btn });
  });
  canvas.addEventListener('mouseup', (ev) => {
    if (viewOnly) return;
    ev.preventDefault();
    const pt = canvasCoords(ev);
    const btn = ev.button === 2 ? 'right' : (ev.button === 1 ? 'middle' : 'left');
    if (pt) sendJson({ type: 'mouse_up', x: pt.x, y: pt.y, button: btn });
  });
  canvas.addEventListener('contextmenu', (ev) => ev.preventDefault());
  canvas.addEventListener('wheel', (ev) => {
    if (viewOnly) return;
    ev.preventDefault();
    sendJson({ type: 'mouse_wheel', dx: Math.sign(ev.deltaX), dy: -Math.sign(ev.deltaY) * 3 });
  }, { passive: false });

  // Touchscreen support on remote canvas (tap, long-press right-click, drag, two-finger scroll)
  let nextTapRightClick = false;
  let touchState = null;

  function touchCoords(t) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      x: Math.max(0, Math.min(1, (t.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (t.clientY - rect.top) / rect.height)),
    };
  }

  function clearLongPress() {
    if (touchState && touchState.lpTimer) {
      clearTimeout(touchState.lpTimer);
      touchState.lpTimer = null;
    }
  }

  canvas.addEventListener('touchstart', (ev) => {
    if (viewOnly) return;
    ev.preventDefault();
    if (ev.touches.length === 2) {
      clearLongPress();
      const midY = (ev.touches[0].clientY + ev.touches[1].clientY) / 2;
      const midX = (ev.touches[0].clientX + ev.touches[1].clientX) / 2;
      touchState = { mode: 'scroll', lastX: midX, lastY: midY, lpTimer: null };
      return;
    }
    if (ev.touches.length === 1) {
      const t = ev.touches[0];
      const pt = touchCoords(t);
      if (!pt) return;
      const st = {
        mode: 'tap',
        startX: t.clientX,
        startY: t.clientY,
        lastPt: pt,
        dragging: false,
        longPressed: false,
        lpTimer: null,
      };
      st.lpTimer = setTimeout(() => {
        if (!touchState || touchState !== st || st.dragging) return;
        st.longPressed = true;
        sendJson({ type: 'mouse_down', x: st.lastPt.x, y: st.lastPt.y, button: 'right' });
        sendJson({ type: 'mouse_up', x: st.lastPt.x, y: st.lastPt.y, button: 'right' });
      }, 550);
      touchState = st;
    }
  }, { passive: false });

  canvas.addEventListener('touchmove', (ev) => {
    if (viewOnly || !touchState) return;
    ev.preventDefault();
    if (ev.touches.length === 2 && touchState.mode === 'scroll') {
      const midY = (ev.touches[0].clientY + ev.touches[1].clientY) / 2;
      const midX = (ev.touches[0].clientX + ev.touches[1].clientX) / 2;
      const dy = midY - touchState.lastY;
      const dx = midX - touchState.lastX;
      if (Math.abs(dy) >= 8 || Math.abs(dx) >= 8) {
        sendJson({ type: 'mouse_wheel', dx: Math.round(dx / 12), dy: Math.round(dy / 10) });
        touchState.lastY = midY;
        touchState.lastX = midX;
      }
      return;
    }
    if (ev.touches.length === 1 && touchState.mode === 'tap' && !touchState.longPressed) {
      const t = ev.touches[0];
      const pt = touchCoords(t);
      if (!pt) return;
      const dist = Math.hypot(t.clientX - touchState.startX, t.clientY - touchState.startY);
      if (!touchState.dragging && dist > 10) {
        clearLongPress();
        touchState.dragging = true;
        sendJson({ type: 'mouse_down', x: touchState.lastPt.x, y: touchState.lastPt.y, button: 'left' });
      }
      touchState.lastPt = pt;
      if (touchState.dragging) {
        const now = performance.now();
        if (now - lastMoveSent >= 25) {
          lastMoveSent = now;
          sendJson({ type: 'mouse_move', x: pt.x, y: pt.y });
        }
      }
    }
  }, { passive: false });

  canvas.addEventListener('touchend', (ev) => {
    if (viewOnly || !touchState) return;
    ev.preventDefault();
    clearLongPress();
    const st = touchState;
    if (ev.touches.length === 0) {
      touchState = null;
      if (st.mode === 'tap' && !st.longPressed) {
        if (st.dragging) {
          sendJson({ type: 'mouse_up', x: st.lastPt.x, y: st.lastPt.y, button: 'left' });
        } else {
          const btn = nextTapRightClick ? 'right' : 'left';
          if (nextTapRightClick) {
            nextTapRightClick = false;
            mobRClickBtn?.classList.remove('active');
          }
          sendJson({ type: 'mouse_down', x: st.lastPt.x, y: st.lastPt.y, button: btn });
          sendJson({ type: 'mouse_up', x: st.lastPt.x, y: st.lastPt.y, button: btn });
        }
      }
    }
  }, { passive: false });

  canvas.addEventListener('touchcancel', () => {
    clearLongPress();
    if (touchState && touchState.dragging) {
      sendJson({ type: 'mouse_up', x: touchState.lastPt.x, y: touchState.lastPt.y, button: 'left' });
    }
    touchState = null;
  });

  // Mobile toolbar handlers
  root.querySelector('#sr-mob-btn-kbd')?.addEventListener('click', () => {
    if (!mobKbdInput) return;
    mobKbdInput.value = '';
    mobKbdInput.focus();
  });
  mobKbdInput?.addEventListener('input', () => {
    if (viewOnly) { mobKbdInput.value = ''; return; }
    const val = mobKbdInput.value;
    if (val) {
      sendJson({ type: 'text_input', text: val });
      mobKbdInput.value = '';
    }
  });
  mobKbdInput?.addEventListener('keydown', (ev) => {
    if (viewOnly) return;
    if (ev.key === 'Backspace' || ev.key === 'Enter' || ev.key === 'Escape' || ev.key === 'Tab') {
      ev.preventDefault();
      sendJson({ type: 'key_down', key: ev.key, code: ev.code || ev.key, ctrl: false, alt: false, shift: false, meta: false });
      sendJson({ type: 'key_up', key: ev.key, code: ev.code || ev.key });
    }
  });
  mobRClickBtn?.addEventListener('click', () => {
    nextTapRightClick = !nextTapRightClick;
    mobRClickBtn.classList.toggle('active', nextTapRightClick);
  });
  mobChatBtn?.addEventListener('click', () => {
    const hidden = vbodyEl.classList.contains('chat-hidden');
    if (hidden) {
      vbodyEl.classList.remove('chat-hidden');
      root.querySelector('.sr-tabs button[data-tab="chat"]')?.click();
    } else if (activeTab !== 'chat') {
      root.querySelector('.sr-tabs button[data-tab="chat"]')?.click();
    } else {
      vbodyEl.classList.add('chat-hidden');
    }
  });
  root.querySelectorAll('[data-mob-key]').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (viewOnly) return;
      const k = btn.dataset.mobKey;
      if (k === 'ctrl_shift_esc' || k === 'alt_tab') {
        sendJson({ type: 'hotkey', combo: k });
      } else if (k === 'home') {
        sendJson({ type: 'hotkey', combo: 'win_d' });
      } else if (k === 'back') {
        sendJson({ type: 'key_down', key: 'BrowserBack', code: 'BrowserBack', ctrl: false, alt: false, shift: false, meta: false });
        sendJson({ type: 'key_up', key: 'BrowserBack', code: 'BrowserBack' });
      }
    });
  });

  stageEl.addEventListener('keydown', (ev) => {
    if (viewOnly || document.activeElement === chatInput || document.activeElement === shellInput) return;
    ev.preventDefault();
    // Send printable non-ASCII / dead-key characters directly via text_input for reliable German layout support
    if (ev.key && ev.key.length === 1 && !ev.ctrlKey && !ev.altKey && !ev.metaKey && ev.key.charCodeAt(0) > 127) {
      sendJson({ type: 'text_input', text: ev.key });
      return;
    }
    sendJson({ type: 'key_down', key: ev.key, code: ev.code, ctrl: ev.ctrlKey, alt: ev.altKey, shift: ev.shiftKey, meta: ev.metaKey });
  });
  stageEl.addEventListener('keyup', (ev) => {
    if (viewOnly || document.activeElement === chatInput || document.activeElement === shellInput) return;
    ev.preventDefault();
    if (ev.key && ev.key.length === 1 && !ev.ctrlKey && !ev.altKey && !ev.metaKey && ev.key.charCodeAt(0) > 127) {
      return;
    }
    sendJson({ type: 'key_up', key: ev.key, code: ev.code });
  });

  // Toolbar controls
  monitorSelect.onchange = () => sendJson({ type: 'select_monitor', monitor: Number(monitorSelect.value) || 1 });
  qualitySelect.onchange = () => {
    const presets = {
      low: { quality: 45, fps: 6, max_width: 1280 },
      med: { quality: 65, fps: 12, max_width: 1600 },
      high: { quality: 80, fps: 16, max_width: 1920 },
      ultra: { quality: 90, fps: 20, max_width: 2560 },
    };
    sendJson({ type: 'set_quality', ...(presets[qualitySelect.value] || presets.med) });
  };
  hotkeySelect.onchange = () => {
    if (hotkeySelect.value) {
      sendJson({ type: 'hotkey', combo: hotkeySelect.value });
      hotkeySelect.value = '';
      stageEl.focus();
    }
  };
  scaleBtn.onclick = () => {
    const orig = stageEl.classList.toggle('orig');
    scaleBtn.textContent = orig ? '🔍 1:1 Original' : '🔍 Einpassen';
  };
  viewOnlyBtn.onclick = () => {
    viewOnly = !viewOnly;
    viewOnlyBtn.textContent = viewOnly ? '👁️ Nur ansehen' : '🖱️ Steuerung: AN';
    viewOnlyBtn.classList.toggle('active', !viewOnly);
  };
  root.querySelector('#sr-send-clip').onclick = async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        sendJson({ type: 'clipboard', text });
        appendChat({ sender: 'system', text: '📋 Zwischenablage an PC gesendet.' });
      }
    } catch {
      const manual = prompt('Text an entfernte Zwischenablage senden:');
      if (manual) sendJson({ type: 'clipboard', text: manual });
    }
  };
  root.querySelector('#sr-send-file').onclick = () => fileInput.click();
  fileInput.onchange = () => {
    const file = fileInput.files?.[0];
    fileInput.value = '';
    if (!file) return;
    if (file.size > 15 * 1024 * 1024) {
      alert('Maximale Dateigröße für Direktübertragung: 15 MB.');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const b64 = String(reader.result || '').split(',')[1] || '';
      sendJson({ type: 'file_upload', filename: file.name, data_b64: b64 });
      appendChat({ sender: 'system', text: `📤 Sende Datei „${file.name}“ (${Math.round(file.size / 1024)} KB) …` });
    };
    reader.readAsDataURL(file);
  };
  root.querySelector('#sr-fullscreen').onclick = () => {
    if (document.fullscreenElement === viewerEl) document.exitFullscreen();
    else viewerEl.requestFullscreen?.();
  };
  root.querySelector('#sr-disconnect').onclick = closeSession;

  chatForm.onsubmit = (ev) => {
    ev.preventDefault();
    const text = chatInput.value.trim();
    if (!text) return;
    sendJson({ type: 'chat', text });
    chatInput.value = '';
  };

  shellForm.onsubmit = (ev) => {
    ev.preventDefault();
    const cmd = shellInput.value.trim();
    if (!cmd) return;
    termLogEl.textContent += `\n$ ${cmd}\n`;
    termLogEl.scrollTop = termLogEl.scrollHeight;
    sendJson({ type: 'shell_exec', command: cmd });
    shellInput.value = '';
  };

  root.querySelector('#sr-connect-form').onsubmit = (ev) => {
    ev.preventDefault();
    connectSession(root.querySelector('#sr-code-input').value);
  };

  // Device management
  root.querySelector('#sr-add-device').onsubmit = async (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.currentTarget);
    const res = await fetch(`${apiBase}/api/devices`, { method: 'POST', body: fd, credentials: 'same-origin' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { alert(data.detail || 'Gerät konnte nicht erstellt werden.'); return; }
    ev.currentTarget.reset();
    const dk = encodeURIComponent(data.device_key);
    newDeviceBox.hidden = false;
    newDeviceBox.innerHTML = `
      <strong>Gerät „${esc(data.device.name)}“ angelegt!</strong>
      <p style="margin:6px 0">Lade direkt das vorkonfigurierte Paket mit eingebettetem Geräte-Schlüssel herunter:</p>
      <div class="sr-row">
        <a class="sr-btn" href="${apiBase}/download/windows?device_key=${dk}">🪟 Windows-Paket (mit Schlüssel)</a>
        <a class="sr-btn sec" href="${apiBase}/download/linux?device_key=${dk}">🐧 Linux-Paket (mit Schlüssel)</a>
      </div>
      <p style="margin:8px 0 0;font-size:.82rem">Geräte-Schlüssel (nur jetzt sichtbar): <code>${esc(data.device_key)}</code></p>
    `;
    loadOverview();
  };

  function renderDevices() {
    const q = (deviceFilterEl.value || '').trim().toLowerCase();
    const filtered = lastDevices.filter((d) =>
      !q || `${d.name} ${d.last_hostname} ${d.last_os} ${d.sso_user} ${d.remote_ip}`.toLowerCase().includes(q)
    );
    devicesListEl.replaceChildren();
    if (!filtered.length) {
      devicesListEl.innerHTML = `<p class="sr-muted">${lastDevices.length ? 'Keine passenden Geräte gefunden.' : 'Noch keine dauerhaften Geräte angelegt. Melde dich im Client per SAL SSO an oder lege oben ein Gerät an.'}</p>`;
      return;
    }
    for (const d of filtered) {
      const row = document.createElement('div');
      row.className = 'sr-dev';
      const info = document.createElement('div');
      const ssoBadge = d.sso_user ? `<span class="sr-tag">SSO: ${esc(d.sso_user)}</span>` : '';
      info.innerHTML = `<span class="sr-dot ${d.online ? 'on' : ''}"></span><strong>${esc(d.name)}</strong>${ssoBadge}`
        + `<div style="font-size:.82rem;color:${textMuted};margin-top:2px">${d.online ? 'Online' : 'Offline'}${d.last_hostname ? ' · ' + esc(d.last_hostname) : ''}${d.last_os ? ' (' + esc(d.last_os) + ')' : ''}${d.remote_ip ? ' · ' + esc(d.remote_ip) : ''}</div>`;
      const actions = document.createElement('div');
      actions.className = 'sr-row';
      if (d.online && d.session_code) {
        const cbtn = document.createElement('button');
        cbtn.type = 'button';
        cbtn.className = 'sr-btn';
        cbtn.textContent = '🖥️ Fernwarten';
        cbtn.onclick = () => connectSession(d.session_code);
        actions.append(cbtn);
      }
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'sr-btn sec';
      del.textContent = 'Entfernen';
      del.style.color = '#ef4444';
      del.onclick = async () => {
        if (!confirm(`Gerät „${d.name}“ entfernen?`)) return;
        await fetch(`${apiBase}/api/devices/` + encodeURIComponent(d.id), { method: 'DELETE', credentials: 'same-origin' });
        loadOverview();
      };
      actions.append(del);
      row.append(info, actions);
      devicesListEl.append(row);
    }
  }

  deviceFilterEl.oninput = renderDevices;

  async function loadOverview() {
    if (viewerEl.classList.contains('active')) return;
    try {
      const res = await fetch(`${apiBase}/api/overview`, { credentials: 'same-origin' });
      if (!res.ok) return;
      const data = await res.json();

      attendedListEl.replaceChildren();
      if (data.attended_sessions?.length) {
        const label = document.createElement('small');
        label.style.color = textMuted;
        label.textContent = 'Aktuell wartende Spontan-Sitzungen:';
        attendedListEl.append(label);
        for (const s of data.attended_sessions) {
          const row = document.createElement('div');
          row.className = 'sr-dev';
          row.innerHTML = `<div><span class="sr-dot on"></span><strong>${esc(s.code_formatted)}</strong> · ${esc(s.hostname)} <small style="color:${textMuted}">(${esc(s.os)})</small></div>`;
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'sr-btn';
          btn.textContent = 'Verbinden';
          btn.onclick = () => connectSession(s.code);
          row.append(btn);
          attendedListEl.append(row);
        }
      }

      lastDevices = data.own_devices || data.devices || [];
      renderDevices();

      if (foreignListEl) {
        foreignListEl.replaceChildren();
        const fDevs = data.foreign_devices || [];
        const sReqs = data.support_requests || [];
        if (fDevs.length) {
          const h = document.createElement('small');
          h.style.color = textMuted;
          h.textContent = 'Online Fremdgeräte:';
          foreignListEl.append(h);
          for (const fd of fDevs) {
            const row = document.createElement('div');
            row.className = 'sr-dev';
            row.innerHTML = `<div><span class="sr-dot on"></span><strong>${esc(fd.name)}</strong><span class="sr-tag">${esc(fd.owner_name || 'Fremd')}</span><div style="font-size:.8rem;color:${textMuted}">${esc(fd.last_hostname || '')} ${fd.last_os ? '(' + esc(fd.last_os) + ')' : ''}</div></div>`;
            if (fd.session_code) {
              const b = document.createElement('button');
              b.type = 'button'; b.className = 'sr-btn'; b.textContent = '🖥️ Fernwarten';
              b.onclick = () => connectSession(fd.session_code);
              row.append(b);
            }
            foreignListEl.append(row);
          }
        }
        if (sReqs.length) {
          const h2 = document.createElement('small');
          h2.style.color = textMuted;
          h2.textContent = 'Offene Support-Anfragen (ohne Login):';
          foreignListEl.append(h2);
          for (const rq of sReqs.slice(0, 6)) {
            const row = document.createElement('div');
            row.className = 'sr-dev';
            row.innerHTML = `<div><strong>🎫 ${esc(rq.code_formatted)}</strong> · ${esc(rq.name)} <small style="color:${textMuted}">(${esc(rq.created_at)})</small>${rq.message ? `<div style="font-size:.82rem;color:${textMuted}">${esc(rq.message)}</div>` : ''}</div>`;
            foreignListEl.append(row);
          }
        }
      }

      if (contactsListEl && Array.isArray(data.contacts)) {
        contactsListEl.innerHTML = data.contacts.length
          ? data.contacts.map((c) => `<button type="button" class="sr-pill" data-ct="${esc(c.display_name)}">👤 ${esc(c.display_name)}</button>`).join('')
          : '<span class="sr-muted">Keine weiteren Kontakte gefunden.</span>';
        if (teamChatToEl) {
          const curTo = teamChatToEl.value;
          teamChatToEl.innerHTML = '<option value="Alle">An: Alle</option>' + data.contacts.map((c) => `<option value="${esc(c.display_name)}">An: ${esc(c.display_name)}</option>`).join('');
          if (curTo) teamChatToEl.value = curTo;
        }
        contactsListEl.querySelectorAll('[data-ct]').forEach((b) => {
          b.onclick = () => {
            if (teamChatToEl) teamChatToEl.value = b.dataset.ct;
            if (teamChatInputEl) teamChatInputEl.focus();
          };
        });
      }

      if (teamChatLogEl) {
        const cr = await fetch(`${apiBase}/api/contacts-chat`, { credentials: 'same-origin' });
        if (cr.ok) {
          const cd = await cr.json();
          const msgs = cd.messages || [];
          teamChatLogEl.innerHTML = msgs.length
            ? msgs.map((m) => `<div class="sr-msg ${m.from_name === supporterName ? 'supporter' : 'client'}"><small>${esc(m.from_name)} → ${esc(m.to)} · ${esc(m.time)}</small><div>${esc(m.text)}</div></div>`).join('')
            : '<div class="sr-muted" style="text-align:center;margin:auto">Noch keine Nachrichten im Kontakt-Chat.</div>';
          teamChatLogEl.scrollTop = teamChatLogEl.scrollHeight;
        }
      }
    } catch {}
  }

  if (teamChatFormEl) {
    teamChatFormEl.onsubmit = async (ev) => {
      ev.preventDefault();
      const txt = (teamChatInputEl.value || '').trim();
      if (!txt) return;
      teamChatInputEl.value = '';
      await fetch(`${apiBase}/api/contacts-chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ text: txt, to: teamChatToEl ? teamChatToEl.value : 'Alle' }),
      });
      loadOverview();
    };
  }

  loadOverview();
  setInterval(loadOverview, 5000);
})();
