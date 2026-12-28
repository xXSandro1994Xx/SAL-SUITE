#!/usr/bin/env python3
"""PyTorch CUDA Audio-DSP Worker für SAL AI Music Studio.

Berechnet Auto-Tune (gebatchte GPU-Autokorrelation), Spektral-EQ, De-Esser,
Stimmen-Timbre-Matching, Kompressor, Stereo-Echo, Faltungs-Hall (GPU-FFT)
und adaptives Mastering direkt auf der NVIDIA GPU.
"""
from __future__ import annotations

import json
import math
import sys
import wave
from pathlib import Path

import numpy as np

MAJOR_INTERVALS = (0, 2, 4, 5, 7, 9, 11)
MINOR_INTERVALS = (0, 2, 3, 5, 7, 8, 10)


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sr = wf.getframerate()
        n = wf.getnframes()
        raw = wf.readframes(n)
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch == 1:
        stereo = np.stack([pcm, pcm], axis=1)
    else:
        stereo = pcm.reshape(-1, ch)[:, :2]
    return stereo, sr


def _write_wav(path: Path, stereo: np.ndarray, sr: int) -> None:
    arr = np.asarray(stereo, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    pcm16 = (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm16.tobytes())


def _gpu_noise_gate(x, sr: int, strength: float):
    """Adaptives Soft-Knee Noise-Gate auf der GPU (entfernt Raum-/Lüfterrauschen in Pausen)."""
    import torch

    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02 or x.shape[0] < 256:
        return x
    win = max(64, int(sr * 0.03))
    if win % 2 == 0:
        win += 1
    sq = (x * x).unsqueeze(0).unsqueeze(0)
    env = torch.sqrt(
        torch.nn.functional.avg_pool1d(sq, kernel_size=win, stride=1, padding=win // 2).squeeze(0).squeeze(0) + 1e-12
    )[: x.shape[0]]
    # Adaptiver Schwellwert aus Noise-Floor (15. Perzentil) & Sprachpegel (90. Perzentil)
    step = max(1, x.shape[0] // 8000)
    sub = env[::step]
    noise_floor = float(torch.quantile(sub, 0.15).item())
    speech_lvl = float(torch.quantile(sub, 0.90).item())
    thresh = max(0.004, min(speech_lvl * 0.22, noise_floor * (1.8 + 2.4 * strength)))
    # Weicher Expander-Übergang statt hartem Abschneiden
    ratio = torch.clamp(env / max(thresh, 1e-6), 0.0, 1.0)
    floor_gain = 1.0 - 0.88 * strength
    gate = floor_gain + (1.0 - floor_gain) * (ratio * ratio)
    # 55ms Release-Glättung gegen Pumpen/Klicks
    g_win = max(64, int(sr * 0.055))
    if g_win % 2 == 0:
        g_win += 1
    gate_smooth = torch.nn.functional.avg_pool1d(
        gate.unsqueeze(0).unsqueeze(0), kernel_size=g_win, stride=1, padding=g_win // 2
    ).squeeze(0).squeeze(0)[: x.shape[0]]
    return x * gate_smooth


def _gpu_vocal_rider(x, sr: int, strength: float):
    """Automatischer Vocal Rider: gleicht leise Strophen und laute Refrains sanft auf konstante Präsenz an."""
    import torch

    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02 or x.shape[0] < 1024:
        return x
    win = max(256, int(sr * 0.32))
    if win % 2 == 0:
        win += 1
    sq = (x * x).unsqueeze(0).unsqueeze(0)
    env = torch.sqrt(
        torch.nn.functional.avg_pool1d(sq, kernel_size=win, stride=1, padding=win // 2).squeeze(0).squeeze(0) + 1e-12
    )[: x.shape[0]]
    step = max(1, x.shape[0] // 8000)
    sub = env[::step]
    active = sub[sub > float(torch.quantile(sub, 0.30).item()) * 1.4]
    if active.numel() < 16:
        return x
    target_rms = float(torch.quantile(active, 0.65).item())
    active_floor = max(0.006, target_rms * 0.16)
    # Nur oberhalb des Sprach-Floors regeln, damit Pausen nicht hochgezogen werden
    weight = torch.clamp((env - active_floor) / max(active_floor * 1.5, 1e-6), 0.0, 1.0)
    desired_db = 20.0 * torch.log10(torch.clamp(target_rms / (env + 1e-7), 0.35, 2.5))
    max_ride_db = 5.5 * strength
    ride_db = torch.clamp(desired_db * (0.72 * strength), -max_ride_db, max_ride_db) * weight
    return x * torch.pow(10.0, ride_db / 20.0)


def _gpu_warmth_saturation(x, strength: float):
    """Subtile Analog-/Röhren-Sättigung (2. & 3. Harmonische) für dichten Studio-Mikrofon-Charakter."""
    import torch

    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02:
        return x
    drive = 1.0 + 2.2 * strength
    # Leicht asymmetrische Röhren-Kennlinie + DC-Offset entfernen
    sat = torch.tanh((x + 0.04 * strength) * drive) / math.tanh(drive)
    sat = sat - torch.mean(sat)
    wet = 0.32 * strength
    return x * (1.0 - wet) + sat * wet


def _gpu_dynamic_deesser(x, sr: int, strength: float):
    """Dynamischer Split-Band-De-Esser (zähmt 5.5–9 kHz Zischlaute nur dann, wenn sie wirklich auftreten)."""
    import torch

    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02 or x.shape[0] < 1024:
        return x
    n = x.shape[0]
    n_fft = 1 << int(math.ceil(math.log2(max(n, 2048))))
    spec = torch.fft.rfft(x, n=n_fft)
    freqs = torch.fft.rfftfreq(n_fft, d=1.0 / sr, device=x.device)
    log_f = torch.log2(torch.clamp(freqs, min=20.0))
    sib_mask = torch.exp(-0.5 * ((log_f - math.log2(7000.0)) / 0.42) ** 2)
    sib = torch.fft.irfft(spec * sib_mask, n=n_fft)[:n]

    win = max(32, int(sr * 0.012))
    if win % 2 == 0:
        win += 1
    sib_env = torch.sqrt(
        torch.nn.functional.avg_pool1d((sib * sib).unsqueeze(0).unsqueeze(0), kernel_size=win, stride=1, padding=win // 2)
        .squeeze(0).squeeze(0) + 1e-12
    )[:n]
    full_env = torch.sqrt(
        torch.nn.functional.avg_pool1d((x * x).unsqueeze(0).unsqueeze(0), kernel_size=win, stride=1, padding=win // 2)
        .squeeze(0).squeeze(0) + 1e-12
    )[:n]
    # Reduziere das S-Band proportional zum Überschuss gegenüber der Gesamtenergie
    sib_ratio = sib_env / (full_env + 1e-6)
    excess = torch.clamp((sib_ratio - 0.14) / 0.30, 0.0, 1.0)
    reduction = excess * (0.72 * strength)
    return x - sib * reduction


def _gpu_spectral_eq(
    x,
    sr: int,
    eq_preset: str,
    deesser: float,
    target_envelope: list[float],
    eq_presence_db: float | None = None,
    eq_air_db: float | None = None,
    mud_cut_db: float = 0.0,
):
    """Spektral-EQ (inkl. Anti-Mulm, Präsenz & Air) + optionales Stimmen-Timbre-Matching in einem GPU-FFT-Durchgang."""
    import torch

    n = x.shape[-1]
    n_fft = 1 << int(math.ceil(math.log2(max(n, 2048))))
    spec = torch.fft.rfft(x, n=n_fft)
    freqs = torch.fft.rfftfreq(n_fft, d=1.0 / sr, device=x.device)

    gain_db = torch.zeros_like(freqs)
    # High-pass bei 85 Hz (Rumpelfilter)
    hp_mask = freqs < 85.0
    gain_db = torch.where(hp_mask, torch.clamp(-24.0 * (1.0 - freqs / 85.0), min=-36.0), gain_db)

    # EQ-Presets (glatte Gauß-Kurven im Log-Frequenzraum)
    log_f = torch.log2(torch.clamp(freqs, min=20.0))
    def bell(fc: float, width_oct: float, db: float):
        return db * torch.exp(-0.5 * ((log_f - math.log2(fc)) / max(width_oct, 0.15)) ** 2)

    if eq_presence_db is not None or eq_air_db is not None or mud_cut_db > 0.05:
        # Exakte KI-/Benutzer-Werte direkt anwenden!
        pres = float(eq_presence_db) if eq_presence_db is not None else 2.2
        air = float(eq_air_db) if eq_air_db is not None else 2.0
        mud = float(np.clip(mud_cut_db, 0.0, 8.0))
        gain_db = (
            gain_db
            + bell(175.0, 0.70, 1.2)
            + bell(290.0, 0.65, -mud)
            + bell(3200.0, 0.75, pres)
            + bell(10800.0, 0.95, air)
        )
    elif eq_preset == "bright":
        gain_db = gain_db + bell(220.0, 0.7, -1.2) + bell(3200.0, 0.7, 1.4) + bell(10500.0, 1.0, 3.8)
    elif eq_preset == "radio":
        gain_db = gain_db + bell(300.0, 0.6, -2.2) + bell(2400.0, 0.85, 3.2) + bell(9000.0, 0.9, 2.6)
    elif eq_preset == "studio":
        gain_db = gain_db + bell(190.0, 0.75, 1.6) + bell(420.0, 0.6, -1.4) + bell(2800.0, 0.55, -1.0) + bell(4200.0, 0.7, 1.8) + bell(10800.0, 1.0, 3.0)
    else:  # warm / default
        gain_db = gain_db + bell(200.0, 0.8, 1.8) + bell(480.0, 0.6, -1.1) + bell(3000.0, 0.65, 1.2) + bell(10000.0, 1.0, 2.2)

    # Optionales Stimmen-Timbre-Matching (32-Band Spektral-Hüllkurve der eigenen Stimme)
    if target_envelope and len(target_envelope) >= 8:
        env_t = torch.tensor(target_envelope, dtype=torch.float32, device=x.device)
        mag = torch.abs(spec)
        edges = torch.logspace(math.log10(80.0), math.log10(min(12000.0, sr * 0.48)), len(env_t) + 1, device=x.device)
        cur_env = torch.zeros_like(env_t)
        for bi in range(len(env_t)):
            m = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
            if m.any():
                cur_env[bi] = torch.mean(mag[m]) + 1e-7
        cur_db = 20.0 * torch.log10(cur_env / (torch.mean(cur_env) + 1e-7))
        tgt_db = 20.0 * torch.log10(torch.clamp(env_t, min=1e-6) / (torch.mean(env_t) + 1e-7))
        diff_db = torch.clamp((tgt_db - cur_db) * 0.45, -5.0, 5.0)
        centers = torch.sqrt(edges[:-1] * edges[1:])
        for bi in range(len(env_t)):
            gain_db = gain_db + bell(float(centers[bi].item()), 0.35, float(diff_db[bi].item()))

    lin_gain = torch.pow(10.0, gain_db / 20.0)
    out = torch.fft.irfft(spec * lin_gain, n=n_fft)[..., :n]
    if deesser > 0.05:
        out = _gpu_dynamic_deesser(out, sr, deesser)
    return out


def _gpu_autotune(mono, sr: int, root_idx: int, mode: str, strength: float, pitch_shift_semitones: float = 0.0):
    """Gebatchtes GPU-Auto-Tune (Autokorrelation + Skalen-Korrektur + Pitch-Shift auf CUDA)."""
    import torch

    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.02 and abs(pitch_shift_semitones) < 0.05:
        return mono
    n = mono.shape[0]
    frame_len = 2048
    hop = 512
    if n < frame_len:
        return mono

    device = mono.device
    intervals = MINOR_INTERVALS if mode == "minor" else MAJOR_INTERVALS
    allowed_pcs = {(root_idx + iv) % 12 for iv in intervals}

    pad = frame_len
    sig = torch.nn.functional.pad(mono, (pad, pad))
    frames = sig.unfold(0, frame_len, hop)  # [F, frame_len]
    n_frames = frames.shape[0]

    # Gebatchte Autokorrelation aller Frames auf einmal auf der GPU!
    frm_rms = torch.sqrt(torch.mean(frames * frames, dim=1) + 1e-12)
    global_rms = float(torch.sqrt(torch.mean(mono * mono) + 1e-12).item())
    rms_thresh = max(0.008, global_rms * 0.16)

    centered = frames - frames.mean(dim=1, keepdim=True)
    spec = torch.fft.rfft(centered, n=frame_len * 2, dim=1)
    ac = torch.fft.irfft(spec * torch.conj(spec), n=frame_len * 2, dim=1)
    ac0 = torch.clamp(ac[:, 0:1], min=1e-8)
    ac_norm = ac / ac0

    min_lag = int(sr / 680.0)
    max_lag = int(sr / 85.0)
    seg = ac_norm[:, min_lag : max_lag + 1]
    peaks, best_idx = torch.max(seg, dim=1)

    peaks_cpu = peaks.detach().cpu().numpy()
    best_cpu = best_idx.detach().cpu().numpy()
    rms_cpu = frm_rms.detach().cpu().numpy()

    base_shift_ratio = 2.0 ** (pitch_shift_semitones / 12.0)
    raw_ratios = np.full(n_frames, base_shift_ratio, dtype=np.float32)

    for i in range(n_frames):
        ratio = base_shift_ratio
        if strength > 0.02 and rms_cpu[i] > rms_thresh and peaks_cpu[i] > 0.44:
            lag = float(min_lag + int(best_cpu[i]))
            f0 = sr / max(lag, 1.0)
            midi = 69.0 + 12.0 * math.log2(max(f0, 40.0) / 440.0) + pitch_shift_semitones
            nearest = midi
            min_d = 99.0
            bm = int(round(midi))
            for cand in range(bm - 3, bm + 4):
                if (cand % 12) in allowed_pcs:
                    d = abs(cand - midi)
                    if d < min_d:
                        min_d = d
                        nearest = float(cand)
            if min_d <= 2.2:
                # Sanftes Einblenden bei größeren Abständen statt harter Sprünge
                eff_strength = strength * (1.0 if min_d <= 1.2 else max(0.35, 1.0 - (min_d - 1.2) * 0.5))
                target_midi = midi + (nearest - midi) * eff_strength
                ratio = 2.0 ** ((target_midi - (midi - pitch_shift_semitones)) / 12.0)
        raw_ratios[i] = float(np.clip(ratio, 0.76, 1.32))

    # 5-Frame Median-Filter gegen plötzliche Oktav-/Tonhöhen-Ausreißer (macht die Stimme deutlich glatter!)
    med_ratios = raw_ratios.copy()
    for i in range(2, n_frames - 2):
        med_ratios[i] = float(np.median(raw_ratios[i - 2 : i + 3]))

    # Sanfte Glättung (exponentieller Tiefpass + Vorwärts/Rückwärts-Mittelung für flüssige Übergänge)
    ratios = np.full(n_frames, base_shift_ratio, dtype=np.float32)
    alpha = 0.28 if strength >= 0.7 else 0.22
    prev = base_shift_ratio
    for i in range(n_frames):
        prev = prev + (med_ratios[i] - prev) * alpha
        ratios[i] = prev
    # Sanfter Rückwärts-Pass entfernt Phasen-Nachziehen an Silbenanfängen
    nxt = ratios[-1]
    for i in range(n_frames - 2, -1, -1):
        nxt = nxt + (ratios[i] - nxt) * 0.38
        ratios[i] = 0.5 * (ratios[i] + nxt)

    # Vektorisierte lineare Interpolation aller Frames auf der GPU
    ratios_t = torch.tensor(ratios, dtype=torch.float32, device=device).unsqueeze(1)
    base_idx = torch.arange(frame_len, dtype=torch.float32, device=device).unsqueeze(0)
    center = frame_len * 0.5
    idx = torch.clamp(center + (base_idx - center) * ratios_t, 0.0, frame_len - 1.001)
    i0 = idx.long()
    frac = idx - i0.float()
    shifted = torch.gather(frames, 1, i0) * (1.0 - frac) + torch.gather(frames, 1, i0 + 1) * frac

    win = torch.hann_window(frame_len, device=device).unsqueeze(0)
    shifted_w = shifted * win

    # Overlap-Add auf der GPU via scatter_add_
    total_len = sig.shape[0]
    out = torch.zeros(total_len, dtype=torch.float32, device=device)
    w_acc = torch.zeros(total_len, dtype=torch.float32, device=device)
    offsets = (torch.arange(n_frames, device=device) * hop).unsqueeze(1) + torch.arange(frame_len, device=device).unsqueeze(0)
    out.scatter_add_(0, offsets.reshape(-1), shifted_w.reshape(-1))
    w_acc.scatter_add_(0, offsets.reshape(-1), win.expand(n_frames, -1).reshape(-1))
    out = out / torch.clamp(w_acc, min=1e-6)
    return out[pad : pad + n]


def _gpu_compressor(x, sr: int, strength: float):
    """GPU-Dynamikkompressor via avg_pool1d RMS-Hüllkurve."""
    import torch

    if strength <= 0.02:
        return x
    win = max(32, int(sr * 0.02))
    if win % 2 == 0:
        win += 1
    sq = (x * x).unsqueeze(0).unsqueeze(0)
    env = torch.sqrt(torch.nn.functional.avg_pool1d(sq, kernel_size=win, stride=1, padding=win // 2).squeeze(0).squeeze(0) + 1e-10)
    env = env[: x.shape[0]]
    env_db = 20.0 * torch.log10(env + 1e-7)
    thresh_db = -14.0 - 8.0 * strength
    ratio = 1.5 + 3.5 * strength
    over = torch.clamp(env_db - thresh_db, min=0.0)
    gain_db = -over * (1.0 - 1.0 / ratio)
    makeup_db = 2.0 * strength
    gain = torch.pow(10.0, (gain_db + makeup_db) / 20.0)
    return x * gain


def _gpu_stereo_doubler(mono, sr: int, amount: float):
    """Studio-Micro-Shift Stereo-Doubler (Links +11 ms / Rechts +19 ms + sanfter Chorus-LFO, Highpass auf Side)."""
    import torch

    amount = float(np.clip(amount, 0.0, 1.0))
    if amount <= 0.02 or mono.shape[0] < 1024:
        return torch.stack([mono, mono], dim=1)
    n = mono.shape[0]
    device = mono.device
    # Hochpass > 280 Hz für den Doubler-Anteil, damit Grundton/Mitte stabil und druckvoll bleiben
    n_fft = 1 << int(math.ceil(math.log2(max(n, 2048))))
    freqs = torch.fft.rfftfreq(n_fft, d=1.0 / sr, device=device)
    hp = torch.clamp((freqs - 220.0) / 140.0, 0.0, 1.0)
    side_src = torch.fft.irfft(torch.fft.rfft(mono, n=n_fft) * hp, n=n_fft)[:n]

    t = torch.arange(n, dtype=torch.float32, device=device)
    mod_l = (0.011 * sr) + (0.0018 * sr) * torch.sin(2.0 * math.pi * 0.55 * (t / sr))
    mod_r = (0.018 * sr) + (0.0021 * sr) * torch.cos(2.0 * math.pi * 0.68 * (t / sr))

    def _frac_delay(sig, d):
        pos = torch.clamp(t - d, 0.0, float(n - 2))
        i0 = pos.long()
        frac = pos - i0.float()
        return sig[i0] * (1.0 - frac) + sig[i0 + 1] * frac

    dbl_l = _frac_delay(side_src, mod_l)
    dbl_r = _frac_delay(side_src, mod_r)
    wet = amount * 0.34
    left = mono + dbl_l * wet - dbl_r * (wet * 0.18)
    right = mono + dbl_r * wet - dbl_l * (wet * 0.18)
    return torch.stack([left, right], dim=1)


def _gpu_sidechain_duck_mask(mono, sr: int, sidechain_amt: float):
    """Berechnet eine weiche Ducking-Kurve (0.35..1.0): beim Singen leiser, in Wortpausen voll offen."""
    import torch

    amt = float(np.clip(sidechain_amt, 0.0, 1.0))
    if amt <= 0.02:
        return None
    win = max(64, int(sr * 0.08))
    if win % 2 == 0:
        win += 1
    env = torch.sqrt(
        torch.nn.functional.avg_pool1d((mono * mono).unsqueeze(0).unsqueeze(0), kernel_size=win, stride=1, padding=win // 2)
        .squeeze(0).squeeze(0) + 1e-12
    )[: mono.shape[0]]
    ref = float(torch.quantile(env[:: max(1, mono.shape[0] // 8000)], 0.85).item()) + 1e-6
    act = torch.clamp(env / (ref * 0.75), 0.0, 1.0)
    # Bis zu 65% Ducking des Wet-Anteils während aktivem Gesang
    return 1.0 - act * (0.65 * amt)


def _gpu_stereo_echo(
    stereo,
    sr: int,
    bpm: float,
    amount: float,
    delay_ms: float | None = None,
    feedback: float = 0.28,
    duck_mask=None,
):
    """GPU-Stereo-Ping-Pong-Echo (exakte Delay-Zeit oder BPM-synchron) mit optionalem Sidechain-Ducking."""
    import torch

    if amount <= 0.02:
        return stereo
    if delay_ms and delay_ms >= 40.0:
        d_l = max(1, int(float(delay_ms) * 0.001 * sr))
        d_r = max(1, int(float(delay_ms) * 1.5 * 0.001 * sr))
    else:
        beat_sec = 60.0 / max(60.0, min(200.0, float(bpm or 120.0)))
        d_l = max(1, int(beat_sec * 0.5 * sr))   # Achtel
        d_r = max(1, int(beat_sec * 0.75 * sr))  # Punktierte Achtel
    n = stereo.shape[0]
    src_l = stereo[:, 0]
    src_r = stereo[:, 1]
    wet_l = torch.zeros_like(src_l)
    wet_r = torch.zeros_like(src_r)
    wet = float(np.clip(amount, 0.0, 1.0)) * 0.45
    fb = float(np.clip(feedback, 0.08, 0.65))
    for tap in range(1, 6):
        decay = wet * ((fb * 1.8) ** (tap - 1))
        if decay < 0.008:
            break
        off_l = d_l * tap
        off_r = d_r * tap
        if off_l < n:
            wet_l[off_l:] = wet_l[off_l:] + src_l[: n - off_l] * decay
        if off_r < n:
            wet_r[off_r:] = wet_r[off_r:] + src_r[: n - off_r] * decay
    if duck_mask is not None:
        wet_l = wet_l * duck_mask
        wet_r = wet_r * duck_mask
    return torch.stack([src_l + wet_l, src_r + wet_r], dim=1)


def _gpu_convolution_reverb(stereo, sr: int, amount: float, decay_sec: float | None = None, duck_mask=None):
    """GPU-FFT-Faltungshall (Studio-Plate-IR mit einstellbarer Hall-Länge & Sidechain-Ducking)."""
    import torch

    if amount <= 0.02:
        return stereo
    wet = float(np.clip(amount, 0.0, 1.0)) * 0.38
    dec_s = float(np.clip(decay_sec, 0.3, 3.8)) if decay_sec and decay_sec > 0.2 else (0.9 + 1.1 * amount)
    ir_len = int(sr * dec_s)
    t = torch.linspace(0.0, ir_len / sr, ir_len, device=stereo.device)
    g = torch.Generator(device=stereo.device)
    g.manual_seed(42)
    noise_l = torch.randn(ir_len, generator=g, device=stereo.device)
    noise_r = torch.randn(ir_len, generator=g, device=stereo.device)
    decay = torch.exp(-t * (6.2 / max(dec_s, 0.3)))
    # Pre-Delay 22ms für klare Sprachverständlichkeit vor der Hallfahne
    pre = min(ir_len // 4, int(sr * 0.022))
    ir_l = noise_l * decay
    ir_r = noise_r * decay
    ir_l[:pre] = 0.0
    ir_r[:pre] = 0.0
    ir_l = ir_l / (torch.sqrt(torch.sum(ir_l * ir_l)) + 1e-8)
    ir_r = ir_r / (torch.sqrt(torch.sum(ir_r * ir_r)) + 1e-8)

    n = stereo.shape[0]
    n_fft = 1 << int(math.ceil(math.log2(n + ir_len)))
    rev_l = torch.fft.irfft(torch.fft.rfft(stereo[:, 0], n=n_fft) * torch.fft.rfft(ir_l, n=n_fft), n=n_fft)[:n]
    rev_r = torch.fft.irfft(torch.fft.rfft(stereo[:, 1], n=n_fft) * torch.fft.rfft(ir_r, n=n_fft), n=n_fft)[:n]
    if duck_mask is not None:
        rev_l = rev_l * duck_mask
        rev_r = rev_r * duck_mask
    return torch.stack([stereo[:, 0] + rev_l * wet, stereo[:, 1] + rev_r * wet], dim=1)


def process_vocal_fx_tensor(vocal_stereo: np.ndarray, cfg: dict) -> np.ndarray:
    import torch

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    sr = int(cfg.get("sr", 44100))
    mono_np = vocal_stereo.mean(axis=1).astype(np.float32) if vocal_stereo.ndim == 2 else vocal_stereo.astype(np.float32)
    x = torch.from_numpy(mono_np).to(device)

    with torch.inference_mode():
        # 1) Adaptives Noise-Gate (Pausen & Raumrauschen säubern)
        x = _gpu_noise_gate(x, sr, float(cfg.get("noise_gate", 0.0)))
        # 2) Skalen-Auto-Tune + optionaler Pitch-Shift
        x = _gpu_autotune(
            x, sr,
            int(cfg.get("root_idx", 0)),
            str(cfg.get("mode", "minor")),
            float(cfg.get("autotune", 0.0)),
            float(cfg.get("pitch_shift_semitones", 0.0)),
        )
        # 3) Spektral-EQ (Anti-Mulm, Präsenz, Air) + Dynamischer De-Esser
        x = _gpu_spectral_eq(
            x, sr,
            str(cfg.get("eq_preset", "warm")),
            float(cfg.get("deesser", 0.35)),
            list(cfg.get("target_envelope") or []),
            eq_presence_db=cfg.get("eq_presence_db"),
            eq_air_db=cfg.get("eq_air_db"),
            mud_cut_db=float(cfg.get("mud_cut_db", 0.0)),
        )
        # 4) Automatischer Vocal Rider (Strophe ↔ Refrain ausgleichen)
        x = _gpu_vocal_rider(x, sr, float(cfg.get("vocal_rider", 0.0)))
        # 5) Studio-Kompressor
        x = _gpu_compressor(x, sr, float(cfg.get("compressor", 0.5)))
        # 6) Subtile Analog-/Röhren-Sättigung
        x = _gpu_warmth_saturation(x, float(cfg.get("warmth", 0.0)))
        # Sidechain-Envelope für klares Echo/Hall-Ducking aus der trockenen, komprimierten Stimme
        duck_mask = _gpu_sidechain_duck_mask(x, sr, float(cfg.get("fx_sidechain", 0.0)))
        # 7) Stereo-Doubler (Breite & Glanz)
        stereo = _gpu_stereo_doubler(x, sr, float(cfg.get("doubler", 0.0)))
        # 8) Tempo-/ms-genaues Stereo-Echo mit Sidechain-Ducking
        stereo = _gpu_stereo_echo(
            stereo, sr,
            float(cfg.get("bpm", 120.0)),
            float(cfg.get("echo", 0.0)),
            delay_ms=cfg.get("echo_delay_ms"),
            feedback=float(cfg.get("echo_feedback", 0.28)),
            duck_mask=duck_mask,
        )
        # 9) Studio-Faltungshall mit exakter Hall-Länge & Sidechain-Ducking
        stereo = _gpu_convolution_reverb(
            stereo, sr,
            float(cfg.get("reverb", 0.0)),
            decay_sec=cfg.get("reverb_decay"),
            duck_mask=duck_mask,
        )
        # 10) Soft-Limiter
        stereo = torch.tanh(stereo * 1.05) / math.tanh(1.05)
        peak = float(torch.max(torch.abs(stereo)).item())
        if peak > 0.95:
            stereo = stereo * (0.95 / peak)
        result = stereo.detach().cpu().numpy().astype(np.float32)

    if device.type == "cuda":
        torch.cuda.empty_cache()
    return result


def process_mastering_tensor(mix_stereo: np.ndarray, cfg: dict) -> np.ndarray:
    import torch

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    sr = int(cfg.get("sr", 44100))
    arr = mix_stereo.astype(np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    st = torch.from_numpy(arr).to(device)

    with torch.inference_mode():
        n = st.shape[0]
        n_fft = 1 << int(math.ceil(math.log2(max(n, 2048))))
        freqs = torch.fft.rfftfreq(n_fft, d=1.0 / sr, device=device)
        log_f = torch.log2(torch.clamp(freqs, min=20.0))

        warmth = float(cfg.get("warmth", 0.15))
        air = float(cfg.get("air", 0.2))
        gain_db = (
            (warmth * 2.5) * torch.exp(-0.5 * ((log_f - math.log2(95.0)) / 0.9) ** 2)
            + (air * 2.5) * torch.exp(-0.5 * ((log_f - math.log2(10500.0)) / 1.0) ** 2)
        )
        gain_db = torch.where(freqs < 28.0, torch.full_like(freqs, -24.0), gain_db)
        lin = torch.pow(10.0, gain_db / 20.0)

        l_out = torch.fft.irfft(torch.fft.rfft(st[:, 0], n=n_fft) * lin, n=n_fft)[:n]
        r_out = torch.fft.irfft(torch.fft.rfft(st[:, 1], n=n_fft) * lin, n=n_fft)[:n]

        # Mid/Side Stereo-Breite
        width = float(np.clip(cfg.get("stereo_width", 1.08), 0.7, 1.4))
        mid = 0.5 * (l_out + r_out)
        side = 0.5 * (l_out - r_out) * width
        st = torch.stack([mid + side, mid - side], dim=1)

        # LUFS-Annäherung & True-Peak-Limiter
        rms = float(torch.sqrt(torch.mean(st * st) + 1e-12).item())
        cur_db = 20.0 * math.log10(max(rms, 1e-7))
        target_db = float(cfg.get("target_lufs", -14.0))
        makeup = float(np.clip(target_db - cur_db, -12.0, 12.0))
        st = st * (10.0 ** (makeup / 20.0))
        st = torch.tanh(st * 0.98) / math.tanh(0.98)
        peak = float(torch.max(torch.abs(st)).item())
        if peak > 0.96:
            st = st * (0.96 / peak)
        result = st.detach().cpu().numpy().astype(np.float32)

    if device.type == "cuda":
        torch.cuda.empty_cache()
    return result


def main() -> None:
    if len(sys.argv) < 4:
        raise SystemExit("Usage: gpu_dsp_worker.py <in.wav> <out.wav> <cfg.json>")
    inp = Path(sys.argv[1])
    outp = Path(sys.argv[2])
    cfg = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
    stereo, sr = _read_wav(inp)
    cfg.setdefault("sr", sr)
    op = cfg.get("op", "vocal_fx")
    if op == "mastering":
        res = process_mastering_tensor(stereo, cfg)
    else:
        res = process_vocal_fx_tensor(stereo, cfg)
    _write_wav(outp, res, sr)


if __name__ == "__main__":
    main()
