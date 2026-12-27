import os, time, bcrypt, subprocess, hashlib, html, urllib.parse, shutil, json, urllib.request, secrets, hmac, re, io, ipaddress, base64, binascii
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import List, Optional
from fastapi import FastAPI, Request, Form, Depends, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, JSONResponse, Response, StreamingResponse
import asyncio
import logging
import tempfile
import threading
from sqlalchemy import create_engine, Column, Integer, String, Boolean, Date, DateTime, Text, Numeric, LargeBinary, ForeignKey, UniqueConstraint, func, text, inspect, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import declarative_base, sessionmaker, Session
import jwt
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from modules.cloud import (
    CLOUD_DIR, CLOUD_UI_SCRIPT, JWT_SECRET, OFFICE_EDIT_EXT, create_valid_office_file,
    media_content_type, render_cloud_listing, render_cloud_tab, render_sal_share, user_has_cloud_access,
    valid_cloud_filename,
)
from modules.cams import render_cams_view_page, render_admin_cameras_sec, get_cam_groups, DEFAULT_CAM_GROUPS
from modules.branding import (
    ensure_branding_settings, get_branding_info, read_changelog_md,
    write_changelog_md, markdown_to_html, render_footer_and_changelog_modal,
    render_admin_branding_sec, CHANGELOG_PATH, SUITE_TITLE, SUITE_VERSION
)
from modules.plugin_manager import (
    scan_and_load_plugins, get_active_plugin_nav_tabs, get_active_plugin_admin_secs,
    render_plugin_View, render_admin_plugins_sec, install_plugin_upload,
    set_plugin_enabled, LOADED_PLUGINS, PLUGINS_DIR,
    install_module_guard, get_disabled_nav_tabs, get_disabled_admin_secs,
    is_service_enabled, is_module_enabled, register_default_suite_modules,
)
from modules.suite_plugin_routes import register_plugin_routes
from modules.suite_cameras_rtsp import register_rtsp_camera_routes, LAST_CAM_ERRORS, grab_rtsp_jpeg
from modules.suite_branding_routes import register_branding_and_media_routes
from modules.suite_timetracking import register_timetracking_routes
from modules.suite_admin_ui import ADMIN_UI_STYLE, render_admin_users_section, render_admin_groups_page
from modules import agency_rights
from modules.agency import install_agency

DATABASE_URL = os.getenv("DATABASE_URL")
SECRET_SALT = os.getenv("SECRET_SALT", "GpcRetouren#2026!Salt")
CERTS_DIR = "/app/certs"
NETBIOS_DIR = "/app/netbios"
UPLOADS_DIR = "/app/uploads"
CHAT_MEDIA_DIR = "/app/chat_media"
PROFILE_IMAGES_DIR = os.path.join(UPLOADS_DIR, "profile_images")
MAX_PROFILE_IMAGE_BYTES = 4 * 1024 * 1024
MAX_CONTRACT_PDF_BYTES = 10 * 1024 * 1024
PAYROLL_DIR = os.path.join(UPLOADS_DIR, "payroll_statements")
CONTRACTS_DIR = os.path.join(UPLOADS_DIR, "contracts")
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
DESKTOP_ADMIN_RETURN_TO = "/?tab=cloud"

ALLOWED_IMG_EXT = {"jpg", "jpeg", "png", "webp", "gif", "bmp"}
ALLOWED_CHAT_MEDIA = {"jpg", "jpeg", "png", "webp", "gif", "mp4", "webm", "pdf"}

CHAT_CHANNELS = [
    "Technik01",
    "Technik02",
    "Support GPC (PC Billiger)",
    "Support FBS (Softwarebilliger)"
]
DEFAULT_SHOP_NAME = "GPC GmbH (PC Billiger)"
SHOP_SUPPORT_CHANNELS = [
    "Technik01",
    "Technik02",
    "Support GPC (PC Billiger)",
    "Support FBS (Softwarebilliger)",
]
DEFAULT_SHOPS = [
    (DEFAULT_SHOP_NAME, "Support GPC (PC Billiger)"),
    ("FBS Allgäu GmbH (Software Billiger)", "Support FBS (Softwarebilliger)"),
    ("Oineus", "Technik01"),
]

ALL_NAV_TABS = [
    ("cloud", "📁 Cloud & Office"),
    ("cams", "📹 Kameras"),
    ("shop", "🛒 Shop-Verwaltung"),
    ("help", "📖 Hilfe")
]

_engine_kwargs = {"pool_pre_ping": True}
if not DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update({
        "pool_size": 20,
        "max_overflow": 30,
        "pool_timeout": 15,
        "pool_recycle": 1800,
    })
engine = create_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

# --- DATENBANK MODELLE ---
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, index=True)
    password_hash = Column(String)
    role = Column(String, default="edit")
    department = Column(String, default="Technik01")
    allowed_views = Column(String, default="cloud,help")
    allowed_groups = Column(String, default="Technik01")
    profile_image = Column(String, nullable=True)
    cover_image = Column(String, nullable=True)
    display_name = Column(String(80), nullable=True)
    short_bio = Column(String(280), nullable=True)
    about_me = Column(Text, nullable=True)
    my_story = Column(Text, nullable=True)
    email_verified = Column(Boolean, default=True)
    annual_leave_days = Column(Integer, default=25)
    leave_carryover_days = Column(Numeric(5, 2), nullable=True)
    email = Column(String(320), nullable=True)
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    address = Column(String(500), nullable=True)
    birth_date = Column(Date, nullable=True)
    tax_id = Column(String(50), nullable=True)
    social_security_number = Column(String(50), nullable=True)
    iban = Column(String(34), nullable=True)
    bank_name = Column(String(120), nullable=True)
    bank_account_holder = Column(String(120), nullable=True)
    employment_start_date = Column(Date, nullable=True)
    employment_end_date = Column(Date, nullable=True)
    compensation_type = Column(String(20), default="hourly")
    hourly_rate = Column(Numeric(10, 2), default=0)
    monthly_salary = Column(Numeric(10, 2), default=0)
    employee_number = Column(String(30), nullable=True)
    tax_class = Column(String(5), nullable=True)
    tax_factor = Column(Numeric(5, 3), nullable=True)
    child_allowance = Column(Numeric(5, 2), nullable=True)
    religion = Column(String(40), nullable=True)
    annual_tax_allowance = Column(Numeric(10, 2), nullable=True)
    monthly_tax_allowance = Column(Numeric(10, 2), nullable=True)
    dba_country = Column(String(60), nullable=True)
    is_midijob = Column(Boolean, default=False)
    multiple_employment = Column(Boolean, default=False)
    health_insurer = Column(String(120), nullable=True)
    health_insurance_rate = Column(Numeric(5, 2), nullable=True)
    personnel_group = Column(String(20), nullable=True)
    contribution_group = Column(String(20), nullable=True)
    transition_area = Column(String(20), nullable=True)
    tax_days = Column(Integer, nullable=True)
    sv_days = Column(Integer, nullable=True)
    attendance_days = Column(Integer, nullable=True)
    vacation_days = Column(Integer, nullable=True)
    sickness_days = Column(Integer, nullable=True)
    absence_days = Column(Integer, nullable=True)
    attendance_hours = Column(Numeric(8, 2), nullable=True)
    vacation_hours = Column(Numeric(8, 2), nullable=True)
    sickness_hours = Column(Numeric(8, 2), nullable=True)
    absence_hours = Column(Numeric(8, 2), nullable=True)
    time_wage_hours = Column(Numeric(8, 2), nullable=True)
    overtime_hours = Column(Numeric(8, 2), nullable=True)
    paid_hours = Column(Numeric(8, 2), nullable=True)

class PermissionGroup(Base):
    __tablename__ = "permission_groups"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)


class PermissionGroupMember(Base):
    __tablename__ = "permission_group_members"
    group_id = Column(Integer, ForeignKey("permission_groups.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class CloudItem(Base):
    __tablename__ = "cloud_items"
    id = Column(Integer, primary_key=True)
    name = Column(String)
    is_folder = Column(Boolean, default=False)
    parent_id = Column(Integer, nullable=True, index=True)
    owner = Column(String)
    perm_type = Column(String, default="public")  # 'public', 'group', 'user', 'private'
    allowed_group = Column(String, nullable=True)
    allowed_users = Column(String, nullable=True)
    file_size = Column(Integer, default=0)
    share_token = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.now)

class CloudShare(Base):
    __tablename__ = "cloud_shares"
    token = Column(String(64), primary_key=True)
    item_id = Column(Integer, ForeignKey("cloud_items.id", ondelete="CASCADE"), nullable=False, index=True)
    creator_id = Column(Integer, nullable=False)
    view_only = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)

class CloudVideoReference(Base):
    __tablename__ = "cloud_video_references"
    video_id = Column(String(64), primary_key=True)
    item_id = Column(Integer, ForeignKey("cloud_items.id", ondelete="RESTRICT"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)

class Camera(Base):
    __tablename__ = "cameras"
    id = Column(Integer, primary_key=True)
    name = Column(String)
    group_name = Column(String, default="Technik01", index=True)
    rtsp_url = Column(String)
    stream_url = Column(String, default="")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.now)

class Shop(Base):
    __tablename__ = "shops"
    id = Column(Integer, primary_key=True)
    name = Column(String(160), unique=True, index=True)
    support_channel = Column(String(120), default="Technik01")
    company_name = Column(String(160), default="")
    street = Column(String(200), default="")
    postal_code = Column(String(20), default="")
    city = Column(String(120), default="")
    phone = Column(String(80), default="")
    email = Column(String(320), default="")
    website = Column(String(200), default="")
    tax_number = Column(String(80), default="")
    vat_id = Column(String(80), default="")
    bank_name = Column(String(120), default="")
    iban = Column(String(34), default="")
    bic = Column(String(20), default="")
    created_at = Column(DateTime, default=datetime.now)

class WorkTimeLog(Base):
    __tablename__ = "work_time_logs"
    id = Column(Integer, primary_key=True)
    username = Column(String, index=True)
    work_date = Column(String, index=True)
    start_time = Column(DateTime, default=datetime.now)
    end_time = Column(DateTime, nullable=True)
    status = Column(String, default="working")
    pause_started_at = Column(DateTime, nullable=True)
    total_pause_seconds = Column(Integer, default=0)

class UserTask(Base):
    __tablename__ = "user_tasks"
    id = Column(Integer, primary_key=True)
    assigned_to = Column(String, index=True)
    title = Column(Text)
    parent_id = Column(Integer, nullable=True, index=True)
    list_id = Column(Integer, nullable=True, index=True)
    sort_order = Column(Integer, nullable=False, default=0)
    linked_list_id = Column(Integer, nullable=True)
    linked_task_id = Column(Integer, nullable=True)
    due_at = Column(DateTime, nullable=True)
    is_done = Column(Boolean, default=False)
    created_by = Column(String, default="admin")
    created_at = Column(DateTime, default=datetime.now)
    completed_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)

class PersonalTaskList(Base):
    __tablename__ = "personal_task_lists"
    id = Column(Integer, primary_key=True)
    owner_username = Column(String, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    created_at = Column(DateTime, default=datetime.now)

class LeaveRequest(Base):
    __tablename__ = "leave_requests"
    id = Column(Integer, primary_key=True)
    username = Column(String, index=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    reason = Column(Text, default="")
    status = Column(String, default="pending", index=True)
    admin_note = Column(Text, default="")
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)

class SickLeaveReport(Base):
    __tablename__ = "sick_leave_reports"
    id = Column(Integer, primary_key=True)
    username = Column(String, index=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    created_at = Column(DateTime, default=datetime.now)

class EmployeeRequest(Base):
    __tablename__ = "employee_requests"
    id = Column(Integer, primary_key=True)
    username = Column(String, index=True)
    request_type = Column(String, index=True)
    recipient_department = Column(String, default="")
    message = Column(Text)
    status = Column(String, default="open", index=True)
    admin_response = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, nullable=True)

class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id = Column(Integer, primary_key=True)
    channel = Column(String, default="Technik01", index=True)
    recipient_user = Column(String, nullable=True, index=True)
    sender = Column(String)
    department = Column(String)
    message = Column(Text)
    is_important = Column(Boolean, default=False)
    media_url = Column(String, nullable=True)
    media_type = Column(String, nullable=True)
    source_platform = Column(String, default='suite')
    created_at = Column(DateTime, default=datetime.now)

class ChatLoginTicket(Base):
    __tablename__ = "chat_login_tickets"
    digest = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    state = Column(String(64), nullable=False)
    expires = Column(DateTime, nullable=False, index=True)


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True)
    value = Column(Text)


def android_app_download(filename: str):
    if filename not in {'SAL-Musik.apk', 'SAL-Video.apk', 'SAL-Remote.apk', 'versions.json'}:
        raise HTTPException(404)
    path = Path('/app/app-downloads') / filename
    if not path.is_file():
        raise HTTPException(404)
    media_type = 'application/json' if filename.endswith('.json') else 'application/vnd.android.package-archive'
    return FileResponse(path, media_type=media_type, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def normalize_platform_domain(value: str) -> str:
    try:
        name = value.strip().rstrip(".").encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        raise HTTPException(422, "Ungültige Domain.")
    if len(name) > 253 or "." not in name or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in name.split(".")
    ):
        raise HTTPException(422, "Bitte nur einen gültigen Domainnamen ohne Protokoll, Port oder Pfad eingeben.")
    return name


_PLATFORM_ALIASES_CACHE_LOCK = threading.Lock()
_PLATFORM_ALIASES_CACHE = {"ts": 0.0, "data": None}
_PLATFORM_ALIASES_TTL = 30.0


def invalidate_platform_aliases_cache():
    with _PLATFORM_ALIASES_CACHE_LOCK:
        _PLATFORM_ALIASES_CACHE["ts"] = 0.0
        _PLATFORM_ALIASES_CACHE["data"] = None


def _get_cached_platform_aliases() -> dict:
    now = time.monotonic()
    cached = _PLATFORM_ALIASES_CACHE["data"]
    if cached is not None and (now - _PLATFORM_ALIASES_CACHE["ts"]) < _PLATFORM_ALIASES_TTL:
        return cached
    with _PLATFORM_ALIASES_CACHE_LOCK:
        now = time.monotonic()
        cached = _PLATFORM_ALIASES_CACHE["data"]
        if cached is not None and (now - _PLATFORM_ALIASES_CACHE["ts"]) < _PLATFORM_ALIASES_TTL:
            return cached
        db = SessionLocal()
        try:
            aliases = platform_aliases(db)
            _PLATFORM_ALIASES_CACHE["data"] = aliases
            _PLATFORM_ALIASES_CACHE["ts"] = time.monotonic()
            return aliases
        except Exception:
            if cached is not None:
                # Stale-while-error fallback: niemals alle Plattformen wegen eines kurzen DB-Hängers mit 500 blockieren
                _PLATFORM_ALIASES_CACHE["ts"] = time.monotonic() - (_PLATFORM_ALIASES_TTL - 5.0)
                return cached
            return {}
        finally:
            db.close()


def platform_aliases(db: Session) -> dict:
    setting = db.get(Setting, "platform_domain_aliases")
    if not setting:
        return {}
    try:
        aliases = json.loads(setting.value)
        if not isinstance(aliases, dict):
            raise ValueError("invalid aliases")
        if any(normalize_platform_domain(host) != host or service not in {"music", "video", "social"}
               for host, service in aliases.items()):
            raise ValueError("invalid alias")
    except (ValueError, TypeError, HTTPException) as exc:
        raise HTTPException(503, "Domain-Aliase sind fehlerhaft konfiguriert.") from exc
    return aliases


def platform_primary_domains(db: Session) -> dict:
    setting = db.get(Setting, 'platform_primary_domains')
    if not setting:
        return {}
    try:
        values = json.loads(setting.value)
        if not isinstance(values, dict) or any(service not in {'music', 'video', 'social'} or normalize_platform_domain(host) != host for service, host in values.items()):
            raise ValueError('invalid primary domains')
        if any(platform_aliases(db).get(host) != service for service, host in values.items()):
            raise ValueError('primary domain not registered')
        return values
    except (ValueError, TypeError, HTTPException) as exc:
        raise HTTPException(503, 'Hauptdomains sind fehlerhaft konfiguriert.') from exc


class EmployeeProfileChange(Base):
    __tablename__ = "employee_profile_changes"
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, index=True)
    username = Column(String, index=True)
    changes_json = Column(Text)
    status = Column(String, default="pending", index=True)
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)

class PayrollStatement(Base):
    __tablename__ = "payroll_statements"
    __table_args__ = (UniqueConstraint("employee_id", "period", name="uq_payroll_statement_employee_period"),)
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, index=True)
    username = Column(String, index=True)
    period = Column(String(7), index=True)
    hours = Column(Numeric(10, 2), default=0)
    amount = Column(Numeric(10, 2), default=0)
    compensation_type = Column(String(20))
    generated_by = Column(String)
    filename = Column(String)
    created_at = Column(DateTime, default=datetime.now)

class EmployeeContract(Base):
    __tablename__ = "employee_contracts"
    id = Column(Integer, primary_key=True)
    employee_id = Column(Integer, index=True)
    username = Column(String, index=True)
    original_filename = Column(String)
    filename = Column(String, unique=True)
    uploaded_by = Column(String)
    created_at = Column(DateTime, default=datetime.now)

def hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

def verify_pw(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False

def is_hr_or_admin(user: User) -> bool:
    return user.role == "admin" or (user.department or "").strip().casefold() == "personalabteilung"

def create_session_token(user: User) -> str:
    issued_at = int(time.time())
    payload = f"{user.id}.{issued_at}"
    signature = hmac.new(
        SECRET_SALT.encode("utf-8"),
        f"{payload}.{user.password_hash}".encode("utf-8"),
        hashlib.sha256
    ).hexdigest()
    return f"{payload}.{signature}"

def validate_session_token(token: str, db: Session):
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        user_id, issued_at = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if issued_at > int(time.time()) or int(time.time()) - issued_at > SESSION_TTL_SECONDS:
        return None
    user = db.query(User).filter_by(id=user_id).first()
    if not user:
        return None
    payload = f"{user_id}.{issued_at}"
    expected = hmac.new(
        SECRET_SALT.encode("utf-8"),
        f"{payload}.{user.password_hash}".encode("utf-8"),
        hashlib.sha256
    ).hexdigest()
    return user if hmac.compare_digest(parts[2], expected) else None

def set_session_cookie(response: RedirectResponse, user: User, request: Request = None):
    from modules.sal_sso_portal import shared_cookie_domain
    cookie_kwargs = dict(
        httponly=True,
        max_age=SESSION_TTL_SECONDS,
        samesite="lax",
        secure=AGENCY_MODE,
    )
    domain = shared_cookie_domain(request) if AGENCY_MODE else None
    if domain:
        cookie_kwargs["domain"] = domain
    response.set_cookie("ret_user", create_session_token(user), **cookie_kwargs)


def delete_session_cookie(response: RedirectResponse, request: Request = None):
    from modules.sal_sso_portal import shared_cookie_domain
    response.delete_cookie("ret_user")
    domain = shared_cookie_domain(request) if AGENCY_MODE else None
    if domain:
        response.delete_cookie("ret_user", domain=domain)

def make_share_token(invoice_no: str) -> str:
    raw = f"{invoice_no.strip().upper()}_{SECRET_SALT}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

def format_seconds_hm(sec: int) -> str:
    sec = max(0, int(sec))
    h = sec // 3600
    m = (sec % 3600) // 60
    return f"{h:02d}:{m:02d} Std."

def format_elapsed_time(sec: int) -> str:
    sec = max(0, int(sec))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"

def calc_work_net_and_pause(w: WorkTimeLog, now_dt: datetime = None):
    if not now_dt:
        now_dt = datetime.now()
    end_ref = w.end_time if w.end_time else now_dt
    pause_sec = int(w.total_pause_seconds or 0)
    if w.status == "paused" and w.pause_started_at:
        pause_sec += max(0, int((now_dt - w.pause_started_at).total_seconds()))
    gross_sec = max(0, int((end_ref - w.start_time).total_seconds()))
    net_sec = max(0, gross_sec - pause_sec)
    return net_sec, pause_sec

def normalize_netbios_name(netbios_name: str) -> str:
    normalized_name = netbios_name.strip().upper()
    if not re.fullmatch(r"[A-Z0-9-]{1,15}", normalized_name):
        raise ValueError("Der NetBIOS-Name muss 1 bis 15 Zeichen lang sein und darf nur Buchstaben, Zahlen und Bindestriche enthalten.")
    return normalized_name

def generate_cert_and_reload(netbios_name: str, server_ip: str):
    os.makedirs(CERTS_DIR, exist_ok=True)
    os.makedirs(NETBIOS_DIR, exist_ok=True)
    nb_clean = normalize_netbios_name(netbios_name)
    nb_lower = nb_clean.lower()
    nb_nohyphen = nb_lower.replace("-", "")
    ip_clean = str(ipaddress.IPv4Address(server_ip.strip()))

    with open(os.path.join(NETBIOS_DIR, "name.txt"), "w") as f:
        f.write(nb_clean)
    with open(os.path.join(NETBIOS_DIR, "ip.txt"), "w") as f:
        f.write(ip_clean)

    san = f"DNS:{nb_lower},DNS:{nb_clean},DNS:retouren,DNS:{nb_nohyphen},DNS:{nb_lower}.local,DNS:retouren.local,DNS:localhost,IP:127.0.0.1"
    if all(c.isdigit() or c == "." for c in ip_clean):
        san += f",IP:{ip_clean}"

    cmd = [
        "openssl", "req", "-x509", "-nodes", "-days", "3650", "-newkey", "rsa:2048",
        "-keyout", f"{CERTS_DIR}/server.key",
        "-out", f"{CERTS_DIR}/server.crt",
        "-subj", f"/CN={nb_lower}",
        "-addext", f"subjectAltName={san}"
    ]
    subprocess.run(cmd, check=True)
    subprocess.run(["nginx", "-s", "reload"], check=True)

app = FastAPI()
app.get('/app-downloads/{filename}')(android_app_download)
AGENCY_MODE = os.getenv("SAL_SUITE_MODE", "agency").lower() == "agency"
AGENCY_DISABLED_TABS = {"cams", "help"}
AGENCY_DISABLED_ADMIN_SECTIONS = {"help"}
AGENCY_NAV_TABS = [
    ("news", "📰 News & Beitragsverwaltung"), ("artists", "🎤 Künstler"),
]
AGENCY_NAV_TABS.append(("cameras", "📹 Kamera System"))
AGENCY_NAV_TABS.extend([('platforms', '🧩 Plattformen'), ('sal-videos', '▶️ SAL Videos'), ('sal-music', '🎵 SAL Music'), ('sal-social', '👥 SAL Social'), ('sal-mail', '✉️ SAL Mail')])
AGENCY_NAV_TABS.append(('front-pages', '🖥️ Front Pages'))
AGENCY_NAV_TABS.insert(0, ("internal-news", "📰 News"))
AGENCY_NAV_TABS.insert(0, ("home", "🏠 Startseite"))
AGENCY_NAV_KEYS = {key for key, _ in AGENCY_NAV_TABS}


def agency_applications(db):
    return AGENCY_NAV_TABS + [
        (key, label) for key, label in list(ALL_NAV_TABS) + get_active_plugin_nav_tabs(db, Setting)
        if key not in AGENCY_DISABLED_TABS and key not in {"shop", "cloud"}
    ]

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

register_default_suite_modules()
install_module_guard(app, get_db, Setting)

DEFAULT_HELP_CHECKLIST = """1. Sichtprüfung & Zubehör-Check
- Gehäuse auf Bruchschäden, Kratzer oder Flüssigkeitsschäden prüfen (Eingangsfotos hochladen!)
- Prüfen ob Netzteil (NT) im Karton liegt -> Haken im Formular setzen!
- Seriennummer mit Lieferschein/Rechnung abgleichen

2. Akku- & Stromversorgungs-Test (Notebooks)
- Ladebuchse auf Wackelkontakt prüfen
- Akku-Zustand im BIOS / Windows (powercfg /batteryreport) prüfen
- Testen ob Gerät auch nur über Akku startet und unter Last hält

3. Arbeitsspeicher (RAM) & SSD / Festplatten-Test
- Bei Bluescreens / Startproblemen: RAM-Riegel einzeln testen bzw. gegen bekannten Test-RAM tauschen
- MemTest86 oder Windows-Speicherdiagnose bei sporadischen Abstürzen
- SMART-Werte der SSD/NVMe mit CrystalDiskInfo prüfen

4. System & Software (PC Billiger / Software Billiger)
- Prüfen ob Kunden-Passwort / BitLocker aktiv ist (falls ja -> Warteposition: Anfrage Kunden-PIN)
- Windows-Aktivierung, Treiber im Geräte-Manager und BIOS-Version kontrollieren"""

DEFAULT_HELP_ERRORS = """• Gerät startet gar nicht / schwarzes Bild:
  -> Häufig verkanteter RAM-Riegel durch Transport oder BIOS-Reset (CMOS-Batterie) nötig. Erst RAM einzeln testen/tauschen!

• Sporadische Bluescreens (BSOD) / Einfrieren:
  -> In 80 % der Fälle defekter RAM-Riegel oder fehlerhafte NVMe-SSD. RAM tauschen und Stresstest laufen lassen.

• Akku lädt nicht ("Netzbetrieb, wird nicht geladen"):
  -> Falsches/defektes Netzteil (Wattzahl prüfen!) oder Tiefentladung. Anderes Original-Netzteil testen.

• Kein Ton / WLAN / Touchpad nach Neuinstallation:
  -> Fehlende Hersteller-Chipsatztreiber (Windows Update übernimmt oft nicht alle Spezialtreiber).

• BitLocker-Wiederherstellungsschlüssel / Windows-PIN:
  -> Nicht einfach ungefragt formatieren, wenn der Kunde Reparatur mit Datenübernahme wünscht! Auf Warteposition "Anfrage Kunden-PIN / Passwort" setzen."""

def migrate_return_timers(db_engine):
    with db_engine.begin() as conn:
        insp = inspect(conn)
        if insp.has_table("return_drafts"):
            draft_columns = {column["name"] for column in insp.get_columns("return_drafts")}
            if "timer_started_at" not in draft_columns:
                conn.execute(text("ALTER TABLE return_drafts ADD COLUMN timer_started_at TIMESTAMP"))
                conn.execute(text("UPDATE return_drafts SET timer_started_at = COALESCE(updated_at, CURRENT_TIMESTAMP)"))
        if insp.has_table("return_logs"):
            log_columns = {column["name"] for column in insp.get_columns("return_logs")}
            if "processing_seconds" not in log_columns:
                conn.execute(text("ALTER TABLE return_logs ADD COLUMN processing_seconds INTEGER"))
            if "started_at" not in log_columns:
                conn.execute(text("ALTER TABLE return_logs ADD COLUMN started_at TIMESTAMP"))

def migrate_invoice_start_times(db_engine):
    with db_engine.begin() as conn:
        insp = inspect(conn)
        if insp.has_table("invoice_builds"):
            columns = {column["name"] for column in insp.get_columns("invoice_builds")}
            if "started_at" not in columns:
                conn.execute(text("ALTER TABLE invoice_builds ADD COLUMN started_at TIMESTAMP"))

@app.on_event("startup")
def init_db():
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    os.makedirs(PROFILE_IMAGES_DIR, exist_ok=True)
    os.makedirs(CHAT_MEDIA_DIR, exist_ok=True)
    os.makedirs(PAYROLL_DIR, exist_ok=True)
    os.makedirs(CONTRACTS_DIR, exist_ok=True)
    os.makedirs(CLOUD_DIR, exist_ok=True)
    os.makedirs(PLUGINS_DIR, exist_ok=True)
    for _ in range(10):
        try:
            Base.metadata.create_all(bind=engine)
            break
        except Exception:
            time.sleep(2)

    migrate_return_timers(engine)
    migrate_invoice_start_times(engine)

    with engine.connect() as conn:
        for sql_cmd in [
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR DEFAULT '';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR DEFAULT 'user';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS department VARCHAR DEFAULT '';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS allowed_views VARCHAR DEFAULT 'work,invoices,list,repmix,waiting,stats,help';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS allowed_groups VARCHAR DEFAULT 'Technik01';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_image VARCHAR;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS cover_image VARCHAR;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name VARCHAR(80);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS short_bio VARCHAR(280);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS about_me TEXT;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS my_story TEXT;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS annual_leave_days INTEGER DEFAULT 25;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS leave_carryover_days NUMERIC(5,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(320);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name VARCHAR(100);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name VARCHAR(100);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS address VARCHAR(500);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS birth_date DATE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS tax_id VARCHAR(50);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS social_security_number VARCHAR(50);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS iban VARCHAR(34);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS bank_name VARCHAR(120);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS bank_account_holder VARCHAR(120);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS employment_start_date DATE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS employment_end_date DATE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS compensation_type VARCHAR(20) DEFAULT 'hourly';",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS hourly_rate NUMERIC(10,2) DEFAULT 0;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS monthly_salary NUMERIC(10,2) DEFAULT 0;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS employee_number VARCHAR(30);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS tax_class VARCHAR(5);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS tax_factor NUMERIC(5,3);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS child_allowance NUMERIC(5,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS religion VARCHAR(40);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS annual_tax_allowance NUMERIC(10,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS monthly_tax_allowance NUMERIC(10,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS dba_country VARCHAR(60);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_midijob BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS multiple_employment BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS health_insurer VARCHAR(120);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS health_insurance_rate NUMERIC(5,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS personnel_group VARCHAR(20);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS contribution_group VARCHAR(20);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS transition_area VARCHAR(20);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS tax_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS sv_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS attendance_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS vacation_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS sickness_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS absence_days INTEGER;",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS attendance_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS vacation_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS sickness_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS absence_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS time_wage_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS overtime_hours NUMERIC(8,2);",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS paid_hours NUMERIC(8,2);",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS channel VARCHAR DEFAULT 'Technik01';",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS recipient_user VARCHAR;",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS media_url VARCHAR;",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS media_type VARCHAR;",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS source_platform VARCHAR DEFAULT 'suite';",
            "ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS is_important BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE return_logs ADD COLUMN IF NOT EXISTS is_prio BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE return_logs ADD COLUMN IF NOT EXISTS is_final_closed BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE invoice_builds ADD COLUMN IF NOT EXISTS device_type VARCHAR DEFAULT 'PC';",
            "ALTER TABLE invoice_builds ADD COLUMN IF NOT EXISTS quantity INTEGER DEFAULT 1;",
            f"ALTER TABLE invoice_builds ADD COLUMN IF NOT EXISTS shop VARCHAR DEFAULT '{DEFAULT_SHOP_NAME}';",
            "ALTER TABLE cloud_items ADD COLUMN IF NOT EXISTS allowed_users VARCHAR;",
            "ALTER TABLE agency_personal_cloud_shares ADD COLUMN IF NOT EXISTS permission VARCHAR(16) DEFAULT 'read';",
            "ALTER TABLE agency_personal_cloud_shares ADD COLUMN IF NOT EXISTS hide_download INTEGER DEFAULT 0;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS parent_id INTEGER;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS list_id INTEGER;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 0;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS linked_list_id INTEGER;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS linked_task_id INTEGER;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS due_at TIMESTAMP;",
            "ALTER TABLE user_tasks ADD COLUMN IF NOT EXISTS read_at TIMESTAMP;",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS payment_reference VARCHAR(128) DEFAULT '';",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS spreadconnect_order_id VARCHAR(128) DEFAULT '';",
            "ALTER TABLE agency_artist_shop_orders ADD COLUMN IF NOT EXISTS order_status VARCHAR(32) DEFAULT 'new';",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS stock INTEGER;",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS fulfillment VARCHAR(32) DEFAULT 'manual';",
            "ALTER TABLE agency_artist_shop_products ALTER COLUMN fulfillment TYPE VARCHAR(32);",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS shirtee_sku VARCHAR(128) DEFAULT '';",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS external_image_url VARCHAR(1024) DEFAULT '';",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS spreadconnect_sku VARCHAR(128) DEFAULT '';",
            "ALTER TABLE agency_artist_shop_products ADD COLUMN IF NOT EXISTS spreadconnect_article_id VARCHAR(64) DEFAULT '';",
            "ALTER TABLE agency_artist_photo_albums ADD COLUMN IF NOT EXISTS cover_filename VARCHAR(120) DEFAULT '';",
            "ALTER TABLE agency_artist_video_categories ADD COLUMN IF NOT EXISTS cover_filename VARCHAR(120) DEFAULT '';",
            "ALTER TABLE agency_artist_websites ADD COLUMN IF NOT EXISTS primary_domain VARCHAR(253) DEFAULT '';",
            "ALTER TABLE agency_artist_websites ADD COLUMN IF NOT EXISTS alias_domains TEXT DEFAULT '';",
            "ALTER TABLE agency_artist_website_music_selection ADD COLUMN IF NOT EXISTS featured_album_id INTEGER;",
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS about_title VARCHAR(120) DEFAULT 'Über mich';",
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS about_text TEXT DEFAULT '';",
            "ALTER TABLE agency_artist_link_lists ADD COLUMN IF NOT EXISTS show_socials BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS paypal_enabled BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS bank_enabled BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS shipping_flat NUMERIC(10,2) DEFAULT 0;",
            "ALTER TABLE agency_artist_shop_checkout_settings ADD COLUMN IF NOT EXISTS free_shipping_from NUMERIC(10,2);",
            "ALTER TABLE agency_website_news_posts ADD COLUMN IF NOT EXISTS priority BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE agency_website_news_posts ADD COLUMN IF NOT EXISTS show_on_home BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE agency_front_pages ADD COLUMN IF NOT EXISTS logo_filename VARCHAR(255) DEFAULT '';",
            "ALTER TABLE agency_front_pages ADD COLUMN IF NOT EXISTS header_filename VARCHAR(255) DEFAULT '';",
            "ALTER TABLE agency_front_pages ADD COLUMN IF NOT EXISTS contact_email VARCHAR(254) DEFAULT '';",
            "ALTER TABLE agency_front_pages ADD COLUMN IF NOT EXISTS style_variant VARCHAR(20) DEFAULT 'corporate';",
            "ALTER TABLE agency_front_page_sections ADD COLUMN IF NOT EXISTS private BOOLEAN DEFAULT FALSE;",
            "ALTER TABLE agency_artist_releases ADD COLUMN IF NOT EXISTS publish_music BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE agency_artist_releases ADD COLUMN IF NOT EXISTS publish_video BOOLEAN DEFAULT TRUE;",
            "CREATE INDEX IF NOT EXISTS ix_user_tasks_parent_id ON user_tasks (parent_id);",
            "CREATE INDEX IF NOT EXISTS ix_user_tasks_list_id ON user_tasks (list_id);",
            "UPDATE users SET allowed_views = allowed_views || ',cloud' WHERE allowed_views NOT LIKE '%cloud%';",
            "UPDATE users SET allowed_views = allowed_views || ',cams' WHERE allowed_views NOT LIKE '%cams%';",
            "ALTER TABLE cameras ADD COLUMN IF NOT EXISTS group_name VARCHAR DEFAULT 'Technik01';",
            "ALTER TABLE cameras ADD COLUMN IF NOT EXISTS rtsp_url VARCHAR DEFAULT '';",
            "ALTER TABLE cameras ADD COLUMN IF NOT EXISTS stream_url VARCHAR DEFAULT '';",
            "ALTER TABLE cameras ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE;",
            "ALTER TABLE cameras ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT NOW();"
        ]:
            try:
                conn.execute(text(sql_cmd))
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

    db = SessionLocal()
    if AGENCY_MODE and not db.query(User).filter_by(role="admin").first():
        admin_password = os.getenv("SAL_INITIAL_ADMIN_PASSWORD", "")
        if len(admin_password) < 12 or len(admin_password.encode()) > 72:
            db.close()
            raise RuntimeError("SAL_INITIAL_ADMIN_PASSWORD muss zwischen 12 Zeichen und 72 UTF-8-Bytes lang sein.")
        db.add(User(username="admin", password_hash=hash_pw(admin_password), role="admin"))
        db.commit()
    if not AGENCY_MODE and not db.query(User).filter_by(username="admin").first():
        db.add(User(username="admin", password_hash=hash_pw("RetourenAdmin!2026"), role="admin", department="IT / Admin", allowed_views="work,invoices,list,repmix,waiting,stats,help", allowed_groups="Technik01,Technik02,Support GPC (PC Billiger),Support FBS (Softwarebilliger)"))
        db.add(User(username="technik1", password_hash=hash_pw("Technik#2026!"), role="edit", department="Technik01", allowed_views="work,invoices,list,repmix,waiting,stats,help", allowed_groups="Technik01"))
        db.add(User(username="technik2", password_hash=hash_pw("Technik02#2026!"), role="edit", department="Technik02", allowed_views="work,repmix,list,waiting,stats,help", allowed_groups="Technik02"))
        db.add(User(username="support", password_hash=hash_pw("Support#2026!"), role="edit", department="Support GPC (PC Billiger)", allowed_views="work,list,waiting,stats,help", allowed_groups="Support GPC (PC Billiger),Support FBS (Softwarebilliger)"))
        db.add(User(username="leser", password_hash=hash_pw("Leser#2026!"), role="view", department="Lager / Info", allowed_views="list,waiting,stats,help", allowed_groups="Technik01"))

    default_shop_channels = dict(DEFAULT_SHOPS)
    for shop_name, support_channel in DEFAULT_SHOPS:
        existing_shop = db.query(Shop).filter(func.lower(Shop.name) == shop_name.casefold()).first()
        if not existing_shop:
            db.add(Shop(name=shop_name, support_channel=support_channel))

    network_config_changed = False
    netbios_setting = db.query(Setting).filter_by(key="netbios_name").first()
    if not netbios_setting:
        netbios_setting = Setting(key="netbios_name", value="SAL-SUITE")
        db.add(netbios_setting)
        network_config_changed = True
    elif netbios_setting.value.strip().upper() == "RETOUREN-ERFASSUNG":
        netbios_setting.value = "SAL-SUITE"
        network_config_changed = True
    server_ip_setting = db.query(Setting).filter_by(key="server_ip").first()
    if not server_ip_setting:
        server_ip_setting = Setting(key="server_ip", value="192.168.210.96")
        db.add(server_ip_setting)
        network_config_changed = True
    if not db.query(Setting).filter_by(key="help_checklist").first():
        db.add(Setting(key="help_checklist", value=DEFAULT_HELP_CHECKLIST))
    if not db.query(Setting).filter_by(key="help_errors").first():
        db.add(Setting(key="help_errors", value=DEFAULT_HELP_ERRORS))
    if not db.query(Setting).filter_by(key="cam_groups").first():
        db.add(Setting(key="cam_groups", value=DEFAULT_CAM_GROUPS))

    db.commit()
    network_name = netbios_setting.value
    network_ip = server_ip_setting.value
    db.close()
    if network_config_changed and not AGENCY_MODE:
        generate_cert_and_reload(network_name, network_ip)
    app._gpc_session_local = SessionLocal
    app._gpc_get_current_user = get_current_user
    scan_and_load_plugins(app)

def get_current_user(request: Request, db: Session):
    user = None
    token = request.cookies.get("ret_user")
    if token:
        user = validate_session_token(token, db)
    if not user:
        proxy_tok = (request.headers.get("x-sal-artist-proxy-token") or "").strip()
        if proxy_tok:
            for _sec in (os.getenv("SAL_SUITE_SSO_SECRET", ""), os.getenv("SAL_SESSION_SECRET", ""), SECRET_SALT):
                _sec = (_sec or "").strip()
                if not _sec:
                    continue
                try:
                    _claims = jwt.decode(proxy_tok, _sec, algorithms=["HS256"], issuer="sal-artist", audience="sal-artist-proxy")
                    _uname = str(_claims.get("sub") or "").strip()
                    if _uname:
                        user = db.query(User).filter(User.username == _uname).first()
                    if not user and str(_claims.get("role") or "") == "admin":
                        user = db.query(User).filter(User.role == "admin").order_by(User.id.asc()).first()
                    if user:
                        break
                except Exception:
                    continue
    if not user:
        return None
    if user and AGENCY_MODE:
        memberships = db.query(PermissionGroup.id, PermissionGroup.name).join(
            PermissionGroupMember, PermissionGroupMember.group_id == PermissionGroup.id
        ).filter(PermissionGroupMember.user_id == user.id).order_by(PermissionGroup.name).all()
        user.permission_group_names = [row.name for row in memberships]
        user.agency_rights = None if user.role == "admin" else agency_rights.resolve_rights(
            db, Setting, user.id, [row.id for row in memberships],
        )
        if user.agency_rights is not None:
            agency_rights.check_path(request.url.path, user.agency_rights, AGENCY_NAV_TABS)
    return user


def user_navigation(user):
    rights = getattr(user, "agency_rights", None)
    if rights is not None:
        apps = set(rights["apps"])
        if "cloud" in rights["services"]:
            apps.add("cloud")
        return apps
    return {entry.strip() for entry in (user.allowed_views or "").split(",")}


def user_chat_groups(db, user):
    if not AGENCY_MODE:
        return CHAT_CHANNELS
    query = db.query(PermissionGroup.name).order_by(PermissionGroup.name)
    if user.role == "admin":
        return [row.name for row in query]
    rights = getattr(user, "agency_rights", None)
    if rights is None:
        return user.permission_group_names
    return [row.name for row in query.filter(PermissionGroup.id.in_(rights["chats"]))]


def sso_return_path(service: str, state: str, alias: str, mount: str = '') -> str:
    params = {'state': state}
    if alias:
        params['alias'] = alias
    if mount == 'photos':
        params['mount'] = 'photos'
    return f'/agency/{service}-login?' + urllib.parse.urlencode(params)


def valid_sso_return_path(value: str) -> bool:
    if re.fullmatch(r'/agency/chat-login\?state=p?[a-f0-9]{64}', value or ''):
        return True
    if re.fullmatch(r"/agency/shop-login/[a-z0-9_-]{1,64}\?state=[a-zA-Z0-9_-]{43}&custom=[01]", value or ""):
        return True
    if re.fullmatch(
        r'/agency/(?:music|social|video|cloud|pictures)-login\?state=[A-Za-z0-9_-]{32,100}(?:&alias=[a-z0-9.-]{3,253})?(?:&mount=photos)?',
        value,
    ):
        return True
    if re.fullmatch(r'/artist-account/sso/callback\?state=[A-Za-z0-9._-]{20,300}', (value or '').strip()):
        return True
    if re.fullmatch(r'/(?:SALRDP|salrdp|RDP|rdp|agency/remote)(?:/(?:client-auth(?:\?code=[A-Za-z0-9_-]{4,32})?)?)?', (value or '').strip()):
        return True
    # Künstlerseiten melden sich am zentralen Agency-Login an und benötigen
    # danach einen sicheren Rücksprung auf die ursprüngliche Seite. Es werden
    # ausschließlich HTTPS-Hosts der SAL-Domain bzw. der konfigurierte
    # öffentliche Host akzeptiert; fremde Open-Redirect-Ziele bleiben ungültig.
    try:
        target = urllib.parse.urlsplit((value or '').strip())
        if target.scheme != 'https' or not target.hostname or target.username or target.password:
            return False
        configured = (urllib.parse.urlsplit(os.getenv('SAL_PUBLIC_URL', '')).hostname or '').lower().rstrip('.')
        root_cfg = configured
        for _pfx in ('www.', 'agency.', 'sso.', 'backend.'):
            if root_cfg.startswith(_pfx):
                root_cfg = root_cfg[len(_pfx):]
                break
        host = target.hostname.lower().rstrip('.')
        allowed = {h for h in (configured, root_cfg, 'sal-sys.de') if h}
        return host in allowed or any(host.endswith('.' + h) for h in allowed)
    except ValueError:
        return False


def _safe_artist_sso_target(value: str) -> str:
    """Erlaubt nur Künstlerseiten auf den konfigurierten SAL-Domains."""
    raw = (value or '').strip()
    if not raw:
        return '/'
    if raw.startswith('/') and not raw.startswith('//'):
        return raw
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or '').lower().rstrip('.')
        configured = urllib.parse.urlsplit(os.getenv('SAL_PUBLIC_URL', '')).hostname
        allowed = {h.lower().rstrip('.') for h in (configured, 'sal-sys.de') if h}
        if parsed.scheme == 'https' and host and (host in allowed or host.endswith('.sal-sys.de')) and not parsed.username and not parsed.password:
            return raw
    except ValueError:
        pass
    return '/'


def _artist_sso_token(user: User, return_to: str, *, ttl: int = 120) -> str:
    return jwt.encode(
        {
            'sub': str(user.id),
            'name': user.username,
            'email': user.email or '',
            'profile_image': user.profile_image or '',
            'return_to': _safe_artist_sso_target(return_to),
            'iss': 'sal-agency',
            'aud': 'sal-artist-site',
            'iat': int(time.time()),
            'exp': int(time.time()) + ttl,
        },
        SECRET_SALT,
        algorithm='HS256',
    )


@app.get('/artist-account/sso')
def artist_account_sso(request: Request, return_to: str = '', db: Session = Depends(get_db)):
    target = _safe_artist_sso_target(return_to)
    user = get_current_user(request, db)
    if user:
        token = _artist_sso_token(user, target)
        sep = '&' if '?' in target else '?'
        return RedirectResponse(target + sep + urllib.parse.urlencode({'sal_sso': token}), status_code=303,
                                headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
    state = jwt.encode(
        {'return_to': target, 'iss': 'sal-agency', 'aud': 'sal-artist-site-login',
         'iat': int(time.time()), 'exp': int(time.time()) + 600},
        SECRET_SALT,
        algorithm='HS256',
    )
    from modules.sal_sso_portal import sso_login_redirect_url
    callback = '/artist-account/sso/callback?state=' + urllib.parse.quote(state, safe='')
    return RedirectResponse(sso_login_redirect_url(callback, request), status_code=303,
                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/artist-account/sso/callback')
def artist_account_sso_callback(request: Request, state: str = '', db: Session = Depends(get_db)):
    try:
        claims = jwt.decode(state, SECRET_SALT, algorithms=['HS256'], audience='sal-artist-site-login',
                           issuer='sal-agency', options={'require': ['exp', 'iat', 'return_to']})
    except Exception:
        raise HTTPException(400, 'Ungültige oder abgelaufene SAL-Login-Anfrage.')
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        cb = '/artist-account/sso/callback?state=' + urllib.parse.quote(state, safe='')
        return RedirectResponse(sso_login_redirect_url(cb, request), status_code=303)
    target = _safe_artist_sso_target(str(claims.get('return_to') or '/'))
    token = _artist_sso_token(user, target)
    sep = '&' if '?' in target else '?'
    return RedirectResponse(target + sep + urllib.parse.urlencode({'sal_sso': token}), status_code=303,
                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


def alias_callback(db: Session, service: str, alias: str, path: str) -> str | None:
    if not alias:
        return None
    norm = normalize_platform_domain(alias)
    if norm != alias:
        raise HTTPException(400, 'Diese Domain ist nicht als Alias für den Dienst eingerichtet.')
    if platform_aliases(db).get(alias) == service:
        return 'https://' + alias + path
    # Standard-Subdomains der eigenen Basis-Domain automatisch akzeptieren (z. B. social.demo2.sal-sys.de)
    _std_prefixes = {
        'social': ('social.',),
        'video': ('videos.', 'video.'),
        'music': ('music.', 'musik.'),
        'cloud': ('cloud.',),
        'pictures': ('photos.', 'pictures.', 'fotos.'),
        'chat': ('chat.',),
        'backend': ('backend.',),
        'artist': ('artist.',),
        'git': ('git.',),
    }
    if any(norm.startswith(p) for p in _std_prefixes.get(service, ())):
        pub_h = urllib.parse.urlsplit(os.getenv('SAL_PUBLIC_URL', '')).hostname or ''
        pub_h = pub_h.lower()
        for _pr in ('www.', 'agency.', 'sso.'):
            if pub_h.startswith(_pr):
                pub_h = pub_h[len(_pr):]
                break
        if pub_h and (norm.endswith('.' + pub_h) or norm == pub_h):
            return 'https://' + norm + path
    raise HTTPException(400, 'Diese Domain ist nicht als Alias für den Dienst eingerichtet.')


@app.get('/agency/chat-login')
def chat_login(request: Request, state: str = '', db: Session = Depends(get_db)):
    if not re.fullmatch(r'p?[a-f0-9]{64}', state):
        raise HTTPException(400, 'Ungültige Chat-Anmeldeanfrage.')
    headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        path = sso_return_path('chat', state, '')
        return RedirectResponse(sso_login_redirect_url(path, request), 303, headers=headers)
    now = datetime.utcnow()
    ticket = secrets.token_urlsafe(32)
    db.query(ChatLoginTicket).filter(ChatLoginTicket.expires <= now).delete(synchronize_session=False)
    db.add(ChatLoginTicket(digest=hashlib.sha256(ticket.encode()).hexdigest(), user_id=user.id,
                           state=state.removeprefix('p'), expires=now + timedelta(seconds=60)))
    db.commit()
    target = '/SALChat/' if state.startswith('p') else os.environ.get(
        'CHAT_PUBLIC_URL', 'https://chat.sal-sys.de').rstrip('/') + '/'
    return RedirectResponse(target + '#suite_ticket=' + ticket, 303, headers=headers)


@app.post('/agency/chat-identity')
def chat_identity(ticket: str = Form(...), db: Session = Depends(get_db)):
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', ticket):
        raise HTTPException(401, 'Ungültiges Ticket.')
    row = db.execute(text('DELETE FROM chat_login_tickets WHERE digest=:digest AND expires>:now '
                          'RETURNING user_id,state'), {'digest': hashlib.sha256(ticket.encode()).hexdigest(),
                                                       'now': datetime.utcnow()}).first()
    if not row:
        raise HTTPException(401, 'Chat-Anmeldung ungültig oder abgelaufen.')
    db.commit()
    user = db.get(User, row.user_id)
    if not user:
        raise HTTPException(401, 'Suite-Konto nicht gefunden.')
    return JSONResponse({'id': str(user.id), 'name': user.username, 'admin': user.username == 'sandro',
                         'state': row.state}, headers={'Cache-Control': 'no-store'})


@app.get('/agency/video-login')
def video_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = '', silent: int = 0):
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    callback = alias_callback(db, 'video', alias, '/sso/callback')
    user = get_current_user(request, db)
    if not user:
        if silent == 1:
            return RedirectResponse(('https://' + alias if callback else '/SALVideos') + '/login?sso_unavailable=1', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
        from modules.sal_sso_portal import sso_login_redirect_url
        return RedirectResponse(sso_login_redirect_url(sso_return_path('video', state, alias), request), status_code=303, headers={'Cache-Control': 'no-store'})
    token = jwt.encode({'sub': str(user.id), 'name': user.username, 'role': user.role,
                        'video_admin': user.username.casefold() == 'sandro', 'state': state,
                        'iss': 'sal-agency', 'aud': 'sal-videos', 'iat': int(time.time()),
                        'exp': int(time.time()) + 60}, os.getenv('SAL_VIDEO_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    return RedirectResponse((callback or '/SALVideos/sso/callback') + '?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/pbx-login')
def pbx_sso_authorize(request: Request, state: str = '', pbx_url: str = '', db: Session = Depends(get_db)):
    if not re.fullmatch(r'[A-Za-z0-9_-]{24,120}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    raw_pbx = (pbx_url or os.getenv('SAL_PBX_PUBLIC_URL', 'https://pbx.sal-sys.de')).strip().rstrip('/')
    if not re.fullmatch(r'https://[a-z0-9.-]+(?::[0-9]{1,5})?', raw_pbx):
        raise HTTPException(400, 'Ungültige PBX-Zieladresse (HTTPS erforderlich).')
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        ret = '/agency/pbx-login?' + urllib.parse.urlencode({'state': state, 'pbx_url': raw_pbx})
        return RedirectResponse(sso_login_redirect_url(ret, request), status_code=303, headers={'Cache-Control': 'no-store'})
    secret = os.getenv('SAL_PBX_SSO_SECRET', '').strip() or SECRET_SALT
    token = jwt.encode({
        'sub': str(user.id),
        'name': user.username,
        'email': getattr(user, 'email', '') or '',
        'role': 'admin' if (user.role == 'admin' or user.username.casefold() == 'sandro') else 'user',
        'state': state,
        'iss': 'sal-agency',
        'aud': 'sal-pbx',
        'iat': int(time.time()),
        'exp': int(time.time()) + 90,
    }, secret, algorithm='HS256')
    return RedirectResponse(raw_pbx + '/sso/callback?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/cloud-login')
def cloud_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = '', silent: int = 0):
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    clean_alias = (alias or '').strip().lower().rstrip('.')
    if clean_alias == 'cloud.sal-sys.de' or clean_alias.startswith('cloud.'):
        callback = f'https://{clean_alias}/sso/callback'
    else:
        callback = alias_callback(db, 'cloud', alias, '/sso/callback')
    user = get_current_user(request, db)
    if not user:
        if silent == 1:
            return RedirectResponse(('https://' + clean_alias if callback else '/SALCloud') + '/?sso_unavailable=1', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
        from modules.sal_sso_portal import sso_login_redirect_url
        return RedirectResponse(sso_login_redirect_url(sso_return_path('cloud', state, alias), request), status_code=303, headers={'Cache-Control': 'no-store'})
    token = jwt.encode({'sub': str(user.id), 'name': user.username, 'role': user.role,
                        'cloud_admin': user.role == 'admin' or user.username.casefold() == 'sandro', 'state': state,
                        'iss': 'sal-agency', 'aud': 'sal-cloud', 'iat': int(time.time()),
                        'exp': int(time.time()) + 60}, os.getenv('SAL_CLOUD_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    return RedirectResponse((callback or '/SALCloud/sso/callback') + '?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/backend-login')
def backend_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = ''):
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    clean_alias = (alias or '').strip().lower().rstrip('.')
    if clean_alias and (clean_alias.startswith('backend.') or clean_alias == 'backend.sal-sys.de'):
        callback = f'https://{clean_alias}/sso/callback'
    else:
        pub_be = (os.getenv('SAL_BACKEND_PUBLIC_URL') or '').strip().rstrip('/')
        callback = f'{pub_be}/sso/callback' if pub_be else '/SALBackend/sso/callback'
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        ret_q = urllib.parse.urlencode({'state': state, 'alias': clean_alias})
        return RedirectResponse(sso_login_redirect_url(f'/agency/backend-login?{ret_q}', request), status_code=303, headers={'Cache-Control': 'no-store'})
    if user.role != 'admin':
        raise HTTPException(403, 'SAL Backend ist nur für Administratoren zugänglich.')
    token = jwt.encode({
        'sub': str(user.id), 'name': user.username, 'role': user.role, 'state': state,
        'iss': 'sal-agency', 'aud': 'sal-backend', 'iat': int(time.time()), 'exp': int(time.time()) + 60
    }, os.getenv('SAL_SUITE_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    return RedirectResponse(callback + '?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/artist-login')
def artist_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = ''):
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    clean_alias = (alias or '').strip().lower().rstrip('.')
    if clean_alias and (clean_alias.startswith('artist.') or clean_alias == 'artist.sal-sys.de'):
        callback = f'https://{clean_alias}/sso/callback'
    else:
        pub_ar = (os.getenv('SAL_ARTIST_PUBLIC_URL') or '').strip().rstrip('/')
        callback = f'{pub_ar}/sso/callback' if pub_ar else '/SALArtist/sso/callback'
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        ret_q = urllib.parse.urlencode({'state': state, 'alias': clean_alias})
        return RedirectResponse(sso_login_redirect_url(f'/agency/artist-login?{ret_q}', request), status_code=303, headers={'Cache-Control': 'no-store'})
    token = jwt.encode({
        'sub': str(user.id), 'name': user.username, 'role': user.role, 'state': state,
        'iss': 'sal-agency', 'aud': 'sal-artist', 'iat': int(time.time()), 'exp': int(time.time()) + 60
    }, os.getenv('SAL_SUITE_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    return RedirectResponse(callback + '?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/git-login')
def git_sso_authorize(request: Request, next: str = '', db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        ret_q = urllib.parse.urlencode({'next': next}) if next else ''
        ret_url = f'/agency/git-login?{ret_q}' if ret_q else '/agency/git-login'
        return RedirectResponse(sso_login_redirect_url(ret_url, request), status_code=303, headers={'Cache-Control': 'no-store'})
    pub_git = (os.getenv('SAL_GIT_PUBLIC_URL') or '').strip().rstrip('/')
    callback = f'{pub_git}/sso/callback' if pub_git else '/GIT/sso/callback'
    if next and (next.startswith('http://') or next.startswith('https://') or next.startswith('/GIT/')):
        callback = next
    token = jwt.encode({
        'sub': str(user.id),
        'username': user.username,
        'display_name': getattr(user, 'full_name', '') or user.username,
        'email': getattr(user, 'email', '') or '',
        'role': user.role,
        'iss': 'sal-agency',
        'aud': 'sal-git',
        'iat': int(time.time()),
        'exp': int(time.time()) + 60,
    }, os.getenv('SAL_SUITE_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    sep = '&' if '?' in callback else '?'
    return RedirectResponse(
        callback + sep + urllib.parse.urlencode({'token': token}),
        status_code=303,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )


@app.get('/agency/pictures-login')
def pictures_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = '', silent: int = 0, mount: str = ''):
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    clean_alias = (alias or '').strip().lower().rstrip('.')
    if clean_alias in ('photos.sal-sys.de', 'pictures.sal-sys.de', 'fotos.sal-sys.de') or clean_alias.startswith(('photos.', 'pictures.', 'fotos.')):
        callback = f'https://{clean_alias}/sso/callback'
    else:
        callback = alias_callback(db, 'pictures', alias, '/sso/callback')
    default_cb = '/SALPhotos/sso/callback' if mount == 'photos' else '/SALPictures/sso/callback'
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        return RedirectResponse(sso_login_redirect_url(sso_return_path('pictures', state, alias, mount), request), status_code=303, headers={'Cache-Control': 'no-store'})
    token = jwt.encode({'sub': str(user.id), 'name': user.username, 'role': user.role,
                        'state': state, 'iss': 'sal-agency', 'aud': 'sal-pictures', 'iat': int(time.time()),
                        'exp': int(time.time()) + 60}, os.getenv('SAL_PICTURES_SSO_SECRET', SECRET_SALT), algorithm='HS256')
    return RedirectResponse((callback or default_cb) + '?' + urllib.parse.urlencode({'token': token}),
                            status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


@app.get('/agency/music-login')
def music_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = '', silent: int = 0):
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    callback = alias_callback(db, 'music', alias, '/sso/callback')
    user = get_current_user(request, db)
    if not user:
        if silent == 1:
            return RedirectResponse(('https://' + alias if callback else '/SALMUSIC') + '/login?sso_unavailable=1', status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
        from modules.sal_sso_portal import sso_login_redirect_url
        return RedirectResponse(sso_login_redirect_url(sso_return_path('music', state, alias), request), status_code=303, headers={'Cache-Control':'no-store'})
    key = (os.getenv('SAL_MUSIC_SSO_SECRET') or os.getenv('SAL_MUSIC_API_KEY', '')).strip()
    base = (os.getenv('SAL_MUSIC_PUBLIC_URL', '').strip() or os.getenv('SAL_PUBLIC_URL', '').strip()).rstrip('/')
    try:
        parts = urllib.parse.urlsplit(base)
        if not key or parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError()
    except ValueError:
        raise HTTPException(503, 'SAL Music ist noch nicht vollständig eingerichtet.')
    token = jwt.encode({'sub':str(user.id), 'name':user.username, 'role':user.role,
                        'music_admin': user.username.casefold() == 'sandro', 'state':state, 'iss':'sal-agency',
                        'aud':'sal-music-sso', 'iat':int(time.time()), 'exp':int(time.time()) + 60}, key, algorithm='HS256')
    if base.lower().endswith('/salmusic') or (os.getenv('SAL_MUSIC_PUBLIC_URL', '').strip() and os.getenv('SAL_USE_SUBDOMAINS', '').lower() == 'true'):
        default_music_cb = base + '/sso/callback'
    else:
        default_music_cb = base + '/SALMUSIC/sso/callback'
    return RedirectResponse((callback or default_music_cb) + '?' + urllib.parse.urlencode({'token':token}), status_code=303,
                            headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})


@app.get('/agency/ai-login')
def ai_studio_sso_authorize(request: Request, state: str = '', return_to: str = '', db: Session = Depends(get_db)):
    """SAL Suite SSO-Endpunkt für SAL AI Studio V2 (https://ai.sal-sys.de / LAN)."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    parts = urllib.parse.urlsplit((return_to or '').strip())
    host = (parts.hostname or '').lower()
    allowed_cb = (
        parts.scheme in ('https', 'http')
        and parts.path == '/sso/callback'
        and not parts.username
        and not parts.password
        and (
            host == 'sal-sys.de'
            or host.endswith('.sal-sys.de')
            or host in ('localhost', '127.0.0.1')
            or host.startswith(('10.', '192.168.', '172.'))
        )
    )
    if not allowed_cb:
        raise HTTPException(400, 'Ungültige Rücksprung-Adresse für SAL AI Studio.')
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        next_path = '/agency/ai-login?' + urllib.parse.urlencode({'state': state, 'return_to': return_to})
        return RedirectResponse(sso_login_redirect_url(next_path, request), status_code=303, headers={'Cache-Control': 'no-store'})
    key = (os.getenv('SAL_AI_SSO_SECRET') or os.getenv('SAL_MUSIC_SSO_SECRET') or os.getenv('SAL_MUSIC_API_KEY') or SECRET_SALT).strip()
    token = jwt.encode(
        {
            'sub': str(user.id),
            'name': user.username,
            'role': user.role,
            'music_admin': user.username.casefold() == 'sandro' or user.role == 'admin',
            'state': state,
            'iss': 'sal-agency',
            'aud': 'sal-ai-sso',
            'iat': int(time.time()),
            'exp': int(time.time()) + 300,
        },
        key,
        algorithm='HS256',
    )
    return RedirectResponse(
        return_to + '?' + urllib.parse.urlencode({'token': token, 'state': state}),
        status_code=303,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )

@app.get('/agency/social-login')
def social_sso_authorize(request: Request, state: str = '', db: Session = Depends(get_db), alias: str = ''):
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', state):
        raise HTTPException(400, 'Ungültige Anmeldeanfrage.')
    callback = alias_callback(db, 'social', alias, '/suite/callback')
    user = get_current_user(request, db)
    if not user:
        from modules.sal_sso_portal import sso_login_redirect_url
        return RedirectResponse(sso_login_redirect_url(sso_return_path('social', state, alias), request), status_code=303, headers={'Cache-Control':'no-store'})
    token = jwt.encode({'sub':str(user.id), 'name':user.username, 'role':user.role,
                        'social_admin': user.username.casefold() == 'sandro', 'state':state,
                        'iss':'sal-agency', 'aud':'sal-social', 'iat':int(time.time()), 'exp':int(time.time())+60}, SECRET_SALT, algorithm='HS256')
    return RedirectResponse((callback or '/SALSocial/suite/callback') + '?' + urllib.parse.urlencode({'token':token}), status_code=303, headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})

def get_active_work_session(db: Session, username: str):
    return db.query(WorkTimeLog).filter(WorkTimeLog.username == username, WorkTimeLog.status.in_(["working", "paused"])).order_by(WorkTimeLog.id.desc()).first()

def format_status_badge(status: str, wait_reason: str = "", to_t02: bool = False, is_prio: bool = False, is_final: bool = False) -> str:
    prio_html = '<span class="badge bg-prio" style="margin-right:4px;">🔥 PRIO</span>' if is_prio else ""
    if status == "cancelled":
        return prio_html + '<span class="badge bg-slate">✖ Vorgang abgebrochen</span>'
    if is_final or status in ("closed", "credit_note"):
        if status == "credit_note":
            return prio_html + '<span class="badge bg-emerald">💰 GS Gutschrift erstellt (Auftrag erledigt)</span>'
        return prio_html + '<span class="badge bg-green">✅ Auftrag komplett abgeschlossen</span>'
    elif status == "waiting":
        reason_txt = f" ({html.escape(wait_reason)})" if wait_reason else ""
        return prio_html + f'<span class="badge bg-amber">⏳ Warteposition{reason_txt}</span>'
    elif status == "technik02" or to_t02:
        return prio_html + '<span class="badge bg-purple">🔧 An Technik02 übergeben</span>'
    elif status == "draft_t01":
        return prio_html + '<span class="badge bg-cyan">📌 Zwischenstand (T01)</span>'
    return prio_html + '<span class="badge bg-blue">🛠️ Bearbeitungsschritt (In Bearb.)</span>'

STYLE = """
<style>
    * { box-sizing: border-box; }
    body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #f1f5f9; margin: 0; padding: 0; color: #1e293b; }
    .topbar { background: #0f172a; color: #fff; min-height: 76px; padding: 9px 20px; display: flex; justify-content: space-between; align-items: center; position: sticky; top: 0; z-index: 100; box-shadow: 0 2px 10px rgba(0,0,0,0.25); gap: 14px; flex-wrap: wrap; }
    .left-top-group { display: flex; align-items: center; gap: 12px; }
    .brand { font-size: 16px; font-weight: 700; color: #fff; text-decoration: none; display: flex; align-items: center; gap: 6px; white-space: nowrap; }
    .time-widget { background: #1e293b; border: 1px solid #334155; padding: 5px 10px; border-radius: 8px; display: flex; align-items: center; gap: 8px; font-size: 12px; }
    .time-widget .timer-display { font-family: monospace; font-size: 14px; font-weight: 800; color: #38bdf8; min-width: 70px; }
    .time-widget button { padding: 5px 9px; font-size: 11px; border-radius: 5px; }
    .nav { display: flex; gap: 7px; align-items: center; flex-wrap: wrap; }
    .nav a { color: #cbd5e1; text-decoration: none; padding: 11px 15px; border-radius: 8px; font-size: 15px; font-weight: 700; white-space: nowrap; }
    .nav a:hover, .nav a.active { background: #1e293b; color: #38bdf8; }
    .nav a.help-btn { background: #0284c7; color: #fff; }
    .right-info { display: flex; align-items: center; gap: 8px; font-size: 12px; white-space: nowrap; flex-wrap: wrap; }
    .profile-menu { position: relative; }
    .profile-menu summary { list-style: none; display: flex; align-items: center; gap: 7px; cursor: pointer; font-weight: 700; }
    .profile-menu summary::-webkit-details-marker { display: none; }
    .profile-avatar { width: 34px; height: 34px; border-radius: 50%; object-fit: cover; background: #334155; border: 2px solid #64748b; display: inline-flex; align-items: center; justify-content: center; font-size: 20px; }
    .profile-menu-list { position: absolute; right: 0; top: calc(100% + 9px); min-width: 220px; max-width: min(440px, calc(100vw - 20px)); max-height: calc(100vh - 90px); overflow-y: auto; background: #fff; border: 1px solid #cbd5e1; border-radius: 9px; box-shadow: 0 12px 30px rgba(15,23,42,.25); padding: 6px; z-index: 200; }
    .profile-menu-list a { display: block; padding: 10px 12px; color: #1e293b; text-decoration: none; border-radius: 6px; font-weight: 600; }
    .profile-menu-list a:hover { background: #eff6ff; color: #1d4ed8; }
    .counter-pill { background: linear-gradient(135deg, #2563eb, #1d4ed8); color: #fff; padding: 5px 10px; border-radius: 16px; font-weight: 700; font-size: 11.5px; }
    .counter-pill-purple { background: linear-gradient(135deg, #7c3aed, #6d28d9); color: #fff; padding: 5px 10px; border-radius: 16px; font-weight: 700; font-size: 11.5px; }
    .counter-pill-green { background: linear-gradient(135deg, #059669, #047857); color: #fff; padding: 5px 10px; border-radius: 16px; font-weight: 700; font-size: 11.5px; }
    .layout { display: grid; grid-template-columns: 280px 1fr 340px; min-height: calc(100vh - 66px); }
    .layout.messages-page { grid-template-columns: 280px minmax(0, 1fr); padding: 20px; }
    .messages-page .main-area { display: none; }
    .messages-page .left-sidebar { display: flex; height: calc(100vh - 106px); top: 86px; border: 1px solid #cbd5e1; border-radius: 10px; }
    .messages-page .chat-sidebar { grid-column: 2; width: 100%; max-width: 1200px; height: calc(100vh - 106px); margin: 0 auto; border: 1px solid #cbd5e1; border-radius: 10px; overflow: hidden; }
    .left-sidebar { background: #fff; border-right: 1px solid #cbd5e1; height: calc(100vh - 66px); position: sticky; top: 66px; overflow-y: auto; display: flex; flex-direction: column; }
    .left-header { padding: 12px 14px; background: #1e293b; color: #fff; font-weight: 700; font-size: 13px; display: flex; justify-content: space-between; align-items: center; }
    .group-title { padding: 8px 12px; font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.4px; border-bottom: 1px solid #e2e8f0; border-top: 1px solid #e2e8f0; }
    .gt-t01 { background: #dbeafe; color: #1e40af; }
    .gt-t02 { background: #f3e8ff; color: #6b21a8; }
    .gt-wait { background: #fef3c7; color: #92400e; }
    .open-item { display: block; padding: 9px 12px; border-bottom: 1px solid #f1f5f9; text-decoration: none; color: #1e293b; transition: 0.15s; font-size: 13px; }
    .open-item:hover { background: #f8fafc; }
    .open-item.active-inv { background: #eff6ff; border-left: 4px solid #2563eb; }
    .open-item.prio-inv { background: #fef2f2; border-left: 4px solid #dc2626; }
    .open-item.overdue-return { background: #fee2e2; border-left: 4px solid #b91c1c; }
    .open-item .inv-line { display: flex; justify-content: space-between; font-weight: 700; color: #0f172a; margin-bottom: 3px; align-items: center; }
    .open-item .sub-line { font-size: 11px; color: #64748b; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .return-item-row, .invoice-draft-item { position: relative; }
    .return-item-row > .open-item, .invoice-draft-item > .open-item { padding-right: 38px; }
    .sidebar-cancel-btn { position: absolute; right: 7px; top: 7px; width: 23px; height: 23px; padding: 0; border: 1px solid #fecaca; border-radius: 5px; background: #fff; color: #dc2626; font-size: 17px; line-height: 20px; font-weight: 800; cursor: pointer; }
    .sidebar-cancel-btn:hover { background: #fee2e2; }
    .invoice-form-cancel { padding: 3px 8px; font-size: 16px; line-height: 18px; }
    .main-area { padding: 20px; max-width: 1200px; width: 100%; margin: 0 auto; }
    .chat-sidebar { background: #fff; border-left: 1px solid #cbd5e1; display: flex; flex-direction: column; height: calc(100vh - 66px); position: sticky; top: 66px; }
    .chat-header { padding: 11px 14px; background: #1e293b; color: #fff; font-weight: 700; font-size: 13px; display: flex; justify-content: space-between; align-items: center; }
    .chat-tabs { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; padding: 8px; background: #0f172a; border-bottom: 1px solid #334155; }
    .chat-tab-btn { position: relative; background: #1e293b; color: #cbd5e1; border: 1px solid #334155; padding: 6px 6px; border-radius: 5px; font-size: 11px; font-weight: 600; cursor: pointer; text-align: center; transition: 0.15s; display: flex; justify-content: center; align-items: center; gap: 4px; }
    .chat-tab-btn:hover { background: #334155; color: #fff; }
    .chat-tab-btn.active { background: #2563eb; color: #fff; border-color: #38bdf8; }
    .unread-badge { background: #ef4444; color: #fff; font-size: 10px; font-weight: 800; padding: 1px 5px; border-radius: 10px; }
    .chat-channel-banner { background: #eff6ff; color: #1e40af; padding: 6px 12px; font-size: 11px; font-weight: 700; border-bottom: 1px solid #bfdbfe; text-align: center; }
    .chat-messages { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 10px; background: #f8fafc; }
    .chat-msg { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px 12px; font-size: 13px; white-space: pre-wrap; }
    .chat-msg.important { background: #fef2f2; border: 2px solid #dc2626; }
    .chat-msg .imp-banner { background: #dc2626; color: #fff; font-size: 10px; font-weight: 800; padding: 2px 7px; border-radius: 4px; display: inline-block; margin-bottom: 5px; }
    .chat-msg .meta { font-size: 11px; color: #64748b; margin-bottom: 4px; display: flex; justify-content: space-between; }
    .chat-msg .meta b { color: #0f172a; }
    .chat-input-area { padding: 10px; border-top: 1px solid #e2e8f0; background: #fff; display: flex; flex-direction: column; gap: 6px; }
    .card { background: #fff; border-radius: 10px; padding: 18px 20px; box-shadow: 0 2px 8px rgba(0,0,0,0.05); margin-bottom: 18px; }
    .admin-workspace, .admin-layout { display: grid; grid-template-columns: 235px minmax(0, 1fr); gap: 18px; align-items: start; }
    .admin-content { min-width: 0; }
    .admin-subnav { display: flex; flex-direction: column; gap: 5px; background: #0f172a; padding: 12px 10px; border-radius: 10px; position: sticky; top: 82px; box-shadow: 0 4px 12px rgba(0,0,0,0.12); }
    .admin-subnav .admin-menu-title { color: #94a3b8; font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.5px; padding: 4px 10px 8px 10px; border-bottom: 1px solid #1e293b; margin-bottom: 4px; }
    .admin-subnav a { color: #cbd5e1; text-decoration: none; padding: 9px 12px; border-radius: 6px; font-size: 12.5px; font-weight: 600; transition: 0.15s; display: flex; align-items: center; gap: 8px; }
    .admin-subnav a:hover { background: #1e293b; color: #fff; }
    .admin-subnav a.active { background: #2563eb; color: #fff; box-shadow: 0 2px 6px rgba(37,99,235,0.35); }
    .task-banner { background: #fff; border: 2px solid #3b82f6; border-radius: 10px; margin-bottom: 18px; overflow: hidden; }
    .task-banner-header { background: linear-gradient(90deg, #1e3a8a, #2563eb); color: #fff; padding: 10px 16px; display: flex; justify-content: space-between; align-items: center; cursor: pointer; user-select: none; }
    .task-banner-body { padding: 12px 16px; background: #f8fafc; }
    .task-row { display: flex; align-items: center; justify-content: space-between; padding: 7px 10px; background: #fff; border: 1px solid #e2e8f0; border-radius: 6px; margin-bottom: 6px; }
    .profile-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(230px,1fr)); gap: 14px; }
    .profile-stat { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 9px; padding: 14px; }
    .profile-stat strong { display: block; font-size: 24px; color: #0f172a; }
    .task-row.done span.task-txt { text-decoration: line-through; color: #94a3b8; }
    .task-link-progress { display:inline-flex; align-items:center; gap:6px; max-width:300px; padding:4px 7px; border-radius:5px; background:#dbeafe; color:#1e40af; font-size:11px; font-weight:650; text-decoration:none; }
    .task-link-progress span { width:62px; height:6px; overflow:hidden; border-radius:4px; background:#bfdbfe; }.task-link-progress span i { display:block; height:100%; background:#2563eb; }.task-link-progress.single { background:#ecfdf5; color:#047857; }
    .progress-wrap { background: #e2e8f0; height: 10px; border-radius: 6px; overflow: hidden; width: 140px; display: inline-block; vertical-align: middle; }
    .progress-bar { background: #16a34a; height: 100%; transition: 0.3s; }
    .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin-bottom: 18px; }
    .kpi-box { background: #fff; border-radius: 10px; padding: 15px 18px; box-shadow: 0 2px 8px rgba(0,0,0,0.05); border-top: 4px solid #2563eb; }
    .kpi-box .kpi-title { font-size: 12px; color: #64748b; font-weight: 700; text-transform: uppercase; }
    .kpi-box .kpi-val { font-size: 26px; font-weight: 800; color: #0f172a; margin: 5px 0 2px 0; }
    .kpi-box .kpi-sub { font-size: 12px; color: #475569; }
    h2, h3, h4 { margin-top: 0; color: #0f172a; }
    input, select, textarea, button { padding: 8px 11px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; font-family: inherit; }
    textarea { width: 100%; min-height: 95px; resize: vertical; }
    button, .btn { background: #2563eb; color: #fff; border: none; cursor: pointer; font-weight: 600; text-decoration: none; display: inline-flex; align-items: center; gap: 6px; padding: 8px 14px; border-radius: 6px; font-size: 13px; }
    button:hover, .btn:hover { background: #1d4ed8; }
    .btn-cyan { background: #0891b2; } .btn-cyan:hover { background: #0e7490; }
    .btn-success { background: #16a34a; } .btn-success:hover { background: #15803d; }
    .btn-emerald { background: #059669; } .btn-emerald:hover { background: #047857; }
    .btn-amber { background: #d97706; } .btn-amber:hover { background: #b45309; }
    .btn-purple { background: #7c3aed; } .btn-purple:hover { background: #6d28d9; }
    .btn-danger { background: #dc2626; } .btn-danger:hover { background: #b91c1c; }
    .btn-secondary { background: #475569; } .btn-secondary:hover { background: #334155; }
    .tag-chip { background: #e0f2fe; color: #0369a1; border: 1px solid #bae6fd; padding: 4px 10px; border-radius: 16px; font-size: 12px; font-weight: 600; cursor: pointer; display: inline-block; margin: 0 5px 5px 0; transition: 0.15s; }
    .tag-chip:hover { background: #0284c7; color: #fff; }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
    th, td { padding: 9px 11px; text-align: left; border-bottom: 1px solid #e2e8f0; vertical-align: top; }
    th { background: #f8fafc; font-weight: 600; color: #475569; }
    .badge { padding: 3px 8px; border-radius: 5px; font-size: 11px; font-weight: 600; display: inline-block; }
    .bg-prio { background: #dc2626; color: #fff; font-weight: 800; }
    .bg-green { background: #dcfce7; color: #166534; }
    .bg-emerald { background: #d1fae5; color: #065f46; border: 1px solid #34d399; }
    .bg-amber { background: #fef3c7; color: #92400e; }
    .bg-purple { background: #f3e8ff; color: #6b21a8; }
    .bg-blue { background: #dbeafe; color: #1e40af; }
    .bg-cyan { background: #cffafe; color: #155e75; border: 1px solid #67e8f9; }
    .bg-slate { background: #e2e8f0; color: #334155; }
    .timeline-item { border-left: 3px solid #2563eb; margin-bottom: 12px; background: #f8fafc; padding: 11px 14px; border-radius: 0 8px 8px 0; }
    .timeline-item.prio-border { border-left: 4px solid #dc2626; background: #fff5f5; }
    .img-gallery { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 10px; }
    .img-card { border: 1px solid #cbd5e1; border-radius: 6px; padding: 5px; background: #fff; text-align: center; width: 135px; }
    .img-card img { width: 123px; height: 90px; object-fit: cover; border-radius: 4px; display: block; margin-bottom: 4px; }
    .img-card .img-stage { font-size: 10px; font-weight: 700; padding: 2px 5px; border-radius: 3px; display: inline-block; }
    .stage-in { background: #dbeafe; color: #1e40af; }
    .stage-out { background: #dcfce7; color: #166534; }
    .alert { background: #dcfce7; color: #166534; padding: 11px 15px; border-radius: 6px; margin-bottom: 16px; font-weight: 600; }
    .draft-notice { background: #ecfeff; border: 1px solid #67e8f9; color: #0e7490; padding: 10px 14px; border-radius: 6px; margin-bottom: 14px; font-size: 13px; font-weight: 600; }
    .device-row { display: grid; grid-template-columns: 135px 95px 1fr 1fr 1.1fr auto; gap: 8px; align-items: end; background: #f8fafc; padding: 10px; border-radius: 8px; border: 1px solid #cbd5e1; margin-bottom: 8px; }
    .mobile-drawer-btn { display: none; background: #1e293b; color: #f8fafc; border: 1px solid #334155; padding: 8px 11px; border-radius: 8px; font-size: 13px; font-weight: 700; cursor: pointer; align-items: center; gap: 5px; white-space: nowrap; }
    .mobile-drawer-btn:hover { background: #334155; color: #fff; }
    .mobile-drawer-close { display: none; background: #334155; color: #fff; border: 0; border-radius: 6px; padding: 4px 10px; font-size: 14px; font-weight: 700; cursor: pointer; }
    .mobile-drawer-backdrop { display: none; position: fixed; inset: 0; background: rgba(15, 23, 42, 0.55); z-index: 290; backdrop-filter: blur(2px); }
    body.mobile-left-open .mobile-drawer-backdrop, body.mobile-chat-open .mobile-drawer-backdrop { display: block; }
    body.mobile-left-open, body.mobile-chat-open { overflow: hidden; }
    .main-area { min-width: 0; }
    .card { max-width: 100%; overflow-wrap: anywhere; }
    .card > table { display: block; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    .mobile-sidebar-bar { display: none; padding: 10px 14px; background: #0f172a; color: #fff; font-weight: 700; font-size: 14px; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; }
    @media (max-width: 1200px) {
        .layout { grid-template-columns: 250px minmax(0, 1fr); }
        #mobile-chat-toggle { display: inline-flex; }
        .chat-sidebar { position: fixed; top: 0; right: 0; bottom: 0; width: min(360px, 92vw); height: 100dvh; z-index: 300; transform: translateX(105%); transition: transform 0.22s ease; box-shadow: -8px 0 30px rgba(15, 23, 42, 0.35); }
        body.mobile-chat-open .chat-sidebar { transform: translateX(0); }
        .chat-sidebar .mobile-drawer-close { display: inline-flex; }
        .layout.messages-page .chat-sidebar { position: static; transform: none; width: 100%; height: calc(100vh - 120px); box-shadow: none; z-index: auto; }
        .layout.messages-page #mobile-chat-toggle { display: none; }
    }
    @media (max-width: 1024px) {
        .layout, .layout.messages-page { grid-template-columns: minmax(0, 1fr); }
        .layout.messages-page { padding: 12px; }
        #mobile-left-toggle { display: inline-flex; }
        .left-sidebar { position: fixed; top: 0; left: 0; bottom: 0; width: min(310px, 88vw); height: 100dvh; z-index: 300; transform: translateX(-105%); transition: transform 0.22s ease; box-shadow: 8px 0 30px rgba(15, 23, 42, 0.35); }
        body.mobile-left-open .left-sidebar { transform: translateX(0); }
        .mobile-sidebar-bar, .left-sidebar .mobile-drawer-close { display: flex; }
        .layout.messages-page .left-sidebar { display: flex; top: 0; height: 100dvh; border-radius: 0; border: 0; }
        .layout.messages-page .chat-sidebar { grid-column: 1; height: calc(100dvh - 140px); }
        .topbar { padding: 8px 12px; gap: 8px; min-height: auto; }
        .left-top-group { flex: 1 1 auto; min-width: 0; gap: 8px; }
        .left-top-group .time-widget, .left-top-group #server-clock { display: none; }
        .brand { font-size: 14px; overflow: hidden; text-overflow: ellipsis; }
        .nav { order: 3; width: 100%; flex-wrap: nowrap; overflow-x: auto; -webkit-overflow-scrolling: touch; padding: 4px 0 2px; gap: 6px; scrollbar-width: thin; }
        .nav a { padding: 8px 12px; font-size: 13.5px; flex: 0 0 auto; }
        .right-info { gap: 6px; }
        .main-area { padding: 12px; }
        .kpi-grid { grid-template-columns: repeat(2, 1fr); }
    }
    @media (max-width: 900px) {
        .admin-workspace, .admin-layout, .profile-workspace, .task-manager, .notes-layout, .sc-layout, .ct-layout, .sal-dav-layout, .vault {
            grid-template-columns: minmax(0, 1fr) !important;
            gap: 12px !important;
        }
        .admin-subnav {
            position: static !important;
            max-height: none !important;
            flex-direction: row !important;
            flex-wrap: nowrap;
            overflow-x: auto;
            -webkit-overflow-scrolling: touch;
            padding: 8px !important;
            gap: 6px !important;
        }
        .admin-subnav .admin-menu-title { display: none; }
        .admin-subnav a { white-space: nowrap; flex: 0 0 auto; padding: 8px 12px !important; }
        .admin-subnav.platforms-subnav {
            flex-direction: column !important;
            flex-wrap: nowrap;
            overflow-x: visible;
            gap: 8px !important;
            padding: 10px !important;
        }
        .admin-subnav.platforms-subnav .platform-menu-group {
            display: flex;
            flex-wrap: nowrap;
            overflow-x: auto;
            -webkit-overflow-scrolling: touch;
            align-items: center;
            gap: 6px;
            padding-top: 8px;
            margin-top: 4px;
        }
        .admin-subnav.platforms-subnav .platform-menu-group:first-child { padding-top: 0; margin-top: 0; }
        .admin-subnav.platforms-subnav .platform-menu-group .admin-menu-title {
            display: block !important;
            flex: 0 0 auto;
            padding: 4px 8px 4px 2px !important;
            white-space: nowrap;
        }
        .device-row { grid-template-columns: 1fr; }
        .sr-cards { grid-template-columns: minmax(0, 1fr) !important; }
    }
    @media (max-width: 640px) {
        .main-area { padding: 8px; }
        .card { padding: 14px 12px; border-radius: 8px; margin-bottom: 12px; }
        .card h1 { font-size: 1.3rem; line-height: 1.25; }
        .kpi-grid { grid-template-columns: 1fr; }
        .generator-grid { grid-template-columns: 1fr !important; }
        .task-banner-header { flex-wrap: wrap; gap: 8px; font-size: 13px; padding: 10px 12px; }
        .task-row { flex-direction: column; align-items: flex-start; gap: 6px; }
        .profile-menu summary span:nth-of-type(1) { max-width: 90px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        input:not([type="checkbox"]):not([type="radio"]), select, textarea { font-size: 16px; max-width: 100%; }
        button, .btn { min-height: 38px; }
        th, td { padding: 7px 8px; font-size: 12.5px; }
        .task-drawer-button { left: 10px; bottom: 10px; width: 46px; height: 46px; font-size: 20px; }
    }
    /* === SAL Suite Unified Modern Design System === */
    :root { --sal-bg: #f1f5f9; --sal-surface: #ffffff; --sal-border: #e2e8f0; --sal-text: #0f172a; --sal-muted: #64748b; --sal-accent: #2563eb; --sal-accent-hover: #1d4ed8; --sal-dark: #0f172a; --sal-radius: 12px; }
    body { font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif; background: var(--sal-bg); color: var(--sal-text); -webkit-font-smoothing: antialiased; }
    .card { border: 1px solid var(--sal-border); border-radius: 14px; padding: 22px 24px; box-shadow: 0 4px 20px rgba(15,23,42,0.05); }
    .card h1 { font-size: 1.55rem; letter-spacing: -0.02em; margin: 0 0 14px; }
    .admin-subnav { border-radius: 14px; border: 1px solid #1e293b; padding: 14px 12px; }
    .admin-subnav a { border-radius: 8px; padding: 9px 12px; }
    input, select, textarea { border-radius: 8px; border: 1px solid #cbd5e1; transition: border-color .15s ease, box-shadow .15s ease; }
    input:focus, select:focus, textarea:focus { border-color: var(--sal-accent); box-shadow: 0 0 0 3px rgba(37,99,235,0.16); outline: none; }
    button, .btn { border-radius: 8px; transition: background .15s ease, transform .1s ease, box-shadow .15s ease; }
    button:active, .btn:active { transform: translateY(1px); }
    table { border-radius: 10px; overflow: hidden; }
    th { font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.04em; background: #f8fafc; color: #475569; border-bottom: 1px solid #e2e8f0; }
    tbody tr:hover td { background: #f8fafc; }
    .alert { border: 1px solid #86efac; border-radius: 10px; }
</style>
"""

def build_time_widget_html(db: Session, user: User) -> str:
    active = get_active_work_session(db, user.username)
    if not active:
        return """
        <div class="time-widget">
            <span style="color:#94a3b8;">⏱️ Zeit: Inaktiv</span>
            <form method="post" action="/time/start" style="margin:0;">
                <button type="submit" class="btn-success">▶️ Arbeit starten</button>
            </form>
        </div>
        """
    net_sec, pause_sec = calc_work_net_and_pause(active)
    if active.status == "working":
        return f"""
        <div class="time-widget" style="border-color:#22c55e;">
            <span title="Aktive Netto-Arbeitszeit">🟢 <b>Arbeit läuft:</b> <span id="live-work-timer" class="timer-display" data-sec="{net_sec}" data-state="working">{format_seconds_hm(net_sec)}</span></span>
            <form method="post" action="/time/pause" style="margin:0;">
                <button type="submit" class="btn-amber">⏸️ Pause</button>
            </form>
            <form method="post" action="/time/stop" style="margin:0;" onsubmit="return confirm('Arbeitszeit für heute wirklich beenden (Feierabend)?');">
                <button type="submit" class="btn-danger">⏹️ Beenden</button>
            </form>
        </div>
        """
    else:
        return f"""
        <div class="time-widget" style="border-color:#f59e0b;background:#451a03;">
            <span title="Pausenmodus aktiv">🟠 <b>In Pause</b> (Arbeit: {format_seconds_hm(net_sec)} | Pause: <span id="live-work-timer" class="timer-display" data-sec="{pause_sec}" data-state="paused">{format_seconds_hm(pause_sec)}</span>)</span>
            <form method="post" action="/time/pause" style="margin:0;">
                <button type="submit" class="btn-success">▶️ Weiterarbeiten</button>
            </form>
            <form method="post" action="/time/stop" style="margin:0;">
                <button type="submit" class="btn-danger">⏹️ Beenden</button>
            </form>
        </div>
        """

def build_task_tree(tasks):
    task_ids = {task.id for task in tasks}
    children_by_parent = {}
    roots = []
    for task in tasks:
        if task.parent_id and task.parent_id in task_ids:
            children_by_parent.setdefault(task.parent_id, []).append(task)
        else:
            roots.append(task)
    sort_key = lambda task: (bool(task.is_done), task.sort_order, task.due_at or datetime.max, -task.id)
    roots.sort(key=sort_key)
    for children in children_by_parent.values():
        children.sort(key=sort_key)
    return roots, children_by_parent

def task_due_badge(task) -> str:
    if not task.due_at:
        return ""
    overdue = not task.is_done and task.due_at < datetime.now()
    badge_class = "bg-prio" if overdue else ("bg-green" if task.is_done else "bg-amber")
    prefix = "⚠️ Überfällig:" if overdue else "🕒 Ziel:"
    return f'<span class="badge {badge_class}">{prefix} {task.due_at.strftime("%d.%m.%Y %H:%M")}</span>'

def task_link_summary(db: Session, user: User, task: UserTask) -> str:
    if task.linked_list_id:
        task_list = db.get(PersonalTaskList, task.linked_list_id)
        if not task_list or task_list.owner_username != user.username:
            return '<small style="color:#b91c1c">Verknüpfte Liste nicht verfügbar</small>'
        linked = db.query(UserTask).filter_by(assigned_to=user.username, list_id=task_list.id).all()
        total, done = len(linked), sum(item.is_done for item in linked)
        progress = int(done * 100 / total) if total else 0
        return f'<a class="task-link-progress" href="/agency/tasks?list_id={task_list.id}">📋 {html.escape(task_list.name)} · {done}/{total} erledigt <span><i style="width:{progress}%"></i></span></a>'
    if task.linked_task_id:
        linked = db.get(UserTask, task.linked_task_id)
        if not linked or linked.assigned_to != user.username:
            return '<small style="color:#b91c1c">Verknüpfte Aufgabe nicht verfügbar</small>'
        status = '✔ Erledigt' if linked.is_done else '● Offen'
        url = f'/agency/tasks?list_id={linked.list_id}' if linked.list_id else '/agency/tasks'
        return f'<a class="task-link-progress single" href="{url}">🔗 {html.escape(linked.title or "Aufgabe")} · {status}</a>'
    return ''

def render_task_item(task, children, user=None, is_admin: bool = False, user_options: str = "", return_to: str = "", draggable: bool = False) -> str:
    return_to = return_to or ("/?tab=admin&sec=tasks" if is_admin else "/?tab=work")
    can_manage = is_admin or (
        user is not None
        and task.created_by == user.username
        and task.assigned_to == user.username
    )
    done_cls = "done" if task.is_done else ""
    checked = "checked" if task.is_done else ""
    status_text = (
        f"<small style='color:#64748b'>✔ {task.completed_at.strftime('%d.%m. %H:%M')}</small>"
        if task.is_done and task.completed_at
        else "<small style='color:#d97706;font-weight:600;'>Offen</small>"
    )
    assignee_badge = f'<span class="badge bg-blue">👤 {html.escape(task.assigned_to or "")}</span>' if is_admin else ""
    read_badge = (f'<span class="badge bg-green">Gelesen: {task.read_at.strftime("%d.%m.%Y %H:%M")}</span>' if task.read_at else '<span class="badge bg-amber">Ungelesen</span>') if is_admin else ''
    controls = ""
    if can_manage:
        assignee_field = ""
        if is_admin and not task.parent_id:
            current_user_option = f'value="{html.escape(task.assigned_to or "")}"'
            selected_options = user_options.replace(
                current_user_option,
                f'{current_user_option} selected',
                1
            )
            assignee_field = f"""
                <label style="font-size:11px;">Zugewiesen an</label>
                <select name="assigned_to" required>{selected_options}</select>
            """
        controls = f"""
        <details style="margin:5px 0 5px 30px;font-size:12px;">
            <summary style="cursor:pointer;color:#2563eb;font-weight:600;">✏️ Aufgabe bearbeiten</summary>
            <form method="post" action="/tasks/update" style="display:flex;gap:6px;flex-wrap:wrap;align-items:end;margin-top:6px;">
                <input type="hidden" name="task_id" value="{task.id}">
                <input type="hidden" name="return_to" value="{return_to}">
                <label style="font-size:11px;">Aufgabe<input name="title" value="{html.escape(task.title or '')}" required></label>
                <label style="font-size:11px;">Zieldatum & Uhrzeit<input type="datetime-local" name="due_at" value="{task.due_at.strftime('%Y-%m-%dT%H:%M') if task.due_at else ''}"></label>
                {assignee_field}
                <button type="submit" class="btn-cyan" style="padding:6px 10px;">Speichern</button>
            </form>
            {f'''<form method="post" action="/tasks/delete" onsubmit="return confirm('Aufgabe und Unteraufgaben löschen?');" style="margin-top:5px;">
                <input type="hidden" name="task_id" value="{task.id}">
                <input type="hidden" name="return_to" value="{return_to}">
                <button type="submit" class="btn-danger" style="padding:5px 9px;font-size:11px;">Aufgabe löschen</button>
            </form>''' if is_admin or (user is not None and task.created_by == user.username and task.assigned_to == user.username) else ''}
        </details>
        """

    subtask_form = ""
    can_add_subtask = not task.parent_id and (
        is_admin or (
            user is not None
            and task.assigned_to == user.username
            and task.created_by == user.username
        )
    )
    if can_add_subtask:
        subtask_form = f"""
        <details style="margin:5px 0 7px 30px;font-size:12px;">
            <summary style="cursor:pointer;color:#0369a1;font-weight:600;">＋ Unteraufgabe hinzufügen</summary>
            <form method="post" action="/tasks/create" style="display:flex;gap:6px;flex-wrap:wrap;align-items:end;margin-top:6px;">
                <input type="hidden" name="parent_id" value="{task.id}">
                <input type="hidden" name="return_to" value="{return_to}">
                <input name="title" placeholder="Unteraufgabe..." required>
                <label style="font-size:11px;">Zieldatum & Uhrzeit<input type="datetime-local" name="due_at"></label>
                <button type="submit" class="btn-cyan" style="padding:6px 10px;">Hinzufügen</button>
            </form>
        </details>
        """

    child_html = "".join(
        render_task_item(child, [], user=user, is_admin=is_admin, user_options=user_options, return_to=return_to, draggable=draggable)
        for child in children
    )
    return f"""
    <div class="task-item" data-task-id="{task.id}" data-parent-id="{task.parent_id or ''}" {'draggable="true"' if draggable else ''} style="margin-bottom:7px;">
        <div class="task-row {done_cls}">
            <label style="display:flex;align-items:center;gap:10px;cursor:pointer;flex:1;font-size:13px;font-weight:500;">
                <input type="checkbox" {checked} onchange="toggleTask({task.id}, this.checked, this)" style="width:17px;height:17px;cursor:pointer;">
                <span class="task-txt">{html.escape(task.title or '')}</span>
            </label>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">{getattr(task, '_link_html', '')}{task_due_badge(task)}{assignee_badge}{read_badge}{status_text}</div>
        </div>
        {controls}
        {subtask_form}
        {f'<div {"data-task-sort" if draggable else ""} style="margin-left:24px;padding-left:10px;border-left:2px solid #dbeafe;">{child_html}</div>' if child_html else ''}
    </div>
    """

def build_task_rows(tasks, user=None, is_admin: bool = False, user_options: str = "", return_to: str = "", draggable: bool = False) -> str:
    roots, children_by_parent = build_task_tree(tasks)
    rows = "".join(
        render_task_item(
            task,
            children_by_parent.get(task.id, []),
            user=user,
            is_admin=is_admin,
            user_options=user_options,
            return_to=return_to,
            draggable=draggable
        )
        for task in roots
    )
    return f'<div data-task-sort>{rows}</div>' if draggable else rows

def build_user_task_box(db: Session, user: User) -> str:
    tasks = db.query(UserTask).filter(
        UserTask.assigned_to == user.username,
        UserTask.list_id.is_(None)
    ).order_by(UserTask.is_done.asc(), UserTask.id.desc()).all()
    for task in tasks:
        task._link_html = task_link_summary(db, user, task)
    personal_lists = db.query(PersonalTaskList).filter_by(owner_username=user.username).order_by(PersonalTaskList.name).all()
    linked_tasks = db.query(UserTask).filter(UserTask.assigned_to == user.username, UserTask.list_id.is_not(None)).order_by(UserTask.list_id, UserTask.id).all()
    link_options = ''.join(f'<option value="list:{item.id}">📋 Liste: {html.escape(item.name)}</option>' for item in personal_lists)
    link_options += ''.join(f'<option value="task:{item.id}">☑ Aufgabe: {html.escape(item.title or "")}</option>' for item in linked_tasks)
    total_t = len(tasks)
    done_t = sum(1 for task in tasks if task.is_done)
    pct = int((done_t / total_t) * 100) if total_t else 0
    unread = sum(1 for task in tasks if not task.read_at and task.created_by != user.username)
    rows = build_task_rows(tasks, user=user) or '<div style="padding:10px;color:#64748b;font-size:12px;">Noch keine Aufgaben. Lege deine erste eigene Aufgabe an.</div>'

    return f"""
    <div class="task-banner" id="task-banner" data-user="{html.escape(user.username)}">
        <div class="task-banner-header" onclick="toggleTaskBox()">
            <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
                <span style="font-weight:700;font-size:14px;">📋 Deine Aufgaben ({done_t} / {total_t} erledigt)</span>
                {f'<span class="badge bg-amber">{unread} neu</span>' if unread else ''}
                <div class="progress-wrap"><div class="progress-bar" style="width:{pct}%;"></div></div>
                <span style="font-size:12px;">{pct}%</span>
            </div>
            <span id="task-toggle-label" style="font-size:12px;background:rgba(255,255,255,0.18);padding:3px 9px;border-radius:4px;">▲ Einklappen</span>
        </div>
        <div id="task-banner-body" class="task-banner-body">
            {('<form method="post" action="/tasks/mark-read" style="margin-bottom:10px;"><button type="submit" class="btn-secondary">Aufgaben als gelesen markieren</button></form>' if unread else '')}
            <form method="post" action="/tasks/create" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
                <input type="hidden" name="return_to" value="/?tab=work">
                <input name="title" placeholder="Eigene Aufgabe hinzufügen..." required style="flex:1;min-width:180px;">
                <label style="font-size:11px;">Zieldatum & Uhrzeit<input type="datetime-local" name="due_at"></label>
                <button type="submit" class="btn-cyan" style="padding:7px 11px;">＋ Aufgabe</button>
            </form>
            {f'''<details style="margin:0 0 10px"><summary style="cursor:pointer;color:#2563eb;font-weight:650;">🔗 Liste oder Aufgabe verknüpfen</summary><form method="post" action="/tasks/link" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:7px;"><input type="hidden" name="return_to" value="/?tab=work"><select name="target" required><option value="">Auswählen …</option>{link_options}</select><button type="submit" class="btn-secondary">Verknüpfen</button></form></details>''' if link_options else ''}
            {rows}
        </div>
    </div>
    """

def build_task_manager(db: Session, user: User, selected_list_id: int | None) -> str:
    lists = db.query(PersonalTaskList).filter_by(owner_username=user.username).order_by(PersonalTaskList.name, PersonalTaskList.id).all()
    selected = next((item for item in lists if item.id == selected_list_id), None) if selected_list_id else None
    if selected_list_id and selected is None:
        raise HTTPException(404, "Aufgabenliste nicht gefunden.")
    tasks_query = db.query(UserTask).filter(UserTask.assigned_to == user.username)
    tasks = (tasks_query.filter(UserTask.list_id == selected.id).all() if selected
             else tasks_query.filter(UserTask.list_id.is_(None)).all())
    roots, children = build_task_tree(tasks)
    open_due = [task.due_at for task in tasks if not task.is_done and task.due_at]
    next_due = min(open_due).strftime("%d.%m.%Y %H:%M") if open_due else "Kein Termin"
    current_label = selected.name if selected else "Aktuelle Aufgaben"
    list_links = f'<a class="{"active" if selected is None else ""}" href="/agency/tasks">Aktuelle Aufgaben</a>' + ''.join(
        f'<a class="{"active" if selected and item.id == selected.id else ""}" href="/agency/tasks?list_id={item.id}">{html.escape(item.name)}</a>' for item in lists
    )
    return_to = f"/agency/tasks?list_id={selected.id}" if selected else "/agency/tasks"
    rows = build_task_rows(tasks, user=user, return_to=return_to, draggable=selected is not None)
    list_field = f'<input type="hidden" name="list_id" value="{selected.id}">' if selected else ''
    task_form = f'''<form method="post" action="/tasks/create" class="task-manager-add"><input type="hidden" name="return_to" value="{return_to}">{list_field}<input name="title" required placeholder="Neue Aufgabe hinzufügen"><label>Fällig<input type="datetime-local" name="due_at"></label><button class="btn-cyan">＋ Aufgabe</button></form>'''
    link_options = ''
    if selected is None:
        link_options = ''.join(
            f'<option value="list:{item.id}">Liste: {html.escape(item.name)}</option>'
            for item in lists
        )
        linked_tasks = db.query(UserTask).filter(
            UserTask.assigned_to == user.username,
            UserTask.list_id.is_not(None)
        ).order_by(UserTask.list_id, UserTask.id).all()
        link_options += ''.join(
            f'<option value="task:{item.id}">Aufgabe: {html.escape(item.title or "")}</option>'
            for item in linked_tasks
        )
    link_form = f'''<details class="task-manager-link"><summary>Liste oder Aufgabe als Aufgabe verknuepfen</summary><form method="post" action="/tasks/link"><input type="hidden" name="return_to" value="{return_to}"><select name="target" required><option value="">Auswaehlen …</option>{link_options}</select><button type="submit" class="btn-secondary">Verknuepfen</button></form><small>Der Fortschritt der Liste wird anschliessend direkt bei der Aufgabe angezeigt.</small></details>''' if link_options else ''
    task_form += link_form
    drag_script = '''<script>(function(){let dragged=null;document.querySelectorAll('[data-task-sort]').forEach(function(box){box.addEventListener('dragstart',function(e){dragged=e.target.closest('.task-item');if(dragged)e.dataTransfer.effectAllowed='move'});box.addEventListener('dragover',function(e){if(!dragged)return;e.preventDefault();let target=e.target.closest('.task-item');if(target&&target.parentElement===box&&target!==dragged)box.insertBefore(dragged,target);else if(!target)box.appendChild(dragged)});box.addEventListener('drop',async function(e){if(!dragged)return;e.preventDefault();let ids=Array.from(box.children).filter(function(x){return x.matches('.task-item')}).map(function(x){return x.dataset.taskId});if(!ids.length)return;let data=new URLSearchParams();data.set('task_ids',ids.join(','));data.set('parent_id',box.querySelector('.task-item').dataset.parentId||'');await fetch('/api/tasks/reorder',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:data});dragged=null})})})();</script>'''
    return f'''<style>.task-manager{{display:grid;grid-template-columns:235px minmax(0,1fr);gap:18px}}.task-manager nav{{background:#111b30;border-radius:10px;padding:12px;height:max-content}}.task-manager nav a{{display:block;padding:9px;color:#dbeafe;text-decoration:none;border-radius:6px}}.task-manager nav a:hover,.task-manager nav a.active{{background:#2563eb;color:#fff}}.task-manager-add{{display:grid;grid-template-columns:minmax(170px,1fr) 210px auto;gap:8px;align-items:end;margin:14px 0}}.task-manager-head{{display:flex;align-items:start;justify-content:space-between;gap:12px;flex-wrap:wrap}}.task-next-due{{padding:7px 10px;border-radius:7px;background:#fef3c7;color:#92400e;font-weight:650}}.task-item[draggable=true]>.task-row{{cursor:grab}}.task-item[draggable=true]>.task-row:active{{cursor:grabbing}}@media(max-width:760px){{.task-manager,.task-manager-add{{grid-template-columns:1fr}}}}</style><div class="task-manager"><nav><strong style="color:#fff;padding:8px;display:block">Aufgabenlisten</strong>{list_links}<hr><details><summary style="color:#fff;cursor:pointer;padding:8px">＋ Neue Liste</summary><form method="post" action="/agency/tasks/lists"><input name="name" maxlength="120" required placeholder="Listenname"><button>Liste erstellen</button></form></details></nav><section><div class="task-manager-head"><div><h1 style="margin:0">{html.escape(current_label)}</h1><p>Deine nächste offene Fälligkeit: <strong>{next_due}</strong></p></div><span class="task-next-due">🕒 {next_due}</span></div>{task_form}<div>{rows or '<p>Noch keine Aufgaben in dieser Liste.</p>'}</div></section></div>{drag_script}'''

def build_task_drawer_items(tasks) -> str:
    roots, children_by_parent = build_task_tree(tasks)
    def line(task, child=False):
        due = f'<small>🕒 {task.due_at.strftime("%d.%m. %H:%M")}</small>' if task.due_at and not task.is_done else ""
        checked = "checked" if task.is_done else ""
        title = html.escape(task.title or "")
        checkbox = f'<input type="checkbox" {checked} aria-label="{title} erledigt" onclick="event.stopPropagation()" onchange="toggleTask({task.id},this.checked,this)">'
        return f'<label class="task-drawer-task{" done" if task.is_done else ""}">{checkbox}<span>{title}{due}</span></label>'
    rows = []
    for root in roots:
        child_rows = ''.join(line(child, True) for child in children_by_parent.get(root.id, []))
        if child_rows:
            rows.append(f'<details class="task-drawer-task-group"><summary>{line(root)}</summary><div class="task-drawer-subtasks">{child_rows}</div></details>')
        else:
            rows.append(line(root))
    return ''.join(rows) or '<small class="task-drawer-empty">Keine offenen oder erledigten Aufgaben.</small>'

def build_admin_task_board(db: Session) -> str:
    users = db.query(User).order_by(User.username.asc()).all()
    tasks = db.query(UserTask).order_by(UserTask.assigned_to.asc(), UserTask.is_done.asc(), UserTask.id.desc()).all()
    user_options = "".join(
        f'<option value="{html.escape(person.username)}">{html.escape(person.username)}</option>'
        for person in users
    )
    task_options_by_user = {}
    for task in tasks:
        task_options_by_user.setdefault(task.assigned_to, []).append(task)

    user_sections = ""
    for person in users:
        person_tasks = task_options_by_user.get(person.username, [])
        total = len(person_tasks)
        completed = sum(1 for task in person_tasks if task.is_done)
        progress = int((completed / total) * 100) if total else 0
        task_rows = build_task_rows(person_tasks, is_admin=True, user_options=user_options)
        user_sections += f"""
        <section class="card" style="margin-bottom:12px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
                <h4 style="margin:0;">👤 {html.escape(person.username)} <span style="font-weight:400;color:#64748b;">({html.escape(person.department or '')})</span></h4>
                <div style="display:flex;align-items:center;gap:8px;"><b>{completed}/{total} erledigt · {progress}%</b><div class="progress-wrap"><div class="progress-bar" style="width:{progress}%;"></div></div></div>
            </div>
            <div style="margin-top:10px;">{task_rows or '<div style="color:#64748b;font-size:12px;">Keine Aufgaben zugewiesen.</div>'}</div>
        </section>
        """

    return f"""
    <div id="admin-task-board">
        <div class="card">
            <h3>📋 Aufgabe zuweisen</h3>
            <form method="post" action="/tasks/create" style="display:grid;grid-template-columns:200px minmax(180px,1fr) 220px auto;gap:8px;align-items:end;">
                <input type="hidden" name="return_to" value="/?tab=admin&sec=tasks">
                <label style="font-size:11px;">Mitarbeiter<select name="assigned_to" required>{user_options}</select></label>
                <label style="font-size:11px;">Aufgabe<input name="title" placeholder="Aufgabe eingeben..." required></label>
                <label style="font-size:11px;">Zieldatum & Uhrzeit<input type="datetime-local" name="due_at"></label>
                <button type="submit" class="btn-cyan">＋ Zuweisen</button>
            </form>
        </div>
        <div>{user_sections}</div>
    </div>
    """

def get_active_shops(db: Session) -> List[Shop]:
    return db.query(Shop).order_by(Shop.name.asc()).all()

def get_default_shop_name(db: Session) -> str:
    default_shop = get_shop_by_name(db, DEFAULT_SHOP_NAME)
    if default_shop:
        return default_shop.name
    return DEFAULT_SHOP_NAME

def get_shop_by_name(db: Session, shop_name: str) -> Optional[Shop]:
    normalized_name = shop_name.strip()
    if not normalized_name:
        return None
    return db.query(Shop).filter(func.lower(Shop.name) == normalized_name.casefold()).first()

def build_shop_options(db: Session, selected_name: str = "") -> str:
    selected_name = (selected_name or "").strip()
    shops = get_active_shops(db)
    if selected_name and not any(shop.name.casefold() == selected_name.casefold() for shop in shops):
        return (
            f'<option value="{html.escape(selected_name, quote=True)}" selected>'
            f'{html.escape(selected_name)}</option>'
            + "".join(
                f'<option value="{html.escape(shop.name, quote=True)}">{html.escape(shop.name)}</option>'
                for shop in shops
            )
        )
    return "".join(
        f'<option value="{html.escape(shop.name, quote=True)}" {"selected" if shop.name.casefold() == selected_name.casefold() else ""}>{html.escape(shop.name)}</option>'
        for shop in shops
    )

def count_workdays(start: date, end: date) -> int:
    if end < start:
        return 0
    days = 0
    current = start
    while current <= end:
        if current.weekday() < 5:
            days += 1
        current += timedelta(days=1)
    return days

def workdays_in_year(start: date, end: date, year: int) -> int:
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)
    return count_workdays(max(start, year_start), min(end, year_end))

def leave_status_badge(status: str) -> str:
    labels = {
        "pending": '<span class="badge bg-amber">⏳ Offen</span>',
        "approved": '<span class="badge bg-green">✅ Genehmigt</span>',
        "rejected": '<span class="badge bg-prio">❌ Abgelehnt</span>',
        "withdrawn": '<span class="badge bg-slate">↩️ Zurückgezogen</span>',
    }
    return labels.get(status, '<span class="badge bg-slate">Unbekannt</span>')

def render_account_settings(user: User, alert_html: str) -> str:
    return f"""
    {alert_html}
    <div class="card">
        <h2>⚙️ Kontoeinstellungen</h2>
        <p style="color:#64748b;">E-Mail-Adresse und Passwort ändern. Zur Bestätigung ist das aktuelle Passwort erforderlich.</p>
        <form method="post" action="/profile/settings" style="display:grid;gap:12px;max-width:520px;">
            <label>E-Mail-Adresse<input type="email" name="email" maxlength="320" value="{html.escape(user.email or '')}"></label>
            <label>Aktuelles Passwort<input type="password" name="current_password" required autocomplete="current-password"></label>
            <label>Neues Passwort (optional)<input type="password" name="new_password" minlength="8" autocomplete="new-password"></label>
            <label>Neues Passwort wiederholen<input type="password" name="confirm_password" minlength="8" autocomplete="new-password"></label>
            <button type="submit" class="btn-success" style="width:fit-content;">Einstellungen speichern</button>
        </form>
    </div>
    """

PROFILE_CHANGE_FIELDS = {
    "first_name": "Vorname",
    "last_name": "Nachname",
    "address": "Anschrift",
    "birth_date": "Geburtsdatum",
    "tax_id": "Steuer-ID",
    "social_security_number": "Sozialversicherungsnummer",
    "iban": "IBAN",
    "employment_start_date": "Beschäftigungsbeginn",
    "employment_end_date": "Beschäftigungsende",
    "employee_number": "Personalnummer",
    "bank_name": "Kreditinstitut",
    "bank_account_holder": "Kontoinhaber",
    "tax_class": "Steuerklasse",
    "tax_factor": "Steuerfaktor",
    "child_allowance": "Kinderfreibetrag",
    "religion": "Konfession",
    "annual_tax_allowance": "Jahresfreibetrag",
    "monthly_tax_allowance": "Monatlicher Freibetrag",
    "dba_country": "DBA-Land",
    "is_midijob": "Midijob",
    "multiple_employment": "Mehrfachbeschäftigung",
    "health_insurer": "Krankenkasse",
    "health_insurance_rate": "KV-Beitragssatz",
    "personnel_group": "Personengruppe",
    "contribution_group": "Beitragsgruppe",
    "transition_area": "Übergangsbereich",
    "tax_days": "Steuertage",
    "sv_days": "SV-Tage",
    "attendance_days": "Anwesenheitstage",
    "vacation_days": "Urlaubstage",
    "sickness_days": "Krankheitstage",
    "absence_days": "Fehltage",
    "attendance_hours": "Anwesenheitsstunden",
    "vacation_hours": "Urlaubsstunden",
    "sickness_hours": "Krankheitsstunden",
    "absence_hours": "Fehlstunden",
    "time_wage_hours": "Zeitlohnstunden",
    "overtime_hours": "Überstunden",
    "paid_hours": "Bezahlte Stunden",
    "leave_carryover_days": "Resturlaub aus Vorjahr (Tage)",
    "compensation_type": "Vergütungsart",
    "hourly_rate": "Stundenlohn (brutto)",
    "monthly_salary": "Monatsgehalt (brutto)",
}

PROFILE_DATE_FIELDS = {"birth_date", "employment_start_date", "employment_end_date"}
PROFILE_DECIMAL_FIELDS = {
    "tax_factor", "child_allowance", "annual_tax_allowance",
    "monthly_tax_allowance", "health_insurance_rate", "attendance_hours",
    "vacation_hours", "sickness_hours", "absence_hours", "time_wage_hours",
    "overtime_hours", "paid_hours", "hourly_rate", "monthly_salary",
    "leave_carryover_days",
}
PROFILE_MONEY_FIELDS = {
    "annual_tax_allowance", "monthly_tax_allowance", "hourly_rate", "monthly_salary",
}
PROFILE_INTEGER_FIELDS = {
    "tax_days", "sv_days", "attendance_days", "vacation_days",
    "sickness_days", "absence_days",
}
PROFILE_BOOLEAN_FIELDS = {"is_midijob", "multiple_employment"}
PROFILE_TEXT_MAX_LENGTHS = {
    "address": 500, "iban": 34, "health_insurer": 120,
    "bank_name": 120, "bank_account_holder": 120,
    "first_name": 100, "last_name": 100, "employee_number": 30,
    "tax_class": 5, "religion": 40, "personnel_group": 20,
    "contribution_group": 20, "transition_area": 20, "dba_country": 60,
    "tax_id": 50, "social_security_number": 50,
}

def build_profile_change_proposal(form_values: dict) -> dict:
    changes = {}
    for field in PROFILE_CHANGE_FIELDS:
        raw_value = (form_values.get(field) or "").strip()
        if field in PROFILE_DATE_FIELDS:
            if raw_value:
                try:
                    value = date.fromisoformat(raw_value)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=f"Ungültiges Datum für {PROFILE_CHANGE_FIELDS[field]}.") from exc
                changes[field] = value.isoformat()
            else:
                changes[field] = None
        elif field in PROFILE_DECIMAL_FIELDS:
            if not raw_value:
                changes[field] = None
                continue
            try:
                scale = Decimal("0.001") if field == "tax_factor" else Decimal("0.01")
                value = Decimal(raw_value or "0").quantize(scale, rounding=ROUND_HALF_UP)
            except InvalidOperation as exc:
                raise HTTPException(status_code=400, detail=f"Ungültiger Wert für {PROFILE_CHANGE_FIELDS[field]}.") from exc
            maximum = Decimal("999999.99") if field in PROFILE_MONEY_FIELDS else Decimal("1000")
            if not value.is_finite() or value < 0 or value > maximum:
                raise HTTPException(status_code=400, detail=f"Ungültiger Wert für {PROFILE_CHANGE_FIELDS[field]}.")
            changes[field] = str(value)
        elif field in PROFILE_INTEGER_FIELDS:
            if not raw_value:
                changes[field] = None
                continue
            try:
                value = int(raw_value or "0")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Ungültiger Wert für {PROFILE_CHANGE_FIELDS[field]}.") from exc
            if value < 0 or value > 366:
                raise HTTPException(status_code=400, detail=f"{PROFILE_CHANGE_FIELDS[field]} muss zwischen 0 und 366 liegen.")
            changes[field] = value
        elif field in PROFILE_BOOLEAN_FIELDS:
            if raw_value not in ("", "true", "false"):
                raise HTTPException(status_code=400, detail=f"Ungültiger Wert für {PROFILE_CHANGE_FIELDS[field]}.")
            changes[field] = raw_value == "true"
        elif field == "compensation_type":
            if raw_value not in ("hourly", "monthly"):
                raise HTTPException(status_code=400, detail="Ungültige Vergütungsart.")
            changes[field] = raw_value
        else:
            max_length = PROFILE_TEXT_MAX_LENGTHS.get(field, 60)
            if len(raw_value) > max_length:
                raise HTTPException(status_code=400, detail=f"{PROFILE_CHANGE_FIELDS[field]} ist zu lang.")
            if field == "iban":
                raw_value = re.sub(r"\s+", "", raw_value).upper()
                if raw_value and not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", raw_value):
                    raise HTTPException(status_code=400, detail="Bitte eine gültige IBAN eingeben.")
            changes[field] = raw_value
    return changes

def format_profile_value(field: str, value) -> str:
    if value is None or value == "":
        return "—"
    if field in PROFILE_DATE_FIELDS:
        if isinstance(value, date):
            return value.strftime("%d.%m.%Y")
        try:
            return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
        except ValueError:
            return str(value)
    if field in PROFILE_MONEY_FIELDS:
        return f"{Decimal(value):.2f} €"
    if field in PROFILE_DECIMAL_FIELDS:
        return f"{Decimal(value):.3f}" if field == "tax_factor" else f"{Decimal(value):.2f}"
    if field in PROFILE_BOOLEAN_FIELDS:
        return "Ja" if value else "Nein"
    if field == "compensation_type":
        return "Festgehalt" if value == "monthly" else "Stundenlohn"
    return str(value)

def build_employee_profile_input(field: str, user: User) -> str:
    value = getattr(user, field)
    safe_value = html.escape(str(value) if value is not None else "")
    label = html.escape(PROFILE_CHANGE_FIELDS[field])
    if field in PROFILE_DATE_FIELDS:
        control = f'<input type="date" name="{field}" value="{safe_value}">'
    elif field == "compensation_type":
        hourly = "selected" if (value or "hourly") == "hourly" else ""
        monthly = "selected" if value == "monthly" else ""
        control = f'<select name="{field}"><option value="hourly" {hourly}>Stundenlohn</option><option value="monthly" {monthly}>Festgehalt</option></select>'
    elif field in PROFILE_BOOLEAN_FIELDS:
        yes = "selected" if value else ""
        no = "selected" if not value else ""
        control = f'<select name="{field}"><option value="false" {no}>Nein</option><option value="true" {yes}>Ja</option></select>'
    elif field in PROFILE_DECIMAL_FIELDS:
        step = "0.001" if field == "tax_factor" else "0.01"
        control = f'<input type="number" min="0" step="{step}" name="{field}" value="{safe_value}">'
    elif field in PROFILE_INTEGER_FIELDS:
        control = f'<input type="number" min="0" max="366" step="1" name="{field}" value="{safe_value}">'
    else:
        max_length = PROFILE_TEXT_MAX_LENGTHS.get(field, 60)
        control = f'<input name="{field}" maxlength="{max_length}" value="{safe_value}">'
    return f'<label>{label}{control}</label>'

def format_euro(value) -> str:
    if value is None:
        return "-"
    amount = Decimal(str(value))
    return f"{amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " EUR"

def draw_payroll_section(pdf, x: float, top: float, width: float, height: float, title: str, rows):
    navy = (0.12, 0.20, 0.34)
    pdf.setStrokeColorRGB(0.78, 0.82, 0.87)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.roundRect(x, top - height, width, height, 5, fill=1, stroke=1)
    pdf.setFillColorRGB(*navy)
    pdf.roundRect(x, top - 23, width, 23, 5, fill=1, stroke=0)
    pdf.rect(x, top - 23, width, 5, fill=1, stroke=0)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.drawString(x + 8, top - 15, title)
    available = top - 31
    row_height = min(19, (height - 35) / max(1, len(rows)))
    label_width = width * 0.62
    for index, row in enumerate(rows):
        label = " | ".join(str(part) for part in row[:-1]).replace("—", "-")
        value = str(row[-1]).replace("—", "-")
        y = available - index * row_height
        if y < top - height + 5:
            break
        pdf.setFont("Helvetica", 7.3)
        pdf.setFillColorRGB(0.26, 0.30, 0.36)
        pdf.drawString(x + 8, y - 7, str(label)[:42])
        pdf.setFont("Helvetica-Bold", 7.5)
        pdf.setFillColorRGB(0.08, 0.12, 0.18)
        value_text = str(value).replace("—", "-")
        max_width = width - label_width - 14
        while value_text and stringWidth(value_text, "Helvetica-Bold", 7.5) > max_width:
            value_text = value_text[:-4] + "..."
        pdf.drawRightString(x + width - 8, y - 7, value_text)
        if index < len(rows) - 1:
            pdf.setStrokeColorRGB(0.91, 0.93, 0.95)
            pdf.line(x + 8, y - row_height + 2, x + width - 8, y - row_height + 2)

def build_earnings_pdf(
    path,
    employee: User,
    period: str,
    hours: Decimal,
    amount: Decimal,
    generated_by: str,
    demo_data: dict = None,
    year_to_date: dict = None
):
    demo_data = demo_data or {}
    year_to_date = year_to_date or {}
    page_width, page_height = A4
    pdf = canvas.Canvas(path, pagesize=A4)
    employee_name = " ".join(
        part.strip() for part in (employee.first_name or "", employee.last_name or "") if part.strip()
    ) or employee.username
    pay_date = datetime.now().strftime("%d.%m.%Y")
    white = (1, 1, 1)
    navy = (0.12, 0.20, 0.34)
    muted = (0.38, 0.43, 0.49)

    def profile_value(field, fallback="—"):
        value = getattr(employee, field, None)
        return format_profile_value(field, value) if value not in (None, "") else fallback

    def demo_or_profile(key, field=None, fallback="—"):
        if key in demo_data:
            return demo_data[key]
        return profile_value(field or key, fallback)

    document_title = "Demo-Brutto-/Netto-Abrechnung" if demo_data else "Brutto-Verdienstbescheinigung"
    pdf.setTitle(f"{document_title} {employee_name} {period}")
    if demo_data:
        pdf.saveState()
        pdf.translate(page_width / 2, page_height / 2)
        pdf.rotate(34)
        pdf.setFillColorRGB(0.93, 0.94, 0.96)
        pdf.setFont("Helvetica-Bold", 30)
        pdf.drawCentredString(0, 0, "DEMO - FIKTIVE DATEN")
        pdf.restoreState()

    pdf.setFillColorRGB(*navy)
    pdf.rect(0, page_height - 69, page_width, 69, fill=1, stroke=0)
    pdf.setFillColorRGB(*white)
    pdf.setFont("Helvetica-Bold", 16)
    title = "Brutto-/Netto-Abrechnung (DEMO)" if demo_data else "Brutto-Verdienstbescheinigung"
    pdf.drawString(36, page_height - 31, title)
    pdf.setFont("Helvetica", 8)
    pdf.drawString(36, page_height - 48, "Personalabrechnung | Uebersicht fuer den Abrechnungszeitraum")
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawRightString(page_width - 36, page_height - 32, period)
    pdf.setFont("Helvetica", 8)
    pdf.drawRightString(page_width - 36, page_height - 48, f"Erstellt: {pay_date}")

    pdf.setFillColorRGB(*muted)
    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawString(36, 752, "ARBEITGEBER")
    pdf.drawString(316, 752, "ABRECHNUNG FUER")
    pdf.setFillColorRGB(0.1, 0.13, 0.18)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(36, 737, "GPC GmbH")
    pdf.setFont("Helvetica", 8)
    pdf.drawString(36, 724, "Dorfstrasse 68 | 16356 Ahrensfelde")
    pdf.drawString(36, 711, "Abrechnung erstellt von: " + generated_by[:42])
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(316, 737, employee_name[:48])
    pdf.setFont("Helvetica", 8)
    pdf.drawString(316, 724, (employee.address or "Anschrift nicht hinterlegt").replace("\n", ", ")[:48])
    pdf.drawString(316, 711, f"Personal-Nr.: {employee.employee_number or '-'}")
    pdf.setStrokeColorRGB(0.82, 0.85, 0.89)
    pdf.line(36, 700, page_width - 36, 700)

    pdf.setFillColorRGB(*navy)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(36, 684, "STAMMDATEN UND BESCHAEFTIGUNG")
    details = [
        ("Geburtsdatum", demo_or_profile("birth_date", "birth_date")),
        ("Steuerklasse / Faktor", demo_data.get(
            "tax_class_factor",
            f"{employee.tax_class or '—'} / {employee.tax_factor if employee.tax_factor is not None else '—'}"
        )),
        ("Kinderfreibetrag", demo_or_profile("child_allowance", "child_allowance")),
        ("Konfession", demo_or_profile("religion", "religion")),
        ("Steuer-ID", demo_or_profile("tax_id", "tax_id")),
        ("SV-Nummer", demo_or_profile("social_security_number", "social_security_number")),
        ("Krankenkasse", demo_or_profile("health_insurer", "health_insurer")),
        ("KV-Beitragssatz", demo_or_profile("health_insurance_rate", "health_insurance_rate")),
        ("Personen-/Beitragsgruppe", f"{employee.personnel_group or '-'} / {employee.contribution_group or '-'}"),
        ("Eintritt / Austritt", f"{format_profile_value('employment_start_date', employee.employment_start_date)} / {format_profile_value('employment_end_date', employee.employment_end_date)}"),
        ("Steuer-/SV-Tage", f"{employee.tax_days if employee.tax_days is not None else '-'} / {employee.sv_days if employee.sv_days is not None else '-'}"),
        ("Midijob / MFB / Uebergangsbereich", f"{'Ja' if employee.is_midijob else 'Nein'} / {'Ja' if employee.multiple_employment else 'Nein'} / {employee.transition_area or '-'}"),
        ("Jahres-/Monatsfreibetrag", f"{format_euro(employee.annual_tax_allowance)} / {format_euro(employee.monthly_tax_allowance)}"),
        ("DBA-Land", employee.dba_country or "-"),
        ("Urlaub VJ / Anspruch / genommen / Rest", f"{employee.leave_carryover_days or 0} / {employee.annual_leave_days or 0} / {year_to_date.get('leave_used_days', 0)} / {year_to_date.get('leave_remaining_days', employee.annual_leave_days or 0)} Tage"),
        ("Verguetung", f"{'Festgehalt' if employee.compensation_type == 'monthly' else 'Stundenlohn'}: {format_euro(employee.hourly_rate if employee.compensation_type != 'monthly' else employee.monthly_salary)}"),
    ]
    left = 36
    gap = 8
    cell_width = (page_width - 72 - gap * 3) / 4
    for index, (label, value) in enumerate(details):
        col = index % 4
        row = index // 4
        x = left + col * (cell_width + gap)
        y = 663 - row * 28
        pdf.setFillColorRGB(0.94, 0.96, 0.98)
        pdf.roundRect(x, y - 9, cell_width, 25, 3, fill=1, stroke=0)
        pdf.setFillColorRGB(*muted)
        pdf.setFont("Helvetica", 6.2)
        pdf.drawString(x + 5, y + 7, label[:34])
        pdf.setFillColorRGB(0.1, 0.13, 0.18)
        pdf.setFont("Helvetica-Bold", 7.2)
        value_text = str(value).replace("—", "-")
        while value_text and stringWidth(value_text, "Helvetica-Bold", 7.2) > cell_width - 10:
            value_text = value_text[:-4] + "..."
        pdf.drawString(x + 5, y - 3, value_text)

    attendance = [
        ("Tage: Anwesenheit / Urlaub", f"{employee.attendance_days if employee.attendance_days is not None else '—'} / {employee.vacation_days if employee.vacation_days is not None else '—'}"),
        ("Tage: Krankheit / Fehlzeit", f"{employee.sickness_days if employee.sickness_days is not None else '—'} / {employee.absence_days if employee.absence_days is not None else '—'}"),
        ("Stunden: Anwesenheit / Urlaub", f"{employee.attendance_hours if employee.attendance_hours is not None else f'{hours:.2f}'} / {employee.vacation_hours if employee.vacation_hours is not None else '—'}"),
        ("Stunden: Krankheit / Fehlzeit", f"{employee.sickness_hours if employee.sickness_hours is not None else '—'} / {employee.absence_hours if employee.absence_hours is not None else '—'}"),
    ]
    draw_payroll_section(pdf, 36, 530, page_width - 72, 70, "ARBEITSZEITEN", attendance)

    gross_description = "Monatsgehalt" if employee.compensation_type == "monthly" else "Arbeitsstunden"
    gross_quantity = "Monat" if employee.compensation_type == "monthly" else f"{hours:.2f} Std."
    rate = employee.monthly_salary if employee.compensation_type == "monthly" else employee.hourly_rate
    if employee.compensation_type == "monthly":
        gross_description = f"001 | {gross_description} | {period}"
    else:
        gross_description = f"001 | Stundenlohn | {gross_quantity} x {format_euro(rate)}"
    gross_rows = [(gross_description, format_euro(amount))]
    gross_label = "BEZUEGE UND GESAMT-BRUTTO"
    draw_payroll_section(pdf, 36, 450, page_width - 72, 69, gross_label, gross_rows)

    tax_rows = [
        ("Steuer-Brutto", format_euro(amount)),
        ("Lohnsteuer", format_euro(demo_data.get("income_tax"))),
        ("Kirchensteuer", format_euro(demo_data.get("church_tax"))),
        ("Solidaritaetszuschlag", format_euro(demo_data.get("solidarity_surcharge"))),
    ]
    social_rows = [
        ("KV-Beitrag", format_euro(demo_data.get("health_contribution"))),
        ("RV-Beitrag", format_euro(demo_data.get("pension_contribution"))),
        ("AV-Beitrag", format_euro(demo_data.get("unemployment_contribution"))),
        ("PV-Beitrag", format_euro(demo_data.get("care_contribution"))),
    ]
    draw_payroll_section(pdf, 36, 370, 250, 103, "STEUERLICHE ABZUEGE", tax_rows)
    draw_payroll_section(pdf, 294, 370, page_width - 330, 103, "SOZIALVERSICHERUNG", social_rows)

    tax_total = sum(Decimal(str(demo_data.get(key) or 0)) for key in ("income_tax", "church_tax", "solidarity_surcharge"))
    social_total = sum(Decimal(str(demo_data.get(key) or 0)) for key in (
        "health_contribution", "pension_contribution", "unemployment_contribution", "care_contribution"
    ))
    net_amount = Decimal(str(amount)) - tax_total - social_total if demo_data else None
    net_display = format_euro(net_amount)
    pdf.setFillColorRGB(0.91, 0.95, 0.98)
    pdf.roundRect(36, 209, page_width - 72, 48, 5, fill=1, stroke=0)
    pdf.setFillColorRGB(*navy)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(48, 239, "NETTO-VERDIENST")
    pdf.setFont("Helvetica", 7)
    pdf.drawString(48, 224, "Abzueglich der ausgewiesenen Steuer- und Sozialversicherungsbeitraege")
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawRightString(page_width - 50, 227, net_display)

    ytd_gross = year_to_date.get("gross", amount if not demo_data else Decimal("12000.00"))
    ytd_hours = year_to_date.get("hours", hours if not demo_data else Decimal("640.00"))
    ytd_rows = [
        ("Gesamt-Brutto im Jahr", format_euro(ytd_gross)),
        ("Steuer-Brutto im Jahr", format_euro(year_to_date.get("taxable_gross"))),
        ("SV-Brutto im Jahr", format_euro(year_to_date.get("social_gross"))),
        ("Bezahlte Stunden im Jahr", f"{Decimal(str(ytd_hours)):.2f} Std."),
    ]
    draw_payroll_section(pdf, 36, 199, 255, 82, "JAHRESWERTE", ytd_rows)
    net_details = [
        ("Bank", demo_data.get("bank_name", employee.bank_name or "—")),
        ("Kontoinhaber", demo_data.get("bank_account_holder", employee.bank_account_holder or employee_name)),
        ("IBAN", demo_data.get("iban", employee.iban or "—")),
        ("Auszahlungsbetrag", net_display),
    ]
    draw_payroll_section(pdf, 299, 199, page_width - 335, 82, "BANKVERBINDUNG UND AUSZAHLUNG", net_details)

    employer_costs = demo_data.get("employer_contribution")
    pdf.setFillColorRGB(*muted)
    pdf.setFont("Helvetica", 7)
    pdf.drawString(36, 102, f"Arbeitgeberanteile / Zusatzkosten: {format_euro(employer_costs)}")
    pdf.drawRightString(page_width - 36, 102, f"Erstellt von {generated_by} am {pay_date}")
    pdf.setStrokeColorRGB(0.78, 0.82, 0.87)
    pdf.line(36, 91, page_width - 36, 91)
    pdf.setFont("Helvetica-Bold", 7.5)
    pdf.setFillColorRGB(*navy)
    pdf.drawString(36, 77, "HINWEIS")
    pdf.setFont("Helvetica", 7)
    pdf.setFillColorRGB(*muted)
    if demo_data:
        notice = "Layout-Demo mit frei erfundenen Beispielwerten. Steuer- und SV-Betraege sind keine rechtsverbindliche Berechnung."
    else:
        notice = "Bruttoverdienst aus den Portal-Arbeitszeiten. Lohnsteuer und Sozialabgaben werden nicht berechnet; Netto daher nicht ausgewiesen."
    pdf.drawString(36, 63, notice)
    pdf.drawString(36, 51, "Eine echte Brutto-/Netto-Abrechnung muss mit den von der Personalabrechnung geprueften Steuer- und SV-Werten erstellt werden.")
    pdf.setStrokeColorRGB(0.85, 0.87, 0.9)
    pdf.line(36, 41, page_width - 36, 41)
    pdf.setFont("Helvetica", 6.5)
    pdf.drawString(36, 27, f"Dokumenttyp: {'MUSTER / DEMO' if demo_data else 'Portal-Verdienstbescheinigung'}")
    pdf.drawRightString(page_width - 36, 27, f"Abrechnungsmonat {period} | Seite 1 von 1")
    pdf.save()

def create_demo_earnings_pdf() -> bytes:
    employee = User(
        username="max.mustermann",
        first_name="Max",
        last_name="Mustermann",
        department="Technik",
        address="Musterstrasse 12, 12345 Berlin",
        birth_date=date(1990, 1, 1),
        employee_number="DEMO-0001",
        tax_class="I",
        tax_factor=Decimal("1.000"),
        child_allowance=Decimal("0.00"),
        religion="keine",
        tax_id="12 345 678 901",
        social_security_number="12 010190 M 123",
        health_insurer="Beispiel Krankenkasse",
        health_insurance_rate=Decimal("14.60"),
        annual_tax_allowance=Decimal("0.00"),
        monthly_tax_allowance=Decimal("0.00"),
        dba_country="Kein DBA",
        annual_leave_days=25,
        leave_carryover_days=Decimal("2.00"),
        personnel_group="101",
        contribution_group="1111",
        is_midijob=False,
        multiple_employment=False,
        employment_start_date=date(2025, 1, 1),
        tax_days=30,
        sv_days=30,
        attendance_days=20,
        vacation_days=0,
        sickness_days=0,
        absence_days=0,
        attendance_hours=Decimal("160.00"),
        vacation_hours=Decimal("0.00"),
        sickness_hours=Decimal("0.00"),
        absence_hours=Decimal("0.00"),
        compensation_type="monthly",
        monthly_salary=Decimal("3000.00"),
        hourly_rate=Decimal("0.00"),
        bank_name="Beispielbank",
        bank_account_holder="Max Mustermann",
        iban="DE00 0000 0000 0000 0000 00",
    )
    demo_data = {
        "income_tax": Decimal("290.66"),
        "church_tax": Decimal("0.00"),
        "solidarity_surcharge": Decimal("0.00"),
        "health_contribution": Decimal("241.50"),
        "pension_contribution": Decimal("279.00"),
        "unemployment_contribution": Decimal("39.00"),
        "care_contribution": Decimal("72.00"),
        "employer_contribution": Decimal("643.50"),
    }
    buffer = io.BytesIO()
    build_earnings_pdf(
        buffer,
        employee,
        date.today().strftime("%Y-%m"),
        Decimal("160.00"),
        Decimal("3000.00"),
        "Personalabteilung",
        demo_data=demo_data,
        year_to_date={
            "gross": Decimal("12000.00"),
            "taxable_gross": Decimal("12000.00"),
            "social_gross": Decimal("12000.00"),
            "hours": Decimal("640.00"),
            "leave_used_days": 4,
            "leave_remaining_days": 23,
        },
    )
    return buffer.getvalue()

def render_employee_profile(user: User, db: Session, alert_html: str, section: str = "profile") -> str:
    profile_sections = (
        ("profile", "👤 Mein Profil"),
        ("edit_profile", "✏️ Profil bearbeiten (SSO)"),
        ("linked_profiles", "🔗 Channels, Artists & Fanpages"),
        ("daten", "🧾 Mitarbeiterdaten"),
        ("vertrag", "📄 Arbeitsvertrag"),
        ("abrechnung", "💶 Verdienstbescheinigungen"),
        ("abwesenheit", "🏖️ Urlaub & Abwesenheit"),
        ("anfragen", "✉️ Anfrage an die Firma"),
    )
    if section not in {key for key, _ in profile_sections}:
        section = "profile"
    profile_nav = "".join(
        ("<hr>" if key in ("daten", "abwesenheit") else "")
        + f'<a href="/?tab=profile&sec={key}" class="{"active" if key == section else ""}">{label}</a>'
        for key, label in profile_sections
    )
    year = date.today().year
    leave_requests = db.query(LeaveRequest).filter_by(username=user.username).order_by(LeaveRequest.created_at.desc()).all()
    sick_reports = db.query(SickLeaveReport).filter(
        SickLeaveReport.username == user.username,
        SickLeaveReport.end_date >= date(year, 1, 1),
        SickLeaveReport.start_date <= date(year, 12, 31)
    ).order_by(SickLeaveReport.start_date.desc()).all()
    employee_requests = db.query(EmployeeRequest).filter_by(username=user.username).order_by(EmployeeRequest.created_at.desc()).limit(30).all()
    contracts = db.query(EmployeeContract).filter_by(employee_id=user.id).order_by(EmployeeContract.created_at.desc()).all()
    payroll_statements = db.query(PayrollStatement).filter_by(employee_id=user.id).order_by(PayrollStatement.period.desc()).all()
    pending_profile_change = db.query(EmployeeProfileChange).filter_by(
        employee_id=user.id, status="pending"
    ).order_by(EmployeeProfileChange.created_at.desc()).first()

    approved_used = sum(
        workdays_in_year(item.start_date, item.end_date, year)
        for item in leave_requests
        if item.status == "approved"
    )
    pending_days = sum(
        workdays_in_year(item.start_date, item.end_date, year)
        for item in leave_requests
        if item.status == "pending"
    )
    sick_days = sum(workdays_in_year(item.start_date, item.end_date, year) for item in sick_reports)
    entitlement = int(user.annual_leave_days if user.annual_leave_days is not None else 25)
    remaining = max(0, entitlement - approved_used)
    identity_fields = (
        "first_name", "last_name", "employee_number", "address", "birth_date",
        "tax_id", "social_security_number", "iban", "bank_name",
        "bank_account_holder", "employment_start_date", "employment_end_date",
    )
    payroll_fields = (
        "compensation_type", "hourly_rate", "monthly_salary", "tax_class",
        "tax_factor", "child_allowance", "religion", "annual_tax_allowance",
        "monthly_tax_allowance", "dba_country", "is_midijob", "health_insurer",
        "multiple_employment",
        "health_insurance_rate", "personnel_group", "contribution_group",
        "transition_area", "tax_days", "sv_days", "attendance_days",
        "vacation_days", "sickness_days", "absence_days", "attendance_hours",
        "vacation_hours", "sickness_hours", "absence_hours", "time_wage_hours",
        "overtime_hours", "paid_hours",
        "leave_carryover_days",
    )
    if pending_profile_change:
        pending_fields = json.loads(pending_profile_change.changes_json or "{}")
        pending_summary = "".join(
            f"<li>{html.escape(PROFILE_CHANGE_FIELDS[key])}: {html.escape(format_profile_value(key, value))}</li>"
            for key, value in pending_fields.items() if key in PROFILE_CHANGE_FIELDS
        )
        profile_form = f'<p class="badge bg-amber">⏳ Deine Profiländerung wartet auf Genehmigung.</p><ul>{pending_summary}</ul>'
    else:
        identity_inputs = "".join(build_employee_profile_input(field, user) for field in identity_fields)
        payroll_inputs = "".join(build_employee_profile_input(field, user) for field in payroll_fields)
        profile_form = f"""
        <form method="post" action="/profile/payroll-data">
            <h4>Persönliche Stammdaten</h4>
            <div class="profile-grid">{identity_inputs}</div>
            <details style="margin-top:12px;">
                <summary style="cursor:pointer;font-weight:700;">Steuer-, Sozialversicherungs- und Arbeitszeitdaten</summary>
                <div class="profile-grid" style="margin-top:10px;">{payroll_inputs}</div>
            </details>
            <button type="submit" class="btn-cyan" style="margin-top:12px;">Änderung zur Genehmigung einreichen</button>
            <small style="display:block;color:#64748b;margin-top:5px;">Änderungen werden erst nach Prüfung durch Personalabteilung oder Admin übernommen.</small>
        </form>
        """
    contract_rows = "".join(
        f'<li><a href="/profile/contract/{item.id}">{html.escape(item.original_filename)}</a> · {item.created_at.strftime("%d.%m.%Y")}</li>'
        for item in contracts
    )
    statement_rows = "".join(
        f'<tr><td>{html.escape(item.period)}</td><td>{Decimal(item.hours or 0):.2f} Std.</td>'
        f'<td>{Decimal(item.amount or 0):.2f} €</td><td><a class="btn-cyan" href="/payroll/{item.id}">PDF öffnen</a></td></tr>'
        for item in payroll_statements
    )

    image = (
        f'<img class="profile-avatar" src="/profile-images/{urllib.parse.quote(user.profile_image)}" alt="Profilbild">'
        if user.profile_image
        else '<span class="profile-avatar" role="img" aria-label="Standard-Profilbild">👤</span>'
    )
    leave_rows = ""
    for item in leave_requests:
        withdraw = ""
        if item.status == "pending":
            withdraw = f"""
            <form method="post" action="/profile/leave/{item.id}/withdraw" style="margin:0;">
                <button type="submit" class="btn-danger" style="padding:5px 8px;font-size:11px;">Zurückziehen</button>
            </form>
            """
        leave_rows += f"""
        <tr>
            <td>{item.start_date.strftime('%d.%m.%Y')}–{item.end_date.strftime('%d.%m.%Y')}</td>
            <td>{count_workdays(item.start_date, item.end_date)} Arbeitstage</td>
            <td>{html.escape(item.reason or '-')}</td>
            <td>{leave_status_badge(item.status)}{f'<div style="font-size:11px;margin-top:3px;">{html.escape(item.admin_note)}</div>' if item.admin_note else ''}</td>
            <td>{withdraw}</td>
        </tr>
        """

    sick_rows = "".join(
        f"<tr><td>{item.start_date.strftime('%d.%m.%Y')}–{item.end_date.strftime('%d.%m.%Y')}</td><td>{workdays_in_year(item.start_date, item.end_date, year)} Arbeitstage</td></tr>"
        for item in sick_reports
    )
    request_status_labels = {"open": "Offen", "in_progress": "In Bearbeitung", "answered": "Beantwortet"}
    employee_request_rows = ""
    for item in employee_requests:
        response_html = (
            f'<div style="font-size:11px;margin-top:3px;">{html.escape(item.admin_response)}</div>'
            if item.admin_response else ""
        )
        employee_request_rows += f"""
        <tr><td>{item.created_at.strftime('%d.%m.%Y')}</td><td>{html.escape(item.request_type)}</td>
        <td>{html.escape(item.recipient_department or 'Unternehmen')}</td><td>{html.escape(item.message)}</td>
        <td>{html.escape(request_status_labels.get(item.status, item.status))}{response_html}</td></tr>
        """
    departments = sorted({
        person.department.strip()
        for person in db.query(User.department).filter(User.department.isnot(None)).all()
        if person.department and person.department.strip()
    })
    department_options = "".join(
        f'<option value="{html.escape(department)}">{html.escape(department)}</option>'
        for department in departments
    )
    cover_img_val = getattr(user, "cover_image", None) or ""
    cover_preview_html = (
        f'<div style="height:140px;border-radius:12px;overflow:hidden;margin-bottom:14px;border:1px solid #cbd5e1;background:#0f172a"><img src="/profile-images/{urllib.parse.quote(cover_img_val)}" alt="Titelbild" style="width:100%;height:100%;object-fit:cover;display:block"></div>'
        if cover_img_val
        else '<div style="height:96px;border-radius:12px;margin-bottom:14px;background:linear-gradient(135deg,#1d4ed8,#4f46e5,#0f172a);display:flex;align-items:center;justify-content:center;color:#e2e8f0;font-size:13px">Noch kein Titelbild hinterlegt</div>'
    )
    linked_profiles_html = ""
    if section == "linked_profiles":
        try:
            from modules.sal_sso_portal import render_linked_entities_panel
            linked_profiles_html = render_linked_entities_panel(
                user, SECRET_SALT, next_url="/?tab=profile&sec=linked_profiles", dark_mode=False
            )
        except Exception as _lp_err:
            linked_profiles_html = f'<p style="color:#64748b">Verknüpfte Profile konnten nicht geladen werden ({html.escape(str(_lp_err))}).</p>'
    return f"""
    <style>.profile-workspace{{display:grid;grid-template-columns:240px minmax(0,1fr);gap:18px;align-items:start}}.profile-workspace .profile-nav{{position:sticky;top:12px;background:#111b30;border-radius:10px;padding:12px;height:max-content}}.profile-nav strong{{display:block;padding:7px 9px;color:#fff}}.profile-nav a{{display:block;padding:9px;color:#dbeafe;text-decoration:none;border-radius:6px;font-size:13.5px}}.profile-nav a:hover,.profile-nav a.active{{background:#2563eb;color:#fff}}.profile-nav hr{{border:0;border-top:1px solid #46556d;margin:9px 0}}.profile-sections[data-active="profile"] [data-profile-section]:not([data-profile-section="profile"]),.profile-sections[data-active="edit_profile"] [data-profile-section]:not([data-profile-section="edit_profile"]),.profile-sections[data-active="linked_profiles"] [data-profile-section]:not([data-profile-section="linked_profiles"]),.profile-sections[data-active="daten"] [data-profile-section]:not([data-profile-section="daten"]),.profile-sections[data-active="vertrag"] [data-profile-section]:not([data-profile-section="vertrag"]),.profile-sections[data-active="abrechnung"] [data-profile-section]:not([data-profile-section="abrechnung"]),.profile-sections[data-active="abwesenheit"] [data-profile-section]:not([data-profile-section="abwesenheit"]),.profile-sections[data-active="anfragen"] [data-profile-section]:not([data-profile-section="anfragen"]),.profile-sections[data-active="statistik"] [data-profile-section]:not([data-profile-section="statistik"]){{display:none}}@media(max-width:760px){{.profile-workspace{{grid-template-columns:1fr}}.profile-workspace .profile-nav{{position:static}}}}</style>
    {alert_html}<div class="profile-workspace"><aside class="profile-nav"><strong>PROFIL &amp; MITARBEITER</strong>{profile_nav}</aside><div class="profile-sections" data-active="{section}">
    <div class="card" id="profil" data-profile-section="profile">
        {cover_preview_html}
        <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;">
            {image}
            <div><h2 style="margin:0;">{html.escape((user.display_name or '').strip() or user.username)}</h2><div style="color:#64748b;">@{html.escape(user.username)} · {html.escape(user.department or 'Keine Abteilung')}{(' · ' + html.escape(user.email)) if user.email else ''}</div></div>
        </div>
        {f'<p style="margin:14px 0 6px;font-weight:600;color:#1e293b">{html.escape(getattr(user, "short_bio", None) or "")}</p>' if getattr(user, "short_bio", None) else ''}
        {f'<div style="margin:8px 0;white-space:pre-wrap;color:#334155;font-size:14px">{html.escape(getattr(user, "about_me", None) or "")}</div>' if getattr(user, "about_me", None) else ''}
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:16px;">
            <a class="btn-cyan" href="/?tab=profile&sec=edit_profile" style="padding:8px 14px;border-radius:6px;text-decoration:none">✏️ Profil &amp; SSO-Daten bearbeiten</a>
            <a class="btn-secondary" href="/?tab=profile&sec=linked_profiles" style="padding:8px 14px;border-radius:6px;text-decoration:none">🔗 Channels, Artists &amp; Fanpages</a>
            <form method="post" action="/sso/profile/sync" style="margin:0">
                <input type="hidden" name="next" value="/?tab=profile">
                <button type="submit" class="btn">🔄 Auf alle Plattformen synchronisieren</button>
            </form>
            <a class="btn-secondary" href="/sso" style="padding:8px 14px;border-radius:6px;text-decoration:none">🔐 SSO-Portal öffnen</a>
        </div>
    </div>
    <div class="card" id="edit_profile" data-profile-section="edit_profile">
        <h2 style="margin-top:0">✏️ Profil bearbeiten (SSO-Synchronisation)</h2>
        <p style="color:#64748b;margin-top:0">Hier siehst und bearbeitest du alle zentralen SSO-Profildaten (Profilbild, Titelbild, Über mich, Meine Geschichte) direkt im Backend.</p>
        {cover_preview_html}
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px;margin-bottom:18px;padding:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px">
            <form method="post" action="/sso/profile/avatar" enctype="multipart/form-data" style="display:grid;gap:8px;margin:0">
                <input type="hidden" name="next" value="/?tab=profile&sec=edit_profile">
                <div style="display:flex;align-items:center;gap:10px">{image}<strong>Profilbild (max. 4 MB)</strong></div>
                <input type="file" name="profile_image" accept="image/jpeg,image/png,image/webp,image/gif" required>
                <button type="submit" class="btn-cyan" style="width:fit-content">Profilbild speichern</button>
            </form>
            <form method="post" action="/sso/profile/cover" enctype="multipart/form-data" style="display:grid;gap:8px;margin:0">
                <input type="hidden" name="next" value="/?tab=profile&sec=edit_profile">
                <strong>Titelbild / Banner (max. 4 MB)</strong>
                <input type="file" name="cover_image" accept="image/jpeg,image/png,image/webp,image/gif" required>
                <button type="submit" class="btn-secondary" style="width:fit-content">Titelbild speichern</button>
            </form>
        </div>
        <form method="post" action="/sso/profile/update" style="display:grid;gap:12px">
            <input type="hidden" name="next" value="/?tab=profile&sec=edit_profile">
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px">
                <label><b>Anzeigename</b><input name="display_name" maxlength="80" value="{html.escape(user.display_name or '', quote=True)}" placeholder="{html.escape(user.username, quote=True)}"></label>
                <label><b>E-Mail-Adresse</b><input type="email" name="email" maxlength="320" value="{html.escape(user.email or '', quote=True)}" placeholder="name@sal-sys.de"></label>
                <label><b>Vorname</b><input name="first_name" maxlength="100" value="{html.escape(user.first_name or '', quote=True)}"></label>
                <label><b>Nachname</b><input name="last_name" maxlength="100" value="{html.escape(user.last_name or '', quote=True)}"></label>
            </div>
            <label><b>Kurzbeschreibung / Text über mich (max. 280 Zeichen)</b>
                <input name="short_bio" maxlength="280" value="{html.escape(getattr(user, 'short_bio', None) or '', quote=True)}" placeholder="Kurzer Satz über dich …">
            </label>
            <label><b>Über mich (ausführliche Beschreibung)</b>
                <textarea name="about_me" rows="4" maxlength="4000" placeholder="Ausführliche Beschreibung über dich …">{html.escape(getattr(user, 'about_me', None) or '')}</textarea>
            </label>
            <label><b>Meine Geschichte</b>
                <textarea name="my_story" rows="5" maxlength="8000" placeholder="Deine Geschichte, Werdegang oder Projekte …">{html.escape(getattr(user, 'my_story', None) or '')}</textarea>
            </label>
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
                <input type="checkbox" name="sync_now" value="1" checked style="width:auto"> Direkt nach dem Speichern auf alle Plattformen (SAL Videos, Music, Social) synchronisieren
            </label>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="submit" class="btn-success">💾 SSO-Profil speichern</button>
            </div>
        </form>
    </div>
    <div class="card" id="linked_profiles" data-profile-section="linked_profiles">
        <h2 style="margin-top:0">🔗 Verknüpfte Channels, Artists &amp; Fanpages</h2>
        <p style="color:#64748b;margin-top:0">Verwalte hier deine verknüpften SAL-Videos-Channels, SAL-Music-Künstlerprofile und SAL-Social-Fanpages zentral.</p>
        {linked_profiles_html}
    </div>
    <div class="card" id="daten" data-profile-section="daten"><h3>🧾 Mitarbeiterdaten</h3>
        <p style="font-size:12px;color:#64748b;">Ergänze fehlende Stammdaten. Änderungen werden erst nach Freigabe wirksam.</p>{profile_form}
    </div>
    <div class="card" id="vertrag" data-profile-section="vertrag"><h3>📄 Arbeitsvertrag</h3>
        <ul>{contract_rows or '<li>Für dein Profil ist noch kein Vertrag hinterlegt.</li>'}</ul>
    </div>
    <div class="card" id="abrechnung" data-profile-section="abrechnung"><h3>💶 Meine Verdienstbescheinigungen</h3>
        <table><thead><tr><th>Monat</th><th>Nettoarbeitszeit</th><th>Bruttoverdienst</th><th>Bescheinigung</th></tr></thead>
        <tbody>{statement_rows or '<tr><td colspan="4">Noch keine Verdienstbescheinigungen vorhanden.</td></tr>'}</tbody></table>
    </div>
    <div class="card" id="abwesenheit" data-profile-section="abwesenheit">
        <h3>🏖️ Urlaub & Abwesenheit {year}</h3>
        <div class="profile-grid">
            <div class="profile-stat">Urlaubsanspruch<strong>{entitlement} Tage</strong></div>
            <div class="profile-stat">Genehmigter Urlaub<strong>{approved_used} Tage</strong></div>
            <div class="profile-stat">Noch verfügbar<strong>{remaining} Tage</strong><small>{pending_days} Tage beantragt</small></div>
            <div class="profile-stat">Krankmeldungen<strong>{sick_days} Tage</strong><small>Erfasst ohne Diagnoseangaben</small></div>
        </div>
        <p style="font-size:12px;color:#64748b;">Gezählt werden Arbeitstage von Montag bis Freitag. Gesetzliche Feiertage werden derzeit nicht automatisch abgezogen.</p>
        <div class="profile-grid">
            <form method="post" action="/profile/leave" class="profile-stat" style="display:flex;flex-direction:column;gap:8px;">
                <h4 style="margin:0;">Urlaub beantragen</h4>
                <label>Von<input type="date" name="start_date" required></label>
                <label>Bis einschließlich<input type="date" name="end_date" required></label>
                <label>Hinweis (optional)<textarea name="reason" rows="2" maxlength="1000"></textarea></label>
                <button type="submit">Antrag einreichen</button>
            </form>
            <form method="post" action="/profile/sickness" class="profile-stat" style="display:flex;flex-direction:column;gap:8px;">
                <h4 style="margin:0;">Krankheitstage melden</h4>
                <label>Von<input type="date" name="start_date" required></label>
                <label>Bis einschließlich<input type="date" name="end_date" required></label>
                <small style="color:#64748b;">Bitte keine Diagnose oder Gesundheitsdetails eintragen.</small>
                <button type="submit" class="btn-secondary">Abwesenheit melden</button>
            </form>
        </div>
        <h4 style="margin-top:18px;">Meine Urlaubsanträge</h4>
        <table><thead><tr><th>Zeitraum</th><th>Dauer</th><th>Hinweis</th><th>Status</th><th>Aktion</th></tr></thead>
            <tbody>{leave_rows or '<tr><td colspan="5">Noch keine Urlaubsanträge.</td></tr>'}</tbody>
        </table>
        <h4 style="margin-top:18px;">Meine Krankmeldungen</h4>
        <table><thead><tr><th>Zeitraum</th><th>Dauer</th></tr></thead><tbody>{sick_rows or '<tr><td colspan="2">Für dieses Jahr keine Krankmeldungen erfasst.</td></tr>'}</tbody></table>
    </div>
    <div class="card" id="anfragen" data-profile-section="anfragen">
        <h3>✉️ Anfragen an die Firma</h3>
        <form method="post" action="/profile/request" style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <label>Anliegen<select name="request_type" required><option value="company">Anfrage an die Firma</option><option value="department">Anfrage an eine Abteilung</option><option value="certificate">Arbeitszeugnis beantragen</option></select></label>
            <label>Abteilung (bei Abteilungsanfrage)<select name="recipient_department"><option value="">Bitte auswählen</option>{department_options}</select></label>
            <label style="grid-column:1/-1;">Nachricht<textarea name="message" rows="4" maxlength="3000" required></textarea></label>
            <button type="submit" style="width:fit-content;">Anfrage senden</button>
        </form>
        <h4 style="margin-top:18px;">Meine Anfragen</h4>
        <table><thead><tr><th>Datum</th><th>Art</th><th>Empfänger</th><th>Nachricht</th><th>Status / Antwort</th></tr></thead>
            <tbody>{employee_request_rows or '<tr><td colspan="5">Noch keine Anfragen.</td></tr>'}</tbody>
        </table>
    </div>
    </div></div>
    """

def build_admin_leave_board(db: Session) -> str:
    users = db.query(User).order_by(User.username.asc()).all()
    entitlement_rows = "".join(
        f"""
        <tr><td>{html.escape(person.username)}</td><td>{html.escape(person.department or '')}</td>
            <td><form method="post" action="/admin/leave/entitlement" style="display:flex;gap:6px;align-items:center;margin:0;">
                <input type="hidden" name="user_id" value="{person.id}">
                <input type="number" name="annual_leave_days" min="0" max="60" value="{int(person.annual_leave_days if person.annual_leave_days is not None else 25)}" required style="width:90px;">
                <button type="submit" class="btn-cyan" style="padding:6px 9px;">Speichern</button>
            </form></td></tr>
        """
        for person in users
    )
    requests = db.query(LeaveRequest).order_by(
        LeaveRequest.status.asc(), LeaveRequest.created_at.desc()
    ).limit(250).all()
    request_rows = ""
    for item in requests:
        note_html = f'<div>{html.escape(item.admin_note)}</div>' if item.admin_note else ""
        actions = ""
        if item.status == "pending":
            actions = f"""
            <form method="post" action="/admin/leave/{item.id}/decision" style="display:flex;gap:5px;flex-wrap:wrap;margin:0;">
                <input name="admin_note" placeholder="Optionaler Hinweis" maxlength="1000">
                <button name="decision" value="approved" class="btn-success" style="padding:5px 8px;">Genehmigen</button>
                <button name="decision" value="rejected" class="btn-danger" style="padding:5px 8px;">Ablehnen</button>
            </form>
            """
        request_rows += f"""
        <tr><td>{html.escape(item.username)}</td><td>{item.start_date.strftime('%d.%m.%Y')}–{item.end_date.strftime('%d.%m.%Y')}</td>
        <td>{count_workdays(item.start_date, item.end_date)} Tage</td><td>{html.escape(item.reason or '-')}</td>
        <td>{leave_status_badge(item.status)}{note_html}</td><td>{actions}</td></tr>
        """
    year = date.today().year
    reports = db.query(SickLeaveReport).filter(
        SickLeaveReport.end_date >= date(year, 1, 1),
        SickLeaveReport.start_date <= date(year, 12, 31)
    ).order_by(SickLeaveReport.created_at.desc()).all()
    sickness_rows = "".join(
        f"<tr><td>{html.escape(item.username)}</td><td>{item.start_date.strftime('%d.%m.%Y')}–{item.end_date.strftime('%d.%m.%Y')}</td><td>{workdays_in_year(item.start_date, item.end_date, year)} Arbeitstage</td><td>{item.created_at.strftime('%d.%m.%Y %H:%M')}</td></tr>"
        for item in reports
    )
    return f"""
    <div class="card"><h3>🏖️ Urlaubsansprüche</h3>
        <table><thead><tr><th>Mitarbeiter</th><th>Abteilung</th><th>Urlaubstage/Jahr</th></tr></thead><tbody>{entitlement_rows}</tbody></table>
    </div>
    <div class="card"><h3>📨 Urlaubsanträge</h3>
        <table><thead><tr><th>Mitarbeiter</th><th>Zeitraum</th><th>Arbeitstage</th><th>Hinweis</th><th>Status</th><th>Entscheidung</th></tr></thead>
        <tbody>{request_rows or '<tr><td colspan="6">Keine Urlaubsanträge vorhanden.</td></tr>'}</tbody></table>
    </div>
    <div class="card"><h3>🤒 Krankmeldungen {year}</h3>
        <p style="color:#64748b;font-size:12px;">Es werden nur Zeitraum und Mitarbeitername gespeichert, keine Diagnosen.</p>
        <table><thead><tr><th>Mitarbeiter</th><th>Zeitraum</th><th>Arbeitstage</th><th>Gemeldet</th></tr></thead>
        <tbody>{sickness_rows or '<tr><td colspan="4">Keine Krankmeldungen.</td></tr>'}</tbody></table>
    </div>
    """

def build_admin_employee_request_board(db: Session) -> str:
    status_labels = {"open": "Offen", "in_progress": "In Bearbeitung", "answered": "Beantwortet"}
    requests = db.query(EmployeeRequest).order_by(EmployeeRequest.created_at.desc()).limit(300).all()
    rows = ""
    for item in requests:
        rows += f"""
        <tr><td>{item.created_at.strftime('%d.%m.%Y %H:%M')}</td><td>{html.escape(item.username)}</td>
        <td>{html.escape(item.request_type)}</td><td>{html.escape(item.recipient_department or 'Unternehmen')}</td>
        <td style="white-space:pre-wrap;">{html.escape(item.message)}</td>
        <td><form method="post" action="/admin/employee-request/{item.id}" style="display:flex;flex-direction:column;gap:5px;min-width:190px;">
            <select name="status">
                <option value="open" {'selected' if item.status=='open' else ''}>Offen</option>
                <option value="in_progress" {'selected' if item.status=='in_progress' else ''}>In Bearbeitung</option>
                <option value="answered" {'selected' if item.status=='answered' else ''}>Beantwortet</option>
            </select>
            <textarea name="admin_response" rows="2" maxlength="3000" placeholder="Antwort">{html.escape(item.admin_response or '')}</textarea>
            <button type="submit" class="btn-cyan" style="padding:5px 8px;">Aktualisieren</button>
        </form></td></tr>
        """
    return f"""
    <div class="card"><h3>✉️ Mitarbeiteranfragen & Arbeitszeugnisse</h3>
        <table><thead><tr><th>Datum</th><th>Mitarbeiter</th><th>Art</th><th>Empfänger</th><th>Anfrage</th><th>Status / Antwort</th></tr></thead>
        <tbody>{rows or '<tr><td colspan="6">Keine Mitarbeiteranfragen vorhanden.</td></tr>'}</tbody></table>
    </div>
    """

def build_admin_payroll_board(db: Session) -> str:
    pending_changes = db.query(EmployeeProfileChange).filter_by(status="pending").order_by(
        EmployeeProfileChange.created_at.asc()
    ).limit(250).all()
    change_rows = ""
    for item in pending_changes:
        employee = db.query(User).filter_by(id=item.employee_id).first()
        proposed = json.loads(item.changes_json or "{}")
        values = "".join(
            f"<li><b>{html.escape(PROFILE_CHANGE_FIELDS[key])}:</b> "
            f"{html.escape(format_profile_value(key, getattr(employee, key)) if employee else '—')} "
            f"→ {html.escape(format_profile_value(key, value))}</li>"
            for key, value in proposed.items() if key in PROFILE_CHANGE_FIELDS
        )
        change_rows += f"""
        <tr><td>{html.escape(item.username)}</td><td>{item.created_at.strftime('%d.%m.%Y %H:%M')}</td>
        <td><ul style="margin:0;padding-left:18px;">{values}</ul></td>
        <td>{html.escape((employee.department or '—') if employee else '—')}</td><td>
            <form method="post" action="/admin/profile-change/{item.id}" style="display:flex;gap:6px;">
                <button name="decision" value="approved" class="btn-success" style="padding:5px 8px;">Genehmigen</button>
                <button name="decision" value="rejected" class="btn-danger" style="padding:5px 8px;">Ablehnen</button>
            </form>
        </td></tr>
        """

    users = db.query(User).order_by(User.username.asc()).all()
    employee_options = "".join(
        f'<option value="{person.id}">{html.escape(person.username)} · {html.escape(person.department or "")}</option>'
        for person in users
    )
    contract_rows = ""
    for person in users:
        profile_details = "".join(
            f"<li><b>{html.escape(PROFILE_CHANGE_FIELDS[key])}:</b> "
            f"{html.escape(format_profile_value(key, getattr(person, key)))}</li>"
            for key in PROFILE_CHANGE_FIELDS
        )
        profile_details += f"<li><b>E-Mail:</b> {html.escape(person.email or '—')}</li>"
        contracts = db.query(EmployeeContract).filter_by(employee_id=person.id).order_by(
            EmployeeContract.created_at.desc()
        ).all()
        links = "".join(
            f'<li><a href="/profile/contract/{contract.id}">{html.escape(contract.original_filename)}</a>'
            f' · {contract.created_at.strftime("%d.%m.%Y")}</li>'
            for contract in contracts
        )
        contract_rows += f"""
        <tr><td>{html.escape(person.username)}</td><td>{html.escape(person.department or '—')}</td>
        <td><details><summary>Stammdaten anzeigen</summary><ul style="margin:4px 0;padding-left:18px;">{profile_details}</ul></details></td>
        <td><ul style="margin:0;padding-left:18px;">{links or '<li>Kein Vertrag hinterlegt</li>'}</ul></td>
        <td><form method="post" action="/admin/contracts/upload" enctype="multipart/form-data" style="display:flex;gap:6px;align-items:center;">
            <input type="hidden" name="user_id" value="{person.id}">
            <input type="file" name="contract_pdf" accept="application/pdf,.pdf" required>
            <button type="submit" class="btn-cyan" style="padding:5px 8px;">PDF hochladen</button>
        </form></td></tr>
        """

    statements = db.query(PayrollStatement).order_by(
        PayrollStatement.period.desc(), PayrollStatement.username.asc()
    ).limit(300).all()
    statement_rows = "".join(
        f'<tr><td>{html.escape(item.period)}</td><td>{html.escape(item.username)}</td>'
        f'<td>{"Festgehalt" if item.compensation_type == "monthly" else "Stundenlohn"}</td>'
        f'<td>{Decimal(item.hours or 0):.2f} Std.</td><td>{Decimal(item.amount or 0):.2f} €</td>'
        f'<td><a class="btn-cyan" href="/payroll/{item.id}">PDF öffnen</a></td></tr>'
        for item in statements
    )
    return f"""
    <div class="card"><h3>✅ Freigabe von Profiländerungen</h3>
        <p style="color:#64748b;font-size:12px;">Gehalts- und persönliche Profildaten werden erst nach deiner Freigabe wirksam.</p>
        <table><thead><tr><th>Mitarbeiter</th><th>Eingereicht</th><th>Änderungen</th><th>Abteilung</th><th>Entscheidung</th></tr></thead>
        <tbody>{change_rows or '<tr><td colspan="5">Keine offenen Profiländerungen.</td></tr>'}</tbody></table>
    </div>
    <div class="card"><h3>💶 Verdienstbescheinigung erzeugen</h3>
        <form method="post" action="/admin/payroll/generate" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap;">
            <label>Mitarbeiter<select name="user_id" required>{employee_options}</select></label>
            <label>Abrechnungsmonat<input type="month" name="period" required value="{date.today().strftime('%Y-%m')}"></label>
            <button type="submit" class="btn-success">Brutto-Bescheinigung erstellen</button>
            <a class="btn-cyan" href="/admin/payroll/preview" target="_blank">Demo-Vorschau mit fiktiven Daten</a>
        </form>
        <p style="font-size:12px;color:#64748b;">Stundenlohn: erfasste Nettoarbeitszeit × Brutto-Stundenlohn. Festgehalt: gespeichertes Brutto-Monatsgehalt, unabhängig von den erfassten Stunden. Die Portal-PDF berechnet keine Lohnsteuer und Sozialabgaben; Netto bleibt deshalb offen. Die Demo-Vorschau speichert nichts und ist keine echte Abrechnung.</p>
    </div>
    <div class="card"><h3>📄 Arbeitsverträge</h3>
        <table><thead><tr><th>Mitarbeiter</th><th>Abteilung</th><th>Abrechnungsrelevante Daten</th><th>Hinterlegte Verträge</th><th>PDF hinzufügen</th></tr></thead>
        <tbody>{contract_rows or '<tr><td colspan="5">Keine Mitarbeiter vorhanden.</td></tr>'}</tbody></table>
    </div>
    <div class="card"><h3>🗂️ Erstellte Verdienstbescheinigungen</h3>
        <table><thead><tr><th>Monat</th><th>Mitarbeiter</th><th>Vergütungsart</th><th>Nettoarbeitszeit</th><th>Bruttoverdienst</th><th>PDF</th></tr></thead>
        <tbody>{statement_rows or '<tr><td colspan="6">Noch keine Bescheinigungen erstellt.</td></tr>'}</tbody></table>
    </div>
    """

def render_layout(
    user: User,
    db: Session,
    active_tab: str,
    content: str,
    current_inv: str = "",
    current_draft_id: int = 0,
) -> str:

    allowed_views = user_navigation(user) if AGENCY_MODE else (user.allowed_views or "").split(",")
    disabled_nav_tabs = get_disabled_nav_tabs(db, Setting)
    nav_links = ""
    combined_nav_tabs = (agency_applications(db) if AGENCY_MODE
                         else list(ALL_NAV_TABS) + get_active_plugin_nav_tabs(db, Setting))
    combined_nav_tabs = [
        (key, label) for key, label in combined_nav_tabs
        if key not in disabled_nav_tabs
    ]
    # SAL_PLATFORMS_NAV: presentation only; keep individual permission keys + master 'platforms' key.
    platform_keys = {'platforms', 'sal-videos', 'sal-music', 'sal-social'}
    platform_link_added = False
    for tab_id, tab_label in combined_nav_tabs:
        if AGENCY_MODE and tab_id in platform_keys:
            if not platform_link_added and (user.role == "admin" or "platforms" in allowed_views or tab_id in allowed_views):
                target_plat = next((k for k in ('sal-videos', 'sal-music', 'sal-social') if user.role == "admin" or "platforms" in allowed_views or k in allowed_views), 'sal-videos')
                act = "active" if active_tab in platform_keys else ""
                nav_links += f'<a href="/agency/{target_plat}" class="{act}">🧩 Plattformen</a>'
                platform_link_added = True
            continue
        agency_tab = AGENCY_MODE and tab_id in AGENCY_NAV_KEYS
        if user.role == "admin" or tab_id in allowed_views:
            act = "active" if active_tab == tab_id else ""
            h_cls = "help-btn" if tab_id == "help" else ""
            url = f"/agency/{tab_id}" if agency_tab else f"/?tab={tab_id}"
            nav_links += f'<a href="{url}" class="{act} {h_cls}">{tab_label}</a>'

    rights = getattr(user, "agency_rights", None) if AGENCY_MODE else None
    left_bar = render_agency_sidebar(db) if (AGENCY_MODE and (rights is None or "artists" in rights["apps"])) else ""
    if AGENCY_MODE:
        visible_services = "".join(
            f'<a class="agency-artist-tile" href="{href}">{label}</a>'
            for skey, href, label in agency_rights.SERVICES
            if is_service_enabled(db, Setting, skey) and (rights is None or skey in rights["services"])
        )
        if visible_services:
            left_bar += f'<nav aria-label="Meine Dienste" style="margin-top:auto"><div class="left-header">Meine Dienste</div><div style="display:grid;gap:8px;padding:10px">{visible_services}</div></nav>'
    task_drawer = ""
    tasks_enabled = is_module_enabled(db, Setting, "tasks")
    if AGENCY_MODE and rights is not None:
        tasks_enabled = tasks_enabled and "tasks" in rights["services"]
    if AGENCY_MODE and tasks_enabled:
        personal_lists = db.query(PersonalTaskList).filter_by(owner_username=user.username).order_by(PersonalTaskList.name, PersonalTaskList.id).all()
        all_tasks = db.query(UserTask).filter_by(assigned_to=user.username).all()
        current_tasks = [task for task in all_tasks if task.list_id is None]
        drawer_lists = [("Aktuelle Aufgaben", "/agency/tasks", current_tasks)] + [
            (item.name, f"/agency/tasks?list_id={item.id}", [task for task in all_tasks if task.list_id == item.id])
            for item in personal_lists
        ]
        drawer_content = ''.join(
            f'<details class="task-drawer-list"><summary><span>{html.escape(name)}</span><span>{sum(not task.is_done for task in tasks)} offen</span></summary><div>{build_task_drawer_items(tasks)}<a class="task-drawer-manage" href="{url}">Liste verwalten →</a></div></details>'
            for name, url, tasks in drawer_lists
        )
        task_drawer = f'''<style>.task-drawer-button{{position:fixed;z-index:60;left:16px;bottom:16px;border:0;border-radius:50%;width:52px;height:52px;background:#2563eb;color:#fff;font-size:22px;box-shadow:0 7px 22px #0f172a55;cursor:pointer}}.task-drawer{{position:fixed;z-index:59;left:0;bottom:0;width:min(335px,90vw);max-height:calc(100vh - 85px);overflow:auto;transform:translateX(-105%);transition:transform .2s;background:#111b30;color:#fff;border-radius:0 12px 0 0;padding:18px;box-shadow:8px 0 30px #0f172a55}}.task-drawer.open{{transform:translateX(0)}}.task-drawer-list{{border-top:1px solid #41506a;padding:8px 0}}.task-drawer-list summary{{display:flex;justify-content:space-between;gap:8px;cursor:pointer;font-weight:700}}.task-drawer-list summary span:last-child{{color:#a9bbd4;font-size:.8rem;font-weight:500}}.task-drawer-task{{display:flex;gap:8px;align-items:start;padding:7px 2px;color:#e2e8f0;cursor:pointer}}.task-drawer-task input{{margin-top:3px;accent-color:#3b82f6}}.task-drawer-task span{{flex:1;overflow-wrap:anywhere}}.task-drawer-task small{{display:block;color:#a9bbd4;font-size:.75rem;margin-top:2px}}.task-drawer-task.done span{{color:#94a3b8;text-decoration:line-through}}.task-drawer-task-group summary{{list-style:none}}.task-drawer-task-group summary::-webkit-details-marker{{display:none}}.task-drawer-subtasks{{margin-left:12px;padding-left:10px;border-left:1px solid #46556d}}.task-drawer-empty{{display:block;color:#a9bbd4;padding:8px 0}}.task-drawer-manage{{display:block;color:#bfdbfe;text-decoration:none;padding:8px 0;font-size:.85rem}}.task-drawer-manage:hover{{color:#fff}}</style><button class="task-drawer-button" type="button" aria-label="Aufgabenlisten öffnen" aria-expanded="false" onclick="var d=document.getElementById('task-list-drawer'),o=d.classList.toggle('open');this.setAttribute('aria-expanded',o)">📋</button><aside id="task-list-drawer" class="task-drawer" aria-label="Meine Aufgabenlisten"><strong>Meine Aufgabenlisten</strong><div style="margin-top:10px">{drawer_content}</div><p><a class="task-drawer-manage" href="/agency/tasks">Aufgabenverwaltung öffnen →</a></p></aside>'''
    task_box = build_user_task_box(db, user) if tasks_enabled else ""
    time_widget = build_time_widget_html(db, user) if is_module_enabled(db, Setting, "timetracking") else ""
    timezone_setting = db.query(Setting).filter_by(key='server_time_zone').first()
    timezone_name = timezone_setting.value if timezone_setting and timezone_setting.value else 'Europe/Berlin'
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        timezone_name = 'Europe/Berlin'
    time_widget += f'''<span id="server-clock" style="color:#cbd5e1;font-size:12px;white-space:nowrap"></span><script>(()=>{{const el=document.getElementById('server-clock'), start={int(time.time()*1000)}, tick=performance.now(), zone={json.dumps(timezone_name)};function update(){{el.textContent='🕒 Serverzeit: '+new Intl.DateTimeFormat('de-DE',{{timeZone:zone,hour:'2-digit',minute:'2-digit',second:'2-digit'}}).format(new Date(start+performance.now()-tick));}}update();setInterval(update,1000);}})();</script>'''

    user_groups = [g.strip() for g in (user.allowed_groups or user.department or "Technik01").split(",") if g.strip()]
    if user.role == "admin":
        user_groups = CHAT_CHANNELS
    if AGENCY_MODE:
        user_groups = user_chat_groups(db, user)
    default_ch = user_groups[0] if user_groups else ("" if AGENCY_MODE else "Technik01")

    all_users = db.query(User).order_by(User.username).all()
    user_direct_opts = "".join([f'<option value="{html.escape(u.username)}">👤 {html.escape(u.username)} ({html.escape(u.department or "")})</option>' for u in all_users if u.username != user.username])

    chat_tab_buttons = ""
    for ch in user_groups:
        s_lbl = ch.replace("Support ", "🎧 ").replace("Technik", "🛠️ Technik")
        chat_tab_buttons += f"""
        <button type="button" class="chat-tab-btn" data-ch="{html.escape(ch, quote=True)}" onclick="switchChannel(this.dataset.ch, false, this)">
            <span>{html.escape(s_lbl)}</span><span class="unread-badge" id="badge-{html.escape(ch)}" style="display:none;">0</span>
        </button>
        """
    chat_group_choices = "".join(f'<label><input type="checkbox" data-chat-group-choice value="{html.escape(ch, quote=True)}"> {html.escape(ch)}</label><br>' for ch in user_groups) if AGENCY_MODE else ""

    b_info = get_branding_info(db, Setting)
    footer_block = render_footer_and_changelog_modal(db, Setting)
    if AGENCY_MODE:
        from modules.sal_license_client import render_forced_footer_html as _render_forced_footer
        footer_block += _render_forced_footer(db, Setting)
    header_name = (user.display_name or '').strip() or user.username
    if user.profile_image:
        profile_avatar = f'<img class="profile-avatar" src="/profile-images/{urllib.parse.quote(user.profile_image)}" alt="">'
    else:
        profile_avatar = '<span class="profile-avatar" aria-hidden="true">👤</span>'
    from modules.agency_demo import is_primary_admin as _is_primary_admin
    profile_admin_link = (
        f'<a href="/?tab=admin&sec={"tasks" if user.role == "admin" else "payroll"}">⚙️ {"Admin CP" if user.role == "admin" else "Personalverwaltung"}</a>'
        if is_hr_or_admin(user)
        else ""
    )
    if AGENCY_MODE and _is_primary_admin(db, Setting, user):
        profile_admin_link += '<a href="/agency/demo">🎭 Demo-Modus</a>'
        profile_admin_link += '<a href="/agency/license">🔑 Lizenz &amp; Footer</a>'
        if os.getenv("SAL_LICENSE_SERVER_ENABLED", "").strip().lower() == "true":
            profile_admin_link += '<a href="/agency/license-server">🛰️ Lizenz-Server</a>'
    sso_menu_block = ""
    if AGENCY_MODE:
        from modules.sal_sso_portal import sso_origin as _sso_origin, _platform_cards as _sso_platform_cards
        _sso_home = _sso_origin() + "/" if os.getenv("SAL_SSO_URL") else "/sso"
        _sso_cards = _sso_platform_cards(platform_primary_domains(db), user.role)
        _sso_links = "".join(
            f'<a href="{html.escape(c["url"], quote=True)}">{c["icon"]} {html.escape(c["name"])}</a>'
            for c in _sso_cards
        )
        sso_menu_block = (
            f'<a href="{html.escape(_sso_home, quote=True)}">🔐 Mein SSO-Portal</a>'
            f'<details class="sso-switch-details"><summary>🔄 Plattform wechseln (SSO)</summary>'
            f'<div style="padding-left:10px;display:grid;gap:2px">{_sso_links}</div></details>'
        )
    profile_switch = '''<hr><details data-profile-switch><summary>Profil wechseln</summary>
        <div data-profile-switch-choices>Auswahl öffnen …</div>
        <p data-profile-switch-status role="status"></p></details><hr>''' if AGENCY_MODE else ""
    profile_switch_script = '''<script src="/SALMUSIC/static/profile-switch.js?v=6" data-music-base="/SALMUSIC/" data-stay-on-page="true" defer onerror="document.querySelector('[data-profile-switch-status]').textContent='Profilwechsel nicht verfügbar. Bitte SAL Music und die Verbindung prüfen.'"></script>''' if AGENCY_MODE else ""
    layout_class = "layout messages-page" if active_tab == "messages" else "layout"
    global_audio_player = '''
        <style>
          #sal-global-player{position:fixed;z-index:500;left:18px;right:18px;bottom:14px;display:none;align-items:center;gap:12px;padding:10px 14px;background:#0f172a;color:#fff;border:1px solid #334155;border-radius:10px;box-shadow:0 10px 28px #0f172a66}
          #sal-global-player.is-open{display:flex}#sal-global-player strong{max-width:28vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}#sal-global-player audio{flex:1;min-width:0}#sal-global-player button{padding:4px 10px}
          @media(max-width:650px){#sal-global-player{left:8px;right:8px;bottom:8px;flex-wrap:wrap}#sal-global-player strong{max-width:72vw}#sal-global-player audio{width:100%;flex-basis:75%}}
        </style>
        <div id="sal-global-player" aria-label="Musikplayer"><strong data-name></strong><audio controls preload="metadata"></audio><button type="button" data-close>×</button></div>
        <script>
        (()=>{const player=document.getElementById('sal-global-player'),audio=player.querySelector('audio'),label=player.querySelector('[data-name]');
          let saved=null;try{saved=JSON.parse(sessionStorage.getItem('sal-private-cloud-player')||'null')}catch(_){saved=null}
          const remember=()=>{if(audio.src)sessionStorage.setItem('sal-private-cloud-player',JSON.stringify({src:audio.src,name:label.textContent,time:audio.currentTime||0}));};
          if(saved&&saved.src){audio.src=saved.src;label.textContent=saved.name||'Audio';player.classList.add('is-open');audio.addEventListener('loadedmetadata',()=>{audio.currentTime=saved.time||0;audio.play().catch(()=>{});},{once:true});}
          audio.addEventListener('timeupdate',()=>{if(Math.floor(audio.currentTime)%5===0)remember()});window.addEventListener('pagehide',remember);
          player.querySelector('[data-close]').addEventListener('click',()=>{audio.pause();audio.removeAttribute('src');audio.load();player.classList.remove('is-open');sessionStorage.removeItem('sal-private-cloud-player')});
        })();
        </script>'''
    order_counters = ""

    return f"""
    <!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>{html.escape(b_info['title'])} {html.escape(b_info['version'])}</title>{STYLE}</head>
    <body>
        <div class="topbar">
            <div class="left-top-group">
                <button type="button" class="mobile-drawer-btn" id="mobile-left-toggle" aria-label="Menü, Künstler &amp; Dienste öffnen" aria-expanded="false">☰ Menü</button>
                <a href="/" class="brand">📦 {html.escape(b_info['title'])} <span style="font-size:11px;background:#2563eb;padding:2px 7px;border-radius:4px;">{html.escape(b_info['version'])}</span></a>
                {time_widget}
            </div>
            <div class="nav">
                {nav_links}
            </div>
            <div class="right-info">
                <button type="button" class="mobile-drawer-btn" id="mobile-chat-toggle" aria-label="Chat öffnen" aria-expanded="false">💬 Chat</button>
                {order_counters}
                <details class="profile-menu">
                    <summary>{profile_avatar}<span>{html.escape(header_name)}</span><span aria-hidden="true">▾</span></summary>
                    <div class="profile-menu-list">
                        <a href="/?tab=profile">👤 Mein Profil</a>
                        <a href="/?tab=profile&amp;sec=edit_profile">✏️ Profil bearbeiten</a>
                        <a href="/?tab=settings">⚙️ Einstellungen</a>
                        <a href="/?tab=messages">💬 Nachrichten</a>
                        {sso_menu_block}
                        {profile_switch}
                        {profile_admin_link}
                        <a href="/logout" style="color:#dc2626;">Abmelden</a>
                    </div>
                </details>
            </div>
        </div>
        <div id="mobile-drawer-backdrop" class="mobile-drawer-backdrop" aria-hidden="true"></div>
        <div class="{layout_class}">
            <div class="left-sidebar">
                <div class="mobile-sidebar-bar"><span>📂 Künstler &amp; Dienste</span><button type="button" class="mobile-drawer-close" data-close-drawers aria-label="Menü schließen">✕</button></div>
                {left_bar}
            </div>
            <div class="main-area">
                {task_box}
                {content}
                {footer_block}
            </div>
            <div class="chat-sidebar">
                <div class="chat-header">
                    <span>💬 Chat (Gruppen & Direkt)</span>
                    <div style="display:flex;align-items:center;gap:6px">
                        <select id="direct-user-select" onchange="startDirectChat(this.value)" style="font-size:11px;padding:3px;max-width:140px;background:#334155;color:#fff;border:none;">
                            <option value="">👤 1:1 Direktnachricht...</option>
                            {user_direct_opts}
                        </select>
                        <button type="button" class="mobile-drawer-close" data-close-drawers aria-label="Chat schließen">✕</button>
                    </div>
                </div>
                <div class="chat-tabs">
                    {chat_tab_buttons}
                </div>
                {('<details id="chat-group-settings"><summary>Gruppen auswählen</summary>' + chat_group_choices + '</details>' if AGENCY_MODE else '')}
                <div id="chat-channel-banner" class="chat-channel-banner">Gruppe: {html.escape(default_ch)}</div>
                <div id="chat-box" class="chat-messages">Lade Chat...</div>
                <form onsubmit="sendChat(event)" class="chat-input-area" enctype="multipart/form-data">
                    <div style="display:flex;gap:6px;">
                        <input id="chat-msg-input" placeholder="Nachricht schreiben..." required style="flex:1;">
                        <button type="submit" style="padding:7px 11px;">Senden</button>
                    </div>
                    <div style="display:flex;align-items:center;gap:6px;font-size:11px;">
                        <span>📎 Datei:</span>
                        <input type="file" id="chat-file-input" accept="image/*,video/*,application/pdf" style="font-size:11px;padding:2px;">
                    </div>
                </form>
            </div>
        </div>
        {global_audio_player}
        <script>
            (() => {{
                const leftBtn = document.getElementById("mobile-left-toggle");
                const chatBtn = document.getElementById("mobile-chat-toggle");
                const backdrop = document.getElementById("mobile-drawer-backdrop");
                function closeDrawers() {{
                    document.body.classList.remove("mobile-left-open", "mobile-chat-open");
                    if (leftBtn) leftBtn.setAttribute("aria-expanded", "false");
                    if (chatBtn) chatBtn.setAttribute("aria-expanded", "false");
                }}
                if (leftBtn) leftBtn.addEventListener("click", () => {{
                    const open = !document.body.classList.contains("mobile-left-open");
                    closeDrawers();
                    if (open) {{
                        document.body.classList.add("mobile-left-open");
                        leftBtn.setAttribute("aria-expanded", "true");
                    }}
                }});
                if (chatBtn) chatBtn.addEventListener("click", () => {{
                    const open = !document.body.classList.contains("mobile-chat-open");
                    closeDrawers();
                    if (open) {{
                        document.body.classList.add("mobile-chat-open");
                        chatBtn.setAttribute("aria-expanded", "true");
                    }}
                }});
                if (backdrop) backdrop.addEventListener("click", closeDrawers);
                document.querySelectorAll("[data-close-drawers]").forEach((btn) => btn.addEventListener("click", closeDrawers));
                document.addEventListener("keydown", (ev) => {{ if (ev.key === "Escape") closeDrawers(); }});
                window.addEventListener("resize", () => {{ if (window.innerWidth > 1200) closeDrawers(); }});
            }})();
        </script>
        <script>
            let currentChatChannel = localStorage.getItem("gpc_chat_channel") || {json.dumps(default_ch)};
            const agencyChatGroups = {json.dumps(user_groups if AGENCY_MODE else None, ensure_ascii=True)};
            if (agencyChatGroups && !agencyChatGroups.includes(currentChatChannel)) currentChatChannel = agencyChatGroups[0] || "";
            let isDirectChat = localStorage.getItem("gpc_is_direct") === "true";
            let directUser = localStorage.getItem("gpc_direct_user") || "";
            let seenMaxIds = JSON.parse(localStorage.getItem("gpc_chat_seen_ids") || "{{}}");
            setInterval(() => {{
                const tEl = document.getElementById("live-work-timer");
                if (!tEl) return;
                let sec = parseInt(tEl.getAttribute("data-sec") || "0", 10) + 1;
                tEl.setAttribute("data-sec", sec);
                const h = String(Math.floor(sec / 3600)).padStart(2, "0");
                const m = String(Math.floor((sec % 3600) / 60)).padStart(2, "0");
                const s = String(sec % 60).padStart(2, "0");
                tEl.innerText = h + ":" + m + ":" + s;
            }}, 1000);

            function toggleTaskBox() {{
                const body = document.getElementById("task-banner-body");
                const lbl = document.getElementById("task-toggle-label");
                if (!body) return;
                const expanded = body.style.display === "none";
                setTaskBoxExpanded(expanded, true);
            }}

            function setTaskBoxExpanded(expanded, persist) {{
                const banner = document.getElementById("task-banner");
                const body = document.getElementById("task-banner-body");
                const lbl = document.getElementById("task-toggle-label");
                if (!body || !banner || !lbl) return;
                body.style.display = expanded ? "block" : "none";
                lbl.innerText = expanded ? "▲ Einklappen" : "▼ Aufklappen";
                if (persist) {{
                    localStorage.setItem("gpc_task_box_open_" + banner.dataset.user, expanded ? "true" : "false");
                }}
            }}

            function initializeTaskBox() {{
                const banner = document.getElementById("task-banner");
                if (!banner) return;
                const saved = localStorage.getItem("gpc_task_box_open_" + banner.dataset.user);
                setTaskBoxExpanded(saved !== "false", false);
            }}

            async function toggleTask(taskId, isChecked, checkbox) {{
                const fd = new FormData();
                fd.append("task_id", taskId);
                fd.append("is_done", isChecked ? "true" : "false");
                try {{
                    const response = await fetch("/api/toggle_task", {{ method: "POST", body: fd }});
                    if (!response.ok) throw new Error("Status " + response.status);
                    if (checkbox) checkbox.defaultChecked = isChecked;
                    await refreshLiveTasks();
                }} catch (error) {{
                    if (checkbox) checkbox.checked = !isChecked;
                    console.error("Aufgabenstatus konnte nicht gespeichert werden:", error);
                    alert("Die Aufgabenänderung konnte nicht gespeichert werden. Bitte erneut versuchen.");
                }}
            }}

            function hasUnsavedFormChanges(container) {{
                if (!container) return false;
                return Array.from(container.querySelectorAll("input, textarea, select")).some(field => {{
                    if (field.type === "checkbox" || field.type === "radio") return field.checked !== field.defaultChecked;
                    if (field.tagName === "SELECT") {{
                        return field.value !== field.dataset.liveInitialValue;
                    }}
                    return field.value !== field.defaultValue;
                }});
            }}

            function snapshotSelectValues(container) {{
                if (!container) return;
                container.querySelectorAll("select").forEach(field => {{
                    field.dataset.liveInitialValue = field.value;
                }});
            }}

            async function refreshLiveTasks() {{
                const banner = document.getElementById("task-banner");
                const board = document.getElementById("admin-task-board");
                if (!banner && !board) return;
                try {{
                    const response = await fetch("/api/live/tasks", {{ cache: "no-store" }});
                    if (!response.ok) throw new Error("Status " + response.status);
                    const payload = await response.json();
                    const taskPage = new DOMParser().parseFromString(payload.task_box, "text/html");
                    const updatedBanner = taskPage.getElementById("task-banner");
                    if (banner && !banner.contains(document.activeElement) && !hasUnsavedFormChanges(banner)) {{
                        const currentBody = banner.querySelector("#task-banner-body");
                        const updatedBody = updatedBanner && updatedBanner.querySelector("#task-banner-body");
                        const currentStats = banner.querySelector(".task-banner-header > div");
                        const updatedStats = updatedBanner && updatedBanner.querySelector(".task-banner-header > div");
                        if (updatedBanner && (currentBody.innerHTML !== updatedBody.innerHTML || currentStats.innerHTML !== updatedStats.innerHTML)) {{
                            const expanded = currentBody.style.display !== "none";
                            banner.outerHTML = updatedBanner.outerHTML;
                            setTaskBoxExpanded(expanded, false);
                            snapshotSelectValues(document.getElementById("task-banner"));
                        }}
                    }}
                    if (board && !board.contains(document.activeElement) && !board.querySelector("details[open]") && !hasUnsavedFormChanges(board)) {{
                        const adminPage = new DOMParser().parseFromString(payload.admin_board || "", "text/html");
                        const updatedBoard = adminPage.getElementById("admin-task-board");
                        if (updatedBoard && board.innerHTML !== updatedBoard.innerHTML) {{
                            board.outerHTML = updatedBoard.outerHTML;
                            snapshotSelectValues(document.getElementById("admin-task-board"));
                        }}
                    }}
                }} catch (error) {{
                    console.error("Aufgaben konnten nicht live aktualisiert werden:", error);
                }}
            }}

            async function loadChat(forceScroll = false) {{
                try {{
                    if (agencyChatGroups && !isDirectChat && !currentChatChannel) return;
                    const url = isDirectChat 
                        ? `/api/chat?direct_user=${{encodeURIComponent(directUser)}}`
                        : `/api/chat?channel=${{encodeURIComponent(currentChatChannel)}}`;
                    const res = await fetch(url);
                    const payload = await res.json();
                    const data = payload.messages || [];
                    const stats = payload.channel_stats || {{}};

                    if (!isDirectChat && stats[currentChatChannel]) {{
                        seenMaxIds[currentChatChannel] = stats[currentChatChannel].max_id;
                        localStorage.setItem("gpc_chat_seen_ids", JSON.stringify(seenMaxIds));
                    }}

                    Object.keys(stats).forEach(ch => {{
                        const bdg = document.getElementById("badge-" + ch);
                        if (!bdg) return;
                        const maxId = stats[ch].max_id || 0;
                        if (seenMaxIds[ch] === undefined) {{
                            seenMaxIds[ch] = maxId;
                            localStorage.setItem("gpc_chat_seen_ids", JSON.stringify(seenMaxIds));
                        }}
                        if (ch !== currentChatChannel && maxId > (seenMaxIds[ch] || 0)) {{
                            bdg.innerText = "🔴 Neu";
                            bdg.style.display = "inline-block";
                        }} else {{
                            bdg.style.display = "none";
                        }}
                    }});

                    const box = document.getElementById("chat-box");
                    const atBottom = forceScroll || (box.scrollHeight - box.scrollTop <= box.clientHeight + 60);
                    box.innerHTML = data.map(m => {{
                        let mediaHtml = "";
                        if (m.media_url) {{
                            if (m.media_type === "image") {{
                                const safeTitle = (`Chat-Bild von ${{m.sender}} (${{m.time}})`).replace(/'/g, "");
                                mediaHtml = `<div style="margin-top:5px;"><a href="javascript:void(0)" onclick="openImagePopup('${{m.media_url}}', '${{safeTitle}}')" title="Klicken für Popup-Ansicht"><img src="${{m.media_url}}" style="max-width:180px;max-height:140px;border-radius:4px;cursor:pointer;border:1px solid #cbd5e1;transition:transform 0.12s;" onmouseover="this.style.transform='scale(1.03)'" onmouseout="this.style.transform='scale(1)'"></a></div>`;
                            }} else if (m.media_type === "video") {{
                                mediaHtml = `<div style="margin-top:5px;"><video src="${{m.media_url}}" controls style="max-width:190px;max-height:140px;border-radius:4px;"></video></div>`;
                            }} else {{
                                mediaHtml = `<div style="margin-top:5px;"><a href="${{m.media_url}}" target="_blank" class="btn btn-secondary" style="padding:3px 7px;font-size:11px;">📄 PDF Dokument öffnen</a></div>`;
                            }}
                        }}
                        return `
                        <div class="chat-msg ${{m.is_important ? 'important' : ''}}">
                            ${{m.is_important ? '<div class="imp-banner">🚨 WICHTIG / KUNDEN-RÜCKSPRACHE</div>' : ''}}
                            <div class="meta"><b>${{m.sender}} (${{m.department}}) · ${{({{suite:'SAL Suite',music:'SAL Music',videos:'SAL Videos',social:'SAL Social'}})[m.source_platform] || 'SAL Suite'}}</b><span>${{m.time}}</span></div>
                            <div>${{m.message}}</div>
                            ${{mediaHtml}}
                        </div>`;
                    }}).join("") || `<div style='color:#94a3b8;font-size:12px;text-align:center;margin-top:20px;'>Keine Nachrichten vorhanden.</div>`;
                    if (atBottom) box.scrollTop = box.scrollHeight;
                }} catch(e) {{}}
            }}

            async function sendChat(e) {{
                e.preventDefault();
                if (agencyChatGroups && !isDirectChat && !currentChatChannel) return;
                const inp = document.getElementById("chat-msg-input");
                const fileInp = document.getElementById("chat-file-input");
                if (!inp.value.trim() && (!fileInp.files || fileInp.files.length === 0)) return;
                const fd = new FormData();
                if (isDirectChat) {{
                    fd.append("direct_user", directUser);
                }} else {{
                    fd.append("channel", currentChatChannel);
                }}
                fd.append("message", inp.value);
                if (fileInp.files && fileInp.files.length > 0) {{
                    fd.append("file", fileInp.files[0]);
                }}
                inp.value = "";
                fileInp.value = "";
                await fetch("/api/chat", {{ method: "POST", body: fd }});
                loadChat(true);
            }}

            if (agencyChatGroups) {{
                const storageKey = "sal_chat_buttons_" + {json.dumps(str(user.id))};
                let selected;
                try {{ selected = JSON.parse(localStorage.getItem(storageKey)); }} catch (_) {{ selected = null; }}
                if (!Array.isArray(selected)) selected = agencyChatGroups.slice();
                const choices = document.querySelectorAll("[data-chat-group-choice]");
                function updateChatChoices() {{
                    const visible = Array.from(choices).filter(c => c.checked).map(c => c.value);
                    localStorage.setItem(storageKey, JSON.stringify(visible));
                    document.querySelectorAll(".chat-tab-btn").forEach(b => b.hidden = !visible.includes(b.dataset.ch));
                }}
                choices.forEach(c => {{ c.checked = selected.includes(c.value); c.addEventListener("change", updateChatChoices); }});
                updateChatChoices();
            }}
            document.querySelectorAll(".chat-tab-btn").forEach(b => {{
                if (b.getAttribute("data-ch") === currentChatChannel && !isDirectChat) b.classList.add("active");
            }});
            initializeTaskBox();
            snapshotSelectValues(document);
            setInterval(refreshLiveTasks, 5000);
            loadChat(true);
            setInterval(() => loadChat(false), 3000);
        </script>
    {task_drawer}
    {'<script defer src="/cloud/media-picker.js"></script>' if AGENCY_MODE else ''}
    {profile_switch_script}
    <script src="/suite-spa.js?v=1" defer></script>
    </body></html>
    """

def render_images_for_log(images: list) -> str:
    if not images:
        return ""
    cards = ""
    for img in images:
        st_cls = "stage-in" if "Eingang" in (img.stage or "") else "stage-out"
        st_lbl = "📥 Eingang" if "Eingang" in (img.stage or "") else "📤 Ausgang"
        url = f"/uploads/{urllib.parse.quote(img.filename)}"
        pop_title = f"Retoure {img.invoice_no or ''} – {img.stage or ''}"
        safe_pop_title = html.escape(pop_title).replace("'", "")
        cards += f"""
        <div class="img-card" style="cursor:pointer;" onclick="openImagePopup('{url}', '{safe_pop_title}')" title="Klicken für Popup-Vorschau ({html.escape(img.stage or '')})">
            <a href="javascript:void(0)" style="display:block;">
                <img src="{url}" alt="Gerätefoto">
            </a>
            <span class="img-stage {st_cls}">{st_lbl}</span>
        </div>
        """
    return f'<div class="img-gallery">{cards}</div>'

# --- HAUPTROUTE ---

@app.get("/http-setup", response_class=HTMLResponse)
def http_setup(request: Request, db: Session = Depends(get_db)):
    b_info = get_branding_info(db, Setting)
    name_setting = db.query(Setting).filter_by(key="netbios_name").first()
    ip_setting = db.query(Setting).filter_by(key="server_ip").first()
    try:
        netbios_name = normalize_netbios_name(
            name_setting.value if name_setting else "SAL-SUITE"
        ).lower()
    except ValueError:
        netbios_name = "sal-suite"
    try:
        server_ip = str(ipaddress.IPv4Address(ip_setting.value)) if ip_setting else ""
    except ValueError:
        server_ip = ""

    request_host = (request.url.hostname or "").rstrip(".").lower()
    valid_hosts = {netbios_name, f"{netbios_name}.local"}
    if server_ip:
        valid_hosts.add(server_ip)
    portal_host = request_host if request_host in valid_hosts else netbios_name
    https_port = os.getenv("SAL_HTTPS_PORT", "443")
    port_suffix = f":{https_port}" if https_port != "443" else ""
    portal_url = f"https://{portal_host}{port_suffix}/"
    if AGENCY_MODE and os.getenv("SAL_PUBLIC_URL"):
        portal_url = os.environ["SAL_PUBLIC_URL"].rstrip("/") + "/"
    try:
        with open(os.path.join(CERTS_DIR, "server.crt"), "rb") as cert_file:
            cert_hash = hashlib.sha256(cert_file.read()).hexdigest().upper()
    except OSError:
        cert_hash = "Noch nicht verfügbar"

    page = """<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sicherer Zugriff – __TITLE__</title>
  <style>
    :root { color-scheme: light; font-family: Inter, "Segoe UI", Arial, sans-serif; color: #0f172a; }
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100vh; padding: 32px 18px; display: grid; place-items: center; background: radial-gradient(circle at 15% 10%, #1e3a8a 0, #0f172a 46%, #020617 100%); }
    main { width: min(940px, 100%); }
    .brand { display: flex; align-items: center; gap: 12px; color: #f8fafc; margin: 0 0 20px 4px; }
    .brand-icon { display: grid; place-items: center; width: 44px; height: 44px; border-radius: 13px; background: linear-gradient(135deg, #3b82f6, #1d4ed8); font-size: 23px; box-shadow: 0 8px 24px #02061780; }
    .brand-name { font-size: 18px; font-weight: 750; letter-spacing: -.02em; }
    .version { margin-left: auto; padding: 5px 10px; border: 1px solid #ffffff24; border-radius: 999px; color: #cbd5e1; font-size: 12px; }
    .panel { overflow: hidden; border: 1px solid #ffffff20; border-radius: 20px; background: #f8fafc; box-shadow: 0 28px 80px #02061780; }
    .hero { padding: 32px 36px 26px; background: linear-gradient(120deg, #eff6ff, #fff 58%, #eef2ff); border-bottom: 1px solid #e2e8f0; }
    .eyebrow { margin: 0 0 10px; color: #2563eb; font-size: 11px; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; }
    h1 { margin: 0; color: #0f172a; font-size: clamp(25px, 4vw, 36px); letter-spacing: -.04em; }
    .lead { max-width: 720px; margin: 12px 0 0; color: #475569; font-size: 15px; line-height: 1.65; }
    .steps { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; padding: 22px 28px 18px; }
    .step { padding: 20px; border: 1px solid #e2e8f0; border-radius: 15px; background: #fff; }
    .step-number { display: inline-grid; place-items: center; width: 31px; height: 31px; margin-bottom: 13px; border-radius: 9px; background: #dbeafe; color: #1d4ed8; font-size: 13px; font-weight: 800; }
    h2 { margin: 0 0 8px; font-size: 17px; }
    .step p { margin: 0; color: #64748b; font-size: 13.5px; line-height: 1.6; }
    .button-row { padding: 0 28px 24px; display: flex; flex-wrap: wrap; gap: 12px; }
    .button { min-height: 46px; display: inline-flex; align-items: center; justify-content: center; gap: 9px; padding: 0 19px; border: 0; border-radius: 11px; color: #fff; background: linear-gradient(135deg, #2563eb, #1d4ed8); box-shadow: 0 6px 15px #1d4ed833; font-size: 14px; font-weight: 750; text-decoration: none; transition: transform .15s, box-shadow .15s; }
    .button:hover { transform: translateY(-1px); box-shadow: 0 9px 20px #1d4ed844; }
    .button.secondary { color: #1e40af; background: #eff6ff; border: 1px solid #bfdbfe; box-shadow: none; }
    .fingerprint { margin: 0 28px 18px; padding: 14px 15px; border: 1px solid #cbd5e1; border-radius: 11px; background: #f1f5f9; color: #334155; font-size: 12px; line-height: 1.55; }
    .warning { margin: 0 28px 22px; padding: 13px 15px; border: 1px solid #fde68a; border-radius: 11px; background: #fffbeb; color: #854d0e; font-size: 12.5px; line-height: 1.55; }
    footer { padding: 15px 28px; border-top: 1px solid #e2e8f0; color: #64748b; font-size: 12px; text-align: center; }
    code { padding: 2px 6px; border-radius: 5px; background: #e2e8f0; color: #1e293b; }
    @media (max-width: 650px) { body { padding: 18px 12px; } .hero { padding: 25px 22px 21px; } .steps { grid-template-columns: 1fr; padding: 16px 18px; } .button-row { padding: 0 18px 18px; } .button { width: 100%; } .warning { margin: 0 18px 18px; } footer { padding: 14px 18px; } }
  </style>
</head>
<body>
  <main>
    <header class="brand">
      <span class="brand-icon" aria-hidden="true">📦</span>
      <span class="brand-name">__TITLE__</span>
      <span class="version">__VERSION__</span>
    </header>
    <section class="panel">
      <div class="hero">
        <p class="eyebrow">__TITLE__ · Sicherer Zugriff</p>
        <h1>Portal sicher einrichten</h1>
        <p class="lead">Für eine verschlüsselte Verbindung muss das lokale Serverzertifikat auf diesem Gerät als vertrauenswürdig installiert sein. Danach öffnet der Button das Portal über HTTPS.</p>
      </div>
      <div class="steps">
        <article class="step">
          <span class="step-number">01</span>
          <h2>Zertifikat herunterladen</h2>
          <p>Lade das öffentliche Serverzertifikat herunter. Es enthält keinen privaten Schlüssel.</p>
        </article>
        <article class="step">
          <span class="step-number">02</span>
          <h2>Von der IT installieren lassen</h2>
          <p>Auf Firmen-PCs sollte die IT das Zertifikat zentral verteilen. Eine manuelle Installation nur nach Prüfung des Fingerprints durchführen.</p>
        </article>
      </div>
      <div class="button-row">
        <a class="button secondary" href="/download_cert">↓ Zertifikat herunterladen</a>
        <a class="button" href="__PORTAL_URL__">🔒 Zum Portal über HTTPS</a>
      </div>
      <div class="fingerprint">SHA-256-Dateihash (mit dem separat von der IT bereitgestellten Wert vergleichen):<br><code>__CERT_HASH__</code></div>
      <p class="warning"><strong>Sicherheitshinweis:</strong> Da diese Einrichtungsseite über HTTP geladen wird, kann ein Angreifer im Netzwerk die Download-Datei austauschen. Den Fingerprint deshalb über einen unabhängigen, vertrauenswürdigen Weg bestätigen lassen. Der HTTPS-Button installiert kein Zertifikat automatisch.</p>
      <footer>__FOOTER__</footer>
    </section>
  </main>
</body>
</html>"""
    return (
        page.replace("__TITLE__", html.escape(b_info["title"]))
        .replace("__VERSION__", html.escape(b_info["version"]))
        .replace("__FOOTER__", html.escape(b_info["footer"]))
        .replace("__PORTAL_URL__", html.escape(portal_url, quote=True))
        .replace("__CERT_HASH__", html.escape(cert_hash))
    )

@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    tab: str = "cloud",
    sec: str = "tasks",
    gsub: str = "system",
    return_to: str = "",
    invoice_no: str = "",
    f_day: str = "",
    f_week: str = "",
    f_month: str = "",
    f_year: str = "",
    f_shop: str = "",
    f_status: str = "",
    f_user: str = "",
    f_kind: str = "",
    edit_id: int = 0,
    draft_id: int = 0,
    folder_id: Optional[int] = None,
    cam_group: str = "",
    label_pos: str = "",
    msg: str = "",
    db: Session = Depends(get_db)
):
    if AGENCY_MODE and render_sso_portal is not None:
        from modules.sal_sso_portal import is_sso_host
        if is_sso_host(request):
            return render_sso_portal(request, db, return_to=return_to, msg=msg, err=request.query_params.get("err", ""))
    if AGENCY_MODE:
        from modules.sal_remote import is_rdp_host, render_rdp_standalone
        if is_rdp_host(request):
            return render_rdp_standalone(request, db, notice=msg)
    user = get_current_user(request, db)
    if not user:
        login_return_to = (
            return_to
            if return_to == DESKTOP_ADMIN_RETURN_TO or valid_sso_return_path(return_to) else ""
        )
        b_info = get_branding_info(db, Setting)
        changelog_html = markdown_to_html(read_changelog_md())
        login_action = "/agency/login" if AGENCY_MODE else "/login"
        login_html = f"""
        <html><head><meta charset="utf-8"><title>{html.escape(b_info['title'])} {html.escape(b_info['version'])} - Login</title>{STYLE}</head>
        <body style="display:flex;flex-direction:column;justify-content:center;align-items:center;min-height:100vh;background:#0f172a;padding:24px;box-sizing:border-box;">
            <div style="display:grid;grid-template-columns:390px 520px;gap:24px;max-width:950px;width:100%;align-items:stretch;">
                <div class="card" style="margin:0;padding:35px;display:flex;flex-direction:column;justify-content:center;">
                    <div style="display:inline-flex;align-items:center;gap:8px;margin-bottom:6px;">
                        <span style="font-size:24px;">📦</span>
                        <h2 style="margin:0;font-size:21px;color:#0f172a;">{html.escape(b_info['title'])}</h2>
                        <span style="background:#2563eb;color:#fff;font-size:11.5px;font-weight:800;padding:2px 8px;border-radius:5px;">{html.escape(b_info['version'])}</span>
                    </div>
                    <p style="color:#64748b;margin-top:0;margin-bottom:22px;font-size:13px;">
                        Modulares Operations-, Retouren-, Cloud-, Kamera- & Werkstatt-Portal
                    </p>
                    <form method="post" action="{login_action}" style="display:flex;flex-direction:column;gap:12px;margin:0;">
                        <input type="hidden" name="return_to" value="{html.escape(login_return_to, quote=True)}">
                        <input name="username" placeholder="Benutzername" required autofocus>
                        <input type="password" name="password" placeholder="Passwort" required>
                        <button type="submit" style="justify-content:center;margin-top:6px;padding:10px;">🔐 Anmelden</button>
                    </form>
                    {f'<p role="status">{html.escape(msg)}</p>' if msg else ''}
                    {render_social_login(db, login_return_to) if AGENCY_MODE else ''}
                    <div style="margin-top:22px;padding-top:14px;border-top:1px solid #e2e8f0;font-size:11.5px;color:#64748b;text-align:center;">
                        {html.escape(b_info['footer'])}
                    </div>
                </div>

                <div style="background:#1e293b;border:1px solid #334155;border-radius:10px;padding:22px 24px;color:#f8fafc;max-height:460px;overflow-y:auto;box-shadow:0 10px 25px rgba(0,0,0,0.35);">
                    {changelog_html}
                </div>
            </div>
        </body></html>
        """
        if AGENCY_MODE:
            return HTMLResponse(login_html, headers={"Referrer-Policy": "same-origin", "Cache-Control": "no-store"})
        return login_html

    allowed_views = user_navigation(user) if AGENCY_MODE else (user.allowed_views or "").split(",")
    if AGENCY_MODE:
        allowed_views = [view for view in allowed_views if view not in AGENCY_DISABLED_TABS]
        if tab in AGENCY_DISABLED_TABS or tab in AGENCY_NAV_KEYS:
            agency_tab = "news" if tab in AGENCY_DISABLED_TABS else tab
            if user.role != "admin" and agency_tab not in allowed_views:
                return RedirectResponse("/?tab=settings" if user.agency_rights is not None else "/agency/news", status_code=303)
            return RedirectResponse(f"/agency/{agency_tab}", status_code=303)
        if tab == "admin" and sec in AGENCY_DISABLED_ADMIN_SECTIONS:
            return RedirectResponse("/?tab=admin&sec=tasks", status_code=303)
        if tab == "admin" and sec == "cameras":
            return RedirectResponse("/?tab=admin", status_code=303)
    if tab == "admin" and user.role != "admin" and is_hr_or_admin(user):
        sec = "payroll"
    if user.role != "admin" and tab not in allowed_views and tab not in ("profile", "settings", "messages") and not (tab == "admin" and is_hr_or_admin(user)):
        if AGENCY_MODE:
            return RedirectResponse("/?tab=settings" if user.agency_rights is not None else "/agency/news", status_code=303)
        tab = allowed_views[0] if allowed_views else "cloud"

    alert_html = f'<div class="alert">✅ {html.escape(msg)}</div>' if msg else ""

    if tab == "shop":
        return render_layout(user, db, "shop", alert_html + render_store_management(request, db))

    if tab == "profile":
        return render_layout(user, db, "profile", render_employee_profile(user, db, alert_html, sec))

    if tab == "settings":
        social_settings = render_social_account(db, user) if AGENCY_MODE else ""
        return render_layout(user, db, "settings", render_account_settings(user, alert_html) + social_settings)

    if tab == "messages":
        content = f"""
        {alert_html}
        <div class="card" style="margin:0 0 12px 0;">
            <h2 style="margin:0;">💬 Nachrichten</h2>
            <p style="margin:5px 0 0;color:#64748b;">Wähle eine Gruppe oder einen Mitarbeiter. Nachrichten werden automatisch aktualisiert.</p>
        </div>
        """
        return render_layout(user, db, "messages", content)

    if tab == "cloud":
        if AGENCY_MODE and not cloud_can_open_folder(db, user, folder_id):
            return HTMLResponse("Ordner nicht gefunden oder kein Zugriff.", status_code=404)
        cloud_groups = [g.name for g in db.query(PermissionGroup).order_by(PermissionGroup.name)] if AGENCY_MODE else None
        content = render_cloud_tab(request, user, db, CloudItem, User, folder_id, alert_html, agency=AGENCY_MODE, group_names=cloud_groups)
        return render_layout(user, db, "cloud", content)

    # --- TAB: KAMERA VIEW PAGE ---
    if tab == "cams":
        content = render_cams_view_page(request, user, db, Camera, Setting, cam_group.strip(), alert_html)
        return render_layout(user, db, "cams", content)

    # --- TAB 4: REP MIX (HERSTELLER, MODELLNAME, AUTOMATISCHER BEARBEITER & LABEL-HINWEIS) ---
    if tab == "help":
        chk_setting = db.query(Setting).filter_by(key="help_checklist").first()
        err_setting = db.query(Setting).filter_by(key="help_errors").first()
        chk_txt = chk_setting.value if chk_setting else DEFAULT_HELP_CHECKLIST
        err_txt = err_setting.value if err_setting else DEFAULT_HELP_ERRORS
        content = f"""
        <div class="card">
            <h2>📖 Leitfaden & Prüfliste zur Retouren-Bearbeitung</h2>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-top:15px;">
                <div style="background:#f8fafc;border:1px solid #cbd5e1;border-left:5px solid #2563eb;border-radius:8px;padding:18px;">
                    <h3 style="color:#1e40af;">✅ Standard-Prüfliste</h3>
                    <div style="white-space:pre-wrap;line-height:1.6;font-size:14px;">{html.escape(chk_txt)}</div>
                </div>
                <div style="background:#fffbeb;border:1px solid #fde68a;border-left:5px solid #d97706;border-radius:8px;padding:18px;">
                    <h3 style="color:#92400e;">⚠️ Häufige Fehler & Lösungen</h3>
                    <div style="white-space:pre-wrap;line-height:1.6;font-size:14px;">{html.escape(err_txt)}</div>
                </div>
            </div>
        </div>
        """
        return render_layout(user, db, "help", content)

    # --- TAB: WARTELISTE ---
    # --- TAB: ADMIN PANEL ---
    if tab == "admin" and is_hr_or_admin(user):
        if user.role != "admin":
            sec = "payroll"
        if sec == "branding":
            return RedirectResponse("/?tab=admin&sec=general&gsub=branding", status_code=302)
        subnav = build_admin_subnav_html(user, db, sec)

        sec_html = ""
        if sec == 'social_login' and user.role == 'admin' and AGENCY_MODE:
            sec_html = render_social_admin(request, db)
        elif sec == 'general' and user.role == 'admin':
            from modules.sal_sso_mail import (
                list_sal_mail_accounts,
                load_backend_mail_config,
            )
            gen_tabs = [
                ("system", "⚙️ System & Zeit"),
                ("domains", "🌐 Domain-Aliase"),
                ("branding", "🎨 Branding & Changelog"),
                ("mail", "✉️ Mail-Versand (Backpanel)"),
            ]
            if not AGENCY_MODE:
                gen_tabs = [t for t in gen_tabs if t[0] != "domains"]
            valid_gsub = {k for k, _ in gen_tabs}
            active_gsub = gsub if gsub in valid_gsub else "system"
            tab_links = "".join(
                f'<a href="/?tab=admin&amp;sec=general&amp;gsub={k}" class="{"active" if k == active_gsub else ""}">{lbl}</a>'
                for k, lbl in gen_tabs
            )
            gen_nav = f'<nav class="agency-section-menu" aria-label="Allgemeine Einstellungen">{tab_links}</nav>'
            if active_gsub == "system":
                tz = db.query(Setting).filter_by(key='server_time_zone').first()
                tz_value = html.escape(tz.value if tz and tz.value else 'Europe/Berlin', quote=True)
                pane = f'''<div class="card"><h2>⚙️ System &amp; Serverzeit</h2>
                <form method="post" action="/admin/server-time">
                    <label>Zeitzone (z. B. Europe/Berlin)<input name="timezone_name" value="{tz_value}" required></label>
                    <button type="submit">Speichern</button>
                </form></div>'''
            elif active_gsub == "domains" and AGENCY_MODE:
                aliases = platform_aliases(db)
                primary = platform_primary_domains(db)
                fields = ''.join(
                    f'<label>{label} Hauptdomain<input name="{service}_primary" value="{html.escape(primary.get(service, ""), quote=True)}" placeholder="{example}"></label><label>{label} zusätzliche Aliase<textarea name="{service}" rows="3">{html.escape(chr(10).join(host for host, target in sorted(aliases.items()) if target == service and host != primary.get(service)))}</textarea></label>'
                    for service, label, example in [
                        ("social", "SAL Social", "social.beispiel.de"),
                        ("music", "SAL Music", "music.sal-sys.de"),
                        ("video", "SAL Videos", "videos.sal-sys.de"),
                    ]
                )
                pane = f'''<div class="card"><h2>🌐 Domain-Aliase</h2>
                <p>Hauptdomain und zusätzliche Aliase ohne https:// oder Pfad eintragen, ein Alias pro Zeile. Die Backend-Hauptdomain wird über SAL_PUBLIC_URL eingerichtet. Jede Domain darf nur einem Dienst zugeordnet sein.</p>
                <form method="post" action="/admin/platform-domains">{fields}<button type="submit">Domain-Aliase speichern</button></form></div>'''
            elif active_gsub == "branding":
                pane = render_admin_branding_sec(db, Setting)
            else:
                bmail = load_backend_mail_config(db, Setting)
                sal_accounts = list_sal_mail_accounts()
                acc_opts = '<option value="">– Internes SAL-Mail-Postfach wählen –</option>' + "".join(
                    f'<option value="{html.escape(a, quote=True)}" {"selected" if bmail.get("linked_mail_account") == a else ""}>{html.escape(a)}</option>'
                    for a in sal_accounts
                )
                pw_ph = "Gespeichert – leer lassen zum Beibehalten" if bmail.get("smtp_password_enc") else "Passwort des Postfachs / SMTP-Servers"
                is_sal = bmail.get("mail_mode", "sal_mail") == "sal_mail"
                pane = f'''<div class="card"><h2>✉️ Mail-Versand vom Backpanel</h2>
                <p style="color:#64748b;margin-top:0">Wähle entweder ein internes Postfach aus dem SAL Mailserver-Modul oder trage eigene SMTP-Zugangsdaten ein.</p>
                <form method="post" action="/admin/backend-mail" style="display:grid;gap:12px;max-width:680px">
                    <label><b>Versandmodus</b>
                        <select name="mail_mode" id="bm-mode" onchange="const s=this.value==='sal_mail';document.getElementById('bm-sal-box').style.display=s?'grid':'none';document.getElementById('bm-manual-box').style.display=s?'none':'grid'">
                            <option value="sal_mail" {"selected" if is_sal else ""}>Internes Konto aus dem SAL Mailserver-Modul</option>
                            <option value="manual" {"selected" if not is_sal else ""}>Eigenen SMTP-Server eintragen</option>
                        </select>
                    </label>
                    <div id="bm-sal-box" style="display:{'grid' if is_sal else 'none'};gap:10px;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px">
                        <label><b>Internes Mail-Konto (SAL Mail)</b>
                            <select name="linked_mail_account">{acc_opts}</select>
                        </label>
                        <small style="color:#64748b">{'Verfügbare Postfächer aus /mail-config geladen (' + str(len(sal_accounts)) + ').' if sal_accounts else 'Noch keine internen Postfächer im Mailserver-Modul gefunden.'}</small>
                    </div>
                    <div id="bm-manual-box" style="display:{'none' if is_sal else 'grid'};gap:10px;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px">
                        <div style="display:grid;grid-template-columns:2fr 1fr;gap:10px">
                            <label><b>SMTP-Host</b><input type="text" name="smtp_host" value="{html.escape(bmail.get('smtp_host') or '', quote=True)}" placeholder="smtp.beispiel.de"></label>
                            <label><b>Port</b><input type="number" name="smtp_port" min="1" max="65535" value="{int(bmail.get('smtp_port') or 587)}"></label>
                        </div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
                            <label><b>Verschlüsselung</b>
                                <select name="smtp_security">
                                    <option value="starttls" {"selected" if bmail.get("smtp_security") != "ssl" else ""}>STARTTLS (587)</option>
                                    <option value="ssl" {"selected" if bmail.get("smtp_security") == "ssl" else ""}>SSL/TLS (465)</option>
                                </select>
                            </label>
                            <label><b>Absender-E-Mail</b><input type="email" name="smtp_from_email" value="{html.escape(bmail.get('smtp_from_email') or '', quote=True)}" placeholder="noreply@beispiel.de"></label>
                        </div>
                        <label><b>SMTP-Benutzername</b><input type="text" name="smtp_username" value="{html.escape(bmail.get('smtp_username') or '', quote=True)}" placeholder="Benutzername"></label>
                    </div>
                    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
                        <label><b>Absendername</b><input type="text" name="smtp_from_name" value="{html.escape(bmail.get('smtp_from_name') or 'SAL Operation Suite', quote=True)}" placeholder="SAL Operation Suite"></label>
                        <label><b>Passwort (Postfach / SMTP)</b><input type="password" name="smtp_password" placeholder="{pw_ph}" autocomplete="new-password"></label>
                    </div>
                    <div><button type="submit" class="btn-success">💾 Mail-Versand speichern</button></div>
                </form>
                <hr style="margin:18px 0;border:0;border-top:1px solid #e2e8f0">
                <h3>Test-E-Mail senden</h3>
                <form method="post" action="/admin/backend-mail/test" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap;max-width:520px">
                    <label style="flex:1;min-width:220px"><b>Empfänger-E-Mail</b><input type="email" name="test_to" required value="{html.escape(user.email or '', quote=True)}" placeholder="name@beispiel.de"></label>
                    <button type="submit" class="btn-cyan">✉️ Test-E-Mail senden</button>
                </form></div>'''
            sec_html = gen_nav + pane
        elif sec == "tasks":
            sec_html = build_admin_task_board(db)
        elif sec == "leave":
            sec_html = build_admin_leave_board(db)
        elif sec == "employee_requests":
            sec_html = build_admin_employee_request_board(db)
        elif sec == "payroll":
            sec_html = build_admin_payroll_board(db)
        elif sec == "shops":
            shops = get_active_shops(db)
            support_options = "".join(
                f'<option value="{html.escape(channel, quote=True)}">{html.escape(channel)}</option>'
                for channel in SHOP_SUPPORT_CHANNELS
            )
            shop_rows = ""
            for shop in shops:
                sfid = f"shop-row-{shop.id}"
                shop_support_options = "".join(
                    f'<option value="{html.escape(channel, quote=True)}" {"selected" if shop.support_channel == channel else ""}>{html.escape(channel)}</option>'
                    for channel in SHOP_SUPPORT_CHANNELS
                )
                shop_rows += f"""
                <tr data-filter-row>
                    <td>
                        <b>{html.escape(shop.name)}</b>
                        <form id="{sfid}" method="post" action="/admin/update_shop_settings" data-admin-ajax data-success-msg="Shop gespeichert" style="display:none;">
                            <input type="hidden" name="shop_id" value="{shop.id}">
                        </form>
                    </td>
                    <td><select form="{sfid}" name="support_channel" required>{shop_support_options}</select></td>
                    <td>{html.escape(shop.company_name or 'Firmendaten noch nicht gepflegt')}</td>
                    <td style="white-space:nowrap;">
                        <button form="{sfid}" type="submit" class="btn-success" style="padding:5px 10px;font-size:12px;">💾 Speichern</button>
                        <output class="admin-status-out" data-admin-status data-admin-status-for="{sfid}"></output>
                    </td>
                </tr>
                """
            sec_html = f"""
            <div id="admin-shops-panel" data-admin-refresh>
                <div class="card">
                    <div class="admin-head-bar">
                        <div>
                            <h3 style="margin:0;">🏪 Shops verwalten ({len(shops)})</h3>
                            <div class="admin-head-sub">Support-Kanäle direkt in der Tabelle ändern oder über das Popup einen neuen Shop anlegen.</div>
                        </div>
                        <button type="button" class="btn-success" data-dialog-open="dlg-create-shop" style="padding:8px 14px;font-size:13px;">＋ Neuer Shop</button>
                    </div>
                    <div class="admin-table-wrap">
                        <table class="admin-table">
                            <thead><tr><th>Shop</th><th>Support-Kanal</th><th>Firmendaten</th><th>Aktion</th></tr></thead>
                            <tbody>{shop_rows or '<tr><td colspan="4" style="text-align:center;color:#64748b;padding:20px;">Keine Shops vorhanden.</td></tr>'}</tbody>
                        </table>
                    </div>
                </div>
                <dialog id="dlg-create-shop" class="sal-modal" aria-labelledby="dlg-create-shop-title">
                    <div class="sal-modal-head">
                        <h3 id="dlg-create-shop-title">➕ Neuen Shop anlegen</h3>
                        <button type="button" class="sal-modal-close" data-dialog-close aria-label="Schließen">×</button>
                    </div>
                    <div class="sal-modal-body">
                        <form method="post" action="/admin/add_shop" data-admin-ajax data-admin-reset data-refresh-target="admin-shops-panel" data-success-msg="Shop hinzugefügt">
                            <div class="sal-modal-grid">
                                <div class="sal-modal-field">
                                    <label>Shop-Name *</label>
                                    <input name="shop_name" maxlength="160" placeholder="z. B. Oineus" required>
                                </div>
                                <div class="sal-modal-field">
                                    <label>Support-Kanal *</label>
                                    <select name="support_channel" required>{support_options}</select>
                                </div>
                            </div>
                            <div class="sal-modal-footer">
                                <output class="admin-status-out" data-admin-status style="margin-right:auto;"></output>
                                <button type="button" class="btn-secondary" data-dialog-close>Abbrechen</button>
                                <button type="submit" class="btn-success">＋ Shop hinzufügen</button>
                            </div>
                        </form>
                    </div>
                </dialog>
            </div>
            """
        elif sec == "company_data":
            shops = get_active_shops(db)
            shop_forms = ""
            for shop in shops:
                shop_forms += f"""
                <section class="card" style="margin-bottom:12px;">
                    <h3 style="margin-top:0;">🏢 {html.escape(shop.name)}</h3>
                    <form method="post" action="/admin/update_shop_data" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;align-items:end;">
                        <input type="hidden" name="shop_id" value="{shop.id}">
                        <label>Firmenname<input name="company_name" value="{html.escape(shop.company_name or '', quote=True)}" maxlength="160"></label>
                        <label>Straße & Hausnummer<input name="street" value="{html.escape(shop.street or '', quote=True)}" maxlength="200"></label>
                        <label>Postleitzahl<input name="postal_code" value="{html.escape(shop.postal_code or '', quote=True)}" maxlength="20"></label>
                        <label>Ort<input name="city" value="{html.escape(shop.city or '', quote=True)}" maxlength="120"></label>
                        <label>Telefon<input name="phone" value="{html.escape(shop.phone or '', quote=True)}" maxlength="80"></label>
                        <label>E-Mail<input type="email" name="email" value="{html.escape(shop.email or '', quote=True)}" maxlength="320"></label>
                        <label>Website<input type="url" name="website" value="{html.escape(shop.website or '', quote=True)}" maxlength="200"></label>
                        <label>Steuernummer<input name="tax_number" value="{html.escape(shop.tax_number or '', quote=True)}" maxlength="80"></label>
                        <label>USt-IdNr.<input name="vat_id" value="{html.escape(shop.vat_id or '', quote=True)}" maxlength="80"></label>
                        <label>Bank<input name="bank_name" value="{html.escape(shop.bank_name or '', quote=True)}" maxlength="120"></label>
                        <label>IBAN<input name="iban" value="{html.escape(shop.iban or '', quote=True)}" maxlength="34"></label>
                        <label>BIC<input name="bic" value="{html.escape(shop.bic or '', quote=True)}" maxlength="20"></label>
                        <button type="submit" class="btn-success" style="width:fit-content;">Firmendaten speichern</button>
                    </form>
                </section>
                """
            sec_html = shop_forms or '<div class="card">Es sind noch keine Shops angelegt.</div>'
        elif sec == "help":
            checklist_setting = db.query(Setting).filter_by(key="help_checklist").first()
            errors_setting = db.query(Setting).filter_by(key="help_errors").first()
            sec_html = f"""
            <div class="card">
                <h3>📖 Hilfe & FAQ bearbeiten</h3>
                <p style="color:#64748b;font-size:12.5px;">Die Inhalte erscheinen auf der Hilfe-Seite. Trage Fehler, Lösungsschritte und häufige Fragen direkt ein.</p>
                <form method="post" action="/admin/save_help" style="display:flex;flex-direction:column;gap:12px;">
                    <label><b>Prüfliste / Anleitung</b><textarea name="help_checklist" rows="12">{html.escape(checklist_setting.value if checklist_setting else DEFAULT_HELP_CHECKLIST)}</textarea></label>
                    <label><b>Häufige Fehler, Lösungen & FAQ</b><textarea name="help_errors" rows="12">{html.escape(errors_setting.value if errors_setting else DEFAULT_HELP_ERRORS)}</textarea></label>
                    <button type="submit" class="btn-success" style="width:fit-content;">💾 Hilfe & FAQ speichern</button>
                </form>
            </div>
            """
        elif sec == "worktime":
            w_logs = db.query(WorkTimeLog).order_by(WorkTimeLog.start_time.desc()).limit(150).all()
            now_dt = datetime.now()
            w_rows = ""
            for w in w_logs:
                net_s, pause_s = calc_work_net_and_pause(w, now_dt)
                st_badge = '<span class="badge bg-green">🟢 Aktiv</span>' if w.status == "working" else ('<span class="badge bg-amber">In Pause</span>' if w.status == "paused" else 'Beendet')
                w_rows += f"""
                <tr>
                    <td>{w.start_time.strftime('%d.%m.%Y')}</td>
                    <td><b>{html.escape(w.username)}</b></td>
                    <td>{st_badge}</td>
                    <td>{w.start_time.strftime('%H:%M:%S')}</td>
                    <td>{w.end_time.strftime('%H:%M:%S') if w.end_time else '-'}</td>
                    <td>{format_seconds_hm(pause_s)}</td>
                    <td><b>{format_seconds_hm(net_s)}</b></td>
                </tr>
                """
            sec_html = f"""
            <div class="card">
                <h3>⏱️ Arbeitszeit-Protokoll</h3>
                <table>
                    <thead><tr><th>Datum</th><th>Mitarbeiter</th><th>Status</th><th>Start</th><th>Ende</th><th>Pause</th><th>Netto</th></tr></thead>
                    <tbody>{w_rows or '<tr><td colspan="7">Keine Zeiten erfasst.</td></tr>'}</tbody>
                </table>
            </div>
            """
        elif sec == "users":
            header_menu_tabs = (AGENCY_NAV_TABS + [
                (key, "📁 SAL Cloud" if key == "cloud" else label)
                for key, label in (list(ALL_NAV_TABS) + get_active_plugin_nav_tabs(db, Setting))
                if key not in AGENCY_DISABLED_TABS and key != "shop"
            ]) if AGENCY_MODE else (list(ALL_NAV_TABS) + get_active_plugin_nav_tabs(db, Setting))
            sec_html = render_admin_users_section(
                db,
                User,
                PermissionGroup,
                PermissionGroupMember,
                header_menu_tabs,
                CHAT_CHANNELS,
                AGENCY_MODE,
                artist_table=Base.metadata.tables.get("agency_artists"),
                artist_managers=Base.metadata.tables.get("agency_artist_managers"),
            )
        elif sec == "cameras":
            sec_html = render_admin_cameras_sec(db, Camera, Setting)
        elif sec == "plugins":
            sec_html = render_admin_plugins_sec(db, Setting)
        elif sec == "storage":
            from modules.storage_compression import render_admin_storage_section
            sec_html = render_admin_storage_section(db, AGENCY_STORAGE_ROOTS)
        elif sec == "seo":
            sec_html = AGENCY_SEO_HANDLE["render_embedded_admin"](request)
        elif sec == "branding":
            sec_html = render_admin_branding_sec(db, Setting)
        elif render_plugin_View(sec, request, user, db, Setting, is_admin=True) is not None:
            sec_html = render_plugin_View(sec, request, user, db, Setting, is_admin=True)
        else:
            nb_val = db.query(Setting).filter_by(key="netbios_name").first().value
            ip_val = db.query(Setting).filter_by(key="server_ip").first().value
            sec_html = f"""
            <div class="card">
                <h3>🌐 NetBIOS & SSL</h3>
                <form method="post" action="/admin/network" style="display:flex;gap:10px;align-items:end;">
                    <input name="netbios_name" value="{html.escape(nb_val)}" maxlength="15" pattern="[A-Za-z0-9-]{{1,15}}" title="1 bis 15 Zeichen: Buchstaben, Zahlen oder Bindestrich" required style="width:200px;">
                    <input name="server_ip" value="{html.escape(ip_val)}" required style="width:160px;">
                    <button type="submit">Aktualisieren</button>
                    <a href="/download_cert" class="btn btn-secondary">📜 Zertifikat</a>
                </form>
            </div>
            """

        content = (
            f'{ADMIN_UI_STYLE}{alert_html}'
            f'<div class="admin-workspace">{subnav}<div id="admin-section-body" data-admin-refresh>{sec_html}</div></div>'
            f'<script src="/admin/admin-ajax.js" defer></script>'
        )
        return render_layout(user, db, "admin", content)

    # --- DYNAMISCHE PLUGIN-TABS ---
    plugin_html = render_plugin_View(tab, request, user, db, Setting, is_admin=False)
    if plugin_html is not None:
        return render_layout(user, db, tab, f"{alert_html}{plugin_html}")

    return RedirectResponse("/")

# --- POST & API ROUTEN ---
def login_redirect_path(user: User, return_to: str = "") -> str:
    if AGENCY_MODE:
        if valid_sso_return_path(return_to):
            return return_to
        return "/agency"
    if user.role == "admin" and return_to == DESKTOP_ADMIN_RETURN_TO:
        return DESKTOP_ADMIN_RETURN_TO
    return "/"

@app.get("/api/desktop/session")
def desktop_session(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse(
            {"detail": "Anmeldung erforderlich."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        {
            "role": user.role,
            "username": user.username,
            "display_name": user.display_name or user.username,
            "profile_image": user.profile_image or "",
        },
        headers={"Cache-Control": "no-store"},
    )

@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), return_to: str = Form(""), db: Session = Depends(get_db)):
    user = db.query(User).filter_by(username=username.strip()).first()
    if user and verify_pw(password, user.password_hash):
        resp = RedirectResponse(login_redirect_path(user, return_to), status_code=302)
        set_session_cookie(resp, user, request)
        return resp
    return HTMLResponse("Login fehlgeschlagen. <a href='/'>Zurück</a>", status_code=401)

@app.get("/logout")
def logout(request: Request = None):
    resp = RedirectResponse("/", status_code=302)
    delete_session_cookie(resp, request)
    return resp

@app.post("/profile/settings")
def update_account_settings(
    email: str = Form(""),
    current_password: str = Form(...),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    if not verify_pw(current_password, user.password_hash):
        raise HTTPException(status_code=403, detail="Das aktuelle Passwort ist nicht korrekt.")
    normalized_email = email.strip().casefold()
    if normalized_email and (len(normalized_email) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized_email)):
        raise HTTPException(status_code=400, detail="Bitte eine gültige E-Mail-Adresse eingeben.")
    if normalized_email:
        duplicate = db.query(User).filter(
            func.lower(User.email) == normalized_email,
            User.id != user.id
        ).first()
        if duplicate:
            raise HTTPException(status_code=409, detail="Diese E-Mail-Adresse wird bereits verwendet.")
    if new_password or confirm_password:
        if new_password != confirm_password:
            raise HTTPException(status_code=400, detail="Die neuen Passwörter stimmen nicht überein.")
        if len(new_password) < 8 or len(new_password.encode("utf-8")) > 72:
            raise HTTPException(status_code=400, detail="Das neue Passwort muss 8 bis 72 UTF-8-Bytes lang sein.")
        user.password_hash = hash_pw(new_password)
    user.email = normalized_email or None
    db.commit()
    response = RedirectResponse("/?tab=settings&msg=Kontoeinstellungen+gespeichert", status_code=303)
    set_session_cookie(response, user, request)
    return response

@app.post("/profile/payroll-data")
async def submit_employee_profile_change(
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    existing = db.query(EmployeeProfileChange).filter_by(
        employee_id=user.id, status="pending"
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Es gibt bereits eine offene Profiländerung.")
    form = await request.form()
    proposed = build_profile_change_proposal(form)
    changes = {}
    for field, value in proposed.items():
        current = getattr(user, field)
        if field in PROFILE_DATE_FIELDS:
            current_value = current.isoformat() if current else None
        elif field in PROFILE_DECIMAL_FIELDS:
            scale = Decimal("0.001") if field == "tax_factor" else Decimal("0.01")
            current_value = str(Decimal(current).quantize(scale)) if current is not None else None
            value = str(Decimal(value).quantize(scale)) if value is not None else None
        elif field in PROFILE_INTEGER_FIELDS:
            current_value = int(current) if current is not None else None
        elif field in PROFILE_BOOLEAN_FIELDS:
            current_value = bool(current)
        else:
            current_value = current or ""
        if value != current_value:
            changes[field] = value
    if not changes:
        raise HTTPException(status_code=400, detail="Es wurden keine Änderungen vorgenommen.")
    db.add(EmployeeProfileChange(
        employee_id=user.id,
        username=user.username,
        changes_json=json.dumps(changes, ensure_ascii=False),
        status="pending"
    ))
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Profiländerung+zur+Genehmigung+eingereicht", status_code=303)

@app.post("/profile/display-name")
def save_display_name(display_name: str = Form("", max_length=80), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    value = " ".join(display_name.split())
    if len(value) > 80:
        raise HTTPException(status_code=422, detail="Der Anzeigename ist zu lang.")
    user.display_name = value or None
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Anzeigename+gespeichert", status_code=303)

@app.post("/profile/avatar")
async def upload_profile_image(
    profile_image: UploadFile = File(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    extension = os.path.splitext(profile_image.filename or "")[1].lower()
    signatures = {
        ".jpg": lambda data: data.startswith(b"\xff\xd8\xff"),
        ".jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
        ".png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
        ".gif": lambda data: data.startswith((b"GIF87a", b"GIF89a")),
        ".webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
    }
    if extension not in signatures:
        raise HTTPException(status_code=400, detail="Erlaubt sind JPG, PNG, GIF und WEBP.")
    image_data = await profile_image.read(MAX_PROFILE_IMAGE_BYTES + 1)
    await profile_image.close()
    if len(image_data) > MAX_PROFILE_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Das Profilbild darf höchstens 4 MB groß sein.")
    if not signatures[extension](image_data):
        raise HTTPException(status_code=400, detail="Die Datei passt nicht zum ausgewählten Bildformat.")

    filename = f"user_{user.id}_{secrets.token_hex(16)}{extension}"
    with open(os.path.join(PROFILE_IMAGES_DIR, filename), "wb") as image_file:
        image_file.write(image_data)
    previous_image = user.profile_image
    user.profile_image = filename
    db.commit()
    if previous_image:
        previous_path = os.path.join(PROFILE_IMAGES_DIR, os.path.basename(previous_image))
        if os.path.isfile(previous_path):
            os.remove(previous_path)
    return RedirectResponse("/?tab=profile&msg=Profilbild+aktualisiert", status_code=303)

def validate_absence_range(start_date: date, end_date: date):
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="Das Bis-Datum darf nicht vor dem Von-Datum liegen.")
    if (end_date - start_date).days > 365:
        raise HTTPException(status_code=400, detail="Ein Zeitraum darf höchstens 366 Kalendertage umfassen.")
    if count_workdays(start_date, end_date) == 0:
        raise HTTPException(status_code=400, detail="Der Zeitraum enthält keine Arbeitstage von Montag bis Freitag.")

@app.post("/profile/leave")
def submit_leave_request(
    start_date: date = Form(...),
    end_date: date = Form(...),
    reason: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    validate_absence_range(start_date, end_date)
    if len(reason.strip()) > 1000:
        raise HTTPException(status_code=400, detail="Der Hinweis darf höchstens 1000 Zeichen enthalten.")
    overlap = db.query(LeaveRequest).filter(
        LeaveRequest.username == user.username,
        LeaveRequest.status.in_(("pending", "approved")),
        LeaveRequest.start_date <= end_date,
        LeaveRequest.end_date >= start_date
    ).first()
    if overlap:
        raise HTTPException(status_code=409, detail="Für diesen Zeitraum liegt bereits ein offener oder genehmigter Antrag vor.")
    db.add(LeaveRequest(
        username=user.username,
        start_date=start_date,
        end_date=end_date,
        reason=reason.strip()
    ))
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Urlaubsantrag+eingereicht", status_code=303)

@app.post("/profile/leave/{leave_id}/withdraw")
def withdraw_leave_request(
    leave_id: int,
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    leave_request = db.query(LeaveRequest).filter_by(
        id=leave_id,
        username=user.username,
        status="pending"
    ).first()
    if not leave_request:
        raise HTTPException(status_code=404, detail="Nur eigene, noch offene Urlaubsanträge können zurückgezogen werden.")
    leave_request.status = "withdrawn"
    leave_request.decided_by = user.username
    leave_request.decided_at = datetime.now()
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Urlaubsantrag+zurueckgezogen", status_code=303)

@app.post("/profile/sickness")
def report_sickness(
    start_date: date = Form(...),
    end_date: date = Form(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    validate_absence_range(start_date, end_date)
    overlap = db.query(SickLeaveReport).filter(
        SickLeaveReport.username == user.username,
        SickLeaveReport.start_date <= end_date,
        SickLeaveReport.end_date >= start_date
    ).first()
    if overlap:
        raise HTTPException(status_code=409, detail="Für diesen Zeitraum besteht bereits eine Krankmeldung.")
    db.add(SickLeaveReport(username=user.username, start_date=start_date, end_date=end_date))
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Abwesenheit+gemeldet", status_code=303)

@app.post("/profile/request")
def submit_employee_request(
    request_type: str = Form(...),
    recipient_department: str = Form(""),
    message: str = Form(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    valid_types = {"company", "department", "certificate"}
    if request_type not in valid_types:
        raise HTTPException(status_code=400, detail="Ungültige Anfrageart.")
    if not message.strip() or len(message.strip()) > 3000:
        raise HTTPException(status_code=400, detail="Die Nachricht muss zwischen 1 und 3000 Zeichen lang sein.")
    target_department = ""
    if request_type == "department":
        target_department = recipient_department.strip()
        exists = db.query(User.id).filter_by(department=target_department).first()
        if not target_department or not exists:
            raise HTTPException(status_code=400, detail="Bitte eine vorhandene Abteilung auswählen.")
    elif request_type == "certificate":
        target_department = "Personalabteilung"
    db.add(EmployeeRequest(
        username=user.username,
        request_type=request_type,
        recipient_department=target_department,
        message=message.strip()
    ))
    db.commit()
    return RedirectResponse("/?tab=profile&msg=Anfrage+gesendet", status_code=303)

register_timetracking_routes(app, get_db, get_current_user, WorkTimeLog, get_active_work_session)

@app.get('/shared-chat.js')
def shared_chat_script():
    return FileResponse(os.path.join(os.path.dirname(__file__), 'modules', 'shared_chat.js'), media_type='application/javascript', headers={'Cache-Control': 'no-cache'})

@app.get('/api/shared-chat/context')
def shared_chat_context(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({'detail': 'Bitte bei der SAL Suite anmelden.'}, status_code=401)
    groups = user_chat_groups(db, user)
    users = [u.username for u in db.query(User).order_by(User.username).all() if u.id != user.id]
    return JSONResponse({'username': user.username, 'groups': groups, 'users': users}, headers={'Cache-Control': 'no-store'})

@app.get("/api/chat")
def get_chat(channel: str = None, direct_user: str = None, request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"messages": [], "channel_stats": {}})
    q = db.query(ChatMessage)
    if direct_user:
        q = q.filter(
            ((ChatMessage.sender == user.username) & (ChatMessage.recipient_user == direct_user)) |
            ((ChatMessage.sender == direct_user) & (ChatMessage.recipient_user == user.username))
        )
    else:
        groups = user_chat_groups(db, user)
        if AGENCY_MODE and not channel and not groups:
            return JSONResponse({"messages": [], "channel_stats": {}})
        ch = channel or (groups[0] if AGENCY_MODE else "Technik01")
        if AGENCY_MODE and ch not in groups:
            raise HTTPException(403, "Kein Zugriff auf diese Gruppe.")
        q = q.filter(ChatMessage.channel == ch, ChatMessage.recipient_user.is_(None))

    msgs = q.order_by(ChatMessage.created_at.desc()).limit(60).all()
    msgs.reverse()

    channel_stats = {}
    for ch in user_chat_groups(db, user):
        max_id = db.query(func.max(ChatMessage.id)).filter(ChatMessage.channel == ch, ChatMessage.recipient_user.is_(None)).scalar() or 0
        channel_stats[ch] = {"max_id": max_id}

    return JSONResponse({
        "messages": [
            {
                "id": m.id,
                "sender": html.escape(m.sender),
                "source_platform": m.source_platform or 'suite',
                "department": html.escape(m.department or ""),
                "message": html.escape(m.message),
                "is_important": bool(m.is_important),
                "media_url": m.media_url,
                "media_type": m.media_type,
                "time": m.created_at.strftime("%d.%m. %H:%M")
            } for m in msgs
        ],
        "channel_stats": channel_stats
    })

@app.post("/api/chat")
async def post_chat(
    channel: str = Form(None),
    direct_user: str = Form(None),
    source_platform: str = Form('suite'),
    message: str = Form(""),
    file: UploadFile = File(None),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if AGENCY_MODE and user and not direct_user and channel not in user_chat_groups(db, user):
        raise HTTPException(403, "Kein Zugriff auf diese Gruppe.")
    if user and (message.strip() or file):
        media_url = None
        media_type = None
        if file and file.filename:
            ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
            if ext in ALLOWED_CHAT_MEDIA:
                fname = f"chat_{int(time.time()*1000)}_{file.filename}"
                with open(os.path.join(CHAT_MEDIA_DIR, fname), "wb") as buf:
                    shutil.copyfileobj(file.file, buf)
                media_url = f"/chat_media/{urllib.parse.quote(fname)}"
                media_type = "image" if ext in ALLOWED_IMG_EXT else ("video" if ext in ("mp4", "webm") else "pdf")

        if source_platform not in {'suite', 'music', 'videos', 'social'}:
            raise HTTPException(400, 'Ungültige Plattform.')
        db.add(ChatMessage(
            channel=channel if not direct_user else None,
            recipient_user=direct_user if direct_user else None,
            sender=user.username,
            source_platform=source_platform,
            department=user.department,
            message=message.strip() or f"[{media_type.upper()}-Datei gesendet]",
            media_url=media_url,
            media_type=media_type
        ))
        db.commit()
    return JSONResponse({"ok": True})

@app.get("/chat_media/{filename}")
def get_chat_media(filename: str, request: Request, db: Session = Depends(get_db)):
    if AGENCY_MODE:
        user = get_current_user(request, db)
        media_url = f"/chat_media/{urllib.parse.quote(filename)}"
        message = db.query(ChatMessage).filter_by(media_url=media_url).first() if user else None
        if not message or not (
            (message.recipient_user and user.username in {message.sender, message.recipient_user})
            or (not message.recipient_user and message.channel in user_chat_groups(db, user))
        ):
            raise HTTPException(404)
    path = os.path.join(CHAT_MEDIA_DIR, os.path.basename(filename))
    if os.path.exists(path):
        return FileResponse(path)
    return HTMLResponse("Datei nicht gefunden", status_code=404)

@app.get("/profile-images/{filename}")
def get_profile_image(filename: str, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    auth = request.headers.get("authorization", "")
    bearer = auth[7:] if auth.startswith("Bearer ") else ""
    internal_ok = bool(bearer and any(
        k and hmac.compare_digest(bearer, k)
        for k in (SECRET_SALT, os.getenv("SAL_VIDEO_SSO_SECRET", ""), os.getenv("SAL_MUSIC_API_KEY", ""))
    ))
    safe_filename = os.path.basename(filename)
    exists = db.query(User.id).filter(
        or_(User.profile_image == safe_filename, User.cover_image == safe_filename)
    ).first()
    if (not user and not internal_ok) or not exists:
        return HTMLResponse("Profilbild nicht gefunden", status_code=404)
    path = os.path.join(PROFILE_IMAGES_DIR, safe_filename)
    if os.path.isfile(path):
        return FileResponse(path)
    return HTMLResponse("Profilbild nicht gefunden", status_code=404)

@app.get("/uploads/{filename}")
def get_uploaded_image(filename: str):
    path = os.path.join(UPLOADS_DIR, os.path.basename(filename))
    if os.path.exists(path):
        return FileResponse(path)
    return HTMLResponse("Bild nicht gefunden", status_code=404)

def is_ajax_request(request: Request) -> bool:
    if request is None:
        return False
    return (
        request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"
        or "application/json" in (request.headers.get("accept") or "").lower()
    )


@app.post("/admin/backend-mail")
def admin_save_backend_mail(
    request: Request,
    mail_mode: str = Form("sal_mail"),
    linked_mail_account: str = Form(""),
    smtp_host: str = Form(""),
    smtp_port: int = Form(587),
    smtp_security: str = Form("starttls"),
    smtp_username: str = Form(""),
    smtp_from_name: str = Form("SAL Operation Suite"),
    smtp_from_email: str = Form(""),
    smtp_password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(403)
    from modules.sal_sso_mail import encrypt_secret, load_backend_mail_config, save_backend_mail_config
    cfg = load_backend_mail_config(db, Setting)
    cfg["mail_mode"] = "sal_mail" if mail_mode == "sal_mail" else "manual"
    cfg["linked_mail_account"] = linked_mail_account.strip().lower()
    cfg["smtp_host"] = smtp_host.strip()
    cfg["smtp_port"] = max(1, min(65535, int(smtp_port or 587)))
    cfg["smtp_security"] = "ssl" if smtp_security == "ssl" else "starttls"
    cfg["smtp_username"] = smtp_username.strip()
    cfg["smtp_from_name"] = smtp_from_name.strip()[:120] or "SAL Operation Suite"
    cfg["smtp_from_email"] = smtp_from_email.strip()
    if smtp_password:
        cfg["smtp_password_enc"] = encrypt_secret(SECRET_SALT, smtp_password)
    save_backend_mail_config(db, Setting, cfg)
    return RedirectResponse("/?tab=admin&sec=general&gsub=mail&msg=" + urllib.parse.quote("Backpanel Mail-Versand gespeichert."), status_code=303)


@app.post("/admin/backend-mail/test")
def admin_test_backend_mail(
    request: Request,
    test_to: str = Form(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(403)
    target = test_to.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", target):
        return RedirectResponse("/?tab=admin&sec=general&gsub=mail&err=" + urllib.parse.quote("Bitte eine gültige Empfänger-E-Mail eingeben."), status_code=303)
    from modules.sal_sso_mail import load_backend_mail_config, render_branded_email, send_sso_email
    cfg = load_backend_mail_config(db, Setting)
    b_info = get_branding_info(db, Setting)
    plain, html_mail = render_branded_email(
        site_title=b_info["title"],
        headline="Backpanel Test-E-Mail erfolgreich zugestellt",
        intro=f"Hallo {user.display_name or user.username},",
        body_lines=[
            f"der E-Mail-Versand aus dem {b_info['title']} Backpanel funktioniert einwandfrei.",
            f"Gewählter Modus: {'Internes SAL-Mail-Postfach' if cfg.get('mail_mode') == 'sal_mail' else 'Eigener SMTP-Server'}.",
        ],
        footer_note=b_info["title"],
    )
    try:
        send_sso_email(cfg, SECRET_SALT, target, f"{b_info['title']} – Test-E-Mail", plain, html_mail)
    except Exception as exc:
        return RedirectResponse("/?tab=admin&sec=general&gsub=mail&err=" + urllib.parse.quote(f"Test-E-Mail fehlgeschlagen: {exc}"), status_code=303)
    return RedirectResponse("/?tab=admin&sec=general&gsub=mail&msg=" + urllib.parse.quote(f"Test-E-Mail an {target} gesendet."), status_code=303)


@app.get("/suite-spa.js")
def suite_spa_script():
    return FileResponse(
        os.path.join(os.path.dirname(__file__), "modules", "suite_spa.js"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/admin/admin-ajax.js")
def admin_ajax_script():
    return FileResponse(
        os.path.join(os.path.dirname(__file__), "modules", "suite_admin_ajax.js"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


def build_admin_subnav_html(user: User, db: Session, active_sec: str = "users") -> str:
    dyn_links = "".join([
        f'<a href="/?tab=admin&sec={html.escape(s_id)}" class="{"active" if active_sec==s_id else ""}">{html.escape(s_lbl)}</a>'
        for s_id, s_lbl in get_active_plugin_admin_secs(db, Setting)
        if s_id != "sal_mail_setup"
    ]) if user.role == "admin" else ""
    if user.role == "admin":
        disabled_secs = get_disabled_admin_secs(db, Setting)
        def _alink(section, label):
            if section in disabled_secs:
                return ""
            return f'<a href="/?tab=admin&sec={section}" class="{"active" if active_sec == section else ""}">{label}</a>'
        agency_content_links = ""
        if AGENCY_MODE:
            if is_module_enabled(db, Setting, "agency_artists"):
                agency_content_links += '<a href="/agency/artists">🎤 Künstler verwalten</a>'
            if is_module_enabled(db, Setting, "agency_posts"):
                agency_content_links += '<a href="/agency/news">📰 Beiträge & News</a>'
            if is_module_enabled(db, Setting, "agency_front_pages"):
                agency_content_links += '<a href="/agency/front-pages">🖥️ Front Page Verwaltung</a>'
            if is_module_enabled(db, Setting, "agency_posts"):
                agency_content_links += '<a href="/agency/admin">📡 Social Media &amp; Streaming</a><a href="/agency/admin/website">🌐 Website verwalten</a>'
            if is_module_enabled(db, Setting, "agency_shirtee"):
                agency_content_links += '<a href="/agency/admin/shirtee">👕 Shirtee-Anbindung</a>'
            agency_content_links += '<a href="/agency/admin/sal-ai">🤖 SAL AI Studio (SSO &amp; API)</a>'
        agency_sys_links = ""
        if AGENCY_MODE and is_module_enabled(db, Setting, "portal_mail"):
            agency_sys_links += '<a href="/agency/sal-mail">✉️ Mailserver</a>'
        nav_inner = (
            '<div class="admin-menu-group"><span>MITARBEITER &amp; AUFGABEN</span>'
            + _alink('tasks', '📋 Aufgaben') + _alink('leave', '🏖️ Urlaubsanträge')
            + _alink('employee_requests', '✉️ Mitarbeiteranfragen') + _alink('worktime', '⏱️ Arbeitszeiten')
            + _alink('payroll', '💶 Personal & Abrechnung') + _alink('users', '👥 Benutzer & Rechte')
            + (
                f'<a href="/admin/rights/user" class="{"active" if active_sec == "rights_user" else ""}">🔐 Benutzerrechte</a>'
                f'<a href="/admin/rights/group" class="{"active" if active_sec == "rights_group" else ""}">🛡️ Gruppenrechte</a>'
                if AGENCY_MODE else ''
            )
            + '</div>'
            + ('<div class="admin-menu-group"><span>KÜNSTLER &amp; INHALTE</span>' + agency_content_links + '</div>' if AGENCY_MODE else '')
            + '<div class="admin-menu-group"><span>SYSTEM &amp; DIENSTE</span>'
            + _alink('general', '⚙️ Allgemeine Einstellungen') + _alink('system', '🌐 NetBIOS & SSL')
            + _alink('storage', '💾 Speicher &amp; Bereinigung')
            + _alink('seo', '🔍 SEO &amp; Wachstum')
            + _alink('plugins', '🔌 Modul- &amp; Plugin-Verwaltung')
            + ('' if AGENCY_MODE else _alink('cameras', '📹 Camera System'))
            + agency_sys_links
            + dyn_links + '</div>'
        )
    else:
        nav_inner = '<a href="/?tab=admin&sec=payroll" class="active">💶 Personal & Abrechnung</a>'
    if AGENCY_MODE:
        from modules.agency_demo import is_primary_admin as _is_primary_admin
        if _is_primary_admin(db, Setting, user):
            srv_link = '<a href="/agency/license-server">🛰️ Lizenz-Server</a>' if os.getenv("SAL_LICENSE_SERVER_ENABLED", "").strip().lower() == "true" else ''
            nav_inner += f'<div class="admin-menu-group"><span>LIVE-DEMO &amp; LIZENZ</span><a href="/agency/demo">🎭 Demo-Modus &amp; Reset</a><a href="/agency/license">🔑 Lizenz &amp; Footer</a>{srv_link}</div>'
    return f"""
    <style>.admin-subnav .admin-menu-group+ .admin-menu-group{{border-top:1px solid #46556d;margin-top:9px;padding-top:9px}}.admin-subnav .admin-menu-group>span{{display:block;color:#a9bbd4;font-size:10px;font-weight:800;letter-spacing:.06em;padding:3px 10px 6px}}</style>
    <div class="admin-subnav">
        <div class="admin-menu-title">⚙️ Bearbeitungs-Menü</div>
        {nav_inner}
    </div>
    """


@app.get("/admin/groups")
def admin_groups(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not AGENCY_MODE or not user or user.role != "admin":
        raise HTTPException(403)
    inner = render_admin_groups_page(db, User, PermissionGroup, PermissionGroupMember)
    subnav = build_admin_subnav_html(user, db, "users")
    content = f'<div class="admin-workspace">{subnav}<div class="admin-content">{inner}</div></div>'
    return HTMLResponse(render_layout(user, db, "admin", content), headers={"Cache-Control": "no-store"})


@app.get("/admin/rights/{kind}")
def admin_rights_page(kind: str, request: Request, subject_id: int = 0, notice: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not AGENCY_MODE or not user or user.role != "admin":
        raise HTTPException(403)
    if kind not in {"user", "group"}:
        raise HTTPException(404)
    groups = db.query(PermissionGroup).order_by(PermissionGroup.name).all()
    subjects = db.query(User).filter(User.role != "admin").order_by(User.username).all() if kind == "user" else groups
    if not subject_id and subjects:
        subject_id = subjects[0].id
    if subject_id and not any(subject.id == subject_id for subject in subjects):
        raise HTTPException(404)
    profile = agency_rights.read_profile(db, Setting, kind, subject_id) if subject_id else None
    inherited_profile = None
    inherited_group_names = []
    if kind == "user" and subject_id:
        mem_rows = (
            db.query(PermissionGroup.id, PermissionGroup.name)
            .join(PermissionGroupMember, PermissionGroupMember.group_id == PermissionGroup.id)
            .filter(PermissionGroupMember.user_id == subject_id)
            .order_by(PermissionGroup.name)
            .all()
        )
        inherited_group_names = [r.name for r in mem_rows]
        inherited_profile = agency_rights.resolve_group_rights(db, Setting, [r.id for r in mem_rows])
    inner = ADMIN_UI_STYLE + agency_rights.render_rights_editor(
        kind, subjects, subject_id, profile, agency_applications(db), groups, notice,
        inherited_profile=inherited_profile, inherited_group_names=inherited_group_names,
    )
    subnav = build_admin_subnav_html(user, db, f"rights_{kind}")
    content = f'<div class="admin-workspace">{subnav}<div class="admin-content">{inner}</div></div>'
    return HTMLResponse(render_layout(user, db, "admin", content), headers={"Cache-Control": "no-store"})


@app.post("/admin/rights/{kind}")
def admin_save_rights(kind: str, request: Request, subject_id: int = Form(...),
                      apps: List[str] = Form(default=[]), services: List[str] = Form(default=[]),
                      chats: List[int] = Form(default=[]), reset: bool = Form(False), db: Session = Depends(get_db)):
    require_group_admin(request, db)
    if kind not in {"user", "group"}:
        raise HTTPException(404)
    subject = db.get(User if kind == "user" else PermissionGroup, subject_id)
    if not subject or (kind == "user" and subject.role == "admin"):
        raise HTTPException(404)
    key = agency_rights.profile_key(kind, subject_id)
    if reset:
        db.query(Setting).filter_by(key=key).delete()
    else:
        if (set(apps) - {key for key, _ in agency_applications(db)}
                or set(services) - {key for key, _, _ in agency_rights.SERVICES}
                or set(chats) - {row.id for row in db.query(PermissionGroup.id)}):
            raise HTTPException(422, "Unbekannte Berechtigung.")
        db.merge(Setting(key=key, value=json.dumps({
            "apps": sorted(set(apps)), "services": sorted(set(services)), "chats": sorted(set(chats)),
        })))
    db.commit()
    notice = "Rechteprofil entfernt." if reset else "Rechte gespeichert."
    return RedirectResponse(f"/admin/rights/{kind}?" + urllib.parse.urlencode({"subject_id": subject_id, "notice": notice}), status_code=303)


def require_group_admin(request, db):
    user = get_current_user(request, db)
    if not AGENCY_MODE or not user or user.role != "admin":
        raise HTTPException(403)
    if not cloud_same_origin(request):
        raise HTTPException(403)


@app.post("/admin/groups/save")
def admin_save_group(request: Request, name: str = Form(..., max_length=100), group_id: int = Form(0),
                     members: List[int] = Form(default=[]), db: Session = Depends(get_db)):
    require_group_admin(request, db)
    name = name.strip()
    if not name or "," in name:
        raise HTTPException(422, "Bitte einen Gruppennamen ohne Komma eingeben.")
    group = db.get(PermissionGroup, group_id) if group_id else PermissionGroup(name=name)
    if group is None:
        raise HTTPException(404)
    existing = db.query(PermissionGroup).filter(PermissionGroup.name == name).first()
    if existing and existing.id != group_id:
        raise HTTPException(409, "Gruppenname bereits vergeben.")
    if group_id and group.name != name:
        db.query(CloudItem).filter_by(perm_type="group", allowed_group=group.name).update({CloudItem.allowed_group: name})
    group.name = name
    db.add(group)
    db.flush()
    member_ids = set(members)
    if member_ids and db.query(User).filter(User.id.in_(member_ids)).count() != len(member_ids):
        raise HTTPException(422, "Benutzer nicht gefunden.")
    db.query(PermissionGroupMember).filter_by(group_id=group.id).delete(synchronize_session=False)
    db.add_all(PermissionGroupMember(group_id=group.id, user_id=uid) for uid in member_ids)
    db.commit()
    if is_ajax_request(request):
        return JSONResponse({"ok": True, "message": "Gruppe gespeichert", "group_id": group.id})
    return RedirectResponse("/admin/groups", status_code=303)


@app.post("/admin/groups/delete")
def admin_delete_group(request: Request, group_id: int = Form(...), db: Session = Depends(get_db)):
    require_group_admin(request, db)
    group = db.get(PermissionGroup, group_id)
    if not group:
        raise HTTPException(404)
    if db.query(CloudItem).filter_by(perm_type="group", allowed_group=group.name).first():
        raise HTTPException(409, "Diese Gruppe wird noch für Cloud-Freigaben verwendet. Bitte zuerst die Freigaben ändern.")
    db.query(PermissionGroupMember).filter_by(group_id=group.id).delete(synchronize_session=False)
    agency_rights.remove_group(db, Setting, group.id)
    db.delete(group)
    db.commit()
    if is_ajax_request(request):
        return JSONResponse({"ok": True, "message": "Gruppe gelöscht"})
    return RedirectResponse("/admin/groups", status_code=303)


def update_user_artist_assignments(db, user_id, submitted_ids):
    artists = Base.metadata.tables["agency_artists"]
    managers = Base.metadata.tables["agency_artist_managers"]
    selected = set(submitted_ids) - {0}
    if selected and set(db.execute(artists.select().with_only_columns(artists.c.id)
                                  .where(artists.c.id.in_(selected))).scalars()) != selected:
        raise HTTPException(422, "Ungültiges Künstlerprofil.")
    current = set(db.execute(managers.select().with_only_columns(managers.c.artist_id)
                             .where(managers.c.user_id == user_id)).scalars())
    removed = current - selected
    added = selected - current
    if removed:
        db.execute(managers.delete().where(managers.c.user_id == user_id, managers.c.artist_id.in_(removed)))
    if added:
        db.execute(managers.insert(), [{"user_id": user_id, "artist_id": artist_id} for artist_id in added])


@app.post("/admin/add_user")
def admin_add_user(
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("edit"),
    department: str = Form("Technik01"),
    views_list: List[str] = Form(default=[]),
    groups_list: List[str] = Form(default=[]),
    permission_groups: List[int] = Form(default=[]),
    artist_ids: List[int] = Form(default=[]),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        if is_ajax_request(request):
            raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Benutzer anlegen.")
        return RedirectResponse("/", status_code=302)
    u_clean = username.strip()
    if not u_clean or db.query(User).filter_by(username=u_clean).first():
        if is_ajax_request(request):
            raise HTTPException(status_code=409, detail="Benutzername ist leer oder existiert bereits.")
        return RedirectResponse("/?tab=admin&sec=users&msg=Benutzername+existiert+bereits", status_code=302)
    if not password.strip():
        if is_ajax_request(request):
            raise HTTPException(status_code=422, detail="Bitte ein Passwort angeben.")
        return RedirectResponse("/?tab=admin&sec=users&msg=Passwort+erforderlich", status_code=302)
    default_views = "home,news,artists,cloud" if AGENCY_MODE else "cloud,help"
    views_str = ",".join(views_list) if views_list else default_views
    groups_str = ",".join(groups_list) if groups_list else department.strip()
    if AGENCY_MODE and permission_groups and db.query(PermissionGroup).filter(PermissionGroup.id.in_(set(permission_groups))).count() != len(set(permission_groups)):
        raise HTTPException(422, "Ungültige Gruppe.")
    new_user = User(
        username=u_clean,
        password_hash=hash_pw(password.strip()),
        role=role.strip(),
        department="" if AGENCY_MODE else department.strip(),
        allowed_views=views_str,
        allowed_groups=groups_str
    )
    db.add(new_user)
    db.flush()
    if AGENCY_MODE:
        db.add_all(PermissionGroupMember(group_id=gid, user_id=new_user.id) for gid in set(permission_groups))
        if artist_ids:
            update_user_artist_assignments(db, new_user.id, artist_ids)
    db.commit()
    if is_ajax_request(request):
        return JSONResponse({"ok": True, "message": f"Benutzer {u_clean} angelegt", "user_id": new_user.id})
    return RedirectResponse("/?tab=admin&sec=users&msg=Neuer+Benutzer+erfolgreich+angelegt", status_code=302)

@app.post("/admin/update_user")
def admin_update_user(
    user_id: int = Form(...),
    username: str = Form(...),
    role: str = Form("edit"),
    department: str = Form("Technik01"),
    views_list: List[str] = Form(default=[]),
    groups_list: List[str] = Form(default=[]),
    permission_groups: List[int] = Form(default=[]),
    artist_ids: List[int] = Form(default=[]),
    allowed_groups: str = Form(""),
    allowed_views: str = Form(""),
    new_password: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        if is_ajax_request(request):
            raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Benutzer bearbeiten.")
        return RedirectResponse("/", status_code=302)
    t = db.query(User).filter_by(id=user_id).first()
    if not t:
        if is_ajax_request(request):
            raise HTTPException(status_code=404, detail="Benutzer nicht gefunden.")
        return RedirectResponse("/?tab=admin&sec=users&msg=Benutzer+nicht+gefunden", status_code=302)
    if AGENCY_MODE and permission_groups and db.query(PermissionGroup).filter(PermissionGroup.id.in_(set(permission_groups))).count() != len(set(permission_groups)):
        raise HTTPException(422, "Ungültige Gruppe.")
    updated_username = username.strip()
    if not updated_username:
        raise HTTPException(422, "Benutzername darf nicht leer sein.")
    if updated_username != t.username:
        existing_u = db.query(User).filter(User.username == updated_username, User.id != t.id).first()
        if existing_u:
            raise HTTPException(409, "Benutzername ist bereits vergeben.")
        db.query(WorkTimeLog).filter_by(username=t.username).update(
            {WorkTimeLog.username: updated_username},
            synchronize_session=False
        )
        db.query(EmployeeProfileChange).filter_by(
            employee_id=t.id, status="pending"
        ).update(
            {EmployeeProfileChange.username: updated_username},
            synchronize_session=False
        )
    t.username = updated_username
    t.role = role.strip()
    if not AGENCY_MODE:
        t.department = department.strip()
    else:
        db.query(PermissionGroupMember).filter_by(user_id=t.id).delete(synchronize_session=False)
        db.add_all(PermissionGroupMember(group_id=gid, user_id=t.id) for gid in set(permission_groups))
        if artist_ids:
            update_user_artist_assignments(db, t.id, artist_ids)
    t.allowed_views = ",".join(views_list) if views_list else allowed_views.strip()
    t.allowed_groups = ",".join(groups_list) if groups_list else allowed_groups.strip()
    if new_password.strip():
        t.password_hash = hash_pw(new_password.strip())
    db.commit()
    if is_ajax_request(request):
        return JSONResponse({"ok": True, "message": f"Benutzer {t.username} gespeichert", "user_id": t.id})
    return RedirectResponse("/?tab=admin&sec=users&msg=Benutzer+aktualisiert", status_code=302)

@app.post("/admin/delete_user")
def admin_delete_user(user_id: int = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Benutzer löschen.")
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden.")
    if target.role == "admin":
        raise HTTPException(status_code=409, detail="Administratorkonten können nicht gelöscht werden.")
    uname = target.username
    db.query(PermissionGroupMember).filter_by(user_id=target.id).delete(synchronize_session=False)
    if AGENCY_MODE:
        delete_social_identities(db, target.id)
        update_user_artist_assignments(db, target.id, [])
        db.query(Setting).filter_by(key=agency_rights.profile_key("user", target.id)).delete()
    db.delete(target)
    db.commit()
    if is_ajax_request(request):
        return JSONResponse({"ok": True, "message": f"Benutzer {uname} gelöscht"})
    return RedirectResponse("/?tab=admin&sec=users&msg=Benutzer+geloescht", status_code=302)

@app.post("/admin/network")
def admin_network(netbios_name: str = Form(...), server_ip: str = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin":
        try:
            nb_clean = normalize_netbios_name(netbios_name)
            ip_clean = str(ipaddress.IPv4Address(server_ip.strip()))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        netbios_setting = db.query(Setting).filter_by(key="netbios_name").first()
        server_ip_setting = db.query(Setting).filter_by(key="server_ip").first()
        if not netbios_setting:
            netbios_setting = Setting(key="netbios_name", value=nb_clean)
            db.add(netbios_setting)
        else:
            netbios_setting.value = nb_clean
        if not server_ip_setting:
            server_ip_setting = Setting(key="server_ip", value=ip_clean)
            db.add(server_ip_setting)
        else:
            server_ip_setting.value = ip_clean
        db.commit()
        generate_cert_and_reload(nb_clean, ip_clean)
    return RedirectResponse("/?tab=admin&sec=system&msg=NetBIOS+aktualisiert", status_code=302)

@app.post("/admin/save_help")
def admin_save_help(
    help_checklist: str = Form(""),
    help_errors: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Hilfe & FAQ bearbeiten.")
    settings = {
        "help_checklist": help_checklist,
        "help_errors": help_errors
    }
    for key, value in settings.items():
        setting = db.query(Setting).filter_by(key=key).first()
        if not setting:
            setting = Setting(key=key, value=value)
            db.add(setting)
        else:
            setting.value = value
    db.commit()
    return RedirectResponse("/?tab=admin&sec=help&msg=Hilfe+und+FAQ+gespeichert", status_code=303)

@app.post("/admin/leave/entitlement")
def admin_update_leave_entitlement(
    user_id: int = Form(...),
    annual_leave_days: int = Form(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Urlaubsansprüche ändern.")
    if not 0 <= annual_leave_days <= 60:
        raise HTTPException(status_code=400, detail="Der Jahresanspruch muss zwischen 0 und 60 Tagen liegen.")
    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Mitarbeiter nicht gefunden.")
    target.annual_leave_days = annual_leave_days
    db.commit()
    return RedirectResponse("/?tab=admin&sec=leave&msg=Urlaubsanspruch+gespeichert", status_code=303)

@app.post("/admin/leave/{leave_id}/decision")
def admin_decide_leave(
    leave_id: int,
    decision: str = Form(...),
    admin_note: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Urlaubsanträge entscheiden.")
    if decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Ungültige Entscheidung.")
    if len(admin_note.strip()) > 1000:
        raise HTTPException(status_code=400, detail="Der Hinweis darf höchstens 1000 Zeichen enthalten.")
    item = db.query(LeaveRequest).filter_by(id=leave_id, status="pending").first()
    if not item:
        raise HTTPException(status_code=404, detail="Offener Urlaubsantrag nicht gefunden.")
    if decision == "approved":
        overlap = db.query(LeaveRequest).filter(
            LeaveRequest.username == item.username,
            LeaveRequest.id != item.id,
            LeaveRequest.status == "approved",
            LeaveRequest.start_date <= item.end_date,
            LeaveRequest.end_date >= item.start_date
        ).first()
        if overlap:
            raise HTTPException(status_code=409, detail="Der Zeitraum überschneidet sich mit bereits genehmigtem Urlaub.")
        employee = db.query(User).filter_by(username=item.username).first()
        entitlement = int(employee.annual_leave_days if employee and employee.annual_leave_days is not None else 25)
        approved_requests = db.query(LeaveRequest).filter(
            LeaveRequest.username == item.username,
            LeaveRequest.status == "approved"
        ).all()
        for year in range(item.start_date.year, item.end_date.year + 1):
            used_days = sum(
                workdays_in_year(existing.start_date, existing.end_date, year)
                for existing in approved_requests
            )
            requested_days = workdays_in_year(item.start_date, item.end_date, year)
            if used_days + requested_days > entitlement:
                raise HTTPException(
                    status_code=409,
                    detail=f"Der Antrag überschreitet den Urlaubsanspruch von {entitlement} Arbeitstagen im Jahr {year}."
                )
    item.status = decision
    item.admin_note = admin_note.strip()
    item.decided_by = user.username
    item.decided_at = datetime.now()
    db.commit()
    return RedirectResponse("/?tab=admin&sec=leave&msg=Urlaubsantrag+aktualisiert", status_code=303)

@app.post("/admin/employee-request/{request_id}")
def admin_update_employee_request(
    request_id: int,
    status: str = Form(...),
    admin_response: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Nur Administratoren dürfen Mitarbeiteranfragen bearbeiten.")
    if status not in ("open", "in_progress", "answered"):
        raise HTTPException(status_code=400, detail="Ungültiger Anfrage-Status.")
    if len(admin_response.strip()) > 3000:
        raise HTTPException(status_code=400, detail="Die Antwort darf höchstens 3000 Zeichen enthalten.")
    item = db.query(EmployeeRequest).filter_by(id=request_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Mitarbeiteranfrage nicht gefunden.")
    item.status = status
    item.admin_response = admin_response.strip()
    item.updated_at = datetime.now()
    db.commit()
    return RedirectResponse("/?tab=admin&sec=employee_requests&msg=Anfrage+aktualisiert", status_code=303)

@app.post("/admin/profile-change/{change_id}")
def decide_employee_profile_change(
    change_id: int,
    decision: str = Form(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Nur Personalabteilung oder Admin dürfen Profiländerungen freigeben.")
    if decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Ungültige Entscheidung.")
    item = db.query(EmployeeProfileChange).filter_by(id=change_id, status="pending").first()
    if not item:
        raise HTTPException(status_code=404, detail="Offene Profiländerung nicht gefunden.")
    employee = db.query(User).filter_by(id=item.employee_id).first()
    if not employee:
        raise HTTPException(status_code=404, detail="Mitarbeiter nicht gefunden.")
    if decision == "approved":
        changes = json.loads(item.changes_json or "{}")
        for field, value in changes.items():
            if field not in PROFILE_CHANGE_FIELDS:
                raise HTTPException(status_code=400, detail="Die Profiländerung enthält ein ungültiges Feld.")
            if field in PROFILE_DATE_FIELDS:
                setattr(employee, field, date.fromisoformat(value) if value else None)
            elif field in ("hourly_rate", "monthly_salary"):
                if value is None:
                    setattr(employee, field, None)
                else:
                    amount = Decimal(value).quantize(Decimal("0.01"))
                    if not amount.is_finite() or amount < 0 or amount > Decimal("999999.99"):
                        raise HTTPException(status_code=400, detail="Ungültiger Vergütungsbetrag in der Profiländerung.")
                    setattr(employee, field, amount)
            elif field in PROFILE_DECIMAL_FIELDS:
                if value is None:
                    setattr(employee, field, None)
                else:
                    setattr(employee, field, Decimal(value))
            elif field in PROFILE_INTEGER_FIELDS:
                setattr(employee, field, int(value) if value is not None else None)
            elif field == "compensation_type":
                if value not in ("hourly", "monthly"):
                    raise HTTPException(status_code=400, detail="Ungültige Vergütungsart in der Profiländerung.")
                setattr(employee, field, value)
            elif field in PROFILE_BOOLEAN_FIELDS:
                if not isinstance(value, bool):
                    raise HTTPException(status_code=400, detail="Ungültiger Ja/Nein-Wert in der Profiländerung.")
                setattr(employee, field, value)
            else:
                setattr(employee, field, value or None)
    item.status = decision
    item.decided_by = user.username
    item.decided_at = datetime.now()
    db.commit()
    return RedirectResponse("/?tab=admin&sec=payroll&msg=Profiländerung+bearbeitet", status_code=303)

@app.post("/admin/contracts/upload")
async def upload_employee_contract(
    user_id: int = Form(...),
    contract_pdf: UploadFile = File(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Nur Personalabteilung oder Admin dürfen Verträge hinterlegen.")
    employee = db.query(User).filter_by(id=user_id).first()
    if not employee:
        raise HTTPException(status_code=404, detail="Mitarbeiter nicht gefunden.")
    original_filename = (contract_pdf.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    original_filename = "".join(character for character in original_filename if character.isprintable())
    if not original_filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Arbeitsverträge müssen als PDF hochgeladen werden.")
    contents = await contract_pdf.read(MAX_CONTRACT_PDF_BYTES + 1)
    await contract_pdf.close()
    if len(contents) > MAX_CONTRACT_PDF_BYTES:
        raise HTTPException(status_code=413, detail="Der Vertrag darf höchstens 10 MB groß sein.")
    if b"%PDF-" not in contents[:1024]:
        raise HTTPException(status_code=400, detail="Die hochgeladene Datei ist kein gültiges PDF.")
    filename = f"contract_{employee.id}_{secrets.token_hex(16)}.pdf"
    file_path = os.path.join(CONTRACTS_DIR, filename)
    with open(file_path, "wb") as contract_file:
        contract_file.write(contents)
    db.add(EmployeeContract(
        employee_id=employee.id,
        username=employee.username,
        original_filename=original_filename[:255],
        filename=filename,
        uploaded_by=user.username
    ))
    try:
        db.commit()
    except Exception:
        db.rollback()
        if os.path.isfile(file_path):
            os.remove(file_path)
        raise
    return RedirectResponse("/?tab=admin&sec=payroll&msg=Arbeitsvertrag+hochgeladen", status_code=303)

@app.get("/profile/contract/{contract_id}")
def download_employee_contract(
    contract_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    contract = db.query(EmployeeContract).filter_by(id=contract_id).first()
    if not contract:
        raise HTTPException(status_code=404, detail="Vertrag nicht gefunden.")
    if contract.employee_id != user.id and not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Vertrag.")
    filename = os.path.basename(contract.filename or "")
    if not filename or filename != contract.filename:
        raise HTTPException(status_code=404, detail="Vertragsdatei nicht gefunden.")
    file_path = os.path.join(CONTRACTS_DIR, filename)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Vertragsdatei nicht gefunden.")
    return FileResponse(file_path, media_type="application/pdf", filename=contract.original_filename)

@app.get("/admin/payroll/preview")
def preview_demo_payroll(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Nur Personalabteilung oder Admin dürfen die Abrechnungsvorschau öffnen.")
    pdf_data = create_demo_earnings_pdf()
    return StreamingResponse(
        io.BytesIO(pdf_data),
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="Verdienstbescheinigung_DEMO.pdf"'}
    )

@app.post("/admin/payroll/generate")
def generate_payroll_statement(
    user_id: int = Form(...),
    period: str = Form(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user or not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Nur Personalabteilung oder Admin dürfen Verdienstbescheinigungen erstellen.")
    try:
        period_start = datetime.strptime(period, "%Y-%m").date().replace(day=1)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Bitte einen gültigen Abrechnungsmonat angeben.") from exc
    if period_start.strftime("%Y-%m") != period:
        raise HTTPException(status_code=400, detail="Bitte einen gültigen Abrechnungsmonat angeben.")
    if period_start.month == 12:
        period_end = date(period_start.year + 1, 1, 1)
    else:
        period_end = date(period_start.year, period_start.month + 1, 1)
    employee = db.query(User).filter_by(id=user_id).first()
    if not employee:
        raise HTTPException(status_code=404, detail="Mitarbeiter nicht gefunden.")
    if db.query(PayrollStatement).filter_by(employee_id=employee.id, period=period).first():
        raise HTTPException(status_code=409, detail="Für diesen Mitarbeiter und Monat existiert bereits eine Bescheinigung.")
    logs = db.query(WorkTimeLog).filter(
        WorkTimeLog.username == employee.username,
        WorkTimeLog.work_date >= period_start.isoformat(),
        WorkTimeLog.work_date < period_end.isoformat(),
        WorkTimeLog.status == "finished",
        WorkTimeLog.end_time.isnot(None)
    ).all()
    total_seconds = sum(calc_work_net_and_pause(log)[0] for log in logs)
    hours_exact = Decimal(total_seconds) / Decimal(3600)
    hours = hours_exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    compensation_type = employee.compensation_type or "hourly"
    if compensation_type == "monthly":
        amount = Decimal(employee.monthly_salary or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        compensation_type = "hourly"
        hourly_rate = Decimal(employee.hourly_rate or 0)
        amount = (hours_exact * hourly_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount <= 0:
        raise HTTPException(status_code=409, detail="Für diesen Mitarbeiter ist kein positiver Brutto-Stundenlohn bzw. kein positives Monatsfestgehalt hinterlegt.")
    filename = f"statement_{employee.id}_{period}_{secrets.token_hex(12)}.pdf"
    file_path = os.path.join(PAYROLL_DIR, filename)
    previous_statements = db.query(PayrollStatement).filter(
        PayrollStatement.employee_id == employee.id,
        PayrollStatement.period >= f"{period_start.year}-01",
        PayrollStatement.period < period
    ).all()
    ytd_gross = sum((Decimal(item.amount or 0) for item in previous_statements), Decimal("0")) + amount
    ytd_hours = sum((Decimal(item.hours or 0) for item in previous_statements), Decimal("0")) + hours
    year_start = date(period_start.year, 1, 1)
    year_to_period_end = period_end - timedelta(days=1)
    approved_leave = db.query(LeaveRequest).filter(
        LeaveRequest.username == employee.username,
        LeaveRequest.status == "approved",
        LeaveRequest.start_date <= year_to_period_end,
        LeaveRequest.end_date >= year_start
    ).all()
    leave_used_days = sum(
        count_workdays(max(item.start_date, year_start), min(item.end_date, year_to_period_end))
        for item in approved_leave
    )
    leave_remaining_days = max(
        0,
        Decimal(employee.annual_leave_days or 0)
        + Decimal(employee.leave_carryover_days or 0)
        - Decimal(leave_used_days)
    )
    build_earnings_pdf(
        file_path, employee, period, hours, amount, user.username,
        year_to_date={
            "gross": ytd_gross,
            "hours": ytd_hours,
            "leave_used_days": leave_used_days,
            "leave_remaining_days": leave_remaining_days,
        }
    )
    statement = PayrollStatement(
        employee_id=employee.id,
        username=employee.username,
        period=period,
        hours=hours,
        amount=amount,
        compensation_type=compensation_type,
        generated_by=user.username,
        filename=filename
    )
    db.add(statement)
    try:
        db.commit()
    except Exception:
        db.rollback()
        if os.path.isfile(file_path):
            os.remove(file_path)
        raise
    return RedirectResponse(f"/payroll/{statement.id}", status_code=303)

@app.get("/payroll/{statement_id}")
def download_payroll_statement(
    statement_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    statement = db.query(PayrollStatement).filter_by(id=statement_id).first()
    if not statement:
        raise HTTPException(status_code=404, detail="Verdienstbescheinigung nicht gefunden.")
    if statement.employee_id != user.id and not is_hr_or_admin(user):
        raise HTTPException(status_code=403, detail="Kein Zugriff auf diese Verdienstbescheinigung.")
    filename = os.path.basename(statement.filename or "")
    if not filename or filename != statement.filename:
        raise HTTPException(status_code=404, detail="PDF-Datei nicht gefunden.")
    file_path = os.path.join(PAYROLL_DIR, filename)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="PDF-Datei nicht gefunden.")
    return FileResponse(
        file_path, media_type="application/pdf",
        filename=f"Verdienstbescheinigung_{statement.username}_{statement.period}.pdf"
    )

@app.get('/agency/tasks')
def agency_tasks(list_id: Optional[int] = None, request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse('/login', status_code=303)
    return HTMLResponse(render_layout(user, db, 'home', build_task_manager(db, user, list_id)))

@app.post('/agency/tasks/lists')
def create_personal_task_list(name: str = Form(..., max_length=120), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(401)
    name = name.strip()
    if not name:
        raise HTTPException(422, 'Der Listenname darf nicht leer sein.')
    task_list = PersonalTaskList(owner_username=user.username, name=name)
    db.add(task_list)
    db.commit()
    return RedirectResponse(f'/agency/tasks?list_id={task_list.id}', status_code=303)

@app.post('/tasks/mark-read')
def mark_tasks_read(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(401)
    db.query(UserTask).filter(UserTask.assigned_to == user.username, UserTask.read_at.is_(None)).update({UserTask.read_at: datetime.now()}, synchronize_session=False)
    db.commit()
    return RedirectResponse('/', status_code=303)

@app.post('/admin/server-time')
def save_server_timezone(timezone_name: str = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or user.role != 'admin':
        raise HTTPException(403)
    timezone_name = timezone_name.strip()
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, 'Ungültige Zeitzone.')
    setting = db.query(Setting).filter_by(key='server_time_zone').first()
    if setting:
        setting.value = timezone_name
    else:
        db.add(Setting(key='server_time_zone', value=timezone_name))
    db.commit()
    return RedirectResponse('/?tab=admin&sec=general', status_code=303)


@app.post('/admin/platform-domains')
def save_platform_domains(request: Request, social: str = Form(''), music: str = Form(''),
                          video: str = Form(''), db: Session = Depends(get_db),
                          social_primary: str = Form(''), music_primary: str = Form(''), video_primary: str = Form('')):
    user = get_current_user(request, db)
    if not AGENCY_MODE or not user or user.role != 'admin' or not cloud_same_origin(request):
        raise HTTPException(403)
    aliases = {}
    primary = {}
    from modules.sal_sso_portal import sso_hostname
    reserved = {urllib.parse.urlsplit(os.getenv('SAL_PUBLIC_URL', '')).hostname, sso_hostname()}
    reserved.add(request.url.hostname)
    front_domains = {row[0].lower() for row in db.execute(text(
        'SELECT alias_domain FROM agency_front_pages WHERE alias_domain IS NOT NULL'
    )) if row[0]}
    for service, lines, primary_value in (('social', social, social_primary), ('music', music, music_primary), ('video', video, video_primary)):
        if not isinstance(primary_value, str):
            primary_value = ''
        if primary_value.strip():
            primary[service] = normalize_platform_domain(primary_value)
            lines = primary_value + '\n' + lines
        for line in lines.splitlines():
            if not line.strip():
                continue
            domain = normalize_platform_domain(line)
            if domain in aliases or domain in reserved or domain in front_domains:
                raise HTTPException(409, f'Die Domain {domain} ist bereits vergeben oder für die Suite reserviert.')
            aliases[domain] = service
    if len(aliases) > 100:
        raise HTTPException(422, 'Höchstens 100 Domain-Aliase sind erlaubt.')
    setting = db.get(Setting, 'platform_domain_aliases')
    if not setting:
        setting = Setting(key='platform_domain_aliases')
        db.add(setting)
    setting.value = json.dumps(aliases, sort_keys=True)
    primary_setting = db.get(Setting, 'platform_primary_domains')
    if not primary_setting:
        primary_setting = Setting(key='platform_primary_domains')
        db.add(primary_setting)
    primary_setting.value = json.dumps(primary, sort_keys=True)
    db.commit()
    invalidate_platform_aliases_cache()
    return RedirectResponse('/?tab=admin&sec=general', status_code=303)


def _env_platform_subdomain_map() -> dict[str, str]:
    """Leitet reservierte Plattform-Subdomains (inkl. backend.* & artist.*) aus .env ab."""
    mapping: dict[str, str] = {}
    main_dom = (os.getenv('SAL_MAIN_DOMAIN') or '').strip().lower().rstrip('.')
    use_sub = (os.getenv('SAL_USE_SUBDOMAINS') or '').strip().lower() == 'true'
    if main_dom and use_sub:
        mapping[f'videos.{main_dom}'] = 'video'
        mapping[f'video.{main_dom}'] = 'video'
        mapping[f'music.{main_dom}'] = 'music'
        mapping[f'social.{main_dom}'] = 'social'
        mapping[f'cloud.{main_dom}'] = 'cloud'
        mapping[f'photos.{main_dom}'] = 'pictures'
        mapping[f'pictures.{main_dom}'] = 'pictures'
        mapping[f'backend.{main_dom}'] = 'backend'
        mapping[f'artist.{main_dom}'] = 'artist'
    pub_host = (urllib.parse.urlsplit((os.getenv('SAL_PUBLIC_URL') or '').strip()).hostname or '').lower().rstrip('.')
    for env_key, svc in (
        ('SAL_VIDEO_PUBLIC_URL', 'video'),
        ('SAL_MUSIC_PUBLIC_URL', 'music'),
        ('SAL_SOCIAL_PUBLIC_URL', 'social'),
        ('SAL_CLOUD_PUBLIC_URL', 'cloud'),
        ('SAL_PHOTOS_PUBLIC_URL', 'pictures'),
        ('SAL_BACKEND_PUBLIC_URL', 'backend'),
        ('SAL_ARTIST_PUBLIC_URL', 'artist'),
    ):
        raw = (os.getenv(env_key) or '').strip()
        if not raw:
            continue
        parsed = urllib.parse.urlsplit(raw)
        h = (parsed.hostname or '').lower().rstrip('.')
        if h and h != pub_host and (not parsed.path or parsed.path == '/'):
            mapping[h] = svc
    return mapping


_ARTIST_CUSTOM_DOMAINS_CACHE = {'ts': 0.0, 'hosts': set()}


def _get_cached_artist_domains(db: Session) -> set[str]:
    import time as _t
    now = _t.time()
    if (now - float(_ARTIST_CUSTOM_DOMAINS_CACHE['ts'])) < 30.0:
        return _ARTIST_CUSTOM_DOMAINS_CACHE['hosts']
    hosts: set[str] = set()
    try:
        rows = db.execute(text("SELECT COALESCE(primary_domain, ''), COALESCE(alias_domains, '') FROM agency_artist_websites WHERE published = true")).fetchall()
        for pd, aliases in rows:
            for raw in [pd] + re.split(r'[\s,;]+', aliases or ''):
                h = re.sub(r'^https?://', '', (raw or '').strip(), flags=re.IGNORECASE).split('/', 1)[0].split(':', 1)[0].strip().lower().rstrip('.')
                if h:
                    hosts.add(h)
    except Exception:
        pass
    _ARTIST_CUSTOM_DOMAINS_CACHE['ts'] = now
    _ARTIST_CUSTOM_DOMAINS_CACHE['hosts'] = hosts
    return hosts


_DISPATCH_LICENSE_CACHE = {"ts": 0.0, "state": {}}
_DISPATCH_ARTIST_DOMAINS_CACHE = {"ts": 0.0, "hosts": set()}


def _get_dispatch_license_state() -> dict:
    now = time.time()
    if now - _DISPATCH_LICENSE_CACHE["ts"] < 10.0 and _DISPATCH_LICENSE_CACHE["ts"] > 0:
        return _DISPATCH_LICENSE_CACHE["state"]
    db = SessionLocal()
    try:
        from modules.sal_license_client import load_license_state
        st = load_license_state(db, Setting) or {}
        _DISPATCH_LICENSE_CACHE["state"] = st
        _DISPATCH_LICENSE_CACHE["ts"] = now
        return st
    except Exception:
        return _DISPATCH_LICENSE_CACHE["state"]
    finally:
        db.close()


def _get_dispatch_artist_domains() -> set:
    now = time.time()
    if now - _DISPATCH_ARTIST_DOMAINS_CACHE["ts"] < 60.0 and _DISPATCH_ARTIST_DOMAINS_CACHE["ts"] > 0:
        return _DISPATCH_ARTIST_DOMAINS_CACHE["hosts"]
    db = SessionLocal()
    try:
        hosts = _get_cached_artist_domains(db)
        _DISPATCH_ARTIST_DOMAINS_CACHE["hosts"] = hosts
        _DISPATCH_ARTIST_DOMAINS_CACHE["ts"] = now
        return hosts
    except Exception:
        return _DISPATCH_ARTIST_DOMAINS_CACHE["hosts"]
    finally:
        db.close()


@app.get('/internal/platform-domain-route')
async def platform_domain_route(request: Request, dispatch: bool = False):
    host = request.headers.get('x-original-host', '').split(':', 1)[0].lower().rstrip('.')
    if AGENCY_MODE and (host == 'cloud.sal-sys.de' or host.startswith('cloud.')):
        service = 'cloud'
    elif AGENCY_MODE and (host in ('photos.sal-sys.de', 'pictures.sal-sys.de', 'fotos.sal-sys.de') or host.startswith(('photos.', 'pictures.', 'fotos.'))):
        service = 'pictures'
    elif AGENCY_MODE and (host == 'backend.sal-sys.de' or host.startswith('backend.')):
        service = 'backend'
    elif AGENCY_MODE and (host == 'artist.sal-sys.de' or host.startswith('artist.')):
        service = 'artist'
    elif AGENCY_MODE and (host == 'git.sal-sys.de' or host.startswith('git.')):
        service = 'git'
    elif AGENCY_MODE and host.startswith('chat.'):
        service = 'chat'
    elif AGENCY_MODE and host.startswith('videos.'):
        service = 'video'
    elif AGENCY_MODE and host.startswith('music.'):
        service = 'music'
    elif AGENCY_MODE and host.startswith('social.'):
        service = 'social'
    elif AGENCY_MODE and host and host in _get_dispatch_artist_domains():
        service = 'artist'
    elif AGENCY_MODE and host and host.startswith('wiki.'):
        service = 'wiki'
    else:
        aliases = _get_cached_platform_aliases() if AGENCY_MODE else {}
        env_map = _env_platform_subdomain_map() if AGENCY_MODE else {}
        service = aliases.get(host) or env_map.get(host) or 'suite'

    # Lizenz-Sperre & Wartungsmodus auch für ALLE Subdomains erzwingen (gecached, 0 DB-Verbindungen pro Request!)
    if AGENCY_MODE:
        try:
            lstate = _get_dispatch_license_state()
            is_blocked = bool(lstate.get('blocked'))
            allow_be = bool(lstate.get('allow_admin_backend', True))
            sec_maint = bool(lstate.get('security_maintenance'))
            should_gate = (is_blocked and not (service == 'backend' and allow_be)) or (sec_maint and service != 'backend')
            if should_gate:
                if not dispatch:
                    return Response(status_code=403, headers={'Cache-Control': 'no-store'})
                return Response(status_code=204, headers={'X-Platform-Service': 'suite', 'X-Platform-Upstream': '127.0.0.1:8000', 'Cache-Control': 'no-store'})
        except Exception:
            pass

    upstream = {
        'suite': '127.0.0.1:8000',
        'music': 'sal-music:8000',
        'video': 'sal-videos:8000',
        'social': 'sal-social:5000',
        'cloud': 'sal-cloud:8000',
        'pictures': 'sal-pictures:8000',
        'backend': 'sal-backend:8000',
        'artist': 'sal-artist:8000',
        'git': 'sal-git:8000',
        'wiki': 'sal-git:8000',
        'chat': 'sal-chat:8000',
    }[service]
    status = {'music': 401, 'video': 403}.get(service, 204) if dispatch else 204
    return Response(status_code=status, headers={'X-Platform-Service': service, 'X-Platform-Upstream': upstream,
                                               'Cache-Control': 'no-store'})


@app.get('/internal/artist-portal/artists')
def internal_artist_portal_artists(db: Session = Depends(get_db)):
    """Liefert alle Künstler aus der SAL-Agency-Datenbank (inkl. Website-Slug & Domain) für das SAL Artist Portal."""
    try:
        rows = db.execute(text("""
            SELECT a.id, a.name, COALESCE(w.slug, ''), COALESCE(w.primary_domain, '')
            FROM agency_artists a
            LEFT JOIN agency_artist_websites w ON w.artist_id = a.id
            ORDER BY a.name ASC, a.id ASC
        """)).fetchall()
        return {'ok': True, 'artists': [
            {'id': int(r[0]), 'name': str(r[1] or ''), 'slug': str(r[2] or ''), 'primary_domain': str(r[3] or '')}
            for r in rows
        ]}
    except Exception:
        try:
            rows = db.execute(text("SELECT id, name FROM agency_artists ORDER BY name ASC, id ASC")).fetchall()
            return {'ok': True, 'artists': [
                {'id': int(r[0]), 'name': str(r[1] or ''), 'slug': '', 'primary_domain': ''}
                for r in rows
            ]}
        except Exception as exc:
            return {'ok': False, 'artists': [], 'error': str(exc)}


@app.get('/internal/artist-portal/news')
def internal_artist_portal_news_list(artist_name: str = '', db: Session = Depends(get_db)):
    """Liefert bestehende News-Beiträge direkt aus der SAL-Agency-Tabelle agency_newspro_posts."""
    try:
        clean = (artist_name or '').strip()
        if clean:
            rows = db.execute(text("""
                SELECT p.id, p.artist_id, p.title, p.category_name, p.featured_image, p.content_html, p.status, p.created_at
                FROM agency_newspro_posts p
                JOIN agency_artists a ON a.id = p.artist_id
                WHERE lower(a.name) = lower(:aname)
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT 100
            """), {'aname': clean}).fetchall()
        else:
            rows = db.execute(text("""
                SELECT p.id, p.artist_id, p.title, p.category_name, p.featured_image, p.content_html, p.status, p.created_at
                FROM agency_newspro_posts p
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT 100
            """)).fetchall()
        return JSONResponse({'ok': True, 'posts': [
            {
                'id': r[0], 'artist_id': r[1], 'title': r[2] or '', 'category': r[3] or 'Allgemein',
                'image_url': r[4] or '', 'content': r[5] or '', 'status': r[6] or 'published',
                'created_at': str(r[7] or ''),
            } for r in rows
        ]})
    except Exception as exc:
        return JSONResponse({'ok': False, 'posts': [], 'error': str(exc)})


@app.post('/internal/artist-portal/news')
async def internal_artist_portal_news_create(request: Request, db: Session = Depends(get_db)):
    """Schreibt neue News-Beiträge aus SAL Artist direkt in agency_newspro_posts."""
    try:
        payload = await request.json()
        aname = str(payload.get('artist_name') or '').strip()
        title = str(payload.get('title') or '').strip()[:240]
        cat = str(payload.get('category') or 'Allgemein').strip()[:100]
        img = str(payload.get('image_url') or '').strip()[:300]
        content = str(payload.get('content') or '').strip()
        row = db.execute(text("SELECT id FROM agency_artists WHERE lower(name) = lower(:n) LIMIT 1"), {'n': aname}).fetchone()
        if not row:
            row = db.execute(text("SELECT id FROM agency_artists ORDER BY id ASC LIMIT 1")).fetchone()
        if not row:
            return JSONResponse({'ok': False, 'error': 'Kein Künstler in SAL Agency gefunden.'}, status_code=404)
        aid = int(row[0])
        slug = re.sub(r'[^a-z0-9-]+', '-', title.lower()).strip('-')[:120] or 'post'
        slug = f"{slug}-{int(time.time())}"
        db.execute(text("""
            INSERT INTO agency_newspro_posts (artist_id, category_name, title, slug, excerpt, content_html, featured_image, status)
            VALUES (:aid, :cat, :title, :slug, :exc, :html, :img, 'published')
        """), {'aid': aid, 'cat': cat, 'title': title, 'slug': slug, 'exc': content[:220], 'html': content, 'img': img})
        db.commit()
        return JSONResponse({'ok': True})
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)


@app.put('/internal/artist-portal/news/{post_id}')
async def internal_artist_portal_news_update(post_id: int, request: Request, db: Session = Depends(get_db)):
    try:
        payload = await request.json()
        title = str(payload.get('title') or '').strip()[:240]
        cat = str(payload.get('category') or 'Allgemein').strip()[:100]
        img = str(payload.get('image_url') or '').strip()[:300]
        content = str(payload.get('content') or '').strip()
        db.execute(text("""
            UPDATE agency_newspro_posts
            SET title = :title, category_name = :cat, featured_image = :img,
                content_html = :html, excerpt = :exc, updated_at = NOW()
            WHERE id = :pid
        """), {'pid': post_id, 'title': title, 'cat': cat, 'img': img, 'html': content, 'exc': re.sub(r'<[^>]+>', '', content)[:220]})
        db.commit()
        return JSONResponse({'ok': True})
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)


@app.delete('/internal/artist-portal/news/{post_id}')
def internal_artist_portal_news_delete(post_id: int, db: Session = Depends(get_db)):
    try:
        db.execute(text("DELETE FROM agency_newspro_posts WHERE id = :pid"), {'pid': post_id})
        db.commit()
        return JSONResponse({'ok': True})
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)


@app.get('/api/platform-domains')
def public_platform_domains(db: Session = Depends(get_db)):
    domains = platform_primary_domains(db) if AGENCY_MODE else {}
    return JSONResponse({service: 'https://' + domain + '/' for service, domain in domains.items()},
                        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

@app.post("/admin/add_task")
def admin_add_task(assigned_to: str = Form(...), title: str = Form(...), due_at: str = Form(""), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin" and title.strip():
        target = db.query(User).filter_by(username=assigned_to.strip()).first()
        if not target:
            raise HTTPException(status_code=400, detail="Mitarbeiter nicht gefunden.")
        parsed_due = parse_task_due_at(due_at)
        db.add(UserTask(
            assigned_to=target.username,
            title=title.strip(),
            due_at=parsed_due,
            created_by=user.username
        ))
        db.commit()
    return RedirectResponse("/?tab=admin&sec=tasks&msg=Aufgabe+zugewiesen", status_code=302)

def task_redirect_path(user: User, return_to: str = "") -> str:
    personal_tasks_path = "/?tab=work"
    admin_tasks_path = "/?tab=admin&sec=tasks"
    if return_to == "/agency/tasks" or re.fullmatch(r"/agency/tasks\?list_id=\d+", return_to):
        return return_to
    if return_to == personal_tasks_path:
        return personal_tasks_path
    if return_to == admin_tasks_path and user.role == "admin":
        return admin_tasks_path
    return admin_tasks_path if user.role == "admin" else personal_tasks_path

def parse_task_due_at(value: str):
    if not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Das Zieldatum ist ungültig.") from exc

@app.post("/tasks/create")
def create_task(
    title: str = Form(...),
    assigned_to: Optional[str] = Form(None),
    parent_id: Optional[int] = Form(None),
    list_id: Optional[int] = Form(None),
    due_at: str = Form(""),
    return_to: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    if not title.strip():
        raise HTTPException(status_code=400, detail="Der Aufgabentitel darf nicht leer sein.")

    parent = None
    if parent_id is not None:
        parent = db.query(UserTask).filter_by(id=parent_id).first()
        if not parent or parent.parent_id is not None:
            raise HTTPException(status_code=400, detail="Die übergeordnete Aufgabe ist ungültig.")
        if user.role != "admin" and (
            parent.assigned_to != user.username
            or parent.created_by != user.username
        ):
            raise HTTPException(status_code=403, detail="Keine Berechtigung für diese Aufgabe.")
        target_username = parent.assigned_to
        list_id = parent.list_id
    elif user.role == "admin" and (assigned_to or "").strip():
        target_username = assigned_to.strip()
    else:
        target_username = user.username

    target_user = (
        user
        if target_username == user.username
        else db.query(User).filter_by(username=target_username).first()
    )
    if not target_user:
        raise HTTPException(status_code=400, detail="Mitarbeiter nicht gefunden.")

    if list_id is not None:
        task_list = db.get(PersonalTaskList, list_id)
        if not task_list or task_list.owner_username != user.username or target_user.username != user.username:
            raise HTTPException(status_code=403, detail="Keine Berechtigung für diese Aufgabenliste.")

    db.add(UserTask(
        assigned_to=target_user.username,
        title=title.strip(),
        parent_id=parent.id if parent else None,
        list_id=list_id,
        due_at=parse_task_due_at(due_at),
        created_by=user.username
    ))
    db.commit()
    return RedirectResponse(task_redirect_path(user, return_to), status_code=303)

@app.post("/tasks/link")
def create_task_link(target: str = Form(...), return_to: str = Form(""), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(401)
    try:
        kind, raw_id = target.split(":", 1)
        target_id = int(raw_id)
    except ValueError:
        raise HTTPException(422, "Ungültige Verknüpfung.")
    linked_list_id = linked_task_id = None
    if kind == "list":
        task_list = db.get(PersonalTaskList, target_id)
        if not task_list or task_list.owner_username != user.username:
            raise HTTPException(403, "Keine Berechtigung für diese Liste.")
        title, linked_list_id = "Liste: " + task_list.name, task_list.id
    elif kind == "task":
        linked = db.get(UserTask, target_id)
        if not linked or linked.assigned_to != user.username or linked.list_id is None:
            raise HTTPException(403, "Keine Berechtigung für diese Aufgabe.")
        title, linked_task_id = "Aufgabe: " + (linked.title or ""), linked.id
    else:
        raise HTTPException(422, "Ungültige Verknüpfung.")
    db.add(UserTask(assigned_to=user.username, title=title, created_by=user.username,
                    linked_list_id=linked_list_id, linked_task_id=linked_task_id))
    db.commit()
    return RedirectResponse(task_redirect_path(user, return_to), status_code=303)

@app.post("/tasks/update")
def update_task(
    task_id: int = Form(...),
    title: str = Form(...),
    due_at: str = Form(""),
    assigned_to: Optional[str] = Form(None),
    return_to: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    task = db.query(UserTask).filter_by(id=task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Aufgabe nicht gefunden.")
    is_owner = task.created_by == user.username and task.assigned_to == user.username
    if user.role != "admin" and not is_owner:
        raise HTTPException(status_code=403, detail="Keine Berechtigung zum Bearbeiten dieser Aufgabe.")
    if not title.strip():
        raise HTTPException(status_code=400, detail="Der Aufgabentitel darf nicht leer sein.")

    task.title = title.strip()
    task.due_at = parse_task_due_at(due_at)
    if user.role == "admin" and not task.parent_id and assigned_to:
        target = db.query(User).filter_by(username=assigned_to.strip()).first()
        if not target:
            raise HTTPException(status_code=400, detail="Mitarbeiter nicht gefunden.")
        if task.assigned_to != target.username:
            task.read_at = None
            db.query(UserTask).filter_by(parent_id=task.id).update({UserTask.read_at: None}, synchronize_session=False)
        task.assigned_to = target.username
        db.query(UserTask).filter_by(parent_id=task.id).update(
            {"assigned_to": target.username},
            synchronize_session=False
        )
    db.commit()
    return RedirectResponse(task_redirect_path(user, return_to), status_code=303)

@app.post("/tasks/delete")
def delete_task(task_id: int = Form(...), return_to: str = Form(""), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich.")
    task = db.query(UserTask).filter_by(id=task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Aufgabe nicht gefunden.")
    is_own_task = task.created_by == user.username and task.assigned_to == user.username
    if user.role != "admin" and not is_own_task:
        raise HTTPException(status_code=403, detail="Aufgaben dürfen nur im Admin-Menü gelöscht werden.")
    if not task.parent_id:
        db.query(UserTask).filter_by(parent_id=task.id).delete(synchronize_session=False)
    db.delete(task)
    db.commit()
    return RedirectResponse(task_redirect_path(user, return_to), status_code=303)

@app.post("/admin/delete_task")
def admin_delete_task(task_id: int = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin":
        t = db.query(UserTask).filter_by(id=task_id).first()
        if t:
            if not t.parent_id:
                db.query(UserTask).filter_by(parent_id=t.id).delete(synchronize_session=False)
            db.delete(t)
            db.commit()
    return RedirectResponse("/?tab=admin&sec=tasks&msg=Aufgabe+geloescht", status_code=302)

@app.get("/api/live/tasks")
def api_live_tasks(request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    payload = {"ok": True, "task_box": build_user_task_box(db, user)}
    if user.role == "admin":
        payload["admin_board"] = build_admin_task_board(db)
    return JSONResponse(payload)

@app.post("/api/toggle_task")
def api_toggle_task(task_id: int = Form(...), is_done: str = Form("false"), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Anmeldung erforderlich."}, status_code=401)
    t = db.query(UserTask).filter_by(id=task_id).first()
    if not t:
        return JSONResponse({"ok": False, "error": "Aufgabe nicht gefunden."}, status_code=404)
    if t.assigned_to != user.username and user.role != "admin":
        return JSONResponse({"ok": False, "error": "Keine Berechtigung."}, status_code=403)
    t.is_done = (is_done == "true")
    t.completed_at = datetime.now() if t.is_done else None
    db.commit()
    return JSONResponse({"ok": True})

@app.post("/api/tasks/reorder")
def reorder_personal_tasks(task_ids: str = Form(...), parent_id: str = Form(""), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(401)
    try:
        ids = [int(value) for value in task_ids.split(",") if value]
        expected_parent = int(parent_id) if parent_id else None
    except ValueError:
        raise HTTPException(422, "Ungültige Aufgabenreihenfolge.")
    if not ids or len(ids) != len(set(ids)):
        raise HTTPException(422, "Ungültige Aufgabenreihenfolge.")
    tasks = db.query(UserTask).filter(UserTask.id.in_(ids)).all()
    if len(tasks) != len(ids) or any(task.assigned_to != user.username or task.created_by != user.username or task.list_id is None or task.parent_id != expected_parent for task in tasks):
        raise HTTPException(403, "Diese Aufgaben dürfen nicht verschoben werden.")
    by_id = {task.id: task for task in tasks}
    for position, task_id in enumerate(ids, start=1):
        by_id[task_id].sort_order = position
    db.commit()
    return JSONResponse({"ok": True})

@app.get("/download_cert")
def download_cert(db: Session = Depends(get_db)):
    name_setting = db.query(Setting).filter_by(key="netbios_name").first()
    try:
        filename = f"{normalize_netbios_name(name_setting.value if name_setting else 'SAL-SUITE')}.crt"
    except ValueError:
        filename = "SAL-SUITE.crt"
    return FileResponse(f"{CERTS_DIR}/server.crt", filename=filename)


# Nginx forwards only this verified identity to the isolated CalDAV service.
@app.get('/agency/calendar/auth')
def calendar_proxy_auth(request: Request, db: Session = Depends(get_db)):
    origin = request.headers.get('x-original-origin', '')
    fetch_site = request.headers.get('x-original-fetch-site', '')
    if fetch_site in {'cross-site', 'same-site'} or (origin and urllib.parse.urlsplit(origin).netloc.lower() != request.headers.get('host', '').lower()):
        return Response(status_code=403)
    user = get_current_user(request, db)
    authorization = request.headers.get('authorization', '')
    if authorization.lower().startswith('basic '):
        user = None
        try:
            decoded = base64.b64decode(authorization[6:], validate=True).decode('utf-8')
            username, password = decoded.split(':', 1)
            candidate = db.query(User).filter_by(username=username).first()
            if candidate and verify_pw(password, candidate.password_hash):
                user = candidate
        except (ValueError, UnicodeError, binascii.Error):
            pass
    headers = {'Cache-Control': 'no-store'}
    if user:
        headers['X-Calendar-User'] = 'u' + str(user.id)
    return Response(status_code=204, headers=headers)

# --- CLOUD & EURO-OFFICE ROUTEN ---
def cloud_can_open_folder(db, user, folder_id):
    if folder_id is None:
        return True
    folder = db.get(CloudItem, folder_id)
    return bool(folder and folder.is_folder and user_has_cloud_access(folder, user))


def cloud_json_error(message, status_code):
    return JSONResponse({"message": message}, status_code=status_code, headers={"Cache-Control": "no-store"})


def cloud_same_origin(request):
    origin = request.headers.get("origin")
    site = request.headers.get("sec-fetch-site")
    if site in {"cross-site", "same-site"}:
        return False
    try:
        return not origin or (origin == "null" and site == "same-origin") or (
            urllib.parse.urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()
        )
    except ValueError:
        return False


@app.get("/cloud/ui.js")
def cloud_ui_script():
    return FileResponse(CLOUD_UI_SCRIPT, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@app.get("/cloud/media-picker.js")
def cloud_media_picker_script():
    return FileResponse(os.path.join(os.path.dirname(__file__), "modules", "cloud_media_picker.js"),
                        media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/cloud/media-picker/items")
def cloud_media_picker_items(request: Request, folder_id: Optional[int] = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not AGENCY_MODE or not user:
        return cloud_json_error("Bitte anmelden.", 401)
    if not cloud_can_open_folder(db, user, folder_id):
        return cloud_json_error("Kein Zugriff auf diesen Ordner.", 403)
    folder = db.get(CloudItem, folder_id) if folder_id is not None else None
    entries = db.query(CloudItem).filter(CloudItem.parent_id == folder_id).order_by(
        CloudItem.is_folder.desc(), CloudItem.name.asc()).all()
    return JSONResponse({"folder": folder.name if folder else "Hauptverzeichnis",
                         "parent_id": folder.parent_id if folder else None,
                         "at_root": folder is None,
                         "items": [{"id": item.id, "name": item.name, "is_folder": item.is_folder}
                                   for item in entries if user_has_cloud_access(item, user)]},
                        headers={"Cache-Control": "private, no-store"})


@app.post('/cloud/video-link')
def link_cloud_video(request: Request, item_id: int = Form(...), intent: str = Form(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not cloud_same_origin(request):
        raise HTTPException(403)
    try:
        claims = jwt.decode(intent, SECRET_SALT, algorithms=['HS256'], audience='sal-cloud-link', issuer='sal-videos', options={'require': ['exp', 'sub', 'video_id']})
        if int(claims['sub']) != user.id or not re.fullmatch(r'[a-f0-9]{32}', claims['video_id']):
            raise ValueError()
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        raise HTTPException(403, 'Bitte mit demselben Suite-Konto anmelden.')
    item = db.query(CloudItem).filter_by(id=item_id).with_for_update().first()
    if not item or item.is_folder or not user_has_cloud_access(item, user):
        raise HTTPException(404)
    extension = os.path.splitext(item.name)[1].lower()
    if extension not in {'.mp4', '.webm'} or not os.path.isfile(os.path.join(CLOUD_DIR, f'{item.id}_{item.name}')):
        raise HTTPException(422, 'Bitte ein vorhandenes MP4- oder WebM-Video wählen.')
    video_id = claims['video_id']
    existing = db.get(CloudVideoReference, video_id)
    if existing and existing.item_id != item.id:
        raise HTTPException(409)
    if not existing:
        db.add(CloudVideoReference(video_id=video_id, item_id=item.id))
        db.commit()
    ticket = jwt.encode({'iss': 'sal-agency', 'aud': 'sal-videos-cloud', 'sub': str(user.id), 'video_id': video_id,
                         'item_id': item.id, 'name': item.name, 'exp': int(time.time()) + 300}, SECRET_SALT, algorithm='HS256')
    return JSONResponse({'ticket': ticket}, headers={'Cache-Control': 'no-store'})


@app.api_route('/cloud/video-stream', methods=['GET', 'HEAD'])
def stream_linked_video(request: Request, db: Session = Depends(get_db)):
    try:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        claims = jwt.decode(token, SECRET_SALT, algorithms=['HS256'], audience='sal-cloud-stream', issuer='sal-videos', options={'require': ['exp', 'video_id']})
        ref = db.get(CloudVideoReference, claims['video_id'])
        item = db.get(CloudItem, ref.item_id) if ref else None
        if not item or item.is_folder or os.path.splitext(item.name)[1].lower() not in {'.mp4', '.webm'}:
            raise ValueError()
        path = os.path.join(CLOUD_DIR, f'{item.id}_{item.name}')
        if not os.path.isfile(path):
            raise ValueError()
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        raise HTTPException(404)
    return FileResponse(path, media_type='video/mp4' if item.name.lower().endswith('.mp4') else 'video/webm',
                        headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@app.post("/cloud/create_folder")
def cloud_create_folder(
    name: str = Form(...),
    parent_id: Optional[str] = Form(None),
    perm_type: str = Form("public"),
    allowed_group: Optional[str] = Form("Technik01"),
    allowed_users: Optional[str] = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    p_id = int(parent_id) if parent_id and parent_id.isdigit() else None
    if AGENCY_MODE and (not cloud_same_origin(request) or not cloud_can_open_folder(db, user, p_id)):
        raise HTTPException(403, "Kein Zugriff auf diesen Ordner.")
    if user and name.strip():
        db.add(CloudItem(
            name=name.strip(),
            is_folder=True,
            parent_id=p_id,
            owner=user.username,
            perm_type=perm_type,
            allowed_group=allowed_group,
            allowed_users=(allowed_users or "").strip()
        ))
        db.commit()
    redir = f"/?tab=cloud&folder_id={p_id}&msg=Ordner+angelegt" if p_id else "/?tab=cloud&msg=Ordner+angelegt"
    return RedirectResponse(redir, status_code=302)

@app.post("/cloud/create_file")
def cloud_create_file(
    filename: str = Form(...),
    ext: str = Form("docx"),
    parent_id: Optional[str] = Form(None),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    p_id = int(parent_id) if parent_id and parent_id.isdigit() else None
    if AGENCY_MODE and (not cloud_same_origin(request) or not cloud_can_open_folder(db, user, p_id)):
        raise HTTPException(403, "Kein Zugriff auf diesen Ordner.")
    if user and filename.strip():
        clean_base = filename.strip()
        if AGENCY_MODE:
            ext = ext.lower()
            if ext not in OFFICE_EDIT_EXT or not valid_cloud_filename(clean_base):
                raise HTTPException(422, "Dateiname oder Office-Format ist ungültig.")
        if clean_base.lower().endswith(f".{ext.lower()}"):
            safe_name = clean_base
        else:
            safe_name = f"{clean_base}.{ext}"
        if AGENCY_MODE and not valid_cloud_filename(safe_name):
            raise HTTPException(422, "Der Dateiname ist zu lang.")
        item = CloudItem(name=safe_name, is_folder=False, parent_id=p_id, owner=user.username, perm_type="public")
        db.add(item)
        db.commit()
        db.refresh(item)
        f_path = os.path.join(CLOUD_DIR, f"{item.id}_{safe_name}")
        create_valid_office_file(f_path, ext)
        item.file_size = os.path.getsize(f_path)
        db.commit()
    redir = f"/?tab=cloud&folder_id={p_id}&msg=Dokument+erstellt" if p_id else "/?tab=cloud&msg=Dokument+erstellt"
    return RedirectResponse(redir, status_code=302)

@app.post("/cloud/upload_file")
def cloud_upload_file(
    files: List[UploadFile] = File(...),
    parent_id: Optional[str] = Form(None),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    ajax = AGENCY_MODE and "application/json" in request.headers.get("accept", "")
    p_id = int(parent_id) if parent_id and parent_id.isdigit() else None
    if not user:
        return cloud_json_error("Bitte erneut anmelden.", 401) if ajax else RedirectResponse("/", status_code=302)
    if AGENCY_MODE and (not cloud_same_origin(request) or not cloud_can_open_folder(db, user, p_id)):
        return cloud_json_error("Kein Zugriff auf diesen Ordner.", 403)

    selected = []
    for upload in files:
        if not upload.filename:
            continue
        filename = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not valid_cloud_filename(filename):
            return cloud_json_error("Ein Dateiname ist ungültig oder zu lang.", 422)
        selected.append((upload, filename))
    if not selected:
        return cloud_json_error("Bitte mindestens eine Datei auswählen.", 422)

    created_paths = []
    try:
        os.makedirs(CLOUD_DIR, exist_ok=True)
        for upload, filename in selected:
            item = CloudItem(name=filename, is_folder=False, parent_id=p_id, owner=user.username, perm_type="public")
            db.add(item)
            db.flush()
            dest = os.path.join(CLOUD_DIR, f"{item.id}_{filename}")
            with open(dest, "xb") as receiver:
                created_paths.append(dest)
                shutil.copyfileobj(upload.file, receiver)
            item.file_size = os.path.getsize(dest)
        db.commit()
    except (OSError, SQLAlchemyError):
        logging.getLogger(__name__).exception("Cloud upload failed")
        db.rollback()
        for dest in created_paths:
            try:
                os.remove(dest)
            except OSError:
                logging.getLogger(__name__).exception("Failed to remove incomplete Cloud upload")
        return cloud_json_error("Der Upload konnte nicht gespeichert werden. Bitte erneut versuchen.", 500)
    if ajax:
        return JSONResponse({
            "message": f"{len(selected)} Datei(en) hochgeladen.",
            "listing": render_cloud_listing(user, db, CloudItem, p_id, agency=True),
        }, status_code=201, headers={"Cache-Control": "no-store"})
    redir = f"/?tab=cloud&folder_id={p_id}&msg=Upload+abgeschlossen" if p_id else "/?tab=cloud&msg=Upload+abgeschlossen"
    return RedirectResponse(redir, status_code=302)

@app.post("/cloud/update_perm")
def cloud_update_perm(
    item_id: int = Form(...),
    perm_type: str = Form("public"),
    allowed_group: str = Form("Technik01"),
    allowed_users: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if user:
        item = db.query(CloudItem).filter_by(id=item_id).first()
        if item and (user.role == "admin" or item.owner == user.username):
            item.perm_type = perm_type
            item.allowed_group = allowed_group
            item.allowed_users = allowed_users.strip()
            db.commit()
            redir = f"/?tab=cloud&folder_id={item.parent_id}&msg=Berechtigung+aktualisiert" if item.parent_id else "/?tab=cloud&msg=Berechtigung+aktualisiert"
            return RedirectResponse(redir, status_code=302)
    return RedirectResponse("/?tab=cloud", status_code=302)

def cloud_share_link(token, view_only):
    return {"path": f"/cloud/share/{urllib.parse.quote(token, safe='')}", "view_only": bool(view_only)}


@app.get("/cloud/share_links/{item_id}")
def cloud_share_links(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return cloud_json_error("Bitte erneut anmelden.", 401)
    item = db.get(CloudItem, item_id)
    if not item or not user_has_cloud_access(item, user):
        return cloud_json_error("Datei oder Ordner nicht gefunden.", 404)
    shares = db.query(CloudShare).filter_by(item_id=item.id).order_by(CloudShare.created_at.desc()).all()
    links = [cloud_share_link(share.token, share.view_only) for share in shares]
    if item.share_token:
        links.append(cloud_share_link(item.share_token, False))
    return JSONResponse({"links": links}, headers={"Cache-Control": "no-store"})


@app.post("/cloud/create_share")
def cloud_create_share(item_id: int = Form(...), request: Request = None, db: Session = Depends(get_db),
                       custom_code: str = Form(""), view_only: bool = Form(False)):
    user = get_current_user(request, db)
    if AGENCY_MODE:
        if not cloud_same_origin(request):
            return cloud_json_error("Anfrage von fremder Seite abgelehnt.", 403)
        if not user:
            return cloud_json_error("Bitte erneut anmelden.", 401)
        item = db.get(CloudItem, item_id)
        if not item or not user_has_cloud_access(item, user):
            return cloud_json_error("Datei oder Ordner nicht gefunden.", 404)
        code = custom_code.strip()
        if code and not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", code):
            return cloud_json_error("Der Link-Code muss 3 bis 64 Zeichen aus A–Z, 0–9, Bindestrich oder Unterstrich enthalten.", 422)
        if view_only and not (item.is_folder or media_content_type(item.name)):
            return cloud_json_error("Nur abspielbare Audio- und Videodateien oder Ordner können zum Ansehen freigegeben werden.", 422)
        token = code or secrets.token_urlsafe(24)
        if db.query(CloudItem.id).filter_by(share_token=token).first():
            return cloud_json_error("Dieser Link-Code ist bereits vergeben.", 409)
        db.add(CloudShare(token=token, item_id=item.id, creator_id=user.id, view_only=view_only))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return cloud_json_error("Dieser Link-Code ist bereits vergeben.", 409)
        return JSONResponse({"link": cloud_share_link(token, view_only)}, status_code=201,
                            headers={"Cache-Control": "no-store"})
    if user:
        item = db.query(CloudItem).filter_by(id=item_id).first()
        if item and user_has_cloud_access(item, user):
            if not item.share_token:
                item.share_token = hashlib.sha256(f"cloud_{item.id}_{SECRET_SALT}_{time.time()}".encode("utf-8")).hexdigest()[:20]
                db.commit()
            redir = f"/?tab=cloud&folder_id={item.parent_id}&msg=Externer+Freigabelink+erstellt" if item.parent_id else "/?tab=cloud&msg=Externer+Freigabelink+erstellt"
            return RedirectResponse(redir, status_code=302)
    return RedirectResponse("/?tab=cloud", status_code=302)

@app.post("/cloud/delete_item")
def cloud_delete_item(item_id: int = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        item = db.query(CloudItem).filter_by(id=item_id).with_for_update().first()
        if item and (user.role == "admin" or item.owner == user.username):
            if AGENCY_MODE:
                for table_name in ("agency_news_cloud_images", "agency_link_list_cloud_images", "agency_artist_cloud_images", "cloud_video_references"):
                    links = Base.metadata.tables.get(table_name)
                    if links is not None and db.execute(links.select().where(links.c.item_id == item.id).limit(1)).first():
                        return RedirectResponse("/?tab=cloud&msg=" + urllib.parse.quote("Datei wird verwendet und kann nicht gelöscht werden."), status_code=303)
            parent_id = item.parent_id
            if not item.is_folder:
                p = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
                if os.path.exists(p):
                    os.remove(p)
            db.query(CloudShare).filter_by(item_id=item.id).delete()
            db.delete(item)
            db.commit()
            redir = f"/?tab=cloud&folder_id={parent_id}&msg=Geloescht" if parent_id else "/?tab=cloud&msg=Geloescht"
            return RedirectResponse(redir, status_code=302)
    return RedirectResponse("/?tab=cloud", status_code=302)

@app.get("/cloud/download/{item_id}")
def cloud_download(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/", status_code=302)
    item = db.query(CloudItem).filter_by(id=item_id).first()
    if item and not item.is_folder and user_has_cloud_access(item, user):
        p = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
        if os.path.exists(p):
            return FileResponse(p, filename=item.name)
    return HTMLResponse("Datei nicht gefunden oder kein Zugriff", status_code=404)

@app.api_route("/cloud/preview/{item_id}", methods=["GET", "HEAD"])
def cloud_preview(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    item = db.get(CloudItem, item_id) if user else None
    if not item or item.is_folder or not user_has_cloud_access(item, user):
        return Response(status_code=404)
    media_type = "application/pdf" if item.name.lower().endswith(".pdf") else media_content_type(item.name)
    if not media_type:
        return Response(status_code=415)
    path = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
    if not os.path.isfile(path):
        return Response(status_code=404)
    return FileResponse(path, media_type=media_type, filename=item.name, content_disposition_type="inline",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                 "X-Frame-Options": "SAMEORIGIN"})


def cloud_office_access_code(file_disk_name: str) -> str:
    return hmac.new(SECRET_SALT.encode(), f"cloud-office:{file_disk_name}".encode(), hashlib.sha256).hexdigest()


@app.get("/cloud/raw_download/{disk_name}")
def cloud_raw_download(disk_name: str, access: str = ""):
    if AGENCY_MODE and (
        disk_name != os.path.basename(disk_name)
        or disk_name.rsplit(".", 1)[-1].lower() not in OFFICE_EDIT_EXT
        or not hmac.compare_digest(access.encode(), cloud_office_access_code(disk_name).encode())
    ):
        return HTMLResponse("Datei nicht gefunden", status_code=404)
    p = os.path.join(CLOUD_DIR, os.path.basename(disk_name))
    if os.path.exists(p):
        return FileResponse(p)
    return HTMLResponse("Datei nicht gefunden", status_code=404)

@app.get("/cloud/edit/{item_id}", response_class=HTMLResponse)
def cloud_edit_office(item_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/", status_code=302)
    item = db.query(CloudItem).filter_by(id=item_id).first()
    if not item or item.is_folder or not user_has_cloud_access(item, user):
        return HTMLResponse("Kein Zugriff auf diese Datei", status_code=403)

    ext = item.name.rsplit(".", 1)[-1].lower() if "." in item.name else "docx"
    if AGENCY_MODE and ext not in OFFICE_EDIT_EXT:
        return HTMLResponse("Dieses Dateiformat kann nicht in Euro-Office bearbeitet werden.", status_code=415)
    doc_type = "cell" if ext in ["xlsx", "xls", "ods", "csv"] else ("slide" if ext in ["pptx", "ppt", "odp"] else "word")
    file_disk_name = f"{item.id}_{item.name}"
    p = os.path.join(CLOUD_DIR, file_disk_name)
    if not os.path.isfile(p):
        return HTMLResponse("Datei nicht gefunden", status_code=404)
    mtime = os.stat(p).st_mtime_ns
    doc_key = f"gpc_cloud_{item.id}_{mtime}"
    back_url = f"/?tab=cloud&folder_id={item.parent_id}" if item.parent_id else "/?tab=cloud"
    cloud_name = "SAL Cloud" if AGENCY_MODE else "Mini-Cloud"
    connector = os.getenv("SAL_OFFICE_CONNECTOR_URL", "http://suite:8081" if AGENCY_MODE else "http://app").rstrip("/")
    document_url = f"{connector}/cloud/raw_download/{urllib.parse.quote(file_disk_name)}"
    if AGENCY_MODE:
        document_url += "?" + urllib.parse.urlencode({"access": cloud_office_access_code(file_disk_name)})

    config = {
        "documentType": doc_type,
        "width": "100%",
        "height": "100%",
        "document": {
            "fileType": ext,
            "key": doc_key,
            "title": item.name,
            "url": document_url,
            "permissions": {"edit": True, "download": True, "print": True}
        },
        "editorConfig": {
            "mode": "edit",
            "callbackUrl": f"{connector}/cloud/callback/{item.id}",
            "user": {"id": str(user.id), "name": user.username},
            "lang": "de",
            "customization": {
                "goback": {"url": back_url, "text": f"Zurück zur {cloud_name}", "blank": False}
            }
        }
    }
    config["token"] = jwt.encode(config, JWT_SECRET, algorithm="HS256")
    config_json = json.dumps(config).replace("<", "\\u003c")

    return f'''
    <html><head><meta charset="utf-8"><title>{html.escape(item.name)} - Euro-Office</title>
    <script type="text/javascript" src="/ds-vpath/web-apps/apps/api/documents/api.js"></script>
    <style>body,html{{margin:0;padding:0;height:100%;overflow:hidden;font-family:sans-serif;}}
    .top-office-bar{{height:42px;background:#0f172a;color:#fff;display:flex;justify-content:space-between;align-items:center;padding:0 16px;font-size:13px;}}
    .top-office-bar a{{color:#38bdf8;text-decoration:none;font-weight:700;}}</style>
    </head>
    <body>
        <div class="top-office-bar">
            <span>📄 <b>{html.escape(item.name)}</b> (Gemeinsame Live-Bearbeitung)</span>
            <a href="{back_url}">⬅ Zurück zur {cloud_name}</a>
        </div>
        <div id="placeholder" style="height:calc(100vh - 42px);"></div>
        <script>
            var cfg = {config_json};
            cfg.events = {{ "onRequestClose": function() {{ window.location.href = "{back_url}"; }} }};
            if (window.DocsAPI) {{
                new DocsAPI.DocEditor("placeholder", cfg);
            }} else {{
                document.getElementById("placeholder").textContent = "Euro-Office ist gerade nicht erreichbar.";
            }}
        </script>
    </body></html>'''

@app.post("/cloud/callback/{item_id}")
def cloud_office_callback(item_id: int, request: Request, data: dict, db: Session = Depends(get_db)):
    if AGENCY_MODE and not os.getenv("JWT_SECRET"):
        return JSONResponse({"error": 1}, status_code=403)
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        signed = jwt.decode(token if scheme.lower() == "bearer" else "", JWT_SECRET, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return JSONResponse({"error": 1}, status_code=403)
    payload = signed.get("payload", signed)
    if not isinstance(payload, dict) or any(payload.get(key) != data.get(key) for key in ("status", "key", "url")):
        return JSONResponse({"error": 1}, status_code=403)
    if data.get("status") not in (2, 6):
        return JSONResponse({"error": 0})
    key = data.get("key")
    item = db.get(CloudItem, item_id)
    url = data.get("url")
    if (not item or item.is_folder or item.name.rsplit(".", 1)[-1].lower() not in OFFICE_EDIT_EXT
            or not isinstance(key, str) or not key.startswith(f"gpc_cloud_{item_id}_")
            or not isinstance(url, str)):
        return JSONResponse({"error": 1})
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return JSONResponse({"error": 1})
    cache_path = parts.path.removeprefix("/ds-vpath")
    decoded_path = urllib.parse.unquote(cache_path)
    if (not decoded_path.startswith("/cache/files/") or "\\" in decoded_path
            or any(part in (".", "..") for part in decoded_path.split("/"))):
        return JSONResponse({"error": 1})
    internal_url = urllib.parse.urlunsplit(("http", "eurooffice", cache_path, parts.query, ""))
    dest = os.path.join(CLOUD_DIR, f"{item.id}_{item.name}")
    temporary = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), CloudOfficeNoRedirect())
        with opener.open(internal_url, timeout=30) as download:
            with tempfile.NamedTemporaryFile(dir=CLOUD_DIR, delete=False) as output:
                temporary = output.name
                shutil.copyfileobj(download, output)
        item.file_size = os.path.getsize(temporary)
        os.replace(temporary, dest)
        db.commit()
    except OSError:
        return JSONResponse({"error": 1})
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return JSONResponse({"error": 0})


class CloudOfficeNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def cloud_find_share(db, token):
    share = db.get(CloudShare, token)
    if share:
        item = db.get(CloudItem, share.item_id)
        folder_sharer = db.get(User, share.creator_id) if item and item.is_folder else None
        if item and item.is_folder and not user_has_cloud_access(item, folder_sharer):
            return None, share, None
        return item, share, folder_sharer
    return db.query(CloudItem).filter_by(share_token=token).first(), None, None


def cloud_share_target(db, item, sub_id, folder_sharer):
    if item.is_folder:
        target = db.query(CloudItem).filter_by(id=sub_id, parent_id=item.id, is_folder=False).first() if sub_id else None
        if target and folder_sharer and not user_has_cloud_access(target, folder_sharer):
            return None
        return target
    return item if sub_id is None else None


@app.get("/cloud/share/{token}", response_class=HTMLResponse)
def cloud_public_share(token: str, request: Request, db: Session = Depends(get_db), sub_id: Optional[int] = None):
    item, share, folder_sharer = cloud_find_share(db, token)
    if not item:
        return HTMLResponse("<h3>❌ Ungültiger oder abgelaufener Freigabelink</h3>", status_code=404)
    if AGENCY_MODE or share:
        view_only = bool(share and share.view_only)
        if item.is_folder and sub_id is None:
            entries = db.query(CloudItem).filter_by(parent_id=item.id, is_folder=False).order_by(CloudItem.name).all()
            if folder_sharer:
                entries = [entry for entry in entries if user_has_cloud_access(entry, folder_sharer)]
            content = render_sal_share(item, token, view_only, entries=entries)
        else:
            target = cloud_share_target(db, item, sub_id, folder_sharer)
            if not target:
                return HTMLResponse("Datei nicht gefunden", status_code=404)
            content = render_sal_share(item, token, view_only, target=target)
        return HTMLResponse(content, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        })
    if item.is_folder:
        sub_items = db.query(CloudItem).filter_by(parent_id=item.id).order_by(CloudItem.name.asc()).all()
        li = "".join([f"<li style='margin-bottom:8px;'>📄 <b>{html.escape(s.name)}</b> ({round((s.file_size or 0)/1024, 1)} KB) – <a href='/cloud/share_download/{token}?sub_id={s.id}'>⬇ Herunterladen</a></li>" for s in sub_items if not s.is_folder])
        return f'''
        <html><head><meta charset="utf-8"><title>Ordner-Freigabe: {html.escape(item.name)}</title>{STYLE}</head>
        <body style="padding:40px;max-width:750px;margin:0 auto;background:#0f172a;">
            <div class="card">
                <h2>📁 Freigegebener Ordner: {html.escape(item.name)}</h2>
                <p style="color:#64748b;font-size:13px;">Freigegeben von: <b>{html.escape(item.owner)}</b></p>
                <ul>{li or '<li>Keine Dateien in diesem Ordner.</li>'}</ul>
            </div>
        </body></html>'''
    size_kb = round((item.file_size or 0) / 1024, 1)
    return f'''
    <html><head><meta charset="utf-8"><title>Datei-Freigabe: {html.escape(item.name)}</title>{STYLE}</head>
    <body style="display:flex;justify-content:center;align-items:center;height:100vh;background:#0f172a;">
        <div class="card" style="width:440px;text-align:center;padding:30px;">
            <h2>📁 GPC Mini-Cloud Freigabe</h2>
            <div style="background:#f8fafc;padding:16px;border-radius:8px;border:1px solid #cbd5e1;margin:18px 0;">
                <b style="font-size:16px;">📄 {html.escape(item.name)}</b><br>
                <span style="font-size:12px;color:#64748b;">Größe: {size_kb} KB | Freigegeben von: {html.escape(item.owner)}</span>
            </div>
            <a href="/cloud/share_download/{token}" class="btn btn-success" style="font-size:14px;padding:10px 22px;justify-content:center;">⬇ Datei herunterladen</a>
        </div>
    </body></html>'''

@app.get("/cloud/share_download/{token}")
def cloud_public_share_download(token: str, sub_id: Optional[int] = None, db: Session = Depends(get_db)):
    item, share, folder_sharer = cloud_find_share(db, token)
    if not item:
        return HTMLResponse("Nicht gefunden", status_code=404)
    if share and share.view_only:
        return HTMLResponse("Diese Freigabe erlaubt nur die Wiedergabe.", status_code=403)
    target = cloud_share_target(db, item, sub_id, folder_sharer)
    if target and not target.is_folder:
        p = os.path.join(CLOUD_DIR, f"{target.id}_{target.name}")
        if os.path.exists(p):
            return FileResponse(p, filename=target.name)
    return HTMLResponse("Datei nicht gefunden", status_code=404)


@app.api_route("/cloud/share_stream/{token}", methods=["GET", "HEAD"])
def cloud_public_share_stream(token: str, sub_id: Optional[int] = None, db: Session = Depends(get_db)):
    item, _, folder_sharer = cloud_find_share(db, token)
    target = cloud_share_target(db, item, sub_id, folder_sharer) if item else None
    media_type = media_content_type(target.name) if target else ""
    if not media_type:
        raise HTTPException(404, "Keine abspielbare Datei gefunden.")
    path = os.path.join(CLOUD_DIR, f"{target.id}_{target.name}")
    if not os.path.isfile(path):
        raise HTTPException(404, "Datei nicht gefunden.")
    return FileResponse(path, media_type=media_type, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline",
    })


# --- CAMERA SYSTEM ROUTEN (V8.1) ---
@app.post("/admin/cams/add_group")
def admin_cams_add_group(new_group: str = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin" and new_group.strip():
        groups = get_cam_groups(db, Setting)
        g_clean = new_group.strip()
        if g_clean not in groups:
            groups.append(g_clean)
            s = db.query(Setting).filter_by(key="cam_groups").first()
            if not s:
                db.add(Setting(key="cam_groups", value=",".join(groups)))
            else:
                s.value = ",".join(groups)
            db.commit()
    return RedirectResponse("/?tab=admin&sec=cameras&msg=Kamera-Gruppe+hinzugefuegt", status_code=302)

@app.post("/admin/cams/delete_group")
def admin_cams_delete_group(group_name: str = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin":
        groups = [g for g in get_cam_groups(db, Setting) if g != group_name.strip()]
        s = db.query(Setting).filter_by(key="cam_groups").first()
        if s:
            s.value = ",".join(groups)
            db.commit()
    return RedirectResponse("/?tab=admin&sec=cameras&msg=Kamera-Gruppe+entfernt", status_code=302)

@app.post("/admin/cams/add")
def admin_cams_add(
    name: str = Form(...),
    group_name: str = Form(...),
    rtsp_url: str = Form(...),
    stream_url: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if user and user.role == "admin" and name.strip():
        db.add(Camera(
            name=name.strip(),
            group_name=group_name.strip(),
            rtsp_url=rtsp_url.strip(),
            stream_url=stream_url.strip(),
            is_active=True
        ))
        db.commit()
    return RedirectResponse("/?tab=admin&sec=cameras&msg=Kamera+hinzugefuegt", status_code=302)

@app.post("/admin/cams/update")
def admin_cams_update(
    cam_id: int = Form(...),
    name: str = Form(...),
    group_name: str = Form(...),
    rtsp_url: str = Form(""),
    stream_url: str = Form(""),
    request: Request = None,
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if user and user.role == "admin":
        c = db.query(Camera).filter_by(id=cam_id).first()
        if c:
            c.name = name.strip()
            c.group_name = group_name.strip()
            c.rtsp_url = rtsp_url.strip()
            c.stream_url = stream_url.strip()
            db.commit()
    return RedirectResponse("/?tab=admin&sec=cameras&msg=Kamera+aktualisiert", status_code=302)

@app.post("/admin/cams/delete")
def admin_cams_delete(cam_id: int = Form(...), request: Request = None, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user and user.role == "admin":
        c = db.query(Camera).filter_by(id=cam_id).first()
        if c:
            db.delete(c)
            db.commit()
    return RedirectResponse("/?tab=admin&sec=cameras&msg=Kamera+geloescht", status_code=302)


# --- PLUGIN-VERWALTUNG, RTSP-KAMERAS & BRANDING (AUSGELAGERTE MODULE) ---
register_plugin_routes(app, get_db, get_current_user, Setting)
register_rtsp_camera_routes(app, get_db, get_current_user, Camera)
register_branding_and_media_routes(
    app,
    get_db,
    get_current_user,
    Setting,
    None,
    ChatMessage,
    UPLOADS_DIR,
    CHAT_MEDIA_DIR,
)


from modules.store import register_store
render_store_management = register_store(app, Base, get_db, get_current_user, Shop, None, hash_pw, verify_pw, SECRET_SALT)
if AGENCY_MODE:
    from modules.agency_social_login import register_social_login

    render_social_login, render_social_admin, render_social_account, delete_social_identities = register_social_login(
        app, Base, get_db, get_current_user, User, Setting, verify_pw, set_session_cookie, login_redirect_path, SECRET_SALT,
    )
    app.add_api_route("/agency/login", login, methods=["POST"], include_in_schema=False)
render_sso_portal = None
if AGENCY_MODE:
    from modules.sal_sso_portal import install_sso_portal

    render_sso_portal = install_sso_portal(
        app,
        get_db,
        User,
        Setting,
        get_current_user,
        verify_pw,
        hash_pw,
        set_session_cookie,
        delete_session_cookie,
        valid_sso_return_path,
        platform_primary_domains,
        render_social_login,
        PROFILE_IMAGES_DIR,
        MAX_PROFILE_IMAGE_BYTES,
        SECRET_SALT,
    )
render_agency_sidebar = install_agency(app, Base, get_db, get_current_user, set_session_cookie, UPLOADS_DIR, AGENCY_MODE, render_layout, User, Camera)

def _sal_inject_account_chrome_middleware():
    from starlette.middleware.base import BaseHTTPMiddleware

    class _AccountChromeMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            resp = await call_next(request)
            ctype = resp.headers.get("content-type", "")
            if resp.status_code == 200 and "text/html" in ctype:
                body_bytes = b"".join([chunk async for chunk in resp.body_iterator])
                html_str = body_bytes.decode("utf-8", errors="replace")
                if 'class="site-nav' in html_str and "data-sal-acct-wrap" not in html_str:
                    db = SessionLocal()
                    try:
                        from modules.artist_website_ext.account_menu import (
                            ACCOUNT_MENU_CSS,
                            build_account_modal_html,
                            build_header_account_html,
                            get_active_site_session,
                            is_account_menu_enabled,
                        )
                        path = request.url.path or "/"
                        slug = path[2:].split("/", 1)[0].strip() if path.startswith("/@") else ""
                        artist_id = 0
                        root = ""
                        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].split(":")[0].strip().lower()
                        if slug:
                            row = db.execute(
                                text("SELECT w.artist_id, w.primary_domain FROM agency_artist_websites w WHERE lower(w.slug) = lower(:s) AND w.published = TRUE LIMIT 1"),
                                {"s": slug},
                            ).fetchone()
                            if row:
                                artist_id = int(row[0])
                                pdom = (str(row[1] or "")).strip().lower()
                                root = "" if (pdom and host == pdom) else f"/@{slug}"
                        if not artist_id and host:
                            row = db.execute(
                                text("SELECT artist_id, slug, primary_domain FROM agency_artist_websites WHERE published = TRUE AND (lower(primary_domain) = :h OR lower(alias_domains) LIKE :pat) LIMIT 1"),
                                {"h": host, "pat": f"%{host}%"},
                            ).fetchone()
                            if row:
                                artist_id = int(row[0])
                                root = ""
                        enabled, _ = is_account_menu_enabled(db, artist_id) if artist_id else (False, False)
                        if enabled and artist_id:
                            p_user = get_current_user(request, db)
                            sess = get_active_site_session(db, request, portal_user=p_user)
                            cur_u = str(request.url)
                            hdr_html = build_header_account_html(db, artist_id, root, sess, current_url=cur_u)
                            mod_html = build_account_modal_html(db, artist_id, root, current_url=cur_u)
                            if "</style>" in html_str:
                                html_str = html_str.replace("</style>", ACCOUNT_MENU_CSS + "</style>", 1)
                            if "</nav></header>" in html_str:
                                html_str = html_str.replace("</nav></header>", "</nav>" + hdr_html + "</header>", 1)
                            if "</body>" in html_str:
                                html_str = html_str.replace("</body>", mod_html + "</body>", 1)
                    except Exception:
                        pass
                    finally:
                        db.close()
                new_bytes = html_str.encode("utf-8")
                headers = dict(resp.headers)
                headers.pop("content-length", None)
                return Response(content=new_bytes, status_code=resp.status_code, headers=headers, media_type="text/html")
            return resp

    app.add_middleware(_AccountChromeMiddleware)

_sal_inject_account_chrome_middleware()

from modules.storage_compression import install_agency_storage_routes, resume_pending_agency_jobs

AGENCY_STORAGE_ROOTS = {
    "uploads": Path(UPLOADS_DIR),
    "cloud": Path(CLOUD_DIR),
    "chat_media": Path(CHAT_MEDIA_DIR),
    "backups": Path("/app/backups"),
    "certs": Path(CERTS_DIR),
}
install_agency_storage_routes(app, SessionLocal, get_current_user, AGENCY_STORAGE_ROOTS)

from modules.agency_seo import install_agency_seo

AGENCY_SEO_HANDLE = install_agency_seo(app, SessionLocal, Setting, get_current_user)

if AGENCY_MODE:
    from modules.agency_demo import install_agency_demo

    def _demo_portal_page(db, user, tab, title, body, notice=""):
        alert = f'<div class="alert" role="status">{html.escape(notice)}</div>' if notice else ""
        subnav = build_admin_subnav_html(user, db, "demo")
        card = f'<div class="card"><h1>{html.escape(title)}</h1>{body}</div>'
        content = f'<div class="agency-content">{alert}<div class="admin-workspace">{subnav}<div class="admin-content">{card}</div></div></div>'
        return HTMLResponse(render_layout(user, db, "admin", content), headers={"Cache-Control": "no-store"})

    install_agency_demo(
        app=app,
        SessionLocal=SessionLocal,
        get_db=get_db,
        current_user=get_current_user,
        portal_page=_demo_portal_page,
        User=User,
        Setting=Setting,
        hash_pw=hash_pw,
        uploads_dir=UPLOADS_DIR,
        secret_salt=SECRET_SALT,
        Artist=None,
    )

    from modules.agency_demo import is_primary_admin as _demo_is_primary_admin
    from modules.sal_license_client import install_license_client, read_suite_version
    from modules.sal_news_hub import install_news_hub

    install_news_hub(app=app, Base=Base, engine=engine, get_db=get_db, Setting=Setting)

    install_license_client(
        app=app,
        SessionLocal=SessionLocal,
        get_db=get_db,
        current_user=get_current_user,
        portal_page=_demo_portal_page,
        Setting=Setting,
        is_primary_admin_fn=_demo_is_primary_admin,
        app_version=read_suite_version(),
    )

    try:
        from modules.sal_license_server import install_license_server

        install_license_server(
            app=app,
            Base=Base,
            engine=engine,
            get_db=get_db,
            current_user=get_current_user,
            portal_page=_demo_portal_page,
            Setting=Setting,
            is_primary_admin_fn=_demo_is_primary_admin,
        )
    except ImportError:
        pass


@app.on_event("startup")
def _start_agency_storage_worker() -> None:
    try:
        resume_pending_agency_jobs(SessionLocal, AGENCY_STORAGE_ROOTS)
    except Exception:
        pass

