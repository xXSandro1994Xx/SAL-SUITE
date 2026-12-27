"""Bounded conversation overview within one authorized mailbox."""
import imaplib, re
from email import policy
from email.parser import BytesParser
from modules.sal_mail_threads import groups

def overview(client, folder, folders):
    rows=[]; skipped=[]
    names=list(dict.fromkeys([folder]+[n for n in folders if n.casefold()!=folder.casefold()]))
    for name in names[:8]:
        if not name.isascii() or any(c in name for c in '\r\n\x00'): continue
        if client.select('"'+name.replace('\\','\\\\').replace('"','\\"')+'"',readonly=True)[0]!='OK':
            skipped.append(name); continue
        v=client.response('UIDVALIDITY')[1]; validity=v[0].decode('ascii') if v and v[0] else ''
        if not validity.isdigit(): skipped.append(name); continue
        status,data=client.uid('search',None,'ALL')
        if status!='OK' or not data: skipped.append(name); continue
        uids=sorted((x for x in (data[0] or b'').split() if x.isdigit()),key=int)[-50:]
        if not uids: continue
        status,parts=client.uid('fetch',b','.join(uids),'(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)])')
        if status!='OK': skipped.append(name); continue
        for part in parts or []:
            if not isinstance(part,tuple): continue
            match=re.search(rb'\bUID (\d+)',part[0]);
            if not match or match[1] not in uids: continue
            msg=BytesParser(policy=policy.default).parsebytes(part[1]); flags=imaplib.ParseFlags(part[0])
            meta={'folder':name,'uid':match[1].decode(),'uidvalidity':validity,'subject':str(msg.get('Subject','')),'from':str(msg.get('From','')),'date':str(msg.get('Date','')),'seen':b'\\Seen' in flags}
            rows.append((meta['uid'],msg,meta))
    return {'conversations':[[r[2] for r in g] for g in groups(rows)],'folder_limit':8,'messages_per_folder':50,'partial':True,'skipped_folders':skipped}
