"""Read-only shared inbox counters; authorization is enforced by route."""
import os, ssl, imaplib
from fastapi import HTTPException

def unread(address):
    if os.getenv('SAL_MAIL_SHARED_READ') != '1': raise HTTPException(503,'Mailzugriff deaktiviert')
    master=os.getenv('SAL_MAIL_SHARED_MASTER_USER','')
    secret=os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD','')
    if not master or not secret or any(c in master+secret for c in '\x00\r\n'): raise HTTPException(503,'Master-Zugang fehlt')
    try:
        with imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=ssl.create_default_context(),timeout=15) as client:
            client.authenticate('PLAIN',lambda _: (address+'\x00'+master+'\x00'+secret).encode())
            if client.select('INBOX',readonly=True)[0]!='OK': raise HTTPException(502,'Postfach nicht erreichbar')
            status,data=client.uid('search',None,'UNSEEN')
            if status!='OK' or not data: raise HTTPException(502,'Suche fehlgeschlagen')
            return len((data[0] or b'').split())
    except (OSError,imaplib.IMAP4.error,ValueError): raise HTTPException(502,'IMAP fehlgeschlagen') from None

def read(address, operation, folder='INBOX', uid='', validity='', attachment=-1, page=1, query='', filter_by='all'):
    import re
    from email import policy
    from email.parser import BytesParser
    if os.getenv('SAL_MAIL_SHARED_READ')!='1': raise HTTPException(503,'Mailzugriff deaktiviert')
    master=os.getenv('SAL_MAIL_SHARED_MASTER_USER',''); secret=os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD','')
    if not master or not secret or any(c in master+secret for c in '\x00\r\n'): raise HTTPException(503,'Master-Zugang fehlt')
    if not folder or len(folder)>255 or not folder.isascii() or any(c in folder for c in '\x00\r\n'): raise HTTPException(422,'Ungültiger Ordner')
    try:
        with imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=ssl.create_default_context(),timeout=15) as c:
            c.authenticate('PLAIN',lambda _: (address+'\x00'+master+'\x00'+secret).encode())
            if operation in ('folders','conversations'):
                status,rows=c.list()
                if status!='OK': raise HTTPException(502)
                names=[]
                for row in rows or []:
                    m=re.fullmatch(rb'\(([^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (.+)',row) if isinstance(row,bytes) else None
                    if not m or b'\\noselect' in m[1].lower(): continue
                    name=m[2]
                    if name.startswith(b'"') and name.endswith(b'"'): name=re.sub(rb'\\(.)',rb'\1',name[1:-1])
                    names.append(name.decode('ascii'))
                if operation=='conversations':
                    from modules.sal_mail_conversations import overview
                    return overview(c,folder,names)
                return {'folders':names}
            if c.select('"'+folder.replace('\\','\\\\').replace('"','\\"')+'"',readonly=True)[0]!='OK': raise HTTPException(404,'Ordner fehlt')
            v=c.response('UIDVALIDITY')[1]; current=v[0].decode() if v and v[0] else ''
            if operation in ('message','attachment'):
                if not re.fullmatch('[1-9][0-9]{0,9}',uid) or not current or validity!=current: raise HTTPException(409,'Nachrichtenliste neu laden')
                status,rows=c.uid('fetch',uid,'(RFC822.SIZE)'); m=re.search(rb'RFC822.SIZE (\d+)',rows[0]) if status=='OK' and rows and isinstance(rows[0],bytes) else None
                if not m: raise HTTPException(404)
                if int(m[1])>20*1024*1024: raise HTTPException(413)
                status,rows=c.uid('fetch',uid,'(BODY.PEEK[])')
                if status!='OK' or not rows or not isinstance(rows[0],tuple): raise HTTPException(404)
                msg=BytesParser(policy=policy.default).parsebytes(rows[0][1])
                attachments=list(msg.iter_attachments())
                if operation=='attachment':
                    if attachment<0 or attachment>=len(attachments): raise HTTPException(404)
                    item=attachments[attachment]
                    data=item.get_payload(decode=True)
                    if data is None: raise HTTPException(415,'Anhangformat nicht unterstützt')
                    return (item.get_filename() or 'attachment',data)
                part=msg.get_body(preferencelist=('plain',))
                return {'uid':uid,'subject':str(msg.get('Subject','')),'from':str(msg.get('From','')),'body':str(part.get_content()) if part else '', 'uidvalidity':current, 'attachments':[{'index':i,'filename':a.get_filename() or 'attachment','content_type':a.get_content_type()} for i,a in enumerate(attachments)]}
            from modules.sal_mail_listing import listing
            ids,total=listing(c,page,query, 'unread' if operation=='unread' else filter_by)
            if operation=='unread': return {'unread':total}
            result=[]
            for item in ids:
                if not item.isdigit(): continue
                status,parts=c.uid('fetch',item,'(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])')
                if status!='OK' or not parts or not isinstance(parts[0],tuple): continue
                msg=BytesParser(policy=policy.default).parsebytes(parts[0][1]); flags=imaplib.ParseFlags(parts[0][0])
                result.append({'uid':item.decode(),'subject':str(msg.get('Subject','')),'from':str(msg.get('From','')),'date':str(msg.get('Date','')),'seen':b'\\Seen' in flags,'important':b'\\Flagged' in flags})
            return {'messages':result,'uidvalidity':current,'page':page,'total':total,'page_size':50}
    except (OSError,imaplib.IMAP4.error,ValueError,UnicodeError): raise HTTPException(502,'IMAP fehlgeschlagen') from None
