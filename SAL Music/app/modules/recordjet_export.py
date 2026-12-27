"""recordJet distribution preflight check and in-memory ZIP export for SAL Music."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import Response
from PIL import Image


def safe_filename(value: str, fallback: str = "file", max_len: int = 80) -> str:
    norm = unicodedata.normalize("NFKD", str(value or ""))
    replacements = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
    raw = str(value or "")
    for k, v in replacements.items():
        raw = raw.replace(k, v)
    ascii_val = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_val).strip("._-")
    return (cleaned[:max_len] or fallback)


def _resolve_cover_path(album: Any, tracks: List[Any], audio_dir: Path) -> Optional[Path]:
    candidates: List[str] = []
    if getattr(album, "cover_filename", None):
        candidates.append(str(album.cover_filename))
    for tr in tracks:
        if getattr(tr, "cover_filename", None):
            candidates.append(str(tr.cover_filename))
    for name in candidates:
        p = audio_dir / Path(name).name
        if p.is_file():
            return p
    return None


def _release_type_label(raw: str) -> str:
    val = (raw or "album").strip().lower()
    if val == "single":
        return "Single"
    if val == "ep":
        return "EP"
    return "Album"


def preflight_recordjet_release(
    album: Any,
    artist: Optional[Any],
    tracks: List[Any],
    audio_dir: Path,
    track_audio_path_fn: Callable[[Any], Path],
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    cover_path = _resolve_cover_path(album, tracks, audio_dir)
    cover_info = "Kein Cover vorhanden"
    if cover_path is None:
        errors.append("Cover fehlt (erforderlich: quadratisch, mind. 3000×3000 px, RGB).")
    else:
        try:
            with Image.open(cover_path) as im:
                w, h = im.size
                mode = im.mode
                fmt = (im.format or cover_path.suffix.lstrip(".")).upper()
                cover_info = f"{w}×{h} px · {mode} · {fmt}"
                if w != h:
                    errors.append(f"Cover ist nicht quadratisch ({w}×{h} px).")
                if w < 3000 or h < 3000:
                    warnings.append(f"Cover-Auflösung unter 3000×3000 px ({w}×{h} px – recordJet empfiehlt mind. 3000×3000 px).")
                if mode != "RGB":
                    warnings.append(f"Cover-Farbraum ist {mode} statt RGB (recordJet benötigt RGB).")
        except Exception as exc:
            errors.append(f"Cover konnte nicht gelesen werden: {exc}")

    if not tracks:
        errors.append("Keine Tracks im Release vorhanden.")

    # Release & Artist metadata checks
    if artist is None:
        errors.append("Kein Hauptkünstler zugeordnet.")
    else:
        if not (getattr(artist, "real_name", "") or "").strip():
            warnings.append("Künstler: Bürgerlicher Name (real_name) fehlt (für Credits/Rechte).")
        if not (getattr(artist, "country", "") or "").strip():
            warnings.append("Künstler: Land (country) fehlt.")

    if not (album.release_date or "").strip():
        warnings.append("Release: Veröffentlichungsdatum fehlt.")
    effective_genre = (getattr(album, "primary_genre", "") or "").strip() or next(
        ((t.genre or "").strip() for t in tracks if (t.genre or "").strip()), ""
    )
    if not effective_genre:
        warnings.append("Release: Haupt-Genre (primary_genre) fehlt.")
    if not (getattr(album, "c_line", "") or "").strip():
        warnings.append("Release: © C-Line (Jahr + Inhaber) fehlt.")
    if not (getattr(album, "p_line", "") or "").strip():
        warnings.append("Release: ℗ P-Line (Jahr + Inhaber) fehlt.")

    missing_audio = 0
    non_lossless = 0
    missing_credits = 0
    for idx, tr in enumerate(tracks, start=1):
        try:
            ap = track_audio_path_fn(tr)
        except Exception:
            ap = None
        if ap is None or not ap.is_file():
            missing_audio += 1
            errors.append(f"Track {idx} („{tr.title}“): Audio-Datei nicht gefunden.")
        else:
            if ap.suffix.lower() not in {".wav", ".flac"}:
                non_lossless += 1
        if not (getattr(tr, "composers", "") or "").strip():
            missing_credits += 1
        elif not getattr(tr, "is_instrumental", False) and not (getattr(tr, "lyricists", "") or "").strip():
            missing_credits += 1

    if non_lossless:
        warnings.append(
            f"{non_lossless} Track(s) liegen nicht als WAV/FLAC vor (recordJet benötigt verlustfreie WAV-Dateien)."
        )
    if missing_credits:
        warnings.append(
            f"Bei {missing_credits} Track(s) fehlen Komponist/Texter (bürgerliche Namen)."
        )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "cover_path": cover_path,
        "cover_info": cover_info,
        "track_count": len(tracks),
        "missing_audio": missing_audio,
    }


def build_recordjet_zip_bytes(
    album: Any,
    artist: Optional[Any],
    tracks: List[Any],
    audio_dir: Path,
    track_audio_path_fn: Callable[[Any], Path],
    strip_lrc_fn: Callable[[Any], str],
) -> Tuple[bytes, str, Dict[str, Any]]:
    preflight = preflight_recordjet_release(album, artist, tracks, audio_dir, track_audio_path_fn)
    artist_name = artist.name if artist else "Unbekannt"
    label_name = (
        (getattr(album, "label_name", "") or "").strip()
        or (artist.label.name if artist and getattr(artist, "label", None) else "")
        or "Eigenvertrieb"
    )
    primary_genre = (getattr(album, "primary_genre", "") or "").strip() or next(
        ((t.genre or "").strip() for t in tracks if (t.genre or "").strip()), ""
    )
    rel_type = _release_type_label(album.release_type)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Cover
        cover_path: Optional[Path] = preflight.get("cover_path")
        cover_zip_name = ""
        if cover_path and cover_path.is_file():
            ext = cover_path.suffix.lower() or ".jpg"
            cover_zip_name = f"cover{ext}"
            zf.writestr(cover_zip_name, cover_path.read_bytes())

        # 2. CSV Metadata & Track Audio + Lyrics
        csv_io = io.StringIO()
        writer = csv.writer(csv_io, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(
            [
                "disc_number",
                "track_number",
                "title",
                "version",
                "artist_name",
                "featuring_artists",
                "isrc",
                "explicit_content",
                "is_instrumental",
                "language",
                "preview_start_sec",
                "composers",
                "lyricists",
                "ai_used",
                "genre",
                "audio_file",
                "lyrics_file",
            ]
        )

        checklist_lines: List[str] = [
            "====================================================================",
            "  RECORDJET DISTRIBUTION CHECKLISTE (Copy-Paste Vorlage)",
            "====================================================================",
            "",
            "--- PREFLIGHT-STATUS ---",
            f"Status: {'BEREIT (keine kritischen Fehler)' if preflight['ok'] else 'ACHTUNG – KRITISCHE FEHLER VORHANDEN'}",
            f"Cover:  {preflight['cover_info']} ({cover_zip_name or 'FEHLT'})",
        ]
        if preflight["errors"]:
            checklist_lines.append("FEHLER:")
            for err in preflight["errors"]:
                checklist_lines.append(f"  [!] {err}")
        if preflight["warnings"]:
            checklist_lines.append("HINWEISE / WARNUNGEN:")
            for w in preflight["warnings"]:
                checklist_lines.append(f"  [-] {w}")

        checklist_lines.extend(
            [
                "",
                "--- KÜNSTLER (ARTIST) ---",
                f"Künstlername:          {artist_name}",
                f"Bürgerlicher Name:     {(getattr(artist, 'real_name', '') or '') if artist else ''}",
                f"Land:                  {(getattr(artist, 'country', 'DE') or 'DE') if artist else 'DE'}",
                f"Spotify URI:           {(getattr(artist, 'spotify_uri', '') or '') if artist else ''}",
                f"Apple Music Artist ID: {(getattr(artist, 'apple_artist_id', '') or '') if artist else ''}",
                "",
                "--- RELEASE (ALBUM / EP / SINGLE) ---",
                f"Release-Typ:           {rel_type}",
                f"Titel:                 {album.title}",
                f"Version:               {getattr(album, 'version', '') or ''}",
                f"VÖ-Datum:              {album.release_date or ''}",
                f"Ursprüngliches VÖ:     {getattr(album, 'original_release_date', '') or ''}",
                f"UPC / EAN:             {getattr(album, 'upc_ean', '') or '(von recordJet generieren lassen)'}",
                f"Label:                 {label_name}",
                f"© C-Line:              {getattr(album, 'c_line', '') or ''}",
                f"℗ P-Line:              {getattr(album, 'p_line', '') or ''}",
                f"Haupt-Genre:           {primary_genre}",
                f"Neben-Genre:           {getattr(album, 'secondary_genre', '') or ''}",
                f"Sprache:               {getattr(album, 'language', 'Deutsch') or 'Deutsch'}",
                "",
                "--- TRACKLISTE ---",
            ]
        )

        for idx, tr in enumerate(tracks, start=1):
            t_num = int(getattr(tr, "track_number", 0) or 0) or idx
            d_num = int(getattr(tr, "disc_number", 1) or 1)
            safe_title = safe_filename(tr.title, fallback=f"track_{t_num:02d}")
            num_prefix = f"{t_num:02d}"

            # Audio
            audio_zip_name = ""
            try:
                ap = track_audio_path_fn(tr)
            except Exception:
                ap = None
            if ap and ap.is_file():
                a_ext = ap.suffix.lower() or ".wav"
                audio_zip_name = f"audio/{num_prefix}_{safe_title}{a_ext}"
                zf.write(ap, arcname=audio_zip_name)

            # Lyrics
            plain_lyrics = strip_lrc_fn(tr.lyrics or tr.lyrics_synced or "").strip()
            lyrics_zip_name = ""
            if plain_lyrics:
                lyrics_zip_name = f"lyrics/{num_prefix}_{safe_title}.txt"
                zf.writestr(lyrics_zip_name, plain_lyrics.encode("utf-8"))

            t_artist = tr.artist.name if getattr(tr, "artist", None) else artist_name
            t_ver = getattr(tr, "version", "") or ""
            t_isrc = getattr(tr, "isrc", "") or ""
            t_exp = bool(getattr(tr, "explicit_content", False))
            t_inst = bool(getattr(tr, "is_instrumental", False))
            t_lang = getattr(tr, "language", "") or getattr(album, "language", "Deutsch") or "Deutsch"
            t_prev = int(getattr(tr, "preview_start_sec", 0) or 0)
            t_comp = (getattr(tr, "composers", "") or "").strip() or (
                (getattr(artist, "real_name", "") or "").strip() if artist else ""
            )
            t_lyr = (getattr(tr, "lyricists", "") or "").strip() or (
                "" if t_inst else ((getattr(artist, "real_name", "") or "").strip() if artist else "")
            )
            t_feat = (getattr(tr, "featuring_artists", "") or "").strip()
            t_ai = bool(getattr(tr, "ai_used", False))
            t_genre = (tr.genre or "").strip() or primary_genre

            writer.writerow(
                [
                    d_num,
                    t_num,
                    tr.title,
                    t_ver,
                    t_artist,
                    t_feat,
                    t_isrc,
                    "Ja" if t_exp else "Nein",
                    "Ja" if t_inst else "Nein",
                    t_lang,
                    t_prev,
                    t_comp,
                    t_lyr,
                    "Ja" if t_ai else "Nein",
                    t_genre,
                    audio_zip_name or "FEHLT",
                    lyrics_zip_name,
                ]
            )

            checklist_lines.extend(
                [
                    f"Track {d_num}.{num_prefix}: {tr.title}" + (f" ({t_ver})" if t_ver else ""),
                    f"  Artist:        {t_artist}" + (f" feat. {t_feat}" if t_feat else ""),
                    f"  ISRC:          {t_isrc or '(von recordJet generieren lassen)'}",
                    f"  Sprache:       {t_lang} | Explicit: {'Ja' if t_exp else 'Nein'} | Instrumental: {'Ja' if t_inst else 'Nein'} | KI: {'Ja' if t_ai else 'Nein'}",
                    f"  Hörprobe ab:   {t_prev} Sek.",
                    f"  Komponist(en): {t_comp or 'FEHLT'}",
                    f"  Texter:        {t_lyr or ('(Instrumental)' if t_inst else 'FEHLT')}",
                    f"  Audio-Datei:   {audio_zip_name or 'FEHLT'}",
                    f"  Songtext:      {lyrics_zip_name or '(kein Songtext hinterlegt)'}",
                    "",
                ]
            )

        zf.writestr("00_recordjet_checklist.txt", "\n".join(checklist_lines).encode("utf-8"))
        zf.writestr("00_metadata.csv", csv_io.getvalue().encode("utf-8-sig"))

    zip_filename = f"recordjet_{safe_filename(artist_name, 'artist', 40)}_{safe_filename(album.title, 'release', 50)}.zip"
    return buf.getvalue(), zip_filename, preflight


def install_recordjet_routes(
    app: Any,
    session_local: Callable[[], Any],
    require_admin_fn: Callable[[Request, Any], Any],
    audio_dir: Path,
    track_audio_path_fn: Callable[[Any], Path],
    strip_lrc_fn: Callable[[Any], str],
) -> None:
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload
    from app.models import Album, Artist, Track
    @app.get("/admin/releases/{release_id}/export-recordjet")
    def export_recordjet_zip(release_id: int, request: Request):
        with session_local() as db:
            require_admin_fn(request, db)
            album = db.get(Album, release_id)
            if album is None:
                raise HTTPException(status_code=404, detail="Release nicht gefunden.")
            artist = db.scalar(
                select(Artist).options(joinedload(Artist.label)).where(Artist.id == album.artist_id)
            )
            tracks = db.scalars(
                select(Track)
                .where(Track.album_id == album.id, Track.is_technical.is_(False))
                .options(joinedload(Track.artist))
                .order_by(Track.disc_number, Track.track_number, Track.sort_order, Track.id)
            ).all()
            zip_bytes, zip_name, _ = build_recordjet_zip_bytes(
                album=album,
                artist=artist,
                tracks=list(tracks),
                audio_dir=audio_dir,
                track_audio_path_fn=track_audio_path_fn,
                strip_lrc_fn=strip_lrc_fn,
            )
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{zip_name}"',
                "Cache-Control": "private, no-store",
            },
        )
