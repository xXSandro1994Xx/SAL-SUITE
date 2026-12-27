"""Opt-in, read-only delegated webmail. No mailbox credentials in browser."""
import os, ssl, imaplib, re, logging
from email import policy
from email.parser import BytesParser
from html import escape
from urllib.parse import urlencode
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, Response
from urllib.parse import quote

log = logging.getLogger(__name__)

def read_mail(address, folder, uid, user_id, role, attachment=None, page=1, query='', filter_by='all', conversations=False):
    if role not in ('owner','editor','reader'):
        raise HTTPException(403)
    if os.getenv('SAL_MAIL_SHARED_READ') != '1':
        raise HTTPException(503,'Gemeinsamer Mailzugriff ist noch deaktiviert.')
    master=os.getenv('SAL_MAIL_SHARED_MASTER_USER','')
    secret=os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD','')
    if not master or not secret or any(c in master+secret for c in '\x00\r\n'):
        raise HTTPException(503,'Master-Zugang fehlt.')
    if not folder or len(folder)>255 or any(c in folder for c in '\x00\r\n') or (uid and not re.fullmatch(r'[0-9]{1,10}',uid)):
        raise HTTPException(422,'Ungültige Auswahl')
    def link(**params):
        return escape('/agency/sal-mail/shared?'+urlencode(dict(address=address,**params)),quote=True)
    client=None
    try:
        client=imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=ssl.create_default_context(),timeout=15)
        client.authenticate('PLAIN',lambda _: (address+'\x00'+master+'\x00'+secret).encode())
        quoted='"'+folder.replace('\\','\\\\').replace('"','\\"')+'"'
        if client.select(quoted,readonly=True)[0]!='OK': raise HTTPException(404,'Ordner fehlt')
        body='<h1>'+escape(address)+'</h1><p>Nur Lesen · '+escape(role)+'</p><a href="/agency/sal-mail?section=claim">Zurück</a>'
        if role=='owner':
            from modules.sal_mail_signatures import get
            body+='<details><summary>Mailbox-Signatur</summary><form method="post" action="/agency/sal-mail/shared/signature"><input type="hidden" name="address" value="'+escape(address,quote=True)+'"><textarea name="signature" maxlength="4000">'+escape(get(address))+'</textarea><button>Speichern</button></form></details>'
        if role in ('owner','editor') and os.getenv('SAL_MAIL_SHARED_SEND')=='1':
            body+='<details><summary>Neue Nachricht</summary><form method="post" enctype="multipart/form-data" action="/agency/sal-mail/shared/send"><input type="hidden" name="address" value="'+escape(address,quote=True)+'"><label>Empfänger (Komma-getrennt)<input name="to" required></label><label>CC<input name="cc"></label><label>BCC<input name="bcc"></label><label>Anhänge<input type="file" name="files" multiple></label><label>Betreff<input name="subject" maxlength="500"></label><label>Nachricht<textarea name="body" required></textarea></label><button>Senden</button></form></details>'
        if role in ('owner','editor') and os.getenv('SAL_MAIL_DRAFTS')=='1':
            body+='<details><summary>Entwurf erstellen</summary><form method="post" action="/agency/sal-mail/shared/draft"><input type="hidden" name="address" value="'+escape(address,quote=True)+'"><label>An<input name="to"></label><label>CC<input name="cc"></label><label>BCC<input name="bcc"></label><label>Betreff<input name="subject"></label><textarea name="body"></textarea><button>Entwurf speichern</button></form></details>'
        body+='<form method="get"><input type="hidden" name="address" value="'+escape(address,quote=True)+'"><label>IMAP-Ordner <input name="folder" value="'+escape(folder,quote=True)+'"></label><button>Öffnen</button></form>'
        folder_names=[]
        status, entries=client.list()
        if status=='OK':
            body+='<nav>'
            for entry in entries or []:
                if not isinstance(entry,bytes): continue
                match=re.fullmatch(rb'\(([^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (.+)',entry)
                if not match or b'\\Noselect' in match[1]: continue
                raw=match[2]
                if raw.startswith(b'"') and raw.endswith(b'"'): raw=re.sub(rb'\\(.)',rb'\1',raw[1:-1])
                try: name=raw.decode('ascii')
                except UnicodeError: continue
                folder_names.append(name)
                body+='<a style="margin-right:12px" href="'+link(folder=name)+'">'+escape(name)+'</a>'
            body+='</nav>'
        if role in ('owner','editor') and os.getenv('SAL_MAIL_SHARED_MANAGE')=='1':
            validity=client.response('UIDVALIDITY')[1]
            valid=validity[0].decode('ascii') if validity and validity[0] else ''
            def manage_form(action,label,target=False):
                fields=dict(address=address,folder=folder,uid=uid,uidvalidity=valid,action=action)
                hidden=''.join('<input type="hidden" name="'+k+'" value="'+escape(v,quote=True)+'">' for k,v in fields.items())
                return '<form method="post" action="/agency/sal-mail/shared/manage">'+hidden+(('<label>Zielordner <select name="target" required>'+''.join('<option value="'+escape(n,quote=True)+'">'+escape(n)+'</option>' for n in folder_names if n!=folder)+'</select></label>' if action=='move' else '<label>Zielordner <input name="target" required></label>') if target else '')+'<button>'+label+'</button></form>'
            body+=manage_form('create','Ordner erstellen',True)+manage_form('rename','Ordner umbenennen',True)
            if uid:
                for action,label in [('seen','Als gelesen markieren'),('unseen','Als ungelesen markieren'),('flag','Als wichtig markieren'),('unflag','Wichtig-Markierung entfernen'),('trash','In Papierkorb verschieben')]:
                    body+=manage_form(action,label)
                body+=manage_form('move','Nachricht verschieben',True)
                if folder.casefold()==os.getenv('SAL_MAIL_SHARED_JUNK_FOLDER','Junk').casefold(): body+=manage_form('notspam','Kein Spam – in Posteingang')
                else: body+=manage_form('spam','Als Spam verschieben')
        if uid:
            status, sizes=client.uid('fetch',uid,'(RFC822.SIZE)')
            size_match=re.search(rb'RFC822.SIZE (\d+)',sizes[0] or b'') if status=='OK' and sizes and isinstance(sizes[0],bytes) else None
            if not size_match: raise HTTPException(404,'Nachricht fehlt')
            if int(size_match[1])>20*1024*1024: raise HTTPException(413,'Nachricht größer als 20 MiB')
            status,data=client.uid('fetch',uid,'(BODY.PEEK[])')
            if status!='OK' or not data or not isinstance(data[0],tuple): raise HTTPException(404,'Nachricht fehlt')
            msg=BytesParser(policy=policy.default).parsebytes(data[0][1]); part=msg.get_body(preferencelist=('plain',))
            attachments=list(msg.iter_attachments())
            if attachment is not None:
                if attachment<0 or attachment>=len(attachments): raise HTTPException(404,'Anhang fehlt')
                item=attachments[attachment]; payload=item.get_payload(decode=True)
                if payload is None: raise HTTPException(422,'Anhangformat nicht unterstützt')
                name=str(item.get_filename() or 'anhang').replace('\r','').replace('\n','')
                log.info('shared_mail_attachment user=%s mailbox=%s',user_id,address)
                return Response(payload,media_type='application/octet-stream',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name,safe=''),'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
            for i,item in enumerate(attachments):
                body+='<p><a href="'+link(folder=folder,uid=uid,attachment=i)+'">Anhang: '+escape(str(item.get_filename() or 'Anhang'))+'</a></p>'
            content=part.get_content() if part else 'Keine Textversion vorhanden.'
            if role in ('owner','editor') and os.getenv('SAL_MAIL_SHARED_SEND')=='1':
                from modules.sal_mail_threads import recipients, reply_headers, subject
                parent,refs=reply_headers(msg)
                for label,mode,prefix in [('Antworten','reply','Re: '),('Allen antworten','all','Re: '),('Weiterleiten','forward','Fwd: ')]:
                    recipient,cc=recipients(msg,address,mode=='all') if mode!='forward' else ('','')
                    hidden=''.join('<input type="hidden" name="'+k+'" value="'+escape(v,quote=True)+'">' for k,v in [('in_reply_to',parent),('references',refs)] if mode!='forward')
                    body+='<details><summary>'+label+'</summary><form method="post" enctype="multipart/form-data" action="/agency/sal-mail/shared/send">'+hidden+'<input type="hidden" name="address" value="'+escape(address,quote=True)+'"><label>An<input name="to" required value="'+escape(recipient,quote=True)+'"></label><label>CC<input name="cc" value="'+escape(cc,quote=True)+'"></label><label>BCC<input name="bcc"></label><label>Betreff<input name="subject" value="'+escape(subject(msg.get('Subject'),prefix),quote=True)+'"></label><textarea name="body" required>'+escape('\n\n--- Ursprüngliche Nachricht ---\n'+str(content))+'</textarea><input type="file" name="files" multiple><button>Senden</button></form></details>'
            body+='<h2>'+escape(str(msg.get('Subject','')))+'</h2><p>'+escape(str(msg.get('From','')))+'</p><pre style="white-space:pre-wrap">'+escape(str(content))+'</pre><p>Nachrichtenlimit 20 MiB.</p><a href="'+link(folder=folder)+'">Nachrichtenliste</a>'
        elif conversations:
            from modules.sal_mail_conversations import overview
            result=overview(client,folder,folder_names)
            body+='<p>Ordnerübergreifende Vorschau: maximal 8 Ordner, je 50 Nachrichten.</p><a href="'+link(folder=folder)+'">Normale Liste</a>'
            for group in result['conversations']:
                body+='<details><summary>'+escape(group[0]['subject'])+' · '+str(len(group))+'</summary>'
                for item in group:
                    body+='<p><a href="'+link(folder=item['folder'],uid=item['uid'])+'">'+escape(item['folder']+' · '+item['subject']+' · '+item['from'])+'</a></p>'
                body+='</details>'
        else:
            body+='<p><a href="'+link(folder=folder,conversations='true')+'">Ordnerübergreifende Konversationen</a></p>'
            from modules.sal_mail_listing import listing
            ids,total=listing(client,page,query,filter_by)
            body+='<form method="get"><input type="hidden" name="address" value="'+escape(address,quote=True)+'"><input type="hidden" name="folder" value="'+escape(folder,quote=True)+'"><input name="query" maxlength="200" placeholder="Betreff oder Absender" value="'+escape(query,quote=True)+'"><select name="filter_by">'+''.join('<option value="'+v+'"'+(' selected' if v==filter_by else '')+'>'+label+'</option>' for v,label in [('all','Alle'),('unread','Ungelesen'),('important','Wichtig')])+'</select><button>Suchen</button></form>'
            body+='<p>Seite '+str(page)+' · '+str(total)+' Treffer</p>'
            for n,label in [(page-1,'Zurück'),(page+1,'Weiter')]:
                if n>=1 and (n-1)*50<total: body+='<a style="margin-right:12px" href="'+link(folder=folder,page=n,query=query,filter_by=filter_by)+'">'+label+'</a>'
            rows=[]
            for item in ids:
                if not item.isdigit(): continue
                status,parts=client.uid('fetch',item,'(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)])')
                if status!='OK' or not parts or not isinstance(parts[0],tuple): continue
                flags=imaplib.ParseFlags(parts[0][0]); marker=('Ungelesen · ' if b'\\Seen' not in flags else '')+('Wichtig · ' if b'\\Flagged' in flags else '')
                msg=BytesParser(policy=policy.default).parsebytes(parts[0][1]); rows.append((item.decode(),msg,marker))
            from modules.sal_mail_threads import groups
            for group in groups(rows):
                if len(group)>1: body+='<details><summary>'+escape(str(group[0][1].get('Subject','Ohne Betreff')))+' · '+str(len(group))+' Nachrichten</summary>'
                for item,msg,marker in group:
                    body+='<p><a href="'+link(folder=folder,uid=item)+'">'+escape(marker+str(msg.get('Subject','Ohne Betreff')))+' </a> – '+escape(str(msg.get('From','')))+'</p>'
                if len(group)>1: body+='</details>'

        log.info('shared_mail_read user=%s mailbox=%s',user_id,address)
        return HTMLResponse('<!doctype html><meta charset="utf-8"><title>Gemeinsames Postfach</title>'+body+('<meta name="sal-contact-principal" content="u'+str(int(user_id))+'"><script src="/agency/sal-mail/contacts.js" defer></script>' if role in ('owner','editor') else ''),headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'",'Referrer-Policy':'no-referrer'})
    except (OSError,imaplib.IMAP4.error,UnicodeError,ValueError):
        raise HTTPException(502,'Gemeinsamer Mailzugriff fehlgeschlagen') from None
    finally:
        if client:
            try: client.logout()
            except Exception: pass
