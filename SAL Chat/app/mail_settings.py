"""Authenticated mailbox configuration helpers; discovery never sends credentials."""
import re
import socket
import ssl
import smtplib
from concurrent.futures import ThreadPoolExecutor
from fastapi import HTTPException


def discover(address, default_host):
    domain = address.rsplit('@', 1)[-1].lower().strip()
    if '@' not in address or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', domain):
        raise HTTPException(400, 'Ungültige E-Mail-Adresse.')
    presets = {'gmail.com': ('imap.gmail.com', 'smtp.gmail.com'), 'googlemail.com': ('imap.gmail.com', 'smtp.gmail.com'), 'outlook.com': ('outlook.office365.com', 'smtp-mail.outlook.com'), 'hotmail.com': ('outlook.office365.com', 'smtp-mail.outlook.com'), 'gmx.de': ('imap.gmx.net', 'mail.gmx.net'), 'web.de': ('imap.web.de', 'smtp.web.de'), 'icloud.com': ('imap.mail.me.com', 'smtp.mail.me.com')}
    if domain in presets:
        imap, smtp = presets[domain]
    else:
        def pick(prefix):
            for host in (prefix + '.' + domain, 'mail.' + domain, domain):
                try:
                    socket.getaddrinfo(host, None)
                    return host
                except OSError:
                    continue
            return 'mail.' + domain
        if domain == 'example.local':
            imap = smtp = default_host
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:
                imap, smtp = pool.map(pick, ('imap', 'smtp'))
    return dict(imap_host=imap, smtp_host=smtp, imap_port=993, imap_ssl=True, smtp_port=587, smtp_security='starttls', username=address, note='Vorschlag – bitte beide Anmeldungen testen.')


def check(candidate, open_imap):
    def imap():
        conn = open_imap(candidate)
        try: conn.logout()
        except Exception: pass
    def smtp():
        ctx = ssl.create_default_context()
        host, port = candidate['smtp_host'], candidate['smtp_port']
        if candidate['smtp_security'] == 'ssl':
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=12) as conn:
                conn.login(candidate['username'], candidate['password'])
        else:
            with smtplib.SMTP(host, port, timeout=12) as conn:
                conn.ehlo(); conn.starttls(context=ctx); conn.ehlo()
                conn.login(candidate['username'], candidate['password'])
    def run(fn):
        try:
            fn(); return {'ok': True, 'detail': 'TLS-Verbindung und Anmeldung erfolgreich.'}
        except ssl.SSLError: return {'ok': False, 'detail': 'TLS-/Zertifikatsfehler.'}
        except (OSError, TimeoutError): return {'ok': False, 'detail': 'Server nicht erreichbar oder Zeitüberschreitung.'}
        except Exception: return {'ok': False, 'detail': 'Anmeldung oder Mailprotokoll fehlgeschlagen.'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(run, (imap, smtp))
    return {'ok': a['ok'] and b['ok'], 'imap': a, 'smtp': b}
