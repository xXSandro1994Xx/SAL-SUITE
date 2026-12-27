"""Opt-in delegated IMAP mutations; no global EXPUNGE or permanent deletion."""
import os, ssl, imaplib, re, logging
from fastapi import HTTPException

log=logging.getLogger(__name__)

def quoted(folder):
    if not re.fullmatch(r'[\x20-\x7e]{1,255}',folder) or folder.startswith('~'):
        raise HTTPException(422,'Ungültiger Ordner (IMAP-ASCII erforderlich)')
    return '"'+folder.replace('\\','\\\\').replace('"','\\"')+'"'

def manage(address,role,user_id,folder,uid,action,target='',uidvalidity=''):
    if role not in ('owner','editor'): raise HTTPException(403)
    if os.getenv('SAL_MAIL_SHARED_READ')!='1' or os.getenv('SAL_MAIL_SHARED_MANAGE')!='1': raise HTTPException(503,'Nachrichtenverwaltung deaktiviert')
    if action not in ('seen','unseen','flag','unflag','move','trash','spam','notspam','create','rename'): raise HTTPException(422)
    source=quoted(folder)
    if action not in ('create','rename') and (not re.fullmatch(r'[1-9][0-9]{0,9}',uid) or not re.fullmatch(r'[1-9][0-9]{0,9}',uidvalidity)): raise HTTPException(422,'Ungültige Nachrichten-ID')
    master=os.getenv('SAL_MAIL_SHARED_MASTER_USER',''); secret=os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD','')
    if not master or not secret: raise HTTPException(503,'Master-Zugang fehlt')
    if action=='spam': target=os.getenv('SAL_MAIL_SHARED_JUNK_FOLDER','Junk')
    if action=='notspam': target='INBOX'
    if action=='trash': target=os.getenv('SAL_MAIL_SHARED_TRASH_FOLDER','Trash')
    dest=quoted(target) if action in ('move','trash','spam','notspam','create','rename') else None
    if action in ('move','trash','spam','notspam','rename') and folder.casefold()==target.casefold(): raise HTTPException(422,'Quelle und Ziel identisch')
    if action=='rename' and folder.upper()=='INBOX': raise HTTPException(422,'INBOX darf nicht umbenannt werden')
    client=None
    try:
        client=imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST',os.getenv('SAL_MAIL_HOST','example.local')),int(os.getenv('SAL_MAIL_IMAP_PORT','993')),ssl_context=ssl.create_default_context(),timeout=15)
        client.authenticate('PLAIN',lambda _: (address+'\x00'+master+'\x00'+secret).encode())
        if action=='create': result=client.create(dest)
        elif action=='rename': result=client.rename(source,dest)
        else:
            if client.select(source,readonly=False)[0]!='OK': raise HTTPException(404,'Ordner fehlt')
            validity=client.response('UIDVALIDITY')[1]
            if not validity or validity[0]!=uidvalidity.encode(): raise HTTPException(409,'Ordner geändert; bitte neu laden')
            status, data=client.uid('fetch',uid,'(UID)')
            if status!='OK' or not any(isinstance(x,bytes) and re.search(rb'\bUID '+uid.encode()+rb'\b',x) for x in data or []): raise HTTPException(404,'Nachricht fehlt')
            if action in ('move','trash','spam','notspam'):
                if 'MOVE' not in client.capabilities: raise HTTPException(501,'IMAP MOVE wird benötigt')
                imaplib.Commands.setdefault('MOVE', ('SELECTED',))
                result=client.uid('MOVE',uid,dest)
            else:
                flag='\\Seen' if action in ('seen','unseen') else '\\Flagged'
                result=client.uid('STORE',uid,'+FLAGS.SILENT' if action in ('seen','flag') else '-FLAGS.SILENT','('+flag+')')
        if result[0]!='OK': raise HTTPException(409,'IMAP-Aktion abgelehnt')
        log.info('shared_mail_manage user=%s mailbox=%s action=%s',user_id,address,action)
    except (OSError,imaplib.IMAP4.error,ValueError,UnicodeError): raise HTTPException(502,'IMAP-Aktion fehlgeschlagen oder Status unklar') from None
    finally:
        if client:
            try: client.logout()
            except Exception: pass
    return target if action=='rename' else folder
