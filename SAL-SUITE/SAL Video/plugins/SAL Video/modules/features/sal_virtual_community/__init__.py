"""SAL Virtual Community — Virtuelle Community-Mitglieder ohne KI (Profile, Textdatenbank, Livechat-Events & Auto-Rückzug)."""
import datetime as dt
import hashlib
import html
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

ASSET_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()
AVATAR_CACHE_DIR = DATA_DIR / "virtual_community_avatars"
BERLIN_TZ = ZoneInfo("Europe/Berlin")

FEATURE_META = {
    "id": "sal_virtual_community",
    "name": "SAL Virtual Community",
    "version": "1.2.0",
    "description": (
        "Verwaltet bis zu 100 öffentlich als 'Virtuelles Mitglied' gekennzeichnete Community-Profile ohne KI: "
        "kategorisierte Kommentar-Datenbank, reaktive Livechat-Ereignisse, Community-Beiträge, "
        "automatischer Rückzug bei steigender echter Aktivität sowie Admin-Steuerung."
    ),
    "route_prefixes": (
        "/admin/virtual-community",
        "/api/virtual-community",
        "/virtual-community/",
    ),
}

ADMIN_PATH = "/admin/virtual-community"

_ADMIN_SECTIONS = [
    ("general", "Allgemeine Einstellungen"),
    ("mail", "Mail Server"),
    ("users", "👥 Benutzer & Mitgliedschaften"),
    ("youtube", "YouTube-Schnittstelle"),
    ("channels", "Channel Verwaltung"),
    ("channel_list", "Kanalliste"),
    ("videos", "Videoliste"),
    ("movies", "🎬 SAL Movies"),
    ("statistics", "Video-Statistiken"),
    ("storage", "💾 Speicher & Komprimierung"),
    ("ads", "Werbekampagnen"),
    ("monetization", "🪙 SAL Coins & Nachweise"),
    ("modules", "🧩 Module & Plugins"),
]

_ADMIN_LAYOUT_CSS = (
    "<style>"
    ".layout main{min-width:0}"
    ".admin-layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}"
    ".admin-nav{background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:10px;position:sticky;top:80px}"
    ".admin-nav a{display:block;padding:11px 14px;border-radius:8px;color:#334155;font-weight:600;text-decoration:none}"
    ".admin-nav a.active,.admin-nav a:hover{background:#ffe8ee;color:#be123c}"
    ".admin-content{min-width:0;margin:0}"
    ".admin-content table{width:100%;border-collapse:collapse}"
    ".admin-content th,.admin-content td{text-align:left;padding:10px;border-bottom:1px solid #8884;vertical-align:top}"
    "@media(max-width:820px){.admin-layout{grid-template-columns:150px minmax(0,1fr);gap:14px}.admin-nav{padding:6px}.admin-nav a{padding:9px 8px;font-size:14px}}"
    "</style>"
)

FIRST_NAMES = [
    "Lukas", "Hannah", "Jonas", "Mia", "Leon", "Emma", "Tim", "Sophia", "Noah", "Lena",
    "Finn", "Clara", "Paul", "Marie", "Ben", "Amelie", "Moritz", "Leonie", "Jan", "Jule",
    "Niklas", "Maja", "David", "Frieda", "Maximilian", "Lina", "Julian", "Emilia", "Tobias", "Johanna",
    "Philipp", "Charlotte", "Felix", "Tessa", "Marcel", "Nora", "Dominik", "Annika", "Kevin", "Katharina",
]

STYLES = ["locker & freundlich", "kurz & direkt", "neugierig & fragend", "hilfsbereit & herzlich", "entspannt & humorvoll"]
CATEGORIES = ["Musik", "Gaming", "Technik", "Unterhaltung", "Livestream", "Talkshow", "Allgemein"]

# Vorbereitete Textdatenbank (ohne KI, kategorisiert)
COMMENT_BANK: Dict[str, List[str]] = {
    "Musik": [
        "Der Refrain gefällt mir richtig gut.",
        "Hat direkt einen Ohrwurm bei mir ausgelöst.",
        "Schöne Stimmung im Song, passt super zum Abend.",
        "Richtig starker Sound und sauber abgemischt.",
        "Höre ich mir gleich noch einmal in Ruhe an.",
        "Der Beat geht direkt nach vorne.",
        "Sehr ehrliche Lyrics, kommt gut rüber.",
        "Tolles Gefühl in den Strophen!",
    ],
    "Gaming": [
        "Das Spiel steht auch noch auf meiner Liste.",
        "Sauber gespielt an der Stelle!",
        "Wie findest du die Steuerung bisher?",
        "Sieht nach richtig viel Spielspaß aus.",
        "Spannende Szene, hätte ich so nicht erwartet.",
        "Gute Tipps, hilft beim Einstieg weiter.",
        "Atmosphäre im Spiel ist echt gelungen.",
        "Bin gespannt, wie es in der nächsten Folge weitergeht.",
    ],
    "Technik": [
        "Interessantes Thema, gerne mehr davon.",
        "Sauber erklärt, auch ohne Fachchinesisch verständlich.",
        "Läuft das Setup bei dir stabil im Dauerbetrieb?",
        "Solche Einblicke in die Technik schaue ich immer gerne.",
        "Guter Praxis-Tipp, speichere ich mir ab.",
        "Spannender Vergleich, danke für die Einordnung.",
        "Klingt nach einem soliden Workflow.",
        "Schön, mal zu sehen, wie es unter der Haube aussieht.",
    ],
    "Unterhaltung": [
        "Freue mich schon auf den nächsten Teil.",
        "Sehr kurzweilig, vergeht wie im Flug.",
        "Musste an ein paar Stellen echt schmunzeln.",
        "Schöne Mischung aus Lockerheit und Tiefe.",
        "Genau das Richtige zum Abschalten.",
        "Super unterhaltsam gemacht!",
        "Bleibt bis zum Schluss spannend.",
        "Danke für die gute Unterhaltung!",
    ],
    "Livestream": [
        "Guten Abend zusammen 👋",
        "Schön, live dabei zu sein!",
        "Ton und Bild kommen sauber an.",
        "Grüße in die Runde im Chat!",
        "Bin gespannt, was heute alles passiert.",
        "Schöne Atmosphäre hier im Stream.",
    ],
    "Talkshow": [
        "Was denkt ihr über dieses Thema?",
        "Spannender Punkt, darüber lässt sich gut diskutieren.",
        "Ich sehe das ähnlich, auch wenn es verschiedene Seiten gibt.",
        "Gute Frage in die Runde!",
        "Bringt nochmal eine neue Perspektive rein.",
        "Wie seht ihr das im Chat?",
    ],
    "Allgemein": [
        "Danke fürs Hochladen!",
        "Schön, dass du dir die Zeit nimmst.",
        "Viele Grüße aus der Community!",
        "Immer wieder gerne hier.",
        "Starke Arbeit, weiter so!",
        "Freut mich, wenn es läuft.",
    ],
}

EVENT_TEMPLATES: Dict[str, List[str]] = {
    "stream_start": [
        "Guten Abend zusammen 👋 Schön, dass der Livestream startet!",
        "Moin in die Runde! Bin gespannt auf den heutigen Stream.",
        "Hallo zusammen, pünktlich zum Start dabei!",
    ],
    "guest_join": [
        "Herzlich willkommen an den Gast im Stream!",
        "Schön, dass ein Gast zugeschaltet ist 👋",
        "Spannend, bin gespannt auf das Gespräch!",
    ],
    "call_start": [
        "Hallo an den Gesprächspartner in der Leitung!",
        "Spannender Anruf — bin gespannt aufs Thema!",
        "Willkommen in der Runde am Telefon!",
    ],
    "poll_start": [
        "Abstimmung läuft — habe direkt mitgemacht!",
        "Gute Umfrage, bin auf das Ergebnis gespannt.",
        "Alle abstimmen nicht vergessen 📊",
    ],
    "moderator_question": [
        "Spannende Frage — was meint ihr im Chat dazu?",
        "Ich finde, da gibt es gute Argumente auf beiden Seiten.",
        "Gute Frage, würde mich auch interessieren, wie andere das sehen.",
    ],
    "stream_end": [
        "Vielen Dank für den schönen Stream und bis zum nächsten Mal 👋",
        "Hat Spaß gemacht — kommt gut in den Abend!",
        "Danke für die Zeit, bis bald!",
    ],
}

_BG_LOCK = threading.Lock()
_BG_STARTED = False
_WORKER_STATE: Dict[str, Any] = {
    "running": False,
    "busy": False,
    "last_tick_ts": 0.0,
    "next_tick_ts": 0.0,
    "last_status": "Bereit",
    "ticks_total": 0,
}


def _is_plugin_enabled(database) -> bool:
    try:
        from module_manager import is_module_enabled
        with database() as db:
            return bool(is_module_enabled(db, FEATURE_META["id"]))
    except Exception:
        return True


def _require_admin(request: Request, current):
    user = current(request)
    if not user or request.session.get("impersonator_id"):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    if not bool(user["is_admin"] or request.session.get("admin_until", 0) > time.time()):
        raise HTTPException(403, "Keine Admin-Berechtigung.")
    return user


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_virtual_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            username TEXT NOT NULL UNIQUE,
            avatar_file TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            interests TEXT NOT NULL DEFAULT '',
            style TEXT NOT NULL DEFAULT 'locker & freundlich',
            active_hours TEXT NOT NULL DEFAULT '18:00-23:00',
            frequency TEXT NOT NULL DEFAULT 'mittel',
            preferred_channels TEXT NOT NULL DEFAULT '',
            comments_today INTEGER NOT NULL DEFAULT 0,
            last_reset_date TEXT NOT NULL DEFAULT '',
            last_active_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_virtual_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id INTEGER NOT NULL,
            author_title TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_virtual_activity_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL DEFAULT 'info',
            source TEXT NOT NULL DEFAULT 'auto',
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )



def _safe_rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass




def _ensure_virtual_user_id(db, member: Dict[str, Any]) -> Optional[int]:
    """Legt für ein virtuelles Mitglied ein eigenes Profil in 'users' an (falls noch nicht vorhanden)."""
    uname = str(member["username"]).strip()
    if not uname:
        return None
    try:
        row = db.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone()
        if row:
            return int(row["id"])
    except Exception:
        _safe_rollback(db)

    now_str = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    email = f"{uname}@virtual.sal.local"
    pw_hash = "!virtual_account_no_login!"

    for sql_ins, params in (
        (
            "INSERT INTO users (username, email, password_hash, status, is_admin, created_at) VALUES (?, ?, ?, 'active', 0, ?)",
            (uname, email, pw_hash, now_str),
        ),
        (
            "INSERT INTO users (username, email, password_hash, status, is_admin) VALUES (?, ?, ?, 'active', 0)",
            (uname, email, pw_hash),
        ),
        (
            "INSERT INTO users (username, password_hash, status, is_admin) VALUES (?, ?, 'active', 0)",
            (uname, pw_hash),
        ),
        (
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (uname, pw_hash),
        ),
    ):
        try:
            db.execute(sql_ins, params)
            row = db.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone()
            if row:
                return int(row["id"])
        except Exception:
            _safe_rollback(db)
            continue
    return None


def _purge_virtual_activity(db) -> Dict[str, int]:
    """Löscht alle virtuellen Kommentare, Likes/Dislikes und Beiträge in einem Rutsch."""
    _ensure_tables(db)
    deleted_comments = 0
    deleted_likes = 0
    deleted_posts = 0

    virt_uids: List[int] = []
    try:
        rows = db.execute("SELECT id FROM users WHERE username LIKE 'virt_%'").fetchall()
        virt_uids = [int(r["id"]) for r in rows]
    except Exception:
        _safe_rollback(db)

    # 1. Alte Kommentare mit [Name (@virt_...)]-Präfix löschen
    for tbl, col in (("video_comments", "body"), ("video_comments", "content"), ("comments", "body"), ("comments", "content")):
        try:
            cur = db.execute(f"DELETE FROM {tbl} WHERE {col} LIKE '[%(@virt_%)]%'")
            if getattr(cur, "rowcount", 0) and cur.rowcount > 0:
                deleted_comments += int(cur.rowcount)
        except Exception:
            _safe_rollback(db)

    # 2. Kommentare & Likes von virtuellen user_ids löschen
    if virt_uids:
        placeholders = ",".join("?" for _ in virt_uids)
        uid_tuple = tuple(virt_uids)
        for tbl in ("video_comments", "comments"):
            try:
                cur = db.execute(f"DELETE FROM {tbl} WHERE user_id IN ({placeholders})", uid_tuple)
                if getattr(cur, "rowcount", 0) and cur.rowcount > 0:
                    deleted_comments += int(cur.rowcount)
            except Exception:
                _safe_rollback(db)

        for tbl in ("video_likes", "comment_likes", "video_reactions", "likes", "reactions"):
            try:
                cur = db.execute(f"DELETE FROM {tbl} WHERE user_id IN ({placeholders})", uid_tuple)
                if getattr(cur, "rowcount", 0) and cur.rowcount > 0:
                    deleted_likes += int(cur.rowcount)
            except Exception:
                _safe_rollback(db)

    # 3. Virtuelle Community-Beiträge löschen & Tageszähler zurücksetzen
    try:
        cur = db.execute("DELETE FROM sal_virtual_posts")
        if getattr(cur, "rowcount", 0) and cur.rowcount > 0:
            deleted_posts += int(cur.rowcount)
    except Exception:
        _safe_rollback(db)

    try:
        db.execute("UPDATE sal_virtual_members SET comments_today = 0, last_active_at = ''")
    except Exception:
        _safe_rollback(db)

    return {
        "deleted_comments": deleted_comments,
        "deleted_likes": deleted_likes,
        "deleted_posts": deleted_posts,
    }


def _log_activity(db, level: str, source: str, message: str) -> None:
    try:
        _ensure_tables(db)
        now_str = dt.datetime.now(BERLIN_TZ).strftime("%d.%m.%Y %H:%M:%S")
        db.execute(
            "INSERT INTO sal_virtual_activity_log (level, source, message, created_at) VALUES (?, ?, ?, ?)",
            (level[:10], source[:16], message[:500], now_str),
        )
        db.execute(
            "DELETE FROM sal_virtual_activity_log WHERE id NOT IN ("
            "SELECT id FROM sal_virtual_activity_log ORDER BY id DESC LIMIT 120)"
        )
    except Exception:
        _safe_rollback(db)


def _get_config(db) -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "member_count": 100,
        "max_concurrent": 10,
        "max_comments_per_day": 20,
        "poll_interval_sec": 60,
        "profiles_enabled": True,
        "video_comments_enabled": True,
        "livechat_enabled": True,
        "posts_enabled": False,
        "questions_enabled": False,
        "auto_scale_down": True,
    }
    try:
        row = db.execute("SELECT value FROM video_settings WHERE key = 'sal_virtual_community_cfg'").fetchone()
        if row and row["value"]:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                defaults.update(parsed)
    except Exception:
        pass
    defaults["member_count"] = max(1, min(100, int(defaults.get("member_count", 100))))
    defaults["max_concurrent"] = max(1, min(100, int(defaults.get("max_concurrent", 10))))
    defaults["max_comments_per_day"] = max(1, min(500, int(defaults.get("max_comments_per_day", 20))))
    defaults["poll_interval_sec"] = int(defaults.get("poll_interval_sec", 60)) if int(defaults.get("poll_interval_sec", 60)) in (30, 60, 120, 300) else 60
    for k in ("profiles_enabled", "video_comments_enabled", "livechat_enabled", "posts_enabled", "questions_enabled", "auto_scale_down"):
        defaults[k] = bool(defaults.get(k, False))
    return defaults


def _save_config(db, cfg: Dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO video_settings (key, value) VALUES ('sal_virtual_community_cfg', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(cfg, ensure_ascii=False),),
    )


def _generate_local_svg_avatar(index: int, first_name: str, handle: str) -> str:
    """Erzeugt einmalig lokal auf dem Disk-Speicher ein fiktives SVG-Profilbild (ohne KI)."""
    AVATAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"vc_{index:03d}.svg"
    fpath = AVATAR_CACHE_DIR / fname
    if fpath.is_file():
        return fname
    palettes = [
        ("#1e3a8a", "#3b82f6"),
        ("#065f46", "#10b981"),
        ("#7c2d12", "#f97316"),
        ("#4c1d95", "#8b5cf6"),
        ("#831843", "#ec4899"),
        ("#0f766e", "#14b8a6"),
    ]
    c1, c2 = palettes[index % len(palettes)]
    initials = (first_name[:1] + handle[-1:]).upper() or "VC"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{c1}"/><stop offset="100%" stop-color="{c2}"/>'
        f'</linearGradient></defs>'
        f'<rect width="96" height="96" rx="48" fill="url(#g)"/>'
        f'<circle cx="48" cy="36" r="16" fill="rgba(255,255,255,0.22)"/>'
        f'<text x="48" y="56" text-anchor="middle" fill="#ffffff" font-family="system-ui,sans-serif" font-size="28" font-weight="800">{html.escape(initials)}</text>'
        f'</svg>'
    )
    fpath.write_text(svg, encoding="utf-8")
    return fname


def _seed_virtual_members(db, target_count: int = 100) -> None:
    _ensure_tables(db)
    row = db.execute("SELECT COUNT(*) AS cnt FROM sal_virtual_members").fetchone()
    existing = int(row["cnt"] if hasattr(row, "keys") else row[0])
    if existing >= target_count:
        return

    channels = db.execute("SELECT name FROM channels ORDER BY id ASC LIMIT 20").fetchall()
    ch_names = [str(r["name"]) for r in channels if r["name"]]

    today_str = dt.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d")
    for idx in range(existing + 1, target_count + 1):
        fn = FIRST_NAMES[(idx - 1) % len(FIRST_NAMES)]
        handle = f"virt_{fn.lower()}_{idx:02d}"
        av_file = _generate_local_svg_avatar(idx, fn, handle)
        cat1 = CATEGORIES[idx % len(CATEGORIES)]
        cat2 = CATEGORIES[(idx * 3) % len(CATEGORIES)]
        interests = f"{cat1}, {cat2}"
        style = STYLES[idx % len(STYLES)]
        start_h = 16 + (idx % 5)
        end_h = min(23, start_h + 4)
        active_hours = f"{start_h:02d}:00-{end_h:02d}:00"
        freq = ("hoch" if idx % 3 == 0 else ("mittel" if idx % 2 == 0 else "niedrig"))
        pref_ch = ", ".join(ch_names[:2]) if ch_names else "Community"
        bio = f"Virtuelles Community-Mitglied ({fn}) · Interessiert an {interests} · Stil: {style}."
        db.execute(
            """INSERT OR IGNORE INTO sal_virtual_members
               (first_name, username, avatar_file, bio, interests, style, active_hours, frequency, preferred_channels, comments_today, last_reset_date, last_active_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, '')""",
            (fn, handle, av_file, bio, interests, style, active_hours, freq, pref_ch, today_str),
        )


def _activity_factor(active_real_users: int, auto_scale_down: bool) -> float:
    """Automatischer Rückzug bei steigender echter Aktivität (0->100%, 10->75%, 25->50%, 50->25%, 100+->0%)."""
    if not auto_scale_down:
        return 1.0
    if active_real_users >= 100:
        return 0.0
    if active_real_users >= 50:
        return 0.25
    if active_real_users >= 25:
        return 0.50
    if active_real_users >= 10:
        return 0.75
    return 1.0


def _count_active_real_users(db) -> int:
    try:
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        row = db.execute("SELECT COUNT(*) AS cnt FROM users WHERE status = 'active' AND last_seen >= ?", (cutoff,)).fetchone()
        if row:
            return int(row["cnt"] if hasattr(row, "keys") else row[0])
    except Exception:
        _safe_rollback(db)
    return 0


def _pick_comment_without_ai(title: str, tags_text: str) -> str:
    hay = f"{title} {tags_text}".lower()
    matched_cat = "Allgemein"
    keyword_map = {
        "Musik": ("song", "musik", "beat", " refrain", "album", "track", "remix", "pop", "rap"),
        "Gaming": ("game", "gaming", "spiel", "zocken", "level", "quest", "boss", "let's play"),
        "Technik": ("linux", "server", "docker", "python", "code", "hardware", "setup", "technik", "netzwerk"),
        "Livestream": ("live", "stream", "on air", "hotline"),
        "Talkshow": ("talk", "diskussion", "frage", "meinung", "runde"),
    }
    for cat, kws in keyword_map.items():
        if any(kw in hay for kw in kws):
            matched_cat = cat
            break
    pool = COMMENT_BANK.get(matched_cat) or COMMENT_BANK["Allgemein"]
    return random.choice(pool)


def _maybe_run_background_tick(db, manual: bool = False, action: str = "comment") -> Dict[str, Any]:
    src = "manuell" if manual else "auto"
    _WORKER_STATE["busy"] = True
    try:
        cfg = _get_config(db)
        if not cfg.get("profiles_enabled") and not manual:
            msg = "Übersprungen: Virtuelle Profile sind in den Einstellungen deaktiviert."
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "warn", src, msg)
            return {"ok": False, "message": msg}

        _seed_virtual_members(db, int(cfg["member_count"]))

        now_dt = dt.datetime.now(BERLIN_TZ)
        today_str = now_dt.strftime("%Y-%m-%d")
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        db.execute(
            "UPDATE sal_virtual_members SET comments_today = 0, last_reset_date = ? WHERE last_reset_date != ?",
            (today_str, today_str),
        )

        real_users = _count_active_real_users(db)
        scale = _activity_factor(real_users, cfg.get("auto_scale_down", True))
        if scale <= 0.0 and not manual:
            msg = f"Pausiert: Aktivitätsfaktor 0% ({real_users} echte Nutzer aktiv)."
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "info", src, msg)
            return {"ok": False, "message": msg}

        effective_daily_cap = max(1, int(round(int(cfg["max_comments_per_day"]) * max(scale, 1.0 if manual else scale))))
        effective_concurrent = max(1, int(round(int(cfg["max_concurrent"]) * max(scale, 1.0 if manual else scale))))

        if action == "post":
            if not cfg.get("posts_enabled") and not manual:
                msg = "Übersprungen: Community-Beiträge sind deaktiviert."
                _WORKER_STATE["last_status"] = msg
                _log_activity(db, "warn", src, msg)
                return {"ok": False, "message": msg}
            m_row = db.execute(
                "SELECT id, first_name, username FROM sal_virtual_members WHERE id <= ? ORDER BY RANDOM() LIMIT 1",
                (int(cfg["member_count"]),),
            ).fetchone()
            if not m_row:
                msg = "Kein virtuelles Profil verfügbar."
                _WORKER_STATE["last_status"] = msg
                _log_activity(db, "err", src, msg)
                return {"ok": False, "message": msg}
            cat = random.choice(list(COMMENT_BANK.keys()))
            body_txt = random.choice(COMMENT_BANK[cat])
            author_title = f"{m_row['first_name']} (@{m_row['username']})"
            db.execute(
                "INSERT INTO sal_virtual_posts (member_id, author_title, body, created_at) VALUES (?, ?, ?, ?)",
                (int(m_row["id"]), author_title, body_txt, now_str),
            )
            db.execute("UPDATE sal_virtual_members SET last_active_at = ? WHERE id = ?", (now_str, int(m_row["id"])))
            msg = f"Community-Beitrag von {author_title} veröffentlicht: „{body_txt}“"
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "ok", src, msg)
            return {"ok": True, "message": msg}

        if not cfg.get("video_comments_enabled") and not manual:
            msg = "Übersprungen: Videokommentare sind in den Einstellungen deaktiviert."
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "warn", src, msg)
            return {"ok": False, "message": msg}

        vrow = []
        last_v_err = ""
        for sql_v in (
            """SELECT v.id, v.title, v.tags, c.user_id
               FROM videos v JOIN channels c ON c.id = v.channel_id
               WHERE v.visibility = 'public' AND COALESCE(v.is_short, 0) = 0
               ORDER BY v.created_at DESC LIMIT 15""",
            """SELECT v.id, v.title, '' AS tags, c.user_id
               FROM videos v JOIN channels c ON c.id = v.channel_id
               WHERE v.visibility = 'public'
               ORDER BY v.created_at DESC LIMIT 15""",
            """SELECT v.id, v.title, '' AS tags, 0 AS user_id
               FROM videos v
               ORDER BY v.created_at DESC LIMIT 15""",
        ):
            try:
                vrow = db.execute(sql_v).fetchall()
                if vrow:
                    break
            except Exception as exc:
                _safe_rollback(db)
                last_v_err = str(exc)
                continue

        if not vrow:
            msg = f"Keine öffentlichen Videos gefunden.{(' Fehler: ' + last_v_err) if last_v_err else ''}"
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "warn", src, msg)
            return {"ok": False, "message": msg}

        candidates = db.execute(
            """SELECT id, first_name, username, comments_today
               FROM sal_virtual_members
               WHERE id <= ? AND comments_today < ?
               ORDER BY comments_today ASC, RANDOM()
               LIMIT ?""",
            (int(cfg["member_count"]), effective_daily_cap, effective_concurrent),
        ).fetchall()
        if not candidates:
            msg = f"Tageslimit ({effective_daily_cap}/Tag) für alle {cfg['member_count']} Profile erreicht."
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "info", src, msg)
            return {"ok": False, "message": msg}

        member = candidates[0]
        chosen_vid = random.choice(vrow)
        vid_id = str(chosen_vid["id"])
        vid_title = str(chosen_vid["title"] or vid_id)
        comment_txt = _pick_comment_without_ai(vid_title, str(chosen_vid["tags"] or ""))

        # Eigenes Benutzerprofil in 'users' für das virtuelle Mitglied verwenden (kein SAL-Admin-Account!)
        author_uid = _ensure_virtual_user_id(db, dict(member))
        display_author = f"{member['first_name']} (@{member['username']})"
        if author_uid is not None:
            full_body = comment_txt
        else:
            # Absoluter Notfall-Fallback, falls 'users' weitere Pflichtspalten hat
            u_row = None
            try:
                u_row = db.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
            except Exception:
                _safe_rollback(db)
            if not u_row:
                msg = "Abbruch: Virtuelles Benutzerprofil konnte nicht angelegt werden."
                _WORKER_STATE["last_status"] = msg
                _log_activity(db, "err", src, msg)
                return {"ok": False, "message": msg}
            author_uid = int(u_row["id"])
            full_body = comment_txt

        inserted = False
        insert_errors: List[str] = []
        for ins_sql, ins_params in (
            ("INSERT INTO video_comments (video_id, user_id, body, created_at) VALUES (?, ?, ?, ?)", (vid_id, author_uid, full_body, now_str)),
            ("INSERT INTO video_comments (video_id, user_id, content, created_at) VALUES (?, ?, ?, ?)", (vid_id, author_uid, full_body, now_str)),
            ("INSERT INTO comments (video_id, user_id, body, created_at) VALUES (?, ?, ?, ?)", (vid_id, author_uid, full_body, now_str)),
            ("INSERT INTO comments (video_id, user_id, content, created_at) VALUES (?, ?, ?, ?)", (vid_id, author_uid, full_body, now_str)),
        ):
            try:
                db.execute(ins_sql, ins_params)
                inserted = True
                break
            except Exception as exc:
                _safe_rollback(db)
                insert_errors.append(str(exc))
                continue

        if inserted:
            db.execute(
                "UPDATE sal_virtual_members SET comments_today = comments_today + 1, last_active_at = ? WHERE id = ?",
                (now_str, int(member["id"])),
            )
            msg = f"Kommentar von {display_author} unter „{vid_title[:60]}“: „{comment_txt}“"
            _WORKER_STATE["last_status"] = msg
            _log_activity(db, "ok", src, msg)
            return {"ok": True, "message": msg}

        err_summary = " | ".join(insert_errors[:2])
        msg = f"Kommentar konnte nicht gespeichert werden (DB-Schema): {err_summary}"
        _WORKER_STATE["last_status"] = msg
        _log_activity(db, "err", src, msg)
        return {"ok": False, "message": msg}
    finally:
        _WORKER_STATE["busy"] = False
        _WORKER_STATE["last_tick_ts"] = time.time()
        _WORKER_STATE["ticks_total"] = int(_WORKER_STATE.get("ticks_total", 0)) + 1


def _render_admin_shell(database, prefix: str, content_html: str) -> str:
    disabled_secs = set()
    try:
        from module_manager import get_disabled_admin_sections
        with database() as db:
            disabled_secs = get_disabled_admin_sections(db)
    except Exception:
        pass
    links = [
        f'<a href="{html.escape(prefix, quote=True)}/admin?section={key}">{html.escape(label)}</a>'
        for key, label in _ADMIN_SECTIONS
        if key not in disabled_secs
    ]
    links.append(f'<a href="{html.escape(prefix + ADMIN_PATH, quote=True)}" class="active">👥 Virtual Community</a>')
    return (
        _ADMIN_LAYOUT_CSS
        + '<div class="admin-layout">'
        + '<nav class="admin-nav" aria-label="Admin-Menü">'
        + "".join(links)
        + '</nav>'
        + '<div class="card admin-content" id="admin-content">'
        + content_html
        + '</div></div>'
    )


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/virtual-community/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str, is_admin_route: bool) -> str:
    if is_admin_route:
        target_href = f"{prefix}{ADMIN_PATH}"
        if target_href not in html_text:
            link = f'<a href="{html.escape(target_href, quote=True)}">👥 Virtual Community</a>'
            html_text = re.sub(
                r'(<nav\s+class="admin-nav"[^>]*>.*?)(</nav>)',
                lambda m: m.group(1) + link + m.group(2),
                html_text,
                count=1,
                flags=re.DOTALL,
            )
    if "/virtual-community/virtualcommunity.js" not in html_text:
        tags = (
            f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/virtual-community/virtualcommunity.css?v=1.2.0">'
            f'<script src="{html.escape(prefix, quote=True)}/virtual-community/virtualcommunity.js?v=1.2.0" defer></script>'
        )
        if "</body>" in html_text:
            html_text = html_text.replace("</body>", tags + "</body>", 1)
        else:
            html_text += tags
    return html_text


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_tables(db)
            cfg = _get_config(db)
            _seed_virtual_members(db, int(cfg["member_count"]))
    except Exception:
        pass

    global _BG_STARTED
    with _BG_LOCK:
        if not _BG_STARTED:
            _BG_STARTED = True

            def bg_loop():
                _WORKER_STATE["running"] = True
                while True:
                    sleep_sec = 60
                    try:
                        if _is_plugin_enabled(database):
                            with database() as db:
                                cfg_cur = _get_config(db)
                                sleep_sec = int(cfg_cur.get("poll_interval_sec", 60))
                                _maybe_run_background_tick(db, manual=False, action="comment")
                        else:
                            _WORKER_STATE["last_status"] = "Plugin deaktiviert"
                    except Exception as exc:
                        _WORKER_STATE["last_status"] = f"Worker-Fehler: {exc}"
                    wait_for = max(15, sleep_sec)
                    _WORKER_STATE["next_tick_ts"] = time.time() + wait_for
                    time.sleep(wait_for)

            threading.Thread(target=bg_loop, name="sal-virtual-community-bg", daemon=True).start()



    @router.get("/virtual-community/avatars/{filename}")
    def vc_avatar_file(filename: str):
        if not re.fullmatch(r"vc_\d{3}\.svg", filename):
            raise HTTPException(404)
        fpath = (AVATAR_CACHE_DIR / filename).resolve()
        if AVATAR_CACHE_DIR.resolve() not in fpath.parents or not fpath.is_file():
            raise HTTPException(404)
        return Response(content=fpath.read_text(encoding="utf-8"), media_type="image/svg+xml; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/virtual-community/virtualcommunity.css")
    def vc_css_asset():
        f = ASSET_DIR / "virtualcommunity.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/virtual-community/virtualcommunity.js")
    def vc_js_asset():
        f = ASSET_DIR / "virtualcommunity.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/virtual-community/tick")
    def api_vc_tick(video_id: str = "", channel_id: str = "", home: str = ""):
        with database() as db:
            _ensure_tables(db)
            cfg = _get_config(db)
            if not cfg.get("profiles_enabled"):
                return JSONResponse({"ok": True, "virtual_names": [], "posts": []})
            rows = db.execute(
                "SELECT first_name, username, avatar_file FROM sal_virtual_members WHERE id <= ?",
                (int(cfg["member_count"]),),
            ).fetchall()
            v_names = []
            members_out = []
            for r in rows:
                v_names.append(f"{r['first_name']} (@{r['username']})")
                v_names.append(str(r["username"]))
                v_names.append(str(r["first_name"]))
                members_out.append({
                    "first_name": str(r["first_name"]),
                    "username": str(r["username"]),
                    "avatar_file": str(r["avatar_file"] or ""),
                })

            posts = []
            if cfg.get("posts_enabled") and home == "1":
                prows = db.execute(
                    "SELECT id, author_title, body, created_at FROM sal_virtual_posts ORDER BY id DESC LIMIT 5"
                ).fetchall()
                posts = [dict(p) for p in prows]

        return JSONResponse({"ok": True, "virtual_names": v_names, "members": members_out, "posts": posts}, headers={"Cache-Control": "no-store"})

    @router.post("/api/virtual-community/event")
    def api_vc_event(event_type: str, context_label: str = ""):
        """Reagiert auf interne Livestream-Ereignisse ohne Videostream-Abruf."""
        with database() as db:
            _ensure_tables(db)
            cfg = _get_config(db)
            if not cfg.get("profiles_enabled") or not cfg.get("livechat_enabled"):
                return JSONResponse({"ok": True, "message": ""})
            if event_type == "moderator_question" and not cfg.get("questions_enabled"):
                return JSONResponse({"ok": True, "message": ""})
            real_users = _count_active_real_users(db)
            if _activity_factor(real_users, cfg.get("auto_scale_down", True)) <= 0.0:
                return JSONResponse({"ok": True, "message": ""})
            member = db.execute(
                "SELECT first_name, username FROM sal_virtual_members WHERE id <= ? ORDER BY RANDOM() LIMIT 1",
                (int(cfg["member_count"]),),
            ).fetchone()
        if not member:
            return JSONResponse({"ok": True, "message": ""})
        pool = EVENT_TEMPLATES.get(event_type) or EVENT_TEMPLATES["stream_start"]
        msg = random.choice(pool)
        if context_label:
            msg = f"{msg} ({context_label[:40]})"
        return JSONResponse({"ok": True, "author": f"{member['first_name']} (@{member['username']})", "message": msg})

    @router.get("/api/virtual-community/monitor")
    def api_vc_monitor(request: Request):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            logs = db.execute(
                "SELECT id, level, source, message, created_at FROM sal_virtual_activity_log ORDER BY id DESC LIMIT 40"
            ).fetchall()
            tot_row = db.execute("SELECT COALESCE(SUM(comments_today), 0) AS s FROM sal_virtual_members").fetchone()
            comments_today = int(tot_row["s"] if tot_row else 0)
            posts_row = db.execute("SELECT COUNT(*) AS c FROM sal_virtual_posts").fetchone()
            posts_total = int(posts_row["c"] if posts_row else 0)
        now_ts = time.time()
        next_in = max(0, int(round(float(_WORKER_STATE.get("next_tick_ts", 0)) - now_ts))) if _WORKER_STATE.get("next_tick_ts") else 0
        last_ts = float(_WORKER_STATE.get("last_tick_ts", 0))
        last_str = dt.datetime.fromtimestamp(last_ts, BERLIN_TZ).strftime("%H:%M:%S") if last_ts > 0 else "Noch kein Lauf"
        return JSONResponse(
            {
                "ok": True,
                "running": bool(_WORKER_STATE.get("running")),
                "busy": bool(_WORKER_STATE.get("busy")),
                "last_tick": last_str,
                "next_in_sec": next_in,
                "ticks_total": int(_WORKER_STATE.get("ticks_total", 0)),
                "last_status": str(_WORKER_STATE.get("last_status", "Bereit")),
                "comments_today": comments_today,
                "posts_total": posts_total,
                "logs": [dict(r) for r in logs],
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post(ADMIN_PATH + "/run-now")
    def admin_vc_run_now(request: Request, action: str = Form("comment"), ajax: str = Form("")):
        _require_admin(request, current)
        act = action if action in ("comment", "post") else "comment"
        with database() as db:
            _ensure_tables(db)
            res = _maybe_run_background_tick(db, manual=True, action=act)
        if ajax == "1":
            return JSONResponse(res, headers={"Cache-Control": "no-store"})
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": res["message"]}), status_code=303)

    @router.post(ADMIN_PATH + "/clear-log")
    def admin_vc_clear_log(request: Request):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            db.execute("DELETE FROM sal_virtual_activity_log")
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Aktivitätsprotokoll geleert."}), status_code=303)

    @router.post(ADMIN_PATH + "/purge-all")
    def admin_vc_purge_all(request: Request):
        _require_admin(request, current)
        with database() as db:
            res = _purge_virtual_activity(db)
            summary = (
                f"Bereinigt: {res['deleted_comments']} Kommentar(e), "
                f"{res['deleted_likes']} Like(s)/Reaktion(en) und {res['deleted_posts']} Beitrag/Beiträge gelöscht."
            )
            _WORKER_STATE["last_status"] = summary
            _log_activity(db, "warn", "manuell", summary)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": summary}), status_code=303)

    @router.get(ADMIN_PATH)
    def admin_vc_page(request: Request, msg: str = ""):
        user = _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            cfg = _get_config(db)
            _seed_virtual_members(db, int(cfg["member_count"]))
            members = db.execute(
                "SELECT * FROM sal_virtual_members WHERE id <= ? ORDER BY id ASC LIMIT 25",
                (int(cfg["member_count"]),),
            ).fetchall()
            real_users = _count_active_real_users(db)

        scale_pct = int(round(_activity_factor(real_users, cfg["auto_scale_down"]) * 100))

        def chk(key, label):
            checked = "checked" if cfg.get(key) else ""
            return f'<label style="display:flex;align-items:center;gap:8px;margin:6px 0;font-size:13.5px"><input type="checkbox" name="{key}" value="1" {checked} style="width:auto"> {html.escape(label)}</label>'

        def interval_opt(val, lbl):
            sel = "selected" if int(cfg.get("poll_interval_sec", 60)) == val else ""
            return f'<option value="{val}" {sel}>{html.escape(lbl)}</option>'

        member_rows = "".join(
            f"""<tr>
              <td><span class="sal-vc-mini-av"><img src="{prefix}/virtual-community/avatars/{html.escape(str(m['avatar_file']))}" alt=""></span><strong>{html.escape(str(m['first_name']))}</strong> (@{html.escape(str(m['username']))})</td>
              <td>{html.escape(str(m['interests']))}</td>
              <td>{html.escape(str(m['style']))}</td>
              <td>{html.escape(str(m['active_hours']))} · {html.escape(str(m['frequency']))}</td>
              <td>{int(m['comments_today'])}</td>
            </tr>"""
            for m in members
        )

        banner = (
            f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:14px;font-weight:600">{html.escape(msg)}</div>'
            if msg else ""
        )

        content = f"""
        <div>
          {banner}
          <h2 style="margin-top:0">👥 SAL Virtual Community (Ohne KI)</h2>
          <p style="color:#64748b;margin-top:4px">
            Echte Nutzer aktuell (15 Min.): <strong>{real_users}</strong> · Aktiver Aktivitätsfaktor: <strong>{scale_pct}%</strong> · Alle virtuellen Profile sind öffentlich als <em>Virtuelles Mitglied</em> gekennzeichnet.
          </p>

          <div class="sal-vc-monitor" id="sal-vc-monitor">
            <div class="sal-vc-monitor-head">
              <div>
                <strong style="font-size:15px">📡 Live-Beobachtung &amp; Manueller Start</strong>
                <div id="sal-vc-last-status" style="font-size:12px;color:#94a3b8;margin-top:2px">Lade Status …</div>
              </div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
                <button type="button" id="sal-vc-run-comment" style="background:#16a34a;color:#fff;border:none;border-radius:8px;padding:8px 14px;font-weight:700;cursor:pointer">▶ Jetzt Kommentar auslösen</button>
                <button type="button" id="sal-vc-run-post" style="background:#2563eb;color:#fff;border:none;border-radius:8px;padding:8px 14px;font-weight:700;cursor:pointer">📝 Jetzt Beitrag posten</button>
                <form method="post" action="{prefix}{ADMIN_PATH}/clear-log" style="margin:0">
                  <button type="submit" style="background:#334155;color:#e2e8f0;border:none;border-radius:8px;padding:8px 12px;font-weight:700;cursor:pointer">🧹 Log leeren</button>
                </form>
                <form method="post" action="{prefix}{ADMIN_PATH}/purge-all" style="margin:0" onsubmit="return confirm('Wirklich ALLE virtuellen Kommentare, Likes und Beiträge dauerhaft löschen?');">
                  <button type="submit" style="background:#dc2626;color:#fff;border:none;border-radius:8px;padding:8px 12px;font-weight:700;cursor:pointer">🗑 Alle Kommentare &amp; Likes löschen</button>
                </form>
              </div>
            </div>

            <div class="sal-vc-stats-grid">
              <div class="sal-vc-stat"><span>Hintergrund-Worker</span><strong id="sal-vc-st-worker">—</strong></div>
              <div class="sal-vc-stat"><span>Letzter Lauf</span><strong id="sal-vc-st-last">—</strong></div>
              <div class="sal-vc-stat"><span>Nächster Auto-Lauf</span><strong id="sal-vc-st-next">—</strong></div>
              <div class="sal-vc-stat"><span>Kommentare heute</span><strong id="sal-vc-st-today">—</strong></div>
              <div class="sal-vc-stat"><span>Beiträge gesamt</span><strong id="sal-vc-st-posts">—</strong></div>
            </div>

            <div class="sal-vc-log-box" id="sal-vc-log-box">
              <div style="color:#64748b">Lade Live-Protokoll …</div>
            </div>
          </div>

          <script>
          (() => {{
            const prefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
            const logBox = document.getElementById('sal-vc-log-box');
            const stWorker = document.getElementById('sal-vc-st-worker');
            const stLast = document.getElementById('sal-vc-st-last');
            const stNext = document.getElementById('sal-vc-st-next');
            const stToday = document.getElementById('sal-vc-st-today');
            const stPosts = document.getElementById('sal-vc-st-posts');
            const stMsg = document.getElementById('sal-vc-last-status');
            let nextSec = 0;

            function esc(s) {{
              return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
            }}

            async function refreshMonitor() {{
              try {{
                const r = await fetch(`${{prefix}}/api/virtual-community/monitor`, {{ cache: 'no-store', credentials: 'same-origin' }});
                if (!r.ok) return;
                const d = await r.json();
                if (!d.ok) return;
                stWorker.textContent = d.busy ? '⚡ Arbeitet gerade…' : (d.running ? '🟢 Aktiv' : '🔴 Gestoppt');
                stLast.textContent = d.last_tick || '—';
                nextSec = Number(d.next_in_sec || 0);
                stNext.textContent = nextSec > 0 ? `in ${{nextSec}}s` : 'gleich …';
                stToday.textContent = String(d.comments_today ?? 0);
                stPosts.textContent = String(d.posts_total ?? 0);
                stMsg.textContent = 'Letzte Meldung: ' + (d.last_status || 'Bereit');

                if (Array.isArray(d.logs) && d.logs.length) {{
                  logBox.innerHTML = d.logs.map(l => {{
                    const cls = l.level === 'ok' ? 'sal-vc-log-ok' : (l.level === 'err' ? 'sal-vc-log-err' : (l.level === 'warn' ? 'sal-vc-log-warn' : 'sal-vc-log-info'));
                    return `<div class="sal-vc-log-line"><span class="sal-vc-log-time">[${{esc(l.created_at)}} · ${{esc(l.source)}}]</span><span class="${{cls}}">${{esc(l.message)}}</span></div>`;
                  }}).join('');
                }} else {{
                  logBox.innerHTML = '<div style="color:#64748b">Noch keine Protokoll-Einträge. Klicke auf „▶ Jetzt Kommentar auslösen“, um direkt einen Durchlauf zu starten.</div>';
                }}
              }} catch (_) {{}}
            }}

            async function triggerNow(action, btn) {{
              const orig = btn.textContent;
              btn.disabled = true;
              btn.textContent = '⏳ Arbeitet …';
              try {{
                const fd = new FormData();
                fd.append('action', action);
                fd.append('ajax', '1');
                await fetch(`${{prefix}}{ADMIN_PATH}/run-now`, {{ method: 'POST', body: fd, credentials: 'same-origin' }});
                await refreshMonitor();
              }} finally {{
                btn.disabled = false;
                btn.textContent = orig;
              }}
            }}

            document.getElementById('sal-vc-run-comment')?.addEventListener('click', function() {{ triggerNow('comment', this); }});
            document.getElementById('sal-vc-run-post')?.addEventListener('click', function() {{ triggerNow('post', this); }});

            refreshMonitor();
            setInterval(refreshMonitor, 5000);
            setInterval(() => {{
              if (nextSec > 0) {{
                nextSec -= 1;
                stNext.textContent = nextSec > 0 ? `in ${{nextSec}}s` : 'gleich …';
              }}
            }}, 1000);
          }})();
          </script>

          <div class="admin-panel-box" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0">
            <h3 style="margin-top:0">⚙️ Einstellungen im Adminbereich</h3>
            <form method="post" action="{prefix}{ADMIN_PATH}/settings" style="display:grid;gap:12px">
              <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px">
                <label>Virtuelle Benutzer (1–100)
                  <input type="number" name="member_count" min="1" max="100" value="{cfg['member_count']}" required>
                </label>
                <label>Maximal gleichzeitig aktiv (1–100)
                  <input type="number" name="max_concurrent" min="1" max="100" value="{cfg['max_concurrent']}" required>
                </label>
                <label>Maximale Kommentare pro Tag
                  <input type="number" name="max_comments_per_day" min="1" max="500" value="{cfg['max_comments_per_day']}" required>
                </label>
                <label>Prüfintervall des Hintergrundprozesses
                  <select name="poll_interval_sec">
                    {interval_opt(30, 'Alle 30 Sekunden')}
                    {interval_opt(60, 'Jede Minute')}
                    {interval_opt(120, 'Alle 2 Minuten')}
                    {interval_opt(300, 'Alle 5 Minuten')}
                  </select>
                </label>
              </div>
              <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:4px 16px">
                {chk('profiles_enabled', 'Virtuelle Profile aktivieren')}
                {chk('video_comments_enabled', 'Videokommentare erlauben')}
                {chk('livechat_enabled', 'Livechat-Interaktionen')}
                {chk('posts_enabled', 'Community-Beiträge')}
                {chk('questions_enabled', 'Diskussionsfragen veröffentlichen')}
                {chk('auto_scale_down', 'Bei hoher echter Aktivität automatisch reduzieren')}
              </div>
              <div><button type="submit" style="padding:9px 16px;font-weight:700">💾 Einstellungen speichern</button></div>
            </form>
          </div>

          <h3>Virtuelle Profile (Auszug der ersten 25 von {cfg['member_count']})</h3>
          <div style="overflow-x:auto">
            <table>
              <thead><tr><th>Mitglied</th><th>Interessen</th><th>Schreibstil</th><th>Aktivitätszeit &amp; Frequenz</th><th>Heute</th></tr></thead>
              <tbody>{member_rows}</tbody>
            </table>
          </div>
        </div>
        """
        resp = page("Admin CP · Virtual Community", _render_admin_shell(database, prefix, content), user["username"])
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @router.post(ADMIN_PATH + "/settings")
    def admin_vc_save(
        request: Request,
        member_count: int = Form(100),
        max_concurrent: int = Form(10),
        max_comments_per_day: int = Form(20),
        poll_interval_sec: int = Form(60),
        profiles_enabled: str = Form(""),
        video_comments_enabled: str = Form(""),
        livechat_enabled: str = Form(""),
        posts_enabled: str = Form(""),
        questions_enabled: str = Form(""),
        auto_scale_down: str = Form(""),
    ):
        _require_admin(request, current)
        cfg = {
            "member_count": max(1, min(100, int(member_count))),
            "max_concurrent": max(1, min(100, int(max_concurrent))),
            "max_comments_per_day": max(1, min(500, int(max_comments_per_day))),
            "poll_interval_sec": int(poll_interval_sec) if int(poll_interval_sec) in (30, 60, 120, 300) else 60,
            "profiles_enabled": bool(profiles_enabled),
            "video_comments_enabled": bool(video_comments_enabled),
            "livechat_enabled": bool(livechat_enabled),
            "posts_enabled": bool(posts_enabled),
            "questions_enabled": bool(questions_enabled),
            "auto_scale_down": bool(auto_scale_down),
        }
        with database() as db:
            _ensure_tables(db)
            _save_config(db, cfg)
            _seed_virtual_members(db, cfg["member_count"])
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Virtual-Community-Einstellungen gespeichert."}), status_code=303)

    app.include_router(router)
