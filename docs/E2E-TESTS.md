# Ende-zu-Ende-Abläufe (E2E-Tests)

Dateien: `core/tests/test_e2e_flows.py` (Abläufe), `core/tests/e2e_helpers.py` (Hilfen).
Ausführen: `bash tools/servertest.sh e2e -k e2e` (Testserver, Wegwerf-Datenbank).

Jeder Ablauf geht den Weg, den die Oberfläche geht: nur dokumentierte Endpunkte und Nutzlasten (`api/openapi.yaml`,
`api/fragments/*.yaml`). Danach laufen die echten Worker-Runden mit der Rolle `ccm_worker`. Geprüft werden Endzustand,
Protokoll (`/api/org/audit`) und Statistik. Die Tests taugen damit auch als Vertragsbeispiele für das Frontend.

## Sicherheitsrahmen (gilt für alle Abläufe)

- **Nur Wegwerfdaten:** Jeder Test legt eigene Organisationen an. Adressen liegen ausschließlich auf `example.org` bzw. `*.test`.
- **Testmodus:** Organisationen laufen im Modus `internal_only` mit festen Testempfängern. Nach jedem Ablauf wird geprüft,
  dass **keine** Mail an eine Adresse außerhalb der Testempfänger ging (`Outbox.assert_only_test_recipients`). Außerdem darf
  kein Idempotency-Key doppelt an Resend gehen.
- **Gesperrt heißt gesperrt:** Vor und nach jedem Test werden alle Organisationen auf `locked` gesetzt. In Ablauf 3 wird
  geprüft, dass bei `locked` gar nichts an Resend geht.
- **Kein Netz:** Resend (`ccm.resend.send`) und der Virenscanner (`ccm.worker.clamd_scan`) sind wie in den übrigen Tests per
  `monkeypatch` ersetzt. Webhooks werden wie bei Resend/Svix signiert.
- **Zeit:** Die Uhr wird nie verstellt. Stattdessen werden Zeitstempel in der Datenbank verschoben (geplanter Termin,
  Antwortzeit).

## Ablauf 1 – Kontaktimport (`test_e2e_contact_import`)

1. Eine Person mit Leserechten lädt eine CSV hoch → `403 forbidden`.
2. Die Inhaberin lädt Dateien hoch:
   - Datei ohne E-Mail-Spalte → `422 csv_no_email_column`
   - kaputte Datei → `422 csv_invalid`
   - gültige Datei mit Semikolon, 5 Zeilen → `201` mit `columns`, `suggested_mapping` (deutsche Spaltennamen werden erkannt)
     und `sample` als Vorschau
3. Zuordnung prüfen (`POST /api/contacts/imports/{id}/commit`):
   - leere Herkunft → `422`
   - unbekannte Beziehung → `422`
   - zwei E-Mail-Spalten → `422`, `details.fields.mapping = exactly_one_email`
   - Bis hier wird nichts übernommen.
4. Übernehmen: 3 neue Kontakte, 2 übersprungen. Die Zeilenfehler stehen im Ergebnis `errors`:
   - `email_invalid` (Zeile 3)
   - `duplicate_in_file` (Zeile 4)

   Eine Vorab-Fehlervorschau gibt es nicht: Fehler erscheinen erst im Ergebnis des Übernehmens.
5. Formeln werden entschärft (`=1+2` → `1+2`, `@SUM(A1)` → `SUM(A1)`). Tags kommen aus der Datei (`|`-getrennt) und aus dem
   Dialog. Ein Import erteilt nie eine Marketing-Einwilligung.
6. Zweimal übernehmen → `409 import_already_committed`.
7. Gruppe anlegen und Kontakte zuweisen: `added 3`.
8. Kontingent: `GET /api/org/plan` zeigt `quotas.contacts.used = 3`.
9. Erneuter Import mit `update_existing`:
   - eine vorhandene Adresse (andere Schreibweise) wird aktualisiert, eine neue wird angelegt
   - vorhandene Felder bleiben, Tags werden ergänzt
10. Kontingentgrenze (Tarif mit 5 Kontakten): Bei 4 vorhandenen und 2 neuen Adressen kommt `429 limit_reached` mit
    `kind/limit/used/adding`. Der Import bleibt `uploaded` und kann verworfen werden (`DELETE` → 204).
11. Export (`/api/contacts/export/csv?tag=…`): UTF-8 mit BOM, Tags `|`-verbunden. Leserechte reichen nicht (`403`).
12. Rückimport der Exportdatei: Die Zuordnung wird komplett erkannt. Es entstehen 0 neue Kontakte, 4 werden aktualisiert,
    die Gesamtzahl und das Kontingent bleiben gleich.
13. Protokoll: `import.uploaded` ×4, `import.committed` ×3, `contacts.exported`, jeweils ohne E-Mail-Adressen.
    Der Import löst keinen Versand aus.

## Ablauf 2 – Empfängerauswahl (`test_e2e_recipient_selection`)

1. Der Betreiber schaltet Marketing frei, die Organisation trägt ihr Impressum ein.
2. Sieben Kontakte mit Tags, eine Gruppe, Einwilligungen auf Papier (`POST /consents`, `method form`). Ein Kontakt ist für
   Marketing gesperrt (`POST /api/suppressions`), einer ist kein Testempfänger.
3. Regelbaukasten:
   - ungültige Regel → `422`
   - Vorschau (`POST /api/segments/preview`) zeigt `count 5`, davon `marketing_eligible 3`
   - Segment speichern → Momentaufnahme `snapshot.count`
4. Zielgruppen-Zusammenfassung (`POST /api/campaigns/audience/preview`) für Gruppen + Tags:
   - `matching 6`, `eligible 4`, `excluded_no_consent_or_suppressed 2`
   - `excluded_test_mode 1`, `recipient_count 3`, `sending_mode internal_only`
5. Dieselbe Zusammenfassung für ein Segment, für Segment ∪ Tag und für eine leere Auswahl. Leere Auswahl heißt 0 Empfänger,
   nie „alle Kontakte“.
6. Kampagne ohne Zielgruppe:
   - `check` → Blocker `audience_required`
   - `send` → `422 send_blocked` mit `audience_required`
7. Kampagne mit Segment + Tag: `check` ohne Blocker, gleiche Zahlen wie die Vorschau. Ein verwendetes Segment lässt sich nicht
   löschen (`409 segment_in_use`).

## Ablauf 3 – Reguläre Nachricht (`test_e2e_regular_message`)

Rollen: Sachbearbeitung (`sender`), Inhaberin (`owner`), Lesend (`viewer`).

1. Entwurf anlegen (`POST /api/messages`; mit Leserechten → `403`). Dann `PATCH` mit:
   - `version`, `classification regular`, `declaration_regular`
   - Betreff/Text mit `{{first_name}}`
   - drei Kontakte, davon einer kein Testempfänger und einer ohne Vorname
   - Skripte werden entfernt
   - alte `version` → `409 version_conflict`
2. Anhänge:
   - `.exe` bzw. falsches PDF → `415`
   - PDF und EICAR-Textdatei → `scan_status pending`
3. `check`:
   - Blocker `attachment_pending` und `recipient_not_allowed_in_test_mode` (mit `count` und `sample`)
   - Warnung `placeholder_missing_values`
4. Worker-Runde (Virenprüfung):
   - PDF `clean`, EICAR `infected`
   - Herunterladen des infizierten Anhangs → `409 attachment_not_clean`
   - `check` zeigt jetzt `attachment_infected`
5. Senden trotz Nicht-Testempfänger → `422 send_blocked` mit `recipient_not_allowed_in_test_mode`.
6. Korrigieren: nur Testempfänger, nur sauberer Anhang. Danach:
   - `check` ohne Blocker
   - `preview` zeigt den eingesetzten Vornamen
7. Senden (`POST /send`, Header `Idempotency-Key`):
   - Warnung nicht bestätigt → `409 confirm_mismatch` mit `unaccepted_warnings`
   - mit Leserechten → `403`
   - ungültiger Schlüssel → `422`
   - mit `accept_warnings` → `202 queued`
   - gleicher Schlüssel → gleiche Antwort (Doppelklick)
   - neuer Schlüssel → `409 already_sent`
8. Worker: Genau zwei Mails gehen an Resend, mit eingesetztem Namen, PDF-Anhang und Absender der Organisation. Eine weitere
   Runde verschickt nichts doppelt. Status `sent`, Ordner `sent`.
9. Zustellmeldungen (`POST /hooks/resend`, Svix-signiert):
   - ohne gültige Signatur → `401`
   - `email.delivered` → Empfängerstatus `delivered`
   - `email.bounced` (Permanent) → `bounced`, Kontakt gesperrt (`hard_bounce`, nicht entfernbar)
10. Stundenlimit je Person (Betreiber setzt 2):
    - zweite Sendeaktion der Sachbearbeitung geht
    - dritte → `429 limit_reached`, `details.limit = user_rate`, Nachricht bleibt Entwurf
    - Die Inhaberin hat ihr eigenes Kontingent.
11. Betreiber sperrt (`locked`):
    - Offene Jobs bleiben liegen, nichts geht an Resend.
    - `check` zeigt `sending_locked`.
    - Zurück auf `internal_only` → die liegengebliebenen Nachrichten gehen raus.
12. Protokoll: `message.queued` ×3, ohne Adressen. `/api/org/usage` zählt 4 gesendete Mails.

## Ablauf 4 – Newsletter (`test_e2e_newsletter`)

1. Marketing ist standardmäßig gesperrt:
   - `GET /api/campaigns/features` → `enabled false`, `reason marketing_requires_consent`
   - `check` → `marketing_locked`, `legal_info_missing`
   - `send`/`test` → `403 marketing_locked`
   - Sachbearbeitung darf nicht senden (`403`)
2. Double-Opt-in (`POST /api/contacts/{id}/consents/double-opt-in`):
   - an Nicht-Testempfänger → `422` mit `recipient_not_allowed_in_test_mode`
   - für zwei Testempfänger → `202`
   - zweimal kurz hintereinander → `429 rate_limited`
   - Der Worker verschickt die Bestätigungsmail als Systemmail (`ccm-sys-…`).
3. Öffentliche Seite `/c/{org}/{token}`:
   - `GET` zeigt die Seite und ändert nichts (Status bleibt `pending`)
   - `POST` bestätigt → `granted`, `double_opt_in`, `marketing_allowed true`
   - Ein Außenstehender bekommt eine Papier-Einwilligung.
4. Betreiber schaltet Marketing frei:
   - ohne Bestätigungstext → `409 confirm_mismatch`
   - mit `MARKETING {org}` → ok
   - Die Organisation ergänzt das Impressum, danach ist `features.enabled true`.
5. Zielgruppe als Segment (Tag `newsletter`). Die Vorschau zeigt Pflichtfußzeile (Abmelden, Impressum).
6. Testversand:
   - an Nicht-Testempfänger → `422`
   - an Testempfänger → `202 queued 1`
   - Betreff mit `[Test] `, die Kampagne bleibt Entwurf
7. `check`:
   - `recipient_count 2`
   - `audience`: `matching 4`, `eligible 3`, `excluded_no_consent_or_suppressed 1`, `excluded_test_mode 1`
8. Planen (`POST /schedule`, `send_at` +10 min):
   - falsche Empfängerzahl → `409`
   - richtig → `scheduled`; gleicher Schlüssel → `replay true`
   - Vor dem Termin sendet der Worker nichts. Termin per Datenbank in die Vergangenheit legen → `start_due_round` startet.
9. Versand an genau 2 Empfänger:
   - Header `List-Unsubscribe` (`/u/{org}/marketing/…`) und `List-Unsubscribe-Post: List-Unsubscribe=One-Click`
   - Abmeldelink und Impressum im Text
   - Kampagne `sent`
10. Zustellung per Webhook. One-Click-Abmeldung:
    - `GET` auf den Header-Link zeigt eine maskierte Adresse und ändert nichts
    - `POST` mit `List-Unsubscribe=One-Click` → Einwilligung `withdrawn` (`unsubscribe`), Sperre `marketing`
    - Wiederholung → 200
11. Statistik (`/stats?tz=UTC`): 2 Empfänger, 2 gesendet, 2 zugestellt, 1 Abmeldung. Der Testversand zählt nicht.
12. Folgekampagne (`/duplicate`): gleiches Segment, `recipient_count 1`. Versand nur an die verbliebene Person. An den
    Außenstehenden und die Person ohne Einwilligung ging nie etwas.
13. Protokoll: `campaign.created`, `consent.doi_confirmed`, `contact.unsubscribed`.

## Ablauf 5 – Einladung zu einer Veranstaltung (`test_e2e_event_invitation`)

1. Fünf Kontakte: vier Testempfänger, davon einer komplett gesperrt, dazu ein Außenstehender.
2. Eine Gruppe. Der Betreiber setzt das Stundenlimit je Person auf 1.
3. Veranstaltung anlegen: Beginn +23 h, Kapazität 3, Erinnerung 24 h vorher.
4. Eingeladene per Tag + Gruppe: `added 5`. Wiederholung → `added 0`.
5. Vor dem Veröffentlichen blockiert `send-check` (`event_not_published`). Nach `publish`:
   - `recipient_count 3`
   - `skipped`: `suppressed 1`, `not_test_recipient 1`
6. `send-invitations`:
   - falsche Zahl → `409 confirm_mismatch`
   - richtig → `202`; gleicher Schlüssel → `replay true`
7. Worker: drei Einladungen als Einzelnachrichten mit ICS-Anhang (`text/calendar`) und persönlichem Link `/e/{org}/{token}`.
   Nichts geht an die gesperrte Person oder den Außenstehenden.
8. Stundenlimit: Die drei Einladungen zählen nicht. Eine eigene Nachricht geht noch, die zweite → `429 user_rate`.
   Danach hebt der Betreiber das Limit wieder an (siehe Fehler unten).
9. Rückmeldung `/e`:
   - `GET` (auch mit `?r=accepted`) ändert nichts
   - `POST status=accepted` speichert
   - Bei Kapazität 3 kommt die vierte Zusage auf die Warteliste („waiting list“)
   - ungültiger Status → `422`
   - Statistik: `accepted 3`, `waitlist 1`, `seats_taken 3`
10. Erinnerungen: Antwortzeit per Datenbank vor den Erinnerungszeitpunkt legen.
    - Zwei Worker-Runden verschicken genau zwei Erinnerungen (idempotent).
    - Der Außenstehende wird mit `not_test_recipient` übersprungen.
11. Absage mit Benachrichtigung:
    - `notified 2` (nur erreichbare Zusagen/Vielleicht)
    - Wiederholung → `replay`
    - Die Absage-Mails enthalten den Grund.
    - Rückmeldung danach → `409`, Bearbeiten → `409 invalid_state`
12. Protokoll: `event.rsvp` ×4, `event.published`, `event.cancelled`.

### Gefundener Fehler (`test_e2e_system_mails_ignore_exhausted_user_limit`, xfail)

Einladungen, Erinnerungen, Absagen und Automationsmails zählen laut Migration 129 nicht gegen
`per_user_hourly_sends`. Sie scheitern aber trotzdem daran: Hat die verantwortliche Person ihr Stundenlimit mit eigenen
Nachrichten ausgeschöpft, landen sie in `retry` mit `limit_reached:user_rate`, Automationen bleiben `blocked`. Dann verzögern
sich z. B. 200 Einladungen um bis zu eine Stunde, nur weil vorher eine Einzelmail ging.

Fix: `docs/patches/e2e-system-mail-user-limit.patch`.

Der Test ist mit `xfail(strict=True)` markiert. Nach dem Einspielen des Fixes schlägt er als XPASS fehl: Dann den Marker
entfernen.

## Ablauf 6 – Automationen (`test_e2e_automation`)

1. Zeitzone der Organisation `Europe/Berlin`.
2. Gruppe „Newsletter-Anmeldungen“ und Formular (`POST /api/forms`) mit Gruppe, Beziehung `supporter` und
   Einwilligungstext de/en.
3. Automation „Willkommen“ (Auslöser `contact_added_to_group`, Schritt `send_email`) wird aktiviert.
4. Öffentliches Formular `/f/{org}/{form_id}`:
   - Seite mit Honeypot-Feld
   - `POST` mit Zeitstempel-Token (Mindest-Ausfüllzeit)
   - Ein Nicht-Testempfänger bekommt dieselbe Antwort, aber keine Bestätigungsmail.
5. Worker verschickt die Bestätigungsmail. Vor der Bestätigung ist niemand eingeschrieben. `POST /c/…` bestätigt.
6. Worker-Runden:
   - `form_confirm_round` nimmt den Kontakt in die Gruppe auf
   - `detect_round` schreibt ihn ein
   - `advance_round` erzeugt die Willkommensmail („Willkommen Fan“)
7. Erneutes Absenden und weitere Runden: keine zweite Mail. Statistik: `enrolled 1`, `completed 1`, `emails_queued 1`.
   Formularstatistik: `confirmed 1`.
8. Pause:
   - Ein Kontakt, der während der Pause in die Gruppe kommt, wird nach dem Reaktivieren **nicht** nachgeholt.
   - Ein Kontakt, der danach dazukommt, bekommt die Mail.
9. Geburtstag (`trigger_type birthday`, `send_hour 0`):
   - Geburtsdatum = heute (Ortsdatum Berlin) → genau eine Mail
   - auch nach erzwungener zweiter Erkennung
   - Instanzschlüssel `birthday:{Jahr}`
10. Rekursionsschutz:
    - Automation A: Gruppe 1 → Gruppe 2
    - Automation B: Gruppe 2 → aus Gruppe 1 entfernen und wieder hinzufügen
    - Nach sechs Runden hat jeder genau einen Lauf, also je eine Mail A und B.
11. Protokoll: `automation.activate` ×5, `automation.pause`.

Hinweis fürs Frontend: Formulare ohne `relationship` erzeugen Kontakte ohne Beziehung. Eine reguläre (nicht Marketing-)
Willkommensmail scheitert dann mit `relationship_missing`. Die Oberfläche sollte das beim Verknüpfen von Formular und
regulärer Automation anzeigen.

## Ablauf 7 – Mandantentrennung (`test_e2e_cross_tenant`)

1. Organisation A legt an: Kontakt, Gruppe, Import, Segment, Kampagne, Veranstaltung (veröffentlicht), Automation, Formular,
   Nachricht (gesendet) und Anhang.
2. Organisation B bekommt für alle Lese-URLs `404`, ebenso für schreibende Aktionen auf A-Objekte (Import übernehmen,
   Gruppenmitglieder, Kampagnenprüfung, Veröffentlichen, Aktivieren, Abbrechen).
3. B kann keine A-IDs in eigene Objekte übernehmen:
   - Gruppe: `not_found 1`
   - Kampagne mit A-Segment: `422 segment_not_found`
4. Listen, Export und Protokoll von B sind leer bzw. ohne A-Daten.
5. Öffentliche Links von A (`/e`, `/u`, `/f`) mit B in der URL → `404`.
6. Ein Bounce zur Mail von A sperrt nur in A. B hat nie etwas an Resend gegeben.

## Nicht abgedeckt (braucht echte Infrastruktur)

- echter Versand über Resend, DKIM/SPF/DMARC, Domänenprüfung (`w_domains`)
- Postfach/IMAP-Abruf und Antworten (`w_mailbox`, braucht einen Mailserver)
- Öffnungs-/Klickverfolgung (`w_tracking`) und Betreiber-Hintergrundaufgaben (`w_admin`)
- echter clamd-Scanner (hier gemockt)
- Zeitzonenwechsel über Mitternacht/Sommerzeit bei Geburtstagen
- echte Wartezeiten (Erkennungsdrossel 20 s, Erinnerungsplanung 1/min, Kampagnen-Statistik 1/min): Die Tests setzen die
  Drosseln zurück, statt zu warten.
