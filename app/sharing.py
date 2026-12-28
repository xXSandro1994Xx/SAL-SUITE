"""Read-only sharing by account or by an explicitly enabled public Demo link with live feedback chat."""
import re
import secrets
import uuid
from datetime import datetime
from html import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from . import accounts, db

router = APIRouter()
PUBLIC_PATH = re.compile(r"/share/[A-Za-z0-9_-]{43}(?:/(?:audio|cover|comments))?")
PUBLIC_POST_PATH = re.compile(r"/share/[A-Za-z0-9_-]{43}/comments")


def init() -> None:
    with db.transaction() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS share_comments (
                id            TEXT PRIMARY KEY,
                song_id       TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
                author_name   TEXT NOT NULL,
                author_role   TEXT NOT NULL DEFAULT 'guest',
                timestamp_sec REAL,
                message       TEXT NOT NULL,
                created_at    TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_share_comments_song
                ON share_comments(song_id, created_at);
            """
        )


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class CommentIn(BaseModel):
    author_name: str = Field("", max_length=48)
    message: str = Field(..., min_length=1, max_length=1200)
    timestamp_sec: float | None = Field(None, ge=0, le=36000)


def _list_comments(song_id: str) -> list[dict]:
    return db.query(
        "SELECT id, author_name, author_role, timestamp_sec, message, created_at "
        "FROM share_comments WHERE song_id=? ORDER BY created_at ASC, id ASC LIMIT 300",
        (song_id,),
    )


def _insert_comment(song_id: str, author_name: str, author_role: str, message: str, timestamp_sec: float | None) -> dict:
    clean_name = " ".join(author_name.split())[:48] or ("Artist" if author_role == "owner" else "Gast")
    clean_msg = message.strip()[:1200]
    if not clean_msg:
        raise HTTPException(422, "Bitte eine Nachricht eingeben.")
    cid = uuid.uuid4().hex[:14]
    ts = _now()
    t_sec = round(float(timestamp_sec), 1) if timestamp_sec is not None else None
    db.execute(
        "INSERT INTO share_comments(id, song_id, author_name, author_role, timestamp_sec, message, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (cid, song_id, clean_name, author_role, t_sec, clean_msg, ts),
    )
    return {
        "id": cid,
        "author_name": clean_name,
        "author_role": author_role,
        "timestamp_sec": t_sec,
        "message": clean_msg,
        "created_at": ts,
    }


def owned_song(sid: str, request: Request) -> str:
    owner = request.state.user["account_id"]
    if not db.one("SELECT id FROM songs WHERE id=? AND owner=? AND status='done' AND file IS NOT NULL", (sid, owner)):
        raise HTTPException(404, "Song nicht gefunden.")
    return owner


@router.get("/api/songs/{sid}/sharing")
def sharing_status(sid: str, request: Request):
    owned_song(sid, request)
    recipients = db.query("SELECT recipient FROM song_shares WHERE song_id=? ORDER BY recipient", (sid,))
    row = db.one("SELECT token FROM public_shares WHERE song_id=?", (sid,))
    return {
        "recipients": [entry["recipient"] for entry in recipients],
        "public_path": f"/share/{row['token']}" if row else None,
    }


class Recipient(BaseModel):
    username: str = Field(max_length=32)


@router.post("/api/songs/{sid}/sharing")
def add_recipient(sid: str, data: Recipient, request: Request):
    owner = owned_song(sid, request)
    recipient = data.username.strip().lower()
    with db.transaction() as con:
        if not con.execute("SELECT 1 FROM users WHERE username=? AND account_id<>?", (recipient, owner)).fetchone():
            raise HTTPException(404, "Empfänger nicht gefunden.")
        con.execute(
            "INSERT INTO song_shares SELECT id, ? FROM songs WHERE id=? AND owner=? ON CONFLICT DO NOTHING",
            (recipient, sid, owner),
        )
    return sharing_status(sid, request)


@router.delete("/api/songs/{sid}/sharing/{username}")
def remove_recipient(sid: str, username: str, request: Request):
    owner = owned_song(sid, request)
    db.execute(
        "DELETE FROM song_shares WHERE song_id IN (SELECT id FROM songs WHERE id=? AND owner=?) AND recipient=?",
        (sid, owner, username),
    )
    return sharing_status(sid, request)


@router.post("/api/songs/{sid}/public-link")
def enable_link(sid: str, request: Request):
    owner = owned_song(sid, request)
    db.execute(
        "INSERT INTO public_shares SELECT id, ? FROM songs WHERE id=? AND owner=? ON CONFLICT(song_id) DO NOTHING",
        (secrets.token_urlsafe(32), sid, owner),
    )
    return sharing_status(sid, request)


@router.delete("/api/songs/{sid}/public-link")
def disable_link(sid: str, request: Request):
    owner = owned_song(sid, request)
    db.execute("DELETE FROM public_shares WHERE song_id IN (SELECT id FROM songs WHERE id=? AND owner=?)", (sid, owner))
    return sharing_status(sid, request)


@router.get("/api/songs/{sid}/comments")
def owner_list_comments(sid: str, request: Request):
    owned_song(sid, request)
    return _list_comments(sid)


@router.post("/api/songs/{sid}/comments", status_code=201)
def owner_add_comment(sid: str, data: CommentIn, request: Request):
    owned_song(sid, request)
    user = request.state.user
    display = data.author_name.strip() or user.get("display_name") or user.get("username") or "Artist"
    return _insert_comment(sid, display, "owner", data.message, data.timestamp_sec)


@router.delete("/api/songs/{sid}/comments/{cid}")
def owner_delete_comment(sid: str, cid: str, request: Request):
    owned_song(sid, request)
    db.execute("DELETE FROM share_comments WHERE id=? AND song_id=?", (cid, sid))
    return {"deleted": True}


def shared_rows(account_id: str, song_id: str | None = None):
    sql = (
        "SELECT songs.id, songs.title, songs.caption, songs.file, sender.username AS sender, "
        "EXISTS(SELECT 1 FROM song_covers WHERE song_id=songs.id) AS has_cover "
        "FROM song_shares JOIN songs ON songs.id=song_shares.song_id "
        "JOIN users AS receiver ON receiver.username=song_shares.recipient "
        "JOIN users AS sender ON sender.account_id=songs.owner "
        "WHERE receiver.account_id=? AND songs.status='done' AND songs.file IS NOT NULL"
    )
    if song_id is not None:
        return db.query(sql + " AND songs.id=?", (account_id, song_id))
    return db.query(sql + " ORDER BY songs.created_at DESC", (account_id,))


@router.get("/api/shared")
def shared_songs(request: Request):
    return [{
        "id": row["id"], "title": row["title"] or row["caption"][:80], "sender": row["sender"],
        "audio_url": f"/api/shared/{row['id']}/audio",
        "cover_url": f"/api/shared/{row['id']}/cover" if row["has_cover"] else None,
    } for row in shared_rows(request.state.user["account_id"])]


def audio_response(row: dict, allow_download: bool = True):
    path = db.songs_dir() / row["file"]
    if not path.is_file():
        raise HTTPException(404, "Audiodatei nicht gefunden.")
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if not allow_download:
        headers["Content-Disposition"] = "inline"
    return FileResponse(path, headers=headers)


def cover_response(row: dict):
    image = db.one("SELECT png FROM song_covers WHERE song_id=?", (row["id"],))
    if not image:
        raise HTTPException(404, "Cover nicht gefunden.")
    return Response(image["png"], media_type="image/png", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/api/shared/{sid}/audio")
@router.get("/api/shared/{sid}/cover")
def private_media(sid: str, request: Request):
    rows = shared_rows(request.state.user["account_id"], sid)
    if not rows:
        raise HTTPException(404)
    if request.url.path.endswith("/cover"):
        return cover_response(rows[0])
    return audio_response(rows[0])


def public_song(token: str):
    row = db.one(
        "SELECT songs.id, title, caption, file, "
        "EXISTS(SELECT 1 FROM song_covers WHERE song_id=songs.id) AS has_cover "
        "FROM public_shares JOIN songs ON songs.id=public_shares.song_id "
        "WHERE token=? AND status='done' AND file IS NOT NULL",
        (token,),
    )
    if not row:
        raise HTTPException(404, "Dieser Freigabelink ist ungültig oder wurde deaktiviert.")
    return row


def public_footer() -> str:
    links = accounts.footer_links()
    entries = []
    if links["fork_url"]:
        entries.append(f'<a href="{escape(links["fork_url"], quote=True)}" target="_blank" rel="noopener">GitHub Fork</a>')
    entries.append(f'<a href="{escape(links["source_url"], quote=True)}" target="_blank" rel="noopener">Quelle: Alpha Tester</a>')
    if links["coffee_url"]:
        entries.append(f'<a href="{escape(links["coffee_url"], quote=True)}" target="_blank" rel="noopener">☕ Einen Kaffee spendieren</a>')
    return '<footer class="site-footer">' + "\n".join(entries) + "</footer>"


@router.get("/share/{token}")
def public_page(token: str):
    song = public_song(token)
    title = escape(song["title"] or song["caption"][:80])
    base = f"/share/{escape(token, quote=True)}"
    picture = f'<img class="cover-preview" src="{base}/cover" alt="Songcover">' if song["has_cover"] else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Demo Feedback · SAL MUSIC AI</title><link rel="icon" href="/static/sal-icon.png"><link rel="stylesheet" href="/static/style.css">
<main class="public-shell"><div class="public-brand"><span class="sal-mark" aria-hidden="true">S</span> SAL MUSIC AI <span class="demo-badge">DEMO-FREIGABE</span></div>
<section class="card public-song"><h1>{title}</h1>{picture}
<audio id="demoAudio" controls controlsList="nodownload noplaybackrate" oncontextmenu="return false" preload="metadata" src="{base}/audio"></audio>
<p class="small">🔒 Demo-Vorschau · Nur zum Anhören &amp; Feedback geben (Download deaktiviert)</p>
</section>
<section class="card demo-chat-card" aria-labelledby="chatHeading">
  <h2 id="chatHeading">💬 Demo-Feedback &amp; Chat</h2>
  <p class="small">Hinterlasse direkt Feedback zum Song — optional mit Zeitstempel zur aktuellen Stelle im Player.</p>
  <div id="chatList" class="demo-chat-list" aria-live="polite"><p class="small">Lade Feedback …</p></div>
  <form id="chatForm" class="demo-chat-form">
    <div class="demo-chat-row">
      <input id="chatName" name="author_name" maxlength="48" placeholder="Dein Name (z. B. Alex)" required>
      <label class="demo-ts-check"><input type="checkbox" id="chatUseTs" checked> Stelle anhängen (<span id="chatCurTs">0:00</span>)</label>
    </div>
    <textarea id="chatMsg" name="message" rows="2" maxlength="1200" placeholder="Dein Feedback zum Song, Mix, Text oder Übergang …" required></textarea>
    <div class="demo-chat-actions">
      <span id="chatStatus" class="small" role="status"></span>
      <button type="submit" id="chatSend" class="aktion">Feedback senden</button>
    </div>
  </form>
</section></main>{public_footer()}
<script>
(() => {{
  const base = {base!r};
  const audio = document.getElementById("demoAudio");
  const list = document.getElementById("chatList");
  const form = document.getElementById("chatForm");
  const nameIn = document.getElementById("chatName");
  const msgIn = document.getElementById("chatMsg");
  const useTs = document.getElementById("chatUseTs");
  const curTs = document.getElementById("chatCurTs");
  const statusEl = document.getElementById("chatStatus");
  const sendBtn = document.getElementById("chatSend");

  try {{ nameIn.value = localStorage.getItem("sal_demo_guest_name") || ""; }} catch {{}}
  const fmtT = (s) => `${{Math.floor(s / 60)}}:${{String(Math.floor(s % 60)).padStart(2, "0")}}`;
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }}[c]));

  audio.addEventListener("timeupdate", () => {{ curTs.textContent = fmtT(audio.currentTime || 0); }});

  function render(items) {{
    if (!items.length) {{
      list.innerHTML = '<p class="small">Noch kein Feedback — schreib den ersten Kommentar!</p>';
      return;
    }}
    list.innerHTML = items.map((c) => {{
      const tsBtn = c.timestamp_sec !== null && c.timestamp_sec !== undefined
        ? `<button type="button" class="demo-ts-pill" data-seek="${{c.timestamp_sec}}">⏱ ${{fmtT(c.timestamp_sec)}}</button>` : "";
      const role = c.author_role === "owner" ? '<span class="demo-role owner">Artist</span>' : '<span class="demo-role">Gast</span>';
      const when = (c.created_at || "").replace("T", " ").slice(0, 16);
      return `<article class="demo-chat-msg ${{c.author_role === "owner" ? "is-owner" : ""}}">
        <div class="demo-msg-head"><strong>${{esc(c.author_name)}}</strong>${{role}}${{tsBtn}}<span class="demo-msg-time">${{esc(when)}}</span></div>
        <p>${{esc(c.message)}}</p>
      </article>`;
    }}).join("");
  }}

  list.addEventListener("click", (ev) => {{
    const btn = ev.target.closest("[data-seek]");
    if (!btn) return;
    audio.currentTime = Number(btn.dataset.seek) || 0;
    audio.play().catch(() => {{}});
  }});

  async function loadComments() {{
    try {{
      const r = await fetch(`${{base}}/comments`);
      if (r.ok) render(await r.json());
    }} catch {{}}
  }}

  form.addEventListener("submit", async (ev) => {{
    ev.preventDefault();
    const author_name = nameIn.value.trim();
    const message = msgIn.value.trim();
    if (!author_name || !message) return;
    try {{ localStorage.setItem("sal_demo_guest_name", author_name); }} catch {{}}
    sendBtn.disabled = true;
    statusEl.textContent = "Sende …";
    try {{
      const body = {{ author_name, message, timestamp_sec: useTs.checked ? Number((audio.currentTime || 0).toFixed(1)) : null }};
      const r = await fetch(`${{base}}/comments`, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json", "X-Music-Request": "1" }},
        body: JSON.stringify(body),
      }});
      if (!r.ok) throw new Error("Konnte nicht gesendet werden");
      msgIn.value = "";
      statusEl.textContent = "Gesendet!";
      await loadComments();
      list.scrollTop = list.scrollHeight;
      setTimeout(() => {{ statusEl.textContent = ""; }}, 2000);
    }} catch (err) {{
      statusEl.textContent = err.message;
    }} finally {{
      sendBtn.disabled = false;
    }}
  }});

  loadComments();
  setInterval(loadComments, 6000);
}})();
</script></html>""", headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
    })


@router.get("/share/{token}/comments")
def public_list_comments(token: str):
    song = public_song(token)
    return _list_comments(song["id"])


@router.post("/share/{token}/comments", status_code=201)
def public_add_comment(token: str, data: CommentIn):
    song = public_song(token)
    return _insert_comment(song["id"], data.author_name, "guest", data.message, data.timestamp_sec)


@router.get("/share/{token}/audio")
def public_audio(token: str):
    return audio_response(public_song(token), allow_download=False)


@router.get("/share/{token}/cover")
def public_cover(token: str):
    return cover_response(public_song(token))
