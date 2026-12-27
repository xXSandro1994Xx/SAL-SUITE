"""SAL Coins (70/30 Kanal-Mitgliedschafts-Split), bezahlte Werbung (CPM + Verlustschutz) und Auslieferungs-Dokumentation."""
import csv
import hashlib
import hmac
import io
import os
import secrets
import time
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from fastapi import Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

# 1,00 EUR = 1,00 SAL Coins (gespeichert in Cent-Einheiten für 100 % exakte Ganzzahlrechnung)
CREATOR_MEMBERSHIP_SHARE_PCT = 70
PLATFORM_MEMBERSHIP_SHARE_PCT = 30


def format_sal_coins(cents: int) -> str:
    sign = "-" if int(cents or 0) < 0 else ""
    val = abs(int(cents or 0))
    return f"{sign}{val // 100},{val % 100:02d} SAL Coins"


def format_eur_cents(cents: int) -> str:
    sign = "-" if int(cents or 0) < 0 else ""
    val = abs(int(cents or 0))
    return f"{sign}{val // 100},{val % 100:02d} €"


def format_eur_micro(micro_cents: int) -> str:
    """Formatiert Tausendstel-Cent (1000 micro_cents = 1 Cent = 0,01 €) auf 4 Nachkommastellen."""
    eur = (int(micro_cents or 0)) / 100_000.0
    return f"{eur:.4f}".replace(".", ",") + " €"


def format_coins_micro(micro_cents: int) -> str:
    coins = (int(micro_cents or 0)) / 100_000.0
    return f"{coins:.4f}".replace(".", ",") + " SAL Coins"


def split_channel_membership_amount(gross_cents: int) -> Tuple[int, int]:
    """Teilt Bruttobetrag exakt 70 % Kanal-Inhaber (SAL Coins) / 30 % Plattform (EUR) auf."""
    gross = max(0, int(gross_cents or 0))
    creator_cents = (gross * CREATOR_MEMBERSHIP_SHARE_PCT + 50) // 100
    platform_cents = gross - creator_cents
    return creator_cents, platform_cents


_PG_MONETIZATION_READY = False
_PG_MONETIZATION_LOCK = __import__("threading").Lock()


def ensure_monetization_tables(db) -> None:
    global _PG_MONETIZATION_READY
    is_pg = hasattr(db, "_pool")
    if is_pg and _PG_MONETIZATION_READY:
        return
    if is_pg:
        _PG_MONETIZATION_LOCK.acquire()
        if _PG_MONETIZATION_READY:
            _PG_MONETIZATION_LOCK.release()
            return
    try:
        _ensure_monetization_tables_inner(db)
        if is_pg:
            _PG_MONETIZATION_READY = True
    finally:
        if is_pg:
            _PG_MONETIZATION_LOCK.release()


def _ensure_monetization_tables_inner(db) -> None:
    ch_cols = {r["name"] for r in db.execute("PRAGMA table_info(channels)")}
    if ch_cols:
        if "paid_ads_enabled" not in ch_cols:
            db.execute("ALTER TABLE channels ADD COLUMN paid_ads_enabled INTEGER NOT NULL DEFAULT 0")
        if "monetize_ads_active" not in ch_cols:
            db.execute("ALTER TABLE channels ADD COLUMN monetize_ads_active INTEGER NOT NULL DEFAULT 1")
        if "ad_pending_micro_cents" not in ch_cols:
            db.execute("ALTER TABLE channels ADD COLUMN ad_pending_micro_cents INTEGER NOT NULL DEFAULT 0")

    # SAL Coins Ledger (jede Gutschrift / Auszahlung unveränderlich protokolliert)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sal_coin_ledger (
            id INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('channel_membership', 'paid_ad', 'payout', 'adjustment')),
            reference_key TEXT NOT NULL UNIQUE,
            gross_cents INTEGER NOT NULL DEFAULT 0,
            platform_fee_cents INTEGER NOT NULL DEFAULT 0,
            coins_cents INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_sal_coin_ledger_channel ON sal_coin_ledger(channel_id, id DESC)"
    )

    # Revisionssichere Dokumentation aller Werbeauslieferungen (insbesondere bezahlte Werbung)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS ad_impressions (
            id INTEGER PRIMARY KEY,
            campaign_id INTEGER NOT NULL,
            campaign_title TEXT NOT NULL DEFAULT '',
            advertiser_name TEXT NOT NULL DEFAULT '',
            video_id TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            placement TEXT NOT NULL DEFAULT 'before',
            is_paid_ad INTEGER NOT NULL DEFAULT 0,
            impression_token TEXT NOT NULL UNIQUE,
            viewer_hash TEXT NOT NULL DEFAULT '',
            advertiser_revenue_micro INTEGER NOT NULL DEFAULT 0,
            creator_payout_micro INTEGER NOT NULL DEFAULT 0,
            platform_margin_micro INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ad_impressions_campaign ON ad_impressions(campaign_id, created_at DESC)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ad_impressions_channel ON ad_impressions(channel_id, created_at DESC)"
    )


def credit_channel_membership_coins(db, membership_id: int) -> Dict[str, Any]:
    """Schreibt dem Kanal-Inhaber einmalig 70 % in SAL Coins gut und dokumentiert 30 % Plattform-Anteil."""
    ensure_monetization_tables(db)
    cm = db.execute(
        """
        SELECT m.*, c.user_id AS owner_user_id, c.title AS channel_title, t.title AS tier_title, u.username AS buyer_name
        FROM channel_memberships m
        JOIN channels c ON c.id = m.channel_id
        JOIN channel_membership_tiers t ON t.id = m.tier_id
        JOIN users u ON u.id = m.user_id
        WHERE m.id = ?
        """,
        (membership_id,),
    ).fetchone()
    if not cm:
        return {"credited": False, "reason": "missing"}

    ref_key = f"chm:{membership_id}"
    exists = db.execute("SELECT id FROM sal_coin_ledger WHERE reference_key=?", (ref_key,)).fetchone()
    if exists:
        return {"credited": False, "reason": "duplicate"}

    gross_cents = int(cm["amount_cents"] or 0)
    creator_cents, platform_cents = split_channel_membership_amount(gross_cents)
    note = (
        f"Kanal-Mitgliedschaft ({cm['tier_title']}) von {cm['buyer_name']} "
        f"· Brutto {format_eur_cents(gross_cents)} → 70 % ({format_sal_coins(creator_cents)}) / 30 % Plattform ({format_eur_cents(platform_cents)})"
    )
    db.execute(
        """
        INSERT INTO sal_coin_ledger (channel_id, user_id, source, reference_key, gross_cents, platform_fee_cents, coins_cents, note)
        VALUES (?, ?, 'channel_membership', ?, ?, ?, ?, ?)
        """,
        (cm["channel_id"], cm["owner_user_id"], ref_key, gross_cents, platform_cents, creator_cents, note),
    )
    return {
        "credited": True,
        "gross_cents": gross_cents,
        "creator_coins_cents": creator_cents,
        "platform_fee_cents": platform_cents,
    }


def _impression_secret() -> bytes:
    raw = os.environ.get("SAL_VIDEO_SESSION_SECRET", "sal-video-fallback-secret")
    return hashlib.sha256(("sal-ad-impression:" + raw).encode()).digest()


def make_impression_token(campaign_id: int, video_id: str, channel_id: int, placement: str) -> str:
    ts = int(time.time())
    nonce = secrets.token_hex(6)
    payload = f"{campaign_id}:{video_id}:{channel_id}:{placement}:{ts}:{nonce}"
    sig = hmac.new(_impression_secret(), payload.encode(), hashlib.sha256).hexdigest()[:20]
    return f"{payload}:{sig}"


def verify_impression_token(token: str) -> Optional[Dict[str, Any]]:
    parts = (token or "").strip().split(":")
    if len(parts) != 7:
        return None
    cid_s, vid, ch_s, placement, ts_s, nonce, sig = parts
    if not (cid_s.isdigit() and ch_s.isdigit() and ts_s.isdigit()):
        return None
    if placement not in ("before", "midroll", "after"):
        return None
    ts = int(ts_s)
    # Token 4 Stunden gültig
    if abs(int(time.time()) - ts) > 14400:
        return None
    payload = f"{cid_s}:{vid}:{ch_s}:{placement}:{ts_s}:{nonce}"
    expected = hmac.new(_impression_secret(), payload.encode(), hashlib.sha256).hexdigest()[:20]
    if not hmac.compare_digest(sig, expected):
        return None
    return {
        "campaign_id": int(cid_s),
        "video_id": vid,
        "channel_id": int(ch_s),
        "placement": placement,
        "token": token.strip(),
    }


def record_ad_impression(db, token: str, viewer_identifier: str) -> Dict[str, Any]:
    """Dokumentiert eine echte Werbeauslieferung revisionssicher und vergütet bei bezahlter Werbung SAL Coins."""
    ensure_monetization_tables(db)
    parsed = verify_impression_token(token)
    if not parsed:
        raise HTTPException(400, "Ungültiges oder abgelaufenes Auslieferungs-Token.")

    cid = parsed["campaign_id"]
    vid = parsed["video_id"]
    ch_id = parsed["channel_id"]
    placement = parsed["placement"]

    if db.execute("SELECT 1 FROM ad_impressions WHERE impression_token=?", (parsed["token"],)).fetchone():
        return {"ok": True, "recorded": False, "reason": "already_recorded"}

    campaign = db.execute("SELECT * FROM ad_campaigns WHERE id=?", (cid,)).fetchone()
    if not campaign:
        raise HTTPException(404, "Kampagne nicht gefunden.")
    channel = db.execute("SELECT id, user_id, paid_ads_enabled, monetize_ads_active, ad_pending_micro_cents FROM channels WHERE id=?", (ch_id,)).fetchone()
    if not channel:
        raise HTTPException(404, "Kanal nicht gefunden.")
    from modules.packages import channel_has_paid_ads_privilege, ensure_package_tables
    ensure_package_tables(db)
    video_row = db.execute("SELECT paid_ads_enabled FROM videos WHERE id=? AND channel_id=?", (vid, ch_id)).fetchone()
    video_ads_on = bool(video_row["paid_ads_enabled"]) if video_row else True
    is_paid = bool(campaign["is_paid_ad"]) and channel_has_paid_ads_privilege(db, channel) and bool(channel["monetize_ads_active"]) and video_ads_on
    max_imp = int(campaign["max_impressions"] or 0)
    if is_paid and max_imp > 0:
        delivered = db.execute("SELECT count(*) FROM ad_impressions WHERE campaign_id=? AND is_paid_ad=1", (cid,)).fetchone()[0]
        if delivered >= max_imp:
            return {"ok": True, "recorded": False, "reason": "budget_exhausted"}

    # Pro 1000 Auslieferungen = CPM in Cent -> pro 1 Auslieferung = exakt CPM in Tausendstel-Cent (micro_cents)
    # Beispiel: 20,00 € CPM = 2000 Cent / 1000 = 2,000 Cent = 2000 micro_cents pro Impression!
    adv_micro = max(0, int(campaign["advertiser_cpm_cents"] or 0)) if is_paid else 0
    cre_micro = max(0, int(campaign["creator_cpm_cents"] or 0)) if is_paid else 0
    # Zusätzlicher Verlustschutz auch bei der Verbuchung
    if cre_micro > adv_micro:
        cre_micro = adv_micro
    margin_micro = max(0, adv_micro - cre_micro)

    viewer_hash = hashlib.sha256(f"{viewer_identifier}:{time.strftime('%Y-%m-%d')}".encode()).hexdigest()[:16]

    db.execute(
        """
        INSERT INTO ad_impressions (
            campaign_id, campaign_title, advertiser_name, video_id, channel_id, placement,
            is_paid_ad, impression_token, viewer_hash,
            advertiser_revenue_micro, creator_payout_micro, platform_margin_micro
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cid,
            campaign["title"],
            campaign["advertiser_name"] or "",
            vid,
            ch_id,
            placement,
            1 if is_paid else 0,
            parsed["token"],
            viewer_hash,
            adv_micro,
            cre_micro,
            margin_micro,
        ),
    )

    credited_coins_cents = 0
    if is_paid and cre_micro > 0:
        total_micro = int(channel["ad_pending_micro_cents"] or 0) + cre_micro
        whole_cents = total_micro // 1000
        rest_micro = total_micro % 1000
        db.execute("UPDATE channels SET ad_pending_micro_cents=? WHERE id=?", (rest_micro, ch_id))
        if whole_cents > 0:
            credited_coins_cents = whole_cents
            gross_for_entry = (adv_micro * whole_cents) // max(1, cre_micro)
            fee_for_entry = max(0, gross_for_entry - whole_cents)
            ref_key = f"adimp:{parsed['token']}"
            db.execute(
                """
                INSERT OR IGNORE INTO sal_coin_ledger (
                    channel_id, user_id, source, reference_key, gross_cents, platform_fee_cents, coins_cents, note
                ) VALUES (?, ?, 'paid_ad', ?, ?, ?, ?, ?)
                """,
                (
                    ch_id,
                    channel["user_id"],
                    ref_key,
                    gross_for_entry,
                    fee_for_entry,
                    whole_cents,
                    f"Bezahlte Werbung ({campaign['title']}) · Auslieferung dokumentiert",
                ),
            )

    return {
        "ok": True,
        "recorded": True,
        "is_paid_ad": is_paid,
        "advertiser_revenue_micro": adv_micro,
        "creator_payout_micro": cre_micro,
        "platform_margin_micro": margin_micro,
        "credited_coins_cents": credited_coins_cents,
    }


def channel_coin_summary(db, channel_id: int) -> Dict[str, Any]:
    ensure_monetization_tables(db)
    row = db.execute(
        """
        SELECT
            COALESCE(SUM(coins_cents), 0) AS balance_cents,
            COALESCE(SUM(CASE WHEN source='channel_membership' THEN coins_cents ELSE 0 END), 0) AS membership_coins,
            COALESCE(SUM(CASE WHEN source='paid_ad' THEN coins_cents ELSE 0 END), 0) AS ad_coins,
            COALESCE(SUM(CASE WHEN source='payout' THEN -coins_cents ELSE 0 END), 0) AS paid_out_coins,
            COALESCE(SUM(platform_fee_cents), 0) AS platform_fee_cents
        FROM sal_coin_ledger
        WHERE channel_id = ?
        """,
        (channel_id,),
    ).fetchone()
    from modules.packages import channel_has_paid_ads_privilege, ensure_package_tables
    ensure_package_tables(db)
    ch = db.execute("SELECT user_id, paid_ads_enabled, monetize_ads_active, ad_pending_micro_cents FROM channels WHERE id=?", (channel_id,)).fetchone()
    imp_row = db.execute(
        """
        SELECT COUNT(*) AS cnt,
               COALESCE(SUM(creator_payout_micro), 0) AS cre_micro,
               COALESCE(SUM(advertiser_revenue_micro), 0) AS adv_micro
        FROM ad_impressions
        WHERE channel_id = ? AND is_paid_ad = 1
        """,
        (channel_id,),
    ).fetchone()
    return {
        "balance_cents": int(row["balance_cents"] or 0),
        "membership_coins": int(row["membership_coins"] or 0),
        "ad_coins": int(row["ad_coins"] or 0),
        "paid_out_coins": int(row["paid_out_coins"] or 0),
        "platform_fee_cents": int(row["platform_fee_cents"] or 0),
        "pending_micro_cents": int(ch["ad_pending_micro_cents"] or 0) if ch else 0,
        "paid_ads_enabled": channel_has_paid_ads_privilege(db, ch),
        "monetize_ads_active": bool(ch["monetize_ads_active"]) if ch else False,
        "paid_impressions": int(imp_row["cnt"] or 0),
        "paid_ad_creator_micro": int(imp_row["cre_micro"] or 0),
    }


def render_monetization_admin_section(db, prefix: str = "/SALVideos") -> str:
    ensure_monetization_tables(db)
    totals = db.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN source='channel_membership' THEN gross_cents ELSE 0 END), 0) AS mem_gross,
            COALESCE(SUM(CASE WHEN source='channel_membership' THEN platform_fee_cents ELSE 0 END), 0) AS mem_platform,
            COALESCE(SUM(CASE WHEN source='channel_membership' THEN coins_cents ELSE 0 END), 0) AS mem_creator,
            COALESCE(SUM(coins_cents), 0) AS open_coins_liability
        FROM sal_coin_ledger
        """
    ).fetchone()
    ad_totals = db.execute(
        """
        SELECT
            COUNT(*) AS imp_count,
            COALESCE(SUM(advertiser_revenue_micro), 0) AS adv_micro,
            COALESCE(SUM(creator_payout_micro), 0) AS cre_micro,
            COALESCE(SUM(platform_margin_micro), 0) AS margin_micro
        FROM ad_impressions WHERE is_paid_ad = 1
        """
    ).fetchone()

    channels = db.execute(
        """
        SELECT c.id, c.title, c.name, c.memberships_enabled, c.paid_ads_enabled, c.ad_pending_micro_cents,
               u.username,
               COALESCE((SELECT SUM(coins_cents) FROM sal_coin_ledger l WHERE l.channel_id=c.id), 0) AS balance_cents,
               COALESCE((SELECT SUM(coins_cents) FROM sal_coin_ledger l WHERE l.channel_id=c.id AND l.source='channel_membership'), 0) AS mem_coins,
               COALESCE((SELECT COUNT(*) FROM ad_impressions i WHERE i.channel_id=c.id AND i.is_paid_ad=1), 0) AS paid_imps,
               COALESCE((SELECT SUM(creator_payout_micro) FROM ad_impressions i WHERE i.channel_id=c.id AND i.is_paid_ad=1), 0) AS ad_micro
        FROM channels c
        JOIN users u ON u.id = c.user_id
        ORDER BY balance_cents DESC, c.title COLLATE NOCASE
        """
    ).fetchall()

    recent_impressions = db.execute(
        """
        SELECT i.*, c.title AS channel_title, v.title AS video_title
        FROM ad_impressions i
        LEFT JOIN channels c ON c.id = i.channel_id
        LEFT JOIN videos v ON v.id = i.video_id
        WHERE i.is_paid_ad = 1
        ORDER BY i.id DESC LIMIT 50
        """
    ).fetchall()

    ch_rows = ""
    for ch in channels:
        bal = int(ch["balance_cents"] or 0)
        payout_form = (
            f'<form method="post" action="{prefix}/admin/monetization/payout/{ch["id"]}" data-admin-ajax style="margin:0;display:flex;gap:6px;align-items:center">'
            f'<input name="amount_eur" value="{bal // 100},{bal % 100:02d}" style="width:90px" required aria-label="Auszahlung SAL Coins">'
            f'<button type="submit">Auszahlung buchen</button><output data-admin-status></output></form>'
            if bal > 0
            else "<small style='color:#64748b'>Kein Guthaben</small>"
        )
        ch_rows += (
            f"<tr>"
            f"<td><strong>{escape(ch['title'])}</strong><br><small>@{escape(ch['name'])} · {escape(ch['username'])}</small></td>"
            f"<td>{'★ Ja' if ch['memberships_enabled'] else 'Nein'} / {'💰 Ja' if ch['paid_ads_enabled'] else 'Nein'}</td>"
            f"<td>{format_sal_coins(ch['mem_coins'])}</td>"
            f"<td>{ch['paid_imps']} Ausl. · {format_coins_micro(ch['ad_micro'])}</td>"
            f"<td><strong>{format_sal_coins(bal)}</strong></td>"
            f"<td>{payout_form}</td>"
            f"</tr>"
        )

    imp_rows = "".join(
        f"<tr>"
        f"<td style='white-space:nowrap'>{escape(str(r['created_at'])[:19])}</td>"
        f"<td><strong>{escape(r['campaign_title'])}</strong><br><small>{escape(r['advertiser_name'] or '–')}</small></td>"
        f"<td>{escape(r['channel_title'] or '-')}</td>"
        f"<td>{escape((r['video_title'] or r['video_id'])[:60])}</td>"
        f"<td>{escape(r['placement'])}</td>"
        f"<td>{format_eur_micro(r['advertiser_revenue_micro'])}</td>"
        f"<td>{format_coins_micro(r['creator_payout_micro'])}</td>"
        f"<td style='color:#15803d;font-weight:700'>{format_eur_micro(r['platform_margin_micro'])}</td>"
        f"</tr>"
        for r in recent_impressions
    )

    return f"""
    <style>
    .mon-kpi-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:14px 0}}
    .mon-kpi{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px}}
    .mon-kpi small{{display:block;color:#64748b;font-size:12px}}
    .mon-kpi strong{{display:block;font-size:19px;margin-top:4px;color:#0f172a}}
    </style>

    <div class="admin-heading">
        <div>
            <h2>🪙 SAL Coins, 70/30-Abrechnung &amp; Werbe-Nachweise</h2>
            <p>Umrechnung: <strong>1,00 € = 1,00 SAL Coins</strong> · Kanal-Mitgliedschaften: <strong>70 % Kanal (SAL Coins) / 30 % Plattform</strong> · Dokumentierte Auslieferungen bezahlter Werbung.</p>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
            <a class="button" href="{prefix}/admin?section=users&amp;tab=paypal">💳 PayPal-Aufladepakete &amp; Auto-Setup</a>
            <a class="button" href="{prefix}/admin/ads/impressions.csv">⬇ Nachweis-CSV herunterladen</a>
        </div>
    </div>

    <div class="mon-kpi-grid">
        <div class="mon-kpi"><small>Kanal-Mitgliedschaften (Brutto)</small><strong>{format_eur_cents(totals['mem_gross'])}</strong></div>
        <div class="mon-kpi" style="background:#f0fdf4;border-color:#86efac"><small style="color:#166534">Dein 30%-Anteil (Mitgliedschaften)</small><strong style="color:#15803d">{format_eur_cents(totals['mem_platform'])}</strong></div>
        <div class="mon-kpi"><small>Bezahlte Auslieferungen</small><strong>{ad_totals['imp_count']}</strong></div>
        <div class="mon-kpi"><small>Auftraggeber-Umsatz (Werbung)</small><strong>{format_eur_micro(ad_totals['adv_micro'])}</strong></div>
        <div class="mon-kpi" style="background:#f0fdf4;border-color:#86efac"><small style="color:#166534">Deine Netto-Marge (Werbung)</small><strong style="color:#15803d">{format_eur_micro(ad_totals['margin_micro'])}</strong></div>
        <div class="mon-kpi" style="background:#fffbeb;border-color:#fcd34d"><small style="color:#92400e">Offene SAL Coins aller Kanäle</small><strong style="color:#b45309">{format_sal_coins(totals['open_coins_liability'])}</strong></div>
    </div>

    <h3>🏦 SAL-Coins-Guthaben pro Kanal</h3>
    <div class="table-scroll" style="margin-bottom:22px">
        <table>
            <thead><tr><th>Kanal</th><th>Mitgl. / Bez. Werbung</th><th>Mitgliedschaften (70 %)</th><th>Bezahlte Werbung</th><th>Aktuelles Guthaben</th><th>Auszahlung verbuchen</th></tr></thead>
            <tbody>{ch_rows or '<tr><td colspan="6">Keine Kanäle vorhanden.</td></tr>'}</tbody>
        </table>
    </div>

    <h3>🧾 Dokumentierte Auslieferungen bezahlter Werbung (letzte 50)</h3>
    <div class="table-scroll">
        <table style="min-width:960px">
            <thead><tr><th>Zeitpunkt</th><th>Kampagne / Auftraggeber</th><th>Kanal</th><th>Video</th><th>Position</th><th>Auftraggeber zahlt</th><th>Kanal erhält</th><th>Deine Marge</th></tr></thead>
            <tbody>{imp_rows or '<tr><td colspan="8">Noch keine bezahlten Werbeauslieferungen dokumentiert.</td></tr>'}</tbody>
        </table>
    </div>
    """


def install_monetization_routes(
    app,
    database: Callable,
    current: Callable,
    require_admin: Callable,
    active_channel: Callable,
    require_channel_role: Callable,
    studio_tabs: Callable,
    page: Callable,
    prefix: str,
):
    @app.post("/api/ads/impression")
    def api_record_ad_impression(request: Request, token: str = Form(...)):
        viewer = request.session.get("view_token") or (request.client.host if request.client else "anon")
        with database() as db:
            result = record_ad_impression(db, token, str(viewer))
        return JSONResponse(result)

    @app.get("/admin/ads/impressions.csv")
    def export_paid_impressions_csv(request: Request):
        require_admin(request)
        with database() as db:
            ensure_monetization_tables(db)
            rows = db.execute(
                """
                SELECT i.id, i.created_at, i.campaign_id, i.campaign_title, i.advertiser_name,
                       c.title AS channel_title, i.video_id, v.title AS video_title, i.placement,
                       i.advertiser_revenue_micro, i.creator_payout_micro, i.platform_margin_micro, i.viewer_hash
                FROM ad_impressions i
                LEFT JOIN channels c ON c.id = i.channel_id
                LEFT JOIN videos v ON v.id = i.video_id
                WHERE i.is_paid_ad = 1
                ORDER BY i.id DESC
                """
            ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow([
            "ID", "Zeitpunkt", "Kampagne_ID", "Kampagne", "Auftraggeber", "Kanal",
            "Video_ID", "Video_Titel", "Platzierung",
            "Auftraggeber_EUR", "Kanal_SAL_Coins", "Plattform_Marge_EUR", "Zuschauer_Hash",
        ])
        for r in rows:
            writer.writerow([
                r["id"], r["created_at"], r["campaign_id"], r["campaign_title"], r["advertiser_name"],
                r["channel_title"] or "", r["video_id"], r["video_title"] or "", r["placement"],
                f"{(r['advertiser_revenue_micro'] or 0) / 100000:.6f}".replace(".", ","),
                f"{(r['creator_payout_micro'] or 0) / 100000:.6f}".replace(".", ","),
                f"{(r['platform_margin_micro'] or 0) / 100000:.6f}".replace(".", ","),
                r["viewer_hash"],
            ])
        return Response(
            content=buf.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="sal-videos-werbe-auslieferungen.csv"'},
        )

    @app.post("/admin/channels/{channel_id}/paid-ads-toggle")
    def admin_toggle_channel_paid_ads(channel_id: int, request: Request, enable: str = Form(...)):
        require_admin(request)
        flag = 1 if enable in {"1", "true", "on", "yes"} else 0
        with database() as db:
            ensure_monetization_tables(db)
            if not db.execute("UPDATE channels SET paid_ads_enabled=? WHERE id=?", (flag, channel_id)).rowcount:
                raise HTTPException(404, "Kanal nicht gefunden.")
        return JSONResponse({"ok": True, "paid_ads_enabled": bool(flag)})

    @app.post("/admin/monetization/payout/{channel_id}")
    def admin_record_payout(channel_id: int, request: Request, amount_eur: str = Form(...), note: str = Form("Auszahlung")):
        require_admin(request)
        raw = amount_eur.strip().replace("€", "").replace("SAL Coins", "").replace(" ", "").replace(",", ".")
        try:
            cents = int(round(float(raw) * 100))
        except ValueError:
            raise HTTPException(422, "Bitte einen gültigen Betrag eingeben (z. B. 10,50).")
        if cents < 1:
            raise HTTPException(422, "Betrag muss größer als 0 sein.")
        with database() as db:
            ensure_monetization_tables(db)
            ch = db.execute("SELECT id, user_id FROM channels WHERE id=?", (channel_id,)).fetchone()
            if not ch:
                raise HTTPException(404, "Kanal nicht gefunden.")
            summary = channel_coin_summary(db, channel_id)
            if cents > summary["balance_cents"]:
                raise HTTPException(409, f"Betrag übersteigt verfügbares Guthaben ({format_sal_coins(summary['balance_cents'])}).")
            db.execute(
                """
                INSERT INTO sal_coin_ledger (channel_id, user_id, source, reference_key, gross_cents, platform_fee_cents, coins_cents, note)
                VALUES (?, ?, 'payout', ?, 0, 0, ?, ?)
                """,
                (channel_id, ch["user_id"], f"payout:{channel_id}:{secrets.token_hex(8)}", -cents, note.strip()[:200] or "Auszahlung"),
            )
        return JSONResponse({"ok": True, "message": f"Auszahlung über {format_sal_coins(cents)} verbucht."})

    # --- Studio: Einnahmen, SAL Coins & Bezahlte Werbung ---
    @app.get("/studio/monetization")
    def studio_monetization(request: Request):
        user = current(request)
        if not user:
            return RedirectResponse(prefix + "/login", status_code=303)
        selected = active_channel(request, user)
        if not selected:
            return RedirectResponse(prefix + "/channels", status_code=303)
        require_channel_role(selected, {"owner", "admin"})

        with database() as db:
            ensure_monetization_tables(db)
            from modules.packages import ensure_package_tables
            from modules.live_gifts import channel_wallet_balance_cents, ensure_live_gifts_tables, user_wallet_balance_cents
            ensure_package_tables(db)
            ensure_live_gifts_tables(db)
            summary = channel_coin_summary(db, selected["id"])
            ch_wallet_cents = channel_wallet_balance_cents(db, int(selected["id"]))
            acc_wallet_cents = user_wallet_balance_cents(db, int(selected["user_id"]))
            other_own_channels = db.execute(
                "SELECT id, name, title FROM channels WHERE user_id=? AND id<>? ORDER BY id ASC",
                (selected["user_id"], selected["id"]),
            ).fetchall()
            ch_wallet_ledger = db.execute(
                "SELECT * FROM sal_coin_wallet_ledger WHERE channel_id=? ORDER BY id DESC LIMIT 60",
                (selected["id"],),
            ).fetchall()
            ledger = db.execute(
                "SELECT * FROM sal_coin_ledger WHERE channel_id=? ORDER BY id DESC LIMIT 100",
                (selected["id"],),
            ).fetchall()
            channel_videos = db.execute(
                "SELECT id, title, visibility, paid_ads_enabled, created_at FROM videos WHERE channel_id=? ORDER BY created_at DESC LIMIT 200",
                (selected["id"],),
            ).fetchall()

        if summary["paid_ads_enabled"]:
            ad_toggle_box = (
                f"<form method='post' action='{prefix}/studio/monetization/ads-toggle' style='margin:0'>"
                f"<input type='hidden' name='active' value='{'0' if summary['monetize_ads_active'] else '1'}'>"
                f"<p>Dein Kanal ist für <strong>bezahlte Werbung freigeschaltet</strong> (über Creator-Paket oder Admin). "
                f"Globaler Kanal-Status: <strong>{'✅ Aktiv – bezahlte Werbung wird auf ausgewählten Videos ausgespielt' if summary['monetize_ads_active'] else '⏸️ Pausiert'}</strong></p>"
                f"<button type='submit'>{'Bezahlte Werbung pausieren' if summary['monetize_ads_active'] else 'Bezahlte Werbung aktivieren'}</button></form>"
            )
            video_rows = "".join(
                f"<tr><td><input type='checkbox' name='video_ids' value='{escape(v['id'], quote=True)}' {'checked' if v['paid_ads_enabled'] else ''} style='width:18px;height:18px;accent-color:#15803d'></td>"
                f"<td><a href='{prefix}/watch/{escape(v['id'], quote=True)}'><strong>{escape(v['title'])}</strong></a></td>"
                f"<td>{escape(str(v['visibility']))}</td>"
                f"<td>{'💰 Werbung aktiv' if v['paid_ads_enabled'] else '— Keine bezahlte Werbung'}</td></tr>"
                for v in channel_videos
            )
            video_select_card = (
                f"<section class='card'><h3>🎬 Videos für bezahlte Werbung auswählen</h3>"
                f"<p>Wähle selbst aus, auf welchen deiner Videos bezahlte Werbung laufen darf. Videos ohne Haken bleiben frei von bezahlter Werbung.</p>"
                f"<form method='post' action='{prefix}/studio/monetization/videos-ads' id='video-ads-select-form'>"
                f"<div style='display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px'>"
                f"<button type='button' onclick=\"document.querySelectorAll('#video-ads-select-form input[name=video_ids]').forEach(c=>c.checked=true)\">Alle auswählen</button>"
                f"<button type='button' onclick=\"document.querySelectorAll('#video-ads-select-form input[name=video_ids]').forEach(c=>c.checked=false)\">Alle abwählen</button>"
                f"<button type='submit'>Video-Auswahl speichern</button></div>"
                f"<div class='studio-table-wrap'><table class='studio-table'>"
                f"<thead><tr><th>Aktiv</th><th>Video</th><th>Sichtbarkeit</th><th>Status</th></tr></thead>"
                f"<tbody>{video_rows or '<tr><td colspan=4>Noch keine Videos auf diesem Kanal.</td></tr>'}</tbody></table></div></form></section>"
            )
        else:
            ad_toggle_box = (
                f"<p>Bezahlte Werbung ist für diesen Kanal noch <strong>nicht freigeschaltet</strong>. "
                f"Buche ein <strong>Creator-Zusatzpaket</strong> (<a href='{prefix}/memberships'>zu den Paketen</a>) oder lass deinen Kanal im Admin-CP freischalten, um selbst auszuwählen, auf welchen Videos bezahlte Werbung läuft.</p>"
            )
            video_select_card = ""

        src_labels = {
            "channel_membership": "★ Mitgliedschaft (70 %)",
            "paid_ad": "💰 Bezahlte Werbung",
            "payout": "💸 Auszahlung",
            "adjustment": "⚙️ Korrektur",
        }
        rows_html = "".join(
            f"<tr><td>{escape(str(r['created_at'])[:16])}</td>"
            f"<td>{escape(src_labels.get(r['source'], r['source']))}</td>"
            f"<td>{escape(r['note'])}</td>"
            f"<td style='white-space:nowrap;font-weight:700;color:{'#15803d' if r['coins_cents']>=0 else '#b91c1c'}'>{format_sal_coins(r['coins_cents'])}</td></tr>"
            for r in ledger
        )

        ch_notice = (request.query_params.get("notice") or "").strip()[:300]
        ch_error = (request.query_params.get("error") or "").strip()[:300]
        ch_alert = ""
        if ch_notice:
            ch_alert = f"<div role='status' style='margin:0 0 12px;padding:11px 14px;border-radius:10px;background:#ecfdf5;border:1px solid #86efac;color:#166534;font-weight:700'>✅ {escape(ch_notice)}</div>"
        elif ch_error:
            ch_alert = f"<div role='alert' style='margin:0 0 12px;padding:11px 14px;border-radius:10px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;font-weight:700'>⚠️ {escape(ch_error)}</div>"

        wl_kind_labels = {
            "live_gift_received": "🎁 Live-Geschenk erhalten",
            "live_gift_sent": "🎁 Live-Geschenk gesendet",
            "live_coins_received": "🪙 Live-Coins erhalten",
            "live_coins_sent": "🪙 Live-Coins gesendet",
            "transfer_in": "📥 Übertragung erhalten",
            "transfer_out": "📤 Übertragen",
            "adjustment": "⚙️ Admin-Anpassung",
        }
        ch_wallet_rows = "".join(
            f"<tr><td>{escape(str(r['created_at'])[:16])}</td>"
            f"<td>{escape(wl_kind_labels.get(r['kind'], r['kind']))}</td>"
            f"<td>{escape(r['note'])}</td>"
            f"<td style='white-space:nowrap;font-weight:700;color:{'#15803d' if int(r['coins_cents'])>=0 else '#b91c1c'}'>{'+' if int(r['coins_cents'])>0 else ''}{format_sal_coins(r['coins_cents'])}</td></tr>"
            for r in ch_wallet_ledger
        )
        other_ch_opts = "".join(
            f"<option value='{c['id']}'>📺 {escape(c['title'])} (@{escape(c['name'])})</option>"
            for c in other_own_channels
        )

        body = f"""
        {ch_alert}
        <section class="card">
            <h2>🪙 Eigenes Channel-SAL-Coins-Konto · {escape(selected['title'])}</h2>
            <p>Jeder Channel verwaltet sein eigenes SAL-Coins-Konto (Live-Geschenke, Live-Coins &amp; Übertragungen). <strong>1,00 € = 1,00 SAL Coins</strong>.</p>
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:14px 0">
                <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:14px">
                    <small style="color:#166534;display:block">Channel-SAL-Coins-Guthaben</small>
                    <strong style="font-size:22px;color:#15803d">{format_sal_coins(ch_wallet_cents)}</strong>
                </div>
                <div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:14px">
                    <small style="color:#1e40af;display:block">Dein Haupt-Account-Guthaben</small>
                    <strong style="font-size:19px;color:#1d4ed8">{format_sal_coins(acc_wallet_cents)}</strong>
                </div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px">
                    <small style="color:#64748b;display:block">Abo- &amp; Werbe-Einnahmen</small>
                    <strong style="font-size:19px">{format_sal_coins(summary['balance_cents'])}</strong>
                </div>
            </div>
            <h3 style="margin:14px 0 8px">💸 SAL Coins von diesem Channel übertragen</h3>
            <p style="color:#64748b;margin-top:0">Übertrage SAL Coins auf deinen Haupt-Account, an einen anderen deiner Kanäle, an einen anderen Benutzer oder an einen fremden Kanal.</p>
            <form method="post" action="{prefix}/studio/monetization/transfer" style="display:grid;gap:10px;max-width:640px">
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px">
                    <label style="margin:0">Ziel-Art
                        <select name="target_type" id="ch-xfer-type">
                            <option value="own_account">🏠 Auf meinen Haupt-Account</option>
                            <option value="own_channel">📺 An einen anderen eigenen Kanal</option>
                            <option value="other_user">👤 An einen anderen Benutzer</option>
                            <option value="other_channel">🌐 An einen fremden Kanal (@Handle)</option>
                        </select>
                    </label>
                    <label style="margin:0">Betrag (SAL Coins)
                        <input name="amount" required placeholder="z. B. 5,00">
                    </label>
                </div>
                <label style="margin:0" id="ch-xfer-own-wrap" hidden>Eigener Ziel-Kanal
                    <select name="own_channel_id">{other_ch_opts or "<option value='0'>Kein weiterer eigener Kanal vorhanden</option>"}</select>
                </label>
                <label style="margin:0" id="ch-xfer-txt-wrap" hidden>Benutzername oder Kanal-@Handle
                    <input name="target_text" maxlength="80" placeholder="z. B. @KanalName oder Benutzername">
                </label>
                <label style="margin:0">Nachricht / Grund (optional)
                    <input name="note" maxlength="160" placeholder="z. B. Unterstützung / Übertrag">
                </label>
                <button type="submit" style="width:fit-content">💸 SAL Coins jetzt übertragen</button>
            </form>
            <script>(()=>{{const s=document.getElementById('ch-xfer-type'),ow=document.getElementById('ch-xfer-own-wrap'),tw=document.getElementById('ch-xfer-txt-wrap');if(!s)return;const sync=()=>{{if(ow)ow.hidden=s.value!=='own_channel';if(tw)tw.hidden=!(s.value==='other_user'||s.value==='other_channel');}};s.addEventListener('change',sync);sync();}})();</script>
        </section>
        <section class="card">
            <h3>📜 Channel-Wallet-Verlauf (Live-Geschenke &amp; Übertragungen)</h3>
            <div class="studio-table-wrap">
                <table class="studio-table">
                    <thead><tr><th>Datum</th><th>Art</th><th>Beschreibung</th><th>Betrag</th></tr></thead>
                    <tbody>{ch_wallet_rows or '<tr><td colspan="4">Noch keine Buchungen im Channel-SAL-Coins-Konto.</td></tr>'}</tbody>
                </table>
            </div>
        </section>
        <section class="card">
            <h2>💼 Kanal-Einnahmen (Mitgliedschaften 70 % &amp; Werbung)</h2>
            <p>Bei Kanal-Mitgliedschaften erhältst du <strong>70 % in SAL Coins</strong> (30 % Plattform-Anteil).</p>
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:14px 0">
                <div style="background:#f0fdf4;border:1px solid #86efac;border-radius:10px;padding:14px">
                    <small style="color:#166534;display:block">Auszahlungsfähiges Guthaben</small>
                    <strong style="font-size:22px;color:#15803d">{format_sal_coins(summary['balance_cents'])}</strong>
                </div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px">
                    <small style="color:#64748b;display:block">Aus Kanal-Mitgliedschaften (70 %)</small>
                    <strong style="font-size:19px">{format_sal_coins(summary['membership_coins'])}</strong>
                </div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px">
                    <small style="color:#64748b;display:block">Aus bezahlter Werbung ({summary['paid_impressions']} Ausl.)</small>
                    <strong style="font-size:19px">{format_coins_micro(summary['paid_ad_creator_micro'])}</strong>
                </div>
                <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px">
                    <small style="color:#64748b;display:block">Bereits ausgezahlt</small>
                    <strong style="font-size:19px">{format_sal_coins(summary['paid_out_coins'])}</strong>
                </div>
            </div>
        </section>
        <section class="card">
            <h3>💰 Bezahlte Werbung auf diesem Kanal</h3>
            {ad_toggle_box}
        </section>
        {video_select_card}
        <section class="card">
            <h3>📜 Buchungs-Journal (SAL Coins)</h3>
            <div class="studio-table-wrap">
                <table class="studio-table">
                    <thead><tr><th>Datum</th><th>Quelle</th><th>Beschreibung</th><th>Betrag</th></tr></thead>
                    <tbody>{rows_html or '<tr><td colspan="4">Noch keine Buchungen vorhanden.</td></tr>'}</tbody>
                </table>
            </div>
        </section>
        """
        return page("Einnahmen & SAL Coins", studio_tabs("monetization") + body, user["username"])

    @app.post("/studio/monetization/ads-toggle")
    def studio_toggle_paid_ads(request: Request, active: str = Form(...)):
        user = current(request)
        if not user:
            raise HTTPException(401)
        selected = active_channel(request, user)
        if not selected:
            raise HTTPException(403)
        require_channel_role(selected, {"owner", "admin"})
        flag = 1 if active in {"1", "true", "on", "yes"} else 0
        with database() as db:
            ensure_monetization_tables(db)
            from modules.packages import channel_has_paid_ads_privilege
            ch = db.execute("SELECT user_id, paid_ads_enabled FROM channels WHERE id=?", (selected["id"],)).fetchone()
            if not ch or not channel_has_paid_ads_privilege(db, ch):
                raise HTTPException(403, "Bezahlte Werbung ist für diesen Kanal noch nicht freigeschaltet.")
            db.execute("UPDATE channels SET monetize_ads_active=? WHERE id=?", (flag, selected["id"]))
        return RedirectResponse(prefix + "/studio/monetization", status_code=303)

    @app.post("/studio/monetization/videos-ads")
    async def studio_save_video_ads_selection(request: Request):
        user = current(request)
        if not user:
            raise HTTPException(401)
        selected = active_channel(request, user)
        if not selected:
            raise HTTPException(403)
        require_channel_role(selected, {"owner", "admin"})
        form = await request.form()
        chosen = {str(v).strip() for v in form.getlist("video_ids") if str(v).strip()}
        with database() as db:
            ensure_monetization_tables(db)
            from modules.packages import channel_has_paid_ads_privilege, ensure_package_tables
            ensure_package_tables(db)
            ch = db.execute("SELECT user_id, paid_ads_enabled FROM channels WHERE id=?", (selected["id"],)).fetchone()
            if not ch or not channel_has_paid_ads_privilege(db, ch):
                raise HTTPException(403, "Bezahlte Werbung ist für diesen Kanal noch nicht freigeschaltet.")
            db.execute("UPDATE videos SET paid_ads_enabled=0 WHERE channel_id=?", (selected["id"],))
            for vid in chosen:
                db.execute("UPDATE videos SET paid_ads_enabled=1 WHERE id=? AND channel_id=?", (vid, selected["id"]))
        return RedirectResponse(prefix + "/studio/monetization", status_code=303)
