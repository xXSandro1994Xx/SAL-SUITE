# SAL GitHub – Eigenständiger Git-Server & GitHub-Mirror

Selbst gehostete Git-Plattform der **SAL Suite** (erreichbar über `git.<domain>` oder `/GIT/`):
- **Echter Git Smart-HTTP-Server** (`git clone`, `git pull`, `git push`) für öffentliche & private Repositories
- **GitHub.com Spiegelung** (Push-Mirror automatisch nach jedem `git push` oder per 1-Klick + Pull-Mirror)
- **PostgreSQL-Datenbank** unter `./SAL DATA/SAL GitHub/DB` und Git-Repositories unter `./SAL DATA/SAL GitHub/repos`
- **SAL SSO** sowie eigene Benutzer- & Admin-Oberfläche (`/admin`) und zentrale Steuerung im **SAL Backend**
