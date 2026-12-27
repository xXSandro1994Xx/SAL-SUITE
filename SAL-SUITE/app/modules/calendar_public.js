(() => {
  const grid=document.getElementById('grid'),status=document.getElementById('status'),token=grid.dataset.token;
  let month=new Date(new Date().getFullYear(),new Date().getMonth(),1),events=[];
  const key=d=>`${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
  function draw(){
    document.getElementById('month').textContent=month.toLocaleDateString('de-DE',{month:'long',year:'numeric'});grid.replaceChildren();
    for(const text of ['Mo','Di','Mi','Do','Fr','Sa','So']){const n=document.createElement('div');n.className='cell weekday';n.textContent=text;grid.append(n);}
    const first=new Date(month.getFullYear(),month.getMonth(),1),start=new Date(first);start.setDate(1-(first.getDay()+6)%7);
    for(let i=0;i<42;i++){const date=new Date(start);date.setDate(start.getDate()+i);const cell=document.createElement('div');cell.className='cell'+(date.getMonth()!==month.getMonth()?' muted':'');const number=document.createElement('strong');number.textContent=date.getDate();cell.append(number);
      for(const e of events.filter(item=>key(item.start)===key(date))){const label=document.createElement('span');label.className='event';label.textContent=(e.allDay?'':e.start.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})+' ')+e.title;cell.append(label);}grid.append(cell);}
  }
  document.getElementById('prev').onclick=()=>{month.setMonth(month.getMonth()-1);draw();};document.getElementById('next').onclick=()=>{month.setMonth(month.getMonth()+1);draw();};draw();
  fetch('/SALCalendar/.token/v1/'+encodeURIComponent(token)+'/',{credentials:'omit',referrerPolicy:'no-referrer',cache:'no-store'}).then(r=>{if(!r.ok)throw new Error('Kalender nicht erreichbar oder Freigabe beendet.');return r.text();}).then(raw=>{
    for(const component of raw.replace(/\r?\n[ \t]/g,'').match(/BEGIN:VEVENT\r?\n[\s\S]*?END:VEVENT/gi)||[]){const start=component.match(/^DTSTART([^:]*):(\d{8})(?:T(\d{6})(Z)?)?/mi);if(!start||/TZID=/i.test(start[1]))continue;const d=start[2],t=start[3]||'000000',parts=[+d.slice(0,4),+d.slice(4,6)-1,+d.slice(6,8),+t.slice(0,2),+t.slice(2,4),+t.slice(4,6)],date=start[4]?new Date(Date.UTC(...parts)):new Date(...parts);if(!Number.isFinite(date.valueOf()))continue;const title=(component.match(/^SUMMARY(?:;[^:]*)?:(.*)$/mi)?.[1]||'Termin').replace(/\\n/g,' ').replace(/\\([,;\\])/g,'$1');events.push({start:date,allDay:!start[3],title});}
    status.textContent='Wiederholungen und Termine mit fremden Zeitzonen werden noch nicht vollständig dargestellt.';draw();
  }).catch(error=>{status.textContent=error.message||'Kalender konnte nicht geladen werden.';});
})();
