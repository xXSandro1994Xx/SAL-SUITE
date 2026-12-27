"""Erweitertes Abo-System: Premium/VIP (PayPal & Vorkasse), SAL Movies, VIP-Gruppen (max. 10 mit Split & Übernahme) und Kanal-Mitgliedschaften."""
import base64
import hashlib
import logging
import os
import re
import secrets
import time
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

logger = logging.getLogger(__name__)

VIP_GROUP_MAX_MEMBERS = 10

_PG_SUB_TABLES_READY = False
_PG_SUB_TABLES_LOCK = __import__("threading").Lock()


def format_eur(cents: int) -> str:
    val = max(0, int(cents or 0))
    return f"{val // 100},{val % 100:02d} €"


def ensure_subscription_tables(db) -> None:
    global _PG_SUB_TABLES_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_SUB_TABLES_READY:
        return
    if is_pg:
        _PG_SUB_TABLES_LOCK.acquire()
        if _PG_SUB_TABLES_READY:
            _PG_SUB_TABLES_LOCK.release()
            return
    try:
        _ensure_subscription_tables_inner(db, is_pg=is_pg)
        if is_pg:
            _PG_SUB_TABLES_READY = True
    finally:
        if is_pg:
            _PG_SUB_TABLES_LOCK.release()


def _ensure_subscription_tables_inner(db, is_pg: bool = False) -> None:
    # 1. Erweiterungen an bestehenden Tabellen
    ch_cols = {r["name"] for r in db.execute("PRAGMA table_info(channels)")}
    if "memberships_enabled" not in ch_cols:
        db.execute("ALTER TABLE channels ADD COLUMN memberships_enabled INTEGER NOT NULL DEFAULT 0")

    vid_cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)")}
    if "is_movie" not in vid_cols:
        db.execute("ALTER TABLE videos ADD COLUMN is_movie INTEGER NOT NULL DEFAULT 0")
    if "movie_genre" not in vid_cols:
        db.execute("ALTER TABLE videos ADD COLUMN movie_genre TEXT NOT NULL DEFAULT ''")
    if "movie_year" not in vid_cols:
        db.execute("ALTER TABLE videos ADD COLUMN movie_year TEXT NOT NULL DEFAULT ''")

    bo_cols = {r["name"] for r in db.execute("PRAGMA table_info(bank_orders)")}
    if bo_cols:
        if "order_kind" not in bo_cols:
            db.execute("ALTER TABLE bank_orders ADD COLUMN order_kind TEXT NOT NULL DEFAULT 'plan'")
        if "reference_id" not in bo_cols:
            db.execute("ALTER TABLE bank_orders ADD COLUMN reference_id TEXT NOT NULL DEFAULT ''")

    # 2. VIP Familien- & Freundesgruppen (max. 10 Personen inkl. Inhaber)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS vip_groups (
            id INTEGER PRIMARY KEY,
            owner_user_id INTEGER NOT NULL UNIQUE,
            name TEXT NOT NULL DEFAULT 'Meine VIP-Gruppe',
            billing_mode TEXT NOT NULL DEFAULT 'owner_pays' CHECK(billing_mode IN ('owner_pays', 'split')),
            split_mode TEXT NOT NULL DEFAULT 'equal',
            total_price_cents INTEGER NOT NULL DEFAULT 1999,
            owner_assumed_cents INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    vg_cols = {r["name"] for r in db.execute("PRAGMA table_info(vip_groups)")}
    if "split_mode" not in vg_cols:
        db.execute("ALTER TABLE vip_groups ADD COLUMN split_mode TEXT NOT NULL DEFAULT 'equal'")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS vip_group_members (
            group_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('owner', 'member')),
            share_cents INTEGER NOT NULL DEFAULT 0,
            custom_share_cents INTEGER NOT NULL DEFAULT -1,
            payment_status TEXT NOT NULL DEFAULT 'covered_by_owner' CHECK(payment_status IN ('paid', 'pending', 'covered_by_owner')),
            share_confirm_token TEXT NOT NULL DEFAULT '',
            share_confirmed INTEGER NOT NULL DEFAULT 0,
            share_confirmed_at TEXT,
            share_notified_at TEXT,
            paypal_linked INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    vgm_cols = {r["name"] for r in db.execute("PRAGMA table_info(vip_group_members)")}
    for col_name, col_def in (
        ("custom_share_cents", "INTEGER NOT NULL DEFAULT -1"),
        ("share_confirm_token", "TEXT NOT NULL DEFAULT ''"),
        ("share_confirmed", "INTEGER NOT NULL DEFAULT 0"),
        ("share_confirmed_at", "TEXT"),
        ("share_notified_at", "TEXT"),
        ("paypal_linked", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col_name not in vgm_cols:
            db.execute(f"ALTER TABLE vip_group_members ADD COLUMN {col_name} {col_def}")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_vip_group_members_user ON vip_group_members(user_id)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS vip_group_events (
            id INTEGER PRIMARY KEY,
            group_id INTEGER NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    # 3. Kanal-Mitgliedschaften (vom Admin pro Kanal freischaltbar)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_membership_tiers (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            price_cents INTEGER NOT NULL CHECK(price_cents BETWEEN 99 AND 100000),
            description TEXT NOT NULL DEFAULT '',
            badge_label TEXT NOT NULL DEFAULT 'Mitglied',
            active INTEGER NOT NULL DEFAULT 1,
            position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_memberships (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            tier_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'active', 'cancelled')),
            payment_method TEXT NOT NULL DEFAULT 'bank' CHECK(payment_method IN ('paypal', 'bank')),
            amount_cents INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            activated_at TEXT
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_channel_memberships_lookup ON channel_memberships(channel_id, user_id, status)"
    )

    # 4. PayPal Checkout-Vorgänge (Subscriptions & Orders)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS paypal_checkouts (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('premium', 'vip', 'vip_share', 'channel_tier', 'creator_addon', 'package_bundle', 'sal_coins_topup')),
            reference_id TEXT NOT NULL DEFAULT '',
            amount_cents INTEGER NOT NULL DEFAULT 0,
            paypal_order_id TEXT NOT NULL DEFAULT '',
            paypal_subscription_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'created' CHECK(status IN ('created', 'approved', 'completed', 'cancelled', 'failed')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT
        )
        """
    )
    if is_pg:
        has_old_chk = db.execute(
            "SELECT 1 FROM pg_constraint WHERE conname='paypal_checkouts_kind_check'"
        ).fetchone()
        if has_old_chk:
            db.execute("ALTER TABLE paypal_checkouts DROP CONSTRAINT IF EXISTS paypal_checkouts_kind_check")
    else:
        # SQLite-Kompatibilität: bestehende Tabelle ggf. um sal_coins_topup erweitern
        try:
            ddl_row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='paypal_checkouts'").fetchone()
            if ddl_row and ddl_row["sql"] and "sal_coins_topup" not in ddl_row["sql"]:
                db.execute("ALTER TABLE paypal_checkouts RENAME TO paypal_checkouts_old_mig")
                db.execute(
                    """
                    CREATE TABLE paypal_checkouts (
                        id TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        kind TEXT NOT NULL,
                        reference_id TEXT NOT NULL DEFAULT '',
                        amount_cents INTEGER NOT NULL DEFAULT 0,
                        paypal_order_id TEXT NOT NULL DEFAULT '',
                        paypal_subscription_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'created',
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        completed_at TEXT
                    )
                    """
                )
                db.execute(
                    "INSERT INTO paypal_checkouts SELECT id, user_id, kind, reference_id, amount_cents, paypal_order_id, paypal_subscription_id, status, created_at, completed_at FROM paypal_checkouts_old_mig"
                )
                db.execute("DROP TABLE paypal_checkouts_old_mig")
        except Exception:
            pass


def get_plan_prices(db) -> Dict[str, int]:
    rows = {
        r["key"]: r["value"]
        for r in db.execute(
            "SELECT key, value FROM video_settings WHERE key IN ('price_premium_cents', 'price_vip_cents')"
        ).fetchall()
    }
    try:
        prem = max(99, int(rows.get("price_premium_cents") or 999))
    except ValueError:
        prem = 999
    try:
        vip = max(99, int(rows.get("price_vip_cents") or 1999))
    except ValueError:
        vip = 1999
    return {"premium": prem, "vip": vip}


def effective_membership(db, user_id: Optional[int]) -> Dict[str, Any]:
    """Ermittelt den effektiven Premium-/VIP-Status (inkl. aktiver VIP-Gruppenmitgliedschaft)."""
    if not user_id:
        return {"is_premium": False, "is_vip": False, "via_vip_group": False, "vip_group_id": None}
    ensure_subscription_tables(db)
    user = db.execute("SELECT is_premium, is_vip, is_admin FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        return {"is_premium": False, "is_vip": False, "via_vip_group": False, "vip_group_id": None}

    own_vip = bool(user["is_vip"])
    own_premium = bool(user["is_premium"]) or own_vip

    grp = db.execute(
        """
        SELECT g.id, m.role, u.is_vip AS owner_vip
        FROM vip_group_members m
        JOIN vip_groups g ON g.id = m.group_id
        JOIN users u ON u.id = g.owner_user_id
        WHERE m.user_id = ?
        """,
        (user_id,),
    ).fetchone()
    via_group = bool(grp and grp["role"] != "owner" and grp["owner_vip"])
    is_vip = own_vip or via_group
    is_premium = own_premium or is_vip
    return {
        "is_premium": is_premium,
        "is_vip": is_vip,
        "own_vip": own_vip,
        "via_vip_group": via_group and not own_vip,
        "vip_group_id": int(grp["id"]) if grp else None,
    }


def active_channel_membership_badge(db, channel_id: int, user_id: Optional[int]) -> str:
    if not user_id or not channel_id:
        return ""
    ensure_subscription_tables(db)
    row = db.execute(
        """
        SELECT t.badge_label, t.title
        FROM channel_memberships m
        JOIN channel_membership_tiers t ON t.id = m.tier_id
        WHERE m.channel_id = ? AND m.user_id = ? AND m.status = 'active'
        ORDER BY t.price_cents DESC, m.id DESC LIMIT 1
        """,
        (channel_id, user_id),
    ).fetchone()
    if not row:
        return ""
    return (row["badge_label"] or row["title"] or "Mitglied").strip()[:30]


def recalculate_vip_group_shares(db, group_id: int) -> Dict[str, Any]:
    """Berechnet die monatlichen Anteile für alle Mitglieder einer VIP-Gruppe exakt auf total_price_cents."""
    ensure_subscription_tables(db)
    grp = db.execute("SELECT * FROM vip_groups WHERE id=?", (group_id,)).fetchone()
    if not grp:
        return {}
    members = db.execute(
        "SELECT * FROM vip_group_members WHERE group_id=? ORDER BY CASE WHEN role='owner' THEN 0 ELSE 1 END, joined_at ASC",
        (group_id,),
    ).fetchall()
    if not members:
        return {}

    prices = get_plan_prices(db)
    total = int(grp["total_price_cents"] or prices["vip"] or 1999)
    mode = grp["billing_mode"]
    split_mode = str(grp["split_mode"] or "equal") if "split_mode" in grp.keys() else "equal"
    n = len(members)

    if mode == "owner_pays" or n <= 1:
        for m in members:
            if m["role"] == "owner":
                db.execute(
                    "UPDATE vip_group_members SET share_cents=?, payment_status='paid' WHERE group_id=? AND user_id=?",
                    (total, group_id, m["user_id"]),
                )
            else:
                db.execute(
                    "UPDATE vip_group_members SET share_cents=0, payment_status='covered_by_owner' WHERE group_id=? AND user_id=?",
                    (group_id, m["user_id"]),
                )
        if n <= 1:
            db.execute("UPDATE vip_groups SET owner_assumed_cents=0 WHERE id=?", (group_id,))
        return {"total": total, "member_count": n, "mode": mode, "split_mode": split_mode}

    non_owners = [m for m in members if m["role"] != "owner"]

    if split_mode == "custom":
        allocated = 0
        assigned: Dict[int, int] = {}
        for m in non_owners:
            raw_custom = int(m["custom_share_cents"]) if ("custom_share_cents" in m.keys() and m["custom_share_cents"] is not None) else -1
            val = max(0, raw_custom) if raw_custom >= 0 else 0
            if allocated + val > total:
                val = max(0, total - allocated)
            allocated += val
            assigned[int(m["user_id"])] = val
        owner_share = max(0, total - allocated)
        for m in members:
            if m["role"] == "owner":
                db.execute(
                    "UPDATE vip_group_members SET share_cents=?, payment_status='paid' WHERE group_id=? AND user_id=?",
                    (owner_share, group_id, m["user_id"]),
                )
            else:
                share_val = assigned.get(int(m["user_id"]), 0)
                if share_val <= 0:
                    new_status = "covered_by_owner"
                elif m["payment_status"] == "paid" and int(m["share_cents"] or 0) == share_val:
                    new_status = "paid"
                else:
                    new_status = "pending"
                db.execute(
                    "UPDATE vip_group_members SET share_cents=?, payment_status=? WHERE group_id=? AND user_id=?",
                    (share_val, new_status, group_id, m["user_id"]),
                )
        return {"total": total, "member_count": n, "mode": mode, "split_mode": "custom", "owner_share": owner_share}

    # Split-Modus (gleichmäßig): aufgeteilt auf n Personen; Summe ergibt exakt total_price_cents
    friend_share = (total + n - 1) // n
    owner_share = max(0, total - friend_share * len(non_owners))

    for m in members:
        if m["role"] == "owner":
            db.execute(
                "UPDATE vip_group_members SET share_cents=?, payment_status='paid' WHERE group_id=? AND user_id=?",
                (owner_share, group_id, m["user_id"]),
            )
        else:
            new_status = "paid" if m["payment_status"] == "paid" else "pending"
            db.execute(
                "UPDATE vip_group_members SET share_cents=?, payment_status=? WHERE group_id=? AND user_id=?",
                (friend_share, new_status, group_id, m["user_id"]),
            )
    return {"total": total, "member_count": n, "mode": mode, "split_mode": "equal", "friend_share": friend_share, "owner_share": owner_share}


def remove_member_from_vip_group(db, group_id: int, target_user_id: int, actor_label: str) -> Dict[str, Any]:
    """Entfernt ein Mitglied aus einer VIP-Gruppe und überträgt seinen Anteil zurück an den Gruppen-Inhaber."""
    ensure_subscription_tables(db)
    grp = db.execute("SELECT * FROM vip_groups WHERE id=?", (group_id,)).fetchone()
    if not grp:
        raise HTTPException(404, "VIP-Gruppe nicht gefunden.")
    member = db.execute(
        "SELECT m.*, u.username FROM vip_group_members m JOIN users u ON u.id=m.user_id WHERE m.group_id=? AND m.user_id=?",
        (group_id, target_user_id),
    ).fetchone()
    if not member:
        raise HTTPException(404, "Mitglied nicht in dieser Gruppe.")
    if member["role"] == "owner":
        raise HTTPException(409, "Der Gruppen-Inhaber kann sich nicht selbst entfernen.")

    departed_share = int(member["share_cents"] or 0)
    departed_name = member["username"]
    was_split = grp["billing_mode"] == "split"

    db.execute("DELETE FROM vip_group_members WHERE group_id=? AND user_id=?", (group_id, target_user_id))

    assumed = 0
    if was_split and departed_share > 0:
        assumed = departed_share
        db.execute(
            "UPDATE vip_groups SET owner_assumed_cents = owner_assumed_cents + ? WHERE id=?",
            (assumed, group_id),
        )
        msg = (
            f"{departed_name} ({actor_label}) hat die Gruppe verlassen – "
            f"der offene Anteil von {format_eur(assumed)} wurde automatisch wieder vom Gruppen-Inhaber übernommen."
        )
    else:
        msg = f"{departed_name} ({actor_label}) hat die Gruppe verlassen."

    db.execute("INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)", (group_id, msg))
    recalc = recalculate_vip_group_shares(db, group_id)
    return {"removed": departed_name, "owner_assumed_cents": assumed, "recalc": recalc, "message": msg}


def _paypal_credentials(db) -> Tuple[str, str, str, Dict[str, str]]:
    settings = {
        r["key"]: r["value"]
        for r in db.execute("SELECT key, value FROM video_settings WHERE key LIKE 'paypal_%'").fetchall()
    }
    client_id = (settings.get("paypal_client_id") or "").strip()
    enc_secret = (settings.get("paypal_client_secret") or "").strip()
    env = (settings.get("paypal_environment") or "sandbox").strip()
    if not client_id or not enc_secret:
        raise HTTPException(503, "PayPal ist im Admin-Bereich noch nicht vollständig eingerichtet.")
    if env not in ("sandbox", "live"):
        raise HTTPException(503, "Ungültige PayPal-Umgebung.")
    try:
        cipher = Fernet(
            base64.urlsafe_b64encode(
                hashlib.sha256(("sal-video-paypal:" + os.environ["SAL_VIDEO_SESSION_SECRET"]).encode()).digest()
            )
        )
        secret = cipher.decrypt(enc_secret.encode()).decode()
    except (InvalidToken, KeyError, ValueError) as exc:
        raise HTTPException(503, "PayPal-Secret konnte nicht entschlüsselt werden.") from exc
    base = "https://api-m.paypal.com" if env == "live" else "https://api-m.sandbox.paypal.com"
    return base, client_id, secret, settings


def _paypal_access_token(client: httpx.Client, base: str, client_id: str, secret: str) -> str:
    res = client.post(
        base + "/v1/oauth2/token",
        data={"grant_type": "client_credentials"},
        auth=(client_id, secret),
    )
    res.raise_for_status()
    token = res.json().get("access_token")
    if not token:
        raise ValueError("Kein PayPal Access-Token erhalten.")
    return token


def cancel_paypal_subscription(db, subscription_id: str, reason: str = "Vom Benutzer gekündigt") -> Tuple[bool, str]:
    """Beendet ein wiederkehrendes PayPal-Abo (v1/billing/subscriptions/{id}/cancel)."""
    sub_id = str(subscription_id or "").strip()
    if not sub_id:
        return True, ""
    try:
        base, client_id, secret, _ = _paypal_credentials(db)
    except HTTPException as exc:
        return False, str(exc.detail)
    try:
        with httpx.Client(timeout=15.0) as client:
            token = _paypal_access_token(client, base, client_id, secret)
            res = client.post(
                f"{base}/v1/billing/subscriptions/{quote(sub_id, safe='')}/cancel",
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                json={"reason": (reason or "Vom Benutzer gekündigt")[:128]},
            )
            if res.status_code in (200, 204):
                return True, "Automatische PayPal-Zahlung wurde bei PayPal beendet."
            if res.status_code == 422:
                return True, "PayPal-Abo war bereits beendet."
            detail = (res.text or "")[:200]
            logger.warning("PayPal-Abo-Kündigung fehlgeschlagen (%s): %s", res.status_code, detail)
            return False, f"PayPal meldete HTTP {res.status_code} beim Beenden des Abos ({sub_id})."
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("PayPal-Abo-Kündigung Netzwerkfehler: %s", exc)
        return False, f"PayPal-API nicht erreichbar beim Beenden des Abos ({sub_id})."


def cancel_user_paypal_subscriptions(
    db,
    user_id: int,
    kinds: Tuple[str, ...],
    reference_id: Optional[str] = None,
    reason: str = "Vom Benutzer gekündigt",
    addon: Optional[str] = None,
) -> Tuple[int, List[str]]:
    """Beendet alle passenden aktiven PayPal-Abonnements eines Benutzers und markiert sie als storniert."""
    ensure_subscription_tables(db)
    marks = ",".join("?" for _ in kinds)
    sql = f"SELECT id, paypal_subscription_id FROM paypal_checkouts WHERE user_id=? AND kind IN ({marks}) AND status IN ('approved', 'completed') AND paypal_subscription_id <> ''"
    params: List[Any] = [int(user_id), *kinds]
    if addon is not None:
        sql += " AND ((kind='creator_addon' AND reference_id=?) OR (kind='package_bundle' AND reference_id LIKE ? ESCAPE '!'))"
        suffix = addon.replace("!", "!!").replace("_", "!_").replace("%", "!%")
        params.extend([addon, "%:" + suffix])
    if reference_id is not None:
        sql += " AND reference_id=?"
        params.append(str(reference_id))
    rows = db.execute(sql, tuple(params)).fetchall()
    cancelled = 0
    warnings: List[str] = []
    seen: set = set()
    for r in rows:
        sub_id = str(r["paypal_subscription_id"] or "").strip()
        if sub_id and sub_id not in seen:
            seen.add(sub_id)
            ok, msg = cancel_paypal_subscription(db, sub_id, reason=reason)
            if ok:
                cancelled += 1
            elif addon is not None:
                # Preserve the entitlement and the reference so cancellation can be retried.
                warnings.append(msg or "PayPal hat die Kündigung nicht bestätigt.")
                break
            elif msg:
                warnings.append(msg)
        db.execute("UPDATE paypal_checkouts SET status='cancelled' WHERE id=?", (r["id"],))
    return cancelled, warnings


def _public_origin(request: Request) -> str:
    suite_origin = os.environ.get("SAL_SUITE_URL", "https://example.local").rstrip("/")
    parsed = urlsplit(suite_origin)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return suite_origin
    host = request.headers.get("host", "example.local")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme or "https")
    return f"{proto}://{host}"


def activate_order_entitlement(
    db,
    kind: str,
    user_id: int,
    reference_id: str,
    sync_music_fn: Optional[Callable] = None,
    checkout_id: str = "",
) -> str:
    """Schaltet Premium, VIP, VIP-Gruppenanteil, Kanal-Mitgliedschaft oder SAL-Coins-Aufladung nach erfolgreicher Zahlung frei."""
    ensure_subscription_tables(db)
    if kind == "sal_coins_topup":
        from modules.live_gifts import credit_wallet_topup_coins
        return credit_wallet_topup_coins(db, int(user_id), str(reference_id or ""), checkout_id or secrets.token_hex(6))
    if kind in ("premium", "vip"):
        u = db.execute("SELECT is_premium, is_vip FROM users WHERE id=?", (user_id,)).fetchone()
        if not u:
            raise HTTPException(404, "Benutzer nicht gefunden.")
        new_prem = 1 if (u["is_premium"] or kind == "premium" or kind == "vip") else 0
        new_vip = 1 if (u["is_vip"] or kind == "vip") else 0
        if sync_music_fn:
            sync_music_fn(db, user_id, bool(new_prem), bool(new_vip))
        db.execute("UPDATE users SET is_premium=?, is_vip=? WHERE id=?", (new_prem, new_vip, user_id))
        return f"{kind.upper()}-Mitgliedschaft wurde erfolgreich aktiviert."

    if kind == "creator_addon":
        from modules.packages import ensure_package_tables, sync_membership_to_music
        ensure_package_tables(db)
        a_slug = str(reference_id or "").strip().lower()
        addon = db.execute("SELECT * FROM creator_addon_plans WHERE slug=?", (a_slug,)).fetchone()
        if not addon:
            raise HTTPException(404, "Creator-Zusatzpaket nicht gefunden.")
        from modules.packages import activate_creator_addon
        activate_creator_addon(db, user_id, a_slug)
        sync_membership_to_music(db, user_id)
        return f"Creator-Zusatzpaket „{addon['name']}“ wurde erfolgreich aktiviert."

    if kind == "package_bundle":
        from modules.packages import ensure_package_tables, sync_membership_to_music
        ensure_package_tables(db)
        raw_ref = str(reference_id or "").strip().lower()
        parts = raw_ref.split(":", 1)
        m_slug = parts[0].strip() if parts else ""
        a_slug = parts[1].strip() if len(parts) > 1 else ""
        u = db.execute("SELECT is_premium, is_vip FROM users WHERE id=?", (user_id,)).fetchone()
        if not u:
            raise HTTPException(404, "Benutzer nicht gefunden.")
        activated_parts = []
        if m_slug in ("premium", "vip"):
            new_prem = 1 if (u["is_premium"] or m_slug in ("premium", "vip")) else 0
            new_vip = 1 if (u["is_vip"] or m_slug == "vip") else 0
            db.execute("UPDATE users SET is_premium=?, is_vip=? WHERE id=?", (new_prem, new_vip, user_id))
            if sync_music_fn:
                sync_music_fn(db, user_id, bool(new_prem), bool(new_vip))
            activated_parts.append(f"{m_slug.upper()}-Mitgliedschaft")
        if a_slug:
            addon = db.execute("SELECT * FROM creator_addon_plans WHERE slug=?", (a_slug,)).fetchone()
            if addon:
                from modules.packages import activate_creator_addon
                activate_creator_addon(db, user_id, a_slug)
                activated_parts.append(f"Creator-Paket „{addon['name']}“")
        sync_membership_to_music(db, user_id)
        return (" & ".join(activated_parts) or "Paket") + " wurde erfolgreich aktiviert."

    if kind == "vip_share":
        gid = int(reference_id) if str(reference_id).isdigit() else 0
        row = db.execute(
            "SELECT * FROM vip_group_members WHERE group_id=? AND user_id=?",
            (gid, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "VIP-Gruppenmitgliedschaft nicht gefunden.")
        db.execute(
            "UPDATE vip_group_members SET payment_status='paid', share_confirmed=1, share_confirmed_at=COALESCE(share_confirmed_at, CURRENT_TIMESTAMP), paypal_linked=1 WHERE group_id=? AND user_id=?",
            (gid, user_id),
        )
        u = db.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        db.execute(
            "INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)",
            (gid, f"{u['username'] if u else 'Mitglied'} hat den Gruppenanteil ({format_eur(row['share_cents'])}) bestätigt und per PayPal bezahlt."),
        )
        return "Dein VIP-Gruppenanteil wurde bestätigt, mit PayPal verknüpft und als bezahlt verbucht."

    if kind == "channel_tier":
        mid = int(reference_id) if str(reference_id).isdigit() else 0
        cm = db.execute("SELECT * FROM channel_memberships WHERE id=?", (mid,)).fetchone()
        if not cm:
            raise HTTPException(404, "Kanal-Mitgliedschaft nicht gefunden.")
        db.execute(
            "UPDATE channel_memberships SET status='active', activated_at=CURRENT_TIMESTAMP WHERE id=?",
            (mid,),
        )
        from modules.monetization import credit_channel_membership_coins
        credit_channel_membership_coins(db, mid)
        return "Deine Kanal-Mitgliedschaft ist jetzt aktiv (70 % in SAL Coins an den Kanal gutgeschrieben)."

    raise HTTPException(422, "Unbekannter Buchungstyp.")


def render_plans_dialog_html(db, prefix: str) -> str:
    prices = get_plan_prices(db)
    prem_txt = format_eur(prices["premium"])
    vip_txt = format_eur(prices["vip"])
    return (
        f'<dialog id="plans-dialog" aria-labelledby="plans-title">'
        f'<div class="dialog-head"><strong id="plans-title">SAL Premium &amp; VIP</strong>'
        f'<button type="button" onclick="document.getElementById(\'plans-dialog\').close()" aria-label="Schließen">✕</button></div>'
        f'<div class="dialog-content">'
        f'<p>Wähle dein Abo-Modell und bezahle bequem per <strong>PayPal</strong> oder <strong>Vorkasse (Überweisung)</strong>.</p>'
        f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px">'
        f'<section class="card" style="margin:0;border:1px solid #cbd5e1">'
        f'<h2 style="margin-top:0">👑 Premium</h2>'
        f'<strong style="font-size:22px">{prem_txt} / Monat</strong>'
        f'<ul style="padding-left:18px;line-height:1.65;margin:12px 0">'
        f'<li><strong>Werbefrei</strong> (nur spezielle Premium-Werbung, keine normale Werbung)</li>'
        f'<li><strong>Premium-Badge</strong> direkt neben deinem Namen</li>'
        f'<li>Zugang zu <strong>SAL Music</strong> &amp; frühem Zugriff</li>'
        f'</ul>'
        f'<div style="display:flex;gap:8px;flex-wrap:wrap">'
        f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0"><input type="hidden" name="kind" value="premium"><button type="submit">Mit PayPal buchen</button></form>'
        f'<form method="post" action="{prefix}/bank-orders" style="margin:0"><button name="plan" value="premium" class="secondary">Per Vorkasse</button></form>'
        f'</div></section>'
        f'<section class="card" style="margin:0;border:2px solid #e11d48">'
        f'<h2 style="margin-top:0">💎 VIP</h2>'
        f'<strong style="font-size:22px">{vip_txt} / Monat</strong>'
        f'<ul style="padding-left:18px;line-height:1.65;margin:12px 0">'
        f'<li>Alle <strong>Premium-Vorteile</strong> (werbefrei außer Premium-Werbung + <strong>VIP-Badge</strong>)</li>'
        f'<li>Zugang zu <strong>SAL Music</strong></li>'
        f'<li><strong>🎬 SAL Movies</strong> – voller Zugang zu allen Filmen</li>'
        f'<li><strong>Familien- &amp; Freundesgruppe (bis zu 10 Personen)</strong> – eine Person zahlt oder Kosten fair aufgeteilt (bei Austritt übernimmt automatisch der Gruppen-Inhaber)</li>'
        f'</ul>'
        f'<div style="display:flex;gap:8px;flex-wrap:wrap">'
        f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0"><input type="hidden" name="kind" value="vip"><button type="submit">Mit PayPal buchen</button></form>'
        f'<form method="post" action="{prefix}/bank-orders" style="margin:0"><button name="plan" value="vip" class="secondary">Per Vorkasse</button></form>'
        f'</div></section>'
        f'</div>'
        f'<p style="margin-top:16px"><a class="button" href="{prefix}/memberships">Meine Abos &amp; Übersicht</a> '
        f'<a class="button" href="{prefix}/vip-group">👨‍👩‍👧‍👦 VIP-Gruppe verwalten</a> '
        f'<a class="button" href="{prefix}/movies">🎬 Zu SAL Movies</a></p>'
        f'</div></dialog>'
    )


def install_subscription_routes(
    app,
    database: Callable,
    current: Callable,
    active_channel: Callable,
    require_channel_role: Callable,
    studio_tabs: Callable,
    page: Callable,
    prefix: str,
    sync_music_membership: Optional[Callable] = None,
):
    # --- 1. Abo-Übersichtsseite (/memberships) ---
    @app.get("/memberships")
    def memberships_overview(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        import json as _json
        from modules.packages import (
            effective_user_entitlements,
            ensure_package_tables,
            format_int_de,
            format_quota_label,
            list_creator_addons,
            list_membership_plans,
        )
        with database() as db:
            ensure_subscription_tables(db)
            ensure_package_tables(db)
            eff = effective_membership(db, user["id"])
            ent = effective_user_entitlements(db, user["id"])
            plans = list_membership_plans(db, active_only=True)
            addons = list_creator_addons(db, active_only=True)
            used_trials = {
                (str(r["kind"]), str(r["slug"]))
                for r in db.execute("SELECT kind, slug FROM user_package_trials WHERE user_id=?", (user["id"],)).fetchall()
            }
            pkg_orders = db.execute(
                "SELECT * FROM user_package_orders WHERE user_id=? ORDER BY created_at DESC LIMIT 15",
                (user["id"],),
            ).fetchall()
            from modules.live_gifts import user_wallet_balance_cents
            from modules.monetization import format_sal_coins
            wallet_bal_cents = user_wallet_balance_cents(db, int(user["id"]))
            ch_mems = db.execute(
                """
                SELECT m.*, t.title AS tier_title, t.badge_label, c.title AS channel_title, c.name AS channel_name
                FROM channel_memberships m
                JOIN channel_membership_tiers t ON t.id = m.tier_id
                JOIN channels c ON c.id = m.channel_id
                WHERE m.user_id = ?
                ORDER BY m.id DESC
                """,
                (user["id"],),
            ).fetchall()

        order_notice = ""
        new_order_id = (request.query_params.get("order") or "").strip()
        if new_order_id:
            order_notice += (
                f'<div style="margin:10px 0;padding:12px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #10b981;color:#065f46">'
                f'✅ Deine Paket-Bestellung <strong>{escape(new_order_id)}</strong> wurde gespeichert! Nach Zahlungseingang schaltet der Admin dein Paket direkt frei.</div>'
            )
        notice_txt = (request.query_params.get("notice") or "").strip()[:300]
        if notice_txt:
            order_notice += (
                f'<div id="membership-notice" style="margin:10px 0;padding:12px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #10b981;color:#065f46;font-weight:600">'
                f'{escape(notice_txt)}</div>'
            )
        error_txt = (request.query_params.get("error") or "").strip()[:350]
        if error_txt:
            order_notice += (
                f'<div id="membership-error" style="margin:10px 0;padding:12px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:600;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">'
                f'<span>⚠️ {escape(error_txt)}</span>'
                f'<a class="button" href="{prefix}/account?tab=wallet" style="background:#003087!important;color:#fff!important;padding:6px 12px;font-size:12.5px">💳 SAL Coins aufladen</a></div>'
            )

        addon_badge = f' <span class="membership-badge" style="background:#0f766e!important;color:#fff!important">⚡ {escape(ent["addon_name"])}</span>' if ent["addon_name"] else ""
        via = " (über VIP-Gruppe)" if ent["via_vip_group"] else ""
        status_line = f'<span class="membership-badge">{escape(ent["membership_name"])} aktiv{via}</span>{addon_badge}'
        live_summary = format_quota_label(
            ent["livestream_enabled"],
            ent["livestream_weekly_minutes"],
            ent["livestream_window_start"],
            ent["livestream_window_end"],
        )

        plan_ranks = {"free": 0, "premium": 1, "vip": 2, "community_partner": 3}
        active_m_slug = str(ent.get("membership_slug") or "free")
        active_m_rank = plan_ranks.get(active_m_slug, 0)
        active_a_slug = str(ent.get("addon_slug") or "")
        safe_order_m_slug = active_m_slug if active_m_slug in {"free", "premium", "vip"} else "free"

        # 1. Mitgliedschafts-Karten (dynamisch aus DB + Gebucht-Erkennung + Testzeitraum & Aktionen)
        from modules.packages import effective_offer_price_cents
        plan_cards_html = []
        for p in plans:
            is_invite = bool(p["invite_only"])
            p_slug = str(p["slug"])
            p_rank = plan_ranks.get(p_slug, 0)
            is_booked = (p_slug == active_m_slug)
            is_included = (active_m_rank > p_rank and not is_invite)
            t_days = int(p.get("trial_days") or 0)
            offer_c, has_promo, promo_txt = effective_offer_price_cents(p)
            promo_lbl = str(p.get("promo_label") or "").strip() or "Aktion"
            if is_invite:
                price_head = "Auf Einladung"
            elif has_promo:
                price_head = (
                    f"<span style='text-decoration:line-through;opacity:.55;font-size:17px;margin-right:6px'>{format_eur(p['price_cents'])}</span>"
                    f"<span style='color:#fbbf24'>{format_eur(offer_c)}</span> <small style='font-size:13px;font-weight:500;opacity:.8'>/ Monat</small>"
                    f"<div style='font-size:12px;color:#fcd34d;font-weight:600;margin-top:2px'>🔥 {escape(promo_lbl)}: {escape(promo_txt)}</div>"
                )
            else:
                price_head = f"{format_eur(p['price_cents'])} <small style='font-size:13px;font-weight:500;opacity:.75'>/ Monat</small>"
            feats = []
            if not p["show_regular_ads"]:
                feats.append("Keine reguläre Werbung")
                if p["show_premium_ads"]:
                    feats.append("Ausgewählte Premium-Werbung möglich")
            else:
                feats.append("Video- und Musikstreaming (werbefinanziert)")
            if p["movies_access"]:
                feats.append("Zugang zum Filmbereich (SAL Movies)")
            if p.get("offline_downloads"):
                feats.append("Offline-Downloads im Browser-Cache & in den Apps (Videos & Musik)")
            feats.append("Gilt gemeinsam für SAL Videos & SAL Music")
            feats.append(f"{'Bis zu ' if is_invite else ''}{int(p['storage_gb'])} GB Speicherplatz")
            feats.append(f"{'Individuelles Videolimit' if is_invite else format_int_de(int(p['video_limit'])) + ' Videos'}")
            feats.append(f"{'Bis zu ' if is_invite else ''}{int(p['channel_limit'])} eigene{'r Kanal' if int(p['channel_limit']) == 1 else ' Kanäle'}")
            feats.append(f"{escape(str(p['max_resolution']))} Videoqualität")
            if p["allow_paid_ads"]:
                feats.append("Bezahlte Werbung auf eigenen Videos (Video-Auswahl)")
            if p["allow_channel_memberships"]:
                feats.append("Kanal-Mitgliedschaften verkaufen")
            if p["livestream_enabled"]:
                feats.append("Livestreaming: " + format_quota_label(True, int(p["livestream_weekly_minutes"]), str(p["livestream_window_start"]), str(p["livestream_window_end"])))
            if p_slug == "vip":
                feats.append("Exklusive VIP-Benutzergruppe (bis 10 Personen)")
            elif p_slug == "premium":
                feats.append("Premium-Benutzergruppe")
            elif is_invite:
                feats.append("Persönliche Betreuung")

            status_pill = ""
            if is_booked:
                status_pill = '<span class="pkg-booked-pill">✅ Aktuell gebucht</span>'
            elif is_included:
                status_pill = '<span class="pkg-included-pill">✓ In deinem Paket enthalten</span>'
            if t_days > 0 and not is_booked and not is_included and not is_invite:
                status_pill += f'<span class="pkg-booked-pill" style="background:rgba(59,130,246,.18);color:#93c5fd;border-color:rgba(59,130,246,.45)">🎁 {t_days} Tage kostenlos testen</span>'

            action_btns = ""
            if is_booked:
                extra_vip_link = f'<a class="button" href="{prefix}/vip-group" style="background:#334155!important;color:#fff!important">👨‍👩‍👧‍👦 VIP-Gruppe</a>' if p_slug == "vip" else ""
                cancel_plan_btn = (
                    f'<form method="post" action="{prefix}/memberships/cancel-plan" style="margin:0" onsubmit="return confirm(\'Mitgliedschaft wirklich kündigen? Eine eventuell aktive automatische PayPal-Zahlung wird dabei ebenfalls beendet.\')">'
                    f'<button type="submit" style="background:#991b1b!important;border-color:#991b1b!important;color:#fff!important">✕ Abo kündigen</button></form>'
                    if p_slug in {"premium", "vip"}
                    else ""
                )
                action_btns = (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">'
                    f'<button type="button" data-pkg-tab-jump="addons" style="background:#0f766e!important;border-color:#0f766e!important;color:#fff!important">⚡ Creator-Paket dazubuchen →</button>'
                    f'{extra_vip_link}{cancel_plan_btn}</div>'
                )
            elif is_included:
                action_btns = '<p style="margin:12px 0 0;font-size:13px;color:#94a3b8">Bereits durch deine aktuelle Mitgliedschaft abgedeckt.</p>'
            elif p_slug in {"premium", "vip"} and not is_invite:
                btn_verb = "Upgraden mit PayPal" if active_m_rank > 0 else "Mit PayPal buchen"
                trial_btn = ""
                if t_days > 0 and ("membership", p_slug) not in used_trials:
                    trial_btn = (
                        f'<form method="post" action="{prefix}/memberships/start-trial" style="margin:0">'
                        f'<input type="hidden" name="kind" value="membership"><input type="hidden" name="slug" value="{escape(p_slug, quote=True)}">'
                        f'<button type="submit" style="background:#2563eb!important;border-color:#2563eb!important;color:#fff!important">🎁 {t_days} Tage gratis testen</button></form>'
                    )
                coins_can_afford = wallet_bal_cents >= int(offer_c or 0)
                coins_btn = (
                    f'<form method="post" action="{prefix}/memberships/pay-with-coins" style="margin:0" onsubmit="return confirm(\'{escape(p["name"], quote=True)} jetzt für {format_eur(offer_c)} mit deinem SAL-Coins-Guthaben bezahlen?\')">'
                    f'<input type="hidden" name="kind" value="{escape(p_slug, quote=True)}">'
                    f'<button type="submit" style="background:{"#15803d" if coins_can_afford else "#334155"}!important;border-color:{"#15803d" if coins_can_afford else "#475569"}!important;color:#fff!important">🪙 Mit SAL Coins ({format_eur(offer_c)})</button></form>'
                )
                action_btns = (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">'
                    f'{trial_btn}'
                    f'{coins_btn}'
                    f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0"><input type="hidden" name="kind" value="{escape(p_slug, quote=True)}"><button type="submit" style="background:#e11d48!important;border-color:#e11d48!important;color:#fff!important">{btn_verb}</button></form>'
                    f'<form method="post" action="{prefix}/bank-orders" style="margin:0"><button name="plan" value="{escape(p_slug, quote=True)}">Per Vorkasse</button></form></div>'
                )
            elif is_invite:
                action_btns = '<p style="margin:12px 0 0;font-size:13px;opacity:.8">Vergabe erfolgt direkt über das Team / Admin CP.</p>'

            li_html = "".join(f"<li>✓ {escape(f)}</li>" for f in feats)
            booked_cls = " is-booked" if is_booked else ""
            plan_cards_html.append(
                f'<article class="pkg-card{booked_cls}">'
                f'{status_pill}'
                f'<h3 style="color:{escape(str(p["badge_color"]), quote=True)}">{escape(p["name"])}</h3>'
                f'<div class="pkg-price">{price_head}</div>'
                f'<p class="pkg-sub">{escape(p["subtitle"])}</p>'
                f'<ul class="pkg-list">{li_html}</ul>'
                f'{action_btns}</article>'
            )

        # 2. Creator-Zusatzpakete als Karten + aufklappbare Vergleichstabelle
        addon_cards_html = []
        for a in addons:
            a_slug = str(a["slug"])
            a_booked = a_slug in ent["addon_slugs"]
            at_days = int(a.get("trial_days") or 0)
            a_offer_c, a_has_promo, a_promo_txt = effective_offer_price_cents(a)
            a_promo_lbl = str(a.get("promo_label") or "").strip() or "Aktion"
            a_pill = '<span class="pkg-booked-pill">✅ Aktuell gebucht</span>' if a_booked else ""
            if at_days > 0 and not a_booked:
                a_pill += f'<span class="pkg-booked-pill" style="background:rgba(59,130,246,.18);color:#93c5fd;border-color:rgba(59,130,246,.45)">🎁 {at_days} Tage kostenlos testen</span>'
            if a_has_promo:
                a_price_head = (
                    f"<span style='text-decoration:line-through;opacity:.55;font-size:17px;margin-right:6px'>+{format_eur(a['price_cents'])}</span>"
                    f"<span style='color:#fbbf24'>+{format_eur(a_offer_c)}</span> <small style='font-size:13px;font-weight:500;opacity:.8'>/ Monat</small>"
                    f"<div style='font-size:12px;color:#fcd34d;font-weight:600;margin-top:2px'>🔥 {escape(a_promo_lbl)}: {escape(a_promo_txt)}</div>"
                )
            else:
                a_price_head = f"+{format_eur(a['price_cents'])} <small style='font-size:13px;font-weight:500;opacity:.75'>/ Monat</small>"
            a_live = format_quota_label(bool(a["livestream_enabled"]), int(a["livestream_weekly_minutes"]), str(a["livestream_window_start"]), str(a["livestream_window_end"]))
            a_feats = [
                f"+{int(a['extra_storage_gb'])} GB zusätzlicher Speicherplatz",
                f"+{format_int_de(int(a['extra_videos']))} zusätzliche Videos",
                f"+{int(a['extra_channels'])} zusätzliche eigene Kanäle",
                f"Bis {escape(str(a['max_resolution']))} Videoqualität",
                "Erweiterte Creator-Statistiken" if a["advanced_stats"] else "Standard-Statistiken",
                "Bezahlte Werbung auf eigenen Videos" if a["allow_paid_ads"] else "Keine bezahlte Video-Werbung",
                "Kanal-Mitgliedschaften verkaufen (70 % SAL Coins)" if a["allow_channel_memberships"] else "Ohne Kanal-Mitgliedschaften",
                f"Livestream: {a_live}",
            ]
            a_feats.extend(label for field, label in (
                ("recommend_channel", "Kanal-Boost auf der Startseite"),
                ("recommend_video", "Video-Boost für das neueste öffentliche Video"),
                ("recommend_live", "Livestream-Boost im Live-Bereich"),
            ) if a.get(field))
            if a.get("weekly_coins_cents"):
                a_feats.append(f'{format_sal_coins(a["weekly_coins_cents"])} zusätzlich pro Woche')
            a_li = "".join(f"<li>✓ {escape(f)}</li>" for f in a_feats)
            if a_booked:
                a_btns = (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px">'
                    f'<span style="font-size:13px;color:#4ade80;font-weight:700">✓ Aktiv in deinem Konto</span>'
                    f'<form method="post" action="{prefix}/memberships/cancel-addon" style="margin:0" onsubmit="return confirm(\'Creator-Zusatzpaket wirklich kündigen? Eine aktive automatische PayPal-Zahlung wird ebenfalls beendet.\')">'
                    f'<input type="hidden" name="addon_slug" value="{escape(a_slug, quote=True)}">'
                    f'<button type="submit" style="background:#991b1b!important;border-color:#991b1b!important;color:#fff!important">✕ Kündigen</button></form></div>'
                )
            else:
                a_trial_btn = ""
                if at_days > 0 and ("addon", a_slug) not in used_trials:
                    a_trial_btn = (
                        f'<form method="post" action="{prefix}/memberships/start-trial" style="margin:0">'
                        f'<input type="hidden" name="kind" value="addon"><input type="hidden" name="slug" value="{escape(a_slug, quote=True)}">'
                        f'<button type="submit" style="background:#2563eb!important;border-color:#2563eb!important;color:#fff!important">🎁 {at_days} Tage gratis testen</button></form>'
                    )
                a_coins_ok = wallet_bal_cents >= int(a_offer_c or 0)
                a_coins_btn = (
                    f'<form method="post" action="{prefix}/memberships/pay-with-coins" style="margin:0" onsubmit="return confirm(\'Creator-Paket {escape(a["name"], quote=True)} jetzt für {format_eur(a_offer_c)} mit deinem SAL-Coins-Guthaben buchen?\')">'
                    f'<input type="hidden" name="kind" value="creator_addon">'
                    f'<input type="hidden" name="reference_id" value="{escape(a_slug, quote=True)}">'
                    f'<button type="submit" style="background:{"#15803d" if a_coins_ok else "#334155"}!important;border-color:{"#15803d" if a_coins_ok else "#475569"}!important;color:#fff!important">🪙 Mit SAL Coins ({format_eur(a_offer_c)})</button></form>'
                )
                a_btns = (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">'
                    f'{a_trial_btn}'
                    f'{a_coins_btn}'
                    f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0">'
                    f'<input type="hidden" name="kind" value="creator_addon">'
                    f'<input type="hidden" name="reference_id" value="{escape(a_slug, quote=True)}">'
                    f'<button type="submit" style="background:#0f766e!important;border-color:#0f766e!important;color:#fff!important">💳 Mit PayPal zubuchen</button></form>'
                    f'<form method="post" action="{prefix}/packages/order" style="margin:0">'
                    f'<input type="hidden" name="membership_slug" value="{escape(safe_order_m_slug, quote=True)}">'
                    f'<input type="hidden" name="addon_slug" value="{escape(a_slug, quote=True)}">'
                    f'<button type="submit">Per Vorkasse</button></form></div>'
                )
            a_cls = " is-booked" if a_booked else ""
            addon_cards_html.append(
                f'<article class="pkg-card{a_cls}">'
                f'{a_pill}'
                f'<h3 style="color:#2dd4bf">⚡ {escape(a["name"])}</h3>'
                f'<div class="pkg-price">{a_price_head}</div>'
                f'<p class="pkg-sub">Als Erweiterung zu deiner aktuellen Mitgliedschaft buchbar</p>'
                f'<ul class="pkg-list">{a_li}</ul>'
                f'{a_btns}</article>'
            )

        addon_headers = "".join(f"<th>{escape(a['name'])}</th>" for a in addons)
        def _addon_row(label: str, fn) -> str:
            return f"<tr><td><strong>{escape(label)}</strong></td>" + "".join(f"<td>{fn(a)}</td>" for a in addons) + "</tr>"

        addon_table_rows = "".join([
            _addon_row("Monatlicher Preis", lambda a: f"<strong>{format_eur(a['price_cents'])}</strong>"),
            _addon_row("Zusätzlicher Speicher", lambda a: f"+{int(a['extra_storage_gb'])} GB"),
            _addon_row("Zusätzliche Videos", lambda a: f"+{format_int_de(int(a['extra_videos']))}"),
            _addon_row("Zusätzliche Kanäle", lambda a: f"+{int(a['extra_channels'])}"),
            _addon_row("Videoqualität", lambda a: escape(str(a["max_resolution"]))),
            _addon_row("Erweiterte Statistiken", lambda a: "✅ Ja" if a["advanced_stats"] else "Nein"),
            _addon_row("Bezahlte Werbung (pro Video wählbar)", lambda a: "✅ Ja" if a["allow_paid_ads"] else "Nein"),
            _addon_row("Kanal-Mitgliedschaften verkaufen", lambda a: "✅ Ja" if a["allow_channel_memberships"] else "Nein"),
            _addon_row("Livestream-Kontingent & Zeitfenster", lambda a: escape(format_quota_label(bool(a["livestream_enabled"]), int(a["livestream_weekly_minutes"]), str(a["livestream_window_start"]), str(a["livestream_window_end"])))),
            _addon_row("Werbefreiheit (Zuschauer)", lambda a: "Über Mitgliedschaft"),
            _addon_row("Filmzugang (SAL Movies)", lambda a: "Über VIP"),
        ])

        # 3. Interaktiver Paketkonfigurator (mit Erkennung bereits gebuchter Pläne!)
        selectable_plans = [p for p in plans if not p["invite_only"]]
        default_cfg_m = active_m_slug if active_m_slug in {x["slug"] for x in selectable_plans} else ("vip" if active_m_slug == "community_partner" else "free")
        plan_radios_parts = []
        for p in selectable_plans:
            ps = str(p["slug"])
            p_rk = plan_ranks.get(ps, 0)
            is_cur_m = (ps == active_m_slug)
            is_inc_m = (active_m_rank > p_rk)
            price_lbl = (
                '<span style="color:#4ade80;font-weight:700">Bereits gebucht (0,00 € Aufpreis)</span>'
                if is_cur_m
                else ('<span style="color:#94a3b8">Bereits enthalten (0,00 €)</span>' if is_inc_m else format_eur(p["price_cents"]))
            )
            chk_attr = "checked" if ps == default_cfg_m else ""
            plan_radios_parts.append(
                f'<label class="cfg-radio"><input type="radio" name="membership_slug" value="{escape(ps, quote=True)}" {chk_attr}>'
                f'<span><strong>{escape(p["name"])}</strong> · {price_lbl}</span></label>'
            )
        plan_radios = "".join(plan_radios_parts)

        addon_radios_parts = [
            f'<label class="cfg-radio"><input type="radio" name="addon_slug" value="" {"checked" if not active_a_slug else ""}><span><strong>Keine Erweiterung</strong> · +0,00 €</span></label>'
        ]
        for a in addons:
            aslg = str(a["slug"])
            a_lbl = '<span style="color:#4ade80;font-weight:700">Bereits gebucht (0,00 €)</span>' if aslg in ent["addon_slugs"] else f'+{format_eur(a["price_cents"])}'
            chk_a = "checked" if aslg == active_a_slug else ""
            addon_radios_parts.append(
                f'<label class="cfg-radio"><input type="radio" name="addon_slug" value="{escape(aslg, quote=True)}" {chk_a}>'
                f'<span><strong>{escape(a["name"])}</strong> · {a_lbl}</span></label>'
            )
        addon_radios = "".join(addon_radios_parts)

        cfg_payload = _json.dumps(
            {
                "plans": {p["slug"]: p for p in selectable_plans},
                "addons": {a["slug"]: a for a in addons},
                "active_m_slug": active_m_slug,
                "active_m_rank": active_m_rank,
                "active_a_slug": active_a_slug,
                "active_addons": ent["addon_slugs"],
            }
        ).replace("<", "\\u003c")

        pkg_order_rows = "".join(
            f"<tr><td><code>{escape(o['id'])}</code></td><td>{escape(o['membership_slug'] or 'Bereits aktiv')}</td>"
            f"<td>{escape(o['addon_slug'] or 'Keine')}</td><td>{format_eur(o['amount_cents'])} / Monat</td>"
            f"<td><strong>{'✅ Aktiv' if o['status']=='approved' else ('⏳ Ausstehend (Vorkasse)' if o['status']=='pending' else 'Storniert')}</strong></td></tr>"
            for o in pkg_orders
        )

        ch_rows_parts = []
        for m in ch_mems:
            cm_status_lbl = "✅ Aktiv" if m["status"] == "active" else ("⏳ Ausstehend (Vorkasse)" if m["status"] == "pending" else "✕ Beendet")
            cm_cancel = (
                f"<form method='post' action='{prefix}/memberships/channel/{m['id']}/cancel' style='margin:0' onsubmit=\"return confirm('Kanal-Mitgliedschaft bei {escape(m['channel_title'], quote=True)} wirklich kündigen? Automatische PayPal-Zahlungen werden dabei beendet.')\">"
                f"<button type='submit' style='background:#991b1b!important;color:#fff!important;padding:6px 10px;font-size:12.5px'>✕ Kündigen</button></form>"
                if m["status"] in ("active", "pending")
                else "<span style='color:#64748b'>–</span>"
            )
            ch_rows_parts.append(
                f"<tr><td><a href='{prefix}/@{quote(m['channel_name'])}'><strong>{escape(m['channel_title'])}</strong></a></td>"
                f"<td>{escape(m['tier_title'])} ({escape(m['badge_label'])})</td>"
                f"<td>{format_eur(m['amount_cents'])} / Monat</td>"
                f"<td>{escape(m['payment_method'].upper())}</td>"
                f"<td><strong>{cm_status_lbl}</strong></td>"
                f"<td>{cm_cancel}</td></tr>"
            )
        ch_rows = "".join(ch_rows_parts)

        orders_count = len(pkg_orders) + len(ch_mems)
        orders_badge = f" ({orders_count})" if orders_count else ""
        addon_tab_badge = f" · {escape(ent['addon_name'])}" if ent["addon_name"] else ""
        addon_member_banner = (
            f'<div style="padding:12px 15px;border-radius:12px;background:#ecfdf5;border:1px solid #10b981;color:#065f46;margin-bottom:14px">'
            f'✅ Deine Mitgliedschaft <strong>{escape(ent["membership_name"])}</strong> ist bereits aktiv. '
            f'Wenn du hier ein Creator-Paket buchst, zahlst du <strong>nur den Preis des Creator-Zusatzpakets</strong> – deine bestehende Mitgliedschaft bleibt unverändert!</div>'
            if active_m_rank > 0
            else ""
        )

        body = f"""
        <style>
          .pkg-tabs{{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 16px;padding:8px;border-radius:14px;background:rgba(148,163,184,.12);border:1px solid rgba(148,163,184,.25)}}
          .pkg-tab{{appearance:none;background:transparent!important;color:inherit!important;border:1px solid transparent!important;border-radius:10px!important;padding:9px 15px!important;font-weight:700;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}}
          .pkg-tab:hover{{background:rgba(225,29,72,.1)!important}}
          .pkg-tab.is-active{{background:#e11d48!important;color:#fff!important;border-color:#e11d48!important}}
          .pkg-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:16px;margin:10px 0}}
          .pkg-card{{background:#141418;color:#f4f4f5;border:1px solid #2e2e36;border-radius:16px;padding:20px;display:flex;flex-direction:column}}
          .pkg-card.is-booked{{border:2px solid #22c55e;box-shadow:0 0 0 2px rgba(34,197,94,.2)}}
          .pkg-booked-pill{{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:rgba(34,197,94,.16);color:#4ade80;border:1px solid rgba(34,197,94,.4);font-size:12px;font-weight:800;margin-bottom:8px;width:max-content}}
          .pkg-included-pill{{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:rgba(148,163,184,.16);color:#cbd5e1;border:1px solid rgba(148,163,184,.35);font-size:12px;font-weight:700;margin-bottom:8px;width:max-content}}
          .pkg-card h3{{margin:0 0 8px;font-size:18px}}
          .pkg-price{{font-size:28px;font-weight:800;margin-bottom:4px}}
          .pkg-sub{{margin:0 0 14px;color:#a1a1aa;font-size:13.5px}}
          .pkg-list{{list-style:none;margin:0;padding:12px 0 0;border-top:1px solid #27272a;display:grid;gap:7px;font-size:13.5px;flex:1}}
          .pkg-list li{{color:#e4e4e7}}
          .pkg-table-wrap{{overflow-x:auto}}
          .pkg-table{{width:100%;border-collapse:collapse;font-size:14px}}
          .pkg-table th,.pkg-table td{{text-align:left;padding:10px 12px;border-bottom:1px solid #e5e7eb}}
          .pkg-cfg{{background:#141418;color:#f4f4f5;border:1px solid #2e2e36;border-radius:16px;padding:22px;display:grid;gap:16px}}
          .cfg-group{{display:grid;gap:8px}}
          .cfg-radio{{display:flex!important;align-items:center;gap:10px;padding:8px 12px;border:1px solid #2e2e36;border-radius:10px;background:#1c1c22;cursor:pointer;margin:0!important;color:#f4f4f5}}
          .cfg-radio input{{width:18px!important;height:18px!important;margin:0!important;accent-color:#e11d48}}
          .cfg-summary-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}}
          .cfg-stat{{background:#1c1c22;border:1px solid #2e2e36;border-radius:12px;padding:12px 14px}}
          .cfg-stat small{{display:block;color:#a1a1aa;font-size:12px;margin-bottom:4px}}
          .cfg-stat strong{{font-size:19px;color:#fff}}
          .cfg-checks{{display:grid;gap:6px;font-size:13.5px;color:#e4e4e7}}
          html body .pkg-card button{{background:#27272a!important;color:#fff!important;border:1px solid #3f3f46!important}}
        </style>
        <section class="card" style="padding:18px 20px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
                <div>
                    <h2 style="margin:0 0 6px;font-size:19px">Dein aktueller Paket-Status</h2>
                    <div>{status_line}</div>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                    <a class="button" href="{prefix}/account?tab=wallet" style="background:#15803d!important;color:#fff!important">🪙 {escape(format_sal_coins(wallet_bal_cents))} · Aufladen</a>
                    <a class="button" href="{prefix}/movies">🎬 SAL Movies</a>
                    <a class="button" href="{prefix}/offline">⬇ Offline-Videos</a>
                    <a class="button" href="{prefix}/vip-group">👨‍👩‍👧‍👦 VIP-Gruppe</a>
                    <a class="button" href="{prefix}/studio/monetization">🪙 Monetarisierung</a>
                </div>
            </div>
            {order_notice}
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px;margin-top:14px">
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:9px 12px;color:#0f172a"><small style="color:#64748b;display:block">Speicherplatz</small><strong>{ent['storage_gb']} GB</strong></div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:9px 12px;color:#0f172a"><small style="color:#64748b;display:block">Videos</small><strong>{format_int_de(ent['video_limit'])}</strong></div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:9px 12px;color:#0f172a"><small style="color:#64748b;display:block">Eigene Kanäle</small><strong>{ent['channel_limit']}</strong></div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:9px 12px;color:#0f172a"><small style="color:#64748b;display:block">Max. Qualität</small><strong>{escape(ent['max_resolution'])}</strong></div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:9px 12px;color:#0f172a"><small style="color:#64748b;display:block">Livestream</small><strong>{escape(live_summary)}</strong></div>
            </div>
        </section>

        <nav class="pkg-tabs" role="tablist" aria-label="Mitgliedschaftsbereiche" id="pkg-tab-bar">
            <button type="button" class="pkg-tab is-active" role="tab" aria-selected="true" data-pkg-tab="plans">💎 Mitgliedschaften</button>
            <button type="button" class="pkg-tab" role="tab" aria-selected="false" data-pkg-tab="addons">⚡ Creator-Pakete{addon_tab_badge}</button>
            <button type="button" class="pkg-tab" role="tab" aria-selected="false" data-pkg-tab="configurator">🧮 Paketkonfigurator</button>
            <button type="button" class="pkg-tab" role="tab" aria-selected="false" data-pkg-tab="orders">🧾 Bestellungen &amp; Kanal-Abos{orders_badge}</button>
        </nav>

        <section class="card" data-pkg-panel="plans">
            <h2 style="margin-top:0">Mitgliedschaften (SAL Videos &amp; SAL Music)</h2>
            <div class="pkg-grid">{''.join(plan_cards_html)}</div>
        </section>

        <section class="card" data-pkg-panel="addons" hidden>
            <h2 style="margin-top:0">⚡ Separate Creator-Pakete als Erweiterung</h2>
            {addon_member_banner}
            <p style="margin-top:0;color:#64748b">Du kannst ein Creator-Zusatzpaket neben deiner Mitgliedschaft nutzen. Ein Paketwechsel ersetzt das bisherige Zusatzpaket. Boost-Plätze sind begrenzt und garantieren keine Aufrufe.</p>
            <div class="pkg-grid">{''.join(addon_cards_html)}</div>
            <details style="margin-top:14px">
                <summary style="cursor:pointer;font-weight:700;padding:8px 0">📊 Detailvergleich aller Creator-Pakete anzeigen</summary>
                <div class="pkg-table-wrap" style="margin-top:10px">
                    <table class="pkg-table">
                        <thead><tr><th>Funktion</th>{addon_headers}</tr></thead>
                        <tbody>{addon_table_rows}</tbody>
                    </table>
                </div>
            </details>
        </section>

        <section class="card" data-pkg-panel="configurator" hidden>
            <h2 style="margin-top:0">🧮 Interaktiver Paketkonfigurator</h2>
            <form method="post" action="{prefix}/packages/order" class="pkg-cfg" id="pkg-configurator">
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:18px">
                    <div class="cfg-group"><strong>Mitgliedschaft</strong>{plan_radios}</div>
                    <div class="cfg-group"><strong>Creator-Erweiterung</strong>{addon_radios}</div>
                </div>
                <div style="border-top:1px solid #27272a;padding-top:14px">
                    <small style="color:#a1a1aa">Fällige Zubuchung / Upgrade</small>
                    <div style="font-size:30px;font-weight:800;margin:4px 0 4px"><span id="cfg-total-price">0,00 €</span> <small style="font-size:14px;font-weight:500;color:#a1a1aa">pro Monat</small></div>
                    <small id="cfg-already-note" style="display:block;color:#4ade80;margin-bottom:12px"></small>
                    <div class="cfg-summary-grid">
                        <div class="cfg-stat"><small>Speicherplatz</small><strong id="cfg-storage">5 GB</strong></div>
                        <div class="cfg-stat"><small>Videos</small><strong id="cfg-videos">150</strong></div>
                        <div class="cfg-stat"><small>Eigene Kanäle</small><strong id="cfg-channels">1</strong></div>
                        <div class="cfg-stat"><small>Videoqualität</small><strong id="cfg-res">1080p</strong></div>
                    </div>
                    <div class="cfg-checks" style="margin-top:14px" id="cfg-checks"></div>
                    <div style="margin-top:16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                        <button type="button" id="cfg-coins-btn" style="background:#15803d!important;color:#fff!important;font-weight:700">🪙 Mit SAL Coins bezahlen</button>
                        <button type="button" id="cfg-paypal-btn" style="background:#003087!important;color:#fff!important;font-weight:700">💳 Auswahl mit PayPal buchen</button>
                        <button type="submit" id="cfg-submit-btn" style="background:#e11d48!important;color:#fff!important">🏦 Per Vorkasse anfragen</button>
                        <small id="cfg-submit-hint" style="color:#a1a1aa"></small>
                    </div>
                </div>
            </form>
            <form method="post" action="{prefix}/memberships/pay-with-coins" id="cfg-coins-form" style="display:none">
                <input type="hidden" name="kind" value="package_bundle">
                <input type="hidden" name="reference_id" id="cfg-coins-ref" value="">
            </form>
            <form method="post" action="{prefix}/paypal/checkout" id="cfg-paypal-form" style="display:none">
                <input type="hidden" name="kind" value="package_bundle">
                <input type="hidden" name="reference_id" id="cfg-paypal-ref" value="">
            </form>
        </section>

        <section class="card" data-pkg-panel="orders" hidden>
            <h2 style="margin-top:0">🧾 Deine Paket-Bestellungen</h2>
            <div class="pkg-table-wrap">
                <table class="pkg-table">
                    <thead><tr><th>Bestell-Nr.</th><th>Mitgliedschaft</th><th>Creator-Zusatzpaket</th><th>Summe</th><th>Status</th></tr></thead>
                    <tbody>{pkg_order_rows or '<tr><td colspan="5">Noch keine Paket-Bestellungen vorhanden.</td></tr>'}</tbody>
                </table>
            </div>
            <h2 style="margin-top:24px">⭐ Deine Kanal-Mitgliedschaften</h2>
            <div class="pkg-table-wrap">
                <table class="pkg-table">
                    <thead><tr><th>Kanal</th><th>Stufe</th><th>Preis</th><th>Zahlungsart</th><th>Status</th><th>Aktion</th></tr></thead>
                    <tbody>{ch_rows or '<tr><td colspan="6">Noch keine Kanal-Mitgliedschaften gebucht.</td></tr>'}</tbody>
                </table>
            </div>
        </section>

        <script>
        (() => {{
          const tabBar = document.getElementById('pkg-tab-bar');
          const tabs = tabBar ? [...tabBar.querySelectorAll('[data-pkg-tab]')] : [];
          const panels = [...document.querySelectorAll('[data-pkg-panel]')];
          function activateTab(name) {{
            const valid = tabs.some(t => t.dataset.pkgTab === name) ? name : 'plans';
            tabs.forEach(t => {{
              const on = t.dataset.pkgTab === valid;
              t.classList.toggle('is-active', on);
              t.setAttribute('aria-selected', on ? 'true' : 'false');
            }});
            panels.forEach(p => {{ p.hidden = p.dataset.pkgPanel !== valid; }});
          }}
          if (tabBar) {{
            tabBar.addEventListener('click', ev => {{
              const btn = ev.target.closest('[data-pkg-tab]');
              if (btn) activateTab(btn.dataset.pkgTab);
            }});
          }}
          document.querySelectorAll('[data-pkg-tab-jump]').forEach(el => {{
            el.addEventListener('click', () => {{
              activateTab(el.dataset.pkgTabJump);
              tabBar?.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
            }});
          }});

          const data = {cfg_payload};
          const resOrder = {{ '720p': 1, '1080p': 2, '1440p': 3, '4K': 4 }};
          const planRank = {{ free: 0, premium: 1, vip: 2, community_partner: 3 }};
          const form = document.getElementById('pkg-configurator');
          if (!form) return;
          const eur = c => (Math.floor(c / 100)) + ',' + String(c % 100).padStart(2, '0') + ' €';
          const num = n => String(n).replace(/\\B(?=(\\d{{3}})+(?!\\d))/g, '.');
          function winLabel(s, e) {{
            if ((!s || s === '00:00') && (!e || e === '24:00' || e === '23:59')) return 'Rund um die Uhr';
            return (s || '00:00') + '–' + (e || '24:00') + ' Uhr';
          }}
          function liveLabel(en, mins, s, e) {{
            if (!en) return 'Nicht enthalten';
            const q = !mins ? 'Unbegrenzt' : (mins % 60 === 0 ? (mins / 60) + ' Std./Woche' : mins + ' Min./Woche');
            return q + ' (' + winLabel(s, e) + ')';
          }}
          const ppBtn = document.getElementById('cfg-paypal-btn');
          const ppForm = document.getElementById('cfg-paypal-form');
          const ppRef = document.getElementById('cfg-paypal-ref');
          const coinsBtn = document.getElementById('cfg-coins-btn');
          const coinsForm = document.getElementById('cfg-coins-form');
          const coinsRef = document.getElementById('cfg-coins-ref');
          function update() {{
            const mSlug = form.querySelector('input[name=membership_slug]:checked')?.value || 'free';
            const aSlug = form.querySelector('input[name=addon_slug]:checked')?.value || '';
            const m = data.plans[mSlug] || Object.values(data.plans)[0];
            const a = aSlug ? data.addons[aSlug] : null;
            const mAlready = (planRank[mSlug] || 0) <= (data.active_m_rank || 0);
            const aAlready = data.active_addons.includes(aSlug);
            const mCharge = mAlready ? 0 : (m?.price_cents || 0);
            const aCharge = (a && !aAlready) ? (a.price_cents || 0) : 0;
            const dueTotal = mCharge + aCharge;
            const storage = (m?.storage_gb || 0) + (a?.extra_storage_gb || 0);
            const videos = (m?.video_limit || 0) + (a?.extra_videos || 0);
            const channels = (m?.channel_limit || 0) + (a?.extra_channels || 0);
            const bestRes = (resOrder[a?.max_resolution] || 0) > (resOrder[m?.max_resolution] || 0) ? a.max_resolution : (m?.max_resolution || '1080p');
            document.getElementById('cfg-total-price').textContent = eur(dueTotal);
            const note = document.getElementById('cfg-already-note');
            if (note) {{
              if (dueTotal <= 0) note.textContent = '✓ Diese Auswahl ist bereits in deinem Konto aktiv.';
              else if (mAlready && a && !aAlready) note.textContent = '✓ ' + (m?.name || 'Mitgliedschaft') + ' bereits gebucht – fällig ist nur das Creator-Zusatzpaket (' + a.name + ').';
              else note.textContent = '';
            }}
            document.getElementById('cfg-storage').textContent = storage + ' GB';
            document.getElementById('cfg-videos').textContent = num(videos);
            document.getElementById('cfg-channels').textContent = String(channels);
            document.getElementById('cfg-res').textContent = bestRes;
            const paidAds = Boolean(m?.allow_paid_ads || a?.allow_paid_ads);
            const chMems = Boolean(m?.allow_channel_memberships || a?.allow_channel_memberships);
            const liveOn = Boolean(m?.livestream_enabled || a?.livestream_enabled);
            const liveMins = a?.livestream_enabled ? a.livestream_weekly_minutes : (m?.livestream_weekly_minutes || 0);
            const liveS = a?.livestream_enabled ? a.livestream_window_start : (m?.livestream_window_start || '00:00');
            const liveE = a?.livestream_enabled ? a.livestream_window_end : (m?.livestream_window_end || '24:00');
            const checks = [
              [!m?.show_regular_ads, 'Keine reguläre Werbung'],
              [Boolean(m?.offline_downloads), 'Offline-Downloads im Browser-Cache & in den Apps (Videos & Musik)'],
              [Boolean(m?.movies_access), 'Zugang zum Filmbereich (SAL Movies)'],
              [m?.slug === 'vip', 'VIP-Benutzergruppe (bis 10 Personen)'],
              [paidAds, 'Bezahlte Werbung schalten (freie Video-Auswahl)'],
              [chMems, 'Kanal-Mitgliedschaften verkaufen (70 % SAL Coins)'],
              [liveOn, 'Livestream-Funktion: ' + liveLabel(liveOn, liveMins, liveS, liveE)]
            ];
            const box = document.getElementById('cfg-checks');
            box.innerHTML = checks.map(([ok, txt]) => '<div style="color:' + (ok ? '#4ade80' : '#94a3b8') + '">' + (ok ? '✓ ' : '✕ ') + txt + '</div>').join('');
            const btn = document.getElementById('cfg-submit-btn');
            const hint = document.getElementById('cfg-submit-hint');
            btn.disabled = dueTotal <= 0;
            if (ppBtn) ppBtn.disabled = dueTotal <= 0;
            if (ppRef) ppRef.value = mSlug + ':' + aSlug;
            if (coinsBtn) coinsBtn.disabled = dueTotal <= 0;
            if (coinsRef) coinsRef.value = mSlug + ':' + aSlug;
            hint.textContent = dueTotal <= 0 ? 'Wähle ein Upgrade oder ein noch nicht gebuchtes Creator-Zusatzpaket.' : 'Fälliger Betrag: ' + eur(dueTotal) + ' / Monat';
          }}
          if (coinsBtn && coinsForm) {{
            coinsBtn.addEventListener('click', () => {{
              if (coinsBtn.disabled) return;
              if (confirm('Auswahl jetzt direkt mit deinem SAL-Coins-Guthaben bezahlen?')) coinsForm.submit();
            }});
          }}
          if (ppBtn && ppForm) {{
            ppBtn.addEventListener('click', () => {{
              if (!ppBtn.disabled) ppForm.submit();
            }});
          }}
          const qs = new URLSearchParams(location.search);
          const qTab = qs.get('tab');
          const qPlan = qs.get('plan');
          const qAddon = qs.get('addon');
          if (qPlan) {{
            const r = form.querySelector('input[name=membership_slug][value="' + CSS.escape(qPlan) + '"]');
            if (r) r.checked = true;
          }}
          if (qAddon !== null) {{
            const r = form.querySelector('input[name=addon_slug][value="' + CSS.escape(qAddon) + '"]');
            if (r) r.checked = true;
          }}
          if (qTab) activateTab(qTab);
          else if (qPlan || qAddon || location.hash === '#pkg-configurator') activateTab('configurator');
          else activateTab('plans');
          if (qs.get('notice') || qs.get('order')) {{
            window.scrollTo({{ top: 0, behavior: 'smooth' }});
          }}
          form.addEventListener('change', update);
          update();
        }})();
        </script>
        """
        return page("Mitgliedschaften & Creator-Pakete", body, user["username"])

    @app.post("/memberships/start-trial")
    def start_user_package_trial(request: Request, kind: str = Form(...), slug: str = Form(...)):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        clean_kind = kind.strip().lower()
        clean_slug = slug.strip().lower()
        if clean_kind not in ("membership", "addon"):
            raise HTTPException(422, "Ungültiger Testtyp.")
        import datetime as _dt
        from modules.packages import ensure_package_tables, sync_membership_to_music
        with database() as db:
            ensure_subscription_tables(db)
            ensure_package_tables(db)
            if db.execute(
                "SELECT 1 FROM user_package_trials WHERE user_id=? AND kind=? AND slug=?",
                (user["id"], clean_kind, clean_slug),
            ).fetchone():
                raise HTTPException(409, "Du hast den kostenlosen Testzeitraum für dieses Paket bereits genutzt.")
            if clean_kind == "membership":
                plan = db.execute("SELECT * FROM membership_plans WHERE slug=? AND active=1 AND invite_only=0", (clean_slug,)).fetchone()
                t_days = int(plan["trial_days"] or 0) if plan else 0
                if not plan or t_days < 1:
                    raise HTTPException(404, "Für diese Mitgliedschaft ist aktuell kein Testzeitraum aktiv.")
                if clean_slug == "vip":
                    db.execute("UPDATE users SET is_vip=1, is_premium=1 WHERE id=?", (user["id"],))
                elif clean_slug == "premium":
                    db.execute("UPDATE users SET is_premium=1 WHERE id=?", (user["id"],))
                label = str(plan["name"])
                dest_tab = "plans"
            else:
                addon = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (clean_slug,)).fetchone()
                t_days = int(addon["trial_days"] or 0) if addon else 0
                if not addon or t_days < 1:
                    raise HTTPException(404, "Für dieses Creator-Paket ist aktuell kein Testzeitraum aktiv.")
                from modules.packages import activate_creator_addon
                activate_creator_addon(db, user["id"], clean_slug)
                label = str(addon["name"])
                dest_tab = "addons"
            exp_dt = (_dt.datetime.utcnow() + _dt.timedelta(days=t_days)).strftime("%Y-%m-%d %H:%M:%S")
            db.execute(
                "INSERT INTO user_package_trials (user_id, kind, slug, trial_days, expires_at) VALUES (?, ?, ?, ?, ?)",
                (user["id"], clean_kind, clean_slug, t_days, exp_dt),
            )
            sync_membership_to_music(db, int(user["id"]))
        notice = f"🎁 Dein {t_days}-tägiger kostenloser Testzeitraum für „{label}“ ist jetzt aktiv (bis {exp_dt[:10]})!"
        return RedirectResponse(f"{prefix}/memberships?tab={dest_tab}&notice={quote(notice)}", status_code=303)

    @app.post("/memberships/cancel-plan")
    def cancel_user_membership_plan(request: Request):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        from modules.packages import ensure_package_tables, sync_membership_to_music
        with database() as db:
            ensure_subscription_tables(db)
            ensure_package_tables(db)
            eff = effective_membership(db, int(user["id"]))
            pp_cancelled, pp_warnings = cancel_user_paypal_subscriptions(
                db,
                int(user["id"]),
                ("premium", "vip", "package_bundle"),
                reason="Mitgliedschaft vom Benutzer gekündigt",
            )
            if eff.get("via_vip_group") and eff.get("vip_group_id"):
                try:
                    remove_member_from_vip_group(db, int(eff["vip_group_id"]), int(user["id"]), "Abo gekündigt")
                except HTTPException:
                    pass
            db.execute("UPDATE users SET is_premium=0, is_vip=0 WHERE id=?", (user["id"],))
            db.execute(
                "UPDATE user_package_orders SET status='cancelled' WHERE user_id=? AND status='pending' AND membership_slug IN ('premium', 'vip')",
                (user["id"],),
            )
            sync_membership_to_music(db, int(user["id"]))
        parts = ["✅ Deine Mitgliedschaft wurde gekündigt und auf „Kostenlos“ umgestellt."]
        if pp_cancelled:
            parts.append(f"Die automatische PayPal-Zahlung ({pp_cancelled} Abo) wurde ebenfalls beendet.")
        if pp_warnings:
            parts.append("Hinweis: " + pp_warnings[0])
        return RedirectResponse(prefix + "/memberships?notice=" + quote(" ".join(parts)), status_code=303)

    @app.post("/memberships/cancel-addon")
    def cancel_user_creator_addon(request: Request, addon_slug: str = Form("")):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships?tab=addons"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        from modules.packages import ensure_package_tables, sync_membership_to_music
        with database() as db:
            ensure_subscription_tables(db)
            ensure_package_tables(db)
            row = db.execute("SELECT creator_addon_slug,karaoke_addon FROM users WHERE id=?", (user["id"],)).fetchone()
            active = {row["creator_addon_slug"]} - {""}
            if row["karaoke_addon"]:
                active.add("karaoke")
            target = addon_slug or (next(iter(active)) if len(active)==1 else "")
            if not target or target not in active:
                raise HTTPException(409, "Bitte ein aktives Zusatzpaket auswählen.")
            pp_cancelled, pp_warnings = cancel_user_paypal_subscriptions(
                db, int(user["id"]), ("creator_addon", "package_bundle"),
                reason="Creator-Zusatzpaket vom Benutzer gekündigt", addon=target,
            )
            if pp_warnings:
                return RedirectResponse(prefix + "/memberships?tab=addons&error=" +
                    quote("Kündigung nicht bestätigt. Das Zusatzpaket bleibt aktiv. " + pp_warnings[0]), status_code=303)
            if target == "karaoke":
                db.execute("UPDATE users SET karaoke_addon=0 WHERE id=?", (user["id"],))
            db.execute("UPDATE users SET creator_addon_slug='' WHERE id=? AND creator_addon_slug=?", (user["id"],target))
            db.execute(
                "UPDATE user_package_orders SET status='cancelled' WHERE user_id=? AND status='pending' AND addon_slug=?",
                (user["id"],target),
            )
            sync_membership_to_music(db, int(user["id"]))
        parts = ["✅ Dein Creator-Zusatzpaket wurde gekündigt."]
        if pp_cancelled:
            parts.append(f"Die automatische PayPal-Zahlung ({pp_cancelled} Abo) wurde ebenfalls beendet.")
        if pp_warnings:
            parts.append("Hinweis: " + pp_warnings[0])
        return RedirectResponse(prefix + "/memberships?tab=addons&notice=" + quote(" ".join(parts)), status_code=303)

    @app.post("/memberships/channel/{membership_id}/cancel")
    def cancel_user_channel_membership(membership_id: int, request: Request):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships?tab=orders"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        with database() as db:
            ensure_subscription_tables(db)
            cm = db.execute(
                """
                SELECT m.*, c.title AS channel_title
                FROM channel_memberships m
                JOIN channels c ON c.id = m.channel_id
                WHERE m.id=? AND m.user_id=?
                """,
                (membership_id, user["id"]),
            ).fetchone()
            if not cm:
                raise HTTPException(404, "Kanal-Mitgliedschaft nicht gefunden.")
            pp_cancelled, pp_warnings = cancel_user_paypal_subscriptions(
                db,
                int(user["id"]),
                ("channel_tier",),
                reference_id=str(membership_id),
                reason="Kanal-Mitgliedschaft vom Benutzer gekündigt",
            )
            db.execute("UPDATE channel_memberships SET status='cancelled' WHERE id=? AND user_id=?", (membership_id, user["id"]))
        parts = [f"✅ Deine Kanal-Mitgliedschaft bei „{cm['channel_title']}“ wurde gekündigt."]
        if pp_cancelled:
            parts.append("Die automatische PayPal-Zahlung wurde ebenfalls beendet.")
        if pp_warnings:
            parts.append("Hinweis: " + pp_warnings[0])
        return RedirectResponse(prefix + "/memberships?tab=orders&notice=" + quote(" ".join(parts)), status_code=303)

    # --- 1d. Mitgliedschaft, Creator-Paket, Kombi, VIP-Anteil & Kanal-Abo direkt mit SAL Coins bezahlen ---
    @app.post("/memberships/pay-with-coins")
    def pay_membership_with_coins(
        request: Request,
        kind: str = Form(...),
        reference_id: str = Form(""),
    ):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
        clean_kind = (kind or "").strip().lower()
        if clean_kind not in ("premium", "vip", "creator_addon", "package_bundle", "channel_tier", "vip_share"):
            raise HTTPException(422, "Ungültiger Buchungstyp.")

        from modules.live_gifts import ensure_live_gifts_tables, user_wallet_balance_cents
        from modules.monetization import format_sal_coins
        from modules.packages import channel_has_memberships_privilege, effective_offer_price_cents, effective_user_entitlements, ensure_package_tables

        uid = int(user["id"])
        ref = (reference_id or "").strip()
        redirect_base = f"{prefix}/memberships"
        with database() as db:
            ensure_subscription_tables(db)
            ensure_package_tables(db)
            ensure_live_gifts_tables(db)
            prices = get_plan_prices(db)
            amount_cents = 0
            item_label = ""
            tier_row = None
            stored_m = ""
            stored_a = ""

            if clean_kind in ("premium", "vip"):
                m_row = db.execute("SELECT * FROM membership_plans WHERE slug=?", (clean_kind,)).fetchone()
                if m_row:
                    amount_cents, _, _ = effective_offer_price_cents(dict(m_row))
                    item_label = f"SAL {m_row['name']}-Mitgliedschaft (1 Monat)"
                else:
                    amount_cents = prices[clean_kind]
                    item_label = f"SAL {clean_kind.upper()}-Mitgliedschaft (1 Monat)"
                stored_m = clean_kind
            elif clean_kind == "creator_addon":
                a_slug = ref.lower()
                addon = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (a_slug,)).fetchone()
                if not addon:
                    return RedirectResponse(f"{redirect_base}?error=" + quote("Creator-Zusatzpaket nicht gefunden."), status_code=303)
                ent = effective_user_entitlements(db, uid)
                if a_slug in ent["addon_slugs"]:
                    return RedirectResponse(f"{redirect_base}?error=" + quote(f"Das Creator-Zusatzpaket „{addon['name']}“ ist bereits aktiv."), status_code=303)
                ref = a_slug
                amount_cents, _, _ = effective_offer_price_cents(dict(addon))
                item_label = f"Creator-Zusatzpaket: {addon['name']} (1 Monat)"
                stored_a = a_slug
            elif clean_kind == "package_bundle":
                parts = ref.lower().split(":", 1)
                m_slug = parts[0].strip() if parts else "free"
                a_slug = parts[1].strip() if len(parts) > 1 else ""
                ent = effective_user_entitlements(db, uid)
                rank = {"free": 0, "premium": 1, "vip": 2, "community_partner": 3}
                cur_m_rank = rank.get(str(ent.get("membership_slug") or "free"), 0)
                m_plan = db.execute("SELECT * FROM membership_plans WHERE slug=? AND active=1", (m_slug,)).fetchone()
                if not m_plan or m_plan["invite_only"]:
                    return RedirectResponse(f"{redirect_base}?error=" + quote("Diese Mitgliedschaft kann nicht direkt gebucht werden."), status_code=303)
                a_plan = None
                if a_slug:
                    a_plan = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (a_slug,)).fetchone()
                    if not a_plan:
                        return RedirectResponse(f"{redirect_base}?error=" + quote("Gewähltes Creator-Zusatzpaket nicht gefunden."), status_code=303)
                already_m = rank.get(m_slug, 0) <= cur_m_rank
                already_a = a_slug in ent["addon_slugs"]
                m_offer_c, _, _ = effective_offer_price_cents(dict(m_plan))
                a_offer_c = effective_offer_price_cents(dict(a_plan))[0] if a_plan else 0
                amount_cents = (0 if already_m else m_offer_c) + (0 if (not a_plan or already_a) else a_offer_c)
                if amount_cents <= 0:
                    return RedirectResponse(f"{redirect_base}?error=" + quote("Diese Auswahl ist bereits in deinem Konto aktiv."), status_code=303)
                stored_m = m_slug if not already_m else ""
                stored_a = a_slug if (a_plan and not already_a) else ""
                ref = f"{stored_m}:{stored_a}"
                names = []
                if stored_m:
                    names.append(f"SAL {m_plan['name']}")
                if stored_a and a_plan:
                    names.append(f"Creator-Paket {a_plan['name']}")
                item_label = " + ".join(names) + " (1 Monat)"
            elif clean_kind == "vip_share":
                gid = int(ref) if ref.isdigit() else 0
                mem = db.execute(
                    "SELECT m.*, g.name AS group_name FROM vip_group_members m JOIN vip_groups g ON g.id=m.group_id WHERE m.group_id=? AND m.user_id=?",
                    (gid, uid),
                ).fetchone()
                if not mem or int(mem["share_cents"] or 0) < 1:
                    return RedirectResponse(f"{prefix}/vip-group", status_code=303)
                amount_cents = int(mem["share_cents"])
                item_label = f"VIP-Gruppenanteil: {mem['group_name']}"
                redirect_base = f"{prefix}/vip-group"
            elif clean_kind == "channel_tier":
                tid = int(ref) if ref.isdigit() else 0
                tier_row = db.execute(
                    "SELECT t.*, c.name AS channel_name, c.title AS channel_title, c.user_id AS owner_user_id, c.memberships_enabled "
                    "FROM channel_membership_tiers t JOIN channels c ON c.id=t.channel_id WHERE t.id=? AND t.active=1",
                    (tid,),
                ).fetchone()
                ch_row = {"user_id": tier_row["owner_user_id"], "memberships_enabled": tier_row["memberships_enabled"]} if tier_row else None
                if not tier_row or not channel_has_memberships_privilege(db, ch_row):
                    return RedirectResponse(f"{redirect_base}?error=" + quote("Kanal-Mitgliedschaft nicht verfügbar."), status_code=303)
                amount_cents = int(tier_row["price_cents"])
                item_label = f"Kanal-Mitgliedschaft: {tier_row['channel_title']} ({tier_row['title']})"
                redirect_base = f"{prefix}/@{quote(tier_row['channel_name'])}/membership"

            from modules.live_gifts import lock_wallet
            lock_wallet(db, uid)
            bal = user_wallet_balance_cents(db, uid)
            if bal < amount_cents:
                missing = amount_cents - bal
                err_msg = (
                    f"Nicht genügend SAL Coins Guthaben ({format_sal_coins(bal)} verfügbar, "
                    f"{format_sal_coins(amount_cents)} benötigt – es fehlen {format_sal_coins(missing)})."
                )
                return RedirectResponse(f"{prefix}/memberships?error=" + quote(err_msg), status_code=303)

            tx_id = "COINS-" + secrets.token_hex(8).upper()
            db.execute(
                """
                INSERT INTO sal_coin_wallet_ledger (user_id, kind, reference_key, coins_cents, note)
                VALUES (?, 'membership_payment', ?, ?, ?)
                """,
                (uid, f"coinpay:{tx_id}", -amount_cents, f"Mitgliedschaft bezahlt: {item_label}"),
            )

            if clean_kind == "channel_tier" and tier_row is not None:
                mid = db.execute(
                    "INSERT INTO channel_memberships (channel_id, tier_id, user_id, status, payment_method, amount_cents) "
                    "VALUES (?, ?, ?, 'pending', 'paypal', ?)",
                    (tier_row["channel_id"], tier_row["id"], uid, amount_cents),
                ).lastrowid
                ref = str(mid)

            if clean_kind in ("premium", "vip", "creator_addon", "package_bundle"):
                db.execute(
                    """
                    INSERT INTO user_package_orders (id, user_id, membership_slug, addon_slug, amount_cents, status, approved_at)
                    VALUES (?, ?, ?, ?, ?, 'approved', CURRENT_TIMESTAMP)
                    """,
                    (tx_id, uid, stored_m, stored_a, amount_cents),
                )

            act_msg = activate_order_entitlement(db, clean_kind, uid, ref, sync_music_membership, checkout_id=tx_id)
            new_bal = user_wallet_balance_cents(db, uid)

        ok_msg = f"✅ {act_msg} Bezahlt mit {format_sal_coins(amount_cents)} (Restguthaben: {format_sal_coins(new_bal)})."
        sep = "&" if "?" in redirect_base else "?"
        return RedirectResponse(f"{redirect_base}{sep}notice=" + quote(ok_msg), status_code=303)

    # --- 2. PayPal Checkout & Verifizierte Rückkehr ---
    @app.post("/paypal/checkout")
    def paypal_checkout(
        request: Request,
        kind: str = Form(...),
        reference_id: str = Form(""),
        confirmed: str = Form("0"),
    ):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        if kind not in ("premium", "vip", "vip_share", "channel_tier", "creator_addon", "package_bundle", "sal_coins_topup"):
            raise HTTPException(422, "Ungültiger Buchungstyp.")

        is_confirmed = confirmed.strip().lower() in ("1", "true", "yes", "on")

        with database() as db:
            ensure_subscription_tables(db)
            base, client_id, secret, pp_settings = _paypal_credentials(db)
            prices = get_plan_prices(db)
            ref = reference_id.strip()
            orig_ref = ref
            description = ""
            plan_id = ""
            amount_cents = 0
            item_name = ""
            item_desc = ""
            item_sku = ""
            tier_row = None

            if kind in ("premium", "vip"):
                from modules.packages import effective_offer_price_cents, ensure_package_tables
                ensure_package_tables(db)
                m_row = db.execute("SELECT * FROM membership_plans WHERE slug=?", (kind,)).fetchone()
                if m_row:
                    offer_c, has_promo, promo_txt = effective_offer_price_cents(dict(m_row))
                    amount_cents = offer_c
                    plan_id = str(m_row["paypal_plan_id"] or pp_settings.get(f"paypal_{kind}_plan") or "").strip()
                    t_days = int(m_row["trial_days"] or 0)
                else:
                    amount_cents = prices[kind]
                    has_promo, promo_txt, t_days = False, "", 0
                    plan_id = (pp_settings.get(f"paypal_{kind}_plan") or "").strip()
                item_name = f"SAL {kind.upper()} Mitgliedschaft (1 Monat)"
                base_desc = (
                    "SAL Videos & SAL Music VIP-Abo inkl. SAL Movies & VIP-Gruppe (bis 10 Personen)"
                    if kind == "vip"
                    else "SAL Videos & SAL Music Premium-Abo (werbefrei außer Premium-Werbung & Offline-Cache)"
                )
                extra_offer = []
                if t_days > 0:
                    extra_offer.append(f"🎁 {t_days} Tage kostenlos testen")
                if has_promo:
                    extra_offer.append(f"🔥 Aktion: {promo_txt}")
                item_desc = base_desc + (f" · {' · '.join(extra_offer)}" if extra_offer else "")
                description = f"{item_name} – Konto: {user['username']}"
            elif kind == "creator_addon":
                from modules.packages import effective_offer_price_cents, effective_user_entitlements, ensure_package_tables
                ensure_package_tables(db)
                a_slug = ref.lower()
                addon = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (a_slug,)).fetchone()
                if not addon:
                    raise HTTPException(404, "Creator-Zusatzpaket nicht gefunden.")
                ent = effective_user_entitlements(db, int(user["id"]))
                if a_slug in ent["addon_slugs"]:
                    raise HTTPException(409, f"Das Creator-Zusatzpaket „{addon['name']}“ ist bereits in deinem Konto aktiv.")
                ref = a_slug
                offer_c, has_promo, promo_txt = effective_offer_price_cents(dict(addon))
                t_days = int(addon["trial_days"] or 0) if "trial_days" in addon.keys() else 0
                plan_id = str(addon["paypal_plan_id"] or "").strip() if "paypal_plan_id" in addon.keys() else ""
                amount_cents = offer_c
                item_name = f"SAL Creator-Zusatzpaket: {addon['name']} (1 Monat)"
                base_desc = f"+{int(addon['extra_storage_gb'])} GB Speicher, +{int(addon['extra_videos'])} Videos, +{int(addon['extra_channels'])} Kanäle"
                extra_offer = []
                if t_days > 0:
                    extra_offer.append(f"🎁 {t_days} Tage kostenlos testen")
                if has_promo:
                    extra_offer.append(f"🔥 Aktion: {promo_txt}")
                item_desc = base_desc + (f" · {' · '.join(extra_offer)}" if extra_offer else "")
                description = f"{item_name} – Konto: {user['username']}"
            elif kind == "package_bundle":
                from modules.packages import effective_offer_price_cents, effective_user_entitlements, ensure_package_tables
                ensure_package_tables(db)
                parts = ref.lower().split(":", 1)
                m_slug = parts[0].strip() if parts else "free"
                a_slug = parts[1].strip() if len(parts) > 1 else ""
                ent = effective_user_entitlements(db, int(user["id"]))
                rank = {"free": 0, "premium": 1, "vip": 2, "community_partner": 3}
                cur_m_rank = rank.get(str(ent.get("membership_slug") or "free"), 0)
                m_plan = db.execute("SELECT * FROM membership_plans WHERE slug=? AND active=1", (m_slug,)).fetchone()
                if not m_plan or m_plan["invite_only"]:
                    raise HTTPException(422, "Diese Mitgliedschaft kann nicht direkt gebucht werden.")
                a_plan = None
                if a_slug:
                    a_plan = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (a_slug,)).fetchone()
                    if not a_plan:
                        raise HTTPException(422, "Gewähltes Creator-Zusatzpaket nicht gefunden.")
                already_m = rank.get(m_slug, 0) <= cur_m_rank
                already_a = a_slug in ent["addon_slugs"]
                m_offer_c, _, _ = effective_offer_price_cents(dict(m_plan))
                a_offer_c = effective_offer_price_cents(dict(a_plan))[0] if a_plan else 0
                m_charge = 0 if already_m else m_offer_c
                a_charge = 0 if (not a_plan or already_a) else a_offer_c
                amount_cents = m_charge + a_charge
                if amount_cents <= 0:
                    raise HTTPException(422, "Diese Auswahl ist bereits in deinem Konto aktiv.")
                stored_m = m_slug if not already_m else ""
                stored_a = a_slug if (a_plan and not already_a) else ""
                ref = f"{stored_m}:{stored_a}"
                orig_ref = f"{m_slug}:{a_slug}"
                names = []
                if stored_m:
                    names.append(f"SAL {m_plan['name']}")
                if stored_a and a_plan:
                    names.append(f"Creator-Paket {a_plan['name']}")
                item_name = " + ".join(names) + " (1 Monat)"
                item_desc = "Gemeinsame SAL Videos & SAL Music Paketbuchung" + (f" (bestehende {ent['membership_name']}-Mitgliedschaft bereits angerechnet)" if already_m and stored_a else "")
                description = f"{item_name} – Konto: {user['username']}"
            elif kind == "vip_share":
                gid = int(ref) if ref.isdigit() else 0
                mem = db.execute(
                    "SELECT m.*, g.name AS group_name FROM vip_group_members m JOIN vip_groups g ON g.id=m.group_id WHERE m.group_id=? AND m.user_id=?",
                    (gid, user["id"]),
                ).fetchone()
                if not mem or int(mem["share_cents"] or 0) < 1:
                    raise HTTPException(404, "Kein offener Gruppenanteil gefunden.")
                amount_cents = int(mem["share_cents"])
                item_name = f"VIP-Gruppenanteil: {mem['group_name']}"
                item_desc = f"Monatlicher Kostenanteil für VIP-Gruppe „{mem['group_name']}“"
                description = f"{item_name} – Konto: {user['username']}"
            elif kind == "channel_tier":
                from modules.packages import channel_has_memberships_privilege
                tid = int(ref) if ref.isdigit() else 0
                tier_row = db.execute(
                    "SELECT t.*, c.title AS channel_title, c.user_id AS owner_user_id, c.memberships_enabled FROM channel_membership_tiers t "
                    "JOIN channels c ON c.id=t.channel_id WHERE t.id=? AND t.active=1",
                    (tid,),
                ).fetchone()
                ch_row = {"user_id": tier_row["owner_user_id"], "memberships_enabled": tier_row["memberships_enabled"]} if tier_row else None
                if not tier_row or not channel_has_memberships_privilege(db, ch_row):
                    raise HTTPException(404, "Kanal-Mitgliedschaft nicht verfügbar.")
                amount_cents = int(tier_row["price_cents"])
                item_name = f"Kanal-Mitgliedschaft: {tier_row['channel_title']} ({tier_row['title']})"
                item_desc = f"Unterstützung für Kanal {tier_row['channel_title']} – Stufe {tier_row['title']}"
                description = f"{item_name} – Konto: {user['username']}"
            elif kind == "sal_coins_topup":
                from modules.live_gifts import get_topup_pack_by_slug
                from modules.monetization import format_sal_coins
                pack = get_topup_pack_by_slug(db, ref, active_only=True)
                if not pack:
                    raise HTTPException(404, "SAL-Coins-Aufladepaket nicht gefunden.")
                ref = str(pack["slug"])
                orig_ref = ref
                amount_cents = int(pack["price_cents"])
                item_sku = str(pack.get("paypal_product_id") or "")[:127]
                item_name = f"SAL Coins Aufladung: {pack['name']}"
                item_desc = f"Guthaben-Aufladung ({format_sal_coins(pack['coins_cents'])}) für Live-Geschenke & SAL Coins"
                description = f"{item_name} – Konto: {user['username']}"

            site_row = db.execute("SELECT value FROM video_settings WHERE key='site_title'").fetchone()
            default_brand = (site_row["value"] if site_row else "") or "SAL Videos"
            brand_name = (pp_settings.get("paypal_brand_name") or "").strip() or default_brand
            payee_email = (pp_settings.get("paypal_payee_email") or "").strip()
            raw_soft = (pp_settings.get("paypal_soft_descriptor") or "").strip() or brand_name
            soft_descriptor = re.sub(r"[^A-Za-z0-9 *.-]", "", raw_soft).strip()[:22] or "SAL Videos"
            checkout_mode = (pp_settings.get("paypal_checkout_mode") or "orders").strip().lower()
            use_subscription_plan = (checkout_mode == "subscriptions" and kind in ("premium", "vip", "creator_addon") and bool(plan_id))

            # Schritt 1: Klare Bestellübersicht mit Empfänger, Leistung & Gesamtbetrag (wie bei WooCommerce)
            if not is_confirmed:
                pay_mode_label = (
                    "PayPal-Abonnement (wiederkehrend monatlich)"
                    if use_subscription_plan
                    else "PayPal-Direktzahlung (einmalige Zahlung, keine automatische Verlängerung)"
                )
                payee_email_html = f'<br><small style="color:#64748b">{escape(payee_email)}</small>' if payee_email else ""
                payee_line = f'<tr><th style="text-align:left;padding:10px 12px;color:#475569;width:36%">PayPal-Empfänger</th><td style="padding:10px 12px"><strong>{escape(brand_name)}</strong>{payee_email_html}</td></tr>'
                summary_html = (
                    f'<section class="card" style="max-width:640px;margin:24px auto">'
                    f'<h2 style="margin-top:0">🧾 Bestellübersicht &amp; Zahlungsdetails</h2>'
                    f'<p style="color:#475569;margin-top:0">Bitte prüfe deine Bestellung vor der Weiterleitung zu PayPal. Im PayPal-Fenster findest du diese Artikeldetails auch oben/unten unter dem Einkaufswagen-Symbol (🛍️).</p>'
                    f'<div style="border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;margin:14px 0">'
                    f'<table style="width:100%;border-collapse:collapse;font-size:14.5px">'
                    f'<tbody>'
                    f'{payee_line}'
                    f'<tr style="border-top:1px solid #f1f5f9"><th style="text-align:left;padding:10px 12px;color:#475569">Leistung / Artikel</th><td style="padding:10px 12px"><strong>{escape(item_name)}</strong><br><small style="color:#64748b">{escape(item_desc)}</small></td></tr>'
                    f'<tr style="border-top:1px solid #f1f5f9"><th style="text-align:left;padding:10px 12px;color:#475569">Konto</th><td style="padding:10px 12px">{escape(user["username"])}</td></tr>'
                    f'<tr style="border-top:1px solid #f1f5f9"><th style="text-align:left;padding:10px 12px;color:#475569">Zahlungsart</th><td style="padding:10px 12px">{escape(pay_mode_label)}</td></tr>'
                    f'<tr style="border-top:2px solid #e2e8f0;background:#f8fafc"><th style="text-align:left;padding:12px;font-size:16px">Gesamtbetrag</th><td style="padding:12px;font-size:18px;font-weight:800;color:#0f172a">{format_eur(amount_cents)}</td></tr>'
                    f'</tbody></table></div>'
                    f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:16px">'
                    f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0">'
                    f'<input type="hidden" name="kind" value="{escape(kind, quote=True)}">'
                    f'<input type="hidden" name="reference_id" value="{escape(orig_ref, quote=True)}">'
                    f'<input type="hidden" name="confirmed" value="1">'
                    f'<button type="submit" style="background:#003087!important;color:#fff!important;font-weight:800;padding:12px 20px">💳 Weiter zu PayPal ({format_eur(amount_cents)})</button>'
                    f'</form>'
                    f'<a class="button" href="{prefix}/{"account?tab=wallet" if kind == "sal_coins_topup" else "memberships"}" style="background:#334155!important">Abbrechen</a>'
                    f'</div></section>'
                )
                return page("Bestellübersicht · PayPal", summary_html, user["username"])

            if kind == "channel_tier" and tier_row is not None:
                mid = db.execute(
                    "INSERT INTO channel_memberships (channel_id, tier_id, user_id, status, payment_method, amount_cents) "
                    "VALUES (?, ?, ?, 'pending', 'paypal', ?)",
                    (tier_row["channel_id"], tier_row["id"], user["id"], amount_cents),
                ).lastrowid
                ref = str(mid)

            checkout_id = "PP-" + secrets.token_hex(10).upper()
            from modules.mail_service import resolve_public_base_url
            base_public = resolve_public_base_url(request, db, prefix).rstrip("/")
            return_url = f"{base_public}/paypal/return?checkout={checkout_id}"
            cancel_url = f"{base_public}/paypal/cancel?checkout={checkout_id}"

        # WICHTIG: PayPal-Netzwerkanfragen außerhalb offener DB-Transaktionen ausführen (keine DB-Locks blockieren!)
        try:
            with httpx.Client(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
                token = _paypal_access_token(client, base, client_id, secret)
                headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
                approve_url = ""
                pp_sub_id = ""
                pp_order_id = ""

                if use_subscription_plan:
                    res = client.post(
                        base + "/v1/billing/subscriptions",
                        headers=headers,
                        json={
                            "plan_id": plan_id,
                            "custom_id": checkout_id,
                            "application_context": {
                                "brand_name": brand_name[:127],
                                "locale": "de-DE",
                                "shipping_preference": "NO_SHIPPING",
                                "user_action": "SUBSCRIBE_NOW",
                                "return_url": return_url,
                                "cancel_url": cancel_url,
                            },
                        },
                    )
                    res.raise_for_status()
                    data = res.json()
                    pp_sub_id = str(data.get("id") or "")
                    approve_url = next((l["href"] for l in data.get("links", []) if l.get("rel") == "approve"), "")
                else:
                    eur_val = f"{amount_cents // 100}.{amount_cents % 100:02d}"
                    purchase_unit: Dict[str, Any] = {
                        "reference_id": checkout_id,
                        "invoice_id": checkout_id,
                        "custom_id": f"{kind}:{ref}:u{user['id']}"[:127],
                        "description": description[:127],
                        "soft_descriptor": soft_descriptor,
                        "amount": {
                            "currency_code": "EUR",
                            "value": eur_val,
                            "breakdown": {
                                "item_total": {"currency_code": "EUR", "value": eur_val},
                            },
                        },
                        "items": [
                            {
                                "name": item_name[:127],
                                "description": item_desc[:127],
                                **({"sku": item_sku} if item_sku else {}),
                                "quantity": "1",
                                "category": "DIGITAL_GOODS",
                                "unit_amount": {"currency_code": "EUR", "value": eur_val},
                            }
                        ],
                    }
                    if payee_email and "@" in payee_email:
                        purchase_unit["payee"] = {"email_address": payee_email}
                    res = client.post(
                        base + "/v2/checkout/orders",
                        headers={**headers, "PayPal-Request-Id": checkout_id},
                        json={
                            "intent": "CAPTURE",
                            "purchase_units": [purchase_unit],
                            "payment_source": {
                                "paypal": {
                                    "experience_context": {
                                        "brand_name": brand_name[:127],
                                        "locale": "de-DE",
                                        "landing_page": "LOGIN",
                                        "shipping_preference": "NO_SHIPPING",
                                        "user_action": "PAY_NOW",
                                        "payment_method_preference": "IMMEDIATE_PAYMENT_REQUIRED",
                                        "return_url": return_url,
                                        "cancel_url": cancel_url,
                                    }
                                }
                            },
                        },
                    )
                    res.raise_for_status()
                    data = res.json()
                    pp_order_id = str(data.get("id") or "")
                    approve_url = next((l["href"] for l in data.get("links", []) if l.get("rel") in ("payer-action", "approve")), "")

                if not approve_url:
                    raise ValueError("PayPal lieferte keine Weiterleitungs-URL.")
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            err_body = ""
            status_code = 0
            if isinstance(exc, httpx.HTTPStatusError):
                status_code = exc.response.status_code
                err_body = (exc.response.text or "")[:300]
            logger.warning("PayPal-Checkout fehlgeschlagen: %s %s", exc, err_body)
            if status_code == 403 and use_subscription_plan:
                raise HTTPException(
                    502,
                    "PayPal-Abo-API wurde abgelehnt (HTTP 403 NOT_AUTHORIZED). Bitte unter developer.paypal.com → Live-App → Features „Subscriptions“ aktivieren oder im Admin-CP auf Direktzahlung umstellen.",
                ) from exc
            raise HTTPException(502, "PayPal-Checkout konnte nicht gestartet werden. Bitte PayPal-Einstellungen im Admin-CP prüfen.") from exc

        with database() as db:
            db.execute(
                "INSERT INTO paypal_checkouts (id, user_id, kind, reference_id, amount_cents, paypal_order_id, paypal_subscription_id, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'created')",
                (checkout_id, user["id"], kind, ref, amount_cents, pp_order_id, pp_sub_id),
            )

        return RedirectResponse(approve_url, status_code=303)

    @app.get("/paypal/verify-return")
    def verify_paypal_return_helper(request: Request):
        return RedirectResponse(prefix + "/paypal/return?" + str(request.url.query), status_code=302)

    def handle_paypal_return(request: Request):
        user = current(request)
        checkout_id = (request.query_params.get("checkout") or "").strip()
        subscription_id = (request.query_params.get("subscription_id") or "").strip()
        order_token = (request.query_params.get("token") or "").strip()

        if not checkout_id or not user:
            return page(
                "PayPal-Rückleitung",
                f'<section class="card"><p>Du bist von PayPal zurückgekehrt.</p>'
                f'<p>Ohne gültige, serverseitig bestätigte Buchung wird keine Mitgliedschaft freigeschaltet.</p>'
                f'<a class="button" href="{prefix}/memberships">Zu meinen Abos</a></section>',
                user["username"] if user else None,
            )

        with database() as db:
            ensure_subscription_tables(db)
            chk_row = db.execute(
                "SELECT * FROM paypal_checkouts WHERE id=? AND user_id=?",
                (checkout_id, user["id"]),
            ).fetchone()
            if not chk_row:
                raise HTTPException(404, "PayPal-Buchung nicht gefunden.")
            chk = dict(chk_row)
            if chk["status"] == "completed":
                back_href = f"{prefix}/account?tab=wallet" if chk["kind"] == "sal_coins_topup" else f"{prefix}/memberships"
                back_lbl = "🪙 Zu meinem Guthaben" if chk["kind"] == "sal_coins_topup" else "Zu meinen Abos"
                return page(
                    "PayPal bestätigt",
                    f'<section class="card"><h2>Bereits freigeschaltet</h2><p>Diese Zahlung wurde bereits bestätigt.</p>'
                    f'<a class="button" href="{back_href}">{back_lbl}</a></section>',
                    user["username"],
                )
            base, client_id, secret, _ = _paypal_credentials(db)

        verified = False
        try:
            with httpx.Client(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
                token = _paypal_access_token(client, base, client_id, secret)
                headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
                if chk["paypal_subscription_id"]:
                    sid = chk["paypal_subscription_id"]
                    if subscription_id and subscription_id != sid:
                        raise HTTPException(400, "Ungültige Subscription-ID.")
                    res = client.get(f"{base}/v1/billing/subscriptions/{quote(sid, safe='')}", headers=headers)
                    res.raise_for_status()
                    st = str(res.json().get("status") or "").upper()
                    verified = st in ("ACTIVE", "APPROVED")
                elif chk["paypal_order_id"]:
                    oid = chk["paypal_order_id"]
                    if order_token and order_token != oid:
                        raise HTTPException(400, "Ungültige Order-ID.")
                    res = client.post(f"{base}/v2/checkout/orders/{quote(oid, safe='')}/capture", headers=headers, json={})
                    res.raise_for_status()
                    st = str(res.json().get("status") or "").upper()
                    verified = st == "COMPLETED"
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("PayPal-Bestätigung fehlgeschlagen: %s", exc)
            raise HTTPException(502, "PayPal-Zahlung konnte nicht verifiziert werden.") from exc

        with database() as db:
            if not verified:
                db.execute("UPDATE paypal_checkouts SET status='failed' WHERE id=?", (checkout_id,))
                back_href = f"{prefix}/account?tab=wallet" if chk["kind"] == "sal_coins_topup" else f"{prefix}/memberships"
                return page(
                    "PayPal nicht bestätigt",
                    f'<section class="card"><h2>Zahlung noch nicht abgeschlossen</h2>'
                    f'<p>PayPal hat diese Zahlung noch nicht als bezahlt bestätigt.</p>'
                    f'<a class="button" href="{back_href}">Zurück</a></section>',
                    user["username"],
                )

            msg = activate_order_entitlement(db, chk["kind"], user["id"], chk["reference_id"], sync_music_membership, checkout_id=checkout_id)
            db.execute(
                "UPDATE paypal_checkouts SET status='completed', completed_at=CURRENT_TIMESTAMP WHERE id=?",
                (checkout_id,),
            )
            cm_mail_info = None
            if chk["kind"] == "channel_tier" and str(chk["reference_id"] or "").isdigit():
                row_cm = db.execute(
                    """
                    SELECT m.channel_id, m.user_id, c.title AS channel_title, t.title AS tier_name, u.username AS actor
                    FROM channel_memberships m
                    JOIN channels c ON c.id = m.channel_id
                    JOIN channel_membership_tiers t ON t.id = m.tier_id
                    JOIN users u ON u.id = m.user_id
                    WHERE m.id=?
                    """,
                    (int(chk["reference_id"]),),
                ).fetchone()
                if row_cm:
                    from modules.mail_service import resolve_public_base_url
                    cm_mail_info = (dict(row_cm), resolve_public_base_url(request, db, prefix))
        if cm_mail_info:
            info, b_url = cm_mail_info
            from modules.mail_service import dispatch_mail_event_async
            dispatch_mail_event_async(
                database,
                "new_channel_member",
                channel_id=int(info["channel_id"]),
                exclude_user_id=int(info["user_id"]),
                context={
                    "channel_title": info["channel_title"],
                    "actor": info["actor"],
                    "tier_name": info["tier_name"],
                    "rel_url": "/studio/memberships",
                },
                base_url=b_url,
            )

        if chk["kind"] == "sal_coins_topup":
            return page(
                "SAL Coins aufgeladen",
                f'<section class="card"><h2>✅ Guthaben erfolgreich aufgeladen!</h2><p>{escape(msg)}</p>'
                f'<p><a class="button" href="{prefix}/account?tab=wallet">🪙 Zu meinem SAL Coins Guthaben</a> '
                f'<a class="button" href="{prefix}/">🔴 Zur Startseite &amp; Livestreams</a></p></section>',
                user["username"],
            )

        return page(
            "Zahlung erfolgreich",
            f'<section class="card"><h2>✅ Vielen Dank!</h2><p>{escape(msg)}</p>'
            f'<p><a class="button" href="{prefix}/memberships">Zu meinen Abos</a> '
            f'<a class="button" href="{prefix}/movies">🎬 Zu SAL Movies</a> '
            f'<a class="button" href="{prefix}/vip-group">👨‍👩‍👧‍👦 Zur VIP-Gruppe</a></p></section>',
            user["username"],
        )

    app.state.handle_paypal_return = handle_paypal_return

    # --- 3. VIP Familien- & Freundesgruppe (max. 10 Personen) ---
    def _parse_eur_to_cents(raw: str) -> int:
        cleaned = str(raw or "").strip().replace("€", "").replace(" ", "").replace(",", ".")
        if not cleaned:
            return 0
        try:
            val = float(cleaned)
        except ValueError:
            return 0
        return max(0, min(100000, int(round(val * 100))))

    def _send_vip_share_emails(request: Request, db, group_id: int, only_user_id: Optional[int] = None) -> Tuple[int, List[str], List[str]]:
        from modules.mail_service import resolve_public_base_url, send_email
        grp = db.execute(
            "SELECT g.*, u.username AS owner_username FROM vip_groups g JOIN users u ON u.id=g.owner_user_id WHERE g.id=?",
            (group_id,),
        ).fetchone()
        if not grp:
            return 0, [], []
        base_public = resolve_public_base_url(request, db, prefix).rstrip("/")
        sql = (
            "SELECT m.*, u.username, u.email FROM vip_group_members m "
            "JOIN users u ON u.id = m.user_id "
            "WHERE m.group_id = ? AND m.role <> 'owner' AND m.share_cents > 0"
        )
        params: List[Any] = [group_id]
        if only_user_id is not None:
            sql += " AND m.user_id = ?"
            params.append(int(only_user_id))
        targets = db.execute(sql, tuple(params)).fetchall()
        sent = 0
        no_email: List[str] = []
        errors: List[str] = []
        total_txt = format_eur(int(grp["total_price_cents"] or 1999))
        for m in targets:
            tok = str(m["share_confirm_token"] or "").strip() if "share_confirm_token" in m.keys() else ""
            if not tok:
                tok = secrets.token_urlsafe(24)
                db.execute(
                    "UPDATE vip_group_members SET share_confirm_token=? WHERE group_id=? AND user_id=?",
                    (tok, group_id, m["user_id"]),
                )
            share_url = f"{base_public}/vip-group/share/{tok}"
            share_txt = format_eur(int(m["share_cents"] or 0))
            rec_email = str(m["email"] or "").strip()
            if not rec_email or "@" not in rec_email:
                no_email.append(str(m["username"]))
                continue
            subject = f"VIP-Gruppe „{grp['name']}“: Dein anteiliger Beitrag ({share_txt} / Monat)"
            body_text = (
                f"Hallo {m['username']},\n\n"
                f"{grp['owner_username']} hat die Zahlungsaufteilung für eure gemeinsame VIP Familien- & Freundesgruppe „{grp['name']}“ aktualisiert.\n\n"
                f"• Gesamtpreis VIP-Gruppe: {total_txt} / Monat\n"
                f"• Dein monatlicher Anteil: {share_txt} / Monat\n\n"
                f"Bitte bestätige deine anteilige Zahlung über den folgenden Link und verknüpfe bzw. bezahle deinen Anteil direkt mit PayPal:\n"
                f"{share_url}\n\n"
                f"Hinweis: Solange dein Konto in der VIP-Gruppe ist, profitierst du auf SAL Videos & SAL Music von allen VIP-Vorteilen inklusive SAL Movies.\n\n"
                f"Viele Grüße\nSAL Videos & SAL Music"
            )
            ok, err_msg = send_email(db, rec_email, subject, body_text)
            if ok:
                sent += 1
                db.execute(
                    "UPDATE vip_group_members SET share_notified_at=CURRENT_TIMESTAMP WHERE group_id=? AND user_id=?",
                    (group_id, m["user_id"]),
                )
            else:
                errors.append(f"{m['username']}: {err_msg}")
        return sent, no_email, errors

    @app.get("/vip-group")
    def vip_group_page(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        notice_msg = (request.query_params.get("notice") or "").strip()[:300]
        with database() as db:
            ensure_subscription_tables(db)
            eff = effective_membership(db, user["id"])
            grp_row = db.execute(
                """
                SELECT g.*, u.username AS owner_username
                FROM vip_group_members m
                JOIN vip_groups g ON g.id = m.group_id
                JOIN users u ON u.id = g.owner_user_id
                WHERE m.user_id = ?
                """,
                (user["id"],),
            ).fetchone()

            if not grp_row:
                if eff["own_vip"] or user["is_admin"]:
                    body = f"""
                    <section class="card">
                        <h2>👨‍👩‍👧‍👦 Deine VIP Familien- &amp; Freundesgruppe erstellen</h2>
                        <p>Als VIP-Mitglied kannst du bis zu <strong>{VIP_GROUP_MAX_MEMBERS} Personen</strong> (inkl. dir) in deine Gruppe aufnehmen.
                        Alle Mitglieder erhalten vollen VIP-Zugang (werbefrei außer Premium-Werbung, VIP-Badge &amp; <strong>SAL Movies</strong>).</p>
                        <form method="post" action="{prefix}/vip-group/create">
                            <label>Gruppenname<input name="name" maxlength="80" value="Meine VIP-Gruppe" required></label>
                            <label>Zahlungsmodell
                                <select name="billing_mode">
                                    <option value="owner_pays">Eine Person zahlt alles (19,99 € / Monat)</option>
                                    <option value="split">Aufgeteilt – jeder zahlt seinen fairen Anteil an den 19,99 €</option>
                                </select>
                            </label>
                            <button type="submit">VIP-Gruppe jetzt erstellen</button>
                        </form>
                    </section>
                    """
                else:
                    body = f"""
                    <section class="card">
                        <h2>👨‍👩‍👧‍👦 VIP Familien- &amp; Freundesgruppe</h2>
                        <p>Du bist aktuell in keiner VIP-Gruppe und hast kein eigenes VIP-Abo.</p>
                        <p>Mit <strong>VIP (19,99 € / Monat)</strong> erhältst du Zugang zu <strong>SAL Movies</strong> und kannst bis zu <strong>10 Personen</strong> in deine Gruppe aufnehmen – entweder auf deine Rechnung oder fair aufgeteilt!</p>
                        <p><a class="button" href="{prefix}/memberships">💎 VIP-Abo ansehen &amp; buchen</a></p>
                    </section>
                    """
                return page("VIP-Gruppe", body, user["username"])

            recalculate_vip_group_shares(db, grp_row["id"])
            grp_row = db.execute(
                "SELECT g.*, u.username AS owner_username FROM vip_groups g JOIN users u ON u.id=g.owner_user_id WHERE g.id=?",
                (grp_row["id"],),
            ).fetchone()
            members = db.execute(
                """
                SELECT m.*, u.username, u.email
                FROM vip_group_members m
                JOIN users u ON u.id = m.user_id
                WHERE m.group_id = ?
                ORDER BY CASE WHEN m.role='owner' THEN 0 ELSE 1 END, m.joined_at ASC
                """,
                (grp_row["id"],),
            ).fetchall()
            # Sicherstellen, dass jedes zahlungspflichtige Mitglied einen Bestätigungs-Token hat
            for m in members:
                if m["role"] != "owner" and int(m["share_cents"] or 0) > 0 and not str(m["share_confirm_token"] or "").strip():
                    new_tok = secrets.token_urlsafe(24)
                    db.execute(
                        "UPDATE vip_group_members SET share_confirm_token=? WHERE group_id=? AND user_id=?",
                        (new_tok, grp_row["id"], m["user_id"]),
                    )
            members = db.execute(
                """
                SELECT m.*, u.username, u.email
                FROM vip_group_members m
                JOIN users u ON u.id = m.user_id
                WHERE m.group_id = ?
                ORDER BY CASE WHEN m.role='owner' THEN 0 ELSE 1 END, m.joined_at ASC
                """,
                (grp_row["id"],),
            ).fetchall()
            events = db.execute(
                "SELECT * FROM vip_group_events WHERE group_id=? ORDER BY id DESC LIMIT 15",
                (grp_row["id"],),
            ).fetchall()
            from modules.mail_service import resolve_public_base_url
            base_public = resolve_public_base_url(request, db, prefix).rstrip("/")

        is_owner = grp_row["owner_user_id"] == user["id"]
        my_member = next((m for m in members if m["user_id"] == user["id"]), None)
        owner_assumed = int(grp_row["owner_assumed_cents"] or 0)
        total_cents = int(grp_row["total_price_cents"] or 1999)
        split_mode = str(grp_row["split_mode"] or "equal") if "split_mode" in grp_row.keys() else "equal"
        non_owner_members = [m for m in members if m["role"] != "owner"]

        member_rows = ""
        for m in members:
            role_txt = "👑 Gruppen-Inhaber" if m["role"] == "owner" else "Mitglied"
            is_conf = bool(m["share_confirmed"]) if "share_confirmed" in m.keys() else False
            is_pp = bool(m["paypal_linked"]) if "paypal_linked" in m.keys() else False
            if m["payment_status"] == "paid":
                if m["role"] == "owner":
                    st_html = "<span style='color:#15803d;font-weight:700'>✅ Inhaber</span>"
                elif is_pp:
                    st_html = "<span style='color:#15803d;font-weight:700'>💳 PayPal verknüpft &amp; bezahlt</span>"
                else:
                    st_html = "<span style='color:#15803d;font-weight:700'>✅ Bezahlt</span>"
            elif m["payment_status"] == "covered_by_owner":
                st_html = "<span style='color:#475569'>Über Inhaber abgedeckt</span>"
            else:
                if is_conf:
                    st_html = "<span style='color:#0369a1;font-weight:700'>✓ Anteil bestätigt · PayPal/Zahlung offen</span>"
                else:
                    st_html = "<span style='color:#b45309;font-weight:700'>⏳ Bestätigung &amp; Zahlung offen</span>"

            share_display = format_eur(m["share_cents"])
            if m["role"] == "owner" and owner_assumed > 0:
                share_display += f" <small style='color:#b45309'>(+ {format_eur(owner_assumed)} aus Austritt übernommen)</small>"

            action_parts = []
            if is_owner and m["role"] != "owner":
                tok = str(m["share_confirm_token"] or "").strip() if "share_confirm_token" in m.keys() else ""
                if int(m["share_cents"] or 0) > 0 and tok:
                    share_link = f"{base_public}/vip-group/share/{tok}"
                    action_parts.append(
                        f"<form method='post' action='{prefix}/vip-group/members/{m['user_id']}/resend-share-mail' style='margin:0;display:inline'>"
                        f"<button type='submit' style='padding:6px 10px;font-size:12.5px'>📧 E-Mail senden</button></form>"
                    )
                    action_parts.append(
                        f"<button type='button' data-copy-share='{escape(share_link, quote=True)}' style='padding:6px 10px;font-size:12.5px'>🔗 Link kopieren</button>"
                    )
                action_parts.append(
                    f"<form method='post' action='{prefix}/vip-group/members/{m['user_id']}/remove' "
                    f"onsubmit=\"return confirm('Mitglied wirklich entfernen? Offene Anteile gehen wieder an dich zurück.')\" style='margin:0;display:inline'>"
                    f"<button type='submit' style='background:#b91c1c;color:#fff;padding:6px 10px;font-size:12.5px'>Entfernen</button></form>"
                )
            elif not is_owner and m["user_id"] == user["id"]:
                tok = str(m["share_confirm_token"] or "").strip() if "share_confirm_token" in m.keys() else ""
                if int(m["share_cents"] or 0) > 0 and tok:
                    action_parts.append(
                        f"<a class='button' href='{prefix}/vip-group/share/{escape(tok, quote=True)}' style='padding:6px 10px;font-size:12.5px'>💳 Anteil bestätigen / PayPal</a>"
                    )
                action_parts.append(
                    f"<form method='post' action='{prefix}/vip-group/leave' "
                    f"onsubmit=\"return confirm('VIP-Gruppe wirklich verlassen? Dein Anteil wird wieder vom Gruppen-Inhaber übernommen.')\" style='margin:0;display:inline'>"
                    f"<button type='submit' style='background:#b91c1c;color:#fff;padding:6px 10px;font-size:12.5px'>Gruppe verlassen</button></form>"
                )
            email_hint = f"<br><small style='color:#64748b'>{escape(str(m['email']))}</small>" if (is_owner and m["email"]) else ""
            action_cell = f"<div style='display:flex;gap:6px;flex-wrap:wrap;align-items:center'>{''.join(action_parts)}</div>"
            member_rows += (
                f"<tr><td style='padding:10px 8px;border-bottom:1px solid rgba(148,163,184,.2)'><strong>{escape(m['username'])}</strong>{email_hint}</td>"
                f"<td style='padding:10px 8px;border-bottom:1px solid rgba(148,163,184,.2)'>{role_txt}</td>"
                f"<td style='padding:10px 8px;border-bottom:1px solid rgba(148,163,184,.2)'><strong>{share_display}</strong></td>"
                f"<td style='padding:10px 8px;border-bottom:1px solid rgba(148,163,184,.2)'>{st_html}</td>"
                f"<td style='padding:10px 8px;border-bottom:1px solid rgba(148,163,184,.2)'>{action_cell}</td></tr>"
            )

        owner_controls = ""
        if is_owner:
            cur_dist_mode = "owner_pays" if grp_row["billing_mode"] == "owner_pays" else ("split_custom" if split_mode == "custom" else "split_equal")
            custom_rows = []
            for m in non_owner_members:
                cur_val_cents = int(m["custom_share_cents"]) if ("custom_share_cents" in m.keys() and int(m["custom_share_cents"]) >= 0) else int(m["share_cents"] or 0)
                eur_val_str = f"{cur_val_cents // 100},{cur_val_cents % 100:02d}"
                custom_rows.append(
                    f"<div style='display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 12px;border:1px solid rgba(148,163,184,.3);border-radius:10px'>"
                    f"<div><strong>{escape(m['username'])}</strong>"
                    f"<small style='display:block;color:#64748b'>{escape(str(m['email'] or 'Keine E-Mail hinterlegt'))}</small></div>"
                    f"<div style='display:flex;align-items:center;gap:6px'><input type='text' inputmode='decimal' class='vip-share-input' name='share_eur_{m['user_id']}' value='{eur_val_str}' style='width:105px;margin:0;text-align:right'><span>€ / Monat</span></div>"
                    f"</div>"
                )
            custom_box_html = (
                f"<div id='vip-custom-shares-box' style='display:{'grid' if cur_dist_mode == 'split_custom' else 'none'};gap:8px;margin-top:12px'>"
                f"<strong style='font-size:14px'>Individuelle Monatsanteile je Mitglied (Gesamtpreis: {format_eur(total_cents)})</strong>"
                + ("".join(custom_rows) if custom_rows else "<p style='color:#64748b;margin:0'>Füge zuerst mindestens ein Mitglied hinzu, um individuelle Anteile zu verteilen.</p>")
                + f"<div id='vip-owner-remainder' style='padding:10px 12px;border-radius:10px;background:rgba(15,118,110,.1);border:1px solid rgba(15,118,110,.3);font-size:14px'>Dein verbleibender Inhaber-Anteil: <strong>{format_eur(my_member['share_cents'] if my_member else total_cents)}</strong></div>"
                f"</div>"
            )
            add_form = (
                f"<form method='post' action='{prefix}/vip-group/members/add' style='display:flex;gap:10px;flex-wrap:wrap;align-items:end;margin-top:12px'>"
                f"<label style='margin:0;flex:1;min-width:220px'>Neues Mitglied per Benutzername aufnehmen"
                f"<input name='username' maxlength='80' required placeholder='Benutzername eingeben'></label>"
                f"<button type='submit'>＋ Aufnehmen</button></form>"
                if len(members) < VIP_GROUP_MAX_MEMBERS
                else f"<p><strong>Maximale Gruppengröße ({VIP_GROUP_MAX_MEMBERS}/{VIP_GROUP_MAX_MEMBERS}) erreicht.</strong></p>"
            )
            owner_controls = f"""
            <section class="card">
                <h3 style="margin-top:0">💶 Zahlungen nachträglich ändern &amp; auf Mitglieder verteilen</h3>
                <p style="margin-top:0;color:#64748b">Du kannst jederzeit das Zahlungsmodell wechseln oder Beträge frei auf die Gruppenmitglieder verteilen. Beteiligte Mitglieder erhalten automatisch eine E-Mail mit einem direkten Link zur Bestätigung &amp; PayPal-Verknüpfung.</p>
                <form method="post" action="{prefix}/vip-group/shares/save" id="vip-shares-form">
                    <label style="margin:0 0 10px">Zahlungsaufteilung ({format_eur(total_cents)} / Monat)
                        <select name="distribution_mode" id="vip-dist-mode">
                            <option value="owner_pays" {"selected" if cur_dist_mode=='owner_pays' else ""}>Eine Person (Inhaber) zahlt komplett ({format_eur(total_cents)})</option>
                            <option value="split_equal" {"selected" if cur_dist_mode=='split_equal' else ""}>Gleichmäßig auf alle Mitglieder aufteilen (automatisch berechnet)</option>
                            <option value="split_custom" {"selected" if cur_dist_mode=='split_custom' else ""}>Individuelle Anteile je Gruppenmitglied festlegen</option>
                        </select>
                    </label>
                    {custom_box_html}
                    <label style="display:flex;align-items:center;gap:8px;margin:14px 0;cursor:pointer">
                        <input type="checkbox" name="send_emails" value="1" checked style="width:18px;height:18px;margin:0">
                        <span>📧 E-Mail mit Bestätigungs- &amp; PayPal-Link an alle beteiligten Mitglieder senden</span>
                    </label>
                    <button type="submit" style="background:#e11d48!important;color:#fff!important;font-weight:700">💾 Zahlungsverteilung speichern &amp; benachrichtigen</button>
                </form>
                <small style="display:block;color:#64748b;margin-top:8px">Hinweis: Verlässt ein Mitglied im geteilten Modus die Gruppe, übernimmt automatisch der Gruppen-Inhaber den offenen Anteil.</small>
            </section>

            <section class="card">
                <h3 style="margin-top:0">⚙️ Gruppenname &amp; Mitglieder verwalten</h3>
                <form method="post" action="{prefix}/vip-group/settings" style="display:flex;gap:12px;flex-wrap:wrap;align-items:end">
                    <label style="margin:0;flex:1;min-width:220px">Gruppenname<input name="name" maxlength="80" value="{escape(grp_row['name'], quote=True)}" required></label>
                    <input type="hidden" name="billing_mode" value="{escape(grp_row['billing_mode'], quote=True)}">
                    <button type="submit">Name speichern</button>
                </form>
                <hr style="margin:16px 0;border:0;border-top:1px solid #e2e8f0">
                {add_form}
            </section>
            <script>
            (() => {{
              const sel = document.getElementById('vip-dist-mode');
              const box = document.getElementById('vip-custom-shares-box');
              const remEl = document.getElementById('vip-owner-remainder');
              const totalCents = {total_cents};
              const eur = c => Math.floor(c / 100) + ',' + String(c % 100).padStart(2, '0') + ' €';
              function parseCents(v) {{
                const n = parseFloat(String(v || '').replace(',', '.').replace(/[^0-9.]/g, ''));
                return isFinite(n) && n >= 0 ? Math.round(n * 100) : 0;
              }}
              function recalc() {{
                if (!box || !remEl) return;
                let sum = 0;
                box.querySelectorAll('.vip-share-input').forEach(inp => {{ sum += parseCents(inp.value); }});
                const rem = totalCents - sum;
                if (rem < 0) {{
                  remEl.style.borderColor = '#ef4444';
                  remEl.innerHTML = '⚠️ Summe der Mitglieder-Anteile (' + eur(sum) + ') übersteigt den Gesamtpreis (' + eur(totalCents) + '). Bitte Beträge reduzieren.';
                }} else {{
                  remEl.style.borderColor = 'rgba(15,118,110,.3)';
                  remEl.innerHTML = 'Dein verbleibender Inhaber-Anteil: <strong>' + eur(rem) + '</strong> (Mitglieder gesamt: ' + eur(sum) + ')';
                }}
              }}
              if (sel && box) {{
                sel.addEventListener('change', () => {{
                  box.style.display = sel.value === 'split_custom' ? 'grid' : 'none';
                  recalc();
                }});
                box.addEventListener('input', recalc);
                recalc();
              }}
              document.querySelectorAll('[data-copy-share]').forEach(btn => {{
                btn.addEventListener('click', async () => {{
                  const link = btn.dataset.copyShare;
                  try {{
                    await navigator.clipboard.writeText(link);
                    const old = btn.textContent;
                    btn.textContent = '✓ Kopiert';
                    setTimeout(() => {{ btn.textContent = old; }}, 1800);
                  }} catch (_) {{
                    prompt('Bestätigungs- & PayPal-Link:', link);
                  }}
                }});
              }});
            }})();
            </script>
            """

        pay_share_box = ""
        if not is_owner and my_member and grp_row["billing_mode"] == "split" and my_member["payment_status"] == "pending":
            my_tok = str(my_member["share_confirm_token"] or "").strip() if "share_confirm_token" in my_member.keys() else ""
            my_conf = bool(my_member["share_confirmed"]) if "share_confirmed" in my_member.keys() else False
            confirm_btn_html = (
                f"<form method='post' action='{prefix}/vip-group/share/{escape(my_tok, quote=True)}/confirm' style='margin:0'>"
                f"<button type='submit' style='background:#0f766e!important;color:#fff!important'>✅ Anteilige Zahlung bestätigen</button></form>"
                if (my_tok and not my_conf)
                else "<span style='color:#0369a1;font-weight:700;align-self:center'>✓ Anteil bestätigt</span>"
            )
            pay_share_box = f"""
            <section class="card" style="border:2px solid #d97706">
                <h3 style="margin-top:0">💳 Dein offener Gruppenanteil: {format_eur(my_member['share_cents'])}</h3>
                <p>Die Gruppe nutzt geteilte Zahlung für das {format_eur(total_cents)} VIP-Abo. Bestätige deinen Anteil und verknüpfe bzw. bezahle ihn bequem mit PayPal:</p>
                <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
                    {confirm_btn_html}
                    <form method="post" action="{prefix}/paypal/checkout" style="margin:0">
                        <input type="hidden" name="kind" value="vip_share">
                        <input type="hidden" name="reference_id" value="{grp_row['id']}">
                        <button type="submit" style="background:#003087!important;color:#fff!important;font-weight:700">💳 Mit PayPal verknüpfen &amp; zahlen ({format_eur(my_member['share_cents'])})</button>
                    </form>
                    <form method="post" action="{prefix}/vip-group/pay-share-bank" style="margin:0">
                        <button type="submit">Anteil per Vorkasse anfragen</button>
                    </form>
                </div>
            </section>
            """

        assumed_banner = ""
        if owner_assumed > 0:
            assumed_banner = (
                f"<div style='background:#fffbeb;border:1px solid #f59e0b;padding:12px 16px;border-radius:10px;margin:12px 0'>"
                f"<strong>ℹ️ Übernommener Anteil durch Austritt: {format_eur(owner_assumed)}</strong> – "
                f"wird automatisch dem Gruppen-Inhaber ({escape(grp_row['owner_username'])}) zugerechnet."
                + (
                    f" <form method='post' action='{prefix}/vip-group/reset-assumed' style='display:inline;margin-left:8px'><button type='submit'>Als ausgeglichen markieren</button></form>"
                    if is_owner else ""
                )
                + "</div>"
            )

        notice_banner = (
            f"<div style='background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:12px 16px;border-radius:10px;margin:12px 0'>{escape(notice_msg)}</div>"
            if notice_msg else ""
        )

        mode_label = (
            "Individuelle Anteile je Mitglied"
            if (grp_row["billing_mode"] == "split" and split_mode == "custom")
            else ("Gleichmäßig auf alle Mitglieder aufgeteilt" if grp_row["billing_mode"] == "split" else "Gruppen-Inhaber zahlt komplett")
        )

        events_html = "".join(
            f"<li><small style='color:#64748b'>{escape(str(ev['created_at'])[:16])}</small> – {escape(ev['message'])}</li>"
            for ev in events
        )

        body = f"""
        <section class="card">
            <h2>👨‍👩‍👧‍👦 {escape(grp_row['name'])}</h2>
            {notice_banner}
            <p>Inhaber: <strong>{escape(grp_row['owner_username'])}</strong> ·
            Plätze: <strong>{len(members)} / {VIP_GROUP_MAX_MEMBERS}</strong> ·
            Gesamtpreis: <strong>{format_eur(total_cents)} / Monat</strong> ·
            Modus: <strong>{mode_label}</strong></p>
            {assumed_banner}
            <div style="overflow-x:auto;margin-top:12px">
                <table style="width:100%;border-collapse:collapse">
                    <thead><tr><th style="text-align:left;padding:8px">Benutzer</th><th style="text-align:left;padding:8px">Rolle</th><th style="text-align:left;padding:8px">Monatlicher Anteil</th><th style="text-align:left;padding:8px">Status &amp; PayPal</th><th style="text-align:left;padding:8px">Aktion</th></tr></thead>
                    <tbody>{member_rows}</tbody>
                </table>
            </div>
        </section>
        {pay_share_box}
        {owner_controls}
        <section class="card">
            <h3>📜 Gruppen-Verlauf</h3>
            <ul style="padding-left:18px;line-height:1.6">{events_html or '<li>Noch keine Ereignisse.</li>'}</ul>
        </section>
        """
        return page("VIP-Gruppe", body, user["username"])

    @app.post("/vip-group/create")
    def create_vip_group(request: Request, name: str = Form("Meine VIP-Gruppe"), billing_mode: str = Form("owner_pays")):
        user = current(request)
        if not user:
            raise HTTPException(401)
        clean_name = (name or "").strip()[:80] or "Meine VIP-Gruppe"
        if billing_mode not in ("owner_pays", "split"):
            raise HTTPException(422)
        with database() as db:
            ensure_subscription_tables(db)
            eff = effective_membership(db, user["id"])
            if not (eff["own_vip"] or user["is_admin"]):
                raise HTTPException(403, "Für das Erstellen einer VIP-Gruppe ist ein eigenes VIP-Abo erforderlich.")
            if db.execute("SELECT 1 FROM vip_group_members WHERE user_id=?", (user["id"],)).fetchone():
                raise HTTPException(409, "Du bist bereits in einer VIP-Gruppe.")
            total = get_plan_prices(db)["vip"]
            gid = db.execute(
                "INSERT INTO vip_groups (owner_user_id, name, billing_mode, split_mode, total_price_cents) VALUES (?, ?, ?, 'equal', ?)",
                (user["id"], clean_name, billing_mode, total),
            ).lastrowid
            db.execute(
                "INSERT INTO vip_group_members (group_id, user_id, role, share_cents, payment_status, share_confirmed) VALUES (?, ?, 'owner', ?, 'paid', 1)",
                (gid, user["id"], total),
            )
            db.execute("INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)", (gid, f"VIP-Gruppe „{clean_name}“ erstellt."))
        return RedirectResponse(prefix + "/vip-group", status_code=303)

    @app.post("/vip-group/settings")
    def update_vip_group_settings(request: Request, name: str = Form(...), billing_mode: str = Form("owner_pays")):
        user = current(request)
        if not user:
            raise HTTPException(401)
        clean_name = name.strip()[:80]
        if not clean_name or billing_mode not in ("owner_pays", "split"):
            raise HTTPException(422)
        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT * FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403, "Nur der Gruppen-Inhaber kann Einstellungen ändern.")
            db.execute("UPDATE vip_groups SET name=?, billing_mode=? WHERE id=?", (clean_name, billing_mode, grp["id"]))
            recalculate_vip_group_shares(db, grp["id"])
            db.execute("INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)", (grp["id"], f"Gruppeneinstellungen aktualisiert („{clean_name}“)."))
        return RedirectResponse(prefix + "/vip-group?notice=" + quote("Gruppeneinstellungen gespeichert."), status_code=303)

    @app.post("/vip-group/shares/save")
    async def save_vip_group_shares(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        form = await request.form()
        dist_mode = str(form.get("distribution_mode") or "owner_pays").strip()
        if dist_mode not in ("owner_pays", "split_equal", "split_custom"):
            raise HTTPException(422, "Ungültige Zahlungsaufteilung.")
        send_emails = str(form.get("send_emails") or "").strip().lower() in ("1", "true", "yes", "on")

        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT * FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403, "Nur der Gruppen-Inhaber kann die Zahlungsverteilung ändern.")
            total_cents = int(grp["total_price_cents"] or get_plan_prices(db)["vip"] or 1999)
            non_owners = db.execute(
                "SELECT * FROM vip_group_members WHERE group_id=? AND role<>'owner'",
                (grp["id"],),
            ).fetchall()

            if dist_mode == "owner_pays":
                db.execute("UPDATE vip_groups SET billing_mode='owner_pays', split_mode='equal' WHERE id=?", (grp["id"],))
                db.execute("UPDATE vip_group_members SET custom_share_cents=-1 WHERE group_id=? AND role<>'owner'", (grp["id"],))
                recalculate_vip_group_shares(db, grp["id"])
                db.execute("INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)", (grp["id"], "Zahlungsmodell geändert: Gruppen-Inhaber zahlt komplett."))
                notice = "✅ Zahlungsmodell gespeichert: Inhaber zahlt komplett."
            else:
                if dist_mode == "split_custom":
                    parsed: Dict[int, int] = {}
                    sum_custom = 0
                    for m in non_owners:
                        uid = int(m["user_id"])
                        cents = _parse_eur_to_cents(str(form.get(f"share_eur_{uid}") or "0"))
                        parsed[uid] = cents
                        sum_custom += cents
                    if sum_custom > total_cents:
                        raise HTTPException(422, f"Die Summe der Mitglieder-Anteile ({format_eur(sum_custom)}) darf den Gesamtpreis ({format_eur(total_cents)}) nicht überschreiten.")
                    db.execute("UPDATE vip_groups SET billing_mode='split', split_mode='custom' WHERE id=?", (grp["id"],))
                    for m in non_owners:
                        uid = int(m["user_id"])
                        new_c = parsed.get(uid, 0)
                        old_c = int(m["share_cents"] or 0)
                        tok = str(m["share_confirm_token"] or "").strip() if "share_confirm_token" in m.keys() else ""
                        if new_c > 0 and not tok:
                            tok = secrets.token_urlsafe(24)
                        if new_c != old_c:
                            db.execute(
                                "UPDATE vip_group_members SET custom_share_cents=?, share_confirm_token=?, share_confirmed=0, payment_status=? WHERE group_id=? AND user_id=?",
                                (new_c, tok, "pending" if new_c > 0 else "covered_by_owner", grp["id"], uid),
                            )
                        else:
                            db.execute(
                                "UPDATE vip_group_members SET custom_share_cents=?, share_confirm_token=? WHERE group_id=? AND user_id=?",
                                (new_c, tok, grp["id"], uid),
                            )
                    ev_txt = f"Zahlungen individuell auf Gruppenmitglieder verteilt (Mitglieder gesamt: {format_eur(sum_custom)}, Inhaber: {format_eur(total_cents - sum_custom)})."
                else:
                    db.execute("UPDATE vip_groups SET billing_mode='split', split_mode='equal' WHERE id=?", (grp["id"],))
                    for m in non_owners:
                        tok = str(m["share_confirm_token"] or "").strip() if "share_confirm_token" in m.keys() else ""
                        if not tok:
                            tok = secrets.token_urlsafe(24)
                        db.execute(
                            "UPDATE vip_group_members SET custom_share_cents=-1, share_confirm_token=? WHERE group_id=? AND user_id=?",
                            (tok, grp["id"], m["user_id"]),
                        )
                    ev_txt = "Zahlungsmodell geändert: Gleichmäßig auf alle Gruppenmitglieder aufgeteilt."

                recalculate_vip_group_shares(db, grp["id"])
                db.execute("INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)", (grp["id"], ev_txt))
                notice = "✅ Zahlungsverteilung gespeichert."
                if send_emails and non_owners:
                    sent, no_email, errs = _send_vip_share_emails(request, db, int(grp["id"]))
                    parts = [f"✅ Zahlungsverteilung gespeichert · {sent} E-Mail(s) mit Bestätigungs- & PayPal-Link versendet."]
                    if no_email:
                        parts.append(f"Ohne E-Mail-Adresse: {', '.join(no_email)} (Link in Tabelle kopierbar).")
                    if errs:
                        parts.append(f"Mail-Hinweis: {errs[0][:120]}")
                    notice = " ".join(parts)

        return RedirectResponse(prefix + "/vip-group?notice=" + quote(notice), status_code=303)

    @app.post("/vip-group/members/{target_user_id}/resend-share-mail")
    def resend_vip_group_share_mail(target_user_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT * FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403, "Nur der Gruppen-Inhaber kann Zahlungs-E-Mails versenden.")
            sent, no_email, errs = _send_vip_share_emails(request, db, int(grp["id"]), only_user_id=target_user_id)
            if sent:
                notice = "📧 E-Mail mit Bestätigungs- & PayPal-Link wurde erneut gesendet."
            elif no_email:
                notice = f"⚠️ Für {no_email[0]} ist keine E-Mail-Adresse hinterlegt – nutze „Link kopieren“ in der Tabelle."
            elif errs:
                notice = f"⚠️ E-Mail konnte nicht gesendet werden ({errs[0][:140]}) – nutze „Link kopieren“."
            else:
                notice = "ℹ️ Dieses Mitglied hat aktuell keinen offenen Anteil."
        return RedirectResponse(prefix + "/vip-group?notice=" + quote(notice), status_code=303)

    @app.get("/vip-group/share/{token}")
    def vip_group_share_confirm_page(token: str, request: Request):
        clean_tok = (token or "").strip()
        user = current(request)
        confirmed_flag = (request.query_params.get("confirmed") or "").strip() == "1"
        with database() as db:
            ensure_subscription_tables(db)
            row = db.execute(
                """
                SELECT m.*, u.username AS member_username, g.name AS group_name,
                       g.total_price_cents, g.billing_mode, o.username AS owner_username
                FROM vip_group_members m
                JOIN users u ON u.id = m.user_id
                JOIN vip_groups g ON g.id = m.group_id
                JOIN users o ON o.id = g.owner_user_id
                WHERE m.share_confirm_token = ?
                """,
                (clean_tok,),
            ).fetchone()

        if not row or not clean_tok:
            return page(
                "VIP-Gruppenanteil",
                f"<section class='card'><h2>Link nicht mehr gültig</h2><p>Dieser Bestätigungslink für einen VIP-Gruppenanteil wurde nicht gefunden oder ist abgelaufen.</p><a class='button' href='{prefix}/vip-group'>Zur VIP-Gruppe</a></section>",
                user["username"] if user else None,
            )

        share_cents = int(row["share_cents"] or 0)
        total_cents = int(row["total_price_cents"] or 1999)
        is_confirmed = bool(row["share_confirmed"]) if "share_confirmed" in row.keys() else False
        is_paid = row["payment_status"] == "paid"
        is_pp = bool(row["paypal_linked"]) if "paypal_linked" in row.keys() else False

        notice_html = (
            "<div style='background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:12px 14px;border-radius:10px;margin:12px 0'>✅ Deine anteilige Zahlung wurde bestätigt! Du kannst jetzt direkt PayPal verknüpfen &amp; bezahlen.</div>"
            if confirmed_flag else ""
        )

        if not user:
            next_url = quote(f"{prefix}/vip-group/share/{clean_tok}")
            actions_html = (
                f"<p>Bitte melde dich mit deinem Konto <strong>{escape(row['member_username'])}</strong> an, um deinen Anteil zu bestätigen und mit PayPal zu verknüpfen:</p>"
                f"<a class='button' href='{prefix}/login?next={next_url}' style='background:#e11d48!important;color:#fff!important'>🔐 Jetzt anmelden</a>"
            )
        elif int(user["id"]) != int(row["user_id"]):
            actions_html = (
                f"<p style='color:#b45309'>⚠️ Du bist aktuell als <strong>{escape(user['username'])}</strong> angemeldet. "
                f"Dieser Bestätigungslink gehört zum Konto <strong>{escape(row['member_username'])}</strong>.</p>"
                f"<a class='button' href='{prefix}/vip-group'>Zur VIP-Gruppenübersicht</a>"
            )
        elif share_cents <= 0 or row["billing_mode"] != "split":
            actions_html = (
                f"<p style='color:#15803d'>✅ Für dich fällt aktuell kein eigener Anteil an – die Kosten werden über den Gruppen-Inhaber abgedeckt.</p>"
                f"<a class='button' href='{prefix}/vip-group'>Zur VIP-Gruppe</a>"
            )
        elif is_paid:
            pp_txt = " und mit PayPal verknüpft" if is_pp else ""
            actions_html = (
                f"<p style='color:#15803d;font-weight:700'>✅ Dein monatlicher Anteil ({format_eur(share_cents)}) ist bereits bestätigt{pp_txt} und bezahlt!</p>"
                f"<a class='button' href='{prefix}/vip-group'>Zur VIP-Gruppe</a>"
            )
        else:
            conf_block = (
                "<p style='color:#0369a1;font-weight:700'>✓ Du hast deinen monatlichen Anteil bereits bestätigt.</p>"
                if is_confirmed
                else (
                    f"<form method='post' action='{prefix}/vip-group/share/{escape(clean_tok, quote=True)}/confirm' style='margin:0'>"
                    f"<button type='submit' style='background:#0f766e!important;color:#fff!important;font-weight:700'>✅ Anteilige Zahlung ({format_eur(share_cents)}) bestätigen</button></form>"
                )
            )
            actions_html = (
                f"<div style='display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:14px'>"
                f"{conf_block}"
                f"<form method='post' action='{prefix}/memberships/pay-with-coins' style='margin:0' onsubmit=\"return confirm('VIP-Gruppenanteil ({format_eur(share_cents)}) direkt mit deinem SAL-Coins-Guthaben bezahlen?')\">"
                f"<input type='hidden' name='kind' value='vip_share'><input type='hidden' name='reference_id' value='{int(row['group_id'])}'>"
                f"<button type='submit' style='background:#15803d!important;color:#fff!important;font-weight:700'>🪙 Mit SAL Coins bezahlen ({format_eur(share_cents)})</button></form>"
                f"<form method='post' action='{prefix}/vip-group/share/{escape(clean_tok, quote=True)}/paypal' style='margin:0'>"
                f"<button type='submit' style='background:#003087!important;color:#fff!important;font-weight:700'>💳 Bestätigen &amp; mit PayPal bezahlen ({format_eur(share_cents)})</button></form>"
                f"<form method='post' action='{prefix}/vip-group/pay-share-bank' style='margin:0'>"
                f"<button type='submit'>🏦 Per Vorkasse anfragen</button></form>"
                f"</div>"
            )

        body = f"""
        <section class="card" style="max-width:680px;margin:20px auto">
            <h2 style="margin-top:0">👨‍👩‍👧‍👦 VIP-Gruppenanteil bestätigen</h2>
            {notice_html}
            <p>Du bist Mitglied in der VIP Familien- &amp; Freundesgruppe <strong>{escape(row['group_name'])}</strong> (Inhaber: <strong>{escape(row['owner_username'])}</strong>).</p>
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0">
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px;color:#0f172a"><small style="color:#64748b;display:block">Mitglied</small><strong>{escape(row['member_username'])}</strong></div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px;color:#0f172a"><small style="color:#64748b;display:block">VIP-Gesamtpreis</small><strong>{format_eur(total_cents)} / Monat</strong></div>
                <div style="background:#fff1f2;border:1px solid #fda4af;border-radius:10px;padding:12px;color:#9f1239"><small style="color:#be123c;display:block">Dein monatlicher Anteil</small><strong style="font-size:20px">{format_eur(share_cents)} / Monat</strong></div>
            </div>
            {actions_html}
        </section>
        """
        return page("VIP-Gruppenanteil bestätigen", body, user["username"] if user else None)

    @app.post("/vip-group/share/{token}/confirm")
    def confirm_vip_group_share(token: str, request: Request):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        clean_tok = (token or "").strip()
        with database() as db:
            ensure_subscription_tables(db)
            row = db.execute(
                "SELECT * FROM vip_group_members WHERE share_confirm_token=? AND user_id=?",
                (clean_tok, user["id"]),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Gruppenanteil nicht gefunden.")
            db.execute(
                "UPDATE vip_group_members SET share_confirmed=1, share_confirmed_at=CURRENT_TIMESTAMP WHERE group_id=? AND user_id=?",
                (row["group_id"], user["id"]),
            )
            db.execute(
                "INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)",
                (row["group_id"], f"{user['username']} hat den anteiligen Monatsbeitrag ({format_eur(row['share_cents'])}) über den E-Mail-Link bestätigt."),
            )
        return RedirectResponse(f"{prefix}/vip-group/share/{quote(clean_tok)}?confirmed=1", status_code=303)

    @app.post("/vip-group/share/{token}/paypal")
    def confirm_and_paypal_vip_share(token: str, request: Request):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        clean_tok = (token or "").strip()
        with database() as db:
            ensure_subscription_tables(db)
            row = db.execute(
                "SELECT * FROM vip_group_members WHERE share_confirm_token=? AND user_id=?",
                (clean_tok, user["id"]),
            ).fetchone()
            if not row or int(row["share_cents"] or 0) < 1:
                raise HTTPException(404, "Kein offener Gruppenanteil für diesen Link gefunden.")
            db.execute(
                "UPDATE vip_group_members SET share_confirmed=1, share_confirmed_at=COALESCE(share_confirmed_at, CURRENT_TIMESTAMP) WHERE group_id=? AND user_id=?",
                (row["group_id"], user["id"]),
            )
            gid = int(row["group_id"])
        return paypal_checkout(request, kind="vip_share", reference_id=str(gid), confirmed="0")

    @app.post("/vip-group/members/add")
    def add_vip_group_member(request: Request, username: str = Form(...)):
        user = current(request)
        if not user:
            raise HTTPException(401)
        uname = username.strip()
        if not uname:
            raise HTTPException(422, "Bitte einen Benutzernamen eingeben.")
        notice = ""
        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT * FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403, "Nur der Gruppen-Inhaber kann Mitglieder aufnehmen.")
            cnt = db.execute("SELECT count(*) FROM vip_group_members WHERE group_id=?", (grp["id"],)).fetchone()[0]
            if cnt >= VIP_GROUP_MAX_MEMBERS:
                raise HTTPException(409, f"Die VIP-Gruppe ist voll (maximal {VIP_GROUP_MAX_MEMBERS} Personen).")
            target = db.execute("SELECT id, username FROM users WHERE lower(username)=lower(?)", (uname,)).fetchone()
            if not target:
                raise HTTPException(404, "Benutzer nicht gefunden.")
            if db.execute("SELECT 1 FROM vip_group_members WHERE user_id=?", (target["id"],)).fetchone():
                raise HTTPException(409, "Dieser Benutzer gehört bereits zu einer VIP-Gruppe.")
            init_status = "pending" if grp["billing_mode"] == "split" else "covered_by_owner"
            new_tok = secrets.token_urlsafe(24)
            db.execute(
                "INSERT INTO vip_group_members (group_id, user_id, role, share_cents, payment_status, share_confirm_token) VALUES (?, ?, 'member', 0, ?, ?)",
                (grp["id"], target["id"], init_status, new_tok),
            )
            recalculate_vip_group_shares(db, grp["id"])
            db.execute(
                "INSERT INTO vip_group_events (group_id, message) VALUES (?, ?)",
                (grp["id"], f"{target['username']} wurde in die VIP-Gruppe aufgenommen."),
            )
            if grp["billing_mode"] == "split":
                sent, _, _ = _send_vip_share_emails(request, db, int(grp["id"]), only_user_id=int(target["id"]))
                if sent:
                    notice = f"✅ {target['username']} aufgenommen & E-Mail mit Bestätigungs- und PayPal-Link gesendet."
        dest = prefix + "/vip-group" + (f"?notice={quote(notice)}" if notice else "")
        return RedirectResponse(dest, status_code=303)

    @app.post("/vip-group/members/{target_user_id}/remove")
    def remove_vip_group_member_route(target_user_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT * FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403, "Nur der Gruppen-Inhaber kann Mitglieder entfernen.")
            remove_member_from_vip_group(db, grp["id"], target_user_id, "vom Inhaber entfernt")
        return RedirectResponse(prefix + "/vip-group", status_code=303)

    @app.post("/vip-group/leave")
    def leave_vip_group(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            ensure_subscription_tables(db)
            mem = db.execute("SELECT * FROM vip_group_members WHERE user_id=?", (user["id"],)).fetchone()
            if not mem:
                raise HTTPException(404, "Du bist in keiner VIP-Gruppe.")
            remove_member_from_vip_group(db, mem["group_id"], user["id"], "freiwillig ausgetreten")
        return RedirectResponse(prefix + "/vip-group", status_code=303)

    @app.post("/vip-group/reset-assumed")
    def reset_vip_group_assumed(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            ensure_subscription_tables(db)
            grp = db.execute("SELECT id FROM vip_groups WHERE owner_user_id=?", (user["id"],)).fetchone()
            if not grp:
                raise HTTPException(403)
            db.execute("UPDATE vip_groups SET owner_assumed_cents=0 WHERE id=?", (grp["id"],))
        return RedirectResponse(prefix + "/vip-group", status_code=303)

    @app.post("/vip-group/pay-share-bank")
    def pay_vip_share_bank(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        with database() as db:
            ensure_subscription_tables(db)
            bank = {r["key"]: r["value"] for r in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'bank_%'")}
            if any(not bank.get("bank_" + k, "").strip() for k in ("recipient", "iban", "bic", "name")):
                raise HTTPException(503, "Vorkasse (Überweisung) ist noch nicht eingerichtet.")
            mem = db.execute(
                "SELECT m.*, g.name AS group_name FROM vip_group_members m JOIN vip_groups g ON g.id=m.group_id WHERE m.user_id=?",
                (user["id"],),
            ).fetchone()
            if not mem or int(mem["share_cents"] or 0) < 1:
                raise HTTPException(404, "Kein offener Gruppenanteil vorhanden.")
            order_id = "VIPG-" + secrets.token_hex(6).upper()
            cents = int(mem["share_cents"])
            db.execute(
                "INSERT INTO bank_orders (id, user_id, plan, amount_cents, order_kind, reference_id) VALUES (?, ?, 'vip', ?, 'vip_share', ?)",
                (order_id, user["id"], cents, str(mem["group_id"])),
            )
        body = (
            f"<section class='card'><h2>Überweisung für VIP-Gruppenanteil ({escape(mem['group_name'])})</h2>"
            f"<p>Dein Anteil: <strong>{format_eur(cents)}</strong></p>"
            f"<p>Empfänger: {escape(bank['bank_recipient'])}<br>IBAN: {escape(bank['bank_iban'])}<br>"
            f"BIC: {escape(bank['bank_bic'])}<br>Bank: {escape(bank['bank_name'])}<br>"
            f"Verwendungszweck: <strong>{order_id}</strong></p>"
            f"<p>Nach Zahlungseingang wird dein Gruppenanteil im Admin-CP als bezahlt freigeschaltet.</p>"
            f"<a class='button' href='{prefix}/vip-group'>Zurück zur VIP-Gruppe</a></section>"
        )
        return page("Überweisung VIP-Anteil", body, user["username"])

    # --- 4. SAL Movies (exklusiv für VIP & Admins) ---
    @app.get("/movies")
    def sal_movies_catalog(request: Request, tab: str = "movies", genre: str = "", q: str = "", channel: str = ""):
        user = current(request)
        active_tab = "series" if tab == "series" else "movies"
        from modules.movie_series import ensure_series_tables, render_public_series_tab
        with database() as db:
            ensure_subscription_tables(db)
            ensure_series_tables(db)
            eff = effective_membership(db, user["id"]) if user else {"is_vip": False, "is_premium": False}
            has_vip_access = bool(eff["is_vip"] or (user and user["is_admin"]))
            priv_row = db.execute("SELECT value FROM video_settings WHERE key='sal_movies_show_private'").fetchone()
            show_private = bool(priv_row and str(priv_row["value"] or "") == "1")
            series_tab_html = render_public_series_tab(
                db, prefix, has_vip_access, q=q, genre=genre, channel=channel, show_private=show_private
            ) if active_tab == "series" else ""
            vis_sql = "" if show_private else "AND c.channel_visibility = 'public' AND v.visibility = 'public'"
            movies = db.execute(
                f"""
                SELECT v.*, c.title AS channel_title, c.name AS channel_name,
                       (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count
                FROM videos v
                JOIN channels c ON c.id = v.channel_id
                WHERE v.is_movie = 1 {vis_sql}
                  AND v.id NOT IN (SELECT video_id FROM sal_movie_episodes)
                ORDER BY v.created_at DESC
                """
            ).fetchall() if active_tab == "movies" else []

        genres = sorted({(m["movie_genre"] or "").strip() for m in movies if (m["movie_genre"] or "").strip()})
        ch_choices = sorted({(int(m["channel_id"]), m["channel_title"]) for m in movies if m["channel_title"]}, key=lambda x: x[1].lower())
        q_low = q.strip().casefold()
        g_clean = genre.strip()
        ch_clean = str(channel or "").strip()
        filtered = [
            m for m in movies
            if (not g_clean or (m["movie_genre"] or "").strip() == g_clean)
            and (not ch_clean or str(m["channel_id"]) == ch_clean)
            and (
                not q_low
                or q_low in m["title"].casefold()
                or q_low in (m["description"] or "").casefold()
                or q_low in (m["channel_title"] or "").casefold()
            )
        ]

        cards = []
        for m in filtered:
            thumb_v = quote(str(m["thumbnail"] or "")[-12:], safe="")
            thumb = (
                f'<img src="{prefix}/api/videos/{quote(m["id"])}/thumbnail?v={thumb_v}" alt="" style="width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:10px;display:block">'
                if m["thumbnail"]
                else '<div style="width:100%;aspect-ratio:16/9;border-radius:10px;background:#1e293b;display:grid;place-items:center;font-size:36px;color:#fff">🎬</div>'
            )
            meta = " · ".join(x for x in [m["movie_genre"], m["movie_year"], f"{m['view_count']} Aufrufe"] if x)
            priv_pill = '<span style="position:absolute;top:10px;left:10px;background:#92400ee6;color:#fff;padding:3px 8px;border-radius:999px;font-size:11px;font-weight:700">🔒 Privat</span>' if m["visibility"] != "public" else ""
            ch_link = f'<a href="{prefix}/@{quote(m["channel_name"])}" style="font-size:12.5px;color:#2563eb;text-decoration:none;font-weight:600">📺 {escape(m["channel_title"])}</a>' if m["channel_name"] else ""
            desc_short = escape((m["description"] or "").strip()[:110])
            if has_vip_access:
                action = f'<a class="button" href="{prefix}/watch/{quote(m["id"])}" style="width:100%;text-align:center">▶ Film abspielen</a>'
                lock = ""
            else:
                action = f'<a class="button" href="{prefix}/memberships" style="width:100%;text-align:center">💎 VIP freischalten</a>'
                lock = '<span style="position:absolute;top:10px;right:10px;background:#0f172ad9;color:#fff;padding:4px 9px;border-radius:999px;font-size:12px;font-weight:700">🔒 VIP</span>'
            cards.append(
                f'<article class="card" style="margin:0;padding:14px;position:relative;display:flex;flex-direction:column;gap:8px">'
                f'{priv_pill}{lock}{thumb}'
                f'<div style="flex:1"><h3 style="margin:4px 0 4px;font-size:17px">{escape(m["title"])}</h3>'
                f'<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:4px">{ch_link}<small style="color:#64748b">{escape(meta)}</small></div>'
                f'{"<p style=margin:0;font-size:13px;color:#475569;line-height:1.4>" + desc_short + ("…" if len((m[chr(100)+chr(101)+chr(115)+chr(99)+chr(114)+chr(105)+chr(112)+chr(116)+chr(105)+chr(111)+chr(110)] or "").strip()) > 110 else "") + "</p>" if desc_short else ""}</div>'
                f'{action}</article>'
            )

        vip_banner = (
            '<div style="background:linear-gradient(90deg,#1e293b,#881337);color:#fff;padding:18px 22px;border-radius:14px;margin-bottom:18px">'
            '<h2 style="margin:0 0 6px;color:#fff">🎬 SAL Movies – Exklusiv im VIP-Abo</h2>'
            '<p style="margin:0 0 12px;opacity:.92">Genieße alle Filme auf SAL Movies inklusive Familien- &amp; Freundesgruppe (bis zu 10 Personen) bereits ab 19,99 € / Monat.</p>'
            f'<a class="button" href="{prefix}/memberships" style="background:#fff!important;color:#0f172a!important">💎 Jetzt VIP werden (PayPal &amp; Vorkasse)</a></div>'
            if not has_vip_access
            else '<div style="background:#0f172a;color:#fff;padding:14px 18px;border-radius:12px;margin-bottom:18px">'
            '<strong>💎 VIP-Zugang aktiv:</strong> Du kannst alle Filme auf SAL Movies werbefrei (außer Premium-Werbung) ansehen.</div>'
        )
        genre_opts = '<option value="">Alle Genres</option>' + "".join(
            f'<option value="{escape(g, quote=True)}" {"selected" if g == g_clean else ""}>{escape(g)}</option>' for g in genres
        )
        ch_opts = '<option value="">Alle Kanäle</option>' + "".join(
            f'<option value="{cid}" {"selected" if str(cid) == ch_clean else ""}>📺 {escape(ctitle)}</option>' for cid, ctitle in ch_choices
        )

        movies_nav = (
            f'<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px;border-bottom:1px solid #33415544;padding-bottom:12px">'
            f'<a class="button" href="{prefix}/movies?tab=movies" style="{"background:#e11d48!important;color:#fff!important" if active_tab == "movies" else ""}">🎬 Filme</a>'
            f'<a class="button" href="{prefix}/movies?tab=series" style="{"background:#e11d48!important;color:#fff!important" if active_tab == "series" else ""}">📺 Serien</a>'
            f'</div>'
        )
        if active_tab == "series":
            body = f"{vip_banner}{movies_nav}{series_tab_html}"
            return page("SAL Movies · Serien", body, user["username"] if user else None)

        body = f"""
        {vip_banner}
        {movies_nav}
        <form method="get" action="{prefix}/movies" style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px">
            <input type="hidden" name="tab" value="movies">
            <input type="search" name="q" value="{escape(q, quote=True)}" placeholder="Film oder Kanal suchen …" style="max-width:300px">
            <select name="genre">{genre_opts}</select>
            <select name="channel">{ch_opts}</select>
            <button type="submit">Filtern</button>
        </form>
        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:18px">
            {"".join(cards) or '<section class="card" style="grid-column:1/-1"><p>Noch keine Filme in SAL Movies veröffentlicht. Admins können Filme direkt im Admin-CP unter „🎬 SAL Movies“ hochladen.</p></section>'}
        </div>
        """
        return page("SAL Movies", body, user["username"] if user else None)

    # --- 5. Kanal-Mitgliedschaften (Studio & öffentliche Buchung) ---
    @app.get("/studio/memberships")
    def studio_memberships(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        selected = active_channel(request, user)
        if not selected:
            return RedirectResponse(prefix + "/channels", status_code=303)
        require_channel_role(selected, {"owner", "admin"})

        with database() as db:
            ensure_subscription_tables(db)
            from modules.packages import channel_has_memberships_privilege
            ch = db.execute("SELECT * FROM channels WHERE id=?", (selected["id"],)).fetchone()
            enabled = channel_has_memberships_privilege(db, ch)
            tiers = db.execute(
                "SELECT * FROM channel_membership_tiers WHERE channel_id=? ORDER BY price_cents ASC, id ASC",
                (selected["id"],),
            ).fetchall()
            members = db.execute(
                """
                SELECT m.*, u.username, t.title AS tier_title
                FROM channel_memberships m
                JOIN users u ON u.id = m.user_id
                JOIN channel_membership_tiers t ON t.id = m.tier_id
                WHERE m.channel_id = ?
                ORDER BY m.id DESC
                """,
                (selected["id"],),
            ).fetchall()

        if not enabled:
            body = (
                '<section class="card"><h2>★ Kanal-Mitgliedschaften</h2>'
                '<p>Kanal-Mitgliedschaften sind für diesen Kanal noch <strong>nicht freigeschaltet</strong>.</p>'
                f'<p>Schalte die Funktion über ein <strong>Creator-Zusatzpaket</strong> (<a href="{prefix}/memberships">zu den Paketen</a>) frei oder lass deinen Kanal im Admin-CP freischalten.</p></section>'
            )
            return page("Kanal-Mitgliedschaften", studio_tabs("memberships") + body, user["username"])

        tier_rows = "".join(
            f"<tr><td><strong>{escape(t['title'])}</strong><br><small>{escape(t['description'])}</small></td>"
            f"<td><strong>{format_eur(t['price_cents'])} / Monat</strong></td>"
            f"<td><span class='membership-badge'>★ {escape(t['badge_label'])}</span></td>"
            f"<td><form method='post' action='{prefix}/studio/memberships/tiers/{t['id']}/delete' onsubmit=\"return confirm('Stufe entfernen?')\" style='margin:0'>"
            f"<button type='submit' style='background:#b91c1c;color:#fff'>Löschen</button></form></td></tr>"
            for t in tiers
        )
        member_rows = ""
        for m in members:
            approve_btn = (
                f'<form method="post" action="{prefix}/studio/memberships/orders/{m["id"]}/approve" style="margin:0">'
                f'<button type="submit">Freischalten</button></form>'
                if m["status"] == "pending"
                else ""
            )
            member_rows += (
                f"<tr><td><strong>{escape(m['username'])}</strong></td><td>{escape(m['tier_title'])}</td>"
                f"<td>{format_eur(m['amount_cents'])}</td><td>{escape(m['payment_method'].upper())}</td>"
                f"<td>{'✅ Aktiv' if m['status']=='active' else '⏳ Ausstehend'}</td>"
                f"<td>{approve_btn}</td></tr>"
            )

        body = f"""
        <section class="card">
            <h2>★ Kanal-Mitgliedschaften verwalten</h2>
            <p>Dein Kanal ist für eigene Mitgliedschaften freigeschaltet! Zuschauer können über den Button <strong>★ Mitglied werden</strong> auf deinem Kanal eine Stufe per PayPal oder Vorkasse buchen.</p>
            <p><a class="button" href="{prefix}/@{quote(selected['name'])}/membership">↗ Öffentliche Mitgliedschafts-Seite ansehen</a></p>

            <details open style="margin:14px 0;padding:14px;border:1px solid #cbd5e1;border-radius:12px">
                <summary style="cursor:pointer;font-weight:700">＋ Neue Mitgliedschafts-Stufe erstellen</summary>
                <form method="post" action="{prefix}/studio/memberships/tiers" style="margin-top:10px">
                    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px">
                        <label style="margin:0">Stufenname (plattformweit eindeutig)<input name="title" maxlength="80" required placeholder="z. B. Empathic Supporter"></label>
                        <label style="margin:0">Preis in Euro (z. B. 4,99)<input name="price_eur" required placeholder="4,99"></label>
                        <label style="margin:0">Badge-Text neben dem Namen (eindeutig)<input name="badge_label" maxlength="30" required placeholder="z. B. Empathic-Fan"></label>
                    </div>
                    <label>Vorteile / Beschreibung<textarea name="description" rows="3" maxlength="1000" placeholder="Exklusives Badge in Kommentaren, Unterstützung des Kanals …"></textarea></label>
                    <button type="submit">Stufe speichern</button>
                </form>
            </details>

            <h3>Aktive Stufen ({len(tiers)})</h3>
            <div class="studio-table-wrap">
                <table class="studio-table">
                    <thead><tr><th>Stufe &amp; Vorteile</th><th>Preis</th><th>Badge</th><th>Aktion</th></tr></thead>
                    <tbody>{tier_rows or '<tr><td colspan="4">Noch keine Stufen angelegt.</td></tr>'}</tbody>
                </table>
            </div>

            <h3 style="margin-top:22px">Kanal-Mitglieder &amp; Buchungen ({len(members)})</h3>
            <div class="studio-table-wrap">
                <table class="studio-table">
                    <thead><tr><th>Benutzer</th><th>Stufe</th><th>Betrag</th><th>Zahlung</th><th>Status</th><th>Aktion</th></tr></thead>
                    <tbody>{member_rows or '<tr><td colspan="6">Noch keine Kanal-Mitglieder vorhanden.</td></tr>'}</tbody>
                </table>
            </div>
        </section>
        """
        from modules.channel_club import channel_club_settings
        with database() as db:
            club_controls = channel_club_settings(db, int(selected["id"]), tiers, prefix)
        return page("Kanal-Mitgliedschaften", studio_tabs("memberships") + body + club_controls, user["username"])

    @app.post("/studio/memberships/tiers")
    def create_channel_tier(
        request: Request,
        title: str = Form(...),
        price_eur: str = Form(...),
        badge_label: str = Form("Mitglied"),
        description: str = Form(""),
    ):
        user = current(request)
        if not user:
            raise HTTPException(401)
        selected = active_channel(request, user)
        if not selected:
            raise HTTPException(403)
        require_channel_role(selected, {"owner", "admin"})
        clean_title = title.strip()[:80]
        clean_badge = badge_label.strip()[:30] or "Mitglied"
        clean_desc = description.strip()[:1000]
        raw_price = price_eur.strip().replace("€", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw_price) * 100))
        except ValueError:
            raise HTTPException(422, "Bitte einen gültigen Preis (z. B. 4,99) eingeben.")
        if not clean_title or not 99 <= cents <= 100000:
            raise HTTPException(422, "Titel fehlt oder Preis liegt außerhalb von 0,99 € bis 1.000,00 €.")
        with database() as db:
            ensure_subscription_tables(db)
            from modules.packages import channel_has_memberships_privilege
            ch = db.execute("SELECT user_id, memberships_enabled FROM channels WHERE id=?", (selected["id"],)).fetchone()
            if not ch or not channel_has_memberships_privilege(db, ch):
                raise HTTPException(403, "Kanal-Mitgliedschaften sind für diesen Kanal nicht freigeschaltet.")
            conflict = db.execute(
                """
                SELECT c.title AS other_channel
                FROM channel_membership_tiers t
                JOIN channels c ON c.id = t.channel_id
                WHERE t.active = 1
                  AND t.channel_id <> ?
                  AND (lower(trim(t.title)) = lower(?) OR lower(trim(t.badge_label)) = lower(?))
                LIMIT 1
                """,
                (selected["id"], clean_title, clean_badge),
            ).fetchone()
            if conflict:
                raise HTTPException(
                    409,
                    "Dieser Mitgliedschaftsname oder dieses Badge wird bereits von einem anderen Kanal verwendet. Bitte wähle einen eigenen Namen.",
                )
            db.execute(
                "INSERT INTO channel_membership_tiers (channel_id, title, price_cents, description, badge_label) VALUES (?, ?, ?, ?, ?)",
                (selected["id"], clean_title, cents, clean_desc, clean_badge),
            )
        return RedirectResponse(prefix + "/studio/memberships", status_code=303)

    @app.post("/studio/memberships/tiers/{tier_id}/delete")
    def delete_channel_tier(tier_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        selected = active_channel(request, user)
        if not selected:
            raise HTTPException(403)
        require_channel_role(selected, {"owner", "admin"})
        with database() as db:
            ensure_subscription_tables(db)
            db.execute("UPDATE channel_membership_tiers SET active=0 WHERE id=? AND channel_id=?", (tier_id, selected["id"]))
            db.execute("DELETE FROM channel_membership_tiers WHERE id=? AND channel_id=? AND NOT EXISTS (SELECT 1 FROM channel_memberships WHERE tier_id=?)", (tier_id, selected["id"], tier_id))
        return RedirectResponse(prefix + "/studio/memberships", status_code=303)

    @app.post("/studio/memberships/orders/{membership_id}/approve")
    def approve_channel_membership_studio(membership_id: int, request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        selected = active_channel(request, user)
        if not selected:
            raise HTTPException(403)
        require_channel_role(selected, {"owner", "admin"})
        with database() as db:
            ensure_subscription_tables(db)
            cur = db.execute(
                "UPDATE channel_memberships SET status='active', activated_at=CURRENT_TIMESTAMP WHERE id=? AND channel_id=? AND status='pending'",
                (membership_id, selected["id"]),
            )
            if not cur.rowcount:
                raise HTTPException(404)
            from modules.monetization import credit_channel_membership_coins
            credit_channel_membership_coins(db, membership_id)
            row_cm = db.execute(
                """
                SELECT m.channel_id, m.user_id, c.title AS channel_title, t.title AS tier_name, u.username AS actor
                FROM channel_memberships m
                JOIN channels c ON c.id = m.channel_id
                JOIN channel_membership_tiers t ON t.id = m.tier_id
                JOIN users u ON u.id = m.user_id
                WHERE m.id=?
                """,
                (membership_id,),
            ).fetchone()
            from modules.mail_service import resolve_public_base_url
            cm_mail_info = (dict(row_cm), resolve_public_base_url(request, db, prefix)) if row_cm else None
        if cm_mail_info:
            info, b_url = cm_mail_info
            from modules.mail_service import dispatch_mail_event_async
            dispatch_mail_event_async(
                database,
                "new_channel_member",
                channel_id=int(info["channel_id"]),
                exclude_user_id=int(info["user_id"]),
                context={
                    "channel_title": info["channel_title"],
                    "actor": info["actor"],
                    "tier_name": info["tier_name"],
                    "rel_url": "/studio/memberships",
                },
                base_url=b_url,
            )
        return RedirectResponse(prefix + "/studio/memberships", status_code=303)

    @app.get("/@{name}/membership")
    def channel_membership_public(name: str, request: Request):
        user = current(request)
        with database() as db:
            ensure_subscription_tables(db)
            from modules.packages import channel_has_memberships_privilege
            ch = db.execute("SELECT * FROM channels WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()
            if not ch or not channel_has_memberships_privilege(db, ch):
                raise HTTPException(404, "Für diesen Kanal sind keine Mitgliedschaften verfügbar.")
            from modules.channel_visibility import require_channel_visibility
            require_channel_visibility(db, ch["id"], user)
            tiers = db.execute(
                "SELECT * FROM channel_membership_tiers WHERE channel_id=? AND active=1 ORDER BY price_cents ASC, id ASC",
                (ch["id"],),
            ).fetchall()
            active_badge = active_channel_membership_badge(db, ch["id"], user["id"] if user else None)
            from modules.channel_club import PERMISSIONS, tier_permissions
            benefits = {t["id"]: tier_permissions(db, t["id"]) for t in tiers}

        cards = []
        for t in tiers:
            benefit_list = "".join(f"<li>{escape(label)}</li>" for key, label in PERMISSIONS.items()
                                   if key in benefits[t["id"]])
            if user:
                actions = (
                    f'<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">'
                    f'<form method="post" action="{prefix}/memberships/pay-with-coins" style="margin:0" onsubmit="return confirm(\'Kanal-Mitgliedschaft ({escape(t["title"], quote=True)}) für {format_eur(t["price_cents"])} mit deinen SAL Coins bezahlen?\')">'
                    f'<input type="hidden" name="kind" value="channel_tier">'
                    f'<input type="hidden" name="reference_id" value="{t["id"]}">'
                    f'<button type="submit" style="background:#15803d!important;color:#fff!important">🪙 Mit SAL Coins beitreten</button></form>'
                    f'<form method="post" action="{prefix}/paypal/checkout" style="margin:0">'
                    f'<input type="hidden" name="kind" value="channel_tier">'
                    f'<input type="hidden" name="reference_id" value="{t["id"]}">'
                    f'<button type="submit">Mit PayPal beitreten</button></form>'
                    f'<form method="post" action="{prefix}/channels/{ch["id"]}/membership/bank" style="margin:0">'
                    f'<input type="hidden" name="tier_id" value="{t["id"]}">'
                    f'<button type="submit">Per Vorkasse</button></form></div>'
                )
            else:
                actions = f'<p><a class="button" href="{prefix}/login">Zum Beitreten anmelden</a></p>'
            cards.append(
                f'<section class="card" style="margin:0">'
                f'<h3 style="margin-top:0">{escape(t["title"])}</h3>'
                f'<strong style="font-size:22px">{format_eur(t["price_cents"])} / Monat</strong>'
                f'<p><span class="membership-badge">★ {escape(t["badge_label"])}</span></p>'
                f'<p style="white-space:pre-wrap">{escape(t["description"] or "Unterstütze diesen Kanal direkt und erhalte das exklusive Kanal-Badge.")}</p>'
                + (f"<ul>{benefit_list}</ul>" if benefit_list else "") +
                f'{actions}</section>'
            )

        status_line = f"<p><strong>✅ Du bist bereits Mitglied: ★ {escape(active_badge)}</strong></p>" if active_badge else ""
        body = f"""
        <section class="card">
            <p><a href="{prefix}/@{quote(ch['name'])}">← Zurück zu {escape(ch['title'])}</a></p>
            <h2>★ Mitglied bei {escape(ch['title'])} werden</h2>
            {status_line}
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px;margin-top:16px">
                {"".join(cards) or "<p>Dieser Kanal hat noch keine Mitgliedschafts-Stufen eingerichtet.</p>"}
            </div>
        </section>
        """
        return page(f"Mitglied werden · {ch['title']}", body, user["username"] if user else None)

    @app.post("/channels/{channel_id}/membership/bank")
    def channel_membership_bank_order(channel_id: int, request: Request, tier_id: int = Form(...)):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        with database() as db:
            ensure_subscription_tables(db)
            bank = {r["key"]: r["value"] for r in db.execute("SELECT key,value FROM video_settings WHERE key LIKE 'bank_%'")}
            if any(not bank.get("bank_" + k, "").strip() for k in ("recipient", "iban", "bic", "name")):
                raise HTTPException(503, "Vorkasse (Überweisung) ist noch nicht eingerichtet.")
            tier = db.execute(
                "SELECT t.*, c.title AS channel_title, c.name AS channel_name, c.user_id AS owner_user_id, c.memberships_enabled "
                "FROM channel_membership_tiers t JOIN channels c ON c.id=t.channel_id "
                "WHERE t.id=? AND t.channel_id=? AND t.active=1",
                (tier_id, channel_id),
            ).fetchone()
            from modules.packages import channel_has_memberships_privilege
            ch_row = {"user_id": tier["owner_user_id"], "memberships_enabled": tier["memberships_enabled"]} if tier else None
            if not tier or not channel_has_memberships_privilege(db, ch_row):
                raise HTTPException(404, "Mitgliedschafts-Stufe nicht verfügbar.")
            mid = db.execute(
                "INSERT INTO channel_memberships (channel_id, tier_id, user_id, status, payment_method, amount_cents) "
                "VALUES (?, ?, ?, 'pending', 'bank', ?)",
                (channel_id, tier_id, user["id"], tier["price_cents"]),
            ).lastrowid
            order_id = "CHM-" + secrets.token_hex(6).upper()
            db.execute(
                "INSERT INTO bank_orders (id, user_id, plan, amount_cents, order_kind, reference_id) VALUES (?, ?, 'premium', ?, 'channel_tier', ?)",
                (order_id, user["id"], tier["price_cents"], str(mid)),
            )
        body = (
            f"<section class='card'><h2>Überweisung für Kanal-Mitgliedschaft</h2>"
            f"<p>Kanal: <strong>{escape(tier['channel_title'])}</strong> · Stufe: <strong>{escape(tier['title'])}</strong><br>"
            f"Betrag: <strong>{format_eur(tier['price_cents'])}</strong></p>"
            f"<p>Empfänger: {escape(bank['bank_recipient'])}<br>IBAN: {escape(bank['bank_iban'])}<br>"
            f"BIC: {escape(bank['bank_bic'])}<br>Bank: {escape(bank['bank_name'])}<br>"
            f"Verwendungszweck: <strong>{order_id}</strong></p>"
            f"<p>Nach Zahlungseingang wird deine Mitgliedschaft freigeschaltet.</p>"
            f"<a class='button' href='{prefix}/@{quote(tier['channel_name'])}'>Zurück zum Kanal</a></section>"
        )
        return page("Überweisung Kanal-Mitgliedschaft", body, user["username"])
