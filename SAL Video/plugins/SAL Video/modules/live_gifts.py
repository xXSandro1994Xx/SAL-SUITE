"""SAL Coins Nutzer-Guthaben (Wallet), TikTok-Style Live-Geschenke & PayPal-Aufladepakete."""
import logging
import re
import secrets
import time
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from modules.monetization import format_eur_cents, format_sal_coins

logger = logging.getLogger(__name__)

# TikTok-Style Geschenk-Katalog (1,00 € = 1,00 SAL Coins = 100 Cent-Einheiten)
LIVE_GIFTS: List[Dict[str, Any]] = [
    {"slug": "rose", "emoji": "🌹", "name": "Rose", "coins_cents": 10, "heart_boost": 5},
    {"slug": "heart_rain", "emoji": "💖", "name": "Herz-Regen", "coins_cents": 50, "heart_boost": 15},
    {"slug": "fire", "emoji": "🔥", "name": "Feuer", "coins_cents": 100, "heart_boost": 30},
    {"slug": "applause", "emoji": "👏", "name": "Applaus", "coins_cents": 200, "heart_boost": 50},
    {"slug": "mic", "emoji": "🎤", "name": "Mikrofon", "coins_cents": 500, "heart_boost": 120},
    {"slug": "crown", "emoji": "👑", "name": "Krone", "coins_cents": 1000, "heart_boost": 250},
    {"slug": "diamond", "emoji": "💎", "name": "Diamant", "coins_cents": 2500, "heart_boost": 600},
    {"slug": "rocket", "emoji": "🚀", "name": "Rakete", "coins_cents": 5000, "heart_boost": 1200},
    {"slug": "lion", "emoji": "🦁", "name": "SAL Löwe", "coins_cents": 10000, "heart_boost": 2500},
]
LIVE_GIFTS_BY_SLUG: Dict[str, Dict[str, Any]] = {g["slug"]: g for g in LIVE_GIFTS}

DEFAULT_TOPUP_PACKS: List[Tuple[str, str, int, int, str, int]] = [
    ("coins_5", "Starter · 5,00 SAL Coins", 500, 500, "Schneller Einstieg", 1),
    ("coins_10", "Beliebt · 10,00 SAL Coins", 1000, 1000, "Am beliebtesten", 2),
    ("coins_25", "Supporter · 25,00 SAL Coins", 2500, 2500, "Für treue Fans", 3),
    ("coins_50", "VIP Supporter · 50,00 SAL Coins", 5000, 5000, "Großes Paket", 4),
    ("coins_100", "Super Fan · 100,00 SAL Coins", 10000, 10000, "Maximale Unterstützung", 5),
]


_PG_LIVE_GIFTS_READY = False
_PG_LIVE_GIFTS_LOCK = __import__("threading").Lock()


def ensure_live_gifts_tables(db) -> None:
    global _PG_LIVE_GIFTS_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_LIVE_GIFTS_READY:
        return
    if is_pg:
        _PG_LIVE_GIFTS_LOCK.acquire()
        if _PG_LIVE_GIFTS_READY:
            _PG_LIVE_GIFTS_LOCK.release()
            return
    try:
        _ensure_live_gifts_tables_inner(db)
        if is_pg:
            _PG_LIVE_GIFTS_READY = True
    finally:
        if is_pg:
            _PG_LIVE_GIFTS_LOCK.release()


def _ensure_live_gifts_tables_inner(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_coin_wallet_ledger (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL DEFAULT 0,
            kind TEXT NOT NULL,
            reference_key TEXT NOT NULL UNIQUE,
            coins_cents INTEGER NOT NULL,
            counterparty_channel_id INTEGER NOT NULL DEFAULT 0,
            counterparty_user_id INTEGER NOT NULL DEFAULT 0,
            gift_slug TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    wl_cols = {r["name"] for r in db.execute("PRAGMA table_info(sal_coin_wallet_ledger)")}
    if wl_cols and "channel_id" not in wl_cols:
        db.execute("ALTER TABLE sal_coin_wallet_ledger ADD COLUMN channel_id INTEGER NOT NULL DEFAULT 0")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user ON sal_coin_wallet_ledger(user_id, channel_id, id DESC)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_wallet_ledger_channel ON sal_coin_wallet_ledger(channel_id, id DESC)"
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_coin_topup_packs (
            id INTEGER PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            coins_cents INTEGER NOT NULL,
            price_cents INTEGER NOT NULL,
            bonus_label TEXT NOT NULL DEFAULT '',
            paypal_product_id TEXT NOT NULL DEFAULT '',
            paypal_payment_link TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    existing_cnt = db.execute("SELECT count(*) FROM sal_coin_topup_packs").fetchone()[0]
    if existing_cnt == 0:
        for slug, name, coins_c, price_c, bonus, order in DEFAULT_TOPUP_PACKS:
            db.execute(
                """
                INSERT OR IGNORE INTO sal_coin_topup_packs
                (slug, name, coins_cents, price_cents, bonus_label, active, sort_order)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (slug, name, coins_c, price_c, bonus, order),
            )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS live_gift_events (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            session_id TEXT NOT NULL DEFAULT '',
            sender_user_id INTEGER NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            gift_slug TEXT NOT NULL DEFAULT '',
            gift_emoji TEXT NOT NULL DEFAULT '🎁',
            gift_name TEXT NOT NULL DEFAULT '',
            coins_cents INTEGER NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_live_gift_events_ch ON live_gift_events(channel_id, id DESC)"
    )


def lock_wallet(db, user_id: int) -> None:
    if hasattr(db, "_pool"):
        db.execute("SELECT id FROM users WHERE id=? FOR UPDATE", (user_id,)).fetchone()
    else:
        db.execute("UPDATE users SET id=id WHERE id=?", (user_id,))


def user_wallet_balance_cents(db, user_id: Optional[int]) -> int:
    """SAL-Coins-Guthaben des Haupt-Accounts (channel_id = 0)."""
    if not user_id:
        return 0
    ensure_live_gifts_tables(db)
    row = db.execute(
        "SELECT COALESCE(SUM(coins_cents), 0) AS bal FROM sal_coin_wallet_ledger WHERE user_id=? AND channel_id=0",
        (int(user_id),),
    ).fetchone()
    return max(0, int(row["bal"] or 0)) if row else 0


def channel_wallet_balance_cents(db, channel_id: Optional[int]) -> int:
    """Eigenes SAL-Coins-Guthaben eines Channels (channel_id > 0)."""
    if not channel_id or int(channel_id) <= 0:
        return 0
    ensure_live_gifts_tables(db)
    row = db.execute(
        "SELECT COALESCE(SUM(coins_cents), 0) AS bal FROM sal_coin_wallet_ledger WHERE channel_id=?",
        (int(channel_id),),
    ).fetchone()
    return max(0, int(row["bal"] or 0)) if row else 0


def transfer_sal_coins(
    db,
    actor_user: Any,
    from_channel_id: int,
    target_type: str,
    target_value: str,
    amount_cents: int,
    note: str = "",
) -> Dict[str, Any]:
    """Überträgt SAL Coins zwischen Haupt-Account, eigenen Kanälen, anderen Nutzern oder fremden Kanälen."""
    ensure_live_gifts_tables(db)
    uid = int(actor_user["id"])
    amt = int(amount_cents or 0)
    if amt < 1 or amt > 10_000_000:
        raise HTTPException(422, "Bitte einen gültigen Betrag zwischen 0,01 und 100.000,00 SAL Coins eingeben.")

    src_cid = int(from_channel_id or 0)
    if src_cid > 0:
        src_ch = db.execute("SELECT id, user_id, title, name FROM channels WHERE id=?", (src_cid,)).fetchone()
        if not src_ch:
            raise HTTPException(404, "Quell-Kanal nicht gefunden.")
        is_owner_or_admin = (int(src_ch["user_id"]) == uid) or bool(
            db.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=? AND role='admin'", (src_cid, uid)).fetchone()
        )
        if not is_owner_or_admin:
            raise HTTPException(403, "Keine Berechtigung für das SAL-Coins-Konto dieses Kanals.")
        src_bal = channel_wallet_balance_cents(db, src_cid)
        src_uid = int(src_ch["user_id"])
        src_label = f"Kanal „{src_ch['title']}“ (@{src_ch['name']})"
    else:
        lock_wallet(db, uid)
        src_bal = user_wallet_balance_cents(db, uid)
        src_uid = uid
        src_label = f"Haupt-Account ({actor_user['username']})"

    if src_bal < amt:
        raise HTTPException(
            402,
            f"Nicht genügend Guthaben auf {src_label} ({format_sal_coins(src_bal)} verfügbar, {format_sal_coins(amt)} benötigt).",
        )

    ttype = (target_type or "").strip().lower()
    tval = (target_value or "").strip()
    dst_uid = 0
    dst_cid = 0
    dst_label = ""

    if ttype == "own_account":
        if src_cid == 0:
            raise HTTPException(422, "Quelle und Ziel sind bereits dein Haupt-Account.")
        dst_uid = src_uid
        dst_cid = 0
        u_owner = db.execute("SELECT username FROM users WHERE id=?", (dst_uid,)).fetchone()
        dst_label = f"Haupt-Account ({u_owner['username'] if u_owner else actor_user['username']})"
    elif ttype == "own_channel":
        if not tval.isdigit():
            raise HTTPException(422, "Bitte einen gültigen eigenen Ziel-Kanal auswählen.")
        dst_cid = int(tval)
        if dst_cid == src_cid:
            raise HTTPException(422, "Quell- und Ziel-Kanal dürfen nicht identisch sein.")
        dst_ch = db.execute("SELECT id, user_id, title, name FROM channels WHERE id=? AND user_id=?", (dst_cid, src_uid)).fetchone()
        if not dst_ch:
            raise HTTPException(404, "Gewählter eigener Kanal nicht gefunden.")
        dst_uid = int(dst_ch["user_id"])
        dst_label = f"Kanal „{dst_ch['title']}“ (@{dst_ch['name']})"
    elif ttype == "other_user":
        clean_u = tval.lstrip("@")
        if not clean_u:
            raise HTTPException(422, "Bitte einen Benutzernamen eingeben.")
        u_row = db.execute(
            "SELECT id, username FROM users WHERE LOWER(username)=LOWER(?) AND status='active'",
            (clean_u,),
        ).fetchone()
        if not u_row:
            # Fallback über Profil-Handle
            u_row = db.execute(
                "SELECT u.id, u.username FROM users u JOIN channels c ON c.id=u.profile_channel_id WHERE LOWER(c.name)=LOWER(?) AND u.status='active'",
                (clean_u,),
            ).fetchone()
        if not u_row:
            raise HTTPException(404, f"Benutzer „{clean_u}“ nicht gefunden.")
        dst_uid = int(u_row["id"])
        dst_cid = 0
        if src_cid == 0 and dst_uid == src_uid:
            raise HTTPException(422, "Du kannst nicht von deinem Haupt-Account an deinen eigenen Haupt-Account überweisen.")
        dst_label = f"Benutzer {u_row['username']}"
    elif ttype == "other_channel":
        clean_c = tval.lstrip("@")
        if not clean_c:
            raise HTTPException(422, "Bitte ein Kanal-@Handle oder den Kanalnamen eingeben.")
        c_row = db.execute(
            "SELECT id, user_id, title, name FROM channels WHERE LOWER(name)=LOWER(?) OR LOWER(title)=LOWER(?) LIMIT 1",
            (clean_c, clean_c),
        ).fetchone()
        if not c_row:
            raise HTTPException(404, f"Kanal „{clean_c}“ nicht gefunden.")
        dst_cid = int(c_row["id"])
        dst_uid = int(c_row["user_id"])
        if dst_cid == src_cid:
            raise HTTPException(422, "Quell- und Ziel-Kanal dürfen nicht identisch sein.")
        dst_label = f"Kanal „{c_row['title']}“ (@{c_row['name']})"
    else:
        raise HTTPException(422, "Ungültiges Übertragungsziel.")

    clean_note = " ".join((note or "").split())[:160]
    tx = secrets.token_hex(10)
    note_out = f"Übertragen an {dst_label}" + (f" · {clean_note}" if clean_note else "")
    note_in = f"Erhalten von {src_label}" + (f" · {clean_note}" if clean_note else "")
    db.execute(
        """
        INSERT INTO sal_coin_wallet_ledger
        (user_id, channel_id, kind, reference_key, coins_cents, counterparty_channel_id, counterparty_user_id, note)
        VALUES (?, ?, 'transfer_out', ?, ?, ?, ?, ?)
        """,
        (src_uid, src_cid, f"xfer:{tx}:out", -amt, dst_cid, dst_uid, note_out),
    )
    db.execute(
        """
        INSERT INTO sal_coin_wallet_ledger
        (user_id, channel_id, kind, reference_key, coins_cents, counterparty_channel_id, counterparty_user_id, note)
        VALUES (?, ?, 'transfer_in', ?, ?, ?, ?, ?)
        """,
        (dst_uid, dst_cid, f"xfer:{tx}:in", amt, src_cid, src_uid, note_in),
    )
    new_src_bal = channel_wallet_balance_cents(db, src_cid) if src_cid > 0 else user_wallet_balance_cents(db, src_uid)
    return {
        "ok": True,
        "amount_cents": amt,
        "source_balance_cents": new_src_bal,
        "message": f"{format_sal_coins(amt)} erfolgreich an {dst_label} übertragen (neues Guthaben: {format_sal_coins(new_src_bal)}).",
    }


def list_topup_packs(db, active_only: bool = True) -> List[Dict[str, Any]]:
    ensure_live_gifts_tables(db)
    where = "WHERE active=1" if active_only else ""
    rows = db.execute(
        f"SELECT * FROM sal_coin_topup_packs {where} ORDER BY sort_order ASC, price_cents ASC, id ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_topup_pack_by_slug(db, slug: str, active_only: bool = True) -> Optional[Dict[str, Any]]:
    ensure_live_gifts_tables(db)
    clean = (slug or "").strip().lower()
    if not clean:
        return None
    where = "AND active=1" if active_only else ""
    row = db.execute(
        f"SELECT * FROM sal_coin_topup_packs WHERE LOWER(slug)=? {where}",
        (clean,),
    ).fetchone()
    return dict(row) if row else None


def credit_wallet_topup_coins(db, user_id: int, pack_slug: str, checkout_id: str) -> str:
    """Schreibt dem Nutzer-Wallet nach bestätigter PayPal-Zahlung die gekauften SAL Coins einmalig gut."""
    ensure_live_gifts_tables(db)
    pack = get_topup_pack_by_slug(db, pack_slug, active_only=False)
    if not pack:
        raise HTTPException(404, "SAL-Coins-Aufladepaket nicht gefunden.")
    ref_key = f"topup:{checkout_id}"
    exists = db.execute("SELECT id FROM sal_coin_wallet_ledger WHERE reference_key=?", (ref_key,)).fetchone()
    if exists:
        return f"{format_sal_coins(pack['coins_cents'])} wurden deinem Guthaben bereits gutgeschrieben."
    coins_c = int(pack["coins_cents"] or 0)
    db.execute(
        """
        INSERT INTO sal_coin_wallet_ledger
        (user_id, kind, reference_key, coins_cents, note)
        VALUES (?, 'paypal_topup', ?, ?, ?)
        """,
        (
            int(user_id),
            ref_key,
            coins_c,
            f"PayPal-Aufladung: {pack['name']} ({format_eur_cents(pack['price_cents'])})",
        ),
    )
    return f"{format_sal_coins(coins_c)} wurden erfolgreich über PayPal auf dein Guthabenkonto aufgeladen!"


def admin_adjust_user_wallet(
    db,
    user_id: int,
    action: str,
    amount_cents: int,
    admin_name: str = "Admin",
    note: str = "",
) -> Dict[str, Any]:
    """Erhöht, verringert oder setzt das SAL-Coins-Guthaben eines Benutzers revisionssicher im Wallet-Ledger."""
    ensure_live_gifts_tables(db)
    u = db.execute("SELECT id, username FROM users WHERE id=?", (int(user_id),)).fetchone()
    if not u:
        raise HTTPException(404, "Benutzer nicht gefunden.")
    lock_wallet(db, int(user_id))
    cur_bal = user_wallet_balance_cents(db, int(user_id))
    clean_action = (action or "add").strip().lower()
    amt = max(0, int(amount_cents or 0))
    if clean_action == "add":
        if amt <= 0:
            raise HTTPException(422, "Bitte einen Betrag größer als 0,00 eingeben.")
        delta = amt
        verb = f"+{format_sal_coins(amt)}"
    elif clean_action == "sub":
        if amt <= 0:
            raise HTTPException(422, "Bitte einen Betrag größer als 0,00 eingeben.")
        if amt > cur_bal:
            amt = cur_bal
        delta = -amt
        verb = f"-{format_sal_coins(amt)}"
    elif clean_action == "set":
        delta = amt - cur_bal
        verb = f"auf {format_sal_coins(amt)} gesetzt"
    else:
        raise HTTPException(422, "Ungültige Aktion (erlaubt: add, sub, set).")

    if delta != 0:
        clean_note = (note or "").strip()[:160]
        full_note = f"Admin ({admin_name}): {verb}" + (f" · {clean_note}" if clean_note else "")
        db.execute(
            """
            INSERT INTO sal_coin_wallet_ledger (user_id, kind, reference_key, coins_cents, note)
            VALUES (?, 'adjustment', ?, ?, ?)
            """,
            (int(user_id), f"adm:{int(user_id)}:{secrets.token_hex(8)}", int(delta), full_note),
        )
    new_bal = user_wallet_balance_cents(db, int(user_id))
    return {
        "ok": True,
        "user_id": int(user_id),
        "username": u["username"],
        "previous_balance_cents": cur_bal,
        "balance_cents": new_bal,
        "balance_formatted": format_sal_coins(new_bal),
        "message": f"SAL Coins für {u['username']} aktualisiert → {format_sal_coins(new_bal)}",
    }


def admin_adjust_channel_wallet(
    db,
    channel_id: int,
    action: str,
    amount_cents: int,
    admin_name: str = "Admin",
    note: str = "",
) -> Dict[str, Any]:
    """Erhöht, verringert oder setzt das eigene SAL-Coins-Guthaben eines Channels."""
    ensure_live_gifts_tables(db)
    ch = db.execute("SELECT id, user_id, title, name FROM channels WHERE id=?", (int(channel_id),)).fetchone()
    if not ch:
        raise HTTPException(404, "Kanal nicht gefunden.")
    cur_bal = channel_wallet_balance_cents(db, int(channel_id))
    clean_action = (action or "add").strip().lower()
    amt = max(0, int(amount_cents or 0))
    if clean_action == "add":
        if amt <= 0:
            raise HTTPException(422, "Bitte einen Betrag größer als 0,00 eingeben.")
        delta = amt
        verb = f"+{format_sal_coins(amt)}"
    elif clean_action == "sub":
        if amt <= 0:
            raise HTTPException(422, "Bitte einen Betrag größer als 0,00 eingeben.")
        if amt > cur_bal:
            amt = cur_bal
        delta = -amt
        verb = f"-{format_sal_coins(amt)}"
    elif clean_action == "set":
        delta = amt - cur_bal
        verb = f"auf {format_sal_coins(amt)} gesetzt"
    else:
        raise HTTPException(422, "Ungültige Aktion.")

    if delta != 0:
        clean_note = (note or "").strip()[:160]
        full_note = f"Admin ({admin_name}): {verb}" + (f" · {clean_note}" if clean_note else "")
        db.execute(
            """
            INSERT INTO sal_coin_wallet_ledger (user_id, channel_id, kind, reference_key, coins_cents, note)
            VALUES (?, ?, 'adjustment', ?, ?, ?)
            """,
            (int(ch["user_id"]), int(channel_id), f"admch:{int(channel_id)}:{secrets.token_hex(8)}", int(delta), full_note),
        )
    new_bal = channel_wallet_balance_cents(db, int(channel_id))
    return {
        "ok": True,
        "channel_id": int(channel_id),
        "balance_cents": new_bal,
        "balance_formatted": format_sal_coins(new_bal),
        "message": f"Channel-SAL-Coins für {ch['title']} aktualisiert → {format_sal_coins(new_bal)}",
    }


def setup_paypal_coin_packs(
    database: Callable,
    base_url: str,
    prefix: str,
    paypal_creds_fn: Callable,
    paypal_token_fn: Callable,
    force: bool = False,
) -> Dict[str, Any]:
    """Erstellt bei PayPal automatisch die Katalog-Produkte & verifizierten Zahlungs-URLs (ohne DB-Locks während HTTP-Calls)."""
    with database() as db:
        ensure_live_gifts_tables(db)
        base, client_id, secret, _ = paypal_creds_fn(db)
        packs = list_topup_packs(db, active_only=False)
    if not packs:
        raise HTTPException(422, "Keine SAL-Coins-Pakete vorhanden.")

    clean_public_base = (base_url or "").rstrip("/")
    created_count = 0
    reused_count = 0
    results: List[Dict[str, Any]] = []
    updates: List[Tuple[str, str, int]] = []

    with httpx.Client(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
        token = paypal_token_fn(client, base, client_id, secret)
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}

        for pack in packs:
            slug = str(pack["slug"])
            prod_id = str(pack.get("paypal_product_id") or "").strip()
            pay_link = f"{clean_public_base}/wallet/topup/{quote(slug)}"
            if prod_id and not force:
                reused_count += 1
                updates.append((prod_id, pay_link, int(pack["id"])))
                results.append({"slug": slug, "name": pack["name"], "product_id": prod_id, "payment_link": pay_link, "status": "vorhanden"})
                continue

            req_id = f"sal-coins-{slug}-{int(time.time())}-{secrets.token_hex(4)}"[:100]
            payload = {
                "name": f"SAL Coins – {pack['name']}"[:127],
                "description": f"SAL Coins Guthaben-Aufladung ({format_sal_coins(pack['coins_cents'])} für {format_eur_cents(pack['price_cents'])})"[:256],
                "type": "DIGITAL",
                "category": "DIGITAL_MEDIA_BOOKS_MOVIES_MUSIC",
                "home_url": pay_link if pay_link.startswith("https://") else "https://example.local",
            }
            try:
                res = client.post(
                    base + "/v1/catalogs/products",
                    headers={**headers, "PayPal-Request-Id": req_id},
                    json=payload,
                )
                if res.status_code not in (200, 201):
                    detail = (res.text or "")[:240]
                    raise HTTPException(
                        502,
                        f"PayPal Produkt-Erstellung für „{pack['name']}“ fehlgeschlagen (HTTP {res.status_code}): {detail}",
                    )
                new_prod_id = str(res.json().get("id") or "").strip()
                if not new_prod_id:
                    raise HTTPException(502, f"PayPal lieferte keine Produkt-ID für „{pack['name']}“.")
            except HTTPException:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(502, f"PayPal-API nicht erreichbar: {exc}") from exc

            updates.append((new_prod_id, pay_link, int(pack["id"])))
            created_count += 1
            results.append({"slug": slug, "name": pack["name"], "product_id": new_prod_id, "payment_link": pay_link, "status": "neu erstellt"})

    with database() as db:
        for pid, plink, pack_id in updates:
            db.execute(
                "UPDATE sal_coin_topup_packs SET paypal_product_id=?, paypal_payment_link=? WHERE id=?",
                (pid, plink, pack_id),
            )

    return {
        "ok": True,
        "created": created_count,
        "reused": reused_count,
        "packs": results,
        "message": f"PayPal-Einrichtung für SAL Coins abgeschlossen: {created_count} Produkt(e) neu bei PayPal erstellt, {reused_count} bestehende behalten.",
    }


def render_wallet_account_tab(db, user: Any, prefix: str) -> str:
    """Rendert den Guthaben- & Auflade-Tab im Benutzer-Portal (/account?tab=wallet)."""
    ensure_live_gifts_tables(db)
    uid = int(user["id"])
    from modules.ad_pass import render_ad_pass
    pass_offer = render_ad_pass(db, prefix, uid)
    balance_c = user_wallet_balance_cents(db, uid)
    own_channels = db.execute(
        "SELECT id, name, title FROM channels WHERE user_id=? ORDER BY id ASC",
        (uid,),
    ).fetchall()
    ch_balances = [(dict(c), channel_wallet_balance_cents(db, int(c["id"]))) for c in own_channels]
    packs = list_topup_packs(db, active_only=True)
    history = db.execute(
        "SELECT * FROM sal_coin_wallet_ledger WHERE user_id=? AND channel_id=0 AND coins_cents<>0 ORDER BY id DESC LIMIT 40",
        (uid,),
    ).fetchall()
    totals = db.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN kind='paypal_topup' THEN coins_cents ELSE 0 END), 0) AS topped_up,
            COALESCE(SUM(CASE WHEN kind IN ('live_gift_received','live_coins_received','transfer_in') THEN coins_cents ELSE 0 END), 0) AS received,
            COALESCE(SUM(CASE WHEN kind IN ('live_gift_sent','live_coins_sent','transfer_out','membership_payment') THEN -coins_cents ELSE 0 END), 0) AS spent
        FROM sal_coin_wallet_ledger WHERE user_id=? AND channel_id=0
        """,
        (uid,),
    ).fetchone()

    pack_cards = []
    for p in packs:
        bonus_badge = (
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;background:#fef3c7;color:#92400e;font-size:11.5px;font-weight:700;margin-bottom:6px">{escape(p["bonus_label"])}</span>'
            if p.get("bonus_label") else ""
        )
        pack_cards.append(
            f'<div style="border:1px solid #cbd5e1;border-radius:14px;padding:16px;background:#fff;display:grid;gap:8px;align-content:space-between">'
            f'<div>{bonus_badge}'
            f'<div style="font-size:17px;font-weight:800;color:#0f172a">🪙 {escape(format_sal_coins(p["coins_cents"]))}</div>'
            f'<div style="font-size:13px;color:#64748b">{escape(p["name"])}</div>'
            f'<div style="font-size:21px;font-weight:900;color:#003087;margin-top:6px">{escape(format_eur_cents(p["price_cents"]))}</div></div>'
            f'<form method="post" action="{prefix}/paypal/checkout" style="margin:6px 0 0">'
            f'<input type="hidden" name="kind" value="sal_coins_topup">'
            f'<input type="hidden" name="reference_id" value="{escape(p["slug"], quote=True)}">'
            f'<button type="submit" style="width:100%;background:linear-gradient(135deg,#0070ba,#003087)!important;color:#fff!important;font-weight:800">💳 Mit PayPal aufladen</button>'
            f'</form></div>'
        )

    kind_labels = {
        "paypal_topup": "💳 PayPal-Aufladung",
        "weekly_membership": "🎁 Wöchentlicher Mitgliedschaftsbonus",
        "ad_free_week": "Werbefreier Wochenpass",
        "membership_payment": "💎 Mitgliedschaft / Paket bezahlt",
        "live_gift_sent": "🎁 Live-Geschenk gesendet",
        "live_gift_received": "🎁 Live-Geschenk erhalten",
        "live_coins_sent": "🪙 SAL Coins gesendet",
        "live_coins_received": "🪙 SAL Coins erhalten",
        "transfer_out": "📤 Übertragen",
        "transfer_in": "📥 Erhalten (Übertragung)",
        "adjustment": "⚙️ Gutschrift / Korrektur",
    }
    own_ch_cards = "".join(
        f'<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#f8fafc">'
        f'<div><strong>📺 {escape(c["title"])}</strong> <small style="color:#64748b">@{escape(c["name"])}</small></div>'
        f'<div style="display:flex;align-items:center;gap:10px"><strong style="color:#15803d">🪙 {escape(format_sal_coins(cb))}</strong>'
        f'<a class="button" href="{prefix}/studio/monetization" style="padding:5px 10px;font-size:12px">Verwalten</a></div></div>'
        for c, cb in ch_balances
    )
    own_ch_opts = "".join(
        f'<option value="{c["id"]}">📺 {escape(c["title"])} (@{escape(c["name"])}) · {escape(format_sal_coins(cb))}</option>'
        for c, cb in ch_balances
    )
    empty_ch_html = '<p style="color:#64748b">Noch keine Kanäle vorhanden.</p>'
    transfer_section = (
        '<section class="card">'
        '<h3 style="margin-top:0">💸 SAL Coins vom Haupt-Account übertragen</h3>'
        '<p style="color:#64748b;margin-top:0">Übertrage SAL Coins an einen deiner eigenen Kanäle, an einen anderen Benutzer oder an einen fremden Kanal.</p>'
        f'<form method="post" action="{prefix}/account/wallet/transfer" style="display:grid;gap:10px;max-width:640px">'
        '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px">'
        '<label style="margin:0">Ziel-Art<select name="target_type" id="acc-xfer-type">'
        '<option value="own_channel">📺 Auf einen eigenen Kanal</option>'
        '<option value="other_user">👤 An einen anderen Benutzer</option>'
        '<option value="other_channel">🌐 An einen fremden Kanal (@Handle)</option>'
        '</select></label>'
        '<label style="margin:0">Betrag (SAL Coins)<input name="amount" required placeholder="z. B. 5,00"></label>'
        '</div>'
        f'<label style="margin:0" id="acc-xfer-ch-wrap">Eigener Ziel-Kanal<select name="own_channel_id">{own_ch_opts or "<option value=0>Kein Kanal vorhanden</option>"}</select></label>'
        '<label style="margin:0" id="acc-xfer-txt-wrap" hidden>Benutzername oder Kanal-@Handle<input name="target_text" maxlength="80" placeholder="z. B. @KanalName oder Benutzername"></label>'
        '<label style="margin:0">Nachricht / Grund (optional)<input name="note" maxlength="160" placeholder="z. B. Für Live-Geschenke"></label>'
        '<button type="submit" style="width:fit-content">💸 SAL Coins jetzt übertragen</button></form>'
        '<script>(()=>{const s=document.getElementById("acc-xfer-type"),cw=document.getElementById("acc-xfer-ch-wrap"),tw=document.getElementById("acc-xfer-txt-wrap");if(!s)return;const sync=()=>{const own=s.value==="own_channel";if(cw)cw.hidden=!own;if(tw)tw.hidden=own;};s.addEventListener("change",sync);sync();})();</script>'
        '</section>'
        '<section class="card"><h3 style="margin-top:0">📺 Eigene Channel-SAL-Coins-Konten</h3>'
        '<p style="color:#64748b;margin-top:0">Jeder deiner Kanäle verwaltet sein eigenes SAL-Coins-Konto. In der Kanalverwaltung unter <strong>SAL Coins</strong> kannst du direkt vom Kanal aus Coins übertragen.</p>'
        f'<div style="display:grid;gap:8px">{own_ch_cards or empty_ch_html}</div></section>'
    )
    hist_rows = "".join(
        f'<tr><td style="white-space:nowrap;color:#64748b;font-size:12.5px">{escape(str(r["created_at"])[:16])}</td>'
        f'<td>{escape(kind_labels.get(r["kind"], r["kind"]))}</td>'
        f'<td>{escape(r["note"])}</td>'
        f'<td style="white-space:nowrap;font-weight:800;color:{"#15803d" if int(r["coins_cents"]) >= 0 else "#be123c"}">'
        f'{"+" if int(r["coins_cents"]) > 0 else ""}{escape(format_sal_coins(r["coins_cents"]))}</td></tr>'
        for r in history
    )

    empty_hist_row = '<tr><td colspan="4" style="padding:10px;color:#64748b">Noch keine Buchungen vorhanden.</td></tr>'
    return (
        '<div style="display:grid;gap:16px">'
        '<section class="card">'
        '<h2 style="margin-top:0">🪙 Mein SAL Coins Guthaben</h2>'
        '<p>Der Mitgliedschaftsbonus wird einmal pro Kalenderwoche gutgeschrieben. Ein aktives Creator-Zusatzpaket erhöht den Betrag.</p>'
        '<p style="color:#64748b;margin-top:0">Lade dein Guthaben bequem per <strong>PayPal</strong> auf (<strong>1,00 € = 1,00 SAL Coins</strong>) und sende direkt im Livestream <strong>Geschenke 🎁</strong> oder <strong>SAL Coins 🪙</strong> an deine Lieblings-Streamer.</p>'
        '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:12px;margin:14px 0">'
        f'<div style="background:#f0fdf4;border:1px solid #86efac;border-radius:12px;padding:14px"><small style="color:#166534;display:block">Verfügbares Guthaben</small><strong style="font-size:22px;color:#15803d">{escape(format_sal_coins(balance_c))}</strong></div>'
        f'<div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;padding:14px"><small style="color:#1e40af;display:block">Per PayPal aufgeladen</small><strong style="font-size:18px;color:#1d4ed8">{escape(format_sal_coins(totals["topped_up"] if totals else 0))}</strong></div>'
        f'<div style="background:#fdf2f8;border:1px solid #fbcfe8;border-radius:12px;padding:14px"><small style="color:#9d174d;display:block">Erhaltene Geschenke &amp; Coins</small><strong style="font-size:18px;color:#be123c">{escape(format_sal_coins(totals["received"] if totals else 0))}</strong></div>'
        f'<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:14px"><small style="color:#475569;display:block">Gesendet in Livestreams</small><strong style="font-size:18px;color:#0f172a">{escape(format_sal_coins(totals["spent"] if totals else 0))}</strong></div>'
        '</div></section>'
        + pass_offer +
        '<section class="card">'
        '<h3 style="margin-top:0">💳 SAL Coins mit PayPal aufladen</h3>'
        '<p style="color:#64748b;margin-top:0">Wähle ein Aufladepaket – nach der Zahlung bei PayPal stehen dir deine SAL Coins sofort in jedem Livestream zur Verfügung.</p>'
        f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px">{"".join(pack_cards) or "<p>Aktuell sind keine Aufladepakete aktiviert.</p>"}</div>'
        '</section>'
        + transfer_section
        + '<section class="card">'
        '<h3 style="margin-top:0">📜 Letzte SAL Coins Buchungen</h3>'
        '<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:13.5px">'
        '<thead><tr style="text-align:left;border-bottom:2px solid #e2e8f0"><th style="padding:8px">Datum</th><th style="padding:8px">Art</th><th style="padding:8px">Details</th><th style="padding:8px">Betrag</th></tr></thead>'
        f'<tbody>{hist_rows or empty_hist_row}</tbody>'
        '</table></div></section></div>'
    )


def install_live_gifts_routes(
    app,
    database: Callable,
    current: Callable,
    active_channel: Callable,
    require_admin: Callable,
    prefix: str,
) -> None:
    @app.get("/wallet/topup/{pack_slug}")
    def direct_wallet_topup_page(pack_slug: str, request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login?next=" + quote(f"{prefix}/account?tab=wallet"), status_code=303)
        return RedirectResponse(prefix + "/account?tab=wallet", status_code=303)

    @app.get("/api/live/{channel_id}/gifts")
    def live_gifts_catalog(channel_id: int, request: Request):
        user = current(request)
        selected_ch = active_channel(request, user) if user else None
        sel_cid = int(selected_ch["id"]) if selected_ch else 0
        with database() as db:
            ensure_live_gifts_tables(db)
            acc_bal = user_wallet_balance_cents(db, int(user["id"])) if user else 0
            ch_bal = channel_wallet_balance_cents(db, sel_cid) if (user and sel_cid > 0 and sel_cid != channel_id) else 0
            recent = db.execute(
                """
                SELECT id, sender_name, gift_slug, gift_emoji, gift_name, coins_cents, message, created_at
                FROM live_gift_events
                WHERE channel_id=?
                ORDER BY id DESC LIMIT 12
                """,
                (channel_id,),
            ).fetchall()
        can_use_ch = bool(user and sel_cid > 0 and sel_cid != channel_id)
        default_bal = ch_bal if (can_use_ch and ch_bal > 0) else acc_bal
        return JSONResponse(
            {
                "logged_in": bool(user),
                "balance_cents": default_bal,
                "balance_formatted": format_sal_coins(default_bal),
                "account_balance_cents": acc_bal,
                "account_balance_formatted": format_sal_coins(acc_bal),
                "channel_balance_cents": ch_bal,
                "channel_balance_formatted": format_sal_coins(ch_bal),
                "active_channel_id": sel_cid if can_use_ch else 0,
                "active_channel_title": str(selected_ch["title"]) if (selected_ch and can_use_ch) else "",
                "topup_url": f"{prefix}/account?tab=wallet",
                "login_url": f"{prefix}/login",
                "gifts": [
                    {
                        **g,
                        "price_formatted": format_sal_coins(g["coins_cents"]),
                    }
                    for g in LIVE_GIFTS
                ],
                "recent_events": [dict(r) for r in reversed(recent)],
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/live/{channel_id}/gifts/send")
    def live_gifts_send(
        channel_id: int,
        request: Request,
        mode: str = Form("gift"),
        gift_slug: str = Form(""),
        coins_amount: str = Form(""),
        message: str = Form(""),
        source: str = Form("auto"),
    ):
        user = current(request)
        if not user:
            return JSONResponse(
                {"detail": "Bitte melde dich an, um Geschenke oder SAL Coins zu senden.", "login_url": f"{prefix}/login"},
                status_code=401,
            )
        clean_mode = (mode or "gift").strip().lower()
        clean_msg = " ".join((message or "").split())[:180]
        if clean_mode == "gift":
            gift = LIVE_GIFTS_BY_SLUG.get((gift_slug or "").strip().lower())
            if not gift:
                raise HTTPException(422, "Unbekanntes Geschenk ausgewählt.")
            cost_cents = int(gift["coins_cents"])
            gift_emoji = gift["emoji"]
            gift_name = gift["name"]
            heart_boost = int(gift["heart_boost"])
            slug_val = gift["slug"]
        elif clean_mode == "coins":
            raw = (coins_amount or "").strip().replace("€", "").replace("SAL Coins", "").replace(" ", "").replace(",", ".")
            try:
                cost_cents = int(round(float(raw) * 100))
            except ValueError:
                raise HTTPException(422, "Bitte einen gültigen SAL-Coins-Betrag eingeben (z. B. 1,00 oder 5,00).")
            if not 10 <= cost_cents <= 100000:
                raise HTTPException(422, "Bitte zwischen 0,10 und 1.000,00 SAL Coins eingeben.")
            gift_emoji = "🪙"
            gift_name = format_sal_coins(cost_cents)
            heart_boost = max(5, min(2500, cost_cents // 4))
            slug_val = "coins"
        else:
            raise HTTPException(422, "Ungültiger Geschenk-Modus.")

        sender_uid = int(user["id"])
        selected_ch = active_channel(request, user)
        sender_name = (selected_ch["title"] if selected_ch and selected_ch["title"] else user["username"]) or "Zuschauer"
        sender_cid = int(selected_ch["id"]) if selected_ch else 0

        with database() as db:
            ensure_live_gifts_tables(db)
            target_ch = db.execute(
                "SELECT id, user_id, title FROM channels WHERE id=?",
                (channel_id,),
            ).fetchone()
            if not target_ch:
                raise HTTPException(404, "Kanal nicht gefunden.")
            live_row = db.execute(
                "SELECT live_session_id, live_public FROM channel_live_settings WHERE channel_id=?",
                (channel_id,),
            ).fetchone()
            if not live_row or not live_row["live_public"]:
                raise HTTPException(404, "Dieser Livestream ist aktuell nicht öffentlich.")
            owner_uid = int(target_ch["user_id"])

            # Ein Channel kann auch anderen Channels desselben Accounts Geschenke machen – nur nicht sich selbst!
            src_pref = (source or "auto").strip().lower()
            can_pay_from_channel = bool(sender_cid > 0 and sender_cid != channel_id)
            lock_wallet(db, sender_uid)
            acc_bal = user_wallet_balance_cents(db, sender_uid)
            ch_bal = channel_wallet_balance_cents(db, sender_cid) if can_pay_from_channel else 0

            if src_pref == "channel":
                if not can_pay_from_channel:
                    raise HTTPException(422, "Dieser Kanal kann sich selbst kein Geschenk senden – wechsle zum Haupt-Account oder einem anderen Kanal.")
                pay_from_cid = sender_cid
                bal = ch_bal
            elif src_pref == "account":
                pay_from_cid = 0
                bal = acc_bal
            else:
                # Auto: wenn aktiver Kanal (≠ Ziel-Kanal) genug Guthaben hat, nutze Channel-Konto; sonst Haupt-Account
                if can_pay_from_channel and ch_bal >= cost_cents:
                    pay_from_cid = sender_cid
                    bal = ch_bal
                else:
                    pay_from_cid = 0
                    bal = acc_bal

            if pay_from_cid == channel_id and channel_id > 0:
                raise HTTPException(422, "Ein Kanal kann sich selbst keine Geschenke senden.")

            if bal < cost_cents:
                return JSONResponse(
                    {
                        "detail": f"Nicht genügend Guthaben ({format_sal_coins(bal)} verfügbar, {format_sal_coins(cost_cents)} benötigt). Lade dein Konto jetzt mit PayPal auf!",
                        "insufficient_balance": True,
                        "balance_cents": bal,
                        "balance_formatted": format_sal_coins(bal),
                        "topup_url": f"{prefix}/account?tab=wallet",
                    },
                    status_code=402,
                )

            tx_token = secrets.token_hex(10)
            now_ts = int(time.time())
            session_id = str(live_row["live_session_id"] or "")
            sent_kind = "live_gift_sent" if clean_mode == "gift" else "live_coins_sent"
            recv_kind = "live_gift_received" if clean_mode == "gift" else "live_coins_received"
            desc_base = f"{gift_emoji} {gift_name}" if clean_mode == "gift" else f"🪙 {format_sal_coins(cost_cents)}"

            # 1. Sender-Konto (Channel-Konto oder Haupt-Account) belasten
            db.execute(
                """
                INSERT INTO sal_coin_wallet_ledger
                (user_id, channel_id, kind, reference_key, coins_cents, counterparty_channel_id, counterparty_user_id, gift_slug, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sender_uid,
                    pay_from_cid,
                    sent_kind,
                    f"tx:{tx_token}:out",
                    -cost_cents,
                    channel_id,
                    owner_uid,
                    slug_val,
                    f"An {target_ch['title']}: {desc_base}" + (f" – {clean_msg}" if clean_msg else ""),
                ),
            )
            # 2. Direkt auf das eigene SAL-Coins-Konto des Ziel-Channels gutschreiben!
            db.execute(
                """
                INSERT INTO sal_coin_wallet_ledger
                (user_id, channel_id, kind, reference_key, coins_cents, counterparty_channel_id, counterparty_user_id, gift_slug, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    owner_uid,
                    channel_id,
                    recv_kind,
                    f"tx:{tx_token}:in",
                    cost_cents,
                    pay_from_cid,
                    sender_uid,
                    slug_val,
                    f"Im Livestream von {sender_name}: {desc_base}" + (f" – {clean_msg}" if clean_msg else ""),
                ),
            )
            # 3. Live-Gift-Event speichern (für animiertes Banner + Statistik)
            event_id = db.execute(
                """
                INSERT INTO live_gift_events
                (channel_id, session_id, sender_user_id, sender_name, gift_slug, gift_emoji, gift_name, coins_cents, message, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (channel_id, session_id, sender_uid, sender_name, slug_val, gift_emoji, gift_name, cost_cents, clean_msg, now_ts),
            ).lastrowid
            # 4. Beliebtheit / Herzen des Livestreams pushen
            db.execute(
                "UPDATE channel_live_settings SET live_likes_count = COALESCE(live_likes_count, 0) + ? WHERE channel_id=?",
                (heart_boost, channel_id),
            )
            # 5. Hervorgehobene Nachricht direkt in den Live-Chat (erscheint auch im Video-Overlay!)
            if clean_mode == "gift":
                chat_text = f"{gift_emoji} hat „{gift_name}“ ({format_sal_coins(cost_cents)}) gesendet!" + (f" „{clean_msg}“" if clean_msg else "")
            else:
                chat_text = f"🪙 hat {format_sal_coins(cost_cents)} gesendet!" + (f" „{clean_msg}“" if clean_msg else "")
            db.execute(
                """
                INSERT INTO channel_live_chat(channel_id, user_id, body, author_channel_id, source_platform)
                VALUES (?, ?, ?, ?, 'sal')
                """,
                (channel_id, sender_uid, chat_text[:500], sender_cid or None),
            )
            new_acc_bal = user_wallet_balance_cents(db, sender_uid)
            new_ch_bal = channel_wallet_balance_cents(db, sender_cid) if can_pay_from_channel else 0
            new_bal = new_ch_bal if pay_from_cid > 0 else new_acc_bal
            likes_row = db.execute(
                "SELECT live_likes_count, live_views_count FROM channel_live_settings WHERE channel_id=?",
                (channel_id,),
            ).fetchone()

        return JSONResponse(
            {
                "ok": True,
                "event_id": int(event_id or 0),
                "gift_emoji": gift_emoji,
                "gift_name": gift_name,
                "coins_cents": cost_cents,
                "coins_formatted": format_sal_coins(cost_cents),
                "balance_cents": new_bal,
                "balance_formatted": format_sal_coins(new_bal),
                "account_balance_formatted": format_sal_coins(new_acc_bal),
                "channel_balance_formatted": format_sal_coins(new_ch_bal),
                "live_likes": int(likes_row["live_likes_count"] or 0) if likes_row else 0,
                "live_views": int(likes_row["live_views_count"] or 0) if likes_row else 0,
                "message": f"{gift_emoji} {gift_name} erfolgreich gesendet!",
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/account/wallet/transfer")
    def account_wallet_transfer_route(
        request: Request,
        target_type: str = Form(...),
        own_channel_id: str = Form(""),
        target_text: str = Form(""),
        amount: str = Form(...),
        note: str = Form(""),
    ):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        raw = (amount or "").strip().replace("€", "").replace("SAL Coins", "").replace("Coins", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw) * 100))
        except ValueError:
            return RedirectResponse(prefix + "/account?tab=wallet&error=" + quote("Bitte einen gültigen Betrag eingeben (z. B. 5,00)."), status_code=303)
        tval = own_channel_id if target_type == "own_channel" else target_text
        try:
            with database() as db:
                res = transfer_sal_coins(db, user, 0, target_type, tval, cents, note=note)
        except HTTPException as exc:
            return RedirectResponse(prefix + "/account?tab=wallet&error=" + quote(str(exc.detail)), status_code=303)
        return RedirectResponse(prefix + "/account?tab=wallet&notice=" + quote(res["message"]), status_code=303)

    @app.post("/studio/monetization/transfer")
    def studio_channel_transfer_route(
        request: Request,
        target_type: str = Form(...),
        own_channel_id: str = Form(""),
        target_text: str = Form(""),
        amount: str = Form(...),
        note: str = Form(""),
    ):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        selected = active_channel(request, user)
        if not selected:
            return RedirectResponse(prefix + "/channels", status_code=303)
        raw = (amount or "").strip().replace("€", "").replace("SAL Coins", "").replace("Coins", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw) * 100))
        except ValueError:
            return RedirectResponse(prefix + "/studio/monetization?error=" + quote("Bitte einen gültigen Betrag eingeben (z. B. 5,00)."), status_code=303)
        tval = own_channel_id if target_type == "own_channel" else target_text
        try:
            with database() as db:
                res = transfer_sal_coins(db, user, int(selected["id"]), target_type, tval, cents, note=note)
        except HTTPException as exc:
            return RedirectResponse(prefix + "/studio/monetization?error=" + quote(str(exc.detail)), status_code=303)
        return RedirectResponse(prefix + "/studio/monetization?notice=" + quote(res["message"]), status_code=303)

    @app.post("/admin/channels/{channel_id}/wallet-adjust")
    def admin_adjust_channel_wallet_route(
        channel_id: int,
        request: Request,
        mode: str = Form(""),
        action: str = Form(""),
        amount: str = Form(...),
        note: str = Form(""),
    ):
        actor = require_admin(request)
        chosen_action = (mode or action or "add").strip().lower()
        raw = (amount or "").strip().replace("€", "").replace("SAL Coins", "").replace("Coins", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw) * 100))
        except ValueError:
            raise HTTPException(422, "Bitte einen gültigen Betrag eingeben (z. B. 5,00 oder 10).")
        if cents < 0 or cents > 10_000_000:
            raise HTTPException(422, "Betrag liegt außerhalb des erlaubten Bereichs.")
        admin_name = str(actor["username"]) if actor and "username" in actor.keys() else "Admin"
        with database() as db:
            result = admin_adjust_channel_wallet(db, channel_id, chosen_action, cents, admin_name=admin_name, note=note)
        return JSONResponse(result)

    @app.post("/admin/paypal/setup-coin-packs")
    def admin_setup_paypal_coin_packs(request: Request, force: str = Form("0")):
        require_admin(request)
        from modules.mail_service import resolve_public_base_url
        from modules.subscriptions import _paypal_access_token, _paypal_credentials
        with database() as db:
            base_url = resolve_public_base_url(request, db, prefix)
        res = setup_paypal_coin_packs(
            database,
            base_url=base_url,
            prefix=prefix,
            paypal_creds_fn=_paypal_credentials,
            paypal_token_fn=_paypal_access_token,
            force=force in ("1", "true", "on"),
        )
        return JSONResponse(res)

    @app.post("/admin/users/{user_id}/wallet-adjust")
    def admin_adjust_wallet_route(
        user_id: int,
        request: Request,
        mode: str = Form(""),
        action: str = Form(""),
        amount: str = Form(...),
        note: str = Form(""),
    ):
        actor = require_admin(request)
        chosen_action = (mode or action or "add").strip().lower()
        raw = (amount or "").strip().replace("€", "").replace("SAL Coins", "").replace("Coins", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw) * 100))
        except ValueError:
            raise HTTPException(422, "Bitte einen gültigen Betrag eingeben (z. B. 5,00 oder 10).")
        if cents < 0 or cents > 10_000_000:
            raise HTTPException(422, "Betrag liegt außerhalb des erlaubten Bereichs (0,00 bis 100.000,00).")
        admin_name = str(actor["username"]) if actor and "username" in actor.keys() else "Admin"
        with database() as db:
            result = admin_adjust_user_wallet(db, user_id, chosen_action, cents, admin_name=admin_name, note=note)
        return JSONResponse(result)

    @app.post("/admin/monetization/coin-packs")
    def admin_save_coin_pack(
        request: Request,
        pack_id: int = Form(0),
        slug: str = Form(""),
        name: str = Form(...),
        coins_eur: str = Form(...),
        price_eur: str = Form(...),
        bonus_label: str = Form(""),
        active: str = Form("1"),
    ):
        require_admin(request)
        clean_name = name.strip()[:80]
        if not clean_name:
            raise HTTPException(422, "Bitte einen Paketnamen eingeben.")
        try:
            coins_c = int(round(float(coins_eur.strip().replace(",", ".").replace("€", "")) * 100))
            price_c = int(round(float(price_eur.strip().replace(",", ".").replace("€", "")) * 100))
        except ValueError:
            raise HTTPException(422, "Bitte gültige Zahlen für Coins und Preis eingeben (z. B. 10,00).")
        if coins_c < 100 or price_c < 100:
            raise HTTPException(422, "Mindestbetrag ist 1,00 € / 1,00 SAL Coins.")
        is_active = 1 if active in ("1", "true", "on") else 0
        clean_bonus = bonus_label.strip()[:50]
        with database() as db:
            ensure_live_gifts_tables(db)
            if pack_id > 0:
                db.execute(
                    "UPDATE sal_coin_topup_packs SET name=?, coins_cents=?, price_cents=?, bonus_label=?, active=? WHERE id=?",
                    (clean_name, coins_c, price_c, clean_bonus, is_active, pack_id),
                )
            else:
                clean_slug = re.sub(r"[^a-z0-9_]+", "_", (slug or clean_name).strip().lower()).strip("_")[:40]
                if not clean_slug:
                    clean_slug = "pack_" + secrets.token_hex(4)
                db.execute(
                    """
                    INSERT INTO sal_coin_topup_packs (slug, name, coins_cents, price_cents, bonus_label, active, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, 99)
                    """,
                    (clean_slug, clean_name, coins_c, price_c, clean_bonus, is_active),
                )
        return JSONResponse({"ok": True, "message": f"SAL-Coins-Paket „{clean_name}“ gespeichert."})
