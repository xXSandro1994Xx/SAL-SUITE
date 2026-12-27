"""ManageSieve over verified STARTTLS; preserve existing scripts."""
import base64, json, os, re, socket, ssl
from html import escape
from fastapi import Depends, HTTPException, Request

BASE='/agency/sal-mail/sieve'
NAME='sal-mail-rules'

def quote(s):
    if not isinstance(s,str) or not s or len(s)>500 or any(ord(c)<32 or ord(c)==127 for c in s): raise ValueError('Ungültiger Regelwert')
    return '"'+s.replace('\\','\\\\').replace('"','\\"')+'"'

def vacation_rule(v):
    from datetime import date
    if not isinstance(v,dict): raise ValueError('Ungültige Abwesenheit')
    start=date.fromisoformat(str(v.get('start',''))); end=date.fromisoformat(str(v.get('end','')))
    if end<start: raise ValueError('Enddatum vor Startdatum')
    subject=quote(v.get('subject','Abwesenheit'))
    body=v.get('body','')
    if not isinstance(body,str) or not body.strip() or len(body)>8000 or any(ord(c)<32 and c not in '\r\n\t' for c in body): raise ValueError('Ungültiger Antworttext')
    body=body.replace('\r\n','\n').replace('\r','\n')
    literal='text:\r\n'+'\r\n'.join('.'+line if line.startswith('.') else line for line in body.split('\n'))+'\r\n.\r\n'
    return 'if allof (currentdate :value "ge" "date" '+quote(start.isoformat())+', currentdate :value "le" "date" '+quote(end.isoformat())+', not exists ["List-Id", "List-Unsubscribe"], not header :matches "Auto-Submitted" "auto-*", not header :is "Precedence" ["bulk", "list", "junk"]) { vacation :days 7 :subject '+subject+' '+literal+'; }'

def compile_rules(rules, spam=None, vacation=None):
    if not isinstance(rules,list) or len(rules)>100: raise ValueError('Maximal 100 Regeln')
    requires=set(); lines=[]
    if spam:
        if not isinstance(spam,dict): raise ValueError('Ungültiger Spamfilter')
        folder=spam.get('folder','Junk')
        requires.add('fileinto')
        for key in ('allow','block'):
            entries=spam.get(key,[])
            if not isinstance(entries,list) or len(entries)>100: raise ValueError('Maximal 100 Absender pro Liste')
            for addr in entries:
                if not isinstance(addr,str) or not re.fullmatch(r'[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+',addr): raise ValueError('Ungültige Absenderadresse')
                # From is not authenticated: allow only bypasses local filing, never SMTP checks.
                cmd='keep' if key=='allow' else 'fileinto '+quote(folder)
                lines.append('if address :is "From" '+quote(addr)+' { '+cmd+'; stop; }')
        if spam.get('marked') is True:
            lines.append('if header :is "X-Spam" "Yes" { fileinto '+quote(folder)+'; stop; }')
    if vacation:
        requires.update(('vacation','date','relational'))
        lines.append(vacation_rule(vacation))
    for r in rules:
        if not isinstance(r,dict): raise ValueError('Ungültige Regel')
        if not r.get('enabled',True): continue
        field={'from':'From','to':'To','subject':'Subject'}.get(r.get('field'))
        op={'contains':':contains','is':':is','not':'not'}.get(r.get('op'))
        if not field or not op: raise ValueError('Ungültige Bedingung')
        test=('not header :contains' if op=='not' else 'header '+op)+' '+quote(field)+' '+quote(r.get('value'))
        action=r.get('action'); v=r.get('target','')
        if action=='fileinto': requires.add('fileinto'); cmd='fileinto '+quote(v)
        elif action=='redirect':
            if not isinstance(v,str) or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+',v): raise ValueError('Ungültige Weiterleitungsadresse')
            cmd='redirect '+quote(v)
        elif action=='read': requires.add('imap4flags'); cmd='addflag '+quote('\\Seen')
        elif action=='vacation': requires.add('vacation'); cmd='vacation :days 7 '+quote(v)
        elif action=='keep': cmd='keep'
        else: raise ValueError('Ungültige Aktion')
        lines.append('if '+test+' { '+cmd+'; '+('stop; ' if r.get('stop',True) else '')+'}')
    return '# SAL Mail\r\n'+('require ['+', '.join(map(quote,sorted(requires)))+'];\r\n' if requires else '')+'\r\n'.join(lines)+'\r\n'

class Sieve:
    def __init__(self,address,password):
        host=os.getenv('SAL_MAIL_SIEVE_HOST',os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')))
        self.sock=socket.create_connection((host,int(os.getenv('SAL_MAIL_SIEVE_PORT','4190'))),timeout=15)
        self.f=self.sock.makefile('rb')
        try:
            self.response(); self.command('STARTTLS'); self.f.close()
            self.sock=ssl.create_default_context().wrap_socket(self.sock,server_hostname=host); self.f=self.sock.makefile('rb'); self.response()
            token=base64.b64encode(('\0'+address+'\0'+password).encode()).decode(); self.command('AUTHENTICATE "PLAIN" "'+token+'"')
        except Exception: self.close(); raise
    def close(self):
        self.f.close(); self.sock.close()
    def response(self):
        rows=[]; total=0
        while True:
            line=self.f.readline(65537)
            if not line or len(line)>65536: raise ValueError('ManageSieve Antwort ungültig')
            total+=len(line)
            if total>2097152: raise ValueError('Antwort zu groß')
            if re.match(rb'^OK(?:\s|$)',line,re.I): return rows
            if re.match(rb'^(NO|BYE)(?:\s|$)',line,re.I): raise ValueError('ManageSieve hat den Befehl abgelehnt')
            m=re.fullmatch(rb'\{(\d+)\+?\}\r\n',line)
            if m:
                n=int(m[1]); total+=n
                if total>2097152: raise ValueError('Skript zu groß')
                rows.append(self.f.read(n).decode('utf-8')); self.f.readline(65537)
            else: rows.append(line.decode('utf-8').strip())
    def command(self,s): self.sock.sendall(s.encode()+b'\r\n'); return self.response()
    def put(self,script):
        data=script.encode(); self.sock.sendall(('PUTSCRIPT '+quote(NAME)+' {'+str(len(data))+'+}\r\n').encode()+data+b'\r\n'); return self.response()

def install(app,get_db,account,origin,allowed):
    def page(db,user):
        options=''.join('<option>'+escape(a)+'</option>' for a in allowed(db,user))
        return '''<div id="sal-sieve"><p>Regeln werden als separates Skript gespeichert. Andere Skripte bleiben erhalten. Aktivierung ersetzt das bisher aktive Skript.</p><label>Mailbox<select id="sv-address">'''+options+'''</select></label><label>Mail-Passwort<input id="sv-password" type="password" autocomplete="current-password"></label><button type="button" id="sv-list">Skripte abrufen</button><pre id="sv-status"></pre><fieldset><legend>Spamfilter (optional)</legend><label><input type="checkbox" id="sv-spam"> Spamregeln einfügen</label><label>Spamordner<input id="sv-junk" value="Junk"></label><label>Erlaubte Absender (eine Adresse pro Zeile)<textarea id="sv-allow"></textarea></label><label>Blockierte Absender<textarea id="sv-block"></textarea></label><label><input type="checkbox" id="sv-marked" checked> X-Spam: Yes in Spamordner verschieben</label><p>Erlaubte Absender umgehen nur diese lokalen Regeln; From kann gefälscht sein. Vorhandene Regeln beim Speichern vollständig erneut eingeben.</p></fieldset><fieldset><legend>Abwesenheitsassistent</legend><label><input type="checkbox" id="sv-vacation"> Aktiv</label><label>Von<input type="date" id="sv-start"></label><label>Bis einschließlich<input type="date" id="sv-end"></label><label>Betreff<input id="sv-subject" value="Abwesenheit"></label><label>Antwort<textarea id="sv-body"></textarea></label><p>Maximal eine Antwort pro Absender in sieben Tagen. Alle bisherigen Regeln erneut angeben.</p></fieldset><div id="sv-rules"></div><button type="button" id="sv-add">Regel hinzufügen</button><button type="button" id="sv-save">Prüfen und speichern</button><button type="button" id="sv-activate">SAL-Regeln aktivieren</button><button type="button" id="sv-restore">Ausgewähltes Skript aktivieren</button><select id="sv-scripts"></select><pre id="sv-preview"></pre></div><script src="/agency/sal-mail/sieve/editor.js"></script>'''
    @app.get(BASE+'/editor.js')
    def js(user=Depends(account)):
        from fastapi.responses import Response
        return Response(JS,media_type='application/javascript')
    @app.post(BASE+'/manage')
    async def manage(request:Request,db=Depends(get_db),user=Depends(account)):
        origin(request)
        raw=await request.body()
        if len(raw)>100000: raise HTTPException(413)
        try: d=json.loads(raw); address=d['address']; password=d['password']; op=d['op']
        except (ValueError,KeyError,TypeError): raise HTTPException(422,'Ungültige Anfrage')
        if address not in allowed(db,user): raise HTTPException(403)
        if not isinstance(password,str) or not password or len(password)>512 or '\0' in password: raise HTTPException(422,'Ungültiges Passwort')
        from starlette.concurrency import run_in_threadpool
        def work():
            s=Sieve(address,password)
            try:
                if op=='list': return {'scripts':s.command('LISTSCRIPTS')}
                if op=='save':
                    script=compile_rules(d.get('rules'),d.get('spam'),d.get('vacation')); s.put(script); return {'preview':script,'message':'Skript gespeichert; falls bereits aktiv, gelten Änderungen sofort.'}
                if op=='activate': s.command('SETACTIVE '+quote(NAME)); return {'message':'SAL-Regeln aktiv'}
                if op=='restore': s.command('SETACTIVE '+quote(d.get('script'))); return {'message':'Skript aktiviert'}
                raise ValueError('Unbekannte Aktion')
            finally: s.close()
        try: return await run_in_threadpool(work)
        except (OSError,ValueError) as ex: raise HTTPException(502,str(ex) if isinstance(ex,ValueError) else 'ManageSieve Verbindung fehlgeschlagen')
    return page

JS=r'''(()=>{const root=document.getElementById('sal-sieve');if(!root)return;const $=id=>root.querySelector('#sv-'+id);function add(){const row=document.createElement('fieldset');row.innerHTML='<select data-k="field"><option value="from">Absender</option><option value="to">Empfänger</option><option value="subject">Betreff</option></select><select data-k="op"><option value="contains">enthält</option><option value="is">ist gleich</option><option value="not">enthält nicht</option></select><input data-k="value" placeholder="Suchwert"><select data-k="action"><option value="fileinto">In Ordner verschieben</option><option value="redirect">Weiterleiten</option><option value="read">Als gelesen markieren</option><option value="vacation">Abwesenheitsantwort</option><option value="keep">Behalten</option></select><input data-k="target" placeholder="Ordner / Adresse / Antwort"><label><input type="checkbox" data-k="enabled" checked> Aktiv</label><label><input type="checkbox" data-k="stop" checked> Weitere Regeln stoppen</label><button type="button">Entfernen</button>';row.querySelector('button').onclick=()=>row.remove();$('rules').append(row)}$('add').onclick=add;add();async function run(op){if((op==='save'||op==='activate'||op==='restore')&&!confirm('Regeln ändern? Bestehende aktive SAL-Regeln können sofort ersetzt werden.'))return;const rules=[...$('rules').children].map(r=>Object.fromEntries([...r.querySelectorAll('[data-k]')].map(x=>[x.dataset.k,x.type==='checkbox'?x.checked:x.value])));try{const r=await fetch('/agency/sal-mail/sieve/manage',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op,address:$('address').value,password:$('password').value,rules:rules.filter(r=>r.value.trim()||r.target.trim()),vacation:$('vacation').checked?{start:$('start').value,end:$('end').value,subject:$('subject').value,body:$('body').value}:null,spam:$('spam').checked?{folder:$('junk').value,allow:$('allow').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),block:$('block').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),marked:$('marked').checked}:null,script:$('scripts').value})});const d=await r.json();if(!r.ok)throw Error(d.detail);$('status').textContent=d.message||'Skripte geladen';if(d.preview)$('preview').textContent=d.preview;if(d.scripts){$('scripts').replaceChildren();for(const line of d.scripts){const m=line.match(/^"((?:\\.|[^"\\])*)"(?:\s+ACTIVE)?$/i);if(m){const o=document.createElement('option');o.value=m[1].replace(/\\(.)/g,'$1');o.textContent=o.value+( / ACTIVE$/i.test(line)?' (aktiv)':'');$('scripts').append(o)}}}}catch(e){$('status').textContent=e.message}}for(const op of ['list','save','activate','restore'])$(op).onclick=()=>run(op);})();'''
