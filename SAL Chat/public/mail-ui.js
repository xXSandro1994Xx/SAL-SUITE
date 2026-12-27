'use strict';
let mailEnabled=false;
const mailParams=new URLSearchParams(location.hash.slice(1));
let mailPurpose=['activate','reset'].find(key=>mailParams.has(key));
const mailToken=mailPurpose?mailParams.get(mailPurpose):'';
if(mailPurpose)window.history.replaceState(null,'',location.pathname);
function openMail(){
  const confirmation=Boolean(mailPurpose);
  el('mailTitle').textContent=confirmation?(mailPurpose==='activate'?'E-Mail-Adresse bestätigen':'Neues Passwort setzen'):'E-Mail-Link anfordern';
  el('mailPurpose').hidden=confirmation;el('mailAddress').hidden=confirmation;el('mailPass').hidden=mailPurpose!=='reset';
  el('mailForm').elements.email.required=!confirmation;el('mailForm').elements.password.required=mailPurpose==='reset';
  el('mailMessage').textContent='';el('mailDialog').showModal();
}
el('mailHelp').onclick=openMail;
el('mailClose').onclick=()=>{mailPurpose=null;el('mailDialog').close()};
el('mailForm').onsubmit=async e=>{
  e.preventDefault();const inputs=e.target.elements;
  try{
    if(mailPurpose){await api('mail-confirm',{token:mailToken,purpose:mailPurpose,password:inputs.password.value});el('status').textContent='Bestätigt. Du kannst dich jetzt anmelden.'}
    else {await api('mail-request',{email:inputs.email.value,purpose:inputs.purpose.value});el('status').textContent='Wenn ein passendes Konto besteht, erhältst du einen Link.'}
    e.target.reset();mailPurpose=null;el('mailDialog').close();
  }catch(err){el('mailMessage').textContent=err.message}
};
if(mailPurpose)openMail();
el('notifyMe').onchange=async e=>{const box=e.target;try{await api('mail-notify',{enabled:box.checked})}catch(err){box.checked=!box.checked;report(err)}};
api('public-settings').then(cfg=>{
  mailEnabled=cfg.mail;el('mailHelp').hidden=!cfg.mail;el('emailField').hidden=!registering||!cfg.mail;
  if(cfg.logo){
    el('auth').querySelector('img').src=cfg.logo;
    const logo=document.createElement('img');logo.src=cfg.logo;logo.alt='';logo.width=32;logo.height=32;logo.style.verticalAlign='middle';document.querySelector('.brand').prepend(logo,' ');
  }
  for(const id of ['legal','chatLegal'])for(const [key,title] of [['contact','Kontakt'],['imprint','Impressum']]){
    if(!cfg[key])continue;
    const detail=document.createElement('details'),summary=document.createElement('summary');summary.textContent=title;
    const body=document.createElement('p');body.style.whiteSpace='pre-wrap';body.textContent=cfg[key];detail.append(summary,body);el(id).append(detail);
  }
}).catch(report);
