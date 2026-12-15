# Eigenständige Anmeldung RyhCC Mail (ab 2.10.0)

Entscheidung Lars, 15.12.2026: RyhCC Mail läuft unabhängig von der übrigen Ryh-Welt. Anmeldung über eine **eigene
Zitadel-Instanz** unter `auth.ccmail.beryh.com`, vollständig getrennt von Ryh Identity:
- eigene Datenbank `zitadel` mit eigenem Datenbankbenutzer im Postgres von ryh-ccmail-01
- eigener Hauptschlüssel, eigene Domain, eigene Dienstkonten

Ryh Identity ist keine Voraussetzung mehr.

## Warum Zitadel und welche Version
- Etablierte, quelloffene Lösung für Anmeldung und Identität. Ihre Sicherheitshinweise werden öffentlich geführt (GitHub Security Advisories).
- Keine selbst entwickelte Kryptografie.
- Bringt alles mit, was gefordert ist:
  - E-Mail-Verifizierung und sichere Passwortzurücksetzung
  - Zwei-Faktor-Anmeldung (TOTP-App, Sicherheitsschlüssel und Passkeys)
  - Kontosperre nach Fehlversuchen
  - Ereignisprotokoll
  - spätere externe Anbieter (Google, Microsoft, Apple, SAML/OIDC, Ryh Identity)
- **Version v4.22.0** (fest in `deploy/compose.yml`). Geprüft am 15.12.2026 gegen die Sicherheitshinweise des Projekts:
  - Die ursprünglich vorgesehene **v4.20.5 ist verwundbar**. Kritisch sind GHSA-68mv-8rxc-2rrr und GHSA-qx3g-qf45-rmvq (Rechteausweitung); dazu kommen mehrere als „hoch“ eingestufte Hinweise. Alle sind ab 4.20.8 / 4.21.0 behoben.
  - v4.22.0 ist die aktuelle Version (09.12.2026) und enthält alle Korrekturen.
  - **Ryh Identity selbst läuft laut Bestand auf 4.20.5 und sollte unabhängig von RyhCC Mail aktualisiert werden.**
- Anmeldeoberfläche: Login V1, in Zitadel eingebaut, kein zusätzlicher Container. Gestaltet mit Logo, Farben und dem Namen „RyhCC Mail“; das Zitadel-Wasserzeichen ist aus. Login V2 ist abgeschaltet: weniger Angriffsfläche, mehrere V2-spezifische Hinweise im Jahr 2026.

## Ablauf für Benutzer
1. **Einladung (Betreiber oder Organisations-Admin)**
   - `POST /api/org/invitations` (oder `deploy/ops/invite.sh`) legt wie bisher eine Einladung mit Einmal-Token an.
   - Ab 2.10.0 kommen zwei Schritte dazu:
     - **Konto:** Gibt es noch kein Konto mit dieser Adresse, legt das Dienstkonto `ccm-provisioner` es in der Anmeldung an: E-Mail unbestätigt, ohne Passwort. Die Anmeldung sendet dann selbst eine **Einrichtungs-Mail mit Code** von `noreply@system.ccmail.beryh.com`. Ein vorhandenes Konto wird nicht verändert.
     - **Einladungs-Mail** von `noreply@system.ccmail.beryh.com` auf Deutsch, Englisch oder Vietnamesisch, mit dem Einladungslink.
   - Beides zählt **nicht** auf Kundenkontingente und läuft nicht durch die Versandwarteschlange. Sperren, Aufwärmstufen und Notbremsen der Organisation blockieren es deshalb nicht.
2. **Anmeldung über den Einladungslink**
   - Die Person kommt auf die RyhCC-Mail-Anmeldung, gibt ihre Adresse ein und setzt mit dem Code ihr Passwort. Damit gilt die Adresse als bestätigt.
   - Danach richtet sie den **zweiten Faktor ein (Pflicht)**: App-Code oder Passkey.
   - Zurück in RyhCC Mail bindet die Einladung wie bisher über Token und bestätigte E-Mail-Adresse (`ccm.invite_reject_reason`).
3. **Passwort vergessen:** „Passwort zurücksetzen“ auf der Anmeldeseite schickt einen Code per Mail (System-Domain).
4. **Abmeldung aller Geräte:** wie bisher über RyhCC Mail (`/api/me/sessions…`, Betreiber `revoke-sessions`). Zusätzlich lassen sich Sitzungen in der Anmeldung beenden (Kontoseite, `identity_account_url`).

## Was unverändert bleibt
- Benutzer (`ccm.users`, eindeutig über Issuer und Subject), Mitgliedschaften, Organisationen, Rollen, Rechte, RLS und Mandantentrennung
- Sitzungen: `__Host-ccm`, HttpOnly, Secure, SameSite=Strict, Widerruf
- CSRF-Schutz (`X-CCM-Request` und eigene Herkunft), Ratenbegrenzungen, Audit mit Hash-Kette
- Endpunkte `/auth/login`, `/auth/callback` und `/auth/logout`

Geändert hat sich nur der Issuer: `https://auth.ccmail.beryh.com`.

**Keine doppelten Konten:** Ein Mensch hat genau ein Konto in der Anmeldung, also ein Subject und damit einen `ccm.users`-Eintrag. Die Konto-Anlage sucht vorher nach der Adresse und legt nichts doppelt an. Mehrere Organisationen hängen als Mitgliedschaften an diesem einen Benutzer.

## Sicherheitsvorgaben der Instanz
Gesetzt beim ersten Start und erneut ausdrücklich durch `deploy/auth/bootstrap.py`:
- Keine Selbstregistrierung. Konten entstehen nur über Einladungen oder den Betreiber. Unbekannte Benutzernamen werden nicht verraten (`ignoreUnknownUsernames`).
- **MFA Pflicht für alle**, also für Betreiber und Pilotbenutzer: TOTP, U2F/Passkey; kein Zweitfaktor per E-Mail oder SMS. RyhCC Mail prüft das zusätzlich über `amr` (`CCM_REQUIRE_MFA=1`); ohne zweiten Faktor entsteht keine Sitzung.
- Sperre nach 10 falschen Passwörtern bzw. 10 falschen Codes. Freigabe durch den Betreiber in der Zitadel-Konsole oder über die Passwortzurücksetzung.
- Passwort mindestens 12 Zeichen mit Groß- und Kleinbuchstaben und Ziffer. Benachrichtigung bei Passwortänderung.
- Notfallkonto `ccm-admin` (Instanz-Administrator):
  - Passwort nur in `.env`, Wechsel beim ersten Anmelden, MFA Pflicht
  - nur für Notfälle; der Alltag läuft über RyhCC Mail
- Dienstkonten:
  - `ccm-bootstrap` (IAM_OWNER, Token läuft am 15.01.2027 ab, nur für die Einrichtung)
  - `ccm-provisioner` (nur ORG_USER_MANAGER, Token in `.env`)
- Keine Zugriffsprotokolle in Caddy, weil Links Einmalcodes enthalten. Die Anmeldung darf nicht eingebettet werden (`X-Frame-Options DENY`).

## Externe Anbieter (vorbereitet, nicht eingerichtet)
Google, Microsoft, Apple, Unternehmens-SSO (SAML/OIDC) und Ryh Identity (generischer OIDC-Anbieter) lassen sich später in der Instanz hinzufügen, nur auf ausdrücklichen Auftrag. Pflichtvorgaben dafür:
- `allowExternalIdp` erst dann einschalten
- je Anbieter `isAutoCreation=false`, `isAutoUpdate=false`, `isLinkingAllowed=true`, `autoLinking` **aus** (`AUTO_LINKING_OPTION_UNSPECIFIED`)
- **Eine Verknüpfung entsteht nie allein über eine übereinstimmende E-Mail-Adresse.** Die Person muss sich dafür mit ihrem bestehenden RyhCC-Mail-Konto (Passwort und zweiter Faktor) anmelden und die Verknüpfung bestätigen.
- Vorher prüfen, ob es neue Sicherheitshinweise zur Anbieter-Anbindung gibt. 2026 betraf das unter anderem GHSA-8cr2 (Host-Header) und die SAML-Hinweise.

In RyhCC Mail selbst ist nichts zu ändern: Der Benutzer bleibt derselbe Subject der Instanz.

## Sprachen
- **Deutsch und Englisch:** Anmeldung, Verifizierung, Passwortzurücksetzung und Zwei-Faktor-Masken samt deren Mails vollständig. Texte nennen „RyhCC Mail“ statt Zitadel.
- **Vietnamesisch:**
  - Die Einladungs-Mails von RyhCC Mail und die Oberfläche (Lovable) sind vietnamesisch.
  - **Zitadel kennt in v4.22.0 kein Vietnamesisch.** Die Liste ist fest einkompiliert, eigene Texte für `vi` lehnt die Instanz ab; das ist im Quellcode geprüft. Die Anmeldemasken und ihre Mails erscheinen für vietnamesische Nutzer deshalb **auf Englisch**.
  - Abhilfe: ein eigenes Zitadel-Image derselben Version mit zusätzlicher `vi.yaml` (Anmeldung und Mails, etwa 600 Textzeilen) oder eine Übersetzung, die das Zitadel-Projekt übernimmt. Das ist ein eigener Arbeitsschritt mit Übersetzungsprüfung durch eine Muttersprachlerin; er blockiert den SheSlays-Start nicht.

## Sicherung und Wiederherstellung
- `deploy/backup.sh` sichert zusätzlich die Datenbank `zitadel`:
  - als `zitadel-<art>-<zeit>.dump` mit Prüfsumme, gleiche Aufbewahrung
  - verschlüsselt im restic-Repository unter `db/zitadel.dump`, also auch extern, sobald ein Ziel eingetragen ist
  - Lesbarkeit wird bei jedem Lauf geprüft
- `.env` mit `ZITADEL_MASTERKEY` liegt verschlüsselt in derselben Sicherung. **Den Hauptschlüssel zusätzlich offline aufbewahren:** Ohne ihn sind Schlüssel, Tokens und SMTP-Zugang in der Zitadel-Datenbank nicht lesbar.
- Der wöchentliche Wiederherstellungstest (`deploy/ops/restore-test.sh`) spielt auch die Zitadel-Datenbank ein und prüft, dass genau eine Instanz mit Ereignissen vorhanden ist.
- Wiederherstellung im Ernstfall: `bash deploy/auth/restore.sh <zitadel-….dump> WIEDERHERSTELLEN`. Nach Totalverlust legt das Skript die Rolle mit dem Passwort aus `.env` neu an.

## Dateien
| Datei | Zweck |
|---|---|
| `deploy/compose.yml` | Dienste `zitadel-init` (einmalig, Profil auth-init) und `zitadel` (Profil auth) |
| `deploy/caddy/auth.caddy` | Seite auth.ccmail.beryh.com; wird erst mit `setup.sh enable` aktiv |
| `deploy/auth/setup.sh` | `init`, `configure`, `enable`, `operator`, `status` |
| `deploy/auth/bootstrap.py` | Richtlinien, Marke, Texte, SMTP, OIDC-App, Dienstkonto, Betreiberkonto |
| `deploy/auth/restore.sh` | Wiederherstellung der Zitadel-Datenbank |
| `core/ccm/zitadel_users.py`, `core/ccm/sysmail.py` | Konto-Anlage und System-Mails für Einladungen |
| `core/tests/test_auth_standalone.py` | Tests mit simulierten Diensten (kein Nachweis der echten Anbindung) |
