"""Setup guide for the separately managed Stalwart mail service."""
import html

PLUGIN_META = {
    "id": "sal_mail_setup",
    "name": "SAL Mail – Einrichtung",
    "version": "0.1",
    "author": "SAL",
    "description": "Einrichtungshilfe für den separaten Stalwart-Mailserver.",
}


def render_admin(request, user, db):
    if not user or user.role != "admin":
        return '<div class="card">Nur Administratoren dürfen diese Seite öffnen.</div>'
    command = html.escape('docker compose -f compose.mail.yml --profile setup up -d')
    tunnel = html.escape('ssh -L 18080:127.0.0.1:18080 BENUTZER@SERVER')
    return f'''<div class="card"><h2>✉️ Mailserver einrichten</h2>
    <p>Die Maildienste laufen getrennt von der Suite. Diese Seite startet oder verändert keinen Server.</p>
    <ol><li>Vorhandene Maildienste und die Ports 25, 465, 587, 993 und 4190 prüfen.</li>
    <li>Auf dem Docker-Server im Projektordner starten: <code>{command}</code></li>
    <li>Für den lokalen Einrichtungsassistenten einen SSH-Tunnel öffnen: <code>{tunnel}</code>
    und danach <code>http://127.0.0.1:18080</code> im eigenen Browser aufrufen.</li>
    <li>Mail-Hostname, Domain und DNS zunächst im Assistenten einrichten. Anschließend TLS und Erreichbarkeit prüfen.</li></ol>
    <p>Technitium-Anbindung, Postfachzuordnung und Webmail im Portal sind noch nicht eingerichtet.</p>
    <p><a class="btn btn-secondary" href="https://stalw.art/docs/install/platform/docker/" target="_blank" rel="noopener noreferrer">Offizielle Einrichtungsanleitung</a></p></div>'''
