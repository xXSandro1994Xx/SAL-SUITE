"""Postfix policy daemon; counts authenticated recipient attempts, UTC day."""
import json, sqlite3, socketserver, os, datetime, re
from pathlib import Path
ROOT=Path(os.environ.get('SAL_MAIL_CONFIG','/mail-config'))
DB=Path(os.environ.get('SAL_MAIL_GUARD_DB','/var/lib/sal-mail-guard/counts.sqlite'))
def decide(fields):
    user=fields.get('sasl_username','').lower()
    if not user: return 'DUNNO'
    rules=json.loads((ROOT/'sal-mail-guard.json').read_text())
    rule=rules.get(user)
    if rule is None: return 'DUNNO'
    if rule['blocked']: return 'REJECT Mailbox sending disabled'
    day=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    with sqlite3.connect(DB,timeout=5) as db:
        db.execute('CREATE TABLE IF NOT EXISTS counts (day TEXT, user TEXT, n INTEGER, PRIMARY KEY(day,user))')
        db.execute('BEGIN IMMEDIATE')
        n=db.execute('SELECT n FROM counts WHERE day=? AND user=?',(day,user)).fetchone()
        if (n[0] if n else 0)>=rule['daily']: return 'REJECT Daily recipient limit reached'
        db.execute('INSERT INTO counts VALUES (?,?,1) ON CONFLICT(day,user) DO UPDATE SET n=n+1',(day,user))
        db.execute('DELETE FROM counts WHERE day < date(?,\'-7 days\')',(day,))
    return 'DUNNO'
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(10)
        while True:
            fields={}
            for _ in range(100):
                line=self.rfile.readline(8193)
                if not line or len(line)>8192: return
                if line in (b'\n',b'\r\n'): break
                k,_,v=line.decode('utf-8','replace').strip().partition('='); fields[k]=v
            else: return
            try: action=decide(fields)
            except Exception: action='DEFER_IF_PERMIT Mail policy unavailable'
            self.wfile.write(('action='+action+'\n\n').encode()); self.wfile.flush()
class Server(socketserver.TCPServer):
    allow_reuse_address=True
if __name__=='__main__':
    DB.parent.mkdir(parents=True,exist_ok=True)
    with Server(('0.0.0.0',10040),Handler) as server: server.serve_forever()
