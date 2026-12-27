from collections import Counter
from datetime import date, timedelta
from html import escape
import json
import re
from urllib.parse import urlsplit, parse_qs

from fastapi import Request, HTTPException
from fastapi.responses import RedirectResponse


def setup_metrics(db):
    db.execute("""CREATE TABLE IF NOT EXISTS account_sources(
        video_id TEXT NOT NULL,day TEXT NOT NULL,origin TEXT NOT NULL,term TEXT NOT NULL,
        hits INTEGER NOT NULL, PRIMARY KEY(video_id,day,origin,term))""")


def record_view(db, video_id, viewer, request, default="Direkt"):
    added = db.execute("INSERT OR IGNORE INTO video_views(video_id,viewer,day) VALUES (?,?,date('now'))",
                       (video_id,viewer))
    if added.rowcount != 1:
        return
    origin,term = default,""
    try:
        ref = urlsplit(request.headers.get("referer",""))
        if ref.hostname and ref.hostname == request.url.hostname:
            match = re.search(r"/watch/([a-f0-9]{32})$",ref.path)
            origin = "Video "+match[1] if match else "Intern"
            if ref.path.rstrip("/").endswith("/search"):
                origin = "Suche"
                term = " ".join(parse_qs(ref.query).get("q",[""])[0].split())[:80].lower()
                if "@" in term or re.search(r"\d{7}",term):
                    term = ""
        elif ref.hostname:
            origin = ref.hostname[:150]
    except ValueError:
        pass
    db.execute("""INSERT INTO account_sources(video_id,day,origin,term,hits)
        VALUES(?,date('now'),?,?,1) ON CONFLICT(video_id,day,origin,term)
        DO UPDATE SET hits=account_sources.hits+1""",(video_id,origin.replace("\x00",""),term.replace("\x00","")))


def install(app,database,current,page,prefix):
    @app.get("/account/dashboard")
    def dashboard(request:Request, channel:int=0, start:date|None=None, end:date|None=None, q:str=""):
        user=current(request)
        if not user:
            return RedirectResponse(prefix+"/login",303)
        end=end or date.today()
        start=start or end-timedelta(days=29)
        if start>end:
            raise HTTPException(422,"Ungültiger Zeitraum")
        uid=user["id"]
        with database() as db:
            channels=db.execute("SELECT id,title FROM channels WHERE user_id=? ORDER BY title",(uid,)).fetchall()
            if channel and not any(c["id"]==channel for c in channels):
                raise HTTPException(403)
            args=(start.isoformat(),end.isoformat(),uid,channel,channel)
            videos=db.execute("""SELECT v.id,v.title,v.tags,c.title AS channel,count(w.day) AS views
                FROM channels c JOIN videos v ON v.channel_id=c.id LEFT JOIN video_views w
                ON w.video_id=v.id AND w.day BETWEEN ? AND ?
                WHERE c.user_id=? AND (?=0 OR c.id=?) GROUP BY v.id,v.title,v.tags,c.title ORDER BY views DESC""",args).fetchall()
            videos=[v for v in videos if q.casefold().strip() in (v["title"]+" "+(v["tags"] or "")).casefold()]
            ids={v["id"] for v in videos}
            sources,terms,tags=Counter(),Counter(),Counter()
            for v in videos:
                try:
                    words=json.loads(v["tags"] or "[]")
                except ValueError:
                    words=v["tags"].split(",")
                if isinstance(words,list):
                    for tag in set(str(x).strip() for x in words if x):
                        tags[tag]+=v["views"]
            for row in db.execute("""SELECT s.* FROM account_sources s JOIN videos v ON v.id=s.video_id
                JOIN channels c ON c.id=v.channel_id WHERE s.day BETWEEN ? AND ? AND c.user_id=?
                AND (?=0 OR c.id=?)""",args).fetchall():
                if row["video_id"] in ids:
                    sources[row["origin"]]+=row["hits"]
                    if row["term"]:
                        terms[row["term"]]+=row["hits"]
            tracks=db.execute("""SELECT DISTINCT x.title,x.id,x.song_title,c.title AS channel FROM videos x
                JOIN channels c ON c.id=x.channel_id JOIN videos own
                ON lower(trim(own.song_title))=lower(trim(x.song_title)) AND lower(trim(own.song_artist))=lower(trim(x.song_artist))
                JOIN channels mine ON mine.id=own.channel_id JOIN music_artist_channels a ON a.channel_id=mine.id
                WHERE c.user_id<>? AND mine.user_id=? AND (?=0 OR mine.id=?) AND x.visibility='public'
                AND c.channel_visibility='public' AND trim(x.song_artist)<>'' AND trim(x.song_title)<>''""",
                (uid,uid,channel,channel)).fetchall()
        def link(row):
            return f'<a href="{prefix}/watch/{escape(row["id"],quote=True)}">{escape(row["title"])}</a>'
        def ranking(title,values):
            items=""
            for key,n in values.most_common(30):
                label=escape(key)
                if re.fullmatch("Video [a-f0-9]{32}",key):
                    label=f'<a href="{prefix}/watch/{key[6:]}">{label}</a>'
                items+=f'<li>{label} · <b>{n}</b></li>'
            return f'<article class="card"><h3>{title}</h3><ol>{items or "<li>Noch keine Daten</li>"}</ol></article>'
        options="".join(f'<option value="{c["id"]}" {"selected" if channel==c["id"] else ""}>{escape(c["title"])}</option>' for c in channels)
        rows="".join(f'<tr><td>{link(v)}</td><td>{escape(v["channel"])}</td><td>{v["views"]}</td></tr>' for v in videos)
        matches="".join(f'<li>{escape(t["song_title"])} → {link(t)} · {escape(t["channel"])}</li>' for t in tracks)
        body=f"""<section class="card"><h1>Account-Dashboard</h1>
          <form style="display:flex;flex-wrap:wrap;gap:12px;align-items:end">
          <label>Kanal<select name="channel"><option value="0">Alle eigenen Kanäle</option>{options}</select></label>
          <label>Von<input type="date" name="start" value="{start}"></label><label>Bis<input type="date" name="end" value="{end}"></label>
          <label>Video oder Tag<input name="q" value="{escape(q)}"></label><button>Filtern</button></form>
          <h2>{sum(v['views'] for v in videos)} Aufrufe · {len(videos)} Videos</h2>
          <p>Ein Aufruf pro Zuschauer, Video und Tag. Quellen und Suchbegriffe ab Einführung, soweit vom Browser übermittelt.</p>
          <div style="overflow:auto"><table style="width:100%;text-align:left"><thead><tr><th>Video</th><th>Kanal</th><th>Aufrufe</th></tr></thead><tbody>{rows}</tbody></table></div></section>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(270px,100%),1fr));gap:16px;overflow-wrap:anywhere">
          {ranking('Tags · Aufrufe',tags)}{ranking('Suchbegriffe',terms)}{ranking('Herkunft',sources)}</div>
          <section class="card"><h2>Musik in anderen Kanälen · gesamter Katalog</h2>
          <p>Hinweise anhand gleicher Künstler- und Songtitel in Videos verknüpfter Artist-Kanäle. Kein Audioabgleich.</p>
          <ul>{matches or '<li>Keine Übereinstimmungen</li>'}</ul></section>"""
        return page("Account-Dashboard",body,user["username"])
