(() => {
  if (document.getElementById('sal-shared-chat')) return;
  const host = document.createElement('div');
  host.id = 'sal-shared-chat';
  host.innerHTML = `<style>#sal-shared-chat{position:fixed;right:20px;bottom:20px;z-index:9999;font:14px system-ui;color:#15233a}#sal-chat-toggle{background:#255be5;color:white;border:0;border-radius:24px;padding:12px 18px;cursor:pointer;box-shadow:0 4px 18px #0004}#sal-chat-panel{width:min(360px,90vw);height:min(510px,70vh);background:white;box-shadow:0 5px 24px #0005;border-radius:14px;display:flex;flex-direction:column;overflow:hidden;margin-bottom:8px}#sal-chat-panel[hidden]{display:none}#sal-chat-panel header{position:static;height:auto;background:#14213d;color:white;padding:12px}#sal-chat-panel select,#sal-chat-panel input{width:100%;padding:9px;color:#15233a;background:white;border:1px solid #ccd5e2}#sal-chat-panel form{display:flex;padding:8px;gap:5px}#sal-chat-panel form button{background:#255be5;color:white;border:0;border-radius:6px;padding:8px}#sal-chat-list{flex:1;overflow:auto;padding:10px;background:#f4f6fa}#sal-chat-list p{white-space:pre-wrap;margin:0 0 10px;padding:8px;background:white;border-radius:8px}#sal-chat-status{padding:4px 10px;color:#485970}</style><section id="sal-chat-panel" hidden><header>💬 SAL Chat</header><select id="sal-chat-target" aria-label="Chat auswählen"></select><div id="sal-chat-list"></div><div id="sal-chat-status" role="status"></div><form id="sal-chat-form"><input id="sal-chat-input" maxlength="4000" placeholder="Nachricht schreiben" required><button>Senden</button></form></section><button id="sal-chat-toggle" type="button" aria-expanded="false">💬 Chat</button>`;
  document.body.append(host);
  if (document.getElementById('global-player')) host.style.bottom = '90px';
  const panel = host.querySelector('#sal-chat-panel'), toggle = host.querySelector('#sal-chat-toggle'), target = host.querySelector('#sal-chat-target'), list = host.querySelector('#sal-chat-list'), status = host.querySelector('#sal-chat-status');
  let timer;
  async function refresh() {
    if (!target.value) return;
    const [kind, name] = JSON.parse(target.value);
    try {
      const response = await fetch('/api/chat?' + new URLSearchParams({[kind]: name}), {credentials:'same-origin', cache:'no-store'});
      if (!response.ok) throw Error();
      const data = await response.json();
      list.replaceChildren();
      for (const message of data.messages) {
        const row = document.createElement('p');
        const decode = value => {const area = document.createElement('textarea'); area.innerHTML = value || ''; return area.value;};
        const names = {suite:'SAL Suite', music:'SAL Music', videos:'SAL Videos', social:'SAL Social'};
        row.textContent = decode(message.sender) + ' · ' + (names[message.source_platform] || 'SAL Suite') + ' · ' + message.time + '\n' + decode(message.message);
        list.append(row);
      }
      status.textContent = '';
    } catch (_) { status.textContent = 'Chat konnte nicht geladen werden.'; }
  }
  async function openChat() {
    try {
      const response = await fetch('/api/shared-chat/context', {credentials:'same-origin', cache:'no-store'});
      if (response.status === 401) { status.replaceChildren(document.createTextNode('Bitte zuerst bei der SAL Suite anmelden. ')); const link = document.createElement('a'); link.href = '/'; link.textContent = 'Zur Anmeldung'; status.append(link); list.replaceChildren(); return; }
      if (!response.ok) throw Error();
      const data = await response.json();
      target.replaceChildren();
      for (const [kind, names, label] of [['channel', data.groups, 'Gruppe'], ['direct_user', data.users, 'Direkt']]) {
        for (const name of names) { const option = document.createElement('option'); option.value = JSON.stringify([kind,name]); option.textContent = label + ': ' + name; target.append(option); }
      }
      if (!target.options.length) {status.textContent = 'Keine Gruppen oder Benutzer verfügbar.'; return;}
      await refresh();
      clearInterval(timer); timer = setInterval(refresh, 8000);
    } catch (_) { status.textContent = 'Chat konnte nicht geladen werden.'; }
  }
  toggle.onclick = () => { panel.hidden = !panel.hidden; toggle.setAttribute('aria-expanded', String(!panel.hidden)); if (panel.hidden) clearInterval(timer); else openChat(); };
  target.onchange = refresh;
  host.querySelector('#sal-chat-form').onsubmit = async event => {
    event.preventDefault(); if (!target.value) return;
    const input = host.querySelector('#sal-chat-input'), [kind,name] = JSON.parse(target.value), body = new FormData();
    body.append(kind, name); body.append('message', input.value);
    const path = location.pathname.toLowerCase();
    body.append('source_platform', path.startsWith('/salmusic/') ? 'music' : path.startsWith('/salvideos/') ? 'videos' : path.startsWith('/salsocial/') ? 'social' : 'suite');
    try {const response = await fetch('/api/chat', {method:'POST', body, credentials:'same-origin'}); if (!response.ok) throw Error(); input.value = ''; await refresh();} catch (_) {status.textContent = 'Nachricht konnte nicht gesendet werden.';}
  };
})();
