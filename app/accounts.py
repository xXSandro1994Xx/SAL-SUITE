"""Profile, account administration and private administrator settings."""
import re
import secrets
from pathlib import Path
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, SecretStr
from starlette.concurrency import run_in_threadpool

from . import auth, cover_layout, db

router = APIRouter()

SITE_FILES = {"changelog": db.ROOT / "CHANGELOG.md", "roadmap": db.ROOT / "ROADMAP.md"}
DEFAULT_SOURCE_URL = "https://github.com/rabbitfiremediacreation/music-generator"


def markdown_document(name: str) -> str:
    path = SITE_FILES[name]
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "# Noch nicht verfügbar\n"


def safe_url(value: str, label: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if not re.fullmatch(r"https?://[^\s]{1,1000}", value, flags=re.IGNORECASE):
        raise HTTPException(422, f"{label} muss mit http:// oder https:// beginnen.")
    return value


def init():
    auth.init_profiles()
    db.execute("CREATE TABLE IF NOT EXISTS admin_config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def config(key: str) -> str:
    row = db.one("SELECT value FROM admin_config WHERE key=?", (key,))
    return row["value"] if row else ""


def footer_links() -> dict[str, str]:
    return {
        "fork_url": config("footer_fork_url"),
        "source_url": config("footer_source_url") or DEFAULT_SOURCE_URL,
        "coffee_url": config("footer_coffee_url"),
    }


@router.get("/api/site/changelog")
def public_changelog():
    return {"markdown": markdown_document("changelog"), "version": "2.2.0"}


@router.get("/api/site/roadmap")
def public_roadmap():
    value = config("roadmap_progress")
    return {"markdown": markdown_document("roadmap"), "progress": int(value) if value.isdigit() else None}


@router.get("/api/site/footer")
def public_footer():
    return footer_links()


def profile(account_id: str):
    row = db.one(
        "SELECT username, COALESCE(display_name, '') AS display_name, COALESCE(bio, '') AS bio, "
        "avatar IS NOT NULL AS has_avatar FROM users LEFT JOIN profiles USING(username) WHERE account_id=?",
        (account_id,),
    )
    if row is None:
        raise HTTPException(404, "Profil nicht gefunden.")
    return row


@router.get("/api/profile")
def get_profile(request: Request):
    return profile(request.state.user["account_id"])


def avatar_png(contents: bytes) -> bytes:
    image = cover_layout.load_image(contents)
    image = ImageOps.fit(image, (256, 256), method=Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


@router.put("/api/profile")
async def save_profile(
    request: Request,
    display_name: str = Form("", max_length=80),
    bio: str = Form("", max_length=600),
    remove_avatar: bool = Form(False),
    avatar: UploadFile | None = None,
):
    account_id = request.state.user["account_id"]
    picture = None
    if avatar and avatar.filename:
        limit = 5 * 1024 * 1024
        contents = await avatar.read(limit + 1)
        if len(contents) > limit:
            raise HTTPException(413, "Das Profilbild darf maximal 5 MB groß sein.")
        try:
            picture = await run_in_threadpool(avatar_png, contents)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise HTTPException(415, "Bitte ein gültiges PNG-, JPEG- oder WebP-Bild auswählen.") from exc
    with db.transaction() as con:
        user = con.execute("SELECT username FROM users WHERE account_id=?", (account_id,)).fetchone()
        if not user:
            raise HTTPException(404, "Profil nicht gefunden.")
        con.execute(
            "INSERT INTO profiles(username, display_name, bio, avatar) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name, bio=excluded.bio, "
            "avatar=CASE WHEN ? THEN excluded.avatar ELSE COALESCE(excluded.avatar, profiles.avatar) END",
            (user["username"], display_name.strip(), bio.strip(), picture, remove_avatar),
        )
    return profile(account_id)


@router.get("/api/profile/avatar")
def get_avatar(request: Request):
    row = db.one(
        "SELECT avatar FROM profiles JOIN users USING(username) WHERE users.account_id=?",
        (request.state.user["account_id"],),
    )
    if not row or not row["avatar"]:
        raise HTTPException(404)
    return Response(row["avatar"], media_type="image/png")


class AccountEdit(BaseModel):
    username: str = Field(max_length=32)
    display_name: str = Field("", max_length=80)
    password: SecretStr | None = None
    role: Literal["admin", "user"] | None = None


def protect_last_admin(con, role: str) -> None:
    row = con.execute("SELECT COUNT(*) AS n FROM users WHERE role='admin'").fetchone()
    if role == "admin" and (row["n"] if row else 0) <= 1:
        raise HTTPException(409, "Mindestens ein Administratorkonto muss bestehen bleiben.")


@router.put("/api/users/{username}")
def update_account(username: str, data: AccountEdit):
    target = data.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,32}", target):
        raise HTTPException(422, "Benutzername: 3–32 Zeichen (a–z, 0–9, _, . oder -).")
    password = data.password.get_secret_value() if data.password else ""
    if password and not 12 <= len(password) <= 128:
        raise HTTPException(422, "Das Passwort muss 12–128 Zeichen lang sein.")
    salt = secrets.token_hex(16)
    hashed = auth.password_hash(password, salt) if password else None
    try:
        with db.transaction() as con:
            user = con.execute("SELECT role, account_id FROM users WHERE username=?", (username,)).fetchone()
            if not user:
                raise HTTPException(404, "Benutzer nicht gefunden.")
            role = data.role or user["role"]
            if role != user["role"]:
                protect_last_admin(con, user["role"])
            if target != username or hashed or role != user["role"]:
                con.execute("DELETE FROM sessions WHERE username=?", (username,))
            con.execute("UPDATE users SET username=?, role=? WHERE username=?", (target, role, username))
            if hashed:
                con.execute("UPDATE users SET salt=?, password_hash=? WHERE username=?", (salt, hashed, target))
            con.execute(
                "INSERT INTO profiles(username, display_name) VALUES (?, ?) "
                "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name",
                (target, data.display_name.strip()),
            )
    except db.IntegrityError as exc:
        raise HTTPException(409, "Dieser Benutzername ist bereits vergeben.") from exc
    return {"username": target, "role": role}


@router.delete("/api/users/{username}")
def delete_account(username: str):
    with db.transaction() as con:
        user = con.execute("SELECT role, account_id FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            raise HTTPException(404, "Benutzer nicht gefunden.")
        protect_last_admin(con, user["role"])
        con.execute("DELETE FROM sessions WHERE username=?", (username,))
        for table in ("song_shares", "public_shares"):
            con.execute(f"DELETE FROM {table} WHERE song_id IN (SELECT id FROM songs WHERE owner=?)", (user["account_id"],))
        con.execute("UPDATE songs SET owner='', status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END WHERE owner=?", (user["account_id"],))
        con.execute("UPDATE folders SET owner='' WHERE owner=?", (user["account_id"],))
        con.execute("UPDATE studio_media SET owner='' WHERE owner=?", (user["account_id"],))
        con.execute("DELETE FROM users WHERE username=?", (username,))
    return {"ok": True}


# Bild-Einstellungen (/api/admin/image-settings) werden zentral in app/covers.py verwaltet.


class SiteSettings(BaseModel):
    fork_url: str = Field("", max_length=1024)
    source_url: str = Field(DEFAULT_SOURCE_URL, max_length=1024)
    coffee_url: str = Field("", max_length=1024)
    changelog: str = Field(max_length=60000)
    roadmap: str = Field(max_length=60000)
    roadmap_progress: int = Field(0, ge=0, le=100)


@router.get("/api/admin/site-settings")
def get_site_settings():
    return {
        **footer_links(), "changelog": markdown_document("changelog"), "roadmap": markdown_document("roadmap"),
        "roadmap_progress": public_roadmap()["progress"],
    }


@router.put("/api/admin/site-settings")
def save_site_settings(data: SiteSettings):
    links = {
        "footer_fork_url": safe_url(data.fork_url, "Fork-Link"),
        "footer_source_url": safe_url(data.source_url, "Quell-Link"),
        "footer_coffee_url": safe_url(data.coffee_url, "Spenden-Link"),
        "roadmap_progress": str(data.roadmap_progress),
    }
    documents = {"changelog": data.changelog.strip() + "\n", "roadmap": data.roadmap.strip() + "\n"}
    for name, document in documents.items():
        if not document.strip():
            raise HTTPException(422, f"{name.title()} darf nicht leer sein.")
        try:
            SITE_FILES[name].write_text(document, encoding="utf-8")
        except OSError as exc:
            raise HTTPException(500, f"{SITE_FILES[name].name} konnte nicht gespeichert werden.") from exc
    with db.transaction() as con:
        con.executemany(
            "INSERT INTO admin_config VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            links.items(),
        )
    return get_site_settings()
