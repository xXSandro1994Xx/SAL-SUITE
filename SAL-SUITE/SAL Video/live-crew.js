(() => {
  const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  function mountCrew(root, autoConnect = false) {
  const channel = root.dataset.channelId;
  const status = document.createElement('p');
  status.setAttribute('role', 'status');
  const actions = document.createElement('div');
  actions.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
  const rows = document.createElement('ul');
  root.append(status, actions, rows);
  const button = (label, handler) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.textContent = label;
    item.onclick = handler;
    return item;
  };

  const cohost = root.dataset.liveCrew === 'cohost';
  const moderation = root.dataset.liveCrew === 'moderation';
  const query = cohost ? '?cohost=1' : moderation ? '?moderation=true' : '';
  if (cohost || moderation || root.dataset.liveCrew === 'director') {
    const endpoint = prefix + '/api/live/crew/' + channel;
    const detail = document.createElement('p');
    const guests = document.createElement('select');
    guests.setAttribute('aria-label', 'Gast auf der Bühne');
    const invite = document.createElement('a');
    invite.textContent = 'Gastlink öffnen';
    invite.hidden = true;
    invite.target = '_blank';
    invite.rel = 'noopener noreferrer';
    root.append(detail, invite);
    if(moderation){
      invite.textContent='Als Gast beitreten (Kamera oder nur Mikrofon)';
      for(const [text,act] of [['Programm stumm','program_mute'],['Programm hörbar','program_sound'],['Schwarzbild','blackout'],['Bild zurück','restore_picture']])
        actions.append(button(text,()=>command(act)));
      const message=document.createElement('input');message.placeholder='Warnung oder Overlay-Text';message.maxLength=180;
      const image=document.createElement('input');image.type='url';image.placeholder='Bild-Overlay: HTTPS-Adresse (CORS-fähig)';
      actions.append(message,button('Text einblenden',()=>command('warning',message.value)),button('Text ausblenden',()=>command('warning','')),
        image,button('Bild einblenden',()=>command('image_overlay',image.value)),button('Overlay entfernen',()=>command('image_overlay','')));
      if(root.dataset.supervisor==='1')actions.append(button('Host aus dem Stream nehmen',()=>{if(confirm('Laufende Browserübertragung beenden?'))command('release_host')}),
        button('Stream übernehmen',async()=>{
          if(!confirm('Hostübertragung beenden und das Studio für diesen Kanal öffnen?'))return;
          try{
            const res=await fetch(endpoint+'/takeover',{method:'POST'});if(!res.ok)throw Error('Übernahme nicht erlaubt.');
            const {studio}=await res.json();detail.textContent='Warte auf die Übergabe …';
            for(let i=0;i<12;i++){
              await new Promise(resolve=>setTimeout(resolve,1000));
              const status=await fetch(endpoint+'/status'+query,{cache:'no-store'});
              if(status.ok && !(await status.json()).online){location.assign(studio);return}
            }
            throw Error('Host hat die Übertragung noch nicht freigegeben.');
          }catch(err){detail.textContent=err.message}
        }));
    }
    async function command(action, value = '') {
      try {
        const response = await fetch(endpoint + '/command' + query, {
          method: 'POST', body: new URLSearchParams({action, value}),
        });
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.detail || 'Regiebefehl nicht angenommen.');
        }
        detail.textContent = 'Befehl an das Studio gesendet.';
      } catch (error) { detail.textContent = error.message; }
    }
    for (const [label, action] of [
      ['Alle Kameras', 'grid'], ['Host groß', 'host_focus'], ['Host-Duo · Gäste unten', 'duo_bottom'], ['Host-Duo · Gäste rechts', 'duo_right'],
      ...(!cohost ? [['Host-Kamera wechseln', 'camera'],
      ['Chat einblenden', 'overlay_on'], ['Chat ausblenden', 'overlay_off'],
      ['Kontaktleiste einblenden', 'contact_on'], ['Kontaktleiste ausblenden', 'contact_off'],
      ['Gastlink erstellen', 'invite']] : []),
    ]) actions.append(button(label, () => command(action)));
    actions.append(guests, button('Gast groß zeigen', () => guests.value && command('focus', guests.value)),
      button('Gast stumm', () => guests.value && command('mute', guests.value)),
      button('Gast-Ton freigeben', () => guests.value && command('unmute', guests.value)),
      button('Gast-Bild ausblenden', () => guests.value && command('hide_video', guests.value)),
      button('Gast-Bild freigeben', () => guests.value && command('show_video', guests.value)));
    if (!cohost) actions.append(button('Gast zuschalten', () => guests.value && command('guest_on', guests.value)),
      button('Gast aus dem Programm nehmen', () => guests.value && command('guest_off', guests.value)),
      button('Gast von der Bühne nehmen', () => {
        if (guests.value && confirm('Diesen Gast von der Bühne nehmen?')) command('kick', guests.value);
      }));
    let guestSignature = '';
    async function refresh() {
      try {
        const response = await fetch(endpoint + '/status' + query, {cache: 'no-store'});
        if (!response.ok) throw new Error();
        const state = await response.json();
        status.textContent = state.online ? 'Mit Browser-Studio verbunden.' : 'Warte auf die Browser-Übertragung des Hosts.';
        for (const entry of actions.querySelectorAll('button,select')) entry.disabled = !state.online;
        const signature = JSON.stringify(state.guests);
        if (signature !== guestSignature) {
          const previous = guests.value;
          guests.replaceChildren(...Object.entries(state.guests).map(([id, name]) => new Option(name, id)));
          if (Object.hasOwn(state.guests, previous)) guests.value = previous;
          guestSignature = signature;
        }
        invite.hidden = !state.invite;
        if (state.invite) invite.href = state.invite;
      } catch (_) {
        status.textContent = 'Regie nicht verfügbar oder Freigabe entzogen.';
        for (const entry of actions.querySelectorAll('button,select')) entry.disabled = true;
        invite.hidden = true;
      }
    }
    const timer = setInterval(refresh, 2000);
    refresh();
    return () => clearInterval(timer);
  }

  const host = root.dataset.phoneHost === '1';
  let socket, audio, microphone, micSource, processor, screenId = '', playAt = 0;
  let callSignature = '';
  let mediaRequest = false;
  const recent = new Map();
  const callbacks = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'Rückrufe aus dieser Sitzung';
  const recentList = document.createElement('ul');
  callbacks.append(summary, recentList);
  root.append(callbacks);
  if (host) {
    const form = document.createElement('form');
    form.innerHTML = '<label>Gleichzeitige Leitungen <input type="number" min="1" max="16" name="lines" required></label> <button>Speichern</button>';
    form.elements.lines.value = root.dataset.lineLimit;
    const outcome = document.createElement('p');
    outcome.setAttribute('role', 'status');
    form.onsubmit = async event => {
      event.preventDefault();
      try {
        const response = await fetch(prefix + '/api/live/crew/' + channel + '/phone-lines',
          {method:'POST', body:new FormData(form)});
        if (!response.ok) throw new Error();
        root.dataset.lineLimit = form.elements.lines.value;
        outcome.textContent = 'Gespeichert. Gilt für neue Anrufe.';
      } catch (_) { outcome.textContent = 'Anzahl der Leitungen konnte nicht gespeichert werden.'; }
    };
    const music = document.createElement('a');
    music.href = prefix + '/channels/' + channel + '/sip';
    music.textContent = 'SIP-Anschluss und Wartemusik einstellen';
    music.target = '_blank';
    music.rel = 'noopener';
    root.prepend(form, outcome, music);
    document.dispatchEvent(new CustomEvent('sal-phone-program', {detail:{action:'connect'}}));
  }

  function program(action, id) {
    const detail = {action,id,error:''};
    document.dispatchEvent(new CustomEvent('sal-phone-program', {detail}));
    if (detail.error) status.textContent = detail.error;
    return !detail.error;
  }

  function send(action, id) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(action + ' ' + id);
  }
  function stopMic() {
    microphone?.getTracks().forEach(track => track.stop());
    micSource?.disconnect();
    processor?.disconnect();
    microphone = micSource = processor = null;
    if (host) program('private_off');
  }
  async function screen(id) {
    if (mediaRequest) return;
    mediaRequest = true;
    try {
      if (host && !program('private_on')) return;
      audio ??= new AudioContext();
      await audio.resume();
      if (!microphone) {
        microphone = await navigator.mediaDevices.getUserMedia({audio: {
          echoCancellation: true, noiseSuppression: true,
        }});
        if (socket?.readyState !== WebSocket.OPEN) { stopMic(); return; }
        micSource = audio.createMediaStreamSource(microphone);
        processor = audio.createScriptProcessor(1024, 1, 1);
        micSource.connect(processor);
        processor.connect(audio.destination);
        let phase = 0, sum = 0, count = 0;
        processor.onaudioprocess = event => {
          if (!screenId || socket?.readyState !== WebSocket.OPEN || socket.bufferedAmount > 8192) return;
          const samples = event.inputBuffer.getChannelData(0);
          const packet = new ArrayBuffer(16 + 2 * (Math.ceil(samples.length * 8000 / audio.sampleRate) + 1));
          const header = new Uint8Array(packet, 0, 16);
          header.set(screenId.match(/../g).map(hex => parseInt(hex, 16)));
          const bytes = new DataView(packet);
          let offset = 16;
          for (const sample of samples) {
            sum += sample;
            count++;
            phase += 8000;
            if (phase >= audio.sampleRate) {
              bytes.setInt16(offset, Math.round(Math.max(-1, Math.min(1, sum / count)) * 32767), true);
              offset += 2;
              phase -= audio.sampleRate;
              sum = count = 0;
            }
          }
          if (offset > 16) socket.send(packet.slice(0, offset));
        };
      }
      send('screen', id);
      setTimeout(() => { if (!screenId) stopMic(); }, 2500);
    } catch (_) {
      stopMic();
      status.textContent = 'Mikrofon konnte nicht geöffnet werden.';
    }
    finally { mediaRequest = false; }
  }

  function renderCalls(calls) {
    const selected = calls.find(call => call.screening_mine)?.id || '';
    if (screenId && !selected) stopMic();
    if (screenId !== selected) playAt = 0;
    screenId = selected;
    status.textContent = selected ? 'Privates Vorgespräch · nicht auf Sendung.'
      : 'Verbunden · ' + calls.length + ' / ' + root.dataset.lineLimit + ' Leitungen belegt.';
    const signature = JSON.stringify(calls.map(call => [call.id, call.label, call.caller_number,
      call.live, call.screening, call.screening_mine, call.ready_for_host]));
    if (signature === callSignature) return;
    callSignature = signature;
    rows.replaceChildren(...calls.map(call => {
      const row = document.createElement('li');
      const number = /^\+?[0-9]{3,20}$/.test(call.caller_number) ? call.caller_number : '';
      row.textContent = call.label + ' · ' + (call.live ? 'Auf Sendung' : call.screening ? 'Vorgespräch'
        : call.ready_for_host ? 'An Moderator weitergeleitet' : 'Warteschleife') + ' ';
      if (number) {
        recent.set(number, true);
        if (recent.size > 20) recent.delete(recent.keys().next().value);
      }
      if (call.live && host) {
        row.append(button('Zurück in Warteschleife', () => program('hold', call.id)),
          button('Auflegen', () => program('hangup', call.id)));
      } else if (!call.live && (!call.screening || call.screening_mine)) {
        if (call.screening_mine) row.append(button('Zurück in Warteschleife', () => send('hold', call.id)),
          button('An Moderator weiterleiten', () => send('handoff', call.id)));
        else {
          row.append(button('Vorgespräch', () => screen(call.id)));
          if (host) row.append(button('In den Livestream', () => program('take', call.id)));
        }
        row.append(button('Auflegen', () => send('hangup', call.id)));
      }
      return row;
    }));
    recentList.replaceChildren(...[...recent.keys()].reverse().map(number => {
      const row = document.createElement('li');
      const link = document.createElement('a');
      link.href = 'tel:' + number;
      link.textContent = 'Rückruf: ' + number;
      row.append(link);
      return row;
    }));
  }

  const connect = button('Telefonzentrale verbinden', () => {
    if (socket) { socket.close(); return; }
    const url = new URL(prefix + '/studio/live/phone/' + channel + '?desk=true', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    socket = new WebSocket(url);
    socket.binaryType = 'arraybuffer';
    status.textContent = 'Verbindung wird aufgebaut …';
    socket.onopen = () => { connect.textContent = 'Verbindung trennen'; };
    socket.onmessage = ({data}) => {
      if (typeof data === 'string') { renderCalls(JSON.parse(data).calls || []); return; }
      if (!screenId || audio?.state !== 'running' || data.byteLength <= 16) return;
      const view = new DataView(data, 16);
      const id = Array.from(new Uint8Array(data, 0, 16), n => n.toString(16).padStart(2, '0')).join('');
      if (id !== screenId) return;
      const buffer = audio.createBuffer(1, view.byteLength / 2, 8000);
      const samples = buffer.getChannelData(0);
      for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
      if (playAt > audio.currentTime + 0.3) return;
      const source = audio.createBufferSource();
      source.buffer = buffer;
      source.connect(audio.destination);
      playAt = Math.max(playAt, audio.currentTime + 0.02);
      source.start(playAt);
      playAt += buffer.duration;
    };
    socket.onclose = ({code}) => {
      stopMic();
      socket = null;
      screenId = '';
      callSignature = '';
      rows.replaceChildren();
      status.textContent = code === 4409 ? 'Ein anderes Teammitglied bedient bereits die Telefonzentrale.'
        : 'Nicht verbunden. Prüfe Freigabe und SIP-Anschluss.';
      connect.textContent = 'Telefonzentrale verbinden';
    };
  });
  actions.append(connect);
  if (autoConnect) connect.click();
  return () => { stopMic(); socket?.close(); audio?.close(); };
  }

  const standalone = document.querySelector('[data-live-crew]');
  if (standalone) window.addEventListener('pagehide', mountCrew(standalone), {once:true});
  const triggers = document.querySelectorAll('[data-phone-popup],[data-regie-popup]');
  if (!triggers.length) return;
  const dialog = document.createElement('dialog');
  dialog.setAttribute('aria-labelledby', 'phone-popup-title');
  dialog.style.cssText = 'width:min(720px,94vw);max-height:88dvh;overflow:auto;padding:20px;border-radius:16px';
  dialog.innerHTML = '<h2 id="phone-popup-title">Telefonzentrale</h2><form method="dialog"><button>Schließen</button></form><div></div>';
  const panel = dialog.lastElementChild;
  document.body.append(dialog);
  let release, fetchController, lastTrigger;
  dialog.addEventListener('close', () => {
    fetchController?.abort();
    release?.();
    release = null;
    panel.replaceChildren();
    lastTrigger?.focus();
  });
  for (const trigger of triggers) trigger.addEventListener('click', async () => {
    if (dialog.open) return;
    lastTrigger = trigger;
    const regie=Boolean(trigger.dataset.regiePopup);
    dialog.querySelector('h2').textContent=regie?'Moderation & Regie':'Telefonzentrale';
    dialog.style.marginRight=regie?'0':'auto';
    const controller = new AbortController();
    fetchController = controller;
    panel.textContent = 'Arbeitsplatz wird geladen …';
    dialog.showModal();
    try {
      const response = await fetch(trigger.dataset.regiePopup||trigger.dataset.phonePopup, {signal:controller.signal, cache:'no-store'});
      if (!response.ok) throw new Error();
      const html = await response.text();
      if (controller.signal.aborted || !dialog.open) return;
      panel.innerHTML = html;
      const desk = panel.querySelector(regie?'[data-live-crew="moderation"]':'[data-live-crew="phone"]');
      if (!desk) throw new Error();
      release = mountCrew(desk, true);
    } catch (_) {
      if (!controller.signal.aborted) panel.textContent = 'Telefonzentrale nicht verfügbar. Prüfe deine Berechtigung.';
    }
  });
})();
