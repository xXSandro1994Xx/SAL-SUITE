import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from html import escape
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request as OutboundRequest, build_opener

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import JSON, Column, DateTime, Integer, LargeBinary, String
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import deferred


AYRSHARE_API = "https://api.ayrshare.com/api"
PLATFORMS = {
    "instagram": "instagram", "facebook": "facebook", "tiktok": "tiktok",
    "youtube": "youtube", "linkedin": "linkedin",
    "threads": "threads", "bluesky": "bluesky", "pinterest": "pinterest",
}
LABELS = {
    "instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok",
    "youtube": "YouTube", "linkedin": "LinkedIn", "threads": "Threads",
    "bluesky": "Bluesky", "pinterest": "Pinterest",
}
PROVIDER_CHANNELS = {value: key for key, value in PLATFORMS.items()}
INVITE_SECONDS = 24 * 60 * 60
INVITE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ProviderError(Exception):
    def __init__(self, status=0):
        self.status = status
        super().__init__(f"Ayrshare antwortet mit HTTP {status}." if status else "Ayrshare antwortet nicht eindeutig.")


def api_request(path, body=None, *, profile_key=None, timeout=12):
    key = os.getenv("SAL_AYRSHARE_API_KEY", "").strip()
    if not key:
        raise ProviderError()
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if profile_key is not None:
        # An empty profile key must never turn an artist operation into a primary-account operation.
        if not profile_key:
            raise ProviderError()
        headers["Profile-Key"] = profile_key
    data = json.dumps(body).encode("utf-8") if body is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = OutboundRequest(AYRSHARE_API + path, data=data, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as result:
            raw = result.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ProviderError()
        response = json.loads(raw)
        if not isinstance(response, dict):
            raise ProviderError()
    except HTTPError as exc:
        raise ProviderError(exc.code) from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise ProviderError() from None
    return response


def linked_accounts(response):
    active = response.get("activeSocialAccounts", [])
    names = response.get("displayNames") or []
    if not isinstance(active, list) or not isinstance(names, list):
        raise ProviderError()
    accounts = {PROVIDER_CHANNELS[item]: "" for item in active
                if isinstance(item, str) and item in PROVIDER_CHANNELS}
    for item in names:
        if not isinstance(item, dict):
            continue
        platform = item.get("platform")
        channel = PROVIDER_CHANNELS.get(platform) if isinstance(platform, str) else None
        if channel in accounts:
            label = next((item.get(key) for key in ("channelTitle", "pageName", "username", "displayName")
                          if isinstance(item.get(key), str) and item[key].strip()), "")
            accounts[channel] = label[:150]
    return accounts


def make_post(payload, idempotency_key):
    channel = payload["channel"]
    body = {"post": payload["caption"], "platforms": [PLATFORMS[channel]], "idempotencyKey": idempotency_key}
    media = payload.get("media_url")
    if media:
        body["mediaUrls"] = [media]
    hints = payload.get("social", {})
    title = (hints.get("title") or payload.get("title") or "").strip()
    if channel == "youtube":
        if not (media and title):
            raise ValueError("YouTube benötigt eine Video-URL und einen Titel.")
        if len(title) > 100 or len(body["post"].encode("utf-8")) > 5000:
            raise ValueError("YouTube erlaubt höchstens 100 Zeichen im Titel und 5000 UTF-8-Bytes in der Beschreibung.")
        body["isVideo"] = True
        body["youTubeOptions"] = {"title": title, "visibility": "public"}
        if hints.get("image_url"):
            body["youTubeOptions"]["thumbNail"] = hints["image_url"]
    if channel == "pinterest":
        if not media:
            raise ValueError("Pinterest benötigt eine Bild- oder Video-URL.")
        options = {"title": title[:100], "link": payload.get("link"), "altText": hints.get("image_alt")}
        body["pinterestOptions"] = {key: value for key, value in options.items() if value}
    return body


def signed_value(secret, value):
    return hmac.new(secret, f"sal-ayrshare-invite:{value}".encode(), hashlib.sha256).hexdigest()


def public_base():
    value = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/")
    try:
        parts = urlsplit(value)
        valid = (parts.scheme == "https" and parts.hostname and not parts.username and not parts.password
                 and not parts.query and not parts.fragment and not parts.path
                 and all(not char.isspace() and char != "\\" for char in value)
                 and (parts.port is None or 0 < parts.port <= 65535))
    except ValueError:
        valid = False
    return value if valid else ""


def hosted_link(response):
    value = response.get("url")
    if response.get("status") != "success" or not isinstance(value, str) or len(value) > 4096:
        raise ProviderError()
    try:
        url = urlsplit(value)
        valid = (url.scheme == "https" and url.netloc == "profile.ayrshare.com"
                 and bool(parse_qs(url.query, max_num_fields=20).get("session"))
                 and all(not char.isspace() and char != "\\" for char in value))
    except ValueError:
        valid = False
    if not valid:
        raise ProviderError()
    return value


def invite_page(title, body, status_code=200):
    return HTMLResponse(
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{escape(title)} · SAL Agency</title>'
        '<style>body{margin:0;background:#edf3f8;color:#122644;font:16px system-ui}'
        'main{margin:8vh auto;padding:24px;max-width:620px;background:#fff;border-radius:10px}'
        'button{font:inherit;background:#1d4ed8;color:#fff;border:0;padding:10px 16px;border-radius:6px}</style>'
        f'</head><body><main><h1>{escape(title)}</h1>{body}</main></body></html>',
        status_code=status_code,
        headers={
            **INVITE_HEADERS,
            # Keep the browser Origin on same-origin form posts without putting the token in Referer.
            "Referrer-Policy": "strict-origin",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self' https://profile.ayrshare.com",
        },
    )


def form_button(path, text):
    return f'<form method="post" action="{path}"><button type="submit">{text}</button></form>'


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def install_social(app, base, get_db, admin, portal_page, Artist):
    class ManagedProfile(base):
        __tablename__ = "agency_managed_social_profiles"
        id = Column(Integer, primary_key=True, autoincrement=False)
        provider_title = Column(String(120), nullable=False)
        ref_id = Column(String(160), nullable=True, unique=True)
        encrypted_key = deferred(Column(LargeBinary, nullable=True))
        accounts = Column(JSON, nullable=False, default=dict)
        checked_at = Column(DateTime, nullable=True)
        nonce = Column(String(32), nullable=True)
        invite_expires = Column(Integer, nullable=True)
        invite_claim = Column(String(32), nullable=True)

    class Social:
        @staticmethod
        def secret():
            key = os.getenv("SAL_AYRSHARE_API_KEY", "").strip()
            value = os.getenv("SAL_AYRSHARE_STORAGE_SECRET", "").strip()
            return value.encode() if key and len(value) >= 32 else None

        def require_secret(self):
            value = self.secret()
            if value is None:
                raise HTTPException(503, "Der Social-Media-Anschluss ist nicht eingerichtet.")
            return value

        def cipher(self):
            key = hmac.digest(self.require_secret(), b"sal-ayrshare-profile-encryption", "sha256")
            return Fernet(base64.urlsafe_b64encode(key))

        def profile_key(self, row):
            if row is None or not row.ref_id or not row.encrypted_key:
                raise ProviderError()
            try:
                return self.cipher().decrypt(row.encrypted_key).decode()
            except (InvalidToken, ValueError):
                raise ProviderError() from None

        def artist_controls(self, db, artist_id):
            return '<section><h3>Social-Media-Konten</h3>' + self.controls(db, artist_id) + "</section>"

        def settings_controls(self, db):
            body = '<section><h2>Social-Media-Autorisierung</h2>'
            if self.secret():
                body += '<p>Ayrshare ist eingerichtet. Die Agentur und Künstler verwenden getrennte Konten.</p>'
                body += form_button("/agency/admin/social/test", "Ayrshare-Verbindung testen")
            else:
                body += '<p>Für Ayrshare werden SAL_AYRSHARE_API_KEY und SAL_AYRSHARE_STORAGE_SECRET benötigt.</p>'
            return body + '<h3>Konten von SAL Agency</h3>' + self.controls(db, 0) + '</section>'

        def controls(self, db, profile_id):
            if not self.secret():
                return '<p>Der verwaltete Anschluss ist noch nicht eingerichtet.</p>'
            path = f"/agency/admin/social/{profile_id}"
            row = db.get(ManagedProfile, profile_id)
            if row is None:
                return form_button(f"{path}/create", "Ayrshare-Profil anlegen")
            if not row.ref_id:
                return (
                    '<p>Profil im Anbieter-Dashboard prüfen, wenn der erste Versuch unterbrochen wurde. '
                    f'Profilname <strong>{escape(row.provider_title)}</strong>.</p>'
                    + form_button(f"{path}/create", "Profil erneut anlegen")
                    + f'<form method="post" action="{path}/recover">'
                    '<label>Profilschlüssel dieses Profils<input type="password" name="profile_key" '
                    'autocomplete="off" required maxlength="160"></label>'
                    '<button>Vorhandenes Profil wiederherstellen</button></form>'
                )
            accounts = "".join(
                f'<li>{LABELS[channel]}{" · " + escape(handle) if handle else ""}</li>'
                for channel, handle in (row.accounts or {}).items() if channel in LABELS
            )
            body = f'<ul>{accounts}</ul>' if accounts else '<p>Keine bestätigten Konten.</p>'
            if row.checked_at:
                body += f'<p>Zuletzt geprüft {row.checked_at:%d.%m.%Y, %H:%M} UTC.</p>'
            body += form_button(f"{path}/refresh", "Verbundene Konten aktualisieren")
            if not public_base():
                return body + '<p>Für Einladungen ist SAL_PUBLIC_URL als öffentliche HTTPS-Adresse erforderlich.</p>'
            token = self.token(row)
            if token:
                url = f"{public_base()}/agency/guest/social/{token}"
                link = escape(url, quote=True)
                body += (f'<label>Autorisierungslink<input readonly value="{link}"></label>'
                         f'<p><a href="{link}" target="_blank" rel="noopener noreferrer">Konten verbinden</a></p>'
                         '<p>Der Link ist einmal verwendbar und läuft nach 24 Stunden ab.</p>'
                         + form_button(f"{path}/revoke", "Einladungslink widerrufen"))
            return body + form_button(f"{path}/invite", "Autorisierungslink erstellen")

        def token(self, row):
            if not row.nonce or not row.invite_expires or row.invite_expires <= time.time() or row.invite_claim:
                return None
            value = f"{row.id}.{row.invite_expires}.{row.nonce}"
            return f"{value}.{signed_value(self.require_secret(), value)}"

        def invite_profile(self, db, token):
            secret = self.secret()
            if not secret or not re.fullmatch(r"\d{1,10}\.\d{1,10}\.[0-9a-f]{32}\.[0-9a-f]{64}", token):
                return None
            profile_id, expires, nonce, signature = token.split(".")
            if int(expires) <= time.time() or not hmac.compare_digest(signature, signed_value(secret, token.rsplit(".", 1)[0])):
                return None
            row = db.get(ManagedProfile, int(profile_id))
            return row if row and row.ref_id and hmac.compare_digest(self.token(row) or "", token) else None

        def publish_profiles(self, db):
            if not self.secret():
                return {}
            profiles = {}
            artists = dict(db.query(Artist.id, Artist.name).all())
            artists[0] = "SAL Agency"
            for row in db.query(ManagedProfile).filter(ManagedProfile.ref_id.is_not(None)):
                if row.id in artists and row.accounts:
                    profiles[row.id] = (artists[row.id], set(row.accounts) & PLATFORMS.keys())
            return profiles

        def publish(self, db, profile_id, payload, idempotency_key):
            channel = payload.get("channel")
            if not self.secret() or channel not in PLATFORMS:
                return "rejected", "Kein verwalteter Anschluss für diesen Kanal."
            row = db.get(ManagedProfile, profile_id)
            if (profile_id != 0 and db.get(Artist, profile_id) is None) or not row or channel not in (row.accounts or {}):
                return "rejected", "Dieser Kanal ist nicht mit dem gewählten Profil verbunden."
            try:
                body = make_post(payload, idempotency_key)
            except ValueError as exc:
                return "rejected", str(exc)
            try:
                response = api_request("/post", body, profile_key=self.profile_key(row), timeout=30)
            except ProviderError as exc:
                # Service errors/timeouts can happen after the remote post was accepted.
                return ("rejected" if 400 <= exc.status < 500 and exc.status not in {408, 409} else "unknown"), str(exc)
            posts = response.get("posts")
            if isinstance(posts, list):
                response = next((post for post in posts if isinstance(post, dict)
                                 and post.get("refId") == row.ref_id), {})
            if response.get("refId") not in (None, row.ref_id):
                return "unknown", "Ayrshare hat das gewählte Profil nicht eindeutig bestätigt."
            statuses = response.get("postIds")
            if isinstance(statuses, list) and any(
                isinstance(post, dict) and post.get("status") == "success"
                and post.get("platform") in (PLATFORMS[channel], channel) for post in statuses
            ):
                return "sent", "Von Ayrshare angenommen."
            if response.get("status") == "error":
                return "rejected", "Ayrshare hat den Beitrag abgelehnt."
            return "unknown", "Ayrshare hat die Veröffentlichung nicht eindeutig bestätigt."

    social = Social()

    def profile_label(db, profile_id):
        if profile_id == 0:
            return "SAL Agency"
        artist = db.get(Artist, profile_id)
        if artist is None:
            raise HTTPException(404)
        return artist.name

    def return_to(profile_id, note):
        path = "/agency/admin" if profile_id == 0 else f"/agency/artists?section=profile&artist_id={profile_id}"
        separator = "?" if profile_id == 0 else "&"
        return RedirectResponse(path + separator + urlencode({"notice": note}), status_code=303)

    def existing_profile(db, profile_id):
        social.require_secret()
        profile_label(db, profile_id)
        row = db.get(ManagedProfile, profile_id)
        if not row or not row.ref_id:
            raise HTTPException(404, "Dieses Profil wurde noch nicht eingerichtet.")
        return row

    @app.post("/agency/admin/social/test")
    def test_connection(db=Depends(get_db), user=Depends(admin)):
        social.require_secret()
        try:
            result = api_request("/user")
            if result.get("status") == "error":
                raise ProviderError()
        except ProviderError as exc:
            return return_to(0, str(exc))
        return return_to(0, "Ayrshare-Verbindung erfolgreich geprüft.")

    @app.post("/agency/admin/social/{profile_id}/create")
    def create_profile(profile_id: int, db=Depends(get_db), user=Depends(admin)):
        secret = social.require_secret()
        label = profile_label(db, profile_id)
        row = db.get(ManagedProfile, profile_id)
        if row is None:
            suffix = hashlib.sha256(secret).hexdigest()[:10]
            db.add(ManagedProfile(id=profile_id, provider_title=f"{label[:70]} · SAL-{suffix}-{profile_id}"))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
        row = db.query(ManagedProfile).filter_by(id=profile_id).with_for_update().one()
        if row.ref_id:
            return return_to(profile_id, "Das Profil ist bereits eingerichtet.")
        try:
            result = api_request("/profiles", {"title": row.provider_title})
            ref_id, key = result.get("refId"), result.get("profileKey")
            if (result.get("status") != "success" or not isinstance(ref_id, str) or not ref_id or len(ref_id) > 160
                    or not isinstance(key, str) or not key or len(key) > 160):
                raise ProviderError()
            row.ref_id = ref_id
            row.encrypted_key = social.cipher().encrypt(key.encode())
            db.commit()
        except ProviderError as exc:
            db.rollback()
            return return_to(profile_id, str(exc))
        return return_to(profile_id, "Ayrshare-Profil eingerichtet.")

    @app.post("/agency/admin/social/{profile_id}/recover")
    def recover_profile(profile_id: int, profile_key: str = Form(min_length=1, max_length=160),
                        db=Depends(get_db), user=Depends(admin)):
        social.require_secret()
        profile_label(db, profile_id)
        row = db.query(ManagedProfile).filter_by(id=profile_id).with_for_update().one_or_none()
        if row is None or row.ref_id:
            raise HTTPException(404)
        key = profile_key.strip()
        try:
            result = api_request("/user", profile_key=key)
            ref_id = result.get("refId")
            if result.get("title") != row.provider_title or not isinstance(ref_id, str) or not 0 < len(ref_id) <= 160:
                return return_to(profile_id, "Dieser Profilschlüssel gehört nicht zum erwarteten Ayrshare-Profil.")
            row.accounts = linked_accounts(result)
            row.ref_id = ref_id
            row.encrypted_key = social.cipher().encrypt(key.encode())
            row.checked_at = utc_now()
            db.commit()
        except ProviderError as exc:
            return return_to(profile_id, str(exc))
        except IntegrityError:
            db.rollback()
            return return_to(profile_id, "Dieses Anbieterprofil wurde bereits zugeordnet.")
        return return_to(profile_id, "Das Ayrshare-Profil wurde wiederhergestellt.")

    @app.post("/agency/admin/social/{profile_id}/refresh")
    def refresh_profile(profile_id: int, db=Depends(get_db), user=Depends(admin)):
        row = existing_profile(db, profile_id)
        try:
            result = api_request("/user", profile_key=social.profile_key(row))
            if result.get("refId") != row.ref_id:
                raise ProviderError()
            row.accounts = linked_accounts(result)
            row.checked_at = utc_now()
            db.commit()
        except ProviderError as exc:
            return return_to(profile_id, str(exc))
        return return_to(profile_id, "Verbundene Konten aktualisiert.")

    @app.post("/agency/admin/social/{profile_id}/invite")
    def create_invite(profile_id: int, db=Depends(get_db), user=Depends(admin)):
        row = existing_profile(db, profile_id)
        if not public_base():
            return return_to(profile_id, "SAL_PUBLIC_URL muss auf die öffentliche HTTPS-Adresse zeigen.")
        row.nonce = secrets.token_hex(16)
        row.invite_expires = int(time.time()) + INVITE_SECONDS
        row.invite_claim = None
        db.commit()
        return return_to(profile_id, "Autorisierungslink erstellt.")

    @app.post("/agency/admin/social/{profile_id}/revoke")
    def revoke_invite(profile_id: int, db=Depends(get_db), user=Depends(admin)):
        row = existing_profile(db, profile_id)
        row.nonce = None
        row.invite_expires = None
        row.invite_claim = None
        db.commit()
        return return_to(profile_id, "Autorisierungslink widerrufen.")

    @app.get("/agency/guest/social/{token}")
    def social_invite(token: str, db=Depends(get_db)):
        row = social.invite_profile(db, token)
        if row is None:
            return invite_page("Link nicht verfügbar", "<p>Bitte lass dir einen neuen Link zusenden.</p>", 404)
        label = escape(profile_label(db, row.id))
        return invite_page(
            "Social-Media-Konten verbinden",
            f"<p>Verbinde deine Konten für <strong>{label}</strong>, damit SAL Agency dort Beiträge veröffentlichen kann.</p>"
            "<p>Die Freigabe erfolgt bei Ayrshare und deinen sozialen Netzwerken.</p>"
            + form_button(f"/agency/guest/social/{token}", "Weiter zur Kontoverknüpfung"),
        )

    @app.post("/agency/guest/social/{token}")
    def claim_social_invite(token: str, db=Depends(get_db)):
        row = social.invite_profile(db, token)
        if row is None or (row.id and db.get(Artist, row.id) is None):
            return invite_page("Link nicht verfügbar", "<p>Bitte lass dir einen neuen Link zusenden.</p>", 404)
        profile_id, nonce = row.id, row.nonce
        claim = secrets.token_hex(16)
        updated = db.query(ManagedProfile).filter_by(id=profile_id, nonce=nonce, invite_claim=None).update(
            {ManagedProfile.invite_claim: claim}, synchronize_session=False)
        if not updated:
            db.rollback()
            return invite_page("Link nicht verfügbar", "<p>Bitte lass dir einen neuen Link zusenden.</p>", 404)
        db.commit()
        try:
            url = hosted_link(api_request(
                "/profiles/link-sessions", {"allowedSocial": list(PLATFORMS.values()), "logout": True},
                profile_key=social.profile_key(row),
            ))
        except ProviderError:
            db.query(ManagedProfile).filter_by(id=profile_id, nonce=nonce, invite_claim=claim).update(
                {ManagedProfile.invite_claim: None}, synchronize_session=False)
            db.commit()
            return invite_page("Verbindung derzeit nicht verfügbar", "<p>Versuche es bitte in Kürze erneut.</p>", 502)
        current = db.query(ManagedProfile.id).filter_by(id=profile_id, nonce=nonce, invite_claim=claim).first()
        if not current:
            return invite_page("Link nicht verfügbar", "<p>Bitte lass dir einen neuen Link zusenden.</p>", 404)
        return RedirectResponse(url, status_code=303, headers=INVITE_HEADERS)

    return social
