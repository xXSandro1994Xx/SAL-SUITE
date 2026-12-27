"""Append-only IMAP draft snapshots; never delete existing mail."""
import os, ssl, imaplib, re
from email.message import EmailMessage
from email import policy
from fastapi import HTTPException

def save(address, role, to='', subject='', body='', cc='', bcc=''):
    if role not in ('owner','editor'): raise HTTPException(403)
    if os.getenv('SAL_MAIL_SHARED_READ')!='1' or os.getenv('SAL_MAIL_DRAFTS')!='1': raise HTTPException(503,'Entwürfe deaktiviert')
    if any(len(x)>2000 or any(c in x for c in '\r\n\x00') for x in (to,subject,cc,bcc)): raise HTTPException(422,'Ungültige Kopfdaten')
    if len(body.encode())>1024*1024: raise HTTPException(413)
    folder=os.getenv('SAL_MAIL_DRAFT_FOLDER','Drafts')
    if not re.fullmatch(r'[A-Za-z0-9._ /-]{1,100}',folder): raise HTTPException(503,'Ungültiger Entwurfsordner')
    master=os.getenv('SAL_MAIL_SHARED_MASTER_USER',''); secret=os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD','')
    if not master or not secret or any(c in master+secret for c in '\x00\r\n'): raise HTTPException(503,'Master-Zugang fehlt')
    msg=EmailMessage(policy=policy.SMTP); msg['From']=address
    for key,value in [('To',to),('Cc',cc),('Bcc',bcc),('Subject',subject)]:
        if value: msg[key]=value
    msg.set_content(body)
    try:
        with imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=ssl.create_default_context(),timeout=15) as c:
            c.authenticate('PLAIN',lambda _: (address+'\x00'+master+'\x00'+secret).encode())
            status,data=c.append('"'+folder+'"',r'(\Draft)',None,msg.as_bytes())
            if status!='OK': raise HTTPException(502,'Entwurf nicht gespeichert; Ordner prüfen')
            return {'saved':True,'folder':folder}
    except (OSError,imaplib.IMAP4.error,ValueError): raise HTTPException(502,'Entwurf nicht bestätigt') from None
