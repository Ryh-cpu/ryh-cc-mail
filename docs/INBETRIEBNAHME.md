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

## D0. Lovable den verbindlichen API-Vertrag geben (Handy, 1 Min., einmalig)
Claude veröffentlicht nach jedem erfolgreichen Deploy automatisch den aktuellen Vertrag unter einem festen, nicht erratbaren
Link (den Link nennt Claude im Chat; er steht bewusst nicht im Repository). Inhalt: `index.json` (Stand, Dateien, Prüfsummen),
`openapi.yaml` + `fragments/`, `features.json` (was implementiert, eingespielt, im Tarif, durch Freigaben gesperrt oder
mangels Infrastruktur noch nicht nutzbar ist), `CHANGELOG.md`, `lovable/` (alle Aufträge).
Nachricht an Lovable (einmal einfügen):
> Der verbindliche RyhCC-Mail-API-Vertrag liegt unter <Link aus dem Chat>. Lies vor jeder Arbeit an API-Anbindungen
> `index.json` und `CHANGELOG.md`; übernimm `openapi.yaml` samt `fragments/` als `api/` und erzeuge daraus die Typen.
> Zeige Funktionen nach `features.json` an (implemented/usable_now/blocked_by_gates/infrastructure_missing) und zur Laufzeit
> nach `GET /api/me` → `features`. Ersetze vorgeschlagene `/api/ext/*`-Aufrufe gemäß den Zuordnungstabellen in `lovable/`.
*(Optional, spart dir künftig jeden Schritt: dem Deploy-Schlüssel `gh-ccm-web` im Lovable-Repository Schreibrecht geben –
dann legt Claude den Vertrag selbst als Commit in `contract/` ab.)*

## D. Lovable (Rechner, je Auftrag einmal einfügen)
Reihenfolge, jeweils Datei-Inhalt als Auftrag an Lovable geben (Projekt pixel-perfect-screenshot):
1. `docs/lovable/ccm2-00-uebersicht.md` + die Dateien `docs/lovable/i18n/de.json` und `vi.json` (Sprachen, Geräte)
2. `docs/lovable/ccm2-postfach.md`
3. `docs/lovable/ccm2-kontakte-einwilligung.md`
4. `docs/lovable/ccm2-organisation.md`
5. `docs/lovable/ccm2-kampagnen.md`
6. `docs/lovable/ccm2-betreiber.md` (Betreiberkonsole, nur für dich)
7. `docs/lovable/ccm3-segmente.md`, `ccm3-automation.md`, `ccm3-veranstaltungen.md`, `ccm3-statistik.md`
8. `docs/lovable/ccm4-domains-postfaecher.md`, `ccm4-ki.md` und die weiteren `ccm4-*`-Aufträge (Webmail, Zusammenarbeit,
   Kampagnen-Ausbau, Migration), sobald Claude sie meldet
Jeder Auftrag nennt die zugehörige API-Beschreibung (`api/openapi.yaml` bzw. `api/fragments/*.yaml`).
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

## F. Betreiberzugang (nach C, 1 Min.)
Nach deiner ersten Anmeldung trägt Claude dich als Betreiber ein (`deploy/ops/operator.sh add <deine Identity-ID> "Lars" operator_admin`).
Erst dann ist die Betreiberkonsole (`/api/admin/*`, Oberfläche aus Auftrag D6) erreichbar. MFA ist dafür Pflicht.

## G. Eigener Mailserver für Geschäftspostfächer (Rechner, wenn Postfächer gebraucht werden – nicht für den SheSlays-Start)
Newsletter/Systemmails laufen über Resend und brauchen das nicht. Für echte Postfächer (Zoho-Ersatz):
1. **Server bestellen:** mind. 4 vCPU / 8 GB RAM, Debian 12 oder Ubuntu 24.04, **Port 25 ein- und ausgehend offen**
   (Hetzner Cloud sperrt 25/465 – vorher schriftlich freischalten lassen; sonst z. B. Contabo). Nicht ryh-ccmail-01,
   nicht der bestehende interne Mailcow von ryh-cc.
2. **Reverse DNS** der IPv4/IPv6 auf `mx1.mail.<Plattformdomain>` setzen (beim Anbieter), A/AAAA zurück auf die IP.
3. Tailscale auf dem neuen Server anmelden (wie bei den anderen Servern).
4. „Mailserver bereit“ an Claude → Claude prüft die IPs auf Sperrlisten, installiert Mailcow mit festem Release-Tag
   (`deploy/mailcow/install.sh`, Admin-Oberfläche nur über Tailscale), setzt `MAILCOW_API_URL` und den API-Schlüssel
   (verdeckt) und liefert dir die DNS-Einträge der Plattformdomain (SPF, MTA-STS, autoconfig).
5. Domains von Kunden (auch sheslays.com.vn) werden **erst** umgestellt, wenn du es ausdrücklich freigibst; bis dahin
   bleibt Zoho unverändert.

## H. Optionale Funktionen (keine Eile)
1. **KI-Assistent:** Anthropic-Konto/API-Schlüssel und Datenverarbeitungsvertrag (DPA) mit Anthropic. Schlüssel verdeckt per
   `deploy/set-secret.sh CCM_AI_ANTHROPIC_KEY`, dann `CCM_AI_ENABLED=1`. Je Organisation zusätzlich Freigabe durch deren
   Owner; vertrauliche Inhalte gehen nie ohne Zustimmung hinaus (`docs/KI-DATENSCHUTZ.md`).
2. **Öffnungs-/Klickmessung:** technisch fertig, standardmäßig aus. Vor dem Einschalten rechtliche Prüfung
   (ePrivacy/TTDSG §25, DSGVO, Vietnam Dekret 13/2023) und Text für die Datenschutzhinweise von SheSlays.
3. **Ryh Legal:** Impressum, Datenschutzhinweise und KI-Hinweis für RyhCC Mail als eigenständiges Produkt.
4. **Pilot-Tarif:** alle eigenständigen Funktionen sind für den Pilot-Tarif freigeschaltet (KI aus, Marketing zusätzlich
   per Freigabe E3). Änderung jederzeit über die Betreiberkonsole.

## Was bereits läuft (zur Kontrolle)
- `https://ccmail.beryh.com` mit Oberfläche (CCM1), API und Worker; Stufe 1–3 vollständig deployt (227 automatisierte Tests
  grün bei jedem Deploy), Versand gesperrt. Externe Dienste sind in Tests simuliert – echt geprüft wird erst ab A–C bzw. G.
- Tägliche Sicherung 03:17 UTC, wöchentlicher Wiederherstellungstest, Rollback per Commit-Tag.
- CI-Workflow im Repo `Ryh-cpu/ryh-cc-mail` (läuft bei jedem Push).
- Unabhängige Sicherheitsprüfung des Gesamtstands; Befunde behoben (siehe `docs/ENTSCHEIDUNGEN.md`).
