(() => {
  const root = document.getElementById('sal-calendar-app');
  if (!root || !/^u\d+$/.test(root.dataset.principal)) return;
  const principal = root.dataset.principal;
  const base = '/SALCalendar/' + principal + '/';
  const DAV = 'DAV:', CAL = 'urn:ietf:params:xml:ns:caldav';
  const CACHE_KEY = 'sal-calendar-cache-v1:' + principal, CACHE_TTL = 5 * 60 * 1000;
  root.innerHTML = `<style>
  .sc-layout{display:grid;grid-template-columns:260px minmax(0,1fr);gap:24px;align-items:start}.sc-sidebar{background:#f8fafc;border:1px solid #dbe3ec;border-radius:12px;padding:16px}.sc-heading{display:flex;align-items:center;justify-content:space-between}.sc-plus{font-size:22px;line-height:1;padding:4px 12px}.sc-list{display:grid;gap:8px;margin:16px 0}.sc-list label{display:flex;align-items:center;gap:10px;background:white;border:1px solid #dbe3ec;border-radius:8px;padding:10px;cursor:pointer;overflow-wrap:anywhere}.sc-list input{width:auto;margin:0}.sc-status{font-size:13px;overflow-wrap:anywhere}.sc-error{color:#b91c1c}.sc-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:14px}.sc-head h2{margin:0 auto 0 0}.sc-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));border-top:1px solid #dbe3ec;border-left:1px solid #dbe3ec}.sc-day,.sc-weekday{border-right:1px solid #dbe3ec;border-bottom:1px solid #dbe3ec;padding:8px;min-width:0}.sc-weekday{text-align:center;font-weight:bold;background:#eef2f7}.sc-day{min-height:105px;background:white;cursor:pointer}.sc-day:hover,.sc-day:focus{background:#eff6ff;outline:2px solid #60a5fa;outline-offset:-2px}.sc-day.muted{background:#f8fafc;color:#94a3b8}.sc-day.today{box-shadow:inset 0 0 0 2px #2563eb}.sc-event{display:block;margin-top:5px;padding:4px 6px;border-radius:5px;font-size:12px;overflow-wrap:anywhere}.sc-note{font-size:12px;color:#64748b}.sc-dialog{border:0;border-radius:12px;padding:24px;width:min(480px,94vw);box-shadow:0 18px 60px #0005}.sc-dialog::backdrop{background:#0f172a99}.sc-dialog label{display:block;margin:12px 0}.sc-dialog input,.sc-dialog select{width:100%}.sc-dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}.sc-dialog-error{color:#b91c1c}.sc-dialog h2{margin-top:0}@media(max-width:850px){.sc-layout{grid-template-columns:1fr}.sc-day{min-height:65px;padding:4px}.sc-event{font-size:11px}}</style>
  <div class="sc-layout"><aside class="sc-sidebar"><div class="sc-heading"><strong>Meine Kalender</strong><button type="button" class="sc-plus" id="sc-new-calendar" aria-label="Neuen Kalender erstellen">+</button></div><div class="sc-list" id="sc-list"></div><p id="sc-status" class="sc-status" role="status"></p></aside><section><div class="sc-head"><h2 id="sc-title"></h2><button type="button" id="sc-refresh">Aktualisieren</button><button type="button" id="sc-prev" aria-label="Vorheriger Monat">‹</button><button type="button" id="sc-today">Heute</button><button type="button" id="sc-next" aria-label="Nächster Monat">›</button></div><div class="sc-grid" id="sc-grid"></div><p class="sc-note">Wiederholungen und Termine mit fremden Zeitzonen werden noch nicht vollständig dargestellt.</p></section></div>
  <dialog class="sc-dialog" id="sc-event-dialog"><form id="sc-event-form"><h2>Neuer Termin</h2><label>Titel<input name="title" maxlength="150" required></label><label>Kalender<select name="calendar" required></select></label><label>Beginn<input type="datetime-local" name="start" required></label><label>Ende<input type="datetime-local" name="end" required></label><p class="sc-dialog-error" role="alert"></p><div class="sc-dialog-actions"><button type="button" data-close>Abbrechen</button><button type="submit">Termin speichern</button></div></form></dialog>
  <dialog class="sc-dialog" id="sc-calendar-dialog"><form id="sc-calendar-form"><h2>Neuer Kalender</h2><label>Name<input name="name" maxlength="100" required></label><p class="sc-dialog-error" role="alert"></p><div class="sc-dialog-actions"><button type="button" data-close>Abbrechen</button><button type="submit">Kalender erstellen</button></div></form></dialog>`;
  const status=root.querySelector('#sc-status'), list=root.querySelector('#sc-list'), grid=root.querySelector('#sc-grid');
  const eventDialog=root.querySelector('#sc-event-dialog'), eventForm=root.querySelector('#sc-event-form');
  const calendarDialog=root.querySelector('#sc-calendar-dialog'), calendarForm=root.querySelector('#sc-calendar-form');
  const colors=[['#dbeafe','#1e40af'],['#dcfce7','#166534'],['#fce7f3','#9d174d'],['#fef3c7','#92400e'],['#ede9fe','#5b21b6']];
  const ICAL='http://apple.com/ns/ical/';
  const extraStyle=document.createElement('style');extraStyle.textContent='.sc-row{display:flex;align-items:center;gap:4px}.sc-row label{flex:1;margin:0;min-width:0}.sc-menu{position:relative}.sc-menu summary{cursor:pointer;list-style:none;padding:6px 10px;border-radius:7px;background:#e2e8f0;font-weight:bold}.sc-menu-items{position:absolute;right:0;top:32px;z-index:5;background:white;border:1px solid #cbd5e1;border-radius:8px;box-shadow:0 8px 22px #0002;padding:6px;width:220px}.sc-menu-items button,.sc-menu-items a{display:block;width:100%;text-align:left;padding:8px;border:0;background:white;color:#1e293b;text-decoration:none;font:inherit;border-radius:5px;cursor:pointer}.sc-menu-items button:hover,.sc-menu-items a:hover{background:#eff6ff}.sc-add-menu{position:relative}.sc-add-menu summary{list-style:none;cursor:pointer;background:#2563eb;color:white;border-radius:7px;padding:3px 12px;font-size:22px;line-height:1.4}.sc-swatch{width:13px;height:13px;flex:none;border-radius:50%}';root.prepend(extraStyle);
  let month=new Date(new Date().getFullYear(),new Date().getMonth(),1), collections=[], events=new Map(), generation=0, cacheAt=0;
  const esc=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const ical=s=>s.replaceAll('\\','\\\\').replaceAll('\n','\\n').replaceAll(',','\\,').replaceAll(';','\\;');
  const dateKey=d=>`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
  const statusError=error=>{status.classList.add('sc-error');status.textContent=error.message || 'Verbindung fehlgeschlagen.';};
  function saveCache(){
    try{localStorage.setItem(CACHE_KEY,JSON.stringify({savedAt:Date.now(),collections,events:[...events.entries()].map(([url,items])=>[url,items.map(item=>({...item,start:item.start.toISOString()}))])}));}catch(error){console.warn('Kalendercache konnte nicht gespeichert werden:',error);}
  }
  function restoreCache(){
    try{const cached=JSON.parse(localStorage.getItem(CACHE_KEY)||'null');if(!cached||!Array.isArray(cached.collections)||!Array.isArray(cached.events)||!Number.isFinite(cached.savedAt))return false;collections=cached.collections.filter(c=>c&&typeof c.url==='string'&&typeof c.name==='string');events=new Map(cached.events.map(([url,items])=>[url,(Array.isArray(items)?items:[]).map(item=>({...item,start:new Date(item.start)})).filter(item=>Number.isFinite(item.start.valueOf()))]));cacheAt=cached.savedAt;return collections.length>0;}catch(error){localStorage.removeItem(CACHE_KEY);return false;}
  }
  async function request(url, options={}) {
    let lastError;
    for(let attempt=0;attempt<3;attempt++){
      const controller=new AbortController(), timeout=setTimeout(()=>controller.abort(),15000);
      try {const response=await fetch(url,{...options,credentials:'same-origin',signal:controller.signal});if(response.status===503&&attempt<2){await new Promise(resolve=>setTimeout(resolve,700*(attempt+1)));continue;}if(!response.ok)throw new Error(response.status===401||response.status===403?'Bitte erneut in der Suite anmelden.':`Kalenderdienst: HTTP ${response.status}.`);return response;}
      catch(error){lastError=error;if(error.name==='AbortError')lastError=new Error('Der Kalenderdienst antwortet nicht.');if(attempt<2)await new Promise(resolve=>setTimeout(resolve,500*(attempt+1)));}finally{clearTimeout(timeout);}
    }
    throw lastError||new Error('Kalenderdienst nicht erreichbar.');
  }
  function parseStart(raw) {
    const line=raw.match(/^DTSTART([^:]*):(\d{8})(?:T(\d{6})(Z)?)?/mi);
    if(!line || /TZID=/i.test(line[1]))return null;
    const d=line[2],t=line[3]||'000000',p=[+d.slice(0,4),+d.slice(4,6)-1,+d.slice(6,8),+t.slice(0,2),+t.slice(2,4),+t.slice(4,6)];
    const value=line[4]?new Date(Date.UTC(...p)):new Date(...p);
    return Number.isFinite(value.valueOf())?{start:value,allDay:!line[3]}:null;
  }
  function draw() {
    root.querySelector('#sc-title').textContent=month.toLocaleDateString('de-DE',{month:'long',year:'numeric'});grid.replaceChildren();
    for(const name of ['Mo','Di','Mi','Do','Fr','Sa','So']){const d=document.createElement('div');d.className='sc-weekday';d.textContent=name;grid.append(d);}
    const first=new Date(month.getFullYear(),month.getMonth(),1),start=new Date(first);start.setDate(1-(first.getDay()+6)%7);
    for(let i=0;i<42;i++){
      const day=new Date(start);day.setDate(start.getDate()+i);
      const cell=document.createElement('div');cell.className='sc-day';cell.tabIndex=0;cell.setAttribute('role','button');cell.setAttribute('aria-label','Termin erstellen am '+day.toLocaleDateString('de-DE'));
      if(day.getMonth()!==month.getMonth())cell.classList.add('muted');if(day.toDateString()===new Date().toDateString())cell.classList.add('today');
      const number=document.createElement('strong');number.textContent=day.getDate();cell.append(number);
      for(const item of collections.filter(c=>c.checked)) for(const event of events.get(item.url)||[]) if(dateKey(event.start)===dateKey(day)){
        const node=document.createElement('span');node.className='sc-event';node.style.background=item.color[0];node.style.color=item.color[1];node.title=item.name;
        node.textContent=(event.allDay?'':event.start.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})+' ')+event.title;cell.append(node);
      }
      cell.onclick=()=>openEvent(day);cell.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();openEvent(day);}};grid.append(cell);
    }
  }
  function openEvent(day){
    const selected=collections.filter(c=>c.checked);if(!selected.length){statusError(new Error('Bitte zuerst mindestens einen Kalender auswählen.'));return;}
    eventForm.reset();eventForm.querySelector('.sc-dialog-error').textContent='';const select=eventForm.elements.calendar;select.replaceChildren();
    for(const c of collections){const option=document.createElement('option');option.value=c.url;option.textContent=c.name;select.append(option);}select.value=selected[0].url;
    eventForm.elements.start.value=dateKey(day)+'T09:00';eventForm.elements.end.value=dateKey(day)+'T10:00';eventDialog.showModal();eventForm.elements.title.focus();
  }
  async function loadEvents(collection, token){
    const res=await request(collection.url,{method:'PROPFIND',headers:{Depth:'1','Content-Type':'application/xml; charset=utf-8'},body:'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getcontenttype/></d:prop></d:propfind>'});
    const doc=new DOMParser().parseFromString(await res.text(),'application/xml');
    const paths=[...doc.getElementsByTagNameNS(DAV,'response')].map(row=>row.getElementsByTagNameNS(DAV,'href')[0]?.textContent).filter(Boolean).map(href=>new URL(href,location.origin)).filter(p=>p.origin===location.origin&&p.pathname.startsWith(collection.url)&&/\.ics$/i.test(p.pathname));
    const loaded=[];
    for(const p of paths.slice(0,100)){
      const raw=(await(await request(p.pathname)).text()).replace(/\r?\n[ \t]/g,'');const parsed=parseStart(raw);if(!parsed)continue;
      const title=(raw.match(/^SUMMARY(?:;[^:]*)?:(.*)$/mi)?.[1]||'Termin').replace(/\\n/g,' ').replace(/\\([,;\\])/g,'$1');loaded.push({...parsed,title});
    }
    if(token===generation){events.set(collection.url,loaded);saveCache();draw();if(paths.length>100)status.textContent='Pro Kalender werden derzeit die ersten 100 Termine angezeigt.';}
  }
  async function refreshEvents(){
    const token=++generation,previousEvents=new Map(events);events.clear();draw();status.classList.remove('sc-error');status.textContent='Termine werden geladen …';
    try{for(const c of collections.filter(c=>c.checked)){await loadEvents(c,token);if(token!==generation)return;}if(token===generation&&!status.textContent.includes('100 Termine'))status.textContent='';saveCache();}catch(error){if(token===generation){events=previousEvents;draw();statusError(new Error((error.message||'Kalenderdienst nicht erreichbar.')+' Letzter gespeicherter Stand wird angezeigt.'));}}
  }
  async function updateProperty(c, property, value){
    const tag=property==='name'?'d:displayname':'i:calendar-color';
    const body=`<?xml version="1.0" encoding="UTF-8"?><d:propertyupdate xmlns:d="DAV:" xmlns:i="${ICAL}"><d:set><d:prop><${tag}>${esc(value)}</${tag}></d:prop></d:set></d:propertyupdate>`;
    const response=await request(c.url,{method:'PROPPATCH',headers:{'Content-Type':'application/xml; charset=utf-8'},body});
    const doc=new DOMParser().parseFromString(await response.text(),'application/xml');
    const statuses=[...doc.getElementsByTagNameNS(DAV,'status')].map(n=>n.textContent||'');
    if(!statuses.length||statuses.some(s=>!/^HTTP\/\S+ 2\d\d\b/.test(s)))throw new Error('Der Kalenderdienst hat die Änderung abgelehnt.');
    await loadCalendars(true);
  }
  async function copyLink(value){
    if(!navigator.clipboard?.writeText)throw new Error('Kopieren ist im Browser nicht verfügbar.');
    await navigator.clipboard.writeText(value);status.classList.remove('sc-error');status.textContent='Link kopiert.';
  }
  async function sharingApi(action,payload){
    const response=await request('/SALCalendar/.sharing/v1/'+action,{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify(payload)});
    const data=await response.json();
    if(action.endsWith('/list') && data.Status==='not-found' && Array.isArray(data.Content) && data.Content.length===0)return data;
    if(data.Status!=='success')throw new Error('Freigabe konnte nicht verarbeitet werden.');return data;
  }
  function shareToken(value){
    if(typeof value!=='string')throw new Error('Der Kalenderdienst hat keinen Freigabelink zurückgegeben.');
    const path=value.startsWith('/SALCalendar/')?value.slice('/SALCalendar'.length):value;
    const match=path.match(/^\/\.token\/v1\/([A-Za-z0-9_-]+)\/$/);
    if(!match)throw new Error('Der Kalenderdienst hat ein unerwartetes Freigabelink-Format zurückgegeben.');
    return {token:match[1],path};
  }
  async function acceptSharedCalendars(){
    const data=await sharingApi('map/list',{});
    for(const item of data.Content||[]){if(item.User===principal&&item.Owner!==principal&&item.EnabledByOwner&&(!item.EnabledByUser||item.HiddenByUser))await sharingApi('map/update',{PathOrToken:item.PathOrToken,Enabled:true,Hidden:false});}
  }
  async function shareDialog(c){
    const dialog=document.createElement('dialog');dialog.className='sc-dialog';dialog.innerHTML='<h2>Kalender teilen</h2><label>Portalbenutzer<select id="sc-share-user"></select></label><label>Berechtigung<select id="sc-share-rights"><option value="r">Nur lesen</option><option value="rw">Lesen und bearbeiten</option></select></label><button type="button" id="sc-share-person">Mit Benutzer teilen</button><hr><label>Überschrift für öffentliche Seite<input id="sc-share-title" maxlength="120"></label><button type="button" id="sc-share-public">Öffentliche Seite und Einbettung erstellen</button><div id="sc-share-result"></div><p class="sc-dialog-error" role="alert"></p><div class="sc-dialog-actions"><button type="button" id="sc-share-close">Schließen</button></div>';root.append(dialog);
    const err=dialog.querySelector('.sc-dialog-error'),select=dialog.querySelector('#sc-share-user');dialog.querySelector('#sc-share-title').value=c.name;
    dialog.querySelector('#sc-share-close').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove(),{once:true});dialog.showModal();
    try{const response=await request('/agency/calendar/users');const users=await response.json();for(const user of users){const option=document.createElement('option');option.value='u'+user.id;option.textContent=user.name;select.append(option);}if(!users.length){const option=document.createElement('option');option.textContent='Keine weiteren Benutzer vorhanden';option.value='';select.append(option);}}catch(error){err.textContent=error.message;}
    dialog.querySelector('#sc-share-person').onclick=async event=>{const target=select.value;if(!/^u\d+$/.test(target)){err.textContent='Bitte einen Benutzer auswählen.';return;}event.currentTarget.disabled=true;try{await sharingApi('map/create',{PathOrToken:'/'+target+'/shared-'+crypto.randomUUID()+'/',PathMapped:c.url.slice('/SALCalendar'.length),User:target,Permissions:dialog.querySelector('#sc-share-rights').value,Enabled:true,Hidden:false});err.textContent='';dialog.querySelector('#sc-share-result').textContent='Freigabe erstellt. Sie erscheint beim nächsten Öffnen des Kalenders beim Benutzer.';}catch(error){err.textContent=error.message;}finally{event.currentTarget.disabled=false;}};
    dialog.querySelector('#sc-share-public').onclick=async event=>{if(!confirm('Jede Person mit dem öffentlichen Link kann diesen Kalender lesen. Freigabe erstellen?'))return;event.currentTarget.disabled=true;try{const data=await sharingApi('token/create',{PathMapped:c.url.slice('/SALCalendar'.length),Permissions:'r',Enabled:true,Hidden:false});const token=shareToken(data.PathOrToken).token;const page=new URL('/calendar/public',location.origin);page.searchParams.set('token',token);page.searchParams.set('title',dialog.querySelector('#sc-share-title').value.trim()||c.name);const result=dialog.querySelector('#sc-share-result');result.replaceChildren();for(const [label,value] of [['Öffentliche Kalenderseite',page.href],['Einbettungscode','<iframe src="'+page.href.replaceAll('&','&amp;').replaceAll('"','&quot;')+'" title="Kalender" width="100%" height="650" style="border:0" loading="lazy"></iframe>']]){const field=document.createElement('label');field.textContent=label;const input=document.createElement('textarea');input.readOnly=true;input.rows=label==='Einbettungscode'?3:2;input.value=value;const copy=document.createElement('button');copy.type='button';copy.textContent='Kopieren';copy.onclick=()=>copyLink(value).catch(()=>{input.focus();input.select();});field.append(input,copy);result.append(field);}err.textContent='';}catch(error){err.textContent=error.message;}finally{event.currentTarget.disabled=false;}};
  }
  function calendarMenu(c){
    const menu=document.createElement('details');menu.className='sc-menu';const summary=document.createElement('summary');summary.textContent='⋮';summary.setAttribute('aria-label','Kalenderoptionen für '+c.name);const items=document.createElement('div');items.className='sc-menu-items';
    function button(label,handler){const b=document.createElement('button');b.type='button';b.textContent=label;b.onclick=async()=>{menu.open=false;try{await handler();}catch(error){statusError(error);}};items.append(b);}
    button('Umbenennen',async()=>{const name=prompt('Neuer Kalendername:',c.name);if(name===null)return;const trimmed=name.trim();if(!trimmed||trimmed.length>100)throw new Error('Bitte einen Namen mit höchstens 100 Zeichen eingeben.');await updateProperty(c,'name',trimmed);});
    const colorLabel=document.createElement('label');colorLabel.style.cssText='display:flex;align-items:center;gap:8px;padding:8px';const text=document.createElement('span');text.textContent='Farbe ändern';const color=document.createElement('input');color.type='color';color.value=c.color[1];color.style.cssText='width:42px;height:30px;padding:0;border:0';color.onchange=async()=>{menu.open=false;try{await updateProperty(c,'color',color.value);}catch(error){statusError(error);}};colorLabel.append(text,color);items.append(colorLabel);
    button('CalDAV-Link kopieren',()=>copyLink(new URL(c.url,location.origin).href));
    button('Teilen und einbetten',()=>shareDialog(c));
    button('Öffentlichen ICS-Link erstellen',async()=>{
      if(!confirm('Ein öffentlicher Leselink wird erstellt. Jede Person mit diesem Link kann den Kalender lesen. Fortfahren?'))return;
      const mapped=c.url.slice('/SALCalendar'.length);
      const response=await request('/SALCalendar/.sharing/v1/token/create',{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify({PathMapped:mapped,Permissions:'r',Enabled:true,Hidden:false})});
      const data=await response.json();if(data.Status!=='success')throw new Error('ICS-Freigabe konnte nicht erstellt werden.');
      const link=new URL('/SALCalendar'+shareToken(data.PathOrToken).path,location.origin).href;
      try{await copyLink(link);}catch{prompt('Öffentlichen ICS-Link kopieren:',link);}
    });
    const download=document.createElement('a');download.href=c.url;download.textContent='Kalender exportieren (.ics)';download.setAttribute('download',c.name+'.ics');items.append(download);
    button('Kalender löschen',async()=>{if(!confirm('Kalender „'+c.name+'“ mit allen Terminen endgültig löschen?'))return;
      const mapped=c.url.slice('/SALCalendar'.length),data=await sharingApi('all/list',{PathMapped:mapped});
      const shares=(data.Content||[]).filter(s=>s.PathMapped===mapped);
      if(shares.some(s=>s.Owner!==principal))throw new Error('Der Kalender ist von einem anderen Benutzer freigegeben und kann hier nicht gelöscht werden.');
      if(shares.length){if(!confirm(`Dieser Kalender hat ${shares.length} Freigabe(n). Beim Löschen werden öffentliche Links und Benutzerfreigaben unwiderruflich entfernt. Fortfahren?`))return;
        for(const share of shares){if(!['token','map'].includes(share.ShareType)||typeof share.PathOrToken!=='string')throw new Error('Eine Freigabe konnte nicht eindeutig zugeordnet werden.');await sharingApi(share.ShareType+'/delete',{PathOrToken:share.PathOrToken});}}
      await request(c.url,{method:'DELETE'});++generation;events.delete(c.url);collections=collections.filter(item=>item.url!==c.url);draw();await loadCalendars(true);status.classList.remove('sc-error');status.textContent='Kalender gelöscht.';});
    menu.append(summary,items);return menu;
  }
  function renderCalendars(){
    list.replaceChildren();
    for(const c of collections){
      const wrapper=document.createElement('div');wrapper.className='sc-row';const label=document.createElement('label'),check=document.createElement('input'),name=document.createElement('span'),swatch=document.createElement('span');check.type='checkbox';check.checked=c.checked;check.style.accentColor=c.color[1];name.textContent=c.name;swatch.className='sc-swatch';swatch.style.background=c.color[1];
      check.onchange=()=>{c.checked=check.checked;if(events.has(c.url)){saveCache();draw();}else refreshEvents();};label.append(check,swatch,name);wrapper.append(label,calendarMenu(c));list.append(wrapper);
    }
  }
  async function loadCalendars(force=false){
    if(!force&&cacheAt&&Date.now()-cacheAt<CACHE_TTL&&collections.length){renderCalendars();draw();status.classList.remove('sc-error');status.textContent='Kalender aus dem Zwischenspeicher geladen. Aktualisierung über „Aktualisieren“ möglich.';return;}
    status.textContent='Kalender werden geladen …';status.classList.remove('sc-error');
    try{
      try { await acceptSharedCalendars(); } catch (error) { console.warn('Freigaben konnten nicht aktualisiert werden:', error); }
      const response=await request(base,{method:'PROPFIND',headers:{Depth:'1','Content-Type':'application/xml; charset=utf-8'},body:'<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:i="http://apple.com/ns/ical/"><d:prop><d:displayname/><d:resourcetype/><i:calendar-color/></d:prop></d:propfind>'});
      const doc=new DOMParser().parseFromString(await response.text(),'application/xml'),old=new Map(collections.map(c=>[c.url,c.checked]));collections=[];
      for(const row of doc.getElementsByTagNameNS(DAV,'response')){
        if(!row.getElementsByTagNameNS(CAL,'calendar').length)continue;
        const href=row.getElementsByTagNameNS(DAV,'href')[0]?.textContent;if(!href)continue;const url=new URL(href,location.origin);
        if(url.origin!==location.origin||!url.pathname.startsWith(base)||!url.pathname.endsWith('/')||! /^[a-zA-Z0-9._~-]+$/.test(url.pathname.slice(base.length,-1)))continue;
        const existingColor=row.getElementsByTagNameNS(ICAL,'calendar-color')[0]?.textContent||'',fallback=colors[collections.length%colors.length],hex=/^#[0-9a-f]{6}(?:[0-9a-f]{2})?$/i.test(existingColor)?existingColor.slice(0,7):fallback[1];
        const c={url:url.pathname,name:row.getElementsByTagNameNS(DAV,'displayname')[0]?.textContent||'Kalender',checked:old.has(url.pathname)?old.get(url.pathname):true,color:[hex+'22',hex]};collections.push(c);
      }
      renderCalendars();
      if(!collections.length)status.textContent='Noch kein Kalender vorhanden.';else {await refreshEvents();saveCache();}
    }catch(error){statusError(error);}
  }
  root.querySelector('#sc-prev').onclick=()=>{month.setMonth(month.getMonth()-1);draw();};root.querySelector('#sc-next').onclick=()=>{month.setMonth(month.getMonth()+1);draw();};root.querySelector('#sc-today').onclick=()=>{const d=new Date();month=new Date(d.getFullYear(),d.getMonth(),1);draw();};root.querySelector('#sc-refresh').onclick=()=>loadCalendars(true);
  const addButton=root.querySelector('#sc-new-calendar'),addMenu=document.createElement('details');addMenu.className='sc-add-menu';addMenu.innerHTML='<summary aria-label="Kalender hinzufügen">+</summary><div class="sc-menu-items"><button type="button" data-add-calendar>Kalender erstellen</button><button type="button" data-add-caldav>Externen CalDAV-Kalender einbinden</button><button type="button" data-add-ics>ICS-Kalender abonnieren</button></div>';addButton.replaceWith(addMenu);
  addMenu.querySelector('[data-add-calendar]').onclick=()=>{try{addMenu.open=false;calendarForm.reset();calendarForm.querySelector('.sc-dialog-error').textContent='';calendarDialog.showModal();calendarForm.elements.namedItem('name').focus();}catch(error){statusError(error);}};
  function openSubscription(kind){
    addMenu.open=false;
    const dialog=document.createElement('dialog');dialog.className='sc-dialog';
    dialog.innerHTML=`<form><h2>${kind==='caldav'?'Externen CalDAV-Kalender einbinden':'ICS-Kalender abonnieren'}</h2><label>Kalendername<input name="name" maxlength="100" required></label><label>${kind==='caldav'?'CalDAV-Adresse':'ICS-Adresse'}<input name="url" type="url" required placeholder="https://…"></label>${kind==='caldav'?'<label>Benutzername<input name="username" autocomplete="username"></label><label>Passwort<input name="password" type="password" autocomplete="current-password"></label>':''}<p class="sc-dialog-error" role="status">Die sichere Speicherung und automatische Synchronisierung sind noch nicht eingerichtet. Diese Angaben werden derzeit nicht gespeichert.</p><div class="sc-dialog-actions"><button type="button" data-dismiss>Schließen</button></div></form>`;
    root.append(dialog);dialog.querySelector('[data-dismiss]').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove(),{once:true});dialog.showModal();
  }
  addMenu.querySelector('[data-add-caldav]').onclick=()=>openSubscription('caldav');
  addMenu.querySelector('[data-add-ics]').onclick=()=>openSubscription('ics');
  root.querySelectorAll('[data-close]').forEach(button=>button.onclick=()=>button.closest('dialog').close());
  calendarForm.onsubmit=async e=>{e.preventDefault();const submit=calendarForm.querySelector('[type=submit]');submit.disabled=true;try{const name=calendarForm.elements.namedItem('name').value.trim();if(!name)throw new Error('Bitte einen Namen eingeben.');const body=`<?xml version="1.0" encoding="UTF-8"?><d:mkcol xmlns:d="DAV:" xmlns:t="${CAL}"><d:set><d:prop><d:resourcetype><d:collection/><t:calendar/></d:resourcetype><d:displayname>${esc(name)}</d:displayname></d:prop></d:set></d:mkcol>`;await request(base+crypto.randomUUID()+'/',{method:'MKCOL',headers:{'Content-Type':'application/xml; charset=utf-8'},body});calendarDialog.close();await loadCalendars(true);}catch(error){calendarForm.querySelector('.sc-dialog-error').textContent=error.message||'Kalender konnte nicht angelegt werden.';}finally{submit.disabled=false;}};
  eventForm.onsubmit=async e=>{e.preventDefault();const title=eventForm.elements.title.value.trim(),url=eventForm.elements.calendar.value,start=new Date(eventForm.elements.start.value),end=new Date(eventForm.elements.end.value);if(!title||!collections.some(c=>c.url===url)||!Number.isFinite(start.valueOf())||!Number.isFinite(end.valueOf())||end<=start){eventForm.querySelector('.sc-dialog-error').textContent='Bitte Titel, Kalender und einen gültigen Zeitraum eingeben.';return;}
    const id=crypto.randomUUID(),fmt=d=>d.toISOString().replace(/[-:]/g,'').replace(/\.\d{3}Z$/,'Z'),body=`BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//SAL Agency//Calendar//DE\r\nBEGIN:VEVENT\r\nUID:${id}\r\nDTSTAMP:${fmt(new Date())}\r\nDTSTART:${fmt(start)}\r\nDTEND:${fmt(end)}\r\nSUMMARY:${ical(title)}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n`,submit=eventForm.querySelector('[type=submit]');submit.disabled=true;
    try{await request(url+id+'.ics',{method:'PUT',headers:{'Content-Type':'text/calendar; charset=utf-8','If-None-Match':'*'},body});eventDialog.close();const target=collections.find(c=>c.url===url);if(!target.checked){target.checked=true;await loadCalendars(true);}else await refreshEvents();}catch(error){eventForm.querySelector('.sc-dialog-error').textContent=error.message;}finally{submit.disabled=false;}};
  if(restoreCache()){
    renderCalendars();draw();
    if(Date.now()-cacheAt<CACHE_TTL)status.textContent='Kalender aus dem Zwischenspeicher geladen.';
    else loadCalendars(true);
  }else {draw();loadCalendars();}
})();
