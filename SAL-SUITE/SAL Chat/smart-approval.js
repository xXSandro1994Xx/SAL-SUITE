;(()=>{
 let busy=false, panel=null, shown='', next=0;
 const hex=b=>Array.from(new Uint8Array(b),x=>x.toString(16).padStart(2,'0')).join('');
 const clear=()=>{panel?.remove();panel=null;shown='';};
 async function poll(){
  const bridge=window.SALAppBridge, me=Number(bridge?.getMe()?.id); if(!me){clear();return;} if(busy||Date.now()<next)return;
  busy=true;
  try{
   const api=bridge.api, d=await window.SALCryptoText.device(me,api,true);
   const keys=await api('/api/crypto/exchange/'+me);
   if(!keys.devices?.some(x=>x.device_id===d.device_id)){clear();return;}
   const r=await api('/api/crypto/smart/pending');
   if(Number(bridge.getMe()?.id)!==me){clear();return;}
   const req=r.requests?.find(x=>x.target!==d.device_id);
   if(!req){clear();return;} if(shown===me+':'+req.ticket&&panel?.isConnected)return;
   clear();shown=me+':'+req.ticket;
   panel=document.createElement('section');panel.setAttribute('role','alert');panel.style.cssText='position:fixed;top:70px;right:12px;z-index:2147483640;width:min(360px,calc(100vw - 24px));box-sizing:border-box;background:#142438;color:#fff;padding:18px;border:1px solid #60a5fa;border-radius:16px;box-shadow:0 12px 40px #0008;font:14px system-ui';
   const title=document.createElement('strong');title.textContent='SAL Chat · Neue Geräteanfrage';panel.append(title);
   const msg=document.createElement('p');msg.textContent='Android möchte verbunden werden. Nur bestätigen, wenn du die Anmeldung selbst gestartet hast. Vergleiche den Fingerabdruck auf beiden Geräten: '+req.target;msg.style.overflowWrap='anywhere';panel.append(msg);
   for(const [label,deny] of [['Bestätigen',false],['Ablehnen',true]]){
    const b=document.createElement('button');b.textContent=label;b.style.cssText='margin:4px;padding:10px;border-radius:9px;border:0;background:'+(deny?'#475569':'#2563eb')+';color:white';panel.append(b);
    b.onclick=async()=>{if(busy)return;busy=true;try{
     if(Number(bridge.getMe()?.id)!==me)throw Error('Profil gewechselt');
     const c=await api('/api/crypto/pair/challenge',{method:'POST',body:{ticket:req.ticket,approver:d.device_id}});
     if(c.target!==req.target)throw Error('Falsches Zielgerät');
     const sub=crypto.subtle,pub=await sub.importKey('raw',Uint8Array.from(atob(c.public_key),x=>x.charCodeAt(0)),{name:'ECDH',namedCurve:'P-256'},false,[]);
     const hk=await sub.deriveKey({name:'ECDH',public:pub},d.k.privateKey,{name:'HMAC',hash:'SHA-256',length:256},false,['sign']);
     const proof=hex(await sub.sign('HMAC',hk,new TextEncoder().encode('SAL-pair-v1:'+req.ticket+':'+req.target)));
     if(Number(bridge.getMe()?.id)!==me)throw Error('Profil gewechselt');
     await api(deny?'/api/crypto/smart/deny':'/api/crypto/pair/approve',{method:'POST',body:{ticket:req.ticket,approver:d.device_id,proof,packet:''}});clear();bridge.toast?.(deny?'Gerät abgelehnt':'Gerät bestätigt');
    }catch(e){msg.textContent='Fehler: '+e.message;}finally{busy=false;}};
   } document.body.append(panel);
  }catch(e){next=Date.now()+15000;clear();}finally{busy=false;}
 }
 setInterval(poll,5000);window.addEventListener('focus',poll);
})();
