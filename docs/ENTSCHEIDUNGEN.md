# RyhCC Mail – Technische Entscheidungen (Vollausbau Dezember 2026)

Alle Entscheidungen sind reversibel und innerhalb der bestehenden Architektur getroffen. Stand: 2026-12-14.

## Architektur und Betrieb
- **Module statt Monolith-Datei:** Ausbau in `core/ccm/r_<bereich>.py` (API) und `w_<bereich>.py` (Worker-Runden), automatisch eingebunden.
  Migrationen 006 (gemeinsam), 010 Postfach, 020 Kontakte/Einwilligung, 030 Kampagnen, 040 Organisation,
  050 Korrekturen aus der Sicherheitsprüfung (Dezember 2026; nur additiv, ersetzt Funktionen per CREATE OR REPLACE).
  Live wurden sie in der Reihenfolge 001–006, 010, 040, 020, 030 eingespielt; jede neue Migration wird vorher gegen eine Kopie
  des Live-Stands geprüft (`deploy/migrate-test.sh`).
- **Keine blockierende Event-Loop:** alle Endpunkte mit Datenbankzugriff laufen synchron im Threadpool; der Body wird asynchron
  über die Abhängigkeit `raw_body` gelesen.
- **Deploy:** Tests auf Wegwerf-DB vor jedem Deploy, Sicherung vor jeder Migration, Image je Commit getaggt (Rollback ohne Neubau),
  `deploy.log`. Rollback: `deploy/rollback.sh`; Migrationen sind additiv, daher laufen ältere Stände gegen das neuere Schema.
- **Sicherung:** täglich 03:17 UTC, 14 Tage; vor Deploy 30 Tage; Prüfsumme je Datei; wöchentlicher automatischer
  Wiederherstellungstest in Wegwerf-DB. Externe, verschlüsselte Kopie vorbereitet (`BACKUP_REMOTE`, `CCM_BACKUP_PASSPHRASE`).
- **CI:** GitHub Actions (Tests mit Postgres-Service, Shellcheck, Caddy/Compose-Validierung, Geheimnis-Suche). Kein Deploy aus CI,
  weil der Server keinen öffentlichen SSH-Zugang hat; der Server zieht selbst per Deploy-Key.
- **Eingabeseite für Geheimnisse** (`deploy/drop`): Einmal-Link (256 Bit, nur Hash bekannt), 30 Minuten, nur Eingabe, kein Auslesen.
  Übernahme ohne Anzeige durch `deploy/golive.sh`, danach `shred`.
- **Ryh Identity vom Mailserver aus:** `setup-zitadel.py` läuft per `golive.sh` auf ryh-ccmail-01 gegen die öffentliche Admin-API;
  kein Kopieren zum Identity-Server. Bricht ab, wenn die Kundenorganisation dort schon existiert (keine Richtlinienänderung an
  bestehenden Organisationen ohne bewusste Entscheidung). Admin-Token wird nach einmaligem Gebrauch gelöscht.

## Postfach
- Papierkorb für Konversationen und eigene Nachrichten; endgültiges Löschen nach 30 Tagen (Worker) oder manuell (Recht `mailbox.delete`).
- **Endgültiges Löschen gesendeter Nachrichten (050):** frühestens 7 Tage nach dem letzten Versand (`too_recent`; der Worker
  wartet ebenso), weil Zustellereignisse und Beschwerden verzögert eintreffen. Danach bleibt eine inhaltsleere Hülle
  (`mailbox_folder = 'deleted'`: Betreff, Text, Adresslisten, Bezüge leer, Anhänge gelöscht; API liefert 404). Versandjobs,
  Empfängerzeilen und Zustellereignisse bleiben, die Adressen darin werden wie bei „Kontakt vergessen“ pseudonymisiert; der
  Sperr-Hash bleibt in `message_recipients.email_hash`.
  Begründung: Das frühere vollständige Löschen entfernte `send_jobs`/`message_recipients`/`delivery_events` und damit
  (a) die Zuordnung später Beschwerden/Bounces zur Sperrliste, (b) die Grundlage der Notbremse (Bounce-/Beschwerdequote
  über 7 Tage), (c) die Versandzahlen für Aufwärmprüfung und Stundenlimit. Ein Mitglied mit `mailbox.delete` hätte so
  Sperren und Notbremse aushebeln können. Inhalte werden weiterhin gelöscht; übrig bleiben nur pseudonyme Betriebsdaten.
  Entwürfe (ohne Versandjobs) werden wie bisher vollständig gelöscht.
- Eigene Ordner wirken wie Etiketten (eine Konversation höchstens in einem eigenen Ordner, zusätzlich Posteingang/Archiv).
- Weitergeleitete Anhänge: nur virengeprüfte, erlaubte Dateitypen; eingehende Anhänge werden als neue ausgehende Zeile kopiert.
- Signaturen fügt die Oberfläche einmalig beim Erstellen ein; der Server hängt nie automatisch an.
- Vorlagen in `ccm.mail_templates` (Arten regular/newsletter; persönlich oder Organisation).
- Suche mit ILIKE (escaped) plus Trigramm-Index.

## Kontakte und Einwilligung
- Marketing nur bei aktueller Einwilligung „granted“ und ohne Sperre; maßgeblich ist der letzte Eintrag je Kontakt.
- Double-Opt-in: Token nicht gespeichert, sondern aus `CCM_UNSUB_KEY` abgeleitet; nur der Hash liegt in der DB.
  Bestätigungsseite verlangt POST (Link-Scanner lösen mit GET nichts aus).
- One-Click-Abmeldung nach RFC 8058 (`/u/...`), funktioniert auch für gelöschte Kontakte; Sperre bleibt als Hash erhalten.
- „Kontakt vergessen“ entfernt die Adresse aus Versandverlauf und Postfach-Adresslisten; Inhalte (Betreff/Text) bleiben.
- Beschwerden und harte Bounces können nicht entsperrt werden.
- Einwilligung gehört zur Adresse (050): Adresswechsel eines Kontakts = Widerruf (`address_changed`), offene DOI-Links ungültig,
  wartende Bestätigungsmails angehalten; Kampagnenjobs an eine geänderte Adresse scheitern mit `recipient_changed`.
- Abmeldung nur durch die Person umkehrbar (050): manuelle Einwilligung (`form`, `imported_evidence`) und Entsperren einer
  Abmeldung nur nach neuerem Double-Opt-in (`requires_double_opt_in`); die DOI-Bestätigung hebt die Abmeldesperre auf.
- Bestätigungsmails (DOI) zählen gegen Tages-, Monats- und Stundenlimit; ihre Bounces/Beschwerden sperren die Adresse und
  zählen für die Notbremse (050).
- „Kontakt vergessen“ bricht noch nicht vergebene Jobs an die Adresse ab und gibt das Limit frei (050).
- Sperrlisten-Einträge im Protokoll ohne Hash-Präfix (rückrechenbar über bekannte Adressen).
- **Rechtsprüfung offen:** DSGVO-Logik, Vietnam Dekret 13/2023 (Datenschutz) und 91/2020 (Werbe-E-Mails).

## Kampagnen und Planung
- Reguläre Nachrichten: Marketing-Sperre in `enqueue_message` unverändert. Geplanter Versand höchstens 30 Tage voraus;
  Kontingent wird beim Einplanen reserviert.
- Newsletter nur mit `orgs.marketing_enabled` (Betreiber schaltet frei: `deploy/ops/marketing.sh`), Einwilligung, ohne Sperre,
  mit Impressum (legal_name/legal_address), List-Unsubscribe One-Click und sichtbarem Abmeldelink (en/de/vi).
  Einwilligung und Sperre werden beim Start und unmittelbar vor jedem Versand erneut geprüft.
- Zielgruppe größer als das Tageslimit → Abweisung mit Hinweis (keine automatische Verteilung über Tage).
- Keine Option „alle Kontakte“: ohne Gruppe und Tag ist die Zielgruppe leer (Blocker `audience_required`, 050).
- Geplante reguläre Nachrichten werden zum Versandzeitpunkt erneut geprüft (Mitglied aktiv mit Senderecht, Versandmodus,
  Testadressen); sonst `revalidation_failed`, Limit wird frei (050).
- Pause/Storno: Wiederholungen warten bei Pause; nur abgelaufene Leases (bereits beim Provider) laufen weiter. Storno bricht
  auch wartende Wiederholungen ab (050).
- Statistik: 60 Abrufe je Stunde und Benutzer, höchstens 5 s je Auswertung; Tagesreihe mit einer Gruppierung (050).
- Öffnungs-/Klickmessung: nur per Opt-in, siehe Abschnitt „Öffnungen und Klicks“.

## Organisation, Rollen, RyhPay
- Einladungen: Bindung nur bei verifizierter E-Mail, gleicher Adresse und (falls hinterlegt) gleicher Identity-Organisation;
  Link 7 Tage, nur Hash gespeichert; Versand des Links durch den Admin (keine automatische Einladungsmail).
- Letzter Inhaber kann nicht entfernt/herabgestuft werden; Admins können Inhaber nicht verwalten.
- Sprache Deutsch zusätzlich zu Englisch/Vietnamesisch; Zeitzone je Organisation (Standard Asia/Ho_Chi_Minh).
- Tarife mit Grenzen (Mitglieder, Kontakte, Speicher, E-Mails/Monat) und `ccm.quota_check`; geprüft beim Einladen und
  Reaktivieren (Mitglieder), Kontakt anlegen und Import übernehmen (Kontakte), Anhang hochladen (Speicher).
- Einladungstoken in Pfad/Query (`/invite/<token>`, `?invite=`): bewusst so belassen (einmal nutzbar, 7 Tage, nur mit
  bestätigter gleicher E-Mail). Keine Zugriffsprotokolle (uvicorn `--no-access-log`, Caddy ohne `log`), `Referrer-Policy: no-referrer`.
- RyhPay: Abrechnungsereignisse je abgeschlossenem Monat (idempotent) in `ccm.billing_events`; Export per Betreiberskript.
  Vertrag für die spätere Anbindung (HMAC-signiert) in `docs/ryhpay-contract.md`, noch ohne externe Aufrufe.
- Rollenabbildung aus Ryh-Identity-Projektrollen vorbereitet, standardmäßig aus (`CCM_ZITADEL_ROLE_MAPPING`).

<!-- Anfügen an docs/ENTSCHEIDUNGEN.md (neuer Abschnitt am Ende). Zusätzlich im Abschnitt „Kampagnen und Planung“ die Zeile
     „- Keine Öffnungs-/Klickverfolgung (Datenschutzentscheidung); Statistik aus Zustellereignissen.“ ersetzen durch:
     „- Öffnungs-/Klickmessung nur als Opt-in, siehe Abschnitt „Öffnungs-/Klickmessung“.“ -->

## Öffnungs-/Klickmessung (Strang 100)
- **Standard aus.** Stufe je Organisation (`ccm.tracking_settings.mode`): `off` | `aggregate` | `per_recipient`; zusätzlich
  je Kampagne (`campaigns.tracking`, Standard `off`, nur im Entwurf änderbar, höchstens die Stufe der Organisation).
  Senkt die Organisation die Stufe, gilt das sofort auch für bereits versandte Mails (gezählt wird nur noch, was erlaubt ist).
- `aggregate`: nur Zähler je Kampagne/Link/Stunde ohne Empfängerbezug; Tokens enthalten **keine** Job-ID.
- `per_recipient`: nur Newsletter-Kampagnen, nur mit bestätigter Rechtsgrundlage (Text ≥ 20 Zeichen, bestätigende Person,
  Zeitpunkt; neuer Text verlangt neue Bestätigung) und nur bei Empfängern, deren jüngste Marketing-Einwilligung erteilt ist und
  die Messung abdeckt: Einwilligungstext-Version in `tracking_settings.consent_versions` oder Nachweis
  `evidence.tracking = true`. Kein eigener Einwilligungszweck (Tabelle `consents` unverändert). Alle anderen Empfänger
  derselben Kampagne werden nur aggregiert gezählt. Auch dann gibt die API keine Listen „wer hat geöffnet/geklickt“ heraus;
  Gruppen unter 5 Empfängern ohne Interaktionszahlen.
- Reguläre Nachrichten nie empfängerbezogen und nie mit Pixel; höchstens aggregierte Klickzählung, wenn `regular_clicks`
  (Standard aus). Unterhaltungen, Testversand und der Textteil (text/plain) werden nie verändert.
- Keine IP-Adresse (auch nicht gehasht oder gekürzt) und kein User-Agent in der Datenbank; gespeichert wird nur die Klasse
  `bot` | `apple_mpp` | `other`. Die IP dient nur flüchtig der Ratenbegrenzung und der Apple-Erkennung (17.0.0.0/8).
- Maschinelle Öffnungen (Apple Mail Privacy Protection, Scanner/Bots) werden getrennt ausgewiesen und nie in Raten,
  Sendezeit-Hinweise oder Automatisierung einbezogen. Klicks per HEAD oder binnen 2 s nach Zustellung gelten als Link-Scanner.
- Eindeutige Öffnungen/Klicks werden beim Ereignis als Zähler festgeschrieben; Rohereignisse (`tracking_events`, nur bei
  `per_recipient`) werden nach 90 Tagen gelöscht (Worker `w_tracking`), Zähler (`tracking_counts`) bleiben.
- Widerspruch: Formular „Messung beenden“ unter der Abmeldeseite (`/u/.../no-tracking`, POST); speichert nur
  `email_hash` in `tracking_optouts`, löscht vorhandene Rohereignisse dieses Empfängers; Links funktionieren weiter.
- Nie umgeschrieben: eigene Pfade `/u/` (Abmeldung), `/c/` (DOI), `/e/` (RSVP), `/t/`, `/o/`, Links mit Abmelde-/RSVP-Wörtern,
  Platzhalter `{{…}}`, Anker, `javascript:`/`data:` und alles außer http/https (mailto nur auf Wunsch). Umschreiben mit
  `html.parser` der Standardbibliothek, nur das `href` des `<a>`-Tags wird ersetzt.
- Tokens: HMAC-SHA256 mit eigenem Schlüssel `CCM_TRACK_KEY` (≥ 32 Zeichen); ohne Schlüssel wird nichts umgeschrieben.
  `/t/{token}` leitet (302) ausschließlich auf die in `tracked_links` gespeicherte URL weiter (kein offener Redirect,
  nur http/https/mailto, URL-Prüfung auch per CHECK in der DB); manipulierte oder fremde Tokens → 404.
  `/o/{token}.gif` liefert ein 1×1-GIF mit `no-store`. Beide öffentlich, ohne Cookies, begrenzt je IP-Präfix; Pfade mit
  Token sollen im Proxy-Log nicht erscheinen.
- Statistik: Bericht je Kampagne (Zustellung, Öffnungen Mensch/Maschine, Klicks, CTR/CTOR, Linkkarte, Anbieter- und
  Sprachgruppen, Zeit bis zur Öffnung) und je Organisation (7/30/90/365 Tage lückenlos, Zustellbarkeit mit Schwellen 2 %/4 %
  Bounce und 0,05 %/0,08 % Beschwerden, Sendezeit-Hinweis nur bei Messung und ≥ 50 menschlichen Öffnungen). Lesen mit
  `stats.read`, Einstellungen mit `org.settings`; `statement_timeout` 5 s; CSV mit Formelschutz, Export protokolliert.
- Protokoll (`ccm.audit`) enthält Stufen und Schalter, nie Rechtsgrundlagentext, Adressen, URLs oder Schlüssel.
- Tariffunktion `tracking` (`ccm.org_feature`): ohne sie ist nur `off` wählbar.
- **Rechtsprüfung offen:** ePrivacy/TTDSG § 25 (Pixel = Zugriff auf Endgerät), DSGVO Art. 6/7, Vietnam Dekret 13/2023;
  Muster für Einwilligungstext und Datenschutzhinweis der Kunden.
<!-- Anfügen an docs/ENTSCHEIDUNGEN.md (neuer Abschnitt am Ende). Gehört zu core/sql/190_flow_limits.sql,
     core/tests/test_flow_limits.py und docs/patches/flow-admin-limits.patch. -->

## Automationen und Veranstaltungsmails: Durchsatz, Ketten, Wiederholungen, Fairness (190)
- **Eigene Durchsatzgrenzen je Organisation:** Seit 129 zählen Automations- und Veranstaltungsmails nicht mehr gegen
  `per_user_hourly_sends`. Dafür gelten `org_limits.automation_hourly_sends` (Standard 200/h) und
  `org_limits.event_hourly_sends` (Standard 500/h), je Organisation im gleitenden Stundenfenster. Gezählt werden
  eingereihte Automationsnachrichten plus gestartete Einzel-Kampagnen einer Automation bzw. eingereihte Veranstaltungsmails.
  Wert 0 hält den jeweiligen Strom einer Organisation an (Betreiber-Schalter). Bewusst nur je Organisation (kein
  Tarifwert): Betreiber ändert die Werte über `PATCH /api/admin/orgs/{org}/limits` (Schlüssel ergänzt, Patch
  `flow-admin-limits.patch`). Die Prüfung läuft unter der Sperre von `org_limits` (wie `enqueue_message`), parallele Worker
  überschreiten die Grenze nicht.
- **Über der Grenze: zurückstellen, nicht scheitern.** Läufe gehen auf `blocked` mit Grund `flow_limit`, Veranstaltungsmails
  bleiben `pending` mit `last_error = 'flow_limit:event_hourly_sends'`; nächster Versuch, sobald im Fenster Platz ist
  (älteste Mail + 1 h) plus Streuung bis 5 Minuten. Zurückstellen verbraucht keine Versuche. Die Fälligkeitsliste für
  Veranstaltungsmails liefert je Organisation höchstens die Restgrenze (kein unnötiges Rendern).
- **Tages-, Monats- und Aufwärmgrenzen** gelten unverändert für beide Ströme (Versand nur über `enqueue_message` bzw.
  `campaign_blockers`; Stundengrenze der Aufwärmstufe in `claim_jobs`). Storno (Veranstaltung absagen, Nachricht
  stornieren) und endgültig gescheiterte Jobs geben das Kontingent frei.
- **Ketten von Automationen:** Einziger Weg, mit dem ein Schritt eine weitere Automation auslöst, ist `add_to_group` →
  Auslöser `contact_added_to_group` (Einwilligung, Geburtstag, Datum, Formular entstehen nie aus Schritten). Die
  Mitgliedschaft merkt sich den auslösenden Lauf (`contact_group_members.added_by_run`), der neue Lauf erhält
  `depth = Tiefe + 1` und `origin_run_id`. Höchstens 3 Folgestufen (Tiefe 0–3); tiefere Ketten werden nicht eingeschrieben
  und als `ops_event automation/chain_depth_exceeded` (ohne Kontaktbezug) gemeldet. Endlosschleifen (A → B → A) waren
  schon durch den eindeutigen Instanzschlüssel je Automation und Kontakt (`group:<id>`) ausgeschlossen; das bleibt.
- **Abklingzeit:** Ereignis-Auslöser (Gruppe, Einwilligung) schreiben denselben Kontakt höchstens einmal je 24 h in dieselbe
  Automation ein (wiederholtes Widerrufen/Erteilen löst nicht jedes Mal eine Willkommensmail aus). Nach der Abklingzeit
  löst eine neue Einwilligung wieder aus. `trigger_config.cooldown_hours` (1–8760) wird in SQL ausgewertet, die API
  übernimmt den Schlüssel derzeit nicht (Standard 24 h).
- **Doppelte Ausführung:** Läufe (`FOR UPDATE SKIP LOCKED`, Fälligkeit erneut geprüft), Erkennung (`SKIP LOCKED` auf der
  Automation, eindeutiger Instanzschlüssel, `birthday:<jahr>`), Versandschritt (Idempotenzschlüssel `auto:<lauf>:<schritt>`),
  Veranstaltungsmails (Zeilensperre, Idempotenzschlüssel, Erinnerungen `evrem:<event>:<offset>:<gast>`), Versandjobs
  (`claim_jobs` mit `SKIP LOCKED`) sind gegen parallele Worker geprüft. Neu: `event_process_mailing` beachtet die
  Rückstellung (`next_attempt_at`) auch unter der Sperre. Reaktivieren einer Automation sendet nichts erneut.
- **Wiederholungsgrenzen:** Automationsläufe weiterhin höchstens 72 gesperrte Versuche (`blocked_too_long:<grund>`).
  Veranstaltungsmails neu höchstens 48 Versuche (`too_many_attempts:<code>`), Abstand 15 min × 2^Versuche (höchstens 6 h,
  Tagesgrenze: bis zum Rücksetzzeitpunkt). Ablauf: Erinnerungen nach 24 h, Einladungen und Absagen nach 72 h (vorher
  einheitlich 24 h – zu kurz, wenn Tages- oder Durchsatzgrenze greift); Code `expired:<letzter Fehler>`.
  Einzel-Kampagnen aus Automationen sind normale Versandjobs (höchstens 6 Versuche/23 h, danach Kontingent frei).
- **Betreiberpause und Notbremse** (`orgs.status = 'paused'` bzw. `org_limits.paused_reason`): fällige Läufe und
  Veranstaltungsmails dieser Organisationen werden nicht vergeben und verbrauchen keine Versuche (vorher liefen Läufe bei
  längerer Notbremse nach 72 Versuchen auf `failed`, Veranstaltungsmails nach 24 h). Nach der Freigabe geht es weiter;
  Ablaufzeiten der Veranstaltungsmails gelten trotzdem (keine veralteten Erinnerungen).
- **Fairness:** `claim_jobs`, `automation_due_runs` und `event_due_mailings` verteilen jede Runde reihum je Organisation
  (zuerst der älteste Eintrag jeder Organisation, dann der zweite …). Eine große Veranstaltung oder Automation einer
  Organisation verzögert andere Organisationen höchstens um eine Runde. `claim_jobs` zieht außerdem die Reststunde der
  Aufwärmstufe je Organisation ab (vorher konnte ein Stapel die Stundengrenze um bis zu `_limit` überschreiten).
  Signaturen unverändert.
- Mandanten sehen Grenzen und Verbrauch über `ccm.flow_limits(org)` (mit `org_guard`; noch kein Endpunkt).

## Integration Webmail, Migration, Nachrichten-Extras (14.12.2026)
- **Externe Bilder im Webmail bleiben blockiert.** Die Oberflächen-CSP erlaubt weiterhin nur `img-src 'self' data: blob:`;
  „Bilder laden“ wird in der Oberfläche ausgeblendet. Grund: externe Bilder sind Tracking-Pixel und verraten IP/Lesezeitpunkt.
  Eine spätere Lösung ist ein eigener Bild-Proxy ohne Cookies/Referrer (offen, keine Priorität für SheSlays).
- **IMAP-Master-Zugang:** Webmail liest Postfächer in der API, deshalb erhalten API und Worker die `CCM_IMAP_*`-Werte
  (nur über Tailscale erreichbar). Die Migration nutzt dieselben Werte; ihr Quell-Schlüssel `CCM_MIGRATION_KEY` ist getrennt.
- **Offline:** keine dauerhafte Speicherung von Nachrichten, Anhängen oder Zugangsdaten im Browser (auch nicht verschlüsselt);
  alle Antworten mit Mailinhalt `Cache-Control: no-store`. Delta-Abgleich nur für einen Sitzungs-Zwischenspeicher im Arbeitsspeicher.
- **Versand-Reihenfolge Org-Mail:** Freigabeprüfung (Zusammenarbeit) → `ccm.msgx_enqueue` (Rückrufzeit, geplanter Versand,
  Identität) → `ccm.enqueue_message` (alle Limits, Idempotenz).

## Organisation/SaaS, Mailserver-Betrieb, Ende-zu-Ende-Tests, Vertragsprüfung (14.12.2026)
- **Tarif ≠ Freigabe:** Der Pilot-Tarif enthält alle Produktfunktionen (auch `ai`, `tracking`). KI, Tracking, Marketing,
  externer Versand, externe Weiterleitung und Registrierung bleiben eigene Freigaben; ein Test beweist, dass KI/Tracking trotz
  Tarif gesperrt bleiben. `GET /api/features` zeigt je Funktion `entitled`, `enabled`, `blocked_by`.
- **Registrierung** ist implementiert, aber geschlossen (`CCM_SIGNUP_OPEN`); zusätzlich Formular-Token, Honeypot und
  Ratenbegrenzung. Öffnung erst mit Plattform-Absenderadresse und Lars' Freigabe (INBETRIEBNAHME E5).
- **Eigene Rollen** verwenden dieselben Rechteprüfungen wie Systemrollen; zuweisbar nur Katalogrechte, nie mehr als der
  Handelnde selbst hat; Verwaltungs-, Abrechnungs- und Exportrechte sind gesperrt (auch per Datenbank-Trigger).
- **Aufbewahrung/Legal Hold:** endgültiges Löschen wird bei Legal Hold in der Datenbank verhindert; die Audit-Hash-Kette wird
  von Aufbewahrungsläufen nie verändert.
- **Abrechnung:** keine Preise in der API; Zusatzpakete werden angefragt, der Betreiber entscheidet; Rechnungs-PDFs nur über
  signierte, 5 Minuten gültige Links plus Sitzung.
- **Bereits eingespielte Migrationen werden nie geändert.** Korrekturen kommen als neue Datei (z. B. 196: Systemmails aus
  Automationen/Veranstaltungen werden vom ausgeschöpften Personenlimit nicht mehr aufgehalten – gefunden durch E2E-Tests).
- **Mailserver:** eigener Server, nur über Tailscale gesteuert; Überwachung per Statusdatei (kein neuer Port), Sicherung
  nächtlich plus verschlüsselt extern (RPO 24 h, RTO 4 h); externe Weiterleitung bleibt aus, solange SRS nicht nachgewiesen ist;
  Mailcow-Version wird bei der Installation fest gewählt (nie latest). Kundendomains erst nach Lars' Freigabe.
- **Vertrag:** jede Operation trägt `x-permission`, `x-feature`, `x-gates`; alle Testaufrufe werden gegen den Vertrag geprüft;
  `tools/apidiff.js` verhindert unabgestimmte brechende Änderungen (Freigabe nur über eine `BREAKING (abgestimmt)`-Zeile im
  CHANGELOG). Lovable erhält eine einzige gebündelte, validierte Datei (`ryhcc-mail-openapi.yaml`).
- **Sicherung/Wiederherstellung (ops, 201):** restic (gepinnt 0.18.0, als Container) lokal verschlüsselt und – sobald Lars
  das Ziel einträgt – extern (S3/SFTP); Aufbewahrung 14 d / 8 w / 12 m; Klartext-Dumps nur noch kurz für Rollbacks.
  Wiederherstellungsschlüssel offline bei Lars (zweiter restic-Schlüssel). Wöchentlicher Test stellt DB **und** Anwendung
  isoliert wieder her (Audit-Kette, RLS, HTTP) und meldet RTO/RPO an die Betreiberkonsole (docs/WIEDERHERSTELLUNG.md).
  Ziel: RPO 24 h, RTO Host intakt < 15 min, Totalverlust ≈ 1–2 h.
- **Störungen/Wartungen** sind erweiterte Systemmeldungen (keine zweite Struktur); Sicherheitsvorfälle führt der
  Rechtsstrang, verknüpft nur per ID. **Statusseite** statisch auf Cloudflare Pages, gespeist aus `GET /api/public/status`
  (Positivliste), unabhängig von ryh-ccmail-01.
