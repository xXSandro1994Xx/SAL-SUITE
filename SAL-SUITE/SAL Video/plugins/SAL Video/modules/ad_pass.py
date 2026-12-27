"""Coin-funded, non-recurring ad-free access."""
import secrets
import time
from html import escape

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse


def ensure_ad_pass_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ad_free_passes (
        user_id INTEGER PRIMARY KEY, expires_at BIGINT NOT NULL
    )""")


def ad_pass_expiry(db, user_id):
    if not user_id:
        return 0
    row = db.execute("SELECT expires_at FROM ad_free_passes WHERE user_id=?", (user_id,)).fetchone()
    return int(row["expires_at"]) if row else 0


def ad_pass_price(db):
    row = db.execute("SELECT value FROM video_settings WHERE key='ad_free_week_price_cents'").fetchone()
    return int(row["value"]) if row else 300


def render_ad_pass(db, prefix, user_id):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from modules.monetization import format_sal_coins

    until = ad_pass_expiry(db, user_id)
    if until > time.time():
        end = datetime.fromtimestamp(until, ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y um %H:%M")
        return f'<section class="card"><h3>Werbefreier Wochenpass</h3><p>Aktiv bis {end} Uhr. Keine automatische Verlängerung.</p></section>'
    price = ad_pass_price(db)
    if not price:
        return ""
    return (f'<section class="card"><h3>7 Tage ohne Werbung</h3>'
            '<p>Einmalzahlung aus deinem SAL-Coin-Guthaben. Kein Abo.</p>'
            f'<form method="post" action="{prefix}/account/wallet/ad-free-pass">'
            f'<input type="hidden" name="nonce" value="{secrets.token_hex(16)}">'
            f'<input type="hidden" name="price" value="{price}">'
            f'<button type="submit">Für {escape(format_sal_coins(price))} buchen</button></form></section>')


def install_ad_pass_routes(app, database, current, require_admin, prefix):
    @app.post("/admin/packages/ad-free-week")
    def save_ad_pass(request: Request, coins: str = Form(..., max_length=16)):
        from modules.packages import _parse_price_cents

        require_admin(request)
        price = _parse_price_cents(coins)
        with database() as db:
            db.execute("INSERT INTO video_settings(key,value) VALUES ('ad_free_week_price_cents',?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(price),))
        return RedirectResponse(prefix + "/admin?section=users&tab=packages", status_code=303)

    @app.post("/account/wallet/ad-free-pass")
    def buy_ad_pass(request: Request, nonce: str = Form(..., pattern=r"^[a-f0-9]{32}$"), price: int = Form(...)):
        from modules.live_gifts import lock_wallet, user_wallet_balance_cents

        user = current(request)
        if not user:
            raise HTTPException(401)
        uid = int(user["id"])
        target = prefix + "/account?tab=wallet"
        with database() as db:
            lock_wallet(db, uid)
            key = f"ad-free-week:{uid}:{nonce}"
            now = int(time.time())
            if (db.execute("SELECT 1 FROM sal_coin_wallet_ledger WHERE reference_key=?", (key,)).fetchone()
                    or ad_pass_expiry(db, uid) > now):
                return RedirectResponse(target, status_code=303)
            if price <= 0 or price != ad_pass_price(db):
                raise HTTPException(409, "Das Angebot hat sich geändert. Bitte öffne dein Guthaben erneut.")
            if user_wallet_balance_cents(db, uid) < price:
                raise HTTPException(422, "Nicht genügend SAL Coins für den Wochenpass.")
            db.execute("""INSERT INTO sal_coin_wallet_ledger (user_id,kind,reference_key,coins_cents,note)
                          VALUES (?,'ad_free_week',?,?,'7 Tage ohne Werbung')""", (uid, key, -price))
            db.execute("""INSERT INTO ad_free_passes (user_id,expires_at) VALUES (?,?)
                          ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at""",
                       (uid, now + 7 * 86400))
        return RedirectResponse(target, status_code=303)
