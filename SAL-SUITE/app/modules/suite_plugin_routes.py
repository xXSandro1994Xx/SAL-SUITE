"""Admin- und Aktionsrouten für die Modul- und Plugin-Verwaltung der SAL Suite."""
import os
import urllib.parse
from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from modules.plugin_manager import (
    LOADED_PLUGINS,
    SYSTEM_MODULES,
    get_module_status_summary,
    install_plugin_upload,
    scan_and_load_plugins,
    set_plugin_enabled,
)


def _wants_json(request: Request) -> bool:
    if request is None:
        return False
    return (
        request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"
        or "application/json" in (request.headers.get("accept") or "").lower()
    )


def register_plugin_routes(app, get_db, get_current_user, Setting):
    @app.post("/admin/plugins/scan")
    def admin_plugins_scan(request: Request = None, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if user and user.role == "admin":
            found = scan_and_load_plugins(app)
            for pid, pinfo in found.items():
                nt = pinfo.get("nav_tab")
                if isinstance(nt, (tuple, list)) and len(nt) == 2:
                    tid = str(nt[0])
                    db.execute(
                        text(
                            "UPDATE users SET allowed_views = allowed_views || :suffix "
                            "WHERE allowed_views NOT LIKE :pattern;"
                        ),
                        {"suffix": f",{tid}", "pattern": f"%{tid}%"},
                    )
            db.commit()
            msg = f"Plugin-Ordner gescannt ({len(found)} Plugins erkannt)"
            if _wants_json(request):
                return JSONResponse({"ok": True, "message": msg, "count": len(found)})
            return RedirectResponse(
                f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg)}",
                status_code=302,
            )
        if _wants_json(request):
            raise HTTPException(status_code=403, detail="Administratorrechte erforderlich")
        return RedirectResponse("/", status_code=302)

    @app.post("/admin/plugins/upload")
    async def admin_plugins_upload(
        plugin_file: UploadFile = File(...),
        request: Request = None,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if user and user.role == "admin" and plugin_file and plugin_file.filename:
            raw_bytes = await plugin_file.read()
            ok, msg_txt = install_plugin_upload(plugin_file.filename, raw_bytes)
            if not ok:
                if _wants_json(request):
                    return JSONResponse({"ok": False, "detail": msg_txt}, status_code=400)
                return RedirectResponse(
                    f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg_txt)}",
                    status_code=302,
                )
            scan_and_load_plugins(app)
            for pid, pinfo in LOADED_PLUGINS.items():
                nt = pinfo.get("nav_tab")
                if isinstance(nt, (tuple, list)) and len(nt) == 2:
                    tid = str(nt[0])
                    db.execute(
                        text(
                            "UPDATE users SET allowed_views = allowed_views || :suffix "
                            "WHERE allowed_views NOT LIKE :pattern;"
                        ),
                        {"suffix": f",{tid}", "pattern": f"%{tid}%"},
                    )
            db.commit()
            if _wants_json(request):
                return JSONResponse({"ok": True, "message": msg_txt})
            return RedirectResponse(
                f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg_txt)}",
                status_code=302,
            )
        if _wants_json(request):
            raise HTTPException(status_code=403, detail="Administratorrechte oder gültige Datei erforderlich")
        return RedirectResponse("/?tab=admin&sec=plugins", status_code=302)

    @app.post("/admin/plugins/toggle")
    def admin_plugins_toggle(
        plugin_id: str = Form(...),
        enable: str = Form("true"),
        request: Request = None,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if user and user.role == "admin":
            pid = plugin_id.strip()
            wanted = enable == "true"
            changed = set_plugin_enabled(db, Setting, pid, wanted)
            if not changed:
                msg = f"Kernmodul {pid} kann nicht deaktiviert werden."
                if _wants_json(request):
                    return JSONResponse({"ok": False, "detail": msg}, status_code=400)
                return RedirectResponse(
                    f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg)}",
                    status_code=302,
                )
            state_txt = "aktiviert" if wanted else "deaktiviert"
            kind = "Modul" if pid in SYSTEM_MODULES else "Plugin"
            msg = f"{kind} {pid} {state_txt}"
            if _wants_json(request):
                return JSONResponse({"ok": True, "message": msg, "plugin_id": pid, "enabled": wanted})
            return RedirectResponse(
                f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg)}",
                status_code=302,
            )
        if _wants_json(request):
            raise HTTPException(status_code=403, detail="Administratorrechte erforderlich")
        return RedirectResponse("/?tab=admin&sec=plugins", status_code=302)

    @app.post("/admin/plugins/delete")
    def admin_plugins_delete(
        plugin_id: str = Form(...),
        request: Request = None,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if user and user.role == "admin":
            pid = plugin_id.strip()
            if pid in SYSTEM_MODULES:
                msg = "Eingebaute Systemmodule können nur deaktiviert, nicht gelöscht werden."
                if _wants_json(request):
                    return JSONResponse({"ok": False, "detail": msg}, status_code=400)
                return RedirectResponse(
                    f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg)}",
                    status_code=302,
                )
            pinfo = LOADED_PLUGINS.get(pid)
            if pinfo and pinfo.get("file_path") and os.path.exists(pinfo["file_path"]):
                os.remove(pinfo["file_path"])
            scan_and_load_plugins(app)
            msg = f"Plugin {pid} gelöscht"
            if _wants_json(request):
                return JSONResponse({"ok": True, "message": msg})
            return RedirectResponse(
                f"/?tab=admin&sec=plugins&msg={urllib.parse.quote(msg)}",
                status_code=302,
            )
        if _wants_json(request):
            raise HTTPException(status_code=403, detail="Administratorrechte erforderlich")
        return RedirectResponse("/?tab=admin&sec=plugins", status_code=302)

    @app.get("/api/admin/modules")
    def api_admin_modules(request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if not user or user.role != "admin":
            raise HTTPException(status_code=403, detail="Administratorrechte erforderlich")
        return JSONResponse({"ok": True, **get_module_status_summary(db, Setting)})

    @app.post("/api/admin/modules/toggle")
    def api_admin_modules_toggle(
        module_id: str = Form(...),
        enable: str = Form("true"),
        request: Request = None,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if not user or user.role != "admin":
            raise HTTPException(status_code=403, detail="Administratorrechte erforderlich")
        pid = module_id.strip()
        wanted = enable.lower() in ("true", "1", "yes", "on")
        changed = set_plugin_enabled(db, Setting, pid, wanted)
        if not changed:
            raise HTTPException(status_code=400, detail="Kernmodule können nicht deaktiviert werden.")
        return JSONResponse({"ok": True, "module_id": pid, "enabled": wanted})

    @app.post("/plugin_action/{plugin_id}")
    async def handle_dynamic_plugin_action(
        plugin_id: str,
        request: Request,
        db: Session = Depends(get_db),
    ):
        user = get_current_user(request, db)
        if not user:
            return RedirectResponse("/", status_code=302)
        if not LOADED_PLUGINS:
            scan_and_load_plugins(app)
        pinfo = LOADED_PLUGINS.get(plugin_id)
        if pinfo and pinfo.get("module") and hasattr(pinfo["module"], "handle_action"):
            form = await request.form()
            form_dict = {k: v for k, v in form.items()}
            action = str(form_dict.get("plugin_action", "default"))
            msg_res = (
                pinfo["module"].handle_action(
                    action=action, form_data=form_dict, user=user, db=db
                )
                or "Gespeichert"
            )
            nt = pinfo.get("nav_tab")
            if isinstance(nt, (tuple, list)) and len(nt) == 2:
                return RedirectResponse(
                    f"/?tab={nt[0]}&msg={urllib.parse.quote(str(msg_res))}",
                    status_code=302,
                )
            adm = pinfo.get("admin_sec")
            if isinstance(adm, (tuple, list)) and len(adm) == 2:
                return RedirectResponse(
                    f"/?tab=admin&sec={adm[0]}&msg={urllib.parse.quote(str(msg_res))}",
                    status_code=302,
                )
        return RedirectResponse(request.headers.get("referer") or "/", status_code=302)
