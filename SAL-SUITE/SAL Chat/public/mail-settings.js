/* SAL Chat mailbox management — independent AJAX modal. */
(() => {
  const B = () => window.SALAppBridge;
  const esc = v => B().esc(String(v ?? ''));
  function open() {
    B().openModal('E-Mail-Postfächer', body => {
      const root = document.createElement('section'); root.className = 'mail-settings'; body.append(root);
      const owner = B().getMe()?.id;
      const valid = () => root.isConnected && B().getMe()?.id === owner;
      async function list() {
        root.innerHTML = '<p class="muted">Postfächer werden geladen …</p>';
        try {
          const {accounts = []} = await B().api('/api/mail/accounts'); if (!valid()) return;
          root.innerHTML = `<p class="muted">Verwalte die Postfächer deiner aktuellen Identität.</p><button class="btn-primary" data-add>＋ Postfach hinzufügen</button><div class="ms-list"></div>`;
          root.querySelector('[data-add]').onclick = () => edit();
          const wrap = root.querySelector('.ms-list');
          if (!accounts.length) wrap.textContent = 'Noch keine Postfächer verbunden.';
          for (const a of accounts) {
            const row = document.createElement('article'); row.className = 'ms-account';
            row.innerHTML = `<div><strong>${esc(a.label)}</strong><small>${esc(a.email_address)}</small></div><button class="btn-secondary btn-sm">Bearbeiten</button><button class="ghost-btn danger-text">Entfernen</button>`;
            const [editBtn, del] = row.querySelectorAll('button'); editBtn.onclick = () => edit(a);
            del.onclick = async () => { if (!confirm('Postfach trennen? Nachrichten auf dem Mailserver bleiben erhalten.')) return; try { await B().api('/api/mail/accounts/'+a.id,{method:'DELETE'}); refresh(); if(valid()) list(); } catch(e){B().toast(e.message,true);} };
            wrap.append(row);
          }
        } catch(e) { if(valid()) root.textContent = e.message; }
      }
      function refresh(){ window.SALFeatures?.refreshMailAccounts(); }
      function edit(a = {}) {
        const me = B().getMe() || {};
        const meEmail = String(me.contact_email || me.email || '').trim();
        const isSalMail = !a.id && meEmail.toLowerCase().endsWith('@example.local');
        const init = a.id ? a : {
          label: isSalMail ? 'SAL Mail' : '',
          email_address: meEmail,
          username: meEmail,
          imap_host: isSalMail ? 'example.local' : '',
          smtp_host: isSalMail ? 'example.local' : '',
          imap_port: 993,
          smtp_port: 587,
          imap_ssl: true,
          smtp_security: 'starttls',
        };
        const field = (name,label,type='text',fallback='') => `<label><span>${label}</span><input name="${name}" type="${type}" value="${esc(init[name] ?? fallback)}" ${['email_address','imap_host','smtp_host','imap_port','smtp_port'].includes(name)?'required':''}></label>`;
        root.innerHTML = `<button class="ghost-btn" data-back>← Alle Postfächer</button><h3>${a.id?'Postfach bearbeiten':'Postfach hinzufügen'}</h3><form class="stack-form">${field('label','Bezeichnung')}${field('email_address','E-Mail-Adresse','email')}<button type="button" class="btn-secondary" data-discover>Server automatisch erkennen</button>${field('username','Benutzername (optional)')}<label><span>Passwort ${a.id?'(leer = unverändert)':''}</span><input name="password" type="password" autocomplete="new-password" ${a.id?'':'required'}></label><div class="ms-server"><strong>Posteingang · IMAP</strong><div class="ms-grid">${field('imap_host','Server')}${field('imap_port','Port','number',993)}</div><label>TLS-Modus<select name="imap_ssl"><option value="true">SSL/TLS</option><option value="false">STARTTLS</option></select></label></div><div class="ms-server"><strong>Postausgang · SMTP</strong><div class="ms-grid">${field('smtp_host','Server')}${field('smtp_port','Port','number',587)}</div><label>TLS-Modus<select name="smtp_security"><option value="starttls">STARTTLS</option><option value="ssl">SSL/TLS</option></select></label></div><div class="ms-result" role="status" aria-live="polite"></div><div class="ms-actions"><button type="button" class="btn-secondary" data-test>Verbindung testen</button><button class="btn-primary" type="submit">Speichern</button></div></form>`;
        const f=root.querySelector('form'), result=root.querySelector('.ms-result'), e=f.elements;
        e.imap_ssl.value=String(init.imap_ssl ?? true); e.smtp_security.value=init.smtp_security || 'starttls';
        if (isSalMail) result.textContent = 'SAL Mail (example.local) wurde vorausgefüllt. Passwort eingeben und Verbindung testen.';
        root.querySelector('[data-back]').onclick=list;
        const payload=()=>({...Object.fromEntries(new FormData(f)),imap_port:Number(e.imap_port.value),smtp_port:Number(e.smtp_port.value),imap_ssl:e.imap_ssl.value==='true'});
        let busy=false;
        async function run(fn){if(busy)return;busy=true;f.querySelectorAll('button').forEach(b=>b.disabled=true);try{await fn();}catch(err){result.textContent=err.message;}finally{busy=false;f.querySelectorAll('button').forEach(b=>b.disabled=false);}}
        const discover=()=>run(async()=>{if(!e.email_address.reportValidity())return;const address=e.email_address.value;result.textContent='Suche Mailserver …';const d=await B().api('/api/mail/discover?address='+encodeURIComponent(address));if(!valid()||!f.isConnected||e.email_address.value!==address)return;for(const k of ['imap_host','smtp_host','imap_port','smtp_port','imap_ssl','smtp_security','username'])e[k].value=String(d[k]);result.textContent=d.note;});
        f.querySelector('[data-discover]').onclick=discover;
        e.email_address.onchange=()=>{
          const val = String(e.email_address.value || '').trim().toLowerCase();
          if (!a.id && val.endsWith('@example.local')) {
            e.imap_host.value = 'example.local';
            e.smtp_host.value = 'example.local';
            e.imap_port.value = '993';
            e.smtp_port.value = '587';
            e.imap_ssl.value = 'true';
            e.smtp_security.value = 'starttls';
            if (!e.username.value) e.username.value = e.email_address.value.trim();
            if (!e.label.value) e.label.value = 'SAL Mail';
            result.textContent = 'SAL Mail (example.local) erkannt.';
            return;
          }
          if(!a.id&&!e.imap_host.value&&!e.smtp_host.value)discover();
        };
        e.imap_ssl.onchange=()=>{e.imap_port.value=e.imap_ssl.value==='true'?993:143;};e.smtp_security.onchange=()=>{e.smtp_port.value=e.smtp_security.value==='ssl'?465:587;};
        f.querySelector('[data-test]').onclick=()=>{if(!f.reportValidity())return;run(async()=>{result.textContent='Prüfe IMAP und SMTP …';const d=await B().api('/api/mail/test?acc_id='+(a.id||0),{method:'POST',body:payload()});result.textContent=['IMAP','SMTP'].map(k=>`${d[k.toLowerCase()].ok?'✓':'✗'} ${k}: ${d[k.toLowerCase()].detail}`).join('\n');});};
        f.onsubmit=ev=>{ev.preventDefault();run(async()=>{result.textContent='Prüfe und speichere …';await B().api('/api/mail/accounts'+(a.id?'/'+a.id:''),{method:a.id?'PUT':'POST',body:payload()});B().toast('Postfach gespeichert.');refresh();if(valid())list();});};
      }
      list();
    });
  }
  window.SALMailSettings={open};
})();
