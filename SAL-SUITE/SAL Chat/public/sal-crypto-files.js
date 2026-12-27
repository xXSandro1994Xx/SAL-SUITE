/* Experimental encrypted attachments. Metadata is wrapped by the existing text envelope. */
(()=>{
 const mime='application/x-sal-encrypted';
 const b64=a=>{let s='';for(let i=0;i<a.length;i+=16384)s+=String.fromCharCode(...a.subarray(i,i+16384));return btoa(s);};
 const un=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
 const aad=new TextEncoder().encode('SALFILE4');
 async function seal(att,caption){
  const bytes=un(att.content_b64.split(',').pop());if(bytes.length>8000000)throw Error('Anhang maximal 8 MB.');
  const key=crypto.getRandomValues(new Uint8Array(32)),iv=crypto.getRandomValues(new Uint8Array(12));
  const k=await crypto.subtle.importKey('raw',key,'AES-GCM',false,['encrypt']);
  const ct=new Uint8Array(await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad},k,bytes));
  return {attachment:{filename:'encrypted.sal',mime,content_b64:b64(ct)},metadata:'SALFILE4:'+JSON.stringify({key:b64(key),iv:b64(iv),filename:att.filename,mime:att.mime,caption,size:bytes.length})};
 }
 const BLOCK=4194304,LIMIT=2000000000;
 function blockIV(prefix,i){const iv=new Uint8Array(12);iv.set(prefix);new DataView(iv.buffer).setUint32(8,i);return iv;}
 function blockAAD(id,i,size){return new TextEncoder().encode(`SALFILE5:${id}:${i}:${size}`);}
 async function sealLarge(att,caption,api,context,progress){
  const file=att.file;if(!file||file.size<=0||file.size>LIMIT)throw Error('Ungültige Dateigröße.');
  const headers={'X-SAL-Large-Upload':'1','X-SAL-Profile-Context':context};
  const start=await api('/api/large-uploads',{method:'POST',headers,body:{size:file.size}});
  const id=start.id,key=crypto.getRandomValues(new Uint8Array(32)),prefix=crypto.getRandomValues(new Uint8Array(8));
  try{
   if(start.block_size!==BLOCK||start.chunks!==Math.ceil(file.size/BLOCK))throw Error('Upload-Protokoll stimmt nicht.');
   const k=await crypto.subtle.importKey('raw',key,'AES-GCM',false,['encrypt']);
   for(let i=0;i<start.chunks;i++){
    const plain=await file.slice(i*BLOCK,(i+1)*BLOCK).arrayBuffer();
    const ct=await crypto.subtle.encrypt({name:'AES-GCM',iv:blockIV(prefix,i),additionalData:blockAAD(id,i,file.size)},k,plain);
    for(let attempt=0;;attempt++){
     try{const r=await fetch('./api/large-uploads/'+id+'/'+i,{method:'PUT',credentials:'same-origin',headers,body:ct});if(!r.ok)throw Error('Upload HTTP '+r.status);break;}catch(e){if(attempt>=2)throw e;}
    }
    progress(Math.min(file.size,(i+1)*BLOCK),file.size);
   }
   return {attachment:{filename:'encrypted.sal',mime,upload_id:id},metadata:'SALFILE5:'+JSON.stringify({id,key:b64(key),prefix:b64(prefix),filename:att.filename,mime:att.mime,caption,size:file.size})};
  }catch(e){try{await api('/api/large-uploads/'+id,{method:'DELETE',headers});}catch{}throw e;}
 }
 async function open(result,original){
  if(result.salEncrypted&&!result.salDecryptFailed&&result.body.startsWith('SALFILE5:')){
   try{const x=JSON.parse(result.body.slice(9));if(!/^[a-f0-9]{48}$/.test(x.id)||un(x.key).length!==32||un(x.prefix).length!==8||typeof x.filename!=='string'||typeof x.mime!=='string'||typeof x.caption!=='string'||!Number.isInteger(x.size)||x.size<=0||x.size>LIMIT||x.size!==original.attachment.size_bytes)throw Error();return {...result,body:x.caption||'🔒 Verschlüsselter Anhang',attachment:{...original.attachment,filename:x.filename,encryptedFile:true,largeFile:true,metadata:x}};}catch{return {...result,body:'🔒 Anhang nicht entschlüsselbar',attachment:null,salDecryptFailed:true};}
  }
  try{if(result.salDecryptFailed||!result.salEncrypted||!result.body.startsWith('SALFILE4:'))throw Error();const x=JSON.parse(result.body.slice(9));if(un(x.key).length!==32||un(x.iv).length!==12||typeof x.filename!=='string'||typeof x.caption!=='string'||!Number.isInteger(x.size)||x.size<0||x.size>8000000)throw Error();return {...result,body:x.caption||'🔒 Verschlüsselter Anhang',attachment:{...original.attachment,filename:x.filename,encryptedFile:true,metadata:x}};}
  catch{return {...result,body:'🔒 Anhang auf diesem Gerät nicht entschlüsselbar',attachment:null,salDecryptFailed:true};}
 }
 async function decryptBlob(att){const x=att.metadata;if(att.largeFile)throw Error('Bitte den blockweisen Download verwenden.');const r=await fetch(att.url,{credentials:'same-origin',cache:'no-store'});if(!r.ok)throw Error('Anhang nicht verfügbar.');const ct=await r.arrayBuffer();if(ct.byteLength!==x.size+16)throw Error('Ungültige Dateigröße.');const k=await crypto.subtle.importKey('raw',un(x.key),'AES-GCM',false,['decrypt']);const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:un(x.iv),additionalData:aad},k,ct);const safe=/^(image\/(png|jpeg|gif|webp)|audio\/(webm|ogg|mpeg|wav|mp4)|video\/(mp4|webm|ogg))(;.*)?$/i.test(x.mime)?x.mime:'application/octet-stream';return new Blob([plain],{type:safe});}
 async function nativeWriter(x){
  const bridge=window.SALLargeDownload,id=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
  let pending=null;
  bridge.onmessage=e=>{try{const r=JSON.parse(e.data);if(r.id===id&&pending){const p=pending;pending=null;clearTimeout(p.timer);r.ok?p.resolve():p.reject(Error('Android-Speichern abgebrochen oder fehlgeschlagen.'));}}catch{}};
  const send=(op,fields={})=>new Promise((resolve,reject)=>{const timer=setTimeout(()=>{pending=null;reject(Error('Android-Speichern: Zeitüberschreitung.'));},op==='start'?300000:120000);pending={resolve,reject,timer};try{bridge.postMessage(JSON.stringify({id,op,...fields}));}catch(e){clearTimeout(timer);pending=null;reject(e);}});
  try{await send('start',{name:x.filename,size:x.size});}catch(e){bridge.postMessage(JSON.stringify({id,op:'abort'}));throw e;}
  return {write:plain=>send('write',{data:b64(new Uint8Array(plain))}),close:()=>send('close'),abort:()=>send('abort')};
 }
 async function display(att,root,button){
  if(att.largeFile){
   const x=att.metadata;button.disabled=true;let writer;try{if(window.SALLargeDownload){writer=await nativeWriter(x);}else{if(!window.showSaveFilePicker)throw Error('Dateispeicher-API fehlt.');const handle=await window.showSaveFilePicker({suggestedName:x.filename.replace(/[\\/]/g,'_')});writer=await handle.createWritable();}}catch(e){button.disabled=false;throw e;}
   try{const k=await crypto.subtle.importKey('raw',un(x.key),'AES-GCM',false,['decrypt']);for(let i=0;i<Math.ceil(x.size/BLOCK);i++){const r=await fetch(att.url+'/chunks/'+i,{credentials:'same-origin',cache:'no-store'});if(!r.ok)throw Error('Block nicht verfügbar.');const ct=await r.arrayBuffer();if(ct.byteLength!==Math.min(BLOCK,x.size-i*BLOCK)+16)throw Error('Ungültiger Block.');const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:blockIV(un(x.prefix),i),additionalData:blockAAD(x.id,i,x.size)},k,ct);await writer.write(plain);button.textContent='Download '+Math.floor(Math.min(x.size,(i+1)*BLOCK)*100/x.size)+' %';}await writer.close();button.textContent='Erneut herunterladen';}catch(e){await writer.abort().catch(()=>{});button.textContent='Download erneut versuchen';throw e;}finally{button.disabled=false;}return;
  }
  button.disabled=true;let url;try{const blob=await decryptBlob(att);if(!root.isConnected)return;const safe=blob.type;url=URL.createObjectURL(blob);
  const link=document.createElement('a');link.href=url;link.download=att.filename;link.textContent='Datei herunterladen';root.append(link);
  if(safe.startsWith('image/')||safe.startsWith('audio/')||safe.startsWith('video/')){const node=document.createElement(safe.startsWith('image/')?'img':safe.split('/')[0]);node.src=url;node.controls=true;node.style.maxWidth='100%';root.append(node);}
  button.remove();const observer=new MutationObserver(()=>{if(!root.isConnected){URL.revokeObjectURL(url);observer.disconnect();}});observer.observe(document.body,{childList:true,subtree:true});
  }catch(e){if(url)URL.revokeObjectURL(url);button.disabled=false;throw e;}
 }
 window.SALCryptoFiles={seal,sealLarge,open,display,decryptBlob};
})();
