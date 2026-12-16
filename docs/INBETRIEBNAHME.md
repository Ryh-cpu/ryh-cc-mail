# RyhCC Mail – Was Lars nach der Landung tun muss

Alles andere ist vorbereitet. **Neu ab 15.12.2026: zuerst A0 (eigene Anmeldung).** Die Schritte A–C gehen am Handy; ab D brauchst du einen Rechner. Nach jedem Schritt reicht eine
kurze Nachricht an Claude („A erledigt“) – Claude führt dann die Serverseite aus (`deploy/golive.sh`) und meldet den Status.

## A0. Eigene Anmeldung auth.ccmail.beryh.com (heute, für den SheSlays-Start; Ryh Identity wird nicht mehr gebraucht)
Architektur, Sicherheitsvorgaben und Sprachen: `docs/ANMELDUNG.md`. Vorbereitet sind Container, Datenbank, Caddy, Sicherung,
Wiederherstellung, Dienstkonten, Einladungsablauf, Tests und Skripte.

**Deine Schritte**
1. **Serverzugang bestätigen.** Tailscale fragt bei SSH nach einer Bestätigung; die Regeln bleiben unverändert.
2. **DNS in Cloudflare (Zone beryh.com)**, jeweils **„DNS only“ (graue Wolke)**:

   | Typ | Name | Inhalt | Zweck |
   |---|---|---|---|
   | A | `auth.ccmail` | `5.75.176.128` | Anmeldung (gleicher Server wie ccmail.beryh.com) |
   | AAAA | `auth.ccmail` | `2a01:4f8:c0c:e6a8::1` | Anmeldung (IPv6) |
   | MX, TXT (SPF), TXT (DKIM) | wie Resend sie für `system.ccmail.beryh.com` anzeigt (typisch `send.system.ccmail` MX/TXT und `resend._domainkey.system.ccmail` TXT) | Werte aus Resend übernehmen | Versand der System-Mails |
   | TXT | `_dmarc.system.ccmail` | `v=DMARC1; p=quarantine; adkim=s; aspf=s` | empfohlen: strenge DMARC-Regel nur für die System-Subdomain |

   Die genauen MX- und DKIM-Werte erzeugt Resend beim Anlegen der Domain; bitte exakt übernehmen.
   `beryh.com`, `ccmail.beryh.com`, `sheslays.com.vn` und deren MX bleiben unverändert.
3. **Resend: Domain `system.ccmail.beryh.com` anlegen** (Region wie die übrigen Domains), DNS aus Schritt 2 eintragen, „Verify“.
   Danach **API Key** `ccmail-system`, Permission *Sending access*, nur Domain `system.ccmail.beryh.com`.
   Den Schlüssel trägst du in das neue Feld „system mails“ der Eingabeseite ein. Claude öffnet sie auf Zuruf.
4. **Deine Adresse für das Betreiberkonto** und die **Adresse der ersten SheSlays-Inhaberin** im Chat nennen.
   Beide erhalten eine Einrichtungs-Mail mit Code. Danach setzen sie ein Passwort und richten den zweiten Faktor ein (Pflicht).
5. **Offline aufbewahren** (Passwortmanager oder Papier), nachdem Claude `setup.sh init` ausgeführt hat:
   - `ZITADEL_MASTERKEY`: auf dem Server selbst ablesen mit `grep ZITADEL_MASTERKEY /opt/ryh-ccmail/.env`. Claude zeigt ihn nie an.
   - den Wiederherstellungsschlüssel der Sicherung (S2)

   Ohne Hauptschlüssel ist eine gesicherte Anmelde-Datenbank nicht lesbar.

**Was Claude dann ausführt** (jeweils mit Prüfung):
1. `deploy/auth/setup.sh init`: Zitadel v4.22.0 intern starten. Dabei entstehen die Datenbank, das Notfallkonto und das Einrichtungs-Token.
2. Logo und Farben aus dem Lovable-Projekt übernehmen, dann `deploy/auth/setup.sh configure`. Das setzt Richtlinien, Marke, SMTP, OIDC-App und Dienstkonto.
3. Nach dem DNS-Eintrag `deploy/auth/setup.sh enable`: Zertifikat holen, Issuer prüfen, API und Worker auf die neue Anmeldung umstellen.
4. `deploy/auth/setup.sh operator <deine Adresse> "Lars"` legt dein Betreiberkonto an.
5. Einladung der SheSlays-Inhaberin: `deploy/ops/invite.sh sheslays <adresse> owner vi`.
6. Echter Ende-zu-Ende-Test mit deinem Konto: Einrichtungs-Mail, Passwort, MFA, Anmeldung, Abmeldung, Passwort zurücksetzen und Sperre nach Fehlversuchen.

Erst danach gilt die Anmeldung als produktiv geprüft.

## A. Werte auf der sicheren Eingabeseite eintragen (Handy, ca. 10 Min.)
Claude öffnet auf Zuruf einen neuen Einmal-Link `https://ccmail.beryh.com/drop/...` (30 Min. gültig, nur Eingabe, nichts wird angezeigt).

1. **Resend, Team „dergutachter“ → API Keys → Create API Key**
   Name `ccmail-send-sheslays`, Permission *Sending access*, Domain *notify.sheslays.com.vn* → Schlüssel (`re_…`) ins Feld 1.
2. **Resend → Webhooks → Add Webhook**
   URL `https://ccmail.beryh.com/hooks/resend`, alle `email.*`-Ereignisse → Signing Secret (`whsec_…`) ins Feld 2.
3. *(Optional, für den Posteingang)* zweiter API Key `ccmail-receive` mit *Full access* → Feld 3.
   Ohne ihn funktioniert alles außer dem Abruf eingehender Mails.
4. **System-Schlüssel** `ccmail-system` (A0 Schritt 3) → Feld 4 („system mails“).
   *Ryh Identity wird nicht mehr gebraucht* (kein Token, kein OIDC-Client dort). Unabhängig davon in Ryh Identity noch das
   versehentlich angelegte Client-Secret von claude-admin löschen und die Instanz auf ≥ 4.20.8 aktualisieren (kritische Lücken in 4.20.5).

→ Claude führt `golive.sh` aus: Resend-Schlüssel verschlüsselt hinterlegt, Webhook aktiv, System-Schlüssel gesetzt; danach A0.

## B. Testempfänger nennen (Handy, 1 Min.)
Ein bis drei eigene Adressen für den internen Testbetrieb (im Chat genügt). Claude schaltet SheSlays dann auf
**internal_only**: Versand ausschließlich an diese Adressen.

## C. Erste Anmeldung (Handy oder Rechner)
Ersetzt durch A0: Konto und Einladung kommen per Mail von noreply@system.ccmail.beryh.com. Du setzt ein Passwort,
richtest MFA ein und meldest dich an. Danach Testmail an dich selbst senden; Claude prüft Zustellung, Webhook, Statusanzeige.

## D0. Lovable den verbindlichen API-Vertrag geben (Handy, 1 Min., einmalig)
Claude veröffentlicht nach jedem erfolgreichen Deploy automatisch den aktuellen Vertrag unter einem festen, nicht erratbaren
Link (den Link nennt Claude im Chat; er steht bewusst nicht im Repository). Inhalt: `index.json` (Stand, Dateien, Prüfsummen),
**`ryhcc-mail-openapi.yaml` (alles in einer geprüften Datei – die Datei für Lovable)**, `openapi.yaml` + `fragments/`, `features.json` (was implementiert, eingespielt, im Tarif, durch Freigaben gesperrt oder
mangels Infrastruktur noch nicht nutzbar ist), `CHANGELOG.md`, `lovable/` (alle Aufträge).
Nachricht an Lovable (einmal einfügen):
> Der verbindliche RyhCC-Mail-API-Vertrag liegt unter <Link aus dem Chat>. Lies vor jeder Arbeit an API-Anbindungen
> `index.json` und `CHANGELOG.md`; übernimm `ryhcc-mail-openapi.yaml` als `api/openapi.yaml` und erzeuge daraus die Typen.
> Zeige Funktionen nach `features.json` an (implemented/usable_now/blocked_by_gates/infrastructure_missing) und zur Laufzeit
> nach `GET /api/me` → `features`. Ersetze vorgeschlagene `/api/ext/*`- und `/api/operator/*`-Aufrufe gemäß `lovable/ccm5-mapping.md`.
Fragt Lovable nach einer Datei zum Hochladen: Claude schickt dir `ryhcc-mail-openapi.yaml` jederzeit aufs Handy – einfach
im Chat danach fragen.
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
   Kampagnen-Ausbau, Migration)
9. `docs/lovable/ccm5-nachrichten.md`, `ccm5-saas.md` und `ccm5-mapping.md` (verbindliche Zuordnung aller bisherigen Wünsche)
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
5. **Öffnung der Registrierung (Marktstart, keine Eile):** braucht eine Plattform-Absenderadresse für Bestätigungsmails
   (z. B. `noreply@<Plattformdomain>`, nur Subdomain) und deine Freigabe; bis dahin bleibt `CCM_SIGNUP_OPEN` aus.
6. **Externe Sicherungskopie** (empfohlen): Hetzner Storage Box bestellen; Claude richtet die verschlüsselte Kopie ein.

## F. Betreiberzugang (nach C, 1 Min.)
Erledigt `deploy/auth/setup.sh operator` in A0 (Konto in der eigenen Anmeldung, Eintrag als operator_admin).
Erst dann ist die Betreiberkonsole (`/api/admin/*`, Oberfläche aus Auftrag D6) erreichbar. MFA ist dafür Pflicht.

## G. Eigener Mailserver für Geschäftspostfächer (Rechner, wenn Postfächer gebraucht werden – nicht für den SheSlays-Start)
Newsletter/Systemmails laufen über Resend und brauchen das nicht. Für echte Postfächer (Zoho-Ersatz) brauchen wir einen eigenen
Mailserver. Nur diese Schritte kann nur du erledigen; nach jedem Schritt eine kurze Nachricht an Claude („G1 erledigt“).
Platzhalter: `<D>` = Plattformdomain (z. B. die Domain von RyhCC Mail), Mail-Host = `mx1.mail.<D>`.

1. **Server bestellen** (ca. 15 Min.): mind. 4 vCPU, 8 GB RAM, SSD ≥ 160 GB, Debian 12 oder Ubuntu 24.04, **eigene öffentliche
   IPv4 und IPv6**. Vor der Bestellung beim Anbieter **schriftlich bestätigen lassen**, dass Port 25 ein- und ausgehend offen ist
   (oder auf Antrag freigeschaltet wird) und dass du Reverse DNS selbst setzen kannst. Nicht ryh-ccmail-01, nicht der bestehende
   interne Mailcow von ryh-cc. Root-Zugang/Konsole nur dir; Claude bekommt Zugang ausschließlich über Tailscale (Schritt 5).
2. **Port 25 freischalten lassen** (nur falls der Anbieter sperrt, z. B. Hetzner Cloud): Support-Anfrage „Bitte ausgehenden
   Port 25/465 für Server <Name/IP> freischalten – eigener Mailserver für Geschäftspostfächer, rDNS gesetzt, Abuse-Kontakt
   abuse@mail.<D>“. Hetzner schaltet erst nach der ersten bezahlten Rechnung frei. Antwort an Claude weiterleiten.
3. **Reverse DNS** (beim Anbieter, 2 Min.): PTR der IPv4 **und** der IPv6 auf `mx1.mail.<D>` setzen.
4. **DNS beim Registrar von `<D>`** (10 Min.): zuerst nur `mx1.mail.<D>` A → IPv4 und AAAA → IPv6. Nach der Installation schickt
   Claude dir die vollständige Liste zum Kopieren (SPF `spf.mail.<D>`, MX/DMARC/MTA-STS/TLS-RPT/DKIM der Zone `mail.<D>`,
   autoconfig/autodiscover, SRV, CAA). Die Hauptdomain `<D>` selbst (MX, SPF, Website) bleibt dabei **unverändert**.
5. **Tailscale-Anmeldung bestätigen** (2 Min.): Claude meldet den neuen Server bei Tailscale an; du bestätigst das Gerät im
   Tailscale-Admin (login.tailscale.com → Machines) und erlaubst in der ACL nur ryh-ccmail-01 und deinen Admin-Geräten den Zugriff.
6. **Abuse-Kontakt beim Anbieter** (2 Min.): im Kundenkonto als Abuse-/Technik-Kontakt `abuse@mail.<D>` eintragen (geht an
   Claudes Betriebspostfach und an deine Adresse). Prüfen, dass `abuse@<D>` und `postmaster@<D>` beim bisherigen Mailanbieter
   von `<D>` existieren.
7. **Postmaster-Konten** (nach der Installation, 15 Min.): Google Postmaster Tools (Domain `mail.<D>` bestätigen – den TXT-Eintrag
   nennt Claude), Microsoft SNDS + JMRP (Server-IPs), Yahoo Complaint Feedback Loop. Meldungen gehen an `abuse@mail.<D>`.
8. **Sicherungs-Passwort aufbewahren** (1 Min.): Claude legt das Passwort der externen Mailserver-Sicherung verdeckt auf
   ryh-ccmail-01 ab; übernimm es zusätzlich in deinen Passwortmanager. Es wird nie im Chat gezeigt – du liest es selbst über die
   Anbieter-Konsole des Mailservers ab: `grep RESTIC_PASSWORD /opt/ryhcc-mailops/.env`.
   Das Ziel der externen Sicherung (z. B. Hetzner Storage Box mit eigenem Unterbenutzer) bestellst du in Schritt 1 mit.
9. **Freigabe Kundendomains:** Domains von Kunden (auch sheslays.com.vn) werden **erst** umgestellt, wenn du es ausdrücklich
   freigibst (nach bestandener Go-live-Liste und 1–2 Wochen Aufwärmphase); bis dahin bleibt Zoho unverändert.

## H. Optionale Funktionen (keine Eile)
1. **KI über OpenAI (ab 2.12.0):**
   1. OpenAI-Organisation auf Keyperion Germany GmbH, eigenes Projekt „RyhCC Mail“, Projekt-API-Schlüssel mit Ausgabenlimit.
   2. Datenverarbeitungsvertrag (DPA) mit OpenAI abschließen; Zero Data Retention bei OpenAI beantragen, falls gewünscht.
   3. Modell festlegen (`CCM_AI_OPENAI_MODEL`, weitere wählbare in `CCM_AI_OPENAI_MODELS`).
   4. Schlüssel über die Eingabeseite (Feld „OpenAI“) oder `deploy/set-secret.sh CCM_AI_OPENAI_KEY`.
   5. Einkaufspreise je Modell im Kostencontrolling eintragen (U2).
   6. Erst nach Rechtsprüfung (R) `CCM_AI_ENABLED=1`.

   Danach schaltet jede Organisation selbst je Funktion frei und bestätigt die Auftragsverarbeitung. Standard: alles aus.
   Mailinhalte nur mit zusätzlicher Freigabe `allow_mail_content` (`docs/KI-DATENSCHUTZ.md`).
2. **Öffnungs-/Klickmessung:** technisch fertig, standardmäßig aus. Vor dem Einschalten rechtliche Prüfung
   (ePrivacy/TTDSG §25, DSGVO, Vietnam Dekret 13/2023) und Text für die Datenschutzhinweise von SheSlays.
3. **Ryh Legal:** Impressum, Datenschutzhinweise und KI-Hinweis für RyhCC Mail als eigenständiges Produkt.
4. **Pilot-Tarif:** alle eigenständigen Funktionen sind für den Pilot-Tarif freigeschaltet (KI aus, Marketing zusätzlich
   per Freigabe E3). Änderung jederzeit über die Betreiberkonsole.

## R. Recht und Datenschutz – vor echten Mitgliederdaten (blockiert den technischen Testbetrieb nicht)

Entwürfe: `docs/legal/` (de/en/vi, alle `status: draft`, nicht in Kraft). Vollständige Liste offener Punkte:
`docs/legal/README.md` Abschnitt 5; Vietnam-Checkliste: `docs/legal/VIETNAM-SHESLAYS.md` Abschnitt 7.

1. **Angaben, die nur du kennst:**
   - USt-IdNr.
   - Hosting-Anbieter, Vertragspartner und Standort von ryh-ccmail-01 und ryh-identity-01, AVV mit dem Hoster.
   - Ob Hoster-Sicherungen bzw. eine Verschlüsselung im Ruhezustand bestehen.
   - Adressen für Support, Abuse und Sicherheit.
2. **Verträge abschließen:**
   - Resend-DPA: Wem gehört das Team?
   - OpenAI-DPA und Zero Data Retention, erst nötig, wenn KI eingeschaltet wird.
   - Ziel der externen Sicherung, z. B. eine Storage Box.
3. **Pilot SheSlays:** 90 Tage bestätigen, kostenfrei oder vergütet; Haftungshöchstbetrag, Gerichtsstand, maßgebliche Sprache.
4. **Fristen festlegen:**
   - Löschung nach Vertragsende
   - Meldefrist an Kunden bei Vorfällen (vorgeschlagen 24 h)
   - Ankündigung neuer Unterauftragsverarbeiter
5. **Anwaltliche Prüfung beauftragen:**
   - **DE/EU:** Aufsichtsbehörde, Rangfolge der Dokumente und Sprachen, Haftung, Übermittlung an Resend und OpenAI, TDDDG § 25, KI-VO.
   - **Vietnam:** Pflichten der Keyperion als ausländischer Auftragsverarbeiter, Einreichung bei A05, Dekret 91/2020, Prüfung der vietnamesischen Übersetzung.
6. **SheSlays (Verantwortlicher nach PDPL):** Folgenabschätzung für die grenzüberschreitende Übermittlung erstellen und bei A05 einreichen. Empfehlung: vor dem Live-Gang.
7. **Freigabe:** Erst nach der Prüfung gibst du die Dokumentversionen in der Betreiberkonsole frei. Claude gibt nichts frei.

## S. Betrieb, Sicherung, Statusseite (Rechner; blockiert den SheSlays-Start nicht, aber vor echten Daten erledigen)

Bereits erledigt:
- tägliche verschlüsselte Sicherung (restic, lokal), wöchentlicher echter Wiederherstellungstest und Betriebsdaten alle 5 Minuten; Zeitplan eingerichtet
- Messwerte: Wiederherstellung der Datenbank etwa 9 s, mit Anwendung etwa 12–14 s; möglicher Datenverlust höchstens 24 h (`docs/WIEDERHERSTELLUNG.md`)

1. **Externes Sicherungsziel:** in `/opt/ryh-ccmail/.env` `BACKUP_RESTIC_REPOSITORY` eintragen, dazu die Zugangsdaten über die Eingabeseite oder `set-secret.sh`:
   - S3: `AWS_ACCESS_KEY_ID` und `AWS_SECRET_ACCESS_KEY`
   - SFTP: Schlüssel unter `/root/.ssh`
   Ohne externes Ziel liegt jede Sicherung nur auf demselben Server.
2. **Wiederherstellungsschlüssel offline:**
   ```
   bash /opt/ryh-ccmail/repo/deploy/ops/backup-key.sh add-recovery
   ```
   Das Passwort auf Papier oder im Passwortmanager aufbewahren. Danach `backup-key.sh test` ausführen und das vierteljährlich wiederholen.
3. **Unabhängige Statusseite status.ccmail.beryh.com** (Anleitung `docs/STATUSSEITE.md`):
   - Cloudflare-Pages-Projekt mit Custom Domain anlegen
   - API-Token nur mit „Pages: Edit“
   - Workflow `deploy/status/statuspage-workflow.yml` nach `.github/workflows/statuspage.yml` kopieren
   - Secrets und Variablen setzen
   - optional einen externen Uptime-Monitor auf `https://ccmail.beryh.com/healthz` einrichten
4. **Optional Speicherplatz freigeben:** `docker volume prune` auf ryh-ccmail-01 entfernt etwa 17 GB unbenutzter anonymer Volumes aus Testläufen. Das ist endgültig und läuft nur mit deiner Freigabe.

## T. Sicherheit (Rechner)

1. **Zweiter Faktor:** erledigt durch A0. Die eigene Anmeldung erzwingt MFA, und `setup.sh configure` setzt `CCM_REQUIRE_MFA=1`.
2. **Link zur Kontoverwaltung:** erledigt durch A0 (`CCM_IDENTITY_ACCOUNT_URL` auf die eigene Anmeldung).
3. **SheSlays:** In den Organisationseinstellungen `country = VN` und `legal_phone` pflegen. Für vietnamesische Organisationen ist das vor jedem Marketingversand Pflicht. Ebenfalls Pflicht für VN, aber automatisch: Betreff-Präfix `[QC]` und höchstens 3 Werbe-Mails je Empfänger und Tag.
4. **Vor dem Marketingstart:** eine eigene Versand-Subdomain bzw. einen eigenen Resend-Stream für Marketing einrichten, damit klassischer Verkehr und Marketing auch getrennte Reputation haben.
5. **Bei Wechsel des Abmeldeschlüssels:** den alten als `CCM_UNSUB_KEY_PREVIOUS` behalten. Nur über den Secret-Store.
6. **Entscheidungen mit Lovable abstimmen:**
   - `docs/patches/hardening-session-rotation.patch` (neues Sitzungstoken beim Organisationswechsel)
   - `docs/patches/legal-consent-evidence.patch` (alter Einwilligungs-Endpunkt nur noch mit Nachweis; brechend)
   - `docs/patches/legal-ai-restricted.patch` (KI für eingeschränkte Personen sperren; einspielen, bevor KI eingeschaltet wird)

## U. Tarife, Preise, Kostencontrolling (Betreiberkonsole; keine Eile)

Bereits hinterlegt (seit 2.9.0, alles **Entwurf**, nicht freigegeben, nicht buchbar, keine Zahlung):
- Tarife Free, Essential, Business, Professional, Enterprise (jährlich 20 % Rabatt), Trial (14 Tage, Business-Funktionen, Versand 500/Monat und 50/Tag) und Founding Partner (individuell, 0 €)
- 12 Zusatzleistungen
- für SheSlays eine Vereinbarung Founding Partner 0 €; die 90 Tage sind als unverbindlicher Vorschlag vermerkt
- Zielmarge 75 % als Warnschwelle im Controlling
- Die Tarifzuordnung der Organisationen ist unverändert (SheSlays weiter auf `pilot`).

Deine Schritte:
1. Tarife prüfen und Preise freigeben (`RELEASE <id>`). Erst danach sehen Mandanten Preise.
2. Einkaufspreise eintragen: Speicher, Versand, KI je Modell, Übersetzung, Domains, Postfächer, Infrastruktur. Erst dann ist die Marge aussagekräftig.
3. Wechselkurse eintragen; regionale Preise und Währungen bei Bedarf als weitere Preisversion je Region und Währung anlegen.
4. Einmalige Leistungen (Kollektion ab 99 €, Migration ab 49 €, Einrichtung ab 149 €) laufen vorerst als Angebot. Die Preisverwaltung kennt nur Monats- und Jahrespreise.
5. Bestätigung der SheSlays-Pilotlaufzeit (90 Tage) und Entscheidung, ob SheSlays auf `founding-partner` umgestellt wird.
6. Stripe erst auf deinen Auftrag. Vorbereitet ist nur die Zuordnung von Produkt-, Preis-, Kunden- und Abo-IDs (`/api/admin/billing/stripe-refs`). Keine Schlüssel, keine Anbindung.

## Was bereits läuft (zur Kontrolle)
- `https://ccmail.beryh.com` mit Oberfläche (CCM1), API und Worker; Stufe 1–5 sowie Controlling, Recht/Verträge, Härtung und Betrieb deployt (488 automatisierte Tests, alle 641 API-Operationen abgedeckt,
  inkl. Ende-zu-Ende-Abläufe und Vertragsprüfung bei jedem Deploy), Versand und Registrierung gesperrt. Externe Dienste sind
  in Tests simuliert – echt geprüft wird erst ab A–C bzw. G.
- API-Vertrag wird nach jedem Deploy automatisch veröffentlicht (D0).
- Tägliche verschlüsselte Sicherung 03:17 UTC (extern erst nach S1), wöchentlicher echter Wiederherstellungstest, Rollback per Commit-Tag.
- Öffentliche Statusdaten unter `/api/public/status` (Seite status.ccmail.beryh.com erst nach S3).
- SheSlays: Organisation angelegt, Versand gesperrt, Collection `sheslays-collection` zugewiesen, Kosten werden erfasst.
- CI-Workflow im Repo `Ryh-cpu/ryh-cc-mail` (läuft bei jedem Push).
- Unabhängige Sicherheitsprüfung des Gesamtstands; Befunde behoben (siehe `docs/ENTSCHEIDUNGEN.md`).
