"""Flexible Werbekampagnen (Pre-, Mid- & Post-Roll, Priorität, Zeit/Prozent-Verteilung) für SAL Videos."""
import json
import random
import re
import secrets
import time
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

AD_DIR = Path('/data/ads')
MAX_SIZE = 500 * 1024 * 1024

AD_SETTINGS_DEFAULTS: Dict[str, Any] = {
    'ads_before_count': 1,
    'ads_after_count': 1,
    'ads_midroll_mode': 'off',          # off | interval | percent | even_count
    'ads_midroll_interval_sec': 300,    # z. B. alle 5 Minuten
    'ads_midroll_percent': 25,          # z. B. alle 25 % (25 %, 50 %, 75 %)
    'ads_midroll_breaks': 2,            # z. B. 2 gleichmäßig verteilte Pausen (33 %, 66 %)
    'ads_midroll_clips_per_break': 1,   # Anzahl Clips pro Zwischenpause
    'ads_selection_mode': 'weighted',   # weighted | random | priority
}


def ensure_ad_tables(db) -> None:
    db.execute(
        'CREATE TABLE IF NOT EXISTS ad_campaigns ('
        'id INTEGER PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL, '
        'position TEXT NOT NULL DEFAULT "before", active INTEGER NOT NULL DEFAULT 1, '
        'created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, click_url TEXT NOT NULL DEFAULT "")'
    )
    existing = {row['name'] for row in db.execute('PRAGMA table_info(ad_campaigns)')}
    additions = [
        ('click_url', 'TEXT NOT NULL DEFAULT ""'),
        ('play_before', 'INTEGER NOT NULL DEFAULT 0'),
        ('play_during', 'INTEGER NOT NULL DEFAULT 0'),
        ('play_after', 'INTEGER NOT NULL DEFAULT 0'),
        ('priority', 'INTEGER NOT NULL DEFAULT 10'),
        ('skip_after', 'INTEGER NOT NULL DEFAULT 0'),
        ('is_premium_ad', 'INTEGER NOT NULL DEFAULT 0'),
        ('is_paid_ad', 'INTEGER NOT NULL DEFAULT 0'),
        ('advertiser_name', 'TEXT NOT NULL DEFAULT ""'),
        ('advertiser_cpm_cents', 'INTEGER NOT NULL DEFAULT 0'),
        ('creator_cpm_cents', 'INTEGER NOT NULL DEFAULT 0'),
        ('max_impressions', 'INTEGER NOT NULL DEFAULT 0'),
    ]
    for col, definition in additions:
        if col not in existing:
            db.execute(f'ALTER TABLE ad_campaigns ADD COLUMN {col} {definition}')

    # Bestehende Einträge aus position -> play_before/play_during/play_after synchronisieren
    db.execute(
        "UPDATE ad_campaigns SET "
        "play_before = CASE WHEN position IN ('before', 'all') THEN 1 ELSE play_before END, "
        "play_during = CASE WHEN position IN ('during', 'all') THEN 1 ELSE play_during END, "
        "play_after  = CASE WHEN position IN ('after', 'all')  THEN 1 ELSE play_after END "
        "WHERE play_before=0 AND play_during=0 AND play_after=0"
    )
    db.execute("UPDATE ad_campaigns SET priority=10 WHERE priority IS NULL OR priority < 1")


def get_ad_settings(db) -> Dict[str, Any]:
    keys = list(AD_SETTINGS_DEFAULTS.keys())
    marks = ','.join('?' for _ in keys)
    rows = {
        r['key']: r['value']
        for r in db.execute(f'SELECT key, value FROM video_settings WHERE key IN ({marks})', keys).fetchall()
    }
    cfg = dict(AD_SETTINGS_DEFAULTS)

    def _int(key: str, low: int, high: int) -> int:
        try:
            v = int(rows.get(key, cfg[key]))
        except (TypeError, ValueError):
            v = int(cfg[key])
        return max(low, min(high, v))

    cfg['ads_before_count'] = _int('ads_before_count', 0, 5)
    cfg['ads_after_count'] = _int('ads_after_count', 0, 5)
    cfg['ads_midroll_interval_sec'] = _int('ads_midroll_interval_sec', 30, 7200)
    cfg['ads_midroll_percent'] = _int('ads_midroll_percent', 5, 50)
    cfg['ads_midroll_breaks'] = _int('ads_midroll_breaks', 1, 10)
    cfg['ads_midroll_clips_per_break'] = _int('ads_midroll_clips_per_break', 1, 5)
    mode = (rows.get('ads_midroll_mode') or cfg['ads_midroll_mode']).strip()
    cfg['ads_midroll_mode'] = mode if mode in {'off', 'interval', 'percent', 'even_count'} else 'off'
    sel = (rows.get('ads_selection_mode') or cfg['ads_selection_mode']).strip()
    cfg['ads_selection_mode'] = sel if sel in {'weighted', 'random', 'priority'} else 'weighted'
    return cfg


def _validate_click_url(click_url: str) -> str:
    clean = (click_url or '').strip()
    if not clean:
        return ''
    try:
        parts = urlsplit(clean)
        valid = (
            parts.scheme in {'http', 'https'}
            and bool(parts.hostname)
            and not parts.username
            and not parts.password
            and parts.port in (None, 80, 443)
        )
    except ValueError:
        valid = False
    if len(clean) > 2000 or not valid:
        raise HTTPException(422, 'Bitte eine gültige Zieladresse (http:// oder https://) eingeben.')
    return clean


def _placement_to_legacy_position(play_before: int, play_during: int, play_after: int) -> str:
    if play_before and play_during and play_after:
        return 'all'
    if play_before and not play_during and not play_after:
        return 'before'
    if play_after and not play_before and not play_during:
        return 'after'
    if play_during and not play_before and not play_after:
        return 'during'
    if play_before:
        return 'before'
    if play_after:
        return 'after'
    return 'during'


def pick_ad_clips(rows: List[Dict[str, Any]], count: int, mode: str = 'weighted') -> List[Dict[str, Any]]:
    """Wählt `count` Werbeclips aus `rows` – gewichtet nach Priorität, zufällig oder streng nach Priorität."""
    if count <= 0 or not rows:
        return []
    pool = [dict(r) for r in rows]
    chosen: List[Dict[str, Any]] = []

    if mode == 'priority':
        ordered = sorted(pool, key=lambda r: (-int(r.get('priority') or 10), -int(r.get('id') or 0)))
        for idx in range(count):
            chosen.append(ordered[idx % len(ordered)])
        return chosen

    if mode == 'random':
        remaining = list(pool)
        while len(chosen) < count:
            if not remaining:
                remaining = list(pool)
            pick = random.choice(remaining)
            chosen.append(pick)
            remaining.remove(pick)
        return chosen

    # mode == 'weighted' (Priorität = relatives Gewicht, höhere Zahl läuft öfter)
    remaining = list(pool)
    while len(chosen) < count:
        if not remaining:
            remaining = list(pool)
        weights = [max(1, int(r.get('priority') or 10)) for r in remaining]
        pick = random.choices(remaining, weights=weights, k=1)[0]
        chosen.append(pick)
        remaining.remove(pick)
    return chosen


def _parse_money_cents(raw: str, field_label: str) -> int:
    text = (raw or '').strip().replace('€', '').replace('SAL Coins', '').replace(' ', '').replace(',', '.')
    if not text:
        return 0
    try:
        cents = int(round(float(text) * 100))
    except ValueError:
        raise HTTPException(422, f'Ungültiger Betrag bei {field_label} (z. B. 15,00).')
    if cents < 0 or cents > 10_000_000:
        raise HTTPException(422, f'Betrag bei {field_label} liegt außerhalb des erlaubten Bereichs.')
    return cents


def _validate_paid_ad_pricing(is_paid: int, advertiser_cpm_cents: int, creator_cpm_cents: int, max_impressions: int) -> None:
    if max_impressions < 0 or max_impressions > 100_000_000:
        raise HTTPException(422, 'Maximale Auslieferungen müssen zwischen 0 und 100.000.000 liegen.')
    if is_paid:
        if advertiser_cpm_cents < 1:
            raise HTTPException(422, 'Bei bezahlter Werbung muss der Auftraggeber-Preis (€ pro 1.000 Auslieferungen) größer als 0,00 € sein.')
        if creator_cpm_cents > advertiser_cpm_cents:
            raise HTTPException(
                422,
                'Verlustschutz: Die Kanal-Vergütung (SAL Coins) darf nicht höher sein als der Preis, den der Auftraggeber zahlt.',
            )


def _serialize_clip(row: Dict[str, Any], prefix: str, video_id: str = '', channel_id: int = 0, placement: str = 'before') -> Dict[str, Any]:
    token = ''
    if video_id and channel_id:
        from modules.monetization import make_impression_token
        token = make_impression_token(int(row['id']), video_id, int(channel_id), placement)
    return {
        'id': int(row['id']),
        'url': f"{prefix}/ads/{row['id']}/media",
        'title': str(row['title']),
        'click_url': str(row.get('click_url') or ''),
        'priority': max(1, int(row.get('priority') or 10)),
        'skip_after': max(0, int(row.get('skip_after') or 0)),
        'is_paid_ad': bool(row.get('is_paid_ad')),
        'impression_token': token,
    }


def player_ads(
    db,
    prefix: str,
    user_is_premium: bool = False,
    channel_paid_ads_allowed: bool = False,
    video_id: str = '',
    channel_id: int = 0,
    show_regular_ads: Optional[bool] = None,
    show_premium_ads: Optional[bool] = None,
) -> Dict[str, Any]:
    ensure_ad_tables(db)
    from modules.monetization import ensure_monetization_tables
    ensure_monetization_tables(db)
    cfg = get_ad_settings(db)
    allow_regular = (not user_is_premium) if show_regular_ads is None else bool(show_regular_ads)
    allow_premium = True if show_premium_ads is None else bool(show_premium_ads)
    if not allow_regular and not allow_premium:
        raw_rows = []
    elif not allow_regular and allow_premium:
        raw_rows = [
            dict(r)
            for r in db.execute(
                'SELECT * FROM ad_campaigns WHERE active=1 AND is_premium_ad=1 ORDER BY priority DESC, id DESC'
            ).fetchall()
        ]
    elif allow_regular and not allow_premium:
        raw_rows = [
            dict(r)
            for r in db.execute(
                'SELECT * FROM ad_campaigns WHERE active=1 AND is_premium_ad=0 ORDER BY priority DESC, id DESC'
            ).fetchall()
        ]
    else:
        raw_rows = [
            dict(r)
            for r in db.execute(
                'SELECT * FROM ad_campaigns WHERE active=1 ORDER BY priority DESC, id DESC'
            ).fetchall()
        ]

    # Bezahlte Kampagnen nur auf freigeschalteten Kanälen und solange Budget/Auslieferungslimit nicht erschöpft ist
    delivered_map = {
        int(r['campaign_id']): int(r['cnt'])
        for r in db.execute('SELECT campaign_id, COUNT(*) AS cnt FROM ad_impressions WHERE is_paid_ad=1 GROUP BY campaign_id').fetchall()
    }
    rows = []
    for r in raw_rows:
        if r.get('is_paid_ad'):
            if not channel_paid_ads_allowed:
                continue
            limit = int(r.get('max_impressions') or 0)
            if limit > 0 and delivered_map.get(int(r['id']), 0) >= limit:
                continue
        rows.append(r)

    mode = cfg['ads_selection_mode']

    before_pool = [r for r in rows if r['play_before']]
    during_pool = [r for r in rows if r['play_during']]
    after_pool = [r for r in rows if r['play_after']]

    before_clips = [_serialize_clip(r, prefix, video_id, channel_id, 'before') for r in pick_ad_clips(before_pool, cfg['ads_before_count'], mode)]
    after_clips = [_serialize_clip(r, prefix, video_id, channel_id, 'after') for r in pick_ad_clips(after_pool, cfg['ads_after_count'], mode)]
    during_clips_pool = [_serialize_clip(r, prefix, video_id, channel_id, 'midroll') for r in during_pool]

    return {
        'before': before_clips[0] if before_clips else None,
        'after': after_clips[0] if after_clips else None,
        'before_clips': before_clips,
        'after_clips': after_clips,
        'during_pool': during_clips_pool,
        'midroll': {
            'mode': cfg['ads_midroll_mode'],
            'interval_sec': cfg['ads_midroll_interval_sec'],
            'percent': cfg['ads_midroll_percent'],
            'breaks': cfg['ads_midroll_breaks'],
            'clips_per_break': cfg['ads_midroll_clips_per_break'],
            'selection_mode': mode,
        },
    }


def render_ads_admin_section(db, prefix: str = '/SALVideos') -> str:
    ensure_ad_tables(db)
    from modules.monetization import ensure_monetization_tables, format_eur_cents, format_eur_micro, format_sal_coins
    ensure_monetization_tables(db)
    cfg = get_ad_settings(db)
    rows = [dict(r) for r in db.execute('SELECT * FROM ad_campaigns ORDER BY active DESC, priority DESC, id DESC').fetchall()]
    imp_stats = {
        int(r['campaign_id']): {
            'cnt': int(r['cnt']),
            'adv_micro': int(r['adv_micro'] or 0),
            'cre_micro': int(r['cre_micro'] or 0),
            'margin_micro': int(r['margin_micro'] or 0),
        }
        for r in db.execute(
            'SELECT campaign_id, COUNT(*) AS cnt, SUM(advertiser_revenue_micro) AS adv_micro, '
            'SUM(creator_payout_micro) AS cre_micro, SUM(platform_margin_micro) AS margin_micro '
            'FROM ad_impressions GROUP BY campaign_id'
        ).fetchall()
    }

    active_count = sum(1 for r in rows if r['active'])
    before_weight_sum = sum(max(1, int(r['priority'] or 10)) for r in rows if r['active'] and r['play_before'])
    during_weight_sum = sum(max(1, int(r['priority'] or 10)) for r in rows if r['active'] and r['play_during'])
    after_weight_sum = sum(max(1, int(r['priority'] or 10)) for r in rows if r['active'] and r['play_after'])

    table_rows = []
    for row in rows:
        cid = row['id']
        fid = f'ad-row-{cid}'
        prio = max(1, int(row['priority'] or 10))
        skip_after = max(0, int(row['skip_after'] or 0))
        ext = Path(row['filename'] or '').suffix.lstrip('.').upper() or 'VIDEO'

        # Anteilige Wahrscheinlichkeit als kleine Orientierung
        chance_parts = []
        if row['active']:
            if row['play_before'] and before_weight_sum:
                chance_parts.append(f"Vor: {round(prio * 100 / before_weight_sum)}%")
            if row['play_during'] and during_weight_sum:
                chance_parts.append(f"Zw.: {round(prio * 100 / during_weight_sum)}%")
            if row['play_after'] and after_weight_sum:
                chance_parts.append(f"Nach: {round(prio * 100 / after_weight_sum)}%")
        chance_hint = f"<small style='display:block;color:#64748b'>{' · '.join(chance_parts)}</small>" if chance_parts else "<small style='display:block;color:#94a3b8'>Pausiert</small>"

        status_badge = (
            '<span style="display:inline-block;padding:3px 9px;border-radius:999px;background:#dcfce7;color:#166534;font-size:12px;font-weight:700">Aktiv</span>'
            if row['active']
            else '<span style="display:inline-block;padding:3px 9px;border-radius:999px;background:#f1f5f9;color:#475569;font-size:12px;font-weight:700">Pausiert</span>'
        )
        preview_link = f'<a href="{prefix}/ads/{cid}/media" target="_blank" rel="noopener">↗ Clip ({ext})</a>' if row['active'] else f'<small>{ext}</small>'

        is_paid = bool(row.get('is_paid_ad'))
        adv_cpm = int(row.get('advertiser_cpm_cents') or 0)
        cre_cpm = int(row.get('creator_cpm_cents') or 0)
        max_imp = int(row.get('max_impressions') or 0)
        margin_cpm = max(0, adv_cpm - cre_cpm)
        st_imp = imp_stats.get(cid, {'cnt': 0, 'adv_micro': 0, 'cre_micro': 0, 'margin_micro': 0})
        margin_html = (
            f"<small style='display:block;color:#15803d;font-weight:700'>Marge: +{format_eur_cents(margin_cpm)} / 1.000 ({round(margin_cpm * 100 / adv_cpm) if adv_cpm else 0} %)</small>"
            f"<small style='display:block;color:#475569'>Ausl.: {st_imp['cnt']}{f' / {max_imp}' if max_imp else ''} · Umsatz {format_eur_micro(st_imp['adv_micro'])}</small>"
            if is_paid
            else f"<small style='display:block;color:#64748b'>Eigenwerbung · {st_imp['cnt']} Ausl.</small>"
        )

        table_rows.append(
            f'<tr>'
            f'<td>'
            f'<form id="{fid}" method="post" action="{prefix}/admin/ads/{cid}/update" data-admin-ajax></form>'
            f'<input form="{fid}" name="title" maxlength="120" value="{escape(row["title"], quote=True)}" required aria-label="Kampagnenname">'
            f'<input form="{fid}" name="advertiser_name" maxlength="120" value="{escape(row.get("advertiser_name") or "", quote=True)}" placeholder="Auftraggeber (optional)" style="font-size:12px">'
            f'<small style="display:block;color:#64748b">{preview_link} · {escape(str(row["created_at"])[:10])}</small>'
            f'</td>'
            f'<td style="white-space:nowrap">'
            f'<label style="display:flex;align-items:center;gap:5px;margin:2px 0;font-size:13px"><input form="{fid}" type="checkbox" name="play_before" value="1" {"checked" if row["play_before"] else ""} style="width:auto;margin:0"> Vor dem Video</label>'
            f'<label style="display:flex;align-items:center;gap:5px;margin:2px 0;font-size:13px"><input form="{fid}" type="checkbox" name="play_during" value="1" {"checked" if row["play_during"] else ""} style="width:auto;margin:0"> Zwischendurch</label>'
            f'<label style="display:flex;align-items:center;gap:5px;margin:2px 0;font-size:13px"><input form="{fid}" type="checkbox" name="play_after" value="1" {"checked" if row["play_after"] else ""} style="width:auto;margin:0"> Nach dem Video</label>'
            f'<label style="display:flex;align-items:center;gap:5px;margin:4px 0 0;font-size:12.5px;color:#9a3412;font-weight:700"><input form="{fid}" type="checkbox" name="is_premium_ad" value="1" {"checked" if row.get("is_premium_ad") else ""} style="width:auto;margin:0"> 👑 Premium-Werbung</label>'
            f'<label style="display:flex;align-items:center;gap:5px;margin:2px 0 0;font-size:12.5px;color:#166534;font-weight:700"><input form="{fid}" type="checkbox" name="is_paid_ad" value="1" {"checked" if is_paid else ""} style="width:auto;margin:0"> 💰 Bezahlte Werbung</label>'
            f'</td>'
            f'<td style="min-width:190px">'
            f'<label style="display:block;font-size:12px;margin:0">Auftraggeber (€/1.000)<input form="{fid}" name="advertiser_cpm_eur" value="{adv_cpm // 100},{adv_cpm % 100:02d}" style="width:96px"></label>'
            f'<label style="display:block;font-size:12px;margin:2px 0 0">Kanal (SAL Coins/1.000)<input form="{fid}" name="creator_cpm_coins" value="{cre_cpm // 100},{cre_cpm % 100:02d}" style="width:96px"></label>'
            f'<label style="display:block;font-size:12px;margin:2px 0 0">Max. Ausl. (0=∞)<input form="{fid}" type="number" name="max_impressions" min="0" max="100000000" value="{max_imp}" style="width:96px"></label>'
            f'{margin_html}'
            f'</td>'
            f'<td style="min-width:115px">'
            f'<label style="display:block;font-size:12px;margin:0">Gewicht (1–100)<input form="{fid}" type="number" name="priority" min="1" max="100" value="{prio}" required style="width:76px"></label>'
            f'<label style="display:block;font-size:12px;margin:2px 0 0">Skip ab (Sek.)<input form="{fid}" type="number" name="skip_after" min="0" max="60" value="{skip_after}" required style="width:76px"></label>'
            f'{chance_hint}'
            f'</td>'
            f'<td style="min-width:170px">'
            f'<input form="{fid}" type="url" name="click_url" maxlength="2000" value="{escape(row["click_url"] or "", quote=True)}" placeholder="https://..." aria-label="Zieladresse">'
            f'</td>'
            f'<td>{status_badge}</td>'
            f'<td><div class="user-actions">'
            f'<button form="{fid}" type="submit">Speichern</button><output data-admin-status></output>'
            f'<form method="post" action="{prefix}/admin/ads/{cid}/toggle" data-admin-ajax style="margin:0"><button type="submit" class="secondary">{"Pausieren" if row["active"] else "Aktivieren"}</button><output data-admin-status></output></form>'
            f'<form method="post" action="{prefix}/admin/ads/{cid}/delete" data-admin-ajax onsubmit="return confirm(\'Kampagne und Clip wirklich löschen?\')" style="margin:0"><button type="submit" class="danger">Löschen</button><output data-admin-status></output></form>'
            f'</div></td>'
            f'</tr>'
        )

    midroll_opts = ''.join(
        f'<option value="{val}" {"selected" if cfg["ads_midroll_mode"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ('off', 'Aus (nur Vor / Nach Video)'),
            ('interval', 'Feste Zeitabstände (alle X Sekunden)'),
            ('percent', 'Gleichmäßig in % (alle X % der Videolänge)'),
            ('even_count', 'Feste Anzahl Werbepausen (gleichmäßig verteilt)'),
        ]
    )
    selection_opts = ''.join(
        f'<option value="{val}" {"selected" if cfg["ads_selection_mode"] == val else ""}>{lbl}</option>'
        for val, lbl in [
            ('weighted', 'Zufällig nach Priorität (höhere Priorität läuft öfter)'),
            ('random', 'Gleichmäßiger Zufall (alle gleich oft)'),
            ('priority', 'Streng nach höchster Priorität'),
        ]
    )

    create_dialog = f'''
    <button type="button" data-dialog-open="ad-create-dialog">＋ Neue Werbekampagne</button>
    <dialog id="ad-create-dialog">
        <h2>Neue Werbekampagne erstellen</h2>
        <form method="post" action="{prefix}/admin/ads" enctype="multipart/form-data" data-admin-ajax data-admin-reset>
            <label>Kampagnenname<input name="title" maxlength="120" required placeholder="z. B. Sommer-Sale Spot"></label>
            <label>Werbeclip (MP4 oder WebM, max. 500 MiB)<input type="file" name="clip" accept="video/mp4,video/webm" required></label>
            <label>Zieladresse bei Klick (optional)<input type="url" name="click_url" maxlength="2000" placeholder="https://..."></label>
            <fieldset style="border:1px solid #cbd5e1;border-radius:10px;padding:10px 14px;margin:10px 0">
                <legend style="font-weight:700;font-size:13px;padding:0 6px">Platzierung (mehrfach wählbar)</legend>
                <label style="display:inline-flex;align-items:center;gap:6px;margin-right:14px"><input type="checkbox" name="play_before" value="1" checked style="width:auto;margin:0"> Vor dem Video</label>
                <label style="display:inline-flex;align-items:center;gap:6px;margin-right:14px"><input type="checkbox" name="play_during" value="1" style="width:auto;margin:0"> Zwischendurch (Mid-Roll)</label>
                <label style="display:inline-flex;align-items:center;gap:6px"><input type="checkbox" name="play_after" value="1" style="width:auto;margin:0"> Nach dem Video</label>
                <label style="display:flex;align-items:center;gap:6px;margin-top:8px;color:#9a3412;font-weight:700"><input type="checkbox" name="is_premium_ad" value="1" style="width:auto;margin:0"> 👑 Als Premium-Werbung markieren (wird auch Premium- &amp; VIP-Nutzern gezeigt)</label>
                <label style="display:flex;align-items:center;gap:6px;margin-top:6px;color:#166534;font-weight:700"><input type="checkbox" name="is_paid_ad" value="1" style="width:auto;margin:0"> 💰 Bezahlte Werbung (nur auf freigeschalteten Kanälen, Auslieferungen werden dokumentiert)</label>
            </fieldset>
            <fieldset style="border:1px solid #86efac;background:#f0fdf4;border-radius:10px;padding:10px 14px;margin:10px 0">
                <legend style="font-weight:700;font-size:13px;padding:0 6px;color:#166534">Vergütung &amp; Verlustschutz (bei bezahlter Werbung)</legend>
                <label style="margin:4px 0">Auftraggeber / Firma (für Nachweis)<input name="advertiser_name" maxlength="120" placeholder="z. B. Musterfirma GmbH"></label>
                <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px">
                    <label style="margin:4px 0">Auftraggeber zahlt (€ / 1.000)<input name="advertiser_cpm_eur" value="20,00" placeholder="20,00"></label>
                    <label style="margin:4px 0">Kanal erhält (SAL Coins / 1.000)<input name="creator_cpm_coins" value="12,00" placeholder="12,00"></label>
                    <label style="margin:4px 0">Max. Auslieferungen (0 = ∞)<input type="number" name="max_impressions" min="0" max="100000000" value="0"></label>
                </div>
                <small style="color:#166534">Verlustschutz aktiv: Die Kanal-Vergütung (SAL Coins) darf nie höher sein als der Auftraggeber-Preis.</small>
            </fieldset>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
                <label>Priorität / Gewichtung (1–100)<input type="number" name="priority" min="1" max="100" value="10" required></label>
                <label>Überspringbar ab (Sekunden)<input type="number" name="skip_after" min="0" max="60" value="0" required></label>
            </div>
            <small style="display:block;color:#64748b;margin-bottom:12px">Beispiel Priorität: Ein Spot mit Priorität 30 wird 3× öfter ausgespielt als ein Spot mit Priorität 10.</small>
            <div class="admin-dialog-actions">
                <button type="submit">Hochladen &amp; aktivieren</button>
                <button type="button" class="secondary" data-dialog-close>Abbrechen</button>
            </div>
            <output data-admin-status></output>
        </form>
    </dialog>
    '''

    return f'''
    <style>
    .ads-kpi-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:14px 0}}
    .ads-kpi{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px}}
    .ads-kpi small{{display:block;color:#64748b;font-size:12px}}
    .ads-kpi strong{{display:block;font-size:20px;margin-top:3px;color:#0f172a}}
    .ads-rules-box{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:14px 0}}
    .ads-rules-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-top:10px}}
    .ads-rules-grid label{{margin:0;font-size:13px;font-weight:600}}
    </style>

    <div class="admin-heading">
        <div>
            <h2>📢 Werbekampagnen</h2>
            <p>Steuere Pre-, Mid- und Post-Roll-Werbung, bezahlte Partner-Kampagnen mit Verlustschutz sowie dokumentierte Auslieferungen.</p>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <a class="button secondary" href="{prefix}/admin?section=monetization">🪙 SAL Coins &amp; Nachweise</a>
            <a class="button secondary" href="{prefix}/admin/ads/impressions.csv">⬇ Auslieferungen CSV</a>
            {create_dialog}
        </div>
    </div>

    <div class="ads-kpi-grid">
        <div class="ads-kpi"><small>Kampagnen gesamt</small><strong>{len(rows)}</strong></div>
        <div class="ads-kpi" style="background:#f0fdf4;border-color:#86efac"><small style="color:#166534">Aktiv</small><strong style="color:#15803d">{active_count}</strong></div>
        <div class="ads-kpi"><small>Vor / Zwischen / Nach</small><strong>{sum(1 for r in rows if r["active"] and r["play_before"])} / {sum(1 for r in rows if r["active"] and r["play_during"])} / {sum(1 for r in rows if r["active"] and r["play_after"])}</strong></div>
        <div class="ads-kpi"><small>Zwischenwerbung</small><strong>{escape({"off":"Aus","interval":f"Alle {cfg['ads_midroll_interval_sec']}s","percent":f"Alle {cfg['ads_midroll_percent']} %","even_count":f"{cfg['ads_midroll_breaks']}× gleichmäßig"}[cfg["ads_midroll_mode"]])}</strong></div>
    </div>

    <section class="ads-rules-box">
        <h3 style="margin:0 0 4px">⚙️ Ausspielungsregeln &amp; Werbepausen</h3>
        <small style="color:#64748b">Lege fest, wie viele Werbeclips vor, während und nach einem Video laufen und nach welcher Logik sie ausgewählt werden.</small>
        <form method="post" action="{prefix}/admin/ads/settings" data-admin-ajax style="margin:8px 0 0">
            <div class="ads-rules-grid">
                <label>Auswahl-Modus
                    <select name="ads_selection_mode">{selection_opts}</select>
                </label>
                <label>Clips vor dem Video (0–5)
                    <input type="number" name="ads_before_count" min="0" max="5" value="{cfg['ads_before_count']}" required>
                </label>
                <label>Clips nach dem Video (0–5)
                    <input type="number" name="ads_after_count" min="0" max="5" value="{cfg['ads_after_count']}" required>
                </label>
                <label>Zwischenwerbung (Mid-Roll)
                    <select name="ads_midroll_mode" id="ads-midroll-mode">{midroll_opts}</select>
                </label>
                <label data-midroll-field="interval">Zeitabstand in Sekunden (z. B. 300 = 5 Min.)
                    <input type="number" name="ads_midroll_interval_sec" min="30" max="7200" value="{cfg['ads_midroll_interval_sec']}" required>
                </label>
                <label data-midroll-field="percent">Prozent-Abstand (z. B. 25 % → bei 25/50/75 %)
                    <input type="number" name="ads_midroll_percent" min="5" max="50" value="{cfg['ads_midroll_percent']}" required>
                </label>
                <label data-midroll-field="even_count">Anzahl gleichmäßiger Pausen (1–10)
                    <input type="number" name="ads_midroll_breaks" min="1" max="10" value="{cfg['ads_midroll_breaks']}" required>
                </label>
                <label data-midroll-field="clips">Clips pro Zwischenpause (1–5)
                    <input type="number" name="ads_midroll_clips_per_break" min="1" max="5" value="{cfg['ads_midroll_clips_per_break']}" required>
                </label>
            </div>
            <div style="margin-top:12px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
                <button type="submit">Regeln speichern</button>
                <output data-admin-status></output>
            </div>
        </form>
    </section>

    <div class="user-filter" style="margin:14px 0!important">
        <input type="search" data-admin-search="ads-table" placeholder="Kampagne oder Zieladresse filtern …" aria-label="Kampagnen filtern">
    </div>

    <div class="table-scroll">
        <table id="ads-table" style="min-width:1050px">
            <thead>
                <tr>
                    <th>Kampagne &amp; Auftraggeber</th>
                    <th>Platzierung &amp; Typ</th>
                    <th>Bezahlte Werbung (CPM / Marge)</th>
                    <th>Priorität &amp; Skip</th>
                    <th>Zieladresse</th>
                    <th>Status</th>
                    <th>Aktionen</th>
                </tr>
            </thead>
            <tbody>{''.join(table_rows) or '<tr><td colspan="7">Noch keine Werbekampagnen angelegt. Klicke oben auf „＋ Neue Werbekampagne“.</td></tr>'}</tbody>
        </table>
    </div>

    <script>
    (() => {{
        const syncMidrollFields = () => {{
            const sel = document.getElementById('ads-midroll-mode');
            if (!sel) return;
            const mode = sel.value;
            document.querySelectorAll('[data-midroll-field]').forEach(el => {{
                const kind = el.dataset.midrollField;
                if (kind === 'clips') el.hidden = mode === 'off';
                else el.hidden = kind !== mode;
            }});
        }};
        document.addEventListener('change', e => {{ if (e.target.id === 'ads-midroll-mode') syncMidrollFields(); }});
        document.addEventListener('admin:refreshed', syncMidrollFields);
        syncMidrollFields();
    }})();
    </script>
    '''


def install_ads(app, database, current, page, prefix):
    def require_admin(request):
        user = current(request)
        if not user or request.session.get('impersonator_id') or (not user['is_admin'] and request.session.get('admin_until', 0) <= time.time()):
            raise HTTPException(403, 'Administratoranmeldung erforderlich.')
        return user

    @app.get('/admin/ads')
    def campaigns(request: Request):
        require_admin(request)
        return RedirectResponse(prefix + '/admin?section=ads', status_code=303)

    @app.post('/admin/ads/settings')
    def save_ad_settings(
        request: Request,
        ads_before_count: int = Form(1),
        ads_after_count: int = Form(1),
        ads_midroll_mode: str = Form('off'),
        ads_midroll_interval_sec: int = Form(300),
        ads_midroll_percent: int = Form(25),
        ads_midroll_breaks: int = Form(2),
        ads_midroll_clips_per_break: int = Form(1),
        ads_selection_mode: str = Form('weighted'),
    ):
        require_admin(request)
        if not 0 <= ads_before_count <= 5 or not 0 <= ads_after_count <= 5:
            raise HTTPException(422, 'Clip-Anzahl vor/nach Video muss zwischen 0 und 5 liegen.')
        if ads_midroll_mode not in {'off', 'interval', 'percent', 'even_count'}:
            raise HTTPException(422, 'Ungültiger Zwischenwerbungs-Modus.')
        if not 30 <= ads_midroll_interval_sec <= 7200:
            raise HTTPException(422, 'Zeitabstand muss zwischen 30 und 7200 Sekunden liegen.')
        if not 5 <= ads_midroll_percent <= 50:
            raise HTTPException(422, 'Prozentabstand muss zwischen 5 % und 50 % liegen.')
        if not 1 <= ads_midroll_breaks <= 10:
            raise HTTPException(422, 'Anzahl der Pausen muss zwischen 1 und 10 liegen.')
        if not 1 <= ads_midroll_clips_per_break <= 5:
            raise HTTPException(422, 'Clips pro Pause muss zwischen 1 und 5 liegen.')
        if ads_selection_mode not in {'weighted', 'random', 'priority'}:
            raise HTTPException(422, 'Ungültiger Auswahl-Modus.')

        pairs = [
            ('ads_before_count', str(ads_before_count)),
            ('ads_after_count', str(ads_after_count)),
            ('ads_midroll_mode', ads_midroll_mode),
            ('ads_midroll_interval_sec', str(ads_midroll_interval_sec)),
            ('ads_midroll_percent', str(ads_midroll_percent)),
            ('ads_midroll_breaks', str(ads_midroll_breaks)),
            ('ads_midroll_clips_per_break', str(ads_midroll_clips_per_break)),
            ('ads_selection_mode', ads_selection_mode),
        ]
        with database() as db:
            for k, v in pairs:
                db.execute(
                    'INSERT INTO video_settings(key,value) VALUES (?,?) '
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                    (k, v),
                )
        return JSONResponse({'ok': True, 'message': 'Werberegeln gespeichert.'})

    @app.post('/admin/ads')
    async def upload(
        request: Request,
        title: str = Form(...),
        position: str = Form(''),
        play_before: str = Form(''),
        play_during: str = Form(''),
        play_after: str = Form(''),
        is_premium_ad: str = Form(''),
        is_paid_ad: str = Form(''),
        advertiser_name: str = Form(''),
        advertiser_cpm_eur: str = Form('0'),
        creator_cpm_coins: str = Form('0'),
        max_impressions: int = Form(0),
        priority: int = Form(10),
        skip_after: int = Form(0),
        clip: UploadFile = File(...),
        click_url: str = Form(''),
    ):
        require_admin(request)
        title = title.strip()
        click_url = _validate_click_url(click_url)
        suffix = Path(clip.filename or '').suffix.lower()
        if not 1 <= len(title) <= 120 or suffix not in {'.mp4', '.webm'}:
            raise HTTPException(422, 'Bitte Namen und MP4- oder WebM-Datei prüfen.')
        if not 1 <= priority <= 100:
            raise HTTPException(422, 'Priorität muss zwischen 1 und 100 liegen.')
        if not 0 <= skip_after <= 60:
            raise HTTPException(422, 'Überspringbar-Zeit muss zwischen 0 und 60 Sekunden liegen.')

        p_before = 1 if play_before in {'1', 'true', 'on', 'yes'} else 0
        p_during = 1 if play_during in {'1', 'true', 'on', 'yes'} else 0
        p_after = 1 if play_after in {'1', 'true', 'on', 'yes'} else 0
        p_prem = 1 if is_premium_ad in {'1', 'true', 'on', 'yes'} else 0
        p_paid = 1 if is_paid_ad in {'1', 'true', 'on', 'yes'} else 0
        adv_cpm = _parse_money_cents(advertiser_cpm_eur, 'Auftraggeber-Preis') if p_paid else 0
        cre_cpm = _parse_money_cents(creator_cpm_coins, 'Kanal-Vergütung') if p_paid else 0
        _validate_paid_ad_pricing(p_paid, adv_cpm, cre_cpm, max_impressions)
        # Abwärtskompatibilität für Legacy-Formulare mit `position`
        if not (p_before or p_during or p_after) and position in {'before', 'after', 'during', 'all'}:
            p_before = 1 if position in {'before', 'all'} else 0
            p_during = 1 if position in {'during', 'all'} else 0
            p_after = 1 if position in {'after', 'all'} else 0
        if not (p_before or p_during or p_after):
            raise HTTPException(422, 'Bitte mindestens eine Platzierung (Vor, Zwischendurch oder Nach) auswählen.')
        legacy_pos = _placement_to_legacy_position(p_before, p_during, p_after)

        AD_DIR.mkdir(parents=True, exist_ok=True)
        name = secrets.token_hex(16) + suffix
        path = AD_DIR / name
        total = 0
        try:
            with path.open('xb') as target:
                while chunk := await clip.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_SIZE:
                        raise HTTPException(413, 'Werbeclip ist zu groß.')
                    target.write(chunk)
            if not total:
                raise HTTPException(422, 'Die Datei ist leer.')
            with database() as db:
                ensure_ad_tables(db)
                db.execute(
                    'INSERT INTO ad_campaigns(title,filename,position,click_url,play_before,play_during,play_after,is_premium_ad,is_paid_ad,advertiser_name,advertiser_cpm_cents,creator_cpm_cents,max_impressions,priority,skip_after) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (title, name, legacy_pos, click_url, p_before, p_during, p_after, p_prem, p_paid, advertiser_name.strip()[:120], adv_cpm, cre_cpm, max_impressions, priority, skip_after),
                )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            await clip.close()
        return RedirectResponse(prefix + '/admin?section=ads', status_code=303)

    @app.post('/admin/ads/{campaign_id}/update')
    def update_campaign(
        campaign_id: int,
        request: Request,
        title: str = Form(...),
        play_before: str = Form(''),
        play_during: str = Form(''),
        play_after: str = Form(''),
        is_premium_ad: str = Form(''),
        is_paid_ad: str = Form(''),
        advertiser_name: str = Form(''),
        advertiser_cpm_eur: str = Form('0'),
        creator_cpm_coins: str = Form('0'),
        max_impressions: int = Form(0),
        priority: int = Form(10),
        skip_after: int = Form(0),
        click_url: str = Form(''),
    ):
        require_admin(request)
        clean_title = title.strip()
        if not 1 <= len(clean_title) <= 120:
            raise HTTPException(422, 'Bitte einen gültigen Kampagnennamen eingeben.')
        clean_url = _validate_click_url(click_url)
        if not 1 <= priority <= 100:
            raise HTTPException(422, 'Priorität muss zwischen 1 und 100 liegen.')
        if not 0 <= skip_after <= 60:
            raise HTTPException(422, 'Skip-Zeit muss zwischen 0 und 60 Sekunden liegen.')
        p_before = 1 if play_before in {'1', 'true', 'on', 'yes'} else 0
        p_during = 1 if play_during in {'1', 'true', 'on', 'yes'} else 0
        p_after = 1 if play_after in {'1', 'true', 'on', 'yes'} else 0
        p_prem = 1 if is_premium_ad in {'1', 'true', 'on', 'yes'} else 0
        p_paid = 1 if is_paid_ad in {'1', 'true', 'on', 'yes'} else 0
        adv_cpm = _parse_money_cents(advertiser_cpm_eur, 'Auftraggeber-Preis') if p_paid else 0
        cre_cpm = _parse_money_cents(creator_cpm_coins, 'Kanal-Vergütung') if p_paid else 0
        _validate_paid_ad_pricing(p_paid, adv_cpm, cre_cpm, max_impressions)
        if not (p_before or p_during or p_after):
            raise HTTPException(422, 'Mindestens eine Platzierung (Vor, Zwischendurch oder Nach) muss aktiv sein.')
        legacy_pos = _placement_to_legacy_position(p_before, p_during, p_after)
        with database() as db:
            ensure_ad_tables(db)
            cur = db.execute(
                'UPDATE ad_campaigns SET title=?, position=?, click_url=?, play_before=?, play_during=?, play_after=?, is_premium_ad=?, is_paid_ad=?, advertiser_name=?, advertiser_cpm_cents=?, creator_cpm_cents=?, max_impressions=?, priority=?, skip_after=? WHERE id=?',
                (clean_title, legacy_pos, clean_url, p_before, p_during, p_after, p_prem, p_paid, advertiser_name.strip()[:120], adv_cpm, cre_cpm, max_impressions, priority, skip_after, campaign_id),
            )
            if not cur.rowcount:
                raise HTTPException(404)
        return JSONResponse({'ok': True, 'message': 'Kampagne gespeichert.'})

    @app.post('/admin/ads/{campaign_id}/link')
    def update_link(campaign_id: int, request: Request, click_url: str = Form('')):
        require_admin(request)
        clean_url = _validate_click_url(click_url)
        with database() as db:
            if not db.execute('UPDATE ad_campaigns SET click_url=? WHERE id=?', (clean_url, campaign_id)).rowcount:
                raise HTTPException(404)
        return RedirectResponse(prefix + '/admin?section=ads', status_code=303)

    @app.post('/admin/ads/{campaign_id}/toggle')
    def toggle(campaign_id: int, request: Request):
        require_admin(request)
        with database() as db:
            if not db.execute('UPDATE ad_campaigns SET active=1-active WHERE id=?', (campaign_id,)).rowcount:
                raise HTTPException(404)
        return RedirectResponse(prefix + '/admin?section=ads', status_code=303)

    @app.post('/admin/ads/{campaign_id}/delete')
    def delete(campaign_id: int, request: Request):
        require_admin(request)
        with database() as db:
            row = db.execute('SELECT filename FROM ad_campaigns WHERE id=?', (campaign_id,)).fetchone()
            if not row:
                raise HTTPException(404)
            db.execute('DELETE FROM ad_campaigns WHERE id=?', (campaign_id,))
        name = row['filename']
        if Path(name).name == name:
            (AD_DIR / name).unlink(missing_ok=True)
        return RedirectResponse(prefix + '/admin?section=ads', status_code=303)

    @app.get('/ads/{campaign_id}/media')
    def ad_media(campaign_id: int):
        with database() as db:
            row = db.execute('SELECT filename FROM ad_campaigns WHERE id=? AND active=1', (campaign_id,)).fetchone()
        if not row or Path(row['filename']).name != row['filename']:
            raise HTTPException(404)
        path = AD_DIR / row['filename']
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type='video/webm' if path.suffix == '.webm' else 'video/mp4', headers={'X-Content-Type-Options': 'nosniff'})
