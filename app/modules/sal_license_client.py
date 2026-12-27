# ==============================================================================
# SAL Suite - Lizenz-Client & Footer-Modul (Client-Seite)
# ------------------------------------------------------------------------------
# Zweck dieses Moduls:
#   - Rendert serverseitig den dezenten SAL-Suite-Standard-Footer (Community)
#     oder – bei gültiger Lizenz – ein eigenes White-Label-/Custom-Branding.
#   - Unterstützt kryptografisch signierte Lizenzschlüssel (Ed25519) inkl.
#     Offline-Verifikation, Domain-/Instanz-Bindung und Grace-Period.
#   - Prüft periodisch (und manuell) den Lizenzstatus gegen den zentralen
#     Lizenz-Server (Fail-Open: offline läuft die Instanz weiter).
#   - Ermöglicht direkte Lizenzbuchung über PayPal inkl. automatischer
#     Aktivierung des erhaltenen Lizenzschlüssels.
# ==============================================================================

import bcrypt
from datetime import datetime, timedelta, timezone
import hashlib
from html import escape as e
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlencode
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
import httpx

from modules.sal_license_crypto import (
    is_signed_license_key,
    verify_license_token,
)

LOGGER = logging.getLogger(__name__)

OFFICIAL_GITHUB_URL = "https://github.com/xXSandro1994Xx/SAL-SUITE/"
OFFICIAL_DONATE_URL = "https://www.paypal.com/donate/?hosted_button_id=GWA378XM5ZQDY"
DEFAULT_LICENSE_SERVER_URL = "https://sal-sys.de"

LICENSE_CLIENT_KEY = "sal.license.client.v1"
_CHECKIN_LOCK = threading.Lock()
_CHECKIN_THREAD_STARTED = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_expired(expires_at: str) -> bool:
    raw = (expires_at or "").strip()
    if not raw:
        return False
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= dt
    except Exception:
        return False


def _safe_url(raw: str) -> str:
    u = str(raw or "").strip()[:400]
    if not u:
        return ""
    if u.startswith(("https://", "http://", "/")):
        return u
    return ""


def _env_bool(name: str, default: bool = False) -> bool:
    val = (os.getenv(name) or "").strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


def _default_custom_footer_from_env() -> dict:
    return {
        "brand_name": (os.getenv("SAL_CUSTOM_FOOTER_BRAND") or "").strip()[:120],
        "text": (os.getenv("SAL_CUSTOM_FOOTER_TEXT") or "").strip()[:300],
        "brand_url": _safe_url(os.getenv("SAL_CUSTOM_FOOTER_URL") or ""),
        "imprint_url": _safe_url(os.getenv("SAL_CUSTOM_FOOTER_IMPRINT_URL") or ""),
        "privacy_url": _safe_url(os.getenv("SAL_CUSTOM_FOOTER_PRIVACY_URL") or ""),
    }


def get_effective_custom_footer(state: dict) -> dict:
    env_cfg = _default_custom_footer_from_env()
    saved = state.get("custom_footer") if isinstance(state.get("custom_footer"), dict) else {}
    return {
        "brand_name": str(saved.get("brand_name") or env_cfg["brand_name"]).strip()[:120],
        "text": str(saved.get("text") or env_cfg["text"]).strip()[:300],
        "brand_url": _safe_url(saved.get("brand_url") or env_cfg["brand_url"]),
        "imprint_url": _safe_url(saved.get("imprint_url") or env_cfg["imprint_url"]),
        "privacy_url": _safe_url(saved.get("privacy_url") or env_cfg["privacy_url"]),
    }


def load_license_state(db, Setting) -> dict:
    row = db.get(Setting, LICENSE_CLIENT_KEY)
    state = {
        "instance_id": "",
        "license_key": "",
        "license_public_key": "",
        "contact_email": "",
        "hide_footer_requested": _env_bool("SAL_HIDE_DEFAULT_FOOTER", False),
        "custom_footer": {},
        "licensed": False,
        "allow_hide_footer": False,
        "ui_profile": "auto",
        "license_status": "community",
        "holder_name": "",
        "in_grace_period": False,
        "grace_until": "",
        "paypal_checkout_enabled": False,
        "blocked": False,
        "block_reason": "",
        "security_maintenance": False,
        "min_safe_version": "",
        "security_message": "",
        "expires_at": "",
        "last_checkin_at": "",
        "last_status": "Noch nicht geprüft",
    }
    if row and row.value:
        try:
            loaded = json.loads(row.value)
            if isinstance(loaded, dict):
                for k in state:
                    if k in loaded:
                        state[k] = loaded[k]
                for extra_k in ("push_secret", "support_active", "support_active_until", "support_username", "support_code", "support_requested", "support_request_reason", "allow_admin_backend", "support_email", "announcement", "code_fingerprint", "git_commit"):
                    if extra_k in loaded:
                        state[extra_k] = loaded[extra_k]
        except Exception:
            pass
    if not state.get("instance_id"):
        state["instance_id"] = str(uuid.uuid4())
        save_license_state(db, Setting, state)
    return state


def save_license_state(db, Setting, state: dict) -> None:
    row = db.get(Setting, LICENSE_CLIENT_KEY)
    raw = json.dumps(state, ensure_ascii=False)
    if row:
        row.value = raw
    else:
        db.add(Setting(key=LICENSE_CLIENT_KEY, value=raw))
    db.commit()


def _effective_public_key(state: dict) -> str:
    return (os.getenv("SAL_LICENSE_PUBLIC_KEY") or str(state.get("license_public_key") or "")).strip()


def evaluate_license_state(state: dict) -> dict:
    """
    Evaluates the active license combining offline cryptographic signature checks
    (for SAL1 signed tokens) and cached server status (for legacy keys & revocations).
    """
    status = str(state.get("license_status") or "").strip().lower()
    if status == "revoked":
        return {
            "valid": False,
            "in_grace_period": False,
            "grace_until": "",
            "expires_at": str(state.get("expires_at") or ""),
            "holder_name": str(state.get("holder_name") or ""),
            "reason": "revoked",
        }

    raw_key = str(state.get("license_key") or "").strip()
    pub_key = _effective_public_key(state)
    if raw_key and is_signed_license_key(raw_key) and pub_key:
        res = verify_license_token(
            raw_key,
            pub_key,
            expected_domain=(os.getenv("SAL_PUBLIC_URL") or "").strip(),
            expected_instance_id=str(state.get("instance_id") or "").strip(),
        )
        return {
            "valid": bool(res.get("valid")),
            "in_grace_period": bool(res.get("in_grace_period")),
            "grace_until": str(res.get("grace_until") or ""),
            "expires_at": str(res.get("expires_at") or state.get("expires_at") or ""),
            "holder_name": str(res.get("holder") or state.get("holder_name") or ""),
            "reason": str(res.get("reason") or ""),
        }

    if not state.get("licensed"):
        return {
            "valid": False,
            "in_grace_period": False,
            "grace_until": "",
            "expires_at": str(state.get("expires_at") or ""),
            "holder_name": str(state.get("holder_name") or ""),
            "reason": "unlicensed",
        }
    if _is_expired(str(state.get("expires_at") or "")):
        return {
            "valid": False,
            "in_grace_period": False,
            "grace_until": "",
            "expires_at": str(state.get("expires_at") or ""),
            "holder_name": str(state.get("holder_name") or ""),
            "reason": "expired",
        }
    return {
        "valid": True,
        "in_grace_period": False,
        "grace_until": "",
        "expires_at": str(state.get("expires_at") or ""),
        "holder_name": str(state.get("holder_name") or ""),
        "reason": "ok",
    }


def is_license_valid(state: dict) -> bool:
    return bool(evaluate_license_state(state).get("valid"))


def should_show_default_footer(state: dict) -> bool:
    """Returns True when the default SAL Suite Community footer must be rendered."""
    if str(state.get("ui_profile") or "auto").strip().lower() == "standard":
        return True
    if not is_license_valid(state):
        return True
    if state.get("license_key") and is_signed_license_key(str(state.get("license_key"))):
        pass
    elif not state.get("allow_hide_footer"):
        return True
    hide_req = bool(state.get("hide_footer_requested")) or _env_bool("SAL_HIDE_DEFAULT_FOOTER", False)
    return not hide_req


def should_show_forced_footer(db, Setting) -> bool:
    """Compatibility helper: returns True when the standard SAL Suite footer is rendered."""
    try:
        state = load_license_state(db, Setting)
    except Exception:
        return True
    return should_show_default_footer(state)


def build_announcement_html(ann: dict | None, is_admin: bool = False) -> str:
    """Erzeugt den schmalen oberen Broadcast-Banner oder den fliegenden Button am linken Rand."""
    if not isinstance(ann, dict) or not ann.get("enabled") or not str(ann.get("message") or "").strip():
        return ""
    if str(ann.get("audience") or "all") == "admins" and not is_admin:
        return ""
    c_map = {
        "info": ("#1d4ed8", "#eff6ff", "#bfdbfe"),
        "warn": ("#92400e", "#fffbeb", "#fde68a"),
        "danger": ("#991b1b", "#fef2f2", "#fecaca"),
        "success": ("#166534", "#f0fdf4", "#bbf7d0"),
    }
    fg, bg, bd = c_map.get(str(ann.get("color") or "info"), c_map["info"])
    title = e(str(ann.get("title") or "Hinweis"))
    msg = e(str(ann.get("message") or ""))
    link_url = _safe_url(str(ann.get("link_url") or ""))
    link_label = e(str(ann.get("link_label") or "Mehr Infos"))
    lnk = f' <a href="{e(link_url)}" target="_blank" rel="noopener" style="color:{fg};font-weight:700;text-decoration:underline;margin-left:8px;">{link_label} &rarr;</a>' if link_url else ""
    if str(ann.get("style") or "banner") == "floating_left":
        return (
            f'<div id="salPushFloat" style="position:fixed;left:14px;bottom:22px;z-index:99999;font-family:system-ui,-apple-system,sans-serif;">'
            f'<button type="button" onclick="var c=document.getElementById(\'salPushFloatCard\');c.style.display=(c.style.display===\'block\'?\'none\':\'block\')" '
            f'style="background:{fg};color:#fff;border:0;border-radius:999px;padding:10px 15px;font-weight:700;font-size:13px;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,0.22);">&#128226; {title}</button>'
            f'<div id="salPushFloatCard" style="display:none;margin-top:8px;max-width:320px;background:{bg};color:{fg};border:1px solid {bd};border-radius:12px;padding:12px 14px;box-shadow:0 12px 28px rgba(0,0,0,0.18);font-size:13px;">'
            f'<strong>{title}</strong><div style="margin-top:4px;">{msg}{lnk}</div></div></div>'
        )
    return (
        f'<div id="salPushBanner" style="position:sticky;top:0;z-index:99998;background:{bg};color:{fg};border-bottom:1px solid {bd};'
        f'padding:8px 16px;font-family:system-ui,-apple-system,sans-serif;font-size:13px;display:flex;justify-content:center;'
        f'align-items:center;gap:8px;flex-wrap:wrap;text-align:center;">'
        f'<strong>&#128226; {title}:</strong><span>{msg}{lnk}</span></div>'
    )


def build_custom_footer_html(custom_cfg: dict | None) -> str:
    """Renders the server-side White-Label / Custom Footer when configured (or empty string)."""
    cfg = custom_cfg if isinstance(custom_cfg, dict) else {}
    brand = str(cfg.get("brand_name") or "").strip()
    text = str(cfg.get("text") or "").strip()
    brand_url = _safe_url(str(cfg.get("brand_url") or ""))
    imprint_url = _safe_url(str(cfg.get("imprint_url") or ""))
    privacy_url = _safe_url(str(cfg.get("privacy_url") or ""))

    parts: list[str] = []
    if brand:
        if brand_url:
            parts.append(
                f'<a href="{e(brand_url)}" target="_blank" rel="noopener noreferrer" '
                f'style="color:inherit;font-weight:700;text-decoration:none">{e(brand)}</a>'
            )
        else:
            parts.append(f'<strong>{e(brand)}</strong>')
    if text:
        parts.append(f'<span>{e(text)}</span>')
    if imprint_url:
        parts.append(
            f'<a href="{e(imprint_url)}" target="_blank" rel="noopener noreferrer" '
            'style="color:inherit;text-decoration:underline;opacity:.85">Impressum</a>'
        )
    if privacy_url:
        parts.append(
            f'<a href="{e(privacy_url)}" target="_blank" rel="noopener noreferrer" '
            'style="color:inherit;text-decoration:underline;opacity:.85">Datenschutz</a>'
        )
    if not parts:
        return ""
    return (
        '<div class="sal-official-footer sal-custom-footer" style="margin-top:16px;padding:12px 16px;'
        'border-top:1px solid rgba(148,163,184,0.22);display:flex;flex-wrap:wrap;gap:10px 18px;'
        'align-items:center;justify-content:center;font-size:12.5px;color:#64748b">'
        + "".join(parts)
        + '</div>'
    )


def build_forced_footer_html(show_footer: bool = True, custom_footer: dict | None = None) -> str:
    """
    Server-side footer renderer.
    - When `show_footer` is True: renders the subtle SAL Suite Community footer.
    - When `show_footer` is False: renders the configured White-Label / Custom footer
      (or returns empty string if none is configured; never hidden via CSS).
    """
    if not show_footer:
        return build_custom_footer_html(custom_footer)
    ver = e(read_suite_version())
    return (
        '<div class="sal-official-footer" style="margin-top:16px;padding:12px 16px;border-top:1px solid rgba(148,163,184,0.28);'
        'display:flex;flex-wrap:wrap;gap:12px 18px;align-items:center;justify-content:center;font-size:12.5px;color:#64748b">'
        f'<span>Powered by <strong>SAL Suite</strong> <span style="opacity:.85;">v{ver}</span></span>'
        f'<a href="{OFFICIAL_GITHUB_URL}" target="_blank" rel="noopener noreferrer" '
        'style="color:#2563eb;font-weight:700;text-decoration:none">💻 GitHub (SAL-SUITE)</a>'
        f'<a href="{OFFICIAL_DONATE_URL}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-flex;align-items:center;gap:5px;padding:5px 11px;border-radius:999px;'
        'background:#0070ba;color:#fff;font-weight:700;text-decoration:none">❤️ Spenden (PayPal)</a>'
        '</div>'
    )


def render_footer_for_state(state: dict) -> tuple[bool, str]:
    """Returns (default_footer_shown, rendered_footer_html)."""
    show_default = should_show_default_footer(state)
    custom_cfg = get_effective_custom_footer(state)
    return show_default, build_forced_footer_html(show_default, custom_cfg)


def render_forced_footer_html(db, Setting) -> str:
    try:
        state = load_license_state(db, Setting)
    except Exception:
        return build_forced_footer_html(True)
    _, html_out = render_footer_for_state(state)
    return html_out


def read_suite_version(fallback: str = "2.0.0") -> str:
    """Liest die zentrale Versionsnummer live aus der VERSION-Datei."""
    for cand in ("/workspace/VERSION", "/stack-root/VERSION", "/app/VERSION"):
        try:
            p = Path(cand)
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip().lstrip("vV")
                if val:
                    return val[:32]
        except Exception:
            continue
    return fallback


def compute_code_integrity() -> dict:
    """Erzeugt einen SHA-256 Code-Fingerprint der Kern-Dateien sowie den aktuellen Git-Commit-Hash."""
    h = hashlib.sha256()
    for fpath in ("/app/main.py", "/app/modules/sal_license_client.py"):
        try:
            p = Path(fpath)
            if p.is_file():
                h.update(p.read_bytes())
        except Exception:
            pass
    git_commit = ""
    for gdir in ("/stack-root/.git", "/workspace/.git", "/app/.git"):
        try:
            head = Path(gdir) / "HEAD"
            if head.is_file():
                ref = head.read_text(encoding="utf-8").strip()
                if ref.startswith("ref: "):
                    ref_file = Path(gdir) / ref[5:].strip()
                    if ref_file.is_file():
                        git_commit = ref_file.read_text(encoding="utf-8").strip()[:40]
                else:
                    git_commit = ref[:40]
                if git_commit:
                    break
        except Exception:
            continue
    return {
        "version": read_suite_version(),
        "code_fingerprint": h.hexdigest()[:24],
        "git_commit": git_commit,
    }


def _apply_offline_verification_to_state(state: dict) -> dict:
    ev = evaluate_license_state(state)
    state["in_grace_period"] = bool(ev.get("in_grace_period"))
    state["grace_until"] = str(ev.get("grace_until") or "")
    if ev.get("expires_at"):
        state["expires_at"] = str(ev["expires_at"])
    if ev.get("holder_name"):
        state["holder_name"] = str(ev["holder_name"])
    if ev.get("valid"):
        state["licensed"] = True
        state["allow_hide_footer"] = True
    return state


def checkin_with_license_server(db, Setting, app_version: str = "") -> dict:
    """Meldet die Instanz beim Lizenz-Server an (Fail-Open: offline bleibt alles lauffähig)."""
    if not _CHECKIN_LOCK.acquire(blocking=False):
        return load_license_state(db, Setting)
    try:
        integrity = compute_code_integrity()
        effective_version = integrity["version"] or app_version or "2.0.0"
        state = load_license_state(db, Setting)
        state["code_fingerprint"] = integrity["code_fingerprint"]
        state["git_commit"] = integrity["git_commit"]

        if os.getenv("SAL_LICENSE_SERVER_ENABLED", "").strip().lower() == "true":
            state["licensed"] = True
            state["allow_hide_footer"] = True
            state["ui_profile"] = "auto"
            state["license_status"] = "active"
            state["blocked"] = False
            state["last_status"] = "Lokaler Lizenz-Server (Hauptinstanz)"
            state["last_checkin_at"] = _now_iso()
            save_license_state(db, Setting, state)
            return state

        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        if not state.get("push_secret"):
            state["push_secret"] = secrets.token_hex(24)
            save_license_state(db, Setting, state)
        payload = {
            "instance_id": state["instance_id"],
            "public_url": (os.getenv("SAL_PUBLIC_URL") or "").strip(),
            "netbios_name": (os.getenv("SAL_NETBIOS_NAME") or "SAL-SUITE").strip(),
            "version": effective_version,
            "code_fingerprint": integrity["code_fingerprint"],
            "git_commit": integrity["git_commit"],
            "license_key": (state.get("license_key") or "").strip(),
            "contact_email": (state.get("contact_email") or "").strip(),
            "push_secret": state["push_secret"],
            "support_active": bool(state.get("support_active") and not _is_expired(str(state.get("support_active_until") or ""))),
            "support_active_until": str(state.get("support_active_until") or ""),
            "support_username": str(state.get("support_username") or ""),
            "support_code": str(state.get("support_code") or ""),
        }
        try:
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                resp = client.post(
                    f"{server_base}/api/license/v1/checkin",
                    json=payload,
                    headers={"Accept": "application/json"},
                )
            if resp.status_code == 200:
                data = resp.json()
                state["licensed"] = bool(data.get("licensed"))
                state["allow_hide_footer"] = bool(data.get("allow_hide_footer"))
                if data.get("ui_profile") in {"auto", "standard"}:
                    state["ui_profile"] = str(data["ui_profile"])
                if data.get("license_status"):
                    state["license_status"] = str(data["license_status"])[:24]
                if data.get("holder_name"):
                    state["holder_name"] = str(data["holder_name"])[:120]
                if data.get("license_public_key"):
                    state["license_public_key"] = str(data["license_public_key"])[:256]
                if "paypal_checkout_enabled" in data:
                    state["paypal_checkout_enabled"] = bool(data["paypal_checkout_enabled"])
                state["blocked"] = bool(data.get("blocked"))
                state["block_reason"] = str(data.get("block_reason") or "")[:300]
                if "allow_admin_backend" in data:
                    state["allow_admin_backend"] = bool(data.get("allow_admin_backend"))
                if data.get("support_email"):
                    state["support_email"] = str(data.get("support_email"))[:200]
                state["security_maintenance"] = bool(data.get("security_maintenance"))
                state["min_safe_version"] = str(data.get("min_safe_version") or "")[:32]
                state["security_message"] = str(data.get("security_message") or "")[:500]
                state["expires_at"] = str(data.get("expires_at") or "")[:64]
                if isinstance(data.get("announcement"), dict):
                    state["announcement"] = data["announcement"]
                if isinstance(data.get("global_news"), list):
                    try:
                        from modules.sal_news_hub import save_received_global_news
                        save_received_global_news(db, Setting, data["global_news"])
                    except Exception:
                        pass
                if "support_requested" in data:
                    state["support_requested"] = bool(data.get("support_requested"))
                    state["support_request_reason"] = str(data.get("support_request_reason") or "")[:300]
                _apply_offline_verification_to_state(state)
                state["last_checkin_at"] = _now_iso()
                state["last_status"] = "Verbunden mit Lizenz-Server"
                save_license_state(db, Setting, state)
            else:
                _apply_offline_verification_to_state(state)
                state["last_status"] = f"Lizenz-Server antwortete mit HTTP {resp.status_code} (Offline-Cache aktiv)"
                save_license_state(db, Setting, state)
        except Exception:
            _apply_offline_verification_to_state(state)
            state["last_status"] = "Lizenz-Server aktuell nicht erreichbar (Offline-Betrieb aktiv)"
            save_license_state(db, Setting, state)
        return state
    finally:
        _CHECKIN_LOCK.release()


def install_license_client(
    app,
    SessionLocal,
    get_db,
    current_user,
    portal_page,
    Setting,
    is_primary_admin_fn,
    app_version: str = "1.0",
):
    def primary_admin(request: Request, db=Depends(get_db)):
        user = current_user(request, db)
        if not user or not is_primary_admin_fn(db, Setting, user):
            raise HTTPException(403, "Kein Zugriff auf die Lizenzverwaltung.")
        return user

    @app.get("/internal/license/footer")
    def internal_license_footer(platform: str = "", db=Depends(get_db)):
        state = load_license_state(db, Setting)
        ev = evaluate_license_state(state)
        show_default, footer_html = render_footer_for_state(state)
        raw_key = str(state.get("license_key") or "").strip()
        masked_key = (raw_key[:10] + "****" + raw_key[-4:]) if len(raw_key) > 16 else raw_key
        last_status = str(state.get("last_status") or "").strip()
        last_at = str(state.get("last_checkin_at") or "").strip()
        server_url = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        is_ok = bool(last_at and ("Verbunden" in last_status or "Hauptinstanz" in last_status))
        ann_html = build_announcement_html(state.get("announcement"), is_admin=False)
        news_widget_html = ""
        try:
            collect_fn = getattr(app.state, "sal_collect_news_feed", None)
            if callable(collect_fn):
                from modules.sal_news_hub import build_platform_news_widget_html
                news_items = collect_fn(db, platform=platform, limit=15)
                news_widget_html = build_platform_news_widget_html(news_items)
        except Exception:
            pass
        combined_html = footer_html + ann_html + news_widget_html
        return JSONResponse(
            {
                "show_footer": bool(combined_html.strip()),
                "default_footer_active": show_default,
                "custom_footer_active": (not show_default) and bool(footer_html.strip()),
                "custom_footer": get_effective_custom_footer(state),
                "hide_footer_requested": bool(state.get("hide_footer_requested")),
                "github_url": OFFICIAL_GITHUB_URL,
                "donate_url": OFFICIAL_DONATE_URL,
                "blocked": bool(state.get("blocked")),
                "block_reason": str(state.get("block_reason") or ""),
                "allow_admin_backend": bool(state.get("allow_admin_backend", True)),
                "support_email": str(state.get("support_email") or "info@sal-sys.de"),
                "security_maintenance": bool(state.get("security_maintenance")),
                "min_safe_version": str(state.get("min_safe_version") or ""),
                "security_message": str(state.get("security_message") or ""),
                "licensed": bool(ev.get("valid")),
                "license_valid": bool(ev.get("valid")),
                "license_status": str(state.get("license_status") or ("active" if ev.get("valid") else "community")),
                "in_grace_period": bool(ev.get("in_grace_period")),
                "grace_until": str(ev.get("grace_until") or ""),
                "paypal_checkout_enabled": bool(state.get("paypal_checkout_enabled")),
                "license_key_masked": masked_key,
                "holder_name": str(ev.get("holder_name") or state.get("holder_name") or ""),
                "expires_at": str(ev.get("expires_at") or state.get("expires_at") or ""),
                "contact_email": str(state.get("contact_email") or ""),
                "last_checkin_ok": is_ok,
                "last_checkin_at": last_at,
                "last_error": "" if is_ok else last_status,
                "last_status": last_status,
                "server_url": server_url,
                "app_version": read_suite_version(app_version or "2.0.0"),
                "update_available": bool(state.get("security_maintenance")),
                "announcement": state.get("announcement") or {},
                "announcement_html": ann_html,
                "announcement_html_admin": build_announcement_html(state.get("announcement"), is_admin=True),
                "support_requested": bool(state.get("support_requested")),
                "support_request_reason": str(state.get("support_request_reason") or ""),
                "support_active": bool(state.get("support_active") and not _is_expired(str(state.get("support_active_until") or ""))),
                "support_active_until": str(state.get("support_active_until") or ""),
                "support_username": str(state.get("support_username") or ""),
                "support_code": str(state.get("support_code") or ""),
                "html": combined_html,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/internal/license/save")
    async def internal_license_save(request: Request, db=Depends(get_db)):
        """Speichert Lizenzschlüssel, Custom-Footer & E-Mail direkt über SAL Backend (nur Port 8081)."""
        payload = await request.json()
        state = load_license_state(db, Setting)
        if "license_key" in payload:
            new_key = str(payload.get("license_key") or "").strip()[:512]
            if new_key != state.get("license_key"):
                state["license_status"] = "community"
            state["license_key"] = new_key
        if "contact_email" in payload:
            state["contact_email"] = str(payload.get("contact_email") or "").strip()[:254]
        if "hide_footer_requested" in payload:
            state["hide_footer_requested"] = bool(payload.get("hide_footer_requested"))
        if isinstance(payload.get("custom_footer"), dict):
            cf = payload["custom_footer"]
            state["custom_footer"] = {
                "brand_name": str(cf.get("brand_name") or "").strip()[:120],
                "text": str(cf.get("text") or "").strip()[:300],
                "brand_url": _safe_url(cf.get("brand_url") or ""),
                "imprint_url": _safe_url(cf.get("imprint_url") or ""),
                "privacy_url": _safe_url(cf.get("privacy_url") or ""),
            }
        _apply_offline_verification_to_state(state)
        save_license_state(db, Setting, state)
        state = checkin_with_license_server(db, Setting, app_version=app_version)
        last_status = str(state.get("last_status") or "")
        is_ok = "Verbunden" in last_status or "Hauptinstanz" in last_status or is_license_valid(state)
        return JSONResponse({
            "ok": is_ok,
            "last_error": "" if is_ok else last_status,
            "last_status": last_status,
            "licensed": is_license_valid(state),
        })

    @app.post("/internal/license/checkout/start")
    async def internal_license_checkout_start(request: Request, db=Depends(get_db)):
        """Startet eine PayPal-Lizenzbuchung am zentralen Lizenz-Server."""
        payload = await request.json()
        state = load_license_state(db, Setting)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        pub_url = (os.getenv("SAL_PUBLIC_URL") or "").strip().rstrip("/")
        return_url = str(payload.get("return_url") or (f"{pub_url}/SALBackend/license-status/paypal-return" if pub_url else "")).strip()
        cancel_url = str(payload.get("cancel_url") or (f"{pub_url}/SALBackend/license-status" if pub_url else return_url)).strip()
        try:
            with httpx.Client(timeout=10.0, trust_env=False) as client:
                r = client.post(
                    f"{server_base}/api/license/v1/checkout/create",
                    json={
                        "instance_id": state["instance_id"],
                        "public_url": pub_url,
                        "contact_email": str(state.get("contact_email") or ""),
                        "return_url": return_url,
                        "cancel_url": cancel_url,
                    },
                    headers={"Accept": "application/json"},
                )
            if r.status_code == 200:
                return JSONResponse(r.json())
            return JSONResponse({"ok": False, "error": f"Checkout-Fehler (HTTP {r.status_code})"}, status_code=502)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @app.post("/internal/license/checkout/complete")
    async def internal_license_checkout_complete(request: Request, db=Depends(get_db)):
        """Schließt eine PayPal-Bestellung ab und aktiviert den erhaltenen Lizenzschlüssel automatisch."""
        payload = await request.json()
        order_id = str(payload.get("order_id") or "").strip()[:128]
        if not order_id:
            return JSONResponse({"ok": False, "error": "order_id fehlt."}, status_code=422)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        try:
            with httpx.Client(timeout=12.0, trust_env=False) as client:
                r = client.post(
                    f"{server_base}/api/license/v1/checkout/capture",
                    json={"order_id": order_id},
                    headers={"Accept": "application/json"},
                )
            if r.status_code != 200:
                return JSONResponse({"ok": False, "error": f"Zahlungsbestätigung fehlgeschlagen (HTTP {r.status_code})"}, status_code=502)
            data = r.json()
            new_key = str(data.get("license_key") or "").strip()
            if not new_key:
                return JSONResponse({"ok": False, "error": "Kein Lizenzschlüssel erhalten."}, status_code=502)
            state = load_license_state(db, Setting)
            state["license_key"] = new_key[:512]
            if data.get("license_public_key"):
                state["license_public_key"] = str(data["license_public_key"])[:256]
            if data.get("expires_at"):
                state["expires_at"] = str(data["expires_at"])[:64]
            if data.get("holder_name"):
                state["holder_name"] = str(data["holder_name"])[:120]
            state["licensed"] = True
            state["allow_hide_footer"] = True
            state["license_status"] = "active"
            state["hide_footer_requested"] = True
            _apply_offline_verification_to_state(state)
            save_license_state(db, Setting, state)
            return JSONResponse({
                "ok": True,
                "license_id": str(data.get("license_id") or ""),
                "expires_at": state.get("expires_at") or "",
            })
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @app.get("/api/license/v1/ping")
    def license_client_ping():
        return {"ok": True, "service": "sal-license-client", "version": read_suite_version()}

    @app.post("/api/license/v1/push")
    async def receive_license_push(request: Request, db=Depends(get_db)):
        """Empfängt Sofort-Updates (Lizenzaktivierung, Sperre, Wartung, Broadcast-Banner) direkt vom Lizenz-Server."""
        state = load_license_state(db, Setting)
        expected = str(state.get("push_secret") or "").strip()
        provided = (request.headers.get("x-sal-push-secret") or "").strip()
        if not expected or not hmac.compare_digest(expected, provided):
            raise HTTPException(403, "Ungültiges Push-Token.")
        payload = await request.json()
        if payload.get("ping"):
            return {"ok": True, "pong": True, "version": read_suite_version()}
        for k in ("blocked", "security_maintenance", "allow_admin_backend", "licensed", "allow_hide_footer"):
            if k in payload:
                state[k] = bool(payload[k])
        if payload.get("ui_profile") in {"auto", "standard"}:
            state["ui_profile"] = str(payload["ui_profile"])
        if payload.get("license_status"):
            state["license_status"] = str(payload["license_status"])[:24]
        if payload.get("license_public_key"):
            state["license_public_key"] = str(payload["license_public_key"])[:256]
        if payload.get("activate_license_key"):
            state["license_key"] = str(payload["activate_license_key"]).strip()[:512]
            state["licensed"] = True
            state["allow_hide_footer"] = True
            state["license_status"] = "active"
            state["hide_footer_requested"] = True
        for k, maxlen in (
            ("block_reason", 300),
            ("min_safe_version", 32),
            ("security_message", 500),
            ("support_email", 200),
            ("expires_at", 64),
            ("holder_name", 120),
        ):
            if k in payload:
                state[k] = str(payload[k] or "")[:maxlen]
        if isinstance(payload.get("announcement"), dict):
            state["announcement"] = payload["announcement"]
        if "support_requested" in payload:
            state["support_requested"] = bool(payload.get("support_requested"))
            state["support_request_reason"] = str(payload.get("support_request_reason") or "")[:300]
        _apply_offline_verification_to_state(state)
        state["last_checkin_at"] = _now_iso()
        state["last_status"] = "Verbunden mit Lizenz-Server (Live-Push erhalten)"
        save_license_state(db, Setting, state)
        return JSONResponse({"ok": True})

    @app.post("/internal/license/support/grant")
    async def internal_support_grant(request: Request, db=Depends(get_db)):
        """Erstellt NUR nach ausdrücklicher Zustimmung des lokalen Admins einen zeitlich begrenzten Support-Account."""
        payload = await request.json()
        minutes = max(15, min(240, int(payload.get("minutes") or 60)))
        support_user = "sal-support"
        support_pass = "SUP-" + secrets.token_hex(4).upper() + "-" + secrets.token_hex(3).upper()
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        pw_hash = bcrypt.hashpw(support_pass.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        try:
            from main import User
            u = db.query(User).filter_by(username=support_user).first()
            if u:
                u.password_hash = pw_hash
                u.role = "admin"
            else:
                db.add(User(username=support_user, password_hash=pw_hash, role="admin"))
            db.commit()
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        state = load_license_state(db, Setting)
        state["support_requested"] = False
        state["support_active"] = True
        state["support_active_until"] = expires_at
        state["support_username"] = support_user
        state["support_code"] = support_pass
        save_license_state(db, Setting, state)
        checkin_with_license_server(db, Setting, app_version=app_version)
        return JSONResponse({"ok": True, "username": support_user, "code": support_pass, "expires_at": expires_at})

    _BACKEND_POLICY_CACHE = {"ts": 0.0, "data": {}}

    def _get_backend_policy() -> dict:
        now_t = time.time()
        if now_t - _BACKEND_POLICY_CACHE["ts"] < 15.0:
            return _BACKEND_POLICY_CACHE["data"]
        try:
            with httpx.Client(timeout=0.5, trust_env=False) as client:
                r = client.get("http://sal-backend:8000/internal/backend/policy")
                if r.status_code == 200:
                    _BACKEND_POLICY_CACHE["data"] = r.json()
                    _BACKEND_POLICY_CACHE["ts"] = now_t
                    return _BACKEND_POLICY_CACHE["data"]
        except Exception:
            pass
        _BACKEND_POLICY_CACHE["ts"] = now_t
        return _BACKEND_POLICY_CACHE["data"]

    _NO_CACHE_HEADERS = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
        "Clear-Site-Data": '"cache"',
    }
    _SW_UNREGISTER_JS = (
        "<script>"
        "try{if('serviceWorker' in navigator){navigator.serviceWorker.getRegistrations().then(function(rs){rs.forEach(function(r){r.unregister();});});}"
        "if('caches' in window){caches.keys().then(function(ks){ks.forEach(function(k){caches.delete(k);});});}}catch(e){}"
        "</script>"
    )

    @app.get("/internal/license/gate")
    def internal_license_gate(request: Request, db=Depends(get_db)):
        """Zentrales Nginx auth_request Gate für ALLE Plattformen."""
        orig_uri = (request.headers.get("x-original-uri") or request.query_params.get("uri") or "/").strip()
        orig_host = (request.headers.get("x-original-host") or "").split(":", 1)[0].strip().lower()
        if orig_uri.startswith(("/api/license/", "/internal/", "/static/", "/login", "/logout", "/sso/", "/agency/backend-login", "/agency/artist-login")):
            return Response(status_code=204)
        is_backend_req = orig_uri.startswith(("/SALBackend", "/agency/license")) or orig_host.startswith("backend.")
        state = load_license_state(db, Setting)
        if state.get("blocked"):
            if is_backend_req and bool(state.get("allow_admin_backend", True)):
                return Response(status_code=204)
            return Response(status_code=403)
        if state.get("security_maintenance"):
            if is_backend_req:
                return Response(status_code=204)
            return Response(status_code=403)
        bpol = _get_backend_policy()
        maint = bpol.get("maintenance") or {}
        if not is_backend_req:
            if maint.get("enabled_all"):
                return Response(status_code=403)
            pflags = maint.get("platforms") or {}
            checks = [
                ("videos", orig_uri.startswith("/SALVideos") or orig_host.startswith("videos.")),
                ("music", orig_uri.startswith("/SALMUSIC") or orig_host.startswith("music.")),
                ("social", orig_uri.startswith("/SALSocial") or orig_host.startswith("social.")),
                ("chat", orig_uri.startswith("/SALChat") or orig_host.startswith("chat.")),
                ("cloud", orig_uri.startswith(("/SALCloud", "/Cloud")) or orig_host.startswith("cloud.")),
                ("pictures", orig_uri.startswith(("/SALPhotos", "/SALPictures")) or orig_host.startswith(("photos.", "pictures."))),
                ("artist", orig_uri.startswith("/SALArtist") or orig_host.startswith("artist.")),
            ]
            for pkey, matched in checks:
                if matched and pflags.get(pkey):
                    return Response(status_code=403)
        return Response(status_code=204)

    @app.get("/internal/license/gate-page")
    def internal_license_gate_page(db=Depends(get_db)):
        state = load_license_state(db, Setting)
        if state.get("blocked"):
            return internal_license_blocked_page(db=db)
        return internal_license_maintenance_page(db=db)

    @app.get("/internal/license/blocked-page")
    def internal_license_blocked_page(db=Depends(get_db)):
        state = load_license_state(db, Setting)
        reason = e(str(state.get("block_reason") or "Diese SAL-Suite-Instanz wurde gesperrt."))
        allow_be = bool(state.get("allow_admin_backend", True))
        sup_mail = e(str(state.get("support_email") or "info@sal-sys.de"))
        action_html = (
            "<p style='margin-top:16px'><a href='/SALBackend/license-status' style='display:inline-block;padding:10px 18px;background:#2563eb;color:#fff;border-radius:10px;text-decoration:none;font-weight:700'>💬 Zum Admin-Backend &amp; Support-Chat &rarr;</a></p>"
            if allow_be else
            f"<p style='margin-top:16px;color:#cbd5e1;font-size:14px'>Bei Fragen wende dich bitte per E-Mail an: <a href='mailto:{sup_mail}' style='color:#60a5fa;font-weight:700'>{sup_mail}</a></p>"
        )
        return HTMLResponse(
            f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Instanz gesperrt · SAL Suite</title></head>"
            f"<body style='font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#f8fafc;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px'>"
            f"<div style='max-width:540px;width:100%;background:#1e293b;border:1px solid #ef4444;border-radius:16px;padding:30px;text-align:center;box-shadow:0 20px 50px rgba(0,0,0,.45)'>"
            f"<div style='font-size:48px;margin-bottom:8px'>&#128683;</div>"
            f"<h1 style='margin:0 0 10px;color:#fca5a5'>SAL Suite Instanz gesperrt</h1>"
            f"<p style='line-height:1.6;color:#e2e8f0'>{reason}</p>"
            f"<p style='font-size:12.5px;color:#94a3b8'>Instanz-ID: <code>{e(str(state.get('instance_id') or ''))}</code></p>"
            f"{action_html}</div>{_SW_UNREGISTER_JS}</body></html>",
            status_code=403,
            headers=_NO_CACHE_HEADERS,
        )

    @app.get("/internal/license/maintenance-page")
    def internal_license_maintenance_page(db=Depends(get_db)):
        state = load_license_state(db, Setting)
        if state.get("security_maintenance"):
            title = "🛠️ Sicherheits-Wartungsmodus aktiv"
            msg = e(str(state.get("security_message") or "Aus Sicherheitsgründen wurde diese veraltete Instanz automatisch in den Wartungsmodus versetzt. Bitte führe ./update.sh aus."))
        else:
            bpol = _get_backend_policy()
            title = "🛠️ Wartungsmodus aktiv"
            msg = e(str((bpol.get("maintenance") or {}).get("message") or "Geplante Wartungsarbeiten aktiv. Wir sind in Kürze wieder für dich da."))
        return HTMLResponse(
            f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Wartungsmodus · SAL Suite</title></head>"
            f"<body style='font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#f8fafc;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px'>"
            f"<div style='max-width:560px;width:100%;background:#1e293b;border:1px solid #f59e0b;border-radius:16px;padding:30px;text-align:center;box-shadow:0 20px 50px rgba(0,0,0,.45)'>"
            f"<h1 style='margin:0 0 12px;color:#fcd34d'>{title}</h1>"
            f"<p style='line-height:1.6;color:#e2e8f0'>{msg}</p>"
            f"<p style='margin-top:18px;font-size:13px'><a href='/SALBackend/maintenance' style='color:#60a5fa;font-weight:700'>Admin-Login (SAL Backend) &rarr;</a></p>"
            f"</div>{_SW_UNREGISTER_JS}</body></html>",
            status_code=503,
            headers=_NO_CACHE_HEADERS,
        )

    @app.get("/internal/license/support-chat")
    def internal_support_chat_get(db=Depends(get_db)):
        state = load_license_state(db, Setting)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        try:
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                r = client.get(
                    f"{server_base}/api/license/v1/support-chat",
                    params={"instance_id": state["instance_id"]},
                    headers={"X-SAL-Push-Secret": str(state.get("push_secret") or "")},
                )
                if r.status_code == 200:
                    return JSONResponse(r.json())
        except Exception:
            pass
        return JSONResponse({"ok": False, "messages": []})

    @app.post("/internal/license/support-chat")
    async def internal_support_chat_post(request: Request, db=Depends(get_db)):
        payload = await request.json()
        msg = str(payload.get("message") or "").strip()[:2000]
        state = load_license_state(db, Setting)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        try:
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                r = client.post(
                    f"{server_base}/api/license/v1/support-chat",
                    json={"instance_id": state["instance_id"], "message": msg},
                    headers={"X-SAL-Push-Secret": str(state.get("push_secret") or "")},
                )
                if r.status_code < 400:
                    return JSONResponse({"ok": True})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)
        return JSONResponse({"ok": False}, status_code=502)

    @app.post("/internal/license/support/revoke")
    def internal_support_revoke(db=Depends(get_db)):
        """Beendet den temporären Support-Zugang sofort und entfernt das Support-Konto."""
        state = load_license_state(db, Setting)
        support_user = str(state.get("support_username") or "sal-support")
        try:
            from main import User
            u = db.query(User).filter_by(username=support_user).first()
            if u:
                db.delete(u)
                db.commit()
        except Exception:
            pass
        state["support_requested"] = False
        state["support_request_reason"] = ""
        state["support_active"] = False
        state["support_active_until"] = ""
        state["support_username"] = ""
        state["support_code"] = ""
        save_license_state(db, Setting, state)
        checkin_with_license_server(db, Setting, app_version=app_version)
        return JSONResponse({"ok": True})

    @app.post("/internal/license/checkin")
    def internal_license_checkin(db=Depends(get_db)):
        """Löst sofortigen Check-in direkt aus SAL Backend aus (nur Port 8081)."""
        state = checkin_with_license_server(db, Setting, app_version=app_version)
        last_status = str(state.get("last_status") or "")
        is_ok = "Verbunden" in last_status or "Hauptinstanz" in last_status
        return JSONResponse({"ok": is_ok, "last_error": "" if is_ok else last_status, "last_status": last_status, "last_checkin_at": state.get("last_checkin_at", "")})

    @app.get("/agency/license")
    def license_client_page(notice: str = "", db=Depends(get_db), user=Depends(primary_admin)):
        state = load_license_state(db, Setting)
        ev = evaluate_license_state(state)
        valid = bool(ev.get("valid"))
        show_default = should_show_default_footer(state)
        custom_cfg = get_effective_custom_footer(state)

        if state.get("blocked"):
            badge = '<span class="badge bg-prio">🚫 Instanz gesperrt</span>'
        elif valid and ev.get("in_grace_period"):
            badge = '<span class="badge bg-amber">⏳ Lizenz in Kulanzzeit (bitte verlängern)</span>'
        elif valid:
            badge = '<span class="badge bg-green">✅ Gültige Lizenz aktiv</span>'
        elif state.get("license_status") == "revoked":
            badge = '<span class="badge bg-prio">❌ Lizenz widerrufen / ungültig</span>'
        elif state.get("expires_at") and _is_expired(str(state.get("expires_at") or "")):
            badge = '<span class="badge bg-amber">⏳ Lizenz abgelaufen</span>'
        else:
            badge = '<span class="badge bg-slate">🆓 Community (Standard-Footer aktiv)</span>'

        footer_state_lbl = (
            "Standard-Footer aktiv"
            if show_default
            else ("Eigenes White-Label-Branding aktiv" if build_custom_footer_html(custom_cfg) else "Standard-Footer ausgeblendet")
        )
        paypal_btn = (
            '<form method="post" action="/agency/license/paypal/start" style="margin-top:10px">'
            '<button type="submit" style="background:#0070ba;color:#fff">💳 White-Label-Lizenz über PayPal buchen</button>'
            '</form>'
            if state.get("paypal_checkout_enabled")
            else ""
        )

        body = f'''
        <div style="display:grid;gap:16px">
          <div style="padding:14px 16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px">
            <h2 style="margin:0 0 8px">📜 Aktueller Lizenzstatus</h2>
            <p>{badge}</p>
            <table><tbody>
              <tr><th>Instanz-ID</th><td><code>{e(str(state.get("instance_id") or ""))}</code></td></tr>
              <tr><th>Lizenz-Server</th><td><code>{e(os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL)}</code></td></tr>
              <tr><th>Letzter Abgleich</th><td>{e(str(state.get("last_checkin_at") or "Noch keiner"))} ({e(str(state.get("last_status") or "–"))})</td></tr>
              <tr><th>Gültig bis</th><td>{e(str(ev.get("expires_at") or ("Unbegrenzt" if valid else "–")))}</td></tr>
              <tr><th>Footer-Modus</th><td>{e(footer_state_lbl)}</td></tr>
            </tbody></table>
            <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
              <form method="post" action="/agency/license/checkin" style="margin-top:10px">
                <button type="submit" class="btn-secondary">🔄 Jetzt mit Lizenz-Server abgleichen</button>
              </form>
              {paypal_btn}
            </div>
          </div>

          <div style="padding:14px 16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px">
            <h2 style="margin:0 0 8px">🔑 Lizenzschlüssel &amp; White-Label-Footer</h2>
            <p style="font-size:13px;color:#475569;margin-top:0">
              In der kostenlosen Community-Version wird ein dezenter SAL-Suite-Footer angezeigt.
              Mit einer gültigen Lizenz kannst du den Standard-Footer ausblenden und optional dein eigenes Branding anzeigen.
            </p>
            <form method="post" action="/agency/license/save" style="display:grid;gap:10px;max-width:560px">
              <label style="display:grid;gap:4px;font-weight:600">E-Mail-Adresse (für Registrierung &amp; Sicherheitshinweise)
                <input type="email" name="contact_email" maxlength="254" value="{e(str(state.get("contact_email") or ""))}" placeholder="z. B. admin@meinedomain.de">
              </label>
              <label style="display:grid;gap:4px;font-weight:600">Lizenzschlüssel (signierter Key oder Lizenz-ID)
                <input name="license_key" maxlength="512" value="{e(str(state.get("license_key") or ""))}" placeholder="SAL1.... oder SAL-XXXX-XXXX-XXXX-XXXX">
              </label>
              <label style="display:flex;align-items:center;gap:8px;cursor:{"pointer" if valid else "not-allowed"};opacity:{"1" if valid else "0.65"}">
                <input type="checkbox" name="hide_footer_requested" value="1" {"checked" if state.get("hide_footer_requested") else ""} {"" if valid else "disabled"} style="width:auto">
                <span>Standard-Footer ausblenden / Eigenes Branding aktivieren {"(gültige Lizenz erforderlich)" if not valid else ""}</span>
              </label>
              <hr style="border:none;border-top:1px solid #e2e8f0;margin:4px 0">
              <label style="display:grid;gap:4px;font-weight:600">Eigener Markenname (White-Label-Footer, optional)
                <input name="custom_brand_name" maxlength="120" value="{e(custom_cfg['brand_name'])}" placeholder="z. B. Meine Firma GmbH">
              </label>
              <label style="display:grid;gap:4px;font-weight:600">Eigener Footer-Text (optional)
                <input name="custom_text" maxlength="300" value="{e(custom_cfg['text'])}" placeholder="z. B. © 2026 Meine Firma · Alle Rechte vorbehalten">
              </label>
              <label style="display:grid;gap:4px;font-weight:600">Website-URL (optional)
                <input name="custom_brand_url" maxlength="400" value="{e(custom_cfg['brand_url'])}" placeholder="https://meine-domain.de">
              </label>
              <label style="display:grid;gap:4px;font-weight:600">Impressum-URL (optional)
                <input name="custom_imprint_url" maxlength="400" value="{e(custom_cfg['imprint_url'])}" placeholder="https://meine-domain.de/impressum">
              </label>
              <label style="display:grid;gap:4px;font-weight:600">Datenschutz-URL (optional)
                <input name="custom_privacy_url" maxlength="400" value="{e(custom_cfg['privacy_url'])}" placeholder="https://meine-domain.de/datenschutz">
              </label>
              <button type="submit">💾 Einstellungen &amp; Lizenz speichern</button>
            </form>
          </div>
        </div>
        '''
        return portal_page(db, user, "license", "🔑 Lizenz & Branding-Verwaltung", body, notice)

    @app.post("/agency/license/save")
    async def license_client_save(request: Request, db=Depends(get_db), user=Depends(primary_admin)):
        form = await request.form()
        state = load_license_state(db, Setting)
        new_key = str(form.get("license_key") or "").strip()[:512]
        if new_key != state.get("license_key"):
            state["license_status"] = "community"
        state["license_key"] = new_key
        state["contact_email"] = str(form.get("contact_email") or "").strip()[:254]
        state["hide_footer_requested"] = str(form.get("hide_footer_requested") or "") in {"1", "true", "on"}
        state["custom_footer"] = {
            "brand_name": str(form.get("custom_brand_name") or "").strip()[:120],
            "text": str(form.get("custom_text") or "").strip()[:300],
            "brand_url": _safe_url(str(form.get("custom_brand_url") or "")),
            "imprint_url": _safe_url(str(form.get("custom_imprint_url") or "")),
            "privacy_url": _safe_url(str(form.get("custom_privacy_url") or "")),
        }
        _apply_offline_verification_to_state(state)
        save_license_state(db, Setting, state)
        state = checkin_with_license_server(db, Setting, app_version=app_version)
        if is_license_valid(state):
            msg = "Lizenz ist gültig und Einstellungen wurden gespeichert."
        else:
            msg = f"Gespeichert. Status: {state.get('last_status', 'Community-Modus')}"
        return RedirectResponse("/agency/license?" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/license/paypal/start")
    def license_client_paypal_start(request: Request, db=Depends(get_db), user=Depends(primary_admin)):
        state = load_license_state(db, Setting)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        pub_url = (os.getenv("SAL_PUBLIC_URL") or str(request.base_url)).strip().rstrip("/")
        try:
            with httpx.Client(timeout=10.0, trust_env=False) as client:
                r = client.post(
                    f"{server_base}/api/license/v1/checkout/create",
                    json={
                        "instance_id": state["instance_id"],
                        "public_url": pub_url,
                        "contact_email": str(state.get("contact_email") or ""),
                        "return_url": f"{pub_url}/agency/license/paypal/return",
                        "cancel_url": f"{pub_url}/agency/license",
                    },
                    headers={"Accept": "application/json"},
                )
            if r.status_code == 200:
                approve_url = str(r.json().get("approve_url") or "")
                if approve_url.startswith("https://"):
                    return RedirectResponse(approve_url, status_code=303)
        except Exception:
            pass
        return RedirectResponse("/agency/license?" + urlencode({"notice": "PayPal-Checkout konnte nicht gestartet werden."}), status_code=303)

    @app.get("/agency/license/paypal/return")
    def license_client_paypal_return(token: str = "", db=Depends(get_db), user=Depends(primary_admin)):
        order_id = (token or "").strip()[:128]
        if not order_id:
            return RedirectResponse("/agency/license?" + urlencode({"notice": "PayPal-Bestellung abgebrochen."}), status_code=303)
        server_base = (os.getenv("SAL_LICENSE_SERVER_URL") or DEFAULT_LICENSE_SERVER_URL).strip().rstrip("/")
        try:
            with httpx.Client(timeout=12.0, trust_env=False) as client:
                r = client.post(
                    f"{server_base}/api/license/v1/checkout/capture",
                    json={"order_id": order_id},
                    headers={"Accept": "application/json"},
                )
            if r.status_code == 200:
                data = r.json()
                new_key = str(data.get("license_key") or "").strip()
                if new_key:
                    state = load_license_state(db, Setting)
                    state["license_key"] = new_key[:512]
                    if data.get("license_public_key"):
                        state["license_public_key"] = str(data["license_public_key"])[:256]
                    if data.get("expires_at"):
                        state["expires_at"] = str(data["expires_at"])[:64]
                    if data.get("holder_name"):
                        state["holder_name"] = str(data["holder_name"])[:120]
                    state["licensed"] = True
                    state["allow_hide_footer"] = True
                    state["license_status"] = "active"
                    state["hide_footer_requested"] = True
                    _apply_offline_verification_to_state(state)
                    save_license_state(db, Setting, state)
                    return RedirectResponse("/agency/license?" + urlencode({"notice": "Zahlung erfolgreich! Lizenz wurde automatisch aktiviert."}), status_code=303)
        except Exception:
            pass
        return RedirectResponse("/agency/license?" + urlencode({"notice": "Zahlung konnte noch nicht bestätigt werden. Bitte prüfe erneut."}), status_code=303)

    @app.post("/agency/license/checkin")
    def license_client_checkin(db=Depends(get_db), user=Depends(primary_admin)):
        state = checkin_with_license_server(db, Setting, app_version=app_version)
        return RedirectResponse("/agency/license?" + urlencode({"notice": f"Abgleich abgeschlossen: {state.get('last_status', 'OK')}"}), status_code=303)

    @app.middleware("http")
    async def license_block_middleware(request: Request, call_next):
        path = request.url.path
        host = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
        if not path.startswith(("/api/license/", "/internal/", "/static/")):
            is_backend_req = path.startswith(("/SALBackend", "/agency/license")) or host.startswith("backend.")
            is_auth_path = path.startswith(("/logout", "/login", "/sso/", "/agency/backend-login", "/agency/artist-login"))
            try:
                db = SessionLocal()
                try:
                    state = load_license_state(db, Setting)
                    if state.get("blocked"):
                        allow_be = bool(state.get("allow_admin_backend", True))
                        if not (allow_be and (is_backend_req or is_auth_path)):
                            return internal_license_blocked_page(db=db)
                    if state.get("security_maintenance") and not (is_backend_req or is_auth_path):
                        return internal_license_maintenance_page(db=db)
                    if not (is_backend_req or is_auth_path):
                        bpol = _get_backend_policy()
                        maint = bpol.get("maintenance") or {}
                        if maint.get("enabled_all"):
                            return internal_license_maintenance_page(db=db)
                finally:
                    db.close()
            except Exception:
                pass
        return await call_next(request)

    def _checkin_loop():
        time.sleep(2)
        while True:
            try:
                db = SessionLocal()
                try:
                    checkin_with_license_server(db, Setting, app_version=app_version)
                finally:
                    db.close()
            except Exception as exc:
                LOGGER.debug("License check-in skipped: %s", exc)
            time.sleep(6 * 3600)

    global _CHECKIN_THREAD_STARTED
    if not _CHECKIN_THREAD_STARTED:
        _CHECKIN_THREAD_STARTED = True
        threading.Thread(target=_checkin_loop, name="sal-license-checkin", daemon=True).start()
