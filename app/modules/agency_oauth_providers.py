"""Provider configuration and OAuth exchange, adapted from SAL Video."""

import logging
from typing import Any, Dict, Tuple

import httpx
from fastapi import HTTPException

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


def exchange_code(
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
                    ("client_key" if provider == "tiktok" else "client_id"): p_cfg["client_id"],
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
            logger.warning("Social Login %s Token-Fehler (%s)", provider, tok_resp.status_code)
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
            logger.warning("Social Login %s Userinfo-Fehler (%s)", provider, info_resp.status_code)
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
