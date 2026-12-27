"""Verbesserter Passwortmanager der SAL Agency inklusive Firefox-Erweiterungs-API."""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import zipfile
from datetime import datetime, timezone
from html import escape as e
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

_TOKEN_PREFIX = "salpw_"
_MULTI_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "com.au", "net.au", "org.au",
    "co.at", "or.at",
    "com.br", "com.mx", "com.tr", "co.jp", "co.nz", "co.za",
}


class ExtensionPasswordPayload(BaseModel):
    name: str
    username: str = ""
    password: str
    totp: str = ""
    uri: str = ""
    notes: str = ""
    folder_id: int | None = None
    favorite: bool = False


class ExtensionPasskeyPayload(BaseModel):
    credentialId: str
    keyType: str = "public-key"
    keyAlgorithm: str = "ECDSA"
    keyCurve: str = "P-256"
    keyValue: str
    rpId: str
    rpName: str = ""
    userHandle: str = ""
    userName: str = ""
    userDisplayName: str = ""
    counter: int = 0
    discoverable: bool = True
    uri: str = ""
    entry_id: int | None = None


def _normalize_host(raw_url: str) -> str:
    raw = (raw_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").strip().lower().rstrip(".")
    return host


def _base_domain(host: str) -> str:
    if not host:
        return ""
    labels = [part for part in host.split(".") if part]
    if len(labels) <= 2:
        return host
    tail2 = ".".join(labels[-2:])
    if tail2 in _MULTI_PART_TLDS and len(labels) >= 3:
        return ".".join(labels[-3:])
    return tail2


def _match_score(entry_uri: str, page_url: str) -> int:
    """Return 0 (no match) to 3 (exact host match)."""
    ehost = _normalize_host(entry_uri)
    phost = _normalize_host(page_url)
    if not ehost or not phost:
        return 0
    if ehost == phost:
        return 3
    if ehost.removeprefix("www.") == phost.removeprefix("www."):
        return 2
    ebase = _base_domain(ehost)
    pbase = _base_domain(phost)
    if ebase and ebase == pbase:
        return 1
    return 0


def _extract_totp_secret(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if val.lower().startswith("otpauth://"):
        qs = parse_qs(urlsplit(val).query)
        secret = (qs.get("secret") or [""])[0]
        return re.sub(r"\s+", "", secret).upper()
    return re.sub(r"\s+", "", val).upper()


def _password_strength(pw: str) -> tuple[int, str]:
    if not pw:
        return 0, "Leer"
    score = 0
    if len(pw) >= 8:
        score += 1
    if len(pw) >= 12:
        score += 1
    if len(pw) >= 16:
        score += 1
    classes = sum(
        bool(re.search(pat, pw))
        for pat in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
    )
    if classes >= 3:
        score += 1
    if classes >= 4 and len(pw) >= 12:
        score += 1
    labels = {0: "Sehr schwach", 1: "Schwach", 2: "Mittel", 3: "Gut", 4: "Stark", 5: "Sehr stark"}
    return score, labels.get(score, "Stark")


def _clean_uri(uri: str, valid_vault_text) -> str:
    uri = valid_vault_text(uri, 2048)
    if not uri:
        return ""
    if "://" not in uri and "." in uri and " " not in uri:
        uri = "https://" + uri
    parts = urlsplit(uri)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise HTTPException(422, "Bitte eine vollständige http(s)-Adresse eingeben.")
    return uri


def install_password_manager(
    app,
    get_db,
    account,
    portal_page,
    uploads_dir,
    User,
    PasswordFolder,
    PasswordEntry,
    password_cipher,
    user_password_folder,
    valid_vault_text,
    vault_custom_fields,
    vault_password,
):
    """Register enhanced password manager UI, import/export, and Firefox extension API."""

    def _token_file(user_id: int) -> Path:
        directory = Path(uploads_dir) / "private-cloud" / str(user_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory / ".password-extension-tokens.json"

    def _load_tokens(user_id: int) -> list[dict]:
        path = _token_file(user_id)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("tokens", []) if isinstance(data, dict) else []
            return [item for item in items if isinstance(item, dict) and item.get("hash")]
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []

    def _save_tokens(user_id: int, tokens: list[dict]) -> None:
        path = _token_file(user_id)
        raw = json.dumps({"tokens": tokens[:25]}, ensure_ascii=False, separators=(",", ":"))
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(raw, encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        temp.replace(path)

    def _create_extension_token(user_id: int, label: str) -> tuple[str, dict]:
        raw_token = f"{_TOKEN_PREFIX}{user_id}_{secrets.token_urlsafe(32)}"
        digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        record = {
            "id": secrets.token_hex(8),
            "name": (label or "Firefox-Erweiterung").strip()[:80] or "Firefox-Erweiterung",
            "hash": digest,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_used_at": "",
        }
        tokens = _load_tokens(user_id)
        tokens.insert(0, record)
        _save_tokens(user_id, tokens)
        return raw_token, record

    def _verify_extension_token(db, raw_token: str):
        if not raw_token or not raw_token.startswith(_TOKEN_PREFIX):
            return None
        rest = raw_token[len(_TOKEN_PREFIX):]
        uid_str, sep, secret_part = rest.partition("_")
        if not sep or not uid_str.isdigit() or len(secret_part) < 20:
            return None
        user_id = int(uid_str)
        user = db.get(User, user_id)
        if not user:
            return None
        digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        tokens = _load_tokens(user_id)
        matched = None
        for item in tokens:
            if hmac.compare_digest(str(item.get("hash", "")), digest):
                matched = item
                break
        if not matched:
            return None
        now = datetime.now(timezone.utc)
        last_used = str(matched.get("last_used_at") or "")
        should_touch = True
        if last_used:
            try:
                prev = datetime.fromisoformat(last_used)
                if (now - prev).total_seconds() < 300:
                    should_touch = False
            except ValueError:
                pass
        if should_touch:
            matched["last_used_at"] = now.isoformat(timespec="seconds")
            try:
                _save_tokens(user_id, tokens)
            except OSError:
                pass
        return user

    def extension_user(request: Request, db=Depends(get_db)):
        auth = (request.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
            user = _verify_extension_token(db, token)
            if not user:
                raise HTTPException(401, "Ungültiger oder widerrufener Erweiterungs-Token.")
            return user
        try:
            return account(request, db)
        except HTTPException:
            raise HTTPException(
                401,
                "Nicht angemeldet. Bitte in der SAL Suite anmelden oder einen Erweiterungs-Token hinterlegen.",
            )

    def _passkeys_file(user_id: int) -> Path:
        directory = Path(uploads_dir) / "private-cloud" / str(user_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory / ".password-passkeys.json"

    def _load_passkeys(user_id: int) -> list[dict]:
        path = _passkeys_file(user_id)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("passkeys", []) if isinstance(data, dict) else []
            return [item for item in items if isinstance(item, dict) and item.get("credentialId")]
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []

    def _save_passkeys(user_id: int, items: list[dict]) -> None:
        path = _passkeys_file(user_id)
        raw = json.dumps({"passkeys": items}, ensure_ascii=False, separators=(",", ":"))
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(raw, encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        temp.replace(path)

    def _rp_matches(stored_rp: str, requested_rp: str) -> bool:
        s = (stored_rp or "").strip().lower().rstrip(".")
        r = (requested_rp or "").strip().lower().rstrip(".")
        if not s or not r:
            return False
        if s == r:
            return True
        return r.endswith("." + s)

    def _encrypt_passkey_record(raw_cred: dict, entry_id: int, cipher) -> dict | None:
        cred_id = str(raw_cred.get("credentialId") or "").strip()
        key_val = str(raw_cred.get("keyValue") or "").strip()
        rp_id = str(raw_cred.get("rpId") or "").strip().lower().rstrip(".")
        if not cred_id or not key_val or not rp_id:
            return None
        try:
            counter = int(raw_cred.get("counter") or 0)
        except (TypeError, ValueError):
            counter = 0
        disc_raw = raw_cred.get("discoverable", True)
        discoverable = disc_raw if isinstance(disc_raw, bool) else str(disc_raw).lower() != "false"
        return {
            "entry_id": int(entry_id),
            "credentialId": cred_id[:256],
            "keyType": str(raw_cred.get("keyType") or "public-key")[:40],
            "keyAlgorithm": str(raw_cred.get("keyAlgorithm") or "ECDSA")[:40],
            "keyCurve": str(raw_cred.get("keyCurve") or "P-256")[:40],
            "keyValue_encrypted": cipher.encrypt(key_val.encode("utf-8")).decode("utf-8"),
            "rpId": rp_id[:255],
            "rpName": str(raw_cred.get("rpName") or rp_id)[:200],
            "userHandle": str(raw_cred.get("userHandle") or "")[:256],
            "userName": str(raw_cred.get("userName") or "")[:320],
            "userDisplayName": str(raw_cred.get("userDisplayName") or raw_cred.get("userName") or "")[:320],
            "counter": max(0, counter),
            "discoverable": discoverable,
            "creationDate": str(raw_cred.get("creationDate") or datetime.now(timezone.utc).isoformat(timespec="seconds"))[:64],
        }

    def _decrypt_passkey_record(rec: dict, include_secret: bool = False) -> dict:
        out = {
            "entry_id": rec.get("entry_id"),
            "credentialId": rec.get("credentialId", ""),
            "keyType": rec.get("keyType", "public-key"),
            "keyAlgorithm": rec.get("keyAlgorithm", "ECDSA"),
            "keyCurve": rec.get("keyCurve", "P-256"),
            "rpId": rec.get("rpId", ""),
            "rpName": rec.get("rpName", ""),
            "userHandle": rec.get("userHandle", ""),
            "userName": rec.get("userName", ""),
            "userDisplayName": rec.get("userDisplayName", ""),
            "counter": int(rec.get("counter") or 0),
            "discoverable": bool(rec.get("discoverable", True)),
            "creationDate": rec.get("creationDate", ""),
        }
        if include_secret:
            out["keyValue"] = vault_password(rec.get("keyValue_encrypted", ""))
        return out

    def _serialize_entry(entry, folder_map: dict[int, str], match_score: int = 0, passkey_count: int = 0) -> dict:
        secret = vault_password(entry.password_encrypted)
        totp = vault_password(entry.totp_encrypted) if entry.totp_encrypted else ""
        return {
            "id": entry.id,
            "name": entry.name,
            "username": entry.username or "",
            "password": secret,
            "totp": totp,
            "totp_secret": _extract_totp_secret(totp),
            "uri": entry.uri or "",
            "host": _normalize_host(entry.uri or ""),
            "notes": entry.notes or "",
            "custom_fields": entry.custom_fields if isinstance(entry.custom_fields, list) else [],
            "favorite": bool(entry.favorite),
            "folder_id": entry.folder_id,
            "folder_name": folder_map.get(entry.folder_id, "Ohne Ordner") if entry.folder_id else "Ohne Ordner",
            "match_score": match_score,
            "passkey_count": passkey_count,
            "updated_at": entry.updated_at.isoformat() if entry.updated_at else "",
        }

    def _api_headers() -> dict[str, str]:
        return {
            "Cache-Control": "private, no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        }

    # ------------------------------------------------------------------
    # Web Vault UI
    # ------------------------------------------------------------------

    @app.get("/agency/passwords")
    def password_vault(
        folder_id: int = None,
        favorites: int = 0,
        q: str = "",
        notice: str = "",
        db=Depends(get_db),
        user=Depends(account),
    ):
        folder = user_password_folder(db, user, folder_id)
        folders = db.query(PasswordFolder).filter_by(owner_id=user.id).order_by(PasswordFolder.name).all()
        all_entries = (
            db.query(PasswordEntry)
            .filter_by(owner_id=user.id)
            .order_by(PasswordEntry.favorite.desc(), PasswordEntry.name.asc())
            .all()
        )
        folder_map = {f.id: f.name for f in folders}
        passkeys_by_entry: dict[int, list[dict]] = {}
        for pk in _load_passkeys(user.id):
            eid = pk.get("entry_id")
            if isinstance(eid, int):
                passkeys_by_entry.setdefault(eid, []).append(pk)
        folder_counts: dict[int, int] = {}
        fav_count = 0
        for item in all_entries:
            if item.favorite:
                fav_count += 1
            if item.folder_id:
                folder_counts[item.folder_id] = folder_counts.get(item.folder_id, 0) + 1

        needle = (q or "").strip().casefold()
        entries = []
        for item in all_entries:
            if favorites and not item.favorite:
                continue
            if folder and item.folder_id != folder.id:
                continue
            if needle:
                haystack = " ".join([
                    item.name or "",
                    item.username or "",
                    item.uri or "",
                    item.notes or "",
                    folder_map.get(item.folder_id, ""),
                ]).casefold()
                if needle not in haystack:
                    continue
            entries.append(item)

        opts = "".join(
            f'<option value="{x.id}" {"selected" if folder and x.id == folder.id else ""}>{e(x.name)}</option>'
            for x in folders
        )
        links = "".join(
            f'<div class="folder-row">'
            f'<a href="/agency/passwords?folder_id={x.id}" class="{"active" if folder and x.id == folder.id else ""}">'
            f'<span>📁 {e(x.name)}</span><span class="badge">{folder_counts.get(x.id, 0)}</span></a>'
            f'<form method="post" action="/agency/passwords/folders/delete" onsubmit="return confirm(\'Ordner „{e(x.name)}“ löschen? Accounts bleiben erhalten.\')">'
            f'<input type="hidden" name="folder_id" value="{x.id}">'
            f'<button class="folder-del" title="Ordner löschen" aria-label="Ordner löschen">×</button></form>'
            f'</div>'
            for x in folders
        )

        cards = ""
        for entry in entries:
            secret = vault_password(entry.password_encrypted)
            strength_score, strength_label = _password_strength(secret)
            category = folder_map.get(entry.folder_id, "Ohne Ordner")
            host = _normalize_host(entry.uri or "")
            initial = e((entry.name or "?")[0].upper())
            totp = vault_password(entry.totp_encrypted) if entry.totp_encrypted else ""
            totp_secret = _extract_totp_secret(totp)
            custom_lines = "\n".join(
                f"{cf.get('name', '')}: {cf.get('value', '')}"
                for cf in (entry.custom_fields if isinstance(entry.custom_fields, list) else [])
                if isinstance(cf, dict) and cf.get("name")
            )
            edit_payload = e(json.dumps({
                "id": entry.id,
                "name": entry.name,
                "folder_id": entry.folder_id or "",
                "username": entry.username or "",
                "password": secret,
                "totp": totp,
                "uri": entry.uri or "",
                "notes": entry.notes or "",
                "custom_fields": custom_lines,
                "favorite": bool(entry.favorite),
            }, ensure_ascii=False))

            website_html = (
                f'<div class="vc-row"><small>Website</small>'
                f'<div class="vc-val"><a href="{e(entry.uri)}" target="_blank" rel="noopener noreferrer">{e(host or entry.uri)}</a>'
                f'<button type="button" class="copy" data-copy="{e(entry.uri)}">URL kopieren</button></div></div>'
                if entry.uri else ""
            )
            totp_html = (
                f'<div class="vc-row"><small>2FA / TOTP-Code</small>'
                f'<div class="vc-val">'
                f'<code class="totp-code" data-totp-secret="{e(totp_secret)}">------</code>'
                f'<span class="totp-timer" data-totp-timer>30s</span>'
                f'<button type="button" class="copy-totp" data-totp-secret="{e(totp_secret)}">Code kopieren</button>'
                f'</div></div>'
                if totp_secret else ""
            )
            entry_pks = passkeys_by_entry.get(entry.id, [])
            passkey_html = ""
            if entry_pks:
                pk_items = ", ".join(
                    f'{e(str(pk.get("userName") or pk.get("rpId") or "Passkey"))} ({e(str(pk.get("rpId") or ""))})'
                    for pk in entry_pks
                )
                passkey_html = (
                    f'<div class="vc-row"><small>Passkey (WebAuthn / FIDO2)</small>'
                    f'<div class="vc-val"><span class="pw-pill s-4">🔑 {len(entry_pks)} Passkey{"s" if len(entry_pks) != 1 else ""}</span> '
                    f'<span style="font-size:.85rem;color:#334155">{pk_items}</span></div></div>'
                )
            notes_html = (
                f'<div class="vc-row"><small>Notizen</small><div class="vc-notes">{e(entry.notes)}</div></div>'
                if entry.notes else ""
            )
            cf_html = ""
            if isinstance(entry.custom_fields, list) and entry.custom_fields:
                cf_items = "".join(
                    f'<div><strong>{e(str(cf.get("name", "")))}:</strong> '
                    f'<span>{e(str(cf.get("value", "")))}</span> '
                    f'<button type="button" class="copy" data-copy="{e(str(cf.get("value", "")))}">Kopieren</button></div>'
                    for cf in entry.custom_fields if isinstance(cf, dict) and cf.get("name")
                )
                if cf_items:
                    cf_html = f'<div class="vc-row"><small>Benutzerdefinierte Felder</small><div class="vc-cf">{cf_items}</div></div>'

            search_blob = e(f"{entry.name} {entry.username} {entry.uri} {entry.notes} {category}".lower())
            cards += f'''<article class="vault-card" data-search="{search_blob}">
              <div class="vault-card-head">
                <div class="vc-title-wrap">
                  <div class="vc-avatar">{initial}</div>
                  <div>
                    <h3>{e(entry.name)}</h3>
                    <small>{e(category)}{(' · ' + e(host)) if host else ''}</small>
                  </div>
                </div>
                <div class="vc-head-actions">
                  <form method="post" action="/agency/passwords/favorite">
                    <input type="hidden" name="entry_id" value="{entry.id}">
                    <input type="hidden" name="folder_id" value="{folder.id if folder else ''}">
                    <input type="hidden" name="favorites" value="{1 if favorites else 0}">
                    <button class="icon star {'is-fav' if entry.favorite else ''}" title="Favorit umschalten" aria-label="Favorit umschalten">{'★' if entry.favorite else '☆'}</button>
                  </form>
                  <button type="button" class="edit-btn" data-entry="{edit_payload}">Bearbeiten</button>
                  <form method="post" action="/agency/passwords/delete" onsubmit="return confirm('Account „{e(entry.name)}“ wirklich löschen?')">
                    <input type="hidden" name="entry_id" value="{entry.id}">
                    <input type="hidden" name="folder_id" value="{folder.id if folder else ''}">
                    <button class="icon danger" title="Löschen" aria-label="Löschen">×</button>
                  </form>
                </div>
              </div>
              <div class="vc-grid">
                <div class="vc-row">
                  <small>Benutzername</small>
                  <div class="vc-val">
                    <code>{e(entry.username or '–')}</code>
                    <button type="button" class="copy" data-copy="{e(entry.username)}">Kopieren</button>
                  </div>
                </div>
                <div class="vc-row">
                  <small>Passwort <span class="pw-pill s-{strength_score}">{e(strength_label)}</span></small>
                  <div class="vc-val">
                    <code class="secret" data-secret="{e(secret)}">••••••••••••</code>
                    <button type="button" class="reveal">Anzeigen</button>
                    <button type="button" class="copy" data-copy="{e(secret)}">Kopieren</button>
                  </div>
                </div>
                {totp_html}
                {passkey_html}
                {website_html}
              </div>
              {notes_html}
              {cf_html}
            </article>'''

        heading = "Favoriten" if favorites else (folder.name if folder else "Alle Passwörter")
        body = f'''<style>
        .vault{{display:grid;grid-template-columns:260px minmax(0,1fr);gap:20px;align-items:start}}
        .vault nav{{border-right:1px solid #dbe3ec;padding-right:14px}}
        .vault nav a{{display:flex;justify-content:space-between;align-items:center;padding:9px 10px;border-radius:7px;text-decoration:none;color:inherit;gap:6px}}
        .vault nav a:hover,.vault nav a.active{{background:#e8edff;color:#1e3a8a;font-weight:700}}
        .badge{{font-size:.76rem;background:#e2e8f0;color:#334155;padding:1px 7px;border-radius:999px;font-weight:600}}
        .folder-row{{display:flex;align-items:center;gap:4px}}
        .folder-row a{{flex:1;min-width:0}}
        .folder-del{{border:0;background:transparent;color:#94a3b8;cursor:pointer;font-size:17px;padding:2px 6px;border-radius:5px}}
        .folder-del:hover{{color:#b91c1c;background:#fee2e2}}
        .add-folder form{{display:flex;gap:5px;margin:10px 0 16px}}
        .add-folder input{{min-width:0;width:100%}}
        .icon{{padding:3px 9px;font-size:18px;line-height:1.1}}
        .star{{color:#94a3b8;background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px}}
        .star.is-fav{{color:#d97706;border-color:#fbbf24;background:#fffbeb}}
        .vault-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}}
        .vault-head h2{{margin:0}}
        .vault-toolbar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}}
        .vault-toolbar input{{flex:1;min-width:220px}}
        .vault-card{{display:grid;gap:12px;margin:10px 0;padding:16px;border:1px solid #dbe3ec;border-radius:12px;background:#fff;box-shadow:0 1px 2px #0f172a08}}
        .vault-card-head{{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap}}
        .vc-title-wrap{{display:flex;align-items:center;gap:11px;min-width:0}}
        .vc-avatar{{width:38px;height:38px;border-radius:10px;background:#1d4ed8;color:#fff;display:grid;place-items:center;font-weight:700;font-size:1rem;flex:none}}
        .vc-head-actions{{display:flex;align-items:center;gap:6px;flex-wrap:wrap}}
        .vc-head-actions form{{margin:0}}
        .vault-card h3{{margin:0;font-size:1.05rem}}
        .vault-card small{{display:block;color:#64748b;margin-bottom:2px}}
        .vc-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px 16px}}
        .vc-val{{display:flex;align-items:center;gap:6px;flex-wrap:wrap}}
        .vault-card code{{font-family:ui-monospace,Consolas,monospace;background:#f1f5f9;padding:4px 8px;border-radius:6px;font-size:.9rem;word-break:break-all}}
        .totp-code{{font-size:1.05rem;font-weight:700;letter-spacing:.14em;color:#1d4ed8;background:#eff6ff}}
        .totp-timer{{font-size:.78rem;color:#475569;font-variant-numeric:tabular-nums;min-width:26px}}
        .vault-card button{{display:inline-block;padding:4px 9px;font-size:.82rem}}
        .vc-notes{{white-space:pre-wrap;background:#f8fafc;padding:8px 10px;border-radius:8px;font-size:.9rem}}
        .vc-cf{{display:grid;gap:6px;font-size:.9rem}}
        .pw-pill{{display:inline-block;margin-left:6px;padding:1px 7px;border-radius:999px;font-size:.72rem;font-weight:700}}
        .s-0,.s-1{{background:#fee2e2;color:#b91c1c}}.s-2{{background:#fef3c7;color:#92400e}}.s-3{{background:#dbeafe;color:#1e40af}}.s-4,.s-5{{background:#dcfce7;color:#166534}}
        .danger{{color:#b91c1c}}
        .ext-banner{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:12px 14px;margin-bottom:14px}}
        dialog{{width:min(740px,96vw);max-height:92vh;overflow:auto;border:0;border-radius:14px;padding:22px}}
        dialog::backdrop{{background:#0f172a99}}
        dialog form{{display:grid;gap:11px}}
        dialog menu{{display:flex;justify-content:flex-end;gap:8px;padding:0;margin:6px 0 0}}
        .generator{{background:#f8fafc;border:1px solid #dbe3ec;border-radius:8px;padding:12px}}
        .generator-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}}
        .strength-bar{{height:6px;border-radius:999px;background:#e2e8f0;overflow:hidden;margin-top:6px}}
        .strength-bar > span{{display:block;height:100%;width:0%;transition:width .2s,background .2s}}
        @media(max-width:820px){{.vault{{grid-template-columns:1fr}}.vault nav{{border-right:0;border-bottom:1px solid #dbe3ec;padding:0 0 12px}}}}
        </style>
        <div class="vault">
          <nav>
            <a href="/agency/passwords" class="{'active' if not folder and not favorites else ''}"><span>▦ Alle Passwörter</span><span class="badge">{len(all_entries)}</span></a>
            <a href="/agency/passwords?favorites=1" class="{'active' if favorites else ''}"><span>★ Favoriten</span><span class="badge">{fav_count}</span></a>
            <div class="add-folder">
              <form method="post" action="/agency/passwords/folders">
                <input name="name" maxlength="100" placeholder="Neuer Ordner" required>
                <button class="icon" aria-label="Ordner hinzufügen">+</button>
              </form>
            </div>
            <strong>Ordner</strong>
            {links or '<p class="muted">Noch keine Ordner.</p>'}
            <hr>
            <a href="/agency/passwords/settings">🦊 Firefox-Erweiterung &amp; API</a>
            <a href="#import" onclick="event.preventDefault();document.getElementById('import-dialog').showModal()">⬆ Importieren (Bitwarden / CSV)</a>
            <a href="/agency/passwords/export.json">⬇ Exportieren (JSON)</a>
            <a href="/agency/passwords/export.csv">⬇ Exportieren (CSV)</a>
          </nav>
          <section>
            <div class="ext-banner">
              <div><strong>🦊 Firefox-Erweiterung (Autofill wie Bitwarden)</strong><div class="muted">Passwörter direkt auf Webseiten anzeigen, automatisch einfügen &amp; neue Logins speichern.</div></div>
              <a class="btn" href="/agency/passwords/settings">Einrichten &amp; Herunterladen</a>
            </div>
            <div class="vault-head">
              <div><h2>{e(heading)}</h2><span class="muted" id="vault-count">{len(entries)} Einträge</span></div>
              <button type="button" id="open-add-account">＋ Neuer Account</button>
            </div>
            <form method="get" action="/agency/passwords" class="vault-toolbar">
              {'<input type="hidden" name="folder_id" value="' + str(folder.id) + '">' if folder else ''}
              {'<input type="hidden" name="favorites" value="1">' if favorites else ''}
              <input id="vault-search" name="q" value="{e(q)}" placeholder="Suche nach Name, Benutzername, Website oder Notiz …" autocomplete="off">
              <button type="submit">Suchen</button>
            </form>
            <div id="vault-list">
              {cards or '<article class="vault-card"><h3>Keine Zugangsdaten gefunden</h3><p>Füge einen neuen Account hinzu oder passe deinen Filter an.</p></article>'}
            </div>
          </section>
        </div>

        <dialog id="account-dialog">
          <form id="account-form" method="post" action="/agency/passwords/create">
            <h2 id="account-dialog-title">Neuen Account hinzufügen</h2>
            <input type="hidden" name="entry_id" id="field-entry-id" value="">
            <input type="hidden" name="return_folder" value="{folder.id if folder else ''}">
            <label>Name / Titel<input id="field-name" name="name" maxlength="200" required placeholder="z. B. Microsoft 365"></label>
            <label>Ordner<select id="field-folder" name="folder_id"><option value="">Ohne Ordner</option>{opts}</select></label>
            <label>Benutzername / E-Mail<input id="field-username" name="username" maxlength="320" autocomplete="username"></label>
            <label>Passwort
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <input id="vault-password" name="password" type="password" maxlength="1000" autocomplete="new-password" required style="flex:1;min-width:180px">
                <button type="button" id="toggle-new-password">Anzeigen</button>
                <button type="button" id="copy-new-password">Kopieren</button>
                <button type="button" id="generate">Generieren</button>
              </div>
              <div class="strength-bar"><span id="pw-strength-fill"></span></div>
              <small id="pw-strength-text" class="muted"></small>
            </label>
            <div class="generator">
              <strong>Passwortgenerator</strong>
              <div class="generator-grid">
                <label>Länge<input id="length" type="number" min="8" max="128" value="20"></label>
                <label><input id="upper" type="checkbox" checked> Großbuchstaben</label>
                <label><input id="lower" type="checkbox" checked> Kleinbuchstaben</label>
                <label><input id="numbers" type="checkbox" checked> Zahlen</label>
                <label><input id="symbols" type="checkbox" checked> Sonderzeichen</label>
              </div>
            </div>
            <label>TOTP-Geheimnis oder otpauth://-URI <small>(optional – erzeugt Live-2FA-Codes)</small><input id="field-totp" name="totp" maxlength="1000" autocomplete="off" placeholder="z. B. JBSWY3DPEHPK3PXP"></label>
            <label>Website / URI <small>(für automatisches Einfügen in Firefox)</small><input id="field-uri" name="uri" type="url" maxlength="2048" placeholder="https://beispiel.de"></label>
            <label>Notizen<textarea id="field-notes" name="notes" rows="3" maxlength="10000"></textarea></label>
            <label>Benutzerdefinierte Felder <small>(eine Zeile: Name: Wert)</small><textarea id="field-custom" name="custom_fields" rows="2" maxlength="22000"></textarea></label>
            <label><input id="field-favorite" name="favorite" type="checkbox" value="1"> Favorit</label>
            <menu>
              <button type="button" onclick="document.getElementById('account-dialog').close()">Abbrechen</button>
              <button type="submit" id="account-submit">Account speichern</button>
            </menu>
          </form>
        </dialog>

        <dialog id="import-dialog">
          <form method="post" action="/agency/passwords/import" enctype="multipart/form-data">
            <h2>Passwörter importieren</h2>
            <p class="muted">Unterstützt <strong>Bitwarden JSON</strong>, <strong>Bitwarden CSV</strong> sowie <strong>SAL Passwortmanager JSON/CSV</strong>. Bestehende Einträge bleiben erhalten.</p>
            <label>Export-Datei (.json oder .csv)<input type="file" name="file" accept=".json,.csv,application/json,text/csv" required></label>
            <menu>
              <button type="button" onclick="document.getElementById('import-dialog').close()">Abbrechen</button>
              <button type="submit">Import starten</button>
            </menu>
          </form>
        </dialog>

        <script>
        (() => {{
          const dialog = document.getElementById('account-dialog');
          const form = document.getElementById('account-form');
          const pwInput = document.getElementById('vault-password');
          const strengthFill = document.getElementById('pw-strength-fill');
          const strengthText = document.getElementById('pw-strength-text');

          function updateStrength() {{
            const pw = pwInput.value || '';
            let s = 0;
            if (pw.length >= 8) s++;
            if (pw.length >= 12) s++;
            if (pw.length >= 16) s++;
            const cls = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter(r => r.test(pw)).length;
            if (cls >= 3) s++;
            if (cls >= 4 && pw.length >= 12) s++;
            const colors = ['#cbd5e1', '#dc2626', '#d97706', '#2563eb', '#16a34a', '#15803d'];
            const labels = ['', 'Schwach', 'Mittel', 'Gut', 'Stark', 'Sehr stark'];
            strengthFill.style.width = pw ? (s * 20) + '%' : '0%';
            strengthFill.style.background = colors[s] || colors[5];
            strengthText.textContent = pw ? ('Stärke: ' + (labels[s] || 'Sehr stark')) : '';
          }}
          pwInput.addEventListener('input', updateStrength);

          document.getElementById('open-add-account').addEventListener('click', () => {{
            form.reset();
            form.action = '/agency/passwords/create';
            document.getElementById('account-dialog-title').textContent = 'Neuen Account hinzufügen';
            document.getElementById('account-submit').textContent = 'Account speichern';
            document.getElementById('field-entry-id').value = '';
            pwInput.type = 'password';
            document.getElementById('toggle-new-password').textContent = 'Anzeigen';
            updateStrength();
            dialog.showModal();
            document.getElementById('field-name').focus();
          }});

          document.querySelectorAll('.edit-btn').forEach(btn => btn.addEventListener('click', () => {{
            const item = JSON.parse(btn.dataset.entry || '{{}}');
            form.reset();
            form.action = '/agency/passwords/update';
            document.getElementById('account-dialog-title').textContent = 'Account bearbeiten';
            document.getElementById('account-submit').textContent = 'Änderungen speichern';
            document.getElementById('field-entry-id').value = item.id || '';
            document.getElementById('field-name').value = item.name || '';
            document.getElementById('field-folder').value = item.folder_id || '';
            document.getElementById('field-username').value = item.username || '';
            pwInput.value = item.password || '';
            pwInput.type = 'password';
            document.getElementById('toggle-new-password').textContent = 'Anzeigen';
            document.getElementById('field-totp').value = item.totp || '';
            document.getElementById('field-uri').value = item.uri || '';
            document.getElementById('field-notes').value = item.notes || '';
            document.getElementById('field-custom').value = item.custom_fields || '';
            document.getElementById('field-favorite').checked = !!item.favorite;
            updateStrength();
            dialog.showModal();
          }}));

          // Live client-side search filter
          const searchInput = document.getElementById('vault-search');
          const countEl = document.getElementById('vault-count');
          searchInput.addEventListener('input', () => {{
            const term = searchInput.value.trim().toLowerCase();
            let visible = 0;
            document.querySelectorAll('#vault-list .vault-card[data-search]').forEach(card => {{
              const ok = !term || card.dataset.search.includes(term);
              card.style.display = ok ? '' : 'none';
              if (ok) visible++;
            }});
            countEl.textContent = visible + ' Einträge';
          }});

          document.querySelectorAll('.copy').forEach(b => b.addEventListener('click', () => {{
            if (!b.dataset.copy) return;
            navigator.clipboard.writeText(b.dataset.copy).then(() => {{
              const old = b.textContent; b.textContent = 'Kopiert ✓'; setTimeout(() => b.textContent = old, 1200);
            }});
          }}));
          document.querySelectorAll('.reveal').forEach(b => b.addEventListener('click', () => {{
            const x = b.parentElement.querySelector('.secret');
            const on = x.textContent !== '••••••••••••';
            x.textContent = on ? '••••••••••••' : x.dataset.secret;
            b.textContent = on ? 'Anzeigen' : 'Verbergen';
          }}));
          document.getElementById('toggle-new-password').addEventListener('click', () => {{
            const on = pwInput.type === 'text';
            pwInput.type = on ? 'password' : 'text';
            document.getElementById('toggle-new-password').textContent = on ? 'Anzeigen' : 'Verbergen';
          }});
          document.getElementById('copy-new-password').addEventListener('click', () => {{
            const b = document.getElementById('copy-new-password');
            if (!pwInput.value) return;
            navigator.clipboard.writeText(pwInput.value).then(() => {{
              const old = b.textContent; b.textContent = 'Kopiert ✓'; setTimeout(() => b.textContent = old, 1200);
            }});
          }});
          document.getElementById('generate').addEventListener('click', () => {{
            const sets = [
              ['upper', 'ABCDEFGHJKLMNPQRSTUVWXYZ'],
              ['lower', 'abcdefghijkmnopqrstuvwxyz'],
              ['numbers', '23456789'],
              ['symbols', '!@#$%&*+=?_-']
            ].filter(x => document.getElementById(x[0]).checked).map(x => x[1]);
            if (!sets.length) {{ alert('Wähle mindestens eine Zeichenart.'); return; }}
            const n = Math.max(8, Math.min(128, +document.getElementById('length').value || 20));
            const all = sets.join('');
            const v = sets.map(s => s[crypto.getRandomValues(new Uint32Array(1))[0] % s.length]);
            while (v.length < n) v.push(all[crypto.getRandomValues(new Uint32Array(1))[0] % all.length]);
            for (let i = v.length - 1; i; i--) {{
              const j = crypto.getRandomValues(new Uint32Array(1))[0] % (i + 1);
              [v[i], v[j]] = [v[j], v[i]];
            }}
            pwInput.value = v.join('');
            updateStrength();
          }});

          // RFC 6238 TOTP generator via WebCrypto
          function base32ToBytes(b32) {{
            const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
            const clean = (b32 || '').toUpperCase().replace(/[^A-Z2-7]/g, '');
            let bits = 0, val = 0; const out = [];
            for (const ch of clean) {{
              val = (val << 5) | alphabet.indexOf(ch);
              bits += 5;
              if (bits >= 8) {{ out.push((val >>> (bits - 8)) & 255); bits -= 8; }}
            }}
            return new Uint8Array(out);
          }}
          async function generateTotp(secret) {{
            const keyBytes = base32ToBytes(secret);
            if (!keyBytes.length || !crypto.subtle) return '------';
            const counter = Math.floor(Date.now() / 1000 / 30);
            const buf = new ArrayBuffer(8);
            new DataView(buf).setUint32(4, counter, false);
            const key = await crypto.subtle.importKey('raw', keyBytes, {{ name: 'HMAC', hash: 'SHA-1' }}, false, ['sign']);
            const sig = new Uint8Array(await crypto.subtle.sign('HMAC', key, buf));
            const off = sig[sig.length - 1] & 0x0f;
            const code = (((sig[off] & 0x7f) << 24) | (sig[off + 1] << 16) | (sig[off + 2] << 8) | sig[off + 3]) % 1000000;
            return String(code).padStart(6, '0');
          }}
          const totpNodes = [...document.querySelectorAll('.totp-code[data-totp-secret]')];
          async function refreshTotp() {{
            const rem = 30 - (Math.floor(Date.now() / 1000) % 30);
            document.querySelectorAll('[data-totp-timer]').forEach(el => el.textContent = rem + 's');
            for (const node of totpNodes) {{
              const code = await generateTotp(node.dataset.totpSecret);
              node.textContent = code.slice(0, 3) + ' ' + code.slice(3);
              node.dataset.currentCode = code;
            }}
          }}
          if (totpNodes.length) {{
            refreshTotp();
            setInterval(refreshTotp, 1000);
          }}
          document.querySelectorAll('.copy-totp').forEach(btn => btn.addEventListener('click', async () => {{
            const code = await generateTotp(btn.dataset.totpSecret);
            if (!code || code === '------') return;
            navigator.clipboard.writeText(code).then(() => {{
              const old = btn.textContent; btn.textContent = 'Kopiert ✓'; setTimeout(() => btn.textContent = old, 1200);
            }});
          }}));
        }})();
        </script>'''
        return portal_page(db, user, "home", "Passwortmanager", body, notice)

    @app.post("/agency/passwords/folders")
    def password_folder_create(name: str = Form(...), db=Depends(get_db), user=Depends(account)):
        name = valid_vault_text(name, 100)
        if not name:
            raise HTTPException(422, "Bitte einen Ordnernamen eingeben.")
        if db.query(PasswordFolder).filter_by(owner_id=user.id, name=name).first():
            raise HTTPException(409, "Dieser Ordner existiert bereits.")
        folder = PasswordFolder(owner_id=user.id, name=name)
        db.add(folder)
        db.commit()
        return RedirectResponse("/agency/passwords?" + urlencode({"folder_id": folder.id, "notice": "Ordner erstellt."}), status_code=303)

    @app.post("/agency/passwords/folders/delete")
    def password_folder_delete(folder_id: int = Form(...), db=Depends(get_db), user=Depends(account)):
        folder = user_password_folder(db, user, folder_id)
        if not folder:
            raise HTTPException(404)
        db.query(PasswordEntry).filter_by(owner_id=user.id, folder_id=folder.id).update({"folder_id": None})
        db.delete(folder)
        db.commit()
        return RedirectResponse("/agency/passwords?" + urlencode({"notice": "Ordner gelöscht (Accounts wurden behalten)."}), status_code=303)

    @app.post("/agency/passwords/create")
    def password_entry_create(
        name: str = Form(...),
        username: str = Form(""),
        password: str = Form(...),
        totp: str = Form(""),
        uri: str = Form(""),
        notes: str = Form(""),
        custom_fields: str = Form(""),
        folder_id: str = Form(""),
        return_folder: str = Form(""),
        favorite: str = Form(""),
        db=Depends(get_db),
        user=Depends(account),
    ):
        name = valid_vault_text(name, 200)
        username = valid_vault_text(username, 320)
        password = valid_vault_text(password, 1000)
        uri = _clean_uri(uri, valid_vault_text)
        notes = valid_vault_text(notes, 10000)
        totp = valid_vault_text(totp, 1000)
        if not name or not password:
            raise HTTPException(422, "Name und Passwort sind erforderlich.")
        folder = user_password_folder(db, user, int(folder_id)) if folder_id.isdigit() else None
        cipher = password_cipher()
        entry = PasswordEntry(
            owner_id=user.id,
            folder_id=folder.id if folder else None,
            name=name,
            username=username,
            uri=uri,
            notes=notes,
            custom_fields=vault_custom_fields(custom_fields),
            favorite=1 if favorite == "1" else 0,
            password_encrypted=cipher.encrypt(password.encode()).decode(),
            totp_encrypted=cipher.encrypt(totp.encode()).decode() if totp else "",
        )
        db.add(entry)
        db.commit()
        target = folder.id if folder else (int(return_folder) if return_folder.isdigit() else "")
        return RedirectResponse("/agency/passwords?" + urlencode({"folder_id": target, "notice": "Account sicher gespeichert."}), status_code=303)

    @app.post("/agency/passwords/update")
    def password_entry_update(
        entry_id: int = Form(...),
        name: str = Form(...),
        username: str = Form(""),
        password: str = Form(...),
        totp: str = Form(""),
        uri: str = Form(""),
        notes: str = Form(""),
        custom_fields: str = Form(""),
        folder_id: str = Form(""),
        return_folder: str = Form(""),
        favorite: str = Form(""),
        db=Depends(get_db),
        user=Depends(account),
    ):
        entry = db.get(PasswordEntry, entry_id)
        if not entry or entry.owner_id != user.id:
            raise HTTPException(404)
        name = valid_vault_text(name, 200)
        username = valid_vault_text(username, 320)
        password = valid_vault_text(password, 1000)
        uri = _clean_uri(uri, valid_vault_text)
        notes = valid_vault_text(notes, 10000)
        totp = valid_vault_text(totp, 1000)
        if not name or not password:
            raise HTTPException(422, "Name und Passwort sind erforderlich.")
        folder = user_password_folder(db, user, int(folder_id)) if folder_id.isdigit() else None
        cipher = password_cipher()
        entry.name = name
        entry.folder_id = folder.id if folder else None
        entry.username = username
        entry.uri = uri
        entry.notes = notes
        entry.custom_fields = vault_custom_fields(custom_fields)
        entry.favorite = 1 if favorite == "1" else 0
        entry.password_encrypted = cipher.encrypt(password.encode()).decode()
        entry.totp_encrypted = cipher.encrypt(totp.encode()).decode() if totp else ""
        db.commit()
        target = return_folder if return_folder.isdigit() else (folder.id if folder else "")
        return RedirectResponse("/agency/passwords?" + urlencode({"folder_id": target, "notice": "Account aktualisiert."}), status_code=303)

    @app.post("/agency/passwords/favorite")
    def password_entry_favorite(
        entry_id: int = Form(...),
        folder_id: str = Form(""),
        favorites: str = Form("0"),
        db=Depends(get_db),
        user=Depends(account),
    ):
        entry = db.get(PasswordEntry, entry_id)
        if not entry or entry.owner_id != user.id:
            raise HTTPException(404)
        entry.favorite = 0 if entry.favorite else 1
        db.commit()
        params = {}
        if folder_id.isdigit():
            params["folder_id"] = folder_id
        if favorites == "1":
            params["favorites"] = "1"
        return RedirectResponse("/agency/passwords" + ("?" + urlencode(params) if params else ""), status_code=303)

    @app.post("/agency/passwords/delete")
    def password_entry_delete(entry_id: int = Form(...), folder_id: str = Form(""), db=Depends(get_db), user=Depends(account)):
        entry = db.get(PasswordEntry, entry_id)
        if not entry or entry.owner_id != user.id:
            raise HTTPException(404)
        remaining_pks = [pk for pk in _load_passkeys(user.id) if pk.get("entry_id") != entry.id]
        _save_passkeys(user.id, remaining_pks)
        db.delete(entry)
        db.commit()
        return RedirectResponse("/agency/passwords?" + urlencode({"folder_id": folder_id, "notice": "Account gelöscht."}), status_code=303)

    # ------------------------------------------------------------------
    # Import & Export (Bitwarden JSON / CSV + SAL JSON)
    # ------------------------------------------------------------------

    @app.get("/agency/passwords/export.json")
    def password_export_json(db=Depends(get_db), user=Depends(account)):
        folders = db.query(PasswordFolder).filter_by(owner_id=user.id).order_by(PasswordFolder.name).all()
        entries = db.query(PasswordEntry).filter_by(owner_id=user.id).order_by(PasswordEntry.name).all()
        folder_map = {f.id: f.name for f in folders}
        pks_by_entry: dict[int, list[dict]] = {}
        for pk in _load_passkeys(user.id):
            eid = pk.get("entry_id")
            if isinstance(eid, int):
                dec = _decrypt_passkey_record(pk, include_secret=True)
                dec.pop("entry_id", None)
                dec["counter"] = str(dec["counter"])
                dec["discoverable"] = "true" if dec["discoverable"] else "false"
                pks_by_entry.setdefault(eid, []).append(dec)
        payload = {
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "format": "sal-password-vault-v1",
            "folders": [{"id": str(f.id), "name": f.name} for f in folders],
            "items": [
                {
                    "name": item.name,
                    "folderId": str(item.folder_id) if item.folder_id else None,
                    "folder": folder_map.get(item.folder_id, ""),
                    "favorite": bool(item.favorite),
                    "notes": item.notes or "",
                    "login": {
                        "username": item.username or "",
                        "password": vault_password(item.password_encrypted),
                        "totp": vault_password(item.totp_encrypted) if item.totp_encrypted else "",
                        "uris": [{"uri": item.uri}] if item.uri else [],
                        "fido2Credentials": pks_by_entry.get(item.id, []),
                    },
                    "fields": item.custom_fields if isinstance(item.custom_fields, list) else [],
                }
                for item in entries
            ],
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            content=raw,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="sal-passwoerter-export.json"',
                **_api_headers(),
            },
        )

    @app.get("/agency/passwords/export.csv")
    def password_export_csv(db=Depends(get_db), user=Depends(account)):
        folders = db.query(PasswordFolder).filter_by(owner_id=user.id).all()
        entries = db.query(PasswordEntry).filter_by(owner_id=user.id).order_by(PasswordEntry.name).all()
        folder_map = {f.id: f.name for f in folders}
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["folder", "favorite", "type", "name", "notes", "login_uri", "login_username", "login_password", "login_totp"])
        for item in entries:
            writer.writerow([
                folder_map.get(item.folder_id, ""),
                "1" if item.favorite else "",
                "login",
                item.name,
                item.notes or "",
                item.uri or "",
                item.username or "",
                vault_password(item.password_encrypted),
                vault_password(item.totp_encrypted) if item.totp_encrypted else "",
            ])
        return Response(
            content=buf.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="sal-passwoerter-export.csv"',
                **_api_headers(),
            },
        )

    @app.post("/agency/passwords/import")
    async def password_import(file: UploadFile = File(...), db=Depends(get_db), user=Depends(account)):
        raw_bytes = await file.read(5 * 1024 * 1024 + 1)
        if len(raw_bytes) > 5 * 1024 * 1024:
            raise HTTPException(413, "Importdatei ist zu groß (maximal 5 MB).")
        text = raw_bytes.decode("utf-8-sig", errors="replace").strip()
        if not text:
            raise HTTPException(422, "Die Importdatei ist leer.")

        existing_folders = {
            f.name.casefold(): f
            for f in db.query(PasswordFolder).filter_by(owner_id=user.id).all()
        }

        def ensure_folder(folder_name: str):
            clean = (folder_name or "").strip()[:100]
            if not clean:
                return None
            key = clean.casefold()
            if key in existing_folders:
                return existing_folders[key].id
            folder = PasswordFolder(owner_id=user.id, name=clean)
            db.add(folder)
            db.flush()
            existing_folders[key] = folder
            return folder.id

        cipher = password_cipher()
        imported = 0
        imported_passkeys = 0
        user_passkeys = _load_passkeys(user.id)
        existing_cred_ids = {str(pk.get("credentialId", "")) for pk in user_passkeys}
        filename = (file.filename or "").lower()

        if filename.endswith(".json") or text.startswith("{") or text.startswith("["):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise HTTPException(422, "Ungültiges JSON-Format.") from exc
            bw_folders = {}
            if isinstance(data, dict):
                for f in data.get("folders") or []:
                    if isinstance(f, dict) and f.get("id") and f.get("name"):
                        bw_folders[str(f["id"])] = str(f["name"])
                items = data.get("items") or []
            elif isinstance(data, list):
                items = data
            else:
                items = []

            for item in items:
                if not isinstance(item, dict):
                    continue
                login = item.get("login") if isinstance(item.get("login"), dict) else item
                pw = str(login.get("password") or "").strip()[:1000]
                fido2_raw = login.get("fido2Credentials")
                fido2_list = [c for c in fido2_raw if isinstance(c, dict)] if isinstance(fido2_raw, list) else []
                name = str(item.get("name") or "").strip()[:200]
                if not name or (not pw and not fido2_list):
                    continue
                username = str(login.get("username") or "").strip()[:320]
                if not username and fido2_list:
                    username = str(fido2_list[0].get("userName") or "").strip()[:320]
                totp = str(login.get("totp") or "").strip()[:1000]
                notes = str(item.get("notes") or "").strip()[:10000]
                uri = ""
                uris = login.get("uris")
                if isinstance(uris, list) and uris:
                    first_u = uris[0]
                    uri = str(first_u.get("uri") if isinstance(first_u, dict) else first_u or "").strip()[:2048]
                elif isinstance(login.get("uri"), str):
                    uri = login["uri"].strip()[:2048]
                elif fido2_list and fido2_list[0].get("rpId"):
                    uri = "https://" + str(fido2_list[0]["rpId"]).strip()
                if uri and "://" not in uri and "." in uri and " " not in uri:
                    uri = "https://" + uri
                parts = urlsplit(uri)
                if uri and (parts.scheme not in {"http", "https"} or not parts.hostname):
                    uri = ""
                fname = str(item.get("folder") or bw_folders.get(str(item.get("folderId") or ""), "")).strip()
                fid = ensure_folder(fname)
                fields_out = []
                for f_item in (item.get("fields") or [])[:20]:
                    if isinstance(f_item, dict) and f_item.get("name"):
                        fields_out.append({
                            "name": str(f_item["name"])[:100],
                            "value": str(f_item.get("value") or "")[:1000],
                        })
                new_entry = PasswordEntry(
                    owner_id=user.id,
                    folder_id=fid,
                    name=name,
                    username=username,
                    uri=uri,
                    notes=notes,
                    custom_fields=fields_out,
                    favorite=1 if item.get("favorite") else 0,
                    password_encrypted=cipher.encrypt(pw.encode()).decode() if pw else "",
                    totp_encrypted=cipher.encrypt(totp.encode()).decode() if totp else "",
                )
                db.add(new_entry)
                db.flush()
                for cred in fido2_list:
                    enc_pk = _encrypt_passkey_record(cred, new_entry.id, cipher)
                    if enc_pk and enc_pk["credentialId"] not in existing_cred_ids:
                        user_passkeys.append(enc_pk)
                        existing_cred_ids.add(enc_pk["credentialId"])
                        imported_passkeys += 1
                imported += 1
        else:
            reader = csv.DictReader(io.StringIO(text))
            for row in reader:
                if not isinstance(row, dict):
                    continue
                norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                name = (norm.get("name") or norm.get("title") or "")[:200]
                pw = (norm.get("login_password") or norm.get("password") or "")[:1000]
                if not name or not pw:
                    continue
                username = (norm.get("login_username") or norm.get("username") or "")[:320]
                uri = (norm.get("login_uri") or norm.get("url") or norm.get("uri") or "")[:2048]
                if uri and "://" not in uri and "." in uri and " " not in uri:
                    uri = "https://" + uri
                parts = urlsplit(uri)
                if uri and (parts.scheme not in {"http", "https"} or not parts.hostname):
                    uri = ""
                totp = (norm.get("login_totp") or norm.get("totp") or "")[:1000]
                notes = (norm.get("notes") or "")[:10000]
                fid = ensure_folder(norm.get("folder") or "")
                fav = 1 if norm.get("favorite") in {"1", "true", "yes"} else 0
                db.add(PasswordEntry(
                    owner_id=user.id,
                    folder_id=fid,
                    name=name,
                    username=username,
                    uri=uri,
                    notes=notes,
                    custom_fields=[],
                    favorite=fav,
                    password_encrypted=cipher.encrypt(pw.encode()).decode(),
                    totp_encrypted=cipher.encrypt(totp.encode()).decode() if totp else "",
                ))
                imported += 1

        db.commit()
        if imported_passkeys:
            _save_passkeys(user.id, user_passkeys)
        msg = f"{imported} Einträge importiert" + (f" (inkl. {imported_passkeys} Passkeys)" if imported_passkeys else "") + "."
        return RedirectResponse(
            "/agency/passwords?" + urlencode({"notice": msg}),
            status_code=303,
        )

    # ------------------------------------------------------------------
    # Settings, Token Management & Firefox Extension Download
    # ------------------------------------------------------------------

    @app.get("/agency/passwords/settings")
    def password_settings(
        request: Request,
        notice: str = "",
        db=Depends(get_db),
        user=Depends(account),
    ):
        public_url = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/")
        if not public_url:
            public_url = str(request.base_url).rstrip("/")
        tokens = _load_tokens(user.id)
        token_rows = "".join(
            f'<tr><td><strong>{e(str(t.get("name", "Firefox")))}</strong></td>'
            f'<td>{e(str(t.get("created_at", ""))[:19].replace("T", " "))}</td>'
            f'<td>{e(str(t.get("last_used_at", "") or "noch nie")[:19].replace("T", " "))}</td>'
            f'<td><form method="post" action="/agency/passwords/settings/token/revoke" style="margin:0">'
            f'<input type="hidden" name="token_id" value="{e(str(t.get("id", "")))}">'
            f'<button class="danger">Widerrufen</button></form></td></tr>'
            for t in tokens
        )
        body = f'''<style>
        .pw-set-grid{{display:grid;gap:18px;max-width:860px}}
        .pw-box{{background:#fff;border:1px solid #dbe3ec;border-radius:12px;padding:18px}}
        .pw-box h3{{margin-top:0}}
        .pw-copy-row{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
        .pw-copy-row input{{flex:1;min-width:240px;font-family:ui-monospace,Consolas,monospace}}
        .pw-table{{width:100%;border-collapse:collapse;margin-top:10px}}
        .pw-table th,.pw-table td{{text-align:left;padding:8px;border-bottom:1px solid #e2e8f0}}
        .pw-steps{{padding-left:20px;line-height:1.7}}
        .pw-new-token{{background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:14px;margin-top:12px}}
        .danger{{color:#b91c1c}}
        </style>
        <div class="pw-set-grid">
          <p><a href="/agency/passwords">← Zurück zum Passwortmanager</a></p>

          <section class="pw-box">
            <h3>1. Firefox-Erweiterung herunterladen (SAL Passwortmanager)</h3>
            <p>Die Erweiterung funktioniert ähnlich wie Bitwarden: Sie zeigt dir passende Passwörter direkt auf jeder Webseite an, füllt Benutzername &amp; Passwort automatisch ein (per Klick, Inline-Icon oder <code>Strg+Umschalt+L</code>), generiert Live-2FA-Codes (TOTP) und kann neue Logins direkt in deinen SAL-Tresor speichern.</p>
            <p><a class="btn" href="/agency/passwords/extension.zip">🦊 Firefox-Erweiterung herunterladen (.zip)</a></p>
            <ol class="pw-steps">
              <li>ZIP-Datei herunterladen und in einen Ordner entpacken (z. B. <code>SAL-Passwortmanager-Firefox</code>).</li>
              <li>In Firefox <code>about:debugging#/runtime/this-firefox</code> öffnen.</li>
              <li>Auf <strong>„Temporäres Add-on laden…“</strong> klicken und die Datei <code>manifest.json</code> im entpackten Ordner wählen.<br>
              <small class="muted">Hinweis: Für dauerhafte Installation nach Firefox-Neustart kannst du die ZIP-Datei kostenlos über <a href="https://addons.mozilla.org/developers/" target="_blank" rel="noopener noreferrer">addons.mozilla.org</a> als „Unlisted / Selbstverteilung“ signieren lassen.</small></li>
              <li>Auf das neue <strong>SAL-Schlüssel-Symbol</strong> oben rechts in Firefox klicken → Einstellungen → Server-Adresse und Token unten eintragen.</li>
            </ol>
          </section>

          <section class="pw-box">
            <h3>2. Server-Adresse für die Erweiterung</h3>
            <div class="pw-copy-row">
              <input id="sal-server-url" readonly value="{e(public_url)}">
              <button type="button" onclick="navigator.clipboard.writeText(document.getElementById('sal-server-url').value);this.textContent='Kopiert ✓'">Kopieren</button>
            </div>
            <p class="muted" style="margin-bottom:0">Wenn du in Firefox bereits in der SAL Suite angemeldet bist, funktioniert die Erweiterung auch ohne Token – mit einem persönlichen Erweiterungs-Token funktioniert sie jedoch dauerhaft und auch in Container-Tabs zuverlässig.</p>
          </section>

          <section class="pw-box">
            <h3>3. Persönliche Erweiterungs-Tokens</h3>
            <form method="post" action="/agency/passwords/settings/token" class="pw-copy-row">
              <input name="name" maxlength="80" placeholder="Gerätename, z. B. Firefox Büro-PC" required>
              <button type="submit">Neuen Token erstellen</button>
            </form>
            <div id="token-list-wrap">
              {f'<table class="pw-table"><thead><tr><th>Gerät</th><th>Erstellt</th><th>Zuletzt genutzt</th><th></th></tr></thead><tbody>{token_rows}</tbody></table>' if token_rows else '<p class="muted">Noch kein Erweiterungs-Token erstellt.</p>'}
            </div>
          </section>
        </div>'''
        return portal_page(db, user, "home", "Passwortmanager · Firefox-Erweiterung", body, notice)

    @app.post("/agency/passwords/settings/token")
    def password_create_token(
        request: Request,
        name: str = Form("Firefox-Erweiterung"),
        db=Depends(get_db),
        user=Depends(account),
    ):
        clean_name = valid_vault_text(name, 80) or "Firefox-Erweiterung"
        raw_token, _ = _create_extension_token(user.id, clean_name)
        public_url = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
        body = f'''<div style="max-width:740px;background:#fff;border:1px solid #86efac;border-radius:12px;padding:20px">
          <h2>Neuer Erweiterungs-Token für „{e(clean_name)}“</h2>
          <p><strong>Wichtig:</strong> Dieser Token wird aus Sicherheitsgründen nur <strong>einmal</strong> angezeigt. Kopiere ihn jetzt und füge ihn in den Einstellungen der Firefox-Erweiterung ein.</p>
          <label>Server-Adresse<input readonly value="{e(public_url)}" style="width:100%;font-family:ui-monospace,monospace"></label>
          <label style="display:block;margin-top:12px">Erweiterungs-Token
            <div style="display:flex;gap:8px;margin-top:4px">
              <input id="created-token" readonly value="{e(raw_token)}" style="flex:1;font-family:ui-monospace,monospace">
              <button type="button" onclick="navigator.clipboard.writeText(document.getElementById('created-token').value);this.textContent='Kopiert ✓'">Kopieren</button>
            </div>
          </label>
          <p style="margin-top:16px"><a class="btn" href="/agency/passwords/settings">Zurück zu den Einstellungen</a></p>
        </div>'''
        return portal_page(db, user, "home", "Erweiterungs-Token erstellt", body, "Token erfolgreich erstellt.")

    @app.post("/agency/passwords/settings/token/revoke")
    def password_revoke_token(token_id: str = Form(...), db=Depends(get_db), user=Depends(account)):
        tokens = [t for t in _load_tokens(user.id) if str(t.get("id")) != token_id]
        _save_tokens(user.id, tokens)
        return RedirectResponse(
            "/agency/passwords/settings?" + urlencode({"notice": "Erweiterungs-Token widerrufen."}),
            status_code=303,
        )

    @app.get("/agency/passwords/extension.zip")
    def password_extension_zip(request: Request, user=Depends(account)):
        ext_dir = Path(__file__).resolve().parent.parent / "firefox-extension"
        if not ext_dir.is_dir():
            raise HTTPException(404, "Firefox-Erweiterung wurde auf dem Server nicht gefunden.")
        public_url = os.getenv("SAL_PUBLIC_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(ext_dir.rglob("*")):
                if path.is_file():
                    rel = path.relative_to(ext_dir).as_posix()
                    zf.write(path, arcname=rel)
            zf.writestr(
                "default-config.json",
                json.dumps({"serverUrl": public_url}, ensure_ascii=False, indent=2),
            )
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="sal-passwortmanager-firefox.zip"',
                **_api_headers(),
            },
        )

    # ------------------------------------------------------------------
    # Firefox Extension REST API
    # ------------------------------------------------------------------

    @app.get("/agency/api/extension/passwords/status")
    def extension_passwords_status(db=Depends(get_db), user=Depends(extension_user)):
        count = db.query(PasswordEntry).filter_by(owner_id=user.id).count()
        return JSONResponse(
            {
                "ok": True,
                "user": {
                    "id": user.id,
                    "name": getattr(user, "name", "") or getattr(user, "username", "") or f"Benutzer {user.id}",
                },
                "count": count,
            },
            headers=_api_headers(),
        )

    @app.get("/agency/api/extension/passwords/items")
    def extension_passwords_items(
        url: str = "",
        q: str = "",
        folder_id: int = None,
        favorites: int = 0,
        db=Depends(get_db),
        user=Depends(extension_user),
    ):
        folders = db.query(PasswordFolder).filter_by(owner_id=user.id).order_by(PasswordFolder.name).all()
        folder_map = {f.id: f.name for f in folders}
        pk_counts: dict[int, int] = {}
        for pk in _load_passkeys(user.id):
            eid = pk.get("entry_id")
            if isinstance(eid, int):
                pk_counts[eid] = pk_counts.get(eid, 0) + 1
        entries = db.query(PasswordEntry).filter_by(owner_id=user.id).all()

        needle = (q or "").strip().casefold()
        url_filter = (url or "").strip()
        results = []
        for entry in entries:
            if favorites and not entry.favorite:
                continue
            if folder_id and entry.folder_id != folder_id:
                continue
            score = _match_score(entry.uri or "", url_filter) if url_filter else 0
            if url_filter and score == 0:
                continue
            if needle:
                haystack = " ".join([
                    entry.name or "",
                    entry.username or "",
                    entry.uri or "",
                    entry.notes or "",
                    folder_map.get(entry.folder_id, ""),
                ]).casefold()
                if needle not in haystack:
                    continue
            results.append(_serialize_entry(entry, folder_map, match_score=score, passkey_count=pk_counts.get(entry.id, 0)))

        results.sort(key=lambda item: (-item["match_score"], not item["favorite"], item["name"].casefold()))
        return JSONResponse(
            {
                "items": results,
                "folders": [{"id": f.id, "name": f.name} for f in folders],
                "total": len(results),
            },
            headers=_api_headers(),
        )

    @app.post("/agency/api/extension/passwords/items")
    def extension_passwords_create(
        payload: ExtensionPasswordPayload,
        db=Depends(get_db),
        user=Depends(extension_user),
    ):
        name = valid_vault_text(payload.name, 200)
        username = valid_vault_text(payload.username, 320)
        password = valid_vault_text(payload.password, 1000)
        uri = _clean_uri(payload.uri, valid_vault_text)
        notes = valid_vault_text(payload.notes, 10000)
        totp = valid_vault_text(payload.totp, 1000)
        if not name or not password:
            raise HTTPException(422, "Name und Passwort sind erforderlich.")
        folder = user_password_folder(db, user, payload.folder_id) if payload.folder_id else None
        cipher = password_cipher()
        entry = PasswordEntry(
            owner_id=user.id,
            folder_id=folder.id if folder else None,
            name=name,
            username=username,
            uri=uri,
            notes=notes,
            custom_fields=[],
            favorite=1 if payload.favorite else 0,
            password_encrypted=cipher.encrypt(password.encode()).decode(),
            totp_encrypted=cipher.encrypt(totp.encode()).decode() if totp else "",
        )
        db.add(entry)
        db.commit()
        db.refresh(entry)
        folder_map = {folder.id: folder.name} if folder else {}
        return JSONResponse(
            {"ok": True, "item": _serialize_entry(entry, folder_map)},
            status_code=201,
            headers=_api_headers(),
        )

    @app.post("/agency/api/extension/passwords/items/{entry_id}/update")
    def extension_passwords_update(
        entry_id: int,
        payload: ExtensionPasswordPayload,
        db=Depends(get_db),
        user=Depends(extension_user),
    ):
        entry = db.get(PasswordEntry, entry_id)
        if not entry or entry.owner_id != user.id:
            raise HTTPException(404, "Eintrag nicht gefunden.")
        name = valid_vault_text(payload.name, 200)
        username = valid_vault_text(payload.username, 320)
        password = valid_vault_text(payload.password, 1000)
        uri = _clean_uri(payload.uri, valid_vault_text)
        notes = valid_vault_text(payload.notes, 10000)
        totp = valid_vault_text(payload.totp, 1000)
        if not name or not password:
            raise HTTPException(422, "Name und Passwort sind erforderlich.")
        folder = user_password_folder(db, user, payload.folder_id) if payload.folder_id else None
        cipher = password_cipher()
        entry.name = name
        entry.folder_id = folder.id if folder else None
        entry.username = username
        entry.uri = uri
        entry.notes = notes
        entry.favorite = 1 if payload.favorite else 0
        entry.password_encrypted = cipher.encrypt(password.encode()).decode()
        entry.totp_encrypted = cipher.encrypt(totp.encode()).decode() if totp else ""
        db.commit()
        db.refresh(entry)
        folder_map = {folder.id: folder.name} if folder else {}
        return JSONResponse(
            {"ok": True, "item": _serialize_entry(entry, folder_map)},
            headers=_api_headers(),
        )

    @app.get("/agency/api/extension/passwords/passkeys")
    def extension_passkeys_list(
        rp_id: str = "",
        db=Depends(get_db),
        user=Depends(extension_user),
    ):
        entries = {e.id: e for e in db.query(PasswordEntry).filter_by(owner_id=user.id).all()}
        out = []
        for pk in _load_passkeys(user.id):
            if rp_id and not _rp_matches(pk.get("rpId", ""), rp_id):
                continue
            dec = _decrypt_passkey_record(pk, include_secret=True)
            if not dec.get("keyValue"):
                continue
            ent = entries.get(pk.get("entry_id"))
            dec["entry_name"] = ent.name if ent else (dec.get("rpName") or dec.get("rpId"))
            out.append(dec)
        return JSONResponse({"passkeys": out, "total": len(out)}, headers=_api_headers())

    @app.post("/agency/api/extension/passwords/passkeys")
    def extension_passkeys_create(
        payload: ExtensionPasskeyPayload,
        db=Depends(get_db),
        user=Depends(extension_user),
    ):
        rp_id = (payload.rpId or "").strip().lower().rstrip(".")
        if not rp_id or not payload.credentialId.strip() or not payload.keyValue.strip():
            raise HTTPException(422, "Ungültige Passkey-Daten.")
        cipher = password_cipher()

        entry = None
        if payload.entry_id:
            cand = db.get(PasswordEntry, payload.entry_id)
            if cand and cand.owner_id == user.id:
                entry = cand
        if not entry:
            # Reuse existing entry for same domain + username if present
            for cand in db.query(PasswordEntry).filter_by(owner_id=user.id).all():
                if _match_score(cand.uri or "", "https://" + rp_id) >= 2 and (
                    not payload.userName or (cand.username or "").strip().lower() == payload.userName.strip().lower()
                ):
                    entry = cand
                    break
        if not entry:
            uri = payload.uri.strip() or ("https://" + rp_id)
            try:
                uri = _clean_uri(uri, valid_vault_text)
            except HTTPException:
                uri = "https://" + rp_id
            entry = PasswordEntry(
                owner_id=user.id,
                folder_id=None,
                name=(payload.rpName or rp_id)[:200],
                username=(payload.userName or "")[:320],
                uri=uri,
                notes="",
                custom_fields=[],
                favorite=0,
                password_encrypted="",
                totp_encrypted="",
            )
            db.add(entry)
            db.commit()
            db.refresh(entry)

        rec = _encrypt_passkey_record(payload.model_dump(), entry.id, cipher)
        if not rec:
            raise HTTPException(422, "Passkey konnte nicht verschlüsselt werden.")
        all_pks = _load_passkeys(user.id)
        all_pks = [pk for pk in all_pks if pk.get("credentialId") != rec["credentialId"]]
        all_pks.insert(0, rec)
        _save_passkeys(user.id, all_pks)
        dec = _decrypt_passkey_record(rec, include_secret=False)
        dec["entry_name"] = entry.name
        return JSONResponse({"ok": True, "passkey": dec}, status_code=201, headers=_api_headers())

    @app.post("/agency/api/extension/passwords/passkeys/{cred_id}/counter")
    def extension_passkeys_counter(
        cred_id: str,
        user=Depends(extension_user),
    ):
        all_pks = _load_passkeys(user.id)
        updated = False
        new_val = 0
        for pk in all_pks:
            if pk.get("credentialId") == cred_id:
                new_val = int(pk.get("counter") or 0) + 1
                pk["counter"] = new_val
                updated = True
                break
        if updated:
            _save_passkeys(user.id, all_pks)
        return JSONResponse({"ok": updated, "counter": new_val}, headers=_api_headers())
