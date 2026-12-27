"""On-demand, bounded IMAP quota overview; no background worker."""
import imaplib
import os
import re
import ssl
from html import escape
from urllib.parse import urlencode


def parse_storage(entries):
    for entry in entries or []:
        if isinstance(entry, bytes):
            match = re.search(rb'\bSTORAGE\s+(\d+)\s+(\d+)\b', entry, re.I)
            if match:
                return tuple(int(v) for v in match.groups())
    return None


def measure(address):
    master = os.getenv('SAL_MAIL_SHARED_MASTER_USER', '')
    secret = os.getenv('SAL_MAIL_SHARED_MASTER_PASSWORD', '')
    if not master or not secret or any(c in address+master+secret for c in '\x00\r\n'):
        return None
    client = None
    try:
        client = imaplib.IMAP4_SSL(os.getenv('SAL_MAIL_IMAP_HOST', os.getenv('SAL_MAIL_HOST', 'example.local')), int(os.getenv('SAL_MAIL_IMAP_PORT', '993')), ssl_context=ssl.create_default_context(), timeout=3)
        client.authenticate('PLAIN', lambda _: (address+'\x00'+master+'\x00'+secret).encode())
        status, _ = client.getquotaroot('INBOX')
        return parse_storage(client.response('QUOTA')[1]) if status == 'OK' else None
    except (OSError, ValueError, imaplib.IMAP4.error):
        return None
    finally:
        if client:
            try: client.logout()
            except (OSError, imaplib.IMAP4.error): pass


def render(addresses, domain='', offset=0, refresh=False):
    addresses = sorted(set(a.lower() for a in addresses))
    domains = sorted(set(a.rsplit('@',1)[-1] for a in addresses))
    selected = [a for a in addresses if not domain or a.endswith('@'+domain)]
    offset = max(0, min(offset, max(0, len(selected)-1)))
    batch = selected[offset:offset+5]
    base = '/agency/sal-mail?'
    def link(n, live=False):
        return escape(base+urlencode(dict(section='usage',usage_domain=domain,usage_offset=n,usage_refresh=int(live))))
    out = '<h3>Speicherverwaltung</h3><p>IMAP STORAGE in MiB; Messung nur auf Anforderung, maximal fünf Postfächer. Kein physischer Plattenverbrauch.</p><form method="get"><input type="hidden" name="section" value="usage"><select name="usage_domain"><option value="">Alle Domains</option>'
    out += ''.join(f'<option {"selected" if d==domain else ""}>{escape(d)}</option>' for d in domains)
    out += '</select><button>Auswählen</button></form><p><a href="'+link(offset,True)+'">Aktuelle Seite messen</a> · <a href="/agency/sal-mail?section=public">Limits und Versandstatistik</a></p>'
    enabled = os.getenv('SAL_MAIL_USAGE') == '1'
    if not enabled: out += '<p>Live-Messung deaktiviert (SAL_MAIL_USAGE).</p>'
    out += '<table><tr><th>Postfach</th><th>Belegt / Limit</th><th>Auslastung</th></tr>'
    total = count = 0
    for a in batch:
        value = measure(a) if enabled and refresh else None
        cell = 'Nicht gemessen'; bar = '–'
        if value is not None:
            used, limit = value; total += used; count += 1
            cell = f'{used/1024:.1f} / '+(f'{limit/1024:.1f} MiB' if limit else 'kein gemeldetes Limit')
            if limit:
                pct = used*100/limit
                bar = f'<progress max="100" value="{min(100,pct):.1f}"></progress> {pct:.1f} %'+(' – Warnung' if pct>=80 else '')
        out += f'<tr><td>{escape(a)}</td><td>{cell}</td><td>{bar}</td></tr>'
    out += f'</table><p>Gemessene Seitensumme: {total/1024:.1f} MiB ({count}/{len(batch)} Postfächer). Keine vollständige Domain-Summe.</p>' if count else '</table>'
    if offset: out += '<a href="'+link(max(0,offset-5))+'">Zurück</a> '
    if offset+5<len(selected): out += '<a href="'+link(offset+5)+'">Weiter</a>'
    return out
