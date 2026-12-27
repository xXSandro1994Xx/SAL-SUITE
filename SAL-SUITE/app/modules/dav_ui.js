(() => {
  const root = document.getElementById('sal-dav-app');
  if (!root) return;
  const calendar = root.dataset.kind === 'calendar';
  const principal = root.dataset.principal;
  if (!/^u[0-9]+$/.test(principal)) return;
  const base = '/SALCalendar/' + principal + '/';
  const ns = 'DAV:';
  const typeNs = calendar ? 'urn:ietf:params:xml:ns:caldav' : 'urn:ietf:params:xml:ns:carddav';
  const typeName = calendar ? 'calendar' : 'addressbook';
  const label = calendar ? 'Kalender' : 'Adressbuch';
  root.innerHTML = `<style>.sal-dav-layout{display:grid;grid-template-columns:minmax(220px,290px) minmax(0,1fr);gap:24px;align-items:start}.sal-dav-sidebar{background:#f8fafc;border:1px solid #dbe3ec;border-radius:12px;padding:16px;min-width:0}.sal-dav-toolbar{display:grid;gap:8px}.sal-dav-list{display:grid;gap:10px;margin:16px 0}.sal-dav-item{border:1px solid #dbe3ec;border-radius:8px;padding:12px;background:white}.sal-dav-error{color:#b91c1c;white-space:pre-wrap}.sal-dav-actions{display:flex;gap:8px;flex-wrap:wrap}.sal-dav-entry{border-top:1px solid #ddd;padding:8px 0}.sal-month-head{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}.sal-month-head h2{margin:0 auto 0 0}.sal-month-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));border-left:1px solid #dbe3ec;border-top:1px solid #dbe3ec}.sal-month-day,.sal-month-weekday{border-right:1px solid #dbe3ec;border-bottom:1px solid #dbe3ec;padding:8px;min-width:0}.sal-month-weekday{font-weight:700;background:#eef2f7;text-align:center}.sal-month-day{min-height:105px;background:#fff}.sal-month-day.muted{background:#f8fafc;color:#94a3b8}.sal-month-day.today{box-shadow:inset 0 0 0 2px #2563eb}.sal-month-event{display:block;margin-top:5px;padding:4px 6px;border-radius:5px;background:#dbeafe;color:#1e40af;font-size:12px;overflow-wrap:anywhere}.sal-month-note{font-size:12px;color:#64748b}@media(max-width:900px){.sal-dav-layout{grid-template-columns:1fr}.sal-month-day{min-height:65px;padding:4px}.sal-month-event{font-size:11px}}</style><div class="sal-dav-layout"><div class="sal-dav-sidebar"><strong>Meine ${calendar ? 'Kalender' : 'Adressbücher'}</strong><div class="sal-dav-list" id="sal-dav-list"></div><div class="sal-dav-toolbar"><label>Neuer Name<input id="sal-dav-name" maxlength="100" placeholder="Name"></label><button type="button" id="sal-dav-create">${label} anlegen</button><button type="button" id="sal-dav-refresh">Aktualisieren</button></div><p id="sal-dav-status" role="status"></p><div id="sal-dav-details"></div></div><div id="sal-dav-main">${calendar ? '<div class="sal-month-head"><h2 id="sal-month-title"></h2><button type="button" id="sal-month-prev" aria-label="Vorheriger Monat">‹</button><button type="button" id="sal-month-today">Heute</button><button type="button" id="sal-month-next" aria-label="Nächster Monat">›</button></div><div id="sal-month-grid" class="sal-month-grid"></div><p class="sal-month-note">Bitte einen Kalender links öffnen, um seine Termine anzuzeigen.</p>' : '<p>Wähle links ein Adressbuch aus.</p>'}</div></div>`;
  const status = root.querySelector('#sal-dav-status');
  const list = root.querySelector('#sal-dav-list');
  const details = root.querySelector('#sal-dav-details');
  let displayedMonth = new Date(new Date().getFullYear(), new Date().getMonth(), 1);
  let monthEvents = [];
  let selectedCollection = null;
  const monthTitle = root.querySelector('#sal-month-title');
  const monthGrid = root.querySelector('#sal-month-grid');
  function drawMonth() {
    if (!calendar) return;
    monthTitle.textContent = displayedMonth.toLocaleDateString('de-DE', {month:'long', year:'numeric'});
    monthGrid.replaceChildren();
    for (const day of ['Mo','Di','Mi','Do','Fr','Sa','So']) { const el=document.createElement('div'); el.className='sal-month-weekday'; el.textContent=day; monthGrid.append(el); }
    const first = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth(), 1);
    const start = new Date(first); start.setDate(1 - (first.getDay()+6)%7);
    const now = new Date();
    for (let i=0; i<42; i++) {
      const date=new Date(start); date.setDate(start.getDate()+i);
      const cell=document.createElement('div'); cell.className='sal-month-day';
      if (date.getMonth() !== displayedMonth.getMonth()) cell.classList.add('muted');
      if (date.toDateString() === now.toDateString()) cell.classList.add('today');
      const number=document.createElement('strong'); number.textContent=date.getDate(); cell.append(number);
      for (const event of monthEvents.filter(item => item.start.toDateString() === date.toDateString())) {
        const element=document.createElement('span'); element.className='sal-month-event';
        element.textContent=(event.allDay ? '' : event.start.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})+' ') + event.title;
        cell.append(element);
      }
      monthGrid.append(cell);
    }
  }
  if (calendar) {
    root.querySelector('#sal-month-prev').onclick=()=>{displayedMonth.setMonth(displayedMonth.getMonth()-1);drawMonth();};
    root.querySelector('#sal-month-next').onclick=()=>{displayedMonth.setMonth(displayedMonth.getMonth()+1);drawMonth();};
    root.querySelector('#sal-month-today').onclick=()=>{const today=new Date();displayedMonth=new Date(today.getFullYear(),today.getMonth(),1);drawMonth();};
    drawMonth();
  }
  const xmlEscape = s => s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const textEscape = s => s.replaceAll('\\','\\\\').replaceAll('\n','\\n').replaceAll(',','\\,').replaceAll(';','\\;');
  const uuid = () => crypto.randomUUID();
  async function dav(url, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, {...options, credentials:'same-origin', signal:controller.signal});
      if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? 'Anmeldung oder Berechtigung fehlgeschlagen. Bitte melde dich erneut in der Suite an.' : `DAV-Dienst antwortet mit HTTP ${response.status}.`);
      return response;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('Der DAV-Dienst antwortet nicht. Bitte prüfe, ob sal-calendar läuft.');
      throw error;
    } finally { clearTimeout(timer); }
  }
  function showError(error) { status.className = 'sal-dav-error'; status.textContent = error.message || 'Der DAV-Dienst ist nicht erreichbar.'; }
  function safeCollection(href) {
    const url = new URL(href, location.origin);
    if (url.origin !== location.origin || !url.pathname.startsWith(base) || url.pathname === base || !url.pathname.endsWith('/')) return null;
    const remainder = url.pathname.slice(base.length, -1);
    return /^[a-zA-Z0-9._~-]+$/.test(remainder) ? url.pathname : null;
  }
  async function showCollection(url, name) {
    selectedCollection = url;
    details.replaceChildren();
    if (calendar) { monthEvents = []; drawMonth(); root.querySelector('.sal-month-note').textContent = 'Termine aus „' + name + '“. Wiederholungen und fremde Zeitzonen werden noch nicht vollständig dargestellt.'; }
    const heading = document.createElement('h2'); heading.textContent = name;
    const form = document.createElement('form');
    form.innerHTML = calendar ? '<label>Titel<input name="title" required maxlength="150"></label><label>Beginn<input name="start" type="datetime-local" required></label><label>Ende<input name="end" type="datetime-local" required></label><button>Termin hinzufügen</button>' : '<label>Name<input name="title" required maxlength="150"></label><label>E-Mail<input name="email" type="email" maxlength="254"></label><label>Telefon<input name="phone" maxlength="80"></label><button>Kontakt hinzufügen</button>';
    const entries = document.createElement('div'); entries.textContent = 'Einträge werden geladen …';
    const exportLink = document.createElement('a'); exportLink.href = url; exportLink.className = 'btn'; exportLink.textContent = calendar ? 'Kalender exportieren (.ics)' : 'Adressbuch exportieren (.vcf)';
    details.append(heading, exportLink, form, entries);
    async function loadEntries() {
      const res = await dav(url, {method:'PROPFIND', headers:{Depth:'1','Content-Type':'application/xml; charset=utf-8'}, body:'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getcontenttype/><d:resourcetype/></d:prop></d:propfind>'});
      const doc = new DOMParser().parseFromString(await res.text(), 'application/xml');
      const paths = [...doc.getElementsByTagNameNS(ns, 'response')].map(row => row.getElementsByTagNameNS(ns,'href')[0]?.textContent).filter(Boolean).map(href => new URL(href, location.origin)).filter(item => item.origin === location.origin && item.pathname.startsWith(url) && item.pathname !== url && /\.(ics|vcf)$/i.test(item.pathname));
      entries.replaceChildren();
      if (!paths.length) { entries.textContent = 'Noch keine Einträge vorhanden.'; if (calendar) { monthEvents=[]; drawMonth(); } return; }
      const collected = [];
      for (const path of paths.slice(0, 100)) {
        const raw = await (await dav(path.pathname)).text();
        const unfolded = raw.replace(/\r?\n[ \t]/g,'');
        const match = unfolded.match(calendar ? /^SUMMARY(?:;[^:]*)?:(.*)$/mi : /^FN(?:;[^:]*)?:(.*)$/mi);
        const title = (match?.[1] || 'Eintrag').replace(/\\n/g,' ').replace(/\\([,;\\])/g,'$1');
        const row = document.createElement('div'); row.className = 'sal-dav-entry'; row.textContent = title; entries.append(row);
        if (calendar) {
          const start = unfolded.match(/^DTSTART([^:]*):(\d{8})(?:T(\d{6})(Z)?)?/mi);
          if (start && !/TZID=/i.test(start[1])) {
            const d=start[2], t=start[3] || '000000', parts=[+d.slice(0,4),+d.slice(4,6)-1,+d.slice(6,8),+t.slice(0,2),+t.slice(2,4),+t.slice(4,6)];
            const date=start[4] ? new Date(Date.UTC(...parts)) : new Date(...parts);
            if (Number.isFinite(date.valueOf())) collected.push({title, start:date, allDay:!start[3]});
          }
        }
      }
      if (calendar && selectedCollection === url) { monthEvents=collected; drawMonth(); }
      if (paths.length > 100) { const note=document.createElement('p'); note.textContent='Die ersten 100 Einträge werden angezeigt.'; entries.append(note); }
    }
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const data = new FormData(form), id = uuid(), title = textEscape(String(data.get('title')).trim());
      let content;
      if (calendar) {
        const start = new Date(data.get('start')), end = new Date(data.get('end'));
        if (!Number.isFinite(start.valueOf()) || !Number.isFinite(end.valueOf()) || end <= start) { showError(new Error('Das Ende muss nach dem Beginn liegen.')); return; }
        const fmt = d => d.toISOString().replace(/[-:]/g,'').replace(/\.\d{3}Z$/,'Z');
        content = `BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//SAL Agency//Calendar//DE\r\nBEGIN:VEVENT\r\nUID:${id}\r\nDTSTAMP:${fmt(new Date())}\r\nDTSTART:${fmt(start)}\r\nDTEND:${fmt(end)}\r\nSUMMARY:${title}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n`;
      } else {
        const email = textEscape(String(data.get('email')).trim()), phone = textEscape(String(data.get('phone')).trim());
        content = `BEGIN:VCARD\r\nVERSION:3.0\r\nUID:${id}\r\nFN:${title}\r\nN:${title};;;;\r\n${email ? 'EMAIL:' + email + '\r\n' : ''}${phone ? 'TEL:' + phone + '\r\n' : ''}END:VCARD\r\n`;
      }
      try { await dav(url + id + (calendar ? '.ics' : '.vcf'), {method:'PUT', headers:{'Content-Type':calendar?'text/calendar; charset=utf-8':'text/vcard; charset=utf-8','If-None-Match':'*'}, body:content}); form.reset(); status.textContent='Gespeichert.'; await loadEntries(); } catch (error) { showError(error); }
    });
    try { await loadEntries(); } catch (error) { entries.textContent='Einträge konnten nicht geladen werden.'; showError(error); }
  }
  async function load() {
    status.className=''; status.textContent='Verbindung wird geprüft …'; list.replaceChildren();
    try {
      const response = await dav(base, {method:'PROPFIND', headers:{Depth:'1','Content-Type':'application/xml; charset=utf-8'}, body:'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>'});
      const doc = new DOMParser().parseFromString(await response.text(),'application/xml');
      let count=0, firstCollection=null;
      for (const row of doc.getElementsByTagNameNS(ns,'response')) {
        if (!row.getElementsByTagNameNS(typeNs,typeName).length) continue;
        const href=row.getElementsByTagNameNS(ns,'href')[0]?.textContent, url=href && safeCollection(href);
        if (!url) continue;
        const name=row.getElementsByTagNameNS(ns,'displayname')[0]?.textContent || label;
        if (!firstCollection) firstCollection={url,name};
        const item=document.createElement('div'); item.className='sal-dav-item';
        const title=document.createElement('strong'); title.textContent=name;
        const actions=document.createElement('div'); actions.className='sal-dav-actions';
        const open=document.createElement('button'); open.type='button'; open.textContent='Öffnen'; open.onclick=()=>showCollection(url,name);
        actions.append(open); item.append(title,actions); list.append(item); count++;
      }
      status.textContent=count ? `${count} ${label} gefunden.` : `Noch kein ${label} vorhanden.`;
      if (calendar && firstCollection && !selectedCollection) await showCollection(firstCollection.url, firstCollection.name);
    } catch(error) { showError(error); }
  }
  root.querySelector('#sal-dav-refresh').onclick=load;
  root.querySelector('#sal-dav-create').onclick=async () => {
    const input=root.querySelector('#sal-dav-name'), name=input.value.trim();
    if (!name) { showError(new Error('Bitte einen Namen eingeben.')); return; }
    const url=base+uuid()+'/';
    const body=`<?xml version="1.0" encoding="UTF-8"?><d:mkcol xmlns:d="DAV:" xmlns:t="${typeNs}"><d:set><d:prop><d:resourcetype><d:collection/><t:${typeName}/></d:resourcetype><d:displayname>${xmlEscape(name)}</d:displayname></d:prop></d:set></d:mkcol>`;
    try { await dav(url,{method:'MKCOL',headers:{'Content-Type':'application/xml; charset=utf-8'},body}); input.value=''; await load(); } catch(error) { showError(error); }
  };
  load();
})();
