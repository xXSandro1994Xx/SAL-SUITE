/* SAL Chat — WebRTC Audio & Video Call Engine (1:1 Direct & Multi-Party Group Mesh + Mini-Bar) */
'use strict';

(() => {
  const el = id => document.getElementById(id);

  let deps = {
    api: null,
    getMe: () => null,
    toast: () => {},
    onCallListChanged: () => {},
  };

  const callState = {
    openCalls: new Map(), // callId -> call object
    activeCall: null,     // currently joined call object
    incomingCall: null,   // currently ringing incoming call
    dismissedRings: new Set(),
    iceServers: [{ urls: ['stun:stun.l.google.com:19302', 'stun:stun1.l.google.com:19302'] }],
    localStream: null,
    screenStream: null,
    muted: false,
    videoEnabled: false,
    screenSharing: false,
    minimized: false,
    spotlightPeerId: null,
    peers: new Map(),     // peerId -> { pc, stream, iceQueue, makingOffer, analyser }
    processedSignals: new Set(),
    lastSignalId: 0,
    pollTimer: null,
    heartbeatTimer: null,
    clockTimer: null,
    vadTimer: null,
    ringTimer: null,
    audioCtx: null,
    selectedMicId: '',
    selectedCamId: '',
    cameraSwitching: false,
  };

  function avatarNode(user) {
    const letters = ((user?.name || '?').trim().slice(0, 2) || '?').toUpperCase();
    if (user?.avatar) {
      return `<img src="${escapeAttr(user.avatar)}" alt="">`;
    }
    return escapeHtml(letters);
  }

  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }

  function escapeAttr(s) {
    return escapeHtml(s).replace(/"/g, '&quot;');
  }

  // -------------------------------------------------------------------------
  // Synthesized WebAudio Ringtone (No external MP3 required)
  // -------------------------------------------------------------------------
  function playRingBurst() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!callState.audioCtx) callState.audioCtx = new Ctx();
      const ctx = callState.audioCtx;
      if (ctx.state === 'suspended') ctx.resume().catch(() => {});
      const now = ctx.currentTime;
      [523.25, 659.25].forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(freq, now + idx * 0.16);
        gain.gain.setValueAtTime(0.001, now + idx * 0.16);
        gain.gain.exponentialRampToValueAtTime(0.09, now + idx * 0.16 + 0.04);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.16 + 0.45);
        osc.connect(gain).connect(ctx.destination);
        osc.start(now + idx * 0.16);
        osc.stop(now + idx * 0.16 + 0.48);
      });
    } catch (_) {}
  }

  function startRinging() {
    stopRinging();
    playRingBurst();
    callState.ringTimer = setInterval(playRingBurst, 2400);
  }

  function stopRinging() {
    if (callState.ringTimer) {
      clearInterval(callState.ringTimer);
      callState.ringTimer = null;
    }
  }

  // -------------------------------------------------------------------------
  // Local Media & Device Management
  // -------------------------------------------------------------------------
  async function acquireLocalMedia(wantVideo) {
    stopLocalMedia();
    const audioConstraint = callState.selectedMicId
      ? { deviceId: { exact: callState.selectedMicId }, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
      : { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    const wantPortrait = callState.orientationMode === 'portrait' ||
      (callState.orientationMode === 'auto' && window.innerHeight > window.innerWidth);
    const dim = wantPortrait
      ? { width: { ideal: 540, max: 720 }, height: { ideal: 960, max: 1280 }, frameRate: { ideal: 24, max: 30 } }
      : { width: { ideal: 960, max: 1280 }, height: { ideal: 540, max: 720 }, frameRate: { ideal: 24, max: 30 } };
    const videoConstraint = wantVideo
      ? (callState.selectedCamId ? { deviceId: { exact: callState.selectedCamId }, ...dim } : dim)
      : false;

    if (navigator.mediaDevices?.getUserMedia) {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraint, video: videoConstraint });
        callState.localStream = stream;
        callState.videoEnabled = wantVideo && stream.getVideoTracks().length > 0;
        callState.muted = false;
        populateDeviceSelectors();
        return stream;
      } catch (err) {
        if (wantVideo) {
          try {
            const audioOnly = await navigator.mediaDevices.getUserMedia({ audio: audioConstraint, video: false });
            callState.localStream = audioOnly;
            callState.videoEnabled = false;
            callState.muted = false;
            deps.toast('Kamera nicht verfügbar – Audio-Anruf aktiv.');
            populateDeviceSelectors();
            return audioOnly;
          } catch (_) {}
        }
        deps.toast('Mikrofon/Kamera konnte nicht geöffnet werden – Zuhör-Modus aktiv.');
      }
    }
    callState.localStream = new MediaStream();
    callState.videoEnabled = false;
    callState.muted = true;
    return callState.localStream;
  }

  function stopBgProcessor() {
    if (callState.bgRaf) { cancelAnimationFrame(callState.bgRaf); callState.bgRaf = 0; }
    if (callState.bgStream) {
      callState.bgStream.getTracks().forEach(t => t.stop());
      callState.bgStream = null;
    }
    if (callState.bgVideo) {
      try { callState.bgVideo.pause(); callState.bgVideo.srcObject = null; } catch (_) {}
      callState.bgVideo = null;
    }
    callState.bgCanvas = null;
  }

  function stopLocalMedia() {
    stopBgProcessor();
    callState.bgMode = 'none';
    if (callState.screenStream) {
      callState.screenStream.getTracks().forEach(t => t.stop());
      callState.screenStream = null;
    }
    if (callState.localStream) {
      callState.localStream.getTracks().forEach(t => t.stop());
      callState.localStream = null;
    }
    callState.screenSharing = false;
  }

  async function populateDeviceSelectors() {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const micSel = el('micDeviceSelect');
      const camSel = el('camDeviceSelect');
      micSel.replaceChildren();
      camSel.replaceChildren();
      devices.forEach(d => {
        if (d.kind === 'audioinput') {
          const opt = new Option(d.label || `Mikrofon ${micSel.length + 1}`, d.deviceId);
          if (d.deviceId === callState.selectedMicId) opt.selected = true;
          micSel.add(opt);
        } else if (d.kind === 'videoinput') {
          const opt = new Option(d.label || `Kamera ${camSel.length + 1}`, d.deviceId);
          if (d.deviceId === callState.selectedCamId) opt.selected = true;
          camSel.add(opt);
        }
      });
    } catch (_) {}
  }

  function activeVideoTrack() {
    if (callState.screenSharing && callState.screenStream) {
      return callState.screenStream.getVideoTracks()[0] || null;
    }
    if (callState.videoEnabled && callState.bgMode && callState.bgMode !== 'none' && callState.bgStream) {
      return callState.bgStream.getVideoTracks()[0] || null;
    }
    if (callState.videoEnabled && callState.localStream) {
      return callState.localStream.getVideoTracks()[0] || null;
    }
    return null;
  }

  async function replaceOutgoingVideoTrack(track) {
    for (const entry of callState.peers.values()) {
      const sender = entry.pc.getSenders().find(sd => sd.track && sd.track.kind === 'video') ||
        entry.pc.getSenders().find(sd => !sd.track && sd.dtmf === null);
      if (sender) {
        try { await sender.replaceTrack(track); } catch (_) {}
      }
    }
  }

  async function applyCallBgMode(mode) {
    callState.bgMode = mode;
    const btn = el('callBgBtn');
    const lbl = el('callBgLabel');
    const labels = { none: 'Hintergr.', blur: 'Blur', sal_blue: 'SAL Blau', dark: 'Dunkel', chroma: 'Green' };
    if (lbl) lbl.textContent = labels[mode] || 'Hintergr.';
    if (btn) btn.classList.toggle('is-active-fx', mode !== 'none');

    stopBgProcessor();
    const rawTrack = callState.localStream?.getVideoTracks()[0] || null;
    if (mode === 'none' || !rawTrack || !callState.videoEnabled) {
      if (rawTrack && callState.videoEnabled) await replaceOutgoingVideoTrack(rawTrack);
      renderCallTiles();
      return;
    }

    const srcVid = document.createElement('video');
    srcVid.muted = true;
    srcVid.playsInline = true;
    srcVid.autoplay = true;
    srcVid.srcObject = new MediaStream([rawTrack]);
    await srcVid.play().catch(() => {});

    const cv = document.createElement('canvas');
    cv.width = srcVid.videoWidth || 640;
    cv.height = srcVid.videoHeight || 480;
    const cx = cv.getContext('2d', { willReadFrequently: mode === 'chroma' });
    callState.bgVideo = srcVid;
    callState.bgCanvas = cv;

    const renderFx = () => {
      if (!callState.bgCanvas || callState.bgMode === 'none') return;
      if (srcVid.videoWidth && (cv.width !== srcVid.videoWidth || cv.height !== srcVid.videoHeight)) {
        cv.width = srcVid.videoWidth;
        cv.height = srcVid.videoHeight;
      }
      const W = cv.width, H = cv.height;
      if (srcVid.readyState >= 2) {
        if (callState.bgMode === 'blur') {
          cx.save();
          cx.filter = 'blur(14px)';
          cx.drawImage(srcVid, -16, -16, W + 32, H + 32);
          cx.restore();
          cx.save();
          cx.beginPath();
          cx.ellipse(W * 0.5, H * 0.56, W * 0.34, H * 0.44, 0, 0, Math.PI * 2);
          cx.clip();
          cx.drawImage(srcVid, 0, 0, W, H);
          cx.restore();
        } else if (callState.bgMode === 'sal_blue' || callState.bgMode === 'dark') {
          const g = cx.createLinearGradient(0, 0, W, H);
          if (callState.bgMode === 'sal_blue') {
            g.addColorStop(0, '#0f172a'); g.addColorStop(0.55, '#1e3a8a'); g.addColorStop(1, '#2563eb');
          } else {
            g.addColorStop(0, '#09090b'); g.addColorStop(1, '#1e293b');
          }
          cx.fillStyle = g;
          cx.fillRect(0, 0, W, H);
          cx.save();
          cx.beginPath();
          cx.ellipse(W * 0.5, H * 0.58, W * 0.36, H * 0.46, 0, 0, Math.PI * 2);
          cx.clip();
          cx.drawImage(srcVid, 0, 0, W, H);
          cx.restore();
        } else if (callState.bgMode === 'chroma') {
          cx.drawImage(srcVid, 0, 0, W, H);
          const frame = cx.getImageData(0, 0, W, H);
          const d = frame.data;
          for (let i = 0; i < d.length; i += 4) {
            const r = d[i], g = d[i + 1], b = d[i + 2];
            if (g > 85 && g > r + 26 && g > b + 26) {
              d[i] = 24; d[i + 1] = 52; d[i + 2] = 128;
            }
          }
          cx.putImageData(frame, 0, 0);
        }
      }
      callState.bgRaf = requestAnimationFrame(renderFx);
    };
    callState.bgRaf = requestAnimationFrame(renderFx);

    callState.bgStream = cv.captureStream(24);
    const fxTrack = callState.bgStream.getVideoTracks()[0];
    if (fxTrack) await replaceOutgoingVideoTrack(fxTrack);
    renderCallTiles();
  }

  function syncCallOrientation(applyCameraConstraints = false) {
    const grid = el('callVideoGrid');
    const mode = callState.orientationMode || 'auto';
    const isPortraitViewport = window.innerHeight > window.innerWidth;
    const usePortrait = mode === 'portrait' || (mode === 'auto' && isPortraitViewport);
    const useLandscape = mode === 'landscape' || (mode === 'auto' && !isPortraitViewport);
    if (grid) {
      grid.classList.toggle('is-portrait-call', usePortrait);
      grid.classList.toggle('is-landscape-call', useLandscape);
      grid.classList.toggle('is-contain-fit', mode === 'contain');
    }
    const lbl = el('callOrientationLabel');
    const labels = { auto: isPortraitViewport ? 'Auto ↕' : 'Auto ↔', portrait: 'Hoch ↕', landscape: 'Quer ↔', contain: 'Einpassen' };
    if (lbl) lbl.textContent = labels[mode] || 'Auto';
    const btn = el('callOrientationBtn');
    if (btn) btn.classList.toggle('is-active-fx', mode !== 'auto');

    if (applyCameraConstraints && callState.localStream && callState.videoEnabled) {
      const vt = callState.localStream.getVideoTracks()[0];
      if (vt && vt.applyConstraints) {
        const c = usePortrait
          ? { width: { ideal: 540 }, height: { ideal: 960 } }
          : { width: { ideal: 960 }, height: { ideal: 540 } };
        vt.applyConstraints(c).catch(() => {});
      }
    }
  }

  // -------------------------------------------------------------------------
  // WebRTC PeerConnection Mesh
  // -------------------------------------------------------------------------
  function ensureAudioSink() {
    let sink = el('callAudioSink');
    if (!sink) {
      sink = document.createElement('div');
      sink.id = 'callAudioSink';
      sink.style.display = 'none';
      document.body.append(sink);
    }
    return sink;
  }

  function unlockAllPeerAudio() {
    callState.peers.forEach(entry => {
      if (entry.audioEl && entry.audioEl.paused) {
        entry.audioEl.play().catch(() => {});
      }
    });
  }

  function attachPeerAudio(entry, pid) {
    const audioTracks = entry.stream.getAudioTracks();
    if (!audioTracks.length) return;
    if (!entry.audioEl) {
      const a = document.createElement('audio');
      a.autoplay = true;
      a.playsInline = true;
      a.muted = false;
      a.volume = 1.0;
      a.dataset.peerAudio = String(pid);
      ensureAudioSink().append(a);
      entry.audioEl = a;
    }
    const existing = entry.audioEl.srcObject;
    if (existing && existing.getAudioTracks().length === audioTracks.length && audioTracks.every(t => existing.getAudioTracks().includes(t))) {
      if (entry.audioEl.paused) entry.audioEl.play().catch(() => {});
      return;
    }
    const audioOnlyStream = new MediaStream(audioTracks);
    entry.audioEl.srcObject = audioOnlyStream;
    const p = entry.audioEl.play();
    if (p && typeof p.catch === 'function') {
      p.catch(err => {
        if (err && err.name === 'AbortError') {
          setTimeout(() => { entry.audioEl?.play().catch(() => {}); }, 120);
          return;
        }
        const modal = el('callModal');
        if (modal) {
          const retryUnlock = () => {
            unlockAllPeerAudio();
            modal.removeEventListener('click', retryUnlock);
          };
          modal.addEventListener('click', retryUnlock, { once: true });
        }
      });
    }
  }

  function ensurePeerConnection(peerId, shouldInitiateOffer) {
    const pid = Number(peerId);
    const me = deps.getMe();
    if (!me || pid === Number(me.id)) return null;
    if (callState.peers.has(pid)) {
      return callState.peers.get(pid);
    }

    const pc = new RTCPeerConnection({ iceServers: callState.iceServers });
    const remoteStream = new MediaStream();
    const entry = {
      pc,
      stream: remoteStream,
      audioEl: null,
      iceQueue: [],
      makingOffer: false,
      ignoreOffer: false,
      speaking: false,
      analyser: null,
    };
    callState.peers.set(pid, entry);

    // Attach local audio & active video tracks
    const audioTrack = callState.localStream?.getAudioTracks()[0] || null;
    const videoTrack = activeVideoTrack();
    if (audioTrack) {
      audioTrack.enabled = !callState.muted;
      pc.addTrack(audioTrack, callState.localStream);
    } else {
      pc.addTransceiver('audio', { direction: 'recvonly' });
    }
    if (videoTrack) {
      const sender = pc.addTrack(videoTrack, callState.screenSharing ? callState.screenStream : callState.localStream);
      applySmoothVideoBitrate(sender);
    } else {
      pc.addTransceiver('video', { direction: 'recvonly' });
    }

    pc.ontrack = ev => {
      const incomingTracks = (ev.streams && ev.streams[0]) ? ev.streams[0].getTracks() : (ev.track ? [ev.track] : []);
      incomingTracks.forEach(t => {
        if (!remoteStream.getTracks().some(existing => existing.id === t.id)) {
          remoteStream.addTrack(t);
        }
      });
      if (remoteStream.getAudioTracks().length) {
        attachPeerAudio(entry, pid);
      }
      renderCallTiles();
    };

    pc.onicecandidate = ev => {
      if (ev.candidate && callState.activeCall) {
        sendSignal(pid, 'ice', { candidate: ev.candidate.toJSON ? ev.candidate.toJSON() : ev.candidate });
      }
    };

    pc.onconnectionstatechange = () => {
      if (pc.connectionState === 'failed') {
        try { pc.restartIce(); } catch (_) {}
      }
    };

    if (shouldInitiateOffer) {
      negotiateWithPeer(pid);
    }

    renderCallTiles();
    return entry;
  }

  async function negotiateWithPeer(peerId) {
    const pid = Number(peerId);
    const entry = callState.peers.get(pid);
    if (!entry || !callState.activeCall) return;
    try {
      entry.makingOffer = true;
      const offer = await entry.pc.createOffer();
      await entry.pc.setLocalDescription(offer);
      await sendSignal(pid, 'offer', { sdp: entry.pc.localDescription });
    } catch (_) {
    } finally {
      entry.makingOffer = false;
    }
  }

  async function sendSignal(toId, kind, payload) {
    if (!callState.activeCall) return;
    try {
      await deps.api(`/api/calls/${callState.activeCall.id}/signal`, {
        method: 'POST',
        body: { to_id: Number(toId), kind, payload },
      });
    } catch (_) {}
  }

  async function handleIncomingSignal(sig) {
    if (!sig || !callState.activeCall || sig.call_id !== callState.activeCall.id) return;
    if (sig.id) {
      if (callState.processedSignals.has(sig.id)) return;
      callState.processedSignals.add(sig.id);
      if (sig.id > callState.lastSignalId) callState.lastSignalId = sig.id;
    }

    const fromId = Number(sig.from_id);
    const me = deps.getMe();
    if (!me || fromId === Number(me.id)) return;

    const entry = ensurePeerConnection(fromId, false);
    if (!entry) return;
    const { pc } = entry;
    const polite = Number(me.id) < fromId;

    try {
      if (sig.kind === 'offer' || sig.kind === 'renegotiate') {
        const offerCollision = entry.makingOffer || pc.signalingState !== 'stable';
        entry.ignoreOffer = !polite && offerCollision;
        if (entry.ignoreOffer) return;

        await pc.setRemoteDescription(new RTCSessionDescription(sig.payload.sdp));
        await flushIceQueue(entry);
        const answer = await pc.createAnswer();
        await pc.setLocalDescription(answer);
        await sendSignal(fromId, 'answer', { sdp: pc.localDescription });
      } else if (sig.kind === 'answer') {
        if (pc.signalingState === 'have-local-offer') {
          await pc.setRemoteDescription(new RTCSessionDescription(sig.payload.sdp));
          await flushIceQueue(entry);
        }
      } else if (sig.kind === 'ice' && sig.payload?.candidate) {
        if (pc.remoteDescription && pc.remoteDescription.type) {
          await pc.addIceCandidate(new RTCIceCandidate(sig.payload.candidate));
        } else {
          entry.iceQueue.push(sig.payload.candidate);
        }
      }
    } catch (_) {}
  }

  async function flushIceQueue(entry) {
    while (entry.iceQueue.length) {
      const cand = entry.iceQueue.shift();
      try {
        await entry.pc.addIceCandidate(new RTCIceCandidate(cand));
      } catch (_) {}
    }
  }

  async function applySmoothVideoBitrate(sender) {
    if (!sender || typeof sender.getParameters !== 'function') return;
    try {
      const params = sender.getParameters();
      if (!params.encodings || !params.encodings.length) params.encodings = [{}];
      const count = (callState.activeCall?.participants || []).length;
      params.encodings[0].maxBitrate = count > 2 ? 450_000 : 900_000;
      params.encodings[0].maxFramerate = 24;
      params.degradationPreference = 'maintain-framerate';
      await sender.setParameters(params);
    } catch (_) {}
  }

  async function replaceOutgoingVideoTrack(newTrack) {
    for (const [pid, entry] of callState.peers.entries()) {
      const sender = entry.pc.getSenders().find(s => s.track && s.track.kind === 'video') || entry.pc.getTransceivers().find(t => !t.stopped && t.receiver.track.kind === 'video')?.sender;
      if (sender) {
        await sender.replaceTrack(newTrack);
        if (newTrack) applySmoothVideoBitrate(sender);
      } else if (newTrack) {
        const stream = callState.screenSharing ? callState.screenStream : callState.localStream;
        const added = entry.pc.addTrack(newTrack, stream);
        applySmoothVideoBitrate(added);
        await negotiateWithPeer(pid);
      }
    }
  }

  function removePeer(peerId) {
    const pid = Number(peerId);
    const entry = callState.peers.get(pid);
    if (entry) {
      if (entry.audioEl) {
        try { entry.audioEl.srcObject = null; entry.audioEl.remove(); } catch (_) {}
      }
      try { entry.pc.close(); } catch (_) {}
      callState.peers.delete(pid);
    }
    if (callState.spotlightPeerId === pid) callState.spotlightPeerId = null;
    renderCallTiles();
  }

  // -------------------------------------------------------------------------
  // Voice Activity Detection (Speaking Glow)
  // -------------------------------------------------------------------------
  function setupVoiceAnalyser(targetObj, stream) {
    if (!stream || !stream.getAudioTracks().length) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!callState.audioCtx) callState.audioCtx = new Ctx();
      const ctx = callState.audioCtx;
      const src = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      targetObj.analyser = analyser;
    } catch (_) {}
  }

  function sampleSpeakingLevels() {
    if (!callState.activeCall) return;
    const buf = new Uint8Array(64);
    for (const [pid, entry] of callState.peers.entries()) {
      if (!entry.analyser) continue;
      entry.analyser.getByteFrequencyData(buf);
      const avg = buf.reduce((a, b) => a + b, 0) / buf.length;
      const speaking = avg > 18;
      const tile = document.querySelector(`.call-tile[data-peer-id="${pid}"]`);
      if (tile) tile.classList.toggle('is-speaking', speaking);
    }
  }

  // -------------------------------------------------------------------------
  // Call Lifecycle Actions (Start, Join, Decline, Leave, Controls)
  // -------------------------------------------------------------------------
  async function startCall(scopeType, targetId, callType = 'audio') {
    const tid = Number(targetId);
    if (callState.activeCall) {
      setMinimized(false);
      deps.toast('Du bist bereits in einem aktiven Anruf.');
      return;
    }
    // Wenn für diesen Kontakt/diese Gruppe bereits ein klingelnder/aktiver Anruf offen ist -> direkt beitreten statt neuen Anruf starten!
    const existingOpen = [...callState.openCalls.values()].find(c =>
      c.status !== 'ended' && (
        (scopeType === 'room' && c.scope_type === 'room' && Number(c.room_id) === tid) ||
        (scopeType === 'direct' && c.scope_type === 'direct' && (Number(c.peer_a) === tid || Number(c.peer_b) === tid))
      )
    );
    if (existingOpen) {
      await joinCall(existingOpen.id, callType === 'video');
      return;
    }
    const wantVideo = callType === 'video';
    await acquireLocalMedia(wantVideo);
    try {
      const res = await deps.api('/api/calls/start', {
        method: 'POST',
        body: {
          scope_type: scopeType,
          target_id: Number(targetId),
          call_type: callType,
        },
      });
      if (res.ice_servers) callState.iceServers = res.ice_servers;
      enterActiveCall(res.call, true);
    } catch (err) {
      stopLocalMedia();
      deps.toast(err.message || 'Anruf konnte nicht gestartet werden.', true);
    }
  }

  async function joinCall(callId, wantVideo = false) {
    stopRinging();
    el('incomingCallToast').hidden = true;
    callState.incomingCall = null;

    if (callState.activeCall && callState.activeCall.id === callId) {
      setMinimized(false);
      return;
    }
    if (callState.activeCall && callState.activeCall.id !== callId) {
      await leaveActiveCall();
    }
    await acquireLocalMedia(wantVideo);
    try {
      const res = await deps.api(`/api/calls/${callId}/join`, {
        method: 'POST',
        body: {
          video_enabled: callState.videoEnabled,
          muted: callState.muted,
        },
      });
      if (res.ice_servers) callState.iceServers = res.ice_servers;
      enterActiveCall(res.call, true);
    } catch (err) {
      stopLocalMedia();
      deps.toast(err.message || 'Beitritt fehlgeschlagen.', true);
    }
  }

  function enterActiveCall(callObj, initiateOffersToExisting) {
    callState.activeCall = callObj;
    callState.openCalls.set(callObj.id, callObj);
    callState.minimized = false;

    const me = deps.getMe();
    (callObj.participants || []).forEach(p => {
      if (Number(p.id) !== Number(me?.id)) {
        ensurePeerConnection(p.id, initiateOffersToExisting);
      }
    });

    updateCallChrome();
    renderCallTiles();
    startCallTimers();
    deps.onCallListChanged();
  }

  async function declineIncomingCall() {
    const inc = callState.incomingCall;
    stopRinging();
    el('incomingCallToast').hidden = true;
    callState.incomingCall = null;
    if (!inc) return;
    callState.dismissedRings.add(inc.id);
    try {
      await deps.api(`/api/calls/${inc.id}/decline`, { method: 'POST', body: {} });
    } catch (_) {}
  }

  async function leaveActiveCall() {
    const current = callState.activeCall;
    teardownActiveCallLocal();
    if (!current) return;
    try {
      await deps.api(`/api/calls/${current.id}/leave`, { method: 'POST', body: {} });
    } catch (_) {}
    deps.onCallListChanged();
  }

  function teardownActiveCallLocal() {
    stopRinging();
    if (callState.heartbeatTimer) { clearInterval(callState.heartbeatTimer); callState.heartbeatTimer = null; }
    if (callState.clockTimer) { clearInterval(callState.clockTimer); callState.clockTimer = null; }
    if (callState.vadTimer) { clearInterval(callState.vadTimer); callState.vadTimer = null; }

    for (const entry of callState.peers.values()) {
      if (entry.audioEl) {
        try { entry.audioEl.srcObject = null; entry.audioEl.remove(); } catch (_) {}
      }
      try { entry.pc.close(); } catch (_) {}
    }
    callState.peers.clear();
    stopLocalMedia();
    callState.activeCall = null;
    callState.minimized = false;
    callState.spotlightPeerId = null;

    el('callStageOverlay').hidden = true;
    el('miniCallBar').hidden = true;
    el('callDevicesPopover').hidden = true;
  }

  function startCallTimers() {
    if (callState.heartbeatTimer) clearInterval(callState.heartbeatTimer);
    callState.heartbeatTimer = setInterval(pushMediaState, 12000);

    if (callState.clockTimer) clearInterval(callState.clockTimer);
    callState.clockTimer = setInterval(updateCallClock, 1000);
    updateCallClock();

    if (callState.vadTimer) clearInterval(callState.vadTimer);
    callState.vadTimer = setInterval(sampleSpeakingLevels, 220);
  }

  function updateCallClock() {
    const c = callState.activeCall;
    if (!c) return;
    if (c.status === 'ringing' && (c.participants || []).length <= 1) {
      el('callTimerLabel').textContent = 'Klingelt …';
      el('miniCallTimer').textContent = 'Klingelt …';
      return;
    }
    const baseStr = c.answered_at || c.started_at;
    const startMs = baseStr ? new Date(baseStr).getTime() : Date.now();
    const diff = Math.max(0, Math.floor((Date.now() - startMs) / 1000));
    const mins = String(Math.floor(diff / 60)).padStart(2, '0');
    const secs = String(diff % 60).padStart(2, '0');
    const txt = `${mins}:${secs}`;
    el('callTimerLabel').textContent = txt;
    el('miniCallTimer').textContent = txt;
  }

  async function pushMediaState() {
    if (!callState.activeCall) return;
    try {
      const res = await deps.api(`/api/calls/${callState.activeCall.id}/state`, {
        method: 'POST',
        body: {
          muted: callState.muted,
          video_enabled: callState.videoEnabled,
          screen_sharing: callState.screenSharing,
        },
      });
      if (res?.call) {
        callState.activeCall = res.call;
        callState.openCalls.set(res.call.id, res.call);
      }
    } catch (_) {}
  }

  async function toggleMic() {
    if (!callState.activeCall) return;
    callState.muted = !callState.muted;
    callState.localStream?.getAudioTracks().forEach(t => { t.enabled = !callState.muted; });
    updateCallChrome();
    renderCallTiles();
    await pushMediaState();
  }

  async function switchCamera(deviceId = '') {
    if (!callState.activeCall || !callState.videoEnabled || callState.cameraSwitching || callState.screenSharing) return;
    const stream = callState.localStream;
    const old = stream?.getVideoTracks()[0];
    if (!old) return;
    const settings = old.getSettings();
    const call = callState.activeCall;
    const sameCall = () => callState.activeCall?.id === call.id && callState.localStream === stream;
    const dimensions = { width: { ideal: settings.width || 960 }, height: { ideal: settings.height || 540 }, frameRate: { ideal: 24 } };
    callState.cameraSwitching = true;
    updateCallChrome();
    let next = null;
    try {
      const cameras = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
      const current = cameras.findIndex(d => d.deviceId === settings.deviceId);
      const facing = settings.facingMode === 'environment' ? 'user' : 'environment';
      const alternative = cameras.length > 1 ? cameras[(current + 1) % cameras.length]?.deviceId : '';
      const target = deviceId ? { deviceId: { exact: deviceId } } : settings.facingMode ? { facingMode: { exact: facing } } : alternative ? { deviceId: { exact: alternative } } : { facingMode: { exact: facing } };
      if (!sameCall()) return;
      // Mobile cameras often cannot be opened simultaneously. Release video only.
      stopBgProcessor();
      old.stop();
      stream.removeTrack(old);
      try {
        next = (await navigator.mediaDevices.getUserMedia({ audio: false, video: { ...dimensions, ...target } })).getVideoTracks()[0];
      } catch (err) {
        if (!sameCall()) return;
        if (!deviceId && alternative) next = (await navigator.mediaDevices.getUserMedia({ audio: false, video: { ...dimensions, deviceId: { exact: alternative } } })).getVideoTracks()[0];
        else throw err;
      }
      if (!sameCall()) { next?.stop(); return; }
      if (!next) throw new Error('Keine Kamera');
      stream.addTrack(next);
      callState.selectedCamId = next.getSettings().deviceId || deviceId;
      await replaceOutgoingVideoTrack(next);
      renderCallTiles();
      if (callState.bgMode && callState.bgMode !== 'none') await applyCallBgMode(callState.bgMode);
    } catch (err) {
      if (!sameCall()) { next?.stop(); return; }
      next?.stop();
      if (next) stream.removeTrack(next);
      if (old.readyState === 'ended') {
        try {
          const restore = settings.deviceId ? { deviceId: { exact: settings.deviceId } } : settings.facingMode ? { facingMode: { exact: settings.facingMode } } : {};
          const recovered = (await navigator.mediaDevices.getUserMedia({ audio: false, video: { ...dimensions, ...restore } })).getVideoTracks()[0];
          if (!sameCall()) { recovered?.stop(); return; }
          if (!recovered) throw new Error('Keine Kamera');
          stream.addTrack(recovered);
          callState.selectedCamId = recovered.getSettings().deviceId || '';
          await replaceOutgoingVideoTrack(recovered);
        } catch (_) {
          if (!sameCall()) return;
          stream.getVideoTracks().forEach(t => { t.stop(); stream.removeTrack(t); });
          callState.videoEnabled = false;
          await replaceOutgoingVideoTrack(null).catch(() => {});
        }
      }
      deps.toast('Kamerawechsel nicht möglich. Audio bleibt aktiv.', true);
    } finally {
      callState.cameraSwitching = false;
      if (sameCall()) {
        updateCallChrome(); renderCallTiles(); populateDeviceSelectors();
        await pushMediaState().catch(() => {});
      }
    }
  }

  async function toggleCamera() {
    if (!callState.activeCall || callState.cameraSwitching) return;
    if (callState.videoEnabled) {
      callState.videoEnabled = false;
      callState.localStream?.getVideoTracks().forEach(t => {
        t.enabled = false;
        t.stop();
        callState.localStream.removeTrack(t);
      });
      if (!callState.screenSharing) {
        await replaceOutgoingVideoTrack(null);
      }
    } else {
      try {
        const constraint = callState.selectedCamId
          ? { deviceId: { exact: callState.selectedCamId }, width: { ideal: 1280 }, height: { ideal: 720 } }
          : { width: { ideal: 1280 }, height: { ideal: 720 } };
        const camStream = await navigator.mediaDevices.getUserMedia({ video: constraint, audio: false });
        const track = camStream.getVideoTracks()[0];
        if (track) {
          if (!callState.localStream) callState.localStream = new MediaStream();
          callState.localStream.addTrack(track);
          callState.videoEnabled = true;
          if (!callState.screenSharing) {
            await replaceOutgoingVideoTrack(track);
          }
        }
      } catch (_) {
        deps.toast('Kamera konnte nicht aktiviert werden.', true);
      }
    }
    updateCallChrome();
    renderCallTiles();
    await pushMediaState();
  }

  async function toggleScreenShare() {
    if (!callState.activeCall || callState.cameraSwitching) return;
    if (callState.screenSharing) {
      callState.screenStream?.getTracks().forEach(t => t.stop());
      callState.screenStream = null;
      callState.screenSharing = false;
      const camTrack = callState.videoEnabled ? (callState.localStream?.getVideoTracks()[0] || null) : null;
      await replaceOutgoingVideoTrack(camTrack);
    } else {
      if (!navigator.mediaDevices?.getDisplayMedia) {
        deps.toast('Bildschirmfreigabe wird von diesem Browser nicht unterstützt.', true);
        return;
      }
      try {
        const sStream = await navigator.mediaDevices.getDisplayMedia({ video: true });
        const sTrack = sStream.getVideoTracks()[0];
        if (!sTrack) return;
        callState.screenStream = sStream;
        callState.screenSharing = true;
        sTrack.onended = () => {
          if (callState.screenSharing) toggleScreenShare();
        };
        await replaceOutgoingVideoTrack(sTrack);
      } catch (_) {
        return;
      }
    }
    updateCallChrome();
    renderCallTiles();
    await pushMediaState();
  }

  function setMinimized(val) {
    if (!callState.activeCall) return;
    callState.minimized = Boolean(val);
    updateCallChrome();
    renderCallTiles();
  }

  // -------------------------------------------------------------------------
  // UI Rendering (Full Grid Stage, Spotlight & Floating Mini-Call Bar)
  // -------------------------------------------------------------------------
  function callDisplayTitle(c) {
    if (!c) return 'Anruf';
    if (c.scope_type === 'room') return c.room_name || 'Gruppen-Anruf';
    const me = deps.getMe();
    const other = (c.participants || []).find(p => Number(p.id) !== Number(me?.id));
    if (other) return other.name;
    if (c.initiator && Number(c.initiator.id) !== Number(me?.id)) return c.initiator.name;
    return c.call_type === 'video' ? 'Video-Anruf' : 'Audio-Anruf';
  }

  function updateCallChrome() {
    const c = callState.activeCall;
    if (!c) {
      el('callStageOverlay').hidden = true;
      el('miniCallBar').hidden = true;
      return;
    }
    const title = callDisplayTitle(c);
    el('callStageTitle').textContent = title;
    el('miniCallTitle').textContent = title;
    el('callParticipantCount').textContent = `${(c.participants || []).length} Teiln.`;

    el('callStageOverlay').hidden = callState.minimized;
    el('miniCallBar').hidden = !callState.minimized;

    el('callMicIcon').textContent = callState.muted ? '🔇' : '🎤';
    el('miniCallMicBtn').textContent = callState.muted ? '🔇' : '🎤';
    el('callToggleMicBtn').classList.toggle('is-off', callState.muted);

    el('callCamIcon').textContent = callState.videoEnabled ? '🎥' : '🚫';
    el('miniCallCamBtn').textContent = callState.videoEnabled ? '🎥' : '🚫';
    el('callToggleCamBtn').classList.toggle('is-off', !callState.videoEnabled);
    el('callSwitchCamBtn').hidden = !callState.videoEnabled;
    el('callSwitchCamBtn').disabled = callState.cameraSwitching || callState.screenSharing;
    el('callToggleScreenBtn').classList.toggle('is-sharing', callState.screenSharing);
  }

  function renderCallTiles() {
    const c = callState.activeCall;
    if (!c) return;
    const me = deps.getMe();
    const grid = el('callVideoGrid');
    const participants = c.participants || [];
    grid.className = 'call-grid count-' + Math.min(participants.length, 4);
    syncCallOrientation(false);
    const existingTiles = new Map(Array.from(grid.children).map(t => [t.dataset.peerId, t]));
    const wanted = new Set();

    // Populate Mini-Call Bar video preview when minimized
    const miniSlot = el('miniCallVideoSlot');
    let miniStream = null;

    participants.forEach(p => {
      const pid = Number(p.id);
      const isMe = pid === Number(me?.id);
      wanted.add(String(pid));
      const tile = existingTiles.get(String(pid)) || document.createElement('div');
      tile.classList.add('call-tile');
      tile.classList.remove('is-spotlight', 'is-screen');
      tile.dataset.peerId = String(pid);
      if (callState.spotlightPeerId === pid) tile.classList.add('is-spotlight');
      if ((isMe && callState.screenSharing) || (!isMe && p.screen_sharing)) tile.classList.add('is-screen');

      tile.onclick = () => {
        callState.spotlightPeerId = callState.spotlightPeerId === pid ? null : pid;
        renderCallTiles();
      };

      let streamToRender = null;
      let showVideo = false;
      if (isMe) {
        if (callState.screenSharing && callState.screenStream) {
          streamToRender = callState.screenStream;
          showVideo = true;
        } else if (callState.videoEnabled && callState.bgMode && callState.bgMode !== 'none' && callState.bgStream) {
          streamToRender = callState.bgStream;
          showVideo = true;
        } else if (callState.videoEnabled && callState.localStream?.getVideoTracks().length) {
          streamToRender = callState.localStream;
          showVideo = true;
        }
      } else {
        const peerEntry = callState.peers.get(pid);
        if (peerEntry) {
          streamToRender = peerEntry.stream;
          showVideo = Boolean((p.video_enabled || p.screen_sharing) && peerEntry.stream.getVideoTracks().length);
          if (peerEntry.stream.getAudioTracks().length) {
            attachPeerAudio(peerEntry, pid);
          }
        }
      }

      if (showVideo && streamToRender) {
        tile.querySelector('.call-tile-avatar')?.remove();
        let vid = tile.querySelector('video');
        if (!vid) {
          vid = createCallVideo();
          const syncTileRatio = () => {
            if (vid.videoWidth && vid.videoHeight) tile.classList.toggle('is-portrait-video', vid.videoHeight > vid.videoWidth);
          };
          vid.onloadedmetadata = syncTileRatio;
          vid.onresize = syncTileRatio;
          tile.prepend(vid);
        }
        if (vid.srcObject !== streamToRender) vid.srcObject = streamToRender;
        if (vid.paused) vid.play().catch(() => {});
        if (callState.minimized && !miniStream && (!isMe || participants.length === 1)) miniStream = streamToRender;
      } else if (!(isMe && callState.cameraSwitching && tile.querySelector('video'))) {
        tile.querySelector('video')?.remove();
        let av = tile.querySelector('.call-tile-avatar');
        if (!av) {
          av = document.createElement('div');
          av.className = 'call-tile-avatar';
          tile.prepend(av);
        }
        const markup = avatarNode(p);
        if (av.innerHTML !== markup) av.innerHTML = markup;
      }

      const label = tile.querySelector('.call-tile-label') || document.createElement('div');
      label.className = 'call-tile-label';
      const muteFlag = (isMe ? callState.muted : p.muted) ? ' 🔇' : '';
      const screenFlag = (isMe ? callState.screenSharing : p.screen_sharing) ? ' 🖥️' : '';
      label.textContent = `${p.name}${isMe ? ' (Du)' : ''}${muteFlag}${screenFlag}`;
      if (!label.parentNode) tile.append(label);
      if (!tile.parentNode) grid.append(tile);
    });

    for (const [id, tile] of existingTiles) if (!wanted.has(id)) tile.remove();
    if (miniStream) {
      let vid = miniSlot.querySelector('video');
      if (!vid) { vid = createCallVideo(); miniSlot.replaceChildren(vid); }
      if (vid.srcObject !== miniStream) vid.srcObject = miniStream;
      if (vid.paused) vid.play().catch(() => {});
    } else {
      const fallback = callState.minimized ? (c.call_type === 'video' ? '🎥' : '📞') : '';
      if (miniSlot.querySelector('video') || miniSlot.textContent !== fallback) miniSlot.textContent = fallback;
    }
  }

  function createCallVideo() {
    const vid = document.createElement('video');
    vid.autoplay = true;
    vid.playsInline = true;
    vid.muted = true;
    vid.controls = false;
    vid.disablePictureInPicture = true;
    vid.setAttribute('playsinline', '');
    vid.setAttribute('webkit-playsinline', '');
    vid.style.pointerEvents = 'none';
    return vid;
  }

  function showIncomingRing(callObj) {
    const me = deps.getMe();
    if (!me || !callObj) return;
    if (callState.activeCall) {
      // Wenn ich bereits im selben Anruf ODER bereits in einem aktiven Anruf mit derselben Person/Gruppe bin -> niemals erneut klingeln!
      if (callState.activeCall.id === callObj.id) return;
      if (callState.activeCall.scope_type === callObj.scope_type) {
        if (callObj.scope_type === 'room' && Number(callState.activeCall.room_id) === Number(callObj.room_id)) return;
        if (callObj.scope_type === 'direct' &&
            Number(callState.activeCall.peer_a) === Number(callObj.peer_a) &&
            Number(callState.activeCall.peer_b) === Number(callObj.peer_b)) return;
      }
      return;
    }
    if ((callObj.participants || []).some(p => Number(p.id) === Number(me.id))) return;
    if (callState.dismissedRings.has(callObj.id)) return;
    if (Number(callObj.initiator_id) === Number(me.id)) return;

    callState.incomingCall = callObj;
    el('incCallerAvatar').innerHTML = avatarNode(callObj.initiator);
    el('incCallerName').textContent = callObj.initiator?.name || 'Kontakt';
    el('incCallTypeLabel').textContent = callObj.call_type === 'video' ? '🎥 Eingehender Video-Anruf' : '📞 Eingehender Audio-Anruf';
    el('incCallScopeLabel').textContent = callObj.scope_type === 'room' ? `Gruppe: ${callObj.room_name}` : 'Direktanruf';
    el('incomingCallToast').hidden = false;
    startRinging();

    if ('Notification' in window && Notification.permission === 'granted' && document.hidden) {
      try {
        new Notification(`SAL Chat: ${callObj.initiator?.name || 'Anruf'}`, {
          body: callObj.call_type === 'video' ? 'Eingehender Video-Anruf' : 'Eingehender Audio-Anruf',
          icon: './icon-192.png',
        });
      } catch (_) {}
    }
  }

  // -------------------------------------------------------------------------
  // Realtime Event Handler & Fallback Polling
  // -------------------------------------------------------------------------
  function handleRealtimeEvent(ev) {
    if (!ev || !ev.type) return;
    const me = deps.getMe();

    if (ev.type === 'call:incoming' && ev.call) {
      callState.openCalls.set(ev.call.id, ev.call);
      showIncomingRing(ev.call);
      deps.onCallListChanged();
    } else if (ev.type === 'call:participant_joined' && ev.call) {
      callState.openCalls.set(ev.call.id, ev.call);
      if (callState.activeCall && callState.activeCall.id === ev.call.id) {
        callState.activeCall = ev.call;
        // Existing participants wait for the newly joined participant to send the offer,
        // just ensure tile & chrome update immediately
        ensurePeerConnection(ev.account_id, false);
        updateCallChrome();
        renderCallTiles();
      }
      deps.onCallListChanged();
    } else if (ev.type === 'call:participant_left' && ev.call) {
      callState.openCalls.set(ev.call.id, ev.call);
      if (callState.activeCall && callState.activeCall.id === ev.call.id) {
        callState.activeCall = ev.call;
        removePeer(ev.account_id);
        updateCallChrome();
      }
      deps.onCallListChanged();
    } else if (ev.type === 'call:state') {
      const c = callState.openCalls.get(ev.call_id);
      if (c && ev.participants) c.participants = ev.participants;
      if (callState.activeCall && callState.activeCall.id === ev.call_id) {
        if (ev.participants) callState.activeCall.participants = ev.participants;
        renderCallTiles();
      }
    } else if (ev.type === 'call:signal' && ev.signal) {
      handleIncomingSignal(ev.signal);
    } else if (ev.type === 'call:ended') {
      callState.openCalls.delete(ev.call_id);
      if (callState.incomingCall && callState.incomingCall.id === ev.call_id) {
        stopRinging();
        el('incomingCallToast').hidden = true;
        callState.incomingCall = null;
      }
      if (callState.activeCall && callState.activeCall.id === ev.call_id) {
        teardownActiveCallLocal();
        deps.toast(ev.summary || 'Anruf beendet.');
      }
      deps.onCallListChanged();
    } else if (ev.type === 'call:declined_member' && Number(ev.account_id) === Number(me?.id)) {
      stopRinging();
      el('incomingCallToast').hidden = true;
      callState.incomingCall = null;
    }
  }

  async function pollCallsFallback() {
    const me = deps.getMe();
    if (!me) return;
    try {
      const res = await deps.api(`/api/calls/poll?after_signal_id=${callState.lastSignalId}`);
      if (res.ice_servers) callState.iceServers = res.ice_servers;

      const freshIds = new Set();
      (res.calls || []).forEach(c => {
        freshIds.add(c.id);
        callState.openCalls.set(c.id, c);
        const amIn = (c.participants || []).some(p => Number(p.id) === Number(me.id));
        if (!amIn && c.status === 'ringing') {
          showIncomingRing(c);
        }
        if (callState.activeCall && callState.activeCall.id === c.id) {
          callState.activeCall = c;
          updateCallChrome();
        }
      });

      for (const oldId of [...callState.openCalls.keys()]) {
        if (!freshIds.has(oldId)) {
          callState.openCalls.delete(oldId);
          if (callState.activeCall && callState.activeCall.id === oldId) {
            teardownActiveCallLocal();
          }
          if (callState.incomingCall && callState.incomingCall.id === oldId) {
            stopRinging();
            el('incomingCallToast').hidden = true;
            callState.incomingCall = null;
          }
        }
      }

      for (const sig of res.signals || []) {
        await handleIncomingSignal(sig);
      }
      deps.onCallListChanged();
    } catch (_) {}
  }

  function getOpenCallFor(scopeType, targetId) {
    const tid = Number(targetId);
    const me = deps.getMe();
    for (const c of callState.openCalls.values()) {
      if (c.status === 'ended') continue;
      if (scopeType === 'room' && c.scope_type === 'room' && Number(c.room_id) === tid) {
        return c;
      }
      if (scopeType === 'direct' && c.scope_type === 'direct' && me) {
        const pa = Math.min(Number(me.id), tid);
        const pb = Math.max(Number(me.id), tid);
        if (Number(c.peer_a) === pa && Number(c.peer_b) === pb) return c;
      }
    }
    return null;
  }

  function isJoinedInCall(callId) {
    return Boolean(callState.activeCall && callState.activeCall.id === callId);
  }

  function bindUI() {
    el('incAcceptAudioBtn').onclick = () => callState.incomingCall && joinCall(callState.incomingCall.id, false);
    el('incAcceptVideoBtn').onclick = () => callState.incomingCall && joinCall(callState.incomingCall.id, true);
    el('incDeclineBtn').onclick = declineIncomingCall;

    el('callToggleMicBtn').onclick = toggleMic;
    el('miniCallMicBtn').onclick = toggleMic;
    el('callToggleCamBtn').onclick = toggleCamera;
    el('callSwitchCamBtn').onclick = () => switchCamera();
    el('miniCallCamBtn').onclick = toggleCamera;
    el('callToggleScreenBtn').onclick = toggleScreenShare;

    const orientModes = ['auto', 'portrait', 'landscape', 'contain'];
    callState.orientationMode = callState.orientationMode || 'auto';
    callState.bgMode = callState.bgMode || 'none';
    const orientBtn = el('callOrientationBtn');
    if (orientBtn) {
      orientBtn.onclick = () => {
        const idx = orientModes.indexOf(callState.orientationMode || 'auto');
        callState.orientationMode = orientModes[(idx + 1) % orientModes.length];
        syncCallOrientation(true);
      };
    }
    const bgModes = ['none', 'blur', 'sal_blue', 'dark', 'chroma'];
    const bgNames = { none: 'Original (Aus)', blur: 'Hintergrund weichzeichnen', sal_blue: 'SAL Studio Blau', dark: 'Studio Dunkel', chroma: 'Greenscreen entfernen' };
    const bgBtn = el('callBgBtn');
    if (bgBtn) {
      bgBtn.onclick = async () => {
        if (!callState.videoEnabled) {
          deps.toast('Bitte zuerst Kamera aktivieren.');
          return;
        }
        const idx = bgModes.indexOf(callState.bgMode || 'none');
        const next = bgModes[(idx + 1) % bgModes.length];
        await applyCallBgMode(next);
        deps.toast(`Hintergrund: ${bgNames[next]}`);
      };
    }
    window.addEventListener('resize', () => { if (callState.activeCall) syncCallOrientation(true); });
    if (screen.orientation && screen.orientation.addEventListener) {
      screen.orientation.addEventListener('change', () => { if (callState.activeCall) syncCallOrientation(true); });
    }

    el('minimizeCallBtn').onclick = () => setMinimized(true);
    el('miniCallExpandBtn').onclick = () => setMinimized(false);
    el('miniCallExpandClick').onclick = () => setMinimized(false);

    el('callStageOverlay').onclick = () => {
      for (const entry of callState.peers.values()) {
        if (entry.audioEl && entry.audioEl.paused) {
          entry.audioEl.play().catch(() => {});
        }
      }
    };

    el('callHangupBtn').onclick = leaveActiveCall;
    el('miniCallHangupBtn').onclick = leaveActiveCall;

    el('callDevicesBtn').onclick = () => {
      const pop = el('callDevicesPopover');
      pop.hidden = !pop.hidden;
      if (!pop.hidden) populateDeviceSelectors();
    };

    el('micDeviceSelect').onchange = async e => {
      callState.selectedMicId = e.target.value;
      if (!callState.activeCall) return;
      try {
        const s = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: callState.selectedMicId } } });
        const newAudio = s.getAudioTracks()[0];
        if (newAudio) {
          newAudio.enabled = !callState.muted;
          callState.localStream?.getAudioTracks().forEach(t => { t.stop(); callState.localStream.removeTrack(t); });
          callState.localStream?.addTrack(newAudio);
          for (const entry of callState.peers.values()) {
            const sender = entry.pc.getSenders().find(sd => sd.track && sd.track.kind === 'audio');
            if (sender) await sender.replaceTrack(newAudio);
          }
        }
      } catch (_) {}
    };

    el('camDeviceSelect').onchange = async e => {
      if (callState.activeCall && callState.videoEnabled) await switchCamera(e.target.value);
      else callState.selectedCamId = e.target.value;
    };
  }

  function init(options) {
    deps = { ...deps, ...options };
    bindUI();
    if (callState.pollTimer) clearInterval(callState.pollTimer);
    callState.pollTimer = setInterval(pollCallsFallback, 3500);
    pollCallsFallback();
  }

  window.SALCalls = {
    init,
    startCall,
    joinCall,
    handleRealtimeEvent,
    getOpenCallFor,
    isJoinedInCall,
    pollNow: pollCallsFallback,
  };
})();
