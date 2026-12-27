from pathlib import Path
import shutil, time, py_compile
root=Path(__file__).resolve().parent
p=root/'app/crypto_devices.py'; j=root/'public/sal-crypto-recovery.js'; h=root/'public/index.html'
s=p.read_text(); js=j.read_text(); html=h.read_text()
if 'def smart_pending(' in s: raise SystemExit('Patch bereits vorhanden.')
anchor="    def pair_row(db,aid,ticket):"
assert s.count(anchor)==1 and "'approved':bool(row['approved'])" in s
extra='''    @router.post('/smart/start')
    def smart_start(payload: Device, request: Request):
        try:
            raw=base64.b64decode(payload.public_key,validate=True)
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),raw)
            if hashlib.sha256(raw).hexdigest()!=payload.device_id: raise ValueError()
        except Exception: raise HTTPException(400,'Ungültiger Schlüssel.')
        with get_db() as db:
            aid=int(require_auth(request,db)['id'])
            if aid!=payload.account_id: raise HTTPException(403,'Profilwechsel.')
            lock_account(db,aid); reject_revoked(db,aid,payload.device_id)
            now=int(time.time())
            old=db.fetch_one("SELECT ticket,expires FROM sal_crypto_pair WHERE account_id=%s AND target=%s AND packet='smart-android' AND approved=0 AND expires>%s",(aid,payload.device_id,now))
            if old: return {'ticket':old['ticket'],'expires_in':int(old['expires'])-now}
            db.execute('DELETE FROM sal_crypto_pair WHERE expires<%s',(now,))
            if len(db.fetch_all('SELECT ticket FROM sal_crypto_pair WHERE account_id=%s AND approved=0 AND expires>%s',(aid,now)))>=10: raise HTTPException(429,'Zu viele Geräteanfragen.')
            ticket=secrets.token_hex(32)
            db.execute('INSERT INTO sal_crypto_pair(account_id,target,public_key,ticket,expires,packet) VALUES (%s,%s,%s,%s,%s,%s)',(aid,payload.device_id,payload.public_key,ticket,now+600,'smart-android'))
        return {'ticket':ticket,'expires_in':600}
    @router.get('/smart/pending')
    def smart_pending(request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id'])
            return {'requests':db.fetch_all("SELECT ticket,target,expires FROM sal_crypto_pair WHERE account_id=%s AND approved=0 AND packet='smart-android' AND expires>%s ORDER BY expires LIMIT 10",(aid,int(time.time())))}
    @router.post('/smart/deny')
    def smart_deny(payload: PairApproval,request: Request):
        with get_db() as db:
            aid=int(require_auth(request,db)['id']); lock_account(db,aid)
            row=pair_row(db,aid,payload.ticket)
            if row['approved'] or row['packet']!='smart-android' or row['approver']!=payload.approver or not hmac.compare_digest(row['proof'] or '',payload.proof): raise HTTPException(403,'Bestätigung ungültig.')
            if not db.fetch_one('SELECT 1 AS ok FROM sal_crypto_exchange WHERE account_id=%s AND device_id=%s',(aid,payload.approver)): raise HTTPException(403,'Gerät widerrufen.')
            db.execute('UPDATE sal_crypto_pair SET approved=-1,proof=NULL,packet=NULL WHERE ticket=%s',(payload.ticket,))
        return {'ok':True}
'''
s=s.replace(anchor,extra+anchor).replace("'approved':bool(row['approved'])","'approved':row['approved']==1,'denied':row['approved']==-1").replace("row['packet'] if row['approved'] else None","row['packet'] if row['approved']==1 else None")
js+='\n'+(Path(__file__).with_name('smart-approval.js').read_text())
import re
html,n=re.subn(r'(sal-crypto-recovery\.js\?v=)[^"\s]+',r'\g<1>smart251',html); assert n==1
compile(s,str(p),'exec')
for f,v in [(p,s),(j,js),(h,html)]:
    shutil.copy2(f,f.with_name(f.name+'.before-smart-'+str(int(time.time())))); f.write_text(v)
print('Smart Device Approval installiert.')
