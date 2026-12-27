"""Per-Identity Address Book with vCard (.vcf) Import/Export, SAL Agency CardDAV (Radicale) & External CardDAV Sync."""
from __future__ import annotations

import ipaddress
import os
import quopri
import re
import secrets
import socket
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from .db import DBAdapter, get_db, utc_now_iso


class AddressContactPayload(BaseModel):
    display_name: str
    given_name: str = ""
    family_name: str = ""
    phone: str = ""
    email: str = ""
    organization: str = ""
    notes: str = ""


class VCardImportPayload(BaseModel):
    vcard_text: str


class CardDavConfigPayload(BaseModel):
    mode: str = "none"  # 'none' | 'sal' | 'custom'
    server_url: str = ""
    username: str = ""
    password: str = ""
    book_name: str = "contacts"


def _unescape_vcard(val: str) -> str:
    return (
        val.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _escape_vcard(val: str) -> str:
    return (
        (val or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def parse_vcards(vcf_text: str) -> List[Dict[str, str]]:
    if not vcf_text:
        return []
    unfolded = re.sub(r"\r?\n[ \t]", "", vcf_text)
    blocks = re.findall(r"BEGIN:VCARD.*?END:VCARD", unfolded, flags=re.IGNORECASE | re.DOTALL)
    out: List[Dict[str, str]] = []
    for block in blocks:
        fields: Dict[str, List[str]] = {}
        for line in block.splitlines():
            if ":" not in line:
                continue
            head, raw_val = line.split(":", 1)
            parts = head.split(";")
            key = parts[0].strip().upper()
            params_up = head.upper()
            val = raw_val.strip()
            if "ENCODING=QUOTED-PRINTABLE" in params_up:
                try:
                    val = quopri.decodestring(val.encode("latin-1", "ignore")).decode("utf-8", "replace")
                except Exception:
                    pass
            fields.setdefault(key, []).append(_unescape_vcard(val))

        fn = (fields.get("FN") or [""])[0]
        n_raw = (fields.get("N") or [""])[0]
        n_parts = n_raw.split(";")
        family = n_parts[0].strip() if len(n_parts) > 0 else ""
        given = n_parts[1].strip() if len(n_parts) > 1 else ""
        if not fn:
            fn = f"{given} {family}".strip() or (fields.get("EMAIL") or fields.get("TEL") or ["Kontakt"])[0]
        uid = (fields.get("UID") or [""])[0].strip() or f"salchat-{secrets.token_hex(8)}"
        phone = (fields.get("TEL") or [""])[0]
        email_val = (fields.get("EMAIL") or [""])[0]
        org = (fields.get("ORG") or [""])[0].replace(";", " ").strip()
        note = (fields.get("NOTE") or [""])[0]
        out.append(
            {
                "uid": uid[:180],
                "display_name": fn[:160] or "Kontakt",
                "given_name": given[:80],
                "family_name": family[:80],
                "phone": phone[:60],
                "email": email_val[:160],
                "organization": org[:120],
                "notes": note[:600],
                "raw_vcard": block.strip(),
            }
        )
    return out


def build_vcard(c: Dict[str, Any]) -> str:
    uid = str(c.get("uid") or f"salchat-{secrets.token_hex(8)}")
    fn = str(c.get("display_name") or "Kontakt").strip()
    given = str(c.get("given_name") or "").strip()
    family = str(c.get("family_name") or "").strip()
    if not given and not family and " " in fn:
        given, family = fn.split(" ", 1)
    elif not given and not family:
        given = fn
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"UID:{_escape_vcard(uid)}",
        f"FN:{_escape_vcard(fn)}",
        f"N:{_escape_vcard(family)};{_escape_vcard(given)};;;",
    ]
    if c.get("phone"):
        lines.append(f"TEL;TYPE=CELL:{_escape_vcard(str(c['phone']))}")
    if c.get("email"):
        lines.append(f"EMAIL;TYPE=INTERNET:{_escape_vcard(str(c['email']))}")
    if c.get("organization"):
        lines.append(f"ORG:{_escape_vcard(str(c['organization']))}")
    if c.get("notes"):
        lines.append(f"NOTE:{_escape_vcard(str(c['notes']))}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def _match_sal_account(db: DBAdapter, me_id: int, display_name: str, phone: str, email_addr: str) -> Optional[int]:
    em = (email_addr or "").strip().lower()
    ph_digits = re.sub(r"\D+", "", phone or "")
    if ph_digits.startswith("00"):
        ph_digits = ph_digits[2:]
    elif ph_digits.startswith("0") and len(ph_digits) >= 6:
        ph_digits = ph_digits.lstrip("0")

    rows = db.fetch_all(
        """SELECT id, coalesce(suite_name, name) AS name, handle, email, contact_email, phone, channel
           FROM accounts WHERE id <> %s AND merged_into IS NULL""",
        (me_id,),
    )
    for r in rows:
        aid = int(r["id"])
        if em:
            r_em1 = (r.get("contact_email") or "").strip().lower()
            r_em2 = (r.get("email") or "").strip().lower()
            if em in (r_em1, r_em2):
                return aid
        if len(ph_digits) >= 5 and r.get("phone"):
            r_ph = re.sub(r"\D+", "", str(r["phone"]))
            if r_ph and (ph_digits in r_ph or r_ph.endswith(ph_digits)):
                return aid
    dn_low = (display_name or "").strip().lower()
    if dn_low:
        for r in rows:
            if (r.get("name") or "").strip().lower() == dn_low or (r.get("handle") or "").strip().lower() == dn_low.lstrip("@"):
                return int(r["id"])
    return None


def _upsert_contact(db: DBAdapter, owner_id: int, item: Dict[str, Any], href: str = "") -> int:
    uid = str(item.get("uid") or f"salchat-{secrets.token_hex(8)}")[:180]
    dn = str(item.get("display_name") or "Kontakt").strip()[:160] or "Kontakt"
    given = str(item.get("given_name") or "").strip()[:80]
    family = str(item.get("family_name") or "").strip()[:80]
    phone = str(item.get("phone") or "").strip()[:60]
    email_val = str(item.get("email") or "").strip()[:160]
    org = str(item.get("organization") or "").strip()[:120]
    notes = str(item.get("notes") or "").strip()[:600]
    linked_id = _match_sal_account(db, owner_id, dn, phone, email_val)
    raw = str(item.get("raw_vcard") or "") or build_vcard(
        {
            "uid": uid,
            "display_name": dn,
            "given_name": given,
            "family_name": family,
            "phone": phone,
            "email": email_val,
            "organization": org,
            "notes": notes,
        }
    )
    now_iso = utc_now_iso()
    existing = db.fetch_one("SELECT id, carddav_href FROM chat_address_contacts WHERE owner_id = %s AND uid = %s", (owner_id, uid))
    if existing:
        cid = int(existing["id"])
        final_href = href or existing.get("carddav_href") or ""
        db.execute(
            """UPDATE chat_address_contacts
               SET display_name = %s, given_name = %s, family_name = %s, phone = %s, email = %s,
                   organization = %s, notes = %s, linked_account_id = %s, carddav_href = %s,
                   raw_vcard = %s, updated_at = %s
               WHERE id = %s""",
            (dn, given, family, phone, email_val, org, notes, linked_id, final_href, raw, now_iso, cid),
        )
        return cid
    return int(
        db.insert_id(
            """INSERT INTO chat_address_contacts(
                   owner_id, uid, display_name, given_name, family_name, phone, email,
                   organization, notes, linked_account_id, carddav_href, raw_vcard, updated_at
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (owner_id, uid, dn, given, family, phone, email_val, org, notes, linked_id, href, raw, now_iso),
        )
    )


def _validate_external_carddav_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    parts = urlsplit(u)
    if parts.scheme not in ("https", "http") or not parts.netloc:
        raise HTTPException(400, "Bitte eine gültige CardDAV-URL (https://...) angeben.")
    host = (parts.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise HTTPException(400, "Lokale Adressen sind für externes CardDAV nicht erlaubt.")
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(host))
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise HTTPException(400, "Interne Netzwerk-IPs sind für externes CardDAV nicht erlaubt.")
    except HTTPException:
        raise
    except Exception:
        pass
    return u.rstrip("/") + "/"


def _carddav_sync_collection(
    db: DBAdapter,
    owner_id: int,
    base_collection_url: str,
    headers: Dict[str, str],
    auth: Optional[tuple[str, str]] = None,
    ensure_mkcol: bool = False,
) -> Dict[str, int]:
    propfind_xml = b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
    pulled = 0
    pushed = 0

    with httpx.Client(timeout=15.0, follow_redirects=True, auth=auth) as client:
        req_headers = {**headers, "Depth": "1", "Content-Type": "application/xml; charset=utf-8"}
        res = client.request("PROPFIND", base_collection_url, content=propfind_xml, headers=req_headers)
        if res.status_code == 404 and ensure_mkcol:
            mkcol_xml = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:mkcol xmlns:d="DAV:" xmlns:VC="urn:ietf:params:xml:ns:carddav">'
                b"<d:set><d:prop><d:resourcetype><d:collection/><VC:addressbook/></d:resourcetype>"
                b"<d:displayname>SAL Chat Adressbuch</d:displayname></d:prop></d:set></d:mkcol>"
            )
            client.request("MKCOL", base_collection_url, content=mkcol_xml, headers={**headers, "Content-Type": "application/xml; charset=utf-8"})
            res = client.request("PROPFIND", base_collection_url, content=propfind_xml, headers=req_headers)

        if res.status_code not in (200, 207):
            raise HTTPException(502, f"CardDAV-Server antwortete mit HTTP {res.status_code}.")

        try:
            root = ET.fromstring(res.content)
        except ET.ParseError:
            raise HTTPException(502, "Ungültige XML-Antwort vom CardDAV-Server.")

        vcf_urls: List[tuple[str, str]] = []
        for node in root.findall("{DAV:}response"):
            href = (node.findtext("{DAV:}href") or "").strip()
            if href.lower().endswith(".vcf"):
                full_u = urljoin(base_collection_url, href)
                vcf_urls.append((href, full_u))

        remote_uids: set[str] = set()
        for href, full_u in vcf_urls:
            try:
                gr = client.get(full_u, headers=headers)
                if gr.status_code == 200:
                    parsed = parse_vcards(gr.text)
                    for item in parsed:
                        remote_uids.add(item["uid"])
                        _upsert_contact(db, owner_id, item, href=full_u)
                        pulled += 1
            except Exception:
                continue

        # Push local contacts that aren't on the remote CardDAV collection yet
        locals_rows = db.fetch_all("SELECT * FROM chat_address_contacts WHERE owner_id = %s", (owner_id,))
        for lr in locals_rows:
            uid = str(lr["uid"])
            if uid in remote_uids:
                continue
            safe_file = re.sub(r"[^A-Za-z0-9._-]", "_", uid)[:120] + ".vcf"
            target_url = urljoin(base_collection_url, safe_file)
            vcard_body = build_vcard(lr)
            try:
                pr = client.put(
                    target_url,
                    content=vcard_body.encode("utf-8"),
                    headers={**headers, "Content-Type": "text/vcard; charset=utf-8"},
                )
                if pr.status_code in (200, 201, 204):
                    db.execute("UPDATE chat_address_contacts SET carddav_href = %s WHERE id = %s", (target_url, int(lr["id"])))
                    pushed += 1
            except Exception:
                continue

    return {"pulled": pulled, "pushed": pushed}


def build_addressbook_router(require_auth: Callable[[Request, DBAdapter], Dict[str, Any]]) -> APIRouter:
    router = APIRouter(prefix="/api/addressbook", tags=["addressbook"])

    def _owner_suite_subject(db: DBAdapter, me: Dict[str, Any]) -> str:
        owner_row = db.fetch_one("SELECT suite_subject FROM accounts WHERE id = %s", (int(me["owner_id"]),))
        return str((owner_row or {}).get("suite_subject") or "").strip()

    @router.get("")
    def get_addressbook(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            subj = _owner_suite_subject(db, me)
            contacts = db.fetch_all(
                """SELECT id, uid, display_name, given_name, family_name, phone, email,
                          organization, notes, linked_account_id, updated_at
                   FROM chat_address_contacts
                   WHERE owner_id = %s
                   ORDER BY lower(display_name), id""",
                (me_id,),
            )
            cfg = db.fetch_one("SELECT mode, server_url, username, book_name, last_synced_at FROM chat_carddav_configs WHERE owner_id = %s", (me_id,))
            pub_base = (os.environ.get("SUITE_PUBLIC_URL") or "https://example.local").rstrip("/")
            sal_dav_url = f"{pub_base}/SALCalendar/u{subj}/" if subj.isdigit() else ""
            return {
                "profile_id": me_id,
                "profile_name": me["name"],
                "sal_carddav_available": subj.isdigit(),
                "sal_carddav_url": sal_dav_url,
                "carddav": dict(cfg) if cfg else {"mode": "none", "server_url": "", "username": "", "book_name": f"contacts" if me_id == int(me["owner_id"]) else f"chat-{me_id}", "last_synced_at": None},
                "contacts": [dict(c) for c in contacts],
            }

    @router.get("/sal-books")
    def list_sal_books(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            subj = _owner_suite_subject(db, me)
            if not subj.isdigit():
                raise HTTPException(403, "Bitte mit SAL Suite anmelden, um das SAL-Adressbuch zu verknüpfen.")
            radicale = (os.environ.get("SAL_CARDDAV_INTERNAL_URL") or "http://sal-calendar:5232").rstrip("/")
            propfind_xml = (
                b'<?xml version="1.0" encoding="utf-8"?>'
                b'<d:propfind xmlns:d="DAV:" xmlns:VC="urn:ietf:params:xml:ns:carddav">'
                b"<d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>"
            )
            books: List[Dict[str, str]] = []
            try:
                with httpx.Client(timeout=8.0) as client:
                    res = client.request(
                        "PROPFIND",
                        f"{radicale}/u{subj}/",
                        content=propfind_xml,
                        headers={"X-Remote-User": f"u{subj}", "Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
                    )
                    if res.status_code in (200, 207):
                        root = ET.fromstring(res.content)
                        prefix = f"/u{subj}/"
                        for node in root.findall("{DAV:}response"):
                            href = urlsplit(node.findtext("{DAV:}href") or "").path
                            if href.startswith("/SALCalendar/"):
                                href = href[len("/SALCalendar"):]
                            if href.startswith(prefix) and href.endswith("/") and href.count("/") == 3:
                                slug = href[len(prefix):-1]
                                dname = node.findtext(".//{DAV:}displayname") or slug
                                rt = node.find(".//{DAV:}resourcetype")
                                is_cal = rt is not None and any("calendar" in el.tag.lower() for el in rt)
                                if not is_cal:
                                    books.append({"slug": slug, "title": dname})
            except Exception:
                pass
            if not books:
                books.append({"slug": "contacts", "title": "Haupt-Adressbuch (contacts)"})
            return {"books": books}

    @router.post("/contacts")
    def create_contact(payload: AddressContactPayload, request: Request):
        dn = payload.display_name.strip()
        if not dn:
            raise HTTPException(400, "Name darf nicht leer sein.")
        with get_db() as db:
            me = require_auth(request, db)
            cid = _upsert_contact(db, int(me["id"]), payload.model_dump())
            row = db.fetch_one(
                "SELECT id, uid, display_name, given_name, family_name, phone, email, organization, notes, linked_account_id, updated_at FROM chat_address_contacts WHERE id = %s",
                (cid,),
            )
            return {"ok": True, "contact": dict(row)}

    @router.patch("/contacts/{contact_id}")
    def update_contact(contact_id: int, payload: AddressContactPayload, request: Request):
        dn = payload.display_name.strip()
        if not dn:
            raise HTTPException(400, "Name darf nicht leer sein.")
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            existing = db.fetch_one("SELECT uid, carddav_href FROM chat_address_contacts WHERE id = %s AND owner_id = %s", (contact_id, me_id))
            if not existing:
                raise HTTPException(404, "Kontakt nicht gefunden.")
            data = payload.model_dump()
            data["uid"] = existing["uid"]
            _upsert_contact(db, me_id, data, href=existing.get("carddav_href") or "")
            row = db.fetch_one(
                "SELECT id, uid, display_name, given_name, family_name, phone, email, organization, notes, linked_account_id, updated_at FROM chat_address_contacts WHERE id = %s",
                (contact_id,),
            )
            return {"ok": True, "contact": dict(row)}

    @router.delete("/contacts/{contact_id}")
    def delete_contact(contact_id: int, request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            db.execute("DELETE FROM chat_address_contacts WHERE id = %s AND owner_id = %s", (contact_id, int(me["id"])))
            return {"ok": True}

    @router.get("/export.vcf")
    def export_vcards(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            rows = db.fetch_all("SELECT * FROM chat_address_contacts WHERE owner_id = %s ORDER BY lower(display_name)", (int(me["id"]),))
            vcf = "".join(build_vcard(r) for r in rows)
            safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", me["name"])[:40] or "sal-chat"
            return Response(
                content=vcf.encode("utf-8"),
                media_type="text/vcard; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="adressbuch-{safe_name}.vcf"'},
            )

    @router.post("/import")
    def import_vcards(payload: VCardImportPayload, request: Request):
        parsed = parse_vcards(payload.vcard_text)
        if not parsed:
            raise HTTPException(400, "Keine gültigen vCard-Kontakte (.vcf) gefunden.")
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            for item in parsed:
                _upsert_contact(db, me_id, item)
            return {"ok": True, "imported_count": len(parsed)}

    def _run_sync(db: DBAdapter, me: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, int]:
        me_id = int(me["id"])
        mode = str(cfg.get("mode") or "none")
        if mode == "sal":
            subj = _owner_suite_subject(db, me)
            if not subj.isdigit():
                raise HTTPException(403, "SAL-Suite-Login erforderlich für SAL-CardDAV-Synchronisation.")
            book = re.sub(r"[^A-Za-z0-9._~-]", "", str(cfg.get("book_name") or "contacts"))[:120] or "contacts"
            radicale = (os.environ.get("SAL_CARDDAV_INTERNAL_URL") or "http://sal-calendar:5232").rstrip("/")
            stats = _carddav_sync_collection(
                db,
                me_id,
                f"{radicale}/u{subj}/{book}/",
                headers={"X-Remote-User": f"u{subj}"},
                auth=None,
                ensure_mkcol=True,
            )
        elif mode == "custom":
            url = _validate_external_carddav_url(str(cfg.get("server_url") or ""))
            user = str(cfg.get("username") or "").strip()
            pw = str(cfg.get("password") or "")
            auth = (user, pw) if user else None
            stats = _carddav_sync_collection(db, me_id, url, headers={}, auth=auth, ensure_mkcol=False)
        else:
            raise HTTPException(400, "Kein CardDAV-Server konfiguriert.")

        db.execute("UPDATE chat_carddav_configs SET last_synced_at = %s WHERE owner_id = %s", (utc_now_iso(), me_id))
        return stats

    @router.post("/carddav")
    def save_carddav_config(payload: CardDavConfigPayload, request: Request):
        if payload.mode not in ("none", "sal", "custom"):
            raise HTTPException(400, "Ungültiger CardDAV-Modus.")
        with get_db() as db:
            me = require_auth(request, db)
            me_id = int(me["id"])
            old = db.fetch_one("SELECT * FROM chat_carddav_configs WHERE owner_id = %s", (me_id,))
            pw = payload.password if payload.password else (old.get("password") or "" if old else "")
            url_val = _validate_external_carddav_url(payload.server_url) if payload.mode == "custom" else ""
            book = re.sub(r"[^A-Za-z0-9._~-]", "", payload.book_name or "contacts")[:120] or "contacts"

            if old:
                db.execute(
                    """UPDATE chat_carddav_configs
                       SET mode = %s, server_url = %s, username = %s, password = %s, book_name = %s
                       WHERE owner_id = %s""",
                    (payload.mode, url_val, payload.username.strip(), pw, book, me_id),
                )
            else:
                db.execute(
                    """INSERT INTO chat_carddav_configs(owner_id, mode, server_url, username, password, book_name)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (me_id, payload.mode, url_val, payload.username.strip(), pw, book),
                )

            stats = {"pulled": 0, "pushed": 0}
            if payload.mode in ("sal", "custom"):
                cfg_now = db.fetch_one("SELECT * FROM chat_carddav_configs WHERE owner_id = %s", (me_id,))
                stats = _run_sync(db, me, cfg_now)
            return {"ok": True, "stats": stats}

    @router.post("/sync")
    def trigger_carddav_sync(request: Request):
        with get_db() as db:
            me = require_auth(request, db)
            cfg = db.fetch_one("SELECT * FROM chat_carddav_configs WHERE owner_id = %s", (int(me["id"]),))
            if not cfg or cfg.get("mode") == "none":
                raise HTTPException(400, "Bitte zuerst ein CardDAV-Adressbuch verknüpfen.")
            stats = _run_sync(db, me, cfg)
            return {"ok": True, "stats": stats}

    return router
