from modules.roles import ADMIN_ROLES
from modules.camera_streams import camera_rtsp_url
import html, urllib.parse
from fastapi import Request
from sqlalchemy.orm import Session

DEFAULT_CAM_GROUPS = "Technik01,Technik02,Lager,Versand,Eingangshalle,Support,Büro"

def get_cam_groups(db: Session, Setting) -> list:
    s = db.query(Setting).filter_by(key="cam_groups").first()
    if not s or not s.value.strip():
        return [g.strip() for g in DEFAULT_CAM_GROUPS.split(",") if g.strip()]
    return [g.strip() for g in s.value.split(",") if g.strip()]

def is_camera_mjpeg(url: str) -> bool:
    try:
        source = urllib.parse.urlsplit(url)
        return source.scheme.lower() in ("http", "https") and bool(source.hostname) and any(
            marker in url.lower()
            for marker in ("nph-zms", "mjpeg", "mjpg", ".jpg", ".jpeg", ".cgi", "snapshot", "mode=jpeg")
        )
    except ValueError:
        return False

def render_cams_view_page(request: Request, user, db: Session, Camera, Setting, cam_group: str, alert_html: str) -> str:
    groups = get_cam_groups(db, Setting)
    q = db.query(Camera).filter_by(is_active=True)
    if cam_group:
        q = q.filter_by(group_name=cam_group)
    cams = q.order_by(Camera.group_name.asc(), Camera.name.asc()).all()
    total_cams = db.query(Camera).filter_by(is_active=True).count()

    all_cls = "btn" if not cam_group else "btn btn-secondary"
    filter_btns = f'<a href="/?tab=cams" class="{all_cls}" style="padding:6px 12px;font-size:12.5px;">📹 Alle Kameras ({total_cams})</a>'
    for g in groups:
        cnt = db.query(Camera).filter_by(group_name=g, is_active=True).count()
        g_cls = "btn" if cam_group == g else "btn btn-secondary"
        filter_btns += f'<a href="/?tab=cams&cam_group={urllib.parse.quote(g)}" class="{g_cls}" style="padding:6px 12px;font-size:12.5px;">🏢 {html.escape(g)} ({cnt})</a>'

    admin_shortcut = ""
    if user.role in ADMIN_ROLES:
        admin_shortcut = '<a href="/?tab=admin&sec=cameras" class="btn btn-cyan" style="padding:6px 12px;font-size:12px;">⚙️ Kameras & Gruppen im Admin-Menü verwalten</a>'

    cards = ""
    for c in cams:
        player_id = f"cam-box-{c.id}"
        stream_u = (c.stream_url or "").strip()
        rtsp_u = camera_rtsp_url(c.rtsp_url, stream_u)
        c_name = c.name or f"Kamera {c.id}"
        c_grp = c.group_name or "Allgemein"
        http_source = ""
        http_direct = ""
        if is_camera_mjpeg(stream_u):
            http_source = f"/cams/http/{c.id}"
            http_direct = stream_u if not urllib.parse.urlsplit(stream_u).username else ""
        elif stream_u.lower().startswith(("http://", "https://")):
            http_source = stream_u
        source_options = []
        if rtsp_u:
            source_options.append('<option value="rtsp">RTSP mit Ton</option>')
        if http_source:
            source_options.append('<option value="http">ZoneMinder / HTTP</option>')
        source_selector = (
            f'<select class="cam-source" aria-label="Streamquelle">{"".join(source_options)}</select>'
            if source_options else ""
        )
        if is_camera_mjpeg(stream_u):
            fallback = '<img class="cam-http" hidden alt="Kamerabild">'
        else:
            fallback = '<iframe class="cam-http" hidden title="HTTP-Kamerastream" allowfullscreen></iframe>'
        media_html = f"""
            <video class="cam-live" controls autoplay muted playsinline hidden></video>
            {fallback}
            <p class="cam-message" role="status">{"Verbinde mit Kamera …" if source_options else "Keine Streamquelle hinterlegt."}</p>
        """
        recording_state = '<span class="badge bg-prio">Aufnahme aktiviert</span>' if c.recording_enabled else ""

        cards += f"""
        <div id="{player_id}" class="cam-card" data-cam-id="{c.id}" data-http="{html.escape(http_source, quote=True)}" data-http-direct="{html.escape(http_direct, quote=True)}" style="background:#0f172a;border:1px solid #334155;border-radius:10px;overflow:hidden;display:flex;flex-direction:column;box-shadow:0 4px 12px rgba(0,0,0,0.12);">
            <div style="background:#1e293b;color:#fff;padding:9px 14px;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #334155;">
                <div style="display:flex;align-items:center;gap:8px;">
                    <span id="cam-dot-{c.id}" style="width:10px;height:10px;border-radius:50%;background:#f59e0b;display:inline-block;"></span>
                    <b style="font-size:13.5px;">{html.escape(c_name)}</b>
                    <span id="cam-st-{c.id}" class="badge bg-amber" style="font-size:10px;">PRÜFE...</span>
                </div>
                <div style="display:flex;align-items:center;gap:6px;">
                    <span class="badge bg-purple" style="font-size:11px;">{html.escape(c_grp)}</span>
                    {recording_state}
                    <button type="button" class="cam-reload btn-secondary" title="Neu laden">Neu laden</button>
                    <button type="button" onclick="toggleCamFullscreen('{player_id}')" style="background:#334155;color:#fff;border:none;padding:4px 8px;border-radius:4px;font-size:11px;cursor:pointer;">⛶ Vollbild</button>
                </div>
            </div>
            <div style="height:240px;background:#000;display:flex;align-items:center;justify-content:center;position:relative;" class="cam-Stage">
                {media_html}
            </div>
            <div style="background:#1e293b;color:#fff;padding:8px 12px;display:flex;gap:8px;flex-wrap:wrap;">
                {source_selector}
                <button type="button" class="cam-recordings btn-secondary">Aufzeichnungen</button>
            </div>
        </div>"""

    return f"""
    {alert_html}
    <div class="card" style="background:linear-gradient(135deg,#0f172a,#1e3a8a);color:#fff;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
            <div>
                <h2 style="color:#fff;margin:0 0 4px 0;">📹 Kamera-Überwachung (Live View Page)</h2>
                <div style="font-size:13px;color:#cbd5e1;">RTSP startet stumm. Den Ton kannst du im Player einschalten, wenn die Kamera eine Tonspur liefert.</div>
            </div>
            <div>{admin_shortcut}</div>
        </div>
        <div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.15);display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
            <span style="font-size:12px;font-weight:700;color:#93c5fd;margin-right:4px;">🔎 Nach Abteilung filtern:</span>
            {filter_btns}
        </div>
    </div>
    <div style="display:grid;grid-template-columns:repeat(auto-fill, minmax(min(100%, 360px), 1fr));gap:16px;margin-bottom:20px;">
        {cards or '<div class="card" style="grid-column:1/-1;text-align:center;color:#64748b;padding:35px;">Noch keine Kameras hinterlegt.</div>'}
    </div>
    {CAMERA_PLAYER}
    """


CAMERA_PLAYER = r"""
<style>
.cam-Stage video, .cam-Stage img, .cam-Stage iframe { width:100%;height:100%;object-fit:contain;border:0; }
.cam-Stage [hidden] { display:none; }
.cam-message { color:#e2e8f0;background:#1e293b;position:absolute;bottom:8px;margin:0 12px;padding:6px 10px;border-radius:6px;pointer-events:none; }
.cam-recording-dialog { width:min(760px,calc(100% - 24px));max-height:90vh;border:1px solid #cbd5e1;border-radius:10px; }
.cam-recording-dialog::backdrop { background:rgba(15,23,42,.65); }
.cam-recording-dialog video { width:100%;max-height:55vh;background:black; }
</style>
<dialog class="cam-recording-dialog" aria-labelledby="cam-recording-title">
    <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
        <h2 id="cam-recording-title">Aufzeichnungen</h2>
        <form method="dialog"><button type="submit">Schließen</button></form>
    </div>
    <p class="cam-recording-status" role="status"></p>
    <label>Aufnahme auswählen <select class="cam-recording-list" disabled></select></label>
    <video class="cam-recording-player" controls playsinline hidden></video>
</dialog>
<script src="/cams/assets/hls.js"></script>
<script>
(() => {
    const dialog = document.querySelector('.cam-recording-dialog');
    const clipPlayer = dialog.querySelector('video');
    const clipList = dialog.querySelector('select');
    const clipStatus = dialog.querySelector('.cam-recording-status');
    let clipRequest;
    clipList.addEventListener('change', () => {
        if (!clipList.value) return;
        clipPlayer.src = clipList.value;
        clipPlayer.hidden = false;
        clipPlayer.play().catch(() => {});
    });
    clipPlayer.addEventListener('error', () => {
        if (clipPlayer.hasAttribute('src')) clipStatus.textContent = 'Die Aufnahme konnte nicht abgespielt werden.';
    });
    dialog.addEventListener('close', () => {
        clipRequest?.abort();
        clipPlayer.removeAttribute('src');
        clipPlayer.load();
        clipPlayer.hidden = true;
    });

    document.querySelectorAll('.cam-card').forEach(card => {
        const id = card.dataset.camId;
        const source = card.querySelector('.cam-source');
        const video = card.querySelector('.cam-live');
        const http = card.querySelector('.cam-http');
        const message = card.querySelector('.cam-message');
        const dot = card.querySelector('#cam-dot-' + id);
        const badge = card.querySelector('#cam-st-' + id);
        let player;
        let pending;
        let retry;
        let bootTimer;
        let waitSince;
        let directFallback;

        function status(label, color, detail = '') {
            badge.textContent = label;
            badge.className = 'badge bg-' + color;
            dot.style.background = {green: '#22c55e', amber: '#f59e0b', prio: '#ef4444'}[color];
            message.textContent = detail;
            message.hidden = !detail;
        }
        function cleanup() {
            pending?.abort();
            clearTimeout(retry);
            clearTimeout(bootTimer);
            player?.destroy();
            player = null;
            video.removeAttribute('src');
            video.load();
            http.removeAttribute('src');
            video.hidden = http.hidden = true;
        }
        async function start() {
            cleanup();
            if (!source) {
                status('OFFLINE', 'prio', 'Keine Streamquelle hinterlegt.');
                return;
            }
            status('VERBINDET', 'amber', 'Verbinde mit Kamera …');
            if (source.value === 'http') {
                http.hidden = false;
                directFallback = false;
                const url = card.dataset.http;
                http.src = url.startsWith('/cams/http/') ? url + '?t=' + Date.now() : url;
                return;
            }
            waitSince ??= Date.now();
            const controller = new AbortController();
            pending = controller;
            const playlist = '/cams/hls/' + id + '/live.m3u8';
            try {
                const response = await fetch(playlist, {cache: 'no-store', signal: controller.signal});
                if (response.status === 503) {
                    if (Date.now() - waitSince > 20000) {
                        status('OFFLINE', 'prio', 'Kein RTSP-Signal. Prüfe die RTSP-Adresse und ob die Kamera weitere Verbindungen zulässt.');
                    } else {
                        status('VERBINDET', 'amber', 'Warte auf das RTSP-Signal …');
                    }
                    retry = setTimeout(start, 3500);
                    return;
                }
                if (!response.ok) throw new Error();
                video.hidden = false;
                bootTimer = setTimeout(() => {
                    status('OFFLINE', 'prio', 'RTSP liefert zurzeit kein abspielbares Signal.');
                    retry = setTimeout(start, 4500);
                }, 20000);
                if (window.Hls?.isSupported()) {
                    player = new Hls({liveSyncDurationCount: 3, maxBufferLength: 12});
                    player.on(Hls.Events.ERROR, (_, data) => {
                        if (!data.fatal || controller.signal.aborted) return;
                        clearTimeout(bootTimer);
                        status('OFFLINE', 'prio', 'RTSP-Verbindung unterbrochen. Erneuter Versuch …');
                        clearTimeout(retry);
                        retry = setTimeout(start, 4500);
                    });
                    player.loadSource(playlist);
                    player.attachMedia(video);
                } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
                    video.src = playlist;
                } else {
                    clearTimeout(bootTimer);
                    status('OFFLINE', 'prio', 'Dieser Browser kann den RTSP-Player nicht öffnen.');
                }
                video.play().catch(() => {});
            } catch (error) {
                if (controller.signal.aborted) return;
                status('OFFLINE', 'prio', 'RTSP-Stream konnte nicht geladen werden.');
                retry = setTimeout(start, 5000);
            }
        }
        video.addEventListener('loadeddata', () => {
            if (source?.value !== 'rtsp' || video.hidden) return;
            clearTimeout(bootTimer);
            clearTimeout(retry);
            waitSince = undefined;
            status('ONLINE', 'green');
        });
        video.addEventListener('error', () => {
            if (source?.value !== 'rtsp' || video.hidden || player || !video.hasAttribute('src')) return;
            clearTimeout(bootTimer);
            clearTimeout(retry);
            status('OFFLINE', 'prio', 'RTSP-Verbindung unterbrochen. Erneuter Versuch …');
            retry = setTimeout(start, 4500);
        });
        video.addEventListener('ended', () => {
            if (source?.value !== 'rtsp' || video.hidden) return;
            clearTimeout(retry);
            retry = setTimeout(start, 3500);
        });
        http.addEventListener('load', () => {
            if (source?.value === 'http' && http.hasAttribute('src')) status('ONLINE', 'green');
        });
        http.addEventListener('error', () => {
            if (source?.value === 'http' && http.hasAttribute('src')) {
                if (!directFallback && card.dataset.httpDirect) {
                    directFallback = true;
                    http.src = card.dataset.httpDirect;
                    return;
                }
                status('OFFLINE', 'prio', 'ZoneMinder-/HTTP-Stream nicht erreichbar.');
            }
        });
        function restart() {
            waitSince = undefined;
            start();
        }
        source?.addEventListener('change', restart);
        card.querySelector('.cam-reload').addEventListener('click', restart);
        card.querySelector('.cam-recordings').addEventListener('click', async () => {
            clipRequest?.abort();
            const controller = new AbortController();
            clipRequest = controller;
            clipList.replaceChildren(new Option('Aufnahme auswählen …', ''));
            clipList.disabled = true;
            clipStatus.textContent = 'Aufzeichnungen werden geladen …';
            dialog.showModal();
            try {
                const result = await fetch('/cams/recordings/' + id, {signal: controller.signal});
                if (!result.ok) throw new Error();
                const clips = await result.json();
                if (controller.signal.aborted) return;
                clipStatus.textContent = clips.length ? '' : 'Keine abgeschlossenen Aufnahmen vorhanden.';
                for (const clip of clips) clipList.add(new Option(clip.label, clip.url));
                clipList.disabled = !clips.length;
            } catch (error) {
                if (!controller.signal.aborted) clipStatus.textContent = 'Aufzeichnungen konnten nicht geladen werden.';
            }
        });
        window.addEventListener('pagehide', cleanup);
        window.addEventListener('pageshow', event => { if (event.persisted) start(); });
        start();
    });
})();
function toggleCamFullscreen(id) {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.getElementById(id)?.requestFullscreen().catch(() => {});
}
</script>
"""


def render_admin_cameras_sec(db: Session, Camera, Setting) -> str:
    groups = get_cam_groups(db, Setting)
    cams = db.query(Camera).order_by(Camera.group_name.asc(), Camera.id.asc()).all()
    group_chips = "".join([f'<span style="display:inline-flex;align-items:center;gap:6px;background:#e0f2fe;color:#0369a1;border:1px solid #bae6fd;padding:5px 10px;border-radius:16px;font-size:12px;font-weight:700;margin:0 6px 6px 0;">🏢 {html.escape(g)}<form method="post" action="/admin/cams/delete_group" style="margin:0;display:inline;"><input type="hidden" name="group_name" value="{html.escape(g)}"><button type="submit" style="background:none;border:none;color:#dc2626;padding:0 2px;font-size:12px;cursor:pointer;font-weight:800;">✖</button></form></span>' for g in groups])
    group_opts = "".join([f'<option value="{html.escape(g)}">{html.escape(g)}</option>' for g in groups])
    cam_rows = ""
    for c in cams:
        c_grp = c.group_name or "Technik01"
        g_sel = "".join([f'<option value="{html.escape(g)}" {"selected" if g == c_grp else ""}>{html.escape(g)}</option>' for g in groups])
        cam_rows += f"""<tr><td><b>#{c.id}</b></td><td><form method="post" action="/admin/cams/update" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:6px;align-items:center;margin:0;"><input type="hidden" name="cam_id" value="{c.id}"><input name="name" value="{html.escape(c.name or '')}" required><select name="group_name">{g_sel}</select><input name="rtsp_url" value="{html.escape(c.rtsp_url or '')}" placeholder="RTSP-URL (rtsp://...)"><input name="stream_url" value="{html.escape(c.stream_url or '')}" placeholder="ZoneMinder-/HTTP-URL"><label><input type="checkbox" name="recording_enabled" value="true" {"checked" if c.recording_enabled else ""}> RTSP aufzeichnen</label><button type="submit" style="padding:6px 10px;font-size:12px;">💾 Speichern</button></form></td><td><form method="post" action="/admin/cams/delete" onsubmit="return confirm('Kamera löschen?');" style="margin:0;"><input type="hidden" name="cam_id" value="{c.id}"><button type="submit" class="btn-danger" style="padding:6px 10px;font-size:12px;">✖</button></form></td></tr>"""
    return f"""<div class="card"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;"><h3 style="margin:0;">📹 Camera System – Gruppen, RTSP & ZoneMinder</h3><a href="/?tab=cams" class="btn btn-cyan" style="padding:6px 12px;font-size:12px;">👁️ Zur View-Page</a></div><div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;padding:12px;margin-bottom:16px;font-size:12.5px;color:#1e40af;">Trage für Livebild, Ton und Aufzeichnung die direkte RTSP-Adresse in Feld 1 ein. Feld 2 ist die alternative ZoneMinder-/HTTP-Quelle. Wenn die Kamera nur eine RTSP-Verbindung zulässt, kann ein parallel verbundener ZoneMinder-Server die direkte Verbindung blockieren. Aufzeichnungen werden in etwa einminütigen Clips gespeichert.</div><div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:14px;margin-bottom:18px;"><h4 style="margin:0 0 8px 0;">1. Kamera-Gruppen</h4><div style="margin-bottom:10px;">{group_chips}</div><form method="post" action="/admin/cams/add_group" style="display:flex;gap:8px;max-width:460px;"><input name="new_group" placeholder="Neue Gruppe..." required style="flex:1;"><button type="submit" class="btn-cyan">+ Gruppe</button></form></div><div style="background:#f0fdf4;border:1px solid #86efac;border-radius:8px;padding:14px;margin-bottom:18px;"><h4 style="margin:0 0 10px 0;">2. Neue Kamera hinzufügen</h4><form method="post" action="/admin/cams/add" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;align-items:end;"><div><label style="font-size:11.5px;"><b>Name:</b></label><input name="name" required style="width:100%;"></div><div><label style="font-size:11.5px;"><b>Abteilung:</b></label><select name="group_name" style="width:100%;">{group_opts}</select></div><div><label style="font-size:11.5px;"><b>RTSP-URL (Feld 1):</b></label><input name="rtsp_url" placeholder="rtsp://..." style="width:100%;"></div><div><label style="font-size:11.5px;"><b>ZoneMinder / HTTP-Stream (Feld 2):</b></label><input name="stream_url" placeholder="http://.../zm/cgi-bin/nph-zms?..." style="width:100%;"></div><label><input type="checkbox" name="recording_enabled" value="true"> RTSP aufzeichnen</label><button type="submit" class="btn-success">+ Speichern</button></form></div><h4>3. Kameras ({len(cams)})</h4><table><thead><tr><th>ID</th><th>Bearbeiten (Name / Gruppe / RTSP / ZoneMinder-HTTP)</th><th>Löschen</th></tr></thead><tbody>{cam_rows}</tbody></table></div>"""
