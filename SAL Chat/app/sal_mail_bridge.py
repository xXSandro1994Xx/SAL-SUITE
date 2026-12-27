"""Opt-in, same-origin proxy for explicitly granted SAL Mail access tokens."""
import os, json, urllib.request, urllib.error, urllib.parse
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import Response
from .db import get_db

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def build_sal_mail_bridge(require_auth):
    router = APIRouter(prefix='/api/sal-mail')
    @router.api_route('/{operation}', methods=['GET','POST'])
    async def proxy(operation: str, request: Request):
        if os.getenv('SAL_MAIL_BRIDGE') != '1': raise HTTPException(503,'SAL Mail Anbindung deaktiviert')
        with get_db() as db:
            require_auth(request, db)
        if not request.headers.get('x-sal-profile-context'): raise HTTPException(403,'Profilkontext erforderlich')
        allowed = {'mailboxes','folders','messages','message','unread','attachment','conversations'} if request.method=='GET' else {'send','manage','draft'}
        if operation not in allowed: raise HTTPException(404)
        token=request.headers.get('x-sal-mail-token','')
        if not token or len(token)>190 or not token.isascii() or any(c.isspace() for c in token): raise HTTPException(401,'Mail-Token erforderlich')
        base=os.getenv('SAL_MAIL_BACKEND_URL','https://example.local').rstrip('/')
        parsed=urllib.parse.urlsplit(base)
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/'): raise HTTPException(503,'Ungültige Backend-URL')
        params={k:v for k,v in request.query_params.items() if k in {'address','folder','uid','uidvalidity','attachment','page','query','filter_by'}}
        url=base+'/agency/sal-mail/api/v1/client/'+operation+'?'+urllib.parse.urlencode(params)
        headers={'Authorization':'Bearer '+token,'Accept':'application/json'}
        body=None
        if request.method=='POST':
            chunks=[]; size=0
            async for chunk in request.stream():
                size+=len(chunk)
                if size>11*1024*1024: raise HTTPException(413)
                chunks.append(chunk)
            body=b''.join(chunks)
            headers['Content-Type']=request.headers.get('content-type','application/x-www-form-urlencoded')
        def fetch():
            try:
                with urllib.request.build_opener(NoRedirect()).open(urllib.request.Request(url,data=body,headers=headers,method=request.method),timeout=30) as r:
                    data=r.read(21*1024*1024+1)
                    if len(data)>21*1024*1024: raise HTTPException(413)
                    h={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}
                    if operation=='attachment': h['Content-Disposition']='attachment'; media='application/octet-stream'
                    else: media='application/json'
                    return Response(data,media_type=media,headers=h)
            except urllib.error.HTTPError as e:
                raise HTTPException(e.code if 400<=e.code<500 else 502,'SAL Mail Anfrage fehlgeschlagen') from None
            except (OSError,ValueError): raise HTTPException(502,'SAL Mail nicht erreichbar') from None
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(fetch)
    return router
