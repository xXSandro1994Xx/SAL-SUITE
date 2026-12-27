import hmac
import secrets
import uuid
from datetime import datetime
from urllib.parse import quote, urlsplit
from flask import request, Response, jsonify, redirect, url_for, flash
from app import app, db, Message, Notification, current_user, render_page
from v5_features import LiveStream, get_media_server_url, user_can_stream

# Eigene Tabelle für den Live-Stream-Chat (verhindert PostgreSQL Foreign-Key Fehler!)
class LiveChatMessage(db.Model):
    __tablename__ = "live_chat_messages"
    id = db.Column(db.Integer, primary_key=True)
    stream_id = db.Column(db.Integer, nullable=False)
    sender_name = db.Column(db.String(100), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.String(40), default=lambda: datetime.now().strftime("%H:%M"))

with app.app_context():
    db.create_all()


# =========================================================
# 1. DIREKT IM BROWSER ODER PER OBS STUDIO LIVE GEHEN
# =========================================================
@app.route("/live/vorschau")
def live_preview():
    u = current_user()
    if not u or not user_can_stream(u):
        flash("Du hast keine Berechtigung für das Live-Studio.")
        return redirect(url_for("live_studio"))

    return render_page("""
    <style>
        .studio-preview { display:grid; grid-template-columns:minmax(0, 1fr) 280px; gap:1rem; }
        .studio-screen { aspect-ratio:16/9; width:100%; background:#000; border-radius:10px; object-fit:contain; }
        .studio-controls { display:grid; gap:0.6rem; align-content:start; }
        .studio-controls button { width:100%; text-align:left; }
        .studio-controls button:disabled { opacity:0.5; cursor:not-allowed; }
        .studio-status { margin-top:0.75rem; color:var(--text); }
        @media (max-width:820px) { .studio-preview { grid-template-columns:1fr; } }
    </style>
    <div class="card">
        <h2>🎛️ Studio-Vorschau</h2>
        <p style="color:var(--muted); margin:0.5rem 0 1rem;">Kamera, Bildschirm und Mikrofon lokal testen. Diese Vorschau sendet oder speichert nichts; sie ist noch nicht mit dem Live-Stream verbunden.</p>
        <div class="studio-preview">
            <div>
                <video id="studioPreview" class="studio-screen" autoplay muted playsinline aria-label="Lokale Video-Vorschau"></video>
                <p id="studioStatus" class="studio-status" role="status" aria-live="polite">Keine Quelle aktiv. Du bist nicht live.</p>
            </div>
            <div class="studio-controls">
                <h3>Quellen &amp; Szenen</h3>
                <button type="button" id="studioCamera">Kamera einschalten</button>
                <button type="button" id="studioScreen">Bildschirm teilen</button>
                <button type="button" id="studioShowCamera" class="btn-secondary" disabled>Kamera anzeigen</button>
                <button type="button" id="studioShowScreen" class="btn-secondary" disabled>Bildschirm anzeigen</button>
                <h3>Audio</h3>
                <button type="button" id="studioMic">Mikrofon einschalten</button>
                <button type="button" id="studioMute" class="btn-secondary" disabled>Mikrofon stummschalten</button>
                <button type="button" id="studioStop" class="btn-danger">Alle Quellen beenden</button>
                <a class="btn btn-secondary" href="{{ url_for('live_studio') }}">Zurück zum Live-Bereich</a>
            </div>
        </div>
    </div>
    <script>
    (() => {
        const preview = document.getElementById('studioPreview');
        const status = document.getElementById('studioStatus');
        const cameraButton = document.getElementById('studioCamera');
        const screenButton = document.getElementById('studioScreen');
        const micButton = document.getElementById('studioMic');
        const cameraScene = document.getElementById('studioShowCamera');
        const screenScene = document.getElementById('studioShowScreen');
        const muteButton = document.getElementById('studioMute');
        const sources = {camera: null, screen: null, mic: null};
        let activeScene = null;
        let generation = 0;
        const labels = {camera: 'Kamera', screen: 'Bildschirm'};

        function stopStream(stream) {
            if (stream) stream.getTracks().forEach(track => track.stop());
        }
        function update() {
            cameraScene.disabled = !sources.camera;
            screenScene.disabled = !sources.screen;
            muteButton.disabled = !sources.mic;
            muteButton.textContent = sources.mic && !sources.mic.getAudioTracks()[0].enabled ? 'Mikrofon aktivieren' : 'Mikrofon stummschalten';
            preview.srcObject = activeScene ? sources[activeScene] : null;
            const scene = activeScene ? labels[activeScene] + ' in der Vorschau.' : 'Keine Videoquelle aktiv.';
            const audio = sources.mic ? (sources.mic.getAudioTracks()[0].enabled ? ' Mikrofon aktiv.' : ' Mikrofon stumm.') : '';
            status.textContent = scene + audio + ' Du bist nicht live.';
        }
        function stopAll() {
            generation++;
            Object.keys(sources).forEach(name => { stopStream(sources[name]); sources[name] = null; });
            activeScene = null;
            update();
        }
        async function startSource(name, button) {
            if (!navigator.mediaDevices || (name === 'screen' && !navigator.mediaDevices.getDisplayMedia)) {
                status.textContent = 'Diese Funktion ist nicht verfügbar. Verwende einen unterstützten Browser über HTTPS.';
                return;
            }
            const currentGeneration = generation;
            button.disabled = true;
            try {
                const stream = name === 'screen'
                    ? await navigator.mediaDevices.getDisplayMedia({video:true, audio:false})
                    : await navigator.mediaDevices.getUserMedia(name === 'mic' ? {audio:true, video:false} : {video:true, audio:false});
                if (currentGeneration !== generation) { stopStream(stream); return; }
                stopStream(sources[name]);
                sources[name] = stream;
                stream.getTracks().forEach(track => track.addEventListener('ended', () => {
                    if (sources[name] !== stream) return;
                    stopStream(stream);
                    sources[name] = null;
                    if (activeScene === name) activeScene = sources.camera ? 'camera' : (sources.screen ? 'screen' : null);
                    update();
                }));
                if (name !== 'mic') activeScene = name;
                update();
            } catch (error) {
                console.error('Studio-Quelle konnte nicht gestartet werden:', error);
                status.textContent = 'Quelle konnte nicht gestartet werden. Bitte Berechtigung und Gerät prüfen. Du bist nicht live.';
            } finally { button.disabled = false; }
        }
        cameraButton.addEventListener('click', () => startSource('camera', cameraButton));
        screenButton.addEventListener('click', () => startSource('screen', screenButton));
        micButton.addEventListener('click', () => startSource('mic', micButton));
        cameraScene.addEventListener('click', () => { activeScene = 'camera'; update(); });
        screenScene.addEventListener('click', () => { activeScene = 'screen'; update(); });
        muteButton.addEventListener('click', () => {
            if (!sources.mic) return;
            const track = sources.mic.getAudioTracks()[0];
            track.enabled = !track.enabled;
            update();
        });
        document.getElementById('studioStop').addEventListener('click', stopAll);
        window.addEventListener('pagehide', stopAll);
    })();
    </script>
    """)


@app.route("/live/direct-start", methods=["POST"])
def start_direct_browser_stream():
    u = current_user()
    if not u or not user_can_stream(u):
        flash("Du benötigst eine Freigabe für das Live-Studio.")
        return redirect(url_for("live_studio"))

    mode = request.form.get("stream_mode", "browser")  # browser | obs
    if mode not in ("browser", "obs"):
        return "Ungültiger Stream-Modus.", 400
    title = request.form.get("title", "").strip() or f"🔴 Live mit {u.display_name}"
    desc = request.form.get("description", "").strip()
    stream_key = uuid.uuid4().hex
    publish_key = secrets.token_urlsafe(32)
    try:
        media_base = get_media_server_url()
    except ValueError as error:
        flash(str(error))
        return redirect(url_for("live_studio"))
    viewer_url = f"{media_base}/{stream_key}"

    LiveStream.query.filter_by(user_id=u.id, is_live=True).update({"is_live": False})
    stream = LiveStream(
        user_id=u.id,
        title=title,
        description=desc,
        stream_url=viewer_url,
        publish_key=publish_key,
        stream_mode=mode,
        is_live=True
    )
    db.session.add(stream)
    db.session.commit()

    flash("Streamraum ist bereit. Starte die Übertragung im Browser-Cockpit oder verbinde OBS mit den angezeigten Zugangsdaten.")
    return redirect(url_for("live_broadcaster_cockpit", stream_id=stream.id))


@app.route("/live/cockpit/<int:stream_id>")
def live_broadcaster_cockpit(stream_id):
    u = current_user()
    stream = LiveStream.query.get_or_404(stream_id)
    if not u or (u.id != stream.user_id and not u.is_admin):
        return redirect(url_for("live_studio"))

    parsed_stream_url = urlsplit(stream.stream_url)
    stream_key = parsed_stream_url.path.strip("/").split("/")[-1]
    media_base = f"{parsed_stream_url.scheme}://{parsed_stream_url.netloc}"
    media_host = parsed_stream_url.hostname or urlsplit("//" + request.host).hostname
    if not media_host:
        return "Der Streaming-Host konnte nicht ermittelt werden.", 500
    rtmp_host = f"[{media_host}]" if ":" in media_host else media_host
    mode = stream.stream_mode
    whip_url = f"{media_base}/{stream_key}/whip"
    obs_rtmp_server = f"rtmp://{rtmp_host}:1935"
    obs_rtmp_stream_key = f"{stream_key}?user=publisher&pass={quote(stream.publish_key, safe='')}"
    publish_password = stream.publish_key

    return render_page("""
    <div class="card" style="border:2px solid #ef4444;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem; margin-bottom:1rem;">
            <div>
                <span class="badge" style="background:#dc2626; color:white; border:none;">🔴 LIVE COCKPIT ({{ 'OBS STUDIO MODUS' if mode == 'obs' else 'BROWSER KAMERA MODUS' }})</span>
                <strong style="font-size:1.15rem; margin-left:0.5rem;">{{ stream.title }}</strong>
            </div>
            <div style="display:flex; gap:0.5rem;">
                <a href="{{ url_for('live_studio') }}" target="_blank" class="btn btn-secondary btn-sm">👁️ Zuschauer-Ansicht (Neuer Tab)</a>
                <form method="post" action="{{ url_for('live_studio') }}" style="display:inline;">
                    <input type="hidden" name="action" value="stop_stream">
                    <input type="hidden" name="stream_id" value="{{ stream.id }}">
                    <button type="submit" class="btn-danger btn-sm">⏹️ Stream beenden</button>
                </form>
            </div>
        </div>

        <div style="background:var(--bg); border:1px solid var(--border); border-radius:10px; padding:0.9rem; margin-bottom:1rem;">
            <h4 style="margin-bottom:0.4rem;">📡 OBS-Zugangsdaten (Stream-URL und Stream-Schlüssel):</h4>
            <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap:0.6rem;">
                <div><label style="font-size:0.75rem; color:var(--muted);">OBS-Server (RTMP):</label><input type="text" value="{{ obs_rtmp_server }}" readonly onclick="this.select()"></div>
                <div><label style="font-size:0.75rem; color:var(--muted);">OBS Stream-Key (inkl. Authentifizierung):</label><input type="text" value="{{ obs_rtmp_stream_key }}" readonly onclick="this.select()"></div>
                <div><label style="font-size:0.75rem; color:var(--muted);">WHIP-Benutzername:</label><input type="text" value="publisher" readonly onclick="this.select()"></div>
                <div><label style="font-size:0.75rem; color:var(--muted);">WHIP-Publish-Passwort:</label><input type="password" value="{{ publish_password }}" readonly onclick="this.select()"></div>
                <div><label style="font-size:0.75rem; color:var(--muted);">WHIP-Endpunkt (OBS WebRTC):</label><input type="text" value="{{ whip_url }}" readonly onclick="this.select()"></div>
            </div>
            <p style="font-size:0.78rem; color:var(--muted); margin-top:0.4rem;">Der RTMP-Key enthält ein separates Sendepasswort. Das WHIP-Passwort ist nur für den Sender bestimmt.</p>
        </div>

        <div class="split-layout" style="grid-template-columns: 1fr 320px;">
            <div style="background:#000; border-radius:12px; overflow:hidden; aspect-ratio:16/9; min-height:380px;">
                {% if mode == 'obs' %}
                    <iframe src="{{ stream.stream_url }}" style="width:100%; height:100%; border:none;" allow="autoplay; fullscreen" allowfullscreen title="MediaMTX Live-Vorschau"></iframe>
                {% else %}
                    <video id="broadcastPreview" muted autoplay playsinline style="width:100%; height:100%; object-fit:contain;"></video>
                {% endif %}
            </div>
            {% if mode != 'obs' %}
            <div style="grid-column:1; display:flex; flex-wrap:wrap; gap:0.5rem; align-items:center;">
                <button type="button" id="broadcastStart" class="btn-danger">🔴 Übertragung starten</button>
                <button type="button" id="broadcastScreen" class="btn btn-secondary" disabled>Bildschirm teilen</button>
                <button type="button" id="broadcastMute" class="btn btn-secondary" disabled>Mikrofon stummschalten</button>
                <button type="button" id="broadcastStop" class="btn btn-secondary" disabled>Übertragung beenden</button>
                <span id="broadcastStatus" role="status" aria-live="polite">Noch nicht live. Zum Start Kamera- und Mikrofonzugriff erlauben.</span>
            </div>
            {% endif %}

            <!-- LIVE-CHAT DIREKT NEBEN DEM PLAYER -->
            <div style="background:var(--bg); border:1px solid var(--border); border-radius:12px; display:flex; flex-direction:column; height:420px;">
                <div style="padding:0.6rem 0.8rem; border-bottom:1px solid var(--border); font-weight:700;">💬 Live-Stream Chat</div>
                <div id="liveStreamChatBox" style="flex:1; overflow-y:auto; padding:0.7rem; font-size:0.84rem;"></div>
                <form onsubmit="sendLiveStreamChat(event)" style="display:flex; gap:0.3rem; padding:0.5rem; border-top:1px solid var(--border);">
                    <input type="text" id="liveStreamChatInput" placeholder="Im Stream-Chat schreiben..." required style="font-size:0.84rem;">
                    <button type="submit" class="btn-sm">➤</button>
                </form>
            </div>
        </div>
    </div>

    <script>
    {% if mode != 'obs' %}
    (() => {
        const preview = document.getElementById('broadcastPreview');
        const status = document.getElementById('broadcastStatus');
        const startButton = document.getElementById('broadcastStart');
        const screenButton = document.getElementById('broadcastScreen');
        const muteButton = document.getElementById('broadcastMute');
        const stopButton = document.getElementById('broadcastStop');
        const whipUrl = {{ whip_url|tojson }};
        const publishKey = {{ publish_password|tojson }};
        let peer = null;
        let localStream = null;
        let videoTrack = null;
        let cameraTrack = null;
        let screenStream = null;
        let resourceUrl = null;

        function setStatus(message) { status.textContent = message; }
        function authHeaders() {
            return {'Authorization': 'Basic ' + btoa('publisher:' + publishKey)};
        }
        async function waitForIceGathering(connection) {
            if (connection.iceGatheringState === 'complete') return;
            await new Promise((resolve, reject) => {
                const timer = setTimeout(() => {
                    connection.removeEventListener('icegatheringstatechange', check);
                    reject(new Error('Netzwerkverbindung konnte nicht vorbereitet werden'));
                }, 15000);
                function check() {
                    if (connection.iceGatheringState !== 'complete') return;
                    clearTimeout(timer);
                    connection.removeEventListener('icegatheringstatechange', check);
                    resolve();
                }
                connection.addEventListener('icegatheringstatechange', check);
                check();
            });
        }
        async function stopBroadcast() {
            const previousResource = resourceUrl;
            resourceUrl = null;
            if (peer) peer.close();
            peer = null;
            if (localStream) localStream.getTracks().forEach(track => track.stop());
            if (screenStream) screenStream.getTracks().forEach(track => track.stop());
            localStream = null;
            screenStream = null;
            videoTrack = null;
            cameraTrack = null;
            preview.srcObject = null;
            startButton.disabled = false;
            screenButton.disabled = true;
            muteButton.disabled = true;
            stopButton.disabled = true;
            setStatus('Übertragung beendet.');
            if (previousResource) {
                try { await fetch(previousResource, {method:'DELETE', headers:authHeaders(), keepalive:true}); }
                catch (error) { console.warn('WHIP-Verbindung konnte nicht serverseitig beendet werden:', error); }
            }
        }
        async function startBroadcast() {
            startButton.disabled = true;
            setStatus('Kamera und Mikrofon werden angefordert …');
            try {
                localStream = await navigator.mediaDevices.getUserMedia({video:true, audio:true});
                preview.srcObject = localStream;
                peer = new RTCPeerConnection({iceServers:[{urls:'stun:stun.l.google.com:19302'}]});
                peer.addEventListener('connectionstatechange', () => {
                    if (!peer) return;
                    if (peer.connectionState === 'connected') {
                        setStatus('Verbindung hergestellt. Teile den Stream-Link mit deinen Zuschauern.');
                    } else if (peer.connectionState === 'failed') {
                        setStatus('Medienverbindung fehlgeschlagen. WebRTC-Erreichbarkeit und gegebenenfalls TURN prüfen.');
                    } else if (peer.connectionState === 'disconnected') {
                        setStatus('Medienverbindung unterbrochen. Netzwerkverbindung prüfen.');
                    }
                });
                localStream.getTracks().forEach(track => peer.addTrack(track, localStream));
                videoTrack = localStream.getVideoTracks()[0] || null;
                cameraTrack = videoTrack;
                const offer = await peer.createOffer();
                await peer.setLocalDescription(offer);
                await waitForIceGathering(peer);
                setStatus('Verbindung zum Streaming-Server wird aufgebaut …');
                const response = await fetch(whipUrl, {
                    method:'POST',
                    headers:{...authHeaders(), 'Content-Type':'application/sdp', 'Accept':'application/sdp'},
                    body:peer.localDescription.sdp
                });
                if (!response.ok) throw new Error('Streaming-Server antwortet mit HTTP ' + response.status);
                const answer = await response.text();
                const location = response.headers.get('Location');
                if (location) resourceUrl = new URL(location, whipUrl).toString();
                await peer.setRemoteDescription({type:'answer', sdp:answer});
                screenButton.disabled = !videoTrack;
                muteButton.disabled = localStream.getAudioTracks().length === 0;
                stopButton.disabled = false;
                setStatus(peer.connectionState === 'connected'
                    ? 'Verbindung hergestellt. Teile den Stream-Link mit deinen Zuschauern.'
                    : 'Server antwortet; Medienverbindung wird aufgebaut …');
            } catch (error) {
                console.error('Browser-Stream konnte nicht gestartet werden:', error);
                await stopBroadcast();
                setStatus('Streamstart fehlgeschlagen: ' + error.message + '. Berechtigungen, HTTPS und MediaMTX-Verbindung prüfen.');
            }
        }
        startButton.addEventListener('click', startBroadcast);
        stopButton.addEventListener('click', stopBroadcast);
        muteButton.addEventListener('click', () => {
            const track = localStream && localStream.getAudioTracks()[0];
            if (!track) return;
            track.enabled = !track.enabled;
            muteButton.textContent = track.enabled ? 'Mikrofon stummschalten' : 'Mikrofon aktivieren';
        });
        screenButton.addEventListener('click', async () => {
            try {
                screenStream = await navigator.mediaDevices.getDisplayMedia({video:true, audio:false});
                const screenTrack = screenStream.getVideoTracks()[0];
                await peer.getSenders().find(sender => sender.track && sender.track.kind === 'video').replaceTrack(screenTrack);
                videoTrack = screenTrack;
                screenTrack.addEventListener('ended', async () => {
                    if (cameraTrack && peer) {
                        await peer.getSenders().find(sender => sender.track && sender.track.kind === 'video').replaceTrack(cameraTrack);
                        videoTrack = cameraTrack;
                        preview.srcObject = localStream;
                    }
                    screenStream = null;
                }, {once:true});
                preview.srcObject = screenStream;
            } catch (error) {
                console.error('Bildschirmfreigabe konnte nicht gestartet werden:', error);
                setStatus('Bildschirmfreigabe nicht verfügbar oder abgebrochen.');
            }
        });
        window.addEventListener('pagehide', () => {
            if (peer) peer.close();
            if (localStream) localStream.getTracks().forEach(track => track.stop());
            if (screenStream) screenStream.getTracks().forEach(track => track.stop());
        });
    })();
    {% endif %}
    async function loadLiveChat() {
        const res = await fetch('/api/live-chat/{{ stream.id }}');
        if (!res.ok) return;
        const data = await res.json();
        const box = document.getElementById('liveStreamChatBox');
        box.replaceChildren(...data.messages.map(m => {
            const line = document.createElement('div');
            line.style.marginBottom = '0.45rem';
            const time = document.createElement('span');
            time.style.cssText = 'font-size:0.7rem; color:var(--muted);';
            time.textContent = '[' + m.time + '] ';
            const sender = document.createElement('strong');
            sender.style.color = 'var(--accent)';
            sender.textContent = m.sender + ': ';
            line.append(time, sender, document.createTextNode(m.content));
            return line;
        }));
        if (!data.messages.length) {
            const empty = document.createElement('div');
            empty.style.color = 'var(--muted)';
            empty.textContent = 'Noch keine Nachrichten im Stream-Chat...';
            box.append(empty);
        }
        box.scrollTop = box.scrollHeight;
    }
    async function sendLiveStreamChat(e) {
        e.preventDefault();
        const inp = document.getElementById('liveStreamChatInput');
        const txt = inp.value.trim();
        if (!txt) return;
        inp.value = '';
        await fetch('/api/live-chat/{{ stream.id }}', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({content: txt})
        });
        loadLiveChat();
    }
    loadLiveChat();
    setInterval(loadLiveChat, 2500);
    </script>
    """, stream=stream, mode=mode, stream_key=stream_key, obs_rtmp_server=obs_rtmp_server, obs_rtmp_stream_key=obs_rtmp_stream_key, whip_url=whip_url, publish_password=publish_password)


@app.route("/api/mediamtx/auth", methods=["POST"])
def mediamtx_auth():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return "", 401

    action = data.get("action")
    path = data.get("path")
    if not isinstance(path, str):
        return "", 401
    stream_key = path.strip("/").split("/")[-1]
    stream = next((candidate for candidate in LiveStream.query.filter_by(is_live=True).all()
                   if urlsplit(candidate.stream_url).path.strip("/").split("/")[-1] == stream_key), None)
    if not stream:
        return "", 401
    if action in ("read", "playback"):
        return "", 204
    if action != "publish" or data.get("user") != "publisher":
        return "", 401
    supplied_key = data.get("password")
    if not isinstance(supplied_key, str) or not stream.publish_key or not hmac.compare_digest(supplied_key, stream.publish_key):
        return "", 401
    return "", 204


@app.route("/api/live-chat/<int:stream_id>", methods=["GET", "POST"])
def api_live_stream_chat(stream_id):
    stream = db.session.get(LiveStream, stream_id)
    if not stream or not stream.is_live:
        return jsonify({"error": "Stream nicht gefunden oder beendet."}), 404
    u = current_user()
    if request.method == "POST":
        if not u:
            return jsonify({"error": "Anmeldung erforderlich."}), 401
        data = request.get_json(silent=True)
        txt = data.get("content", "").strip() if isinstance(data, dict) and isinstance(data.get("content", ""), str) else ""
        if not txt or len(txt) > 1000:
            return jsonify({"error": "Nachricht muss 1 bis 1000 Zeichen enthalten."}), 400
        db.session.add(LiveChatMessage(stream_id=stream_id, sender_name=u.display_name, content=txt))
        db.session.commit()
        return jsonify({"ok": True})

    msgs = LiveChatMessage.query.filter_by(stream_id=stream_id).order_by(LiveChatMessage.id.asc()).limit(80).all()
    return jsonify({
        "messages": [{"sender": m.sender_name, "content": m.content, "time": m.created_at} for m in msgs]
    })


# =========================================================
# 2. ANDROID APP MANIFEST, SERVICE WORKER & HINTERGRUND-PUSH
# =========================================================
@app.route("/manifest.json")
def pwa_manifest():
    return jsonify({
        "name": "SAL Community & Chat",
        "short_name": "SAL Chat",
        "description": "Community, Kennenlernen & Echtzeit-Chat",
        "start_url": "/m/chat",
        "display": "standalone",
        "background_color": "#0b1120",
        "theme_color": "#ec4899",
        "orientation": "portrait",
        "icons": [
            {"src": "https://ui-avatars.com/api/?name=SAL&background=ec4899&color=fff&size=192&rounded=true&bold=true", "sizes": "192x192", "type": "image/png"},
            {"src": "https://ui-avatars.com/api/?name=SAL&background=8b5cf6&color=fff&size=512&rounded=true&bold=true", "sizes": "512x512", "type": "image/png"}
        ]
    })


@app.route("/sw.js")
def service_worker_js():
    js_code = """
    self.addEventListener('install', event => { self.skipWaiting(); });
    self.addEventListener('activate', event => { event.waitUntil(self.clients.claim()); });
    self.addEventListener('notificationclick', event => {
        event.notification.close();
        const targetUrl = (event.notification.data && event.notification.data.url) ? event.notification.data.url : '/m/chat';
        event.waitUntil(clients.openWindow(targetUrl));
    });
    """
    return Response(js_code, mimetype="application/javascript")


@app.route("/api/mobile/poll-events")
def api_mobile_poll_events():
    u = current_user()
    if not u:
        return jsonify({"authenticated": False})
    last_msg = Message.query.filter_by(receiver_id=u.id).order_by(Message.id.desc()).first()
    last_notif = Notification.query.filter_by(user_id=u.id, is_read=False).order_by(Notification.id.desc()).first()
    return jsonify({
        "authenticated": True,
        "latest_msg": {
            "id": last_msg.id,
            "sender_name": last_msg.sender.display_name if last_msg.sender else "Kontakt",
            "content": last_msg.content or "📷 Hat dir eine Datei / Sprachnachricht gesendet"
        } if last_msg else None,
        "latest_notif": {"id": last_notif.id, "text": last_notif.text, "link": last_notif.link} if last_notif else None
    })
