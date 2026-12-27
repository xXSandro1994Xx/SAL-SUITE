"""Stempeluhr- und Arbeitszeit-Routen der SAL Suite."""
from datetime import datetime
from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session


def register_timetracking_routes(
    app,
    get_db,
    get_current_user,
    WorkTimeLog,
    get_active_work_session,
):
    @app.post("/time/start")
    def time_start(request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if user:
            active = get_active_work_session(db, user.username)
            if not active:
                now_dt = datetime.now()
                db.add(
                    WorkTimeLog(
                        username=user.username,
                        work_date=now_dt.strftime("%Y-%m-%d"),
                        start_time=now_dt,
                        status="working",
                        total_pause_seconds=0,
                    )
                )
                db.commit()
        return RedirectResponse(request.headers.get("referer") or "/", status_code=302)

    @app.post("/time/pause")
    def time_pause(request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if user:
            active = get_active_work_session(db, user.username)
            now_dt = datetime.now()
            if active:
                if active.status == "working":
                    active.status = "paused"
                    active.pause_started_at = now_dt
                elif active.status == "paused":
                    if active.pause_started_at:
                        active.total_pause_seconds = int(active.total_pause_seconds or 0) + max(
                            0, int((now_dt - active.pause_started_at).total_seconds())
                        )
                    active.pause_started_at = None
                    active.status = "working"
                db.commit()
        return RedirectResponse(request.headers.get("referer") or "/", status_code=302)

    @app.post("/time/stop")
    def time_stop(request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        if user:
            active = get_active_work_session(db, user.username)
            now_dt = datetime.now()
            if active:
                if active.status == "paused" and active.pause_started_at:
                    active.total_pause_seconds = int(active.total_pause_seconds or 0) + max(
                        0, int((now_dt - active.pause_started_at).total_seconds())
                    )
                active.end_time = now_dt
                active.status = "finished"
                db.commit()
        return RedirectResponse(request.headers.get("referer") or "/", status_code=302)
