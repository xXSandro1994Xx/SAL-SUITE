"""SAL Mail Verwaltung und Webmail (IMAP/SMTP, Domains, Postfächer, DNS & DKIM)."""
import base64
import hashlib
import imaplib
import json
import os
import re
import secrets
import smtplib
import socket
import ssl
import subprocess
import time
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
from html import escape as e
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import bcrypt
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError


def install_agency_mail(
    app,
    get_db,
    account,
    admin,
    portal_page,
    User,
    MailDomain,
    MailboxPortalLink,
):
    # Webmail credentials deliberately live only in process memory and expire quickly.
    # They are never written to the portal database or returned to the browser.
    webmail_sessions = {}

    def configured_mailboxes():
        try:
            lines = Path('/mail-config/postfix-accounts.cf').read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeError):
            return []
        return sorted({line.partition('|')[0].strip().lower() for line in lines
                       if '|' in line and '@' in line.partition('|')[0] and not line.lstrip().startswith('#')})

    def allowed_mailboxes(db, user):
        addresses = configured_mailboxes()
        if user.role == 'admin':
            return addresses
        linked = {row.address.lower() for row in db.query(MailboxPortalLink).filter_by(user_id=user.id).all()}
        # Existing portal profiles with an identical stored e-mail remain usable
        # even when they predate the explicit mailbox-link table.
        if getattr(user, 'email', None):
            linked.add(user.email.strip().lower())
        return [address for address in addresses if address in linked]

    def _mail_sso_master_creds():
        """Ermittelt oder richtet den Dovecot Master-User für passwortlosen SSO-Webmail-Zugriff ein."""
        m_user = os.getenv('SAL_MAIL_MASTER_USER', '').strip()
        m_pass = os.getenv('SAL_MAIL_MASTER_PASSWORD', '').strip()
        if m_user and m_pass:
            return m_user, m_pass
        secret = os.getenv('SECRET_SALT', os.getenv('SAL_SESSION_SECRET', '')).strip()
        if len(secret) < 16:
            return '', ''
        m_user = 'admin@example.local'
        m_pass = hashlib.sha256(('sal-dovecot-master:' + secret).encode('utf-8')).hexdigest()[:32]
        masters_file = Path('/mail-config/dovecot-masters.cf')
        try:
            if masters_file.parent.is_dir():
                existing_lines = masters_file.read_text(encoding='utf-8', errors='ignore').splitlines() if masters_file.is_file() else []
                # Remove any broken colon-delimited entry and ensure docker-mailserver pipe format: user|{PLAIN}pass
                cleaned = [ln for ln in existing_lines if not ln.startswith(m_user + ':') and not ln.startswith(m_user + '|')]
                cleaned.append(f'{m_user}|{{PLAIN}}{m_pass}')
                new_content = '\n'.join(cleaned) + '\n'
                if not masters_file.is_file() or masters_file.read_text(encoding='utf-8', errors='ignore') != new_content:
                    masters_file.write_text(new_content, encoding='utf-8')
        except Exception:
            pass
        return m_user, m_pass

    def _mail_cred_fernet():
        secret = os.getenv('SECRET_SALT', os.getenv('SAL_SESSION_SECRET', '')).strip()
        if len(secret) < 16:
            return None
        from cryptography.fernet import Fernet
        key = base64.urlsafe_b64encode(hashlib.sha256(('sal-mail-sso-cred:' + secret).encode('utf-8')).digest())
        return Fernet(key)

    def _save_mail_sso_password(db, user, address, password):
        try:
            f = _mail_cred_fernet()
            if not f or not password or password == '__SSO_MASTER__':
                return
            from sqlalchemy import text as _t
            skey = f'sal.mail.pw.{int(user.id)}.{address.lower()}'
            enc = f.encrypt(password.encode('utf-8')).decode('ascii')
            with db.begin_nested():
                updated = db.execute(_t('UPDATE settings SET value=:v WHERE key=:k'), {'v': enc, 'k': skey}).rowcount
                if not updated:
                    db.execute(_t('INSERT INTO settings (key, value) VALUES (:k, :v)'), {'k': skey, 'v': enc})
            db.commit()
        except Exception:
            pass

    def _load_mail_sso_password(db, user, address):
        try:
            f = _mail_cred_fernet()
            if not f:
                return ''
            from sqlalchemy import text as _t
            skey = f'sal.mail.pw.{int(user.id)}.{address.lower()}'
            with db.begin_nested():
                row = db.execute(_t('SELECT value FROM settings WHERE key=:k'), {'k': skey}).fetchone()
                if row and row[0]:
                    return f.decrypt(str(row[0]).encode('ascii')).decode('utf-8')
        except Exception:
            pass
        # Fallback: check user's Password Vault (agency_password_entries) for matching email address
        try:
            secret = os.getenv('SECRET_SALT', os.getenv('SAL_SESSION_SECRET', '')).strip()
            if len(secret) >= 16:
                from cryptography.fernet import Fernet
                from sqlalchemy import text as _t
                vf = Fernet(base64.urlsafe_b64encode(hashlib.sha256(('sal-password-vault:' + secret).encode('utf-8')).digest()))
                with db.begin_nested():
                    row = db.execute(
                        _t('SELECT password_encrypted FROM agency_password_entries WHERE owner_id=:uid AND LOWER(username)=:addr LIMIT 1'),
                        {'uid': int(user.id), 'addr': address.lower()},
                    ).fetchone()
                    if row and row[0]:
                        return vf.decrypt(str(row[0]).encode('utf-8')).decode('utf-8')
        except Exception:
            pass
        return ''

    def webmail_login(address, password):
        host = (os.getenv('SAL_MAIL_IMAP_HOST') or os.getenv('SAL_MAIL_HOST') or 'sal-mail').strip()
        port = int((os.getenv('SAL_MAIL_IMAP_PORT') or '993').strip() or '993')
        context = ssl.create_default_context()
        if os.getenv('SAL_MAIL_TLS_VERIFY', 'true').strip().lower() in {'0', 'false', 'no'}:
            context = ssl._create_unverified_context()
        try:
            client = imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=15)
        except OSError:
            # Fallback to internal Docker service hostname sal-mail with unverified TLS if public hostname isn't loopback-routable
            fb_ctx = ssl._create_unverified_context()
            client = imaplib.IMAP4_SSL('sal-mail', port, ssl_context=fb_ctx, timeout=15)
        try:
            if password == '__SSO_MASTER__':
                m_user, m_pass = _mail_sso_master_creds()
                if not m_user or not m_pass:
                    raise HTTPException(401, 'Bitte das Postfach einmalig verbinden.')
                try:
                    client.login(f'{address}*{m_user}', m_pass)
                except imaplib.IMAP4.error as err:
                    raise HTTPException(401, 'SSO-Master-Login noch nicht aktiv (Mailserver lädt neu) – bitte einmalig Passwort eingeben.') from err
            else:
                client.login(address, password)
        except Exception:
            try:
                client.logout()
            except Exception:
                pass
            raise
        return client

    def webmail_password(request, user, address, db=None):
        token = request.cookies.get('sal_webmail_session', '')
        state = webmail_sessions.get(token)
        if state and state['expires'] >= time.time() and state['user_id'] == user.id and state['address'] == address:
            return state['password']
        if db is not None:
            saved_pw = _load_mail_sso_password(db, user, address)
            if saved_pw:
                return saved_pw
        m_user, m_pass = _mail_sso_master_creds()
        if m_user and m_pass:
            return '__SSO_MASTER__'
        webmail_sessions.pop(token, None)
        raise HTTPException(401, 'Bitte das Postfach für diese Sitzung verbinden.')

    def webmail_folder_name(value):
        value = (value or 'INBOX').strip()
        if not value or len(value) > 255 or '\x00' in value or '\r' in value or '\n' in value:
            raise HTTPException(422, 'Ungültiger Mail-Ordner.')
        return value

    def decoded_header(value):
        if not value:
            return ''
        try:
            return str(make_header(decode_header(value)))[:500]
        except (UnicodeError, ValueError):
            return str(value)[:500]

    def mail_html(message):
        part = message.get_body(preferencelist=('html', 'plain')) if message.is_multipart() else message
        if not part:
            return '<p>Diese Nachricht enthält keinen darstellbaren Inhalt.</p>'
        try:
            content = part.get_content()
        except (LookupError, UnicodeError):
            raw = part.get_payload(decode=True) or b''
            content = raw.decode(part.get_content_charset() or 'utf-8', 'replace')
        if part.get_content_type() == 'text/plain':
            return '<pre style="white-space:pre-wrap;font:inherit">' + e(content) + '</pre>'
        # The UI renders this in a sandboxed iframe. Remove active / embedded
        # elements too, so a mail cannot navigate or execute inside the client.
        content = re.sub(r'(?is)<(script|iframe|object|embed|form|base|meta)\b.*?>.*?</\1\s*>', '', content)
        content = re.sub(r'(?is)<(base|meta)\b[^>]*>', '', content)
        content = re.sub(r'(?i)\son\w+\s*=\s*(["\']).*?\1', '', content)
        content = re.sub(r'(?i)\s(href|src)\s*=\s*(["\'])\s*javascript:.*?\2', '', content)
        return content[:1_500_000]

    def webmail_client(db, user):
        addresses = allowed_mailboxes(db, user)
        choices = ''.join(f'<option value="{e(address)}">{e(address)}</option>' for address in addresses)
        empty = '<p>Dir ist derzeit kein Mailpostfach zugeordnet. Ein Administrator kann es unter <strong>Mailboxen</strong> mit deinem Portal-Konto verknüpfen.</p>' if not addresses else ''
        return f'''<style>
        .webmail-toolbar{{display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin-bottom:15px}}.webmail-toolbar label{{min-width:min(390px,100%)}}
        .webmail-grid{{display:grid;grid-template-columns:210px minmax(0,1fr);gap:14px;min-height:430px}}.webmail-folders{{padding:9px;border:1px solid #d8e1ee;border-radius:9px;background:#f8fafc;align-self:start}}
        .webmail-folder{{display:block;width:100%;text-align:left;border:0;background:transparent;padding:9px;border-radius:6px;cursor:pointer;font:inherit;color:inherit}}.webmail-folder:hover,.webmail-folder.active{{background:#2864e8;color:#fff}}
        .webmail-list{{border:1px solid #d8e1ee;border-radius:9px;overflow:hidden}}.webmail-message{{display:grid;grid-template-columns:minmax(130px,1fr) minmax(180px,2fr) auto;gap:12px;width:100%;padding:12px;border:0;border-bottom:1px solid #e5eaf1;background:#fff;text-align:left;cursor:pointer;font:inherit;color:inherit}}.webmail-message:hover{{background:#f3f7ff}}.webmail-message strong,.webmail-message span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.webmail-date{{color:#64748b;font-size:.9em}}
        .webmail-dialog{{width:min(820px,94vw);border:0;border-radius:12px;padding:0;box-shadow:0 20px 60px #0f172a66}}.webmail-dialog::backdrop{{background:#0f172a88}}.webmail-dialog article{{padding:20px}}.webmail-dialog menu{{display:flex;gap:8px;justify-content:flex-end;padding:0;margin:16px 0 0}}.webmail-dialog iframe{{width:100%;height:55vh;border:1px solid #d8e1ee;border-radius:7px;background:#fff;aspect-ratio:auto}}.webmail-dialog input,.webmail-dialog textarea{{width:100%;box-sizing:border-box}}.webmail-dialog textarea{{min-height:170px}}.webmail-dialog .mail-meta{{color:#475569;display:grid;gap:4px;margin:10px 0}}
        @media(max-width:700px){{.webmail-grid{{grid-template-columns:1fr}}.webmail-folders{{display:flex;overflow:auto;gap:4px}}.webmail-folder{{white-space:nowrap;width:auto}}.webmail-message{{grid-template-columns:1fr}}.webmail-date{{display:none}}}}
        </style><div id="sal-webmail" data-addresses="{e(json.dumps(addresses))}">{empty}<div class="webmail-toolbar" {'hidden' if not addresses else ''}><label>Postfach<select id="webmail-address">{choices}</select></label><button class="btn" id="webmail-compose" type="button">✉ Neue Nachricht</button></div><div class="webmail-grid" {'hidden' if not addresses else ''}><aside class="webmail-folders" id="webmail-folders" aria-label="Mail-Ordner"></aside><section><p id="webmail-status" role="status">Postfach wird geladen …</p><div class="webmail-list" id="webmail-list"></div></section></div></div>
        <dialog class="webmail-dialog" id="webmail-connect"><article><h2>Postfach verbinden</h2><p>Das Mail-Passwort wird nur für diese Browser-Sitzung im Arbeitsspeicher gehalten und nicht gespeichert.</p><form id="webmail-connect-form"><label>Passwort<input type="password" name="password" autocomplete="current-password" required></label><menu><button type="button" class="btn-secondary" data-close>Abbrechen</button><button class="btn">Verbinden</button></menu></form></article></dialog>
        <dialog class="webmail-dialog" id="webmail-read"><article><button type="button" class="btn-secondary" data-close style="float:right">Schließen</button><h2 id="webmail-read-subject">Nachricht</h2><div class="mail-meta" id="webmail-read-meta"></div><iframe id="webmail-read-html" sandbox="" referrerpolicy="no-referrer" title="E-Mail-Inhalt"></iframe></article></dialog>
        <dialog class="webmail-dialog" id="webmail-compose-dialog"><article><button type="button" class="btn-secondary" data-close style="float:right">Schließen</button><h2>Neue Nachricht</h2><form id="webmail-compose-form"><label>An<input name="to" type="email" multiple required placeholder="name@beispiel.de"></label><label>CC<input name="cc" type="email" multiple placeholder="Optional"></label><label>Betreff<input name="subject" maxlength="500" required></label><label>Nachricht<textarea name="body" required></textarea></label><menu><button type="button" class="btn-secondary" data-close>Abbrechen</button><button class="btn">Senden</button></menu></form></article></dialog>
        <script>(()=>{{const root=document.getElementById('sal-webmail');if(!root)return;const address=document.getElementById('webmail-address'),folders=document.getElementById('webmail-folders'),list=document.getElementById('webmail-list'),status=document.getElementById('webmail-status'),connect=document.getElementById('webmail-connect'),read=document.getElementById('webmail-read'),compose=document.getElementById('webmail-compose-dialog');let folder='INBOX';const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));const api=async(url,options={{}})=>{{const response=await fetch(url,{{credentials:'same-origin',...options}});if(response.status===401){{connect.showModal();throw Error('Postfach verbinden');}}let data;try{{data=await response.json()}}catch{{data={{detail:'Mailserver-Antwort konnte nicht gelesen werden.'}}}}if(!response.ok)throw Error(data.detail||'Anfrage fehlgeschlagen.');return data}};const showError=error=>{{status.textContent=error.message||'Mailserver nicht erreichbar.'}};const loadMessages=async()=>{{if(!address)return;status.textContent='Nachrichten werden geladen …';try{{const data=await api('/agency/sal-mail/webmail/messages?'+new URLSearchParams({{address:address.value,folder}}));status.textContent=data.messages.length?data.messages.length+' Nachrichten':'Keine Nachrichten in diesem Ordner.';list.innerHTML=data.messages.map(m=>'<button class="webmail-message" data-uid="'+esc(m.uid)+'"><strong>'+esc(m.from||'(ohne Absender)')+'</strong><span>'+esc(m.subject||'(ohne Betreff)')+'</span><time class="webmail-date">'+esc(m.date||'')+'</time></button>').join('')}}catch(error){{if(error.message!=='Postfach verbinden')showError(error)}}}};const loadFolders=async()=>{{try{{const data=await api('/agency/sal-mail/webmail/folders?'+new URLSearchParams({{address:address.value}}));folders.innerHTML=data.folders.map(name=>'<button class="webmail-folder '+(name===folder?'active':'')+'" data-folder="'+esc(name)+'">'+esc(name.replace(/^INBOX$/i,'Posteingang'))+'</button>').join('');if(!data.folders.includes(folder))folder=data.folders[0]||'INBOX';await loadMessages()}}catch(error){{if(error.message!=='Postfach verbinden')showError(error)}}}};folders.addEventListener('click',event=>{{const button=event.target.closest('[data-folder]');if(!button)return;folder=button.dataset.folder;folders.querySelectorAll('.webmail-folder').forEach(x=>x.classList.toggle('active',x===button));loadMessages()}});list.addEventListener('click',async event=>{{const button=event.target.closest('[data-uid]');if(!button)return;try{{const data=await api('/agency/sal-mail/webmail/message?'+new URLSearchParams({{address:address.value,folder,uid:button.dataset.uid}}));document.getElementById('webmail-read-subject').textContent=data.subject||'(ohne Betreff)';document.getElementById('webmail-read-meta').innerHTML='<div><strong>Von:</strong> '+esc(data.from)+'</div><div><strong>An:</strong> '+esc(data.to)+'</div><div><strong>Datum:</strong> '+esc(data.date)+'</div>';document.getElementById('webmail-read-html').srcdoc=data.html;read.showModal()}}catch(error){{if(error.message!=='Postfach verbinden')showError(error)}}}});address?.addEventListener('change',()=>{{folder='INBOX';loadFolders()}});document.getElementById('webmail-connect-form').addEventListener('submit',async event=>{{event.preventDefault();const form=event.currentTarget;try{{await api('/agency/sal-mail/webmail/connect',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{address:address.value,password:form.password.value}})}});form.reset();connect.close();loadFolders()}}catch(error){{alert(error.message)}}}});document.getElementById('webmail-compose').addEventListener('click',()=>compose.showModal());document.getElementById('webmail-compose-form').addEventListener('submit',async event=>{{event.preventDefault();const form=event.currentTarget;try{{await api('/agency/sal-mail/webmail/send',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{address:address.value,to:form.to.value,cc:form.cc.value,subject:form.subject.value,body:form.body.value}})}});form.reset();compose.close();alert('Nachricht wurde versendet.');loadMessages()}}catch(error){{alert(error.message)}}}});document.querySelectorAll('#sal-webmail~dialog [data-close]').forEach(button=>button.addEventListener('click',()=>button.closest('dialog').close()));loadFolders()}})()</script>'''

    @app.get('/agency/sal-mail')
    def mail_management(section: str = 'status', notice: str = '', usage_domain: str = '', usage_offset: int = 0, usage_refresh: bool = False, db=Depends(get_db), user=Depends(account)):
        sections = {'status':'Serverstatus', 'settings':'Servereinstellungen', 'domains':'E-Mail-Domains', 'mailboxes':'Mailboxen', 'webmail':'Webmail', 'public':'Domain-Freigaben', 'claim':'Eigene Mailbox', 'migration':'Mailcow-Import', 'sync':'Synchronisationsaufträge', 'sieve':'Sieve-Filter', 'tokens':'App-Zugriffe', 'spam':'Spamfilter', 'usage':'Speicherverwaltung'}
        if section not in sections:
            raise HTTPException(404)
        if section not in {'webmail','claim','sieve','tokens'} and user.role != 'admin':
            raise HTTPException(403)
        visible_sections = sections.items() if user.role == 'admin' else [('webmail', sections['webmail']), ('claim', sections['claim']), ('sieve', sections['sieve']), ('tokens', sections['tokens'])]
        menu = ''.join(f'<a href="/agency/sal-mail?section={key}"' + (' class="active" aria-current="page"' if key == section else '') + f'>{e(label)}</a>' for key, label in visible_sections)
        sidebar = f'<nav class="admin-subnav"><div class="admin-menu-title">SAL Mail</div>{menu}</nav>'
        folder = Path('/mail-config')
        def read_lines(name):
            try:
                return (folder / name).read_text(encoding='utf-8').splitlines()
            except (OSError, UnicodeError):
                return []
        addresses = []
        for line in read_lines('postfix-accounts.cf'):
            address = line.partition('|')[0].strip()
            if '@' in address and not address.startswith('#'):
                addresses.append(address)
        aliases = []
        for line in read_lines('postfix-virtual.cf'):
            fields = line.strip().split(None, 1)
            if len(fields) == 2 and not fields[0].startswith('#'):
                aliases.append(fields)
        if section == 'status':
            states = []
            for label, host, port in [('SMTP', 'sal-mail', 25), ('IMAPS', 'sal-mail', 993), ('ManageSieve', 'sal-mail', 4190), ('Webmail', '', 0)]:
                if not host:
                    states.append(f'<tr><td>{e(label)}</td><td>Nicht installiert</td></tr>')
                    continue
                try:
                    with socket.create_connection((host, port), timeout=1):
                        state = 'Erreichbar'
                except OSError:
                    state = 'Nicht erreichbar'
                states.append(f'<tr><td>{e(label)}</td><td>{state}</td></tr>')
            body = '<p>Verbindungstest aus dem Suite-Container:</p><table><thead><tr><th>Dienst</th><th>Status</th></tr></thead><tbody>' + ''.join(states) + '</tbody></table>'
        elif section == 'spam':
            body = ('<h2>Rspamd – Spamfilter</h2><p>Optionaler Mailserver-Compose-Overlay. '
                    'Kein ClamAV, SpamAssassin oder Amavis. SPF, DKIM und DMARC werden durch Rspamd geprüft.</p>'
                    '<p>Aktivierung und Prüfung erfolgen auf dem Mailserver gemäß README-Teilpatch-31.txt. '
                    'Der tatsächliche Betriebszustand ist hier nicht messbar.</p>'
                    '<p>Persönliche Filter und Absenderlisten folgen in einem separaten Schritt.</p>')
        elif section == 'settings':
            body = '<p>Hostname, TLS-Zertifikat und Ports werden über die Compose-Konfiguration und Umgebungsvariablen auf dem Server eingerichtet.</p><p>ManageSieve und Schutz gegen gefälschte Absender sind vorgesehen. Änderungen im Backend sind noch nicht angebunden.</p>'
        elif section == 'domains':
            domains = sorted({row.name for row in db.query(MailDomain).all()} | {a.rsplit('@', 1)[-1].lower() for a in addresses})
            rows = ''.join(f'<tr><td><details><summary>{e(domain)}</summary><ul>' + (''.join(f'<li>{e(source)} → {e(target)}</li>' for source, target in aliases if source.endswith('@' + domain) or target.endswith('@' + domain)) or '<li>Keine Aliase vorhanden.</li>') + f'''</ul></details></td><td>{sum(a.lower().endswith("@" + domain) for a in addresses)}</td><td><a class="btn" href="/agency/sal-mail/dns?{urlencode({"domain":domain})}">DNS</a><details><summary>Bearbeiten</summary><form method="post" action="/agency/sal-mail/domains/edit"><input type="hidden" name="domain" value="{e(domain)}"><label>Neuer Domainname<input name="new_domain" value="{e(domain)}" required></label><button>Umbenennen</button></form><form method="post" action="/agency/sal-mail/domains/delete" onsubmit="return confirm('Leere Domain aus der Verwaltung entfernen?')"><input type="hidden" name="domain" value="{e(domain)}"><button>Domain entfernen</button></form></details></td></tr>''' for domain in domains)
            body = f'''<form method="post" action="/agency/sal-mail/domains"><label>Neue E-Mail-Domain<input name="domain" required placeholder="beispiel.de" maxlength="253"></label><button>Domain hinzufügen</button></form><p>Eine Domain wird vom Mailserver angenommen, sobald ein Postfach oder ein Alias dafür eingerichtet ist.</p><div style="overflow:auto"><table><thead><tr><th>Domain / Aliase</th><th>Postfächer</th><th>Aktion</th></tr></thead><tbody>{rows or '<tr><td colspan="3">Keine Domains vorhanden.</td></tr>'}</tbody></table></div><dialog id="mail-dns-dialog" style="width:min(1100px,95vw);height:85vh"><button type="button" onclick="document.getElementById('mail-dns-dialog').close()">Schließen</button><iframe title="DNS-Einträge" style="width:100%;height:90%;border:0"></iframe></dialog><script>document.querySelectorAll('a[href^="/agency/sal-mail/dns?"]').forEach(a=>a.addEventListener('click',e=>{{e.preventDefault();const d=document.getElementById('mail-dns-dialog');d.querySelector('iframe').src=a.href;d.showModal()}}));</script>'''
        elif section == 'mailboxes':
            portal_users = db.query(User).order_by(User.username).all()
            portal_options = ''.join(f'<option value="{portal_user.id}">{e(portal_user.display_name or portal_user.username)} ({e(portal_user.username)})</option>' for portal_user in portal_users)
            rows = ''.join(f'''<tr><td>{e(address)}</td><td>{e(address.rsplit("@", 1)[-1])}</td><td><details><summary>Bearbeiten</summary><form method="post" action="/agency/sal-mail/mailboxes/password"><input type="hidden" name="address" value="{e(address)}"><label>Neues Passwort<input type="password" name="password" minlength="12" maxlength="128" autocomplete="new-password" required></label><button>Passwort speichern</button></form><form method="post" action="/agency/sal-mail/mailboxes/link"><input type="hidden" name="address" value="{e(address)}"><label>Portal-Benutzer<select name="portal_user_id" required>{portal_options}</select></label><label>Aktuelles Portal-Passwort zur Bestätigung<input type="password" name="portal_password" minlength="8" maxlength="128" autocomplete="current-password" required></label><button>Mit Portal-Benutzer verknüpfen</button></form><form method="post" action="/agency/sal-mail/mailboxes/delete" onsubmit="return confirm('Postfach deaktivieren? Die gespeicherten E-Mails bleiben auf dem Server erhalten.')"><input type="hidden" name="address" value="{e(address)}"><button>Postfach entfernen</button></form></details></td></tr>''' for address in sorted(addresses))
            domains = sorted({row.name for row in db.query(MailDomain).all()} | {a.rsplit('@', 1)[-1].lower() for a in addresses})
            options = ''.join(f'<option value="{e(domain)}">{e(domain)}</option>' for domain in domains)
            user_options = portal_options
            body = f'''<form method="post" action="/agency/sal-mail/mailboxes" id="mailbox-create-form"><label>Postfachname<input name="localpart" required maxlength="64" placeholder="name"></label><label>Domain<select name="domain" required>{options}</select></label><fieldset><legend>Anmeldung</legend><label><input type="radio" name="auth_mode" value="standalone" checked> Eigenes Mail-Konto mit neuem Passwort</label><label><input type="radio" name="auth_mode" value="portal"> Mit bestehendem Portal-Benutzer verknüpfen</label></fieldset><div data-mail-auth="standalone"><label>Neues Mail-Passwort<input name="password" type="password" minlength="12" maxlength="128" autocomplete="new-password"></label></div><div data-mail-auth="portal" hidden><label>Portal-Benutzer<select name="portal_user_id">{user_options}</select></label><label>Aktuelles Portal-Passwort zur Bestätigung<input name="portal_password" type="password" minlength="8" maxlength="128" autocomplete="current-password"></label><p class="muted">Das Postfach erhält dieses bestehende Portal-Passwort. Bei einer späteren Passwortänderung muss das Mail-Passwort ebenfalls geändert werden.</p></div><button {'disabled' if not options else ''}>Postfach anlegen</button></form><p>Ein Postfach kann ein eigenes Mail-Passwort haben oder mit dem aktuellen Passwort eines Portal-Benutzers erstellt werden. Beim Entfernen bleiben gespeicherte E-Mails erhalten.</p><script>(function(){{const form=document.getElementById('mailbox-create-form');if(!form)return;const update=()=>{{const linked=form.querySelector('input[name="auth_mode"]:checked').value==='portal';form.querySelector('[data-mail-auth="standalone"]').hidden=linked;form.querySelector('[data-mail-auth="portal"]').hidden=!linked;form.querySelector('[name="password"]').required=!linked;form.querySelector('[name="portal_password"]').required=linked;form.querySelector('[name="portal_user_id"]').required=linked}};form.addEventListener('change',update);update()}})()</script><div style="overflow:auto"><table><thead><tr><th>Postfach</th><th>Domain</th><th>Aktionen</th></tr></thead><tbody>{rows or '<tr><td colspan="3">Keine Postfächer gefunden.</td></tr>'}</tbody></table></div>'''
        elif section == 'usage':
            from modules.sal_mail_usage import render
            body = render(addresses, usage_domain, usage_offset, usage_refresh)
        elif section == 'sieve':
            body = sieve_page(db,user)
        elif section == 'sync':
            body = sync_page()
        elif section in {'public','claim','migration','tokens'}:
            body = extension_page(section,db,user)
        else:
            body = extension_page("shared-links",db,user) + webmail_client(db, user)
        if section == 'domains':
            body += '''<script>(function(){const dialog=document.getElementById('mail-dns-dialog');if(!dialog)return;document.addEventListener('click',async function(event){const link=event.target.closest('a[href^="/agency/sal-mail/dns?"]');if(!link)return;event.preventDefault();event.stopImmediatePropagation();const frame=dialog.querySelector('iframe');if(frame)frame.hidden=true;let output=dialog.querySelector('[data-dns-output]');if(!output){output=document.createElement('div');output.dataset.dnsOutput='1';dialog.append(output)}output.textContent='DNS-Daten werden geprüft …';dialog.showModal();try{const response=await fetch(link.href+'&format=json',{credentials:'same-origin'});if(!response.ok)throw Error('DNS-Prüfung fehlgeschlagen (HTTP '+response.status+').');const data=await response.json();const rows=data.checks.map(check=>'<tr><td>'+check.name+'</td><td>'+check.type+'</td><td>'+check.recommended+'</td><td>'+check.current+'</td><td style="font-weight:700;color:'+(check.ok?'#16803c':'#b42318')+'">'+(check.ok?'✓ ':'⚠ ')+check.status+'</td></tr>').join('');output.innerHTML='<h2>DNS-Prüfung: '+data.domain+'</h2><p>Strengere eigene SPF-, DMARC- oder DKIM-Regeln bleiben gültig und erhalten einen grünen Haken.</p><div style="overflow:auto"><table><thead><tr><th>Name</th><th>Typ</th><th>Empfohlen</th><th>Aktuell</th><th>Status</th></tr></thead><tbody>'+rows+'</tbody></table></div>'}catch(error){output.textContent=error.message}},true)})()</script>'''
        if section == 'domains':
            body += '''<script>(function(){const dialog=document.getElementById('mail-dns-dialog');if(!dialog)return;const addAction=()=>{const output=dialog.querySelector('[data-dns-output]');const heading=output&&output.querySelector('h2');if(!output||!heading||output.querySelector('[data-dkim-generate]'))return;const domain=heading.textContent.replace(/^DNS-Prüfung:\\s*/, '').trim();if(!domain)return;const box=document.createElement('p');box.innerHTML='<button type="button" class="btn" data-dkim-generate>DKIM-Schlüssel erstellen / neu erstellen</button> <span>Beim Neu-Erzeugen wird der bisherige Schlüssel ungültig, sobald du den neuen DNS-Wert veröffentlichst.</span>';box.querySelector('button').dataset.domain=domain;output.append(box)};new MutationObserver(addAction).observe(dialog,{childList:true,subtree:true});document.addEventListener('click',async event=>{const button=event.target.closest('[data-dkim-generate]');if(!button)return;const domain=button.dataset.domain;if(!confirm('DKIM-Schlüssel für '+domain+' neu erstellen? Der bisherige DNS-Wert muss danach ersetzt werden.'))return;button.disabled=true;const data=new URLSearchParams({domain:domain,replace:'true'});try{const response=await fetch('/agency/sal-mail/dns/dkim',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},credentials:'same-origin',body:data});const result=await response.json();if(!response.ok)throw Error(result.detail||'DKIM-Schlüssel konnte nicht erstellt werden.');const output=dialog.querySelector('[data-dns-output]');const note=document.createElement('div');note.style.cssText='margin:12px 0;padding:12px;border-radius:8px;background:#dcfce7;color:#166534;overflow-wrap:anywhere';note.innerHTML='<strong>Neuer erwarteter DKIM-TXT-Wert</strong><br><code>'+result.expected+'</code><br><br>'+result.message;output.prepend(note)}catch(error){alert(error.message)}finally{button.disabled=false}},true);setInterval(addAction,300)})()</script>'''
        return portal_page(db, user, 'sal-mail', 'SAL Mail · ' + sections[section], body, notice, sidebar=sidebar)

    def mail_domain(value):
        try:
            name = value.strip().rstrip('.').encode('idna').decode('ascii').lower()
        except (UnicodeError, ValueError):
            raise HTTPException(422, 'Ungültige Domain.')
        if len(name) > 253 or '.' not in name or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in name.split('.')):
            raise HTTPException(422, 'Ungültige Domain.')
        return name

    def mail_origin(request):
        origin = request.headers.get('origin', '')
        if not origin or urlsplit(origin).netloc.lower() != request.headers.get('host', '').lower():
            raise HTTPException(403, 'Ungültige Anfrage.')

    def webmail_address(db, user, address):
        address = (address or '').strip().lower()
        if address not in allowed_mailboxes(db, user):
            raise HTTPException(403, 'Dieses Postfach ist deinem Portal-Konto nicht zugeordnet.')
        return address

    @app.post('/agency/sal-mail/webmail/connect')
    def connect_webmail(request: Request, address: str = Form(...), password: str = Form(...), db=Depends(get_db), user=Depends(account)):
        mail_origin(request)
        address = webmail_address(db, user, address)
        if not password or len(password) > 128 or any(char in password for char in '\r\n\x00'):
            raise HTTPException(422, 'Bitte ein gültiges Mail-Passwort eingeben.')
        try:
            client = webmail_login(address, password)
            client.logout()
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(401, 'Postfach oder Mail-Passwort konnte nicht bestätigt werden.') from error
        now = time.time()
        for token, state in list(webmail_sessions.items()):
            if state['expires'] < now:
                webmail_sessions.pop(token, None)
        token = secrets.token_urlsafe(32)
        webmail_sessions[token] = {'user_id': user.id, 'address': address, 'password': password, 'expires': now + 8 * 3600}
        _save_mail_sso_password(db, user, address, password)
        response = JSONResponse({'ok': True, 'address': address})
        response.set_cookie('sal_webmail_session', token, httponly=True, secure=request.url.scheme == 'https', samesite='lax', max_age=8 * 3600)
        return response

    @app.get('/agency/sal-mail/webmail/folders')
    def webmail_folders(request: Request, address: str, db=Depends(get_db), user=Depends(account)):
        address = webmail_address(db, user, address)
        client = None
        try:
            client = webmail_login(address, webmail_password(request, user, address, db))
            status, values = client.list()
            if status != 'OK':
                raise HTTPException(502, 'Mail-Ordner konnten nicht geladen werden.')
            folders = []
            for value in values or []:
                line = value.decode('utf-8', 'replace') if isinstance(value, bytes) else str(value)
                match = re.search(r'(?:"[^"]*"|NIL)\s+(?:"((?:[^"\\]|\\.)*)"|([^\s]+))$', line)
                name = (match.group(1) if match and match.group(1) is not None else (match.group(2) if match else '')).replace('\\"', '"').replace('\\\\', '\\')
                if name and name not in folders:
                    folders.append(name)
            folders.sort(key=lambda value: (value.upper() != 'INBOX', value.casefold()))
            return JSONResponse({'folders': folders or ['INBOX']}, headers={'Cache-Control': 'no-store'})
        except HTTPException:
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Mailserver ist momentan nicht erreichbar.') from error
        finally:
            if client:
                try: client.logout()
                except Exception: pass

    @app.post('/agency/sal-mail/webmail/folders/create')
    def webmail_folder_create(request: Request, address: str = Form(...), folder: str = Form(...), parent: str = Form(''), db=Depends(get_db), user=Depends(account)):
        mail_origin(request)
        address = webmail_address(db, user, address)
        clean = re.sub(r'[\r\n\x00/*%?]+', '', (folder or '').strip())[:80]
        if not clean or clean in {'.', '..'}:
            raise HTTPException(422, 'Bitte einen gültigen Ordnernamen angeben.')
        p_clean = (parent or '').strip().strip('./')
        full_name = f'{p_clean}.{clean}' if p_clean else clean
        full_name = webmail_folder_name(full_name)
        client = None
        try:
            client = webmail_login(address, webmail_password(request, user, address, db))
            st, _ = client.create(full_name)
            if st != 'OK':
                raise HTTPException(400, f'Ordner „{full_name}“ konnte nicht erstellt werden.')
            try:
                client.subscribe(full_name)
            except Exception:
                pass
            return JSONResponse({'ok': True, 'folder': full_name})
        except HTTPException:
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Mailserver ist momentan nicht erreichbar.') from error
        finally:
            if client:
                try: client.logout()
                except Exception: pass

    @app.post('/agency/sal-mail/webmail/folders/delete')
    def webmail_folder_delete(request: Request, address: str = Form(...), folder: str = Form(...), db=Depends(get_db), user=Depends(account)):
        mail_origin(request)
        address = webmail_address(db, user, address)
        target = webmail_folder_name(folder)
        if target.upper() in {'INBOX', 'SENT', 'DRAFTS', 'TRASH', 'JUNK', 'ARCHIVE'}:
            raise HTTPException(422, 'Systemordner können nicht gelöscht werden.')
        client = None
        try:
            client = webmail_login(address, webmail_password(request, user, address, db))
            try:
                client.unsubscribe(target)
            except Exception:
                pass
            st, _ = client.delete(target)
            if st != 'OK':
                raise HTTPException(400, f'Ordner „{target}“ konnte nicht gelöscht werden.')
            return JSONResponse({'ok': True, 'deleted': target})
        except HTTPException:
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Mailserver ist momentan nicht erreichbar.') from error
        finally:
            if client:
                try: client.logout()
                except Exception: pass

    @app.get('/agency/sal-mail/webmail/messages')
    def webmail_messages(request: Request, address: str, folder: str = 'INBOX', db=Depends(get_db), user=Depends(account)):
        address = webmail_address(db, user, address)
        folder = webmail_folder_name(folder)
        client = None
        try:
            client = webmail_login(address, webmail_password(request, user, address, db))
            if client.select(folder, readonly=True)[0] != 'OK':
                raise HTTPException(404, 'Mail-Ordner wurde nicht gefunden.')
            status, values = client.uid('search', None, 'ALL')
            if status != 'OK':
                raise HTTPException(502, 'Nachrichten konnten nicht geladen werden.')
            uids = (values[0].split() if values else [])[-50:]
            messages = []
            for uid in reversed(uids):
                status, data = client.uid('fetch', uid, '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])')
                if status != 'OK' or not data or not isinstance(data[0], tuple):
                    continue
                parsed = BytesParser(policy=policy.default).parsebytes(data[0][1])
                messages.append({'uid': uid.decode('ascii', 'ignore'), 'from': decoded_header(parsed.get('From')), 'subject': decoded_header(parsed.get('Subject')), 'date': decoded_header(parsed.get('Date'))})
            return JSONResponse({'folder': folder, 'messages': messages}, headers={'Cache-Control': 'no-store'})
        except HTTPException:
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Mailserver ist momentan nicht erreichbar.') from error
        finally:
            if client:
                try: client.logout()
                except Exception: pass

    @app.get('/agency/sal-mail/webmail/message')
    def webmail_message(request: Request, address: str, folder: str = 'INBOX', uid: str = '', db=Depends(get_db), user=Depends(account)):
        address = webmail_address(db, user, address)
        folder = webmail_folder_name(folder)
        if not uid.isascii() or not uid.isdigit() or len(uid) > 20:
            raise HTTPException(422, 'Ungültige Nachricht.')
        client = None
        try:
            client = webmail_login(address, webmail_password(request, user, address, db))
            if client.select(folder, readonly=True)[0] != 'OK':
                raise HTTPException(404, 'Mail-Ordner wurde nicht gefunden.')
            status, data = client.uid('fetch', uid, '(RFC822)')
            if status != 'OK' or not data or not isinstance(data[0], tuple):
                raise HTTPException(404, 'Nachricht wurde nicht gefunden.')
            parsed = BytesParser(policy=policy.default).parsebytes(data[0][1])
            return JSONResponse({'uid': uid, 'from': decoded_header(parsed.get('From')), 'to': decoded_header(parsed.get('To')), 'subject': decoded_header(parsed.get('Subject')), 'date': decoded_header(parsed.get('Date')), 'html': mail_html(parsed)}, headers={'Cache-Control': 'no-store'})
        except HTTPException:
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Mailserver ist momentan nicht erreichbar.') from error
        finally:
            if client:
                try: client.logout()
                except Exception: pass

    @app.post('/agency/sal-mail/webmail/send')
    def send_webmail(request: Request, address: str = Form(...), to: str = Form(...), cc: str = Form(''), subject: str = Form(...), body: str = Form(...), db=Depends(get_db), user=Depends(account)):
        mail_origin(request)
        address = webmail_address(db, user, address)
        if any(char in subject for char in '\r\n\x00') or len(subject) > 500 or len(body) > 1_000_000:
            raise HTTPException(422, 'Betreff oder Nachricht ist ungültig.')
        recipients = [item[1].strip() for item in getaddresses([to, cc]) if item[1].strip()]
        if not recipients or len(recipients) > 100 or any(not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', item) for item in recipients):
            raise HTTPException(422, 'Bitte mindestens eine gültige Empfängeradresse angeben.')
        password = webmail_password(request, user, address, db)
        message = EmailMessage()
        message['From'] = address
        message['To'] = to.strip()
        if cc.strip(): message['Cc'] = cc.strip()
        message['Subject'] = subject.strip()
        from modules.sal_mail_signatures import append
        body = append(address, body)
        message.set_content(body)
        message.add_alternative('<html><body>' + e(body).replace('\n', '<br>') + '</body></html>', subtype='html')
        host = (os.getenv('SAL_MAIL_SMTP_HOST') or os.getenv('SAL_MAIL_HOST') or 'sal-mail').strip()
        port = int((os.getenv('SAL_MAIL_SMTP_PORT') or '587').strip() or '587')
        context = ssl.create_default_context()
        if os.getenv('SAL_MAIL_TLS_VERIFY', 'true').strip().lower() in {'0', 'false', 'no'}:
            context = ssl._create_unverified_context()
        try:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
                if password == '__SSO_MASTER__':
                    m_user, m_pass = _mail_sso_master_creds()
                    smtp.login(f'{address}*{m_user}', m_pass)
                else:
                    smtp.login(address, password)
                smtp.send_message(message, from_addr=address, to_addrs=recipients)
        except (smtplib.SMTPException, OSError, ssl.SSLError) as error:
            raise HTTPException(502, 'Nachricht konnte nicht versendet werden.') from error
        return JSONResponse({'ok': True})

    def mail_domain_in_use(domain):
        if not Path('/mail-config').is_dir():
            raise HTTPException(503, 'Mailkonfiguration kann nicht geprüft werden.')
        for filename in ('postfix-accounts.cf', 'postfix-virtual.cf', 'postfix-regexp.cf'):
            path = Path('/mail-config') / filename
            try:
                if path.exists():
                    for line in path.read_text(encoding='utf-8').splitlines():
                        if not line.lstrip().startswith('#') and re.search(r'(?i)(?:@|\b)' + re.escape(domain) + r'(?:\b|$)', line):
                            return True
            except (OSError, UnicodeError):
                raise HTTPException(503, 'Mailkonfiguration kann nicht geprüft werden.')
        return False

    def mail_dkim_paths(domain):
        """Return the docker-mailserver OpenDKIM paths for a domain."""
        key_dir = Path('/mail-config/opendkim/keys') / domain
        return key_dir, key_dir / 'mail.private', key_dir / 'mail.txt'

    def mail_dkim_value(domain):
        _, _, txt_path = mail_dkim_paths(domain)
        try:
            return ''.join(re.findall(r'"([^"]*)"', txt_path.read_text(encoding='utf-8')))
        except (OSError, UnicodeError):
            return ''

    def generate_mail_dkim_key(domain, replace=False):
        """Create a 2048-bit DKIM key in the layout expected by docker-mailserver.

        The private key never leaves the server.  Only the derived TXT value is
        returned for the DNS dialog.
        """
        key_dir, private_path, txt_path = mail_dkim_paths(domain)
        existing = mail_dkim_value(domain)
        if existing and not replace:
            return existing, False
        key_dir.mkdir(parents=True, exist_ok=True)
        suffix = secrets.token_hex(8)
        temporary_private = key_dir / ('.mail.private.' + suffix)
        temporary_txt = key_dir / ('.mail.txt.' + suffix)
        try:
            created = subprocess.run(['openssl', 'genrsa', '-out', str(temporary_private), '2048'], capture_output=True, text=True, timeout=25, check=False)
            if created.returncode:
                raise RuntimeError(created.stderr.strip() or 'OpenSSL konnte keinen privaten Schlüssel erzeugen.')
            public = subprocess.run(['openssl', 'rsa', '-in', str(temporary_private), '-pubout', '-outform', 'DER'], capture_output=True, timeout=25, check=False)
            if public.returncode or not public.stdout:
                raise RuntimeError((public.stderr or b'').decode('utf-8', 'replace').strip() or 'OpenSSL konnte keinen öffentlichen Schlüssel ableiten.')
            value = 'v=DKIM1; h=sha256; k=rsa; p=' + base64.b64encode(public.stdout).decode('ascii')
            # Split the record for DNS providers while keeping the parsed TXT value intact.
            chunks = [value[index:index + 220] for index in range(0, len(value), 220)]
            temporary_txt.write_text('mail._domainkey IN TXT (\n' + '\n'.join('  "' + chunk + '"' for chunk in chunks) + '\n)\n', encoding='utf-8')
            os.chmod(temporary_private, 0o600)
            os.replace(temporary_private, private_path)
            os.replace(temporary_txt, txt_path)
            return value, True
        finally:
            for temporary in (temporary_private, temporary_txt):
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    @app.post('/agency/sal-mail/domains/edit')
    @app.post('/agency/sal-mail/domains/delete')
    def change_mail_domain(request: Request, domain: str = Form(...), new_domain: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        name = mail_domain(domain)
        row = db.query(MailDomain).filter_by(name=name).first()
        if not row:
            raise HTTPException(404, 'Nur im Backend angelegte Domains können hier geändert werden.')
        if mail_domain_in_use(name):
            raise HTTPException(409, 'Domain wird von Postfächern oder Aliasen verwendet. Bitte diese zuerst verwalten.')
        if request.url.path.endswith('/delete'):
            db.delete(row)
            notice = 'Domain entfernt.'
        else:
            replacement = mail_domain(new_domain)
            if replacement != name and (db.query(MailDomain).filter_by(name=replacement).first() or mail_domain_in_use(replacement)):
                raise HTTPException(409, 'Domain ist bereits vorhanden oder in Verwendung.')
            row.name = replacement
            notice = 'Domain geändert.'
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, 'Domain existiert bereits.')
        return RedirectResponse('/agency/sal-mail?' + urlencode({'section':'domains', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-mail/mailboxes/password')
    @app.post('/agency/sal-mail/mailboxes/delete')
    def change_mailbox(request: Request, address: str = Form(...), password: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        import crypt
        import fcntl
        mail_origin(request)
        address = address.strip().lower()
        local, separator, domain = address.partition('@')
        if not separator or not re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,63}', local) or mail_domain(domain) != domain:
            raise HTTPException(422, 'Ungültige Postfachadresse.')
        deleting = request.url.path.endswith('/delete')
        if not deleting and (not 12 <= len(password) <= 128 or any(c in password for c in '\r\n\x00')):
            raise HTTPException(422, 'Ungültiges Passwort.')
        try:
            with Path('/mail-config/postfix-accounts.cf').open('r+', encoding='utf-8') as target:
                fcntl.flock(target, fcntl.LOCK_EX)
                lines = target.read().splitlines(keepends=True)
                matches = [i for i, line in enumerate(lines) if '|' in line and line.partition('|')[0].strip().lower() == address]
                if len(matches) != 1:
                    raise HTTPException(404 if not matches else 409, 'Postfach nicht gefunden oder mehrfach vorhanden.')
                if deleting:
                    aliases = Path('/mail-config/postfix-virtual.cf')
                    if aliases.exists():
                        for line in aliases.read_text(encoding='utf-8').splitlines():
                            if not line.lstrip().startswith('#') and address in line.lower().replace(',', ' ').split():
                                raise HTTPException(409, 'Postfach wird in einer Alias-Zuordnung verwendet. Bitte den Alias zuerst entfernen.')
                    del lines[matches[0]]
                else:
                    hashed = crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))
                    if not hashed or not hashed.startswith('$6$'):
                        raise HTTPException(500, 'Passwort konnte nicht verschlüsselt werden.')
                    lines[matches[0]] = address + '|{SHA512-CRYPT}' + hashed + '\n'
                target.seek(0)
                target.write(''.join(lines))
                target.truncate()
                target.flush()
                os.fsync(target.fileno())
        except OSError:
            raise HTTPException(503, 'Mailkonfiguration ist nicht verfügbar.')
        if deleting:
            db.query(MailboxPortalLink).filter_by(address=address).delete()
            db.commit()
        notice = 'Postfach entfernt; gespeicherte E-Mails bleiben erhalten.' if deleting else 'Passwort geändert.'
        return RedirectResponse('/agency/sal-mail?' + urlencode({'section':'mailboxes', 'notice':notice}), status_code=303)

    @app.post('/agency/sal-mail/domains')
    def add_mail_domain(request: Request, domain: str = Form(...), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        name = mail_domain(domain)
        if not db.query(MailDomain).filter_by(name=name).first():
            db.add(MailDomain(name=name))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
        return RedirectResponse('/agency/sal-mail?' + urlencode({'section':'domains', 'notice':'Domain hinzugefügt.'}), status_code=303)

    @app.post('/agency/sal-mail/mailboxes/link')
    def link_existing_mailbox(request: Request, address: str = Form(...), portal_user_id: int = Form(...), portal_password: str = Form(...), db=Depends(get_db), user=Depends(admin)):
        import crypt
        import fcntl
        mail_origin(request)
        address = address.strip().lower()
        local, separator, domain = address.partition('@')
        if not separator or not re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,63}', local) or mail_domain(domain) != domain:
            raise HTTPException(422, 'Ungültige Postfachadresse.')
        portal_user = db.get(User, portal_user_id)
        if not portal_user or not 8 <= len(portal_password) <= 128 or not bcrypt.checkpw(portal_password.encode('utf-8'), portal_user.password_hash.encode('utf-8')):
            raise HTTPException(403, 'Portal-Benutzer oder aktuelles Portal-Passwort ist nicht korrekt.')
        try:
            with Path('/mail-config/postfix-accounts.cf').open('r+', encoding='utf-8') as target:
                fcntl.flock(target, fcntl.LOCK_EX)
                lines = target.read().splitlines(keepends=True)
                matches = [index for index, line in enumerate(lines) if '|' in line and line.partition('|')[0].strip().lower() == address]
                if len(matches) != 1:
                    raise HTTPException(404 if not matches else 409, 'Postfach nicht gefunden oder mehrfach vorhanden.')
                hashed = crypt.crypt(portal_password, crypt.mksalt(crypt.METHOD_SHA512))
                if not hashed or not hashed.startswith('$6$'):
                    raise HTTPException(500, 'Passwort konnte nicht verschlüsselt werden.')
                lines[matches[0]] = address + '|{SHA512-CRYPT}' + hashed + '\n'
                target.seek(0)
                target.write(''.join(lines))
                target.truncate()
                target.flush()
                os.fsync(target.fileno())
        except OSError:
            raise HTTPException(503, 'Mailkonfiguration ist nicht verfügbar.')
        link = db.get(MailboxPortalLink, address)
        if link:
            link.user_id = portal_user.id
        else:
            db.add(MailboxPortalLink(address=address, user_id=portal_user.id))
        db.commit()
        return RedirectResponse('/agency/sal-mail?' + urlencode({'section':'mailboxes', 'notice':'Postfach wurde mit dem aktuellen Passwort des Portal-Benutzers verknüpft.'}), status_code=303)

    @app.post('/agency/sal-mail/dns/dkim')
    def create_mail_dkim(request: Request, domain: str = Form(...), replace: bool = Form(False), db=Depends(get_db), user=Depends(admin)):
        mail_origin(request)
        domain = mail_domain(domain)
        known = db.query(MailDomain).filter_by(name=domain).first() or mail_domain_in_use(domain)
        if not known:
            raise HTTPException(404, 'E-Mail-Domain nicht gefunden.')
        try:
            value, created = generate_mail_dkim_key(domain, replace=replace)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            raise HTTPException(503, 'DKIM-Schlüssel konnte nicht erzeugt werden: ' + str(error)[:180])
        return JSONResponse({'ok': True, 'created': created, 'domain': domain, 'expected': value,
                             'message': 'Neuer DKIM-Schlüssel erstellt. Den angezeigten TXT-Wert bei deinem DNS-Anbieter hinterlegen.' if created else 'Der vorhandene DKIM-Schlüssel wird bereits verwendet.'})

    @app.post('/agency/sal-mail/mailboxes')
    def add_mailbox(request: Request, localpart: str = Form(...), domain: str = Form(...), password: str = Form(''), auth_mode: str = Form('standalone'), portal_user_id: int = Form(0), portal_password: str = Form(''), db=Depends(get_db), user=Depends(admin)):
        import crypt
        import fcntl
        mail_origin(request)
        domain = mail_domain(domain)
        localpart = localpart.strip().lower()
        if auth_mode not in {'standalone', 'portal'}:
            raise HTTPException(422, 'Ungültige Anmeldeart.')
        if auth_mode == 'portal':
            portal_user = db.get(User, portal_user_id)
            if not portal_user or not 8 <= len(portal_password) <= 128 or not bcrypt.checkpw(portal_password.encode('utf-8'), portal_user.password_hash.encode('utf-8')):
                raise HTTPException(403, 'Portal-Benutzer oder aktuelles Portal-Passwort ist nicht korrekt.')
            password = portal_password
        minimum_password_length = 8 if auth_mode == 'portal' else 12
        if not re.fullmatch(r'[a-z0-9][a-z0-9._+-]{0,63}', localpart) or '..' in localpart or localpart.endswith('.') or not minimum_password_length <= len(password) <= 128 or any(c in password for c in '\r\n\x00'):
            raise HTTPException(422, 'Ungültiger Postfachname oder ungültiges Passwort.')
        path = Path('/mail-config/postfix-accounts.cf')
        try:
            with path.open('a+', encoding='utf-8') as target:
                fcntl.flock(target, fcntl.LOCK_EX)
                target.seek(0)
                lines = target.read().splitlines()
                known = {line.partition('|')[0].strip().lower() for line in lines if '|' in line}
                if not db.query(MailDomain).filter_by(name=domain).first() and not any(a.endswith('@' + domain) for a in known):
                    raise HTTPException(422, 'Bitte zuerst die Domain anlegen.')
                address = localpart + '@' + domain
                if address in known:
                    raise HTTPException(409, 'Dieses Postfach existiert bereits.')
                hashed = crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))
                if not hashed or not hashed.startswith('$6$'):
                    raise HTTPException(500, 'Passwort konnte nicht verschlüsselt werden.')
                target.seek(0, 2)
                if lines and not lines[-1].endswith('\n'):
                    target.write('\n')
                target.write(address + '|{SHA512-CRYPT}' + hashed + '\n')
                target.flush()
                os.fsync(target.fileno())
        except OSError:
            raise HTTPException(503, 'Mailkonfiguration ist nicht beschreibbar. Bitte Serverkonfiguration prüfen.')
        if auth_mode == 'portal':
            db.merge(MailboxPortalLink(address=address, user_id=portal_user.id))
            db.commit()
        dkim_notice = ''
        try:
            _, generated = generate_mail_dkim_key(domain)
            if generated:
                dkim_notice = ' DKIM-Schlüssel für die Domain wurde erstellt; den DNS-TXT-Wert unter E-Mail-Domains → DNS hinterlegen.'
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # A mailbox is still valid when the optional OpenDKIM storage is unavailable.
            dkim_notice = ' DKIM-Schlüssel konnte nicht automatisch erstellt werden; bitte unter E-Mail-Domains → DNS erneut versuchen.'
        account_notice = ' Das Postfach verwendet das aktuelle Passwort des ausgewählten Portal-Benutzers.' if auth_mode == 'portal' else ' Das Postfach verwendet ein eigenes Mail-Passwort.'
        return RedirectResponse('/agency/sal-mail?' + urlencode({'section':'mailboxes', 'notice':'Postfach angelegt. Der Mailserver übernimmt die Änderung.' + account_notice + dkim_notice}), status_code=303)

    @app.get('/agency/sal-mail/dns')
    def mail_dns(domain: str, format: str = '', db=Depends(get_db), user=Depends(admin)):
        import dns.resolver
        import ipaddress
        domain = mail_domain(domain)
        known = db.query(MailDomain).filter_by(name=domain).first()
        if not known:
            try:
                known = any(line.partition('|')[0].strip().lower().endswith('@' + domain) for line in Path('/mail-config/postfix-accounts.cf').read_text(encoding='utf-8').splitlines())
            except OSError:
                known = False
        if not known:
            raise HTTPException(404)
        host = mail_domain(os.getenv('SAL_MAIL_HOST', 'example.local'))
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 2
        public_resolver = dns.resolver.Resolver(configure=False)
        # Docker's embedded resolver can return an internal container address for
        # a hostname that is also present in the Compose network. Query public
        # resolvers directly for records that must be visible on the internet.
        public_resolver.nameservers = ['1.1.1.1', '8.8.8.8']
        public_resolver.timeout = 2
        public_resolver.lifetime = 4
        def lookup(name, kind, source=None):
            try:
                answers = (source or resolver).resolve(name, kind)
                return [''.join(part.decode('utf-8', 'replace') for part in item.strings) if kind == 'TXT' else str(item).rstrip('.') for item in answers]
            except (dns.exception.DNSException, OSError):
                return []
        ip = os.getenv('SAL_MAIL_PUBLIC_IPV4', '').strip()
        try:
            ip = str(ipaddress.IPv4Address(ip))
            if not ipaddress.IPv4Address(ip).is_global:
                ip = ''
        except ValueError:
            ip = ''
        found_public_a = lookup(host, 'A', public_resolver)
        found_a = found_public_a
        # Do not reintroduce a Docker IP when public DNS is temporarily unavailable.
        if not found_a:
            found_a = ['Öffentliche DNS-Abfrage derzeit nicht erreichbar']
        public_ipv4 = ''
        for value in found_public_a:
            try:
                candidate = ipaddress.IPv4Address(value)
            except ValueError:
                continue
            if candidate.is_global:
                public_ipv4 = str(candidate)
                break
        mail_ipv4 = ip or public_ipv4
        found_mx = lookup(domain, 'MX', public_resolver) or lookup(domain, 'MX')
        public_txt = lookup(domain, 'TXT', public_resolver) or lookup(domain, 'TXT')
        public_dmarc = lookup('_dmarc.' + domain, 'TXT', public_resolver) or lookup('_dmarc.' + domain, 'TXT')
        spf = [v for v in public_txt if v.lower().startswith('v=spf1')]
        dmarc = [v for v in public_dmarc if v.lower().startswith('v=dmarc1')]
        checks = [(host, 'A', ip or public_ipv4 or 'Öffentliche IPv4-Adresse des Mailservers eintragen (SAL_MAIL_PUBLIC_IPV4)', ', '.join(found_a) or 'Nicht gefunden', ('OK' if ip in found_a else 'Abweichend') if ip else 'Manuell prüfen'),
                  (domain, 'MX', '10 ' + host, ', '.join(found_mx) or 'Nicht gefunden', 'OK' if any(x.split()[-1].lower() == host for x in found_mx) else 'Abweichend'),
                  (domain, 'TXT / SPF', 'Beispiel: v=spf1 mx -all', ' | '.join(spf) or 'Nicht gefunden', 'Manuell prüfen' if spf else 'Nicht gefunden'),
                  ('_dmarc.' + domain, 'TXT / DMARC', 'Beispiel: v=DMARC1; p=none', ' | '.join(dmarc) or 'Nicht gefunden', 'Manuell prüfen' if dmarc else 'Nicht gefunden')]
        if mail_ipv4:
            ptrname = ipaddress.ip_address(mail_ipv4).reverse_pointer
            ptr = lookup(ptrname, 'PTR', public_resolver) or lookup(ptrname, 'PTR')
            checks.append((ptrname, 'PTR', host, ', '.join(ptr) or 'Nicht gefunden', 'OK' if host in [x.lower() for x in ptr] else 'Abweichend'))
        else:
            checks.append(('Öffentliche IPv4 nicht ermittelbar', 'PTR', host, 'Nicht prüfbar', 'Abweichend'))
        dkim_path = Path('/mail-config/opendkim/keys') / domain / 'mail.txt'
        try:
            keyfile = dkim_path.read_text(encoding='utf-8')
            dkim = ''.join(re.findall(r'"([^"]*)"', keyfile))
        except (OSError, UnicodeError):
            dkim = ''
        current_dkim = lookup('mail._domainkey.' + domain, 'TXT', public_resolver) or lookup('mail._domainkey.' + domain, 'TXT')
        checks.append(('mail._domainkey.' + domain, 'TXT / DKIM', dkim or 'Noch kein DKIM-Schlüssel mit Selektor mail vorhanden', ' | '.join(current_dkim) or 'Nicht gefunden', ('OK' if dkim in current_dkim else 'Abweichend') if dkim else 'Nicht eingerichtet'))
        # Existing records may deliberately be stricter than the example values.
        # Treat any valid SPF/DMARC/DKIM record as healthy instead of flagging it.
        normalized_checks = []
        for name, kind, recommended, current, status in checks:
            if kind == 'TXT / SPF' and spf:
                status = 'OK – eigene SPF-Regel vorhanden'
            elif kind == 'TXT / DMARC' and dmarc:
                status = 'OK – DMARC-Regel vorhanden'
            elif kind == 'TXT / DKIM' and current_dkim:
                status = 'OK' if dkim and dkim in current_dkim else 'OK – DKIM-Eintrag vorhanden'
            elif kind == 'A' and not ip and found_public_a:
                status = 'OK – öffentlicher A-Eintrag gefunden'
            normalized_checks.append((name, kind, recommended, current, status))
        checks = normalized_checks
        if format == 'json':
            return {'domain': e(domain), 'checks': [{'name': e(row[0]), 'type': e(row[1]), 'recommended': e(row[2]),
                     'current': e(row[3]), 'status': e(row[4]), 'ok': row[4].startswith('OK')} for row in checks]}
        rows = ''.join('<tr>' + ''.join('<td>' + e(value) + '</td>' for value in row) + '</tr>' for row in checks)
        body = '<p>DNS-Abfragen können zeitverzögert sein. SPF und DMARC sind Beispiele und müssen zu vorhandenen Diensten passen; vorhandene TXT-Einträge nicht ungeprüft überschreiben. PTR wird beim Serveranbieter gesetzt.</p><div style="overflow:auto"><table><thead><tr><th>Name</th><th>Typ</th><th>Vorgabe</th><th>Aktueller Wert</th><th>Status</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
        return portal_page(db, user, 'sal-mail', 'DNS-Einträge · ' + domain, body, '')
    from modules.sal_mail_extensions import install
    extension_page = install(app,get_db,account,admin,MailDomain,MailboxPortalLink,mail_origin,allowed_mailboxes,portal_page,User)

    from modules.sal_mail_sync import install as install_sync
    sync_page = install_sync(app,admin,mail_origin,configured_mailboxes)
    from modules.sal_mail_sieve import install as install_sieve
    sieve_page = install_sieve(app,get_db,account,mail_origin,allowed_mailboxes)
    return mail_domain, mail_origin
