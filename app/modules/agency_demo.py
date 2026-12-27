# ==============================================================================
# SAL Agency - Demo-Modus & Automatischer Demo-Reset-Manager
# ------------------------------------------------------------------------------
# Zweck dieses Moduls:
#   - Verwaltet eine öffentliche Live-Demo über alle verknüpften Plattformen
#     (SAL Agency, SAL Videos, SAL Music, SAL Social).
#   - Legt 2 feste Demo-Konten (Demo-Admin & Demo-User) sowie konfigurierbar
#     viele zufällige Nutzer, Video-Channels, Artist-Profile, Fanpages und
#     Beispiel-Beiträge an.
#   - Ermöglicht dem echten Haupt-Admin das Hochladen und Verwalten von
#     Beispiel-Videos und Beispiel-Tracks, die nach jedem Reset automatisch
#     auf die Demo-Channels und Demo-Artists verteilt werden.
#   - Setzt alle Demo-Daten automatisch im konfigurierbaren Intervall (z. B.
#     stündlich, alle 2/6/12/24 Stunden) oder manuell zurück.
#   - SICHERHEIT: Für den Demo-Admin und alle Demo-Konten komplett unsichtbar
#     und per 403 Forbidden gesperrt — nur der echte Haupt-Admin hat Zugriff!
# ==============================================================================

from datetime import datetime, timedelta, timezone
from html import escape as e
import json
import logging
import os
from pathlib import Path
import random
import re
import secrets
import threading
import time
from urllib.parse import urlencode

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
import httpx
import jwt

LOGGER = logging.getLogger(__name__)

DEMO_CONFIG_KEY = "agency.demo.config.v1"
DEMO_MEDIA_KEY = "agency.demo.media.v1"
DEMO_STATE_KEY = "agency.demo.state.v1"

DEFAULT_DEMO_CONFIG = {
    "enabled": False,
    "reset_interval_hours": 2,
    "random_account_count": 6,
    "demo_admin_username": "demo-admin",
    "demo_admin_password": "DemoAdmin2026!",
    "demo_user_username": "demo-user",
    "demo_user_password": "DemoUser2026!",
}

FIRST_NAMES = [
    "Lukas", "Mia", "Jonas", "Lea", "Noah", "Hannah", "Leon", "Sofia",
    "Paul", "Emma", "Felix", "Lina", "Finn", "Clara", "Tim", "Mila",
    "Elias", "Nora", "Julian", "Laura", "Moritz", "Elena", "David", "Jule",
]
LAST_NAMES = [
    "Weber", "Meyer", "Wagner", "Becker", "Hoffmann", "Schulz", "Koch", "Richter",
    "Klein", "Wolf", "Neumann", "Schwarz", "Braun", "Hofmann", "Hartmann", "Krueger",
]
ARTIST_PREFIXES = [
    "Neon", "Echo", "Velvet", "Solar", "Nord", "Pulse", "Aether", "Nova",
    "Klang", "Vibe", "Lunar", "Drift", "Orbit", "Stereo", "Prism", "Wave",
]
ARTIST_SUFFIXES = [
    "Collective", "Project", "Beats", "Sound", "Studio", "Records", "Live", "Session",
    "FM", "Crew", "Lab", "Audio", "Music", "Channel", "Stage", "Vibes",
]
SOCIAL_CATEGORIES = [
    "Künstler / Musiker", "Band / Musikprojekt", "Creator / Video",
    "Community / Verein", "Podcast / Radio", "Unternehmen / Marke",
]
SAMPLE_BIOS = [
    "Unabhängige Musik, Livestreams und Community-Projekte direkt aus dem Studio.",
    "Hier gibt es frische Demos, Beats, Videos und regelmäßige Live-Sessions.",
    "Kreatives Demo-Profil zum Testen von Uploads, Channels, Releases und Fanpages.",
    "Open-Source-Fan, Musiker und Content-Creator in der SAL Suite Demo.",
    "Neue Tracks, Behind-the-Scenes und Austausch mit der Community.",
]
SAMPLE_POSTS = [
    "Gerade einen neuen Demo-Track im Studio fertiggestellt — hört gerne mal rein!",
    "Heute Abend testen wir das neue Live-Studio in SAL Videos. Schaut vorbei!",
    "Willkommen in der öffentlichen SAL Suite Live-Demo! Alles hier wird regelmäßig zurückgesetzt.",
    "Neue Fotos und Updates sind jetzt online. Wie gefällt euch das Design?",
    "Selbst gehostete Plattformen machen einfach Spaß — alles unter einem Dach mit SAL SSO.",
]

_RESET_LOCK = threading.Lock()
_SCHEDULER_STARTED = False


def load_demo_config(db, Setting) -> dict:
    row = db.get(Setting, DEMO_CONFIG_KEY)
    cfg = dict(DEFAULT_DEMO_CONFIG)
    if row and row.value:
        try:
            loaded = json.loads(row.value)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def save_demo_config(db, Setting, cfg: dict) -> None:
    row = db.get(Setting, DEMO_CONFIG_KEY)
    raw = json.dumps(cfg, ensure_ascii=False)
    if row:
        row.value = raw
    else:
        db.add(Setting(key=DEMO_CONFIG_KEY, value=raw))
    db.commit()


def load_demo_media(db, Setting) -> dict:
    row = db.get(Setting, DEMO_MEDIA_KEY)
    data = {"videos": [], "tracks": []}
    if row and row.value:
        try:
            loaded = json.loads(row.value)
            if isinstance(loaded, dict):
                data["videos"] = list(loaded.get("videos") or [])
                data["tracks"] = list(loaded.get("tracks") or [])
        except Exception:
            pass
    return data


def save_demo_media(db, Setting, data: dict) -> None:
    row = db.get(Setting, DEMO_MEDIA_KEY)
    raw = json.dumps(data, ensure_ascii=False)
    if row:
        row.value = raw
    else:
        db.add(Setting(key=DEMO_MEDIA_KEY, value=raw))
    db.commit()


def load_demo_state(db, Setting) -> dict:
    row = db.get(Setting, DEMO_STATE_KEY)
    if row and row.value:
        try:
            loaded = json.loads(row.value)
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


def save_demo_state(db, Setting, state: dict) -> None:
    row = db.get(Setting, DEMO_STATE_KEY)
    raw = json.dumps(state, ensure_ascii=False)
    if row:
        row.value = raw
    else:
        db.add(Setting(key=DEMO_STATE_KEY, value=raw))
    db.commit()


def is_demo_account(db, Setting, user) -> bool:
    """Prüft, ob der aktuelle Benutzer ein Demo-Account (inkl. Demo-Admin) ist."""
    if not user:
        return False
    uname = (getattr(user, "username", "") or "").strip().casefold()
    if not uname:
        return False
    if uname.startswith("demo_") or uname in {"demo-admin", "demo-user"}:
        return True
    cfg = load_demo_config(db, Setting)
    return uname in {
        str(cfg.get("demo_admin_username") or "demo-admin").strip().casefold(),
        str(cfg.get("demo_user_username") or "demo-user").strip().casefold(),
    }


def is_primary_admin(db, Setting, user) -> bool:
    """Nur der echte Haupt-Admin (kein Demo-Admin!) darf das Demo-Modul sehen und steuern."""
    if not user or getattr(user, "role", "") != "admin":
        return False
    return not is_demo_account(db, Setting, user)


def _generate_random_accounts(count: int, default_password: str) -> list[dict]:
    count = max(0, min(int(count), 30))
    accounts = []
    used = set()
    for idx in range(count):
        fn = random.choice(FIRST_NAMES)
        ln = random.choice(LAST_NAMES)
        prefix = random.choice(ARTIST_PREFIXES)
        suffix = random.choice(ARTIST_SUFFIXES)
        slug_base = f"demo_{fn.lower()}_{ln.lower()}"
        uname = slug_base
        while uname in used:
            uname = f"{slug_base}_{random.randint(10, 99)}"
        used.add(uname)
        artist_name = f"{prefix} {suffix}"
        handle = f"demo_{prefix.lower()}_{suffix.lower()}_{idx + 1}"
        accounts.append({
            "username": uname,
            "password": default_password,
            "email": f"{uname}@demo.local",
            "display_name": f"{fn} {ln}",
            "is_admin": False,
            "channel_title": f"{artist_name} TV",
            "channel_slug": handle,
            "artist_name": artist_name,
            "handle": handle,
            "fanpage_name": f"{artist_name} Official",
            "category": random.choice(SOCIAL_CATEGORIES),
            "bio": random.choice(SAMPLE_BIOS),
            "sample_post": random.choice(SAMPLE_POSTS),
        })
    return accounts


def _human_size(num: int) -> str:
    val = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num} B"


def install_agency_demo(
    app,
    SessionLocal,
    get_db,
    current_user,
    portal_page,
    User,
    Setting,
    hash_pw,
    uploads_dir: str,
    secret_salt: str,
    Artist=None,
):
    demo_media_root = Path(uploads_dir) / "demo-library"
    (demo_media_root / "videos").mkdir(parents=True, exist_ok=True)
    (demo_media_root / "tracks").mkdir(parents=True, exist_ok=True)

    def primary_admin(request: Request, db=Depends(get_db)):
        user = current_user(request, db)
        if not user or not is_primary_admin(db, Setting, user):
            raise HTTPException(403, "Kein Zugriff auf das Demo-Modul.")
        return user

    def run_demo_reset(db, *, seed_data: bool = True, triggered_by: str = "admin") -> dict:
        if not _RESET_LOCK.acquire(blocking=False):
            return {"ok": False, "error": "Ein Demo-Reset läuft bereits."}
        try:
            cfg = load_demo_config(db, Setting)
            media = load_demo_media(db, Setting)
            demo_admin_user = str(cfg.get("demo_admin_username") or "demo-admin").strip()
            demo_admin_pass = str(cfg.get("demo_admin_password") or "DemoAdmin2026!")
            demo_user_name = str(cfg.get("demo_user_username") or "demo-user").strip()
            demo_user_pass = str(cfg.get("demo_user_password") or "DemoUser2026!")
            count = int(cfg.get("random_account_count") or 6)

            # Echte Admin-Namen schützen (dürfen niemals gelöscht werden!)
            real_admins = [
                u.username for u in db.query(User).filter_by(role="admin").all()
                if not is_demo_account(db, Setting, u)
            ]
            preserve_usernames = sorted(set(real_admins + [os.getenv("SAL_ADMIN_USERNAME", "admin")]))

            # 1. SAL Agency Backend bereinigen & neu anlegen
            agency_deleted = 0
            for u in db.query(User).all():
                low = (u.username or "").casefold()
                if low in {p.casefold() for p in preserve_usernames}:
                    continue
                if low in {demo_admin_user.casefold(), demo_user_name.casefold()} or low.startswith("demo_"):
                    db.delete(u)
                    agency_deleted += 1
            if Artist is not None:
                for art in db.query(Artist).all():
                    if str(getattr(art, "slug", "") or "").startswith("demo-"):
                        db.delete(art)
            db.commit()

            random_accounts = _generate_random_accounts(count, demo_user_pass) if seed_data else []
            agency_created = 0
            if seed_data:
                for uname, pw, role, dname in (
                    (demo_admin_user, demo_admin_pass, "admin", "Demo Admin"),
                    (demo_user_name, demo_user_pass, "user", "Demo Benutzer"),
                ):
                    if uname.casefold() not in {p.casefold() for p in preserve_usernames}:
                        db.add(User(username=uname, password_hash=hash_pw(pw), role=role, display_name=dname, email=f"{uname}@demo.local"))
                        agency_created += 1
                for acc in random_accounts:
                    db.add(User(
                        username=acc["username"],
                        password_hash=hash_pw(acc["password"]),
                        role="user",
                        display_name=acc["display_name"],
                        email=acc["email"],
                    ))
                    agency_created += 1
                    if Artist is not None:
                        slug = "demo-" + re.sub(r"[^a-z0-9-]+", "-", acc["handle"].lower()).strip("-")[:50]
                        if not db.query(Artist).filter_by(slug=slug).first():
                            db.add(Artist(name=acc["artist_name"], slug=slug, bio=acc["bio"]))
                db.commit()

            platform_results = {
                "SAL Agency": f"OK ({agency_created} Konten angelegt, {agency_deleted} alte bereinigt)",
            }

            base_payload = {
                "demo_admin_username": demo_admin_user,
                "demo_admin_password": demo_admin_pass,
                "demo_user_username": demo_user_name,
                "demo_user_password": demo_user_pass,
                "accounts": random_accounts if seed_data else [],
                "preserve_usernames": preserve_usernames,
            }

            with httpx.Client(timeout=20.0, trust_env=False) as client:
                # 2. SAL Videos Reset + Beispiel-Videos verteilen
                try:
                    vid_secret = os.environ.get("SAL_VIDEO_SSO_SECRET") or secret_salt
                    vid_token = jwt.encode(
                        {"iss": "sal-agency", "aud": "sal-videos-admin", "exp": int(time.time()) + 120},
                        vid_secret, algorithm="HS256",
                    )
                    vid_headers = {"Authorization": f"Bearer {vid_token}", "Origin": "http://sal-videos:8000"}
                    r_vid = client.post(
                        "http://sal-videos:8000/internal/agency/demo/reset",
                        json=base_payload if seed_data else {**base_payload, "demo_admin_username": "__none__", "demo_user_username": "__none__", "accounts": []},
                        headers=vid_headers,
                    )
                    if r_vid.status_code == 200:
                        vdata = r_vid.json()
                        channels = vdata.get("channels") or []
                        uploaded_vids = 0
                        if seed_data and channels and media["videos"]:
                            for idx, vitem in enumerate(media["videos"]):
                                fpath = demo_media_root / "videos" / vitem["filename"]
                                if not fpath.is_file():
                                    continue
                                ch = channels[idx % len(channels)]
                                with fpath.open("rb") as fh:
                                    ur = client.post(
                                        "http://sal-videos:8000/internal/agency/demo/upload-video",
                                        data={"channel_id": str(ch["id"]), "title": vitem["title"], "description": vitem.get("description", "")},
                                        files={"file": (vitem["filename"], fh, "video/mp4")},
                                        headers=vid_headers,
                                    )
                                    if ur.status_code == 200:
                                        uploaded_vids += 1
                        platform_results["SAL Videos"] = f"OK ({vdata.get('users', 0)} Konten, {len(channels)} Channels, {uploaded_vids} Videos)"
                    else:
                        platform_results["SAL Videos"] = f"Fehler (HTTP {r_vid.status_code})"
                except Exception as exc:
                    platform_results["SAL Videos"] = f"Nicht erreichbar ({type(exc).__name__})"

                # 3. SAL Music Reset + Beispiel-Tracks verteilen
                try:
                    music_base = (os.getenv("SAL_MUSIC_API_URL") or "http://sal-music:8000").strip().rstrip("/")
                    music_key = (os.getenv("SAL_MUSIC_API_KEY") or secret_salt).strip()
                    mus_headers = {"Authorization": f"Bearer {music_key}"}
                    r_mus = client.post(
                        f"{music_base}/api/agency/v1/admin/demo/reset",
                        json=base_payload if seed_data else {**base_payload, "demo_admin_username": "__none__", "demo_user_username": "__none__", "accounts": []},
                        headers=mus_headers,
                    )
                    if r_mus.status_code == 200:
                        mdata = r_mus.json()
                        artists = mdata.get("artists") or []
                        uploaded_tracks = 0
                        if seed_data and artists and media["tracks"]:
                            for idx, titem in enumerate(media["tracks"]):
                                fpath = demo_media_root / "tracks" / titem["filename"]
                                if not fpath.is_file():
                                    continue
                                art = artists[idx % len(artists)]
                                with fpath.open("rb") as fh:
                                    ur = client.post(
                                        f"{music_base}/api/agency/v1/admin/demo/upload-track",
                                        data={"artist_id": str(art["id"]), "title": titem["title"], "genre": titem.get("genre", "Pop")},
                                        files={"file": (titem["filename"], fh, "audio/mpeg")},
                                        headers=mus_headers,
                                    )
                                    if ur.status_code == 200:
                                        uploaded_tracks += 1
                        platform_results["SAL Music"] = f"OK ({mdata.get('users', 0)} Konten, {len(artists)} Artists, {uploaded_tracks} Tracks)"
                    else:
                        platform_results["SAL Music"] = f"Fehler (HTTP {r_mus.status_code})"
                except Exception as exc:
                    platform_results["SAL Music"] = f"Nicht erreichbar ({type(exc).__name__})"

                # 4. SAL Social Reset
                try:
                    soc_secret = os.environ.get("SAL_SUITE_SSO_SECRET") or secret_salt
                    soc_token = jwt.encode(
                        {"iss": "sal-agency", "aud": "sal-social-admin", "sub": "1", "exp": int(time.time()) + 120},
                        soc_secret, algorithm="HS256",
                    )
                    soc_base = (os.environ.get("SAL_SOCIAL_API_URL") or "http://sal-social:5000").strip().rstrip("/")
                    r_soc = client.post(
                        f"{soc_base}/internal/agency/demo/reset",
                        json=base_payload if seed_data else {**base_payload, "demo_admin_username": "__none__", "demo_user_username": "__none__", "accounts": []},
                        headers={"Authorization": f"Bearer {soc_token}"},
                    )
                    if r_soc.status_code == 200:
                        sdata = r_soc.json()
                        platform_results["SAL Social"] = f"OK ({sdata.get('users', 0)} Konten, {sdata.get('fanpages', 0)} Fanpages, {sdata.get('posts', 0)} Beiträge)"
                    else:
                        platform_results["SAL Social"] = f"Fehler (HTTP {r_soc.status_code})"
                except Exception as exc:
                    platform_results["SAL Social"] = f"Nicht erreichbar ({type(exc).__name__})"

            now = datetime.now(timezone.utc)
            interval_h = max(1, min(168, int(cfg.get("reset_interval_hours") or 2)))
            next_dt = now + timedelta(hours=interval_h)
            state = {
                "last_reset_at": now.isoformat(),
                "next_reset_at": next_dt.isoformat() if cfg.get("enabled") else "",
                "triggered_by": triggered_by,
                "results": platform_results,
            }
            save_demo_state(db, Setting, state)
            return {"ok": True, "state": state}
        finally:
            _RESET_LOCK.release()

    def _scheduler_loop():
        while True:
            time.sleep(60)
            try:
                db = SessionLocal()
                try:
                    cfg = load_demo_config(db, Setting)
                    if not cfg.get("enabled"):
                        continue
                    state = load_demo_state(db, Setting)
                    next_raw = state.get("next_reset_at") or ""
                    due = False
                    if not next_raw:
                        due = True
                    else:
                        try:
                            next_dt = datetime.fromisoformat(next_raw)
                            if datetime.now(timezone.utc) >= next_dt:
                                due = True
                        except Exception:
                            due = True
                    if due:
                        LOGGER.info("Automatischer Demo-Reset wird ausgeführt...")
                        run_demo_reset(db, seed_data=True, triggered_by="auto-timer")
                finally:
                    db.close()
            except Exception as exc:
                LOGGER.warning("Demo-Scheduler Fehler: %s", exc)

    global _SCHEDULER_STARTED
    if not _SCHEDULER_STARTED:
        _SCHEDULER_STARTED = True
        threading.Thread(target=_scheduler_loop, name="sal-demo-scheduler", daemon=True).start()

    @app.get("/agency/demo")
    def demo_admin_page(notice: str = "", db=Depends(get_db), user=Depends(primary_admin)):
        cfg = load_demo_config(db, Setting)
        media = load_demo_media(db, Setting)
        state = load_demo_state(db, Setting)

        enabled = bool(cfg.get("enabled"))
        interval_h = int(cfg.get("reset_interval_hours") or 2)
        last_reset = state.get("last_reset_at") or "Noch kein Reset durchgeführt"
        next_reset = state.get("next_reset_at") or ("Inaktiv" if not enabled else "Wird beim nächsten Zyklus berechnet")
        res_rows = "".join(
            f"<tr><th>{e(k)}</th><td>{e(str(v))}</td></tr>"
            for k, v in (state.get("results") or {}).items()
        ) or "<tr><td colspan='2'>Noch keine Reset-Daten vorhanden.</td></tr>"

        interval_presets = "".join(
            f'<option value="{h}" {"selected" if interval_h == h else ""}>Alle {h} {"Stunde (empfohlen für öffentliche Demos)" if h == 1 else "Stunden (empfohlen)" if h == 2 else "Stunden"}</option>'
            for h in (1, 2, 4, 6, 12, 24, 48, 168)
        )

        video_rows = "".join(
            f'<tr><td><strong>{e(v["title"])}</strong><br><small>{e(v.get("description") or "–")}</small></td>'
            f'<td><code>{e(v["filename"])}</code> ({_human_size(int(v.get("size") or 0))})</td>'
            f'<td><form method="post" action="/agency/demo/media/delete" style="margin:0" onsubmit="return confirm(\'Beispiel-Video entfernen?\')">'
            f'<input type="hidden" name="kind" value="videos"><input type="hidden" name="item_id" value="{e(v["id"])}">'
            f'<button type="submit" class="btn-danger" style="padding:5px 10px;font-size:12px">🗑️ Entfernen</button></form></td></tr>'
            for v in media["videos"]
        ) or "<tr><td colspan='3'>Noch keine Beispiel-Videos hochgeladen.</td></tr>"

        track_rows = "".join(
            f'<tr><td><strong>{e(t["title"])}</strong><br><small>Genre: {e(t.get("genre") or "Pop")}</small></td>'
            f'<td><code>{e(t["filename"])}</code> ({_human_size(int(t.get("size") or 0))})</td>'
            f'<td><form method="post" action="/agency/demo/media/delete" style="margin:0" onsubmit="return confirm(\'Beispiel-Track entfernen?\')">'
            f'<input type="hidden" name="kind" value="tracks"><input type="hidden" name="item_id" value="{e(t["id"])}">'
            f'<button type="submit" class="btn-danger" style="padding:5px 10px;font-size:12px">🗑️ Entfernen</button></form></td></tr>'
            for t in media["tracks"]
        ) or "<tr><td colspan='3'>Noch keine Beispiel-Tracks hochgeladen.</td></tr>"

        body = f'''
        <style>
          .demo-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;margin-bottom:18px}}
          .demo-box{{background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:16px}}
          .demo-box h2{{margin:0 0 10px;font-size:1.1rem}}
          .demo-form{{display:grid;gap:10px}}
          .demo-form label{{display:grid;gap:4px;font-size:13px;font-weight:600;color:#334155}}
          .demo-pill{{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;font-weight:700;font-size:13px}}
          .demo-pill.on{{background:#dcfce7;color:#166534}}.demo-pill.off{{background:#f1f5f9;color:#475569}}
          .demo-actions{{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}}
          .demo-note{{background:#eff6ff;border:1px solid #bfdbfe;color:#1e3a8a;padding:12px 14px;border-radius:8px;margin-bottom:16px;font-size:13px}}
        </style>
        <div class="demo-note">
          <strong>🔒 Exklusiv für den Haupt-Admin:</strong> Dieses Demo-Modul ist für <code>{e(str(cfg["demo_admin_username"]))}</code> und alle Demo-Konten komplett unsichtbar und gesperrt. Nur du kannst den Demo-Modus steuern, Beispiel-Medien hochladen oder einen Reset auslösen.
        </div>

        <div class="demo-grid">
          <div class="demo-box">
            <h2>🎭 Status &amp; Schnellaktionen</h2>
            <p><span class="demo-pill {"on" if enabled else "off"}">{"🟢 Demo-Modus AKTIV" if enabled else "⚪ Demo-Modus INAKTIV"}</span></p>
            <p style="font-size:13px;color:#475569;margin:6px 0">
              <strong>Letzter Reset:</strong> {e(last_reset)}<br>
              <strong>Nächster automatischer Reset:</strong> {e(next_reset)}<br>
              <strong>Ausgelöst durch:</strong> {e(str(state.get("triggered_by") or "–"))}
            </p>
            <table><tbody>{res_rows}</tbody></table>
            <div class="demo-actions">
              <form method="post" action="/agency/demo/reset" data-no-spa="1" style="margin:0" onsubmit="return confirm('Alle Demo-Konten, Channels, Artist-Profile, Fanpages und Beispiel-Medien jetzt zurücksetzen und neu erstellen? Echte Admin-Konten bleiben unberührt.')">
                <button type="submit" class="btn-success">🔄 Jetzt zurücksetzen &amp; neu befüllen</button>
              </form>
              <form method="post" action="/agency/demo/cleanup" data-no-spa="1" style="margin:0" onsubmit="return confirm('Alle Demo-Daten auf allen Plattformen entfernen?')">
                <button type="submit" class="btn-danger">🧹 Alle Demo-Daten entfernen</button>
              </form>
            </div>
          </div>

          <div class="demo-box">
            <h2>⚙️ Demo-Einstellungen &amp; Reset-Intervall</h2>
            <form class="demo-form" method="post" action="/agency/demo/settings" data-no-spa="1">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
                <input type="checkbox" name="enabled" value="1" {"checked" if enabled else ""} style="width:auto">
                <span>Automatischen Demo-Modus aktivieren</span>
              </label>
              <label>Reset-Intervall (Vorauswahl)
                <select name="interval_preset" onchange="document.getElementById('custom_interval_h').value=this.value">
                  {interval_presets}
                </select>
              </label>
              <label>Oder eigene Stundenzahl (1 – 168 Stunden)
                <input id="custom_interval_h" type="number" name="reset_interval_hours" min="1" max="168" value="{interval_h}" required>
              </label>
              <label>Anzahl zufälliger Demo-Konten (inkl. Channels, Artists &amp; Fanpages)
                <input type="number" name="random_account_count" min="0" max="30" value="{int(cfg.get("random_account_count") or 6)}" required>
              </label>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
                <label>Demo-Admin Benutzername<input name="demo_admin_username" maxlength="40" required value="{e(str(cfg["demo_admin_username"]))}"></label>
                <label>Demo-Admin Passwort<input name="demo_admin_password" minlength="12" maxlength="72" required value="{e(str(cfg["demo_admin_password"]))}"></label>
              </div>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
                <label>Demo-User Benutzername<input name="demo_user_username" maxlength="40" required value="{e(str(cfg["demo_user_username"]))}"></label>
                <label>Demo-User Passwort<input name="demo_user_password" minlength="12" maxlength="72" required value="{e(str(cfg["demo_user_password"]))}"></label>
              </div>
              <button type="submit">💾 Einstellungen speichern</button>
            </form>
          </div>
        </div>

        <div class="demo-grid">
          <div class="demo-box">
            <h2>🎬 Beispiel-Videos (für SAL Videos)</h2>
            <p style="font-size:12.5px;color:#64748b;margin-top:0">Hochgeladene Videos bleiben dauerhaft gespeichert und werden bei jedem Reset automatisch auf die Demo-Channels verteilt.</p>
            <form class="demo-form" method="post" action="/agency/demo/media/upload-video" enctype="multipart/form-data" data-no-spa="1">
              <label>Videotitel<input name="title" maxlength="200" required placeholder="z. B. Studio Tour Demo"></label>
              <label>Beschreibung<input name="description" maxlength="1000" placeholder="Kurze Beispiel-Beschreibung"></label>
              <label>Videodatei (.mp4 oder .webm)<input type="file" name="file" accept=".mp4,.webm,video/mp4,video/webm" required></label>
              <button type="submit">⬆️ Beispiel-Video hochladen</button>
            </form>
            <table style="margin-top:12px"><thead><tr><th>Video</th><th>Datei</th><th>Aktion</th></tr></thead><tbody>{video_rows}</tbody></table>
          </div>

          <div class="demo-box">
            <h2>🎵 Beispiel-Tracks (für SAL Music)</h2>
            <p style="font-size:12.5px;color:#64748b;margin-top:0">Hochgeladene Audio-Tracks bleiben dauerhaft gespeichert und werden bei jedem Reset automatisch auf die Demo-Artist-Profile veröffentlicht.</p>
            <form class="demo-form" method="post" action="/agency/demo/media/upload-track" enctype="multipart/form-data" data-no-spa="1">
              <label>Track-Titel<input name="title" maxlength="200" required placeholder="z. B. Midnight Synth Demo"></label>
              <label>Genre<input name="genre" maxlength="100" value="Pop" placeholder="Pop, Electronic, Lo-Fi ..."></label>
              <label>Audiodatei (.mp3, .wav, .flac, .ogg, .m4a)<input type="file" name="file" accept=".mp3,.wav,.flac,.ogg,.m4a,.opus,.webm,audio/*" required></label>
              <button type="submit">⬆️ Beispiel-Track hochladen</button>
            </form>
            <table style="margin-top:12px"><thead><tr><th>Track</th><th>Datei</th><th>Aktion</th></tr></thead><tbody>{track_rows}</tbody></table>
          </div>
        </div>
        '''
        return portal_page(db, user, "demo", "🎭 Demo-Modul & Automatischer Reset", body, notice)

    @app.post("/agency/demo/settings")
    async def demo_save_settings(request: Request, db=Depends(get_db), user=Depends(primary_admin)):
        form = await request.form()
        enabled = str(form.get("enabled") or "") in {"1", "true", "on"}
        try:
            interval_h = max(1, min(168, int(form.get("reset_interval_hours") or 2)))
        except ValueError:
            interval_h = 2
        try:
            rand_cnt = max(0, min(30, int(form.get("random_account_count") or 6)))
        except ValueError:
            rand_cnt = 6
        da_u = re.sub(r"[^a-zA-Z0-9._-]", "", str(form.get("demo_admin_username") or "demo-admin").strip())[:40] or "demo-admin"
        da_p = str(form.get("demo_admin_password") or "DemoAdmin2026!").strip()
        du_u = re.sub(r"[^a-zA-Z0-9._-]", "", str(form.get("demo_user_username") or "demo-user").strip())[:40] or "demo-user"
        du_p = str(form.get("demo_user_password") or "DemoUser2026!").strip()
        if len(da_p) < 12 or len(du_p) < 12:
            return RedirectResponse("/agency/demo?" + urlencode({"notice": "Demo-Passwörter müssen mindestens 12 Zeichen lang sein."}), status_code=303)
        cfg = {
            "enabled": enabled,
            "reset_interval_hours": interval_h,
            "random_account_count": rand_cnt,
            "demo_admin_username": da_u,
            "demo_admin_password": da_p,
            "demo_user_username": du_u,
            "demo_user_password": du_p,
        }
        save_demo_config(db, Setting, cfg)
        state = load_demo_state(db, Setting)
        if enabled:
            state["next_reset_at"] = (datetime.now(timezone.utc) + timedelta(hours=interval_h)).isoformat()
        else:
            state["next_reset_at"] = ""
        save_demo_state(db, Setting, state)
        return RedirectResponse("/agency/demo?" + urlencode({"notice": f"Demo-Einstellungen gespeichert (Intervall: alle {interval_h} Std.)."}), status_code=303)

    @app.post("/agency/demo/reset")
    def demo_trigger_reset(db=Depends(get_db), user=Depends(primary_admin)):
        res = run_demo_reset(db, seed_data=True, triggered_by=user.username)
        msg = "Demo-Umgebung wurde auf allen Plattformen zurückgesetzt und neu befüllt." if res.get("ok") else str(res.get("error") or "Reset fehlgeschlagen.")
        return RedirectResponse("/agency/demo?" + urlencode({"notice": msg}), status_code=303)

    @app.post("/agency/demo/cleanup")
    def demo_trigger_cleanup(db=Depends(get_db), user=Depends(primary_admin)):
        res = run_demo_reset(db, seed_data=False, triggered_by=f"{user.username} (cleanup)")
        msg = "Alle Demo-Konten und Beispiel-Inhalte wurden auf allen Plattformen entfernt." if res.get("ok") else str(res.get("error") or "Bereinigung fehlgeschlagen.")
        return RedirectResponse("/agency/demo?" + urlencode({"notice": msg}), status_code=303)

    @app.get("/agency/demo/media/upload-video")
    @app.get("/agency/demo/media/upload-track")
    def demo_upload_get_fallback():
        return RedirectResponse("/agency/demo", status_code=303)

    @app.post("/agency/demo/media/upload-video")
    async def demo_upload_video(title: str = Form(...), description: str = Form(""), file: UploadFile = File(...), db=Depends(get_db), user=Depends(primary_admin)):
        ext = Path(file.filename or "demo.mp4").suffix.lower()
        if ext not in {".mp4", ".webm"}:
            return RedirectResponse("/agency/demo?" + urlencode({"notice": "Nur .mp4 oder .webm Dateien sind als Beispiel-Video erlaubt."}), status_code=303)
        item_id = secrets.token_hex(8)
        fname = f"demo_vid_{item_id}{ext}"
        content = await file.read()
        (demo_media_root / "videos" / fname).write_bytes(content)
        media = load_demo_media(db, Setting)
        media["videos"].append({"id": item_id, "title": title.strip()[:200], "description": description.strip()[:1000], "filename": fname, "size": len(content)})
        save_demo_media(db, Setting, media)
        return RedirectResponse("/agency/demo?" + urlencode({"notice": "Beispiel-Video wurde hochgeladen und wird beim nächsten Reset verteilt."}), status_code=303)

    @app.post("/agency/demo/media/upload-track")
    async def demo_upload_track(title: str = Form(...), genre: str = Form("Pop"), file: UploadFile = File(...), db=Depends(get_db), user=Depends(primary_admin)):
        ext = Path(file.filename or "demo.mp3").suffix.lower()
        if ext not in {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus", ".webm"}:
            return RedirectResponse("/agency/demo?" + urlencode({"notice": "Nicht unterstütztes Audioformat für Beispiel-Track."}), status_code=303)
        item_id = secrets.token_hex(8)
        fname = f"demo_trk_{item_id}{ext}"
        content = await file.read()
        (demo_media_root / "tracks" / fname).write_bytes(content)
        media = load_demo_media(db, Setting)
        media["tracks"].append({"id": item_id, "title": title.strip()[:200], "genre": (genre or "Pop").strip()[:100], "filename": fname, "size": len(content)})
        save_demo_media(db, Setting, media)
        return RedirectResponse("/agency/demo?" + urlencode({"notice": "Beispiel-Track wurde hochgeladen und wird beim nächsten Reset verteilt."}), status_code=303)

    @app.post("/agency/demo/media/delete")
    def demo_delete_media(kind: str = Form(...), item_id: str = Form(...), db=Depends(get_db), user=Depends(primary_admin)):
        if kind not in {"videos", "tracks"}:
            raise HTTPException(400)
        media = load_demo_media(db, Setting)
        kept = []
        for it in media[kind]:
            if it.get("id") == item_id:
                (demo_media_root / kind / it["filename"]).unlink(missing_ok=True)
            else:
                kept.append(it)
        media[kind] = kept
        save_demo_media(db, Setting, media)
        return RedirectResponse("/agency/demo?" + urlencode({"notice": "Beispiel-Datei wurde entfernt."}), status_code=303)

    # ---------------- INTERNE API FÜR SAL BACKEND (/demo-mode) ----------------
    @app.get("/internal/demo/summary")
    def internal_demo_summary(db=Depends(get_db)):
        return JSONResponse({
            "ok": True,
            "config": load_demo_config(db, Setting),
            "media": load_demo_media(db, Setting),
            "state": load_demo_state(db, Setting),
        })

    @app.post("/internal/demo/settings")
    async def internal_demo_settings(request: Request, db=Depends(get_db)):
        data = await request.json()
        enabled = bool(data.get("enabled"))
        try:
            interval_h = max(1, min(168, int(data.get("reset_interval_hours") or 2)))
        except (ValueError, TypeError):
            interval_h = 2
        try:
            rand_cnt = max(0, min(30, int(data.get("random_account_count") or 6)))
        except (ValueError, TypeError):
            rand_cnt = 6
        da_u = re.sub(r"[^a-zA-Z0-9._-]", "", str(data.get("demo_admin_username") or "demo-admin").strip())[:40] or "demo-admin"
        da_p = str(data.get("demo_admin_password") or "DemoAdmin2026!").strip()
        du_u = re.sub(r"[^a-zA-Z0-9._-]", "", str(data.get("demo_user_username") or "demo-user").strip())[:40] or "demo-user"
        du_p = str(data.get("demo_user_password") or "DemoUser2026!").strip()
        if len(da_p) < 12 or len(du_p) < 12:
            return JSONResponse({"ok": False, "error": "Demo-Passwörter müssen mindestens 12 Zeichen lang sein."}, status_code=400)
        cfg = {
            "enabled": enabled,
            "reset_interval_hours": interval_h,
            "random_account_count": rand_cnt,
            "demo_admin_username": da_u,
            "demo_admin_password": da_p,
            "demo_user_username": du_u,
            "demo_user_password": du_p,
        }
        save_demo_config(db, Setting, cfg)
        state = load_demo_state(db, Setting)
        state["next_reset_at"] = (datetime.now(timezone.utc) + timedelta(hours=interval_h)).isoformat() if enabled else ""
        save_demo_state(db, Setting, state)
        return JSONResponse({"ok": True, "message": f"Demo-Einstellungen gespeichert (Intervall: alle {interval_h} Std.)."})

    @app.post("/internal/demo/reset")
    async def internal_demo_reset(request: Request, db=Depends(get_db)):
        body_j = {}
        try:
            body_j = await request.json()
        except Exception:
            pass
        actor = str(body_j.get("actor") or "admin")
        res = run_demo_reset(db, seed_data=True, triggered_by=actor)
        return JSONResponse(res)

    @app.post("/internal/demo/cleanup")
    async def internal_demo_cleanup(request: Request, db=Depends(get_db)):
        body_j = {}
        try:
            body_j = await request.json()
        except Exception:
            pass
        actor = str(body_j.get("actor") or "admin")
        res = run_demo_reset(db, seed_data=False, triggered_by=f"{actor} (cleanup)")
        return JSONResponse(res)

    @app.post("/internal/demo/media/upload-video")
    async def internal_demo_upload_video(title: str = Form(...), description: str = Form(""), file: UploadFile = File(...), db=Depends(get_db)):
        ext = Path(file.filename or "demo.mp4").suffix.lower()
        if ext not in {".mp4", ".webm"}:
            return JSONResponse({"ok": False, "error": "Nur .mp4 oder .webm erlaubt."}, status_code=400)
        item_id = secrets.token_hex(8)
        fname = f"demo_vid_{item_id}{ext}"
        content = await file.read()
        (demo_media_root / "videos" / fname).write_bytes(content)
        media = load_demo_media(db, Setting)
        media["videos"].append({"id": item_id, "title": title.strip()[:200], "description": description.strip()[:1000], "filename": fname, "size": len(content)})
        save_demo_media(db, Setting, media)
        return JSONResponse({"ok": True, "message": "Beispiel-Video hochgeladen."})

    @app.post("/internal/demo/media/upload-track")
    async def internal_demo_upload_track(title: str = Form(...), genre: str = Form("Pop"), file: UploadFile = File(...), db=Depends(get_db)):
        ext = Path(file.filename or "demo.mp3").suffix.lower()
        if ext not in {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus", ".webm"}:
            return JSONResponse({"ok": False, "error": "Nicht unterstütztes Audioformat."}, status_code=400)
        item_id = secrets.token_hex(8)
        fname = f"demo_trk_{item_id}{ext}"
        content = await file.read()
        (demo_media_root / "tracks" / fname).write_bytes(content)
        media = load_demo_media(db, Setting)
        media["tracks"].append({"id": item_id, "title": title.strip()[:200], "genre": (genre or "Pop").strip()[:100], "filename": fname, "size": len(content)})
        save_demo_media(db, Setting, media)
        return JSONResponse({"ok": True, "message": "Beispiel-Track hochgeladen."})

    @app.post("/internal/demo/media/delete")
    async def internal_demo_delete_media(request: Request, db=Depends(get_db)):
        data = await request.json()
        kind = str(data.get("kind") or "")
        item_id = str(data.get("item_id") or "")
        if kind not in {"videos", "tracks"}:
            return JSONResponse({"ok": False, "error": "Ungültiger Typ"}, status_code=400)
        media = load_demo_media(db, Setting)
        kept = []
        for it in media[kind]:
            if it.get("id") == item_id:
                (demo_media_root / kind / it["filename"]).unlink(missing_ok=True)
            else:
                kept.append(it)
        media[kind] = kept
        save_demo_media(db, Setting, media)
        return JSONResponse({"ok": True, "message": "Beispiel-Datei entfernt."})
