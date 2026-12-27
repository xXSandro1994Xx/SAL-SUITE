/* Experimental envelope encryption, not a ratcheting or verified protocol. */
(() => {
 const enc=new TextEncoder(), dec=new TextDecoder(), sub=()=>crypto.subtle;
 const b64=a=>btoa(String.fromCharCode(...new Uint8Array(a))), un=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
 const hex=a=>Array.from(new Uint8Array(a),x=>x.toString(16).padStart(2,'0')).join('');
 const tasks=new Map();
 async function device(id,api,localOnly=false){
  const taskId=String(id)+":"+localOnly; if(tasks.has(taskId)) return tasks.get(taskId);
  const task=(async()=>{
   const db=await new Promise((ok,no)=>{const r=indexedDB.open('sal-exchange-v2',1);r.onupgradeneeded=()=>r.result.createObjectStore('keys');r.onsuccess=()=>ok(r.result);r.onerror=()=>no(r.error);});
   try {
    const keys=await sub().generateKey({name:'ECDH',namedCurve:'P-256'},true,['deriveKey']);
    const k=await new Promise((ok,no)=>{const t=db.transaction('keys','readwrite'),s=t.objectStore('keys'),r=s.get(id);let v;r.onsuccess=()=>{v=r.result||keys;if(!r.result)s.add(v,id);};t.oncomplete=()=>ok(v);t.onabort=()=>no(t.error);});
    const raw=await sub().exportKey('raw',k.publicKey), device_id=hex(await sub().digest('SHA-256',raw));
    if(!localOnly) await api('/api/crypto/exchange',{method:'POST',body:{account_id:id,device_id,public_key:b64(raw)}});
    return {k,device_id,public_key:b64(raw)};
   } finally {db.close();}
  })();tasks.set(taskId,task);try{return await task;}finally{tasks.delete(taskId);}
 }
 async function archive(me, id, pair){
  const db=await new Promise((ok,no)=>{const r=indexedDB.open('sal-exchange-v2',1);r.onsuccess=()=>ok(r.result);r.onerror=()=>no(r.error);});
  try{return await new Promise((ok,no)=>{const t=db.transaction('keys',pair?'readwrite':'readonly'),store=t.objectStore('keys');const r=pair?store.put(pair,`archive:${me}:${id}`):store.get(`archive:${me}:${id}`);t.oncomplete=()=>ok(r.result);t.onabort=()=>no(t.error);});}finally{db.close();}
 }
 async function archivedKeys(me){
  const db=await new Promise((ok,no)=>{const r=indexedDB.open('sal-exchange-v2',1);r.onsuccess=()=>ok(r.result);r.onerror=()=>no(r.error);});
  try{return await new Promise((ok,no)=>{const t=db.transaction('keys','readonly'),r=t.objectStore('keys').openCursor(),out=[],prefix=`archive:${me}:`;r.onsuccess=()=>{const c=r.result;if(!c)return;if(typeof c.key==='string'&&c.key.startsWith(prefix))out.push({id:c.key.slice(prefix.length),k:c.value});c.continue();};t.oncomplete=()=>ok(out);t.onabort=()=>no(t.error);});}finally{db.close();}
 }
 async function receiving(m,me,api,x){
  const d=await device(me,api,true);let e=x.entries.find(v=>Number(v.id)===Number(me)&&v.d===d.device_id);if(e)return {d,e};
  for(const entry of x.entries.filter(v=>Number(v.id)===Number(me))){const k=await archive(me,entry.d);if(k)return {d:{k,device_id:entry.d},e:entry};}
  return {d,e:null};
 }
 async function derive(priv,pub){return sub().deriveKey({name:'ECDH',public:await sub().importKey('raw',un(pub),{name:'ECDH',namedCurve:'P-256'},false,[])},priv,{name:'AES-GCM',length:256},false,['encrypt','decrypt']);}
 // Account-authenticated directory trust; independent comparison is optional.
 const trustKey=(me,target)=>`sal-trust-v1:${me}:${target}`;
 async function fingerprints(rows){
  if(!Array.isArray(rows)||!rows.length)throw Error('Keine Geräteschlüssel vorhanden.');
  const ids=[];
  for(const d of rows){const raw=un(d.public_key);if(raw.length!==65||raw[0]!==4||hex(await sub().digest('SHA-256',raw))!==d.device_id)throw Error('Ungültiger Geräteschlüssel.');await sub().importKey('raw',raw,{name:'ECDH',namedCurve:'P-256'},false,[]);ids.push(d.device_id);}
  if(new Set(ids).size!==ids.length)throw Error('Doppelte Geräteschlüssel.');
  return ids.sort();
 }
 async function checkTrust(me,target,rows){
  const ids=await fingerprints(rows), key=trustKey(me,target), old=localStorage.getItem(key);
  if(old!==JSON.stringify(ids))localStorage.setItem(key,JSON.stringify(ids));
 }
 async function inspect(me,target,api,isCurrent){
  const own=await device(me,api);
  const data=await api('/api/crypto/exchange/'+target), ids=await fingerprints(data.devices);
  if(!isCurrent())return;
  const key=trustKey(me,target), old=localStorage.getItem(key);
  const dialog=document.createElement('dialog');dialog.style.cssText='max-width:min(620px,90vw);border:1px solid #8794a8;border-radius:14px;padding:24px;background:Canvas;color:CanvasText;overflow-wrap:anywhere';
  const add=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;dialog.append(n);return n;};
  add('h2','Geräteschlüssel prüfen');add('p','Eigener Fingerabdruck (auf diesem Gerät):');add('code',own.device_id);
  add('p','Empfängergeräte – mit den Fingerabdrücken auf den Geräten des Kontakts über einen unabhängigen Kanal vergleichen:');
  for(const id of ids)add('p',id);
  add('p',old===null?'Noch keine Schlüssel gemerkt.':old===JSON.stringify(ids)?'Schlüssel unverändert.':'Achtung: Geräteschlüssel wurden hinzugefügt, entfernt oder geändert.');
  if(old!==null&&old!==JSON.stringify(ids)){add('p','Bisher gemerkte Schlüssel:');for(const id of JSON.parse(old))add('p',id);}
  const accept=add('button','Verglichene Schlüssel übernehmen');accept.onclick=()=>{if(!isCurrent()){dialog.close();return;}if(localStorage.getItem(key)!==old){alert('Schlüsselstatus wurde geändert. Bitte erneut öffnen.');dialog.close();return;}localStorage.setItem(key,JSON.stringify(ids));dialog.close();};
  const close=add('button','Schließen');close.onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove());document.body.append(dialog);dialog.showModal();
 }
 async function seal(text,me,target,api){
  await device(me,api);
  const [a,b]=await Promise.all([api('/api/crypto/exchange/'+me),api('/api/crypto/exchange/'+target)]);
  if(!b.devices.length)throw Error('Empfänger muss SAL Chat mit Phase 2 öffnen. Kein Klartextversand.');
  await checkTrust(me,target,b.devices);
  await checkTrust(me,me,a.devices);
  const ephemeral=await sub().generateKey({name:'ECDH',namedCurve:'P-256'},false,['deriveKey']);
  const pub=b64(await sub().exportKey('raw',ephemeral.publicKey));
  const entries=[];
  for(const [id,rows] of [[me,a.devices],[target,b.devices]])for(const d of rows){
   const iv=crypto.getRandomValues(new Uint8Array(12)), key=await derive(ephemeral.privateKey,d.public_key);
   const aad=enc.encode(JSON.stringify([me,target,id,d.device_id,pub]));
   entries.push({id,d:d.device_id,iv:b64(iv),ct:b64(await sub().encrypt({name:'AES-GCM',iv,additionalData:aad},key,enc.encode(text)))});
  }
  return 'SALENC2:'+JSON.stringify({me,target,pub,entries});
 }
 async function sealRoom(text,me,room,api){
  await device(me,api);
  const data=await api('/api/crypto/rooms/'+room);
  const members=data.members;
  if(!members.some(m=>m.id===me))throw Error('Kein Gruppenmitglied.');
  const ephemeral=await sub().generateKey({name:'ECDH',namedCurve:'P-256'},false,['deriveKey']);
  const pub=b64(await sub().exportKey('raw',ephemeral.publicKey)),entries=[];
  for(const m of members){
   if(!m.devices.length)throw Error('Gruppenmitglied '+m.id+' muss SAL Chat aktualisieren. Kein Klartextversand.');
   await checkTrust(me,m.id,m.devices);
   for(const d of m.devices){
    const iv=crypto.getRandomValues(new Uint8Array(12)),key=await derive(ephemeral.privateKey,d.public_key);
    const aad=enc.encode(JSON.stringify(['room-v3',me,room,m.id,d.device_id,pub]));
    entries.push({id:m.id,d:d.device_id,iv:b64(iv),ct:b64(await sub().encrypt({name:'AES-GCM',iv,additionalData:aad},key,enc.encode(text)))});
   }
  }
  return 'SALENC3:'+JSON.stringify({me,room,pub,entries});
 }
 function missingKey(m){return {...m,body:'🔒 Schlüssel für diese Nachricht fehlt auf diesem Gerät. Über das Sicherheitscenter von einem bisherigen Gerät übertragen.',salEncrypted:true,salDecryptFailed:true};}
 async function openRoom(m,me,api){
  try{const x=JSON.parse(m.body.slice(8)),{d,e}=await receiving(m,me,api,x);
   if(!e)return missingKey(m);
   if(Number(m.sender_id)!==x.me||Number(m.room_id)!==x.room)throw Error('Ungültiger Nachrichtenkontext');
   const key=await derive(d.k.privateKey,x.pub),aad=enc.encode(JSON.stringify(['room-v3',x.me,x.room,me,e.d,x.pub]));
   return {...m,body:dec.decode(await sub().decrypt({name:'AES-GCM',iv:un(e.iv),additionalData:aad},key,un(e.ct))),salEncrypted:true};
  }catch{return {...m,body:'🔒 Nachricht auf diesem Gerät nicht entschlüsselbar',salEncrypted:true,salDecryptFailed:true};}
 }
 async function inspectRoom(me,room,api,current){
  const data=await api('/api/crypto/rooms/'+room);if(!current())return;
  const dialog=document.createElement('dialog');dialog.style.cssText='max-width:min(620px,90vw);max-height:80vh;overflow:auto;padding:20px;overflow-wrap:anywhere;background:Canvas;color:CanvasText';
  const add=(tag,t)=>{const n=document.createElement(tag);n.textContent=t;dialog.append(n);return n;};
  add('h2','Gruppenschlüssel prüfen');add('p','Fingerabdrücke unabhängig mit den jeweiligen Mitgliedern vergleichen.');
  for(const m of data.members){add('h3',m.name+' (#'+m.id+')');if(!m.devices.length){add('p','Keine Schlüssel');continue;}const ids=await fingerprints(m.devices),k=trustKey(me,m.id),old=localStorage.getItem(k);for(const id of ids)add('p',id);const b=add('button','Verglichene Schlüssel übernehmen');b.onclick=()=>{if(current()&&localStorage.getItem(k)===old){localStorage.setItem(k,JSON.stringify(ids));b.disabled=true;}};}
  add('button','Schließen').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove());document.body.append(dialog);dialog.showModal();
 }
 async function open(m,me,api){
  if(m?.body?.startsWith('SALENC3:'))return openRoom(m,me,api);
  if(!m?.body?.startsWith('SALENC2:'))return m;
  try{const x=JSON.parse(m.body.slice(8)),{d,e}=await receiving(m,me,api,x);
   if(!e)return missingKey(m);
   if(Number(m.sender_id)!==x.me||Number(m.recipient_id)!==x.target)throw Error('Ungültiger Nachrichtenkontext');
   const key=await derive(d.k.privateKey,x.pub),aad=enc.encode(JSON.stringify([x.me,x.target,me,e.d,x.pub]));
   return {...m,body:dec.decode(await sub().decrypt({name:'AES-GCM',iv:un(e.iv),additionalData:aad},key,un(e.ct))),salEncrypted:true};
  }catch{return {...m,body:'🔒 Nachricht auf diesem Gerät nicht entschlüsselbar',salEncrypted:true,salDecryptFailed:true};}
 }
 const openText=open;
 async function openWithFile(m,me,api){
  const result=await openText(m,me,api);
  if(!result.salDecryptFailed && m?.attachment?.mime==='application/x-sal-encrypted') return window.SALCryptoFiles.open(result,m);
  return result;
 }
 window.SALCryptoText={device,seal,open:openWithFile,inspect,sealRoom,inspectRoom,archive,archivedKeys};
})();
