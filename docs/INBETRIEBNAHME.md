# RyhCC Mail – Was Lars nach der Landung tun muss

Alles andere ist vorbereitet. Die Schritte A–C gehen am Handy; ab D brauchst du einen Rechner. Nach jedem Schritt reicht eine
kurze Nachricht an Claude („A erledigt“) – Claude führt dann die Serverseite aus (`deploy/golive.sh`) und meldet den Status.

## A. Werte auf der sicheren Eingabeseite eintragen (Handy, ca. 10 Min.)
Claude öffnet auf Zuruf einen neuen Einmal-Link `https://ccmail.beryh.com/drop/...` (30 Min. gültig, nur Eingabe, nichts wird angezeigt).

1. **Resend, Team „dergutachter“ → API Keys → Create API Key**
   Name `ccmail-send-sheslays`, Permission *Sending access*, Domain *notify.sheslays.com.vn* → Schlüssel (`re_…`) ins Feld 1.
2. **Resend → Webhooks → Add Webhook**
   URL `https://ccmail.beryh.com/hooks/resend`, alle `email.*`-Ereignisse → Signing Secret (`whsec_…`) ins Feld 2.
3. *(Optional, für den Posteingang)* zweiter API Key `ccmail-receive` mit *Full access* → Feld 3.
   Ohne ihn funktioniert alles außer dem Abruf eingehender Mails.
4. **Ryh Identity** (identity.beryh.com, im Handy-Browser „Desktop-Website“ einschalten):
   Benutzer **claude-admin** → *Personal Access Tokens* → neues Token, Ablauf z. B. 30 Tage → ins Feld 4.
   Bitte dort auch das versehentlich angelegte **Client-Secret von claude-admin löschen**.

→ Claude führt `golive.sh` aus: Resend-Schlüssel verschlüsselt hinterlegt, Webhook aktiv, in Ryh Identity werden Projekt
„RyhCC Mail“, Rollen, OIDC-Client und die Organisation **SheSlays** (MFA-Pflicht, keine Selbstregistrierung) angelegt,
Client-Daten in die Server-Konfiguration übernommen, das Token danach gelöscht. Existiert „SheSlays“ in Ryh Identity schon,
bricht Claude diesen Teil ab und fragt dich.

## B. Testempfänger nennen (Handy, 1 Min.)
Ein bis drei eigene Adressen für den internen Testbetrieb (im Chat genügt). Claude schaltet SheSlays dann auf
**internal_only**: Versand ausschließlich an diese Adressen.

## C. Erste Anmeldung (Handy oder Rechner)
Claude erzeugt eine Einladung (Rolle owner) für deine Adresse in Ryh Identity. Du öffnest den Link, meldest dich mit
Ryh Identity an (MFA einrichten), fertig. Danach Testmail an dich selbst senden; Claude prüft Zustellung, Webhook, Statusanzeige.

## D. Lovable (Rechner, je Auftrag einmal einfügen)
Reihenfolge, jeweils Datei-Inhalt als Auftrag an Lovable geben (Projekt pixel-perfect-screenshot):
1. `docs/lovable/ccm2-00-uebersicht.md` + die Dateien `docs/lovable/i18n/de.json` und `vi.json` (Sprachen, Geräte)
2. `docs/lovable/ccm2-postfach.md`
3. `docs/lovable/ccm2-kontakte-einwilligung.md`
4. `docs/lovable/ccm2-organisation.md`
5. `docs/lovable/ccm2-kampagnen.md`
Nach jedem Lovable-Lauf: „Lovable fertig“ an Claude → Claude prüft den Code (keine externen Dienste, CSRF, Sandbox),
baut und veröffentlicht die Oberfläche mit `deploy/web-deploy.sh` und testet automatisiert alle Seiten.
*(Optional: Repo umbenennen, z. B. `ryhcc-mail-web` – Claude passt danach das Deploy-Skript an.)*

## E. Entscheidungen, die nur du treffen kannst (keine Eile, blockieren den Testbetrieb nicht)
1. **Reply-To** bleibt `hallo@sheslays.com.vn` (Antworten landen in Zoho) oder wechselt auf `hallo@notify.sheslays.com.vn`
   (Antworten landen im RyhCC-Posteingang; Hauptdomain bleibt unverändert).
2. **Externer Versand an echte SheSlays-Empfänger (Modus live)** erst nach:
   - AVV/Datenverarbeitungsvertrag mit SheSlays und Resend-DPA im Team „dergutachter“,
   - Impressum/Absenderangaben für SheSlays (legal_name, legal_address) – Claude trägt sie ein, sobald du sie hast,
   - deiner ausdrücklichen Freigabe (`set-mode.sh sheslays live`, wird mit deinem Namen protokolliert).
3. **Newsletter/Kampagnen** zusätzlich erst nach rechtlicher Prüfung (DSGVO, Vietnam Dekret 13/2023 und 91/2020) und
   Freigabe `deploy/ops/marketing.sh sheslays on "<dein Name>"`.
4. **DMARC für notify.sheslays.com.vn** (empfohlen, ein TXT-Eintrag `_dmarc.notify` mit `p=none` zum Start) – nur die
   Subdomain, die Hauptdomain bleibt unberührt. Claude liefert den exakten Eintrag.
5. **Externe Sicherungskopie** (empfohlen): Hetzner Storage Box bestellen; Claude richtet die verschlüsselte Kopie ein.

## Was bereits läuft (zur Kontrolle)
- `https://ccmail.beryh.com` mit Oberfläche (CCM1), API und Worker; alle Module des Vollausbaus deployt, Versand gesperrt.
- Tägliche Sicherung 03:17 UTC, wöchentlicher Wiederherstellungstest, Rollback per Commit-Tag.
- CI-Workflow im Repo `Ryh-cpu/ryh-cc-mail` (läuft bei jedem Push).
- Unabhängige Sicherheitsprüfung des Gesamtstands; Befunde behoben (siehe `docs/ENTSCHEIDUNGEN.md`).
