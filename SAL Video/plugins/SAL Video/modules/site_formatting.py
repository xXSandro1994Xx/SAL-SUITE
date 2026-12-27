"""Datumsformatierung & anpassbare Rechtstexte (AGB, Datenschutzerklärung, Impressum) für SAL Videos."""
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

DATE_FORMAT_OPTIONS: List[Tuple[str, str]] = [
    ("de_dot", "Deutsch mit führender Null (z. B. 06.09.2026)"),
    ("de_short", "Deutsch ohne führende Null (z. B. 6.9.2026)"),
    ("de_long", "Deutsch ausgeschrieben (z. B. 6. September 2026)"),
    ("de_weekday_long", "Deutsch mit Wochentag (z. B. Sonntag, 6. September 2026)"),
    ("us_slash", "US-Amerikanisch (z. B. 09/06/2026)"),
    ("us_long", "US-Amerikanisch ausgeschrieben (z. B. September 6, 2026)"),
    ("iso", "ISO-Standard (z. B. 2026-09-06)"),
]
VALID_DATE_FORMATS = {k for k, _ in DATE_FORMAT_OPTIONS}

_DE_MONTHS = (
    "",
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)
_EN_MONTHS = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DE_WEEKDAYS = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)

LEGAL_PAGES: Dict[str, Dict[str, str]] = {
    "impressum": {
        "setting_key": "legal_imprint",
        "title": "Impressum",
        "default": "## Impressum\n\nDieses Impressum kann im Admin CP unter **Allgemeine Einstellungen → Rechtliches** angepasst werden.",
    },
    "datenschutz": {
        "setting_key": "legal_privacy",
        "title": "Datenschutzerklärung",
        "default": "## Datenschutzerklärung\n\nDiese Datenschutzerklärung kann im Admin CP unter **Allgemeine Einstellungen → Rechtliches** angepasst werden.",
    },
    "agb": {
        "setting_key": "legal_terms",
        "title": "AGB (Allgemeine Geschäftsbedingungen)",
        "default": "## Allgemeine Geschäftsbedingungen (AGB)\n\nDiese AGB können im Admin CP unter **Allgemeine Einstellungen → Rechtliches** angepasst werden.",
    },
}


def normalize_date_format(fmt: Optional[str]) -> str:
    clean = (fmt or "de_dot").strip().lower()
    return clean if clean in VALID_DATE_FORMATS else "de_dot"


def _parse_datetime(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw))
        except (ValueError, OSError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    cand = text.replace("Z", "+00:00").replace("T", " ")
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(cand[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def format_date_value(raw: Any, fmt_key: str = "de_dot", include_time: bool = False) -> str:
    dt = _parse_datetime(raw)
    if dt is None:
        return str(raw or "")[:16]
    key = normalize_date_format(fmt_key)
    d, m, y = dt.day, dt.month, dt.year
    if key == "de_dot":
        base = f"{d:02d}.{m:02d}.{y:04d}"
    elif key == "de_short":
        base = f"{d}.{m}.{y:04d}"
    elif key == "de_long":
        base = f"{d}. {_DE_MONTHS[m]} {y:04d}"
    elif key == "de_weekday_long":
        base = f"{_DE_WEEKDAYS[dt.weekday()]}, {d}. {_DE_MONTHS[m]} {y:04d}"
    elif key == "us_slash":
        base = f"{m:02d}/{d:02d}/{y:04d}"
    elif key == "us_long":
        base = f"{_EN_MONTHS[m]} {d}, {y:04d}"
    else:
        base = f"{y:04d}-{m:02d}-{d:02d}"
    if include_time:
        if key in ("us_slash", "us_long"):
            hr = dt.hour % 12 or 12
            ampm = "AM" if dt.hour < 12 else "PM"
            return f"{base}, {hr}:{dt.minute:02d} {ampm}"
        return f"{base}, {dt.hour:02d}:{dt.minute:02d}"
    return base


def get_configured_date_format(db_or_factory=None) -> str:
    try:
        from modules.cache_layer import settings_cache

        def _load():
            if db_or_factory is None:
                return {}
            if callable(db_or_factory):
                with db_or_factory() as conn:
                    return {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM video_settings")}
            return {r["key"]: r["value"] for r in db_or_factory.execute("SELECT key,value FROM video_settings")}

        if db_or_factory is not None:
            st = settings_cache.get_or_set("video_settings", 15.0, _load)
            return normalize_date_format(st.get("date_format"))
        cached = settings_cache.get("video_settings")
        if isinstance(cached, dict):
            return normalize_date_format(cached.get("date_format"))
    except Exception:
        pass
    return "de_dot"
