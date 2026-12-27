"""Local-only SAL Karaoke walkthrough. Uses an isolated temporary database and sample data."""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from modules.karaoke import install_karaoke, initial, setup


def demo(folder):
    def database():
        db = sqlite3.connect(folder / "preview.sqlite")
        db.row_factory = sqlite3.Row
        return db

    with closing(database()) as db, db:
        setup(db)
        db.executescript("""
            CREATE TABLE users(id INTEGER,username TEXT,status TEXT,creator_addon_slug TEXT,karaoke_addon INTEGER DEFAULT 0);
            INSERT INTO users VALUES (1,'Demo','active','',0),(2,'Steffen','active','',0);
            CREATE TABLE channels(id INTEGER,user_id INTEGER,title TEXT,name TEXT,channel_visibility TEXT);
            INSERT INTO channels VALUES (7,1,'Flax','flax','public'),(8,1,'SAL Karaoke','sal-karaoke','public');
            CREATE TABLE videos(id TEXT,channel_id INTEGER,title TEXT,youtube_id TEXT,visibility TEXT,is_movie INTEGER,is_short INTEGER,filename TEXT);
        """)
        for i,title in enumerate(["Mira West – Abend am See","Tom Blau – Im Takt","Nordlicht – Lichter der Stadt","Flax Band – Sommer im Flax","Lou – Zurück ans Meer"]):
            db.execute("INSERT INTO videos VALUES (?,8,?,'','public',0,0,'')",(str(i),title))
        for cid in (7,8):
            cfg = initial()
            cfg.update(grant="free",library=8 if cid==7 else 0,djs={"2":"Steffen"})
            db.execute("INSERT INTO karaoke_channels(channel_id,owner_id,state) VALUES (?,1,?)",(cid,json.dumps(cfg)))

    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    def local_user(request):
        return dict(id=1, username="Demo", is_admin=True)
    install_karaoke(app, database, local_user, local_user, "", folder / "videos")

    @app.middleware("http")
    async def preview(request: Request, call_next):
        if request.method == "POST" and request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return Response(status_code=403)
        response = await call_next(request)
        if response.headers.get("content-type","").startswith("text/html"):
            html = (b"".join([part async for part in response.body_iterator])).decode()
            return HTMLResponse(html.replace("<body>", """<body><p>Lokale Vorschau · Beispieldaten · Stummes Testvideo ·
                <a href="/karaoke/admin">Verwaltung</a> · <a href="/karaoke">Meine Abende</a> ·
                <a href="/karaoke/host/7">Flax</a></p>"""), headers={"Cache-Control":"no-store"})
        return response

    @app.get("/media/{video}")
    def video_clip(video: str):
        return FileResponse(folder / "demo.webm", media_type="video/webm")

    @app.get("/")
    @app.get("/admin")
    @app.get("/memberships")
    def home():
        return RedirectResponse("/karaoke/admin")
    return app


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge",headless=True)
            page = browser.new_page()
            raw = page.evaluate("""async()=>{
              const c=document.createElement('canvas');c.width=960;c.height=540;
              const ctx=c.getContext('2d'),rec=new MediaRecorder(c.captureStream(12),{mimeType:'video/webm'})
              const done=new Promise(resolve=>rec.ondataavailable=async e=>resolve([...new Uint8Array(await e.data.arrayBuffer())]))
              rec.start()
              for(let i=0;i<80;i++){
                ctx.fillStyle='#10142c';ctx.fillRect(0,0,960,540);ctx.textAlign='center'
                ctx.fillStyle='#74ead3';ctx.font='bold 34px sans-serif';ctx.fillText('SAL KARAOKE',480,180)
                ctx.fillStyle='white';ctx.font='bold 52px sans-serif';ctx.fillText('Testlauf im Flax',480,285)
                ctx.fillStyle='#74ead3';ctx.fillRect(180,370,600*i/79,7)
                await new Promise(r=>setTimeout(r,100))
              }
              rec.stop();return done
            }""")
            (folder/"demo.webm").write_bytes(bytes(raw))
            browser.close()
        uvicorn.run(demo(folder),host="127.0.0.1",port=18766,access_log=False)

