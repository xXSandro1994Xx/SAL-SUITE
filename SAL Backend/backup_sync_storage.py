# ==============================================================================
# SAL Backend – Backup, Server-Sync (rsync + Empfänger-API) & Speicher-Optimierung
# ==============================================================================
# Features:
#   1. Backup: PostgreSQL-Datenbank + Server-/Konfigurationsdateien + optional
#      auswählbarer SAL DATA Ordner (mit Größenanzeige & Streaming-TAR für
#      sehr große Medien-Dateien ohne RAM-Spitzen).
#   2. Server-Sync (rsync): Synchronisiert DB, Software & SAL DATA auf einen
#      zweiten Server (mit -aH --partial --inplace) + Empfänger-Modus mit
#      eigener REST-API-Schnittstelle (/api/sync/status, /prepare, /notify-complete).
#   3. Speicher-Optimierung (Deduplizierer): Findet doppelte Dateien über die
#      gesamte Instanz (Musik, Videos, Cloud, Photos, Social, Artist...) via
#      Größe -> Partial-Hash -> SHA-256 und verknüpft sie atomar per Hardlink.
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse


def _fmt_bytes(num: int) -> str:
    n = float(max(0, int(num or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            return f"{n:.2f} {unit}" if unit in ("GB", "TB") else (f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B")
        n /= 1024.0
    return f"{n:.2f} TB"


def _dir_size_fast(path: Path, exclude_names: set[str] | None = None) -> tuple[int, int]:
    """Berechnet (Gesamtbytes, Dateianzahl) zügig ohne doppelte Inodes doppelt zu zählen."""
    total = 0
    count = 0
    seen_inodes: set[tuple[int, int]] = set()
    excl = exclude_names or set()
    if not path.exists():
        return 0, 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.name in excl:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            ino_key = (st.st_dev, st.st_ino)
                            if ino_key not in seen_inodes:
                                seen_inodes.add(ino_key)
                                total += st.st_size
                            count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, count


def register_backup_sync_storage_routes(
    app: FastAPI,
    *,
    compose_dir: Path,
    data_dir: Path,
    public_base_url: str,
    require_admin: Callable[[Request], Any],
    render_page: Callable[..., HTMLResponse],
    url_fn: Callable[[Request, str], str],
    base_fn: Callable[[Request], str],
    load_state: Callable[[], dict[str, Any]],
    save_state: Callable[[dict[str, Any]], None],
    append_action_log: Callable[[dict[str, Any], str], None],
    read_version: Callable[[], str],
    compose_base_cmd: Callable[[], list[str] | None],
    resolve_compose_file: Callable[[], Path | None],
) -> None:
    sal_data_dir = compose_dir / "SAL DATA"
    backup_dir = sal_data_dir / "SAL Agency" / "backups"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        backup_dir = data_dir / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

    backup_job_file = data_dir / "backup_job_status.json"
    sync_job_file = data_dir / "sync_job_status.json"
    dedup_job_file = data_dir / "dedup_job_status.json"
    size_cache: dict[str, Any] = {"ts": 0.0, "data": None}

    # ------------------------------------------------------------------
    # Multi-Worker-sicherer Job-Status (JSON-Datei in DATA_DIR)
    # ------------------------------------------------------------------
    def _save_job(path: Path, job: dict[str, Any]) -> None:
        try:
            job["updated_at"] = time.time()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def _load_job(path: Path) -> dict[str, Any]:
        default = {"running": False, "percent": 0, "step": "Bereit", "done": False, "ok": True, "logs": [], "result": {}, "updated_at": 0.0}
        try:
            if path.exists():
                d = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    merged = {**default, **d}
                    if merged.get("running") and merged.get("updated_at") and (time.time() - float(merged["updated_at"])) > 3600:
                        merged["running"] = False
                    return merged
        except Exception:
            pass
        return default

    def _job_log(path: Path, job: dict[str, Any], pct: int, step: str, line: str = "") -> None:
        job["percent"] = pct
        job["step"] = step
        if line:
            ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
            job.setdefault("logs", []).append(f"[{ts}] {line}")
            if len(job["logs"]) > 250:
                job["logs"] = job["logs"][-250:]
        _save_job(path, job)

    # ------------------------------------------------------------------
    # Größen-Übersicht (gecacht 30s)
    # ------------------------------------------------------------------
    def _get_size_summary(force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and size_cache["data"] and (now - float(size_cache["ts"])) < 30.0:
            return size_cache["data"]

        db_bytes, db_files = _dir_size_fast(sal_data_dir / "SAL Agency" / "DB")
        srv_bytes, srv_files = _dir_size_fast(compose_dir, exclude_names={"SAL DATA", ".git", "node_modules", "__pycache__", ".venv", "venv"})
        sal_data_subs: list[dict[str, Any]] = []
        sal_data_total = 0
        sal_data_files = 0
        if sal_data_dir.is_dir():
            try:
                for entry in sorted(os.scandir(sal_data_dir), key=lambda e: e.name.lower()):
                    if entry.is_dir(follow_symlinks=False):
                        # Backups nicht rekursiv in die SAL-DATA-Größe einrechnen
                        excl = {"backups"} if entry.name == "SAL Agency" else set()
                        sz, cnt = _dir_size_fast(Path(entry.path), exclude_names=excl)
                        sal_data_total += sz
                        sal_data_files += cnt
                        sal_data_subs.append({"name": entry.name, "bytes": sz, "files": cnt, "human": _fmt_bytes(sz)})
            except OSError:
                pass

        try:
            du = shutil.disk_usage(str(compose_dir))
            disk_free, disk_total = du.free, du.total
        except OSError:
            disk_free, disk_total = 0, 0

        res = {
            "db_bytes": db_bytes,
            "db_human": _fmt_bytes(db_bytes),
            "server_bytes": srv_bytes,
            "server_files": srv_files,
            "server_human": _fmt_bytes(srv_bytes),
            "sal_data_bytes": sal_data_total,
            "sal_data_files": sal_data_files,
            "sal_data_human": _fmt_bytes(sal_data_total),
            "sal_data_subs": sal_data_subs,
            "disk_free": disk_free,
            "disk_free_human": _fmt_bytes(disk_free),
            "disk_total_human": _fmt_bytes(disk_total),
        }
        size_cache["ts"] = now
        size_cache["data"] = res
        return res

    # ------------------------------------------------------------------
    # Hilfsfunktion: PostgreSQL Dump via Docker Exec
    # ------------------------------------------------------------------
    def _dump_postgres_to(out_gz: Path, log_fn: Callable[[str], None]) -> bool:
        base_cmd = compose_base_cmd()
        cfile = resolve_compose_file()
        cmd = None
        if base_cmd and cfile:
            cmd = [*base_cmd, "-f", str(cfile), "exec", "-T", "database", "sh", "-c", "pg_dumpall -U agency | gzip -1"]
        elif shutil.which("docker"):
            # Fallback: finde laufenden Postgres-Container per Label
            ps = subprocess.run(
                ["docker", "ps", "--filter", "label=com.docker.compose.service=database", "--format", "{{.ID}}"],
                capture_output=True, text=True, check=False, timeout=15,
            )
            cid = (ps.stdout or "").strip().splitlines()[0] if (ps.stdout or "").strip() else ""
            if cid:
                cmd = ["docker", "exec", cid, "sh", "-c", "pg_dumpall -U agency | gzip -1"]
        if not cmd:
            log_fn("⚠️ Datenbank-Container nicht über Docker erreichbar – DB-Dump übersprungen.")
            return False
        log_fn("Erstelle PostgreSQL-Komplettsicherung (pg_dumpall | gzip -1)...")
        with open(out_gz, "wb") as fh:
            proc = subprocess.run(cmd, cwd=str(compose_dir), stdout=fh, stderr=subprocess.PIPE, timeout=1800)
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="ignore")[-300:]
            log_fn(f"⚠️ pg_dumpall Fehler: {err}")
            try:
                out_gz.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        log_fn(f"✅ Datenbank-Dump erstellt ({_fmt_bytes(out_gz.stat().st_size)}).")
        return True

    # ------------------------------------------------------------------
    # Worker 1: Streaming-Backup (optimiert für große SAL DATA Dateien)
    # ------------------------------------------------------------------
    def _run_backup_worker(
        include_db: bool,
        include_server: bool,
        include_sal_data: bool,
        selected_subs: list[str],
        fast_uncompressed: bool,
    ) -> None:
        job: dict[str, Any] = {"running": True, "percent": 5, "step": "Initialisiere Backup...", "done": False, "ok": True, "logs": [], "result": {}}
        _save_job(backup_job_file, job)
        ts_str = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        ext = ".tar" if (include_sal_data and fast_uncompressed) else ".tar.gz"
        archive_name = f"sal-suite-backup-{ts_str}{ext}"
        archive_path = backup_dir / archive_name
        tmp_dump_dir = data_dir / f"tmp-bk-{ts_str}"
        try:
            tmp_dump_dir.mkdir(parents=True, exist_ok=True)
            _job_log(backup_job_file, job, 10, "Bereite Backup-Umfang vor...", f"Ziel-Archiv: {archive_name}")

            tar_inputs: list[str] = []
            if include_db:
                _job_log(backup_job_file, job, 20, "Sichere PostgreSQL-Datenbank...", "Starte Datenbank-Dump...")
                db_file = tmp_dump_dir / "postgres-all.sql.gz"
                if _dump_postgres_to(db_file, lambda m: _job_log(backup_job_file, job, 28, "Sichere PostgreSQL-Datenbank...", m)):
                    tar_inputs.extend(["-C", str(tmp_dump_dir), "postgres-all.sql.gz"])

            if include_server:
                _job_log(backup_job_file, job, 40, "Sammle Server- & Konfigurationsdateien...", "Füge Server-Dateien & .env hinzu (ohne SAL DATA / .git)...")
                srv_items = []
                for entry in sorted(os.scandir(compose_dir), key=lambda e: e.name.lower()):
                    if entry.name in {"SAL DATA", ".git", "node_modules", "__pycache__", ".venv", "venv"}:
                        continue
                    srv_items.append(entry.name)
                if srv_items:
                    tar_inputs.extend(["-C", str(compose_dir), *srv_items])

            if include_sal_data and sal_data_dir.is_dir():
                subs_to_pack = selected_subs or [e.name for e in os.scandir(sal_data_dir) if e.is_dir(follow_symlinks=False)]
                valid_subs = [s for s in subs_to_pack if (sal_data_dir / s).is_dir() and "/" not in s and "\\" not in s and ".." not in s]
                if valid_subs:
                    _job_log(
                        backup_job_file, job, 55,
                        f"Packe SAL DATA ({len(valid_subs)} Ordner)...",
                        f"Streaming-TAR ({'unkomprimiert/schnell' if fast_uncompressed else 'gzip'}) für: {', '.join(valid_subs)}",
                    )
                    tar_inputs.extend(["-C", str(compose_dir), "--exclude=SAL DATA/SAL Agency/backups", "--exclude=SAL DATA/SAL Agency/DB"])
                    for s in valid_subs:
                        tar_inputs.append(f"SAL DATA/{s}")

            if not tar_inputs:
                raise RuntimeError("Keine Backup-Bestandteile ausgewählt.")

            _job_log(backup_job_file, job, 65, "Schreibe Backup-Archiv (Streaming)...", "Starte tar-Prozess (ohne RAM-Zwischenspeicher)...")
            tar_flags = ["-cf", str(archive_path)] if (include_sal_data and fast_uncompressed) else ["-czf", str(archive_path)]
            # Nutze -H / Standard-TAR (erhält Hardlinks innerhalb des Archivs!)
            env = {**os.environ, "GZIP": "-1"}
            proc = subprocess.run(
                ["tar", "--warning=no-file-changed", "--ignore-failed-read", *tar_flags, *tar_inputs],
                capture_output=True, text=True, timeout=7200, env=env,
            )
            # tar gibt bei "file changed as we read it" gelegentlich Exit-Code 1 zurück, obwohl das Archiv vollständig ist
            if proc.returncode not in (0, 1) or not archive_path.exists():
                raise RuntimeError(f"tar fehlgeschlagen (Code {proc.returncode}): {(proc.stderr or proc.stdout)[-400:]}")

            final_sz = archive_path.stat().st_size
            job["done"] = True
            job["ok"] = True
            job["result"] = {"filename": archive_name, "size": final_sz, "size_human": _fmt_bytes(final_sz)}
            _job_log(backup_job_file, job, 100, f"✅ Backup abgeschlossen ({_fmt_bytes(final_sz)})", f"Gespeichert unter: {archive_name}")
            st = load_state()
            append_action_log(st, f"Backup erstellt: {archive_name} ({_fmt_bytes(final_sz)})")
        except Exception as exc:
            job["done"] = True
            job["ok"] = False
            _job_log(backup_job_file, job, job.get("percent", 0), "❌ Backup fehlgeschlagen", str(exc))
        finally:
            shutil.rmtree(tmp_dump_dir, ignore_errors=True)
            job["running"] = False
            _save_job(backup_job_file, job)

    # ------------------------------------------------------------------
    # Worker 2: Server-Sync mittels rsync (DB, Software & SAL DATA)
    # ------------------------------------------------------------------
    def _run_rsync_worker(cfg: dict[str, Any]) -> None:
        job: dict[str, Any] = {"running": True, "percent": 5, "step": "Initialisiere Server-Sync...", "done": False, "ok": True, "logs": [], "result": {}}
        _save_job(sync_job_file, job)
        try:
            if not shutil.which("rsync"):
                raise RuntimeError("rsync ist im sal-backend-Container nicht installiert. Bitte sal-backend einmal neu bauen.")
            host = str(cfg.get("target_host") or "").strip()
            port = int(cfg.get("target_port") or 22)
            user = str(cfg.get("target_user") or "root").strip()
            target_path = str(cfg.get("target_path") or "/opt/sal-suite").strip().rstrip("/")
            if not host:
                raise RuntimeError("Kein Ziel-Server (Host/IP) konfiguriert.")

            api_url = str(cfg.get("receiver_api_url") or "").strip().rstrip("/")
            api_token = str(cfg.get("receiver_api_token") or "").strip()
            if api_url and api_token:
                _job_log(sync_job_file, job, 12, "Kontaktiere Empfänger-API...", f"POST {api_url}/api/sync/prepare")
                try:
                    r = httpx.post(
                        f"{api_url}/api/sync/prepare",
                        headers={"Authorization": f"Bearer {api_token}"},
                        json={"source": public_base_url, "version": read_version()},
                        timeout=10.0, verify=False,
                    )
                    if r.status_code >= 400:
                        _job_log(sync_job_file, job, 15, "Hinweis Empfänger-API", f"⚠️ Empfänger-API antwortete HTTP {r.status_code}: {r.text[:160]}")
                    else:
                        d = r.json()
                        _job_log(sync_job_file, job, 18, "Empfänger bereit", f"✅ Empfänger bereit (Frei: {d.get('disk_free_human', '?')}, Ziel: {d.get('target_dir', target_path)})")
                except Exception as exc:
                    _job_log(sync_job_file, job, 15, "Hinweis Empfänger-API", f"⚠️ Empfänger-API nicht erreichbar ({exc}) – fahre direkt mit rsync fort.")

            if cfg.get("sync_db", True):
                _job_log(sync_job_file, job, 25, "Erstelle aktuellen DB-Dump für Sync...", "Dump nach SAL DATA/SAL Agency/backups/sync-latest.sql.gz")
                sync_dump = backup_dir / "sync-latest.sql.gz"
                _dump_postgres_to(sync_dump, lambda m: _job_log(sync_job_file, job, 30, "Datenbank-Dump", m))

            ssh_key_path = data_dir / "sync_ssh_key"
            ssh_parts = ["ssh", "-p", str(port), "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
            if ssh_key_path.is_file():
                try:
                    os.chmod(ssh_key_path, 0o600)
                except OSError:
                    pass
                ssh_parts.extend(["-i", str(ssh_key_path)])
            ssh_cmd = " ".join(ssh_parts)

            base_flags = ["-aH", "--partial", "--inplace", "--stats", "-e", ssh_cmd]
            if cfg.get("delete_extra"):
                base_flags.append("--delete")

            dest = f"{user}@{host}:{target_path}/"

            if cfg.get("sync_software", True):
                _job_log(sync_job_file, job, 45, "Synchronisiere Software & Konfiguration...", f"rsync -> {dest} (ohne SAL DATA)")
                cmd_sw = [
                    "rsync", *base_flags,
                    "--exclude=SAL DATA/", "--exclude=.git/", "--exclude=node_modules/", "--exclude=__pycache__/",
                    f"{compose_dir}/", dest,
                ]
                pr = subprocess.run(cmd_sw, capture_output=True, text=True, timeout=1800)
                if pr.returncode != 0:
                    raise RuntimeError(f"rsync (Software) fehlgeschlagen: {(pr.stderr or pr.stdout)[-400:]}")
                _job_log(sync_job_file, job, 60, "Software synchronisiert", "✅ Software & Konfiguration synchronisiert.")

            if cfg.get("sync_data", True) and sal_data_dir.is_dir():
                _job_log(sync_job_file, job, 68, "Synchronisiere SAL DATA (große Dateien)...", f"rsync -aH --partial --inplace -> {dest}SAL DATA/")
                cmd_data = [
                    "rsync", *base_flags,
                    "--exclude=SAL Agency/DB/",
                    f"{sal_data_dir}/", f"{dest}SAL DATA/",
                ]
                pr2 = subprocess.run(cmd_data, capture_output=True, text=True, timeout=7200)
                if pr2.returncode not in (0, 24):  # 24 = vanished source files during live sync
                    raise RuntimeError(f"rsync (SAL DATA) fehlgeschlagen: {(pr2.stderr or pr2.stdout)[-400:]}")
                tail = [ln.strip() for ln in (pr2.stdout or "").splitlines() if "Total transferred" in ln or "Number of regular files transferred" in ln]
                _job_log(sync_job_file, job, 90, "SAL DATA synchronisiert", "✅ " + (" | ".join(tail) if tail else "SAL DATA erfolgreich synchronisiert."))

            if api_url and api_token:
                try:
                    httpx.post(
                        f"{api_url}/api/sync/notify-complete",
                        headers={"Authorization": f"Bearer {api_token}"},
                        json={
                            "source": public_base_url,
                            "version": read_version(),
                            "synced_db": bool(cfg.get("sync_db")),
                            "synced_software": bool(cfg.get("sync_software")),
                            "synced_data": bool(cfg.get("sync_data")),
                        },
                        timeout=10.0, verify=False,
                    )
                except Exception:
                    pass

            job["done"] = True
            job["ok"] = True
            _job_log(sync_job_file, job, 100, "✅ Server-Sync erfolgreich abgeschlossen!", f"Ziel: {user}@{host}:{target_path}")
            st = load_state()
            append_action_log(st, f"rsync Server-Sync erfolgreich -> {user}@{host}:{target_path}")
        except Exception as exc:
            job["done"] = True
            job["ok"] = False
            _job_log(sync_job_file, job, job.get("percent", 0), "❌ Server-Sync fehlgeschlagen", str(exc))
        finally:
            job["running"] = False
            _save_job(sync_job_file, job)

    # ------------------------------------------------------------------
    # Worker 3: Speicher-Optimierung & Hardlink-Deduplizierer
    # ------------------------------------------------------------------
    def _partial_hash(fp: Path, size: int) -> str:
        h = hashlib.sha256()
        with open(fp, "rb") as f:
            h.update(f.read(65536))
            if size > 131072:
                f.seek(-65536, os.SEEK_END)
                h.update(f.read(65536))
        return h.hexdigest()

    def _full_sha256(fp: Path) -> str:
        h = hashlib.sha256()
        with open(fp, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

    def _run_dedup_worker(selected_subs: list[str], min_kb: int, apply_hardlinks: bool) -> None:
        job: dict[str, Any] = {"running": True, "percent": 5, "step": "Scanne SAL DATA...", "done": False, "ok": True, "logs": [], "result": {}}
        _save_job(dedup_job_file, job)
        try:
            min_bytes = max(4096, int(min_kb) * 1024)
            roots = [sal_data_dir / s for s in selected_subs if (sal_data_dir / s).is_dir() and "/" not in s and ".." not in s]
            if not roots and sal_data_dir.is_dir():
                roots = [sal_data_dir]

            _job_log(dedup_job_file, job, 10, "Stufe 1/3: Gruppiere nach Dateigröße...", f"Mindestgröße: {_fmt_bytes(min_bytes)} | Ordner: {len(roots)}")
            skip_dirs = {"DB", "postgres", "postgresql", "backups", ".git", "temp", "tmp", "whisper-cache", "restreamer-config", "restreamer-data"}
            by_size: dict[int, list[tuple[Path, int, int]]] = {}
            total_scanned = 0
            already_linked_saved = 0
            seen_inodes_all: dict[tuple[int, int], int] = {}

            for root in roots:
                stack = [root]
                while stack:
                    cur = stack.pop()
                    try:
                        with os.scandir(cur) as it:
                            for entry in it:
                                try:
                                    if entry.is_symlink():
                                        continue
                                    if entry.is_dir(follow_symlinks=False):
                                        if entry.name not in skip_dirs:
                                            stack.append(Path(entry.path))
                                    elif entry.is_file(follow_symlinks=False):
                                        st = entry.stat(follow_symlinks=False)
                                        total_scanned += 1
                                        if st.st_size < min_bytes:
                                            continue
                                        ik = (st.st_dev, st.st_ino)
                                        if ik in seen_inodes_all:
                                            already_linked_saved += st.st_size
                                        else:
                                            seen_inodes_all[ik] = st.st_size
                                        by_size.setdefault(st.st_size, []).append((Path(entry.path), st.st_dev, st.st_ino))
                                except OSError:
                                    continue
                    except OSError:
                        continue

            # Nur Größengruppen mit mindestens 2 verschiedenen Inodes weiterprüfen
            cand_groups = []
            for sz, items in by_size.items():
                unique_inodes = {(d, i) for _, d, i in items}
                if len(unique_inodes) >= 2:
                    cand_groups.append((sz, items))
            cand_groups.sort(key=lambda x: x[0] * len(x[1]), reverse=True)
            _job_log(dedup_job_file, job, 35, "Stufe 2/3: Schnell-Hash (Anfang + Ende)...", f"{total_scanned} Dateien geprüft, {len(cand_groups)} Größen-Kandidaten.")

            # Stufe 2: Partial-Hash
            partial_groups: list[tuple[int, list[tuple[Path, int, int]]]] = []
            for sz, items in cand_groups:
                p_map: dict[str, list[tuple[Path, int, int]]] = {}
                for fp, dev, ino in items:
                    try:
                        ph = _partial_hash(fp, sz)
                        p_map.setdefault(ph, []).append((fp, dev, ino))
                    except OSError:
                        continue
                for plist in p_map.values():
                    if len({(d, i) for _, d, i in plist}) >= 2:
                        partial_groups.append((sz, plist))

            _job_log(dedup_job_file, job, 60, "Stufe 3/3: Vollständiger SHA-256 Vergleich...", f"{len(partial_groups)} Gruppen für exakte SHA-256-Prüfung.")
            dup_groups: list[dict[str, Any]] = []
            total_reclaimable = 0
            total_dup_files = 0
            linked_count = 0
            linked_bytes = 0
            cross_dev_skipped = 0

            for idx_g, (sz, plist) in enumerate(partial_groups):
                if idx_g % 10 == 0 and partial_groups:
                    pct = 60 + int((idx_g / len(partial_groups)) * 35)
                    _job_log(dedup_job_file, job, pct, f"Prüfe Gruppe {idx_g + 1}/{len(partial_groups)}...")
                h_map: dict[str, list[tuple[Path, int, int]]] = {}
                for fp, dev, ino in plist:
                    try:
                        fh = _full_sha256(fp)
                        h_map.setdefault(fh, []).append((fp, dev, ino))
                    except OSError:
                        continue
                for sha, flist in h_map.items():
                    # Gruppiere nach eindeutigem Inode (erster Vertreter pro Inode)
                    by_ino: dict[tuple[int, int], list[Path]] = {}
                    for fp, dev, ino in flist:
                        by_ino.setdefault((dev, ino), []).append(fp)
                    if len(by_ino) < 2:
                        continue
                    ino_keys = list(by_ino.keys())
                    master_dev, master_ino = ino_keys[0]
                    master_path = by_ino[(master_dev, master_ino)][0]
                    dups_for_group = []
                    for ik in ino_keys[1:]:
                        dup_dev, _ = ik
                        for dup_path in by_ino[ik]:
                            total_dup_files += 1
                            total_reclaimable += sz
                            dups_for_group.append(str(dup_path.relative_to(compose_dir)))
                            if apply_hardlinks:
                                if dup_dev != master_dev:
                                    cross_dev_skipped += 1
                                    continue
                                tmp_link = dup_path.with_name(f".sal-dedup-{secrets.token_hex(6)}.tmp")
                                try:
                                    os.link(master_path, tmp_link)
                                    os.replace(tmp_link, dup_path)
                                    linked_count += 1
                                    linked_bytes += sz
                                except OSError:
                                    try:
                                        tmp_link.unlink(missing_ok=True)
                                    except OSError:
                                        pass
                    if len(dup_groups) < 40:
                        dup_groups.append({
                            "size": sz,
                            "size_human": _fmt_bytes(sz),
                            "master": str(master_path.relative_to(compose_dir)),
                            "duplicates": dups_for_group[:5],
                            "count": len(dups_for_group),
                        })

            job["done"] = True
            job["ok"] = True
            job["result"] = {
                "applied": apply_hardlinks,
                "scanned_files": total_scanned,
                "dup_files": total_dup_files,
                "reclaimable_bytes": total_reclaimable,
                "reclaimable_human": _fmt_bytes(total_reclaimable),
                "already_linked_human": _fmt_bytes(already_linked_saved),
                "linked_count": linked_count,
                "linked_human": _fmt_bytes(linked_bytes),
                "cross_dev_skipped": cross_dev_skipped,
                "samples": dup_groups,
            }
            if apply_hardlinks:
                msg = f"✅ {linked_count} doppelte Dateien per Hardlink verknüpft – {_fmt_bytes(linked_bytes)} Speicher freigegeben!"
                st = load_state()
                append_action_log(st, f"Speicher-Optimierung: {linked_count} Hardlinks erstellt ({_fmt_bytes(linked_bytes)} gespart)")
                size_cache["ts"] = 0.0
            else:
                msg = f"🔍 Analyse fertig: {total_dup_files} Duplikate gefunden – {_fmt_bytes(total_reclaimable)} einsparbar (bereits per Hardlink gespart: {_fmt_bytes(already_linked_saved)})."
            _job_log(dedup_job_file, job, 100, msg, msg)
        except Exception as exc:
            job["done"] = True
            job["ok"] = False
            _job_log(dedup_job_file, job, job.get("percent", 0), "❌ Speicher-Optimierung fehlgeschlagen", str(exc))
        finally:
            job["running"] = False
            _save_job(dedup_job_file, job)

    # ------------------------------------------------------------------
    # Hilfsfunktion: Sync-Config laden/initialisieren
    # ------------------------------------------------------------------
    def _get_sync_cfg() -> dict[str, Any]:
        st = load_state()
        cfg = dict(st.get("server_sync") or {})
        if not cfg.get("receiver_token"):
            cfg["receiver_token"] = secrets.token_urlsafe(32)
            st["server_sync"] = cfg
            save_state(st)
        cfg.setdefault("target_host", "")
        cfg.setdefault("target_port", 22)
        cfg.setdefault("target_user", "root")
        cfg.setdefault("target_path", "/opt/sal-suite")
        cfg.setdefault("receiver_api_url", "")
        cfg.setdefault("receiver_api_token", "")
        cfg.setdefault("sync_db", True)
        cfg.setdefault("sync_software", True)
        cfg.setdefault("sync_data", True)
        cfg.setdefault("delete_extra", False)
        cfg.setdefault("receiver_enabled", False)
        cfg.setdefault("receiver_target_dir", str(compose_dir))
        return cfg

    # ------------------------------------------------------------------
    # Hauptseite: /backup-sync (3 Tabs: Backup | Server-Sync | Speicher-Optimierung)
    # ------------------------------------------------------------------
    @app.get("/backup-sync", response_class=HTMLResponse)
    def backup_sync_page(request: Request, tab: str = "backup", refresh: str = "", flash: str = "", error: str = ""):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return auth
        b = base_fn(request)
        active_tab = tab if tab in ("backup", "sync", "storage") else "backup"
        sizes = _get_size_summary(force=(refresh == "1"))

        tabs_html = f"""
        <div class="card" style="padding:12px 16px;margin-bottom:16px;">
          <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;justify-content:space-between;">
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <a class="btn {'btn-primary' if active_tab == 'backup' else ''}" href="{b}/backup-sync?tab=backup">💾 Backup (DB &amp; SAL DATA)</a>
              <a class="btn {'btn-primary' if active_tab == 'sync' else ''}" href="{b}/backup-sync?tab=sync">🔄 Server-Sync (rsync &amp; API)</a>
              <a class="btn {'btn-primary' if active_tab == 'storage' else ''}" href="{b}/backup-sync?tab=storage">⚡ Speicher-Optimierung (Deduplizierer)</a>
            </div>
            <a class="btn btn-sm" href="{b}/backup-sync?tab={active_tab}&refresh=1">📏 Größen neu berechnen</a>
          </div>
        </div>"""

        kpi_html = f"""
        <div class="grid-kpi">
          <div class="card"><div class="kpi-val">{html.escape(sizes['db_human'])}</div><div class="kpi-lbl">Datenbank (PostgreSQL)</div></div>
          <div class="card"><div class="kpi-val">{html.escape(sizes['server_human'])}</div><div class="kpi-lbl">Server &amp; Software ({sizes['server_files']} Dateien)</div></div>
          <div class="card"><div class="kpi-val">{html.escape(sizes['sal_data_human'])}</div><div class="kpi-lbl">SAL DATA ({sizes['sal_data_files']} Dateien)</div></div>
          <div class="card"><div class="kpi-val">{html.escape(sizes['disk_free_human'])}</div><div class="kpi-lbl">Freier Speicher (von {html.escape(sizes['disk_total_human'])})</div></div>
        </div>"""

        if active_tab == "backup":
            bjob = _load_job(backup_job_file)
            sub_checks = "".join(
                f'<label style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border:1px solid #e2e8f0;border-radius:8px;font-weight:500;">'
                f'<span style="display:flex;align-items:center;gap:8px;"><input type="checkbox" class="sal-sub-cb" value="{html.escape(s["name"])}" checked> 📁 {html.escape(s["name"])}</span>'
                f'<span class="badge badge-info">{html.escape(s["human"])} ({s["files"]} Dateien)</span></label>'
                for s in sizes["sal_data_subs"]
            )

            backups_list = []
            try:
                for bf in sorted(backup_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                    if bf.is_file() and (bf.name.endswith(".tar") or bf.name.endswith(".tar.gz") or bf.name.endswith(".sql.gz")):
                        st_f = bf.stat()
                        dt_s = datetime.fromtimestamp(st_f.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                        backups_list.append(
                            f'<tr><td><code>{html.escape(bf.name)}</code></td>'
                            f'<td><strong>{_fmt_bytes(st_f.st_size)}</strong></td>'
                            f'<td>{dt_s}</td>'
                            f'<td><div class="actions-inline">'
                            f'<a class="btn btn-sm btn-primary" href="{b}/backup-sync/download/{quote(bf.name)}">⬇️ Download</a>'
                            f'<form method="post" action="{b}/backup-sync/delete/{quote(bf.name)}" style="display:inline;">'
                            f'<button class="btn btn-sm btn-danger" type="submit" onclick="return confirm(\'Backup wirklich löschen?\');">🗑️</button></form>'
                            f'</div></td></tr>'
                        )
            except OSError:
                pass

            tab_body = f"""
            <div class="card">
              <h2 style="margin-top:0;">💾 Neues Backup erstellen</h2>
              <p class="muted" style="margin-top:0;">Optimiert für sehr große Medien-Dateien: Streaming-TAR schreibt direkt auf die Festplatte ohne RAM-Engpass.</p>
              <div style="display:grid;gap:10px;margin-bottom:14px;">
                <label style="display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;">
                  <span><input type="checkbox" id="bkDb" checked> <strong>🗄️ Datenbank sichern</strong> (kompletter PostgreSQL-Dump aller Plattformen)</span>
                  <span class="badge badge-ok">~ {html.escape(sizes['db_human'])}</span>
                </label>
                <label style="display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;">
                  <span><input type="checkbox" id="bkServer" checked> <strong>⚙️ Server- &amp; Konfigurationsdateien</strong> (.env, docker-compose.yml, Programmcode)</span>
                  <span class="badge badge-ok">~ {html.escape(sizes['server_human'])}</span>
                </label>
                <div style="border:1px solid #cbd5e1;border-radius:10px;padding:12px;background:#f8fafc;">
                  <label style="display:flex;align-items:center;justify-content:space-between;cursor:pointer;">
                    <span><input type="checkbox" id="bkSalData" onchange="document.getElementById('bkSalSubs').style.display=this.checked?'grid':'none'"> <strong>📦 SAL DATA Ordner mit sichern</strong> (Videos, Musik, Cloud, Fotos, Social...)</span>
                    <span class="badge badge-warn">~ {html.escape(sizes['sal_data_human'])}</span>
                  </label>
                  <div id="bkSalSubs" style="display:none;gap:6px;margin-top:12px;padding-top:10px;border-top:1px solid #e2e8f0;">
                    <label style="display:flex;align-items:center;gap:8px;font-size:13px;color:#334155;margin-bottom:6px;">
                      <input type="checkbox" id="bkFastTar" checked>
                      <strong>Großdatei-Optimierung (unkomprimiertes Streaming-TAR)</strong> – 10x schneller für Videos/Audio/Fotos
                    </label>
                    {sub_checks or '<p class="muted">Kein SAL DATA Unterordner gefunden.</p>'}
                  </div>
                </div>
              </div>
              <button type="button" id="bkStartBtn" class="btn btn-primary" onclick="startBackupJob()">💾 Backup jetzt starten</button>
            </div>

            <div id="bkProgCard" class="card" style="display:{'block' if (bjob['running'] or bjob['logs']) else 'none'};">
              <div style="display:flex;justify-content:space-between;margin-bottom:8px;">
                <strong id="bkStep">{html.escape(str(bjob['step']))}</strong>
                <strong id="bkPct" style="color:#2563eb;">{int(bjob['percent'])}%</strong>
              </div>
              <div style="height:12px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin-bottom:12px;">
                <div id="bkBar" style="height:100%;width:{int(bjob['percent'])}%;background:linear-gradient(90deg,#2563eb,#06b6d4);transition:width .3s;"></div>
              </div>
              <pre id="bkLogs" style="background:#0f172a;color:#e2e8f0;padding:12px;border-radius:10px;max-height:240px;overflow:auto;font-size:12.5px;margin:0;">{html.escape(chr(10).join(bjob['logs']))}</pre>
            </div>

            <div class="card">
              <h2 style="margin-top:0;">📂 Vorhandene Backups ({len(backups_list)})</h2>
              <div class="table-wrap"><table>
                <thead><tr><th>Datei</th><th>Größe</th><th>Erstellt</th><th>Aktionen</th></tr></thead>
                <tbody>{''.join(backups_list) or '<tr><td colspan="4" class="muted">Noch keine Backups vorhanden.</td></tr>'}</tbody>
              </table></div>
            </div>

            <script>
            (function(){{
              var t = null;
              async function poll(){{
                try {{
                  var r = await fetch('{b}/backup-sync/backup-status?t=' + Date.now(), {{cache:'no-store'}});
                  var d = await r.json();
                  document.getElementById('bkProgCard').style.display = 'block';
                  document.getElementById('bkStep').textContent = d.step || '';
                  document.getElementById('bkPct').textContent = (d.percent || 0) + '%';
                  document.getElementById('bkBar').style.width = (d.percent || 0) + '%';
                  var lb = document.getElementById('bkLogs');
                  lb.textContent = (d.logs || []).join('\\n');
                  lb.scrollTop = lb.scrollHeight;
                  var btn = document.getElementById('bkStartBtn');
                  if (d.running) {{ btn.disabled = true; btn.textContent = '⏳ Backup läuft...'; }}
                  else {{ btn.disabled = false; btn.textContent = '💾 Backup jetzt starten'; if (t) {{ clearInterval(t); t = null; location.reload(); }} }}
                }} catch(_) {{}}
              }}
              window.startBackupJob = async function(){{
                var subs = Array.from(document.querySelectorAll('.sal-sub-cb:checked')).map(x => x.value);
                var fd = new FormData();
                fd.append('include_db', document.getElementById('bkDb').checked ? '1' : '0');
                fd.append('include_server', document.getElementById('bkServer').checked ? '1' : '0');
                fd.append('include_sal_data', document.getElementById('bkSalData').checked ? '1' : '0');
                fd.append('fast_uncompressed', document.getElementById('bkFastTar').checked ? '1' : '0');
                fd.append('selected_subs', subs.join(','));
                await fetch('{b}/backup-sync/backup-start', {{method:'POST', body:fd}});
                poll();
                if (!t) t = setInterval(poll, 1500);
              }};
              if ({'true' if bjob['running'] else 'false'}) t = setInterval(poll, 1500);
            }})();
            </script>"""

        elif active_tab == "sync":
            cfg = _get_sync_cfg()
            sjob = _load_job(sync_job_file)
            ssh_key_exists = (data_dir / "sync_ssh_key").is_file()
            recv_en = bool(cfg.get("receiver_enabled"))
            recv_tok = str(cfg.get("receiver_token") or "")
            api_base = f"{public_base_url}/SALBackend/api/sync"
            rsync_cmd_example = f"rsync -aH --partial --inplace -e 'ssh -p {int(cfg.get('target_port') or 22)}' ./ {cfg.get('target_user') or 'root'}@{cfg.get('target_host') or 'BACKUP-SERVER-IP'}:{cfg.get('target_path') or '/opt/sal-suite'}/"
            last_recv = cfg.get("last_received_sync") or {}
            last_recv_html = (
                f'<div class="alert alert-ok" style="margin-top:10px;">Letzter empfangener Sync: <strong>{html.escape(str(last_recv.get("at") or "-"))}</strong> von <code>{html.escape(str(last_recv.get("source") or "-"))}</code> (v{html.escape(str(last_recv.get("version") or "?"))})</div>'
                if last_recv else ""
            )

            tab_body = f"""
            <div class="card">
              <h2 style="margin-top:0;">📤 Sender: Mit zweitem Server per <code>rsync</code> synchronisieren</h2>
              <p class="muted" style="margin-top:0;">Synchronisiert Datenbank-Dump, Software und <code>SAL DATA</code> inkrementell per <code>rsync -aH --partial --inplace</code> (erhält Hardlinks &amp; setzt große Dateien nach Abbruch fort).</p>
              <form method="post" action="{b}/backup-sync/sync-save" style="display:flex;flex-direction:column;gap:12px;">
                <div class="form-grid">
                  <div><label>Ziel-Server (IP oder Domain)</label><input type="text" name="target_host" value="{html.escape(str(cfg['target_host']))}" placeholder="z. B. 192.168.1.50 oder backup.sal-sys.de"></div>
                  <div><label>SSH-Port</label><input type="number" name="target_port" value="{int(cfg['target_port'])}" min="1" max="65535"></div>
                  <div><label>SSH-Benutzer</label><input type="text" name="target_user" value="{html.escape(str(cfg['target_user']))}" placeholder="root"></div>
                  <div><label>Ziel-Pfad auf dem Empfänger-Server</label><input type="text" name="target_path" value="{html.escape(str(cfg['target_path']))}" placeholder="/opt/sal-suite"></div>
                </div>
                <div class="form-grid">
                  <div><label>Empfänger-Backend URL (optional für API-Handshakes)</label><input type="url" name="receiver_api_url" value="{html.escape(str(cfg['receiver_api_url']))}" placeholder="https://backup.domain.de/SALBackend"></div>
                  <div><label>Empfänger-API-Token</label><input type="password" name="receiver_api_token" value="{html.escape(str(cfg['receiver_api_token']))}" placeholder="Token vom Empfänger-Server"></div>
                </div>
                <div>
                  <label>SSH Private Key (optional – leer lassen um gespeicherten Key zu behalten{' · ✅ Key hinterlegt' if ssh_key_exists else ''})</label>
                  <textarea name="ssh_private_key" rows="3" placeholder="-----BEGIN OPENSSH PRIVATE KEY-----&#10;..."></textarea>
                </div>
                <div style="display:flex;gap:16px;flex-wrap:wrap;">
                  <label><input type="checkbox" name="sync_db" value="1" {'checked' if cfg['sync_db'] else ''}> 🗄️ Datenbank (Dump)</label>
                  <label><input type="checkbox" name="sync_software" value="1" {'checked' if cfg['sync_software'] else ''}> ⚙️ Software &amp; .env</label>
                  <label><input type="checkbox" name="sync_data" value="1" {'checked' if cfg['sync_data'] else ''}> 📦 SAL DATA</label>
                  <label><input type="checkbox" name="delete_extra" value="1" {'checked' if cfg['delete_extra'] else ''}> 🧹 Gelöschte Dateien am Ziel entfernen (--delete)</label>
                </div>
                <div class="actions-inline">
                  <button class="btn btn-primary" type="submit">💾 Sync-Konfiguration speichern</button>
                  <button class="btn" type="button" onclick="startSyncJob()">🔄 Sync jetzt starten</button>
                </div>
              </form>
              <div style="margin-top:12px;">
                <small class="muted">Manueller rsync-Befehl:</small>
                <pre style="background:#0f172a;color:#e2e8f0;padding:10px;border-radius:8px;overflow:auto;font-size:12px;margin:4px 0 0;">{html.escape(rsync_cmd_example)}</pre>
              </div>
            </div>

            <div id="syncProgCard" class="card" style="display:{'block' if (sjob['running'] or sjob['logs']) else 'none'};">
              <div style="display:flex;justify-content:space-between;margin-bottom:8px;">
                <strong id="syncStep">{html.escape(str(sjob['step']))}</strong>
                <strong id="syncPct" style="color:#2563eb;">{int(sjob['percent'])}%</strong>
              </div>
              <div style="height:12px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin-bottom:12px;">
                <div id="syncBar" style="height:100%;width:{int(sjob['percent'])}%;background:linear-gradient(90deg,#2563eb,#06b6d4);transition:width .3s;"></div>
              </div>
              <pre id="syncLogs" style="background:#0f172a;color:#e2e8f0;padding:12px;border-radius:10px;max-height:240px;overflow:auto;font-size:12.5px;margin:0;">{html.escape(chr(10).join(sjob['logs']))}</pre>
            </div>

            <div class="card" style="border:2px solid {'#16a34a' if recv_en else '#e2e8f0'};">
              <h2 style="margin-top:0;">📥 Empfänger-Modus &amp; API-Schnittstelle (Diesen Server als Backup-Ziel nutzen)</h2>
              <p class="muted" style="margin-top:0;">Aktiviere diesen Modus auf dem zweiten Server, damit der Haupt-Server per API Status prüfen, Sync vorbereiten und Abschlüsse melden kann.</p>
              <form method="post" action="{b}/backup-sync/receiver-save" style="display:flex;flex-direction:column;gap:12px;">
                <label style="display:flex;align-items:center;gap:10px;font-size:15px;">
                  <input type="checkbox" name="receiver_enabled" value="1" {'checked' if recv_en else ''}>
                  <strong>Diesen Server als Sync-Empfänger aktivieren</strong>
                </label>
                <div class="form-grid">
                  <div><label>Lokales Zielverzeichnis</label><input type="text" name="receiver_target_dir" value="{html.escape(str(cfg['receiver_target_dir']))}"></div>
                  <div><label>API-Sync-Token (Bearer Auth)</label><input type="text" readonly value="{html.escape(recv_tok)}" onclick="this.select()"></div>
                </div>
                <div class="actions-inline">
                  <button class="btn btn-primary" type="submit">💾 Empfänger-Einstellungen speichern</button>
                  <button class="btn" type="submit" name="rotate_token" value="1">🔑 Neues API-Token generieren</button>
                </div>
              </form>
              {last_recv_html}
              <div style="margin-top:14px;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;">
                <strong>🔌 Sync-API Endpunkte (Header: <code>Authorization: Bearer {html.escape(recv_tok[:10])}...</code>)</strong>
                <ul style="margin:8px 0 0 18px;font-size:13px;line-height:1.7;">
                  <li><code>GET {html.escape(api_base)}/status</code> – Status, Version, freier Speicher &amp; rsync-Prüfung</li>
                  <li><code>POST {html.escape(api_base)}/prepare</code> – Zielordner prüfen &amp; Sync anmelden</li>
                  <li><code>POST {html.escape(api_base)}/notify-complete</code> – Abgeschlossenen Sync protokollieren</li>
                </ul>
              </div>
            </div>

            <script>
            (function(){{
              var t = null;
              async function poll(){{
                try {{
                  var r = await fetch('{b}/backup-sync/sync-status?t=' + Date.now(), {{cache:'no-store'}});
                  var d = await r.json();
                  document.getElementById('syncProgCard').style.display = 'block';
                  document.getElementById('syncStep').textContent = d.step || '';
                  document.getElementById('syncPct').textContent = (d.percent || 0) + '%';
                  document.getElementById('syncBar').style.width = (d.percent || 0) + '%';
                  var lb = document.getElementById('syncLogs');
                  lb.textContent = (d.logs || []).join('\\n');
                  lb.scrollTop = lb.scrollHeight;
                  if (!d.running && t) {{ clearInterval(t); t = null; }}
                }} catch(_) {{}}
              }}
              window.startSyncJob = async function(){{
                if (!confirm('rsync Server-Sync jetzt starten?')) return;
                await fetch('{b}/backup-sync/sync-start', {{method:'POST'}});
                poll();
                if (!t) t = setInterval(poll, 1500);
              }};
              if ({'true' if sjob['running'] else 'false'}) t = setInterval(poll, 1500);
            }})();
            </script>"""

        else:
            djob = _load_job(dedup_job_file)
            dres = djob.get("result") or {}
            sub_checks = "".join(
                f'<label style="display:flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid #e2e8f0;border-radius:8px;font-weight:500;">'
                f'<input type="checkbox" class="dd-sub-cb" value="{html.escape(s["name"])}" checked> 📁 {html.escape(s["name"])} <span class="badge badge-muted">{html.escape(s["human"])}</span></label>'
                for s in sizes["sal_data_subs"]
            )
            sample_rows = "".join(
                f'<tr><td><strong>{html.escape(g["size_human"])}</strong></td>'
                f'<td><code>{html.escape(g["master"])}</code></td>'
                f'<td>' + "<br>".join(f'<code>{html.escape(dp)}</code>' for dp in g.get("duplicates", [])) + f'</td></tr>'
                for g in (dres.get("samples") or [])
            )
            res_card = ""
            if dres:
                res_card = f"""
                <div class="card">
                  <h2 style="margin-top:0;">📊 Ergebnis der letzten Speicher-Analyse</h2>
                  <div class="grid-kpi" style="margin-bottom:14px;">
                    <div class="card"><div class="kpi-val">{int(dres.get('scanned_files', 0))}</div><div class="kpi-lbl">Geprüfte Dateien</div></div>
                    <div class="card"><div class="kpi-val">{int(dres.get('dup_files', 0))}</div><div class="kpi-lbl">Gefundene Duplikate</div></div>
                    <div class="card"><div class="kpi-val" style="color:#16a34a;">{html.escape(str(dres.get('linked_human') if dres.get('applied') else dres.get('reclaimable_human', '0 B')))}</div><div class="kpi-lbl">{'Freigegebener Speicher' if dres.get('applied') else 'Einsparbarer Speicher'}</div></div>
                    <div class="card"><div class="kpi-val">{html.escape(str(dres.get('already_linked_human', '0 B')))}</div><div class="kpi-lbl">Bereits per Hardlink gespart</div></div>
                  </div>
                  <div class="table-wrap"><table>
                    <thead><tr><th>Dateigröße</th><th>Original (Master)</th><th>Doppelte Pfade (werden verknüpft)</th></tr></thead>
                    <tbody>{sample_rows or '<tr><td colspan="3" class="muted">Keine doppelten Dateien gefunden – dein Speicher ist bereits optimal!</td></tr>'}</tbody>
                  </table></div>
                </div>"""

            tab_body = f"""
            <div class="card">
              <h2 style="margin-top:0;">⚡ Speicher-Optimierung &amp; Hardlink-Deduplizierer</h2>
              <p class="muted" style="margin-top:0;">
                Findet identische Dateien über alle Plattformen (SAL Music, SAL Videos, SAL Cloud, SAL Photos, SAL Social, SAL Artist) per
                <strong>Größe → Schnell-Hash → SHA-256</strong> und ersetzt Duplikate sicher &amp; atomar durch <strong>Hardlinks</strong>.
                Alle Plattformen behalten ihre gewohnten Dateipfade, der Speicher wird aber nur noch 1× belegt!
              </p>
              <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px;">{sub_checks}</div>
              <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
                <label style="margin:0;">Mindestdateigröße (KB): <input type="number" id="ddMinKb" value="64" min="4" style="width:90px;display:inline-block;"></label>
                <button type="button" class="btn" onclick="startDedupJob(false)">🔍 Erst nur analysieren</button>
                <button type="button" class="btn btn-primary" onclick="startDedupJob(true)">⚡ Duplikate jetzt verknüpfen (Hardlinks)</button>
              </div>
            </div>

            <div id="ddProgCard" class="card" style="display:{'block' if (djob['running'] or djob['logs']) else 'none'};">
              <div style="display:flex;justify-content:space-between;margin-bottom:8px;">
                <strong id="ddStep">{html.escape(str(djob['step']))}</strong>
                <strong id="ddPct" style="color:#2563eb;">{int(djob['percent'])}%</strong>
              </div>
              <div style="height:12px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin-bottom:12px;">
                <div id="ddBar" style="height:100%;width:{int(djob['percent'])}%;background:linear-gradient(90deg,#16a34a,#06b6d4);transition:width .3s;"></div>
              </div>
              <pre id="ddLogs" style="background:#0f172a;color:#e2e8f0;padding:12px;border-radius:10px;max-height:240px;overflow:auto;font-size:12.5px;margin:0;">{html.escape(chr(10).join(djob['logs']))}</pre>
            </div>
            {res_card}

            <script>
            (function(){{
              var t = null;
              async function poll(){{
                try {{
                  var r = await fetch('{b}/backup-sync/dedup-status?t=' + Date.now(), {{cache:'no-store'}});
                  var d = await r.json();
                  document.getElementById('ddProgCard').style.display = 'block';
                  document.getElementById('ddStep').textContent = d.step || '';
                  document.getElementById('ddPct').textContent = (d.percent || 0) + '%';
                  document.getElementById('ddBar').style.width = (d.percent || 0) + '%';
                  var lb = document.getElementById('ddLogs');
                  lb.textContent = (d.logs || []).join('\\n');
                  lb.scrollTop = lb.scrollHeight;
                  if (!d.running && t) {{ clearInterval(t); t = null; location.reload(); }}
                }} catch(_) {{}}
              }}
              window.startDedupJob = async function(apply){{
                if (apply && !confirm('Identische Dateien jetzt sicher per Hardlink verknüpfen? (Keine Daten gehen verloren)')) return;
                var subs = Array.from(document.querySelectorAll('.dd-sub-cb:checked')).map(x => x.value);
                var fd = new FormData();
                fd.append('selected_subs', subs.join(','));
                fd.append('min_kb', document.getElementById('ddMinKb').value || '64');
                fd.append('apply', apply ? '1' : '0');
                await fetch('{b}/backup-sync/dedup-start', {{method:'POST', body:fd}});
                poll();
                if (!t) t = setInterval(poll, 1500);
              }};
              if ({'true' if djob['running'] else 'false'}) t = setInterval(poll, 1500);
            }})();
            </script>"""

        return render_page(
            request, "backup-sync", "Backup, Server-Sync & Speicher",
            "Sichere Datenbank & SAL DATA, synchronisiere per rsync auf einen zweiten Server und optimiere doppelte Dateien per Hardlink.",
            kpi_html + tabs_html + tab_body, flash=flash, error=error,
        )

    # ------------------------------------------------------------------
    # Backup Endpoints
    # ------------------------------------------------------------------
    @app.post("/backup-sync/backup-start")
    def backup_start(
        request: Request,
        include_db: str = Form("1"),
        include_server: str = Form("1"),
        include_sal_data: str = Form("0"),
        fast_uncompressed: str = Form("1"),
        selected_subs: str = Form(""),
    ):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        if _load_job(backup_job_file).get("running"):
            return JSONResponse({"ok": True, "already_running": True})
        subs = [s.strip() for s in selected_subs.split(",") if s.strip()]
        _save_job(backup_job_file, {"running": True, "percent": 5, "step": "Starte Backup...", "done": False, "ok": True, "logs": [], "result": {}})
        threading.Thread(
            target=_run_backup_worker,
            args=(include_db == "1", include_server == "1", include_sal_data == "1", subs, fast_uncompressed == "1"),
            daemon=True,
        ).start()
        return JSONResponse({"ok": True})

    @app.get("/backup-sync/backup-status")
    def backup_status(request: Request):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        return JSONResponse(_load_job(backup_job_file))

    @app.get("/backup-sync/download/{filename}")
    def backup_download(request: Request, filename: str):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return auth
        safe_name = Path(filename).name
        fp = (backup_dir / safe_name).resolve()
        if backup_dir.resolve() not in fp.parents or not fp.is_file():
            return RedirectResponse(url_fn(request, "/backup-sync?error=" + quote("Backup-Datei nicht gefunden.")), status_code=303)

        def _stream():
            with open(fp, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(
            _stream(),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}"', "Content-Length": str(fp.stat().st_size)},
        )

    @app.post("/backup-sync/delete/{filename}")
    def backup_delete(request: Request, filename: str):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return auth
        safe_name = Path(filename).name
        fp = (backup_dir / safe_name).resolve()
        if backup_dir.resolve() in fp.parents and fp.is_file():
            try:
                fp.unlink()
            except OSError:
                pass
        return RedirectResponse(url_fn(request, "/backup-sync?tab=backup&flash=" + quote(f"Backup '{safe_name}' gelöscht.")), status_code=303)

    # ------------------------------------------------------------------
    # Server-Sync (rsync) & Empfänger-Modus Endpoints
    # ------------------------------------------------------------------
    @app.post("/backup-sync/sync-save")
    def sync_save(
        request: Request,
        target_host: str = Form(""),
        target_port: int = Form(22),
        target_user: str = Form("root"),
        target_path: str = Form("/opt/sal-suite"),
        receiver_api_url: str = Form(""),
        receiver_api_token: str = Form(""),
        ssh_private_key: str = Form(""),
        sync_db: str = Form("0"),
        sync_software: str = Form("0"),
        sync_data: str = Form("0"),
        delete_extra: str = Form("0"),
    ):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return auth
        st = load_state()
        cfg = _get_sync_cfg()
        cfg.update({
            "target_host": target_host.strip(),
            "target_port": max(1, min(65535, int(target_port or 22))),
            "target_user": target_user.strip() or "root",
            "target_path": target_path.strip() or "/opt/sal-suite",
            "receiver_api_url": receiver_api_url.strip().rstrip("/"),
            "receiver_api_token": receiver_api_token.strip(),
            "sync_db": sync_db == "1",
            "sync_software": sync_software == "1",
            "sync_data": sync_data == "1",
            "delete_extra": delete_extra == "1",
        })
        if ssh_private_key.strip():
            kp = data_dir / "sync_ssh_key"
            kp.write_text(ssh_private_key.strip().replace("\r\n", "\n") + "\n", encoding="utf-8")
            try:
                os.chmod(kp, 0o600)
            except OSError:
                pass
        st["server_sync"] = cfg
        save_state(st)
        return RedirectResponse(url_fn(request, "/backup-sync?tab=sync&flash=" + quote("Server-Sync-Konfiguration gespeichert.")), status_code=303)

    @app.post("/backup-sync/receiver-save")
    def sync_receiver_save(
        request: Request,
        receiver_enabled: str = Form("0"),
        receiver_target_dir: str = Form(""),
        rotate_token: str = Form("0"),
    ):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return auth
        st = load_state()
        cfg = _get_sync_cfg()
        cfg["receiver_enabled"] = receiver_enabled == "1"
        cfg["receiver_target_dir"] = receiver_target_dir.strip() or str(compose_dir)
        if rotate_token == "1":
            cfg["receiver_token"] = secrets.token_urlsafe(32)
        st["server_sync"] = cfg
        save_state(st)
        msg = "Neues API-Sync-Token generiert." if rotate_token == "1" else "Empfänger-Einstellungen gespeichert."
        return RedirectResponse(url_fn(request, "/backup-sync?tab=sync&flash=" + quote(msg)), status_code=303)

    @app.post("/backup-sync/sync-start")
    def sync_start(request: Request):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        if _load_job(sync_job_file).get("running"):
            return JSONResponse({"ok": True, "already_running": True})
        cfg = _get_sync_cfg()
        _save_job(sync_job_file, {"running": True, "percent": 5, "step": "Starte Server-Sync...", "done": False, "ok": True, "logs": [], "result": {}})
        threading.Thread(target=_run_rsync_worker, args=(cfg,), daemon=True).start()
        return JSONResponse({"ok": True})

    @app.get("/backup-sync/sync-status")
    def sync_status(request: Request):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        return JSONResponse(_load_job(sync_job_file))

    # ------------------------------------------------------------------
    # Empfänger-API (Token-authentifiziert für den zweiten Server)
    # ------------------------------------------------------------------
    def _verify_sync_api_token(request: Request) -> tuple[bool, dict[str, Any]]:
        cfg = _get_sync_cfg()
        if not cfg.get("receiver_enabled"):
            return False, cfg
        auth_hdr = (request.headers.get("authorization") or "").strip()
        tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else (request.headers.get("x-sync-token") or "").strip()
        expected = str(cfg.get("receiver_token") or "")
        if not tok or not expected or not secrets.compare_digest(tok, expected):
            return False, cfg
        return True, cfg

    @app.get("/api/sync/status")
    def api_sync_status(request: Request):
        ok, cfg = _verify_sync_api_token(request)
        if not ok:
            return JSONResponse({"ok": False, "error": "Empfänger-Modus inaktiv oder Token ungültig."}, status_code=403)
        tdir = Path(str(cfg.get("receiver_target_dir") or compose_dir))
        try:
            du = shutil.disk_usage(str(tdir if tdir.exists() else compose_dir))
            free_b, total_b = du.free, du.total
        except OSError:
            free_b, total_b = 0, 0
        return JSONResponse({
            "ok": True,
            "receiver_enabled": True,
            "version": read_version(),
            "target_dir": str(tdir),
            "rsync_available": shutil.which("rsync") is not None,
            "disk_free_bytes": free_b,
            "disk_free_human": _fmt_bytes(free_b),
            "disk_total_human": _fmt_bytes(total_b),
            "last_received_sync": cfg.get("last_received_sync") or None,
        })

    @app.post("/api/sync/prepare")
    async def api_sync_prepare(request: Request):
        ok, cfg = _verify_sync_api_token(request)
        if not ok:
            return JSONResponse({"ok": False, "error": "Empfänger-Modus inaktiv oder Token ungültig."}, status_code=403)
        tdir = Path(str(cfg.get("receiver_target_dir") or compose_dir))
        try:
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "SAL DATA").mkdir(parents=True, exist_ok=True)
            du = shutil.disk_usage(str(tdir))
            free_h = _fmt_bytes(du.free)
        except OSError as exc:
            return JSONResponse({"ok": False, "error": f"Zielverzeichnis nicht beschreibbar: {exc}"}, status_code=500)
        return JSONResponse({"ok": True, "ready": True, "target_dir": str(tdir), "disk_free_human": free_h})

    @app.post("/api/sync/notify-complete")
    async def api_sync_notify_complete(request: Request):
        ok, cfg = _verify_sync_api_token(request)
        if not ok:
            return JSONResponse({"ok": False, "error": "Empfänger-Modus inaktiv oder Token ungültig."}, status_code=403)
        try:
            body = await request.json()
        except Exception:
            body = {}
        st = load_state()
        scfg = _get_sync_cfg()
        scfg["last_received_sync"] = {
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "source": str(body.get("source") or request.client.host if request.client else ""),
            "version": str(body.get("version") or ""),
            "synced_db": bool(body.get("synced_db")),
            "synced_software": bool(body.get("synced_software")),
            "synced_data": bool(body.get("synced_data")),
        }
        st["server_sync"] = scfg
        append_action_log(st, f"Sync empfangen von {scfg['last_received_sync']['source']}")
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------
    # Speicher-Optimierung (Deduplizierer) Endpoints
    # ------------------------------------------------------------------
    @app.post("/backup-sync/dedup-start")
    def dedup_start(
        request: Request,
        selected_subs: str = Form(""),
        min_kb: int = Form(64),
        apply: str = Form("0"),
    ):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        if _load_job(dedup_job_file).get("running"):
            return JSONResponse({"ok": True, "already_running": True})
        subs = [s.strip() for s in selected_subs.split(",") if s.strip()]
        _save_job(dedup_job_file, {"running": True, "percent": 5, "step": "Starte Speicher-Analyse...", "done": False, "ok": True, "logs": [], "result": {}})
        threading.Thread(target=_run_dedup_worker, args=(subs, int(min_kb or 64), apply == "1"), daemon=True).start()
        return JSONResponse({"ok": True})

    @app.get("/backup-sync/dedup-status")
    def dedup_status(request: Request):
        auth = require_admin(request)
        if isinstance(auth, RedirectResponse):
            return JSONResponse({"ok": False}, status_code=401)
        return JSONResponse(_load_job(dedup_job_file))
