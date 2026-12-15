# CCM11 – Eigenständige Anmeldung (Vertrag ab 2.10.0)

RyhCC Mail hat jetzt eine eigene Anmeldung unter `auth.ccmail.beryh.com`, statt Ryh Identity. Für die Oberfläche ändert sich
wenig: Anmelden bleibt `GET /auth/login` (Server leitet weiter), Abmelden bleibt `POST /auth/logout` (→ `logout_url` öffnen).
Anmelde-, Passwort-, Bestätigungs- und Zwei-Faktor-Masken liefert die Anmeldung selbst. Bitte **keine eigenen Login-,
Registrierungs- oder Passwortformulare bauen** und keine Passwörter oder Codes im Browser speichern.

## Bitte ändern
1. **Keine sichtbare Abhängigkeit von Ryh Identity.** Alle Texte mit „Ryh Identity“ ersetzen durch „RyhCC-Mail-Konto“
   bzw. „Anmeldung“ (de/en/vi). Beispiele:
   - Kontoseite: Der Link `me.identity_account_url` heißt „Konto und Sicherheit verwalten“ (Passwort, Zwei-Faktor, Passkeys).
   - Fehlermeldung `mfa_required`: „Bitte mit zweitem Faktor (App-Code oder Passkey) anmelden.“
   - `invite_email_unverified`: „Bitte zuerst die E-Mail-Adresse in der Anmeldung bestätigen (Code aus der E-Mail).“
2. **Einladen** (`POST /api/org/invitations`):
   - Neues optionales Feld `language` (de|en|vi). Standard ist die Sprache der Organisation. Bitte als Auswahl anbieten.
   - Antwort `system_delivery` = `{mail, account, language}`:
     - `mail: sent` → „Einladung per E-Mail versendet“. Der Link bleibt zusätzlich kopierbar.
     - `mail: not_configured | failed` → wie bisher: Link anzeigen und „bitte selbst weitergeben“.
     - `account: created` → Hinweis „Die eingeladene Person erhält zusätzlich eine E-Mail mit Code, um ihr Passwort festzulegen.“
     - `account: exists` → kein zusätzlicher Hinweis.
   - Gleiches gilt für `POST /api/org/invitations/{id}/renew`.
3. **Einladungs-Landeseite** `/invite/<token>`: kurzer Ablauf in de/en/vi:
   1. Anmelden bzw. mit dem Code aus der E-Mail ein Passwort festlegen.
   2. Zweiten Faktor einrichten.
   3. Fertig.
4. **Keine Registrierung:** Es gibt keine öffentliche Registrierung. Ein „Registrieren“-Link, falls vorhanden, entfällt; stattdessen
   „Zugang nur auf Einladung“.

## Unverändert
- Sitzungen (Cookie, CSRF-Header `X-CCM-Request: 1`), `/api/me` inkl. `session_mfa`, Organisationswechsel, Rollen und Rechte
- Sitzungsverwaltung `/api/me/sessions…` und Anmeldehistorie

Sprachen der Anmeldemasken: de und en. Vietnamesische Nutzer sehen die Masken vorerst auf Englisch; Einladungs-Mails und
die RyhCC-Mail-Oberfläche sind vietnamesisch.
