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
