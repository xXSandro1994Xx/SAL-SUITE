"""Integrated 3-Pane IMAP / SMTP Email Client for SAL Chat."""
from __future__ import annotations

import email
import email.policy
import html as _html
import imaplib
import os
import re
import smtplib
import ssl
from email.header import decode_header
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from typing import Any, Callable, Dict, List
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from .mail_settings import discover, check
from .db import DBAdapter, get_db, utc_now_iso


class MailAccountCreatePayload(BaseModel):
    label: str = "SAL Mail"
    email_address: str
    username: str = ""
    password: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_ssl: bool = True
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: str = "starttls"  # 'starttls' | 'ssl'


class MailSendPayload(BaseModel):
    to: str
    cc: str = ""
    subject: str
    body: str
    in_reply_to: str = ""


def _decode_mime_words(raw: str) -> str:
    if not raw:
        return ""
    parts = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", "replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", "replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _sanitize_email_html(raw_html: str) -> str:
    cleaned = re.sub(r"<(script|style|iframe|object|embed|form|base)[^>]*>.*?</\1>", "", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"<(script|iframe|object|embed|base)[^>]*/?>", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", cleaned, flags=re.I | re.S)
    cleaned = re.sub(r"\son[a-z]+\s*=\s*[^\s>]+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"(href|src)\s*=\s*(['\"])\s*javascript:[^'\"]*\2", r'\1="#"', cleaned, flags=re.I)
    return cleaned


def _open_imap(acc: Dict[str, Any]) -> imaplib.IMAP4:
    host = str(acc["imap_host"]).strip()
    port = int(acc.get("imap_port") or 993)
    use_ssl = bool(acc.get("imap_ssl", True))
    ctx = ssl.create_default_context()
    conn: imaplib.IMAP4
    if use_ssl:
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=12)
    else:
        conn = imaplib.IMAP4(host, port, timeout=12)
        conn.starttls(ssl_context=ctx)
    conn.login(str(acc["username"]), str(acc["password"]))
    return conn


def _friendly_folder_label(name: str) -> tuple[str, str, int]:
    low = name.lower()
    if low == "inbox":
        return ("Posteingang", "📥", 0)
    if any(k in low for k in ("sent", "gesendet")):
        return ("Gesendet", "📤", 1)
    if any(k in low for k in ("draft", "entw")):
        return ("Entwürfe", "📝", 2)
    if any(k in low for k in ("trash", "papierkorb", "deleted")):
        return ("Papierkorb", "🗑", 3)
    if any(k in low for k in ("junk", "spam")):
        return ("Spam", "⚠️", 4)
    if any(k in low for k in ("archive", "archiv")):
        return ("Archiv", "📦", 5)
    short = name.split("/")[-1].split(".")[-1]
    return (short, "📁", 10)


def _quote_imap_box(folder: str) -> str:
    clean = folder.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{clean}"'


def build_mail_router(require_auth: Callable[[Request, DBAdapter], Dict[str, Any]]) -> APIRouter:
    router = APIRouter(prefix="/api/mail", tags=["mail"])

    def _get_owned_account(db: DBAdapter, me_id: int, acc_id: int) -> Dict[str, Any]:
        row = db.fetch_one("SELECT * FROM chat_mail_accounts WHERE id = %s AND owner_id = %s", (acc_id, me_id))
        if not row:
            raise HTTPException(404, "E-Mail-Konto nicht gefunden.")
        return dict(row)

    @router.get("/accounts")
    def list_accounts(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            rows = db.fetch_all(
                """SELECT id, label, email_address, imap_host, imap_port, imap_ssl,
                          smtp_host, smtp_port, smtp_security, username, created_at
                   FROM chat_mail_accounts WHERE owner_id = %s ORDER BY id""",
                (int(me["id"]),),
            )
            default_host = os.environ.get("SAL_MAIL_HOST", "example.local").strip() or "example.local"
            return {"default_mail_host": default_host, "accounts": [dict(r) for r in rows]}

    def candidate(payload, old=None):
        data = payload.model_dump()
        data['email_address'] = payload.email_address.strip()
        data['username'] = payload.username.strip() or data['email_address']
        data['password'] = payload.password or (old or {}).get('password', '')
        data['label'] = payload.label.strip() or data['email_address']
        if '@' not in data['email_address'] or not data['password']:
            raise HTTPException(400, 'E-Mail-Adresse und Passwort erforderlich.')
        for key in ('imap_host', 'smtp_host'):
            data[key] = data[key].strip()
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}', data[key]):
                raise HTTPException(400, 'Ungültiger Servername.')
        if data['imap_port'] not in (143, 993) or data['smtp_port'] not in (465, 587, 25) or data['smtp_security'] not in ('ssl', 'starttls'):
            raise HTTPException(400, 'Ungültige Mailports oder TLS-Einstellungen.')
        return data

    @router.get('/discover')
    def discover_settings(request: Request, address: str):
        with get_db() as db:
            require_auth(request, db)
        return discover(address, os.environ.get('SAL_MAIL_HOST', 'example.local'))

    @router.post('/test')
    def test_settings(payload: MailAccountCreatePayload, request: Request, acc_id: int = 0):
        with get_db() as db:
            me = require_auth(request, db)
            old = _get_owned_account(db, int(me['id']), acc_id) if acc_id else None
        return check(candidate(payload, old), _open_imap)

    def save(payload, request, acc_id=0):
        with get_db() as db:
            me = require_auth(request, db)
            owner = int(me['id'])
            old = _get_owned_account(db, owner, acc_id) if acc_id else None
        data = candidate(payload, old)
        result = check(data, _open_imap)
        if not result['ok']:
            raise HTTPException(400, 'IMAP: ' + result['imap']['detail'] + ' SMTP: ' + result['smtp']['detail'])
        keys = ('label','email_address','imap_host','imap_port','imap_ssl','smtp_host','smtp_port','smtp_security','username','password')
        values = tuple(data[k] for k in keys)
        with get_db() as db:
            if acc_id:
                db.execute('UPDATE chat_mail_accounts SET ' + ', '.join(k+' = %s' for k in keys) + ' WHERE id = %s AND owner_id = %s', values + (acc_id, owner))
            else:
                acc_id = int(db.insert_id('INSERT INTO chat_mail_accounts (owner_id,' + ','.join(keys) + ',created_at) VALUES (' + ','.join(['%s']*12) + ')', (owner,) + values + (utc_now_iso(),)))
        return {'ok': True, 'id': acc_id}

    @router.post('/accounts')
    def add_account(payload: MailAccountCreatePayload, request: Request):
        return save(payload, request)

    @router.put('/accounts/{acc_id}')
    def update_account(acc_id: int, payload: MailAccountCreatePayload, request: Request):
        return save(payload, request, acc_id)

    @router.delete("/accounts/{acc_id}")
    def delete_account(acc_id: int, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            db.execute("DELETE FROM chat_mail_accounts WHERE id = %s AND owner_id = %s", (acc_id, int(me["id"])))
            return {"ok": True}

    @router.get("/accounts/{acc_id}/folders")
    def list_folders(acc_id: int, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            acc = _get_owned_account(db, int(me["id"]), acc_id)

        folders: List[Dict[str, Any]] = []
        try:
            conn = _open_imap(acc)
            try:
                typ, data = conn.list()
                if typ == "OK" and data:
                    for line in data:
                        if not line:
                            continue
                        s = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
                        if "\\Noselect" in s:
                            continue
                        m = re.search(r'"([^"]+)"\s*$', s)
                        fname = m.group(1) if m else s.rsplit(" ", 1)[-1].strip('"')
                        if not fname:
                            continue
                        label, icon, prio = _friendly_folder_label(fname)
                        unseen = 0
                        if prio <= 1:
                            try:
                                st_typ, st_data = conn.status(_quote_imap_box(fname), "(UNSEEN)")
                                if st_typ == "OK" and st_data and st_data[0]:
                                    st_s = st_data[0].decode("utf-8", "replace")
                                    um = re.search(r"UNSEEN\s+(\d+)", st_s)
                                    if um:
                                        unseen = int(um.group(1))
                            except Exception:
                                pass
                        folders.append({"name": fname, "label": label, "icon": icon, "unread": unseen, "_prio": prio})
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except Exception as exc:
            raise HTTPException(502, f"Postfächer konnten nicht geladen werden: {exc}")

        folders.sort(key=lambda x: (x["_prio"], x["label"].lower()))
        for f in folders:
            f.pop("_prio", None)
        if not folders:
            folders.append({"name": "INBOX", "label": "Posteingang", "icon": "📥", "unread": 0})
        return {"folders": folders}

    @router.get("/accounts/{acc_id}/messages")
    def list_messages(acc_id: int, request: Request, folder: str = Query("INBOX"), q: str = Query(""), limit: int = Query(40, ge=1, le=100)):
        with get_db() as db:
            me = require_auth(request, db)
            acc = _get_owned_account(db, int(me["id"]), acc_id)

        items: List[Dict[str, Any]] = []
        try:
            conn = _open_imap(acc)
            try:
                typ, _ = conn.select(_quote_imap_box(unquote(folder)), readonly=True)
                if typ != "OK":
                    raise HTTPException(404, "Postfach nicht gefunden.")
                typ, uid_data = conn.uid("search", None, "ALL")
                if typ == "OK" and uid_data and uid_data[0]:
                    all_uids = uid_data[0].split()
                    recent_uids = list(reversed(all_uids[-limit:]))
                    if recent_uids:
                        uid_set = b",".join(recent_uids)
                        ftyp, fdata = conn.uid("fetch", uid_set, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)])")
                        if ftyp == "OK" and fdata:
                            by_uid: Dict[str, Dict[str, Any]] = {}
                            for part in fdata:
                                if not isinstance(part, tuple) or len(part) < 2:
                                    continue
                                meta = part[0].decode("utf-8", "replace")
                                um = re.search(r"UID\s+(\d+)", meta)
                                if not um:
                                    continue
                                uid_str = um.group(1)
                                seen = "\\Seen" in meta
                                msg = email.message_from_bytes(part[1])
                                subj = _decode_mime_words(msg.get("Subject", "")) or "(Kein Betreff)"
                                raw_from = _decode_mime_words(msg.get("From", ""))
                                fn_name, fn_addr = parseaddr(raw_from)
                                raw_to = _decode_mime_words(msg.get("To", ""))
                                dt_str = msg.get("Date", "")
                                by_uid[uid_str] = {
                                    "uid": uid_str,
                                    "subject": subj,
                                    "from_name": fn_name or fn_addr or raw_from,
                                    "from_addr": fn_addr or raw_from,
                                    "to": raw_to,
                                    "date": dt_str,
                                    "seen": seen,
                                }
                            needle = (q or "").strip().lower()
                            for u_b in recent_uids:
                                u_s = u_b.decode("ascii", "ignore")
                                entry = by_uid.get(u_s)
                                if not entry:
                                    continue
                                if needle and needle not in entry["subject"].lower() and needle not in entry["from_name"].lower() and needle not in entry["from_addr"].lower():
                                    continue
                                items.append(entry)
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(502, f"E-Mails konnten nicht geladen werden: {exc}")

        return {"folder": folder, "messages": items}

    @router.get("/accounts/{acc_id}/messages/{uid}")
    def read_message(acc_id: int, uid: str, request: Request, folder: str = Query("INBOX")):
        if not uid.isdigit():
            raise HTTPException(400, "Ungültige Nachrichten-UID.")
        with get_db() as db:
            me = require_auth(request, db)
            acc = _get_owned_account(db, int(me["id"]), acc_id)

        try:
            conn = _open_imap(acc)
            try:
                typ, _ = conn.select(_quote_imap_box(unquote(folder)), readonly=False)
                if typ != "OK":
                    raise HTTPException(404, "Postfach nicht gefunden.")
                ftyp, fdata = conn.uid("fetch", uid.encode("ascii"), "(RFC822)")
                if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
                    raise HTTPException(404, "E-Mail nicht gefunden.")
                raw_bytes = fdata[0][1]
                msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
                subj = str(msg.get("Subject", "")) or "(Kein Betreff)"
                raw_from = str(msg.get("From", ""))
                fn_name, fn_addr = parseaddr(raw_from)
                raw_to = str(msg.get("To", ""))
                raw_cc = str(msg.get("Cc", ""))
                dt_str = str(msg.get("Date", ""))
                msg_id = str(msg.get("Message-ID", ""))

                text_body = ""
                html_body = ""
                attachments: List[Dict[str, Any]] = []

                if msg.is_multipart():
                    for part in msg.walk():
                        cdisp = str(part.get_content_disposition() or "")
                        ctype = part.get_content_type()
                        fname = part.get_filename()
                        if fname or cdisp == "attachment":
                            payload_bytes = part.get_payload(decode=True) or b""
                            attachments.append({"filename": fname or "anhang", "mime": ctype, "size": len(payload_bytes)})
                            continue
                        if ctype == "text/plain" and not text_body:
                            try:
                                text_body = part.get_content()
                            except Exception:
                                text_body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
                        elif ctype == "text/html" and not html_body:
                            try:
                                html_body = part.get_content()
                            except Exception:
                                html_body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
                else:
                    ctype = msg.get_content_type()
                    try:
                        content = msg.get_content()
                    except Exception:
                        content = (msg.get_payload(decode=True) or b"").decode("utf-8", "replace")
                    if ctype == "text/html":
                        html_body = str(content)
                    else:
                        text_body = str(content)

                safe_html = _sanitize_email_html(html_body) if html_body else f"<pre style='white-space:pre-wrap;font-family:inherit;margin:0;'>{_html.escape(text_body)}</pre>"
                return {
                    "uid": uid,
                    "subject": subj,
                    "from_name": fn_name or fn_addr or raw_from,
                    "from_addr": fn_addr or raw_from,
                    "to": raw_to,
                    "cc": raw_cc,
                    "date": dt_str,
                    "message_id": msg_id,
                    "text": text_body,
                    "html": safe_html,
                    "attachments": attachments,
                }
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(502, f"E-Mail konnte nicht geöffnet werden: {exc}")

    @router.post("/accounts/{acc_id}/send")
    def send_message(acc_id: int, payload: MailSendPayload, request: Request):
        to_clean = payload.to.strip()
        if not to_clean or "@" not in to_clean:
            raise HTTPException(400, "Bitte einen gültigen Empfänger (An) eingeben.")
        with get_db() as db:
            me = require_auth(request, db)
            acc = _get_owned_account(db, int(me["id"]), acc_id)

        em = EmailMessage()
        em["From"] = formataddr((acc.get("label") or me["name"], acc["email_address"]))
        em["To"] = to_clean
        if payload.cc.strip():
            em["Cc"] = payload.cc.strip()
        em["Subject"] = payload.subject.strip() or "(Kein Betreff)"
        if payload.in_reply_to.strip():
            em["In-Reply-To"] = payload.in_reply_to.strip()
            em["References"] = payload.in_reply_to.strip()
        em.set_content(payload.body or "")

        host = str(acc["smtp_host"]).strip()
        port = int(acc.get("smtp_port") or 587)
        sec = str(acc.get("smtp_security") or "starttls")
        ctx = ssl.create_default_context()

        try:
            if sec == "ssl" or port == 465:
                with smtplib.SMTP_SSL(host, port, context=ctx, timeout=15) as smtp:
                    smtp.login(str(acc["username"]), str(acc["password"]))
                    smtp.send_message(em)
            else:
                with smtplib.SMTP(host, port, timeout=15) as smtp:
                    smtp.ehlo()
                    smtp.starttls(context=ctx)
                    smtp.ehlo()
                    smtp.login(str(acc["username"]), str(acc["password"]))
                    smtp.send_message(em)
        except Exception as exc:
            raise HTTPException(502, f"E-Mail-Versand fehlgeschlagen: {exc}")

        # Best-effort save to Sent folder via IMAP
        try:
            conn = _open_imap(acc)
            try:
                raw_msg = em.as_bytes()
                for sent_box in ("Sent", "INBOX.Sent", "Gesendet"):
                    typ, _ = conn.select(_quote_imap_box(sent_box))
                    if typ == "OK":
                        conn.append(_quote_imap_box(sent_box), "\\Seen", None, raw_msg)
                        break
            finally:
                conn.logout()
        except Exception:
            pass

        return {"ok": True}

    @router.delete("/accounts/{acc_id}/messages/{uid}")
    def delete_message(acc_id: int, uid: str, request: Request, folder: str = Query("INBOX")):
        if not uid.isdigit():
            raise HTTPException(400, "Ungültige Nachrichten-UID.")
        with get_db() as db:
            me = require_auth(request, db)
            acc = _get_owned_account(db, int(me["id"]), acc_id)

        try:
            conn = _open_imap(acc)
            try:
                typ, _ = conn.select(_quote_imap_box(unquote(folder)), readonly=False)
                if typ == "OK":
                    conn.uid("store", uid.encode("ascii"), "+FLAGS", "(\\Deleted)")
                    conn.expunge()
            finally:
                conn.logout()
        except Exception as exc:
            raise HTTPException(502, f"Löschen fehlgeschlagen: {exc}")
        return {"ok": True}

    return router
