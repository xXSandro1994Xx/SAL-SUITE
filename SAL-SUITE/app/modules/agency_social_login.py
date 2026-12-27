"""Social sign-in for existing SAL Agency accounts."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from html import escape
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import Column, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.exc import IntegrityError

from modules.agency_oauth_providers import PROVIDER_ORDER, SOCIAL_PROVIDERS, exchange_code

ADMIN = "/?tab=admin&sec=social_login"
ACCOUNT = "/?tab=settings#social-login"
AUTH = "/auth/social"
FLOW_COOKIE = "agency_oauth_flow"


def register_social_login(app, base, get_db, current, user_model, setting_model,
                          verify_password, set_session, login_destination, secret):
    class Identity(base):
        __tablename__ = "agency_social_identities"
        user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
        provider = Column(String(16), primary_key=True)
        subject = Column(String(255), nullable=False)
        scope = Column(String(64), nullable=False)
        label = Column(String(320), nullable=False)
        __table_args__ = (UniqueConstraint("provider", "scope", "subject"),)

    class Flow(base):
        __tablename__ = "agency_social_login_flows"
        state = Column(String(64), primary_key=True)
        provider = Column(String(16), nullable=False)
        browser = Column(String(64), nullable=False)
        session = Column(String(64), nullable=False, default="")
        user_id = Column(Integer, nullable=True)
        destination = Column(String(2048), nullable=False, default="")
        callback = Column(String(2048), nullable=False)
        scope = Column(String(64), nullable=False)
        expires = Column(Integer, nullable=False, index=True)

    encryption = Fernet(base64.urlsafe_b64encode(
        hashlib.sha256(("agency-social-login:" + secret).encode()).digest()
    ))

    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def provider_scope(cfg):
        return digest(json.dumps([cfg.get("client_id"), cfg.get("env")]))

    def redirect(path):
        return RedirectResponse(path, status_code=303, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        })

    def notice(path, message):
        target, separator, anchor = path.partition("#")
        query = "&" if "?" in target else "?"
        return redirect(target + query + urlencode({"msg": message}) + separator + anchor)

    def signed_in(request, db, admin=False):
        user = current(request, db)
        if not user:
            raise HTTPException(401)
        if admin and user.role != "admin":
            raise HTTPException(403)
        return user

    def csrf_token(request):
        return hmac.new(secret.encode(), ("agency-social-admin:" + request.cookies.get("ret_user", "")).encode(),
                        hashlib.sha256).hexdigest()

    def config(db, provider):
        row = db.get(setting_model, "agency.social_login." + provider)
        data = json.loads(row.value) if row else {}
        try:
            client_secret = encryption.decrypt(data["secret"].encode()).decode() if data.get("secret") else ""
        except InvalidToken:
            client_secret = ""
        return data, client_secret

    def ready(db, provider):
        data, client_secret = config(db, provider)
        return data.get("enabled") and data.get("client_id") and client_secret

    app.state.agency_shop_login_providers = lambda db: [(key, SOCIAL_PROVIDERS[key]["name"]) for key in PROVIDER_ORDER if ready(db, key)]

    def callback_url(request, provider):
        from modules.sal_sso_portal import is_sso_host, sso_origin, configured_sso_origin
        referer = (request.headers.get("referer") or "").strip().lower()
        sso_base = sso_origin()
        if is_sso_host(request) or (sso_base and referer.startswith(sso_base.lower())):
            origin = sso_base
        elif configured_sso_origin() and str(request.query_params.get("return_to") or "").startswith("/sso"):
            origin = configured_sso_origin()
        else:
            origin = os.environ.get("SAL_PUBLIC_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
        return f"{origin}{AUTH}/{provider}/callback"

    def _safe_next(value: str, fallback: str) -> str:
        raw = (value or "").strip()
        if raw in ("/", "/sso", "/sso/admin") or raw.startswith(("/sso?", "/sso/admin?", "/sso#")):
            return raw
        return fallback

    app.state.sal_social_helpers = {
        "config": config,
        "ready": ready,
        "callback_url": callback_url,
        "csrf_token": csrf_token,
        "identities": lambda db, uid: {item.provider: item for item in db.query(Identity).filter_by(user_id=uid)},
    }

    def render_login(db, return_to):
        links = "".join(
            f'<a class="btn" href="{AUTH}/{provider}/start?{escape(urlencode({"return_to": return_to}), quote=True)}">'
            f'{escape(SOCIAL_PROVIDERS[provider]["label"])}</a>'
            for provider in PROVIDER_ORDER if ready(db, provider)
        )
        return f'<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:16px">{links}</div>' if links else ""

    def render_admin(request, db):
        cards = []
        for provider in PROVIDER_ORDER:
            meta = SOCIAL_PROVIDERS[provider]
            data, client_secret = config(db, provider)
            checked = " checked" if data.get("enabled") else ""
            callback = escape(callback_url(request, provider), quote=True)
            sandbox = ""
            if provider == "paypal":
                selected = " selected" if data.get("env") == "sandbox" else ""
                sandbox = f'<label>Umgebung<select name="env"><option value="live">Live</option><option value="sandbox"{selected}>Sandbox</option></select></label>'
                sandbox += f'<p><a href="{meta["sandbox_console_url"]}" target="_blank" rel="noopener noreferrer">PayPal Sandbox</a></p>'
            secret_hint = "Gespeichert – leer lassen zum Beibehalten" if client_secret else "Noch nicht hinterlegt"
            cards.append(f"""
                <section class="card" id="provider-{provider}"><h3>{escape(meta['name'])}</h3>
                <p>{escape(meta['setup_hint'])}</p>
                <p><a href="{meta['console_url']}" target="_blank" rel="noopener noreferrer">{escape(meta['console_name'])}</a></p>
                <label>Callback-URL <input value="{callback}" readonly onfocus="this.select()"></label>
                <form method="post" action="/admin/social-login/{provider}" style="display:grid;gap:8px">
                    <input type="hidden" name="csrf" value="{csrf_token(request)}">
                    <label><input type="checkbox" name="enabled" value="true"{checked}> Anmeldung aktivieren</label>
                    <label>{escape(meta['id_label'])}<input name="client_id" maxlength="512" value="{escape(data.get('client_id', ''), quote=True)}"></label>
                    <label>{escape(meta['secret_label'])}<input type="password" name="client_secret" maxlength="2048" placeholder="{secret_hint}" autocomplete="new-password"></label>
                    {sandbox}
                    <button type="submit">Speichern</button>
                </form></section>""")
        return ('<div class="card"><h2>SSO &amp; Social Login</h2>'
                '<p>Freigeschaltete Anbieter erscheinen auf der Backend-Anmeldeseite. '
                'Nur bereits verknüpfte Agency-Konten können sich darüber anmelden.</p></div>' + "".join(cards))

    def render_account(db, user):
        identities = {item.provider: item for item in db.query(Identity).filter_by(user_id=user.id)}
        rows = []
        for provider in PROVIDER_ORDER:
            identity = identities.get(provider)
            name = escape(SOCIAL_PROVIDERS[provider]["name"])
            if identity:
                action, button = "unlink", "Verknüpfung trennen"
                detail = f" – {escape(identity.label)}" if identity.label else ""
            elif ready(db, provider):
                action, button, detail = "link", "Verknüpfen", ""
            else:
                continue
            rows.append(f"""
                <form method="post" action="{AUTH}/{provider}/{action}" style="display:grid;gap:8px;max-width:520px;margin:12px 0">
                    <strong>{name}{detail}</strong>
                    <label>Aktuelles Passwort<input type="password" name="password" required autocomplete="current-password"></label>
                    <button type="submit">{button}</button>
                </form>""")
        empty = "<p>Momentan sind keine Anmeldeanbieter verfügbar.</p>" if not rows else ""
        return ('<section class="card" id="social-login"><h2>SSO &amp; Logins</h2>'
                '<p>Verknüpfe einen Anbieter mit deinem bestehenden Agency-Konto. Die Passwort-Anmeldung bleibt verfügbar.</p>'
                + empty + "".join(rows) + "</section>")

    @app.post("/admin/social-login/{provider}")
    def save(provider: str, request: Request, csrf: str = Form(..., max_length=128), enabled: bool = Form(False),
             client_id: str = Form("", max_length=512), client_secret: str = Form("", max_length=2048),
             env: str = Form("live"), next: str = Form(""), db=Depends(get_db)):
        signed_in(request, db, admin=True)
        dest = _safe_next(next, ADMIN)
        if not hmac.compare_digest(csrf_token(request).encode(), csrf.encode()):
            raise HTTPException(403)
        if provider not in SOCIAL_PROVIDERS:
            raise HTTPException(404)
        old, old_secret = config(db, provider)
        client_id = client_id.strip()
        client_secret = client_secret.strip() or (old_secret if client_id == old.get("client_id") else "")
        if enabled and not (client_id and client_secret):
            return notice(dest, "Zum Aktivieren bitte Client-ID und Secret eingeben.")
        db.merge(setting_model(key="agency.social_login." + provider, value=json.dumps({
            "enabled": enabled, "client_id": client_id,
            "secret": encryption.encrypt(client_secret.encode()).decode() if client_secret else "",
            "env": "sandbox" if provider == "paypal" and env == "sandbox" else "live",
        })))
        db.commit()
        return notice(dest, "Anmeldeanbieter gespeichert.")

    def start(provider, request, db, user=None, return_to=""):
        if provider not in SOCIAL_PROVIDERS:
            raise HTTPException(404)
        cfg, client_secret = config(db, provider)
        if not (cfg.get("enabled") and cfg.get("client_id") and client_secret):
            return notice(ACCOUNT if user else "/", "Dieser Anmeldeanbieter ist nicht verfügbar.")
        meta = SOCIAL_PROVIDERS[provider]
        browser = secrets.token_urlsafe(32)
        state = secrets.token_urlsafe(32)
        callback = callback_url(request, provider)
        now = int(time.time())
        db.query(Flow).filter(Flow.expires < now).delete()
        db.add(Flow(state=state, provider=provider, browser=digest(browser),
                    user_id=user.id if user else None,
                    session=digest(request.cookies["ret_user"]) if user else "",
                    destination=return_to[:2048], callback=callback, scope=provider_scope(cfg), expires=now + 600))
        db.commit()
        authorize = meta["sandbox_authorize_url"] if cfg.get("env") == "sandbox" else meta["authorize_url"]
        response = redirect(authorize + "?" + urlencode({
            ("client_key" if provider == "tiktok" else "client_id"): cfg["client_id"], "redirect_uri": callback, "response_type": "code",
            "scope": meta["scope"], "state": state,
        }))
        from modules.sal_sso_portal import shared_cookie_domain
        cookie_kwargs = dict(
            max_age=600,
            httponly=True,
            secure=callback.startswith("https://"),
            samesite="lax",
            path=AUTH,
        )
        dom = shared_cookie_domain(request)
        if dom:
            cookie_kwargs["domain"] = dom
        response.set_cookie(FLOW_COOKIE, browser, **cookie_kwargs)
        return response

    @app.get(AUTH + "/{provider}/start")
    def start_login(provider: str, request: Request, return_to: str = "", db=Depends(get_db)):
        user = current(request, db)
        if user:
            return redirect(login_destination(user, return_to) if return_to else ACCOUNT)
        return start(provider, request, db, return_to=return_to)

    @app.post(AUTH + "/{provider}/link")
    def start_link(provider: str, request: Request, password: str = Form("", max_length=1024),
                   csrf: str = Form("", max_length=128), next: str = Form(""), db=Depends(get_db)):
        user = signed_in(request, db)
        dest = _safe_next(next, ACCOUNT)
        valid_csrf = bool(csrf and hmac.compare_digest(csrf_token(request).encode(), csrf.encode()))
        if not valid_csrf and not verify_password(password, user.password_hash):
            return notice(dest, "Das aktuelle Passwort ist falsch.")
        return start(provider, request, db, user=user, return_to=dest if next else "")

    @app.post(AUTH + "/{provider}/unlink")
    def unlink(provider: str, request: Request, password: str = Form("", max_length=1024),
               csrf: str = Form("", max_length=128), next: str = Form(""), db=Depends(get_db)):
        user = signed_in(request, db)
        dest = _safe_next(next, ACCOUNT)
        valid_csrf = bool(csrf and hmac.compare_digest(csrf_token(request).encode(), csrf.encode()))
        if not valid_csrf and not verify_password(password, user.password_hash):
            return notice(dest, "Das aktuelle Passwort ist falsch.")
        db.query(Identity).filter_by(user_id=user.id, provider=provider).delete()
        db.commit()
        return notice(dest, "Verknüpfung getrennt.")

    @app.get(AUTH + "/{provider}/callback")
    def finish(provider: str, request: Request, state: str = "", code: str = "", db=Depends(get_db)):
        flow = db.get(Flow, state) if len(state) == 43 else None
        browser = request.cookies.get(FLOW_COOKIE, "")
        if (not flow or flow.provider != provider or flow.expires <= int(time.time())
                or not hmac.compare_digest(flow.browser, digest(browser))):
            return notice("/", "Die Anmeldung ist abgelaufen. Bitte erneut starten.")
        user_id, session, destination, callback = flow.user_id, flow.session, flow.destination, flow.callback
        scope = flow.scope
        if db.query(Flow).filter_by(state=state).delete() != 1:
            db.rollback()
            return notice("/", "Diese Anmeldung wurde bereits verarbeitet.")
        db.commit()

        target = _safe_next(destination, ACCOUNT) if user_id is not None else "/"
        response = None
        user = current(request, db)
        cfg, client_secret = config(db, provider)
        if user_id is not None and (not user or user.id != user_id
                or not hmac.compare_digest(session, digest(request.cookies.get("ret_user", "")))):
            response = notice(target, "Die Agency-Sitzung hat sich geändert. Bitte erneut verknüpfen.")
        elif user_id is None and user:
            response = redirect(ACCOUNT)
        elif not code or not cfg.get("enabled") or not client_secret or scope != provider_scope(cfg):
            response = notice(target, "Die Anmeldung wurde nicht abgeschlossen.")
        else:
            try:
                subject, email, name = exchange_code(provider, {**cfg, "client_secret": client_secret}, code, callback)
                if len(subject) > 255:
                    raise ValueError("Invalid OAuth subject")
            except (HTTPException, httpx.HTTPError, ValueError, TypeError):
                response = notice(target, "Der Anbieter konnte die Anmeldung nicht bestätigen.")
            else:
                if user_id is not None:
                    existing = db.get(Identity, (user_id, provider))
                    if existing and (existing.subject != subject or existing.scope != scope):
                        response = notice(target, "Bitte zuerst die bestehende Verknüpfung dieses Anbieters trennen.")
                    else:
                        if not existing:
                            db.add(Identity(user_id=user_id, provider=provider, scope=scope,
                                            subject=subject, label=(email or name)[:320]))
                        try:
                            db.commit()
                            response = notice(target, "Anmeldeanbieter verknüpft.")
                        except IntegrityError:
                            db.rollback()
                            response = notice(target, "Dieses Anbieterkonto ist bereits verknüpft.")
                else:
                    identity = db.query(Identity).filter_by(provider=provider, scope=scope, subject=subject).first()
                    account = db.get(user_model, identity.user_id) if identity else None
                    if account:
                        response = redirect(login_destination(account, destination))
                        set_session(response, account, request)
                    else:
                        response = notice("/", "Kein Agency-Konto verknüpft. Melde dich mit deinem Passwort an und verknüpfe den Anbieter in den Kontoeinstellungen.")
        response.delete_cookie(FLOW_COOKIE, path=AUTH)
        return response

    def delete_identities(db, user_id):
        db.query(Identity).filter_by(user_id=user_id).delete()
        db.query(Flow).filter_by(user_id=user_id).delete()

    return render_login, render_admin, render_account, delete_identities
