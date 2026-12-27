"""RTSP Live-Stream-Konverter und Einzelbild-Abruf für die klassische Kameraansicht."""
import asyncio
import urllib.parse
from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

LAST_CAM_ERRORS = {}


async def grab_rtsp_jpeg(cam_id: int, rtsp_url: str):
    parsed = urllib.parse.urlparse(rtsp_url)
    host = parsed.hostname
    port = parsed.port or 554
    if not host:
        LAST_CAM_ERRORS[cam_id] = "Ungültige RTSP-URL"
        return None

    try:
        fut = asyncio.open_connection(host, int(port))
        reader, writer = await asyncio.wait_for(fut, timeout=0.7)
        writer.close()
        await writer.wait_closed()
    except Exception:
        LAST_CAM_ERRORS[cam_id] = f"Offline: Keine Antwort von {host}:{port}"
        return None

    for transport_args in [["-rtsp_transport", "tcp"], []]:
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-analyzeduration", "1500000", "-probesize", "1500000",
            *transport_args,
            "-i", rtsp_url,
            "-frames:v", "1", "-q:v", "5", "-vf", "scale=800:-1",
            "-f", "image2", "pipe:1",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=3.5)
            if proc.returncode == 0 and stdout and len(stdout) > 200:
                LAST_CAM_ERRORS.pop(cam_id, None)
                return stdout
            err_s = stderr.decode("utf-8", errors="ignore").strip()
            if err_s:
                LAST_CAM_ERRORS[cam_id] = err_s
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            LAST_CAM_ERRORS[cam_id] = (
                f"Kamera {host}:{port} blockiert zweiten RTSP-Abruf "
                "(läuft bereits in ZoneMinder -> bitte ZoneMinder-Bildadresse in Feld 2 eintragen!)."
            )
        except Exception as e:
            LAST_CAM_ERRORS[cam_id] = str(e)
    return None


def register_rtsp_camera_routes(app, get_db, get_current_user, Camera):
    @app.get("/cams/live/{cam_id}")
    async def stream_rtsp_camera_live(cam_id: int, request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if not user:
            return HTMLResponse("Nicht angemeldet", status_code=401)
        cam = db.query(Camera).filter_by(id=cam_id).first()
        if not cam:
            return HTMLResponse("Kamera nicht gefunden", status_code=404)

        rtsp_primary = (cam.rtsp_url or "").strip()
        rtsp_backup = (cam.stream_url or "").strip()
        target_rtsp = rtsp_primary if rtsp_primary.lower().startswith("rtsp://") else rtsp_backup
        if not target_rtsp.lower().startswith("rtsp://"):
            return HTMLResponse("Keine RTSP-URL hinterlegt", status_code=400)

        async def mjpeg_generator():
            cmd = [
                "ffmpeg", "-loglevel", "error",
                "-rtsp_transport", "tcp",
                "-i", target_rtsp,
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "-r", "10",
                "-vf", "scale=960:-1",
                "-",
            ]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except Exception:
                return

            buf = b""
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    chunk = await proc.stdout.read(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        start = buf.find(b"\xff\xd8")
                        end = buf.find(b"\xff\xd9", start + 2) if start != -1 else -1
                        if start != -1 and end != -1:
                            jpg_frame = buf[start:end + 2]
                            buf = buf[end + 2:]
                            yield (
                                b"--frame\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                b"Content-Length: " + str(len(jpg_frame)).encode() + b"\r\n\r\n"
                                + jpg_frame + b"\r\n"
                            )
                        else:
                            break
            finally:
                try:
                    proc.kill()
                except Exception:
                    pass

        return StreamingResponse(
            mjpeg_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    @app.get("/cams/frame/{cam_id}")
    async def get_cam_single_frame(cam_id: int, request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if not user:
            return HTMLResponse("Nicht angemeldet", status_code=401)
        cam = db.query(Camera).filter_by(id=cam_id).first()
        if not cam:
            return HTMLResponse("Nicht gefunden", status_code=404)
        rtsp_primary = (cam.rtsp_url or "").strip()
        rtsp_backup = (cam.stream_url or "").strip()
        target_rtsp = rtsp_primary if rtsp_primary.lower().startswith("rtsp://") else rtsp_backup

        jpg_bytes = await grab_rtsp_jpeg(cam_id, target_rtsp)
        if jpg_bytes:
            return Response(
                content=jpg_bytes,
                media_type="image/jpeg",
                headers={"Cache-Control": "no-store"},
            )
        return HTMLResponse("RTSP Frame Error", status_code=502)

    @app.get("/cams/diag/{cam_id}")
    def get_cam_diag_error(cam_id: int):
        return JSONResponse({"error": LAST_CAM_ERRORS.get(cam_id, "Keine Detailmeldung vorhanden.")})
