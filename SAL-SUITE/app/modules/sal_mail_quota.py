"""DMS quota configuration and read-only SMTP counters."""
import fcntl, os, tempfile, sqlite3, datetime, re, json
from pathlib import Path
ROOT=Path('/mail-config')
DB=Path('/mail-guard-stats/counts.sqlite')
def atomic(path, content):
    fd,tmp=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f: f.write(content); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
def quotas():
    p=ROOT/'postfix-quotas.cf'
    return dict(line.split(':',1) for line in p.read_text().splitlines() if ':' in line and not line.lstrip().startswith('#')) if p.exists() else {}
def apply(address,mb,daily):
    if not re.fullmatch(r'[a-z0-9._+-]+@[a-z0-9.-]+',address) or not 1<=mb<=1048576 or not 0<=daily<=100000: raise ValueError('Ungültige Limits')
    with (ROOT/'sal-public.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        known={x.partition('|')[0].strip().lower() for x in (ROOT/'postfix-accounts.cf').read_text().splitlines() if '|' in x and not x.lstrip().startswith('#')}
        if address not in known: raise ValueError('Unbekannte Mailbox')
        p=ROOT/'postfix-quotas.cf'; old=p.read_text() if p.exists() else ''
        lines=[x for x in old.splitlines() if x.partition(':')[0].strip().lower()!=address]
        lines.append(f'{address}:{mb}M')
        g=ROOT/'sal-mail-guard.json'; rules=json.loads(g.read_text()) if g.exists() else {}
        rules[address]=dict(daily=daily,blocked=bool(rules.get(address,{}).get('blocked',False)))
        atomic(g,json.dumps(rules)); atomic(p,'\n'.join(lines)+'\n')
def stats():
    day=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    try:
        with sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True,timeout=2) as db:
            return dict(db.execute('SELECT user,n FROM counts WHERE day=?',(day,)))
    except sqlite3.Error: return None
