(() => {
  const el = id => document.getElementById(id);
  let api, queueTimer, generation = 0, accounts = [], selected = '', number = '';
  let activeCall = null; // { accountId, number, callId, channel, status, error, telUri, dialing, incoming, muted, speaker, minimized, showKeypad, startedAt }
  let sipUA = null, sipSession = null, sipAccountId = '', sipDomain = '', sipExt = '', sipStatusText = '', autoAnswerNext = false;
  let callTimer = null;
  const seen = new Map();

  const RTC_CALL_OPTS = {
    mediaConstraints: {
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false,
    },
    pcConfig: {
      iceServers: [
        { urls: ['stun:stun.l.google.com:19302', 'stun:stun1.l.google.com:19302'] },
      ],
    },
  };

  function getRemoteAudioEl() {
    let aud = el('salGlobalRemoteAudio');
    if (!aud) {
      aud = document.createElement('audio');
      aud.id = 'salGlobalRemoteAudio';
      aud.autoplay = true;
      aud.playsInline = true;
      aud.setAttribute('playsinline', '');
      aud.style.display = 'none';
      document.body.appendChild(aud);
    }
    aud.muted = false;
    aud.volume = 1.0;
    return aud;
  }

  function androidAudio(method, arg) {
    try {
      if (window.SalAndroidAudio && typeof window.SalAndroidAudio[method] === 'function') {
        return arg === undefined ? window.SalAndroidAudio[method]() : window.SalAndroidAudio[method](arg);
      }
    } catch (_) {}
    return false;
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
  }

  function stopCallTimer() {
    if (callTimer) { clearInterval(callTimer); callTimer = null; }
  }

  function startCallTimer() {
    stopCallTimer();
    callTimer = setInterval(() => {
      if (!activeCall || !activeCall.startedAt) return;
      const sec = (Date.now() - activeCall.startedAt) / 1000;
      const tEl = el('spTimer');
      if (tEl) tEl.textContent = formatDuration(sec);
      const mEl = el('spMiniTimer');
      if (mEl) mEl.textContent = formatDuration(sec);
    }, 1000);
  }

  function stopSip() {
    autoAnswerNext = false;
    stopCallTimer();
    androidAudio('setCallActive', false);
    try { if (sipSession) sipSession.terminate(); } catch (_) {}
    try { if (sipUA) sipUA.stop(); } catch (_) {}
    sipSession = null;
    sipUA = null;
    sipAccountId = '';
    sipDomain = '';
    sipExt = '';
    sipStatusText = '';
    const aud = el('salGlobalRemoteAudio');
    if (aud) aud.srcObject = null;
  }

  function updateSipBadge(text) {
    sipStatusText = text;
    const badge = el('phoneSipStatus');
    if (badge) badge.textContent = text;
  }

  function attachSipAudio(pc) {
    if (!pc) return;
    const play = track => {
      if (track && track.kind === 'audio') {
        const aud = getRemoteAudioEl();
        const stream = new MediaStream([track]);
        aud.srcObject = stream;
        aud.play().catch(() => {});
      }
    };
    pc.addEventListener('track', e => {
      if (e.streams && e.streams[0]) {
        const aud = getRemoteAudioEl();
        aud.srcObject = e.streams[0];
        aud.play().catch(() => {});
      } else {
        play(e.track);
      }
    });
    if (pc.getReceivers) pc.getReceivers().forEach(r => play(r.track));
  }

  async function connectSipSoftphone(a, g) {
    if (!a || !window.JsSIP) {
      updateSipBadge(a ? 'ℹ️ Softphone-Bibliothek nicht geladen' : '');
      return;
    }
    if (sipUA && sipAccountId === a.id && sipUA.isConnected()) {
      updateSipBadge(sipUA.isRegistered() ? `🟢 SIP bereit (${sipExt})` : '🟡 SIP verbindet …');
      return;
    }
    stopSip();
    updateSipBadge('🟡 SIP verbindet …');
    try {
      const s = await api('/api/phone/accounts/' + a.id + '/session');
      if (!active(g)) return;
      const pbxUrl = new URL(a.url);
      const wsUrl = s.ws_url || ('wss://' + pbxUrl.host + '/ws');
      const domain = s.sip_domain || pbxUrl.hostname;
      if (!s.extension || !s.password) {
        updateSipBadge('⚠️ SIP-Zugangsdaten fehlen');
        return;
      }
      sipAccountId = a.id;
      sipDomain = domain;
      sipExt = String(s.extension);
      const socket = new window.JsSIP.WebSocketInterface(wsUrl);
      sipUA = new window.JsSIP.UA({
        sockets: [socket],
        uri: 'sip:' + sipExt + '@' + domain,
        password: s.password,
        session_timers: false,
      });
      sipUA.on('registered', () => updateSipBadge(`🟢 SIP bereit (${sipExt})`));
      sipUA.on('connecting', () => updateSipBadge('🟡 SIP verbindet …'));
      sipUA.on('disconnected', () => updateSipBadge('🔴 SIP getrennt'));
      sipUA.on('registrationFailed', () => updateSipBadge('🔴 SIP-Anmeldung fehlgeschlagen'));
      sipUA.on('newRTCSession', ({ session: sess }) => {
        if (sipSession && sipSession !== sess) {
          try { sess.terminate(); } catch (_) {}
          return;
        }
        sipSession = sess;
        const incoming = sess.direction === 'incoming';
        const peer = (sess.remote_identity && sess.remote_identity.uri && sess.remote_identity.uri.user) || number || 'Unbekannt';
        sess.on('peerconnection', e => attachSipAudio(e.peerconnection));
        attachSipAudio(sess.connection);
        sess.on('confirmed', () => {
          androidAudio('setCallActive', true);
          const aud = getRemoteAudioEl();
          aud.play().catch(() => {});
          activeCall = {
            ...(activeCall || {}),
            accountId: a.id,
            number: peer,
            status: `Verbunden · Nebenstelle ${sipExt}`,
            error: '',
            dialing: false,
            incoming: false,
            muted: false,
            speaker: Boolean(androidAudio('isSpeaker')),
            startedAt: Date.now(),
          };
          startCallTimer();
          renderCallBanner();
        });
        const finish = e => {
          sipSession = null;
          autoAnswerNext = false;
          stopCallTimer();
          androidAudio('setCallActive', false);
          const aud = el('salGlobalRemoteAudio');
          if (aud) aud.srcObject = null;
          const cause = (e && e.cause) ? (' (' + e.cause + ')') : '';
          if (activeCall) {
            activeCall = { ...activeCall, dialing: false, incoming: false, startedAt: 0, status: 'Gespräch beendet' + cause };
            renderCallBanner();
            setTimeout(() => {
              if (!sipSession && activeCall && !activeCall.dialing && !activeCall.incoming && !activeCall.error) {
                activeCall = null;
                renderCallBanner();
              }
            }, 2200);
          }
        };
        sess.on('ended', finish);
        sess.on('failed', finish);
        if (incoming) {
          if (autoAnswerNext) {
            autoAnswerNext = false;
            androidAudio('setCallActive', true);
            activeCall = { accountId: a.id, number: peer, callId: '', channel: '', status: `Übernehme Gespräch mit ${peer} …`, error: '', telUri: '', dialing: true, incoming: false, muted: false, speaker: false, minimized: false, showKeypad: false };
            renderCallBanner();
            try { sess.answer(RTC_CALL_OPTS); } catch (err) {
              activeCall = { ...activeCall, error: 'Mikrofonzugriff fehlgeschlagen: ' + err.message, dialing: false };
              renderCallBanner();
            }
          } else {
            activeCall = { accountId: a.id, number: peer, callId: '', channel: '', status: 'Eingehender Anruf über SAL PBX', error: '', telUri: '', dialing: false, incoming: true, muted: false, speaker: false, minimized: false, showKeypad: false };
            renderCallBanner();
          }
        }
      });
      sipUA.start();
    } catch (e) {
      if (active(g)) updateSipBadge('⚠️ SIP nicht verfügbar');
    }
  }

  const stage = () => el('phoneStage');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const active = g => g === generation && !stage().hidden;
  const cleanNum = raw => {
    const c = String(raw || '').replace(/[^+0-9*#]/g, '');
    if (!c.includes('+')) return c;
    return (c.startsWith('+') ? '+' : '') + c.replace(/\+/g, '');
  };

  function close() {
    stopSip();
    seen.clear();
    clearInterval(queueTimer);
    generation++;
    accounts = [];
    selected = '';
    number = '';
    activeCall = null;
    stage().hidden = true;
    stage().replaceChildren();
  }

  function sidebar() {
    if (stage().hidden) return;
    el('sidebarHeading').textContent = 'Telefon';
    for (const id of ['activeSpaceBar', 'sidebarFilterPills', 'statusStrip', 'totalUnreadBadge']) {
      if (el(id)) el(id).hidden = true;
    }
    const list = el('chatList');
    list.replaceChildren();
    for (const a of accounts) {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;gap:4px;align-items:center;margin-bottom:4px';
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn-secondary' + (a.id === selected ? ' is-active' : '');
      b.style.flex = '1';
      b.style.textAlign = 'left';
      b.textContent = a.label;
      b.onclick = () => { selected = a.id; sidebar(); render(); };
      const eb = document.createElement('button');
      eb.type = 'button';
      eb.className = 'btn-secondary';
      eb.title = 'Konto bearbeiten';
      eb.textContent = '✎';
      eb.onclick = () => { selected = a.id; sidebar(); render(); form(a); };
      const dbBtn = document.createElement('button');
      dbBtn.type = 'button';
      dbBtn.className = 'btn-secondary';
      dbBtn.title = 'Konto löschen';
      dbBtn.textContent = '🗑';
      dbBtn.onclick = async () => {
        if (!confirm(`Telefonkonto „${a.label}“ wirklich löschen?`)) return;
        try {
          await api('/api/phone/accounts/' + a.id, { method: 'DELETE' });
          await open(api);
        } catch (e) {
          alert(e.message);
        }
      };
      row.append(b, eb, dbBtn);
      list.append(row);
    }
  }

  async function open(fn) {
    close();
    api = fn;
    stage().hidden = false;
    stage().innerHTML = '<div class="phone-loading">Telefonkonten werden geladen …</div>';
    const g = generation;
    try {
      const r = await api('/api/phone/accounts');
      if (!active(g)) return;
      accounts = r.accounts || [];
      selected = accounts[0]?.id || '';
      sidebar();
      render();
    } catch (e) {
      if (active(g)) stage().innerHTML = `<div class="phone-error">${esc(e.message)}</div>`;
    }
  }

  function getSoftphoneOverlay() {
    let ov = el('salSoftphoneOverlay');
    if (!ov) {
      ov = document.createElement('div');
      ov.id = 'salSoftphoneOverlay';
      ov.hidden = true;
      document.body.appendChild(ov);
    }
    return ov;
  }

  function renderCallBanner() {
    const oldBox = el('phoneCallBanner');
    if (oldBox) { oldBox.hidden = true; oldBox.replaceChildren(); }
    const ov = getSoftphoneOverlay();
    if (!activeCall) {
      ov.hidden = true;
      ov.replaceChildren();
      return;
    }
    const c = activeCall;
    const isLive = !c.error && !c.incoming && !c.dialing && Boolean(c.startedAt);
    const durTxt = c.startedAt ? formatDuration((Date.now() - c.startedAt) / 1000) : '';
    ov.hidden = false;

    if (c.minimized) {
      ov.className = 'sal-sp-mini';
      ov.innerHTML = `
        <button type="button" class="sal-sp-mini-expand" id="spExpandBtn">
          <span>${c.error ? '⚠️' : isLive ? '🟢' : '📞'} ${esc(c.number)}</span>
          <strong id="spMiniTimer">${esc(durTxt || c.status || '')}</strong>
        </button>
        ${!c.error ? `<button type="button" class="sal-sp-mini-hang" id="phoneHangupBtn">📵 Auflegen</button>` : `<button type="button" class="sal-sp-mini-hang" id="phoneDismissCallBtn">✕</button>`}
      `;
    } else {
      ov.className = 'sal-sp-full';
      const dtmfHtml = c.showKeypad ? `
        <div class="sal-sp-dtmf">
          ${['1','2','3','4','5','6','7','8','9','*','0','#'].map(d => `<button type="button" data-sp-dtmf="${d}">${d}</button>`).join('')}
        </div>
      ` : '';
      ov.innerHTML = `
        <div class="sal-sp-card">
          <div class="sal-sp-top">
            <span class="sal-sp-pill">${c.error ? '⚠️ Fehler' : c.incoming ? '📲 Eingehend' : c.dialing ? '📞 Verbinde …' : isLive ? '🟢 Aktiv' : '☎ Beendet'}</span>
            ${!c.error ? `<button type="button" class="sal-sp-min-btn" id="spMinBtn">▼ Minimieren</button>` : `<button type="button" class="sal-sp-min-btn" id="phoneDismissCallBtn">✕ Schließen</button>`}
          </div>
          <div class="sal-sp-avatar">${esc((c.number || '?').slice(0, 2))}</div>
          <h2 class="sal-sp-number">${esc(c.number)}</h2>
          <div class="sal-sp-status">${esc(c.error || c.status || '')}</div>
          <div class="sal-sp-timer" id="spTimer">${esc(durTxt)}</div>
          ${dtmfHtml}
          ${!c.error && !c.incoming ? `
            <div class="sal-sp-controls">
              <button type="button" class="sal-sp-btn ${c.muted ? 'is-on' : ''}" id="phoneMuteBtn">
                <span class="ico">${c.muted ? '🔇' : '🎙️'}</span>
                <small>${c.muted ? 'Stumm' : 'Mikrofon'}</small>
              </button>
              <button type="button" class="sal-sp-btn ${c.speaker ? 'is-on' : ''}" id="phoneSpeakerBtn">
                <span class="ico">${c.speaker ? '🔊' : '📱'}</span>
                <small>${c.speaker ? 'Lautsprecher' : 'Hörer'}</small>
              </button>
              <button type="button" class="sal-sp-btn ${c.showKeypad ? 'is-on' : ''}" id="phoneKeypadBtn">
                <span class="ico">⌨️</span>
                <small>Tasten</small>
              </button>
            </div>
          ` : ''}
          <div class="sal-sp-main-actions">
            ${c.incoming && sipSession ? `<button type="button" class="sal-sp-answer" id="phoneAnswerBtn">📞 Abheben</button>` : ''}
            ${c.telUri && c.error ? `<a class="sal-sp-answer" href="${esc(c.telUri)}">📱 Über Handy anrufen</a>` : ''}
            ${!c.error ? `<button type="button" class="sal-sp-hangup" id="phoneHangupBtn">📵 Auflegen</button>` : `<button type="button" class="sal-sp-hangup" id="phoneDismissCallBtn2">Schließen</button>`}
          </div>
        </div>
      `;
    }

    el('spMinBtn')?.addEventListener('click', () => { activeCall = { ...c, minimized: true }; renderCallBanner(); });
    el('spExpandBtn')?.addEventListener('click', () => { activeCall = { ...c, minimized: false }; renderCallBanner(); });

    ov.querySelectorAll('[data-sp-dtmf]').forEach(b => {
      b.onclick = () => {
        try { sipSession?.sendDTMF(b.dataset.spDtmf); } catch (_) {}
      };
    });

    const ansBtn = el('phoneAnswerBtn');
    if (ansBtn && sipSession) {
      ansBtn.onclick = () => {
        try {
          androidAudio('setCallActive', true);
          sipSession.answer(RTC_CALL_OPTS);
          activeCall = { ...c, incoming: false, dialing: false, status: 'Verbunden …' };
          renderCallBanner();
        } catch (err) {
          activeCall = { ...c, error: 'Mikrofonzugriff fehlgeschlagen: ' + err.message, incoming: false };
          renderCallBanner();
        }
      };
    }
    const muteBtn = el('phoneMuteBtn');
    if (muteBtn) {
      muteBtn.onclick = () => {
        const nextMuted = !c.muted;
        if (sipSession) {
          if (nextMuted) sipSession.mute({ audio: true });
          else sipSession.unmute({ audio: true });
        }
        androidAudio('setMuted', nextMuted);
        activeCall = { ...c, muted: nextMuted };
        renderCallBanner();
      };
    }
    const spkBtn = el('phoneSpeakerBtn');
    if (spkBtn) {
      spkBtn.onclick = () => {
        const nextSpk = !c.speaker;
        androidAudio('setSpeaker', nextSpk);
        activeCall = { ...c, speaker: nextSpk };
        renderCallBanner();
      };
    }
    const kpBtn = el('phoneKeypadBtn');
    if (kpBtn) {
      kpBtn.onclick = () => {
        activeCall = { ...c, showKeypad: !c.showKeypad };
        renderCallBanner();
      };
    }
    const hangBtn = el('phoneHangupBtn');
    if (hangBtn) {
      hangBtn.onclick = async () => {
        hangBtn.disabled = true;
        hangBtn.textContent = 'Beende …';
        stopCallTimer();
        androidAudio('setCallActive', false);
        if (sipSession) {
          try { sipSession.terminate(); } catch (_) {}
          sipSession = null;
          activeCall = null;
          renderCallBanner();
          return;
        }
        if (c.accountId) {
          try {
            await api('/api/phone/accounts/' + c.accountId + '/hangup', {
              method: 'POST',
              body: { call_id: c.callId || '', channel: c.channel || '' },
            });
          } catch (_) {}
        }
        activeCall = null;
        renderCallBanner();
      };
    }
    const dismiss = () => { stopCallTimer(); androidAudio('setCallActive', false); activeCall = null; renderCallBanner(); };
    el('phoneDismissCallBtn')?.addEventListener('click', dismiss);
    el('phoneDismissCallBtn2')?.addEventListener('click', dismiss);
  }

  async function startCall(rawNumber, callerName = '') {
    const cleaned = cleanNum(rawNumber);
    if (cleaned.length < 2) {
      el('phoneNumber')?.focus();
      return;
    }
    number = cleaned;
    if (el('phoneNumber')) el('phoneNumber').value = cleaned;

    const telUri = 'tel:' + cleaned;
    const acc = accounts.find(x => x.id === selected);
    if (!acc) {
      activeCall = {
        accountId: '',
        number: cleaned,
        status: '',
        error: 'Kein PBX-Konto eingerichtet. Du kannst direkt über dein Handy anrufen oder oben ein PBX-Konto hinzufügen.',
        telUri,
        dialing: false,
      };
      renderCallBanner();
      return;
    }

    const g = generation;
    // Direct WebRTC SIP call when JsSIP is registered
    if (sipUA && sipUA.isRegistered() && sipAccountId === acc.id && sipDomain) {
      const dialTarget = cleaned.startsWith('+') ? ('00' + cleaned.slice(1)) : cleaned;
      activeCall = {
        accountId: acc.id,
        number: cleaned,
        callId: '',
        channel: '',
        status: `Wähle ${cleaned} direkt über WebRTC (Nebenstelle ${sipExt}) …`,
        error: '',
        telUri,
        dialing: true,
        incoming: false,
        muted: false,
        speaker: false,
        minimized: false,
        showKeypad: false,
      };
      androidAudio('setCallActive', true);
      renderCallBanner();
      try {
        sipUA.call('sip:' + dialTarget + '@' + sipDomain, RTC_CALL_OPTS);
      } catch (err) {
        androidAudio('setCallActive', false);
        activeCall = { ...activeCall, error: 'WebRTC-Anruf fehlgeschlagen: ' + err.message, dialing: false };
        renderCallBanner();
      }
      return;
    }

    activeCall = {
      accountId: acc.id,
      number: cleaned,
      callId: '',
      channel: '',
      status: `Rufe ${cleaned} über ${acc.label} an …`,
      error: '',
      telUri: '',
      dialing: true,
    };
    renderCallBanner();

    try {
      const res = await api('/api/phone/accounts/' + acc.id + '/call', {
        method: 'POST',
        body: { number: cleaned, caller_name: callerName || '' },
      });
      if (!active(g)) return;
      if (res && res.ok) {
        const ext = res.extension ? ` · Nebenstelle ${res.extension}` : '';
        activeCall = {
          accountId: acc.id,
          number: res.number || cleaned,
          callId: res.call_id || '',
          channel: res.channel || '',
          status: (res.message || 'Anruf wird aufgebaut …') + ext,
          error: '',
          telUri: '',
          dialing: false,
        };
      } else {
        activeCall = {
          accountId: acc.id,
          number: (res && res.number) || cleaned,
          callId: '',
          channel: '',
          status: '',
          error: (res && res.error) || 'PBX-Anruf konnte nicht gestartet werden.',
          telUri: (res && res.tel_uri) || telUri,
          dialing: false,
        };
      }
    } catch (e) {
      if (!active(g)) return;
      activeCall = {
        accountId: acc.id,
        number: cleaned,
        callId: '',
        channel: '',
        status: '',
        error: e.message || 'PBX-Verbindung fehlgeschlagen.',
        telUri,
        dialing: false,
      };
    }
    renderCallBanner();
  }

  function render() {
    clearInterval(queueTimer);
    const a = accounts.find(x => x.id === selected);
    const g = ++generation;
    stage().innerHTML = `
      <div class="phone-head">
        <button type="button" id="phoneBack" class="btn-secondary">← Chats</button>
        <h2>☎ Telefon</h2>
        <span id="phoneSipStatus" style="font-size:12px;color:var(--muted);margin-left:auto;margin-right:8px">${esc(sipStatusText)}</span>
        <button type="button" id="phoneAdd" class="btn-primary">＋ Konto</button>
      </div>
      <audio id="phoneRemoteAudio" autoplay playsinline></audio>
      <div id="phoneCallBanner" class="phone-call-banner" hidden role="status" aria-live="polite"></div>
      <div class="phone-grid">
        <section class="phone-dialer-card">
          <label>Telefonkonto
            <select id="phoneSelect">
              ${accounts.length
                ? accounts.map(x => `<option value="${esc(x.id)}" ${x.id === selected ? 'selected' : ''}>${esc(x.label)}</option>`).join('')
                : '<option value="">Kein PBX-Konto verbunden</option>'}
            </select>
          </label>
          <div class="phone-actions">
            <button type="button" id="phoneEdit" ${a ? '' : 'disabled'}>Bearbeiten</button>
            <button type="button" id="phoneDelete" ${a ? '' : 'disabled'}>Löschen</button>
          </div>
          <div class="phone-input-wrap">
            <input id="phoneNumber" type="tel" inputmode="tel" autocomplete="tel" placeholder="Rufnummer eingeben …" value="${esc(number)}">
            <button type="button" id="phoneErase" class="phone-erase-btn" aria-label="Zeichen löschen" title="Löschen">⌫</button>
          </div>
          <div class="phone-keys">
            ${['1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '0', '#'].map(k => `<button type="button" data-digit="${k}">${k}</button>`).join('')}
          </div>
          <div class="phone-actions phone-dial-bar">
            <button type="button" id="phonePlus" class="phone-plus-btn" title="Pluszeichen einfügen">+</button>
            <button type="button" id="phoneDialBtn" class="btn-primary phone-dial-btn">☎ Anrufen</button>
          </div>
          <small class="phone-hint">${a ? `Click-to-Dial über ${esc(a.label)} (oder Handy-Fallback)` : 'PBX-Konto hinzufügen oder direkt über Handy anrufen.'}</small>
        </section>

        <section class="phone-history-card">
          <div class="phone-sec-head">
            <h3>Anrufliste</h3>
            <button type="button" id="phoneRefresh" ${a ? '' : 'disabled'}>🔄 Aktualisieren</button>
          </div>
          <div id="phoneHistory">${a ? 'Wird geladen …' : 'Bitte Telefonkonto hinzufügen.'}</div>
        </section>

        <section class="phone-queue">
          <div class="phone-sec-head">
            <h3>Warteschlangen</h3>
            <button type="button" id="phoneQueueRefresh" ${a ? '' : 'disabled'}>🔄 Aktualisieren</button>
          </div>
          <p id="phoneQueueStatus" role="status"></p>
          <div id="phoneQueues">${a ? 'Wird geladen …' : 'Bitte Telefonkonto hinzufügen.'}</div>
        </section>
      </div>
      <div id="phoneForm"></div>
    `;

    renderCallBanner();

    const numInput = el('phoneNumber');
    const setNum = n => { number = n; if (numInput) numInput.value = n; };

    el('phoneBack').onclick = () => document.querySelector('[data-rail="all"]')?.click();
    el('phoneAdd').onclick = () => form();
    el('phoneEdit').onclick = () => form(a);
    el('phoneSelect').onchange = e => { selected = e.target.value; render(); };
    numInput.oninput = e => { number = e.target.value; };
    numInput.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); startCall(number); } };

    stage().querySelectorAll('[data-digit]').forEach(b => {
      b.onclick = () => setNum(number + b.dataset.digit);
    });
    el('phonePlus').onclick = () => setNum(number + '+');
    el('phoneErase').onclick = () => setNum(number.slice(0, -1));
    el('phoneDialBtn').onclick = () => startCall(number);
    el('phoneRefresh').onclick = () => render();
    el('phoneDelete').onclick = async () => {
      if (!a || !confirm('Telefonkonto löschen?')) return;
      try {
        await api('/api/phone/accounts/' + a.id, { method: 'DELETE' });
        if (active(g)) await open(api);
      } catch (e) {
        if (active(g)) alert(e.message);
      }
    };

    if (a) {
      connectSipSoftphone(a, g);
      el('phoneQueueRefresh').onclick = () => loadQueues(a, g, true);
      loadQueues(a, g, true);
      queueTimer = setInterval(() => loadQueues(a, g), 5000);

      api('/api/phone/accounts/' + a.id + '/history').then(r => {
        if (!active(g)) return;
        const calls = Array.isArray(r.calls) ? r.calls : [];
        el('phoneHistory').innerHTML = calls.length
          ? calls.map(c => {
              const peer = c.direction === 'outgoing' ? c.destination : c.source;
              const dirIcon = c.direction === 'outgoing' ? '↗' : '↙';
              return `
                <div class="phone-call">
                  <div class="phone-call-top">
                    <button type="button" class="phone-num-link" data-dial="${esc(peer)}" title="Sofort anrufen">${dirIcon} ${esc(peer || 'Unbekannt')}</button>
                    <small>${esc(c.start)} · ${esc(c.status)} · ${esc(c.billsec)} s</small>
                  </div>
                  <div class="phone-actions">
                    ${peer ? `<button type="button" class="btn-primary" data-dial="${esc(peer)}">☎ Zurückrufen</button>` : ''}
                    ${peer ? `<button type="button" data-number="${esc(peer)}">Ins Feld</button>` : ''}
                  </div>
                </div>
              `;
            }).join('')
          : r.available === false ? 'PBX-Anrufdaten noch nicht verfügbar.' : 'Keine Anrufe.';
        el('phoneHistory').querySelectorAll('[data-number]').forEach(b => {
          b.onclick = () => { setNum(b.dataset.number); numInput?.focus(); };
        });
        el('phoneHistory').querySelectorAll('[data-dial]').forEach(b => {
          b.onclick = () => startCall(b.dataset.dial);
        });
      }).catch(e => {
        if (active(g)) el('phoneHistory').textContent = e.message;
      });
    }
  }

  function form(a) {
    const g = generation;
    el('phoneForm').innerHTML = `
      <form class="phone-form">
        <h3>${a ? 'Konto bearbeiten' : 'PBX-Konto hinzufügen'}</h3>
        <label>Name<input name="label" required maxlength="100" value="${esc(a?.label)}"></label>
        <label>PBX HTTPS-Adresse<input name="url" type="url" required value="${esc(a?.url || 'https://example.local')}" placeholder="https://example.local"></label>
        <label>API-Schlüssel<input name="key" type="password" autocomplete="new-password" ${a ? '' : 'required'} placeholder="${a ? 'Leer lassen zum Beibehalten' : ''}"></label>
        <div class="phone-actions">
          <button type="button" id="phoneTest">Verbindung testen</button>
          <button type="submit" class="btn-primary">Speichern</button>
          ${a ? '<button type="button" id="phoneFormDelete" style="color:#ef4444">🗑 Löschen</button>' : ''}
          <button type="button" id="phoneCancel">Abbrechen</button>
        </div>
        <p id="phoneResult" role="status"></p>
      </form>
    `;
    const f = el('phoneForm').querySelector('form');
    el('phoneForm').scrollIntoView({ block: 'nearest' });
    f.elements.label.focus();
    el('phoneCancel').onclick = () => el('phoneForm').replaceChildren();
    if (a && el('phoneFormDelete')) {
      el('phoneFormDelete').onclick = async () => {
        if (!confirm(`Telefonkonto „${a.label}“ wirklich löschen?`)) return;
        try {
          await api('/api/phone/accounts/' + a.id, { method: 'DELETE' });
          if (active(g)) await open(api);
        } catch (e) {
          if (active(g)) el('phoneResult').textContent = e.message;
        }
      };
    }

    async function run(test) {
      if (!f.reportValidity()) return;
      const body = Object.fromEntries(new FormData(f));
      const buttons = f.querySelectorAll('button');
      buttons.forEach(b => { b.disabled = true; });
      try {
        const r = await api(
          test ? '/api/phone/test' + (a ? '?id=' + a.id : '') : '/api/phone/accounts' + (a ? '/' + a.id : ''),
          { method: test || !a ? 'POST' : 'PUT', body }
        );
        if (!active(g) || !f.isConnected) return;
        if (test) el('phoneResult').textContent = 'Verbunden: ' + r.name + ' · Nebenstelle ' + r.extension;
        else await open(api);
      } catch (e) {
        if (active(g) && f.isConnected) el('phoneResult').textContent = e.message;
      } finally {
        buttons.forEach(b => { b.disabled = false; });
      }
    }
    el('phoneTest').onclick = () => run(true);
    f.onsubmit = e => { e.preventDefault(); run(false); };
  }

  async function loadQueues(a, g, force = false) {
    if (!active(g) || (!force && document.hidden) || !el('phoneQueues') || el('phoneQueues').dataset.busy) return;
    const node = el('phoneQueues');
    node.dataset.busy = '1';
    try {
      const r = await api('/api/phone/accounts/' + a.id + '/queues');
      let canTake = false;
      try {
        const session = await api('/api/phone/accounts/' + a.id + '/session');
        canTake = session.capabilities?.take === true;
      } catch {}
      if (!active(g)) return;
      if (!Array.isArray(r.queues)) throw Error('Ungültige Warteschlangen-Antwort');
      const now = Date.now(), live = new Set();
      let total = 0;
      const cards = r.queues.map(q => {
        const calls = Array.isArray(q.calls) ? q.calls : [];
        total += calls.length;
        return `
          <article class="phone-queue-card">
            <div class="phone-queue-title">
              <strong>${esc(q.name)}</strong>
              <span>${calls.length} wartend</span>
            </div>
            ${q.agent_status ? `
              <small>Eigener Status: ${esc(({ available: 'Verfügbar', paused: 'Pause', busy: 'Beschäftigt', unavailable: 'Nicht erreichbar', unknown: 'Unbekannt' })[q.agent_status] || 'Unbekannt')}</small>
              <div class="phone-actions">
                <button type="button" data-agent="${esc(q.id)}" data-status="available">Verfügbar</button>
                <button type="button" data-agent="${esc(q.id)}" data-status="paused">Pause</button>
              </div>
            ` : ''}
            ${calls.map((c, i) => {
              const key = JSON.stringify([a.id, q.id, c.channel]);
              live.add(key);
              if (c.channel && !seen.has(key)) seen.set(key, now);
              const elapsed = Number.isInteger(c.wait_seconds) ? c.wait_seconds : c.channel ? Math.max(0, Math.floor((now - seen.get(key)) / 1000)) : null;
              const time = elapsed === null ? '' : ` · ${Number.isInteger(c.wait_seconds) ? 'Wartezeit' : 'seit Beobachtung'} ${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')} min`;
              const callerNum = cleanNum(c.caller || '');
              return `
                <div class="phone-call">
                  <div class="phone-call-top">
                    <strong>${i + 1}. ${callerNum.length >= 3 ? `<button type="button" class="phone-num-link" data-qdial="${esc(callerNum)}">${esc(c.caller)}</button>` : esc(c.caller || 'Unbekannt')}</strong>
                    <small>${esc(c.state || 'Wartend')}${time}</small>
                  </div>
                  <div class="phone-actions">
                    ${canTake && c.channel ? `<button type="button" class="btn-primary" data-take="${esc(c.channel)}">Anruf übernehmen</button>` : ''}
                    ${callerNum.length >= 3 ? `<button type="button" data-qdial="${esc(callerNum)}">☎ Anrufen</button>` : ''}
                  </div>
                </div>
              `;
            }).join('') || '<small>Keine wartenden Anrufer</small>'}
          </article>
        `;
      });
      for (const k of seen.keys()) if (!live.has(k)) seen.delete(k);
      node.innerHTML = cards.join('') || 'Keine freigegebenen Warteschlangen.';
      node.querySelectorAll('[data-agent]').forEach(b => {
        b.onclick = async () => {
          if (!active(g) || node.dataset.busy) return;
          node.dataset.busy = '1';
          b.disabled = true;
          try {
            await api('/api/phone/accounts/' + a.id + '/agent', {
              method: 'POST',
              body: { queue_id: Number(b.dataset.agent), status: b.dataset.status },
            });
          } catch (e) {
            if (active(g)) alert(e.message);
          } finally {
            delete node.dataset.busy;
            if (active(g)) loadQueues(a, g, true);
          }
        };
      });
      node.querySelectorAll('[data-take]').forEach(b => {
        b.onclick = async () => {
          if (!active(g) || !confirm('Anruf an deine PBX-Nebenstelle weiterleiten?')) return;
          b.disabled = true;
          try {
            if (sipUA && sipUA.isRegistered()) autoAnswerNext = true;
            const result = await api('/api/phone/accounts/' + a.id + '/take', {
              method: 'POST',
              body: { channel: b.dataset.take },
            });
            if (active(g) && !(sipUA && sipUA.isRegistered())) {
              alert('Weiterleitung an Nebenstelle ' + result.extension + ' bestätigt (bitte SIP-Softphone verbinden).');
            }
          } catch (e) {
            autoAnswerNext = false;
            if (active(g)) alert(e.message);
          } finally {
            if (active(g)) {
              b.disabled = false;
              loadQueues(a, g, true);
            }
          }
        };
      });
      node.querySelectorAll('[data-qdial]').forEach(b => {
        b.onclick = () => startCall(b.dataset.qdial);
      });
      el('phoneQueueStatus').textContent = `${total} wartend · Stand ${new Date(now).toLocaleTimeString('de-DE')}`;
    } catch (e) {
      if (active(g)) {
        node.replaceChildren();
        seen.clear();
        el('phoneQueueStatus').textContent = 'Warteschlangen nicht verfügbar: ' + e.message;
      }
    } finally {
      delete node.dataset.busy;
    }
  }

  window.SALPhone = { open, close, sidebar };
})();
