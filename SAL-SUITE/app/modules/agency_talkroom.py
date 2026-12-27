import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta
from html import escape
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import Boolean, Column, DateTime, Integer, String


ROOM_LIFETIME = timedelta(hours=6)
FRAME_STYLE = """
body{font-family:system-ui,sans-serif!important;background:#eff4f9!important}
button,select,input{font-family:inherit!important;border-radius:6px!important}
button:focus-visible,select:focus-visible{outline:2px solid #2563eb!important;outline-offset:2px}
"""
TALK_STYLE = """
<style>
.talk-rooms{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));gap:12px;padding:0;list-style:none}
.talk-room-card{display:block;background:#f8fafc;border:1px solid #cbd5e1;border-radius:7px;padding:14px;color:#17385a;text-decoration:none}
.talk-room-card:hover{border-color:#2563eb}
.talk-session,.talk-invitation{margin:14px 0;border:1px solid #cbd5e1;border-radius:8px;padding:12px}
.talk-links{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:12px;margin:14px 0}
.talk-links .talk-invitation{margin:0;min-width:0}
.talk-invitation h3{margin:0}
.talk-controls{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}
.talk-session [hidden]{display:none}
.talk-session iframe{width:100%;height:clamp(360px,56vh,610px);border:0;border-radius:6px;background:#0f172a}
.talk-session [role=status]{color:#475569}
.talk-invitation input,.talk-session input{width:100%;box-sizing:border-box}
.talk-entry{display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap}
.talk-entry label{flex:1 1 230px}
</style>
"""
TALK_SCRIPT = """
<script>
(() => {
  const session = document.querySelector(".talk-session");
  if (!session) return;
  const start = session.querySelector("[data-start]");
  const tools = session.querySelector(".talk-controls");
  const stage = session.querySelector(".talk-stage");
  const status = session.querySelector("[role=status]");
  const name = session.querySelector("[data-display-name]");
  const mediaButtons = tools.querySelectorAll("[data-command]:not([data-command=close])");
  let frame;
  let origin;

  start.addEventListener("click", () => {
    if (frame) return;
    if (name && !name.reportValidity()) return;
    const url = new URL(session.dataset.sessionUrl);
    if (name) {
      const privateOptions = new URLSearchParams(url.hash.slice(1));
      privateOptions.set("label", name.value.trim() || "Gast");
      url.hash = privateOptions.toString();
    }
    origin = url.origin;
    frame = document.createElement("iframe");
    frame.title = "Talk Room Audio und Video";
    frame.allow = "camera; microphone; autoplay; fullscreen";
    frame.referrerPolicy = "no-referrer";
    frame.src = url.href;
    const openedFrame = frame;
    openedFrame.addEventListener("load", () => {
      if (frame !== openedFrame) return;
      status.textContent = "Verbindungsfenster geöffnet";
      mediaButtons.forEach(button => { button.disabled = false; });
    });
    stage.append(frame);
    mediaButtons.forEach(button => { button.disabled = true; });
    tools.hidden = false;
    start.hidden = true;
    if (name) name.disabled = true;
    status.textContent = "Verbindungsfenster wird geladen";
  });

  const commands = {mic:{mic:"toggle"}, camera:{camera:"toggle"}, speaker:{mute:"toggle"}};
  tools.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-command]");
    if (!button || !frame) return;
    const key = button.dataset.command;
    if (key === "close") {
      frame.remove();
      frame = null;
      tools.hidden = true;
      start.hidden = false;
      if (name) name.disabled = false;
      status.textContent = "Raum verlassen";
    } else if (commands[key]) {
      frame.contentWindow.postMessage(commands[key], origin);
    }
  });

  document.querySelectorAll("[data-copy-link]").forEach(copy => {
    copy.addEventListener("click", async () => {
      const link = document.getElementById(copy.dataset.copyLink);
      const result = copy.parentElement.querySelector("[role=status]");
      link.select();
      try {
        await navigator.clipboard.writeText(link.value);
        result.textContent = "Link kopiert.";
      } catch {
        result.textContent = "Link ist markiert und kann manuell kopiert werden.";
      }
    });
  });
})();
</script>
"""


def configured_https_url(endpoint, setting, *, origin_only=False):
    try:
        url = urlsplit(endpoint)
        valid = (url.scheme == "https" and url.hostname and
                 re.fullmatch(r"[\w.:\[\]-]+", url.netloc, flags=re.ASCII) and
                 not url.query and not url.fragment and
                 not any(char.isspace() or char == "\\" for char in endpoint) and
                 (not origin_only or url.path in {"", "/"}) and
                 (url.port is None or 0 < url.port <= 65535))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(503, f"{setting} benötigt eine HTTPS-Adresse ohne Zugangsdaten oder Parameter.")
    return url


def provider_endpoint():
    return configured_https_url(os.getenv("SAL_VDO_NINJA_URL", "https://rtc.ninja/").strip(), "SAL_VDO_NINJA_URL")


def provider_url(room_id, room_password, director_password=None):
    url = provider_endpoint()
    style = base64.b64encode(quote(FRAME_STYLE, safe="").encode("ascii")).decode("ascii")
    fragment = {"password": room_password, "base64css": style}
    query = "hideheader&showlabels&lightmode&language=de"
    if director_password:
        fragment.update({"director": room_id, "codirector": director_password})
        query += "&cleandirector&minidirector&showdirector"
    else:
        fragment["room"] = room_id
        query += "&webcam"
    return urlunsplit((url.scheme, url.netloc, url.path or "/", query, urlencode(fragment)))


def obs_source_url(room_id, room_password):
    url = provider_endpoint()
    fragment = urlencode({"room": room_id, "password": room_password})
    return urlunsplit((url.scheme, url.netloc, url.path or "/", "scene=1&cleanoutput&transparent", fragment))


def invite_origin(request):
    alias = os.getenv("SAL_TALK_INVITE_URL", "").strip()
    if alias:
        url = configured_https_url(alias, "SAL_TALK_INVITE_URL", origin_only=True)
        return f"{url.scheme}://{url.netloc}"
    return (os.getenv("SAL_PUBLIC_URL", "").strip() or str(request.base_url)).rstrip("/")


def link_card(field_id, heading, label, description, link):
    return (
        f'<section class="talk-invitation"><h3>{heading}</h3><p>{description}</p>'
        f'<label>{label}<input readonly id="{field_id}" value="{escape(link)}"></label>'
        f'<button type="button" data-copy-link="{field_id}">Link kopieren</button> '
        '<span role="status"></span></section>'
    )


def session_markup(url, *, guest=False):
    name_field = (
        '<label>Anzeigename<input data-display-name maxlength="60" placeholder="Dein Name" required></label>'
        if guest else ""
    )
    start_label = "Raum beitreten" if guest else "Regie öffnen"
    return (
        f'<section class="talk-session" data-session-url="{escape(url)}">'
        f'<div class="talk-entry">{name_field}<button type="button" data-start>{start_label}</button></div>'
        '<p role="status" aria-live="polite"></p>'
        '<div class="talk-controls" hidden>'
        '<button type="button" data-command="mic">Mikrofon umschalten</button>'
        '<button type="button" data-command="camera">Kamera umschalten</button>'
        '<button type="button" data-command="speaker">Ton umschalten</button>'
        '<button type="button" data-command="close">Raum verlassen</button>'
        '</div><div class="talk-stage"></div></section>'
    )


def install_talkroom(app, base, get_db, editor, portal_page):
    class TalkRoom(base):
        __tablename__ = "agency_talk_rooms"
        id = Column(String(32), primary_key=True)
        title = Column(String(100), nullable=False)
        owner_id = Column(Integer, nullable=False, index=True)
        room_password = Column(String(48), nullable=False)
        director_password = Column(String(48), nullable=False)
        expires_at = Column(DateTime, nullable=False)
        closed = Column(Boolean, default=False, nullable=False)

    def invite_token(room):
        return hmac.new(room.director_password.encode(), b"sal-talk-room-invitation", hashlib.sha256).hexdigest()

    def active_room(db, room_id):
        room = db.get(TalkRoom, room_id)
        if not room or room.closed or room.expires_at <= datetime.utcnow():
            raise HTTPException(404, "Dieser Talk Room ist nicht verfügbar.")
        return room

    def owned_room(db, room_id, user):
        room = active_room(db, room_id)
        if user.role != "admin" and user.id != room.owner_id:
            raise HTTPException(403)
        return room

    @app.get("/agency/talk-room")
    def talk_rooms(db=Depends(get_db), user=Depends(editor)):
        rooms = db.query(TalkRoom).filter(TalkRoom.closed.is_(False), TalkRoom.expires_at > datetime.utcnow())
        if user.role != "admin":
            rooms = rooms.filter(TalkRoom.owner_id == user.id)
        cards = "".join(
            f'<li><a class="talk-room-card" href="/agency/talk-room/{room.id}">{escape(room.title)}</a></li>'
            for room in rooms.order_by(TalkRoom.expires_at.desc())
        )
        active = f'<ul class="talk-rooms">{cards}</ul>' if cards else '<p>Es sind keine offenen Räume vorhanden.</p>'
        body = (
            f'{TALK_STYLE}<h2>Raum erstellen</h2>'
            '<form method="post" action="/agency/talk-room">'
            '<label>Raumname<input name="title" maxlength="100" required></label>'
            '<button type="submit">Raum erstellen</button></form>'
            f'<h2>Offene Räume</h2>{active}'
        )
        return portal_page(db, user, "talk-room", "Talk Room", body, "")

    @app.post("/agency/talk-room")
    def create_talk_room(title: str = Form(min_length=1, max_length=100), db=Depends(get_db), user=Depends(editor)):
        title = title.strip()
        if not title:
            raise HTTPException(422, "Ein Raumname ist erforderlich.")
        room_id = secrets.token_hex(16)
        db.add(TalkRoom(
            id=room_id,
            title=title,
            owner_id=user.id,
            room_password=secrets.token_hex(24),
            director_password=secrets.token_hex(24),
            expires_at=datetime.utcnow() + ROOM_LIFETIME,
        ))
        db.commit()
        return RedirectResponse(f"/agency/talk-room/{room_id}", status_code=303)

    @app.get("/agency/talk-room/{room_id}")
    def talk_director(request: Request, room_id: str, db=Depends(get_db), user=Depends(editor)):
        room = owned_room(db, room_id, user)
        provider = provider_url(room.id, room.room_password, room.director_password)
        path = request.url_for("talk_guest", room_id=room.id, token=invite_token(room)).path
        guest_link = f"{invite_origin(request)}{path}"
        links = link_card(
            "talk-guest-link", "Gäste einladen", "Einladungslink",
            "Teile den Link mit deinen Gästen. Ein Raum ist bis zu sechs Stunden verfügbar.",
            guest_link,
        ) + link_card(
            "talk-obs-link", "OBS-Browserquelle", "OBS-Link",
            "Füge den Link in OBS als Browserquelle ein. Wähle in der Regie, wer in Szene 1 erscheint.",
            obs_source_url(room.id, room.room_password),
        )
        body = (
            f'{TALK_STYLE}<p><a href="/agency/talk-room">Alle Räume</a></p>'
            f'<h2>{escape(room.title)}</h2>'
            f'<div class="talk-links">{links}</div>'
            f'{session_markup(provider)}'
            f'<form method="post" action="/agency/talk-room/{room.id}/close">'
            '<button type="submit">Einladung schließen</button></form>'
            f'{TALK_SCRIPT}'
        )
        return portal_page(db, user, "talk-room", "Talk Room", body, "")

    @app.post("/agency/talk-room/{room_id}/close")
    def close_talk_room(room_id: str, db=Depends(get_db), user=Depends(editor)):
        room = owned_room(db, room_id, user)
        room.closed = True
        db.commit()
        return RedirectResponse("/agency/talk-room", status_code=303)

    @app.get("/agency/guest/talk/{room_id}/{token}", response_class=HTMLResponse)
    def talk_guest(room_id: str, token: str, db=Depends(get_db)):
        room = active_room(db, room_id)
        if not hmac.compare_digest(token.encode(), invite_token(room).encode()):
            raise HTTPException(404, "Diese Einladung ist nicht verfügbar.")
        url = provider_url(room.id, room.room_password)
        origin = urlsplit(url)
        return HTMLResponse(
            f'<!doctype html><html lang="de"><head><meta charset="utf-8"><title>SAL Agency · Talk Room</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>body{background:#eff4f9;color:#102642;font:16px system-ui;margin:0}'
            'header{background:#111c30;color:#fff;padding:16px 20px;font-weight:700}'
            'main{max-width:900px;margin:22px auto;padding:0 16px}'
            'section{background:#fff}input,button{font:inherit;padding:9px;border-radius:5px;border:1px solid #cbd5e1}'
            'button{background:#1d4ed8;color:#fff;cursor:pointer}</style>'
            f'{TALK_STYLE}</head><body><header>SAL Agency · Talk Room</header>'
            f'<main><h1>{escape(room.title)}</h1><p>Kamera und Mikrofon werden beim Beitritt abgefragt.</p>'
            f'{session_markup(url, guest=True)}</main>{TALK_SCRIPT}</body></html>',
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Robots-Tag": "noindex, nofollow",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    f"base-uri 'none'; frame-src {origin.scheme}://{origin.netloc}; frame-ancestors 'none'"
                ),
            },
        )
