import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import smtplib
import ssl
import threading
import time
from collections import deque
from dataclasses import dataclass
from email.errors import HeaderDefect, HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
from urllib.parse import parse_qs, urlsplit

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect


DEFAULT_ARTIST_CONTACT_EMAIL = "admin@example.local"
TOKEN_LIFETIME = 2 * 60 * 60
MAX_FORM_BYTES = 64 * 1024
RATE_WINDOW = 10 * 60
_token_key = os.environ.get("SECRET_SALT", "").encode() or secrets.token_bytes(32)
_submission_lock = threading.Lock()
_submissions = deque()
_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContactResult:
    status_code: int
    message: str


@dataclass(frozen=True)
class SMTPSettings:
    host: str
    port: int
    security: str
    sender: Address
    username: str
    password: str
    tls_verify: bool = True


def _signature(artist_key: str, value: str) -> str:
    payload = f"artist-contact:{artist_key}\n{value}".encode()
    return hmac.new(_token_key, payload, hashlib.sha256).hexdigest()


def artist_contact_fields(artist_key: str) -> str:
    value = f"{int(time.time())}.{secrets.token_hex(16)}"
    token = f"{value}.{_signature(artist_key, value)}"
    return f"""
    <label>Name<input name="name" maxlength="120" autocomplete="name" required></label>
    <label>E-Mail<input name="email" type="email" maxlength="254" autocomplete="email" required></label>
    <label>Betreff<input name="subject" maxlength="160" required></label>
    <label>Nachricht<textarea name="message" maxlength="4000" rows="6" required></textarea></label>
    <input type="hidden" name="contact_token" value="{escape(token, quote=True)}">
    <div hidden aria-hidden="true">
        <label>Website<input name="website" tabindex="-1" autocomplete="off"></label>
    </div>
    """


def _valid_token(artist_key: str, token: str) -> bool:
    try:
        value, signature = token.rsplit(".", 1)
        issued_at, nonce = value.split(".")
        age = int(time.time()) - int(issued_at)
    except ValueError:
        return False
    return (
        len(nonce) == 32 and 0 <= age <= TOKEN_LIFETIME and
        hmac.compare_digest(signature.encode(), _signature(artist_key, value).encode())
    )


def _same_origin(request: Request):
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        return False
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        # The signed form token is still required, including when a no-referrer
        # policy makes the browser omit the origin.
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return (
        parsed.scheme == request.url.scheme and
        parsed.netloc.lower() == request.headers.get("host", "").lower()
    )


def _client_key(request: Request) -> str:
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host)
        if address.is_loopback:
            forwarded = request.headers.get("x-real-ip", "")
            if forwarded:
                return str(ipaddress.ip_address(forwarded))
        return str(address)
    except ValueError:
        return host


def _reserve_submission(artist_key: str, client_key: str, token: str) -> ContactResult | None:
    current = time.monotonic()
    with _submission_lock:
        while _submissions and current - _submissions[0][0] >= RATE_WINDOW:
            _submissions.popleft()
        if any(previous == token for _, _, _, previous in _submissions):
            return ContactResult(409, "Dieses Formular wurde bereits abgeschickt. Für eine neue Nachricht die Seite neu laden.")
        artist_count = sum(key == artist_key for _, key, _, _ in _submissions)
        client_count = sum(client == client_key for _, _, client, _ in _submissions)
        if len(_submissions) >= 60 or artist_count >= 15 or client_count >= 5:
            return ContactResult(429, "Zu viele Anfragen. Bitte einige Minuten warten und es erneut versuchen.")
        _submissions.append((current, artist_key, client_key, token))
        return None


def _mailbox(value: str) -> Address:
    if not value or len(value) > 254 or any(ord(char) < 32 for char in value):
        raise ValueError("Invalid email address")
    try:
        address = Address(addr_spec=value)
    except (ValueError, IndexError, HeaderDefect, HeaderParseError):
        raise ValueError("Invalid email address") from None
    if not address.username or not address.domain:
        raise ValueError("Invalid email address")
    return address


def _smtp_settings() -> SMTPSettings | None:
    host = os.environ.get("SAL_SMTP_HOST", "").strip()
    sender = os.environ.get("SAL_SMTP_FROM", "").strip()
    if not host or not sender:
        return None
    security = os.environ.get("SAL_SMTP_SECURITY", "starttls").strip().lower()
    if security not in {"starttls", "ssl", "plain"}:
        raise ValueError("Invalid SMTP security mode")
    port = int(os.environ.get("SAL_SMTP_PORT") or {"starttls": 587, "ssl": 465, "plain": 25}[security])
    if not 1 <= port <= 65535:
        raise ValueError("Invalid SMTP port")
    username = os.environ.get("SAL_SMTP_USERNAME", "")
    password = os.environ.get("SAL_SMTP_PASSWORD", "")
    if bool(username) != bool(password):
        raise ValueError("Incomplete SMTP credentials")
    return SMTPSettings(host, port, security, _mailbox(sender), username, password)


def _deliver(settings: SMTPSettings, recipient: Address, reply_to: Address, name: str,
             artist_name: str, subject: str, text: str):
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = recipient
    message["Reply-To"] = reply_to
    message["Subject"] = f"Kontaktanfrage: {subject}"
    message.set_content(f"Kontaktanfrage für {artist_name}\n\nName: {name}\nE-Mail: {reply_to.addr_spec}\n\n{text}")
    if settings.security == "plain":
        context = None
    elif settings.tls_verify:
        context = ssl.create_default_context()
    else:
        context = ssl._create_unverified_context()
    if settings.security == "ssl":
        client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=12, context=context)
    else:
        client = smtplib.SMTP(settings.host, settings.port, timeout=12)
    try:
        if settings.security == "starttls":
            client.starttls(context=context)
        if settings.username:
            client.login(settings.username, settings.password)
        refused = client.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
    finally:
        # QUIT failure after an accepted DATA response should not cause a retry.
        try:
            client.quit()
        except (OSError, smtplib.SMTPException):
            client.close()


def send_test_artist_email(settings: SMTPSettings, recipient_addr: str, artist_name: str):
    dest = _mailbox(recipient_addr.strip())
    _deliver(
        settings,
        dest,
        settings.sender,
        "SAL Agency System",
        artist_name,
        f"Test-E-Mail für {artist_name}",
        f"Diese Test-E-Mail bestätigt, dass der Mail-Server für die Künstlerwebsite von {artist_name} korrekt eingerichtet ist.",
    )


async def send_artist_contact(request: Request, *, artist_key: str, artist_name: str,
                              recipient: str | None = None,
                              smtp_override: SMTPSettings | None = None) -> ContactResult:
    if not _same_origin(request):
        return ContactResult(403, "Bitte das Formular auf der Künstlerseite öffnen und erneut absenden.")
    if request.headers.get("content-type", "").partition(";")[0] != "application/x-www-form-urlencoded":
        return ContactResult(415, "Das Kontaktformular konnte nicht gelesen werden.")

    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_FORM_BYTES:
                return ContactResult(413, "Die Nachricht ist zu lang.")
            body.extend(chunk)
        fields = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=8)
    except (ValueError, ClientDisconnect):
        return ContactResult(400, "Das Kontaktformular konnte nicht gelesen werden.")
    if any(len(values) != 1 for values in fields.values()):
        return ContactResult(400, "Das Kontaktformular konnte nicht gelesen werden.")

    def field(name):
        return fields.get(name, [""])[0].strip()

    token = field("contact_token")
    if field("website") or not _valid_token(artist_key, token):
        return ContactResult(422, "Bitte die Künstlerseite neu laden und das Kontaktformular erneut ausfüllen.")
    name, subject, text = field("name"), field("subject"), field("message")
    if not (1 <= len(name) <= 120 and 1 <= len(subject) <= 160 and 1 <= len(text) <= 4000):
        return ContactResult(422, "Bitte Name, Betreff und Nachricht vollständig ausfüllen.")
    if any(ord(char) < 32 for char in name + subject) or "\0" in text:
        return ContactResult(422, "Name, Betreff oder Nachricht enthalten ungültige Zeichen.")
    try:
        reply_to = _mailbox(field("email"))
    except ValueError:
        return ContactResult(422, "Bitte eine gültige E-Mail-Adresse eingeben.")
    try:
        settings = smtp_override if smtp_override is not None else _smtp_settings()
        destination = _mailbox((recipient or "").strip() or DEFAULT_ARTIST_CONTACT_EMAIL)
    except ValueError:
        return ContactResult(503, "Das Kontaktformular ist derzeit nicht verfügbar.")
    if not settings:
        return ContactResult(503, "Das Kontaktformular ist derzeit nicht verfügbar.")
    failure = _reserve_submission(artist_key, _client_key(request), token)
    if failure:
        return failure
    try:
        await run_in_threadpool(_deliver, settings, destination, reply_to, name, artist_name, subject, text)
    except (OSError, ValueError, smtplib.SMTPException) as error:
        _logger.warning("Artist contact mail failed (%s)", type(error).__name__)
        return ContactResult(503, "Die Nachricht konnte gerade nicht versendet werden. Bitte später erneut versuchen.")
    return ContactResult(200, "Vielen Dank. Deine Nachricht wurde versendet.")
