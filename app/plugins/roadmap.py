from modules.roles import ADMIN_ROLES
import os, html, re
from fastapi import APIRouter, Request, Form
from fastapi.responses import RedirectResponse, JSONResponse
from sqlalchemy import text

PLUGIN_NAME = "Projekt-Roadmap & Fortschritt"
PLUGIN_VERSION = "1.1"
PLUGIN_DESCRIPTION = "Interaktive Roadmap mit Fortschrittsbalken (%), Ziel-Versionen, automatischem Footer-Link (AJAX-Popup) und roadmap.md Sync"
PLUGIN_NAV = None
PLUGIN_ADMIN = ("roadmap", "🗺️ Roadmap & Planung")
PLUGIN_META = {
    "id": "roadmap",
    "name": "Projekt-Roadmap & Fortschritt",
    "version": "1.1",
    "author": "SAL Suite Maintainer",
    "description": "Interaktive Roadmap mit Fortschrittsbalken (%), Ziel-Versionen, automatischem Footer-Link (AJAX-Popup) und roadmap.md Sync",
    "nav_tab": None,
    "admin_sec": ("roadmap", "🗺️ Roadmap & Planung"),
    "route_prefixes": ("/api/roadmap", "/admin/roadmap"),
}

ROADMAP_MD_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "roadmap.md"))
router = APIRouter()

DEFAULT_ROADMAP_ITEMS = [
    ("V8.4", 100, "AJAX Bild-Popup (Lightbox) für Chat-Bilder & Retouren-Fotos statt neuem Tab"),
    ("V8.5", 100, "Interaktives Roadmap-Plugin mit Fortschrittsbalken (%) & roadmap.md Sync"),
    ("V8.6", 65, "Aufgaben-Verwaltung erweitern: Unteraufgaben, eigene Liste & Zieldatum + Uhrzeit"),
    ("V8.6", 50, "Hilfe-Seite & FAQ-System erweiterbar machen (Fehler & Lösungen direkt eintragen)"),
    ("V8.7", 40, "Vertriebskanäle / Shop-Unternehmen flexibel hinzufügbar machen"),
    ("V8.7", 35, "Urlaubsantrag-Modul für Mitarbeiter mit Admin-Genehmigung im Admin-Panel"),
    ("V8.8", 25, "Mitarbeiter-Profilmenü & persönliche Profil-Seite"),
    ("V8.9", 20, "Mehrere Rechnungen gleichzeitig mit Auftrags-Timer (Zeitmessung pro Auftrag)"),
    ("V9.0", 15, "LDAP / Active Directory Anbindung & REST-API Schnittstelle")
]

def ensure_roadmap_table(db):
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS roadmap_items (
            id SERIAL PRIMARY KEY,
            target_version VARCHAR DEFAULT 'V8.6',
            progress INTEGER DEFAULT 0,
            title VARCHAR NOT NULL,
            sort_order INTEGER DEFAULT 100,
            created_at TIMESTAMP DEFAULT NOW()
        );
    """))
    db.commit()
    cnt = db.execute(text("SELECT COUNT(*) FROM roadmap_items")).scalar() or 0
    if cnt == 0:
        parsed = parse_roadmap_md_file() if os.path.exists(ROADMAP_MD_PATH) else []
        seed_items = parsed if parsed else DEFAULT_ROADMAP_ITEMS
        for idx, (ver, prog, title) in enumerate(seed_items):
            db.execute(
                text("INSERT INTO roadmap_items (target_version, progress, title, sort_order) VALUES (:v, :p, :t, :s)"),
                {"v": ver, "p": int(prog), "t": title, "s": (idx + 1) * 10}
            )
        db.commit()
        sync_db_to_roadmap_md(db)
    elif not os.path.exists(ROADMAP_MD_PATH):
        sync_db_to_roadmap_md(db)

def parse_roadmap_md_file():
    if not os.path.exists(ROADMAP_MD_PATH):
        return []
    items = []
    current_ver = "Geplant"
    with open(ROADMAP_MD_PATH, "r", encoding="utf-8") as f:
        for line in f:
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

def sync_db_to_roadmap_md(db):
    rows = db.execute(text("SELECT id, target_version, progress, title FROM roadmap_items ORDER BY target_version ASC, id ASC")).fetchall()
    by_ver = {}
    for _, ver, prog, title in rows:
        v_key = (ver or "Allgemein").strip()
        by_ver.setdefault(v_key, []).append((int(prog or 0), title))
    lines = [
        "# 🗺️ SAL Operations Suite – Projekt-Roadmap",
        "",
        "> Diese Datei (`roadmap.md`) wird automatisch über das Admin-Menü **🗺️ Roadmap & Planung** synchronisiert.",
        ""
    ]
    for ver_name, entries in by_ver.items():
        lines.append(f"## {ver_name}")
        for prog, title in entries:
            lines.append(f"- [{ver_name} | {prog}%] {title}")
        lines.append("")
    with open(ROADMAP_MD_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

def get_progress_color(pct: int) -> str:
    if pct >= 100: return "linear-gradient(90deg, #16a34a, #22c55e)"
    if pct >= 60: return "linear-gradient(90deg, #2563eb, #38bdf8)"
    if pct >= 25: return "linear-gradient(90deg, #d97706, #fbbf24)"
    return "linear-gradient(90deg, #475569, #94a3b8)"

def build_roadmap_popup_html(db) -> str:
    ensure_roadmap_table(db)
    rows = db.execute(text("SELECT id, target_version, progress, title FROM roadmap_items ORDER BY target_version ASC, id ASC")).fetchall()
    if not rows:
        return "<div style='color:#94a3b8;padding:15px;text-align:center;'>Noch keine Roadmap-Punkte eingetragen.</div>"
    total_pct = round(sum(int(r[2] or 0) for r in rows) / len(rows))
    done_cnt = sum(1 for r in rows if int(r[2] or 0) >= 100)
    by_ver = {}
    for r_id, ver, prog, title in rows:
        by_ver.setdefault((ver or "Geplant").strip(), []).append((r_id, int(prog or 0), title))

    html_parts = [f"""
    <div style="background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px 16px;margin-bottom:16px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;font-size:12.5px;">
            <span style="font-weight:700;color:#e2e8f0;">🚀 Gesamt-Fortschritt der Roadmap ({done_cnt} von {len(rows)} abgeschlossen)</span>
            <span style="font-weight:800;color:#38bdf8;font-size:13.5px;">{total_pct}%</span>
        </div>
        <div style="width:100%;height:10px;background:#0f172a;border-radius:99px;overflow:hidden;border:1px solid #334155;">
            <div style="width:{total_pct}%;height:100%;background:linear-gradient(90deg,#2563eb,#22c55e);"></div>
        </div>
    </div>"""]

    for ver_name, items in by_ver.items():
        html_parts.append(f"""
        <div style="margin:14px 0 8px 0;display:flex;align-items:center;gap:8px;">
            <span style="background:#2563eb;color:#fff;font-weight:800;font-size:11.5px;padding:3px 9px;border-radius:6px;">🎯 Ziel-Version: {html.escape(ver_name)}</span>
            <span style="font-size:11.5px;color:#94a3b8;">({len(items)} {'Punkt' if len(items)==1 else 'Punkte'})</span>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;margin-bottom:12px;">""")
        for _, prog, title in items:
            pct = min(100, max(0, int(prog)))
            bar_bg = get_progress_color(pct)
            status_icon = "✅" if pct >= 100 else ("⚡" if pct >= 50 else "⏳")
            badge_col = "#22c55e" if pct >= 100 else ("#38bdf8" if pct >= 50 else "#fbbf24")
            html_parts.append(f"""
            <div style="background:#1e293b;border:1px solid #334155;border-radius:8px;padding:10px 14px;display:grid;grid-template-columns:1fr 170px;gap:14px;align-items:center;">
                <div style="font-size:12.5px;color:#f1f5f9;font-weight:600;line-height:1.4;">{status_icon} {html.escape(title)}</div>
                <div style="display:flex;align-items:center;gap:8px;">
                    <div style="flex:1;height:9px;background:#0f172a;border-radius:99px;overflow:hidden;border:1px solid #334155;">
                        <div style="width:{pct}%;height:100%;background:{bar_bg};border-radius:99px;"></div>
                    </div>
                    <span style="font-size:11.5px;font-weight:800;color:{badge_col};min-width:38px;text-align:right;">{pct}%</span>
                </div>
            </div>""")
        html_parts.append("</div>")
    return "\n".join(html_parts)

def register_plugin(app, SessionLocal, get_current_user):
    db_init = SessionLocal()
    try:
        ensure_roadmap_table(db_init)
    finally:
        db_init.close()

    @router.get("/api/roadmap")
    def api_get_roadmap():
        db = SessionLocal()
        try:
            ensure_roadmap_table(db)
            html_view = build_roadmap_popup_html(db)
            return JSONResponse({"ok": True, "html": html_view})
        finally:
            db.close()

    @router.post("/admin/roadmap/add")
    def admin_roadmap_add(title: str = Form(...), target_version: str = Form("V8.6"), progress: int = Form(0), request: Request = None):
        db = SessionLocal()
        try:
            u = get_current_user(request, db)
            if u and u.role in ADMIN_ROLES and title.strip():
                ensure_roadmap_table(db)
                pct = min(100, max(0, int(progress)))
                db.execute(text("INSERT INTO roadmap_items (target_version, progress, title) VALUES (:v, :p, :t)"), {"v": target_version.strip() or "Geplant", "p": pct, "t": title.strip()})
                db.commit()
                sync_db_to_roadmap_md(db)
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=roadmap&msg=Roadmap-Eintrag+hinzugefuegt", status_code=302)

    @router.post("/admin/roadmap/update")
    def admin_roadmap_update(item_id: int = Form(...), title: str = Form(...), target_version: str = Form("V8.6"), progress: int = Form(0), request: Request = None):
        db = SessionLocal()
        try:
            u = get_current_user(request, db)
            if u and u.role in ADMIN_ROLES and title.strip():
                ensure_roadmap_table(db)
                pct = min(100, max(0, int(progress)))
                db.execute(text("UPDATE roadmap_items SET target_version=:v, progress=:p, title=:t WHERE id=:id"), {"v": target_version.strip() or "Geplant", "p": pct, "t": title.strip(), "id": item_id})
                db.commit()
                sync_db_to_roadmap_md(db)
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=roadmap&msg=Roadmap-Punkt+aktualisiert", status_code=302)

    @router.post("/admin/roadmap/delete")
    def admin_roadmap_delete(item_id: int = Form(...), request: Request = None):
        db = SessionLocal()
        try:
            u = get_current_user(request, db)
            if u and u.role in ADMIN_ROLES:
                ensure_roadmap_table(db)
                db.execute(text("DELETE FROM roadmap_items WHERE id=:id"), {"id": item_id})
                db.commit()
                sync_db_to_roadmap_md(db)
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=roadmap&msg=Eintrag+geloescht", status_code=302)

    @router.post("/admin/roadmap/save_md")
    def admin_roadmap_save_md(roadmap_md_raw: str = Form(""), request: Request = None):
        db = SessionLocal()
        try:
            u = get_current_user(request, db)
            if u and u.role in ADMIN_ROLES and roadmap_md_raw.strip():
                ensure_roadmap_table(db)
                with open(ROADMAP_MD_PATH, "w", encoding="utf-8") as f:
                    f.write(roadmap_md_raw.replace("\r\n", "\n"))
                parsed = parse_roadmap_md_file()
                if parsed:
                    db.execute(text("DELETE FROM roadmap_items"))
                    for idx, (ver, prog, title) in enumerate(parsed):
                        db.execute(text("INSERT INTO roadmap_items (target_version, progress, title, sort_order) VALUES (:v, :p, :t, :s)"), {"v": ver, "p": int(prog), "t": title, "s": (idx + 1) * 10})
                    db.commit()
                    sync_db_to_roadmap_md(db)
        finally:
            db.close()
        return RedirectResponse("/?tab=admin&sec=roadmap&msg=roadmap.md+gespeichert", status_code=302)

    app.include_router(router)

def render_admin(request: Request, user, db, alert_html: str = "") -> str:
    ensure_roadmap_table(db)
    rows = db.execute(text("SELECT id, target_version, progress, title FROM roadmap_items ORDER BY target_version ASC, id ASC")).fetchall()
    item_rows = ""
    for r_id, ver, prog, title in rows:
        pct = min(100, max(0, int(prog or 0)))
        bar_bg = get_progress_color(pct)
        item_rows += f"""
        <tr>
            <td style="width:55px;"><b>#{r_id}</b></td>
            <td>
                <form method="post" action="/admin/roadmap/update" style="display:grid;grid-template-columns:110px 1fr 220px auto;gap:10px;align-items:center;margin:0;">
                    <input type="hidden" name="item_id" value="{r_id}">
                    <input name="target_version" value="{html.escape(ver or 'V8.6')}" required style="font-weight:700;text-align:center;">
                    <input name="title" value="{html.escape(title or '')}" required>
                    <div style="display:flex;flex-direction:column;gap:4px;">
                        <div style="display:flex;align-items:center;gap:6px;">
                            <input type="range" name="progress" min="0" max="100" step="5" value="{pct}" oninput="document.getElementById('rm-pct-{r_id}').innerText=this.value+'%';document.getElementById('rm-bar-{r_id}').style.width=this.value+'%';" style="flex:1;cursor:pointer;">
                            <span id="rm-pct-{r_id}" style="font-size:12px;font-weight:800;min-width:38px;text-align:right;">{pct}%</span>
                        </div>
                        <div style="width:100%;height:7px;background:#e2e8f0;border-radius:99px;overflow:hidden;">
                            <div id="rm-bar-{r_id}" style="width:{pct}%;height:100%;background:{bar_bg};"></div>
                        </div>
                    </div>
                    <button type="submit" class="btn-success" style="padding:7px 12px;font-size:12px;">💾 Speichern</button>
                </form>
            </td>
            <td style="width:50px;text-align:center;">
                <form method="post" action="/admin/roadmap/delete" onsubmit="return confirm('Eintrag löschen?');" style="margin:0;">
                    <input type="hidden" name="item_id" value="{r_id}">
                    <button type="submit" class="btn-danger" style="padding:6px 10px;font-size:12px;">✖</button>
                </form>
            </td>
        </tr>"""
    md_raw = open(ROADMAP_MD_PATH, "r", encoding="utf-8").read() if os.path.exists(ROADMAP_MD_PATH) else ""
    return f"""
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
            <div>
                <h3 style="margin:0;">🗺️ Projekt-Roadmap & Fortschritts-Planung (<code>roadmap.md</code>)</h3>
                <p style="font-size:12.5px;color:#64748b;margin:4px 0 0 0;">Einträge hinzufügen, Fortschritt (%) per Regler anpassen und Ziel-Version festlegen.</p>
            </div>
            <button type="button" onclick="openRoadmapModal()" class="btn btn-cyan" style="padding:8px 14px;font-size:12.5px;">👁️ Roadmap-Popup testen</button>
        </div>
        <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:8px;padding:14px;margin-bottom:18px;">
            <h4 style="margin:0 0 10px 0;color:#166534;">➕ Neuen Punkt zur Roadmap hinzufügen</h4>
            <form method="post" action="/admin/roadmap/add" style="display:grid;grid-template-columns:130px 1fr 190px auto;gap:10px;align-items:end;margin:0;">
                <div><label style="font-size:11.5px;"><b>Geplante Version:</b></label><input name="target_version" value="V8.6" required style="width:100%;margin-top:3px;font-weight:700;"></div>
                <div><label style="font-size:11.5px;"><b>Geplantes Feature / Aufgabe:</b></label><input name="title" placeholder="Geplantes Feature..." required style="width:100%;margin-top:3px;"></div>
                <div><label style="font-size:11.5px;"><b>Fortschritt: <span id="new-rm-val">10%</span></b></label><input type="range" name="progress" min="0" max="100" step="5" value="10" oninput="document.getElementById('new-rm-val').innerText=this.value+'%';" style="width:100%;margin-top:6px;cursor:pointer;"></div>
                <button type="submit" class="btn-success" style="padding:9px 16px;">+ Hinzufügen</button>
            </form>
        </div>
        <table><thead><tr><th>ID</th><th>Bearbeiten (Ziel-Version / Beschreibung / Fortschritt mit Processbar)</th><th>Löschen</th></tr></thead><tbody>{item_rows}</tbody></table>
        <details style="margin-top:18px;">
            <summary style="cursor:pointer;font-weight:700;color:#2563eb;font-size:12.5px;">📄 Datei <code>roadmap.md</code> direkt als Markdown bearbeiten</summary>
            <form method="post" action="/admin/roadmap/save_md" style="margin-top:10px;display:flex;flex-direction:column;gap:8px;">
                <textarea name="roadmap_md_raw" rows="12" style="width:100%;font-family:monospace;font-size:12px;background:#0f172a;color:#e2e8f0;padding:12px;border-radius:8px;">{html.escape(md_raw)}</textarea>
                <button type="submit" style="width:fit-content;">💾 Markdown übernehmen</button>
            </form>
        </details>
    </div>"""
