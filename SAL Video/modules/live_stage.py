"""Native Live-Bühne (Chat-Einladung, WebRTC-Signaling, Grid/Host/Spotlight-Layouts) & 1-Klick YouTube-Restream."""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from html import escape
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlencode

import httpx
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from modules.co_stream import require_co_stream_participant

logger = logging.getLogger(__name__)

EXTENDED_LAYOUTS = {"duo_bottom", "duo_right", "stage_solo", "stage_duo", "stage_light"}
ALLOWED_LAYOUTS = {"grid", "host_focus", "spotlight"} | EXTENDED_LAYOUTS
MAX_STAGE_GUESTS = 20
_HOST_STAGE_POLL_SEEN: Dict[int, float] = {}
_STAGE_TABLES_READY = False
_STAGE_TABLES_LOCK = threading.Lock()
_LAST_SIGNAL_CLEANUP = 0.0


def ensure_live_stage_tables(db, *, force: bool = False) -> None:
    global _STAGE_TABLES_READY
    if _STAGE_TABLES_READY and not force:
        return
    with _STAGE_TABLES_LOCK:
        if _STAGE_TABLES_READY and not force:
            return
        _ensure_live_stage_tables_locked(db)
        _STAGE_TABLES_READY = True


def _ensure_live_stage_tables_locked(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS live_stage_duo_layout (
        channel_id INTEGER PRIMARY KEY, mode TEXT NOT NULL)""")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS live_stage_state (
            channel_id INTEGER PRIMARY KEY,
            layout_mode TEXT NOT NULL DEFAULT 'grid' CHECK(layout_mode IN ('grid', 'host_focus', 'spotlight')),
            spotlight_id TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS live_stage_participants (
            id TEXT PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            user_id INTEGER,
            display_name TEXT NOT NULL DEFAULT 'Gast',
            role TEXT NOT NULL DEFAULT 'guest' CHECK(role IN ('host', 'guest')),
            muted INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            last_seen INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_live_stage_part_channel ON live_stage_participants(channel_id, active, last_seen)"
    )
    existing_cols = {r["name"] for r in db.execute("PRAGMA table_info(live_stage_participants)")}
    for col in ("video_hidden", "self_muted"):
        if col not in existing_cols:
            db.execute(f"ALTER TABLE live_stage_participants ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS live_stage_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            from_id TEXT NOT NULL,
            to_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_live_stage_signals_target ON live_stage_signals(channel_id, to_id, id)"
    )


def get_stage_layout(db, channel_id: int) -> Dict[str, str]:
    ensure_live_stage_tables(db)
    row = db.execute("SELECT layout_mode, spotlight_id FROM live_stage_state WHERE channel_id=?", (channel_id,)).fetchone()
    if not row:
        return {"layout_mode": "grid", "spotlight_id": ""}
    duo = db.execute("SELECT mode FROM live_stage_duo_layout WHERE channel_id=?", (channel_id,)).fetchone()
    return {"layout_mode": duo["mode"] if duo else row["layout_mode"], "spotlight_id": row["spotlight_id"] or ""}


def render_native_guest_page(
    channel_id: int,
    channel_title: str,
    guest_name: str,
    participant_id: str,
    auth_token: str,
    prefix: str,
) -> HTMLResponse:
    """Native Live-Gast-Seite: Kamera/Mikro freigeben und per WebRTC direkt ins Split-Screen-Live des Hosts einsteigen."""
    cfg = json.dumps(
        {
            "channelId": channel_id,
            "participantId": participant_id,
            "guestName": guest_name,
            "token": auth_token,
            "prefix": prefix,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    controls = (f'<details><summary>Co-Host-Steuerung</summary><div data-live-crew="cohost" data-channel-id="{channel_id}"></div></details>'
                f'<script defer src="{prefix}/live-crew.js?v=cohost-1"></script>') if participant_id.startswith('guest-co-') else ''
    html = f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Live-Gast · {escape(channel_title)}</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;background:#090b10;color:#f8fafc;font:15px/1.5 system-ui,-apple-system,sans-serif;min-height:100vh;display:grid;place-items:center;padding:14px}}
  .guest-shell{{width:min(1100px,100%);background:#111521;border:1px solid #2b354a;border-radius:18px;padding:18px;box-shadow:0 20px 50px #0009;display:grid;gap:14px}}
  .guest-head{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}}
  .guest-head h1{{margin:0;font-size:20px;color:#f8fafc}}
  .guest-meta{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:6px;font-size:13px;color:#94a3b8}}
  .guest-meta input{{background:#0b1020;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:5px 9px;font-size:13px;width:180px}}
  .guest-pills{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}
  .guest-pill{{padding:5px 11px;border-radius:999px;background:#be123c;color:#fff;font-size:12px;font-weight:700}}
  .guest-pill.secondary{{background:#1e293b;border:1px solid #334155;color:#e2e8f0}}
  .guest-viewers-box{{position:relative;display:inline-block}}
  .guest-viewers-box summary{{list-style:none;cursor:pointer;padding:5px 11px;border-radius:999px;background:#1e293b;border:1px solid #334155;color:#e2e8f0;font-size:12px;font-weight:700;user-select:none}}
  .guest-viewers-box summary::-webkit-details-marker{{display:none}}
  .guest-viewers-list{{position:absolute;top:calc(100% + 6px);left:0;right:auto;z-index:20;min-width:210px;max-width:min(300px,calc(100vw - 32px));max-height:240px;overflow-y:auto;background:#111827;border:1px solid #334155;border-radius:12px;padding:8px;box-shadow:0 12px 30px #000a;display:grid;gap:4px}}
  .guest-viewer-row{{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:8px;background:#1e293b;font-size:12.5px;color:#f8fafc}}
  .guest-stage{{display:block}}
  .cam-card{{position:relative;background:#020617;border:1px solid #2b354a;border-radius:14px;overflow:hidden;aspect-ratio:16/9;display:grid;place-items:center;width:100%}}
  .cam-card:fullscreen,.cam-card:-webkit-full-screen{{border-radius:0;border:0;width:100vw;height:100vh;aspect-ratio:auto}}
  .cam-card video{{width:100%;height:100%;object-fit:contain;display:block;background:#020617}}
  .cam-placeholder{{position:absolute;inset:0;display:grid;place-items:center;text-align:center;padding:16px;color:#94a3b8;font-size:13.5px;pointer-events:none}}
  .cam-placeholder[hidden]{{display:none}}
  .cam-label{{position:absolute;left:10px;bottom:10px;z-index:2;background:#0f172ad9;color:#fff;padding:4px 10px;border-radius:8px;font-size:12.5px;font-weight:700}}
  .stage-tools{{position:absolute;top:10px;right:10px;z-index:4;display:flex;gap:6px}}
  .stage-tools button{{background:rgba(15,15,24,.78);backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.2);color:#fff;padding:6px 10px;border-radius:999px;font-size:12px}}
  .stage-tools button[aria-pressed=true]{{background:rgba(225,29,72,.92);border-color:#fb7185}}
  .stage-chat-overlay{{position:absolute;right:10px;left:auto;bottom:44px;z-index:3;width:min(54%,420px);max-height:74%;overflow:hidden;pointer-events:none;display:flex;flex-direction:column;justify-content:flex-end;align-items:flex-end;-webkit-mask-image:linear-gradient(to bottom,transparent 0%,#000 14%,#000 100%);mask-image:linear-gradient(to bottom,transparent 0%,#000 14%,#000 100%)}}
  .stage-chat-overlay[hidden]{{display:none!important}}
  .stage-chat-overlay-list{{display:flex;flex-direction:column;align-items:flex-end;gap:6px;overflow-y:auto;scrollbar-width:none;-ms-overflow-style:none;padding-top:16px;max-height:100%;width:100%}}
  .stage-chat-overlay-list::-webkit-scrollbar{{display:none}}
  .stage-chat-pill{{background:rgba(8,10,18,.78);backdrop-filter:blur(6px);border:1px solid rgba(255,255,255,.16);border-radius:12px;padding:6px 11px;font-size:14.5px;line-height:1.38;color:#fff;text-shadow:0 1px 2px rgba(0,0,0,.9);overflow-wrap:anywhere;width:fit-content;max-width:100%}}
  .stage-chat-pill strong{{color:#fda4af;margin-right:5px}}
  .guest-plat-icon{{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;border-radius:4px;margin-right:5px;vertical-align:text-bottom}}
  .guest-plat-icon svg{{width:11px;height:11px;display:block}}
  .guest-plat-icon.is-youtube{{background:#ff0033;color:#fff}}
  .guest-plat-icon.is-facebook{{background:#1877f2;color:#fff}}
  .guest-plat-icon.is-twitch{{background:#9146ff;color:#fff}}
  .guest-plat-icon.is-tiktok{{background:#111;border:1px solid #3f3f46;color:#fff}}
  .guest-chat-panel{{background:#0c111d;border:1px solid #243045;border-radius:12px;padding:12px;display:grid;gap:8px}}
  .guest-chat-panel[hidden]{{display:none!important}}
  .guest-chat-head{{display:flex;align-items:center;justify-content:space-between;gap:8px}}
  .guest-chat-head strong{{font-size:14px}}
  .guest-chat-list{{max-height:240px;overflow-y:auto;display:grid;gap:6px;padding-right:4px}}
  .guest-chat-item{{background:#131b2c;border:1px solid #222e46;border-radius:10px;padding:6px 10px;font-size:13px;line-height:1.4;overflow-wrap:anywhere}}
  .guest-chat-item strong{{color:#fda4af;margin-right:5px}}
  .guest-chat-badge{{display:inline-flex;align-items:center;padding:2px 7px;border-radius:999px;background:#a82650;color:#fff;font-size:10px;font-weight:700;line-height:1.25;margin-right:5px;vertical-align:middle;text-shadow:none}}
  .guest-chat-badge.is-guest{{background:#475569}}
  .guest-chat-form{{display:flex;gap:6px;align-items:center}}
  .guest-chat-form input{{flex:1;min-width:0;background:#0b1020;color:#f8fafc;border:1px solid #334155;border-radius:999px;padding:8px 12px;font-size:13px}}
  .guest-chat-form button{{flex:none;padding:8px 14px;border-radius:999px}}
  .chat-unread-dot{{display:inline-flex;align-items:center;justify-content:center;min-width:18px;height:18px;padding:0 5px;border-radius:999px;background:#e11d48;color:#fff;font-size:11px;font-weight:700;margin-left:5px}}
  .chat-unread-dot[hidden]{{display:none!important}}
  .guest-devices-wrap{{background:#0c111d;border:1px solid #243045;border-radius:12px;overflow:hidden}}
  .guest-devices-wrap summary{{list-style:none;cursor:pointer;padding:11px 14px;font-size:13px;font-weight:700;color:#cbd5e1;display:flex;align-items:center;justify-content:space-between;user-select:none}}
  .guest-devices-wrap summary::-webkit-details-marker{{display:none}}
  .guest-devices{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;padding:0 12px 12px}}
  .guest-devices label{{display:grid;gap:4px;font-size:12px;color:#94a3b8}}
  .guest-devices select{{background:#161e2e;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:7px 9px;font-size:13px;width:100%}}
  .guest-controls{{display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
  button{{border:1px solid #334155;border-radius:10px;padding:10px 14px;font-weight:700;cursor:pointer;background:#1e293b;color:#f8fafc;font-size:13.5px}}
  button:hover:not(:disabled){{background:#334155}}
  button.primary{{background:#e11d48;border-color:#f43f5e;color:#fff}}
  button.primary:hover:not(:disabled){{background:#be123c}}
  button.danger{{background:#7f1d1d;border-color:#b91c1c;color:#fecaca}}
  button.danger:hover:not(:disabled){{background:#991b1b}}
  button:disabled{{opacity:.45;cursor:not-allowed}}
  .guest-status{{margin:0;color:#cbd5e1;font-size:13.5px;line-height:1.45}}
  .guest-status.is-warn{{color:#fde68a}}
  .guest-audio-bar{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:10px;background:#0c111d;border:1px solid #243045;border-radius:12px;padding:10px 12px}}
  .guest-mixer-ctrl{{display:grid;gap:4px;font-size:12px;color:#cbd5e1}}
  .guest-mixer-head{{display:flex;align-items:center;justify-content:space-between;gap:8px}}
  .guest-mixer-ctrl input[type=range]{{width:100%;margin:0;height:22px;accent-color:#e11d48;cursor:pointer}}
  .guest-vu-track{{height:5px;border-radius:999px;background:#1e293b;overflow:hidden}}
  .guest-vu-fill{{height:100%;width:0%;background:linear-gradient(90deg,#22c55e,#eab308,#ef4444);transition:width 60ms linear}}
  @media(max-width:600px){{
    body{{padding:6px}}
    .guest-shell{{padding:12px;border-radius:14px}}
    .guest-controls button{{flex:1 1 calc(50% - 6px);text-align:center;padding:10px 8px;font-size:12.5px}}
  }}
</style>
</head>
<body>
<div class="guest-shell">
  <div class="guest-head">
    <div>
      <h1>🎙 Als Live-Gast bei {escape(channel_title)}</h1>
      <div class="guest-meta">
        <span>Dein Name im Stream:</span>
        <input id="guest-name-input" type="text" maxlength="32" value="{escape(guest_name, quote=True)}" aria-label="Dein Name im Stream">
      </div>
    </div>
    <div class="guest-pills">
      <details class="guest-viewers-box" id="guest-viewers-box">
        <summary>👁 <strong id="guest-viewer-count">0</strong> Zuschauer ▾</summary>
        <div class="guest-viewers-list" id="guest-viewer-list"><span style="font-size:12px;color:#94a3b8;padding:4px 6px">Wird geladen …</span></div>
      </details>
      <span class="guest-pill secondary" title="Aufrufe in diesem Livestream">▶ <strong id="guest-views-count">0</strong></span>
      <span class="guest-pill" title="Herzen in diesem Livestream">❤️ <strong id="guest-likes-count">0</strong></span>
      <span class="guest-pill secondary" id="guest-count-pill">👥 1 / 20</span>
      <span class="guest-pill" id="guest-state-pill">Bereit</span>
    </div>
  </div>
  <div class="guest-stage">
    <div class="cam-card" id="stage-card">
      <div class="stage-tools">
        <button type="button" id="btn-chat-overlay" aria-pressed="true">💬 Chat aus</button>
        <button type="button" id="btn-stage-fullscreen" title="Vollbild mit Chat-Overlay">⛶</button>
      </div>
      <video id="host-cam" autoplay playsinline></video>
      <div class="cam-placeholder" id="host-placeholder">Wähle unten „Kamera &amp; Mikro beitreten“ – hier erscheint direkt die Live-Bühne mit dir und allen Teilnehmern im Split-Screen.</div>
      <div class="stage-chat-overlay" id="stage-chat-overlay" aria-live="polite"><div class="stage-chat-overlay-list" id="stage-chat-overlay-list"></div></div>
      <span class="cam-label">Live-Bühne ({escape(channel_title)})</span>
    </div>
  </div>
  <div class="guest-controls">
    <button type="button" id="btn-join" class="primary">🎥 Kamera &amp; Mikro beitreten</button>
    <button type="button" id="btn-join-audio">🎤 Nur mit Mikrofon</button>
    <button type="button" id="btn-join-screen">🖥 Bildschirm teilen</button>
    <button type="button" id="btn-flip" disabled>🔄 Kamera</button>
    <button type="button" id="btn-mute" disabled>🎤 Mikrofon an</button>
    <button type="button" id="btn-cam" disabled>📷 Bild an</button>
    <button type="button" id="btn-chat-panel" aria-pressed="false">💬 Live-Chat<span class="chat-unread-dot" id="guest-chat-unread" hidden>0</span></button>
    <button type="button" id="btn-echo-guard" aria-pressed="true" title="Senkt den Bühnen-Ton kurz ab, während du sprichst – verhindert doppelte Stimme ohne Kopfhörer">🎧 Echo-Schutz: An</button>
    <button type="button" id="btn-unmute-stage" hidden>🔊 Bühnen-Ton: An</button>
    <button type="button" id="btn-reconnect" hidden>🔄 Neu verbinden</button>
    <button type="button" id="btn-leave" class="danger" disabled>Live verlassen</button>
  </div>
  <div class="guest-audio-bar">
    <div class="guest-mixer-ctrl">
      <div class="guest-mixer-head"><span>🎤 Mein Mikrofon-Pegel</span><strong id="guest-mic-gain-label">50 %</strong></div>
      <input type="range" id="guest-mic-gain" min="0" max="200" step="5" value="50" aria-label="Mikrofon-Pegel">
      <div class="guest-vu-track"><div class="guest-vu-fill" id="guest-mic-vu"></div></div>
    </div>
    <div class="guest-mixer-ctrl">
      <div class="guest-mixer-head"><span>🔊 Bühnen-Lautstärke</span><strong id="guest-stage-vol-label">100 %</strong></div>
      <input type="range" id="guest-stage-vol" min="0" max="100" step="5" value="100" aria-label="Bühnen-Lautstärke">
    </div>
  </div>
  <section class="guest-chat-panel" id="guest-chat-panel" hidden aria-label="Live-Chat">
    <div class="guest-chat-head">
      <strong>💬 Live-Chat</strong>
      <small id="guest-chat-status" style="color:#94a3b8"></small>
    </div>
    <div class="guest-chat-list" id="guest-chat-list"></div>
    <form class="guest-chat-form" id="guest-chat-form">
      <input id="guest-chat-input" name="body" maxlength="500" placeholder="Nachricht in den Live-Chat schreiben …" autocomplete="off">
      <button type="submit" class="primary">Senden</button>
    </form>
  </section>
  <details class="guest-devices-wrap">
    <summary><span>⚙ Kamera, Mikrofon &amp; Qualität auswählen</span><span>▾</span></summary>
    <div class="guest-devices">
      <label>Kamera
        <select id="sel-camera"><option value="">Automatisch (Standardkamera)</option></select>
      </label>
      <label>Mikrofon
        <select id="sel-mic"><option value="">Automatisch (Standardmikrofon)</option></select>
      </label>
      <label>Qualität (für bis zu 20 Gäste)
        <select id="sel-quality">
          <option value="auto" selected>Ausgewogen · 480p (empfohlen)</option>
          <option value="low">Sparsam · 360p (ideal für 9–20 Gäste)</option>
          <option value="hd">Hoch · 720p (2–4 Gäste)</option>
        </select>
      </label>
    </div>
    <div style="padding:0 12px 12px;display:grid;gap:8px;border-top:1px solid #1e293b;padding-top:10px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <strong style="font-size:12.5px;color:#e2e8f0">🎭 Kamera-Effekte (Client-seitig · 0 % Server-Last)</strong>
        <label style="display:inline-flex;align-items:center;gap:6px;margin:0;font-size:12.5px;color:#f8fafc;cursor:pointer">
          <input type="checkbox" id="chk-guest-mirror" style="width:auto;margin:0"> 🪞 Kamera spiegeln
        </label>
      </div>
      <div class="guest-devices" style="padding:0">
        <label>🖼️ Hintergrund
          <select id="sel-guest-bg-mode">
            <option value="none">Original (Aus)</option>
            <option value="chroma">🟩 Greenscreen entfernen (Chroma-Key · sehr sparsam)</option>
            <option value="ai">🤖 KI-Hintergrund entfernen (ohne Greenscreen)</option>
            <option value="blur">🌫️ Hintergrund weichzeichnen (Blur)</option>
          </select>
        </label>
        <label id="wrap-guest-bg-preset" hidden>🎨 Ersatz-Hintergrund
          <select id="sel-guest-bg-preset">
            <option value="sal_dark">SAL Studio Dunkel</option>
            <option value="neon">Neon-Verlauf</option>
            <option value="warm">Warmes Studio</option>
            <option value="black">Tiefschwarz</option>
            <option value="custom">🖼 Eigenes Bild wählen …</option>
          </select>
        </label>
      </div>
      <div id="wrap-guest-bg-custom" hidden style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <input type="file" id="inp-guest-bg-file" accept="image/*" style="width:auto;font-size:12px;color:#cbd5e1">
        <small style="color:#94a3b8">Bleibt 100 % lokal in deinem Browser.</small>
      </div>
      <div id="wrap-guest-chroma" hidden style="display:grid;gap:4px">
        <div class="guest-mixer-head" style="font-size:12px;color:#cbd5e1"><span>🟩 Greenscreen-Stärke / Toleranz</span><strong id="lbl-guest-chroma-tol">48</strong></div>
        <input type="range" id="rng-guest-chroma-tol" min="15" max="95" step="1" value="48" style="width:100%;accent-color:#22c55e">
      </div>
      <small id="guest-fx-status" style="color:#94a3b8;font-size:12px">Alle Kamera-Effekte werden lokal auf deinem Gerät berechnet.</small>
    </div>
  </details>
  <p class="guest-status" id="guest-status" role="status">Klicke auf „Kamera &amp; Mikro beitreten“. Falls deine Kamera gerade von einer anderen App belegt ist, kannst du automatisch oder direkt mit „Nur mit Mikrofon“ bzw. „Bildschirm teilen“ beitreten.</p>
</div>
<script src="{prefix}/live-chat-tabs.js"></script><script>
(() => {{
  const cfg = {cfg};
  const basePrefix = location.pathname.startsWith('/SALVideos/') ? '/SALVideos' : '';
  const apiBase = basePrefix + '/api/live/' + cfg.channelId + '/stage';
  const hostVideo = document.getElementById('host-cam');
  const hostPlaceholder = document.getElementById('host-placeholder');
  const nameInput = document.getElementById('guest-name-input');
  const statusEl = document.getElementById('guest-status');
  const pillEl = document.getElementById('guest-state-pill');
  const countPillEl = document.getElementById('guest-count-pill');
  const selCam = document.getElementById('sel-camera');
  const selMic = document.getElementById('sel-mic');
  const selQuality = document.getElementById('sel-quality');
  const btnJoin = document.getElementById('btn-join');
  const btnJoinAudio = document.getElementById('btn-join-audio');
  const btnJoinScreen = document.getElementById('btn-join-screen');
  const btnFlip = document.getElementById('btn-flip');
  const btnMute = document.getElementById('btn-mute');
  const btnCam = document.getElementById('btn-cam');
  const btnEchoGuard = document.getElementById('btn-echo-guard');
  const btnUnmuteStage = document.getElementById('btn-unmute-stage');
  const btnReconnect = document.getElementById('btn-reconnect');
  const btnLeave = document.getElementById('btn-leave');
  const guestMicGainInput = document.getElementById('guest-mic-gain');
  const guestMicGainLabel = document.getElementById('guest-mic-gain-label');
  const guestMicVu = document.getElementById('guest-mic-vu');
  const guestStageVolInput = document.getElementById('guest-stage-vol');
  const guestStageVolLabel = document.getElementById('guest-stage-vol-label');

  const STAGE_ICE_SERVERS = [
    {{ urls: 'stun:stun.l.google.com:19302' }},
    {{ urls: 'stun:stun1.l.google.com:19302' }},
    {{ urls: 'stun:stun.cloudflare.com:3478' }}
  ];

  let localStream = null, pc = null, pollTimer = null, lastSigId = 0, joined = false;
  let activeMode = 'camera';
  let facingMode = 'user';
  let pendingIce = [];
  let reconnectAttempts = 0;
  let offerSentAt = 0;
  let offerInFlight = false;
  let answerReceived = false;
  let offerRetryCount = 0;
  let echoGuardEnabled = true;
  let guestAudioMuted = false;
  let guestVideoHidden = false;
  let guestMicGainVal = 0.5;
  let guestStageVolVal = 1.0;
  let duckCtx = null, duckTimer = null, lastSpokeAt = 0, micGainNode = null, micDestNode = null;
  let audioRecovering = false;

  // Mikrofon-Pegel standardmäßig immer sauber auf 50 % starten
  if (guestMicGainInput) guestMicGainInput.value = '50';
  if (guestMicGainLabel) guestMicGainLabel.textContent = '50 %';
  try {{
    const rawSv = localStorage.getItem('sal-live-guest-stage-vol');
    if (rawSv !== null && rawSv !== '') {{
      const sv = Number(rawSv);
      if (Number.isFinite(sv) && sv >= 0 && sv <= 100) {{
        guestStageVolVal = sv / 100;
        if (guestStageVolInput) guestStageVolInput.value = String(sv);
        if (guestStageVolLabel) guestStageVolLabel.textContent = sv + ' %';
        hostVideo.volume = guestStageVolVal;
      }}
    }}
  }} catch (_) {{}}

  guestMicGainInput?.addEventListener('input', () => {{
    const pct = Math.max(0, Math.min(200, Number(guestMicGainInput.value) || 0));
    guestMicGainVal = pct / 100;
    if (guestMicGainLabel) guestMicGainLabel.textContent = pct + ' %';
    if (micGainNode && duckCtx) micGainNode.gain.setTargetAtTime(guestAudioMuted ? 0 : guestMicGainVal, duckCtx.currentTime, 0.02);
  }});

  guestStageVolInput?.addEventListener('input', () => {{
    const pct = Math.max(0, Math.min(100, Number(guestStageVolInput.value) || 0));
    guestStageVolVal = pct / 100;
    if (guestStageVolLabel) guestStageVolLabel.textContent = pct + ' %';
    hostVideo.volume = guestStageVolVal;
    try {{ localStorage.setItem('sal-live-guest-stage-vol', String(pct)); }} catch (_) {{}}
  }});

  function sendGuestMediaState() {{
    if (!joined) return;
    postSignal('host', 'state', {{ display_name: currentName(), video_hidden: guestVideoHidden, self_muted: guestAudioMuted, echo_guard: echoGuardEnabled }}).catch(() => {{}});
  }}

  let nameSyncTimer = null;
  function syncGuestNameLive() {{
    if (!joined) return;
    sendGuestMediaState();
    ensureGuestAudioAlive(false);
  }}
  nameInput?.addEventListener('input', () => {{
    if (!joined) return;
    if (nameSyncTimer) clearTimeout(nameSyncTimer);
    nameSyncTimer = setTimeout(syncGuestNameLive, 450);
  }});
  nameInput?.addEventListener('change', syncGuestNameLive);
  nameInput?.addEventListener('keydown', (ev) => {{
    if (ev.key === 'Enter') {{
      ev.preventDefault();
      nameInput.blur();
      syncGuestNameLive();
    }}
  }});

  function stopEchoDucking() {{
    if (duckTimer) {{ clearInterval(duckTimer); duckTimer = null; }}
    if (duckCtx) {{ try {{ duckCtx.close(); }} catch (_) {{}} duckCtx = null; }}
    micGainNode = null;
    micDestNode = null;
    if (guestMicVu) guestMicVu.style.width = '0%';
    hostVideo.volume = guestStageVolVal;
  }}

  function startEchoDucking(micStream) {{
    stopEchoDucking();
    if (!micStream || !micStream.getAudioTracks().length) return;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try {{
      duckCtx = new AC();
      if (duckCtx.state !== 'running') duckCtx.resume().catch(() => {{}});
      duckCtx.onstatechange = () => {{
        if (joined && duckCtx && duckCtx.state !== 'running') duckCtx.resume().catch(() => {{}});
      }};
      const rawAudioTrack = micStream.getAudioTracks()[0];
      if (rawAudioTrack) {{
        rawAudioTrack.onended = () => {{ if (joined) ensureGuestAudioAlive(true); }};
      }}
      const src = duckCtx.createMediaStreamSource(new MediaStream(micStream.getAudioTracks()));
      micGainNode = duckCtx.createGain();
      micGainNode.gain.value = guestAudioMuted ? 0 : guestMicGainVal;
      micDestNode = duckCtx.createMediaStreamDestination();
      const analyser = duckCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(micGainNode);
      micGainNode.connect(micDestNode);
      src.connect(analyser);
      const buf = new Float32Array(analyser.fftSize);
      duckTimer = setInterval(() => {{
        if (joined && duckCtx && duckCtx.state !== 'running') {{
          duckCtx.resume().catch(() => {{}});
        }}
        const micActive = !guestAudioMuted && localStream && localStream.getAudioTracks().some(t => t.enabled && t.readyState === 'live');
        if (!micActive) {{
          if (guestMicVu) guestMicVu.style.width = '0%';
          hostVideo.volume = guestStageVolVal;
          return;
        }}
        analyser.getFloatTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
        const rms = Math.sqrt(sum / buf.length);
        if (guestMicVu) guestMicVu.style.width = Math.min(100, Math.round(rms * guestMicGainVal * 320)) + '%';
        if (!echoGuardEnabled || hostVideo.muted) {{
          if (hostVideo.volume !== guestStageVolVal) hostVideo.volume = guestStageVolVal;
          return;
        }}
        const nowMs = Date.now();
        if (rms > 0.032) lastSpokeAt = nowMs;
        const targetVol = (nowMs - lastSpokeAt < 420) ? (guestStageVolVal * 0.14) : guestStageVolVal;
        hostVideo.volume = hostVideo.volume + (targetVol - hostVideo.volume) * 0.45;
      }}, 60);
    }} catch (_) {{}}
  }}

  async function ensureGuestAudioAlive(forceReacquire = false) {{
    if (!joined || audioRecovering) return;
    if (duckCtx && duckCtx.state !== 'running') {{
      await duckCtx.resume().catch(() => {{}});
    }}
    if (hostVideo && hostVideo.srcObject && !hostVideo.muted) {{
      hostVideo.play().catch(() => {{}});
    }}
    const curTrack = localStream && localStream.getAudioTracks()[0];
    const outTrack = getOutgoingAudioTrack();
    const needsReacquire = forceReacquire || !curTrack || curTrack.readyState === 'ended' || (outTrack && outTrack.readyState === 'ended');
    if (!needsReacquire) {{
      if (curTrack && !guestAudioMuted && !curTrack.enabled) curTrack.enabled = true;
      if (micGainNode && duckCtx) {{
        micGainNode.gain.setTargetAtTime(guestAudioMuted ? 0 : guestMicGainVal, duckCtx.currentTime, 0.02);
      }}
      if (pc && outTrack) {{
        const aSender = pc.getSenders().find(s => (s.track && s.track.kind === 'audio')) || pc.getTransceivers().find(t => t.sender && t.receiver?.track?.kind === 'audio')?.sender;
        if (aSender && aSender.track !== outTrack) {{
          await aSender.replaceTrack(outTrack).catch(() => {{}});
        }}
      }}
      return;
    }}
    audioRecovering = true;
    try {{
      const baseAudio = {{
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1
      }};
      const audioConstraint = selMic?.value ? Object.assign({{ deviceId: {{ exact: selMic.value }} }}, baseAudio) : baseAudio;
      const fresh = await navigator.mediaDevices.getUserMedia({{ video: false, audio: audioConstraint }});
      const newTrack = fresh.getAudioTracks()[0];
      if (!newTrack) return;
      newTrack.enabled = !guestAudioMuted;
      if (!localStream) localStream = new MediaStream();
      localStream.getAudioTracks().forEach(t => {{ try {{ localStream.removeTrack(t); t.stop(); }} catch (_) {{}} }});
      localStream.addTrack(newTrack);
      startEchoDucking(localStream);
      const nextOut = getOutgoingAudioTrack();
      if (pc && nextOut) {{
        const aSender = pc.getSenders().find(s => (s.track && s.track.kind === 'audio')) || pc.getTransceivers().find(t => t.sender && t.receiver?.track?.kind === 'audio')?.sender;
        if (aSender) await aSender.replaceTrack(nextOut).catch(() => {{}});
      }}
      if (btnMute) btnMute.disabled = false;
    }} catch (_) {{
    }} finally {{
      audioRecovering = false;
    }}
  }}

  document.addEventListener('visibilitychange', () => {{
    if (document.visibilityState === 'visible' && joined) {{
      ensureGuestAudioAlive(false);
    }}
  }});
  window.addEventListener('focus', () => {{ if (joined) ensureGuestAudioAlive(false); }});
  window.addEventListener('pageshow', () => {{ if (joined) ensureGuestAudioAlive(false); }});
  document.addEventListener('pointerdown', () => {{
    if (joined && duckCtx && duckCtx.state !== 'running') duckCtx.resume().catch(() => {{}});
  }}, {{ passive: true }});

  function getOutgoingAudioTrack() {{
    const processed = micDestNode && micDestNode.stream.getAudioTracks()[0];
    return processed || (localStream && localStream.getAudioTracks()[0]) || null;
  }}

  function waitIceGathering(conn, maxMs = 500) {{
    return new Promise(resolve => {{
      if (conn.iceGatheringState === 'complete') return resolve();
      let done = false;
      const finish = () => {{
        if (done) return;
        done = true;
        clearTimeout(timer);
        conn.removeEventListener('icegatheringstatechange', onState);
        conn.removeEventListener('icecandidate', onCand);
        resolve();
      }};
      const timer = setTimeout(finish, maxMs);
      const onState = () => {{ if (conn.iceGatheringState === 'complete') finish(); }};
      const onCand = (ev) => {{
        if (!ev.candidate || (ev.candidate.candidate && ev.candidate.candidate.includes('typ srflx'))) finish();
      }};
      conn.addEventListener('icegatheringstatechange', onState);
      conn.addEventListener('icecandidate', onCand);
    }});
  }}

  function currentName() {{
    return (nameInput?.value || cfg.guestName || 'Gast').trim().slice(0, 32) || 'Gast';
  }}

  async function refreshDeviceList() {{
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {{
      const devices = await navigator.mediaDevices.enumerateDevices();
      const prevCam = selCam.value, prevMic = selMic.value;
      selCam.innerHTML = '<option value="">Automatisch (Standardkamera)</option>';
      selMic.innerHTML = '<option value="">Automatisch (Standardmikrofon)</option>';
      let camIdx = 1, micIdx = 1;
      devices.forEach(d => {{
        if (d.kind === 'videoinput') {{
          const opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Kamera ' + camIdx++);
          selCam.append(opt);
        }} else if (d.kind === 'audioinput') {{
          const opt = document.createElement('option');
          opt.value = d.deviceId;
          opt.textContent = d.label || ('Mikrofon ' + micIdx++);
          selMic.append(opt);
        }}
      }});
      if (prevCam) selCam.value = prevCam;
      if (prevMic) selMic.value = prevMic;
    }} catch (_) {{}}
  }}
  refreshDeviceList();

  function qualityPreset() {{
    const q = selQuality?.value || 'auto';
    if (q === 'hd') return {{ width: 1280, height: 720, fps: 30, bitrate: 1100000 }};
    if (q === 'low') return {{ width: 640, height: 360, fps: 20, bitrate: 320000 }};
    return {{ width: 854, height: 480, fps: 24, bitrate: 550000 }};
  }}

  async function acquireMedia(mode) {{
    const preset = qualityPreset();
    const baseAudio = {{
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      channelCount: 1,
      googEchoCancellation: true,
      googAutoGainControl: true,
      googNoiseSuppression: true,
      googHighpassFilter: true
    }};
    const audioConstraint = selMic.value ? Object.assign({{ deviceId: {{ exact: selMic.value }} }}, baseAudio) : baseAudio;

    if (mode === 'audio') {{
      const s = await navigator.mediaDevices.getUserMedia({{ video: false, audio: audioConstraint }});
      return {{ stream: s, usedFallback: false, mode: 'audio' }};
    }}

    if (mode === 'screen') {{
      if (!navigator.mediaDevices?.getDisplayMedia) throw new Error('Bildschirm teilen wird in diesem Browser nicht unterstützt.');
      const screenStream = await navigator.mediaDevices.getDisplayMedia({{ video: {{ frameRate: {{ ideal: preset.fps }} }}, audio: false }});
      try {{
        const micStream = await navigator.mediaDevices.getUserMedia({{ video: false, audio: audioConstraint }});
        micStream.getAudioTracks().forEach(t => screenStream.addTrack(t));
      }} catch (_) {{}}
      return {{ stream: screenStream, usedFallback: false, mode: 'screen' }};
    }}

    const videoConstraint = selCam.value
      ? {{ deviceId: {{ exact: selCam.value }}, width: {{ ideal: preset.width }}, height: {{ ideal: preset.height }}, frameRate: {{ ideal: preset.fps }} }}
      : {{ facingMode: {{ ideal: facingMode }}, width: {{ ideal: preset.width }}, height: {{ ideal: preset.height }}, frameRate: {{ ideal: preset.fps }} }};

    // 1. Gewünschte Kamera + Auflösung probieren
    try {{
      const s = await navigator.mediaDevices.getUserMedia({{ video: videoConstraint, audio: audioConstraint }});
      return {{ stream: s, usedFallback: false, mode: 'camera' }};
    }} catch (err1) {{
      // 2. Minimal-Fallback ohne Auflösungs-/FPS-Zwang (aber MIT Echo-Cancellation!)
      try {{
        const fallbackVideo = selCam.value ? {{ deviceId: {{ exact: selCam.value }} }} : true;
        const s = await navigator.mediaDevices.getUserMedia({{ video: fallbackVideo, audio: baseAudio }});
        return {{ stream: s, usedFallback: false, mode: 'camera' }};
      }} catch (err2) {{
        // 3. Kamera blockiert / bereits in Benutzung -> Automatisch mit Mikrofon (inkl. Echo-Cancellation) beitreten!
        try {{
          const s = await navigator.mediaDevices.getUserMedia({{ video: false, audio: baseAudio }});
          return {{ stream: s, usedFallback: true, fallbackReason: err2?.message || err1?.message || 'Kamera belegt', mode: 'audio' }};
        }} catch (err3) {{
          throw new Error('Weder Kamera noch Mikrofon konnten gestartet werden (' + (err2?.message || err3?.message || 'Berechtigung prüfen') + '). Tipp: Prüfe ob eine andere App (z. B. OBS/Live-Studio) die Kamera blockiert, oder nutze „Bildschirm teilen“.');
        }}
      }}
    }}
  }}

  async function postSignal(toId, kind, payload) {{
    const fd = new FormData();
    fd.set('participant_id', cfg.participantId);
    fd.set('token', cfg.token);
    fd.set('to_id', toId);
    fd.set('kind', kind);
    fd.set('payload', JSON.stringify(payload));
    const res = await fetch(apiBase + '/signal', {{ method: 'POST', body: fd, credentials: 'same-origin' }});
    if (!res.ok) {{
      const errData = await res.json().catch(() => ({{}}));
      throw new Error(errData.detail || ('Signaling HTTP ' + res.status));
    }}
  }}

  async function pollSignals() {{
    if (!joined) return;
    try {{
      const url = apiBase + '/signals?participant_id=' + encodeURIComponent(cfg.participantId) + '&token=' + encodeURIComponent(cfg.token) + '&since=' + lastSigId;
      const res = await fetch(url, {{ credentials: 'same-origin' }});
      if (res.status === 410 || res.status === 404) {{
        leaveLive('Du wurdest vom Host aus dem Live entfernt oder der Raum wurde geschlossen.');
        return;
      }}
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.participants) && countPillEl) {{
        countPillEl.textContent = '👥 ' + data.participants.length + ' / 20 Gäste';
      }}
      for (const sig of data.signals || []) {{
        lastSigId = Math.max(lastSigId, sig.id);
        const payload = JSON.parse(sig.payload || '{{}}');
        if (sig.kind === 'clip' && /^[a-zA-Z0-9_-]+$/.test(payload.id)) {{
          const video=document.createElement('video');video.controls=true;video.playsInline=true;
          video.style.maxWidth='100%';video.src=apiBase.split('/api/live/')[0]+'/media/'+encodeURIComponent(payload.id);
          statusEl.textContent='Videofreigabe vom Studio';statusEl.append(video);
        }} else if (sig.kind === 'answer' && pc && payload.sdp) {{
          answerReceived = true;
          offerRetryCount = 0;
          await pc.setRemoteDescription(payload);
          while (pendingIce.length) {{
            const cand = pendingIce.shift();
            await pc.addIceCandidate(cand).catch(() => {{}});
          }}
          pillEl.textContent = '● IM LIVE';
          statusEl.classList.remove('is-warn');
          statusEl.textContent = 'Verbunden! Du bist jetzt auf der Live-Bühne und siehst alle Teilnehmer im Split-Screen.';
        }} else if (sig.kind === 'ice' && pc && payload.candidate) {{
          if (pc.remoteDescription && pc.remoteDescription.type) {{
            await pc.addIceCandidate(payload).catch(() => {{}});
          }} else {{
            pendingIce.push(payload);
          }}
        }} else if (sig.kind === 'kick') {{
          leaveLive('Der Host hat deine Teilnahme beendet.');
          return;
        }}
      }}
      if (joined && pc && !answerReceived && !offerInFlight) {{
        const waitedMs = Date.now() - offerSentAt;
        if (data.host_online === false) {{
          hostPlaceholder.textContent = 'Warte auf das Live-Studio des Hosts (bitte sicherstellen, dass das Live-Studio geöffnet ist) …';
          statusEl.classList.add('is-warn');
          statusEl.textContent = 'Das Live-Studio des Hosts antwortet noch nicht. Sobald der Host das Live-Studio geöffnet hat, verbindet sich die Bühne automatisch.';
        }} else if (waitedMs > 5500 && offerRetryCount < 5) {{
          offerRetryCount++;
          offerSentAt = Date.now();
          hostPlaceholder.textContent = 'Verbinde erneut mit dem Live-Studio (' + offerRetryCount + '/5) …';
          establishPeerConnection(false).catch(err => {{
            statusEl.classList.add('is-warn');
            statusEl.textContent = 'Verbindungsfehler: ' + (err?.message || 'Unbekannter Fehler');
          }});
        }}
      }}
    }} catch (err) {{
      if (joined && !answerReceived) {{
        statusEl.classList.add('is-warn');
        statusEl.textContent = 'Signaling-Hinweis: ' + (err?.message || 'Netzwerkfehler');
      }}
    }}
    if (joined) {{
      const nextDelay = (pc && pc.connectionState === 'connected') ? 1600 : 200;
      pollTimer = setTimeout(pollSignals, nextDelay);
    }}
  }}

  async function joinLive(mode = 'camera') {{
    btnJoin.disabled = true;
    btnJoinAudio.disabled = true;
    btnJoinScreen.disabled = true;
    statusEl.classList.remove('is-warn');
    statusEl.textContent = mode === 'audio' ? 'Mikrofon wird angefragt …' : (mode === 'screen' ? 'Bildschirmfreigabe wird angefragt …' : 'Kamera und Mikrofon werden angefragt …');
    try {{
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Kamera und Mikrofon benötigen HTTPS und einen modernen Browser.');
      const acquired = await acquireMedia(mode);
      localStream = acquired.stream;
      refreshDeviceList();

      const hasVideo = localStream.getVideoTracks().length > 0;
      const hasAudio = localStream.getAudioTracks().length > 0;
      hostPlaceholder.textContent = hasVideo ? 'Verbinde mit der Live-Bühne …' : '🎙 Audio-Modus aktiv – verbinde mit der Live-Bühne …';

      const fd = new FormData();
      fd.set('participant_id', cfg.participantId);
      fd.set('token', cfg.token);
      fd.set('display_name', currentName());
      const joinRes = await fetch(apiBase + '/join', {{ method: 'POST', body: fd, credentials: 'same-origin' }});
      if (!joinRes.ok) {{
        const errData = await joinRes.json().catch(() => ({{}}));
        throw new Error(errData.detail || 'Beitritt abgelehnt.');
      }}

      pendingIce = [];
      activeMode = acquired.mode;
      reconnectAttempts = 0;
      try {{ localStorage.setItem('sal-live-stage-joined:' + cfg.channelId, String(Date.now())); }} catch (_) {{}}
      startEchoDucking(localStream);
      await establishPeerConnection(acquired.usedFallback);
      joined = true;
      guestAudioMuted = false;
      guestVideoHidden = false;
      sendGuestMediaState();
      btnMute.disabled = !hasAudio;
      btnMute.textContent = '🎤 Mikrofon an';
      btnCam.disabled = false;
      btnCam.textContent = hasVideo ? '📷 Bild an' : '☕ Gleich zurück';
      btnFlip.disabled = !hasVideo || acquired.mode !== 'camera';
      btnLeave.disabled = false;
      if (btnUnmuteStage) {{
        btnUnmuteStage.hidden = false;
        btnUnmuteStage.textContent = hostVideo.muted ? '🔇 Bühnen-Ton: Aus' : '🔊 Bühnen-Ton: An';
      }}
      btnReconnect.hidden = false;
      pillEl.textContent = 'Verbinde …';
      if (acquired.usedFallback) {{
        statusEl.classList.add('is-warn');
        statusEl.textContent = 'Hinweis: Kamera konnte nicht gestartet werden (oft belegt durch Live-Studio/OBS im selben Gerät) – du bist automatisch mit Mikrofon (Audio) beigetreten! Für Bild kannst du oben eine andere Kamera wählen oder „Bildschirm teilen“ nutzen.';
      }} else {{
        statusEl.textContent = 'Anfrage an das Live-Studio gesendet … warte auf Host-Verbindung.';
      }}
      pollSignals();
    }} catch (err) {{
      leaveLive('Fehler: ' + (err.message || 'Kamera oder Verbindung fehlgeschlagen.'));
    }}
  }}

  async function establishPeerConnection(usedFallback = false) {{
    offerInFlight = true;
    offerSentAt = Date.now();
    answerReceived = false;
    try {{
    if (pc) {{ try {{ pc.close(); }} catch (_) {{}} pc = null; }}
    pendingIce = [];
    const hasVideo = Boolean(localStream && localStream.getVideoTracks().length > 0);
    const hasAudio = Boolean(localStream && localStream.getAudioTracks().length > 0);
    const remoteStageStream = new MediaStream();
    pc = new RTCPeerConnection({{ iceServers: STAGE_ICE_SERVERS }});
    const preset = qualityPreset();
    if (localStream) {{
      const outStream = new MediaStream();
      const outVideoTrack = getOutgoingVideoTrack();
      if (outVideoTrack) {{
        outStream.addTrack(outVideoTrack);
        const sender = pc.addTrack(outVideoTrack, outStream);
        if (sender.getParameters && sender.setParameters) {{
          try {{
            const p = sender.getParameters();
            if (!p.encodings || !p.encodings.length) p.encodings = [{{}}];
            p.encodings[0].maxBitrate = preset.bitrate;
            p.encodings[0].maxFramerate = preset.fps;
            sender.setParameters(p).catch(() => {{}});
          }} catch (_) {{}}
        }}
      }}
      const outAudioTrack = getOutgoingAudioTrack();
      if (outAudioTrack) {{
        outStream.addTrack(outAudioTrack);
        pc.addTrack(outAudioTrack, outStream);
      }}
    }}
    if (!hasVideo) pc.addTransceiver('video', {{ direction: 'recvonly' }});
    if (!hasAudio) pc.addTransceiver('audio', {{ direction: 'recvonly' }});

    pc.ontrack = (ev) => {{
      const track = ev.track;
      if (track && !remoteStageStream.getTracks().includes(track)) {{
        remoteStageStream.addTrack(track);
      }}
      hostVideo.srcObject = (ev.streams && ev.streams[0]) || remoteStageStream;
      hostPlaceholder.hidden = true;
      const startPlay = () => hostVideo.play().then(() => {{
        if (btnUnmuteStage) btnUnmuteStage.textContent = hostVideo.muted ? '🔇 Bühnen-Ton: Aus' : '🔊 Bühnen-Ton: An';
      }}).catch(() => {{
        hostVideo.muted = true;
        if (btnUnmuteStage) {{ btnUnmuteStage.hidden = false; btnUnmuteStage.textContent = '🔇 Bühnen-Ton: Aus (antippen)'; }}
        hostVideo.play().catch(() => {{}});
      }});
      hostVideo.onloadedmetadata = startPlay;
      if (track) track.onunmute = startPlay;
      startPlay();
    }};
    pc.onicecandidate = (ev) => {{
      if (ev.candidate) postSignal('host', 'ice', ev.candidate.toJSON()).catch(() => {{}});
    }};
    pc.onconnectionstatechange = () => {{
      if (!pc) return;
      if (pc.connectionState === 'connected') {{
        reconnectAttempts = 0;
        pillEl.textContent = '● VERBUNDEN';
        statusEl.classList.remove('is-warn');
        if (hostVideo.srcObject) hostVideo.play().catch(() => {{}});
        if (!usedFallback) statusEl.textContent = 'Du bist jetzt live mit der Bühne verbunden! (Hinweis: Bitte den normalen Zuschauer-Tab stummschalten, falls er parallel offen ist.)';
      }} else if (pc.connectionState === 'failed') {{
        if (joined && reconnectAttempts < 2) {{
          reconnectAttempts++;
          pillEl.textContent = 'Verbinde neu …';
          statusEl.textContent = 'Verbindung wird automatisch neu aufgebaut (Versuch ' + reconnectAttempts + '/2) …';
          setTimeout(() => {{ if (joined) establishPeerConnection(usedFallback).catch(() => {{}}); }}, 1200);
        }} else {{
          pillEl.textContent = 'Getrennt';
          statusEl.classList.add('is-warn');
          statusEl.textContent = 'Verbindung unterbrochen – klicke auf „🔄 Neu verbinden“ oder prüfe, ob das Live-Studio geöffnet ist.';
        }}
      }}
    }};

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitIceGathering(pc, 200);
    const finalOffer = pc.localDescription || offer;
    offerSentAt = Date.now();
    await postSignal('host', 'offer', {{ type: finalOffer.type, sdp: finalOffer.sdp }});
    }} finally {{
      offerInFlight = false;
    }}
  }}

  // --- Client-seitige Kamera-Effekte für Gäste (Spiegeln, Greenscreen Chroma-Key, KI-Segmentierung, Blur & Hintergrundbild) ---
  const chkGuestMirror = document.getElementById('chk-guest-mirror');
  const selGuestBgMode = document.getElementById('sel-guest-bg-mode');
  const wrapGuestBgPreset = document.getElementById('wrap-guest-bg-preset');
  const selGuestBgPreset = document.getElementById('sel-guest-bg-preset');
  const wrapGuestBgCustom = document.getElementById('wrap-guest-bg-custom');
  const inpGuestBgFile = document.getElementById('inp-guest-bg-file');
  const wrapGuestChroma = document.getElementById('wrap-guest-chroma');
  const rngGuestChromaTol = document.getElementById('rng-guest-chroma-tol');
  const lblGuestChromaTol = document.getElementById('lbl-guest-chroma-tol');
  const guestFxStatusEl = document.getElementById('guest-fx-status');

  let guestMirror = false;
  let guestBgMode = 'none';
  let guestBgPreset = 'sal_dark';
  let guestChromaTol = 48;
  let guestCustomBgImg = null;

  let fxVideoEl = null;
  let fxCanvas = null;
  let fxCtx = null;
  let fxTmpCanvas = null;
  let fxTmpCtx = null;
  let fxFgCanvas = null;
  let fxFgCtx = null;
  let fxTimer = null;
  let fxStream = null;
  let guestAiSeg = null;
  let guestAiLoading = false;
  let guestAiBusy = false;
  let guestAiMask = null;
  let guestAiLastRun = 0;

  function drawGuestBgPreset(tCtx, w, h) {{
    if (guestBgPreset === 'custom' && guestCustomBgImg && guestCustomBgImg.naturalWidth > 0) {{
      const s = Math.max(w / guestCustomBgImg.naturalWidth, h / guestCustomBgImg.naturalHeight);
      const dw = guestCustomBgImg.naturalWidth * s, dh = guestCustomBgImg.naturalHeight * s;
      tCtx.drawImage(guestCustomBgImg, (w - dw) / 2, (h - dh) / 2, dw, dh);
      return;
    }}
    if (guestBgPreset === 'black') {{ tCtx.fillStyle = '#05070c'; tCtx.fillRect(0, 0, w, h); return; }}
    if (guestBgPreset === 'neon') {{
      const g = tCtx.createLinearGradient(0, 0, w, h);
      g.addColorStop(0, '#0f172a'); g.addColorStop(0.45, '#4c1d95'); g.addColorStop(1, '#be123c');
      tCtx.fillStyle = g; tCtx.fillRect(0, 0, w, h); return;
    }}
    if (guestBgPreset === 'warm') {{
      const g = tCtx.createLinearGradient(0, 0, w, h);
      g.addColorStop(0, '#1c1917'); g.addColorStop(0.55, '#451a03'); g.addColorStop(1, '#78350f');
      tCtx.fillStyle = g; tCtx.fillRect(0, 0, w, h); return;
    }}
    const g = tCtx.createLinearGradient(0, 0, w, h);
    g.addColorStop(0, '#090d1a'); g.addColorStop(0.55, '#172038'); g.addColorStop(1, '#2d1124');
    tCtx.fillStyle = g; tCtx.fillRect(0, 0, w, h);
  }}

  function loadGuestAiSeg() {{
    if (guestAiSeg || guestAiLoading) return;
    guestAiLoading = true;
    if (guestFxStatusEl) guestFxStatusEl.textContent = '🤖 Lade Client-KI-Modell im Browser …';
    const initSeg = () => {{
      try {{
        if (typeof window.SelfieSegmentation !== 'function') throw new Error('N/A');
        const seg = new window.SelfieSegmentation({{ locateFile: f => 'https://cdn.jsdelivr.net/npm/@mediapipe/selfie_segmentation/' + f }});
        seg.setOptions({{ modelSelection: 1 }});
        seg.onResults(res => {{ if (res && res.segmentationMask) guestAiMask = res.segmentationMask; guestAiBusy = false; }});
        guestAiSeg = seg;
        guestAiLoading = false;
        if (guestFxStatusEl) guestFxStatusEl.textContent = '✅ KI-Hintergrund aktiv (Client-seitig · 0 % Server-Last).';
      }} catch (_) {{
        guestAiLoading = false;
        if (guestFxStatusEl) guestFxStatusEl.textContent = '⚠ KI-Modell nicht erreichbar – nutze „Greenscreen (Chroma-Key)“ (100 % offline).';
      }}
    }};
    if (typeof window.SelfieSegmentation === 'function') {{ initSeg(); return; }}
    const sc = document.createElement('script');
    sc.src = 'https://cdn.jsdelivr.net/npm/@mediapipe/selfie_segmentation/selfie_segmentation.js';
    sc.crossOrigin = 'anonymous';
    sc.onload = initSeg;
    sc.onerror = () => {{ guestAiLoading = false; if (guestFxStatusEl) guestFxStatusEl.textContent = '⚠ KI-Modell blockiert – „Greenscreen (Chroma-Key)“ läuft komplett lokal.'; }};
    document.head.appendChild(sc);
  }}

  function stopGuestVideoFx() {{
    if (fxTimer) {{ clearInterval(fxTimer); fxTimer = null; }}
    if (fxStream) {{ fxStream.getTracks().forEach(t => t.stop()); fxStream = null; }}
    if (fxVideoEl) {{ fxVideoEl.srcObject = null; }}
  }}

  function renderGuestFxFrame() {{
    if (!fxVideoEl || !fxCtx || fxVideoEl.readyState < 2 || !fxVideoEl.videoWidth) return;
    const fw = fxCanvas.width, fh = fxCanvas.height;
    if (guestBgMode === 'none') {{
      fxCtx.save();
      if (guestMirror) {{ fxCtx.translate(fw, 0); fxCtx.scale(-1, 1); }}
      fxCtx.drawImage(fxVideoEl, 0, 0, fw, fh);
      fxCtx.restore();
      return;
    }}
    if (guestBgMode === 'chroma') {{
      fxTmpCtx.save();
      if (guestMirror) {{ fxTmpCtx.translate(fw, 0); fxTmpCtx.scale(-1, 1); }}
      fxTmpCtx.drawImage(fxVideoEl, 0, 0, fw, fh);
      fxTmpCtx.restore();
      const imgData = fxTmpCtx.getImageData(0, 0, fw, fh);
      const d = imgData.data;
      const low = Math.max(10, 76 - guestChromaTol * 0.72);
      const high = low + 34;
      const minG = Math.max(32, 112 - guestChromaTol * 0.72);
      for (let i = 0; i < d.length; i += 4) {{
        const r = d[i], g = d[i + 1], b = d[i + 2];
        const maxRB = r > b ? r : b;
        const diff = g - maxRB;
        if (g > minG && diff > low) {{
          if (diff >= high) {{ d[i + 3] = 0; }}
          else {{ d[i + 3] = Math.round(255 * (1 - (diff - low) / (high - low))); d[i + 1] = Math.min(g, maxRB + 6); }}
        }} else if (g > minG && diff > low * 0.65) {{
          d[i + 1] = Math.round(g - (diff - low * 0.65) * 0.48);
        }}
      }}
      fxTmpCtx.putImageData(imgData, 0, 0);
      drawGuestBgPreset(fxCtx, fw, fh);
      fxCtx.drawImage(fxTmpCanvas, 0, 0);
      return;
    }}
    if (guestAiSeg && !guestAiBusy && (performance.now() - guestAiLastRun) > 75) {{
      guestAiBusy = true;
      guestAiLastRun = performance.now();
      guestAiSeg.send({{ image: fxVideoEl }}).catch(() => {{ guestAiBusy = false; }});
    }}
    if (guestBgMode === 'blur') {{
      fxCtx.save();
      fxCtx.filter = 'blur(14px)';
      if (guestMirror) {{ fxCtx.translate(fw, 0); fxCtx.scale(-1, 1); }}
      fxCtx.drawImage(fxVideoEl, 0, 0, fw, fh);
      fxCtx.restore();
    }} else {{
      drawGuestBgPreset(fxCtx, fw, fh);
    }}
    if (guestAiMask && fxFgCtx) {{
      fxFgCtx.clearRect(0, 0, fw, fh);
      fxFgCtx.save();
      if (guestMirror) {{ fxFgCtx.translate(fw, 0); fxFgCtx.scale(-1, 1); }}
      fxFgCtx.drawImage(guestAiMask, 0, 0, fw, fh);
      fxFgCtx.globalCompositeOperation = 'source-in';
      fxFgCtx.drawImage(fxVideoEl, 0, 0, fw, fh);
      fxFgCtx.restore();
      fxCtx.drawImage(fxFgCanvas, 0, 0);
    }} else {{
      fxCtx.save();
      if (guestMirror) {{ fxCtx.translate(fw, 0); fxCtx.scale(-1, 1); }}
      fxCtx.drawImage(fxVideoEl, 0, 0, fw, fh);
      fxCtx.restore();
    }}
  }}

  function ensureGuestVideoFxTrack() {{
    const rawTrack = localStream ? localStream.getVideoTracks()[0] : null;
    if (!rawTrack || activeMode !== 'camera' || (!guestMirror && guestBgMode === 'none')) {{
      stopGuestVideoFx();
      return rawTrack || null;
    }}
    if (!fxVideoEl) {{
      fxVideoEl = document.createElement('video');
      fxVideoEl.muted = true;
      fxVideoEl.playsInline = true;
      fxVideoEl.autoplay = true;
    }}
    const srcStream = new MediaStream([rawTrack]);
    fxVideoEl.srcObject = srcStream;
    fxVideoEl.play().catch(() => {{}});
    const w = 640, h = 360;
    if (!fxCanvas) {{
      fxCanvas = document.createElement('canvas'); fxCanvas.width = w; fxCanvas.height = h;
      fxCtx = fxCanvas.getContext('2d');
      fxTmpCanvas = document.createElement('canvas'); fxTmpCanvas.width = w; fxTmpCanvas.height = h;
      fxTmpCtx = fxTmpCanvas.getContext('2d', {{ willReadFrequently: true }});
      fxFgCanvas = document.createElement('canvas'); fxFgCanvas.width = w; fxFgCanvas.height = h;
      fxFgCtx = fxFgCanvas.getContext('2d');
    }}
    if (!fxTimer) {{
      fxTimer = setInterval(renderGuestFxFrame, 40);
    }}
    if (!fxStream || !fxStream.getVideoTracks().length || fxStream.getVideoTracks()[0].readyState !== 'live') {{
      fxStream = fxCanvas.captureStream(25);
    }}
    const outTrack = fxStream.getVideoTracks()[0] || rawTrack;
    outTrack.enabled = !guestVideoHidden;
    return outTrack;
  }}

  function getOutgoingVideoTrack() {{
    return ensureGuestVideoFxTrack();
  }}

  async function applyGuestVideoFxToPeer() {{
    const needsBg = guestBgMode === 'chroma' || guestBgMode === 'ai';
    if (wrapGuestBgPreset) wrapGuestBgPreset.hidden = !needsBg;
    if (wrapGuestBgCustom) wrapGuestBgCustom.hidden = !(needsBg && guestBgPreset === 'custom');
    if (wrapGuestChroma) wrapGuestChroma.hidden = guestBgMode !== 'chroma';
    if (lblGuestChromaTol) lblGuestChromaTol.textContent = String(guestChromaTol);
    if (guestBgMode === 'ai' || guestBgMode === 'blur') loadGuestAiSeg();
    else if (guestFxStatusEl) {{
      guestFxStatusEl.textContent = guestBgMode === 'chroma'
        ? '🟩 Greenscreen (Chroma-Key) aktiv – 100 % Client-seitig (0 % Server-Last).'
        : (guestMirror ? '🪞 Kamera-Spiegelung aktiv.' : 'Alle Kamera-Effekte werden lokal auf deinem Gerät berechnet.');
    }}
    if (!joined || !pc || !localStream || activeMode !== 'camera') return;
    const nextTrack = getOutgoingVideoTrack();
    if (!nextTrack) return;
    const vSender = pc.getSenders().find(s => s.track && s.track.kind === 'video') || pc.getTransceivers().find(t => t.sender && t.receiver?.track?.kind === 'video')?.sender;
    if (vSender) {{
      try {{ await vSender.replaceTrack(nextTrack); }} catch (_) {{}}
    }}
  }}

  chkGuestMirror?.addEventListener('change', () => {{ guestMirror = Boolean(chkGuestMirror.checked); applyGuestVideoFxToPeer(); }});
  selGuestBgMode?.addEventListener('change', () => {{ guestBgMode = selGuestBgMode.value || 'none'; applyGuestVideoFxToPeer(); }});
  selGuestBgPreset?.addEventListener('change', () => {{ guestBgPreset = selGuestBgPreset.value || 'sal_dark'; applyGuestVideoFxToPeer(); }});
  rngGuestChromaTol?.addEventListener('input', () => {{ guestChromaTol = Number(rngGuestChromaTol.value || 48); if (lblGuestChromaTol) lblGuestChromaTol.textContent = String(guestChromaTol); }});
  inpGuestBgFile?.addEventListener('change', () => {{
    const f = inpGuestBgFile.files && inpGuestBgFile.files[0];
    if (!f) return;
    const rd = new FileReader();
    rd.onload = () => {{
      const img = new Image();
      img.onload = () => {{ guestCustomBgImg = img; if (guestFxStatusEl) guestFxStatusEl.textContent = '🖼 Eigenes Hintergrundbild lokal geladen.'; }};
      img.src = String(rd.result || '');
    }};
    rd.readAsDataURL(f);
  }});

  function leaveLive(reason) {{
    joined = false;
    guestAudioMuted = false;
    guestVideoHidden = false;
    pendingIce = [];
    stopEchoDucking();
    stopGuestVideoFx();
    if (pollTimer) clearTimeout(pollTimer);
    if (pc) {{ pc.close(); pc = null; }}
    if (localStream) {{ localStream.getTracks().forEach(t => t.stop()); localStream = null; }}
    hostVideo.srcObject = null;
    hostPlaceholder.hidden = false;
    hostPlaceholder.textContent = 'Wähle unten „Kamera & Mikro beitreten“ – hier erscheint direkt die Live-Bühne mit dir und allen Teilnehmern im Split-Screen.';
    const fd = new FormData();
    fd.set('participant_id', cfg.participantId);
    fd.set('token', cfg.token);
    fetch(apiBase + '/leave', {{ method: 'POST', body: fd, keepalive: true, credentials: 'same-origin' }}).catch(() => {{}});
    btnJoin.disabled = false;
    btnJoinAudio.disabled = false;
    btnJoinScreen.disabled = false;
    btnFlip.disabled = true;
    btnMute.disabled = true;
    btnCam.disabled = true;
    btnLeave.disabled = true;
    if (btnUnmuteStage) btnUnmuteStage.hidden = true;
    if (btnReconnect) btnReconnect.hidden = true;
    pillEl.textContent = 'Getrennt';
    if (reason) statusEl.textContent = reason;
  }}

  btnJoin.addEventListener('click', () => joinLive('camera'));
  btnJoinAudio.addEventListener('click', () => joinLive('audio'));
  btnJoinScreen.addEventListener('click', () => joinLive('screen'));
  btnLeave.addEventListener('click', () => leaveLive('Du hast das Live verlassen.'));
  btnEchoGuard?.addEventListener('click', () => {{
    echoGuardEnabled = !echoGuardEnabled;
    btnEchoGuard.setAttribute('aria-pressed', String(echoGuardEnabled));
    btnEchoGuard.textContent = echoGuardEnabled ? '🎧 Echo-Schutz: An' : '🎧 Echo-Schutz: Aus';
    if (!echoGuardEnabled) hostVideo.volume = 1;
    sendGuestMediaState();
  }});
  btnUnmuteStage?.addEventListener('click', () => {{
    hostVideo.muted = !hostVideo.muted;
    if (!hostVideo.muted) hostVideo.play().catch(() => {{}});
    btnUnmuteStage.textContent = hostVideo.muted ? '🔇 Bühnen-Ton: Aus' : '🔊 Bühnen-Ton: An';
  }});
  btnReconnect?.addEventListener('click', async () => {{
    if (!joined || !localStream) return;
    reconnectAttempts = 0;
    pillEl.textContent = 'Verbinde neu …';
    statusEl.textContent = 'Verbindung zum Live-Studio wird neu aufgebaut …';
    try {{
      await ensureGuestAudioAlive(false);
      await establishPeerConnection(false);
    }}
    catch (err) {{ statusEl.textContent = 'Neuverbindung fehlgeschlagen: ' + (err.message || ''); }}
  }});
  selCam?.addEventListener('change', async () => {{
    if (!joined || !localStream || !pc || activeMode !== 'camera') return;
    try {{
      const preset = qualityPreset();
      const videoConstraint = selCam.value
        ? {{ deviceId: {{ exact: selCam.value }}, width: {{ ideal: preset.width }}, height: {{ ideal: preset.height }} }}
        : {{ width: {{ ideal: preset.width }}, height: {{ ideal: preset.height }} }};
      const next = await navigator.mediaDevices.getUserMedia({{ video: videoConstraint, audio: false }});
      const newTrack = next.getVideoTracks()[0];
      if (!newTrack) return;
      localStream.getVideoTracks().forEach(t => {{ localStream.removeTrack(t); t.stop(); }});
      localStream.addTrack(newTrack);
      const vSender = pc.getSenders().find(s => s.track && s.track.kind === 'video') || pc.getTransceivers().find(t => t.sender && t.receiver?.track?.kind === 'video')?.sender;
      const outTrack = getOutgoingVideoTrack() || newTrack;
      if (vSender) {{
        await vSender.replaceTrack(outTrack);
      }} else {{
        await establishPeerConnection(false);
      }}
      btnCam.disabled = false;
      statusEl.classList.remove('is-warn');
      statusEl.textContent = 'Kamera live gewechselt!';
    }} catch (err) {{
      statusEl.classList.add('is-warn');
      statusEl.textContent = 'Gewählte Kamera konnte nicht gestartet werden (' + (err.message || 'eventuell belegt') + ').';
    }}
  }});
  selMic?.addEventListener('change', async () => {{
    if (!joined || !localStream || !pc) return;
    try {{
      const audioConstraint = selMic.value
        ? {{ deviceId: {{ exact: selMic.value }}, echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }}
        : {{ echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }};
      const next = await navigator.mediaDevices.getUserMedia({{ video: false, audio: audioConstraint }});
      const newTrack = next.getAudioTracks()[0];
      if (!newTrack) return;
      localStream.getAudioTracks().forEach(t => {{ localStream.removeTrack(t); t.stop(); }});
      localStream.addTrack(newTrack);
      startEchoDucking(localStream);
      const aSender = pc.getSenders().find(s => s.track && s.track.kind === 'audio');
      const outAudioTrack = getOutgoingAudioTrack();
      if (aSender && outAudioTrack) await aSender.replaceTrack(outAudioTrack);
      statusEl.textContent = 'Mikrofon live gewechselt!';
    }} catch (err) {{
      statusEl.textContent = 'Mikrofonwechsel fehlgeschlagen: ' + (err.message || '');
    }}
  }});
  btnFlip.addEventListener('click', async () => {{
    if (!localStream || !pc) return;
    facingMode = facingMode === 'user' ? 'environment' : 'user';
    try {{
      const preset = qualityPreset();
      const next = await navigator.mediaDevices.getUserMedia({{ video: {{ facingMode: {{ ideal: facingMode }}, width: {{ ideal: preset.width }}, height: {{ ideal: preset.height }} }}, audio: false }});
      const newTrack = next.getVideoTracks()[0];
      if (!newTrack) return;
      localStream.getVideoTracks().forEach(t => {{ localStream.removeTrack(t); t.stop(); }});
      localStream.addTrack(newTrack);
      const sender = pc.getSenders().find(s => s.track && s.track.kind === 'video');
      const outTrack = getOutgoingVideoTrack() || newTrack;
      if (sender) await sender.replaceTrack(outTrack);
      statusEl.textContent = 'Kamera gewechselt (' + (facingMode === 'environment' ? 'Rückkamera' : 'Frontkamera') + ').';
    }} catch (_) {{
      facingMode = facingMode === 'user' ? 'environment' : 'user';
      statusEl.textContent = 'Kamerawechsel nicht möglich (nur eine Kamera verfügbar).';
    }}
  }});
  btnMute.addEventListener('click', () => {{
    if (!localStream) return;
    const tracks = localStream.getAudioTracks();
    if (!tracks.length) return;
    guestAudioMuted = !guestAudioMuted;
    tracks.forEach(t => t.enabled = !guestAudioMuted);
    if (micGainNode && duckCtx) micGainNode.gain.setTargetAtTime(guestAudioMuted ? 0 : guestMicGainVal, duckCtx.currentTime, 0.02);
    btnMute.textContent = guestAudioMuted ? '🔇 Mikrofon stumm' : '🎤 Mikrofon an';
    sendGuestMediaState();
  }});
  btnCam.addEventListener('click', () => {{
    if (!localStream) return;
    guestVideoHidden = !guestVideoHidden;
    // Kamera bleibt aktiv im Hintergrund (kein Neustart nötig) – im Stream erscheint „Ich bin gleich zurück“!
    const tracks = localStream.getVideoTracks();
    tracks.forEach(t => t.enabled = !guestVideoHidden);
    if (fxStream) fxStream.getVideoTracks().forEach(t => t.enabled = !guestVideoHidden);
    btnCam.textContent = guestVideoHidden ? '☕ Gleich zurück (Bild aus)' : (tracks.length ? '📷 Bild an' : '☕ Gleich zurück');
    sendGuestMediaState();
  }});
  window.addEventListener('pagehide', (ev) => {{ if (ev && ev.persisted) return; if (joined) leaveLive(); }});

  // --- Live-Chat lesen, im Stream einblenden & schreiben ---
  const stageCard = document.getElementById('stage-card');
  const btnChatOverlay = document.getElementById('btn-chat-overlay');
  const btnStageFullscreen = document.getElementById('btn-stage-fullscreen');
  const chatOverlay = document.getElementById('stage-chat-overlay');
  const chatOverlayList = document.getElementById('stage-chat-overlay-list');
  const btnChatPanel = document.getElementById('btn-chat-panel');
  const chatPanel = document.getElementById('guest-chat-panel');
  const chatList = document.getElementById('guest-chat-list');
  const chatStatus = document.getElementById('guest-chat-status');
  const chatForm = document.getElementById('guest-chat-form');
  const chatInput = document.getElementById('guest-chat-input');
  const chatUnread = document.getElementById('guest-chat-unread');
  const viewerCountEl = document.getElementById('guest-viewer-count');
  const viewsCountEl = document.getElementById('guest-views-count');
  const likesCountEl = document.getElementById('guest-likes-count');
  const viewerListEl = document.getElementById('guest-viewer-list');
  const chatApiUrl = basePrefix + '/api/live/' + cfg.channelId + '/chat?stage_pid=' + encodeURIComponent(cfg.participantId) + '&stage_token=' + encodeURIComponent(cfg.token);

  const privateTabs = createLiveChatTabs(chatList,cfg.channelId,basePrefix,chatApiUrl.split('?')[1]);
  function privateChatLink(peer,name) {{
    const button=document.createElement('button');button.type='button';button.textContent='Privat schreiben';
    button.onclick=()=>{{ if(chatPanel) chatPanel.hidden=false;privateTabs.select(peer,name); }};
    return button;
  }}
  function renderGuestViewers(count, viewers) {{
    if (viewerCountEl) viewerCountEl.textContent = String(typeof count === 'number' ? count : 0);
    if (!viewerListEl) return;
    viewerListEl.replaceChildren();
    const arr = Array.isArray(viewers) ? viewers : [];
    if (!arr.length) {{
      const empty = document.createElement('span');
      empty.style.cssText = 'font-size:12px;color:#94a3b8;padding:4px 6px';
      empty.textContent = 'Noch keine Zuschauer aktiv';
      viewerListEl.append(empty);
      return;
    }}
    arr.forEach(v => {{
      const row = document.createElement('div');
      row.className = 'guest-viewer-row';
      const n = document.createElement('span');
      n.textContent = v.name || 'Gast';
      row.append(n);
      if(v.private_peer) row.append(privateChatLink(v.private_peer,v.name));
      const tag = v.is_stage ? {{ text: '🎙 Bühne', cls: '' }} : (v.badge ? {{ text: v.badge, cls: '' }} : (v.is_guest ? {{ text: 'Gast', cls: 'is-guest' }} : null));
      if (tag) {{
        const b = document.createElement('span');
        b.className = 'guest-chat-badge' + (tag.cls ? ' ' + tag.cls : '');
        b.textContent = tag.text;
        row.append(b);
      }}
      viewerListEl.append(row);
    }});
  }}

  let lastChatId = 0;
  let chatLoaded = false;
  let unreadCount = 0;
  const chatNameNodes = new Map();

  function pinBottom(el) {{
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    requestAnimationFrame(() => {{ el.scrollTop = el.scrollHeight; }});
  }}

  function createGuestPlatformIcon(platform) {{
    const p = String(platform || 'sal').toLowerCase();
    if (!p || p === 'sal') return null;
    const svgs = {{
      youtube: ['YouTube', '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M23.5 6.2a3 3 0 0 0-2.1-2.1C19.5 3.5 12 3.5 12 3.5s-7.5 0-9.4.6A3 3 0 0 0 .5 6.2 31 31 0 0 0 0 12a31 31 0 0 0 .5 5.8 3 3 0 0 0 2.1 2.1c1.9.6 9.4.6 9.4.6s7.5 0 9.4-.6a3 3 0 0 0 2.1-2.1A31 31 0 0 0 24 12a31 31 0 0 0-.5-5.8zM9.6 15.6V8.4l6.3 3.6-6.3 3.6z"/></svg>'],
      facebook: ['Facebook', '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M14 13.5h2.5l1-4H14v-2c0-1.03 0-2 2-2h1.5V2.14c-.33-.04-1.56-.14-2.86-.14-2.72 0-4.64 1.66-4.64 4.7v2.8H7v4h3V22h4v-8.5z"/></svg>'],
      twitch: ['Twitch', '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M4.3 2L2 6v14h5v3h3l3-3h4l5-5V2H4.3zm15.7 12l-3 3h-5l-3 3v-3H5V4h15v10zm-4-7h-2v5h2V7zm-5 0H9v5h2V7z"/></svg>'],
      tiktok: ['TikTok', '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M16.6 5.8A4.8 4.8 0 0 1 15 2h-3.2v12.8a2.7 2.7 0 1 1-1.9-2.6V9a6 6 0 1 0 5.1 5.9V8.4a8 8 0 0 0 4.6 1.5V6.7a4.9 4.9 0 0 1-3-.9z"/></svg>']
    }};
    const info = svgs[p];
    if (!info) return null;
    const span = document.createElement('span');
    span.className = 'guest-plat-icon is-' + p;
    span.title = info[0];
    span.setAttribute('aria-label', info[0]);
    span.innerHTML = info[1];
    return span;
  }}

  let guestManualOverlayOverride = false;
  btnChatOverlay?.addEventListener('click', () => {{
    if (!chatOverlay) return;
    guestManualOverlayOverride = true;
    chatOverlay.hidden = !chatOverlay.hidden;
    const visible = !chatOverlay.hidden;
    if (visible) pinBottom(chatOverlayList);
    btnChatOverlay.setAttribute('aria-pressed', String(visible));
    btnChatOverlay.textContent = visible ? '💬 Chat aus' : '💬 Chat im Stream';
  }});
  document.addEventListener('fullscreenchange', () => pinBottom(chatOverlayList));

  btnStageFullscreen?.addEventListener('click', () => {{
    if (!stageCard) return;
    const active = document.fullscreenElement || document.webkitFullscreenElement;
    if (active) {{
      (document.exitFullscreen || document.webkitExitFullscreen || (() => {{}})).call(document);
    }} else if (stageCard.requestFullscreen) {{
      stageCard.requestFullscreen().catch(() => {{}});
    }} else if (stageCard.webkitRequestFullscreen) {{
      stageCard.webkitRequestFullscreen();
    }}
  }});

  btnChatPanel?.addEventListener('click', () => {{
    if (!chatPanel) return;
    chatPanel.hidden = !chatPanel.hidden;
    const open = !chatPanel.hidden;
    btnChatPanel.setAttribute('aria-pressed', String(open));
    if (open) {{
      unreadCount = 0;
      if (chatUnread) {{ chatUnread.textContent = '0'; chatUnread.hidden = true; }}
      if (chatList) chatList.scrollTop = chatList.scrollHeight;
    }}
  }});

  async function refreshGuestChat() {{
    try {{
      const res = await fetch(chatApiUrl, {{ credentials: 'same-origin' }});
      if (!res.ok) return;
      const data = await res.json();
      privateTabs.update(data.private_inbox);
      if (typeof data.viewer_count === 'number') renderGuestViewers(data.viewer_count, data.viewers || []);
      if (viewsCountEl && typeof data.live_views === 'number') viewsCountEl.textContent = String(data.live_views);
      if (likesCountEl && typeof data.live_likes === 'number') likesCountEl.textContent = String(data.live_likes);
      if (chatOverlay && typeof data.chat_overlay_enabled === 'boolean' && !guestManualOverlayOverride) {{
        chatOverlay.hidden = !data.chat_overlay_enabled;
        const vis = !chatOverlay.hidden;
        if (vis) pinBottom(chatOverlayList);
        if (btnChatOverlay) {{
          btnChatOverlay.setAttribute('aria-pressed', String(vis));
          btnChatOverlay.textContent = vis ? '💬 Chat aus' : '💬 Chat im Stream';
        }}
      }}
      let added = false;
      for (const msg of data.messages || []) {{
        if (msg.id <= lastChatId) {{
          const nodes = chatNameNodes.get(msg.id);
          if (nodes) {{
            const label = msg.username || 'Gast';
            if (nodes.panelName && nodes.panelName.textContent !== label) nodes.panelName.textContent = label;
            if (nodes.overlayName && nodes.overlayName.textContent !== label) nodes.overlayName.textContent = label;
          }}
          continue;
        }}
        const label = msg.username || 'Gast';
        const text = (msg.body || '').trim() || (msg.media_url ? '📎 Medienanhang' : '');
        const explicitBadge = msg.display_badge_explicit ? (msg.display_badge || '') : null;
        const highest = explicitBadge !== null
          ? (explicitBadge ? ['explicit', explicitBadge] : null)
          : [['is_artist', 'Artist'], ['is_label', 'Label'], ['is_vip', 'VIP'], ['is_premium', 'Premium']].find(([k]) => msg[k]);

        // 1. Live-Chat-Panel Eintrag
        const item = document.createElement('div');
        item.className = 'guest-chat-item';
        const pi1 = createGuestPlatformIcon(msg.source_platform);
        if (pi1) item.append(pi1);
        const pName = document.createElement('strong');
        pName.textContent = label;
        const av=new Image(28,28);av.alt='';av.style.cssText='border-radius:50%;object-fit:cover';
        const fallback=basePrefix+'/live/chat/default-avatar.svg';
        av.onerror=()=>{{av.onerror=null;av.src=fallback;}};
        av.src=msg.avatar && msg.author_channel_id ? basePrefix+'/channels/'+msg.author_channel_id+'/avatar' : msg.source_avatar_url || fallback;
        item.append(av,pName);
        if(msg.private_peer) item.append(privateChatLink(msg.private_peer,label));
        if (highest) {{
          const b = document.createElement('span');
          b.className = 'guest-chat-badge';
          b.textContent = highest[1];
          item.append(b);
        }} else if (msg.is_guest) {{
          const b = document.createElement('span');
          b.className = 'guest-chat-badge is-guest';
          b.textContent = 'Gast';
          item.append(b);
        }}
        item.append(document.createTextNode(text));
        chatList?.append(item);

        // 2. Chat-im-Stream Overlay Eintrag
        const pill = document.createElement('div');
        pill.className = 'stage-chat-pill';
        const pi2 = createGuestPlatformIcon(msg.source_platform);
        if (pi2) pill.append(pi2);
        const oName = document.createElement('strong');
        oName.textContent = label;
        pill.append(oName);
        if (highest) {{
          const ob = document.createElement('span');
          ob.className = 'guest-chat-badge';
          ob.textContent = highest[1];
          pill.append(ob);
        }} else if (msg.is_guest) {{
          const ob = document.createElement('span');
          ob.className = 'guest-chat-badge is-guest';
          ob.textContent = 'Gast';
          pill.append(ob);
        }}
        pill.append(document.createTextNode(text));
        chatOverlayList?.append(pill);

        chatNameNodes.set(msg.id, {{ panelName: pName, overlayName: oName }});
        if (chatLoaded && chatPanel?.hidden && chatUnread) {{
          unreadCount++;
          chatUnread.textContent = unreadCount > 99 ? '99+' : String(unreadCount);
          chatUnread.hidden = false;
        }}
        lastChatId = msg.id;
        added = true;
      }}
      chatLoaded = true;
      while (chatList && chatList.children.length > 100) chatList.firstElementChild.remove();
      while (chatOverlayList && chatOverlayList.children.length > 10) chatOverlayList.firstElementChild.remove();
      if (added) {{
        pinBottom(chatList);
        pinBottom(chatOverlayList);
      }}
    }} catch (_) {{}}
  }}

  chatForm?.addEventListener('submit', async (ev) => {{
    ev.preventDefault();
    const text = (chatInput?.value || '').trim();
    if (!text) return;
    try {{
      const fd = new FormData();
      fd.set('body', text);
      fd.set('guest_name', currentName());
      const res = await fetch(chatApiUrl, {{ method: 'POST', credentials: 'same-origin', body: fd }});
      if (!res.ok) throw new Error('Nachricht konnte nicht gesendet werden.');
      chatInput.value = '';
      if (chatStatus) chatStatus.textContent = '';
      await refreshGuestChat();
    }} catch (err) {{
      if (chatStatus) chatStatus.textContent = err.message || 'Fehler beim Senden.';
    }}
  }});

  refreshGuestChat();
  const chatTimer = setInterval(refreshGuestChat, 3500);
  window.addEventListener('pagehide', () => {{
    clearInterval(chatTimer);
    fetch(basePrefix + '/api/live/' + cfg.channelId + '/viewers/leave?stage_pid=' + encodeURIComponent(cfg.participantId), {{ method: 'POST', keepalive: true, credentials: 'same-origin' }}).catch(() => {{}});
  }});
}})();
</script>
{controls}
</body>
</html>"""
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


def _stage_secret() -> bytes:
    raw = os.environ.get("SAL_VIDEO_SESSION_SECRET", "sal-stage-fallback")
    return hashlib.sha256(("sal-live-stage:" + raw).encode()).digest()


def make_stage_token(channel_id: int, participant_id: str, expires: int) -> str:
    payload = f"{channel_id}:{participant_id}:{expires}"
    sig = hmac.new(_stage_secret(), payload.encode(), hashlib.sha256).hexdigest()[:24]
    return f"{payload}:{sig}"


def verify_stage_token(token: str, channel_id: int, participant_id: str) -> bool:
    parts = (token or "").strip().split(":")
    if len(parts) != 4:
        return False
    ch_s, pid, exp_s, sig = parts
    if not (ch_s.isdigit() and exp_s.isdigit()):
        return False
    if int(ch_s) != int(channel_id) or pid != participant_id or int(exp_s) < int(time.time()):
        return False
    payload = f"{ch_s}:{pid}:{exp_s}"
    expected = hmac.new(_stage_secret(), payload.encode(), hashlib.sha256).hexdigest()[:24]
    return hmac.compare_digest(sig, expected)


def install_live_stage_routes(
    app,
    database: Callable,
    current: Callable,
    require_live_channel: Callable,
    restream_request: Callable,
    prefix: str,
):
    # --- 1. Live-Stage Zustand, Layout-Steuerung & WebRTC-Signaling ---
    @app.get("/api/live/{channel_id}/stage/state")
    def stage_state(channel_id: int, request: Request):
        user, ch = require_live_channel(request, channel_id=channel_id)
        if ch["id"] != channel_id:
            raise HTTPException(403)
        now = int(time.time())
        with database() as db:
            ensure_live_stage_tables(db)
            db.execute("UPDATE live_stage_participants SET active=0 WHERE channel_id=? AND role='guest' AND last_seen < ?", (channel_id, now - 90))
            layout = get_stage_layout(db, channel_id)
            participants = [
                dict(r)
                for r in db.execute(
                    "SELECT id, user_id, display_name, role, muted, last_seen FROM live_stage_participants WHERE channel_id=? AND active=1 ORDER BY CASE WHEN role='host' THEN 0 ELSE 1 END, id",
                    (channel_id,),
                ).fetchall()
            ]
        return JSONResponse({"layout": layout, "participants": participants, "max_guests": MAX_STAGE_GUESTS}, headers={"Cache-Control": "no-store"})

    @app.post("/studio/live/stage/layout")
    def set_stage_layout(
        request: Request,
        layout_mode: str = Form(...),
        spotlight_id: str = Form(""),
    ):
        _, channel = require_live_channel(request)
        if layout_mode not in ALLOWED_LAYOUTS:
            raise HTTPException(422, "Ungültiges Layout (grid, host_focus oder spotlight).")
        spot = spotlight_id.strip()[:64]
        with database() as db:
            ensure_live_stage_tables(db)
            db.execute(
                """
                INSERT INTO live_stage_state (channel_id, layout_mode, spotlight_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET layout_mode=excluded.layout_mode, spotlight_id=excluded.spotlight_id, updated_at=excluded.updated_at
                """,
                (channel["id"], "grid" if layout_mode in EXTENDED_LAYOUTS else layout_mode, spot, int(time.time())),
            )
            if layout_mode in EXTENDED_LAYOUTS:
                db.execute("INSERT INTO live_stage_duo_layout(channel_id,mode) VALUES(?,?) ON CONFLICT(channel_id) DO UPDATE SET mode=excluded.mode", (channel["id"], layout_mode))
            else:
                db.execute("DELETE FROM live_stage_duo_layout WHERE channel_id=?", (channel["id"],))
        return JSONResponse({"ok": True, "layout_mode": layout_mode, "spotlight_id": spot})

    @app.post("/studio/live/stage/kick/{participant_id}")
    def kick_stage_participant(participant_id: str, request: Request):
        _, channel = require_live_channel(request)
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", participant_id):
            raise HTTPException(422)
        now = int(time.time())
        with database() as db:
            ensure_live_stage_tables(db)
            db.execute(
                "UPDATE live_stage_participants SET active=0 WHERE id=? AND channel_id=? AND role='guest'",
                (participant_id, channel["id"]),
            )
            db.execute(
                "INSERT INTO live_stage_signals (channel_id, from_id, to_id, kind, payload, created_at) VALUES (?, 'host', ?, 'kick', '{}', ?)",
                (channel["id"], participant_id, now),
            )
        return JSONResponse({"ok": True})

    @app.post("/api/live/{channel_id}/stage/join")
    def stage_join(
        channel_id: int,
        request: Request,
        participant_id: str = Form(...),
        token: str = Form(...),
        display_name: str = Form("Gast"),
    ):
        if not verify_stage_token(token, channel_id, participant_id):
            raise HTTPException(403, "Ungültiges Gäste-Token.")
        user = current(request)
        now = int(time.time())
        clean_name = (display_name or "Gast").strip()[:60] or "Gast"
        with database() as db:
            ensure_live_stage_tables(db)
            require_co_stream_participant(db, channel_id, participant_id, user)
            if user:
                ban_row = db.execute(
                    "SELECT 1 FROM channel_live_moderation WHERE channel_id=? AND target_user_id=? AND action='stream_ban' AND (expires_at=0 OR expires_at>?) LIMIT 1",
                    (channel_id, int(user["id"]), now),
                ).fetchone()
                if ban_row:
                    raise HTTPException(403, "Du bist von diesem Livestream ausgeschlossen.")
            db.execute("UPDATE live_stage_participants SET active=0 WHERE channel_id=? AND role='guest' AND last_seen < ?", (channel_id, now - 90))
            active_others = db.execute(
                "SELECT COUNT(*) FROM live_stage_participants WHERE channel_id=? AND role='guest' AND active=1 AND id<>?",
                (channel_id, participant_id),
            ).fetchone()[0]
            if active_others >= MAX_STAGE_GUESTS:
                raise HTTPException(429, f"Die Live-Bühne ist voll (maximal {MAX_STAGE_GUESTS} gleichzeitige Gäste).")
            db.execute(
                """
                INSERT INTO live_stage_participants (id, channel_id, user_id, display_name, role, active, last_seen)
                VALUES (?, ?, ?, ?, 'guest', 1, ?)
                ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name, active=1, last_seen=excluded.last_seen
                """,
                (participant_id, channel_id, user["id"] if user else None, clean_name, now),
            )
        return JSONResponse({"ok": True, "max_guests": MAX_STAGE_GUESTS})

    @app.post("/api/live/{channel_id}/stage/leave")
    def stage_leave(
        channel_id: int,
        participant_id: str = Form(...),
        token: str = Form(...),
    ):
        if not verify_stage_token(token, channel_id, participant_id):
            raise HTTPException(403)
        with database() as db:
            ensure_live_stage_tables(db)
            db.execute("UPDATE live_stage_participants SET active=0 WHERE id=? AND channel_id=?", (participant_id, channel_id))
        return JSONResponse({"ok": True})

    @app.post("/api/live/{channel_id}/stage/signal")
    def stage_post_signal(
        channel_id: int,
        request: Request,
        participant_id: str = Form(...),
        token: str = Form(""),
        to_id: str = Form(...),
        kind: str = Form(...),
        payload: str = Form(...),
    ):
        if kind == "clip" and (participant_id != "host" or not re.fullmatch(r'\{"id":"[A-Za-z0-9_-]{1,80}"\}', payload)):
            raise HTTPException(422)
        if kind not in ("offer", "answer", "ice", "kick", "state", "clip") or len(payload) > 200000:
            raise HTTPException(422)
        if participant_id == "host":
            _, ch = require_live_channel(request, channel_id=channel_id)
            if ch["id"] != channel_id:
                raise HTTPException(403)
            _HOST_STAGE_POLL_SEEN[int(channel_id)] = time.monotonic()
        else:
            if not verify_stage_token(token, channel_id, participant_id):
                raise HTTPException(403)
        now = int(time.time())
        global _LAST_SIGNAL_CLEANUP
        try:
            with database() as db:
                ensure_live_stage_tables(db)
                if participant_id.startswith('guest-co-'):
                    require_co_stream_participant(db, channel_id, participant_id, current(request))
                now_mono = time.monotonic()
                if now_mono - _LAST_SIGNAL_CLEANUP > 15.0:
                    _LAST_SIGNAL_CLEANUP = now_mono
                    db.execute("DELETE FROM live_stage_signals WHERE created_at < ?", (now - 90,))
                if participant_id != "host":
                    if kind == "offer":
                        db.execute(
                            "DELETE FROM live_stage_signals WHERE channel_id=? AND ((from_id=? AND kind IN ('offer','ice')) OR (to_id=? AND kind IN ('answer','ice')))",
                            (channel_id, participant_id, participant_id),
                        )
                        db.execute("UPDATE live_stage_participants SET last_seen=? WHERE id=? AND channel_id=?", (now, participant_id, channel_id))
                    elif kind == "state":
                        try:
                            st = json.loads(payload)
                            vh = 1 if st.get("video_hidden") else 0
                            sm = 1 if st.get("self_muted") else 0
                            new_dn = str(st.get("display_name") or "").strip()[:60]
                            if new_dn:
                                db.execute(
                                    "UPDATE live_stage_participants SET display_name=?, video_hidden=?, self_muted=?, last_seen=? WHERE id=? AND channel_id=?",
                                    (new_dn, vh, sm, now, participant_id, channel_id),
                                )
                            else:
                                db.execute(
                                    "UPDATE live_stage_participants SET video_hidden=?, self_muted=?, last_seen=? WHERE id=? AND channel_id=?",
                                    (vh, sm, now, participant_id, channel_id),
                                )
                        except (ValueError, TypeError, AttributeError):
                            db.execute("UPDATE live_stage_participants SET last_seen=? WHERE id=? AND channel_id=?", (now, participant_id, channel_id))
                try:
                    cur = db.execute(
                        "INSERT INTO live_stage_signals (channel_id, from_id, to_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (channel_id, participant_id, to_id.strip()[:64], kind, payload, now),
                    )
                except Exception as ins_exc:
                    # Falls eine PostgreSQL-SERIAL-Sequenz nach Migration hinterherhängt -> automatisch resyncen & erneut einfügen
                    raw_conn = getattr(db, "_conn", None)
                    if raw_conn is not None and "live_stage_signals" in str(ins_exc).lower():
                        raw_conn.rollback()
                        with raw_conn.cursor() as fix_cur:
                            fix_cur.execute(
                                "SELECT setval(pg_get_serial_sequence('live_stage_signals', 'id'), "
                                "COALESCE((SELECT MAX(id) FROM live_stage_signals), 1), "
                                "(SELECT COUNT(*) > 0 FROM live_stage_signals))"
                            )
                        cur = db.execute(
                            "INSERT INTO live_stage_signals (channel_id, from_id, to_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (channel_id, participant_id, to_id.strip()[:64], kind, payload, now),
                        )
                    else:
                        raise
            return JSONResponse({"ok": True, "id": cur.lastrowid})
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("stage_post_signal fehlgeschlagen (channel=%s, from=%s, kind=%s)", channel_id, participant_id, kind)
            return JSONResponse({"detail": f"Signal-Fehler ({type(exc).__name__}): {str(exc)[:220]}"}, status_code=500)

    @app.get("/api/live/{channel_id}/stage/signals")
    def stage_get_signals(
        channel_id: int,
        request: Request,
        participant_id: str = "host",
        token: str = "",
        since: int = 0,
    ):
        if participant_id == "host":
            _, ch = require_live_channel(request, channel_id=channel_id)
            if ch["id"] != channel_id:
                raise HTTPException(403)
            _HOST_STAGE_POLL_SEEN[int(channel_id)] = time.monotonic()
        else:
            if not verify_stage_token(token, channel_id, participant_id):
                raise HTTPException(403)
        now = int(time.time())
        with database() as db:
            ensure_live_stage_tables(db)
            if participant_id.startswith('guest-co-'):
                require_co_stream_participant(db, channel_id, participant_id, current(request))
            if participant_id != "host":
                p = db.execute("SELECT active FROM live_stage_participants WHERE id=? AND channel_id=?", (participant_id, channel_id)).fetchone()
                if p and not p["active"]:
                    raise HTTPException(410, "Teilnahme beendet.")
                db.execute("UPDATE live_stage_participants SET last_seen=? WHERE id=? AND channel_id=?", (now, participant_id, channel_id))
            min_created = (now - 30) if (participant_id == "host" and since == 0) else (now - 90)
            rows = db.execute(
                "SELECT id, from_id, to_id, kind, payload FROM live_stage_signals WHERE channel_id=? AND to_id=? AND id>? AND created_at>=? ORDER BY id ASC LIMIT 250",
                (channel_id, participant_id, since, min_created),
            ).fetchall()
            participants = [
                dict(r)
                for r in db.execute(
                    "SELECT id, display_name, role, muted, video_hidden, self_muted FROM live_stage_participants WHERE channel_id=? AND active=1 AND last_seen >= ?",
                    (channel_id, now - 90),
                ).fetchall()
            ]
        host_online = (time.monotonic() - _HOST_STAGE_POLL_SEEN.get(int(channel_id), 0.0)) < 12.0
        return JSONResponse(
            {"signals": [dict(r) for r in rows], "participants": participants, "max_guests": MAX_STAGE_GUESTS, "host_online": host_online},
            headers={"Cache-Control": "no-store"},
        )

    # --- 2. 1-Klick YouTube-Kanal-Status & Auto-Restream über YouTube Live API ---
    @app.get("/studio/live/youtube-status")
    def studio_live_youtube_status(request: Request):
        _, channel = require_live_channel(request)
        with database() as db:
            cfg = {
                r["key"]: r["value"]
                for r in db.execute(
                    "SELECT key, value FROM video_settings WHERE key IN ('youtube_client_id', 'youtube_client_secret')"
                ).fetchall()
            }
            conn = db.execute(
                "SELECT youtube_channel_id, youtube_title FROM youtube_channel_connections WHERE channel_id=?",
                (channel["id"],),
            ).fetchone()
        return JSONResponse(
            {
                "oauth_configured": bool(cfg.get("youtube_client_id") and cfg.get("youtube_client_secret")),
                "connected": bool(conn),
                "youtube_title": conn["youtube_title"] if conn else "",
                "youtube_channel_id": conn["youtube_channel_id"] if conn else "",
                "connect_url": f"{prefix}/youtube/oauth/start?next=live",
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/studio/live/youtube-auto-restream")
    def restream_youtube_auto(request: Request, privacy: str = Form("unlisted")):
        """Verknüpft den verbundenen YouTube-Kanal mit 1 Klick automatisch als YouTube-RTMPS-Restream-Ziel."""
        _, channel = require_live_channel(request)
        if privacy not in ("public", "unlisted", "private"):
            privacy = "unlisted"
        from youtube_oauth import cipher
        with database() as db:
            cfg = {
                r["key"]: r["value"]
                for r in db.execute(
                    "SELECT key, value FROM video_settings WHERE key IN ('youtube_client_id', 'youtube_client_secret')"
                ).fetchall()
            }
            conn = db.execute(
                "SELECT * FROM youtube_channel_connections WHERE channel_id=?",
                (channel["id"],),
            ).fetchone()
            live_meta = db.execute(
                "SELECT title, description FROM channel_live_settings WHERE channel_id=?",
                (channel["id"],),
            ).fetchone()
        if not cfg.get("youtube_client_id") or not cfg.get("youtube_client_secret"):
            raise HTTPException(503, "YouTube OAuth ist im Admin CP noch nicht konfiguriert.")
        if not conn:
            raise HTTPException(409, "Bitte zuerst deinen YouTube-Kanal über den Button verbinden.")

        secret_key = os.environ.get("SAL_MEDIA_AUTH_KEY", "")
        if not secret_key:
            raise HTTPException(503, "Interne Streaming-Authentifizierung fehlt.")

        try:
            client_secret = cipher().decrypt(cfg["youtube_client_secret"].encode()).decode()
            refresh_token = cipher().decrypt(conn["refresh_token"].encode()).decode()
            with httpx.Client(timeout=20.0, trust_env=False) as client:
                tok = client.post(
                    "https://oauth2.googleapis.com/token",
                    data={
                        "client_id": cfg["youtube_client_id"],
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
                tok.raise_for_status()
                access = tok.json()["access_token"]
                auth_h = {"Authorization": "Bearer " + access, "Content-Type": "application/json"}

                # 1. Bestehenden YouTube-Stream-Key abrufen oder neu erstellen
                streams_res = client.get(
                    "https://www.googleapis.com/youtube/v3/liveStreams",
                    params={"part": "snippet,cdn", "mine": "true", "maxResults": "5"},
                    headers=auth_h,
                )
                streams_res.raise_for_status()
                items = streams_res.json().get("items") or []
                stream_item = next(
                    (it for it in items if (it.get("cdn") or {}).get("ingestionInfo", {}).get("streamName")),
                    None,
                )
                if not stream_item:
                    create_stream = client.post(
                        "https://www.googleapis.com/youtube/v3/liveStreams",
                        params={"part": "snippet,cdn"},
                        headers=auth_h,
                        json={
                            "snippet": {"title": f"SAL Videos – {channel['title']}"[:100]},
                            "cdn": {"frameRate": "30fps", "ingestionType": "rtmp", "resolution": "1080p"},
                        },
                    )
                    create_stream.raise_for_status()
                    stream_item = create_stream.json()

                ingest = (stream_item.get("cdn") or {}).get("ingestionInfo") or {}
                ingest_addr = (ingest.get("rtmpsIngestionAddress") or ingest.get("ingestionAddress") or "rtmps://a.rtmps.youtube.com/live2").rstrip("/")
                stream_name = (ingest.get("streamName") or "").strip()
                if not stream_name:
                    raise ValueError("Kein YouTube-Streamschlüssel erhalten.")

                # 2. Optional Broadcast erstellen und an den Stream binden, damit YouTube sofort empfangsbereit ist
                try:
                    stream_title = ((live_meta["title"] if live_meta else "") or f"{channel['title']} Live")[:100]
                    stream_desc = (live_meta["description"] if live_meta else "")[:4000]
                    bc_res = client.post(
                        "https://www.googleapis.com/youtube/v3/liveBroadcasts",
                        params={"part": "snippet,status,contentDetails"},
                        headers=auth_h,
                        json={
                            "snippet": {
                                "title": stream_title,
                                "description": stream_desc,
                                "scheduledStartTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 10)),
                            },
                            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
                            "contentDetails": {"enableAutoStart": True, "enableAutoStop": True},
                        },
                    )
                    if bc_res.status_code < 400 and bc_res.json().get("id"):
                        client.post(
                            "https://www.googleapis.com/youtube/v3/liveBroadcasts/bind",
                            params={"id": bc_res.json()["id"], "part": "id,contentDetails", "streamId": stream_item["id"]},
                            headers=auth_h,
                        )
                except Exception:
                    logger.warning("YouTube Broadcast-Bind optional fehlgeschlagen – RTMP-Ziel wird trotzdem angelegt.")
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("YouTube Live Auto-Connect fehlgeschlagen: %s", exc)
            raise HTTPException(
                502,
                "YouTube Live konnte nicht automatisch verbunden werden. Bitte YouTube-Kanal neu verknüpfen (Live-Berechtigung) oder RTMP-Link manuell eintragen.",
            ) from exc

        rtmp_target = f"{ingest_addr}/{stream_name}"
        target_name = f"YouTube · {conn['youtube_title'] or channel['title']}"[:100]
        process_id = "sal-video-" + secrets.token_hex(16)
        source = f'http://sal-restream:{quote(secret_key, safe="")}@mediamtx:8888/video-{channel["id"]}/index.m3u8'
        restream_request(
            "POST",
            "/api/v3/process",
            build_restreamer_process_payload(process_id, target_name, source, rtmp_target),
        )
        with database() as db:
            db.execute(
                "INSERT INTO channel_restream_targets(id,channel_id,name) VALUES (?,?,?)",
                (process_id, channel["id"], target_name),
            )
        return JSONResponse({"ok": True, "id": process_id, "name": target_name}, headers={"Cache-Control": "no-store"})


def build_restreamer_process_payload(process_id: str, name: str, source: str, address: str) -> Dict[str, Any]:
    """Erstellt eine YouTube- & Facebook-kompatible FFmpeg-Pipeline (H.264 2s-Keyframe + AAC 44.1kHz Stereo + FLV)."""
    return {
        "id": process_id,
        "type": "ffmpeg",
        "reference": name,
        "options": ["-loglevel", "warning"],
        "input": [
            {
                "id": "source",
                "address": source,
                "options": [
                    "-fflags", "+genpts",
                    "-reconnect", "1",
                    "-reconnect_streamed", "1",
                    "-reconnect_delay_max", "5",
                ],
            }
        ],
        "output": [
            {
                "id": "target",
                "address": address,
                "options": [
                    "-map", "0:v:0?",
                    "-map", "0:a:0?",
                    "-c:v", "libx264",
                    "-preset", "veryfast",
                    "-tune", "zerolatency",
                    "-profile:v", "main",
                    "-pix_fmt", "yuv420p",
                    "-g", "60",
                    "-keyint_min", "60",
                    "-sc_threshold", "0",
                    "-b:v", "3500k",
                    "-maxrate", "4000k",
                    "-bufsize", "7000k",
                    "-c:a", "aac",
                    "-ar", "44100",
                    "-b:a", "128k",
                    "-ac", "2",
                    "-max_muxing_queue_size", "1024",
                    "-flvflags", "no_duration_filesize",
                    "-f", "flv",
                ],
            }
        ],
        "autostart": False,
        "reconnect": True,
        "reconnect_delay_seconds": 10,
        "stale_timeout_seconds": 30,
    }
