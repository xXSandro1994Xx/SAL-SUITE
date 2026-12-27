(() => {
  'use strict';
  const principal=document.querySelector('meta[name="sal-contact-principal"]')?.content;
  if(!/^u\d+$/.test(principal||'')) return;
  const base='/SALCalendar/'+principal+'/', DAV='DAV:', CARD='urn:ietf:params:xml:ns:carddav';
  let booksPromise;
  async function books(){
    const r=await fetch(base,{method:'PROPFIND',credentials:'same-origin',headers:{Depth:'1','Content-Type':'application/xml'},body:'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'});
    if(!r.ok) throw Error('Adressbuch nicht verfügbar');
    const doc=new DOMParser().parseFromString(await r.text(),'application/xml');
    return [...new Set([...doc.getElementsByTagNameNS(DAV,'response')].filter(n=>n.getElementsByTagNameNS(CARD,'addressbook').length).map(n=>new URL(n.getElementsByTagNameNS(DAV,'href')[0]?.textContent||'',location.origin)).filter(u=>u.origin===location.origin&&u.pathname.startsWith(base)&&/^[A-Za-z0-9._~-]+\/$/.test(u.pathname.slice(base.length))).map(u=>u.pathname))].slice(0,20);
  }
  for(const field of document.querySelectorAll('input[name="to"],input[name="cc"],input[name="bcc"]')){
    const panel=document.createElement('div'); panel.setAttribute('aria-live','polite'); field.after(panel);
    let timer, generation=0, controller;
    field.addEventListener('input',()=>{
      clearTimeout(timer); controller?.abort(); const current=++generation; panel.replaceChildren();
      const q=field.value.split(',').pop().trim(); if(q.length<2||q.length>200)return;
      timer=setTimeout(async()=>{
        controller=new AbortController(); const signal=controller.signal;
        try{
          booksPromise ||= books().catch(e=>{booksPromise=null;throw e});
          const paths=await booksPromise; if(current!==generation)return;
          const seen=new Set(); let count=0;
          for(const book of paths){
            const r=await fetch('/agency/contacts/cache?'+new URLSearchParams({book,query:q,page:'1'}),{credentials:'same-origin',signal});
            if(!r.ok)continue; const data=await r.json(); if(current!==generation)return;
            for(const c of data.contacts||[])for(const email of c.emails||[]){
              if(typeof email!=='string'||!/^[^\s,<>@]+@[^\s,<>@]+$/.test(email)||seen.has(email.toLowerCase())||count>=15)continue;
              seen.add(email.toLowerCase());count++;
              const b=document.createElement('button');b.type='button';b.textContent=(c.name||'Kontakt')+' – '+email;
              b.onclick=()=>{const parts=field.value.split(',');parts.pop();parts.push(email);field.value=parts.map(x=>x.trim()).join(', ')+', ';panel.replaceChildren();++generation;controller?.abort();field.focus();};panel.append(b);
            }
            if(count>=15)break;
          }
          if(!count&&current===generation)panel.textContent='Keine passenden Kontakte gefunden.';
        }catch(e){if(e.name!=='AbortError'&&current===generation)panel.textContent='SAL-Adressbuch nicht verfügbar. Adresse manuell eingeben.';}
      },350);
    });
    field.addEventListener('keydown',e=>{if(e.key==='Escape'){++generation;clearTimeout(timer);controller?.abort();panel.replaceChildren();}});
  }
})();
