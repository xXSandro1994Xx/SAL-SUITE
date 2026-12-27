"""SAL Roadmap & Planung v2.0.0 — Fortschrittsbalken (%), Ziel-Versionen, AJAX-Popup & roadmap.md Sync."""
import html
import os
import re
import time
from pathlib import Path
from typing import List, Set, Tuple
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

ASSET_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SAL_VIDEO_DATA_DIR", "/data")).resolve()
ROADMAP_MD_PATH = DATA_DIR / "roadmap.md"

FEATURE_META = {
    "id": "sal_roadmap",
    "name": "SAL Roadmap & Planung",
    "version": "2.0.1",
    "description": (
        "Interaktive Projekt-Roadmap mit Fortschrittsbalken (%), Ziel-Versionen, "
        "automatischem Footer-Link (AJAX-Popup), Admin-Verwaltung mit Slidern und roadmap.md Sync."
    ),
    "route_prefixes": (
        "/roadmap",
        "/admin/roadmap-pro",
        "/api/roadmap",
        "/roadmap/",
    ),
}

PUBLIC_PATH = "/roadmap"
ADMIN_PATH = "/admin/roadmap-pro"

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


def _parse_roadmap_md_file() -> List[Tuple[str, int, str]]:
    if not ROADMAP_MD_PATH.is_file():
        return []
    items: List[Tuple[str, int, str]] = []
    current_ver = "Geplant"
    for line in ROADMAP_MD_PATH.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("## "):
            v_hdr = re.sub(r"(?i)^ziel-?version\s*:?\s*", "", s[3:].strip()).strip()
            current_ver = v_hdr or "Geplant"
        elif s.startswith("- ") or s.startswith("* "):
            body = s[2:].strip()
            m1 = re.match(r"^\[([^|\]]+)\|\s*(\d+)%\]\s*(.+)$", body)
            m2 = re.match(r"^\[(\d+)%\]\s*(.+)$", body)
            if m1:
                items.append((m1.group(1).strip(), min(100, max(0, int(m1.group(2)))), m1.group(3).strip()))
            elif m2:
                items.append((current_ver, min(100, max(0, int(m2.group(1)))), m2.group(2).strip()))
            elif body:
                items.append((current_ver, 0, body))
    return items


def _sync_db_to_roadmap_md(db) -> None:
    try:
        rows = db.execute(
            "SELECT id, target_version, progress, title FROM sal_roadmap_v2_items "
            "ORDER BY target_version ASC, sort_order ASC, id ASC"
        ).fetchall()
        by_ver = {}
        for r in rows:
            v_key = str(r["target_version"] or "Allgemein").strip()
            by_ver.setdefault(v_key, []).append((int(r["progress"] or 0), str(r["title"] or "")))
        lines = [
            "# 🗺️ SAL Videos – Projekt-Roadmap",
            "",
            "> Diese Datei (`roadmap.md`) wird automatisch über das Admin-Menü **🗺️ Roadmap & Planung** synchronisiert.",
            "",
        ]
        for ver_name, entries in by_ver.items():
            lines.append(f"## {ver_name}")
            for prog, title in entries:
                lines.append(f"- [{ver_name} | {prog}%] {title}")
            lines.append("")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        ROADMAP_MD_PATH.write_text("\n".join(lines), encoding="utf-8")
    except Exception:
        pass


def _ensure_tables(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS sal_roadmap_v2_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_version TEXT NOT NULL DEFAULT 'V1.0',
            progress INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 100,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    # Initialisierungs-Flag verhindert, dass gelöschte Einträge (0 Zeilen) automatisch wieder angelegt werden!
    row = db.execute("SELECT value FROM video_settings WHERE key = 'sal_roadmap_v2_initialized'").fetchone()
    if not row:
        cnt = db.execute("SELECT COUNT(*) AS c FROM sal_roadmap_v2_items").fetchone()["c"]
        if cnt == 0:
            # Optional: bestehende Einträge aus v1 (sal_roadmap_items) oder roadmap.md einmalig übernehmen
            imported = False
            try:
                old_rows = db.execute("SELECT title, status, category FROM sal_roadmap_items ORDER BY id ASC").fetchall()
                if old_rows:
                    status_pct = {"planned": 0, "progress": 50, "done": 100}
                    for idx, r in enumerate(old_rows):
                        pct = status_pct.get(str(r["status"]), 0)
                        ver = str(r["category"] or "Geplant").strip() or "Geplant"
                        db.execute(
                            "INSERT INTO sal_roadmap_v2_items (target_version, progress, title, sort_order) VALUES (?, ?, ?, ?)",
                            (ver[:40], pct, str(r["title"])[:200], (idx + 1) * 10),
                        )
                    imported = True
            except Exception:
                pass
            if not imported and ROADMAP_MD_PATH.is_file():
                for idx, (ver, prog, title) in enumerate(_parse_roadmap_md_file()):
                    db.execute(
                        "INSERT INTO sal_roadmap_v2_items (target_version, progress, title, sort_order) VALUES (?, ?, ?, ?)",
                        (ver[:40], int(prog), title[:200], (idx + 1) * 10),
                    )
        db.execute(
            "INSERT INTO video_settings (key, value) VALUES ('sal_roadmap_v2_initialized', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = '1'"
        )
        _sync_db_to_roadmap_md(db)


def _get_progress_color(pct: int) -> str:
    if pct >= 100:
        return "linear-gradient(90deg, #16a34a, #22c55e)"
    if pct >= 60:
        return "linear-gradient(90deg, #2563eb, #38bdf8)"
    if pct >= 25:
        return "linear-gradient(90deg, #d97706, #fbbf24)"
    return "linear-gradient(90deg, #475569, #94a3b8)"


def _build_roadmap_view_html(db) -> str:
    _ensure_tables(db)
    rows = db.execute(
        "SELECT id, target_version, progress, title FROM sal_roadmap_v2_items "
        "ORDER BY target_version ASC, sort_order ASC, id ASC"
    ).fetchall()
    if not rows:
        return "<div style='color:#94a3b8;padding:18px;text-align:center;'>Aktuell sind keine Roadmap-Punkte eingetragen.</div>"

    total_pct = round(sum(int(r["progress"] or 0) for r in rows) / len(rows))
    done_cnt = sum(1 for r in rows if int(r["progress"] or 0) >= 100)
    by_ver = {}
    for r in rows:
        v_key = str(r["target_version"] or "Geplant").strip()
        by_ver.setdefault(v_key, []).append((int(r["id"]), int(r["progress"] or 0), str(r["title"] or "")))

    parts = [f"""
    <div class="sal-rm-summary">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;font-size:12.5px;gap:8px;flex-wrap:wrap">
        <span style="font-weight:700;color:#e2e8f0;">🚀 Gesamt-Fortschritt der Roadmap ({done_cnt} von {len(rows)} abgeschlossen)</span>
        <span style="font-weight:800;color:#38bdf8;font-size:13.5px;">{total_pct}%</span>
      </div>
      <div class="sal-rm-bar-track">
        <div style="width:{total_pct}%;height:100%;background:linear-gradient(90deg,#2563eb,#22c55e);"></div>
      </div>
    </div>"""]

    for ver_name, items in by_ver.items():
        parts.append(f"""
        <div class="sal-rm-ver-hdr">
          <span class="sal-rm-ver-badge">🎯 Ziel-Version: {html.escape(ver_name)}</span>
          <span style="font-size:11.5px;color:#94a3b8;">({len(items)} {'Punkt' if len(items) == 1 else 'Punkte'})</span>
        </div>
        <div class="sal-rm-list">""")
        for _, prog, title in items:
            pct = min(100, max(0, int(prog)))
            bar_bg = _get_progress_color(pct)
            status_icon = "✅" if pct >= 100 else ("⚡" if pct >= 50 else "⏳")
            badge_col = "#22c55e" if pct >= 100 else ("#38bdf8" if pct >= 50 else "#fbbf24")
            parts.append(f"""
            <div class="sal-rm-row">
              <div style="font-size:12.5px;color:#f1f5f9;font-weight:600;line-height:1.4;">{status_icon} {html.escape(title)}</div>
              <div style="display:flex;align-items:center;gap:8px;">
                <div style="flex:1;height:9px;background:#0f172a;border-radius:99px;overflow:hidden;border:1px solid #334155;">
                  <div style="width:{pct}%;height:100%;background:{bar_bg};border-radius:99px;"></div>
                </div>
                <span style="font-size:11.5px;font-weight:800;color:{badge_col};min-width:38px;text-align:right;">{pct}%</span>
              </div>
            </div>""")
        parts.append("</div>")
    return "\n".join(parts)


def _is_excluded_path(path: str, prefix: str) -> bool:
    norm = path
    if prefix and (norm == prefix or norm.startswith(prefix + "/")):
        norm = norm[len(prefix):] or "/"
    if norm.startswith(("/api/", "/internal/", "/embed/", "/media/", "/roadmap/")):
        return True
    return False


def _inject_assets(html_text: str, prefix: str, is_admin_route: bool) -> str:
    if "/roadmap/roadmap.js" not in html_text:
        tags = (
            f'<link rel="stylesheet" href="{html.escape(prefix, quote=True)}/roadmap/roadmap.css?v=2.0.1">'
            f'<script src="{html.escape(prefix, quote=True)}/roadmap/roadmap.js?v=2.0.1" defer></script>'
        )
        if "</body>" in html_text:
            html_text = html_text.replace("</body>", tags + "</body>", 1)
        else:
            html_text += tags
    return html_text


def render_settings_panel(db, prefix, msg=""):
    _ensure_tables(db)
    rows = db.execute("SELECT id, target_version, progress, title FROM sal_roadmap_v2_items ORDER BY target_version, sort_order, id").fetchall()
    item_rows = ""
    for r in rows:
        r_id = int(r["id"])
        ver = str(r["target_version"] or "V1.0")
        pct = min(100, max(0, int(r["progress"] or 0)))
        title = str(r["title"] or "")
        bar_bg = _get_progress_color(pct)
        item_rows += f"""
        <tr>
          <td style="width:55px;"><b>#{r_id}</b></td>
          <td>
            <form method="post" action="{prefix}{ADMIN_PATH}/update" class="sal-rm-edit-grid">
              <input type="hidden" name="item_id" value="{r_id}">
              <input name="target_version" value="{html.escape(ver, quote=True)}" required style="font-weight:700;text-align:center;margin:0">
              <input name="title" value="{html.escape(title, quote=True)}" required style="margin:0">
              <div style="display:flex;flex-direction:column;gap:4px;">
                <div style="display:flex;align-items:center;gap:6px;">
                  <input type="range" name="progress" min="0" max="100" step="5" value="{pct}"
                         oninput="document.getElementById('rm-pct-{r_id}').innerText=this.value+'%';document.getElementById('rm-bar-{r_id}').style.width=this.value+'%';"
                         style="flex:1;cursor:pointer;margin:0">
                  <span id="rm-pct-{r_id}" style="font-size:12px;font-weight:800;min-width:38px;text-align:right;">{pct}%</span>
                </div>
                <div style="width:100%;height:7px;background:#e2e8f0;border-radius:99px;overflow:hidden;">
                  <div id="rm-bar-{r_id}" style="width:{pct}%;height:100%;background:{bar_bg};"></div>
                </div>
              </div>
              <button type="submit" style="padding:7px 12px;font-size:12px;">💾 Speichern</button>
            </form>
          </td>
          <td style="width:55px;text-align:center;">
            <form method="post" action="{prefix}{ADMIN_PATH}/delete" onsubmit="return confirm('Eintrag löschen?');" style="margin:0;">
              <input type="hidden" name="item_id" value="{r_id}">
              <button type="submit" class="danger" style="padding:6px 10px;font-size:12px;">✖</button>
            </form>
          </td>
        </tr>"""
    if not item_rows:
        item_rows = '<tr><td colspan="3">Keine Roadmap-Einträge vorhanden (leer).</td></tr>'

    clear_all_form = (
        f"""<form method="post" action="{prefix}{ADMIN_PATH}/delete-all" style="margin:0"
                  onsubmit="return confirm('Wirklich ALLE Roadmap-Einträge dauerhaft löschen?');">
              <button type="submit" class="danger" style="padding:8px 12px;font-size:12.5px;">🗑 Alle löschen</button>
            </form>"""
        if rows else ""
    )

    md_raw = ROADMAP_MD_PATH.read_text(encoding="utf-8") if ROADMAP_MD_PATH.is_file() else ""
    banner = (
        f'<div style="background:#ecfdf5;border:1px solid #10b981;color:#065f46;padding:10px 14px;border-radius:10px;margin-bottom:12px;font-weight:700">{html.escape(msg)}</div>'
        if msg else ""
    )

    content = f"""
    <div class="sal-rm-wrap">
      {banner}
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
        <div>
          <h2 style="margin:0;">🗺️ Projekt-Roadmap &amp; Fortschritts-Planung (<code>roadmap.md</code>)</h2>
          <p style="font-size:12.5px;opacity:.75;margin:4px 0 0 0;">Einträge hinzufügen, Fortschritt (%) per Regler anpassen und Ziel-Version festlegen.</p>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <button type="button" onclick="openRoadmapModal()" style="padding:8px 14px;font-size:12.5px;">👁️ Roadmap-Popup testen</button>
          <a href="{prefix}{PUBLIC_PATH}" target="_blank" rel="noopener" style="font-size:12.5px;font-weight:700;">Öffentliche Seite ↗</a>
          {clear_all_form}
        </div>
      </div>

      <div class="sal-rm-add-box">
        <h4 style="margin:0 0 10px 0;">➕ Neuen Punkt zur Roadmap hinzufügen</h4>
        <form method="post" action="{prefix}{ADMIN_PATH}/add" class="sal-rm-add-grid">
          <div>
            <label style="font-size:11.5px;font-weight:700;">Geplante Version:</label>
            <input name="target_version" value="V1.0" required style="width:100%;margin-top:3px;font-weight:700;">
          </div>
          <div>
            <label style="font-size:11.5px;font-weight:700;">Geplantes Feature / Aufgabe:</label>
            <input name="title" placeholder="Geplantes Feature …" required style="width:100%;margin-top:3px;">
          </div>
          <div>
            <label style="font-size:11.5px;font-weight:700;">Fortschritt: <span id="new-rm-val">10%</span></label>
            <input type="range" name="progress" min="0" max="100" step="5" value="10"
                   oninput="document.getElementById('new-rm-val').innerText=this.value+'%';"
                   style="width:100%;margin-top:6px;cursor:pointer;">
          </div>
          <button type="submit" style="padding:9px 16px;">+ Hinzufügen</button>
        </form>
      </div>

      <table>
        <thead><tr><th>ID</th><th>Bearbeiten (Ziel-Version / Beschreibung / Fortschritt)</th><th>Löschen</th></tr></thead>
        <tbody>{item_rows}</tbody>
      </table>

      <details style="margin-top:18px;">
        <summary style="cursor:pointer;font-weight:700;font-size:13px;">📄 Datei <code>roadmap.md</code> direkt als Markdown bearbeiten</summary>
        <form method="post" action="{prefix}{ADMIN_PATH}/save-md" style="margin-top:10px;display:flex;flex-direction:column;gap:8px;">
          <textarea name="roadmap_md_raw" rows="12" style="width:100%;font-family:monospace;font-size:12px;background:#0f172a;color:#e2e8f0;padding:12px;border-radius:8px;">{html.escape(md_raw)}</textarea>
          <button type="submit" style="width:fit-content;">💾 Markdown übernehmen</button>
        </form>
      </details>
    </div>
    """
    return content


def install(app, database, current, page, prefix="/SALVideos"):
    router = APIRouter()
    try:
        with database() as db:
            _ensure_tables(db)
    except Exception:
        pass



    @router.get("/roadmap/roadmap.css")
    def rm_css():
        f = ASSET_DIR / "roadmap.css"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8")

    @router.get("/roadmap/roadmap.js")
    def rm_js():
        f = ASSET_DIR / "roadmap.js"
        if not f.is_file():
            raise HTTPException(404)
        return Response(content=f.read_text(encoding="utf-8"), media_type="application/javascript; charset=utf-8")

    @router.get("/api/roadmap")
    def api_roadmap():
        with database() as db:
            html_view = _build_roadmap_view_html(db)
        return JSONResponse({"ok": True, "html": html_view}, headers={"Cache-Control": "no-store"})

    @router.get(PUBLIC_PATH)
    def public_roadmap_page(request: Request):
        user = current(request)
        with database() as db:
            view_html = _build_roadmap_view_html(db)
        body = f"""
        <section class="card sal-rm-wrap" style="background:#0f172a;color:#f1f5f9;border:1px solid #334155">
          <h2 style="margin-top:0;color:#f8fafc">🗺️ Projekt-Roadmap &amp; Fortschritt</h2>
          <p style="color:#94a3b8;margin-top:4px">Aktueller Fortschritt aller geplanten Versionen und Funktionen.</p>
          {view_html}
        </section>
        """
        return page("Roadmap", body, user["username"] if user else None)

    @router.get(ADMIN_PATH)
    def admin_roadmap_page(request: Request, msg: str = ""):
        user = _require_admin(request, current)
        return RedirectResponse(f"{prefix}/admin?section=general&tab=roadmap&msg={quote(msg)}", status_code=303)

    @router.post(ADMIN_PATH + "/add")
    def admin_rm_add(
        request: Request,
        title: str = Form(...),
        target_version: str = Form("V1.0"),
        progress: int = Form(0),
    ):
        _require_admin(request, current)
        if title.strip():
            pct = min(100, max(0, int(progress)))
            with database() as db:
                _ensure_tables(db)
                db.execute(
                    "INSERT INTO sal_roadmap_v2_items (target_version, progress, title) VALUES (?, ?, ?)",
                    (target_version.strip()[:40] or "Geplant", pct, title.strip()[:200]),
                )
                _sync_db_to_roadmap_md(db)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Roadmap-Eintrag hinzugefügt."}), status_code=303)

    @router.post(ADMIN_PATH + "/update")
    def admin_rm_update(
        request: Request,
        item_id: int = Form(...),
        title: str = Form(...),
        target_version: str = Form("V1.0"),
        progress: int = Form(0),
    ):
        _require_admin(request, current)
        if title.strip():
            pct = min(100, max(0, int(progress)))
            with database() as db:
                _ensure_tables(db)
                db.execute(
                    "UPDATE sal_roadmap_v2_items SET target_version = ?, progress = ?, title = ? WHERE id = ?",
                    (target_version.strip()[:40] or "Geplant", pct, title.strip()[:200], int(item_id)),
                )
                _sync_db_to_roadmap_md(db)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Roadmap-Punkt aktualisiert."}), status_code=303)

    @router.post(ADMIN_PATH + "/delete")
    def admin_rm_delete(request: Request, item_id: int = Form(...)):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            db.execute("DELETE FROM sal_roadmap_v2_items WHERE id = ?", (int(item_id),))
            db.execute(
                "INSERT INTO video_settings (key, value) VALUES ('sal_roadmap_v2_initialized', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )
            _sync_db_to_roadmap_md(db)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Eintrag gelöscht."}), status_code=303)

    @router.post(ADMIN_PATH + "/delete-all")
    def admin_rm_delete_all(request: Request):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            db.execute("DELETE FROM sal_roadmap_v2_items")
            db.execute(
                "INSERT INTO video_settings (key, value) VALUES ('sal_roadmap_v2_initialized', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )
            _sync_db_to_roadmap_md(db)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "Alle Roadmap-Einträge dauerhaft gelöscht."}), status_code=303)

    @router.post(ADMIN_PATH + "/save-md")
    def admin_rm_save_md(request: Request, roadmap_md_raw: str = Form("")):
        _require_admin(request, current)
        with database() as db:
            _ensure_tables(db)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            ROADMAP_MD_PATH.write_text(roadmap_md_raw.replace("\r\n", "\n"), encoding="utf-8")
            parsed = _parse_roadmap_md_file()
            db.execute("DELETE FROM sal_roadmap_v2_items")
            for idx, (ver, prog, title) in enumerate(parsed):
                db.execute(
                    "INSERT INTO sal_roadmap_v2_items (target_version, progress, title, sort_order) VALUES (?, ?, ?, ?)",
                    (ver[:40], int(prog), title[:200], (idx + 1) * 10),
                )
            db.execute(
                "INSERT INTO video_settings (key, value) VALUES ('sal_roadmap_v2_initialized', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )
            _sync_db_to_roadmap_md(db)
        return RedirectResponse(prefix + ADMIN_PATH + "?" + urlencode({"msg": "roadmap.md gespeichert und synchronisiert."}), status_code=303)

    app.include_router(router)
