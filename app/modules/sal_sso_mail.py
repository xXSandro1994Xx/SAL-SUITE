"""SSO configuration storage and HTML email delivery (SMTP manual or linked SAL Mail)."""
import base64
import hashlib
import html
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List

from cryptography.fernet import Fernet, InvalidToken

SSO_SETTING_KEY = "sal.sso.config"
BACKEND_MAIL_SETTING_KEY = "sal.backend.mail_config"
MAIL_CONFIG_ACCOUNTS = Path("/mail-config/postfix-accounts.cf")

DEFAULT_BACKEND_MAIL_CONFIG: Dict[str, Any] = {
    "mail_mode": "sal_mail",  # "sal_mail" or "manual"
    "linked_mail_account": "",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_security": "starttls",
    "smtp_username": "",
    "smtp_password_enc": "",
    "smtp_from_name": "SAL Operation Suite",
    "smtp_from_email": "",
}


def load_backend_mail_config(db, Setting) -> Dict[str, Any]:
    cfg = dict(DEFAULT_BACKEND_MAIL_CONFIG)
    try:
        row = db.get(Setting, BACKEND_MAIL_SETTING_KEY)
        if row and row.value:
            stored = json.loads(row.value)
            if isinstance(stored, dict):
                cfg.update(stored)
    except Exception:
        pass
    return cfg


def save_backend_mail_config(db, Setting, cfg: Dict[str, Any]) -> None:
    payload = json.dumps(cfg, ensure_ascii=False)
    row = db.get(Setting, BACKEND_MAIL_SETTING_KEY)
    if row is None:
        db.add(Setting(key=BACKEND_MAIL_SETTING_KEY, value=payload))
    else:
        row.value = payload
    db.commit()

DEFAULT_SSO_CONFIG: Dict[str, Any] = {
    "allow_registration": False,
    "require_email_verification": True,
    "site_title": "SAL Account",
    "login_headline": "SAL Account",
    "login_subtitle": "Ein Login für alle SAL Plattformen",
    "login_footer_note": "Zentrale Anmeldung für Backend, Videos, Music, Social, Chat & Mail",
    "logo_filename": "",
    "mail_mode": "manual",  # "manual" or "sal_mail"
    "linked_mail_account": "",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_security": "starttls",  # "starttls" or "ssl"
    "smtp_username": "",
    "smtp_password_enc": "",
    "smtp_from_name": "SAL Account",
    "smtp_from_email": "",
    "legal_agb": "",
    "legal_datenschutz": "",
    "legal_impressum": "",
}


def _fernet(secret: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(("sal-sso-mail:" + secret).encode("utf-8")).digest())
    return Fernet(key)


def encrypt_secret(secret: str, value: str) -> str:
    if not value:
        return ""
    return _fernet(secret).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(secret: str, token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet(secret).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""


def load_sso_config(db, Setting) -> Dict[str, Any]:
    cfg = dict(DEFAULT_SSO_CONFIG)
    try:
        row = db.get(Setting, SSO_SETTING_KEY)
        if row and row.value:
            stored = json.loads(row.value)
            if isinstance(stored, dict):
                cfg.update(stored)
    except Exception:
        pass
    return cfg


def save_sso_config(db, Setting, cfg: Dict[str, Any]) -> None:
    payload = json.dumps(cfg, ensure_ascii=False)
    row = db.get(Setting, SSO_SETTING_KEY)
    if row is None:
        db.add(Setting(key=SSO_SETTING_KEY, value=payload))
    else:
        row.value = payload
    db.commit()


def list_sal_mail_accounts() -> List[str]:
    try:
        lines = MAIL_CONFIG_ACCOUNTS.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    return sorted({
        line.partition("|")[0].strip().lower()
        for line in lines
        if "|" in line and "@" in line.partition("|")[0] and not line.lstrip().startswith("#")
    })


def resolve_smtp_settings(cfg: Dict[str, Any], secret: str) -> Dict[str, Any]:
    mode = cfg.get("mail_mode") or "manual"
    password = decrypt_secret(secret, cfg.get("smtp_password_enc") or "")
    from_name = (cfg.get("smtp_from_name") or cfg.get("site_title") or "SAL Account").strip()

    if mode == "sal_mail":
        linked = (cfg.get("linked_mail_account") or "").strip().lower()
        host = (os.getenv("SAL_MAIL_SMTP_HOST") or os.getenv("SAL_MAIL_HOST") or "example.local").strip()
        port = int(os.getenv("SAL_MAIL_SMTP_PORT") or "587")
        security = (os.getenv("SAL_MAIL_SMTP_SECURITY") or "starttls").strip().lower()
        return {
            "host": host,
            "port": port,
            "security": "ssl" if security == "ssl" else "starttls",
            "username": linked,
            "password": password,
            "from_name": from_name,
            "from_email": linked,
        }

    host = (cfg.get("smtp_host") or os.getenv("SAL_SMTP_HOST") or "").strip()
    port = int(cfg.get("smtp_port") or os.getenv("SAL_SMTP_PORT") or 587)
    security = (cfg.get("smtp_security") or os.getenv("SAL_SMTP_SECURITY") or "starttls").strip().lower()
    username = (cfg.get("smtp_username") or os.getenv("SAL_SMTP_USERNAME") or "").strip()
    if not password:
        password = os.getenv("SAL_SMTP_PASSWORD") or ""
    from_email = (cfg.get("smtp_from_email") or os.getenv("SAL_SMTP_FROM") or username).strip()
    return {
        "host": host,
        "port": port,
        "security": "ssl" if security == "ssl" else "starttls",
        "username": username,
        "password": password,
        "from_name": from_name,
        "from_email": from_email,
    }


def render_branded_email(
    *,
    site_title: str,
    headline: str,
    intro: str,
    body_lines: List[str],
    cta_label: str = "",
    cta_url: str = "",
    footer_note: str = "",
    logo_url: str = "",
) -> tuple[str, str]:
    """Return (plain_text, html_body) for a beautifully designed SAL HTML email."""
    plain_parts = [headline, "", intro, ""] + body_lines
    if cta_label and cta_url:
        plain_parts += ["", f"{cta_label}: {cta_url}"]
    if footer_note:
        plain_parts += ["", "---", footer_note]
    plain_text = "\n".join(plain_parts)

    brand_block = (
        f'<img src="{html.escape(logo_url, quote=True)}" alt="{html.escape(site_title, quote=True)}" '
        f'style="max-height:44px;max-width:200px;display:block;border:0">'
        if logo_url
        else f'<div style="display:inline-block;padding:8px 14px;border-radius:10px;background:linear-gradient(135deg,#2563eb,#6366f1);color:#ffffff;font-weight:800;font-size:16px;letter-spacing:0.6px">{html.escape(site_title)}</div>'
    )
    paragraphs = "".join(
        f'<p style="margin:0 0 14px;color:#334155;font-size:15px;line-height:1.6">{html.escape(line)}</p>'
        for line in body_lines
    )
    cta_block = ""
    if cta_label and cta_url:
        cta_block = (
            f'<div style="margin:26px 0 22px;text-align:center">'
            f'<a href="{html.escape(cta_url, quote=True)}" '
            f'style="display:inline-block;padding:13px 28px;border-radius:10px;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:700;font-size:15px">'
            f'{html.escape(cta_label)}</a></div>'
            f'<p style="margin:0 0 8px;color:#64748b;font-size:12px;word-break:break-all">'
            f'Falls der Button nicht funktioniert, kopiere diesen Link in deinen Browser:<br>'
            f'<a href="{html.escape(cta_url, quote=True)}" style="color:#2563eb">{html.escape(cta_url)}</a></p>'
        )

    html_body = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#0b1120;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#0b1120;padding:32px 16px">
    <tr><td align="center">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;background:#ffffff;border-radius:16px;overflow:hidden;box-shadow:0 18px 48px rgba(0,0,0,0.35)">
        <tr>
          <td style="background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 100%);padding:26px 32px;text-align:left">
            {brand_block}
            <h1 style="margin:16px 0 0;color:#ffffff;font-size:22px;font-weight:700;line-height:1.3">{html.escape(headline)}</h1>
          </td>
        </tr>
        <tr>
          <td style="padding:28px 32px 24px">
            <p style="margin:0 0 16px;color:#0f172a;font-size:16px;font-weight:600;line-height:1.5">{html.escape(intro)}</p>
            {paragraphs}
            {cta_block}
          </td>
        </tr>
        <tr>
          <td style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:18px 32px;color:#64748b;font-size:12px;line-height:1.5">
            {html.escape(footer_note or site_title + ' · Automatische Systemnachricht')}
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body></html>"""
    return plain_text, html_body


def send_sso_email(
    cfg: Dict[str, Any],
    secret: str,
    to_email: str,
    subject: str,
    plain_text: str,
    html_body: str,
) -> None:
    smtp_cfg = resolve_smtp_settings(cfg, secret)
    if not smtp_cfg["host"] or not smtp_cfg["from_email"]:
        raise RuntimeError("SMTP-Server oder Absenderadresse ist nicht konfiguriert.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{smtp_cfg['from_name']} <{smtp_cfg['from_email']}>" if smtp_cfg["from_name"] else smtp_cfg["from_email"]
    msg["To"] = to_email
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    if os.getenv("SAL_MAIL_TLS_VERIFY", "true").strip().lower() in {"0", "false", "no"}:
        context = ssl._create_unverified_context()

    if smtp_cfg["security"] == "ssl":
        with smtplib.SMTP_SSL(smtp_cfg["host"], smtp_cfg["port"], timeout=20, context=context) as client:
            if smtp_cfg["username"] and smtp_cfg["password"]:
                client.login(smtp_cfg["username"], smtp_cfg["password"])
            client.send_message(msg)
    else:
        with smtplib.SMTP(smtp_cfg["host"], smtp_cfg["port"], timeout=20) as client:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
            if smtp_cfg["username"] and smtp_cfg["password"]:
                client.login(smtp_cfg["username"], smtp_cfg["password"])
            client.send_message(msg)
