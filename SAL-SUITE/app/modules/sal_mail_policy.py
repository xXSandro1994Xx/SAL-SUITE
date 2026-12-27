"""Provisioning policy metadata; does not enforce SMTP or storage quotas."""
import json, os, fcntl, tempfile
from pathlib import Path
ROOT=Path('/mail-config')
FILE=ROOT/'sal-mail-offers.json'
TIERS=('Standard','Premium','VIP')
KINDS=('personal','fanpage','channel')
def load():
    try: return json.loads(FILE.read_text())
    except FileNotFoundError: return {'domains':{},'tiers':{},'users':{}}
def update(section,key,value):
    with (ROOT/'sal-public.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        data=load(); data[section][key]=value
        fd,name=tempfile.mkstemp(dir=ROOT)
        try:
            with os.fdopen(fd,'w') as f: json.dump(data,f); f.flush(); os.fsync(f.fileno())
            os.replace(name,FILE)
        finally:
            if os.path.exists(name): os.unlink(name)
def limits(user,data):
    groups={str(x).casefold() for x in getattr(user,'permission_group_names',[])}
    tier=next((x for x in reversed(TIERS) if x.casefold() in groups),'Standard')
    return data['users'].get(str(user.id),data['tiers'].get(tier,{'personal':1,'fanpage':0,'channel':0,'quota_mb':1024,'daily':50}))
