"""SAL Movies – Serien, Staffeln & Folgen (Datenmodell, Admin-Verwaltung & öffentliche Katalog-Ansicht)."""
from __future__ import annotations

import secrets
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import quote

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse


def ensure_series_tables(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_movie_series (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            genre TEXT NOT NULL DEFAULT '',
            release_year TEXT NOT NULL DEFAULT '',
            poster TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL DEFAULT 'public',
            channel_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    try:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(sal_movie_series)").fetchall()}
        if "channel_id" not in cols:
            db.execute("ALTER TABLE sal_movie_series ADD COLUMN channel_id INTEGER")
    except Exception:
        pass
    try:
        ch_cols = {r["name"] for r in db.execute("PRAGMA table_info(channels)").fetchall()}
        if "sal_movies_enabled" not in ch_cols:
            db.execute("ALTER TABLE channels ADD COLUMN sal_movies_enabled INTEGER NOT NULL DEFAULT 0")
    except Exception:
        pass
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_movie_seasons (
            id INTEGER PRIMARY KEY,
            series_id INTEGER NOT NULL REFERENCES sal_movie_series(id) ON DELETE CASCADE,
            season_number INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_movie_episodes (
            id INTEGER PRIMARY KEY,
            season_id INTEGER NOT NULL REFERENCES sal_movie_seasons(id) ON DELETE CASCADE,
            video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
            episode_number INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL DEFAULT ''
        )
        """
    )


def load_series_catalog(db, public_only: bool = True) -> List[Dict[str, Any]]:
    ensure_series_tables(db)
    where = "WHERE s.visibility='public'" if public_only else ""
    series_rows = db.execute(
        f"""SELECT s.*, c.title AS channel_title, c.name AS channel_name
            FROM sal_movie_series s
            LEFT JOIN channels c ON c.id = s.channel_id
            {where}
            ORDER BY s.created_at DESC, s.id DESC"""
    ).fetchall()
    result: List[Dict[str, Any]] = []
    for sr in series_rows:
        sid = int(sr["id"])
        seasons = db.execute(
            "SELECT * FROM sal_movie_seasons WHERE series_id=? ORDER BY season_number ASC, id ASC",
            (sid,),
        ).fetchall()
        season_list: List[Dict[str, Any]] = []
        total_eps = 0
        for sn in seasons:
            ep_where = "AND v.visibility='public'" if public_only else ""
            eps = db.execute(
                f"""SELECT e.id, e.episode_number, e.title AS ep_title, e.video_id,
                           v.title AS video_title, v.description AS video_desc, v.thumbnail, v.visibility,
                           (SELECT count(*) FROM video_views vv WHERE vv.video_id=v.id) + COALESCE(v.view_boost,0) AS view_count
                    FROM sal_movie_episodes e
                    JOIN videos v ON v.id = e.video_id
                    WHERE e.season_id = ? {ep_where}
                    ORDER BY e.episode_number ASC, e.id ASC""",
                (int(sn["id"]),),
            ).fetchall()
            ep_items = [dict(ep) for ep in eps]
            total_eps += len(ep_items)
            season_list.append({
                "id": int(sn["id"]),
                "season_number": int(sn["season_number"]),
                "title": sn["title"] or f"Staffel {sn['season_number']}",
                "episodes": ep_items,
            })
        item = dict(sr)
        item["seasons"] = season_list
        item["episode_count"] = total_eps
        result.append(item)
    return result


def render_public_series_tab(db, prefix: str, has_vip_access: bool, q: str = "", genre: str = "", channel: str = "", show_private: bool = False, form_action: str = "", hide_channel_filter: bool = False) -> str:
    series_all = load_series_catalog(db, public_only=not show_private)
    genres = sorted({(s["genre"] or "").strip() for s in series_all if (s["genre"] or "").strip()})
    ch_choices = sorted({(int(s["channel_id"]), s["channel_title"]) for s in series_all if s.get("channel_id") and s.get("channel_title")}, key=lambda x: x[1].lower())
    q_low = q.strip().casefold()
    g_clean = genre.strip()
    ch_clean = str(channel or "").strip()
    filtered = [
        s for s in series_all
        if (not g_clean or (s["genre"] or "").strip() == g_clean)
        and (not ch_clean or str(s.get("channel_id") or "") == ch_clean)
        and (
            not q_low
            or q_low in s["title"].casefold()
            or q_low in (s["description"] or "").casefold()
            or q_low in (s.get("channel_title") or "").casefold()
            or any(
                q_low in ((ep.get("ep_title") or ep.get("video_title") or "").casefold())
                for sn in s["seasons"]
                for ep in sn["episodes"]
            )
        )
    ]

    genre_opts = '<option value="">Alle Genres</option>' + "".join(
        f'<option value="{escape(g, quote=True)}" {"selected" if g == g_clean else ""}>{escape(g)}</option>' for g in genres
    )
    ch_opts = '<option value="">Alle Kanäle</option>' + "".join(
        f'<option value="{cid}" {"selected" if str(cid) == ch_clean else ""}>📺 {escape(ctitle)}</option>' for cid, ctitle in ch_choices
    )
    cards: List[str] = []
    for s in filtered:
        poster = (
            f'<img src="{prefix}/movies/series/{s["id"]}/poster" alt="" style="width:220px;max-width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:12px;background:#0f172a;flex:none">'
            if s.get("poster")
            else '<div style="width:220px;max-width:100%;aspect-ratio:16/9;border-radius:12px;background:#1e293b;display:grid;place-items:center;font-size:38px;color:#fff;flex:none">📺</div>'
        )
        ch_meta = (
            f' · Kanal: <a href="{prefix}/@{quote(s["channel_name"])}">{escape(s["channel_title"])}</a>'
            if s.get("channel_title") and s.get("channel_name")
            else ""
        )
        meta = " · ".join(x for x in [s.get("genre"), s.get("release_year"), f"{len(s['seasons'])} Staffel(n)", f"{s['episode_count']} Folge(n)"] if x)
        season_blocks = []
        for idx, sn in enumerate(s["seasons"]):
            ep_rows = []
            for ep in sn["episodes"]:
                ep_name = (ep.get("ep_title") or ep.get("video_title") or "Folge").strip()
                ep_thumb = (
                    f'<img src="{prefix}/api/videos/{quote(ep["video_id"])}/thumbnail" alt="" style="width:120px;aspect-ratio:16/9;object-fit:cover;border-radius:8px;background:#0f172a;flex:none">'
                    if ep.get("thumbnail")
                    else '<div style="width:120px;aspect-ratio:16/9;border-radius:8px;background:#1e293b;display:grid;place-items:center;color:#fff;flex:none">▶</div>'
                )
                act = (
                    f'<a class="button" href="{prefix}/watch/{quote(ep["video_id"])}" style="white-space:nowrap">▶ Folge abspielen</a>'
                    if has_vip_access
                    else f'<a class="button" href="{prefix}/memberships" style="white-space:nowrap">🔒 VIP</a>'
                )
                ep_rows.append(
                    f'<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:10px;border:1px solid #33415533;border-radius:10px;background:rgba(15,23,42,.06)">'
                    f'{ep_thumb}'
                    f'<div style="flex:1;min-width:180px">'
                    f'<strong>Folge {ep["episode_number"]}: {escape(ep_name)}</strong>'
                    f'<small style="display:block;color:#64748b;margin-top:2px">{escape((ep.get("video_desc") or "")[:140])}</small>'
                    f'</div>{act}</div>'
                )
            season_blocks.append(
                f'<details {"open" if idx == 0 else ""} style="border:1px solid #cbd5e155;border-radius:12px;padding:10px 14px;margin-top:10px">'
                f'<summary style="cursor:pointer;font-weight:700;font-size:15px">📂 {escape(sn["title"])} ({len(sn["episodes"])} Folgen)</summary>'
                f'<div style="display:grid;gap:8px;margin-top:10px">{"".join(ep_rows) or "<p style=margin:0;color:#64748b>Noch keine Folgen in dieser Staffel.</p>"}</div>'
                f'</details>'
            )
        cards.append(
            f'<article class="card" style="display:grid;gap:12px">'
            f'<div style="display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start">'
            f'{poster}'
            f'<div style="flex:1;min-width:220px">'
            f'<h3 style="margin:0 0 4px;font-size:21px">{escape(s["title"])}</h3>'
            f'<small style="display:block;color:#64748b;margin-bottom:8px">{escape(meta)}{ch_meta}</small>'
            f'<p style="margin:0;white-space:pre-wrap">{escape(s.get("description") or "")}</p>'
            f'</div></div>'
            f'<div>{"".join(season_blocks) or "<p style=color:#64748b>Noch keine Staffeln angelegt.</p>"}</div>'
            f'</article>'
        )

    action_url = form_action or f"{prefix}/movies"
    hidden_tab = '<input type="hidden" name="view" value="series">' if form_action else '<input type="hidden" name="tab" value="series">'
    ch_select = "" if hide_channel_filter else f'<select name="channel">{ch_opts}</select>'
    return f"""
    <form method="get" action="{action_url}" style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px">
        {hidden_tab}
        <input type="search" name="q" value="{escape(q, quote=True)}" placeholder="Serie oder Folge suchen …" style="max-width:300px">
        <select name="genre">{genre_opts}</select>
        {ch_select}
        <button type="submit">Filtern</button>
    </form>
    <div style="display:grid;gap:16px">
        {"".join(cards) or '<section class="card"><p>Noch keine Serien für diesen Bereich veröffentlicht.</p></section>'}
    </div>
    """


def render_admin_series_panel(db, prefix: str) -> str:
    ensure_series_tables(db)
    series_list = load_series_catalog(db, public_only=False)
    # Alle Filme/Videos, die als Folge zugeordnet werden können (bevorzugt is_movie=1)
    available_videos = db.execute(
        "SELECT id, title, is_movie, visibility FROM videos ORDER BY is_movie DESC, created_at DESC LIMIT 300"
    ).fetchall()
    vid_opts = "".join(
        f'<option value="{escape(v["id"], quote=True)}">{"🎬 " if v["is_movie"] else ""}{escape(v["title"])} ({v["visibility"]})</option>'
        for v in available_videos
    )

    all_channels = db.execute("SELECT id, title, name FROM channels ORDER BY LOWER(title), id").fetchall()
    create_ch_opts = '<option value="0">🎬 SAL Movies (Standardkanal)</option>' + "".join(
        f'<option value="{ch["id"]}">{escape(ch["title"])} (@{escape(ch["name"])})</option>'
        for ch in all_channels
    )
    ep_ch_opts = '<option value="0">📺 Serien-Kanal (Standard)</option>' + "".join(
        f'<option value="{ch["id"]}">{escape(ch["title"])} (@{escape(ch["name"])})</option>'
        for ch in all_channels
    )

    series_cards = []
    for s in series_list:
        sid = s["id"]
        cur_cid = int(s.get("channel_id") or 0)
        s_ch_opts = '<option value="0">🎬 SAL Movies (Standardkanal)</option>' + "".join(
            f'<option value="{ch["id"]}" {"selected" if int(ch["id"]) == cur_cid else ""}>{escape(ch["title"])} (@{escape(ch["name"])})</option>'
            for ch in all_channels
        )
        seasons_html = []
        for sn in s["seasons"]:
            sn_id = sn["id"]
            eps_html = "".join(
                f'<li style="padding:8px 10px;border:1px solid #e2e8f0;border-radius:10px;margin:6px 0;background:#f8fafc">'
                f'<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">'
                f'<div style="display:flex;align-items:center;gap:10px;min-width:200px">'
                f'{"<img src=" + chr(34) + prefix + "/api/videos/" + quote(ep["video_id"]) + "/thumbnail" + chr(34) + " alt=" + chr(34) + chr(34) + " style=" + chr(34) + "width:84px;aspect-ratio:16/9;object-fit:cover;border-radius:6px;background:#0f172a;flex:none" + chr(34) + ">" if ep.get("thumbnail") else "<span style=" + chr(34) + "width:84px;aspect-ratio:16/9;border-radius:6px;background:#1e293b;color:#fff;display:grid;place-items:center;flex:none" + chr(34) + ">▶</span>"}'
                f'<div><strong>Folge {ep["episode_number"]}: {escape(ep.get("ep_title") or ep.get("video_title") or "")}</strong>'
                f'<small style="display:block;color:#64748b">{"🔒 Privat" if ep.get("visibility") != "public" else "🟢 Öffentlich"} · {escape((ep.get("video_desc") or "")[:90])}</small></div></div>'
                f'<span style="display:flex;gap:6px;align-items:center">'
                f'<a class="button" href="{prefix}/watch/{quote(ep["video_id"])}" target="_blank" style="padding:4px 8px;font-size:12px">▶</a>'
                f'<form method="post" action="{prefix}/admin/movies/series/episodes/{ep["id"]}/delete" style="display:inline;margin:0">'
                f'<button class="danger" style="padding:4px 8px;font-size:12px">✕</button></form></span></div>'
                f'<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:#1e40af;font-weight:700">✎ Folge, Cover &amp; Beschreibung bearbeiten</summary>'
                f'<form method="post" action="{prefix}/admin/movies/series/episodes/{ep["id"]}/edit" enctype="multipart/form-data" style="display:grid;gap:8px;margin-top:8px">'
                f'<div style="display:grid;grid-template-columns:80px minmax(160px,1fr) 140px;gap:8px">'
                f'<label style="margin:0;font-size:12px">Nr.<input type="number" name="episode_number" min="1" value="{ep["episode_number"]}" required></label>'
                f'<label style="margin:0;font-size:12px">Folgentitel<input name="title" maxlength="120" value="{escape(ep.get("ep_title") or ep.get("video_title") or "", quote=True)}" required></label>'
                f'<label style="margin:0;font-size:12px">Sichtbarkeit<select name="visibility"><option value="public" {"selected" if ep.get("visibility") == "public" else ""}>Öffentlich</option><option value="private" {"selected" if ep.get("visibility") != "public" else ""}>Privat</option></select></label>'
                f'</div>'
                f'<label style="margin:0;font-size:12px">Beschreibung<textarea name="description" rows="2" maxlength="5000">{escape(ep.get("video_desc") or "")}</textarea></label>'
                f'<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">'
                f'<label style="margin:0;font-size:12px">Cover ersetzen<input type="file" name="poster" accept="image/jpeg,image/png,image/webp" style="width:auto;margin-left:6px"></label>'
                f'<button type="submit" style="padding:5px 12px;font-size:12px;background:#1e40af;color:#fff">💾 Folge speichern</button>'
                f'</div></form></details></li>'
                for ep in sn["episodes"]
            )
            seasons_html.append(
                f'<div style="border:1px solid #cbd5e1;border-radius:10px;padding:12px;margin-top:10px;background:#fff">'
                f'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">'
                f'<strong>📂 Staffel {sn["season_number"]}: {escape(sn["title"])}</strong>'
                f'<form method="post" action="{prefix}/admin/movies/series/seasons/{sn_id}/delete" onsubmit="return confirm(\'Staffel inkl. Zuordnungen entfernen?\')">'
                f'<button class="danger" style="padding:4px 9px;font-size:12px">Staffel löschen</button></form></div>'
                f'<ul style="list-style:none;padding:0;margin:8px 0">{eps_html or "<li style=color:#64748b;font-size:13px>Noch keine Folgen in dieser Staffel.</li>"}</ul>'
                f'<details style="margin-top:10px;border:1px dashed #94a3b8;border-radius:10px;padding:10px 12px;background:#f8fafc">'
                f'<summary style="cursor:pointer;font-weight:700;font-size:13.5px;color:#1e40af">⬆️ Neue Folge direkt hochladen (MP4 / WebM)</summary>'
                f'<form method="post" action="{prefix}/admin/movies/series/seasons/{sn_id}/upload-episode" enctype="multipart/form-data" data-series-ep-upload style="display:grid;gap:8px;margin-top:10px">'
                f'<div style="display:grid;grid-template-columns:90px minmax(180px,1fr) 170px 150px;gap:8px;align-items:end">'
                f'<label style="margin:0;font-size:12px">Folge-Nr. *<input type="number" name="episode_number" min="1" value="{len(sn["episodes"]) + 1}" required></label>'
                f'<label style="margin:0;font-size:12px">Folgentitel *<input name="title" maxlength="100" required placeholder="z. B. Der Auftakt"></label>'
                f'<label style="margin:0;font-size:12px">Kanal<select name="channel_id">{ep_ch_opts}</select></label>'
                f'<label style="margin:0;font-size:12px">Sichtbarkeit<select name="visibility"><option value="public" selected>Öffentlich</option><option value="private">Privat</option></select></label>'
                f'</div>'
                f'<label style="margin:0;font-size:12px">Beschreibung (optional)<textarea name="description" rows="2" maxlength="5000" placeholder="Kurze Folgenbeschreibung …"></textarea></label>'
                f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px">'
                f'<label style="margin:0;font-size:12px">Videodatei (MP4 / WebM) *<input type="file" name="video" accept=".mp4,.webm,video/mp4,video/webm" required></label>'
                f'<label style="margin:0;font-size:12px">Vorschaubild (optional)<input type="file" name="poster" accept="image/jpeg,image/png,image/webp"></label>'
                f'</div>'
                f'<div data-ep-progress-wrap hidden style="margin-top:4px">'
                f'<div style="display:flex;justify-content:space-between;font-size:12px;font-weight:600;margin-bottom:3px"><span data-ep-progress-label>Upload läuft …</span><span data-ep-progress-pct>0%</span></div>'
                f'<progress data-ep-progress-bar max="100" value="0" style="width:100%;height:12px"></progress>'
                f'</div>'
                f'<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">'
                f'<button type="submit" style="background:#1e40af;color:#fff;padding:7px 14px">⬆️ Folge hochladen</button>'
                f'<output data-ep-status role="status" style="font-size:12.5px;font-weight:600"></output>'
                f'</div></form></details>'
                f'<form method="post" action="{prefix}/admin/movies/series/seasons/{sn_id}/episodes" style="display:grid;grid-template-columns:80px minmax(180px,1fr) minmax(160px,1fr) auto;gap:8px;align-items:end;margin-top:10px">'
                f'<label style="margin:0;font-size:12px">Nr.<input type="number" name="episode_number" min="1" value="{len(sn["episodes"]) + 1}" required></label>'
                f'<label style="margin:0;font-size:12px">Oder vorhandenes Video zuordnen<select name="video_id" required>{vid_opts}</select></label>'
                f'<label style="margin:0;font-size:12px">Folgentitel (optional)<input name="title" maxlength="120" placeholder="Leer = Videotitel"></label>'
                f'<button type="submit" style="padding:8px 12px">＋ Zuordnen</button></form></div>'
            )

        s_poster = (
            f'<img src="{prefix}/movies/series/{sid}/poster?v={quote(str(s.get("poster") or "")[-10:], safe="")}" alt="" style="width:190px;max-width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:10px;background:#0f172a;flex:none">'
            if s.get("poster")
            else '<div style="width:190px;max-width:100%;aspect-ratio:16/9;border-radius:10px;background:#1e293b;color:#fff;display:grid;place-items:center;font-size:32px;flex:none">📺</div>'
        )
        s_vis_badge = (
            '<span style="display:inline-block;padding:2px 8px;border-radius:999px;background:#dcfce7;color:#166534;font-size:11.5px;font-weight:700">🟢 Öffentlich</span>'
            if s["visibility"] == "public"
            else '<span style="display:inline-block;padding:2px 8px;border-radius:999px;background:#fef3c7;color:#92400e;font-size:11.5px;font-weight:700">🔒 Privat</span>'
        )
        series_cards.append(
            f'<section style="background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:16px;margin-bottom:16px">'
            f'<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap">'
            f'<div style="display:flex;gap:16px;flex-wrap:wrap;flex:1;min-width:260px">{s_poster}'
            f'<div style="flex:1;min-width:220px"><div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:4px">'
            f'<h3 style="margin:0">📺 {escape(s["title"])}</h3>{s_vis_badge}</div>'
            f'<small style="color:#64748b">{escape(s.get("genre") or "Ohne Genre")} · {escape(s.get("release_year") or "—")} · Kanal: <strong>{escape(s.get("channel_title") or "SAL Movies (Standard)")}</strong> · {len(s["seasons"])} Staffel(n) · {s["episode_count"]} Folge(n)</small>'
            f'<p style="margin:6px 0 0;font-size:13.5px;white-space:pre-wrap">{escape(s.get("description") or "")}</p></div></div>'
            f'<form method="post" action="{prefix}/admin/movies/series/{sid}/delete" onsubmit="return confirm(\'Serie komplett löschen?\')" style="margin:0">'
            f'<button class="danger">Serie löschen</button></form></div>'
            f'<details style="margin-top:12px;border:1px solid #cbd5e1;border-radius:10px;padding:10px 14px;background:#f8fafc">'
            f'<summary style="cursor:pointer;font-weight:700;color:#1e40af">✎ Serie, Cover, Titel, Beschreibung &amp; Kanal bearbeiten</summary>'
            f'<form method="post" action="{prefix}/admin/movies/series/{sid}/edit" enctype="multipart/form-data" style="display:grid;gap:10px;margin-top:10px">'
            f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px">'
            f'<label style="margin:0;font-size:12px">Serientitel *<input name="title" maxlength="120" value="{escape(s["title"], quote=True)}" required></label>'
            f'<label style="margin:0;font-size:12px">Kanal<select name="channel_id">{s_ch_opts}</select></label>'
            f'<label style="margin:0;font-size:12px">Genre<input name="genre" maxlength="60" value="{escape(s.get("genre") or "", quote=True)}"></label>'
            f'<label style="margin:0;font-size:12px">Jahr<input name="release_year" maxlength="10" value="{escape(s.get("release_year") or "", quote=True)}"></label>'
            f'<label style="margin:0;font-size:12px">Sichtbarkeit<select name="visibility"><option value="public" {"selected" if s["visibility"] == "public" else ""}>Öffentlich</option><option value="private" {"selected" if s["visibility"] != "public" else ""}>Privat</option></select></label>'
            f'</div>'
            f'<label style="margin:0;font-size:12px">Beschreibung<textarea name="description" rows="2" maxlength="3000">{escape(s.get("description") or "")}</textarea></label>'
            f'<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center">'
            f'<label style="margin:0;font-size:12px">🖼 Serien-Cover ersetzen<input type="file" name="poster" accept="image/jpeg,image/png,image/webp" style="width:auto;margin-left:6px"></label>'
            f'<button type="submit" style="background:#1e40af;color:#fff;padding:7px 14px">💾 Serie speichern</button>'
            f'</div></form></details>'
            f'{"".join(seasons_html)}'
            f'<form method="post" action="{prefix}/admin/movies/series/{sid}/seasons" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-top:12px">'
            f'<label style="margin:0;font-size:12px">Staffel-Nr.<input type="number" name="season_number" min="1" value="{len(s["seasons"]) + 1}" style="width:90px" required></label>'
            f'<label style="margin:0;font-size:12px">Staffelname<input name="title" maxlength="80" placeholder="z. B. Staffel {len(s["seasons"]) + 1}"></label>'
            f'<button type="submit">＋ Staffel hinzufügen</button></form></section>'
        )

    return f'''
    <section style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:14px;padding:18px;margin-bottom:20px">
      <h3 style="margin-top:0">➕ Neue Serie für SAL Movies anlegen</h3>
      <form method="post" action="{prefix}/admin/movies/series/create" enctype="multipart/form-data">
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px">
          <label>Serientitel *<input name="title" required maxlength="120" placeholder="z. B. Empathic Stories"></label>
          <label>Genre<input name="genre" maxlength="60" placeholder="z. B. Drama, Doku, Musik"></label>
          <label>Jahr<input name="release_year" maxlength="10" placeholder="2026"></label>
          <label>Kanal<select name="channel_id">{create_ch_opts}</select></label>
          <label>Sichtbarkeit<select name="visibility"><option value="public" selected>Öffentlich</option><option value="private">Privat</option></select></label>
        </div>
        <label style="margin-top:8px">Beschreibung<textarea name="description" rows="2" maxlength="3000"></textarea></label>
        <label style="margin-top:8px">Serien-Poster (optional)<input type="file" name="poster" accept="image/jpeg,image/png,image/webp"></label>
        <button type="submit" style="margin-top:10px">📺 Serie anlegen</button>
      </form>
    </section>
    {"".join(series_cards) or "<p>Noch keine Serien angelegt.</p>"}
    <script>
    (() => {{
      if (window.__salSeriesEpUploadBound) return;
      window.__salSeriesEpUploadBound = true;
      document.addEventListener('submit', ev => {{
        const form = ev.target.closest('form[data-series-ep-upload]');
        if (!form) return;
        ev.preventDefault();
        const btn = form.querySelector('button[type="submit"]');
        const statusEl = form.querySelector('[data-ep-status]');
        const pWrap = form.querySelector('[data-ep-progress-wrap]');
        const pBar = form.querySelector('[data-ep-progress-bar]');
        const pPct = form.querySelector('[data-ep-progress-pct]');
        const pLbl = form.querySelector('[data-ep-progress-label]');
        const fd = new FormData(form);
        if (btn) btn.disabled = true;
        if (pWrap) pWrap.hidden = false;
        if (statusEl) statusEl.textContent = '';
        const xhr = new XMLHttpRequest();
        xhr.open('POST', form.action);
        xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
        xhr.upload.onprogress = pe => {{
          if (pe.lengthComputable) {{
            const pct = Math.min(100, Math.round((pe.loaded / pe.total) * 100));
            if (pBar) pBar.value = pct;
            if (pPct) pPct.textContent = pct + '%';
            if (pLbl) pLbl.textContent = pct >= 100 ? 'Folge wird verarbeitet …' : 'Folge wird hochgeladen …';
          }}
        }};
        xhr.onload = () => {{
          let data = {{}};
          try {{ data = JSON.parse(xhr.responseText || '{{}}'); }} catch (_) {{}}
          if (xhr.status >= 200 && xhr.status < 300 && data.ok) {{
            if (statusEl) {{ statusEl.style.color = '#059669'; statusEl.textContent = '✅ Folge erfolgreich hochgeladen!'; }}
            setTimeout(() => location.reload(), 650);
          }} else {{
            if (btn) btn.disabled = false;
            if (statusEl) {{ statusEl.style.color = '#dc2626'; statusEl.textContent = 'Fehler: ' + (data.detail || xhr.status); }}
          }}
        }};
        xhr.onerror = () => {{
          if (btn) btn.disabled = false;
          if (statusEl) {{ statusEl.style.color = '#dc2626'; statusEl.textContent = 'Netzwerkfehler beim Upload.'; }}
        }};
        xhr.send(fd);
      }});
    }})();
    </script>
    '''


def install_series_routes(
    app,
    database: Callable,
    require_admin: Callable,
    get_data_dir: Callable[[], Path],
    prefix: str,
    ensure_movies_channel: Callable | None = None,
    save_image: Callable | None = None,
    generate_thumbnails: Callable | None = None,
) -> None:
    @app.get("/movies/series/{series_id}/poster")
    def series_poster(series_id: int):
        with database() as db:
            ensure_series_tables(db)
            row = db.execute("SELECT poster FROM sal_movie_series WHERE id=?", (series_id,)).fetchone()
        if not row or not row["poster"]:
            raise HTTPException(404)
        fpath = Path(get_data_dir()) / "images" / row["poster"]
        if not fpath.is_file():
            raise HTTPException(404)
        return FileResponse(fpath, headers={"Cache-Control": "public, max-age=3600"})

    @app.post("/admin/movies/series/create")
    async def admin_create_series(
        request: Request,
        title: str = Form(...),
        description: str = Form(""),
        genre: str = Form(""),
        release_year: str = Form(""),
        visibility: str = Form("public"),
        channel_id: int = Form(0),
        poster: UploadFile | None = File(None),
    ):
        require_admin(request)
        t = title.strip()[:120]
        if not t:
            raise HTTPException(422, "Titel erforderlich.")
        vis = visibility if visibility in ("public", "private") else "public"
        poster_name = ""
        if poster and poster.filename:
            raw = await poster.read()
            if 0 < len(raw) <= 8 * 1024 * 1024:
                from PIL import Image
                import io
                img_dir = Path(get_data_dir()) / "images"
                img_dir.mkdir(parents=True, exist_ok=True)
                poster_name = f"series-{secrets.token_hex(12)}.webp"
                with Image.open(io.BytesIO(raw)) as im:
                    im.thumbnail((1280, 1280))
                    im.convert("RGB").save(img_dir / poster_name, "WEBP", quality=84)
        with database() as db:
            ensure_series_tables(db)
            ch_val = None
            if channel_id and int(channel_id) > 0 and db.execute("SELECT 1 FROM channels WHERE id=?", (int(channel_id),)).fetchone():
                ch_val = int(channel_id)
            cur = db.execute(
                "INSERT INTO sal_movie_series(title, description, genre, release_year, poster, visibility, channel_id) VALUES (?,?,?,?,?,?,?)",
                (t, description.strip()[:3000], genre.strip()[:60], release_year.strip()[:10], poster_name, vis, ch_val),
            )
            sid = int(cur.lastrowid)
            db.execute("INSERT INTO sal_movie_seasons(series_id, season_number, title) VALUES (?, 1, 'Staffel 1')", (sid,))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/{series_id}/channel")
    def admin_update_series_channel(series_id: int, request: Request, channel_id: int = Form(0)):
        require_admin(request)
        with database() as db:
            ensure_series_tables(db)
            ch_val = None
            if channel_id and int(channel_id) > 0 and db.execute("SELECT 1 FROM channels WHERE id=?", (int(channel_id),)).fetchone():
                ch_val = int(channel_id)
            db.execute("UPDATE sal_movie_series SET channel_id=? WHERE id=?", (ch_val, series_id))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/{series_id}/edit")
    async def admin_edit_series(
        series_id: int,
        request: Request,
        title: str = Form(...),
        description: str = Form(""),
        genre: str = Form(""),
        release_year: str = Form(""),
        visibility: str = Form("public"),
        channel_id: int = Form(0),
        poster: UploadFile | None = File(None),
    ):
        require_admin(request)
        t = title.strip()[:120]
        if not t:
            raise HTTPException(422, "Titel erforderlich.")
        vis = visibility if visibility in ("public", "private") else "public"
        new_poster = None
        if poster and poster.filename:
            raw = await poster.read()
            if 0 < len(raw) <= 8 * 1024 * 1024:
                from PIL import Image
                import io
                img_dir = Path(get_data_dir()) / "images"
                img_dir.mkdir(parents=True, exist_ok=True)
                new_poster = f"series-{secrets.token_hex(12)}.webp"
                with Image.open(io.BytesIO(raw)) as im:
                    im.thumbnail((1280, 1280))
                    im.convert("RGB").save(img_dir / new_poster, "WEBP", quality=84)
        with database() as db:
            ensure_series_tables(db)
            ch_val = None
            if channel_id and int(channel_id) > 0 and db.execute("SELECT 1 FROM channels WHERE id=?", (int(channel_id),)).fetchone():
                ch_val = int(channel_id)
            if new_poster:
                db.execute(
                    "UPDATE sal_movie_series SET title=?, description=?, genre=?, release_year=?, visibility=?, channel_id=?, poster=? WHERE id=?",
                    (t, description.strip()[:3000], genre.strip()[:60], release_year.strip()[:10], vis, ch_val, new_poster, series_id),
                )
            else:
                db.execute(
                    "UPDATE sal_movie_series SET title=?, description=?, genre=?, release_year=?, visibility=?, channel_id=? WHERE id=?",
                    (t, description.strip()[:3000], genre.strip()[:60], release_year.strip()[:10], vis, ch_val, series_id),
                )
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/{series_id}/delete")
    def admin_delete_series(series_id: int, request: Request):
        require_admin(request)
        with database() as db:
            ensure_series_tables(db)
            db.execute("DELETE FROM sal_movie_series WHERE id=?", (series_id,))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/{series_id}/seasons")
    def admin_add_season(series_id: int, request: Request, season_number: int = Form(1), title: str = Form("")):
        require_admin(request)
        num = max(1, min(99, int(season_number)))
        t = title.strip()[:80] or f"Staffel {num}"
        with database() as db:
            ensure_series_tables(db)
            db.execute("INSERT INTO sal_movie_seasons(series_id, season_number, title) VALUES (?,?,?)", (series_id, num, t))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/seasons/{season_id}/delete")
    def admin_delete_season(season_id: int, request: Request):
        require_admin(request)
        with database() as db:
            ensure_series_tables(db)
            db.execute("DELETE FROM sal_movie_seasons WHERE id=?", (season_id,))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/seasons/{season_id}/episodes")
    def admin_add_episode(season_id: int, request: Request, video_id: str = Form(...), episode_number: int = Form(1), title: str = Form("")):
        require_admin(request)
        num = max(1, min(999, int(episode_number)))
        with database() as db:
            ensure_series_tables(db)
            if not db.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
                raise HTTPException(404, "Video nicht gefunden.")
            # Markiere das Video als SAL Movie (VIP-geschützt)
            db.execute("UPDATE videos SET is_movie=1 WHERE id=?", (video_id,))
            db.execute(
                "INSERT INTO sal_movie_episodes(season_id, video_id, episode_number, title) VALUES (?,?,?,?)",
                (season_id, video_id, num, title.strip()[:120]),
            )
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/seasons/{season_id}/upload-episode")
    async def admin_upload_episode(
        season_id: int,
        request: Request,
        episode_number: int = Form(1),
        title: str = Form(...),
        description: str = Form(""),
        visibility: str = Form("public"),
        channel_id: int = Form(0),
        video: UploadFile = File(...),
        poster: UploadFile | None = File(None),
    ):
        actor = require_admin(request)
        clean_title = title.strip()[:100]
        if not clean_title or visibility not in ("public", "private"):
            raise HTTPException(422, "Bitte gültigen Folgentitel und Sichtbarkeit angeben.")
        num = max(1, min(999, int(episode_number)))
        orig_name = (video.filename or "").lower()
        content_type = (video.content_type or "").lower()
        if orig_name.endswith(".webm") or content_type == "video/webm":
            ext = "webm"
        elif orig_name.endswith(".mp4") or content_type in ("video/mp4", "application/octet-stream", ""):
            ext = "mp4"
        else:
            raise HTTPException(422, "Nur MP4- und WebM-Videodateien werden unterstützt.")

        data_dir = Path(get_data_dir())
        video_id = secrets.token_hex(16)
        v_folder = data_dir / "videos"
        i_folder = data_dir / "images"
        v_path = v_folder / f"{video_id}.{ext}"
        poster_name = ""
        poster_path = None
        max_upload_bytes = 20 * 1024**3
        created_video = False

        def _cleanup():
            if created_video:
                v_path.unlink(missing_ok=True)
            if poster_path is not None:
                poster_path.unlink(missing_ok=True)

        try:
            with database() as db:
                ensure_series_tables(db)
                sn_row = db.execute(
                    "SELECT sn.id, s.genre, s.release_year, s.channel_id AS series_channel_id FROM sal_movie_seasons sn JOIN sal_movie_series s ON s.id=sn.series_id WHERE sn.id=?",
                    (season_id,),
                ).fetchone()
                if not sn_row:
                    raise HTTPException(404, "Staffel nicht gefunden.")
            v_folder.mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            signature = b""
            with v_path.open("xb") as out:
                created_video = True
                while True:
                    chunk = await video.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_upload_bytes:
                        raise HTTPException(413, "Die Folge überschreitet das Upload-Limit von 20 GiB.")
                    if len(signature) < 16:
                        signature = (signature + chunk)[:16]
                    out.write(chunk)
            if total_bytes == 0:
                raise HTTPException(422, "Die hochgeladene Videodatei ist leer.")
            valid_mp4 = len(signature) >= 12 and signature[4:8] == b"ftyp"
            valid_webm = signature.startswith(b"\x1a\x45\xdf\xa3")
            if ext == "mp4" and not valid_mp4:
                if valid_webm:
                    new_path = v_folder / f"{video_id}.webm"
                    v_path.rename(new_path)
                    v_path = new_path
                else:
                    raise HTTPException(422, "Ungültige Videodatei (MP4 oder WebM erforderlich).")
            elif ext == "webm" and not valid_webm:
                if valid_mp4:
                    new_path = v_folder / f"{video_id}.mp4"
                    v_path.rename(new_path)
                    v_path = new_path
                else:
                    raise HTTPException(422, "Ungültige Videodatei (MP4 oder WebM erforderlich).")

            if poster is not None and (poster.filename or "").strip():
                i_folder.mkdir(parents=True, exist_ok=True)
                poster_name = f"{video_id}-{secrets.token_hex(16)}.jpg"
                poster_path = i_folder / poster_name
                if save_image is not None:
                    save_image(poster, poster_path)
                else:
                    raw = await poster.read()
                    if 0 < len(raw) <= 8 * 1024 * 1024:
                        from PIL import Image
                        import io
                        with Image.open(io.BytesIO(raw)) as im:
                            im.thumbnail((1280, 1280))
                            im.convert("RGB").save(poster_path, "JPEG", quality=86)

            with database() as db:
                from modules.subscriptions import ensure_subscription_tables
                ensure_subscription_tables(db)
                ensure_series_tables(db)
                movies_cid = 0
                cand_cid = int(channel_id or 0) or int(sn_row["series_channel_id"] or 0)
                if cand_cid > 0 and db.execute("SELECT 1 FROM channels WHERE id=?", (cand_cid,)).fetchone():
                    movies_cid = cand_cid
                if not movies_cid:
                    if ensure_movies_channel is not None:
                        movies_cid = ensure_movies_channel(db, int(actor["id"]))
                    else:
                        ch_row = db.execute("SELECT id FROM channels ORDER BY id ASC LIMIT 1").fetchone()
                        movies_cid = int(ch_row["id"]) if ch_row else 1
                db.execute(
                    "INSERT INTO videos(id,channel_id,filename,title,description,visibility,published_at,is_short,thumbnail,is_movie,movie_genre,movie_year) "
                    "VALUES (?,?,?,?,?,?,CASE WHEN ?='public' THEN CURRENT_TIMESTAMP ELSE NULL END,0,?,1,?,?)",
                    (
                        video_id,
                        movies_cid,
                        v_path.name,
                        clean_title,
                        description.strip()[:5000],
                        visibility,
                        visibility,
                        poster_name,
                        (sn_row["genre"] or "")[:60],
                        (sn_row["release_year"] or "")[:10],
                    ),
                )
                db.execute(
                    "INSERT INTO sal_movie_episodes(season_id, video_id, episode_number, title) VALUES (?,?,?,?)",
                    (season_id, video_id, num, clean_title),
                )
            if not poster_name and generate_thumbnails is not None:
                try:
                    generate_thumbnails(video_id, v_path)
                except Exception:
                    pass
        except HTTPException:
            _cleanup()
            raise
        except Exception as exc:
            _cleanup()
            raise HTTPException(500, f"Folge konnte nicht gespeichert werden: {exc}") from exc

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JSONResponse({"ok": True, "video_id": video_id, "episode_number": num, "title": clean_title})
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/episodes/{episode_id}/edit")
    async def admin_edit_episode(
        episode_id: int,
        request: Request,
        episode_number: int = Form(1),
        title: str = Form(...),
        description: str = Form(""),
        visibility: str = Form("public"),
        poster: UploadFile | None = File(None),
    ):
        require_admin(request)
        clean_title = title.strip()[:120]
        if not clean_title:
            raise HTTPException(422, "Folgentitel erforderlich.")
        vis = visibility if visibility in ("public", "private") else "public"
        num = max(1, min(999, int(episode_number)))
        with database() as db:
            ensure_series_tables(db)
            ep_row = db.execute("SELECT video_id FROM sal_movie_episodes WHERE id=?", (episode_id,)).fetchone()
            if not ep_row:
                raise HTTPException(404, "Folge nicht gefunden.")
            vid = ep_row["video_id"]
            new_thumb = None
            if poster and (poster.filename or "").strip():
                i_folder = Path(get_data_dir()) / "images"
                i_folder.mkdir(parents=True, exist_ok=True)
                new_thumb = f"{vid}-{secrets.token_hex(16)}.jpg"
                if save_image is not None:
                    save_image(poster, i_folder / new_thumb)
                else:
                    raw = await poster.read()
                    if 0 < len(raw) <= 8 * 1024 * 1024:
                        from PIL import Image
                        import io
                        with Image.open(io.BytesIO(raw)) as im:
                            im.thumbnail((1280, 1280))
                            im.convert("RGB").save(i_folder / new_thumb, "JPEG", quality=86)
            db.execute("UPDATE sal_movie_episodes SET episode_number=?, title=? WHERE id=?", (num, clean_title, episode_id))
            if new_thumb:
                db.execute(
                    "UPDATE videos SET title=?, description=?, visibility=?, thumbnail=? WHERE id=?",
                    (clean_title[:100], description.strip()[:5000], vis, new_thumb, vid),
                )
            else:
                db.execute(
                    "UPDATE videos SET title=?, description=?, visibility=? WHERE id=?",
                    (clean_title[:100], description.strip()[:5000], vis, vid),
                )
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)

    @app.post("/admin/movies/series/episodes/{episode_id}/delete")
    def admin_delete_episode(episode_id: int, request: Request):
        require_admin(request)
        with database() as db:
            ensure_series_tables(db)
            db.execute("DELETE FROM sal_movie_episodes WHERE id=?", (episode_id,))
        return RedirectResponse(f"{prefix}/admin?section=movies&tab=series", status_code=303)
