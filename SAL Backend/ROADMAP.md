# Roadmap – SAL Backend

Geplante Weiterentwicklungen für die zentrale Administrations-Oberfläche **SAL Backend**.

## Kurzfristig
- Automatische Live-Synchronisation geänderter Logos und SEO-Einstellungen in die jeweiligen Plattform-Datenbanken per Push-Webhook.
- Log-Viewer direkt in der Weboberfläche (`docker compose logs --tail=100 <service>`) mit Suchfunktion.
- Geplante automatische Backups aller PostgreSQL-Datenbanken mit Download-Möglichkeit.

## Mittelfristig
- Granulare Admin-Rollen (z. B. Technik-Admin vs. Community-Moderator vs. SEO-Redakteur).
- Echtzeit-Ressourcenmonitor (CPU, RAM, Speicherplatz pro Container & Volume) mit Warnung bei PID-/RAM-Engpässen.
- Ein-Klick-Rollbacks nach fehlgeschlagenen Updates.

## Langfristig
- Multi-Node-Verwaltung für verteilte SAL-Suite-Installationen auf mehreren Servern.
- Audit-Log für alle administrativen Eingriffe und Konfigurationsänderungen.
