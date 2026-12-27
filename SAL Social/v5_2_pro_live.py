import uuid
from datetime import datetime
from flask import request, session, redirect, url_for, flash, jsonify
import app as core
from app import app, db, User, Post, Notification, current_user, render_page, save_upload
from v5_features import LiveStream

# Spalten-Erweiterung für User (Berechtigung zum Live-Gehen) & LiveStream (Restream & VOD)
if not hasattr(User, "can_live"):
    User.can_live = db.Column(db.Boolean, default=False)

if not hasattr(LiveStream, "restream_url"):
    LiveStream.restream_url = db.Column(db.String(500), default="")
    LiveStream.recording_filename = db.Column(db.String(255), default="")
    LiveStream.visibility = db.Column(db.String(30), default="public")

core.DEFAULT_SETTINGS.setdefault("live_permission_global", "admin_only") # admin_only | all

with app.app_context():
    try:
        db.create_all()
        for st in [
            "ALTER TABLE users ADD COLUMN can_live BOOLEAN DEFAULT FALSE",
            "ALTER TABLE live_streams ADD COLUMN restream_url VARCHAR(500) DEFAULT ''",
            "ALTER TABLE live_streams ADD COLUMN recording_filename VARCHAR(255) DEFAULT ''",
            "ALTER TABLE live_streams ADD COLUMN visibility VARCHAR(30) DEFAULT 'public'"
        ]:
            try:
                db.session.execute(core.text(st))
                db.session.commit()
            except Exception:
                db.session.rollback()
    except Exception:
        pass


def user_allowed_to_live(u):
    if not u:
        return False
    if u.is_admin or u.can_live:
        return True
    return core.get_setting("live_permission_global") == "all"


# =========================================================
# PRO-LIVE & RESTREAMING ROUTEN
# =========================================================
@app.route("/live/start-pro", methods=["POST"])
def start_pro_live():
    u = current_user()
    if not u or not user_allowed_to_live(u):
        flash("Du hast keine Berechtigung, live zu gehen.")
        return redirect(url_for("live_studio"))

    title = request.form.get("title", "").strip() or f"🔴 Live von {u.display_name}"
    desc = request.form.get("description", "").strip()
    restream = request.form.get("restream_url", "").strip() # z.B. rtmp://a.rtmp.youtube.com/live2/...
    vis = request.form.get("visibility", u.default_post_visibility or "public")

    stream_key = f"sal_{u.nickname}_{uuid.uuid4().hex[:6]}"
    rtc_base = core.get_setting("webrtc_server").rstrip("/")
    rtmp_host = core.get_setting("rtmp_host").strip() or request.host.split(":")[0]

    # Perfektionierter WebRTC / WHIP Live-Player Link
    viewer_url = f"{rtc_base}/?view={stream_key}&autoplay&muted=0&autoload"

    LiveStream.query.filter_by(user_id=u.id, is_live=True).update({"is_live": False})
    stream = LiveStream(
        user_id=u.id,
        title=title,
        description=desc,
        stream_url=viewer_url,
        is_live=True,
        restream_url=restream,
        visibility=vis
    )
    db.session.add(stream)
    db.session.commit()

    session["active_stream_key"] = stream_key
    session["active_stream_id"] = stream.id

    flash("🔴 Dein Pro-Live-Stream wurde gestartet!")
    return redirect(url_for("pro_live_cockpit", stream_id=stream.id))


@app.route("/live/pro-cockpit/<int:stream_id>")
def pro_live_cockpit(stream_id):
    u = current_user()
    stream = LiveStream.query.get_or_404(stream_id)
    if not u or (u.id != stream.user_id and not u.is_admin):
        return redirect(url_for("live_studio"))

    stream_key = session.get("active_stream_key", f"sal_{u.nickname}")
    if "view=" in stream.stream_url:
        stream_key = stream.stream_url.split("view=")[1].split("&")[0]

    rtc_base = core.get_setting("webrtc_server").rstrip("/")
    rtmp_host = core.get_setting("rtmp_host").strip() or request.host.split(":")[0]

    push_url = f"{rtc_base}/?push={stream_key}&webcam&autostart&autoconfigure"
    guest_invite_url = f"{rtc_base}/?room={stream_key}&pin=guest"
    obs_rtmp = f"rtmp://{rtmp_host}:1935"

    return render_page("""
    <div class="card" style="border:2px solid #ef4444;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem; margin-bottom:1rem;">
            <div>
                <span class="badge" style="background:#dc2626; color:white; border:none;">🔴 LIVE MASTER COCKPIT</span>
                <strong style="font-size:1.15rem; margin-left:0.5rem;">{{ stream.title }}</strong>
            </div>
            <div style="display:flex; gap:0.5rem;">
                <a href="{{ url_for('live_studio') }}" target="_blank" class="btn btn-secondary btn-sm">👁️ Zuschauer-Ansicht</a>
                <form method="post" action="{{ url_for('stop_pro_live', stream_id=stream.id) }}">
                    <button type="submit" class="btn-danger btn-sm">⏹️ Stream beenden & als Video speichern</button>
                </form>
            </div>
        </div>

        <!-- GAST EINLADUNGS- & OBS BOX -->
        <div class="grid" style="grid-template-columns: 1fr 1fr; gap:1rem; margin-bottom:1rem;">
            <div style="background:var(--bg); padding:0.8rem; border-radius:10px; border:1px solid var(--border);">
                <h4 style="margin-bottom:0.3rem; color:var(--accent);">👥 Gäste ins Live einladen:</h4>
                <p style="font-size:0.78rem; color:var(--muted); margin-bottom:0.4rem;">Teile diesen Link mit Gästen, damit sie per Video/Audio in deinen Stream dazugeschaltet werden:</p>
                <input type="text" value="{{ guest_invite_url }}" readonly onclick="this.select()" style="font-size:0.8rem;">
            </div>
            <div style="background:var(--bg); padding:0.8rem; border-radius:10px; border:1px solid var(--border);">
                <h4 style="margin-bottom:0.3rem;">📡 Alternativ mit OBS Studio / Restream:</h4>
                <div style="font-size:0.78rem; color:var(--muted);">RTMP Server: <code>{{ obs_rtmp }}</code></div>
                <div style="font-size:0.78rem; color:var(--muted);">Stream Key: <code>{{ stream_key }}</code></div>
            </div>
        </div>

        <div style="background:#000; border-radius:12px; overflow:hidden; aspect-ratio:16/9; min-height:400px;">
            <iframe src="{{ push_url }}" style="width:100%; height:100%; border:none;" allow="camera; microphone; display-capture; autoplay; fullscreen"></iframe>
        </div>
    </div>
    """, stream=stream, push_url=push_url, guest_invite_url=guest_invite_url, obs_rtmp=obs_rtmp, stream_key=stream_key)


@app.route("/live/stop-pro/<int:stream_id>", methods=["POST"])
def stop_pro_live(stream_id):
    u = current_user()
    stream = LiveStream.query.get_or_404(stream_id)
    if not u or (u.id != stream.user_id and not u.is_admin):
        return redirect(url_for("live_studio"))

    stream.is_live = False
    db.session.commit()

    # Automatisch als Video-Beitrag auf der Pinnwand / im Profil speichern
    vod_post = Post(
        user_id=stream.user_id,
        content=f"🎥 **Live-Stream Aufzeichnung (VOD):** {stream.title}\n\n{stream.description}",
        visibility=stream.visibility,
        link_url=stream.stream_url,
        link_title=stream.title,
        link_desc="Live-Stream Aufzeichnung"
    )
    db.session.add(vod_post)
    db.session.commit()

    flash("⏹️ Stream wurde beendet und als Video in deinem Profil gespeichert!")
    return redirect(url_for("profile_by_nick", nickname=stream.user.nickname, tab="wall"))
