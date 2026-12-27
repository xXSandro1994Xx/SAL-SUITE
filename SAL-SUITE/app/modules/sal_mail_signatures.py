"""Mailbox signatures, stored atomically; callers enforce mailbox ownership."""
import json, fcntl
from pathlib import Path
from modules.sal_mail_quota import atomic
ROOT=Path('/mail-config')
def get(address):
    try: return json.loads((ROOT/'sal-mail-signatures.json').read_text()).get(address,'')
    except FileNotFoundError: return ''
def save(address,text):
    if len(text)>4000 or '\x00' in text: raise ValueError('Ungültige Signatur')
    with (ROOT/'sal-public.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        path=ROOT/'sal-mail-signatures.json'
        data=json.loads(path.read_text()) if path.exists() else {}
        if text.strip(): data[address]=text.strip()
        else: data.pop(address,None)
        atomic(path,json.dumps(data,ensure_ascii=False))
def append(address,body):
    signature=get(address)
    return body+'\n\n-- \n'+signature if signature else body
