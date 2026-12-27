"""Social Login (Google, YouTube, Facebook, PayPal, Amazon) als Modul für SAL Videos."""
import base64
import hashlib
import logging
import os
import re
import secrets
import time
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

logger = logging.getLogger(__name__)

SOCIAL_PROVIDERS: Dict[str, Dict[str, Any]] = {
    "google": {
        "name": "Google",
        "label": "Mit Google anmelden",
        "register_label": "Mit Google registrieren",
        "icon": "G",
        "bg": "#ffffff",
        "fg": "#1f2937",
        "border": "#cbd5e1",
        "console_name": "Google Cloud Console (OAuth-Zugangsdaten)",
        "console_url": "https://console.cloud.google.com/apis/credentials",
        "setup_hint": "Projekt wählen → Anmeldedaten → OAuth-Client-ID erstellen → Typ „Webanwendung“ → die untenstehende Weiterleitungs-URI unter „Autorisierte Weiterleitungs-URIs“ eintragen.",
        "id_label": "Google Client-ID",
        "secret_label": "Google Client-Secret",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
    },
    "youtube": {
        "name": "YouTube",
        "label": "Mit YouTube anmelden",
        "register_label": "Mit YouTube registrieren",
        "icon": "▶",
        "bg": "#ff0000",
        "fg": "#ffffff",
        "border": "#cc0000",
        "console_name": "Google Cloud Console (YouTube / Google OAuth)",
        "console_url": "https://console.cloud.google.com/apis/credentials",
        "setup_hint": "In der Google Cloud Console die YouTube Data API v3 aktivieren → OAuth-Client-ID (Typ „Webanwendung“) öffnen/erstellen (kann dieselbe wie für Google/YouTube-Import sein) → die untenstehende Weiterleitungs-URI unter „Autorisierte Weiterleitungs-URIs“ hinzufügen.",
        "id_label": "YouTube / Google Client-ID",
        "secret_label": "YouTube / Google Client-Secret",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile https://www.googleapis.com/auth/youtube.readonly",
    },
    "facebook": {
        "name": "Facebook",
        "label": "Mit Facebook anmelden",
        "register_label": "Mit Facebook registrieren",
        "icon": "f",
        "bg": "#1877f2",
        "fg": "#ffffff",
        "border": "#1877f2",
        "console_name": "Meta for Developers (Facebook App-Konsole)",
        "console_url": "https://developers.facebook.com/apps/",
        "setup_hint": "App erstellen → Produkt „Facebook Login“ hinzufügen → Einstellungen → die untenstehende Weiterleitungs-URI unter „Gültige OAuth-Redirect-URIs“ eintragen.",
        "id_label": "Facebook App-ID",
        "secret_label": "Facebook App-Secret",
        "authorize_url": "https://www.facebook.com/v20.0/dialog/oauth",
        "token_url": "https://graph.facebook.com/v20.0/oauth/access_token",
        "userinfo_url": "https://graph.facebook.com/v20.0/me?fields=id,name,email",
        "scope": "public_profile,email",
    },
    "paypal": {
        "name": "PayPal",
        "label": "Mit PayPal anmelden",
        "register_label": "Mit PayPal registrieren",
        "icon": "P",
        "bg": "#003087",
        "fg": "#ffffff",
        "border": "#003087",
        "console_name": "PayPal Developer Dashboard (Apps & Credentials)",
        "console_url": "https://developer.paypal.com/dashboard/applications/live",
        "sandbox_console_url": "https://developer.paypal.com/dashboard/applications/sandbox",
        "setup_hint": "App öffnen/erstellen → unter „Features“ den Punkt „Log in with PayPal“ aktivieren → unter „Return URL“ die untenstehende Weiterleitungs-URI eintragen.",
        "id_label": "PayPal Client-ID",
        "secret_label": "PayPal Client-Secret",
        "authorize_url": "https://www.paypal.com/signin/authorize",
        "sandbox_authorize_url": "https://www.sandbox.paypal.com/signin/authorize",
        "token_url": "https://api-m.paypal.com/v1/oauth2/token",
        "sandbox_token_url": "https://api-m.sandbox.paypal.com/v1/oauth2/token",
        "userinfo_url": "https://api-m.paypal.com/v1/identity/openidconnect/userinfo?schema=openid",
        "sandbox_userinfo_url": "https://api-m.sandbox.paypal.com/v1/identity/openidconnect/userinfo?schema=openid",
        "scope": "openid profile email",
    },
    "tiktok": {
        "name": "TikTok", "label": "Mit TikTok anmelden", "register_label": "Mit TikTok registrieren",
        "icon": "♪", "bg": "#101010", "fg": "#ffffff", "border": "#343434",
        "console_name": "TikTok for Developers", "console_url": "https://developers.tiktok.com/apps/",
        "setup_hint": "Login Kit für Web aktivieren und die angezeigte HTTPS-Weiterleitungs-URI exakt eintragen.",
        "id_label": "TikTok Client Key", "secret_label": "TikTok Client Secret",
        "authorize_url": "https://www.tiktok.com/v2/auth/authorize/",
        "token_url": "https://open.tiktokapis.com/v2/oauth/token/",
        "userinfo_url": "https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name",
        "scope": "user.info.basic",
    },
    "amazon": {
        "name": "Amazon",
        "label": "Mit Amazon anmelden",
        "register_label": "Mit Amazon registrieren",
        "icon": "a",
        "bg": "#ff9900",
        "fg": "#111827",
        "border": "#e68a00",
        "console_name": "Amazon Developer Console (Login with Amazon)",
        "console_url": "https://developer.amazon.com/loginwithamazon/console/site/lwa/overview.html",
        "setup_hint": "Neues Security Profile anlegen → Tab „Web Settings“ → unter „Allowed Return URLs“ die untenstehende Weiterleitungs-URI eintragen.",
        "id_label": "Amazon Client-ID",
        "secret_label": "Amazon Client-Secret",
        "authorize_url": "https://www.amazon.com/ap/oa",
        "token_url": "https://api.amazon.com/auth/o2/token",
        "userinfo_url": "https://api.amazon.com/user/profile",
        "scope": "profile",
    },
}

PROVIDER_ORDER = ("google", "youtube", "facebook", "paypal", "amazon", "tiktok")


def _fernet() -> Fernet:
    raw = os.environ.get("SAL_VIDEO_SESSION_SECRET", "sal-video-dev-secret")
    key = base64.urlsafe_b64encode(hashlib.sha256(("sal-video-social-login:" + raw).encode()).digest())
    return Fernet(key)


def _encrypt_secret(plain: str) -> str:
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def _decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""


_PG_SOCIAL_LOGIN_READY = False
_PG_SOCIAL_LOGIN_LOCK = __import__("threading").Lock()


def ensure_social_login_tables(db) -> None:
    global _PG_SOCIAL_LOGIN_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_SOCIAL_LOGIN_READY:
        return
    if is_pg:
        _PG_SOCIAL_LOGIN_LOCK.acquire()
        if _PG_SOCIAL_LOGIN_READY:
            _PG_SOCIAL_LOGIN_LOCK.release()
            return
    try:
        _ensure_social_login_tables_inner(db)
        if is_pg:
            _PG_SOCIAL_LOGIN_READY = True
    finally:
        if is_pg:
            _PG_SOCIAL_LOGIN_LOCK.release()


def _ensure_social_login_tables_inner(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS social_login_identities (
            provider TEXT NOT NULL,
            provider_user_id TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (provider, provider_user_id)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_social_identities_user ON social_login_identities(user_id)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS social_oauth_states (
            state TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            next_path TEXT NOT NULL DEFAULT '/',
            link_user_id INTEGER,
            expires_at INTEGER NOT NULL
        )
        """
    )


def get_social_login_config(db) -> Dict[str, Any]:
    rows = {
        r["key"]: r["value"]
        for r in db.execute(
            "SELECT key, value FROM video_settings WHERE key LIKE 'social_%'"
        ).fetchall()
    }
    base_url = (rows.get("social_login_base_url") or "").strip().rstrip("/")
    providers: Dict[str, Dict[str, Any]] = {}
    for slug in PROVIDER_ORDER:
        cid = (rows.get(f"social_{slug}_client_id") or "").strip()
        enc_sec = (rows.get(f"social_{slug}_client_secret") or "").strip()
        enabled = (rows.get(f"social_{slug}_enabled") or "0").strip() in ("1", "true", "yes", "on")
        env_mode = (rows.get(f"social_{slug}_env") or "live").strip().lower()
        if env_mode not in ("live", "sandbox"):
            env_mode = "live"
        providers[slug] = {
            "enabled": enabled,
            "client_id": cid,
            "has_secret": bool(enc_sec),
            "client_secret": _decrypt_secret(enc_sec) if enc_sec else "",
            "env": env_mode,
            "ready": bool(enabled and cid and enc_sec),
        }
    return {"base_url": base_url, "providers": providers}


def resolve_social_base_url(request: Request, db, prefix: str = "/SALVideos") -> str:
    """Ermittelt die aktive Hauptdomain für OAuth-Callback-Links (analog zu YouTube OAuth)."""
    cfg = get_social_login_config(db)
    custom = cfg.get("base_url") or ""
    if custom.startswith(("https://", "http://")):
        return custom.rstrip("/")

    # 1. Direkt-Domain-Alias (z. B. example.local) über Reverse-Proxy-Header
    if request.headers.get("x-sal-direct-alias") == "video":
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "").split(",")[0].strip()
        if host:
            return f"{proto}://{host}"

    # 2. Plattform-Domain aus SAL Suite abfragen (falls im Backend eine Hauptdomain hinterlegt ist)
    try:
        resp = httpx.get("http://suite:8081/api/platform-domains", timeout=1.0, trust_env=False)
        if resp.status_code == 200:
            domains = resp.json() if isinstance(resp.json(), dict) else {}
            vid_domain = str(domains.get("video") or domains.get("videos") or "").strip().rstrip("/")
            if vid_domain.startswith(("https://", "http://")):
                return vid_domain
    except Exception:
        pass

    # 3. Fallback über aktuelle Request-URL + PREFIX
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}{prefix}"
    return f"https://example.local{prefix}"


def resolve_social_callback_url(request: Request, db, provider: str, prefix: str = "/SALVideos") -> str:
    base = resolve_social_base_url(request, db, prefix).rstrip("/")
    return f"{base}/auth/social/{provider}/callback"


def render_social_login_buttons(db, prefix: str = "/SALVideos", *, mode: str = "login") -> str:
    """Rendert aktive Social-Login-Buttons für /login und /register."""
    cfg = get_social_login_config(db)
    buttons: List[str] = []
    for slug in PROVIDER_ORDER:
        p_cfg = cfg["providers"].get(slug, {})
        if not p_cfg.get("ready"):
            continue
        meta = SOCIAL_PROVIDERS[slug]
        text = meta["register_label"] if mode == "register" else meta["label"]
        buttons.append(
            f'<a href="{escape(prefix)}/auth/social/{slug}/start" '
            f'style="display:inline-flex;align-items:center;justify-content:center;gap:10px;padding:11px 16px;'
            f'border-radius:10px;font-weight:750;text-decoration:none;border:1px solid {meta["border"]};'
            f'background:{meta["bg"]};color:{meta["fg"]};box-shadow:0 2px 6px rgba(15,23,42,.08)">'
            f'<span style="display:inline-grid;place-items:center;width:22px;height:22px;border-radius:50%;'
            f'background:rgba(128,128,128,.16);font-weight:900;font-size:13px">{escape(meta["icon"])}</span>'
            f'<span>{escape(text)}</span></a>'
        )
    if not buttons:
        return ""
    heading = "Schnell registrieren mit:" if mode == "register" else "Oder direkt anmelden mit:"
    return (
        '<div style="margin:18px 0;padding:16px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px">'
        f'<p style="margin:0 0 10px;font-weight:700;font-size:14px;color:#334155">{heading}</p>'
        '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px">'
        + "".join(buttons)
        + "</div></div>"
    )


def render_social_login_admin_tab(request: Request, db, prefix: str = "/SALVideos") -> str:
    """Rendert den Tab 'Social Login' in Allgemeine Einstellungen mit Konsolen-Links & Callback-URLs."""
    cfg = get_social_login_config(db)
    active_base = resolve_social_base_url(request, db, prefix)
    custom_base = cfg.get("base_url") or ""

    cards_html = []
    for slug in PROVIDER_ORDER:
        meta = SOCIAL_PROVIDERS[slug]
        p_cfg = cfg["providers"][slug]
        callback_url = f"{active_base}/auth/social/{slug}/callback"
        alt_callback = ""
        if not active_base.endswith(prefix):
            proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
            host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
            if host and f"{proto}://{host}{prefix}" != active_base:
                alt_url = f"{proto}://{host}{prefix}/auth/social/{slug}/callback"
                alt_callback = (
                    f'<div style="margin-top:6px;font-size:12px;color:#64748b">'
                    f'Alternativer Pfad (falls über Unterpfad aufgerufen): '
                    f'<code style="user-select:all">{escape(alt_url)}</code></div>'
                )

        if p_cfg["ready"]:
            badge = '<span class="status status-active">✓ Aktiv &amp; bereit</span>'
        elif p_cfg["client_id"] and p_cfg["has_secret"]:
            badge = '<span class="status status-inactive">Konfiguriert (deaktiviert)</span>'
        else:
            badge = '<span class="admin-pill">Nicht eingerichtet</span>'

        secret_note = "gespeichert ✓" if p_cfg["has_secret"] else "noch nicht gespeichert"
        extra_links = ""
        env_select = ""
        if slug == "paypal":
            extra_links = (
                f' · <a href="{escape(meta["sandbox_console_url"], quote=True)}" target="_blank" rel="noopener noreferrer" '
                f'style="font-weight:700;text-decoration:underline">PayPal Sandbox öffnen ↗</a>'
            )
            env_select = (
                f'<label>PayPal-Umgebung'
                f'<select name="{slug}_env">'
                f'<option value="live" {"selected" if p_cfg["env"] == "live" else ""}>Live (Produktiv)</option>'
                f'<option value="sandbox" {"selected" if p_cfg["env"] == "sandbox" else ""}>Sandbox (Test)</option>'
                f'</select></label>'
            )

        cards_html.append(
            f'<div class="admin-panel-box" style="margin-bottom:14px">'
            f'<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">'
            f'<div style="display:flex;align-items:center;gap:10px">'
            f'<span style="display:inline-grid;place-items:center;width:30px;height:30px;border-radius:8px;'
            f'background:{meta["bg"]};color:{meta["fg"]};border:1px solid {meta["border"]};font-weight:900">{escape(meta["icon"])}</span>'
            f'<h3 style="margin:0">{escape(meta["name"])} Login</h3></div>'
            f'<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">{badge}'
            f'<label style="margin:0;display:inline-flex;align-items:center;gap:6px;font-weight:700;cursor:pointer">'
            f'<input type="checkbox" name="{slug}_enabled" value="1" {"checked" if p_cfg["enabled"] else ""} style="width:auto;margin:0"> Aktivieren'
            f'</label></div></div>'
            f'<p style="margin:0 0 10px;font-size:13.5px;color:#334155">'
            f'🔗 Developer-Konsole: <a href="{escape(meta["console_url"], quote=True)}" target="_blank" rel="noopener noreferrer" '
            f'style="font-weight:700;color:#be123c;text-decoration:underline">{escape(meta["console_name"])} ↗</a>{extra_links}<br>'
            f'<small style="color:#64748b">{escape(meta["setup_hint"])}</small></p>'
            f'<div style="background:#fff;border:1px solid #cbd5e1;border-radius:10px;padding:10px 12px;margin:0 0 12px">'
            f'<div style="font-size:12px;font-weight:700;color:#475569;margin-bottom:4px">📋 Einzutragende Rückleitungs-URL (Callback / Redirect-URI):</div>'
            f'<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
            f'<code style="flex:1;min-width:240px;padding:7px 10px;background:#f1f5f9;border-radius:7px;font-size:13px;word-break:break-all;user-select:all" '
            f'id="cb-{slug}">{escape(callback_url)}</code>'
            f'<button type="button" class="secondary" onclick="navigator.clipboard?.writeText(document.getElementById(\'cb-{slug}\').textContent).then(()=>{{this.textContent=\'✓ Kopiert\';setTimeout(()=>this.textContent=\'Kopieren\',1800)}})">Kopieren</button>'
            f'</div>{alt_callback}</div>'
            f'<div class="admin-form-grid">'
            f'<label>{escape(meta["id_label"])}<input type="text" name="{slug}_client_id" maxlength="500" value="{escape(p_cfg["client_id"], quote=True)}" autocomplete="off"></label>'
            f'<label>{escape(meta["secret_label"])} <small style="font-weight:500;color:#64748b">({secret_note})</small>'
            f'<input type="password" name="{slug}_client_secret" maxlength="1000" autocomplete="new-password" placeholder="Leer lassen, um gespeichertes Secret zu behalten"></label>'
            f'{env_select}'
            f'</div></div>'
        )

    return (
        f'<form method="post" action="{escape(prefix)}/admin/social-login" data-admin-ajax>'
        '<div class="admin-panel-box">'
        '<h3>🌐 Basis-URL für Rückleitungs-Links (Callbacks)</h3>'
        '<p style="margin:0 0 10px;font-size:13.5px;color:#475569">'
        f'Aktuell erkannt: <code>{escape(active_base)}</code>. Wenn du eine eigene Hauptdomain wie '
        '<code>https://example.local</code> nutzt, kannst du sie hier fest eintragen (leer = automatische Erkennung).'
        '</p>'
        f'<label>Benutzerdefinierte Basis-URL (optional)<input type="url" name="social_login_base_url" maxlength="300" '
        f'value="{escape(custom_base, quote=True)}" placeholder="z. B. https://example.local"></label>'
        '</div>'
        + "".join(cards_html)
        + '<div style="margin-top:12px;display:flex;gap:10px;align-items:center">'
        '<button type="submit">💾 Alle Social-Login-Einstellungen speichern</button>'
        '<output data-admin-status></output></div>'
        '</form>'
    )


def _unique_username_from_profile(db, display_name: str, email: str, provider: str) -> str:
    seed = (display_name or "").strip() or (email.split("@")[0] if "@" in (email or "") else provider)
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", seed).strip("_-")
    if len(cleaned) < 3:
        cleaned = f"{provider}_{secrets.token_hex(3)}"
    base = cleaned[:30]
    candidate = base
    for i in range(1, 50):
        row = db.execute("SELECT 1 FROM users WHERE LOWER(username)=LOWER(?)", (candidate,)).fetchone()
        ch_row = db.execute("SELECT 1 FROM channels WHERE LOWER(name)=LOWER(?)", (candidate,)).fetchone()
        if not row and not ch_row:
            return candidate
        candidate = f"{base[:25]}_{i}"
    return f"{provider}_{secrets.token_hex(5)}"


def _exchange_social_code(
    provider: str,
    p_cfg: Dict[str, Any],
    code: str,
    redirect_uri: str,
) -> Tuple[str, str, str]:
    """Tauscht den OAuth-Code gegen Access-Token und liest (provider_user_id, email, display_name)."""
    meta = SOCIAL_PROVIDERS[provider]
    is_sandbox = provider == "paypal" and p_cfg.get("env") == "sandbox"
    token_url = meta.get("sandbox_token_url") if is_sandbox else meta["token_url"]
    userinfo_url = meta.get("sandbox_userinfo_url") if is_sandbox else meta["userinfo_url"]

    with httpx.Client(timeout=15.0) as client:
        if provider == "paypal":
            tok_resp = client.post(
                token_url,
                auth=(p_cfg["client_id"], p_cfg["client_secret"]),
                data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
                headers={"Accept": "application/json"},
            )
        elif provider == "facebook":
            tok_resp = client.get(
                token_url,
                params={
                    "client_id": p_cfg["client_id"],
                    "client_secret": p_cfg["client_secret"],
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
            )
        else:
            tok_resp = client.post(
                token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    ("client_key" if provider == "tiktok" else "client_id"): p_cfg["client_id"],
                    "client_secret": p_cfg["client_secret"],
                },
                headers={"Accept": "application/json"},
            )
        if tok_resp.status_code >= 400:
            logger.warning("Social Login %s Token-Fehler (%s): %s", provider, tok_resp.status_code, tok_resp.text[:250])
            raise HTTPException(400, f"{meta['name']}-Anmeldung konnte nicht abgeschlossen werden (Token-Fehler).")
        token_data = tok_resp.json()
        access_token = str(token_data.get("access_token") or "").strip()
        if not access_token:
            raise HTTPException(400, f"{meta['name']} hat kein gültiges Zugriffstoken zurückgegeben.")

        if provider == "facebook":
            info_resp = client.get(userinfo_url, params={"access_token": access_token})
        else:
            info_resp = client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
        if info_resp.status_code >= 400:
            logger.warning("Social Login %s Userinfo-Fehler (%s): %s", provider, info_resp.status_code, info_resp.text[:250])
            raise HTTPException(400, f"{meta['name']}-Profil konnte nicht geladen werden.")
        info = info_resp.json()

    if provider == "google":
        pid = str(info.get("sub") or "").strip()
        email = str(info.get("email") or "").strip()
        name = str(info.get("name") or "").strip()
    elif provider == "youtube":
        pid = str(info.get("sub") or "").strip()
        email = str(info.get("email") or "").strip()
        name = str(info.get("name") or "").strip()
        try:
            with httpx.Client(timeout=8.0) as yt_client:
                yt_resp = yt_client.get(
                    "https://www.googleapis.com/youtube/v3/channels",
                    params={"part": "snippet", "mine": "true"},
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                )
                if yt_resp.status_code == 200:
                    yt_items = (yt_resp.json() or {}).get("items") or []
                    if yt_items and isinstance(yt_items[0], dict):
                        yt_title = str((yt_items[0].get("snippet") or {}).get("title") or "").strip()
                        if yt_title:
                            name = yt_title
        except Exception:
            pass
    elif provider == "facebook":
        pid = str(info.get("id") or "").strip()
        email = str(info.get("email") or "").strip()
        name = str(info.get("name") or "").strip()
    elif provider == "paypal":
        pid = str(info.get("payer_id") or info.get("user_id") or info.get("sub") or "").strip()
        emails = info.get("emails") or []
        primary_email = next((e.get("value") for e in emails if isinstance(e, dict) and e.get("primary")), "")
        email = str(info.get("email") or primary_email or (emails[0].get("value") if emails and isinstance(emails[0], dict) else "") or "").strip()
        name = str(info.get("name") or "").strip()
    elif provider == "tiktok":
        profile = (info.get("data") or {}).get("user") or {}
        pid = str(profile.get("open_id") or "").strip()
        if not pid or pid != token_data.get("open_id"):
            raise HTTPException(400, "TikTok konnte das Profil nicht bestätigen.")
        email = ""
        name = str(profile.get("display_name") or "").strip()
    else:  # amazon
        pid = str(info.get("user_id") or "").strip()
        email = str(info.get("email") or "").strip()
        name = str(info.get("name") or "").strip()

    if not pid:
        raise HTTPException(400, f"{meta['name']} hat keine Benutzer-ID zurückgegeben.")
    return pid, email, name


def install_social_login_routes(app, database: Callable, require_admin: Callable, current: Callable, passwords, prefix: str = "/SALVideos"):
    @app.post("/admin/social-login")
    async def admin_save_social_login(request: Request):
        require_admin(request)
        form = await request.form()
        base_url = str(form.get("social_login_base_url") or "").strip().rstrip("/")
        if base_url:
            parts = urlsplit(base_url)
            if parts.scheme not in ("https", "http") or not parts.netloc:
                raise HTTPException(422, "Die Basis-URL muss mit https:// oder http:// beginnen.")

        updates: List[Tuple[str, str]] = [("social_login_base_url", base_url)]
        for slug in PROVIDER_ORDER:
            enabled = "1" if str(form.get(f"{slug}_enabled") or "").strip().lower() in ("1", "true", "yes", "on") else "0"
            client_id = str(form.get(f"{slug}_client_id") or "").strip()[:500]
            client_secret = str(form.get(f"{slug}_client_secret") or "").strip()[:1000]
            updates.append((f"social_{slug}_enabled", enabled))
            updates.append((f"social_{slug}_client_id", client_id))
            if client_secret:
                updates.append((f"social_{slug}_client_secret", _encrypt_secret(client_secret)))
            if slug == "paypal":
                env_val = str(form.get("paypal_env") or "live").strip().lower()
                updates.append(("social_paypal_env", "sandbox" if env_val == "sandbox" else "live"))

        with database() as db:
            ensure_social_login_tables(db)
            for key, val in updates:
                db.execute(
                    "INSERT INTO video_settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, val),
                )
        try:
            from modules.cache_layer import invalidate_settings_cache
            invalidate_settings_cache()
        except Exception:
            pass
        return JSONResponse({"ok": True, "message": "Social-Login-Einstellungen gespeichert."})

    @app.get("/auth/social/{provider}/start")
    def social_login_start(provider: str, request: Request, next: str = "/my"):
        slug = (provider or "").strip().lower()
        if slug not in SOCIAL_PROVIDERS:
            raise HTTPException(404, "Unbekannter Login-Anbieter.")
        meta = SOCIAL_PROVIDERS[slug]
        user = current(request)
        with database() as db:
            ensure_social_login_tables(db)
            cfg = get_social_login_config(db)
            p_cfg = cfg["providers"][slug]
            if not p_cfg["ready"]:
                raise HTTPException(503, f"{meta['name']} Login ist aktuell nicht aktiviert oder unvollständig konfiguriert.")
            redirect_uri = resolve_social_callback_url(request, db, slug, prefix)
            state = secrets.token_urlsafe(32)
            now = int(time.time())
            safe_next = next if (next or "").startswith("/") and not (next or "").startswith("//") else "/my"
            db.execute("DELETE FROM social_oauth_states WHERE expires_at < ?", (now,))
            db.execute(
                "INSERT INTO social_oauth_states (state, provider, next_path, link_user_id, expires_at) VALUES (?, ?, ?, ?, ?)",
                (state, slug, safe_next, int(user["id"]) if user else None, now + 900),
            )

        is_sandbox = slug == "paypal" and p_cfg.get("env") == "sandbox"
        auth_url = meta.get("sandbox_authorize_url") if is_sandbox else meta["authorize_url"]
        params = {
            "client_id": p_cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": meta["scope"],
            "state": state,
        }
        if slug == "tiktok":
            params["client_key"] = params.pop("client_id")
            request.session["tiktok_oauth_state"] = state
        if slug == "google":
            params["prompt"] = "select_account"
        return RedirectResponse(f"{auth_url}?{urlencode(params)}", status_code=303, headers={"Cache-Control": "no-store"})

    @app.get("/auth/social/{provider}/callback")
    def social_login_callback(provider: str, request: Request, code: str = "", state: str = "", error: str = ""):
        slug = (provider or "").strip().lower()
        if slug not in SOCIAL_PROVIDERS:
            raise HTTPException(404, "Unbekannter Login-Anbieter.")
        meta = SOCIAL_PROVIDERS[slug]
        if error:
            raise HTTPException(400, f"{meta['name']}-Anmeldung abgebrochen ({error}).")
        if not code or not state:
            raise HTTPException(400, "Ungültige Rückmeldung vom Login-Anbieter.")

        if slug == "tiktok" and request.session.pop("tiktok_oauth_state", None) != state:
            raise HTTPException(400, "Bitte die TikTok-Anmeldung in diesem Browser erneut starten.")

        now = int(time.time())
        with database() as db:
            ensure_social_login_tables(db)
            st_row = db.execute(
                "SELECT * FROM social_oauth_states WHERE state=? AND provider=?",
                (state, slug),
            ).fetchone()
            db.execute("DELETE FROM social_oauth_states WHERE state=? OR expires_at < ?", (state, now))
            if not st_row or int(st_row["expires_at"]) < now:
                raise HTTPException(400, "Die Anmeldung ist abgelaufen. Bitte erneut versuchen.")
            cfg = get_social_login_config(db)
            p_cfg = cfg["providers"][slug]
            if not p_cfg["ready"]:
                raise HTTPException(503, f"{meta['name']} Login ist nicht aktiv.")
            redirect_uri = resolve_social_callback_url(request, db, slug, prefix)
            next_path = str(st_row["next_path"] or "/my")
            link_user_id = st_row["link_user_id"]

        if slug == "tiktok" and link_user_id and request.session.get("uid") != link_user_id:
            raise HTTPException(403, "Zum Verknüpfen bitte erneut anmelden.")
        provider_user_id, email, display_name = _exchange_social_code(slug, p_cfg, code, redirect_uri)

        with database() as db:
            ensure_social_login_tables(db)
            existing = db.execute(
                "SELECT user_id FROM social_login_identities WHERE provider=? AND provider_user_id=?",
                (slug, provider_user_id),
            ).fetchone()
            target_uid: Optional[int] = None
            linked_now = False
            if link_user_id:
                if existing and int(existing["user_id"]) != int(link_user_id):
                    raise HTTPException(409, f"Dieses {meta['name']}-Konto ist bereits mit einem anderen Benutzerkonto verknüpft.")
                user_row = db.execute("SELECT id, status FROM users WHERE id=?", (int(link_user_id),)).fetchone()
                if user_row and user_row["status"] == "active":
                    target_uid = int(user_row["id"])
                    if existing:
                        db.execute(
                            "UPDATE social_login_identities SET email=?, display_name=? WHERE provider=? AND provider_user_id=?",
                            (email[:200], display_name[:120], slug, provider_user_id),
                        )
                    else:
                        db.execute(
                            "INSERT OR IGNORE INTO social_login_identities (provider, provider_user_id, user_id, email, display_name) VALUES (?, ?, ?, ?, ?)",
                            (slug, provider_user_id, target_uid, email[:200], display_name[:120]),
                        )
                    linked_now = True
            elif existing:
                user_row = db.execute("SELECT id, status FROM users WHERE id=?", (existing["user_id"],)).fetchone()
                if not user_row or user_row["status"] != "active":
                    raise HTTPException(403, "Dieses Benutzerkonto ist aktuell deaktiviert oder gesperrt.")
                target_uid = int(user_row["id"])
                db.execute(
                    "UPDATE social_login_identities SET email=?, display_name=? WHERE provider=? AND provider_user_id=?",
                    (email[:200], display_name[:120], slug, provider_user_id),
                )
            if target_uid is None and email:
                by_email = db.execute(
                    "SELECT id, status FROM users WHERE LOWER(email)=LOWER(?) AND email <> ''",
                    (email.strip(),),
                ).fetchone()
                if by_email:
                    if by_email["status"] != "active":
                        raise HTTPException(403, "Dieses Benutzerkonto ist aktuell deaktiviert oder gesperrt.")
                    target_uid = int(by_email["id"])
                    db.execute(
                        "INSERT OR IGNORE INTO social_login_identities (provider, provider_user_id, user_id, email, display_name) VALUES (?, ?, ?, ?, ?)",
                        (slug, provider_user_id, target_uid, email[:200], display_name[:120]),
                    )
            if target_uid is None:
                uname = _unique_username_from_profile(db, display_name, email, slug)
                random_pw_hash = passwords.hash(secrets.token_urlsafe(32))
                cur = db.execute(
                    "INSERT INTO users(username, password_hash, email) VALUES (?, ?, ?)",
                    (uname, random_pw_hash, email[:200]),
                )
                target_uid = int(cur.lastrowid)
                ch_title = (display_name.strip() or uname)[:80]
                db.execute(
                    "INSERT INTO channels(user_id, name, title) VALUES (?, ?, ?)",
                    (target_uid, uname, ch_title),
                )
                db.execute(
                    "INSERT INTO social_login_identities (provider, provider_user_id, user_id, email, display_name) VALUES (?, ?, ?, ?, ?)",
                    (slug, provider_user_id, target_uid, email[:200], display_name[:120]),
                )
                from modules.user_mail import assign_user_mail_address
                assign_user_mail_address(db, target_uid, uname)

        if not linked_now:
            request.session.clear()
            request.session["uid"] = target_uid
        target_url = next_path if next_path.startswith(prefix) else (prefix + next_path)
        if linked_now:
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}notice={meta['name']}+wurde+erfolgreich+verkn%C3%BCpft."
        return RedirectResponse(target_url, status_code=303, headers={"Cache-Control": "no-store"})
