from pathlib import Path
import ast
p=Path("app/main.py")
s=p.read_text()
if 'video_b64 = str(payload.get("video_b64")' in s: raise SystemExit("Patch bereits vorhanden")
a=s.index('def api_create_status('); b=s.index('@app.post("/api/statuses/{status_id}/view")',a)
t=s[a:b]
t=t.replace('    if kind not in ("text", "image"):', '''    video_b64 = str(payload.get("video_b64") or "").strip()
    if kind not in ("text", "image", "video"):''')
t=t.replace('    if image_b64:', """    if kind == "video":
        if image_b64 or not video_b64:
            raise HTTPException(400, "Bitte MP4-Video angeben.")
        if len(video_b64) > 21_333_336:
            raise HTTPException(413, "Statusvideo max. 16 MB.")
        try:
            raw = base64.b64decode(video_b64, validate=True)
        except Exception:
            raise HTTPException(400, "Ungültige Videodaten.")
        if len(raw) > 16_000_000:
            raise HTTPException(413, "Statusvideo max. 16 MB.")
        if len(raw) < 12 or raw[4:8] != b"ftyp":
            raise HTTPException(400, "Nur MP4-Container erlaubt.")
        media_mime = "video/mp4"
        media_content = base64.b64encode(raw).decode("ascii")
    elif image_b64:""")
assert 'media_mime = "video/mp4"' in t
s=s[:a]+t+s[b:]
a=s.index('def api_status_media('); b=s.index('# ---------------------------------------------------------------------------',a)
t=s[a:b].replace('def api_status_media(status_id: int):','def api_status_media(status_id: int, request: Request):').replace('        st = db.fetch_one("SELECT media_mime, media_content FROM chat_statuses WHERE id = %s", (status_id,))','''        require_auth(request, db)
        st = db.fetch_one("SELECT media_mime, media_content FROM chat_statuses WHERE id = %s AND expires_at > %s", (status_id, utc_now_iso()))''').replace('public, max-age=300','private, no-store')
assert 'require_auth(request, db)' in t
s=s[:a]+t+s[b:]
ast.parse(s)
j=Path("public/app.js"); js=j.read_text(); old='''${item.media_url ? `<img src="${esc(item.media_url)}" alt="">` : ''}'''; new='''${item.media_url ? (item.kind === "video" ? `<video controls playsinline preload="metadata" style="max-width:100%;max-height:65vh" src="${esc(item.media_url)}"></video>` : `<img src="${esc(item.media_url)}" alt="">`) : ''}'''; assert old in js; js=js.replace(old,new)
for f in (p,j):
    backup=f.with_name(f.name+".before-video23")
    if backup.exists(): raise SystemExit("Backup existiert bereits: "+str(backup))
for f,content in ((p,s),(j,js)):
    f.with_name(f.name+".before-video23").write_bytes(f.read_bytes()); f.write_text(content)
print("Video-Status Patch angewendet")
