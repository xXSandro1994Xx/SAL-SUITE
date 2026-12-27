import os, html, re
from pathlib import Path
from sqlalchemy.orm import Session


def _read_suite_version_file(fallback: str = "2.0.0") -> str:
    for cand in ("/workspace/VERSION", "/stack-root/VERSION", "/app/VERSION", str(Path(__file__).resolve().parents[2] / "VERSION")):
        try:
            p = Path(cand)
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip().lstrip("vV")
                if val:
                    return f"v{val[:32]}"
        except Exception:
            continue
    return f"v{fallback}"


CHANGELOG_PATH = "/app/CHANGELOG.md"
SUITE_TITLE = "SAL Operation Suite"
SUITE_VERSION = _read_suite_version_file()

DEFAULT_CHANGELOG_MD = """# 📋 SAL Operation Suite – Changelog

## Version 8.5.5
- Technik01 und Technik02 markieren laufende Retouren nach mehr als drei Tagen rot.
- Admins können den Bearbeitungsbeginn im Auftragsstatus korrigieren und Aufträge vollständig löschen.
- Die Seitenleiste zeigt eigene offene Rechnungen an. Admins sehen alle offenen Rechnungen mit Bearbeiter.

## Version 8.5.3 (Aktuelles Release)
- **Rechnungsentwürfe & Timer:** Die Rechnungserfassung startet ohne offenes Formular. Entwürfe speichern Formular und Bearbeitungszeit automatisch, laufen im Hintergrund weiter und sind seitenübergreifend im Seitenpanel erreichbar. Abbrechen verwirft den Entwurf.
- **Retouren-Abbruch:** Offene Retourenvorgänge lassen sich im Seitenpanel abbrechen. Sie verschwinden aus den offenen Vorgängen, bleiben aber als abgebrochener Eintrag in der Historie erhalten.
- **Admin-Auftragsbearbeitung:** Admins können Rechnungsnummer und Shop sowie Rechnungspositionen, Hardwaredaten und Retourendetails im Auftragsverlauf korrigieren. Zugehörige Datensätze werden mitgeführt; bereits verwendete Rechnungsnummern werden abgewiesen.
- **Shops & Firmendaten:** Oineus ist als Shop hinterlegt. Admins können Shops hinzufügen, deren Support-Kanal festlegen und Firmen-, Kontakt- und Bankdaten je Shop pflegen.
- **NetBIOS & SSL:** Standardname ist `SAL-SUITE`; Samba meldet den eingestellten Namen tatsächlich. Namen sind auf gültige NetBIOS-Zeichen und maximal 15 Zeichen begrenzt. Gespeicherte Namen und IP-Adressen bleiben bei Neustarts erhalten; der NetBIOS-Dienst startet nur, wenn die konfigurierte IP auf dem Host vorhanden ist.
- **HTTP-Zertifikatseinrichtung:** Eine gestaltete HTTP-Startseite bietet Zertifikatsdownload, SHA-256-Dateihash und einen HTTPS-Button. Andere HTTP-Aufrufe werden auf HTTPS umgeleitet. Die Webports sind auf 80/443 gesetzt; das Zertifikat wird für den NetBIOS-Namen und die Server-IP ausgestellt.

## Version 8.5.2
- **Lohnabrechnungs-Vorschau:** Neue, einseitige Brutto-/Netto-Vorlage mit Personal-, Steuer-, Sozialversicherungs-, Arbeitszeit-, Verdienst- und Bankdaten.
- **Mitarbeiter-Stammdaten:** Ergänzte Abrechnungsfelder lassen sich im persönlichen Profil pflegen; Änderungen werden weiterhin erst nach Freigabe durch Personalabteilung oder Admin wirksam.
- **Demo-PDF:** Personalabteilung und Admin können eine Vorschau mit ausdrücklich fiktiven Daten öffnen. Fehlende Steuer- und Sozialabgaben werden nicht durch erfundene Echtwerte ersetzt.

## Version 8.5.1
- **Kontoeinstellungen:** E-Mail-Adresse und Passwort lassen sich im Profilmenü ändern.
- **Personalprofil & Abrechnung:** Mitarbeiteränderungen müssen von Personalabteilung oder Admin genehmigt werden. Monatliche Verdienstbescheinigungen werden anhand erfasster Arbeitszeit oder hinterlegtem Festgehalt als PDF erstellt.
- **Arbeitsverträge:** Beschäftigte sehen den eigenen Vertrag im Profil; Personalabteilung und Admin verwalten Verträge über das Admin-Menü.

## Version 8.3
- **Neues Branding:** Umbenennung des Gesamtsystems in **SAL Operations Suite V8.3**.
- **Live-Changelog auf dem Login-Screen:** Anzeige der aktuellen Versionshistorie direkt neben der Anmeldemaske, geladen aus `CHANGELOG.md`.
- **Anpassbarer System-Footer & AJAX-Popup:** Neuer globaler Footer (*„Ein Projekt von SAL Suite Maintainer & der GPC GmbH“*) mit direktem Link zum Changelog-Popup (AJAX-Modal ohne Seiten-Reload).
- **Neues Admin-Menü „🎨 10. Branding, Footer & Changelog“:** Projektname, Versionsnummer, Footer-Text und der Inhalt der `CHANGELOG.md` lassen sich direkt im Browser bearbeiten und speichern.

## Version 8.2
- **Dynamischer Plugin-Manager (`modules/plugin_manager.py`):** Automatischer Scanner für `/app/plugins/` mit ZIP-/Python-Upload, Aktivieren/Deaktivieren und Live-Einbindung.
- **Server-Steuerung (`plugins/server_control.py`):** SSH-basierte Fernsteuerung (Start, Stop, Restart) für Proxmox-Nodes, LXC-Container und Linux-Server direkt aus dem Admin-Panel.
- **RTSP-Frame-Engine & ZoneMinder-Support:** Asynchrones Laden der Kamerakacheln ohne Seitenverzögerung, Unterstützung für ZoneMinder-MJPEG-Streams sowie Low-Latency FFmpeg-Konvertierung.

## Version 8.1
- **Vertikales Admin-Bearbeitungsmenü:** Übersichtliches Seitenmenü links im mittleren Arbeitsbereich (`.admin-workspace`).
- **Kamera-Überwachung (`modules/cams.py`):** Frei definierbare Abteilungs-Gruppen, Live-View-Page mit Abteilungsfiltern und Vollbild-Umschaltung.
- **Erweiterte Benutzerverwaltung:** Formular zum Anlegen neuer Benutzer inkl. Checkboxen für erlaubte Menüs und Chat-Gruppen.

## Version 8.0
- **Mini-Cloud & Euro-Office Integration (`modules/cloud.py`):** Ordnerverwaltung, granulare Zugriffsrechte, externe Freigabelinks und gemeinsames Live-Bearbeiten von Word-, Excel- und PowerPoint-Dateien.
- **Rep-Mix Paletten-Fix:** Zuverlässiges Abschließen und Wiederöffnen von Paletten durch Administratoren.

## Version 1.0 – 7.0
- **Kernmodule:** Retouren-Erfassung mit Multi-Foto-Upload & PRIO-Sortierung, Serien-Rechnungsbau (300er Tagesziel), Rep-Mix Paletten-Workflow, Stempeluhr-Arbeitszeiterfassung, 1:1- & Gruppen-Chat (inkl. Matrix-Bridge) sowie NetBIOS/WSDD-Integration.
"""

def ensure_branding_settings(db: Session, Setting):
    defaults = {
        "suite_title": SUITE_TITLE,
        "suite_version": SUITE_VERSION,
        "footer_text": "Ein Projekt von SAL Suite Maintainer & der GPC GmbH"
    }
    changed = False
    for k, v in defaults.items():
        s = db.query(Setting).filter_by(key=k).first()
        if not s:
            db.add(Setting(key=k, value=v))
            changed = True
    title_row = db.query(Setting).filter_by(key="suite_title").first()
    if title_row and re.sub(r"[^a-z]", "", (title_row.value or "").lower()) in (
        "retourenerfassungtool", "retourenerfassungstool", "saloperationssuite",
    ):
        title_row.value = SUITE_TITLE
        changed = True
    ver_row = db.query(Setting).filter_by(key="suite_version").first()
    if ver_row and ver_row.value in ("V8.2", "V8.3", "V8.4", "V8.5", "V8.5.1", "V8.5.2", "V8.5.3", "V8.5.4", "V8.5.5", "V8.7.0"):
        ver_row.value = SUITE_VERSION
        changed = True
    if changed:
        try:
            db.commit()
        except Exception:
            db.rollback()
    if not os.path.exists(CHANGELOG_PATH):
        try:
            with open(CHANGELOG_PATH, "w", encoding="utf-8") as f:
                f.write(DEFAULT_CHANGELOG_MD)
        except Exception:
            pass

def get_branding_info(db: Session, Setting) -> dict:
    ensure_branding_settings(db, Setting)
    title_s = db.query(Setting).filter_by(key="suite_title").first()
    ver_s = db.query(Setting).filter_by(key="suite_version").first()
    foot_s = db.query(Setting).filter_by(key="footer_text").first()
    return {
        "title": (title_s.value if title_s and title_s.value else SUITE_TITLE),
        "version": (ver_s.value if ver_s and ver_s.value else SUITE_VERSION),
        "footer": (foot_s.value if foot_s and foot_s.value else "Ein Projekt von SAL Suite Maintainer & der GPC GmbH")
    }

def read_changelog_md() -> str:
    if os.path.exists(CHANGELOG_PATH):
        try:
            with open(CHANGELOG_PATH, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            pass
    return DEFAULT_CHANGELOG_MD

def write_changelog_md(content: str):
    with open(CHANGELOG_PATH, "w", encoding="utf-8") as f:
        f.write(content.replace("\r\n", "\n"))

def markdown_to_html(md_text: str) -> str:
    lines = md_text.splitlines()
    html_out = []
    in_list = False

    def format_inline(txt: str) -> str:
        t = html.escape(txt)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"\*(.+?)\*", r"<i>\1</i>", t)
        t = re.sub(r"`(.+?)`", r"<code style='background:#1e293b;color:#38bdf8;padding:1px 5px;border-radius:4px;font-size:11.5px;'>\1</code>", t)
        return t

    for raw in lines:
        s = raw.strip()
        if not s:
            if in_list:
                html_out.append("</ul>")
                in_list = False
            continue
        if s.startswith("# "):
            if in_list:
                html_out.append("</ul>")
                in_list = False
            html_out.append(f"<h3 style='margin:0 0 12px 0;color:#38bdf8;font-size:17px;border-bottom:1px solid #334155;padding-bottom:8px;'>{format_inline(s[2:])}</h3>")
        elif s.startswith("## "):
            if in_list:
                html_out.append("</ul>")
                in_list = False
            html_out.append(f"<div style='margin:14px 0 6px 0;font-weight:800;color:#60a5fa;font-size:13.5px;background:#1e293b;padding:5px 10px;border-radius:6px;border-left:3px solid #3b82f6;'>{format_inline(s[3:])}</div>")
        elif s.startswith("### "):
            if in_list:
                html_out.append("</ul>")
                in_list = False
            html_out.append(f"<div style='margin:10px 0 4px 0;font-weight:700;color:#e2e8f0;font-size:12.5px;'>{format_inline(s[4:])}</div>")
        elif s.startswith("- ") or s.startswith("* "):
            if not in_list:
                html_out.append("<ul style='margin:4px 0 10px 18px;padding:0;color:#cbd5e1;font-size:12.5px;line-height:1.55;'>")
                in_list = True
            html_out.append(f"<li style='margin-bottom:4px;'>{format_inline(s[2:])}</li>")
        else:
            if in_list:
                html_out.append("</ul>")
                in_list = False
            html_out.append(f"<p style='margin:4px 0;color:#cbd5e1;font-size:12.5px;'>{format_inline(s)}</p>")

    if in_list:
        html_out.append("</ul>")
    return "\n".join(html_out)

def render_footer_and_changelog_modal(db: Session, Setting) -> str:
    b = get_branding_info(db, Setting)
    return f"""
    <div style="margin-top:28px;padding:14px 18px;background:#fff;border:1px solid #e2e8f0;border-radius:10px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;font-size:12.5px;color:#475569;box-shadow:0 1px 3px rgba(0,0,0,0.04);">
        <div>
            🚀 <b>{html.escape(b['title'])}</b> <span class="badge bg-blue" style="font-size:10.5px;margin-left:4px;">{html.escape(b['version'])}</span>
            <span style="margin:0 8px;color:#cbd5e1;">|</span>
            <span>{html.escape(b['footer'])}</span>
        </div>
        <div style="display:flex;gap:12px;align-items:center;">
            <a href="javascript:void(0)" onclick="openRoadmapModal()" style="color:#0d9488;font-weight:700;text-decoration:none;display:inline-flex;align-items:center;gap:4px;">
                🗺️ Roadmap
            </a>
            <span style="color:#cbd5e1;">|</span>
            <a href="javascript:void(0)" onclick="openChangelogModal()" style="color:#2563eb;font-weight:700;text-decoration:none;display:inline-flex;align-items:center;gap:4px;">
                📋 Changelog & Versionshistorie (Popup)
            </a>
        </div>
    </div>

    <div id="sal-roadmap-modal" onclick="if(event.target===this)closeRoadmapModal()" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,0.78);z-index:99999;justify-content:center;align-items:center;padding:20px;backdrop-filter:blur(2px);">
        <div style="background:#0f172a;color:#f8fafc;width:100%;max-width:768px;max-height:86vh;border-radius:12px;border:1px solid #334155;box-shadow:0 20px 50px rgba(0,0,0,0.55);display:flex;flex-direction:column;overflow:hidden;">
            <div style="padding:14px 18px;background:#1e293b;border-bottom:1px solid #334155;display:flex;justify-content:space-between;align-items:center;">
                <div style="font-weight:800;font-size:15px;color:#fff;">🗺️ {html.escape(b['title'])} – Projekt-Roadmap & Geplante Features</div>
                <button type="button" onclick="closeRoadmapModal()" style="background:#dc2626;color:#fff;border:none;padding:4px 10px;border-radius:6px;font-size:12px;cursor:pointer;font-weight:700;">✖ Schließen</button>
            </div>
            <div id="sal-roadmap-body" style="padding:18px;overflow-y:auto;line-height:1.5;">Lade Roadmap...</div>
            <div style="padding:10px 18px;background:#1e293b;border-top:1px solid #334155;display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:#94a3b8;">
                <span>Quelle: <code>roadmap.md</code> (Hauptordner)</span>
                <span>{html.escape(b['footer'])}</span>
            </div>
        </div>
    </div>

    <div id="sal-changelog-modal" onclick="if(event.target===this)closeChangelogModal()" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,0.75);z-index:99999;justify-content:center;align-items:center;padding:20px;backdrop-filter:blur(2px);">
        <div style="background:#0f172a;color:#f8fafc;width:100%;max-width:680px;max-height:82vh;border-radius:12px;border:1px solid #334155;box-shadow:0 20px 50px rgba(0,0,0,0.5);display:flex;flex-direction:column;overflow:hidden;">
            <div style="padding:14px 18px;background:#1e293b;border-bottom:1px solid #334155;display:flex;justify-content:space-between;align-items:center;">
                <div style="font-weight:800;font-size:15px;color:#fff;">📋 {html.escape(b['title'])} ({html.escape(b['version'])}) – Changelog</div>
                <button type="button" onclick="closeChangelogModal()" style="background:#dc2626;color:#fff;border:none;padding:4px 10px;border-radius:6px;font-size:12px;cursor:pointer;font-weight:700;">✖ Schließen</button>
            </div>
            <div id="sal-changelog-body" style="padding:18px;overflow-y:auto;line-height:1.5;">
                Lade Changelog...
            </div>
            <div style="padding:10px 18px;background:#1e293b;border-top:1px solid #334155;display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:#94a3b8;">
                <span>Quelle: <code>/app/CHANGELOG.md</code></span>
                <span>{html.escape(b['footer'])}</span>
            </div>
        </div>
    </div>


    <div id="sal-img-modal" onclick="if(event.target===this)closeImagePopup()" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,0.82);z-index:100000;justify-content:center;align-items:center;padding:20px;backdrop-filter:blur(3px);">
        <div style="background:#0f172a;color:#f8fafc;width:auto;min-width:340px;max-width:780px;max-height:88vh;border-radius:12px;border:1px solid #334155;box-shadow:0 24px 60px rgba(0,0,0,0.65);display:flex;flex-direction:column;overflow:hidden;animation:salPopIn 0.15s ease-out;">
            <div style="padding:10px 16px;background:#1e293b;border-bottom:1px solid #334155;display:flex;justify-content:space-between;align-items:center;gap:14px;">
                <div style="display:flex;align-items:center;gap:8px;overflow:hidden;">
                    <span>🖼️</span>
                    <b id="sal-img-title" style="font-size:13.5px;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:420px;">Bild-Vorschau</b>
                </div>
                <div style="display:flex;gap:6px;align-items:center;">
                    <button type="button" onclick="toggleImgZoom()" style="background:#334155;color:#e2e8f0;border:none;padding:4px 9px;border-radius:5px;font-size:11.5px;cursor:pointer;font-weight:600;" title="Größe umschalten">🔍 Zoom</button>
                    <a id="sal-img-dl" href="#" download class="btn btn-secondary" style="padding:4px 9px;font-size:11.5px;text-decoration:none;">⬇ Download</a>
                    <button type="button" onclick="closeImagePopup()" style="background:#dc2626;color:#fff;border:none;padding:4px 10px;border-radius:5px;font-size:11.5px;cursor:pointer;font-weight:700;">✖</button>
                </div>
            </div>
            <div style="padding:14px;background:#020617;display:flex;justify-content:center;align-items:center;overflow:auto;max-height:70vh;">
                <img id="sal-img-el" src="" alt="Vorschau" onclick="toggleImgZoom()" style="max-width:100%;max-height:64vh;object-fit:contain;border-radius:6px;cursor:zoom-in;transition:transform 0.18s ease;">
            </div>
            <div id="sal-img-meta" style="padding:9px 16px;background:#1e293b;border-top:1px solid #334155;font-size:11.5px;color:#94a3b8;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
                <span>⏳ Lade Bild-Details via AJAX...</span>
            </div>
        </div>
    </div>
    <style>
        @keyframes salPopIn {{ from {{ transform: scale(0.93); opacity: 0; }} to {{ transform: scale(1); opacity: 1; }} }}
    </style>
    <script>
        let salImgZoomed = false;
        async function openImagePopup(imgUrl, fallbackTitle) {{
            const modal = document.getElementById("sal-img-modal");
            const imgEl = document.getElementById("sal-img-el");
            const titleEl = document.getElementById("sal-img-title");
            const dlEl = document.getElementById("sal-img-dl");
            const metaEl = document.getElementById("sal-img-meta");
            if (!modal || !imgEl) return;

            salImgZoomed = false;
            imgEl.style.maxHeight = "64vh";
            imgEl.style.maxWidth = "100%";
            imgEl.style.cursor = "zoom-in";
            imgEl.src = imgUrl;
            dlEl.href = imgUrl;
            titleEl.innerText = fallbackTitle || "Bild-Vorschau";
            metaEl.innerHTML = "<span>⏳ Lade Bildinformationen...</span>";
            modal.style.display = "flex";

            try {{
                const res = await fetch("/api/image_info?url=" + encodeURIComponent(imgUrl) + "&t=" + Date.now());
                const info = await res.json();
                if (info && info.ok) {{
                    titleEl.innerText = info.title || fallbackTitle || "Bild-Vorschau";
                    metaEl.innerHTML = `<span>${{info.details}}</span><span style="color:#38bdf8;font-weight:700;">📦 ${{info.size_kb}} KB</span>`;
                }} else {{
                    metaEl.innerHTML = `<span>${{fallbackTitle || 'Bild-Ansicht'}}</span>`;
                }}
            }} catch (e) {{
                metaEl.innerHTML = `<span>${{fallbackTitle || 'Direktansicht'}}</span>`;
            }}
        }}

        function toggleImgZoom() {{
            const imgEl = document.getElementById("sal-img-el");
            if (!imgEl) return;
            salImgZoomed = !salImgZoomed;
            if (salImgZoomed) {{
                imgEl.style.maxHeight = "none";
                imgEl.style.maxWidth = "none";
                imgEl.style.cursor = "zoom-out";
            }} else {{
                imgEl.style.maxHeight = "64vh";
                imgEl.style.maxWidth = "100%";
                imgEl.style.cursor = "zoom-in";
            }}
        }}

        function closeImagePopup() {{
            const modal = document.getElementById("sal-img-modal");
            const imgEl = document.getElementById("sal-img-el");
            if (modal) modal.style.display = "none";
            if (imgEl) imgEl.src = "";
        }}

        document.addEventListener("keydown", (ev) => {{
            if (ev.key === "Escape") {{
                closeImagePopup();
                if (typeof closeRoadmapModal === "function") closeRoadmapModal();
                if (typeof closeChangelogModal === "function") closeChangelogModal();
            }}
        }});
    </script>

    <script>
        async function openRoadmapModal() {{
            const modal = document.getElementById("sal-roadmap-modal");
            const body = document.getElementById("sal-roadmap-body");
            if (!modal || !body) return;
            modal.style.display = "flex";
            body.innerHTML = "<div style='color:#94a3b8;padding:12px;'>⏳ Lade aktuelle roadmap.md...</div>";
            try {{
                const response = await fetch("/api/roadmap?t=" + Date.now());
                if (!response.ok) throw new Error("Status " + response.status);
                const data = await response.json();
                if (!data.ok) throw new Error("Roadmap konnte nicht geladen werden.");
                body.innerHTML = data.html || "<p>Keine Roadmap-Einträge gefunden.</p>";
            }} catch (error) {{
                console.error("Roadmap konnte nicht geladen werden:", error);
                body.innerHTML = "<div style='color:#f87171;'>Fehler beim Laden der Roadmap. Bitte später erneut versuchen.</div>";
            }}
        }}
        function closeRoadmapModal() {{
            const modal = document.getElementById("sal-roadmap-modal");
            if (modal) modal.style.display = "none";
        }}

        async function openChangelogModal() {{
            const modal = document.getElementById("sal-changelog-modal");
            const body = document.getElementById("sal-changelog-body");
            if (!modal || !body) return;
            modal.style.display = "flex";
            body.innerHTML = "<div style='color:#94a3b8;padding:12px;'>⏳ Lade aktuelle CHANGELOG.md...</div>";
            try {{
                const res = await fetch("/api/changelog?t=" + Date.now());
                const data = await res.json();
                body.innerHTML = data.html || "<p>Kein Changelog gefunden.</p>";
            }} catch (e) {{
                body.innerHTML = "<div style='color:#f87171;'>Fehler beim Laden des Changelogs.</div>";
            }}
        }}
        function closeChangelogModal() {{
            const modal = document.getElementById("sal-changelog-modal");
            if (modal) modal.style.display = "none";
        }}
    </script>
    """

def render_admin_branding_sec(db: Session, Setting) -> str:
    b = get_branding_info(db, Setting)
    md_raw = read_changelog_md()
    return f"""
    <div class="card">
        <h3>🎨 Branding, Footer & Changelog verwalten</h3>
        <p style="font-size:12.5px;color:#64748b;margin-top:0;">
            Passe hier den Systemnamen, die Versionsnummer, den Footer-Text sowie die Datei <code>/app/CHANGELOG.md</code> (die neben dem Login und im Footer-Popup angezeigt wird) direkt an.
        </p>
        <form method="post" action="/admin/save_branding" style="display:flex;flex-direction:column;gap:14px;">
            <div style="display:grid;grid-template-columns:1fr 160px 1.4fr;gap:12px;">
                <div>
                    <label style="font-size:12px;"><b>Projekt- / Systemname:</b></label>
                    <input name="suite_title" value="{html.escape(b['title'])}" required style="width:100%;margin-top:4px;font-weight:700;">
                </div>
                <div>
                    <label style="font-size:12px;"><b>Versions-Badge:</b></label>
                    <input name="suite_version" value="{html.escape(b['version'])}" required style="width:100%;margin-top:4px;font-weight:700;">
                </div>
                <div>
                    <label style="font-size:12px;"><b>Footer-Text (unten auf jeder Seite & im Login):</b></label>
                    <input name="footer_text" value="{html.escape(b['footer'])}" required style="width:100%;margin-top:4px;">
                </div>
            </div>

            <div>
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                    <label style="font-size:12px;"><b>Inhalt der Datei <code>/app/CHANGELOG.md</code> (Markdown):</b></label>
                    <a href="javascript:void(0)" onclick="openChangelogModal()" style="font-size:12px;color:#2563eb;font-weight:700;text-decoration:none;">👁️ Vorschau im Popup öffnen</a>
                </div>
                <textarea name="changelog_md" rows="16" style="width:100%;font-family:monospace;font-size:12.5px;background:#0f172a;color:#e2e8f0;padding:12px;border-radius:8px;border:1px solid #334155;">{html.escape(md_raw)}</textarea>
            </div>

            <div style="display:flex;gap:10px;align-items:center;">
                <button type="submit" class="btn-success" style="padding:9px 18px;">💾 Branding, Footer & CHANGELOG.md speichern</button>
            </div>
        </form>
    </div>
    """
