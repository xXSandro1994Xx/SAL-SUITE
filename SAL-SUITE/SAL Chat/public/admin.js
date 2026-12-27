'use strict';
const byId=id=>document.getElementById(id);
const sections={general:'Allgemeine Einstellungen',users:'Benutzerverwaltung',groups:'Gruppenverwaltung',rights:'Rechteverwaltung',portals:'Portale und APIs',social:'Social Login / SSO'};
function element(tag,text=''){const e=document.createElement(tag);e.textContent=text;return e}
function feedback(text){byId('feedback').textContent=text}
async function request(action,data){
  const res=await fetch('./api.php?action='+action,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{});
  const result=await res.json();if(!res.ok)throw Error(result.error);return result;
}
function link(text,url){const a=element('a',text);a.href=url;return a}
function button(text,run){const b=element('button',text);b.type='button';b.onclick=async()=>{b.disabled=true;try{await run();feedback('Gespeichert.')}catch(e){feedback(e.message)}finally{b.disabled=false}};return b}
function field(parent,name,title,value='',type='text'){
  const label=element('label',title), input=element(type==='textarea'?'textarea':'input');
  if(type!=='textarea')input.type=type;
  input.name=name;input.value=value;label.append(input);parent.append(label);return input;
}
function groupBox(parent,title){
  const box=element('fieldset');box.append(element('legend',title));parent.append(box);return box;
}
function entry(parent,title){const box=element('section');box.className='entry';box.append(element('h3',title));parent.append(box);return box}
let config,accounts;
async function save(action,data){await request(action,data);await render()}
function general(root){
  const cfg=config.settings,form=element('form');root.append(form);
  const brand=groupBox(form,'Darstellung und Anbieter');
  field(brand,'logo','Logo (HTTPS-Bildadresse)',cfg.logo,'url');
  field(brand,'contact','Kontakt',cfg.contact,'textarea');
  field(brand,'imprint','Impressum',cfg.imprint,'textarea');
  const smtp=groupBox(form,'E-Mail-Versand');
  field(smtp,'public_url','Öffentliche Chat-Adresse für E-Mail-Links',cfg.public_url||new URL('./',location.href).href,'url');
  field(smtp,'smtp_host','SMTP-Host',cfg.smtp_host);
  field(smtp,'port','Port',cfg.port||'587','number');
  const tls=element('select');tls.name='tls';tls.add(new Option('STARTTLS','tls'));tls.add(new Option('TLS direkt','ssl'));tls.value=cfg.tls||'tls';const label=element('label','Transportverschlüsselung');label.append(tls);smtp.append(label);
  field(smtp,'smtp_user','SMTP-Benutzer',cfg.smtp_user);
  const pw=field(smtp,'smtp_password','SMTP-Passwort','','password');pw.autocomplete='new-password';if(cfg.has_password)pw.placeholder='Gespeichert – leer lassen zum Beibehalten';
  field(smtp,'from','Absenderadresse',cfg.from,'email');
  const submit=element('button','Einstellungen speichern');submit.className='primary';form.append(submit);
  form.onsubmit=async e=>{e.preventDefault();try{await save('config-save',Object.fromEntries(new FormData(form)));feedback('Einstellungen gespeichert.')}catch(err){feedback(err.message)}};
  const test=groupBox(root,'Gespeicherten Mailserver testen');const to=field(test,'email','Testempfänger','','email');
  test.append(button('Testmail senden',()=>request('mail-test',{email:to.value})));
}
function users(root){
  for(const a of accounts){
    const row=entry(root,a.name);row.append(element('p',a.source+' · '+a.sessions+' aktive Sitzung(en)'));
    const select=element('select');select.setAttribute('aria-label','Gruppe für '+a.name);select.add(new Option('Keine Gruppe',''));
    for(const g of config.groups)select.add(new Option(g.name,String(g.id)));
    select.value=a.group_id??'';row.append(select,button('Gruppe zuweisen',()=>save('group-member',{account:a.id,group:select.value})));
    if(a.sessions>0 && a.id!==currentUser.id)row.append(button('Sitzungen beenden',async()=>{if(confirm('Alle Sitzungen von '+a.name+' beenden?'))await save('revoke',{account:a.id})}));
  }
}
function groups(root){
  const name=field(root,'name','Neue Gruppe');root.append(button('Gruppe erstellen',()=>save('group-create',{name:name.value})));
  for(const g of config.groups){
    const box=entry(root,g.name);box.append(element('p',accounts.filter(a=>a.group_id===g.id).length+' Mitglieder'));
    const rename=field(box,'name','Gruppenname',g.name);
    box.append(button('Umbenennen',()=>save('group-rename',{id:g.id,name:rename.value})));
  }
}
function rights(root){
  root.append(element('p','Konten ohne Gruppe dürfen lesen und schreiben. Gruppenrechte vergeben keine Adminrechte.'));
  if(!config.groups.length)root.append(link('Zuerst eine Gruppe erstellen','#groups'));
  for(const g of config.groups){
    const box=entry(root,g.name),label=element('label','Nachrichten senden'),check=element('input');check.type='checkbox';check.checked=g.can_send;label.prepend(check);box.append(label,button('Rechte speichern',()=>save('group-right',{id:g.id,send:check.checked})));
  }
}
function integrations(root,social){
  if(!social){for(const [p,title] of [['music','SAL Music'],['video','SAL Videos'],['social','SAL Social']]){const box=entry(root,title+' – Schnittstelle');const url=field(box,'url','Basisadresse',config.settings['platform_'+p+'_url'],'url');const key=field(box,'key','API-Key','','password');key.placeholder=config.settings['platform_'+p+'_has_key']?'Gespeichert – leer lassen':'API-Key eingeben';box.append(button('Speichern',()=>save('platform-save',{platform:p,url:url.value,key:key.value})),button('API-Key entfernen',()=>save('platform-save',{platform:p,url:url.value,key:'',clear:true})));}}
  if(!config.suite){root.append(element('p','Die öffentliche Suite-Adresse SAL_PUBLIC_URL ist für diesen Chat noch nicht eingerichtet.'));return}
  const base=config.suite;
  if(social){
    root.append(element('p','Der Chat verwendet den Social Login der SAL Suite. Client-ID und Secret werden zentral gepflegt. Nach Freischaltung den Anbieter im eigenen Suite-Konto verknüpfen.'));
    for(const [key,title] of Object.entries({google:'Google',youtube:'YouTube',facebook:'Facebook',tiktok:'TikTok'})){
      const box=entry(root,title);const cb=field(box,'callback','Beim Anbieter einzutragende Callback-URL',base+'/auth/social/'+key+'/callback');cb.readOnly=true;
      const consoles={google:'https://console.cloud.google.com/apis/credentials',youtube:'https://console.cloud.google.com/apis/credentials',facebook:'https://developers.facebook.com/apps/',tiktok:'https://developers.tiktok.com/apps/'};
      box.append(link('Anbieter-Konsole öffnen',consoles[key]),element('br'),link('Client-ID / API-Key und Secret in der Suite verwalten',base+'/?tab=admin&sec=social_login#provider-'+key));
    }
  }else{
    for(const [name,path,api,sso] of [['SAL Suite','/','/api/platform-domains'],['SAL Music','/SALMUSIC/','/SALMUSIC/api/agency/v1/admin/overview','/agency/music-login'],['SAL Videos','/SALVideos/','/SALVideos/api/channels','/agency/video-login'],['SAL Social','/SALSocial/','/SALSocial/api/admin/modules','/agency/social-login'],['SAL Chat',null,null,'/agency/chat-login']]){
      const box=entry(root,name);box.append(link('Portal öffnen',path?base+path:'./'));
      if(api)box.append(element('p','API (GET):'),element('code',base+api));
      if(sso)box.append(element('p','Suite-SSO-Endpunkt:'),element('code',base+sso));
    }
    root.append(element('p','Chat-API (eigene Sitzung):'),element('code',new URL('./api.php?action=me',location.href).href));
  }
}
let currentUser,generation=0;
async function render(){
  const version=++generation;
  try{
    const [nextConfig,nextAccounts]=await Promise.all([request('configuration'),request('admin')]);
    if(version!==generation)return;
    config=nextConfig;accounts=nextAccounts;
    const hash=location.hash.slice(1),key=Object.hasOwn(sections,hash)?hash:'general';
    byId('tabs').replaceChildren(...Object.entries(sections).map(([id,title])=>{const a=link(title,'#'+id);if(id===key)a.setAttribute('aria-current','page');return a}));
    byId('heading').textContent=sections[key];const root=byId('content');root.replaceChildren();
    ({general,users,groups,rights,portals:r=>integrations(r,false),social:r=>integrations(r,true)})[key](root);
    byId('workspace').hidden=false;
  }catch(e){byId('workspace').hidden=true;feedback(e.message)}
}
window.addEventListener('hashchange',()=>{feedback('');render()});
request('me').then(user=>{currentUser=user;return render()}).catch(e=>feedback(e.message));
