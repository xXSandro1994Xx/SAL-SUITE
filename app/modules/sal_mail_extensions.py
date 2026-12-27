"""Admin migration inventory and opt-in mailbox provisioning."""
import os, re, json, fcntl, crypt
from pathlib import Path
from html import escape as e
import httpx
from fastapi import Depends, Form, Request, HTTPException, UploadFile, File
from fastapi.responses import RedirectResponse, HTMLResponse
import secrets
from modules import sal_mail_sync as sync
from modules import sal_mail_policy as offers
from modules import sal_mail_quota as quota

ROOT=Path('/mail-config')
POLICY=ROOT/'sal-public-domains.json'
BASE='/agency/sal-mail'

def policies():
    try: return json.loads(POLICY.read_text())
    except FileNotFoundError: return {}

def install(app,get_db,account,admin,MailDomain,MailboxPortalLink,origin,allowed,portal_page,User):
    def domains(db): return sorted({r.name for r in db.query(MailDomain).all()})
    def grants_load():
        path=ROOT/'sal-mail-entity-grants.json'
        return json.loads(path.read_text()) if path.exists() else {}
    def entities(uid,kind):
        return grants_load().get(str(uid),{}).get(kind,{})
    def members_load():
        path=ROOT/'sal-mail-members.json'
        return json.loads(path.read_text()) if path.exists() else {}
    def shared_valid(db,r):
        if not r or r['status']!='active' or r['kind'] not in ('fanpage','channel'): return False
        link=db.get(MailboxPortalLink,r['address'])
        return bool(link and link.user_id==r['owner'] and r['entity'] in entities(r['owner'],r['kind']))
    def shared_role(db,user,address):
        r=community_load().get(address)
        if not shared_valid(db,r): return None
        if r['owner']==user.id: return 'owner'
        role=members_load().get(address,{}).get(str(user.id))
        return role if role in ('reader','editor') else None

    def shared_links(db,user):
        from urllib.parse import urlencode
        links=[]
        for address in community_load():
            role=shared_role(db,user,address)
            if role:
                links.append('<li><a href="'+e(BASE+'/shared?'+urlencode({'address':address}))+'">'+e(address)+'</a> · '+e(role)+'</li>')
        return '<h3>Gemeinsame Postfächer</h3><ul>'+''.join(links)+'</ul>' if links else ''

    from modules import sal_mail_tokens as tokens
    from fastapi.responses import JSONResponse
    import logging
    def token_role(db,user,address):
        if not user or not valid_address(address) or address not in allowed(db,user) and not shared_role(db,user,address): return None
        record=community_load().get(address)
        if record and record.get('kind')!='personal': return shared_role(db,user,address)
        link=db.get(MailboxPortalLink,address)
        return 'owner' if link and link.user_id==user.id else None

    from modules import sal_mail_oauth
    sal_mail_oauth.install(app,BASE,get_db,account,admin,origin,lambda db,user: api_mailboxes(db,user),token_role)

    @app.post(BASE+'/tokens/create')
    def token_create(request:Request,address:str=Form(...),application:str=Form(...),scope:str=Form("read"),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if not token_role(db,user,address): raise HTTPException(403)
        if scope=="write" and token_role(db,user,address) not in ("owner","editor"): raise HTTPException(403)
        raw=tokens.issue(user.id,address,application,scope)
        return HTMLResponse('<h2>API-Token (24 Stunden)</h2><p>Nur einmal angezeigt. Sicher speichern.</p><pre>'+e(raw)+'</pre><a href="'+BASE+'?section=tokens">Zurück</a>',headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer','Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'"})

    @app.post(BASE+'/tokens/revoke')
    def token_revoke(request:Request,ident:str=Form(...),user=Depends(account)):
        origin(request); tokens.revoke(user.id,ident)
        return RedirectResponse(BASE+'?section=tokens',303)

    @app.post(BASE+'/tokens/multi')
    def token_multi(request:Request,application:str=Form(...),reads:list[str]=Form(default=[]),writes:list[str]=Form(default=[]),db=Depends(get_db),user=Depends(account)):
        origin(request)
        grants={a:'read' for a in reads}; grants.update({a:'write' for a in writes})
        for a,scope in grants.items():
            role=token_role(db,user,a)
            if not role or (scope=='write' and role not in ('owner','editor')): raise HTTPException(403)
        raw=tokens.issue_multi(user.id,application,grants)
        return HTMLResponse('<h2>API-Token (24 Stunden)</h2><pre>'+e(raw)+'</pre><a href="'+BASE+'?section=tokens">Zurück</a>',headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'",'Referrer-Policy':'no-referrer'})

    @app.post(BASE+'/tokens/session')
    def session_create(request:Request,application:str=Form(...),reads:list[str]=Form(default=[]),writes:list[str]=Form(default=[]),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if os.getenv('SAL_MAIL_CLIENT_API')!='1': raise HTTPException(503)
        grants={a:'read' for a in reads}; grants.update({a:'write' for a in writes})
        for a,scope in grants.items():
            role=token_role(db,user,a)
            if not role or (scope=='write' and role not in ('owner','editor')): raise HTTPException(403)
        return JSONResponse(tokens.issue_multi(user.id,application,grants,session=True),headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/api/v1/session/refresh')
    def session_refresh(refresh_token:str=Form(...)):
        if os.getenv('SAL_MAIL_CLIENT_API')!='1': raise HTTPException(503)
        return JSONResponse(tokens.rotate(refresh_token),headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/api/v1/session/logout')
    def session_logout(refresh_token:str=Form(...)):
        tokens.logout(refresh_token)
        return JSONResponse({'ok':True},headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/tokens/revoke-grant')
    def token_revoke_grant(request:Request,ident:str=Form(...),address:str=Form(...),user=Depends(account)):
        origin(request); tokens.revoke_grant(user.id,ident,address)
        return RedirectResponse(BASE+'?section=tokens',303)

    def client_access(request,db):
        uid,application,grants=tokens.access(request.headers.get('authorization',''))
        user=db.get(User,uid); active={}
        for address,scope in grants.items():
            role=token_role(db,user,address)
            if role: active[address]={'address':address,'role':role,'scope':scope if role in ('owner','editor') else 'read'}
        return uid,application,active

    def choose_mailbox(request,active):
        address=request.query_params.get('address')
        if not address and len(active)==1: address=next(iter(active))
        if address not in active: raise HTTPException(403,'Postfach nicht freigegeben oder nicht ausgewählt')
        return address,active[address]['role'],active[address]['scope']

    @app.get(BASE+'/api/v1/client/{operation}')
    def client_api(operation:str,request:Request,folder:str='INBOX',uid:str='',uidvalidity:str='',attachment:int=-1,page:int=1,query:str='',filter_by:str='all',db=Depends(get_db)):
        if os.getenv('SAL_MAIL_CLIENT_API')!='1': raise HTTPException(503,'Client-API deaktiviert')
        if operation not in ('mailboxes','mailbox','folders','messages','message','unread','attachment','conversations'): raise HTTPException(404)
        user_id,application,active=client_access(request,db)
        if operation=='mailboxes': return JSONResponse({'mailboxes':list(active.values())},headers={'Cache-Control':'no-store'})
        address,role,scope=choose_mailbox(request,active)
        logging.getLogger(__name__).info('mail_client_api uid=%s app=%s operation=%s',user_id,application,operation)
        from modules.sal_mail_api import read
        result={'address':address,'role':role,'scope':scope} if operation=='mailbox' else read(address,operation,folder,uid,uidvalidity,attachment,page,query,filter_by)
        if operation=='attachment':
            from fastapi.responses import Response
            from urllib.parse import quote
            filename,data=result
            filename=filename.replace('\r','').replace('\n','').replace('\x00','')[:255] or 'attachment'
            return Response(data,media_type='application/octet-stream',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe='')})
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

    def client_write_auth(request,db):
        if os.getenv('SAL_MAIL_CLIENT_API')!='1' or os.getenv('SAL_MAIL_CLIENT_WRITE')!='1': raise HTTPException(503,'API-Schreibzugriff deaktiviert')
        uid,application,active=client_access(request,db)
        address,role,scope=choose_mailbox(request,active)
        if scope!='write' or role not in ('owner','editor'): raise HTTPException(403)
        return uid,address,role

    @app.post(BASE+'/api/v1/client/draft')
    def client_draft(request:Request,to:str=Form(''),subject:str=Form(''),body:str=Form(''),cc:str=Form(''),bcc:str=Form(''),db=Depends(get_db)):
        uid,address,role=client_write_auth(request,db)
        from modules.sal_mail_drafts import save
        return JSONResponse(save(address,role,to,subject,body,cc,bcc),headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/shared/draft')
    def shared_draft(request:Request,address:str=Form(...),to:str=Form(''),subject:str=Form(''),body:str=Form(''),cc:str=Form(''),bcc:str=Form(''),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if not valid_address(address): raise HTTPException(422)
        from modules.sal_mail_drafts import save
        from urllib.parse import urlencode
        result=save(address,shared_role(db,user,address),to,subject,body,cc,bcc)
        return RedirectResponse(BASE+'/shared?'+urlencode(dict(address=address,folder=result['folder'])),303)

    @app.post(BASE+'/api/v1/client/send')
    def client_send(request:Request,to:str=Form(...),subject:str=Form(''),body:str=Form(''),cc:str=Form(''),bcc:str=Form(''),files:list[UploadFile]=File(default=[]),db=Depends(get_db)):
        uid,address,role=client_write_auth(request,db)
        from modules.sal_mail_shared_send import send
        if len(files)>5: raise HTTPException(413)
        attachments=[]; remaining=10*1024*1024
        for item in files:
            if not item.filename: continue
            data=item.file.read(remaining+1)
            if len(data)>remaining: raise HTTPException(413)
            remaining-=len(data); attachments.append((item.filename,data))
        return JSONResponse(send(address,role,uid,to,subject,body,cc,bcc,attachments),headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/api/v1/client/manage')
    def client_manage(request:Request,folder:str=Form(...),uid:str=Form(''),action:str=Form(...),target:str=Form(''),uidvalidity:str=Form(''),db=Depends(get_db)):
        user_id,address,role=client_write_auth(request,db)
        from modules.sal_mail_shared_manage import manage
        result=manage(address,role,user_id,folder,uid,action,target,uidvalidity)
        return JSONResponse({'folder':result},headers={'Cache-Control':'no-store'})

    @app.get(BASE+'/api/v1/mailboxes')
    def api_mailboxes(db=Depends(get_db),user=Depends(account)):
        from fastapi.responses import JSONResponse
        result=[]
        for address in allowed(db,user):
            link=db.get(MailboxPortalLink,address)
            if not link or link.user_id!=user.id: continue
            record=community_load().get(address)
            if record and record.get('kind')!='personal': continue
            result.append(dict(address=address,kind='personal',role='owner',requires_mail_password=True))
        for address,record in community_load().items():
            role=shared_role(db,user,address)
            if role: result.append(dict(address=address,kind=record['kind'],role=role,requires_mail_password=False))
        return JSONResponse({'mailboxes':result},headers={'Cache-Control':'no-store'})

    @app.get(BASE+'/api/v1/shared/unread')
    def api_unread(address:str,db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_api import unread
        from fastapi.responses import JSONResponse
        if not valid_address(address) or not shared_role(db,user,address): raise HTTPException(403)
        return JSONResponse({'address':address,'unread':unread(address)},headers={'Cache-Control':'no-store'})

    @app.get(BASE+'/api/v1/signature')
    def api_signature(address:str,db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_signatures import get
        from fastapi.responses import JSONResponse
        link=db.get(MailboxPortalLink,address)
        if not valid_address(address) or not link or link.user_id!=user.id or address not in allowed(db,user): raise HTTPException(403)
        record=community_load().get(address)
        if record and record.get('kind')!='personal' and shared_role(db,user,address)!='owner': raise HTTPException(403)
        return JSONResponse({'signature':get(address)},headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/api/v1/signature')
    def api_signature_save(request:Request,address:str=Form(...),signature:str=Form(''),db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_signatures import save
        origin(request)
        api_signature(address,db,user)
        try: save(address,signature)
        except ValueError: raise HTTPException(422,'Ungültige Signatur')
        return {'ok':True}

    @app.post(BASE+'/shared/signature')
    def shared_signature(request:Request,address:str=Form(...),signature:str=Form(''),db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_signatures import save
        origin(request)
        if not valid_address(address) or shared_role(db,user,address)!='owner': raise HTTPException(403)
        try: save(address,signature)
        except ValueError: raise HTTPException(422,'Ungültige Signatur')
        return RedirectResponse(BASE+'/shared?address='+address,303)

    @app.get(BASE+'/contacts.js')
    def mail_contacts_script(user=Depends(account)):
        from fastapi.responses import FileResponse
        return FileResponse(Path(__file__).with_name('sal_mail_contacts.js'), media_type='application/javascript', headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

    @app.get(BASE+'/shared')
    def shared_webmail(address:str, folder:str='INBOX', uid:str='', attachment:int|None=None, page:int=1, query:str='', filter_by:str='all', conversations:bool=False, db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_shared import read_mail
        if not valid_address(address) or not shared_role(db,user,address):
            raise HTTPException(403,'Keine Mailbox-Berechtigung')
        return read_mail(address,folder,uid,user.id,shared_role(db,user,address),attachment,page,query,filter_by,conversations)

    @app.post(BASE+'/shared/manage')
    def shared_manage(request:Request,address:str=Form(...),folder:str=Form(...),uid:str=Form(''),action:str=Form(...),target:str=Form(''),uidvalidity:str=Form(''),db=Depends(get_db),user=Depends(account)):
        from modules.sal_mail_shared_manage import manage
        from urllib.parse import urlencode
        origin(request)
        if not valid_address(address): raise HTTPException(422)
        destination=manage(address,shared_role(db,user,address),user.id,folder,uid,action,target,uidvalidity)
        return RedirectResponse(BASE+'/shared?'+urlencode(dict(address=address,folder=destination)),303)

    @app.post(BASE+'/shared/send')
    def shared_send(request:Request,address:str=Form(...),to:str=Form(...),subject:str=Form(''),body:str=Form(...),cc:str=Form(""),bcc:str=Form(""),files:list[UploadFile]=File(default=[]),in_reply_to:str=Form(""),references:str=Form(""),db=Depends(get_db),user=Depends(account)):
        origin(request)
        from modules.sal_mail_shared_send import send
        if not valid_address(address): raise HTTPException(422)
        role=shared_role(db,user,address)
        if role not in ('owner','editor'): raise HTTPException(403)
        if len(files)>5: raise HTTPException(413)
        attachments=[]; remaining=10*1024*1024
        for item in files:
            if not item.filename: continue
            data=item.file.read(remaining+1)
            if len(data)>remaining: raise HTTPException(413,'Anhänge zu groß')
            remaining-=len(data); attachments.append((item.filename,data))
        result=send(address,role,user.id,to,subject,body,cc,bcc,attachments,in_reply_to,references)
        return HTMLResponse('<p>SMTP angenommen: '+str(result['accepted'])+'; abgelehnt: '+str(result['refused'])+'; Kopie gespeichert: '+str(result['saved'])+'</p><p>Bei Teilfehlern nicht ungeprüft erneut senden.</p><a href="'+BASE+'/shared?address='+e(address,quote=True)+'">Zurück</a>',headers={'Cache-Control':'no-store'})

    @app.post(BASE+'/community/member')
    def community_member(request:Request,address:str=Form(...),uid:int=Form(...),role:str=Form(...),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if role not in ('reader','editor','remove') or uid<1: raise HTTPException(422,'Ungültige Rolle')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            r=community_load().get(address)
            if not shared_valid(db,r) or (user.role!='admin' and r['owner']!=user.id): raise HTTPException(403,'Keine Verwaltungsberechtigung')
            if uid==r['owner']: raise HTTPException(422,'Eigentümer bleibt unverändert')
            data=members_load(); members=data.setdefault(address,{})
            if role=='remove': members.pop(str(uid),None)
            else:
                if db.get(type(user),uid) is None: raise HTTPException(404,'Benutzer nicht gefunden')
                members[str(uid)]=role
            quota.atomic(ROOT/'sal-mail-members.json',json.dumps(data))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/grant')
    def grant(request:Request,uid:int=Form(...),kind:str=Form(...),entity:str=Form(...),label:str=Form(...),remove:bool=Form(False),db=Depends(get_db),user=Depends(admin)):
        origin(request); entity=entity.strip(); label=label.strip()
        if kind not in ('fanpage','channel') or not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',entity) or not 1<=len(label)<=150 or db.get(type(user),uid) is None: raise HTTPException(422,'Ungültige Zuordnung')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX); data=grants_load(); items=data.setdefault(str(uid),{}).setdefault(kind,{})
            if remove: items.pop(entity,None)
            else: items[entity]=label
            quota.atomic(ROOT/'sal-mail-entity-grants.json',json.dumps(data))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/password')
    def community_password(request:Request,address:str=Form(...),password:str=Form(...),current:str=Form(''),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if not valid_address(address) or not 12<=len(password)<=128 or any(c in password for c in '\r\n\x00'): raise HTTPException(422,'Ungültige Eingabe')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            r=community_load().get(address)
            link=db.get(MailboxPortalLink,address)
            if not r or r['status']!='active' or not link or link.user_id!=r['owner'] or (user.role!='admin' and r['owner']!=user.id): raise HTTPException(403,'Keine Berechtigung')
            if user.role!='admin' and r['kind']!='personal' and r['entity'] not in entities(user.id,r['kind']): raise HTTPException(403,'Objekt nicht mehr zugeordnet')
            with (ROOT/'postfix-accounts.cf').open('r+',encoding='utf-8') as f:
                fcntl.flock(f,fcntl.LOCK_EX); lines=f.readlines()
                matches=[i for i,line in enumerate(lines) if line.partition('|')[0].strip().lower()==address and '|' in line]
                if len(matches)!=1: raise HTTPException(409,'Mailbox fehlt oder ist mehrfach vorhanden')
                i=matches[0]; old=lines[i].partition('|')[2].strip()
                import hmac
                if user.role!='admin':
                    if not old.startswith('{SHA512-CRYPT}') or not current or len(current)>128 or '\x00' in current: raise HTTPException(403,'Aktuelles Passwort erforderlich')
                    stored=old[len('{SHA512-CRYPT}'):]; check=crypt.crypt(current,stored)
                    if not check or not hmac.compare_digest(check,stored): raise HTTPException(403,'Aktuelles Passwort ungültig')
                hashed=crypt.crypt(password,crypt.mksalt(crypt.METHOD_SHA512))
                if not hashed or not hashed.startswith('$6$'): raise HTTPException(500,'Hash fehlgeschlagen')
                lines[i]=address+'|{SHA512-CRYPT}'+hashed+'\n'; f.seek(0); f.writelines(lines); f.truncate(); f.flush(); os.fsync(f.fileno())
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/send-state')
    def community_send_state(request:Request,address:str=Form(...),blocked:bool=Form(...),user=Depends(admin)):
        origin(request)
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            r=community_load().get(address)
            if not r or r['status']!='active': raise HTTPException(404,'Mailbox nicht gefunden')
            path=ROOT/'sal-mail-guard.json'; rules=json.loads(path.read_text()) if path.exists() else {}
            if address not in rules: raise HTTPException(409,'Versandlimit fehlt; zuerst konfigurieren')
            rules[address]['blocked']=blocked; quota.atomic(path,json.dumps(rules))
        return RedirectResponse(BASE+'?section=claim',303)
    def page(section,db,user):
        if section=='tokens':
            addresses=[a['address'] for a in json.loads(api_mailboxes(db,user).body)['mailboxes'] if token_role(db,user,a['address'])]
            choices=''.join('<p>'+e(a)+' <label><input type="checkbox" name="reads" value="'+e(a)+'">Lesen</label>'+('<label><input type="checkbox" name="writes" value="'+e(a)+'">Lesen und Schreiben</label>' if token_role(db,user,a) in ('owner','editor') else '')+'</p>' for a in addresses)
            result=('<p><a href="'+BASE+'/oauth/clients">OAuth-Anwendungen verwalten</a></p>' if user.role=='admin' else '')+'<h3>App-Zugriffe</h3><p>24 Stunden gültig. Schreibrecht beinhaltet Lesen.</p><form method="post" action="'+BASE+'/tokens/multi"><select name="application">'+''.join('<option>'+e(a)+'</option>' for a in tokens.APPS)+'</select>'+choices+'<button>Token erstellen</button> <button formaction="'+BASE+'/tokens/session">App-Sitzung erstellen (JSON)</button></form>'
            for ident,application,grants in tokens.grant_listing(user.id):
                result+='<h4>'+e(application)+'</h4>'
                for a,scope in grants.items():
                    result+='<form method="post" action="'+BASE+'/tokens/revoke-grant"><input type="hidden" name="ident" value="'+e(ident)+'"><input type="hidden" name="address" value="'+e(a)+'">'+e(a)+' · '+e(scope)+' <button>Postfach trennen</button></form>'
                result+='<form method="post" action="'+BASE+'/tokens/revoke"><input type="hidden" name="ident" value="'+e(ident)+'"><button>App-Token widerrufen</button></form>'
            return result
        if section=="shared-links": return shared_links(db,user)
        if section=='public':
            counts=quota.stats(); q=quota.quotas()
            known=sorted({x.partition('|')[0].strip().lower() for x in (ROOT/'postfix-accounts.cf').read_text().splitlines() if '|' in x and not x.lstrip().startswith('#')}) if (ROOT/'postfix-accounts.cf').exists() else []
            options=''.join(f'<option>{e(a)}</option>' for a in known)
            quota_ui=f'<h3>Mailbox-Limits und Versandstatistik</h3><p>Quota-Konfiguration (nicht gemessener Speicherverbrauch). SMTP-Empfängerversuche heute UTC.</p><form method="post" action="{BASE}/offers/quota"><select name="address" required>{options}</select><label>Speicher MB<input type="number" name="mb" min="1" max="1048576" value="1024" required></label><label>Empfänger/Tag<input type="number" name="daily" min="0" max="100000" value="50" required></label><label><input type="checkbox" name="inherit" value="true">Limits des zugeordneten Portal-Benutzers übernehmen</label><button>Limits anwenden</button></form>'
            quota_ui+='<table><tr><th>Mailbox</th><th>Quota</th><th>Empfängerversuche</th></tr>'+''.join(f'<tr><td>{e(a)}</td><td>{e(q.get(a,"Nicht gesetzt"))}</td><td>{counts.get(a,0) if counts is not None else "Nicht verfügbar"}</td></tr>' for a in known)+'</table>'

            data=offers.load(); rows=quota_ui
            guard=ROOT/'sal-mail-guard.json'
            rules=json.loads(guard.read_text()) if guard.exists() else {}
            rows+='<h3>SMTP-Versandkontrolle (Postfix Policy)</h3><p>Nur nach Einrichtung des Policy-Dienstes wirksam. Nicht eingetragene Konten bleiben unverändert.</p>'
            rows+=f'<form method="post" action="{BASE}/offers/guard"><label>Mailbox<input name="address" type="email" required></label><label>Empfänger pro UTC-Tag<input name="daily" type="number" min="0" max="100000" value="50" required></label><label><input type="checkbox" name="blocked" value="true">Versand sperren</label><button>Speichern</button></form>'
            rows+=''.join(f'<p>{e(a)}: {int(r["daily"])} Empfänger/Tag – {"gesperrt" if r["blocked"] else "freigegeben"}</p>' for a,r in sorted(rules.items()))
            for d in domains(db):
                flags=data['domains'].get(d,{'personal':bool(policies().get(d))})
                checks=''.join(f'<label><input type="checkbox" name="{k}" value="true" {"checked" if flags.get(k) else ""}>{label}</label>' for k,label in zip(offers.KINDS,('Benutzer','Fanpages','Channels')))
                rows+=f'<form method="post" action="{BASE}/offers/domain"><input type="hidden" name="domain" value="{e(d)}"><b>{e(d)}</b>{checks}<label><input type="checkbox" name="auto" value="true" {"checked" if flags.get("auto") else ""}>Automatische Genehmigung</label><button>Speichern</button></form>'
            def fields(v):
                return ''.join(f'<label>{label}<input type="number" name="{k}" min="0" max="{maximum}" value="{int(v.get(k,default))}" required></label>' for k,label,maximum,default in [('personal','Persönliche Mailboxen',100,1),('fanpage','Fanpage-Mailboxen',100,0),('channel','Channel-Mailboxen',100,0),('quota_mb','Geplantes Speicherlimit (MB)',1048576,1024),('daily','Geplantes Tagesversandlimit',100000,50)])
            for tier in offers.TIERS:
                rows+=f'<form method="post" action="{BASE}/offers/limits"><input type="hidden" name="tier" value="{tier}"><h3>{tier}</h3>{fields(data["tiers"].get(tier,{}))}<button>Speichern</button></form>'
            rows+=f'<h3>Individuelle Limits</h3><form method="post" action="{BASE}/offers/limits"><label>Portal-Benutzer-ID<input type="number" name="uid" min="1" required></label>{fields({})}<button>Speichern</button></form>'
            rows+='<p>Gruppen werden anhand der Portal-Berechtigungsgruppen Standard, Premium und VIP erkannt. Speicher- und Versandlimits sind Planungswerte; Fanpage-/Channel-Freigaben sind noch nicht aktiv. Öffentliche Erstellung bleibt gesperrt.</p>'
            return rows
        if section=='claim':
            data=offers.load(); limits=offers.limits(user,data)
            rows=community_load(); own=[r for r in rows.values() if r['owner']==user.id]
            body='<h3>Eigene Mailbox beantragen</h3><p>Je nach Domain erfolgt die Genehmigung automatisch oder durch einen Administrator. Anschließend Mail-Passwort setzen.</p>'
            for kind in offers.KINDS:
                opts=''.join(f'<option>{e(d)}</option>' for d in domains(db) if data['domains'].get(d,{}).get(kind))
                choices=entities(user.id,kind) if kind!='personal' else {}
                entity_ui='<select name="entity" required>'+''.join(f'<option value="{e(k)}">{e(v)}</option>' for k,v in choices.items())+'</select>' if kind!='personal' else ''
                body+=f'<form method="post" action="{BASE}/community/request"><input type="hidden" name="kind" value="{kind}"><h4>{kind} – Limit {int(limits[kind])}</h4><label>Wunschadresse<input name="localpart" maxlength="64" required></label><select name="domain" required>{opts}</select>{entity_ui}<button {"" if opts and limits[kind]>0 and (kind=="personal" or choices) else "disabled"}>Beantragen</button></form>'
            body+='<h3>Meine Anträge</h3>'+''.join(f'<p>{e(r["address"])} – {e(r["kind"])} – {e(r["status"])}</p>' for r in own)
            for r in own:
                if r['status']=='approved':
                    body+=f'<form method="post" action="{BASE}/community/activate"><input type="hidden" name="address" value="{e(r["address"])}"><label>Mail-Passwort für {e(r["address"])}<input type="password" name="password" minlength="12" maxlength="128" autocomplete="new-password" required></label><button {"" if os.getenv("SAL_MAIL_COMMUNITY_PROVISIONING")=="1" else "disabled"}>Mailbox erstellen</button></form>'
            body+='<h3>Aktive Community-Mailboxen</h3>'
            guard_path=ROOT/'sal-mail-guard.json'; rules=json.loads(guard_path.read_text()) if guard_path.exists() else {}
            quotas=quota.quotas()
            for r in (rows.values() if user.role=='admin' else own):
                if r['status']!='active': continue
                a=r['address']; rule=rules.get(a,{}); link=db.get(MailboxPortalLink,a)
                body+=f'<p><b>{e(a)}</b> – {e(r["kind"])} – Benutzer {r["owner"]} – Quota {e(quotas.get(a,"Nicht gesetzt"))} – Versand {"gesperrt" if rule.get("blocked") else "nicht gesperrt" if rule else "nicht konfiguriert"}</p>'
                if not link or link.user_id!=r['owner']:
                    body+='<p>Zuordnung inkonsistent; administrativen Abgleich durchführen.</p>'; continue
                if user.role=='admin' or r['kind']=='personal' or r['entity'] in entities(user.id,r['kind']):
                    current='<label>Aktuelles Passwort<input type="password" name="current" autocomplete="current-password" required></label>' if user.role!='admin' else ''
                    body+=f'<form method="post" action="{BASE}/community/password"><input type="hidden" name="address" value="{e(a)}">{current}<label>Neues Passwort<input type="password" name="password" minlength="12" maxlength="128" autocomplete="new-password" required></label><button>Passwort ändern</button></form>'
                if user.role=='admin' and rule:
                    body+=f'<form method="post" action="{BASE}/community/send-state"><input type="hidden" name="address" value="{e(a)}"><input type="hidden" name="blocked" value="{str(not rule.get("blocked",False)).lower()}"><button>{"Versand freigeben" if rule.get("blocked") else "Versand sperren"}</button></form>'
                if shared_valid(db,r) and (user.role=='admin' or r['owner']==user.id):
                    body+=f'<h4>Gemeinsame Mailbox: {e(a)}</h4><p>Mitgliederverwaltung – <a href="{BASE}/shared?address={e(a)}">Postfach lesen</a> (optional aktivierbar).</p>'
                    for uid,role in members_load().get(a,{}).items():
                        body+=f'<p>Benutzer {e(uid)} – {e(role)}</p><form method="post" action="{BASE}/community/member"><input type="hidden" name="address" value="{e(a)}"><input type="hidden" name="uid" value="{e(uid)}"><input type="hidden" name="role" value="remove"><button>Entfernen</button></form>'
                    body+=f'<form method="post" action="{BASE}/community/member"><input type="hidden" name="address" value="{e(a)}"><label>Portal-Benutzer-ID<input type="number" name="uid" min="1" required></label><select name="role"><option value="reader">Leser</option><option value="editor">Mitarbeiter</option></select><button>Mitglied speichern</button></form>'
            body+='<h3>Mir zugewiesene gemeinsame Mailboxen</h3>'
            for a,members in members_load().items():
                if str(user.id) in members and shared_valid(db,rows.get(a)):
                    body+=f'<p>{e(a)} – {e(members[str(user.id)])} – <a href="{BASE}/shared?address={e(a)}">Postfach lesen</a></p>'
            body+='<p>Versandsperren greifen nur bei eingerichtetem Postfix-Policy-Dienst. Empfang bleibt unverändert.</p>'
            body+='<p>IMAPS: 993 · SMTP Submission: 587 (STARTTLS) · ManageSieve: 4190 (STARTTLS). Hostname gemäß Serverkonfiguration.</p>'
            if user.role=='admin':
                body+='<h3>Alle Anträge</h3>'+''.join(f'<p>{e(r["address"])} – Benutzer {r["owner"]} – {e(r["kind"])} – Objekt {e(r["entity"])} – {e(r["status"])}</p><form method="post" action="{BASE}/community/reject"><input type="hidden" name="address" value="{e(r["address"])}"><button {"" if r["status"] in ("pending","approved") else "disabled"}>Ablehnen</button></form>' for r in rows.values())
                body+=f'<h3>Verifizierte Objekt-Zuordnungen (manuell)</h3><form method="post" action="{BASE}/community/grant"><label>Benutzer-ID<input name="uid" type="number" required></label><select name="kind"><option>fanpage</option><option>channel</option></select><label>Plattform:Objekt-ID<input name="entity" required></label><label>Name<input name="label" required></label><label><input type="checkbox" name="remove" value="true">Zuordnung entfernen</label><button>Speichern</button></form>'
                for uid,kinds in grants_load().items():
                    for kind,items in kinds.items():
                        for entity,label in items.items(): body+=f'<p>Benutzer {e(uid)} – {e(kind)} – {e(entity)} – {e(label)}</p>'
                for r in rows.values():
                    if r['status']=='pending': body+=f'<form method="post" action="{BASE}/community/approve"><input type="hidden" name="address" value="{e(r["address"])}"><button>{e(r["address"])} genehmigen (ohne Erstellung)</button></form>'
            return body
        return f'''<h2>Aliasse und Weiterleitungen</h2><form method="post" action="{BASE}/migration/aliases"><label>Mailcow HTTPS-Adresse<input name="server" type="url" required></label><label>API-Key<input name="key" type="password" required></label><button>Importvorschau</button></form><p>Mailcow-Inventar über Read-only API abrufen. Mailboxen auswählen und anschließend gesammelt importieren.</p><form method="post" action="{BASE}/migration/inventory"><label>Mailcow HTTPS-Adresse<input name="server" type="url" required></label><label>API-Key<input name="key" type="password" required></label><button>Mailboxen abrufen</button></form><p>Erlaubte Quellserver werden über SAL_MAIL_MIGRATION_HOSTS (kommagetrennte Hostnamen) konfiguriert.</p>'''
    @app.post(BASE+'/offers/quota')
    def quota_save(request:Request,address:str=Form(...),mb:int=Form(...),daily:int=Form(...),inherit:bool=Form(False),db=Depends(get_db),user=Depends(admin)):
        origin(request); address=address.strip().lower()
        if inherit:
            links=db.query(MailboxPortalLink).filter_by(address=address).all()
            if len(links)!=1: raise HTTPException(422,'Genau eine Portal-Zuordnung erforderlich')
            owner=db.query(type(user)).filter_by(id=links[0].user_id).first()
            if owner is None: raise HTTPException(422,'Portal-Benutzer fehlt')
            limits=offers.limits(owner,offers.load()); mb=limits['quota_mb']; daily=limits['daily']
        try: quota.apply(address,mb,daily)
        except ValueError as exc: raise HTTPException(422,str(exc))
        return RedirectResponse(BASE+'?section=public',303)
    @app.post(BASE+'/offers/guard')
    def guard_save(request:Request,address:str=Form(...),daily:int=Form(...),blocked:bool=Form(False),user=Depends(admin)):
        origin(request)
        address=address.strip().lower()
        known={x.partition('|')[0].strip().lower() for x in (ROOT/'postfix-accounts.cf').read_text().splitlines() if '|' in x}
        if address not in known or not 0<=daily<=100000: raise HTTPException(422,'Ungültige Mailbox oder Limit')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            path=ROOT/'sal-mail-guard.json'
            data=json.loads(path.read_text()) if path.exists() else {}
            data[address]=dict(daily=daily,blocked=blocked)
            tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(data)); os.replace(tmp,path)
        return RedirectResponse(BASE+'?section=public',303)
    @app.post(BASE+'/offers/domain')
    def offer_domain(request:Request,domain:str=Form(...),personal:bool=Form(False),fanpage:bool=Form(False),channel:bool=Form(False),auto:bool=Form(False),db=Depends(get_db),user=Depends(admin)):
        origin(request)
        if domain not in domains(db): raise HTTPException(422,'Unbekannte Domain')
        offers.update('domains',domain,dict(personal=personal,fanpage=fanpage,channel=channel,auto=auto))
        return RedirectResponse(BASE+'?section=public',303)
    @app.post(BASE+'/offers/limits')
    def offer_limits(request:Request,tier:str=Form(''),uid:int=Form(0),personal:int=Form(...),fanpage:int=Form(...),channel:int=Form(...),quota_mb:int=Form(...),daily:int=Form(...),user=Depends(admin)):
        origin(request)
        if (uid<=0 and tier not in offers.TIERS) or uid<0 or any(not 0<=v<=100 for v in (personal,fanpage,channel)) or not 0<=quota_mb<=1048576 or not 0<=daily<=100000: raise HTTPException(422,'Ungültige Limits')
        offers.update('users' if uid else 'tiers',str(uid) if uid else tier,dict(personal=personal,fanpage=fanpage,channel=channel,quota_mb=quota_mb,daily=daily))
        return RedirectResponse(BASE+'?section=public',303)
    @app.post(BASE+'/public')
    def public(request:Request,domain:str=Form(...),enabled:bool=Form(...),db=Depends(get_db),user=Depends(admin)):
        origin(request)
        if domain not in domains(db): raise HTTPException(422,'Unbekannte Domain')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            data=policies(); data[domain]=enabled
            tmp=POLICY.with_suffix('.tmp'); tmp.write_text(json.dumps(data)); os.replace(tmp,POLICY)
        return RedirectResponse(BASE+'?section=public',303)
    def community_load():
        path=ROOT/'sal-mail-community.json'
        return json.loads(path.read_text()) if path.exists() else {}
    @app.post(BASE+'/community/request')
    def community_request(request:Request,kind:str=Form(...),domain:str=Form(...),localpart:str=Form(...),entity:str=Form(''),db=Depends(get_db),user=Depends(account)):
        origin(request); localpart=localpart.strip().lower(); entity=entity.strip()
        if kind not in offers.KINDS or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}',localpart) or '..' in localpart or localpart.endswith('.') or localpart in {'admin','root','postmaster','abuse','support','security','mailer-daemon','hostmaster','webmaster','info','noreply'}: raise HTTPException(422,'Ungültige Adresse')
        if kind!='personal' and (not entity or len(entity)>128): raise HTTPException(422,'Objekt-ID erforderlich')
        address=localpart+'@'+domain
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            data=offers.load(); rows=community_load()
            if kind!='personal' and entity not in entities(user.id,kind): raise HTTPException(403,'Objekt nicht zugeordnet')
            if domain not in domains(db) or not data['domains'].get(domain,{}).get(kind): raise HTTPException(403,'Domain nicht freigegeben')
            known={x.partition('|')[0].strip().lower() for x in (ROOT/'postfix-accounts.cf').read_text().splitlines() if '|' in x}
            aliases=ROOT/'postfix-virtual.cf'
            reserved={x.split()[0].lower() for x in aliases.read_text().splitlines() if x.strip() and not x.lstrip().startswith('#')} if aliases.exists() else set()
            if address in known or address in reserved or (address in rows and rows[address]['status'] in ('pending','approved','active')): raise HTTPException(409,'Adresse vergeben oder beantragt')
            count=sum(r['owner']==user.id and r['kind']==kind and r['status'] in ('pending','approved','active') for r in rows.values())
            if kind=='personal': count+=sum(link.address not in rows for link in db.query(MailboxPortalLink).filter_by(user_id=user.id).all())
            if count>=offers.limits(user,data)[kind]: raise HTTPException(403,'Mailbox-Limit erreicht')
            automatic=os.getenv('SAL_MAIL_COMMUNITY_PROVISIONING')=='1' and os.getenv('SAL_MAIL_AUTO_APPROVE')=='1' and data['domains'][domain].get('auto',False)
            rows[address]=dict(address=address,owner=user.id,kind=kind,entity=entity if kind!='personal' else '',status='approved' if automatic else 'pending',approved_by='automatic' if automatic else None)
            quota.atomic(ROOT/'sal-mail-community.json',json.dumps(rows))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/approve')
    def approve(request:Request,address:str=Form(...),db=Depends(get_db),user=Depends(admin)):
        origin(request)
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX); rows=community_load(); r=rows.get(address)
            if not r or r['status']!='pending': raise HTTPException(404,'Antrag nicht gefunden')
            owner=db.get(User,r['owner']); data=offers.load(); kind=r['kind']; domain=address.rsplit('@',1)[-1]
            if not owner or domain not in domains(db) or not data['domains'].get(domain,{}).get(kind): raise HTTPException(403,'Freigabe nicht mehr gültig')
            if kind!='personal' and r['entity'] not in entities(owner.id,kind): raise HTTPException(403,'Objekt nicht mehr zugeordnet')
            count=sum(x['owner']==owner.id and x['kind']==kind and x['status'] in ('pending','approved','active') for x in rows.values())
            if kind=='personal': count+=sum(link.address not in rows for link in db.query(MailboxPortalLink).filter_by(user_id=owner.id).all())
            if count>offers.limits(owner,data)[kind]: raise HTTPException(403,'Mailbox-Limit überschritten')
            known={x.partition('|')[0].strip().lower() for x in (ROOT/'postfix-accounts.cf').read_text().splitlines() if '|' in x}
            aliases=ROOT/'postfix-virtual.cf'
            reserved={x.split()[0].lower() for x in aliases.read_text().splitlines() if x.strip() and not x.lstrip().startswith('#')} if aliases.exists() else set()
            if address in known or address in reserved: raise HTTPException(409,'Adresse bereits vergeben')
            r['status']='approved'; r['approved_by']=user.id
            quota.atomic(ROOT/'sal-mail-community.json',json.dumps(rows))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/activate')
    def activate(request:Request,address:str=Form(...),password:str=Form(...),db=Depends(get_db),user=Depends(account)):
        origin(request)
        if os.getenv('SAL_MAIL_COMMUNITY_PROVISIONING')!='1': raise HTTPException(503,'Erstellung noch nicht freigegeben')
        if not 12<=len(password)<=128 or any(c in password for c in '\r\n\x00'): raise HTTPException(422,'Ungültiges Passwort')
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            rows=community_load(); r=rows.get(address)
            if not r or r['owner']!=user.id or r['status']!='approved': raise HTTPException(403,'Keine gültige Genehmigung')
            data=offers.load(); kind=r['kind']; domain=address.rsplit('@',1)[-1]
            if not valid_address(address) or domain not in domains(db) or not data['domains'].get(domain,{}).get(kind): raise HTTPException(403,'Domain nicht freigegeben')
            if kind!='personal' and r['entity'] not in entities(user.id,kind): raise HTTPException(403,'Objekt nicht mehr zugeordnet')
            limits=offers.limits(user,data)
            count=sum(x['owner']==user.id and x['kind']==kind and x['status'] in ('pending','approved','active') for x in rows.values())
            if kind=='personal': count+=sum(link.address not in rows for link in db.query(MailboxPortalLink).filter_by(user_id=user.id).all())
            if count>limits[kind]: raise HTTPException(403,'Mailbox-Limit überschritten')
            mb=int(limits['quota_mb']); daily=int(limits['daily'])
            if not 1<=mb<=1048576 or not 1<=daily<=100000: raise HTTPException(422,'Ungültige Speicher- oder Versandlimits')
            aliases=ROOT/'postfix-virtual.cf'
            reserved={x.split()[0].lower() for x in aliases.read_text().splitlines() if x.strip() and not x.lstrip().startswith('#')} if aliases.exists() else set()
            if address in reserved or db.get(MailboxPortalLink,address): raise HTTPException(409,'Adresse bereits vergeben')
            hashed=crypt.crypt(password,crypt.mksalt(crypt.METHOD_SHA512))
            if not hashed or not hashed.startswith('$6$'): raise HTTPException(500,'Hash fehlgeschlagen')
            with (ROOT/'postfix-accounts.cf').open('a+',encoding='utf-8') as f:
                fcntl.flock(f,fcntl.LOCK_EX); f.seek(0); old=f.read()
                if address in {x.partition('|')[0].strip().lower() for x in old.splitlines()}: raise HTTPException(409,'Adresse bereits vergeben')
                g=ROOT/'sal-mail-guard.json'; q=ROOT/'postfix-quotas.cf'
                rules=json.loads(g.read_text()) if g.exists() else {}; rules[address]=dict(daily=daily,blocked=False)
                lines=[x for x in q.read_text().splitlines() if x.partition(':')[0].strip().lower()!=address] if q.exists() else []
                quota.atomic(g,json.dumps(rules)); quota.atomic(q,'\n'.join(lines+[f'{address}:{mb}M'])+'\n')
                try:
                    f.write(('\n' if old and not old.endswith('\n') else '')+address+'|{SHA512-CRYPT}'+hashed+'\n'); f.flush(); os.fsync(f.fileno())
                    db.add(MailboxPortalLink(address=address,user_id=user.id)); db.commit()
                except Exception:
                    db.rollback(); f.seek(0); f.truncate(); f.write(old); f.flush(); os.fsync(f.fileno()); raise
                r['status']='active'; quota.atomic(ROOT/'sal-mail-community.json',json.dumps(rows))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/community/reject')
    def community_reject(request:Request,address:str=Form(...),user=Depends(admin)):
        origin(request)
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX); rows=community_load()
            if address not in rows or rows[address]['status'] not in ('pending','approved'): raise HTTPException(404,'Antrag nicht gefunden')
            rows[address]['status']='rejected'; quota.atomic(ROOT/'sal-mail-community.json',json.dumps(rows))
        return RedirectResponse(BASE+'?section=claim',303)
    @app.post(BASE+'/claim')
    def claim(request:Request,domain:str=Form(...),localpart:str=Form(...),password:str=Form(...),db=Depends(get_db),user=Depends(account)):
        origin(request)
        localpart=localpart.strip().lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}',localpart) or '..' in localpart or localpart.endswith('.') or localpart in {'admin','root','postmaster','abuse','support','security','mailer-daemon','hostmaster','webmaster','info','noreply'}: raise HTTPException(422,'Adresse nicht zulässig')
        if not 12<=len(password)<=128 or any(c in password for c in '\r\n\x00'): raise HTTPException(422,'Ungültiges Passwort')
        # Public provisioning is disabled until operator configures outbound abuse controls.
        if True: raise HTTPException(503,'Öffentliche Mailboxen noch nicht serverseitig freigegeben')
        address=localpart+'@'+domain
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if domain not in domains(db) or not policies().get(domain): raise HTTPException(403,'Domain nicht freigegeben')
            with (ROOT/'postfix-accounts.cf').open('a+',encoding='utf-8') as f:
                fcntl.flock(f,fcntl.LOCK_EX); f.seek(0); old=f.read()
                if db.query(MailboxPortalLink).filter_by(user_id=user.id).first(): raise HTTPException(409,'Bereits ein Postfach zugeordnet')
                aliases=(ROOT/'postfix-virtual.cf'); reserved={line.split()[0].lower() for line in aliases.read_text().splitlines() if line.strip() and not line.startswith('#')} if aliases.exists() else set()
                if address in reserved or address in {x.partition('|')[0].strip().lower() for x in old.splitlines()}: raise HTTPException(409,'Adresse vergeben')
                hashed=crypt.crypt(password,crypt.mksalt(crypt.METHOD_SHA512))
                if not hashed or not hashed.startswith('$6$'): raise HTTPException(500,'Hash fehlgeschlagen')
                f.write(('\n' if old and not old.endswith('\n') else '')+address+'|{SHA512-CRYPT}'+hashed+'\n'); f.flush(); os.fsync(f.fileno())
                try:
                    db.add(MailboxPortalLink(address=address,user_id=user.id)); db.commit()
                except Exception:
                    db.rollback(); f.seek(0); f.truncate(); f.write(old); f.flush(); os.fsync(f.fileno()); raise
        return RedirectResponse(BASE+'?section=webmail',303)
    def alias_plan(server,key,db):
        from urllib.parse import urlsplit
        u=urlsplit(server)
        if u.scheme!='https' or u.username or u.password or u.path not in ('','/') or u.query or u.fragment or u.hostname not in sync.hosts() or u.port not in (None,443): raise HTTPException(422,'Quellserver nicht erlaubt')
        try:
            with httpx.Client(timeout=20,follow_redirects=False,trust_env=False) as c:
                r=c.get('https://'+u.hostname+'/api/v1/get/alias/all',headers={'X-API-Key':key}); r.raise_for_status(); data=r.json()
            if not isinstance(data,list): raise ValueError()
        except (httpx.HTTPError,ValueError): raise HTTPException(502,'Alias-API nicht erreichbar')
        path=ROOT/'postfix-virtual.cf'
        old=path.read_text() if path.exists() else ''
        existing={x.split()[0].lower():x.split(None,1)[1] for x in old.splitlines() if x.strip() and not x.lstrip().startswith('#') and len(x.split(None,1))==2}
        accounts=ROOT/'postfix-accounts.cf'
        known={x.partition('|')[0].strip().lower() for x in accounts.read_text().splitlines() if '|' in x} if accounts.exists() else set()
        result=[]; seen=set()
        for row in data:
            if not isinstance(row,dict): continue
            a=str(row.get('address','')).strip().lower(); targets=[x.strip().lower() for x in str(row.get('goto','')).split(',')]
            catch=a.startswith('@'); d=a.rsplit('@',1)[-1]
            if str(row.get('active','0')).lower() not in ('1','true'): status='Inaktiv'
            elif not (valid_address(a) or (catch and valid_address('test'+a))) or not all(valid_address(x) for x in targets): status='Nicht unterstütztes Format'
            elif d not in domains(db): status='Zieldomain fehlt'
            elif a in known or a in seen: status='Adresskonflikt'
            elif a in existing: status='Bereits vorhanden' if existing[a].replace(' ','')==','.join(targets) else 'Adresskonflikt'
            elif any(x==a or x not in known and x.rsplit('@',1)[-1] in domains(db) for x in targets): status='Lokales Ziel fehlt oder Schleife'
            else: status='Importierbar'
            seen.add(a); result.append((a,','.join(targets),status,catch))
        return old,result
    @app.post(BASE+'/migration/aliases')
    def alias_preview(request:Request,server:str=Form(...),key:str=Form(...),db=Depends(get_db),user=Depends(admin)):
        origin(request); _,rows=alias_plan(server,key,db)
        table=''.join(f'<tr><td>{e(a)}</td><td>{e(t)}</td><td>{e(status)}</td></tr>' for a,t,status,catch in rows)
        body=f'<h2>Alias-Importvorschau</h2><table><tr><th>Adresse</th><th>Ziele</th><th>Status</th></tr>{table}</table><form method="post" action="{BASE}/migration/aliases/apply"><input type="hidden" name="server" value="{e(server)}"><label>API-Key erneut eingeben<input type="password" name="key" required></label><label><input type="checkbox" name="catchall" value="true">Catch-All ebenfalls übernehmen</label><button>Alle importierbaren Aliasse übernehmen</button></form><p>Die Daten werden beim Import erneut abgerufen und geprüft. Bestehende Adressen bleiben unverändert.</p>'
        return portal_page(db,user,'sal-mail','Alias-Import',body,'')
    @app.post(BASE+'/migration/aliases/apply')
    def alias_apply(request:Request,server:str=Form(...),key:str=Form(...),catchall:bool=Form(False),db=Depends(get_db),user=Depends(admin)):
        origin(request)
        with (ROOT/'sal-public.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with (ROOT/'postfix-accounts.cf').open('a+') as accounts:
                fcntl.flock(accounts,fcntl.LOCK_EX)
                with (ROOT/'postfix-virtual.cf').open('a+') as f:
                    fcntl.flock(f,fcntl.LOCK_EX)
                    old,rows=alias_plan(server,key,db)
                    lines=[a+' '+t+'\n' for a,t,status,catch in rows if status=='Importierbar' and (not catch or catchall)]
                    if lines: f.write(('\n' if old and not old.endswith('\n') else '')+''.join(lines)); f.flush(); os.fsync(f.fileno())
        return portal_page(db,user,'sal-mail','Alias-Import',f'<p>{len(lines)} Aliasse hinzugefügt. Nicht importierbare Einträge wurden übersprungen.</p><a href="{BASE}?section=migration">Zurück</a>','')
    @app.post(BASE+'/migration/inventory')
    def inventory(request:Request,server:str=Form(...),key:str=Form(...),db=Depends(get_db),user=Depends(admin)):
        from urllib.parse import urlsplit
        origin(request); u=urlsplit(server)
        if u.scheme!='https' or u.username or u.password or u.path not in ('','/') or u.query or u.fragment or u.hostname not in sync.hosts() or u.port not in (None,443): raise HTTPException(422,'Quellserver nicht erlaubt')
        try:
            with httpx.Client(timeout=20,follow_redirects=False,trust_env=False) as c:
                r=c.get('https://'+u.hostname+'/api/v1/get/mailbox/all',headers={'X-API-Key':key}); r.raise_for_status(); data=r.json()
            if not isinstance(data,list): raise ValueError()
            names=sorted({str(x.get('username','')).lower() for x in data if isinstance(x,dict) and valid_address(str(x.get('username','')).lower())})
            quotas={str(x.get('username','')).lower():str(x.get('quota','unbekannt')) for x in data if isinstance(x,dict)}
            rows=''.join(f'<label style="display:block"><input type="checkbox" name="addresses" value="{e(a)}" checked> {e(a)} – Quellquota (Bytes): {e(quotas.get(a,"unbekannt"))}</label>' for a in names)
            body=f'''<h2>Mailboxen auswählen ({len(names)})</h2><form method="post" action="{BASE}/migration/import"><input type="hidden" name="host" value="{e(u.hostname)}"><button type="button" onclick="this.form.querySelectorAll('[name=addresses]').forEach(x=>x.checked=true)">Alle auswählen</button><button type="button" onclick="this.form.querySelectorAll('[name=addresses]').forEach(x=>x.checked=false)">Keine auswählen</button>{rows}<label>Externe Anmeldeart<select name="source_auth_mode"><option value="dovecot_master" selected>Externer Master-Benutzer (Dovecot / Mailcow: mailbox*master)</option><option value="sasl_plain">Externer Master-Benutzer (SASL PLAIN Proxy-Auth)</option><option value="direct">Direkter externer Benutzer</option></select></label><label>Externer Master / Benutzer<input name="source_user" required></label><label>Externes Passwort<input type="password" name="source_password" autocomplete="new-password" required></label><label>Intervall<select name="interval"><option value="0">Einmalig</option><option value="15">15 Minuten</option><option value="60">Stündlich</option><option value="1440">Täglich</option></select></label><p>Der lokale Zielserver wird automatisch über den internen Dovecot-Master authentifiziert. Neue Mailboxen erhalten zufällige Passwörter; diese müssen später neu gesetzt werden. Bestehende Passwörter bleiben unverändert.</p><button>Domains und Mailboxen importieren und synchronisieren</button></form>'''
            return portal_page(db,user,'sal-mail','Mailcow-Import',body,'')
        except (httpx.HTTPError,ValueError): raise HTTPException(502,'Mailcow API nicht erreichbar oder Zugang ungültig')
    @app.post(BASE+'/migration/import')
    def import_selected(request:Request,host:str=Form(...),addresses:list[str]=Form(...),source_user:str=Form(...),source_password:str=Form(...),source_auth_mode:str=Form('dovecot_master'),target_user:str=Form(''),target_password:str=Form(''),interval:int=Form(0),db=Depends(get_db),user=Depends(admin)):
        origin(request)
        names=sorted(set(addresses))
        if not names or len(names)>500 or not all(valid_address(a) for a in names): raise HTTPException(422,'Ungültige Mailbox-Auswahl (max. 500)')
        secret=sync.prepare(host,source_user,source_password,target_user,target_password,interval,source_auth_mode=source_auth_mode)
        with (ROOT/'postfix-accounts.cf').open('a+',encoding='utf-8') as f:
            fcntl.flock(f,fcntl.LOCK_EX); f.seek(0); old=f.read()
            known={x.partition('|')[0].strip().lower() for x in old.splitlines() if '|' in x}
            aliases=ROOT/'postfix-virtual.cf'
            reserved={x.split()[0].lower() for x in aliases.read_text().splitlines() if x.strip() and not x.lstrip().startswith('#')} if aliases.exists() else set()
            if (set(names)-known)&reserved: raise HTTPException(409,'Eine Zieladresse ist bereits als Alias vergeben')
            lines=[]
            for a in names:
                if a not in known:
                    hashed=crypt.crypt(secrets.token_urlsafe(36),crypt.mksalt(crypt.METHOD_SHA512))
                    if not hashed or not hashed.startswith('$6$'): raise HTTPException(500,'Hash fehlgeschlagen')
                    lines.append(a+'|{SHA512-CRYPT}'+hashed+'\n')
            for d in sorted({a.split('@')[1] for a in names}):
                if not db.query(MailDomain).filter_by(name=d).first(): db.add(MailDomain(name=d))
            try:
                if lines: f.write(('\n' if old and not old.endswith('\n') else '')+''.join(lines)); f.flush(); os.fsync(f.fileno())
                db.commit()
            except Exception:
                db.rollback(); f.seek(0); f.truncate(); f.write(old); f.flush(); os.fsync(f.fileno()); raise
        sync.enqueue(names,host,secret,interval,delay=90)
        return RedirectResponse(BASE+'?section=sync',303)
    return page

def valid_address(a):
    return bool(re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,63}@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+',a)) and len(a)<=254 and '..' not in a and not a.split('@')[0].endswith('.')
