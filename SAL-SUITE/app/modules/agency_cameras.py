import asyncio
import html
import os
import re
import secrets
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse


def valid_rtsp(value):
    try:
        url = urlsplit(value)
        return url.scheme.lower() in ('rtsp', 'rtsps') and bool(url.hostname) and not any(c.isspace() for c in value) and (url.port is None or 0 < url.port < 65536)
    except ValueError:
        return False


def install_cameras(app, get_db, admin, portal_page, Camera, uploads_dir):
    recordings = Path(uploads_dir) / 'camera-recordings'
    recordings.mkdir(parents=True, exist_ok=True)
    jobs = {}
    lock = threading.Lock()
    filename_re = re.compile(r'cam-(\d+)-([0-9a-f]{24})\.mkv\Z')

    def camera(db, camera_id):
        obj = db.get(Camera, camera_id)
        if not obj or not obj.is_active or not valid_rtsp(obj.rtsp_url or ''):
            raise HTTPException(404, 'Kamera oder RTSP-Adresse nicht verfügbar.')
        return obj

    def redirect(message, view='live', group=''):
        params = {'notice': message}
        if view != 'live':
            params['view'] = view
        if group:
            params['group'] = group
        return RedirectResponse('/agency/cameras?' + urlencode(params), status_code=303)

    def status(camera_id):
        job = jobs.get(camera_id)
        return bool(job and job[0].poll() is None)

    @app.get('/agency/cameras')
    def overview(request: Request, view: str = 'live', group: str = '', notice: str = '', db=Depends(get_db), user=Depends(admin)):
        view = view if view in {'live', 'recordings'} else 'live'
        all_cameras = db.query(Camera).order_by(Camera.group_name, Camera.name, Camera.id).all()
        groups = sorted({(camera.group_name or '').strip() for camera in all_cameras if (camera.group_name or '').strip()}, key=str.casefold)
        selected_group = group.strip() if group.strip() in groups else ''
        cards = []
        for c in all_cameras:
            if selected_group and (c.group_name or '').strip() != selected_group:
                continue
            name = html.escape(c.name or 'Kamera')
            group = html.escape(c.group_name or '')
            recording = status(c.id)
            job = jobs.get(c.id)
            state = 'Aufnahme läuft' if recording else ('Aufnahme beendet oder fehlgeschlagen – Datei prüfen' if job and job[0].returncode else 'Bereit')
            action = 'stop' if recording else 'start'
            label = 'Aufnahme stoppen' if recording else 'Aufnahme starten'
            if c.is_active and valid_rtsp(c.rtsp_url or ''):
                player = (f'<img src="/agency/cameras/{c.id}/video" alt="Livebild {name}" '
                          'style="width:100%;aspect-ratio:16/9;object-fit:contain;background:#111">'
                          f'<audio controls preload="none" src="/agency/cameras/{c.id}/audio"></audio>'
                          '<small>Ton bei Bedarf starten; Audio und Bild benötigen getrennte Kameraverbindungen.</small>')
                controls = f'<form method="post" action="/agency/cameras/{c.id}/{action}"><button>{label}</button></form>'
            else:
                player, controls = '<p>Keine gültige aktive RTSP-Adresse hinterlegt.</p>', ''
            cards.append(f'<article class="card"><h2>{name}</h2><p>{group} · {state}</p>{player}{controls}'
                         f'<form method="post" action="/agency/cameras/{c.id}/delete" onsubmit="return confirm(\'Kamera entfernen? Aufnahmen bleiben erhalten.\')"><button>Kamera entfernen</button></form></article>')
        files = []
        for path in sorted(recordings.glob('cam-*.mkv'), key=lambda p: p.stat().st_mtime, reverse=True):
            if not filename_re.fullmatch(path.name):
                continue
            active = any(status(cid) and j[1] == path.name for cid, j in jobs.items())
            if active:
                continue
            from datetime import datetime
            timestamp = datetime.fromtimestamp(path.stat().st_mtime).strftime('%d.%m.%Y %H:%M')
            files.append(f'<li><a href="/agency/cameras/recordings/{path.name}">{html.escape(path.name)}</a> · {timestamp} · {path.stat().st_size // 1024 // 1024} MB '
                         f'<form method="post" action="/agency/cameras/recordings/{path.name}/delete" onsubmit="return confirm(\'Aufnahme dauerhaft löschen?\')"><button>Löschen</button></form></li>')
        tabs = ('<nav class="agency-section-menu" aria-label="Kamera System Ansicht">'
                f'<a class="{"active" if view == "live" else ""}" href="/agency/cameras">Kamera-Ansicht</a>'
                f'<a class="{"active" if view == "recordings" else ""}" href="/agency/cameras?view=recordings">Aufnahmen-Ansicht</a>'
                '</nav>')
        if view == 'recordings':
            try:
                from plugins.camera_archive import render_page
                return portal_page(db, user, 'cameras', 'Kamera System', tabs + render_page(request, user, db), notice)
            except (ImportError, OSError):
                pass
            body = (tabs + '<h2>Aufnahmen</h2><p>Aufnahmen werden auf dem persistenten Upload-Speicher abgelegt. Speicherplatz regelmäßig prüfen.</p><ul>'
                    + (''.join(files) or '<li>Keine abgeschlossenen Aufnahmen.</li>') + '</ul>')
        else:
            group_links = [f'<a class="{"active" if not selected_group else ""}" href="/agency/cameras">Alle anzeigen</a>']
            group_links.extend(
                f'<a class="{"active" if selected_group == camera_group else ""}" href="/agency/cameras?{urlencode({"group": camera_group})}">{html.escape(camera_group)}</a>'
                for camera_group in groups
            )
            body = (tabs + '<nav class="agency-section-menu" aria-label="Kamera-Gruppen">' + ''.join(group_links) + '</nav>'
                    '<p>RTSP-Liveansicht mit optionalem Ton und manueller Aufnahme. Eine Aufnahme endet automatisch nach einer Stunde.</p>'
                    '<details><summary>Kamera hinzufügen</summary><form method="post" action="/agency/cameras">'
                    '<label>Name <input name="name" maxlength="160" required></label>'
                    '<label>Gruppe <input name="group_name" maxlength="120"></label>'
                    '<label>RTSP-Adresse <input name="rtsp_url" type="password" maxlength="2048" required autocomplete="off" placeholder="rtsp://benutzer:passwort@kamera/..."></label>'
                    '<button>Kamera speichern</button></form></details>'
                    '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:16px">'
                    + (''.join(cards) or '<p>In dieser Gruppe sind keine Kameras eingerichtet.</p>') + '</div>')
        return portal_page(db, user, 'cameras', 'Kamera System', body, notice)

    @app.post('/agency/cameras')
    def add(name: str = Form(..., max_length=160), group_name: str = Form('', max_length=120), rtsp_url: str = Form(..., max_length=2048), db=Depends(get_db), user=Depends(admin)):
        if not name.strip() or not valid_rtsp(rtsp_url.strip()):
            raise HTTPException(422, 'Bitte Namen und gültige RTSP-Adresse angeben.')
        db.add(Camera(name=name.strip(), group_name=group_name.strip(), rtsp_url=rtsp_url.strip(), stream_url='', is_active=True))
        db.commit()
        return redirect('Kamera gespeichert.')

    @app.post('/agency/cameras/{camera_id}/delete')
    def remove(camera_id: int, db=Depends(get_db), user=Depends(admin)):
        with lock:
            if status(camera_id):
                raise HTTPException(409, 'Zuerst die Aufnahme stoppen.')
            obj = db.get(Camera, camera_id)
            if not obj:
                raise HTTPException(404)
            db.delete(obj)
            db.commit()
        return redirect('Kamera entfernt.')

    async def stream(request, url, audio):
        cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-rtsp_transport', 'tcp', '-i', url]
        cmd += ['-vn', '-ac', '2', '-ar', '44100', '-codec:a', 'libmp3lame', '-f', 'mp3', 'pipe:1'] if audio else ['-an', '-vf', 'fps=8,scale=960:-2', '-q:v', '5', '-f', 'mpjpeg', 'pipe:1']
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            return
        try:
            while not await request.is_disconnected():
                chunk = await asyncio.wait_for(proc.stdout.read(32768), timeout=20)
                if not chunk:
                    break
                yield chunk
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()

    @app.get('/agency/cameras/{camera_id}/video')
    def video(camera_id: int, request: Request, db=Depends(get_db), user=Depends(admin)):
        return StreamingResponse(stream(request, camera(db, camera_id).rtsp_url, False), media_type='multipart/x-mixed-replace; boundary=ffmpeg', headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/agency/cameras/{camera_id}/audio')
    def audio(camera_id: int, request: Request, db=Depends(get_db), user=Depends(admin)):
        return StreamingResponse(stream(request, camera(db, camera_id).rtsp_url, True), media_type='audio/mpeg', headers={'Cache-Control': 'no-store'})

    @app.post('/agency/cameras/{camera_id}/start')
    def start(camera_id: int, db=Depends(get_db), user=Depends(admin)):
        url = camera(db, camera_id).rtsp_url
        with lock:
            if status(camera_id):
                return redirect('Aufnahme läuft bereits.')
            name = f'cam-{camera_id}-{secrets.token_hex(12)}.mkv'
            cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-rtsp_transport', 'tcp', '-i', url, '-t', '3600', '-map', '0:v:0', '-map', '0:a:0?', '-c', 'copy', '-f', 'matroska', str(recordings / name)]
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                raise HTTPException(503, 'FFmpeg konnte nicht gestartet werden.')
            jobs[camera_id] = (proc, name)
        return redirect('Aufnahme gestartet. Nach einer Stunde wird sie automatisch beendet.')

    @app.post('/agency/cameras/{camera_id}/stop')
    def stop(camera_id: int, db=Depends(get_db), user=Depends(admin)):
        camera(db, camera_id)
        with lock:
            if status(camera_id):
                proc = jobs[camera_id][0]
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        return redirect('Aufnahme beendet.')

    def recording_path(name):
        if not filename_re.fullmatch(name):
            raise HTTPException(404)
        path = recordings / name
        if not path.is_file() or any(status(cid) and job[1] == name for cid, job in jobs.items()):
            raise HTTPException(404)
        return path

    @app.get('/agency/cameras/recordings/{name}')
    def download(name: str, user=Depends(admin)):
        return FileResponse(recording_path(name), media_type='video/x-matroska', filename=name, headers={'Cache-Control': 'no-store'})

    @app.post('/agency/cameras/recordings/{name}/delete')
    def delete_recording(name: str, user=Depends(admin)):
        with lock:
            recording_path(name).unlink()
        return redirect('Aufnahme gelöscht.', view='recordings')
