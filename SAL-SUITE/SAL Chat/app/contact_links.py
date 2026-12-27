import re
import secrets
from datetime import datetime, timezone


def phone_key(value):
    s = str(value or '').strip()
    digits = re.sub(r'\D', '', s)
    if digits.startswith('00'):
        digits = digits[2:]
    elif not s.startswith('+') and digits.startswith('0'):
        digits = '49' + digits[1:]
    return digits if len(digits) >= 7 else ''


def matches(contact, account):
    email = str(contact.get('email') or '').strip().lower()
    phone = phone_key(contact.get('phone'))
    return bool((email and email in [str(account.get(k) or '').strip().lower() for k in ('email', 'contact_email')]) or (phone and phone == phone_key(account.get('phone'))))


def invite_code(db, owner):
    code = secrets.token_urlsafe(24)
    db.execute('INSERT INTO chat_referral_codes(code, owner_id) VALUES (%s, %s)', (code, owner))
    return code


def record_referral(db, code, account):
    if not code or len(code) > 100:
        return
    owner = db.fetch_val('SELECT owner_id FROM chat_referral_codes WHERE code = %s', (code,))
    if owner and int(owner) != account:
        db.execute('INSERT INTO chat_referrals(account_id, owner_id, created_at) VALUES (%s, %s, %s) ON CONFLICT(account_id) DO NOTHING', (account, owner, datetime.now(timezone.utc).isoformat()))
