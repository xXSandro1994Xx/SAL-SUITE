"""Opt-in delegated submission using mailbox-specific SMTP credentials."""
import os, ssl, smtplib, imaplib, logging, json, re
from pathlib import Path
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from fastapi import HTTPException

log = logging.getLogger(__name__)

def send(address, role, user_id, to, subject, body, cc="", bcc="", attachments=(), in_reply_to="", references=""):
    if role not in ('owner', 'editor'): raise HTTPException(403)
    if os.getenv('SAL_MAIL_SHARED_SEND') != '1': raise HTTPException(503, 'Gemeinsamer Versand deaktiviert')
    groups = [[x.strip() for x in field.split(',') if x.strip()] for field in (to, cc, bcc)]
    recipients = list(dict.fromkeys(x for group in groups for x in group))
    if not groups[0]: raise HTTPException(422, 'Empfänger fehlt')
    if len(recipients)>20 or any(not re.fullmatch(r'[A-Za-z0-9.!#$%&\x27*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z0-9-]+', x) for x in recipients):
        raise HTTPException(422, 'Ungültige Empfänger')
    if len(subject)>500 or any(x in subject for x in '\r\n\x00') or len(body)>1000000: raise HTTPException(422, 'Ungültige Nachricht')
    try:
        rules=json.loads(Path('/mail-config/sal-mail-guard.json').read_text())
        rule=rules[address]
        if rule['blocked'] or int(rule['daily'])<=0: raise HTTPException(403,'Versand gesperrt')
        credentials=json.loads(Path(os.environ['SAL_MAIL_SHARED_SMTP_SECRETS']).read_text())
        password=credentials[address]
        if not isinstance(password,str) or not password: raise ValueError()
    except (OSError, KeyError, ValueError, TypeError): raise HTTPException(503,'Versandkonfiguration fehlt') from None
    from modules.sal_mail_signatures import append
    body=append(address,body)
    msg=EmailMessage(); msg['From']=address; msg['To']=', '.join(groups[0]); msg['Subject']=subject; msg['Date']=formatdate(localtime=False); msg['Message-ID']=make_msgid(); msg.set_content(body)
    from modules.sal_mail_threads import ids
    for name,value in [('In-Reply-To',in_reply_to),('References',references)]:
        if value:
            if len(value)>6000 or ' '.join(ids(value))!=value: raise HTTPException(422,'Ungültige Antwort-Header')
            msg[name]=value
    if groups[1]: msg['Cc']=', '.join(groups[1])
    if len(attachments)>5 or sum(len(data) for name,data in attachments)>10*1024*1024:
        raise HTTPException(413,'Maximal 5 Anhänge und 10 MiB')
    for name,data in attachments:
        if not name or len(name)>255 or any(c in name for c in '\r\n\x00'): raise HTTPException(422,'Ungültiger Dateiname')
        msg.add_attachment(data,maintype='application',subtype='octet-stream',filename=name)
    context=ssl.create_default_context()
    try:
        with smtplib.SMTP(os.getenv('SAL_MAIL_SMTP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_SMTP_PORT','587')),timeout=20) as smtp:
            smtp.ehlo(); smtp.starttls(context=context); smtp.ehlo(); smtp.login(address,password)
            refused=smtp.send_message(msg,from_addr=address,to_addrs=recipients)
    except (OSError,smtplib.SMTPException,ValueError): raise HTTPException(502,'SMTP fehlgeschlagen oder Status unklar; vor erneutem Versand prüfen') from None
    log.info('shared_mail_send user=%s mailbox=%s accepted=%s',user_id,address,len(recipients)-len(refused))
    saved=False
    try:
        with imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=context,timeout=15) as client:
            client.login(address,password)
            folder=os.getenv('SAL_MAIL_SHARED_SENT_FOLDER','Sent')
            if not re.fullmatch(r'[A-Za-z0-9._ /-]{1,100}',folder): raise ValueError()
            saved=client.append('"'+folder+'"','(\\Seen)',None,msg.as_bytes())[0]=='OK'
    except (OSError,imaplib.IMAP4.error,ValueError): pass
    return {'accepted':len(recipients)-len(refused),'refused':len(refused),'saved':saved}
