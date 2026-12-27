# SAL Passwortmanager – Firefox-Erweiterung

Diese Firefox-Erweiterung verbindet deinen persönlichen SAL-Passwortmanager direkt mit Firefox – ähnlich wie Bitwarden:

- **Automatisches Erkennen & Einfügen (Autofill)** über das Schlüssel-Symbol direkt im Login-Feld, über das Popup oder per Tastenkürzel **`Strg+Umschalt+L`**.
- **Badge-Zähler** am Erweiterungs-Symbol zeigt sofort an, wie viele gespeicherte Logins zur aktuellen Webseite passen.
- **Live-2FA-Codes (TOTP)** mit 30-Sekunden-Countdown und 1-Klick-Kopieren.
- **Neue Logins speichern** per Banner beim Einloggen oder über „+ Speichern“ im Popup.
- **Passwort-Generator** direkt im Popup.

## Installation in Firefox

### Schnelltest (sofort einsatzbereit)
1. In Firefox `about:debugging#/runtime/this-firefox` öffnen.
2. Auf **„Temporäres Add-on laden…“** klicken.
3. Die Datei `manifest.json` in diesem Ordner auswählen.
4. Oben rechts auf das **SAL-Schlüssel-Symbol** klicken → Zahnrad (**⚙**) → Server-Adresse (z. B. `https://deine-domain.de`) und deinen persönlichen Erweiterungs-Token aus **Passwortmanager → Firefox-Erweiterung & API** eintragen → **Verbindung testen**.

### Dauerhafte Installation (bleibt nach Firefox-Neustart erhalten)
Firefox verlangt für dauerhaft installierte Erweiterungen eine Signatur von Mozilla (kostenlos):
1. Im SAL-Portal unter `/agency/passwords/settings` die Erweiterung als `.zip` herunterladen.
2. Auf <https://addons.mozilla.org/developers/> einloggen → **Neues Add-on einreichen** → **„Selbstverteilung“ (Unlisted)** wählen und die `.zip`-Datei hochladen.
3. Nach wenigen Minuten die signierte `.xpi`-Datei herunterladen und einfach in Firefox ziehen.
