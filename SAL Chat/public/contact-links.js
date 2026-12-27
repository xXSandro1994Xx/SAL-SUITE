(() => {
  const B = () => window.SALAppBridge;
  let contacts = [], profile = null, serial = 0;
  const current = () => profile === B()?.getMe()?.id ? contacts : [];
  async function load() {
    const id = B()?.getMe()?.id, seq = ++serial;
    if (profile !== id) { contacts = []; profile = null; }
    if (!id) return [];
    const data = await B().api('/api/contact-links');
    if (seq === serial && B()?.getMe()?.id === id && Number(data.profile_id) === Number(id)) {
      contacts = data.contacts || []; profile = id;
    }
    return current();
  }
  function name(account) {
    const original = String(account?.name || '').trim();
    if (original && !/^(?:\+?[\d\s().-]+|[^\s@]+@[^\s@]+|unbekannt|unknown|kontakt)$/i.test(original)) return original;
    const found = current().filter(c => c.account_ids?.some(id => Number(id) === Number(account?.id)));
    return found.length === 1 ? found[0].display_name || original : original;
  }
  function search(q) {
    q = q.trim().toLowerCase();
    return current().filter(c => !q || [c.display_name,c.email,c.phone].some(v => String(v || '').toLowerCase().includes(q)));
  }
  function recipients(form) {
    for (const input of form.querySelectorAll('input[name=to],input[name=cc]')) {
      input.removeAttribute('list'); input.autocomplete = 'off';
      const box = document.createElement('div'); box.className = 'check-list'; box.hidden = true;
      input.after(box);
      const draw = () => {
        const q = input.value.split(/[,;]/).pop().trim();
        box.replaceChildren(); box.hidden = !q;
        if (!q) return;
        const entries = search(q).filter(c => c.email).slice(0,12);
        for (const c of entries) {
          const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'chat-row';
          btn.textContent = `${c.display_name || c.email} — ${c.email}`;
          btn.onmousedown = e => e.preventDefault();
          btn.onclick = () => { const parts = input.value.split(/[,;]/); parts.pop(); input.value = [...parts.map(x=>x.trim()).filter(Boolean), c.email].join(', '); box.hidden = true; input.focus(); };
          box.append(btn);
        }
        box.hidden = !entries.length;
      };
      input.addEventListener('input', draw); input.addEventListener('focus', draw);
      input.addEventListener('blur', () => setTimeout(() => { if (!box.contains(document.activeElement)) box.hidden = true; },150));
      input.addEventListener('keydown', e => { if(e.key==='Escape') box.hidden=true; });
    }
    load().catch(e => B().toast(e.message,true));
  }
  async function invite() {
    try {
      const {code} = await B().api('/api/contact-links/invite',{method:'POST'});
      const url = new URL('./', location.href); url.searchParams.set('ref',code);
      const link = url.href, message = `Ich lade dich zu SAL Chat ein: ${link}`;
      B().openModal('Zu SAL Chat einladen', body => {
        const field = document.createElement('input'); field.value=link; field.readOnly=true; body.append(field);
        const add = (label, fn) => {const b=document.createElement('button');b.type='button';b.className='btn-secondary';b.textContent=label;b.onclick=fn;body.append(b);};
        add('Link kopieren', async()=>{try{await navigator.clipboard.writeText(link);B().toast('Link kopiert');}catch{field.select();B().toast('Bitte Link manuell kopieren.');}});
        add('WhatsApp',()=>window.open('https://wa.me/?text='+encodeURIComponent(message),'_blank','noopener,noreferrer'));
        add('Facebook',()=>window.open('https://www.facebook.com/sharer/sharer.php?u='+encodeURIComponent(link),'_blank','noopener,noreferrer'));
        if(navigator.share) add('Andere App teilen',()=>navigator.share({title:'SAL Chat',text:'Ich lade dich zu SAL Chat ein!',url:link}).catch(()=>{}));
      });
    } catch(e) { B().toast(e.message,true); }
  }
  function appendResults(box,q,accounts) {
    const found=search(q); if(!found.length)return;
    const title=document.createElement('p');title.className='muted';title.textContent='Adressbuch';box.append(title);
    for(const c of found.slice(0,50)) {
      const row=document.createElement('div');row.className='chat-row';
      const label=document.createElement('div');label.className='chat-row-body';label.textContent=[c.display_name,c.email,c.phone].filter(Boolean).join(' · ');row.append(label);
      const ids=c.account_ids||[];
      const a=accounts.find(a=>ids.some(id=>Number(id)===Number(a.id)));
      const btn=document.createElement('button');btn.type='button';btn.className='btn-secondary btn-sm';
      if(a){btn.textContent='Chat starten';btn.onclick=()=>{B().closeModal();B().openDirectChat(a.id);};}
      else if(ids.length){btn.textContent='SAL Chat vorhanden';btn.disabled=true;}
      else{btn.textContent='Einladen / Teilen';btn.onclick=invite;}
      row.append(btn);box.append(row);
    }
  }
  window.SALContactLinks={load,name,recipients,appendResults,clear:()=>{serial++;contacts=[];profile=null;}};
})();
