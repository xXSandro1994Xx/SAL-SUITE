"""Dynamisches Mitgliedschafts-, Creator-Zusatzpaket-, Pro-Video-Werbe- & Livestream-Kontingent-System."""
import datetime as dt
import logging
import re
import secrets
import time
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

logger = logging.getLogger(__name__)

RESOLUTION_ORDER = {"720p": 1, "1080p": 2, "1440p": 3, "4K": 4}
DEFAULT_TZ = "Europe/Berlin"
WEEKLY_MEMBERSHIP_COINS = {"free": 50, "premium": 200, "vip": 500, "community_partner": 750}
WEEKLY_CREATOR_COINS = {"creator": 150, "creator_plus": 350, "creator_pro": 600}
BOOST_FIELDS = ("recommend_channel", "recommend_video", "recommend_live")

DEFAULT_MEMBERSHIP_PLANS: List[Dict[str, Any]] = [
    {
        "slug": "free",
        "name": "Kostenlos",
        "subtitle": "Für alle Mitglieder",
        "badge_color": "#e5e7eb",
        "price_cents": 0,
        "invite_only": 0,
        "active": 1,
        "storage_gb": 5,
        "video_limit": 150,
        "channel_limit": 1,
        "max_resolution": "1080p",
        "max_video_minutes": 60,
        "max_upload_mb": 2048,
        "show_regular_ads": 1,
        "show_premium_ads": 1,
        "movies_access": 0,
        "offline_downloads": 0,
        "youtube_import": 0,
        "auto_compression": 1,
        "allow_creator_addons": 1,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
        "sort_order": 10,
    },
    {
        "slug": "premium",
        "name": "Premium",
        "subtitle": "Für Zuschauer und kleine Creator",
        "badge_color": "#60a5fa",
        "price_cents": 999,
        "invite_only": 0,
        "active": 1,
        "storage_gb": 15,
        "video_limit": 500,
        "channel_limit": 3,
        "max_resolution": "1440p",
        "max_video_minutes": 60,
        "max_upload_mb": 2048,
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 0,
        "offline_downloads": 1,
        "youtube_import": 1,
        "auto_compression": 1,
        "allow_creator_addons": 1,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
        "sort_order": 20,
    },
    {
        "slug": "vip",
        "name": "VIP",
        "subtitle": "Das umfassende Mitgliedschaftspaket",
        "badge_color": "#c084fc",
        "price_cents": 1999,
        "invite_only": 0,
        "active": 1,
        "storage_gb": 50,
        "video_limit": 2000,
        "channel_limit": 5,
        "max_resolution": "4K",
        "max_video_minutes": 180,
        "max_upload_mb": 4096,
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 1,
        "offline_downloads": 1,
        "youtube_import": 1,
        "auto_compression": 1,
        "allow_creator_addons": 1,
        "allow_paid_ads": 0,
        "allow_channel_memberships": 0,
        "livestream_enabled": 0,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
        "sort_order": 30,
    },
    {
        "slug": "community_partner",
        "name": "Community Partner",
        "subtitle": "Für ausgewählte Künstler und Projekte",
        "badge_color": "#2dd4bf",
        "price_cents": 0,
        "invite_only": 1,
        "active": 1,
        "storage_gb": 100,
        "video_limit": 10000,
        "channel_limit": 10,
        "max_resolution": "4K",
        "max_video_minutes": 240,
        "max_upload_mb": 4096,
        "show_regular_ads": 0,
        "show_premium_ads": 1,
        "movies_access": 1,
        "offline_downloads": 1,
        "youtube_import": 1,
        "auto_compression": 1,
        "allow_creator_addons": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 0,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
        "sort_order": 40,
    },
]

DEFAULT_CREATOR_ADDONS: List[Dict[str, Any]] = [
    {
        "slug": "creator",
        "name": "Creator",
        "description": "Für Musiker & Einsteiger-Creator mit Speicher, eigener Werbeauswahl und 1h Livestream/Woche.",
        "price_cents": 299,
        "active": 1,
        "extra_storage_gb": 10,
        "extra_videos": 350,
        "extra_channels": 2,
        "max_resolution": "1080p",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 0,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 60,
        "livestream_window_start": "10:00",
        "livestream_window_end": "22:00",
        "sort_order": 10,
    },
    {
        "slug": "creator_plus",
        "name": "Creator Plus",
        "description": "Mehr Speicher, Kanal-Mitgliedschaften verkaufen, bezahlte Werbung und 3h Livestream/Woche.",
        "price_cents": 599,
        "active": 1,
        "extra_storage_gb": 25,
        "extra_videos": 850,
        "extra_channels": 4,
        "max_resolution": "1440p",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 180,
        "livestream_window_start": "08:00",
        "livestream_window_end": "23:59",
        "sort_order": 20,
    },
    {
        "slug": "creator_pro",
        "name": "Creator Pro",
        "description": "Maximales Creator-Paket mit 4K, Kanal-Mitgliedschaften, bezahlter Werbung und 10h Livestream/Woche rund um die Uhr.",
        "price_cents": 999,
        "active": 1,
        "extra_storage_gb": 50,
        "extra_videos": 1850,
        "extra_channels": 9,
        "max_resolution": "4K",
        "advanced_stats": 1,
        "allow_paid_ads": 1,
        "allow_channel_memberships": 1,
        "livestream_enabled": 1,
        "livestream_weekly_minutes": 600,
        "livestream_window_start": "00:00",
        "livestream_window_end": "24:00",
        "sort_order": 30,
    },
]


# These are regular add-ons: one active slot per account, alongside the membership.
for slug, name, description, price, minutes, boost_fields, weekly_coins in (
    ("live_extra", "Live Extra", "120 Minuten Livestream pro Woche, rund um die Uhr.", 399, 120, (), 150),
    ("boost_channel", "Kanal-Boost", "Dein Kanal kann auf der Startseite hervorgehoben werden.", 299, 0, ("recommend_channel",), 150),
    ("boost_video", "Video-Boost", "Dein neuestes öffentliches Video kann auf der Startseite hervorgehoben werden.", 399, 0, ("recommend_video",), 150),
    ("boost_live", "Livestream-Boost", "90 Minuten Livestream pro Woche und bevorzugte Platzierung im Live-Bereich.", 499, 90, ("recommend_live",), 250),
    ("creator_visibility", "Creator Sichtbarkeit", "240 Minuten Livestream pro Woche plus Kanal-, Video- und Livestream-Boost.", 899, 240, BOOST_FIELDS, 400),
    ("karaoke", "SAL Karaoke", "Karaoke-Abende mit QR-Code, Warteliste, Duetten und optionaler DJ-Ansicht für eigene Kanäle.", 499, 0, (), 0),
):
    DEFAULT_CREATOR_ADDONS.append({
        "slug": slug, "name": name, "description": description, "price_cents": price,
        "active": 1, "extra_storage_gb": 0, "extra_videos": 0, "extra_channels": 0,
        "max_resolution": "1080p", "advanced_stats": 0, "allow_paid_ads": 0,
        "allow_channel_memberships": 0, "livestream_enabled": int(minutes > 0),
        "livestream_weekly_minutes": minutes, "livestream_window_start": "00:00",
        "livestream_window_end": "24:00", "sort_order": len(DEFAULT_CREATOR_ADDONS) * 10 + 10,
        **{field: int(field in boost_fields) for field in BOOST_FIELDS},
    })
    WEEKLY_CREATOR_COINS[slug] = weekly_coins


def format_eur(cents: int) -> str:
    val = max(0, int(cents or 0))
    return f"{val // 100},{val % 100:02d} €"


def format_int_de(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def normalize_time_hhmm(raw: str, default: str = "00:00") -> str:
    val = (raw or "").strip()
    if val == "24:00":
        return "24:00"
    m = re.fullmatch(r"([01]?[0-9]|2[0-3]):([0-5][0-9])", val)
    if not m:
        return default
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def _hhmm_to_minutes(hhmm: str) -> int:
    clean = normalize_time_hhmm(hhmm, "00:00")
    if clean == "24:00":
        return 1440
    h, m = clean.split(":")
    return int(h) * 60 + int(m)


def _current_local_dt(now_dt: Optional[dt.datetime] = None) -> dt.datetime:
    if now_dt is not None:
        return (now_dt.astimezone(ZoneInfo(DEFAULT_TZ)) if now_dt.tzinfo
                else now_dt.replace(tzinfo=ZoneInfo(DEFAULT_TZ)))
    try:
        tz = ZoneInfo(DEFAULT_TZ)
        return dt.datetime.now(tz)
    except Exception:
        return dt.datetime.now()


def current_week_key(now_dt: Optional[dt.datetime] = None) -> str:
    local = _current_local_dt(now_dt)
    iso = local.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def credit_weekly_coins(db, user_id: int, now_dt: Optional[dt.datetime] = None) -> None:
    from modules.live_gifts import ensure_live_gifts_tables

    ensure_live_gifts_tables(db)
    week = current_week_key(now_dt)
    key = f"weekly-membership:{week}:{user_id}"
    if db.execute("SELECT 1 FROM sal_coin_wallet_ledger WHERE reference_key=?", (key,)).fetchone():
        return
    ent = effective_user_entitlements(db, user_id)
    db.execute(
        """INSERT INTO sal_coin_wallet_ledger (user_id, kind, reference_key, coins_cents, note)
           VALUES (?, 'weekly_membership', ?, ?, ?) ON CONFLICT(reference_key) DO NOTHING""",
        (user_id, key, ent["weekly_coins_cents"], f'{ent["membership_name"]} / {week}' + (
            f' + {ent["addon_name"]}' if ent["addon_name"] else ""
        )),
    )


def active_free_live_window(db, now_dt: Optional[dt.datetime] = None):
    now = int(_current_local_dt(now_dt).timestamp())
    return db.execute(
        "SELECT * FROM free_live_windows WHERE starts_at<=? AND ends_at>? ORDER BY ends_at DESC LIMIT 1",
        (now, now),
    ).fetchone()


def free_live_window_label(window) -> str:
    zone = ZoneInfo(DEFAULT_TZ)
    start = dt.datetime.fromtimestamp(window["starts_at"], zone)
    end = dt.datetime.fromtimestamp(window["ends_at"], zone)
    end_fmt = "%H:%M" if start.date() == end.date() else "%d.%m.%Y, %H:%M"
    return f"{start:%d.%m.%Y, %H:%M} – {end.strftime(end_fmt)} Uhr (Berlin)"


def render_free_live_banner(db) -> str:
    now = int(time.time())
    active = active_free_live_window(db)
    window = active or db.execute(
        "SELECT * FROM free_live_windows WHERE starts_at>? ORDER BY starts_at LIMIT 1", (now,),
    ).fetchone()
    if not window:
        return ""
    label = "Jetzt live gehen · Gratis-Mitglieder" if active else "Nächste Live-Zeit für Gratis-Mitglieder"
    return (f'<div class="free-live-banner" role="note" style="background:#831843;color:#fff;text-align:center;'
            f'padding:6px 12px;font-size:13px"><strong>{label}:</strong> {free_live_window_label(window)}</div>')


def is_within_time_window(start_hhmm: str, end_hhmm: str, now_dt: Optional[dt.datetime] = None) -> bool:
    s_min = _hhmm_to_minutes(start_hhmm)
    e_min = _hhmm_to_minutes(end_hhmm)
    if s_min == 0 and e_min >= 1439:
        return True
    if s_min == e_min:
        return True
    local = _current_local_dt(now_dt)
    now_min = local.hour * 60 + local.minute
    if s_min < e_min:
        return s_min <= now_min < e_min or (e_min == 1439 and now_min == 1439)
    # Über-Mitternacht-Zeitfenster (z. B. 20:00 bis 02:00)
    return now_min >= s_min or now_min < e_min


def format_window_label(start_hhmm: str, end_hhmm: str) -> str:
    s = normalize_time_hhmm(start_hhmm, "00:00")
    e = normalize_time_hhmm(end_hhmm, "24:00")
    if s == "00:00" and e in {"24:00", "23:59"}:
        return "Rund um die Uhr (00:00–24:00)"
    return f"{s}–{e} Uhr"


def format_quota_label(enabled: bool, weekly_minutes: int, start_hhmm: str, end_hhmm: str) -> str:
    if not enabled:
        return "Nicht enthalten"
    if weekly_minutes <= 0:
        quota_part = "Unbegrenzt"
    elif weekly_minutes % 60 == 0:
        hrs = weekly_minutes // 60
        quota_part = f"{hrs} Std. / Woche"
    else:
        quota_part = f"{weekly_minutes} Min. / Woche"
    return f"{quota_part} ({format_window_label(start_hhmm, end_hhmm)})"


_PG_PACKAGE_TABLES_READY = False
_PG_PACKAGE_TABLES_LOCK = __import__("threading").Lock()


def ensure_package_tables(db) -> None:
    global _PG_PACKAGE_TABLES_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_PACKAGE_TABLES_READY:
        return
    if is_pg:
        _PG_PACKAGE_TABLES_LOCK.acquire()
        if _PG_PACKAGE_TABLES_READY:
            _PG_PACKAGE_TABLES_LOCK.release()
            return
    try:
        _ensure_package_tables_inner(db)
        if is_pg:
            _PG_PACKAGE_TABLES_READY = True
    finally:
        if is_pg:
            _PG_PACKAGE_TABLES_LOCK.release()


def _ensure_package_tables_inner(db) -> None:
    user_cols = {r["name"] for r in db.execute("PRAGMA table_info(users)")}
    if user_cols:
        if "is_community_partner" not in user_cols:
            db.execute("ALTER TABLE users ADD COLUMN is_community_partner INTEGER NOT NULL DEFAULT 0")
        if "creator_addon_slug" not in user_cols:
            db.execute("ALTER TABLE users ADD COLUMN creator_addon_slug TEXT NOT NULL DEFAULT ''")

    if user_cols and "karaoke_addon" not in user_cols:
        db.execute("ALTER TABLE users ADD COLUMN karaoke_addon INTEGER NOT NULL DEFAULT 0")

    vid_cols = {r["name"] for r in db.execute("PRAGMA table_info(videos)")}
    if vid_cols and "paid_ads_enabled" not in vid_cols:
        db.execute("ALTER TABLE videos ADD COLUMN paid_ads_enabled INTEGER NOT NULL DEFAULT 1")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS membership_plans (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            subtitle TEXT NOT NULL DEFAULT '',
            badge_color TEXT NOT NULL DEFAULT '#e5e7eb',
            price_cents INTEGER NOT NULL DEFAULT 0,
            invite_only INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            storage_gb INTEGER NOT NULL DEFAULT 5,
            video_limit INTEGER NOT NULL DEFAULT 150,
            channel_limit INTEGER NOT NULL DEFAULT 1,
            max_resolution TEXT NOT NULL DEFAULT '1080p',
            max_video_minutes INTEGER NOT NULL DEFAULT 60,
            max_upload_mb INTEGER NOT NULL DEFAULT 2048,
            show_regular_ads INTEGER NOT NULL DEFAULT 1,
            show_premium_ads INTEGER NOT NULL DEFAULT 1,
            movies_access INTEGER NOT NULL DEFAULT 0,
            offline_downloads INTEGER NOT NULL DEFAULT 0,
            youtube_import INTEGER NOT NULL DEFAULT 0,
            auto_compression INTEGER NOT NULL DEFAULT 1,
            allow_creator_addons INTEGER NOT NULL DEFAULT 1,
            allow_paid_ads INTEGER NOT NULL DEFAULT 0,
            allow_channel_memberships INTEGER NOT NULL DEFAULT 0,
            livestream_enabled INTEGER NOT NULL DEFAULT 0,
            livestream_weekly_minutes INTEGER NOT NULL DEFAULT 0,
            livestream_window_start TEXT NOT NULL DEFAULT '00:00',
            livestream_window_end TEXT NOT NULL DEFAULT '24:00',
            sort_order INTEGER NOT NULL DEFAULT 10
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS creator_addon_plans (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            price_cents INTEGER NOT NULL DEFAULT 299,
            active INTEGER NOT NULL DEFAULT 1,
            extra_storage_gb INTEGER NOT NULL DEFAULT 10,
            extra_videos INTEGER NOT NULL DEFAULT 350,
            extra_channels INTEGER NOT NULL DEFAULT 2,
            max_resolution TEXT NOT NULL DEFAULT '1080p',
            advanced_stats INTEGER NOT NULL DEFAULT 1,
            allow_paid_ads INTEGER NOT NULL DEFAULT 1,
            allow_channel_memberships INTEGER NOT NULL DEFAULT 0,
            livestream_enabled INTEGER NOT NULL DEFAULT 1,
            livestream_weekly_minutes INTEGER NOT NULL DEFAULT 60,
            livestream_window_start TEXT NOT NULL DEFAULT '10:00',
            livestream_window_end TEXT NOT NULL DEFAULT '22:00',
            sort_order INTEGER NOT NULL DEFAULT 10
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_package_orders (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            membership_slug TEXT NOT NULL DEFAULT '',
            addon_slug TEXT NOT NULL DEFAULT '',
            amount_cents INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'cancelled')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            approved_at TEXT,
            approved_by INTEGER
        )
        """
    )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS livestream_usage_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            week_key TEXT NOT NULL,
            started_at INTEGER NOT NULL,
            last_ping_at INTEGER NOT NULL,
            ended_at INTEGER NOT NULL DEFAULT 0,
            duration_seconds INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_livestream_usage_user_week ON livestream_usage_sessions(user_id, week_key)"
    )

    # Bestehende membership_plans-Tabellen sauber erweitern
    mp_cols = {r["name"] for r in db.execute("PRAGMA table_info(membership_plans)")}
    if mp_cols:
        if "offline_downloads" not in mp_cols:
            db.execute("ALTER TABLE membership_plans ADD COLUMN offline_downloads INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE membership_plans SET offline_downloads=1 WHERE slug IN ('premium','vip','community_partner')")
        for col_name, col_def in (
            ("trial_days", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_price_cents", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_months", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_label", "TEXT NOT NULL DEFAULT ''"),
            ("paypal_plan_id", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in mp_cols:
                db.execute(f"ALTER TABLE membership_plans ADD COLUMN {col_name} {col_def}")

    ca_cols = {r["name"] for r in db.execute("PRAGMA table_info(creator_addon_plans)")}
    for field in BOOST_FIELDS:
        if field not in ca_cols:
            db.execute(f"ALTER TABLE creator_addon_plans ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0")
    if ca_cols:
        for col_name, col_def in (
            ("trial_days", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_price_cents", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_months", "INTEGER NOT NULL DEFAULT 0"),
            ("promo_label", "TEXT NOT NULL DEFAULT ''"),
            ("paypal_plan_id", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in ca_cols:
                db.execute(f"ALTER TABLE creator_addon_plans ADD COLUMN {col_name} {col_def}")

    for table, columns, defaults in (
        ("membership_plans", mp_cols, WEEKLY_MEMBERSHIP_COINS),
        ("creator_addon_plans", ca_cols, WEEKLY_CREATOR_COINS),
    ):
        if "weekly_coins_cents" not in columns:
            default_cents = 150 if table == "creator_addon_plans" else 0
            db.execute(f"ALTER TABLE {table} ADD COLUMN weekly_coins_cents INTEGER NOT NULL DEFAULT {default_cents}")
            for slug, cents in defaults.items():
                db.execute(f"UPDATE {table} SET weekly_coins_cents=? WHERE slug=?", (cents, slug))
    db.execute("""CREATE TABLE IF NOT EXISTS free_live_windows (
        id INTEGER PRIMARY KEY AUTOINCREMENT, starts_at BIGINT NOT NULL, ends_at BIGINT NOT NULL,
        UNIQUE(starts_at, ends_at)
    )""")
    from modules.ad_pass import ensure_ad_pass_tables
    ensure_ad_pass_tables(db)

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_package_trials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            slug TEXT NOT NULL,
            trial_days INTEGER NOT NULL DEFAULT 0,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TEXT NOT NULL,
            UNIQUE(user_id, kind, slug)
        )
        """
    )

    # Seed defaults once (bestehende Admin-Anpassungen bleiben unangetastet)
    for plan in DEFAULT_MEMBERSHIP_PLANS:
        cols = ",".join(plan.keys())
        marks = ",".join("?" for _ in plan)
        db.execute(
            f"INSERT OR IGNORE INTO membership_plans ({cols},weekly_coins_cents) VALUES ({marks},?)",
            [*plan.values(), WEEKLY_MEMBERSHIP_COINS.get(plan["slug"], 0)],
        )
    for addon in DEFAULT_CREATOR_ADDONS:
        cols = ",".join(addon.keys())
        marks = ",".join("?" for _ in addon)
        db.execute(
            f"INSERT OR IGNORE INTO creator_addon_plans ({cols},weekly_coins_cents) VALUES ({marks},?)",
            [*addon.values(), WEEKLY_CREATOR_COINS.get(addon["slug"], 0)],
        )


def effective_offer_price_cents(item: Dict[str, Any]) -> Tuple[int, bool, str]:
    """Liefert (aktueller_preis_cent, ist_aktion, aktionstext) unter Berücksichtigung einer zeitlich begrenzten Aktion."""
    regular = max(0, int(item.get("price_cents") or 0))
    promo_c = max(0, int(item.get("promo_price_cents") or 0))
    promo_m = max(0, int(item.get("promo_months") or 0))
    if promo_m > 0 and 0 < promo_c < regular:
        mon_lbl = "Monat" if promo_m == 1 else "Monate"
        return promo_c, True, f"{promo_m} {mon_lbl} für {format_eur(promo_c)}/Monat (danach {format_eur(regular)})"
    return regular, False, ""


def build_paypal_billing_cycles(
    regular_cents: int,
    trial_days: int = 0,
    promo_cents: int = 0,
    promo_months: int = 0,
) -> List[Dict[str, Any]]:
    """Erstellt PayPal-Subscriptions-billing_cycles inkl. optionalem Testzeitraum & Aktionsmonaten."""
    cycles: List[Dict[str, Any]] = []
    seq = 1
    t_days = max(0, min(90, int(trial_days or 0)))
    p_months = max(0, min(24, int(promo_months or 0)))
    p_cents = max(0, int(promo_cents or 0))
    reg_cents = max(1, int(regular_cents or 0))
    if t_days > 0:
        cycles.append({
            "frequency": {"interval_unit": "DAY", "interval_count": t_days},
            "tenure_type": "TRIAL",
            "sequence": seq,
            "total_cycles": 1,
            "pricing_scheme": {"fixed_price": {"value": "0.00", "currency_code": "EUR"}},
        })
        seq += 1
    if p_months > 0 and 0 < p_cents < reg_cents:
        cycles.append({
            "frequency": {"interval_unit": "MONTH", "interval_count": 1},
            "tenure_type": "TRIAL",
            "sequence": seq,
            "total_cycles": p_months,
            "pricing_scheme": {"fixed_price": {"value": f"{p_cents // 100}.{p_cents % 100:02d}", "currency_code": "EUR"}},
        })
        seq += 1
    cycles.append({
        "frequency": {"interval_unit": "MONTH", "interval_count": 1},
        "tenure_type": "REGULAR",
        "sequence": seq,
        "total_cycles": 0,
        "pricing_scheme": {"fixed_price": {"value": f"{reg_cents // 100}.{reg_cents % 100:02d}", "currency_code": "EUR"}},
    })
    return cycles


def list_membership_plans(db, active_only: bool = False) -> List[Dict[str, Any]]:
    ensure_package_tables(db)
    sql = "SELECT * FROM membership_plans"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY sort_order, slug"
    return [dict(r) for r in db.execute(sql).fetchall()]


def list_creator_addons(db, active_only: bool = False) -> List[Dict[str, Any]]:
    ensure_package_tables(db)
    sql = "SELECT * FROM creator_addon_plans"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY sort_order, price_cents, slug"
    return [dict(r) for r in db.execute(sql).fetchall()]


def _best_resolution(res_a: str, res_b: str) -> str:
    ra = res_a if res_a in RESOLUTION_ORDER else "1080p"
    rb = res_b if res_b in RESOLUTION_ORDER else "1080p"
    return ra if RESOLUTION_ORDER[ra] >= RESOLUTION_ORDER[rb] else rb


def activate_creator_addon(db, user_id, slug):
    """Keep the original creator slot intact when booking karaoke in either order."""
    if slug == "karaoke":
        db.execute("UPDATE users SET karaoke_addon=1 WHERE id=?", (user_id,))
    else:
        db.execute("""UPDATE users SET karaoke_addon=CASE WHEN creator_addon_slug='karaoke'
                      THEN 1 ELSE karaoke_addon END, creator_addon_slug=? WHERE id=?""", (slug,user_id))


def effective_user_entitlements(db, user_id: Optional[int]) -> Dict[str, Any]:
    """Berechnet die kombinierten Rechte & Limits aus Mitgliedschaft + Creator-Zusatzpaket."""
    ensure_package_tables(db)
    plans = {p["slug"]: p for p in list_membership_plans(db)}
    addons = {a["slug"]: a for a in list_creator_addons(db)}

    base_slug = "free"
    addon_slug = ""
    karaoke = False
    is_admin = False
    via_vip_group = False

    if user_id:
        from modules.subscriptions import effective_membership
        eff = effective_membership(db, user_id)
        row = db.execute(
            "SELECT is_admin, is_community_partner, creator_addon_slug, karaoke_addon FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        is_admin = bool(row and row["is_admin"])
        via_vip_group = bool(eff.get("via_vip_group"))
        if row and row["is_community_partner"]:
            base_slug = "community_partner"
        elif eff.get("is_vip"):
            base_slug = "vip"
        elif eff.get("is_premium"):
            base_slug = "premium"
        raw_addon = str(row["creator_addon_slug"] or "").strip() if row else ""
        karaoke = bool(row and row["karaoke_addon"] and addons.get("karaoke",{}).get("active"))
        if raw_addon and raw_addon in addons and addons[raw_addon]["active"]:
            addon_slug = raw_addon

    base = plans.get(base_slug) or plans.get("free") or DEFAULT_MEMBERSHIP_PLANS[0]
    addon = addons.get(addon_slug) if (addon_slug and base.get("allow_creator_addons", 1)) else None
    active_addons = [addon["slug"]] if addon else []
    if karaoke and base.get("allow_creator_addons", 1) and "karaoke" not in active_addons:
        active_addons.append("karaoke")

    storage_gb = int(base["storage_gb"]) + (int(addon["extra_storage_gb"]) if addon else 0)
    video_limit = int(base["video_limit"]) + (int(addon["extra_videos"]) if addon else 0)
    channel_limit = int(base["channel_limit"]) + (int(addon["extra_channels"]) if addon else 0)
    max_resolution = _best_resolution(
        str(base["max_resolution"]),
        str(addon["max_resolution"]) if addon else "1080p",
    )

    allow_paid_ads = bool(base["allow_paid_ads"]) or bool(addon and addon["allow_paid_ads"]) or is_admin
    allow_channel_memberships = (
        bool(base["allow_channel_memberships"])
        or bool(addon and addon["allow_channel_memberships"])
        or is_admin
    )

    # Livestream: Kombination aus Basis-Paket und Zusatzpaket (Admin immer unbegrenzt)
    base_live = bool(base["livestream_enabled"])
    addon_live = bool(addon and addon["livestream_enabled"])
    livestream_enabled = is_admin or base_live or addon_live
    if is_admin:
        live_weekly_min = 0  # unbegrenzt
        live_start, live_end = "00:00", "24:00"
    elif base_live and int(base["livestream_weekly_minutes"]) == 0:
        live_weekly_min = 0
        live_start = str(base["livestream_window_start"] or "00:00")
        live_end = str(base["livestream_window_end"] or "24:00")
    elif addon_live and (not base_live or int(addon["livestream_weekly_minutes"]) == 0 or int(addon["livestream_weekly_minutes"]) >= int(base["livestream_weekly_minutes"])):
        live_weekly_min = int(addon["livestream_weekly_minutes"])
        live_start = str(addon["livestream_window_start"] or "00:00")
        live_end = str(addon["livestream_window_end"] or "24:00")
    elif base_live:
        live_weekly_min = int(base["livestream_weekly_minutes"])
        live_start = str(base["livestream_window_start"] or "00:00")
        live_end = str(base["livestream_window_end"] or "24:00")
    else:
        live_weekly_min = 0
        live_start, live_end = "00:00", "24:00"

    from modules.ad_pass import ad_pass_expiry
    ad_free = ad_pass_expiry(db, user_id) > time.time()
    return {
        "is_admin": is_admin,
        "membership_slug": base_slug,
        "membership_name": str(base["name"]),
        "via_vip_group": via_vip_group,
        "addon_slug": addon["slug"] if addon else "",
        "addon_slugs": active_addons,
        "addon_name": " + ".join(str(addons[k]["name"]) for k in active_addons),
        "weekly_coins_cents": int(base.get("weekly_coins_cents", 0)) + int(addon.get("weekly_coins_cents", 0) if addon else 0),
        **{field: bool(addon and addon.get(field)) for field in BOOST_FIELDS},
        "storage_gb": storage_gb,
        "storage_limit_bytes": storage_gb * 1024 * 1024 * 1024,
        "video_limit": video_limit,
        "channel_limit": channel_limit,
        "max_resolution": max_resolution,
        "max_video_minutes": int(base["max_video_minutes"]),
        "max_upload_mb": int(base["max_upload_mb"]),
        "max_upload_bytes": int(base["max_upload_mb"]) * 1024 * 1024,
        "show_regular_ads": not (is_admin or ad_free) and bool(base["show_regular_ads"]),
        "show_premium_ads": not (is_admin or ad_free) and bool(base["show_premium_ads"]),
        "movies_access": is_admin or bool(base["movies_access"]),
        "offline_downloads": is_admin or bool(base.get("offline_downloads", 0)),
        "youtube_import": is_admin or bool(base["youtube_import"]),
        "auto_compression": bool(base["auto_compression"]),
        "allow_creator_addons": bool(base["allow_creator_addons"]),
        "advanced_stats": is_admin or bool(addon and addon["advanced_stats"]) or base_slug in {"vip", "community_partner"},
        "allow_paid_ads": allow_paid_ads,
        "allow_channel_memberships": allow_channel_memberships,
        "livestream_enabled": livestream_enabled,
        "livestream_weekly_minutes": live_weekly_min,
        "livestream_window_start": normalize_time_hhmm(live_start, "00:00"),
        "livestream_window_end": normalize_time_hhmm(live_end, "24:00"),
    }


def channel_has_paid_ads_privilege(db, channel_row) -> bool:
    if not channel_row:
        return False
    if channel_row["paid_ads_enabled"]:
        return True
    ent = effective_user_entitlements(db, int(channel_row["user_id"]))
    return bool(ent["allow_paid_ads"])


def channel_has_memberships_privilege(db, channel_row) -> bool:
    if not channel_row:
        return False
    if channel_row["memberships_enabled"]:
        return True
    ent = effective_user_entitlements(db, int(channel_row["user_id"]))
    return bool(ent["allow_channel_memberships"])


def user_can_download_video(db, user_id: Optional[int], channel_id: int = 0) -> bool:
    """Prüft Offline-Download-Berechtigung (ab Premium / VIP / Partner / Admin ODER aktive Kanal-Mitgliedschaft)."""
    if not user_id:
        return False
    ent = effective_user_entitlements(db, user_id)
    if ent["offline_downloads"]:
        return True
    if channel_id > 0:
        from modules.subscriptions import active_channel_membership_badge
        if active_channel_membership_badge(db, channel_id, user_id):
            return True
    return False


def sync_membership_to_music(db, user_id: int) -> None:
    """Synchronisiert Mitgliedschaftsstatus (Premium, VIP, Community Partner, Creator-Paket) zu SAL Music."""
    import os
    import httpx
    from urllib.parse import urlsplit
    base = os.environ.get("SAL_MUSIC_API_URL", "").strip().rstrip("/")
    key = os.environ.get("SAL_MUSIC_API_KEY", "").strip()
    if not base or not key:
        return
    parts = urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return
    link = db.execute("SELECT agency_user_id FROM agency_accounts WHERE video_user_id=?", (user_id,)).fetchone()
    if not link:
        return
    ent = effective_user_entitlements(db, user_id)
    payload = {
        "is_premium": ent["membership_slug"] in {"premium", "vip", "community_partner"},
        "is_vip": ent["membership_slug"] in {"vip", "community_partner"},
        "is_community_partner": ent["membership_slug"] == "community_partner",
        "creator_addon_slug": ent["addon_slug"],
    }
    try:
        with httpx.Client(timeout=4.0, trust_env=False, follow_redirects=False) as client:
            client.put(
                f"{base}/api/platform/video/memberships/{int(link['agency_user_id'])}",
                headers={"Authorization": "Bearer " + key},
                json=payload,
            )
    except Exception as exc:
        logger.debug("SAL Music membership sync skipped for user %s: %s", user_id, exc)


def get_livestream_quota_status(
    db,
    user_id: int,
    now_dt: Optional[dt.datetime] = None,
    force_admin: bool = False,
) -> Dict[str, Any]:
    """Prüft Wochenkontingent und erlaubtes Tages-Zeitfenster für einen Nutzer."""
    ensure_package_tables(db)
    ent = effective_user_entitlements(db, user_id)
    week = current_week_key(now_dt)
    used_row = db.execute(
        "SELECT COALESCE(SUM(duration_seconds), 0) AS total_sec FROM livestream_usage_sessions WHERE user_id=? AND week_key=?",
        (user_id, week),
    ).fetchone()
    used_sec = int(used_row["total_sec"] or 0) if used_row else 0

    if force_admin or ent["is_admin"]:
        return {
            "allowed": True,
            "reason": "",
            "unlimited": True,
            "week_key": week,
            "used_seconds": used_sec,
            "limit_seconds": 0,
            "remaining_seconds": 0,
            "window_start": "00:00",
            "window_end": "24:00",
            "window_label": "Unbegrenzt (Admin)",
            "in_window": True,
        }

    if ent["membership_slug"] == "free" and not ent["livestream_enabled"]:
        window = active_free_live_window(db, now_dt)
        if window:
            return {
                "allowed": True, "reason": "", "unlimited": False, "week_key": week,
                "used_seconds": used_sec, "limit_seconds": int(window["ends_at"] - window["starts_at"]),
                "remaining_seconds": max(0, int(window["ends_at"] - _current_local_dt(now_dt).timestamp())),
                "window_start": "", "window_end": "", "window_label": free_live_window_label(window),
                "in_window": True, "free_window_ends_at": int(window["ends_at"]),
            }

    if not ent["livestream_enabled"]:
        return {
            "allowed": False,
            "reason": "Livestreaming ist in deinem aktuellen Paket nicht enthalten. Buche ein Creator-Zusatzpaket unter „Mitgliedschaften“.",
            "unlimited": False,
            "week_key": week,
            "used_seconds": used_sec,
            "limit_seconds": 0,
            "remaining_seconds": 0,
            "window_start": ent["livestream_window_start"],
            "window_end": ent["livestream_window_end"],
            "window_label": "Nicht freigeschaltet",
            "in_window": False,
        }

    w_start = ent["livestream_window_start"]
    w_end = ent["livestream_window_end"]
    in_window = is_within_time_window(w_start, w_end, now_dt=now_dt)
    limit_min = int(ent["livestream_weekly_minutes"] or 0)
    limit_sec = limit_min * 60
    unlimited = limit_sec == 0
    remaining_sec = 0 if unlimited else max(0, limit_sec - used_sec)

    allowed = True
    reason = ""
    if not in_window:
        allowed = False
        reason = f"Livestreaming ist in deinem Paket nur im Zeitfenster {format_window_label(w_start, w_end)} erlaubt."
    elif not unlimited and remaining_sec <= 0:
        allowed = False
        reason = f"Dein wöchentliches Livestream-Kontingent ({limit_min} Min. / Woche) ist für diese Woche ({week}) aufgebraucht."

    return {
        "allowed": allowed,
        "reason": reason,
        "unlimited": unlimited,
        "week_key": week,
        "used_seconds": used_sec,
        "limit_seconds": limit_sec,
        "remaining_seconds": remaining_sec,
        "window_start": w_start,
        "window_end": w_end,
        "window_label": format_window_label(w_start, w_end),
        "in_window": in_window,
    }


def record_livestream_heartbeat(
    db,
    user_id: int,
    channel_id: int,
    stop: bool = False,
    now_ts: Optional[int] = None,
    now_dt: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Verbucht laufende Livestream-Sekunden (max. 90s pro Ping-Intervall) in livestream_usage_sessions."""
    ensure_package_tables(db)
    ts = int(now_ts if now_ts is not None else time.time())
    week = current_week_key(now_dt)
    open_sess = db.execute(
        """
        SELECT * FROM livestream_usage_sessions
        WHERE user_id=? AND channel_id=? AND week_key=? AND ended_at=0
        ORDER BY id DESC LIMIT 1
        """,
        (user_id, channel_id, week),
    ).fetchone()

    if open_sess:
        delta = max(0, min(90, ts - int(open_sess["last_ping_at"])))
        new_dur = int(open_sess["duration_seconds"]) + delta
        if stop or (ts - int(open_sess["last_ping_at"]) > 180):
            db.execute(
                "UPDATE livestream_usage_sessions SET last_ping_at=?, ended_at=?, duration_seconds=? WHERE id=?",
                (ts, ts, new_dur, open_sess["id"]),
            )
            if not stop:
                db.execute(
                    "INSERT INTO livestream_usage_sessions (user_id, channel_id, week_key, started_at, last_ping_at, ended_at, duration_seconds) VALUES (?,?,?,?,?,0,0)",
                    (user_id, channel_id, week, ts, ts),
                )
        else:
            db.execute(
                "UPDATE livestream_usage_sessions SET last_ping_at=?, duration_seconds=? WHERE id=?",
                (ts, new_dur, open_sess["id"]),
            )
    elif not stop:
        db.execute(
            "INSERT INTO livestream_usage_sessions (user_id, channel_id, week_key, started_at, last_ping_at, ended_at, duration_seconds) VALUES (?,?,?,?,?,0,0)",
            (user_id, channel_id, week, ts, ts),
        )
    return get_livestream_quota_status(db, user_id, now_dt=now_dt)


def compute_user_storage_and_video_usage(db, user_id: int, data_dir: Path) -> Tuple[int, int, int]:
    """Liefert (used_bytes, video_count, channel_count) für einen Nutzer."""
    ch_rows = db.execute("SELECT id FROM channels WHERE user_id=?", (user_id,)).fetchall()
    ch_ids = [int(r["id"]) for r in ch_rows]
    if not ch_ids:
        return 0, 0, 0
    marks = ",".join("?" for _ in ch_ids)
    vids = db.execute(f"SELECT filename FROM videos WHERE channel_id IN ({marks})", ch_ids).fetchall()
    used_bytes = 0
    videos_dir = data_dir / "videos"
    for v in vids:
        fn = str(v["filename"] or "")
        if fn:
            p = videos_dir / fn
            try:
                if p.is_file():
                    used_bytes += p.stat().st_size
            except OSError:
                pass
    return used_bytes, len(vids), len(ch_ids)


def _parse_price_cents(raw: str, allow_zero: bool = True) -> int:
    clean = (raw or "").strip().replace("€", "").replace(" ", "").replace(",", ".")
    if not clean:
        return 0 if allow_zero else 99
    try:
        dec = Decimal(clean)
        if not dec.is_finite() or dec < Decimal("0") or dec > Decimal("10000"):
            raise ValueError()
        cents = int((dec * 100).quantize(Decimal("1")))
        if not allow_zero and cents <= 0:
            raise ValueError()
        return cents
    except (InvalidOperation, ValueError):
        raise HTTPException(422, "Bitte einen gültigen Preis (z. B. 9,99) eingeben.")


def render_packages_admin_section(db, prefix: str = "/SALVideos") -> str:
    """Rendert die dynamische Verwaltung für Mitgliedschafts-Gruppen, Creator-Zusatzpakete & Bestellungen im Admin CP."""
    ensure_package_tables(db)
    plans = list_membership_plans(db)
    addons = list_creator_addons(db)
    from modules.ad_pass import ad_pass_price
    pass_settings = (f'<div class="card"><h2>Werbefreier Wochenpass</h2>'
                     f'<form method="post" action="{prefix}/admin/packages/ad-free-week">'
                     f'<label>Preis in SAL Coins (0 = nicht anbieten)<input name="coins" inputmode="decimal" value="{ad_pass_price(db) / 100:.2f}"></label>'
                     '<button type="submit">Wochenpass speichern</button></form></div>')
    window_rows = []
    now = int(time.time())
    for window in db.execute("SELECT * FROM free_live_windows WHERE ends_at>? ORDER BY starts_at", (now,)):
        if window["starts_at"] > now:
            action = (f'<form method="post" action="{prefix}/admin/packages/free-live/{window["id"]}/remove" data-admin-ajax="1">'
                      '<button type="submit">Entfernen</button></form>')
        else:
            action = '<strong>Läuft</strong>'
        window_rows.append(f'<li>{free_live_window_label(window)} {action}</li>')
    free_windows = f"""
    <div class="card">
      <h2>Gratis-Livestreams</h2>
      <p>Die nächste Freischaltung wird oben auf SAL Videos angekündigt. Zeiten gelten für Europa/Berlin.</p>
      <form method="post" action="{prefix}/admin/packages/free-live" data-admin-ajax="1">
        <label>Beginn<input type="datetime-local" name="starts_at" required></label>
        <label>Ende<input type="datetime-local" name="ends_at" required></label>
        <button type="submit">Termin hinzufügen</button>
      </form>
      <ul>{''.join(window_rows) or '<li>Keine Termine geplant.</li>'}</ul>
    </div>"""
    orders = db.execute(
        """
        SELECT o.*, u.username
        FROM user_package_orders o
        JOIN users u ON u.id = o.user_id
        ORDER BY CASE o.status WHEN 'pending' THEN 0 ELSE 1 END, o.created_at DESC
        LIMIT 40
        """
    ).fetchall()

    def _toggle(name: str, label: str, checked: bool) -> str:
        return (
            f'<label class="pkg-toggle"><span>{escape(label)}</span>'
            f'<input type="checkbox" name="{name}" value="1" {"checked" if checked else ""}></label>'
        )

    def _res_select(name: str, current_val: str) -> str:
        opts = "".join(
            f'<option value="{r}" {"selected" if current_val == r else ""}>{r}</option>'
            for r in ("720p", "1080p", "1440p", "4K")
        )
        return f'<select name="{name}">{opts}</select>'

    plan_cards = []
    for p in plans:
        slug = p["slug"]
        badge = '<span class="pkg-pill is-on">Aktiv</span>' if p["active"] else '<span class="pkg-pill">Inaktiv</span>'
        t_days = int(p.get("trial_days") or 0)
        pr_cents = int(p.get("promo_price_cents") or 0)
        pr_months = int(p.get("promo_months") or 0)
        pr_label = str(p.get("promo_label") or "")
        pp_pid = str(p.get("paypal_plan_id") or "")
        offer_pills = ""
        if t_days > 0:
            offer_pills += f' <span class="pkg-pill" style="background:#dbeafe;color:#1d4ed8">🎁 {t_days} Tage Test</span>'
        if pr_months > 0 and 0 < pr_cents < int(p["price_cents"]):
            offer_pills += f' <span class="pkg-pill" style="background:#fef3c7;color:#92400e">🔥 {pr_months} Mon. {format_eur(pr_cents)}</span>'
        plan_cards.append(
            f"""
            <form method="post" action="{prefix}/admin/packages/membership/{escape(slug, quote=True)}" class="pkg-admin-card" data-admin-ajax="1">
              <div class="pkg-admin-head">
                <strong style="color:{escape(p['badge_color'], quote=True)}">Benutzergruppe: {escape(p['name'])}</strong>
                <div>{offer_pills} {badge}</div>
              </div>
              <div class="pkg-kv-grid">
                <label>Anzeigename<input name="name" value="{escape(p['name'], quote=True)}" maxlength="60" required></label>
                <label>Untertitel<input name="subtitle" value="{escape(p['subtitle'], quote=True)}" maxlength="140"></label>
                <label>Regulärer Preis / Monat (€)<input name="price" value="{p['price_cents']/100:.2f}" placeholder="9,99"></label>
                <label>Speicherlimit (GB)<input type="number" name="storage_gb" min="1" max="10000" value="{int(p['storage_gb'])}"></label>
                <label>Videolimit<input type="number" name="video_limit" min="1" max="500000" value="{int(p['video_limit'])}"></label>
                <label>Kanallimit<input type="number" name="channel_limit" min="1" max="500" value="{int(p['channel_limit'])}"></label>
                <label>Maximale Auflösung{_res_select('max_resolution', str(p['max_resolution']))}</label>
                <label>Maximale Videolänge (Min.)<input type="number" name="max_video_minutes" min="1" max="1440" value="{int(p['max_video_minutes'])}"></label>
                <label>Maximale Uploadgröße (MB)<input type="number" name="max_upload_mb" min="50" max="20480" value="{int(p['max_upload_mb'])}"></label>
                <label>SAL Coins pro Woche<input name="weekly_coins" inputmode="decimal" value="{p['weekly_coins_cents'] / 100:.2f}"></label>
                <label>Livestream-Kontingent (Min./Woche, 0 = unbegrenzt)<input type="number" name="livestream_weekly_minutes" min="0" max="10080" value="{int(p['livestream_weekly_minutes'])}"></label>
                <label>Livestream-Zeitfenster von (HH:MM)<input name="livestream_window_start" value="{escape(str(p['livestream_window_start']), quote=True)}" placeholder="00:00"></label>
                <label>Livestream-Zeitfenster bis (HH:MM)<input name="livestream_window_end" value="{escape(str(p['livestream_window_end']), quote=True)}" placeholder="24:00"></label>
              </div>
              <div class="pkg-promo-box">
                <strong style="font-size:12.5px">🎁 Testzeitraum &amp; Aktionen (z. B. 3 Monate günstiger)</strong>
                <div class="pkg-kv-grid">
                  <label>Kostenloser Testzeitraum (Tage, 0 = aus)<input type="number" name="trial_days" min="0" max="90" value="{t_days}"></label>
                  <label>Aktionspreis / Monat (€, 0 = aus)<input name="promo_price" value="{pr_cents/100:.2f}" placeholder="4,99"></label>
                  <label>Aktionsdauer (Monate, z. B. 3)<input type="number" name="promo_months" min="0" max="24" value="{pr_months}"></label>
                  <label>Aktions-Text / Badge (optional)<input name="promo_label" value="{escape(pr_label, quote=True)}" maxlength="60" placeholder="z. B. Einführungsaktion"></label>
                  <label>PayPal-Abo-Plan-ID (optional / auto)<input name="paypal_plan_id" value="{escape(pp_pid, quote=True)}" maxlength="80" placeholder="P-..."></label>
                </div>
              </div>
              <div class="pkg-toggles">
                {_toggle('active', 'Paket aktiv', bool(p['active']))}
                {_toggle('invite_only', 'Nur auf Einladung (wie Community Partner)', bool(p['invite_only']))}
                {_toggle('show_regular_ads', 'Reguläre Werbung anzeigen', bool(p['show_regular_ads']))}
                {_toggle('show_premium_ads', 'Spezielle Premium-Werbung anzeigen', bool(p['show_premium_ads']))}
                {_toggle('movies_access', 'Zugang zum Filmbereich (SAL Movies)', bool(p['movies_access']))}
                {_toggle('offline_downloads', 'Offline-Downloads (Browser-Cache & Apps: Videos + Musik)', bool(p.get('offline_downloads', 0)))}
                {_toggle('youtube_import', 'YouTube-Import erlauben', bool(p['youtube_import']))}
                {_toggle('auto_compression', 'Automatische Komprimierung', bool(p['auto_compression']))}
                {_toggle('allow_creator_addons', 'Creator-Erweiterungen erlauben', bool(p['allow_creator_addons']))}
                {_toggle('allow_paid_ads', 'Bezahlte Werbung auf eigenen Videos erlauben', bool(p['allow_paid_ads']))}
                {_toggle('allow_channel_memberships', 'Kanal-Mitgliedschaften verkaufen erlauben', bool(p['allow_channel_memberships']))}
                {_toggle('livestream_enabled', 'Livestream-Funktion freischalten', bool(p['livestream_enabled']))}
              </div>
              <button type="submit">Gruppe „{escape(p['name'])}“ speichern</button>
            </form>
            """
        )

    addon_cards = []
    for a in addons:
        slug = a["slug"]
        badge = '<span class="pkg-pill is-on">Aktiv</span>' if a["active"] else '<span class="pkg-pill">Inaktiv</span>'
        at_days = int(a.get("trial_days") or 0)
        apr_cents = int(a.get("promo_price_cents") or 0)
        apr_months = int(a.get("promo_months") or 0)
        apr_label = str(a.get("promo_label") or "")
        app_pid = str(a.get("paypal_plan_id") or "")
        a_offer_pills = ""
        if at_days > 0:
            a_offer_pills += f' <span class="pkg-pill" style="background:#dbeafe;color:#1d4ed8">🎁 {at_days} Tage Test</span>'
        if apr_months > 0 and 0 < apr_cents < int(a["price_cents"]):
            a_offer_pills += f' <span class="pkg-pill" style="background:#fef3c7;color:#92400e">🔥 {apr_months} Mon. {format_eur(apr_cents)}</span>'
        addon_cards.append(
            f"""
            <form method="post" action="{prefix}/admin/packages/addon/{escape(slug, quote=True)}" class="pkg-admin-card" data-admin-ajax="1">
              <div class="pkg-admin-head">
                <strong>Creator-Zusatzpaket: {escape(a['name'])} ({format_eur(a['price_cents'])} / Monat)</strong>
                <div>{a_offer_pills} {badge}</div>
              </div>
              <div class="pkg-kv-grid">
                <label>Paketname<input name="name" value="{escape(a['name'], quote=True)}" maxlength="60" required></label>
                <label>Regulärer Preis / Monat (€)<input name="price" value="{a['price_cents']/100:.2f}" required></label>
                <label>Beschreibung<input name="description" value="{escape(a['description'], quote=True)}" maxlength="240"></label>
                <label>Zusätzlicher Speicher (+GB)<input type="number" name="extra_storage_gb" min="0" max="10000" value="{int(a['extra_storage_gb'])}"></label>
                <label>Zusätzliche Videos (+)<input type="number" name="extra_videos" min="0" max="500000" value="{int(a['extra_videos'])}"></label>
                <label>Zusätzliche Kanäle (+)<input type="number" name="extra_channels" min="0" max="500" value="{int(a['extra_channels'])}"></label>
                <label>Videoqualität{_res_select('max_resolution', str(a['max_resolution']))}</label>
                <label>Zusätzliche SAL Coins pro Woche<input name="weekly_coins" inputmode="decimal" value="{a['weekly_coins_cents'] / 100:.2f}"></label>
                <label>Livestream-Kontingent (Min./Woche, 0 = unbegrenzt)<input type="number" name="livestream_weekly_minutes" min="0" max="10080" value="{int(a['livestream_weekly_minutes'])}"></label>
                <label>Livestream-Zeitfenster von (HH:MM, z. B. 18:00)<input name="livestream_window_start" value="{escape(str(a['livestream_window_start']), quote=True)}" placeholder="08:00"></label>
                <label>Livestream-Zeitfenster bis (HH:MM, z. B. 23:59)<input name="livestream_window_end" value="{escape(str(a['livestream_window_end']), quote=True)}" placeholder="22:00"></label>
              </div>
              <div class="pkg-promo-box">
                <strong style="font-size:12.5px">🎁 Testzeitraum &amp; Aktionen (z. B. 3 Monate günstiger)</strong>
                <div class="pkg-kv-grid">
                  <label>Kostenloser Testzeitraum (Tage, 0 = aus)<input type="number" name="trial_days" min="0" max="90" value="{at_days}"></label>
                  <label>Aktionspreis / Monat (€, 0 = aus)<input name="promo_price" value="{apr_cents/100:.2f}" placeholder="1,99"></label>
                  <label>Aktionsdauer (Monate, z. B. 3)<input type="number" name="promo_months" min="0" max="24" value="{apr_months}"></label>
                  <label>Aktions-Text / Badge (optional)<input name="promo_label" value="{escape(apr_label, quote=True)}" maxlength="60" placeholder="z. B. Creator-Startaktion"></label>
                  <label>PayPal-Abo-Plan-ID (optional / auto)<input name="paypal_plan_id" value="{escape(app_pid, quote=True)}" maxlength="80" placeholder="P-..."></label>
                </div>
              </div>
              <div class="pkg-toggles">
                {_toggle('active', 'Zusatzpaket aktiv', bool(a['active']))}
                {_toggle('advanced_stats', 'Erweiterte Statistiken', bool(a['advanced_stats']))}
                {_toggle('allow_paid_ads', 'Bezahlte Werbung schalten (Video-Auswahl)', bool(a['allow_paid_ads']))}
                {_toggle('allow_channel_memberships', 'Kanal-Mitgliedschaften verkaufen', bool(a['allow_channel_memberships']))}
                {_toggle('livestream_enabled', 'Livestream-Funktion mit Kontingent & Zeitfenster', bool(a['livestream_enabled']))}
                {_toggle('recommend_channel', 'Kanal auf der Startseite hervorheben', bool(a['recommend_channel']))}
                {_toggle('recommend_video', 'Neuestes öffentliches Video hervorheben', bool(a['recommend_video']))}
                {_toggle('recommend_live', 'Öffentliche Livestreams bevorzugt platzieren', bool(a['recommend_live']))}
              </div>
              <button type="submit">Zusatzpaket „{escape(a['name'])}“ speichern</button>
            </form>
            """
        )

    order_rows = "".join(
        f"<tr><td><code>{escape(o['id'])}</code></td><td><strong>{escape(o['username'])}</strong></td>"
        f"<td>{escape(o['membership_slug'] or '–')}</td><td>{escape(o['addon_slug'] or '–')}</td>"
        f"<td>{format_eur(o['amount_cents'])}</td><td>{escape(o['status'])}</td>"
        f"<td>{('<form method=post action=' + prefix + '/admin/packages/orders/' + escape(o['id'], quote=True) + '/approve data-admin-ajax=1><button>Freischalten</button></form>') if o['status'] == 'pending' else 'Freigeschaltet'}</td></tr>"
        for o in orders
    ) or '<tr><td colspan="7">Noch keine Paket-Bestellungen vorhanden.</td></tr>'

    return f"""
    <style>
      .pkg-admin-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:16px;margin:14px 0}}
      .pkg-admin-card{{border:1px solid #d4d4d8;border-radius:14px;padding:16px;background:#fafafa;display:grid;gap:12px}}
      .pkg-admin-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;border-bottom:1px solid #e5e7eb;padding-bottom:8px;font-size:15px}}
      .pkg-pill{{padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;background:#e5e7eb;color:#374151}}
      .pkg-pill.is-on{{background:#dcfce7;color:#166534}}
      .pkg-kv-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:8px}}
      .pkg-kv-grid label{{display:grid;gap:4px;font-size:12px;margin:0}}
      .pkg-promo-box{{padding:12px;border-radius:10px;background:#fffbeb;border:1px solid #fcd34d;display:grid;gap:8px}}
      .pkg-toggles{{display:grid;gap:6px;border-top:1px solid #e5e7eb;padding-top:10px}}
      .pkg-toggle{{display:flex!important;align-items:center;justify-content:space-between;gap:10px;margin:0!important;font-size:13px;padding:4px 0}}
      .pkg-toggle input[type=checkbox]{{width:18px;height:18px;accent-color:#16a34a;flex:none}}
    </style>
    <div class="card">
      <h2>1. Dynamische Mitgliedschafts-Gruppen</h2>
      <p>Alle Limits, Preise, Werbe-Schalter und Livestream-Regeln werden dynamisch aus der Datenbank geladen – keine Code-Änderungen nötig.</p>
      <div class="pkg-admin-grid">{''.join(plan_cards)}</div>
    </div>
    <div class="card">
      <h2>2. Separate Creator-Zusatzpakete (kombinierbar)</h2>
      <p>Pro Konto kann ein Creator-Zusatzpaket neben der Grundmitgliedschaft aktiv sein. Die Boosts im Kombipaket sind zusammen nutzbar.</p>
      <div class="pkg-admin-grid">{''.join(addon_cards)}</div>
      <details style="margin-top:12px">
        <summary style="cursor:pointer;font-weight:700">+ Neues Creator-Zusatzpaket anlegen</summary>
        <form method="post" action="{prefix}/admin/packages/addon-create" class="pkg-admin-card" style="margin-top:10px" data-admin-ajax="1">
          <div class="pkg-kv-grid">
            <label>Interner Schlüssel (z. B. livestream_mini)<input name="slug" pattern="[a-z0-9_-]{{2,40}}" required placeholder="livestream_mini"></label>
            <label>Paketname<input name="name" maxlength="60" required placeholder="Livestream Abend-Paket"></label>
            <label>Preis (€/Monat)<input name="price" value="3,99" required></label>
            <label>+Speicher (GB)<input type="number" name="extra_storage_gb" min="0" value="0"></label>
            <label>+Videos<input type="number" name="extra_videos" min="0" value="0"></label>
            <label>+Kanäle<input type="number" name="extra_channels" min="0" value="0"></label>
            <label>Zusätzliche SAL Coins pro Woche<input name="weekly_coins" inputmode="decimal" value="1,50"></label>
            <label>Livestream Min./Woche (0 = unbegrenzt)<input type="number" name="livestream_weekly_minutes" min="0" value="60"></label>
            <label>Zeitfenster von (HH:MM)<input name="livestream_window_start" value="18:00"></label>
            <label>Zeitfenster bis (HH:MM)<input name="livestream_window_end" value="23:59"></label>
          </div>
          <div class="pkg-toggles">
            {_toggle('allow_paid_ads', 'Bezahlte Werbung schalten (Video-Auswahl)', False)}
            {_toggle('allow_channel_memberships', 'Kanal-Mitgliedschaften verkaufen', False)}
            {_toggle('livestream_enabled', 'Livestream-Funktion aktivieren', True)}
            {_toggle('recommend_channel', 'Kanal hervorheben', False)}
            {_toggle('recommend_video', 'Video hervorheben', False)}
            {_toggle('recommend_live', 'Livestream hervorheben', False)}
          </div>
          <button type="submit">Zusatzpaket anlegen</button>
        </form>
      </details>
    </div>
    {pass_settings}
    {free_windows}
    <div class="card">
      <h2>3. Paket- &amp; Creator-Bestellungen (Vorkasse)</h2>
      <div class="table-scroll">
        <table>
          <thead><tr><th>Bestell-Nr.</th><th>Nutzer</th><th>Mitgliedschaft</th><th>Creator-Zusatzpaket</th><th>Summe</th><th>Status</th><th>Aktion</th></tr></thead>
          <tbody>{order_rows}</tbody>
        </table>
      </div>
    </div>
    """


def install_package_routes(
    app,
    database: Callable,
    current: Callable,
    require_admin_actor: Callable,
    require_live_channel: Callable,
    prefix: str,
) -> None:
    def save_weekly_amount(db, table, slug, form):
        if "weekly_coins" not in form:
            return
        try:
            cents = _parse_price_cents(str(form["weekly_coins"]))
        except HTTPException as error:
            raise HTTPException(422, "Bitte eine gültige wöchentliche SAL-Coin-Menge eingeben.") from error
        db.execute(f"UPDATE {table} SET weekly_coins_cents=? WHERE slug=?", (cents, slug))

    def free_window_redirect(request, message):
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": message, "reload": True})
        return RedirectResponse(prefix + "/admin?section=users&tab=packages", status_code=303)

    @app.post("/admin/packages/free-live")
    def admin_create_free_live_window(request: Request, starts_at: str = Form(...), ends_at: str = Form(...)):
        require_admin_actor(request)
        zone = ZoneInfo(DEFAULT_TZ)
        try:
            timestamps = []
            for value in (starts_at, ends_at):
                local = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M")
                first = local.replace(tzinfo=zone, fold=0)
                second = local.replace(tzinfo=zone, fold=1)
                if first.utcoffset() != second.utcoffset():
                    raise ValueError()
                timestamps.append(int(first.timestamp()))
            start, end = timestamps
        except (ValueError, OverflowError) as error:
            raise HTTPException(422, "Bitte eindeutige Start- und Endzeiten in der Berliner Zeitzone eingeben.") from error
        if not start < end or end <= time.time():
            raise HTTPException(422, "Das Ende muss nach dem Beginn und in der Zukunft liegen.")
        with database() as db:
            ensure_package_tables(db)
            db.execute("INSERT INTO free_live_windows(starts_at,ends_at) VALUES (?,?) ON CONFLICT(starts_at,ends_at) DO NOTHING",
                       (start, end))
        return free_window_redirect(request, "Gratis-Live-Termin hinzugefügt.")

    @app.post("/admin/packages/free-live/{window_id}/remove")
    def admin_remove_free_live_window(window_id: int, request: Request):
        require_admin_actor(request)
        with database() as db:
            ensure_package_tables(db)
            result = db.execute("DELETE FROM free_live_windows WHERE id=? AND starts_at>?", (window_id, int(time.time())))
            if not result.rowcount:
                raise HTTPException(409, "Nur bevorstehende Termine können entfernt werden.")
        return free_window_redirect(request, "Gratis-Live-Termin entfernt.")

    @app.post("/admin/packages/membership/{slug}")
    async def admin_save_membership_plan(slug: str, request: Request):
        require_admin_actor(request)
        if not re.fullmatch(r"[a-z0-9_-]{2,40}", slug):
            raise HTTPException(422)
        form = await request.form()
        name = str(form.get("name", "")).strip()[:60]
        if not name:
            raise HTTPException(422, "Name erforderlich.")
        subtitle = str(form.get("subtitle", "")).strip()[:140]
        price_cents = _parse_price_cents(str(form.get("price", "0")), allow_zero=True)
        res = str(form.get("max_resolution", "1080p")).strip()
        if res not in RESOLUTION_ORDER:
            res = "1080p"

        def _i(k: str, low: int, high: int, default: int) -> int:
            try:
                return max(low, min(high, int(str(form.get(k, default)).strip() or default)))
            except ValueError:
                return default

        def _b(k: str) -> int:
            return 1 if str(form.get(k, "")) in {"1", "true", "on"} else 0

        w_start = normalize_time_hhmm(str(form.get("livestream_window_start", "00:00")), "00:00")
        w_end = normalize_time_hhmm(str(form.get("livestream_window_end", "24:00")), "24:00")
        trial_days = _i("trial_days", 0, 90, 0)
        promo_price_cents = _parse_price_cents(str(form.get("promo_price", "0")), allow_zero=True)
        promo_months = _i("promo_months", 0, 24, 0)
        promo_label = str(form.get("promo_label", "")).strip()[:60]
        paypal_plan_id = str(form.get("paypal_plan_id", "")).strip()[:80]

        with database() as db:
            ensure_package_tables(db)
            if not db.execute("SELECT 1 FROM membership_plans WHERE slug=?", (slug,)).fetchone():
                raise HTTPException(404, "Mitgliedschaftsgruppe nicht gefunden.")
            db.execute(
                """
                UPDATE membership_plans SET
                    name=?, subtitle=?, price_cents=?, invite_only=?, active=?,
                    storage_gb=?, video_limit=?, channel_limit=?, max_resolution=?,
                    max_video_minutes=?, max_upload_mb=?,
                    show_regular_ads=?, show_premium_ads=?, movies_access=?, offline_downloads=?,
                    youtube_import=?, auto_compression=?, allow_creator_addons=?,
                    allow_paid_ads=?, allow_channel_memberships=?,
                    livestream_enabled=?, livestream_weekly_minutes=?,
                    livestream_window_start=?, livestream_window_end=?,
                    trial_days=?, promo_price_cents=?, promo_months=?, promo_label=?, paypal_plan_id=?
                WHERE slug=?
                """,
                (
                    name, subtitle, price_cents, _b("invite_only"), _b("active"),
                    _i("storage_gb", 1, 10000, 5), _i("video_limit", 1, 500000, 150),
                    _i("channel_limit", 1, 500, 1), res,
                    _i("max_video_minutes", 1, 1440, 60), _i("max_upload_mb", 50, 20480, 2048),
                    _b("show_regular_ads"), _b("show_premium_ads"), _b("movies_access"), _b("offline_downloads"),
                    _b("youtube_import"), _b("auto_compression"), _b("allow_creator_addons"),
                    _b("allow_paid_ads"), _b("allow_channel_memberships"),
                    _b("livestream_enabled"), _i("livestream_weekly_minutes", 0, 10080, 0),
                    w_start, w_end,
                    trial_days, promo_price_cents, promo_months, promo_label, paypal_plan_id,
                    slug,
                ),
            )
            # Legacy-Preis- & Plan-Settings für PayPal/Bestellungen synchron halten
            save_weekly_amount(db, "membership_plans", slug, form)
            if slug in {"premium", "vip"} and price_cents >= 99:
                db.execute(
                    "INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (f"price_{slug}_cents", str(price_cents)),
                )
            if slug in {"premium", "vip"} and paypal_plan_id:
                db.execute(
                    "INSERT INTO video_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (f"paypal_{slug}_plan", paypal_plan_id),
                )
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": f"Gruppe „{name}“ gespeichert."})
        return RedirectResponse(prefix + "/admin?section=users&tab=packages", status_code=303)

    @app.post("/admin/packages/addon/{slug}")
    async def admin_save_addon_plan(slug: str, request: Request):
        require_admin_actor(request)
        if not re.fullmatch(r"[a-z0-9_-]{2,40}", slug):
            raise HTTPException(422)
        form = await request.form()
        name = str(form.get("name", "")).strip()[:60]
        if not name:
            raise HTTPException(422, "Paketname erforderlich.")
        desc = str(form.get("description", "")).strip()[:240]
        price_cents = _parse_price_cents(str(form.get("price", "0")), allow_zero=True)
        res = str(form.get("max_resolution", "1080p")).strip()
        if res not in RESOLUTION_ORDER:
            res = "1080p"

        def _i(k: str, low: int, high: int, default: int) -> int:
            try:
                return max(low, min(high, int(str(form.get(k, default)).strip() or default)))
            except ValueError:
                return default

        def _b(k: str) -> int:
            return 1 if str(form.get(k, "")) in {"1", "true", "on"} else 0

        w_start = normalize_time_hhmm(str(form.get("livestream_window_start", "00:00")), "00:00")
        w_end = normalize_time_hhmm(str(form.get("livestream_window_end", "24:00")), "24:00")
        trial_days = _i("trial_days", 0, 90, 0)
        promo_price_cents = _parse_price_cents(str(form.get("promo_price", "0")), allow_zero=True)
        promo_months = _i("promo_months", 0, 24, 0)
        promo_label = str(form.get("promo_label", "")).strip()[:60]
        paypal_plan_id = str(form.get("paypal_plan_id", "")).strip()[:80]

        with database() as db:
            ensure_package_tables(db)
            if not db.execute("SELECT 1 FROM creator_addon_plans WHERE slug=?", (slug,)).fetchone():
                raise HTTPException(404, "Zusatzpaket nicht gefunden.")
            db.execute(
                """
                UPDATE creator_addon_plans SET
                    name=?, description=?, price_cents=?, active=?,
                    extra_storage_gb=?, extra_videos=?, extra_channels=?, max_resolution=?,
                    advanced_stats=?, allow_paid_ads=?, allow_channel_memberships=?,
                    livestream_enabled=?, livestream_weekly_minutes=?,
                    livestream_window_start=?, livestream_window_end=?,
                    trial_days=?, promo_price_cents=?, promo_months=?, promo_label=?, paypal_plan_id=?,
                    recommend_channel=?, recommend_video=?, recommend_live=?
                WHERE slug=?
                """,
                (
                    name, desc, price_cents, _b("active"),
                    _i("extra_storage_gb", 0, 10000, 0), _i("extra_videos", 0, 500000, 0),
                    _i("extra_channels", 0, 500, 0), res,
                    _b("advanced_stats"), _b("allow_paid_ads"), _b("allow_channel_memberships"),
                    _b("livestream_enabled"), _i("livestream_weekly_minutes", 0, 10080, 0),
                    w_start, w_end,
                    trial_days, promo_price_cents, promo_months, promo_label, paypal_plan_id,
                    *(_b(field) for field in BOOST_FIELDS),
                    slug,
                ),
            )
            save_weekly_amount(db, "creator_addon_plans", slug, form)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": f"Zusatzpaket „{name}“ gespeichert."})
        return RedirectResponse(prefix + "/admin?section=users&tab=packages", status_code=303)

    @app.post("/admin/packages/addon-create")
    async def admin_create_addon_plan(request: Request):
        require_admin_actor(request)
        form = await request.form()
        slug = re.sub(r"[^a-z0-9_-]", "", str(form.get("slug", "")).strip().lower())[:40]
        name = str(form.get("name", "")).strip()[:60]
        if len(slug) < 2 or not name:
            raise HTTPException(422, "Bitte gültigen Schlüssel und Namen eingeben.")
        price_cents = _parse_price_cents(str(form.get("price", "0")), allow_zero=True)

        def _i(k: str, low: int, high: int, default: int) -> int:
            try:
                return max(low, min(high, int(str(form.get(k, default)).strip() or default)))
            except ValueError:
                return default

        def _b(k: str) -> int:
            return 1 if str(form.get(k, "")) in {"1", "true", "on"} else 0

        w_start = normalize_time_hhmm(str(form.get("livestream_window_start", "00:00")), "00:00")
        w_end = normalize_time_hhmm(str(form.get("livestream_window_end", "24:00")), "24:00")
        with database() as db:
            ensure_package_tables(db)
            if db.execute("SELECT 1 FROM creator_addon_plans WHERE slug=?", (slug,)).fetchone():
                raise HTTPException(409, "Ein Zusatzpaket mit diesem Schlüssel existiert bereits.")
            db.execute(
                """
                INSERT INTO creator_addon_plans
                (slug, name, description, price_cents, active, extra_storage_gb, extra_videos, extra_channels,
                 max_resolution, advanced_stats, allow_paid_ads, allow_channel_memberships,
                 livestream_enabled, livestream_weekly_minutes, livestream_window_start, livestream_window_end, sort_order,
                 recommend_channel, recommend_video, recommend_live)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, '1080p', 1, ?, ?, ?, ?, ?, ?, 50, ?, ?, ?)
                """,
                (
                    slug, name, str(form.get("description", "")).strip()[:240], price_cents,
                    _i("extra_storage_gb", 0, 10000, 0), _i("extra_videos", 0, 500000, 0),
                    _i("extra_channels", 0, 500, 0), _b("allow_paid_ads"), _b("allow_channel_memberships"),
                    _b("livestream_enabled"), _i("livestream_weekly_minutes", 0, 10080, 60),
                    w_start, w_end, *(_b(field) for field in BOOST_FIELDS),
                ),
            )
            save_weekly_amount(db, "creator_addon_plans", slug, form)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": f"Zusatzpaket „{name}“ angelegt.", "reload": True})
        return RedirectResponse(prefix + "/admin?section=groups", status_code=303)

    @app.post("/packages/order")
    def create_package_order(
        request: Request,
        membership_slug: str = Form("free"),
        addon_slug: str = Form(""),
    ):
        user = current(request)
        if not user:
            if "application/json" not in request.headers.get("accept", ""):
                return RedirectResponse(prefix + "/login?next=" + quote(prefix + "/memberships"), status_code=303)
            raise HTTPException(401, "Bitte zuerst anmelden.")
        m_slug = membership_slug.strip().lower()
        a_slug = addon_slug.strip().lower()
        with database() as db:
            ensure_package_tables(db)
            ent = effective_user_entitlements(db, int(user["id"]))
            m_plan = db.execute("SELECT * FROM membership_plans WHERE slug=? AND active=1", (m_slug,)).fetchone()
            if not m_plan or m_plan["invite_only"]:
                raise HTTPException(422, "Diese Mitgliedschaft kann nicht direkt gebucht werden.")
            a_plan = None
            if a_slug:
                if not m_plan["allow_creator_addons"]:
                    raise HTTPException(422, "Creator-Erweiterungen sind für diese Mitgliedschaft nicht erlaubt.")
                a_plan = db.execute("SELECT * FROM creator_addon_plans WHERE slug=? AND active=1", (a_slug,)).fetchone()
                if not a_plan:
                    raise HTTPException(422, "Gewähltes Creator-Zusatzpaket nicht gefunden.")
            rank = {"free": 0, "premium": 1, "vip": 2, "community_partner": 3}
            cur_m_rank = rank.get(str(ent.get("membership_slug") or "free"), 0)
            req_m_rank = rank.get(m_slug, 0)
            already_has_membership = req_m_rank <= cur_m_rank
            already_has_addon = a_slug in ent["addon_slugs"]
            m_offer_cents, _, _ = effective_offer_price_cents(dict(m_plan))
            a_offer_cents = effective_offer_price_cents(dict(a_plan))[0] if a_plan else 0
            membership_charge = 0 if already_has_membership else m_offer_cents
            addon_charge = 0 if (not a_plan or already_has_addon) else a_offer_cents
            total_cents = membership_charge + addon_charge
            if total_cents <= 0:
                raise HTTPException(422, "Diese Mitgliedschaft bzw. Kombination ist in deinem Konto bereits aktiv.")
            order_id = "PKG-" + secrets.token_hex(4).upper()
            stored_m_slug = m_slug if not already_has_membership else ""
            stored_a_slug = a_slug if (a_plan and not already_has_addon) else ""
            db.execute(
                """
                INSERT INTO user_package_orders (id, user_id, membership_slug, addon_slug, amount_cents, status)
                VALUES (?, ?, ?, ?, ?, 'pending')
                """,
                (order_id, user["id"], stored_m_slug, stored_a_slug, total_cents),
            )
        return RedirectResponse(prefix + "/memberships?tab=orders&order=" + order_id, status_code=303)

    @app.post("/admin/packages/orders/{order_id}/approve")
    def approve_package_order(order_id: str, request: Request):
        actor = require_admin_actor(request)
        with database() as db:
            ensure_package_tables(db)
            order = db.execute("SELECT * FROM user_package_orders WHERE id=?", (order_id,)).fetchone()
            if not order:
                raise HTTPException(404, "Bestellung nicht gefunden.")
            if order["status"] != "approved":
                uid = int(order["user_id"])
                m_slug = str(order["membership_slug"] or "")
                a_slug = str(order["addon_slug"] or "")
                if m_slug == "vip":
                    db.execute("UPDATE users SET is_vip=1, is_premium=1 WHERE id=?", (uid,))
                elif m_slug == "premium":
                    db.execute("UPDATE users SET is_premium=1 WHERE id=?", (uid,))
                elif m_slug == "community_partner":
                    db.execute("UPDATE users SET is_community_partner=1 WHERE id=?", (uid,))
                if a_slug:
                    activate_creator_addon(db, uid, a_slug)
                db.execute(
                    "UPDATE user_package_orders SET status='approved', approved_at=CURRENT_TIMESTAMP, approved_by=? WHERE id=?",
                    (actor["id"], order_id),
                )
                sync_membership_to_music(db, uid)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": f"Bestellung {order_id} freigeschaltet.", "reload": True})
        return RedirectResponse(prefix + "/admin?section=groups", status_code=303)

    @app.post("/admin/users/{user_id}/packages")
    def admin_assign_user_packages(
        user_id: int,
        request: Request,
        is_community_partner: int = Form(0),
        creator_addon_slug: str = Form(""),
    ):
        require_admin_actor(request)
        a_slug = creator_addon_slug.strip().lower()
        with database() as db:
            ensure_package_tables(db)
            if a_slug and not db.execute("SELECT 1 FROM creator_addon_plans WHERE slug=?", (a_slug,)).fetchone():
                raise HTTPException(422, "Unbekanntes Creator-Zusatzpaket.")
            db.execute(
                "UPDATE users SET is_community_partner=?, creator_addon_slug=? WHERE id=?",
                (1 if is_community_partner else 0, a_slug, user_id),
            )
            sync_membership_to_music(db, user_id)
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"ok": True, "message": "Paketzuteilung gespeichert."})
        return RedirectResponse(prefix + "/admin?section=users", status_code=303)

    @app.get("/internal/platform/membership-plans")
    def internal_membership_plans():
        """Öffentliche/interne Paket-Übersicht, damit SAL Music exakt dieselben dynamischen Pakete & Preise anzeigt."""
        with database() as db:
            ensure_package_tables(db)
            return JSONResponse(
                {
                    "plans": list_membership_plans(db, active_only=True),
                    "addons": list_creator_addons(db, active_only=True),
                },
                headers={"Cache-Control": "public, max-age=60"},
            )

    # --- Livestream Kontingent API (Live-Studio Anzeige & Heartbeat) ---
    @app.get("/api/live/{channel_id}/quota")
    def api_live_quota(channel_id: int, request: Request):
        user, channel = require_live_channel(request)
        if int(channel["id"]) != channel_id:
            raise HTTPException(403)
        is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())
        with database() as db:
            status = get_livestream_quota_status(db, int(user["id"]), force_admin=is_admin)
        return JSONResponse(status, headers={"Cache-Control": "no-store"})

    @app.post("/api/live/{channel_id}/quota/heartbeat")
    def api_live_quota_heartbeat(channel_id: int, request: Request, stop: int = Form(0)):
        user, channel = require_live_channel(request)
        if int(channel["id"]) != channel_id:
            raise HTTPException(403)
        is_admin = bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time())
        with database() as db:
            status = record_livestream_heartbeat(db, int(user["id"]), channel_id, stop=bool(stop))
            if is_admin:
                status = get_livestream_quota_status(db, int(user["id"]), force_admin=True)
        return JSONResponse(status, headers={"Cache-Control": "no-store"})
