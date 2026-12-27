/* Phase 1: local device identity only. No message encryption yet. */
'use strict';
(() => {
  const pending = new Map();
  function database() {
    return new Promise((resolve,reject) => {
      const r = indexedDB.open('sal-crypto-devices-v1',1);
      r.onupgradeneeded = () => r.result.createObjectStore('devices');
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  }
  async function localDevice(account) {
    if (!isSecureContext || !crypto.subtle) throw Error('HTTPS erforderlich.');
    const db = await database();
    try {
      const existing = await new Promise((resolve,reject) => {
        const r = db.transaction('devices').objectStore('devices').get(account);
        r.onsuccess = () => resolve(r.result); r.onerror = () => reject(r.error);
      });
      if (existing) return existing;
      const keys = await crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'},false,['sign','verify']);
      const raw = new Uint8Array(await crypto.subtle.exportKey('raw',keys.publicKey));
      const id = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)), b=>b.toString(16).padStart(2,'0')).join('');
      const candidate = {keys,device_id:id,public_key:btoa(String.fromCharCode(...raw))};
      return await new Promise((resolve,reject) => {
        const tx = db.transaction('devices','readwrite');
        const store = tx.objectStore('devices'); let result;
        const r = store.get(account);
        r.onsuccess = () => { result = r.result || candidate; if (!r.result) store.add(candidate,account); };
        tx.oncomplete = () => resolve(result); tx.onabort = () => reject(tx.error); tx.onerror = () => reject(tx.error);
      });
    } finally { db.close(); }
  }
  function prepare(me,api) {
    const account = Number(me.id);
    if (!pending.has(account)) {
      const task = (async () => {
        const d = await localDevice(account);
        await api('/api/crypto/devices',{method:'POST',body:{account_id:account,device_id:d.device_id,public_key:d.public_key}});
        return d.device_id;
      })();
      pending.set(account,task);
      task.finally(()=>{if(pending.get(account)===task) pending.delete(account);}).catch(()=>{});
    }
    return pending.get(account);
  }
  async function show(me,api) {
    document.getElementById('salCryptoDialog')?.remove();
    const dialog = document.createElement('dialog'); dialog.id='salCryptoDialog';
    dialog.style.cssText='max-width:min(480px,90vw);border:1px solid #8794a8;border-radius:14px;padding:24px;background:Canvas;color:CanvasText';
    const title=document.createElement('h2'); title.textContent='Sicherheit & Verschlüsselung';
    const warning=document.createElement('p'); warning.textContent='Experimentelle Direkttext-Verschlüsselung. Geräteidentität noch nicht verifiziert; keine produktionsreife E2EE.';
    const status=document.createElement('p'); status.textContent='Gerät wird geprüft …';
    const close=document.createElement('button'); close.textContent='Schließen'; close.onclick=()=>dialog.close();
    dialog.append(title,warning,status,close); document.body.append(dialog); dialog.addEventListener('close',()=>dialog.remove()); dialog.showModal();
    try { const id=await prepare(me,api); const data=await api('/api/crypto/devices'); const own=document.createElement('button');own.textContent='Eigene Geräteschlüssel prüfen';own.onclick=()=>window.SALCryptoText.inspect(Number(me.id),Number(me.id),api,()=>dialog.isConnected).catch(e=>{status.textContent=e.message;});dialog.append(own); status.textContent=`Dieses Gerät registriert: ${id.slice(0,16)}… · Registrierte Geräte: ${data.devices.length}. Kein Recovery Key erforderlich.`; }
    catch(e){status.textContent='Geräteregistrierung nicht verfügbar: '+e.message;}
  }
  window.SALCrypto={prepare,show};
})();
