(() => {
  const selections=[...document.querySelectorAll('.pc-select')],toolbar=document.getElementById('pc-toolbar');
  if(!toolbar)return;
  const count=document.getElementById('pc-count');
  const selected=()=>selections.filter(x=>x.checked).map(x=>Number(x.value));
  const refresh=()=>{const n=selected().length;toolbar.hidden=!n;count.textContent=n+' ausgewählt';};selections.forEach(x=>x.addEventListener('change',refresh));
  const modal=(title)=>{const dialog=document.createElement('dialog');dialog.style.cssText='width:min(720px,94vw);max-height:85vh;overflow:auto;border:0;border-radius:12px;padding:22px';const header=document.createElement('div');header.style.cssText='display:flex;justify-content:space-between;align-items:center';const h=document.createElement('h2');h.textContent=title;const close=document.createElement('button');close.type='button';close.textContent='✕';close.onclick=()=>dialog.close();header.append(h,close);dialog.append(header);dialog.addEventListener('close',()=>dialog.remove(),{once:true});document.body.append(dialog);dialog.showModal();return dialog;};
  const controls=document.getElementById('pc-new');
  if (controls) {
    const menu = controls.querySelector('details');
    controls.querySelectorAll('[data-create]').forEach(button => button.addEventListener('click', () => {
      const kind = button.dataset.create;
      menu.open = false;
      const source = controls.querySelector(kind === 'upload' ? '[data-create-form="upload"]' : '[data-create-form="document"]');
      const form = source.cloneNode(true);
      form.hidden = false;
      if (kind !== 'upload') {
        form.elements.kind.value = kind;
        const link = form.elements.link;
        link.closest('label').style.display = kind === 'link' ? '' : 'none';
        link.required = kind === 'link';
      }
      const dialog = modal(button.textContent.trim());
      dialog.append(form);
      form.querySelector('input:not([type=hidden])')?.focus();
    }));
    document.addEventListener('click', event => { if (!controls.contains(event.target)) menu.open = false; });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') menu.open = false; });
  }
  document.querySelectorAll('a[href^="/agency/private-cloud/share/"]').forEach(link=>link.addEventListener('click',event=>{event.preventDefault();const dialog=modal('Teilen');const frame=document.createElement('iframe');frame.src=link.href;frame.title='Freigaben verwalten';frame.style.cssText='width:100%;height:60vh;border:0';dialog.append(frame);}));
  document.querySelectorAll('.pc-rename').forEach(button=>button.onclick=()=>{const input=document.createElement('input'),save=document.createElement('button'),cancel=document.createElement('button');input.value=button.dataset.name;input.style.width='180px';save.type=cancel.type='button';save.textContent='Speichern';cancel.textContent='Abbrechen';button.after(input,save,cancel);button.hidden=true;input.focus();cancel.onclick=()=>{input.remove();save.remove();cancel.remove();button.hidden=false;};save.onclick=async()=>{const form=new FormData();form.set('name',input.value);save.disabled=true;try{const response=await fetch('/agency/private-cloud/rename/'+button.dataset.id,{method:'POST',credentials:'same-origin',body:form});if(!response.ok){let data=await response.json().catch(()=>({}));throw new Error(data.detail||'Umbenennen fehlgeschlagen.');}location.reload();}catch(error){alert(error.message);save.disabled=false;}};});
  async function bulk(action,ids,target_id=null){const response=await fetch('/agency/private-cloud/bulk',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,ids,target_id})});if(!response.ok){const data=await response.json().catch(()=>({}));throw new Error(data.detail||'Aktion fehlgeschlagen.');}return response;}
  toolbar.querySelectorAll('[data-action]').forEach(button=>button.onclick=async()=>{const ids=selected(),action=button.dataset.action;if(!ids.length)return;
    if(action==='delete'){if(!confirm('Ausgewählte Dateien und Ordner mit ihrem Inhalt endgültig löschen? Freigaben werden entfernt.'))return;button.disabled=true;try{await bulk(action,ids);location.reload();}catch(error){alert(error.message);button.disabled=false;}return;}
    if(action==='zip'){button.disabled=true;try{const response=await bulk(action,ids),blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='private-cloud.zip';a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);}catch(error){alert(error.message);}finally{button.disabled=false;}return;}
    const dialog=modal(action==='move'?'Verschieben nach':'Kopieren nach'),path=document.createElement('p'),list=document.createElement('div'),back=document.createElement('button'),finish=document.createElement('button'),message=document.createElement('p');let current=null,folders=[];back.type=finish.type='button';back.textContent='Eine Ebene zurück';finish.textContent=action==='move'?'Hierher verschieben':'Hierher kopieren';dialog.append(path,back,list,message,finish);
    function render(){path.textContent=current===null?'Private Cloud':(folders.find(f=>f.id===current)?.name||'Ordner');list.replaceChildren();for(const folder of folders.filter(f=>f.parent_id===current)){const b=document.createElement('button');b.type='button';b.style.cssText='display:block;width:100%;text-align:left;margin:6px 0';b.textContent='📁 '+folder.name;b.onclick=()=>{current=folder.id;render();};list.append(b);}back.disabled=current===null;}
    back.onclick=()=>{current=folders.find(f=>f.id===current)?.parent_id??null;render();};finish.onclick=async()=>{finish.disabled=true;try{await bulk(action,ids,current);location.reload();}catch(error){message.textContent=error.message;finish.disabled=false;}};
    try{const hidden=new URLSearchParams(location.search).get('hidden')==='1'?'?hidden=1':'';const response=await fetch('/agency/private-cloud/folders'+hidden,{credentials:'same-origin'});if(!response.ok)throw new Error('Ordner konnten nicht geladen werden.');folders=await response.json();render();}catch(error){message.textContent=error.message;finish.disabled=true;}
  });
})();
(() => {
  const preview=document.getElementById('pc-preview'),player=document.getElementById('sal-global-player');
  preview?.querySelector('[data-close]').addEventListener('click',()=>preview.close());
  document.querySelectorAll('[data-pc-preview]').forEach(button=>button.addEventListener('click',()=>{
    preview.querySelector('[data-title]').textContent=button.dataset.pcName;
    preview.querySelector('iframe').src='/agency/private-cloud/preview/'+button.dataset.pcPreview;
    preview.showModal();
  }));
  if(player){
    const audio=player.querySelector('audio'),label=player.querySelector('[data-name]'),saved=JSON.parse(sessionStorage.getItem('sal-private-cloud-player')||'null');
    function remember(){if(audio.src)sessionStorage.setItem('sal-private-cloud-player',JSON.stringify({src:audio.src,name:label.textContent,time:audio.currentTime||0}));}
    if(saved?.src&&!audio.src){audio.src=saved.src;label.textContent=saved.name||'Audio';player.classList.add('is-open');audio.addEventListener('loadedmetadata',()=>{audio.currentTime=saved.time||0;},{once:true});}
    document.querySelectorAll('[data-pc-audio]').forEach(button=>button.addEventListener('click',async()=>{
      audio.src=button.dataset.pcAudio;label.textContent=button.dataset.pcName;player.classList.add('is-open');
      try{await audio.play();}catch(_){/* Browser verlangt gegebenenfalls noch einen Klick auf Play. */} remember();
    }));
    audio.addEventListener('timeupdate',()=>{if(Math.floor(audio.currentTime)%5===0)remember();});
    window.addEventListener('pagehide',remember);
    player.querySelector('[data-close]').addEventListener('click',()=>{audio.pause();audio.removeAttribute('src');audio.load();player.classList.remove('is-open');sessionStorage.removeItem('sal-private-cloud-player');});
  }
  function shareDialog(){
    const dialog=document.createElement('dialog');dialog.className='pc-share-dialog';dialog.style.cssText='width:min(650px,94vw);border:0;border-radius:12px;padding:22px;box-shadow:0 16px 48px #0f172a55';
    dialog.innerHTML='<header style="display:flex;justify-content:space-between;gap:12px"><h2 style="margin:0">Teilen</h2><button type="button" data-close>×</button></header><p data-status></p><form style="display:grid;gap:10px"><label>Mit wem teilen<select name="target"></select></label><label>Recht<select name="permission"><option value="read">Nur lesen</option><option value="edit">Bearbeiten</option><option value="upload">Nur Upload</option></select></label><label data-code hidden>Öffentlicher Link-Code <input name="custom_code" maxlength="64" pattern="[A-Za-z0-9_-]{3,64}" placeholder="zufällig, wenn leer"></label><label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="hide_download"> Download verbergen</label><button>Freigabe erstellen</button></form><h3>Bestehende Freigaben</h3><div data-list></div>';
    dialog.querySelector('[data-close]').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove(),{once:true});document.body.append(dialog);dialog.showModal();return dialog;
  }
  document.querySelectorAll('[data-pc-share]').forEach(button=>button.addEventListener('click',async()=>{
    const dialog=shareDialog(),form=dialog.querySelector('form'),target=form.elements.target,status=dialog.querySelector('[data-status]'),list=dialog.querySelector('[data-list]'),code=form.querySelector('[data-code]'),itemId=button.dataset.pcShare;
    function draw(data){target.replaceChildren();const own=document.createElement('option');own.value='';own.textContent='Bitte auswählen …';target.append(own);const pub=document.createElement('option');pub.value='public';pub.textContent='Öffentlichen Link erstellen';target.append(pub);for(const user of data.users){const o=document.createElement('option');o.value='u:'+user.id;o.textContent='Benutzer: '+user.name;target.append(o);}for(const group of data.groups){const o=document.createElement('option');o.value='g:'+group;o.textContent='Gruppe: '+group;target.append(o);}list.replaceChildren();if(!data.shares.length){list.textContent='Noch keine Freigaben.';return;}for(const share of data.shares){const row=document.createElement('div');row.style.cssText='display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:8px 0;border-top:1px solid #e2e8f0';const text=document.createElement('span');text.textContent=share.label+' · '+({read:'Nur lesen',edit:'Bearbeiten',upload:'Nur Upload'}[share.permission]||share.permission)+(share.hide_download?' · Download verborgen':'');row.append(text);if(share.url){const copy=document.createElement('button');copy.type='button';copy.textContent='Link kopieren';copy.onclick=()=>navigator.clipboard.writeText(share.url);row.append(copy);}const remove=document.createElement('button');remove.type='button';remove.textContent='Entfernen';remove.onclick=async()=>{const response=await fetch('/agency/private-cloud/shares/'+itemId+'/'+share.id+'/remove',{method:'POST',credentials:'same-origin'});if(!response.ok){status.textContent='Freigabe konnte nicht entfernt werden.';return;}draw(await response.json());};row.append(remove);list.append(row);}}
    target.onchange=()=>code.hidden=target.value!=='public';
    try{const response=await fetch('/agency/private-cloud/shares/'+itemId,{credentials:'same-origin'});if(!response.ok)throw new Error();draw(await response.json());}catch(_){status.textContent='Freigaben konnten nicht geladen werden.';}
    form.onsubmit=async event=>{event.preventDefault();if(!target.value){status.textContent='Bitte ein Ziel auswählen.';return;}status.textContent='Speichert …';const response=await fetch('/agency/private-cloud/shares/'+itemId,{method:'POST',credentials:'same-origin',body:new FormData(form)});if(!response.ok){const data=await response.json().catch(()=>({}));status.textContent=data.detail||'Freigabe konnte nicht erstellt werden.';return;}form.reset();code.hidden=true;status.textContent='Freigabe erstellt.';draw(await response.json());};
  }));
})();
