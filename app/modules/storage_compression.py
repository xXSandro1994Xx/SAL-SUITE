"""Speicherplanung, Medien-Komprimierung, Duplikat-Verknüpfung (Hardlinks) & Docker-Stack-Bereinigung für SAL Agency."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

logger = logging.getLogger(__name__)

AGENCY_MEDIA_PRESETS: Dict[str, Dict[str, Any]] = {
    "balanced": {
        "label": "Ausgewogen (Video 1080p H.264 · Audio 160k · Bild 1920px · Empfohlen)",
        "video_max_height": 1080,
        "video_crf": "24",
        "video_preset": "fast",
        "audio_bitrate": "160k",
        "image_max_dim": 1920,
        "image_quality": 82,
        "description": "Format-erhaltend (Links bleiben 100 % gültig), spart meist 35–70 % Speicher.",
    },
    "space_saver": {
        "label": "Speicher-Sparmodus (Video 720p H.264 · Audio 128k · Bild 1440px)",
        "video_max_height": 720,
        "video_crf": "27",
        "video_preset": "fast",
        "audio_bitrate": "128k",
        "image_max_dim": 1440,
        "image_quality": 76,
        "description": "Starke Verkleinerung für große Uploads, Cloud-Dateien und Archive.",
    },
    "high_quality": {
        "label": "Hohe Qualität (Video 1080p CRF 21 · Audio 192k · Bild 2400px)",
        "video_max_height": 1080,
        "video_crf": "21",
        "video_preset": "medium",
        "audio_bitrate": "192k",
        "image_max_dim": 2400,
        "image_quality": 88,
        "description": "Nahezu verlustfreie Optimierung für Künstler-Releases und Presse-Assets.",
    },
}

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".aac"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# Strictly protected paths that may NEVER be deleted by the Docker Stack Cleaner
PROTECTED_TOP_NAMES = {
    ".git",
    ".env",
    ".env.example",
    ".env.shirtee.local",
    ".gitignore",
    "compose.yaml",
    "compose.yml",
    "compose.agency.yml",
    "compose.agency.yaml",
    "Dockerfile",
    "requirements.txt",
    "data",
    "app",
    "SAL Chat",
    "SAL Mail",
    "SAL Music",
    "SAL Social",
    "SAL Video",
    "calendar-service",
    "spam-config",
    "app-downloads",
    "docs",
    "tests",
    "README.md",
    "README.txt",
    "CHANGELOG.md",
    "ROADMAP.md",
    "roadmap.md",
}

BACKUP_SUFFIXES = (".bak", ".orig", ".old", ".backup", ".sip-backup", ".swp", ".swo", "~")
BACKUP_PATTERNS = (
    re.compile(r"\.bak(\.[A-Za-z0-9_-]+)?$", re.IGNORECASE),
    re.compile(r"[-.]backup(\.[A-Za-z0-9_-]+)?$", re.IGNORECASE),
    re.compile(r"\.(orig|old|swp|swo)$", re.IGNORECASE),
)
TEMP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "="}
TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".crdownload")
CACHE_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache"}
VENV_DIR_NAMES = {".venv", "venv"}

_job_queue: "queue.Queue[str]" = queue.Queue()
_worker_lock = threading.Lock()
_worker_started = False
_proc_lock = threading.Lock()
_active_proc: Optional[subprocess.Popen] = None
_cancel_active_event = threading.Event()
_schedule_wakeup_event = threading.Event()
_force_run_now_event = threading.Event()
_live_progress: Dict[str, Any] = {}
_last_nightly_sweep_day: str = ""
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def format_bytes(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes or 0)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024.0 or unit == "TiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} TiB"


def _parse_hhmm(value: str, fallback: str) -> str:
    raw = (value or "").strip()
    return raw if _HHMM_RE.match(raw) else fallback


def is_within_compression_window(
    window_start: str,
    window_end: str,
    now_dt: Optional[dt.datetime] = None,
) -> bool:
    start_s = _parse_hhmm(window_start, "00:00")
    end_s = _parse_hhmm(window_end, "06:00")
    if start_s == end_s:
        return True
    now = now_dt or dt.datetime.now()
    cur_min = now.hour * 60 + now.minute
    sh, sm = (int(x) for x in start_s.split(":"))
    eh, em = (int(x) for x in end_s.split(":"))
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def resolve_preset_key(preset_key: str) -> str:
    key = (preset_key or "").strip()
    return key if key in AGENCY_MEDIA_PRESETS else "balanced"


def _worker_threads_limit(configured_threads: int = 0) -> int:
    if configured_threads in (1, 2, 3, 4):
        return int(configured_threads)
    cores = os.cpu_count() or 2
    return 1 if cores <= 4 else max(1, min(4, cores // 2))


def _nice_preexec() -> None:
    if os.name == "posix":
        try:
            os.nice(19)
        except OSError:
            pass


def get_live_progress() -> Dict[str, Any]:
    with _proc_lock:
        return dict(_live_progress)


def resolve_stack_root() -> Optional[Path]:
    """Ermittelt das Docker-Stack-Stammverzeichnis (z. B. /stack-root oder Projekt-Root)."""
    env_root = (os.getenv("SAL_STACK_ROOT") or "").strip()
    candidates: List[Path] = []
    if env_root:
        candidates.append(Path(env_root))
    candidates.extend(
        [
            Path("/stack-root"),
            Path(__file__).resolve().parents[2],  # workspace root when running locally
            Path("/app"),
        ]
    )
    for cand in candidates:
        try:
            if cand.exists() and cand.is_dir():
                if (cand / "compose.yaml").exists() or (cand / "compose.agency.yml").exists():
                    return cand.resolve()
        except OSError:
            continue
    for cand in candidates:
        try:
            if cand.exists() and cand.is_dir():
                return cand.resolve()
        except OSError:
            continue
    return None


def ensure_agency_storage_tables(db) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS agency_compression_jobs (
                id VARCHAR(64) PRIMARY KEY,
                scope VARCHAR(32) NOT NULL DEFAULT '',
                rel_path TEXT NOT NULL DEFAULT '',
                media_kind VARCHAR(16) NOT NULL DEFAULT '',
                preset VARCHAR(40) NOT NULL DEFAULT 'balanced',
                status VARCHAR(32) NOT NULL DEFAULT 'queued',
                original_bytes BIGINT NOT NULL DEFAULT 0,
                compressed_bytes BIGINT NOT NULL DEFAULT 0,
                saved_bytes BIGINT NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                created_at VARCHAR(64) NOT NULL DEFAULT '',
                finished_at VARCHAR(64) NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS agency_storage_settings (
                key VARCHAR(80) PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS agency_cleanup_log (
                id VARCHAR(64) PRIMARY KEY,
                rel_path TEXT NOT NULL DEFAULT '',
                category VARCHAR(32) NOT NULL DEFAULT '',
                freed_bytes BIGINT NOT NULL DEFAULT 0,
                deleted_by VARCHAR(120) NOT NULL DEFAULT '',
                created_at VARCHAR(64) NOT NULL DEFAULT ''
            )
            """
        )
    )
    db.commit()


def _get_setting_map(db) -> Dict[str, str]:
    ensure_agency_storage_tables(db)
    rows = db.execute(text("SELECT key, value FROM agency_storage_settings")).fetchall()
    return {str(r[0]): str(r[1] or "") for r in rows}


def _set_setting(db, key: str, value: str) -> None:
    ensure_agency_storage_tables(db)
    existing = db.execute(
        text("SELECT key FROM agency_storage_settings WHERE key = :k"),
        {"k": key},
    ).fetchone()
    if existing:
        db.execute(
            text("UPDATE agency_storage_settings SET value = :v WHERE key = :k"),
            {"k": key, "v": str(value)},
        )
    else:
        db.execute(
            text("INSERT INTO agency_storage_settings (key, value) VALUES (:k, :v)"),
            {"k": key, "v": str(value)},
        )


def get_agency_storage_policy(db) -> Dict[str, Any]:
    raw = _get_setting_map(db)
    try:
        max_threads = int(raw.get("compression_max_threads") or "0")
    except ValueError:
        max_threads = 0
    if max_threads not in (0, 1, 2, 3, 4):
        max_threads = 0
    try:
        cooldown = max(0, min(60, int(raw.get("compression_cooldown_seconds") or "2")))
    except ValueError:
        cooldown = 2
    try:
        quota_gb = max(1.0, min(100000.0, float(raw.get("storage_quota_gb") or "100")))
    except ValueError:
        quota_gb = 100.0
    try:
        warn_pct = max(50, min(99, int(raw.get("storage_warn_percent") or "80")))
    except ValueError:
        warn_pct = 80
    nightly_preset = (raw.get("compression_nightly_auto_preset") or "").strip()
    if nightly_preset and nightly_preset not in AGENCY_MEDIA_PRESETS:
        nightly_preset = ""

    return {
        "storage_quota_gb": quota_gb,
        "storage_warn_percent": warn_pct,
        "compression_max_threads": max_threads,
        "compression_cooldown_seconds": cooldown,
        "compression_schedule_enabled": (raw.get("compression_schedule_enabled") or "0").strip() == "1",
        "compression_window_start": _parse_hhmm(raw.get("compression_window_start") or "00:00", "00:00"),
        "compression_window_end": _parse_hhmm(raw.get("compression_window_end") or "06:00", "06:00"),
        "compression_nightly_auto_preset": nightly_preset,
        "auto_dedup_on_nightly": (raw.get("auto_dedup_on_nightly") or "0").strip() == "1",
    }


def _file_sha256(path: Path, chunk_size: int = 262144) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dir_physical_stats(folder: Optional[Path]) -> Dict[str, int]:
    if not folder or not folder.exists():
        return {"logical_bytes": 0, "physical_bytes": 0, "files": 0, "hardlinked_saved_bytes": 0}
    logical = 0
    physical = 0
    files = 0
    seen_inodes: Set[Tuple[int, int]] = set()
    for root, _dirs, filenames in os.walk(folder):
        for fn in filenames:
            p = Path(root) / fn
            try:
                if p.is_symlink():
                    continue
                st = p.stat()
            except OSError:
                continue
            files += 1
            logical += st.st_size
            ino_key = (st.st_dev, st.st_ino)
            if st.st_ino and ino_key in seen_inodes:
                continue
            if st.st_ino:
                seen_inodes.add(ino_key)
            physical += st.st_size
    return {
        "logical_bytes": logical,
        "physical_bytes": physical,
        "files": files,
        "hardlinked_saved_bytes": max(0, logical - physical),
    }


def _dir_total_size(path: Path) -> Tuple[int, int]:
    if path.is_file() or path.is_symlink():
        try:
            return path.stat().st_size, 1
        except OSError:
            return 0, 1
    total = 0
    count = 0
    for root, _dirs, filenames in os.walk(path):
        for fn in filenames:
            try:
                total += (Path(root) / fn).stat().st_size
                count += 1
            except OSError:
                pass
    return total, count


def scan_agency_duplicates(
    storage_roots: Dict[str, Path],
    min_bytes: int = 4096,
) -> Dict[str, Any]:
    """Findet identische Dateien über alle Agency-Speicherordner auf demselben Dateisystem (Hardlink-Kandidaten)."""
    by_size: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for scope, base in storage_roots.items():
        if not base or not base.exists():
            continue
        for root, dirs, filenames in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith(".") or fn.endswith(".tmp"):
                    continue
                p = Path(root) / fn
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size < min_bytes:
                    continue
                rel = f"{scope}/{p.relative_to(base).as_posix()}"
                by_size.setdefault((st.st_dev, st.st_size), []).append(
                    {
                        "scope": scope,
                        "path": p,
                        "rel": rel,
                        "size": st.st_size,
                        "dev": st.st_dev,
                        "ino": st.st_ino,
                        "nlink": st.st_nlink,
                    }
                )

    duplicate_groups: List[Dict[str, Any]] = []
    already_linked_groups = 0
    already_linked_saved = 0
    reclaimable_bytes = 0

    for (_dev, size), items in by_size.items():
        if len(items) < 2:
            continue
        by_hash: Dict[str, List[Dict[str, Any]]] = {}
        for item in items:
            try:
                digest = _file_sha256(item["path"])
            except OSError:
                continue
            by_hash.setdefault(digest, []).append(item)
        for digest, group in by_hash.items():
            if len(group) < 2:
                continue
            unique_inodes = {g["ino"] for g in group if g["ino"]}
            if len(unique_inodes) <= 1 and unique_inodes:
                already_linked_groups += 1
                already_linked_saved += size * (len(group) - 1)
                continue
            extra_copies = max(1, len(unique_inodes) - 1) if unique_inodes else (len(group) - 1)
            savable = size * extra_copies
            reclaimable_bytes += savable
            group_sorted = sorted(group, key=lambda x: x["rel"])
            duplicate_groups.append(
                {
                    "hash": digest,
                    "short_hash": digest[:12],
                    "size": size,
                    "count": len(group_sorted),
                    "unique_inodes": len(unique_inodes),
                    "reclaimable_bytes": savable,
                    "files": [
                        {
                            "rel": g["rel"],
                            "path": str(g["path"]),
                            "scope": g["scope"],
                            "ino": g["ino"],
                        }
                        for g in group_sorted
                    ],
                }
            )

    duplicate_groups.sort(key=lambda g: g["reclaimable_bytes"], reverse=True)
    return {
        "groups": duplicate_groups,
        "group_count": len(duplicate_groups),
        "reclaimable_bytes": reclaimable_bytes,
        "already_linked_groups": already_linked_groups,
        "already_linked_saved_bytes": already_linked_saved,
    }


def _atomic_hardlink_replace(canonical: Path, duplicate: Path) -> Tuple[bool, str]:
    if canonical.resolve() == duplicate.resolve():
        return False, "Identischer Pfad"
    st_c = canonical.stat()
    st_d = duplicate.stat()
    if st_c.st_dev != st_d.st_dev:
        return False, "Unterschiedliches Dateisystem (Hardlink nicht möglich)"
    if st_c.st_ino and st_c.st_ino == st_d.st_ino:
        return False, "Bereits verknüpft"
    if st_c.st_size != st_d.st_size:
        return False, "Dateigröße weicht ab"
    tmp_link = duplicate.parent / f".dedup-{secrets.token_hex(6)}-{duplicate.name}"
    try:
        os.link(canonical, tmp_link)
        os.replace(tmp_link, duplicate)
        return True, "Verknüpft"
    except OSError as exc:
        try:
            tmp_link.unlink(missing_ok=True)
        except OSError:
            pass
        return False, str(exc)


def deduplicate_agency_files(
    storage_roots: Dict[str, Path],
    target_hash: str = "",
) -> Dict[str, Any]:
    scan = scan_agency_duplicates(storage_roots)
    linked_files = 0
    freed_bytes = 0
    errors: List[str] = []

    for group in scan["groups"]:
        if target_hash and group["hash"] != target_hash:
            continue
        files = group["files"]
        if len(files) < 2:
            continue
        canonical_path = Path(files[0]["path"])
        if not canonical_path.exists():
            continue
        canonical_ino = canonical_path.stat().st_ino
        for dup in files[1:]:
            dup_path = Path(dup["path"])
            if not dup_path.exists():
                continue
            try:
                if dup_path.stat().st_ino == canonical_ino and canonical_ino:
                    continue
                ok, msg = _atomic_hardlink_replace(canonical_path, dup_path)
                if ok:
                    linked_files += 1
                    freed_bytes += int(group["size"])
                elif msg != "Bereits verknüpft":
                    errors.append(f"{dup['rel']}: {msg}")
            except OSError as exc:
                errors.append(f"{dup['rel']}: {exc}")

    return {"linked_files": linked_files, "freed_bytes": freed_bytes, "errors": errors}


# ---------------------------------------------------------------------------
# Docker Stack Cleaner: Unwichtige Dateien erkennen & sicher löschen
# ---------------------------------------------------------------------------

def _is_backup_filename(name: str) -> bool:
    low = name.lower()
    if any(low.endswith(s) for s in BACKUP_SUFFIXES):
        return True
    return any(pat.search(name) for pat in BACKUP_PATTERNS)


def _is_protected_rel_path(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.split("/") if p]
    if not parts:
        return True
    first = parts[0]
    name = parts[-1]
    if first in {".git", "data"}:
        return True
    if name in {".env", ".env.example", ".env.shirtee.local", "Dockerfile", "compose.yaml", "compose.yml", "compose.agency.yml", "compose.agency.yaml", "requirements.txt"}:
        return True
    if len(parts) == 1 and first in PROTECTED_TOP_NAMES:
        return True
    return False


def _parse_compose_referenced_paths(stack_root: Path) -> Set[str]:
    """Liest aus compose.yaml referenzierte Top-Level-Dateien und Ordner aus."""
    refs: Set[str] = set()
    for fname in ("compose.yaml", "compose.yml", "compose.agency.yml"):
        cf = stack_root / fname
        if not cf.exists():
            continue
        try:
            content = cf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r"\./([A-Za-z0-9_ .@+-]+)", content):
            top = m.group(1).split("/")[0].split(":")[0].strip()
            if top:
                refs.add(top)
    return refs


def scan_docker_stack_unimportant_files(stack_root: Optional[Path] = None) -> Dict[str, Any]:
    """Erkennt unwichtige Dateien & Ordner im Docker-Stack (Backups, Caches, Temp, .venv, unreferenzierte Altlasten)."""
    root = stack_root or resolve_stack_root()
    if not root or not root.exists():
        return {
            "stack_root": str(root or ""),
            "available": False,
            "items": [],
            "total_bytes": 0,
            "safe_bytes": 0,
            "safe_count": 0,
            "counts_by_category": {},
        }

    compose_refs = _parse_compose_referenced_paths(root)
    items: List[Dict[str, Any]] = []
    seen_rel: Set[str] = set()

    def _add_item(
        path: Path,
        category: str,
        category_label: str,
        risk: str,
        reason: str,
        is_dir: bool = False,
    ) -> None:
        rel = path.relative_to(root).as_posix()
        if rel in seen_rel or _is_protected_rel_path(rel):
            return
        seen_rel.add(rel)
        size, file_count = _dir_total_size(path)
        try:
            mtime = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            mtime = ""
        items.append(
            {
                "rel": rel,
                "name": path.name,
                "is_dir": is_dir,
                "file_count": file_count,
                "size": size,
                "category": category,
                "category_label": category_label,
                "risk": risk,  # "safe" | "review"
                "reason": reason,
                "mtime": mtime,
            }
        )

    # Walk the stack tree, skipping .git, data/, node_modules/ (unless cache/venv)
    for cur_root, dirs, filenames in os.walk(root):
        cur_path = Path(cur_root)
        rel_cur = cur_path.relative_to(root).as_posix() if cur_path != root else ""

        # Skip protected runtime data & git metadata
        skip_dirs = []
        for d in list(dirs):
            d_path = cur_path / d
            if d in {".git", "data"}:
                skip_dirs.append(d)
                continue
            if d in CACHE_DIR_NAMES:
                _add_item(
                    d_path,
                    "cache",
                    "Python-/Build-Cache",
                    "safe",
                    "Wird im Docker-Container automatisch neu erzeugt und bläht den Build-Kontext auf.",
                    is_dir=True,
                )
                skip_dirs.append(d)
                continue
            if d in VENV_DIR_NAMES:
                _add_item(
                    d_path,
                    "venv",
                    "Lokales Virtualenv",
                    "safe",
                    "Docker nutzt eigene Container-Umgebungen; lokale .venv-Ordner werden im Stack nicht benötigt.",
                    is_dir=True,
                )
                skip_dirs.append(d)
                continue
        for sd in skip_dirs:
            if sd in dirs:
                dirs.remove(sd)

        for fn in filenames:
            f_path = cur_path / fn
            if f_path.is_symlink():
                continue
            rel_file = f_path.relative_to(root).as_posix()
            if _is_protected_rel_path(rel_file):
                continue

            low = fn.lower()
            if _is_backup_filename(fn):
                _add_item(
                    f_path,
                    "backup",
                    "Backup-/Sicherungsdatei",
                    "safe",
                    "Alte .bak/.old/.backup-Datei, wird vom Docker-Stack nicht verwendet.",
                    is_dir=False,
                )
                continue

            if fn in TEMP_NAMES or any(low.endswith(s) for s in TEMP_SUFFIXES):
                reason = (
                    "Leere 0-Byte-Artefaktdatei ohne Funktion."
                    if fn == "="
                    else "Temporäre oder Betriebssystem-Hilfsdatei, im Docker-Stack überflüssig."
                )
                _add_item(f_path, "temp", "Temporär / OS-Müll", "safe", reason, is_dir=False)
                continue

            if low.endswith((".pyc", ".pyo")):
                _add_item(
                    f_path,
                    "cache",
                    "Python-Bytecode",
                    "safe",
                    "Kompilierter Python-Bytecode wird im Container neu erstellt.",
                    is_dir=False,
                )
                continue

            if low.endswith(".log") or ".log." in low:
                _add_item(
                    f_path,
                    "log",
                    "Log-Datei",
                    "review",
                    "Lokale Protokolldatei außerhalb der Docker-Volumes.",
                    is_dir=False,
                )
                continue

            # Root-level unreferenced files (only when compose.yaml exists in stack_root)
            if rel_cur == "" and compose_refs:
                if fn not in PROTECTED_TOP_NAMES and fn not in compose_refs:
                    # Keep helper shell scripts & compose variants out of automatic deletion unless clearly leftover
                    if not (fn.startswith("compose.") and fn.endswith((".yml", ".yaml"))):
                        if low.endswith((".patch", ".diff", ".zip", ".tar.gz", ".tgz")) or "patch" in low or "preview" in low:
                            _add_item(
                                f_path,
                                "unreferenced",
                                "Nicht vom Stack referenziert",
                                "review",
                                "Wird in compose.yaml nicht gemountet oder gebaut (Patch/Preview/Archiv).",
                                is_dir=False,
                            )

    items.sort(key=lambda x: (0 if x["risk"] == "safe" else 1, -x["size"], x["rel"]))
    total_bytes = sum(i["size"] for i in items)
    safe_items = [i for i in items if i["risk"] == "safe"]
    counts: Dict[str, int] = {}
    for i in items:
        counts[i["category"]] = counts.get(i["category"], 0) + 1

    return {
        "stack_root": str(root),
        "available": True,
        "items": items,
        "total_bytes": total_bytes,
        "safe_bytes": sum(i["size"] for i in safe_items),
        "safe_count": len(safe_items),
        "counts_by_category": counts,
    }


def delete_docker_stack_unimportant_files(
    db,
    rel_paths: List[str],
    deleted_by: str = "admin",
    stack_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Löscht ausgewählte, vom Scanner als unwichtig eingestufte Dateien/Ordner sicher."""
    root = (stack_root or resolve_stack_root())
    if not root or not root.exists():
        return {"deleted": [], "errors": ["Docker-Stack-Verzeichnis nicht gefunden."], "freed_bytes": 0}

    scan = scan_docker_stack_unimportant_files(root)
    allowed_map = {item["rel"]: item for item in scan["items"]}

    deleted: List[Dict[str, Any]] = []
    errors: List[str] = []
    freed_bytes = 0
    ensure_agency_storage_tables(db)
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    for raw_rel in rel_paths:
        rel = (raw_rel or "").strip().replace("\\", "/")
        if not rel or rel not in allowed_map or _is_protected_rel_path(rel):
            errors.append(f"Geschützt oder nicht als unwichtig erkannt: {rel}")
            continue
        target = (root / rel).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            errors.append(f"Ungültiger Pfad: {rel}")
            continue
        if not target.exists():
            continue

        item_meta = allowed_map[rel]
        try:
            sz, _ = _dir_total_size(target)
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            freed_bytes += sz
            deleted.append({"rel": rel, "size": sz, "category": item_meta["category"]})
            db.execute(
                text(
                    "INSERT INTO agency_cleanup_log (id, rel_path, category, freed_bytes, deleted_by, created_at) "
                    "VALUES (:id, :rel, :cat, :fb, :by, :ts)"
                ),
                {
                    "id": secrets.token_hex(12),
                    "rel": rel,
                    "cat": item_meta["category"],
                    "fb": sz,
                    "by": deleted_by[:100],
                    "ts": now_iso,
                },
            )
        except OSError as exc:
            errors.append(f"{rel}: {exc}")

    db.commit()
    return {"deleted": deleted, "errors": errors, "freed_bytes": freed_bytes}


# ---------------------------------------------------------------------------
# Media Compression Worker (In-Place Format-Preserving)
# ---------------------------------------------------------------------------

def scan_agency_compressible_media(storage_roots: Dict[str, Path], limit: int = 80) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for scope, base in storage_roots.items():
        if scope in ("certs", "backups") or not base or not base.exists():
            continue
        for root, dirs, filenames in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith(".") or fn.endswith(".tmp"):
                    continue
                p = Path(root) / fn
                ext = p.suffix.lower()
                if ext in VIDEO_EXTS:
                    kind = "video"
                    min_sz = 1 * 1024 * 1024
                elif ext in AUDIO_EXTS:
                    kind = "audio"
                    min_sz = 512 * 1024
                elif ext in IMAGE_EXTS:
                    kind = "image"
                    min_sz = 200 * 1024
                else:
                    continue
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    sz = p.stat().st_size
                except OSError:
                    continue
                if sz < min_sz:
                    continue
                rel = p.relative_to(base).as_posix()
                est_factor = 0.50 if kind == "video" else (0.55 if ext in (".wav", ".flac") else 0.35)
                candidates.append(
                    {
                        "scope": scope,
                        "rel": rel,
                        "full_rel": f"{scope}/{rel}",
                        "name": fn,
                        "ext": ext.lstrip(".").upper(),
                        "kind": kind,
                        "size": sz,
                        "est_savings": int(sz * est_factor),
                    }
                )
    candidates.sort(key=lambda x: x["size"], reverse=True)
    return candidates[:limit]


def _compress_image_inplace(src_path: Path, preset: Dict[str, Any]) -> Tuple[bool, int, str]:
    try:
        from PIL import Image
    except ImportError:
        return False, 0, "Pillow nicht installiert"
    orig_size = src_path.stat().st_size
    max_dim = int(preset.get("image_max_dim", 1920))
    quality = int(preset.get("image_quality", 82))
    ext = src_path.suffix.lower()
    tmp_path = src_path.parent / f".comp-{secrets.token_hex(6)}{ext}"
    try:
        with Image.open(src_path) as img:
            if max(img.size) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            if ext in (".jpg", ".jpeg"):
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.save(tmp_path, format="JPEG", quality=quality, optimize=True, progressive=True)
            elif ext == ".webp":
                img.save(tmp_path, format="WEBP", quality=quality, optimize=True)
            elif ext == ".png":
                img.save(tmp_path, format="PNG", optimize=True)
            else:
                tmp_path.unlink(missing_ok=True)
                return False, orig_size, "Bildformat nicht in-place unterstützt"
        new_size = tmp_path.stat().st_size
        if new_size > 0 and new_size < orig_size * 0.96:
            os.replace(tmp_path, src_path)
            return True, new_size, f"Bild optimiert (-{format_bytes(orig_size - new_size)})"
        tmp_path.unlink(missing_ok=True)
        return False, new_size, "Bereits optimal"
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        return False, orig_size, str(exc)


def _compress_ffmpeg_inplace(
    src_path: Path,
    media_kind: str,
    preset: Dict[str, Any],
    max_threads: int,
) -> Tuple[bool, int, str]:
    global _active_proc
    orig_size = src_path.stat().st_size
    ext = src_path.suffix.lower()
    tmp_path = src_path.parent / f".comp-{secrets.token_hex(6)}{ext}"
    threads = str(_worker_threads_limit(max_threads))

    if media_kind == "video":
        max_h = int(preset.get("video_max_height", 1080))
        crf = str(preset.get("video_crf", "24"))
        vpreset = str(preset.get("video_preset", "fast"))
        if ext == ".webm":
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", threads,
                "-i", str(src_path),
                "-vf", f"scale=-2:'min({max_h},ih)'",
                "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-cpu-used", "5",
                "-c:a", "libopus", "-b:a", "96k",
                str(tmp_path),
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", threads,
                "-i", str(src_path),
                "-vf", f"scale=-2:'min({max_h},ih)'",
                "-c:v", "libx264", "-preset", vpreset, "-crf", crf, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", str(preset.get("audio_bitrate", "128k")),
                "-movflags", "+faststart",
                str(tmp_path),
            ]
    else:
        bitrate = str(preset.get("audio_bitrate", "160k"))
        codec_map = {
            ".mp3": "libmp3lame",
            ".m4a": "aac",
            ".aac": "aac",
            ".ogg": "libopus",
            ".opus": "libopus",
        }
        acodec = codec_map.get(ext)
        if not acodec:
            return False, orig_size, f"Lossless-Format {ext} übersprungen (Format-erhaltend)"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", threads,
            "-i", str(src_path),
            "-vn", "-map_metadata", "0",
            "-c:a", acodec, "-b:a", bitrate,
            str(tmp_path),
        ]

    try:
        _cancel_active_event.clear()
        popen_kwargs: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
        if os.name == "posix":
            popen_kwargs["preexec_fn"] = _nice_preexec
        proc = subprocess.Popen(cmd, **popen_kwargs)
        with _proc_lock:
            _active_proc = proc
        _out, err = proc.communicate(timeout=3600)
        rc = proc.returncode
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        return False, orig_size, str(exc)
    finally:
        with _proc_lock:
            _active_proc = None

    if _cancel_active_event.is_set():
        tmp_path.unlink(missing_ok=True)
        return False, orig_size, "Abgebrochen"
    if rc != 0 or not tmp_path.exists() or tmp_path.stat().st_size < 512:
        tmp_path.unlink(missing_ok=True)
        return False, orig_size, (err or "FFmpeg fehlgeschlagen").strip()[-300:]

    new_size = tmp_path.stat().st_size
    if new_size < orig_size * 0.95:
        os.replace(tmp_path, src_path)
        return True, new_size, f"Komprimiert (-{format_bytes(orig_size - new_size)})"
    tmp_path.unlink(missing_ok=True)
    return False, new_size, "Original bereits kleiner/optimal"


def execute_agency_compression_job(
    job_id: str,
    session_factory: Callable,
    storage_roots: Dict[str, Path],
) -> None:
    with session_factory() as db:
        ensure_agency_storage_tables(db)
        row = db.execute(
            text("SELECT id, scope, rel_path, media_kind, preset, status FROM agency_compression_jobs WHERE id = :id"),
            {"id": job_id},
        ).fetchone()
        if not row or row[5] != "queued":
            return
        scope, rel_path, media_kind, preset_key = str(row[1]), str(row[2]), str(row[3]), resolve_preset_key(str(row[4]))
        policy = get_agency_storage_policy(db)
        base = storage_roots.get(scope)
        if not base:
            db.execute(
                text("UPDATE agency_compression_jobs SET status = 'failed', message = 'Unbekannter Speicherbereich', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return
        src_path = (base / rel_path).resolve()
        try:
            src_path.relative_to(base.resolve())
        except ValueError:
            db.execute(
                text("UPDATE agency_compression_jobs SET status = 'failed', message = 'Ungültiger Pfad', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return
        if not src_path.is_file():
            db.execute(
                text("UPDATE agency_compression_jobs SET status = 'failed', message = 'Datei nicht gefunden', finished_at = :ts WHERE id = :id"),
                {"id": job_id, "ts": dt.datetime.now().isoformat(timespec="seconds")},
            )
            db.commit()
            return
        orig_bytes = src_path.stat().st_size
        db.execute(
            text("UPDATE agency_compression_jobs SET status = 'running', original_bytes = :orig, message = 'Läuft…' WHERE id = :id"),
            {"id": job_id, "orig": orig_bytes},
        )
        db.commit()

    preset = AGENCY_MEDIA_PRESETS[preset_key]
    with _proc_lock:
        _live_progress.clear()
        _live_progress.update({"job_id": job_id, "rel_path": f"{scope}/{rel_path}", "preset": preset_key, "status": "running"})

    try:
        if media_kind == "image":
            ok, new_bytes, msg = _compress_image_inplace(src_path, preset)
        else:
            ok, new_bytes, msg = _compress_ffmpeg_inplace(src_path, media_kind, preset, policy["compression_max_threads"])
    finally:
        with _proc_lock:
            _live_progress.clear()

    now_iso = dt.datetime.now().isoformat(timespec="seconds")
    if _cancel_active_event.is_set():
        status, saved = "cancelled", 0
    elif ok:
        status, saved = "done", max(0, orig_bytes - new_bytes)
    elif msg in ("Bereits optimal", "Original bereits kleiner/optimal") or "übersprungen" in msg:
        status, saved = "skipped", 0
    else:
        status, saved = "failed", 0

    with session_factory() as db:
        db.execute(
            text(
                "UPDATE agency_compression_jobs SET status = :st, compressed_bytes = :cb, saved_bytes = :sb, "
                "message = :msg, finished_at = :ts WHERE id = :id"
            ),
            {"id": job_id, "st": status, "cb": new_bytes, "sb": saved, "msg": msg, "ts": now_iso},
        )
        db.commit()


def _ensure_worker(session_factory: Callable, storage_roots: Dict[str, Path]) -> None:
    global _worker_started, _last_nightly_sweep_day
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop() -> None:
        global _last_nightly_sweep_day
        while True:
            try:
                with session_factory() as db:
                    policy = get_agency_storage_policy(db)
                in_window = (
                    not policy["compression_schedule_enabled"]
                    or _force_run_now_event.is_set()
                    or is_within_compression_window(policy["compression_window_start"], policy["compression_window_end"])
                )
                if policy["compression_schedule_enabled"] and in_window:
                    today = dt.date.today().isoformat()
                    if today != _last_nightly_sweep_day:
                        _last_nightly_sweep_day = today
                        if policy["auto_dedup_on_nightly"]:
                            try:
                                deduplicate_agency_files(storage_roots)
                            except Exception:
                                logger.exception("Nächtliche Agency-Deduplizierung fehlgeschlagen")

                try:
                    job_id = _job_queue.get(timeout=5.0)
                except queue.Empty:
                    _force_run_now_event.clear()
                    continue

                if not in_window:
                    _job_queue.put(job_id)
                    _schedule_wakeup_event.wait(timeout=30.0)
                    _schedule_wakeup_event.clear()
                    continue

                execute_agency_compression_job(job_id, session_factory, storage_roots)
                cooldown = int(policy.get("compression_cooldown_seconds") or 0)
                if cooldown > 0 and not _cancel_active_event.is_set():
                    time.sleep(cooldown)
            except Exception:
                logger.exception("Fehler im SAL-Agency Komprimierungs-Worker")
                time.sleep(5.0)

    threading.Thread(target=_loop, name="sal-agency-compression", daemon=True).start()


def enqueue_agency_file_compression(
    db,
    scope: str,
    rel_path: str,
    media_kind: str,
    preset_key: str,
) -> str:
    ensure_agency_storage_tables(db)
    existing = db.execute(
        text(
            "SELECT id FROM agency_compression_jobs WHERE scope = :sc AND rel_path = :rp AND status IN ('queued', 'running')"
        ),
        {"sc": scope, "rp": rel_path},
    ).fetchone()
    if existing:
        return str(existing[0])
    jid = secrets.token_hex(12)
    db.execute(
        text(
            """
            INSERT INTO agency_compression_jobs (id, scope, rel_path, media_kind, preset, status, created_at)
            VALUES (:id, :sc, :rp, :mk, :pr, 'queued', :ts)
            """
        ),
        {
            "id": jid,
            "sc": scope,
            "rp": rel_path,
            "mk": media_kind,
            "pr": resolve_preset_key(preset_key),
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
        },
    )
    db.commit()
    return jid


def stop_active_and_queued_jobs(session_factory: Callable) -> Dict[str, Any]:
    _cancel_active_event.set()
    _force_run_now_event.clear()
    terminated = False
    with _proc_lock:
        if _active_proc and _active_proc.poll() is None:
            try:
                _active_proc.terminate()
                terminated = True
            except OSError:
                pass
    with session_factory() as db:
        ensure_agency_storage_tables(db)
        res = db.execute(
            text(
                "UPDATE agency_compression_jobs SET status = 'cancelled', message = 'Vom Admin gestoppt', finished_at = :ts "
                "WHERE status IN ('queued', 'running')"
            ),
            {"ts": dt.datetime.now().isoformat(timespec="seconds")},
        )
        cancelled = res.rowcount or 0
        db.commit()
    return {"terminated": terminated, "cancelled": cancelled}


def resume_pending_agency_jobs(session_factory: Callable, storage_roots: Dict[str, Path]) -> None:
    _ensure_worker(session_factory, storage_roots)
    with session_factory() as db:
        ensure_agency_storage_tables(db)
        db.execute(
            text("UPDATE agency_compression_jobs SET status = 'queued', message = 'Nach Neustart eingereiht' WHERE status = 'running'")
        )
        db.commit()
        rows = db.execute(
            text("SELECT id FROM agency_compression_jobs WHERE status = 'queued' ORDER BY created_at ASC")
        ).fetchall()
        for r in rows:
            _job_queue.put(str(r[0]))


def collect_agency_storage_overview(
    db,
    storage_roots: Dict[str, Path],
    stack_root: Optional[Path] = None,
) -> Dict[str, Any]:
    ensure_agency_storage_tables(db)
    policy = get_agency_storage_policy(db)

    usage_path = next((p for p in storage_roots.values() if p and p.exists()), Path("."))
    try:
        du = shutil.disk_usage(usage_path)
        disk = {
            "total": du.total,
            "used": du.used,
            "free": du.free,
            "percent": round((du.used / du.total) * 100.0, 1) if du.total else 0.0,
        }
    except OSError:
        disk = {"total": 0, "used": 0, "free": 0, "percent": 0.0}

    folders = {name: _dir_physical_stats(path) for name, path in storage_roots.items()}
    agency_used_bytes = sum(f["physical_bytes"] for f in folders.values())
    quota_bytes = int(policy["storage_quota_gb"] * (1024 ** 3))
    quota_percent = round((agency_used_bytes / quota_bytes) * 100.0, 1) if quota_bytes > 0 else 0.0

    media_candidates = scan_agency_compressible_media(storage_roots, limit=50)
    est_media_savings = sum(m["est_savings"] for m in media_candidates)
    duplicates = scan_agency_duplicates(storage_roots)
    docker_scan = scan_docker_stack_unimportant_files(stack_root)

    job_rows = db.execute(
        text(
            """
            SELECT id, scope, rel_path, media_kind, preset, status, original_bytes, compressed_bytes, saved_bytes, message, created_at
            FROM agency_compression_jobs ORDER BY created_at DESC LIMIT 25
            """
        )
    ).fetchall()
    jobs = [
        {
            "id": r[0],
            "scope": r[1],
            "rel_path": r[2],
            "media_kind": r[3],
            "preset": r[4],
            "status": r[5],
            "original_bytes": int(r[6] or 0),
            "compressed_bytes": int(r[7] or 0),
            "saved_bytes": int(r[8] or 0),
            "message": r[9] or "",
            "created_at": r[10] or "",
        }
        for r in job_rows
    ]

    totals = db.execute(
        text(
            "SELECT COALESCE(SUM(CASE WHEN status='done' THEN saved_bytes ELSE 0 END),0), "
            "COALESCE(SUM(CASE WHEN status IN ('queued','running') THEN 1 ELSE 0 END),0) "
            "FROM agency_compression_jobs"
        )
    ).fetchone()
    total_saved = int(totals[0] or 0) if totals else 0
    active_jobs = int(totals[1] or 0) if totals else 0

    cleanup_logs = db.execute(
        text("SELECT rel_path, category, freed_bytes, deleted_by, created_at FROM agency_cleanup_log ORDER BY created_at DESC LIMIT 15")
    ).fetchall()

    return {
        "disk": disk,
        "policy": policy,
        "folders": folders,
        "agency_used_bytes": agency_used_bytes,
        "quota_bytes": quota_bytes,
        "quota_percent": quota_percent,
        "quota_warning": quota_percent >= policy["storage_warn_percent"],
        "media_candidates": media_candidates,
        "est_media_savings": est_media_savings,
        "duplicates": duplicates,
        "docker_scan": docker_scan,
        "jobs": jobs,
        "total_saved_bytes": total_saved,
        "active_jobs": active_jobs,
        "cleanup_logs": [
            {"rel_path": r[0], "category": r[1], "freed_bytes": int(r[2] or 0), "deleted_by": r[3], "created_at": r[4]}
            for r in cleanup_logs
        ],
        "live": get_live_progress(),
    }


def render_admin_storage_section(
    db,
    storage_roots: Dict[str, Path],
    stack_root: Optional[Path] = None,
) -> str:
    ov = collect_agency_storage_overview(db, storage_roots, stack_root)
    disk = ov["disk"]
    pol = ov["policy"]
    folders = ov["folders"]
    dups = ov["duplicates"]
    dscan = ov["docker_scan"]
    quota_color = "#dc2626" if ov["quota_warning"] else "#16a34a"
    quota_pct = min(100.0, max(0.0, ov["quota_percent"]))

    preset_options = "".join(
        f'<option value="{escape(k)}">{escape(v["label"])}</option>'
        for k, v in AGENCY_MEDIA_PRESETS.items()
    )

    # 1) Docker Stack Unimportant Files Table
    if dscan["items"]:
        docker_rows = []
        for idx, item in enumerate(dscan["items"]):
            badge_bg = "#dcfce7;color:#166534" if item["risk"] == "safe" else "#fef3c7;color:#92400e"
            badge_lbl = "✅ Sicher löschbar" if item["risk"] == "safe" else "⚠️ Prüfen empfohlen"
            icon = "📁" if item["is_dir"] else "📄"
            extra = f" ({item['file_count']} Dateien)" if item["is_dir"] else ""
            docker_rows.append(
                f"<tr data-docker-cat='{escape(item['category'])}' data-docker-risk='{escape(item['risk'])}'>"
                f"<td><input type='checkbox' class='docker-clean-cb' value='{escape(item['rel'])}' {'checked' if item['risk'] == 'safe' else ''}></td>"
                f"<td>{icon} <code>{escape(item['rel'])}</code>{extra}<br><small style='color:#64748b'>{escape(item['reason'])}</small></td>"
                f"<td><span style='display:inline-block;padding:2px 8px;border-radius:99px;font-size:12px;font-weight:600;background:{badge_bg}'>{badge_lbl}</span><br><small>{escape(item['category_label'])}</small></td>"
                f"<td><strong>{format_bytes(item['size'])}</strong><br><small>{escape(item['mtime'])}</small></td>"
                f"<td><button type='button' class='btn-danger-sm' onclick=\"salDockerDeleteOne('{escape(item['rel'], quote=True)}')\">🗑️ Löschen</button></td>"
                f"</tr>"
            )
        docker_table_html = (
            "<div style='overflow-x:auto'><table class='table' style='width:100%;border-collapse:collapse'>"
            "<thead><tr><th style='width:32px'><input type='checkbox' id='docker-clean-all' onclick=\"salDockerToggleAll(this.checked)\"></th>"
            "<th>Datei / Ordner</th><th>Kategorie &amp; Bewertung</th><th>Größe</th><th>Aktion</th></tr></thead>"
            f"<tbody>{''.join(docker_rows)}</tbody></table></div>"
        )
    else:
        docker_table_html = "<p style='color:#16a34a;font-weight:600'>✅ Keine unwichtigen Dateien im Docker-Stack gefunden!</p>"

    # 2) Duplicate Groups Table
    if dups["groups"]:
        dup_rows = []
        for g in dups["groups"][:30]:
            files_html = "<br>".join(f"<code>{escape(f['rel'])}</code>" for f in g["files"])
            dup_rows.append(
                f"<tr>"
                f"<td><code>{escape(g['short_hash'])}</code><br><small>{g['count']} Dateien ({g['unique_inodes']} Kopien)</small></td>"
                f"<td>{files_html}</td>"
                f"<td><strong>{format_bytes(g['reclaimable_bytes'])}</strong></td>"
                f"<td><button type='button' onclick=\"salAgencyDedup('{escape(g['hash'], quote=True)}')\">🔗 Verknüpfen</button></td>"
                f"</tr>"
            )
        dup_html = (
            "<div style='overflow-x:auto'><table class='table' style='width:100%;border-collapse:collapse'>"
            "<thead><tr><th>Hash</th><th>Identische Dateien</th><th>Einsparbar</th><th>Aktion</th></tr></thead>"
            f"<tbody>{''.join(dup_rows)}</tbody></table></div>"
        )
    else:
        dup_html = (
            f"<p style='color:#16a34a'>✅ Keine ungenutzten Datei-Duplikate gefunden. "
            f"Bereits per Hardlink verknüpft: <strong>{dups['already_linked_groups']} Gruppen</strong> "
            f"({format_bytes(dups['already_linked_saved_bytes'])} gespart).</p>"
        )

    # 3) Compressible Media Table
    media_rows = []
    for m in ov["media_candidates"][:30]:
        media_rows.append(
            f"<tr>"
            f"<td><code>{escape(m['full_rel'])}</code></td>"
            f"<td>{escape(m['kind'].upper())} · <code>{escape(m['ext'])}</code></td>"
            f"<td><strong>{format_bytes(m['size'])}</strong><br><small style='color:#64748b'>~{format_bytes(m['est_savings'])} sparbar</small></td>"
            f"<td><button type='button' onclick=\"salAgencyCompressOne('{escape(m['scope'], quote=True)}','{escape(m['rel'], quote=True)}','{escape(m['kind'], quote=True)}')\">🗜️ Komprimieren</button></td>"
            f"</tr>"
        )

    # 4) Jobs Table
    job_rows = "".join(
        f"<tr><td><code>{escape(j['scope'])}/{escape(j['rel_path'])}</code></td><td><code>{escape(j['preset'])}</code></td>"
        f"<td><strong>{escape(j['status'])}</strong></td><td>{format_bytes(j['original_bytes'])} → {format_bytes(j['compressed_bytes'])}</td>"
        f"<td><strong>{format_bytes(j['saved_bytes'])}</strong></td><td><small>{escape(j['message'])}</small></td></tr>"
        for j in ov["jobs"][:15]
    )

    folder_summary = " · ".join(
        f"<strong>{escape(k)}</strong>: {format_bytes(v['physical_bytes'])} ({v['files']} Dateien)"
        for k, v in folders.items()
    )

    return f"""
<style>
.sal-st-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:14px 0}}
.sal-st-kpi{{background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px}}
.sal-st-kpi .lbl{{font-size:12px;color:#64748b;font-weight:600;text-transform:uppercase}}
.sal-st-kpi .val{{font-size:20px;font-weight:800;margin:4px 0;color:#0f172a}}
.btn-danger-sm{{background:#dc2626;color:#fff;border:none;border-radius:6px;padding:6px 10px;cursor:pointer;font-weight:600;font-size:12px}}
.btn-danger-sm:hover{{background:#b91c1c}}
.sal-st-msg{{margin:10px 0;padding:10px 14px;border-radius:8px;display:none;font-weight:600}}
</style>

<div id="sal-storage-status-banner" class="sal-st-msg"></div>

<div class="card">
  <h2>💾 SAL Agency Speicherplanung, Komprimierung &amp; Docker-Bereinigung</h2>
  <p style="color:#475569">Speicherplatz planen, große Medien komprimieren, doppelte Dateien per Hardlink verknüpfen und unwichtige Dateien im Docker-Stack auf Knopfdruck entfernen.</p>

  <div class="sal-st-grid">
    <div class="sal-st-kpi">
      <div class="lbl">Festplatte gesamt</div>
      <div class="val">{format_bytes(disk['used'])} / {format_bytes(disk['total'])}</div>
      <small>Frei: {format_bytes(disk['free'])} ({disk['percent']} % belegt)</small>
    </div>
    <div class="sal-st-kpi">
      <div class="lbl">Agency Plan-Budget ({pol['storage_quota_gb']:.0f} GiB)</div>
      <div class="val" style="color:{quota_color}">{format_bytes(ov['agency_used_bytes'])} ({ov['quota_percent']} %)</div>
      <div style="height:6px;background:#e2e8f0;border-radius:99px;overflow:hidden;margin:6px 0">
        <div style="height:100%;width:{quota_pct:.1f}%;background:{quota_color}"></div>
      </div>
      <small>Warnschwelle: {pol['storage_warn_percent']} %</small>
    </div>
    <div class="sal-st-kpi">
      <div class="lbl">Duplikat-Einsparung</div>
      <div class="val">{format_bytes(dups['reclaimable_bytes'])}</div>
      <small>{dups['group_count']} Gruppen · Bereits verknüpft: {format_bytes(dups['already_linked_saved_bytes'])}</small>
    </div>
    <div class="sal-st-kpi">
      <div class="lbl">Unwichtige Docker-Dateien</div>
      <div class="val" style="color:#b45309">{format_bytes(dscan['total_bytes'])}</div>
      <small>{len(dscan['items'])} Einträge ({dscan['safe_count']} sicher löschbar · {format_bytes(dscan['safe_bytes'])})</small>
    </div>
  </div>
  <p style="font-size:13px;color:#475569">Speicherbereiche: {folder_summary}</p>
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
    <div>
      <h3>🐳 Docker-Stack Bereinigung (Unwichtige Dateien)</h3>
      <small style="color:#64748b">Geprüfter Stack-Ordner: <code>{escape(dscan['stack_root'])}</code> · Geschützte Dateien (.env, compose.yaml, Dockerfile, data/) werden niemals gelöscht.</small>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button type="button" onclick="salDockerSelectSafe()">✅ Alle sicheren markieren</button>
      <button type="button" class="btn-danger-sm" style="padding:8px 14px;font-size:13px" onclick="salDockerDeleteSelected()">🗑️ Ausgewählte löschen</button>
      <button type="button" class="btn-danger-sm" style="padding:8px 14px;font-size:13px" onclick="salDockerDeleteAllSafe()">⚡ Alle sicheren auf Knopfdruck löschen ({format_bytes(dscan['safe_bytes'])})</button>
    </div>
  </div>
  {docker_table_html}
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
    <div>
      <h3>🔗 Doppelte Dateien verknüpfen (Hardlink-Deduplizierung)</h3>
      <small style="color:#64748b">Identische Dateien in Uploads, Cloud, Chat-Medien und Backups werden per Hardlink verknüpft, statt doppelten Speicher zu belegen.</small>
    </div>
    <button type="button" onclick="salAgencyDedup('')">🔗 Alle Duplikate verknüpfen ({format_bytes(dups['reclaimable_bytes'])})</button>
  </div>
  {dup_html}
</div>

<div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px">
    <div>
      <h3>🗜️ Medien-Komprimierung (Video, Audio, Bilder)</h3>
      <small style="color:#64748b">Format-erhaltende Komprimierung: Alle bestehenden Links &amp; Datenbank-Verweise bleiben gültig. Bereits gespart: <strong>{format_bytes(ov['total_saved_bytes'])}</strong> · Potenzial: <strong>~{format_bytes(ov['est_media_savings'])}</strong></small>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      <select id="agency-compress-preset" style="max-width:280px">{preset_options}</select>
      <button type="button" onclick="salAgencyCompressBulk()">🗜️ Alle großen Medien einreihen ({len(ov['media_candidates'])})</button>
      <button type="button" onclick="salAgencyPost('/admin/storage/run-now', {{}})">▶️ Jetzt starten</button>
      <button type="button" class="btn-danger-sm" style="padding:8px 12px" onclick="salAgencyPost('/admin/storage/stop', {{}})">⏹️ Stoppen</button>
    </div>
  </div>
  <div style="overflow-x:auto"><table class="table" style="width:100%;border-collapse:collapse">
    <thead><tr><th>Datei</th><th>Typ</th><th>Größe</th><th>Aktion</th></tr></thead>
    <tbody>{''.join(media_rows) or '<tr><td colspan="4" style="color:#64748b">Keine großen komprimierbaren Mediendateien gefunden.</td></tr>'}</tbody>
  </table></div>

  <h4 style="margin-top:16px">📋 Komprimierungs-Warteschlange &amp; Verlauf ({ov['active_jobs']} aktiv)</h4>
  <div style="overflow-x:auto"><table class="table" style="width:100%;border-collapse:collapse">
    <thead><tr><th>Datei</th><th>Preset</th><th>Status</th><th>Größe</th><th>Gespart</th><th>Hinweis</th></tr></thead>
    <tbody>{job_rows or '<tr><td colspan="6" style="color:#64748b">Noch keine Jobs vorhanden.</td></tr>'}</tbody>
  </table></div>
</div>

<div class="card">
  <h3>⚙️ Speicherplanung &amp; Zeitplan-Einstellungen</h3>
  <form method="post" action="/admin/storage/settings" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px">
    <label>Plan-Budget (GiB)<input type="number" name="storage_quota_gb" min="1" max="100000" value="{pol['storage_quota_gb']:.0f}"></label>
    <label>Warnschwelle (%)<input type="number" name="storage_warn_percent" min="50" max="99" value="{pol['storage_warn_percent']}"></label>
    <label>FFmpeg CPU-Threads (0=Auto)<input type="number" name="compression_max_threads" min="0" max="4" value="{pol['compression_max_threads']}"></label>
    <label>Pause zwischen Jobs (Sek.)<input type="number" name="compression_cooldown_seconds" min="0" max="60" value="{pol['compression_cooldown_seconds']}"></label>
    <label>Nacht-Fenster Start<input type="text" name="compression_window_start" value="{escape(pol['compression_window_start'])}"></label>
    <label>Nacht-Fenster Ende<input type="text" name="compression_window_end" value="{escape(pol['compression_window_end'])}"></label>
    <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="compression_schedule_enabled" value="1" {"checked" if pol['compression_schedule_enabled'] else ""}> Nur im Zeitfenster komprimieren</label>
    <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" name="auto_dedup_on_nightly" value="1" {"checked" if pol['auto_dedup_on_nightly'] else ""}> Nachts automatisch Duplikate verknüpfen</label>
    <div style="grid-column:1/-1"><button type="submit">💾 Einstellungen speichern</button></div>
  </form>
</div>

<script>
function salShowStorageBanner(msg, ok) {{
  var el = document.getElementById('sal-storage-status-banner');
  if (!el) return;
  el.style.display = 'block';
  el.style.background = ok ? '#dcfce7' : '#fee2e2';
  el.style.color = ok ? '#166534' : '#991b1b';
  el.textContent = msg;
}}
async function salAgencyPost(url, payload) {{
  try {{
    var resp = await fetch(url, {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(payload || {{}})
    }});
    var data = await resp.json();
    salShowStorageBanner(data.message || (resp.ok ? 'Erledigt.' : 'Fehler'), resp.ok);
    if (resp.ok) setTimeout(function() {{ location.reload(); }}, 900);
  }} catch (e) {{
    salShowStorageBanner('Netzwerkfehler: ' + e, false);
  }}
}}
function salDockerToggleAll(checked) {{
  document.querySelectorAll('.docker-clean-cb').forEach(function(cb) {{ cb.checked = checked; }});
}}
function salDockerSelectSafe() {{
  document.querySelectorAll('tr[data-docker-risk]').forEach(function(tr) {{
    var cb = tr.querySelector('.docker-clean-cb');
    if (cb) cb.checked = tr.getAttribute('data-docker-risk') === 'safe';
  }});
}}
function salDockerDeleteOne(rel) {{
  if (!confirm('Datei/Ordner wirklich löschen?\\n' + rel)) return;
  salAgencyPost('/admin/storage/docker-clean', {{paths: [rel]}});
}}
function salDockerDeleteSelected() {{
  var paths = [];
  document.querySelectorAll('.docker-clean-cb:checked').forEach(function(cb) {{ paths.push(cb.value); }});
  if (!paths.length) {{ salShowStorageBanner('Bitte mindestens eine Datei auswählen.', false); return; }}
  if (!confirm(paths.length + ' ausgewählte Einträge wirklich löschen?')) return;
  salAgencyPost('/admin/storage/docker-clean', {{paths: paths}});
}}
function salDockerDeleteAllSafe() {{
  if (!confirm('Alle als sicher löschbar markierten Docker-Stack-Dateien jetzt löschen?')) return;
  salAgencyPost('/admin/storage/docker-clean', {{delete_all_safe: true}});
}}
function salAgencyDedup(hash) {{
  salAgencyPost('/admin/storage/deduplicate', {{target_hash: hash || ''}});
}}
function salAgencyCompressOne(scope, rel, kind) {{
  var preset = (document.getElementById('agency-compress-preset') || {{}}).value || 'balanced';
  salAgencyPost('/admin/storage/compress/file', {{scope: scope, rel_path: rel, media_kind: kind, preset: preset}});
}}
function salAgencyCompressBulk() {{
  var preset = (document.getElementById('agency-compress-preset') || {{}}).value || 'balanced';
  salAgencyPost('/admin/storage/compress/bulk', {{preset: preset}});
}}
</script>
"""


def install_agency_storage_routes(
    app,
    session_factory: Callable,
    get_current_user: Callable,
    storage_roots: Dict[str, Path],
    stack_root: Optional[Path] = None,
) -> None:
    def _require_admin(request: Request, db):
        user = get_current_user(request, db)
        if not user or getattr(user, "role", "") != "admin":
            raise HTTPException(403, "Nur für Administratoren.")
        return user

    @app.get("/admin/storage/overview")
    def agency_storage_overview_api(request: Request):
        with session_factory() as db:
            _require_admin(request, db)
            return JSONResponse(collect_agency_storage_overview(db, storage_roots, stack_root))

    @app.post("/admin/storage/settings")
    async def agency_storage_save_settings(request: Request):
        form = await request.form()
        with session_factory() as db:
            _require_admin(request, db)
            _set_setting(db, "storage_quota_gb", str(form.get("storage_quota_gb") or "100"))
            _set_setting(db, "storage_warn_percent", str(form.get("storage_warn_percent") or "80"))
            _set_setting(db, "compression_max_threads", str(form.get("compression_max_threads") or "0"))
            _set_setting(db, "compression_cooldown_seconds", str(form.get("compression_cooldown_seconds") or "2"))
            _set_setting(db, "compression_window_start", _parse_hhmm(str(form.get("compression_window_start") or "00:00"), "00:00"))
            _set_setting(db, "compression_window_end", _parse_hhmm(str(form.get("compression_window_end") or "06:00"), "06:00"))
            _set_setting(db, "compression_schedule_enabled", "1" if form.get("compression_schedule_enabled") == "1" else "0")
            _set_setting(db, "auto_dedup_on_nightly", "1" if form.get("auto_dedup_on_nightly") == "1" else "0")
            db.commit()
        _schedule_wakeup_event.set()
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/?tab=admin&sec=storage", status_code=303)

    @app.post("/admin/storage/deduplicate")
    async def agency_storage_deduplicate(request: Request):
        payload = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        target_hash = str((payload or {}).get("target_hash") or "").strip()
        with session_factory() as db:
            _require_admin(request, db)
        res = deduplicate_agency_files(storage_roots, target_hash=target_hash)
        return JSONResponse(
            {
                "ok": True,
                "linked_files": res["linked_files"],
                "freed_bytes": res["freed_bytes"],
                "errors": res["errors"],
                "message": f"{res['linked_files']} Duplikate verknüpft ({format_bytes(res['freed_bytes'])} gespart).",
            }
        )

    @app.post("/admin/storage/compress/file")
    async def agency_storage_compress_file(request: Request):
        payload = await request.json()
        scope = str(payload.get("scope") or "").strip()
        rel_path = str(payload.get("rel_path") or "").strip()
        media_kind = str(payload.get("media_kind") or "image").strip()
        preset = resolve_preset_key(str(payload.get("preset") or "balanced"))
        if scope not in storage_roots:
            raise HTTPException(400, "Ungültiger Speicherbereich.")
        with session_factory() as db:
            _require_admin(request, db)
            jid = enqueue_agency_file_compression(db, scope, rel_path, media_kind, preset)
        _ensure_worker(session_factory, storage_roots)
        _job_queue.put(jid)
        return JSONResponse({"ok": True, "job_id": jid, "message": f"Komprimierung eingereiht ({rel_path})."})

    @app.post("/admin/storage/compress/bulk")
    async def agency_storage_compress_bulk(request: Request):
        payload = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        preset = resolve_preset_key(str((payload or {}).get("preset") or "balanced"))
        with session_factory() as db:
            _require_admin(request, db)
            candidates = scan_agency_compressible_media(storage_roots, limit=60)
            jids = [
                enqueue_agency_file_compression(db, c["scope"], c["rel"], c["kind"], preset)
                for c in candidates
            ]
        _ensure_worker(session_factory, storage_roots)
        for jid in jids:
            _job_queue.put(jid)
        return JSONResponse({"ok": True, "queued": len(jids), "message": f"{len(jids)} Mediendateien eingereiht ({preset})."})

    @app.post("/admin/storage/run-now")
    async def agency_storage_run_now(request: Request):
        with session_factory() as db:
            _require_admin(request, db)
        _ensure_worker(session_factory, storage_roots)
        _force_run_now_event.set()
        _schedule_wakeup_event.set()
        return JSONResponse({"ok": True, "message": "Komprimierungs-Warteschlange sofort gestartet."})

    @app.post("/admin/storage/stop")
    async def agency_storage_stop(request: Request):
        with session_factory() as db:
            _require_admin(request, db)
        res = stop_active_and_queued_jobs(session_factory)
        return JSONResponse({"ok": True, "message": f"Gestoppt ({res['cancelled']} Jobs abgebrochen)."})

    @app.post("/admin/storage/docker-clean")
    async def agency_storage_docker_clean(request: Request):
        payload = await request.json()
        with session_factory() as db:
            user = _require_admin(request, db)
            root = stack_root or resolve_stack_root()
            if payload.get("delete_all_safe"):
                scan = scan_docker_stack_unimportant_files(root)
                paths = [item["rel"] for item in scan["items"] if item["risk"] == "safe"]
            else:
                paths = [str(p) for p in (payload.get("paths") or [])]
            res = delete_docker_stack_unimportant_files(
                db,
                paths,
                deleted_by=getattr(user, "username", "admin"),
                stack_root=root,
            )
        return JSONResponse(
            {
                "ok": True,
                "deleted_count": len(res["deleted"]),
                "freed_bytes": res["freed_bytes"],
                "errors": res["errors"],
                "message": f"{len(res['deleted'])} Einträge gelöscht ({format_bytes(res['freed_bytes'])} freigegeben).",
            }
        )
