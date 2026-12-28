"""Local accounts and expiring browser sessions stored in SQLite."""
import argparse
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import deque
from getpass import getpass
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db

COOKIE = "music_session"
SESSION_SECONDS = 12 * 60 * 60
LOGIN_PAGE = "/login"
LOGIN_API = "/api/auth/login"
ROUNDS = 600_000
DUMMY_SALT = secrets.token_hex(16)
_login_attempts = deque()
_login_lock = threading.Lock()
router = APIRouter()


def init():
    db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'user'))
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL REFERENCES users(username),
            expires_at INTEGER NOT NULL
        )
    """)


def init_account_ids():
    with db.transaction() as con:
        db.ensure_column("users", "account_id", "TEXT", con)
        missing = con.execute("SELECT username FROM users WHERE account_id IS NULL").fetchall()
        for row in missing:
            con.execute("UPDATE users SET account_id=? WHERE username=?", (secrets.token_hex(16), row["username"]))
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_account_id ON users(account_id)")



def init_profiles():
    db.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            username TEXT PRIMARY KEY REFERENCES users(username) ON UPDATE CASCADE ON DELETE CASCADE,
            display_name TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            avatar BLOB
        )
    """)



def password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ROUNDS).hex()


def create_account(username: str, password: str, role: str, *, first_admin_only: bool = False) -> bool:
    init_account_ids()
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,32}", username):
        raise ValueError("Benutzername: 3–32 Zeichen (a–z, 0–9, _, . oder -).")
    if not 12 <= len(password) <= 128:
        raise ValueError("Das Passwort muss 12–128 Zeichen lang sein.")
    salt = secrets.token_hex(16)
    result = password_hash(password, salt)
    account_id = secrets.token_hex(16)
    with db.transaction() as con:
        if first_admin_only:
            cursor = con.execute(
                "INSERT INTO users(username, salt, password_hash, role, account_id) SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM users WHERE role='admin') ON CONFLICT(username) DO NOTHING",
                (username, salt, result, role, account_id),
            )
        else:
            cursor = con.execute(
                "INSERT INTO users(username, salt, password_hash, role, account_id) VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO NOTHING",
                (username, salt, result, role, account_id),
            )
        created = cursor.rowcount == 1
    return created


def reset_password(username: str, password: str) -> bool:
    """Set a new password locally and revoke every existing session."""
    username = username.strip().lower()
    if not 12 <= len(password) <= 128:
        raise ValueError("Das Passwort muss 12–128 Zeichen lang sein.")
    salt = secrets.token_hex(16)
    hashed = password_hash(password, salt)
    with db.transaction() as con:
        changed = con.execute(
            "UPDATE users SET salt=?, password_hash=? WHERE username=?",
            (salt, hashed, username),
        ).rowcount
        if changed:
            con.execute("DELETE FROM sessions WHERE username=?", (username,))
    return bool(changed)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def current_user(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return db.one(
        "SELECT users.username, users.role, users.account_id FROM sessions JOIN users USING (username) "
        "WHERE token_hash=? AND expires_at>?",
        (token_hash(token), int(time.time())),
    )


class Credentials(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=128)


@router.post(LOGIN_API)
def login(credentials: Credentials, request: Request):
    with _login_lock:
        now = time.monotonic()
        while _login_attempts and now - _login_attempts[0] >= 60:
            _login_attempts.popleft()
        if len(_login_attempts) >= 20:
            raise HTTPException(429, "Zu viele Anmeldeversuche. Bitte kurz warten.")
        _login_attempts.append(now)

    user = db.one("SELECT * FROM users WHERE username=?", (credentials.username.strip().lower(),))
    result = password_hash(credentials.password, user["salt"] if user else DUMMY_SALT)
    if not hmac.compare_digest(result, user["password_hash"] if user else "0" * 64) or user is None:
        raise HTTPException(401, "Benutzername oder Passwort ist falsch.")

    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
    previous = request.cookies.get(COOKIE)
    if previous:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(previous),))
    with db.transaction() as con:
        saved = con.execute(
            "INSERT INTO sessions SELECT ?, username, ? FROM users WHERE username=? AND password_hash=?",
            (token_hash(token), now + SESSION_SECONDS, user["username"], result),
        ).rowcount
        if not saved:
            raise HTTPException(401, "Benutzername oder Passwort ist falsch.")
        if user["role"] == "admin":
            for table in ("songs", "folders"):
                con.execute(f"UPDATE {table} SET owner=? WHERE owner IS NULL", (user["account_id"],))
    response = JSONResponse({"ok": True})
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict")
    return response


@router.get("/api/auth/me")
def me(request: Request):
    return {key: request.state.user[key] for key in ("username", "role")}


@router.post("/api/auth/logout")
def logout(request: Request):
    db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(request.cookies[COOKIE]),))
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


@router.get("/api/users")
def list_users(q: str = ""):
    value = q.strip()[:80].casefold()
    users = db.query(
        "SELECT users.username, users.role, COALESCE(profiles.display_name, '') AS display_name, "
        "users.sal_agency_user_id, COALESCE(users.sal_sso_name, '') AS sal_sso_name "
        "FROM users LEFT JOIN profiles USING(username) ORDER BY users.username"
    )
    return [user for user in users if value in user["username"].casefold() or value in user["display_name"].casefold()]


class AccountCreate(Credentials):
    role: Literal["admin", "user"] = "user"
    display_name: str = Field("", max_length=80)


@router.post("/api/users", status_code=201)
def add_user(credentials: AccountCreate):
    try:
        created = create_account(credentials.username, credentials.password, credentials.role)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not created:
        raise HTTPException(409, "Dieser Benutzername ist bereits vergeben.")
    uname = credentials.username.strip().lower()
    if credentials.display_name.strip():
        db.execute(
            "INSERT INTO profiles(username, display_name) VALUES (?, ?) "
            "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name",
            (uname, credentials.display_name.strip()),
        )
    return {"username": uname, "role": credentials.role, "display_name": credentials.display_name.strip()}


def main():
    parser = argparse.ArgumentParser(description="Lokale Kontoverwaltung")
    parser.add_argument(
        "command_or_username", nargs="?", default="admin",
        help="Benutzername für den ersten Admin oder 'reset-password'",
    )
    parser.add_argument("reset_username", nargs="?", help="Benutzername für reset-password")
    args = parser.parse_args()
    init()
    init_account_ids()
    if args.command_or_username == "list-users":
        if args.reset_username:
            parser.exit(2, "Der Befehl list-users erwartet keinen Benutzernamen.\n")
        users = db.query("SELECT username, role FROM users ORDER BY username")
        if not users:
            print("Keine Benutzer in dieser Datenbank gefunden.")
            return
        for user in users:
            print(f"{user['username']} ({user['role']})")
        return
    if args.command_or_username == "reset-password":
        if not args.reset_username:
            parser.exit(2, "Benutzername fehlt. Beispiel: python -m app.auth reset-password admin\n")
        username = args.reset_username.strip().lower()
        if not db.one("SELECT username FROM users WHERE username=?", (username,)):
            parser.exit(1, "Benutzer nicht gefunden.\n")
        password = getpass("Neues Passwort (mindestens 12 Zeichen): ")
        if password != getpass("Passwort wiederholen: "):
            parser.exit(1, "Die Passwörter stimmen nicht überein.\n")
        try:
            reset_password(username, password)
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
        print(f"Passwort für {username} wurde zurückgesetzt. Alle Sitzungen wurden abgemeldet.")
        return

    if args.reset_username:
        parser.exit(2, "Unbekannter Befehl. Nutze: python -m app.auth reset-password BENUTZERNAME\n")
    if db.one("SELECT username FROM users WHERE role='admin'"):
        parser.exit(1, "Ein Administrator ist bereits eingerichtet.\n")
    password = getpass("Passwort (mindestens 12 Zeichen): ")
    if password != getpass("Passwort wiederholen: "):
        parser.exit(1, "Die Passwörter stimmen nicht überein.\n")
    try:
        created = create_account(args.command_or_username, password, "admin", first_admin_only=True)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    if not created:
        parser.exit(1, "Der Benutzername ist vergeben oder ein Administrator existiert bereits.\n")
    print("Administrator eingerichtet.")


if __name__ == "__main__":
    main()
