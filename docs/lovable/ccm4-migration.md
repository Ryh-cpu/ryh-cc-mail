# RyhCC Mail – Auftrag CCM4: Migrationscenter (Postfach-Umzug und Kontakte-Import)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1–CCM3 und
CCM4 „Domains, Postfächer“ auf. **Die vorhandene Migrations-Oberfläche wird erweitert, nicht ersetzt** (Abschnitt 0.1).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/domains.yaml` (Postfächer – Ziel der Migration)
- `ryh-cc-mail/api/fragments/migration.yaml` (Vertrag dieses Auftrags)

---

## 0. Worum es geht

Kundinnen und Kunden ziehen von **Zoho Mail, Google Workspace/Gmail, Microsoft 365 oder einem beliebigen IMAP-Server** zu
RyhCC Mail um. Das Migrationscenter kopiert alle E-Mails samt Ordnern, Gelesen-/Markiert-Status und Originaldatum in ein
RyhCC-Postfach, ohne Dubletten, mit Pause/Fortsetzen/Abbruch und einem Abschlussbericht. Kontakte kommen über einen
eigenen Import (vCard oder CSV-Export von Google/Outlook/Zoho). **Kalender werden nicht übernommen** – das sagt die
Oberfläche offen (Abschnitt 7).

**Ehrlicher Zustand:**
- Das Kopieren ins Ziel braucht den Mailserver. Solange er fehlt, nimmt der Server Jobs an und meldet
  `status: "target_pending_infrastructure"` – sie starten von selbst, sobald alles bereit ist. Die Oberfläche zeigt das
  deutlich und **täuscht keinen Fortschritt vor**.
- **Microsoft 365** verlangt OAuth2 (Microsoft hat die Anmeldung per Passwort abgeschaltet). OAuth2 ist im Server
  vorbereitet, aber noch nicht angebunden: Der Server antwortet `409 oauth_not_configured`. Die Oberfläche zeigt für
  Microsoft einen klaren Hinweis „Noch nicht verfügbar – wir melden uns“ statt eines kaputten Assistenten.

Es gelten **alle Regeln aus CCM1–CCM4 unverändert**, insbesondere:
- **Du baust nur die Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Edge Functions, kein eigener Server-Code,
  keine Verbindung zu Google/Microsoft/Zoho aus dem Browser, keine IMAP-Versuche im Browser.
- Alle Aufrufe relativ (`/api/...`) über `src/lib/api.ts`, `credentials: "same-origin"`, `X-CCM-Request: 1` bei
  POST/PATCH/PUT/DELETE. Typen aus dem Vertrag erzeugen; Fehlendes in `docs/api-wuensche.md`.
- **Passwörter der Quelle werden nie gespeichert oder angezeigt** – nicht in Storage, nicht im Query-Cache, nicht in der
  URL, nicht in Logs/Analytics/Fehlermeldungen. Feld `type="password"`, `autocomplete="new-password"`; nach dem Absenden
  sofort leeren. Der Server liefert Passwörter nie zurück (nur `credentials.present`).
- Keine Beispieldaten. Mock-Adapter nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- Sichtbarkeit nach `me.permissions`: Migration nur mit `migration.manage` (owner, admin); Kontakte-Import mit
  `contacts.import`. Ist der Schalter aus, liefert der Server `403 feature_disabled` → Hinweisseite „Migration ist für Ihre
  Organisation nicht freigeschaltet“ (kein Fehler-Toast).

### 0.1 An die bestehende Oberfläche anpassen

Die vorhandene Ansicht arbeitet mit Jobs `{ id, provider, status, progress, messages, duplicates_skipped }` und legt sie mit
`{ provider, scope, source }` an. **Das bleibt so** – der Server liefert genau diese Felder (zusätzlich zu allen weiteren):
- `provider`: `zoho | google | microsoft | imap`, `progress`: Zahl 0–100, `messages`: kopierte Nachrichten,
  `duplicates_skipped`: übersprungene Dubletten.
- Anlegen: `POST /api/migration/jobs` mit `{ provider, scope: "mail", mailbox_id, source: { username, password?, host?, port?, security? } }`.
  **Neu und Pflicht: `mailbox_id`** (Ziel-Postfach). Für `scope: "calendar"` antwortet der Server
  `422 details.fields.scope = calendar_not_supported`, für `"contacts"` `use_contacts_import`.
- Listen `{ items, next_cursor }`; weitere Seiten über `?cursor=`.
- Der Browser-Parser für `.vcf` bleibt. Er schickt jetzt **JSON** an `POST /api/migration/contacts/import` (Abschnitt 6.1).

Alle weiteren Bildschirme unten (Vorabprüfung, Ordnerzuordnung, Fortschritt, Bericht) ergänzen die vorhandene Ansicht.

## 1. Sprachen

Alle neuen Texte in `en.json`, `de.json`, `vi.json` (gleiche Schlüssel). **Du füllst Englisch und Deutsch vollständig**
(Deutsch: Sie-Form, sachlich, kurz); `vi.json` bekommt die Schlüssel mit leeren Werten (Übersetzung folgt). Texte müssen
40 % länger ins Layout passen. Neue Schlüsselgruppen: `migration.*`, `migration.provider.*`, `migration.help.*`,
`migration.status.*`, `migration.wait.*`, `migration.error.*`, `migration.reason.*`, `migration.folder.*`,
`contactsImport.*`. Für **jeden** Code aus Abschnitt 8 einen Text anlegen; unbekannte Codes → allgemeiner Text plus Code
klein in grau. Zahlen, Größen (KB/MB/GB) und Zeiten mit `Intl` in der Sprache der Oberfläche; Dauer als „ca. 2 Std. 10 Min.“.

## 2. Routen und Navigation

Unter **„Mail & Domains“** neuer Punkt **„Umzug“** (nur mit `migration.manage`). Kontakte-Import zusätzlich als Knopf
„Aus anderem Dienst importieren“ in der Kontaktliste (mit `contacts.import`).

| Route | Inhalt |
|---|---|
| `/mail/migration` | Übersicht: Jobs (vorhandene Liste, erweitert) + Knopf „Neuer Umzug“ |
| `/mail/migration/new` | Assistent (Abschnitt 3) |
| `/mail/migration/jobs/:id` | Job-Detail: Fortschritt, Aktionen, Ordner, Bericht (Abschnitte 4–5) |
| `/contacts/import/migrate` | Kontakte-Import mit Voreinstellungen (Abschnitt 6) |

## 3. Assistent „Neuer Umzug“ (5 Schritte)

Schrittanzeige oben (Desktop: horizontal mit Namen; Telefon: „Schritt 2 von 5“ + Fortschrittsbalken). Zurück jederzeit
möglich; Eingaben bleiben erhalten (außer dem Passwort). Abbrechen fragt nach, wenn schon ein Job angelegt wurde, und
bietet „Entwurf behalten“ oder „Entwurf löschen“ (`DELETE /api/migration/jobs/{id}`).

**Schritt 1 – Quelle wählen.** Vier große Karten aus `GET /api/migration/sources`: Google Workspace / Gmail, Microsoft 365,
Zoho Mail, Anderer IMAP-Server. Darunter Ziel-Postfach wählen (Auswahl aus `GET /api/mail/mailboxes`, nur `status: active`;
zeigt Adresse und freien Speicher). Ist ein Postfach noch nicht eingerichtet (`sync_state ≠ synced`): Hinweis „Postfach wird
noch eingerichtet – der Umzug startet automatisch, sobald es bereit ist“.
Microsoft-Karte: Wenn `oauth_available = false`, Karte mit Kennzeichen „Bald verfügbar“, Klick zeigt Erklärung
(`migration.help.microsoft_oauth_required`), kein Weiter.

**Schritt 2 – Zugangsdaten.** Felder: E-Mail-Adresse des alten Kontos (`source.username`), App-Passwort
(`source.password`). Bei „Anderer IMAP-Server“ zusätzlich Server (Host), Port-Auswahl **nur** „993 (SSL)“ oder
„143 (STARTTLS)“ – **keine** Option „unverschlüsselt“ oder „Zertifikat ignorieren“. Bei Zoho Auswahl der Region aus
`hosts` (Standard `imap.zoho.com`; Kennzeichen „Zoho Workplace/Business: imappro…“).
Daneben (Desktop: rechte Spalte; Telefon: aufklappbar „So bekommen Sie ein App-Passwort“) die **anbieterspezifische Hilfe**
aus den `notes`-Codes, nummerierte Schritte:
- **Google:** 2-Schritt-Bestätigung muss an sein → Google-Konto → Sicherheit → App-Passwörter → Name „RyhCC Mail“ →
  16-stelliges Passwort kopieren. Hinweis: Workspace-Admins können App-Passwörter/IMAP sperren; Labels werden zu Ordnern;
  „Alle Nachrichten“ nur für Mails ohne Label; Google begrenzt das Herunterladen auf ca. 2,5 GB pro Tag – große Postfächer
  dauern mehrere Tage (der Umzug pausiert und setzt automatisch fort).
- **Zoho:** Einstellungen → Mail-Konten → IMAP-Zugriff aktivieren; bei aktivierter Zwei-Faktor-Anmeldung
  App-spezifisches Passwort unter „Sicherheit → App-Passwörter“; Region des Kontos wählen (.com, .eu, .in …).
- **Microsoft 365:** Hinweis, dass Microsoft nur noch OAuth2 erlaubt – folgt (siehe oben).
- **Anderer Server:** Serverdaten beim bisherigen Anbieter erfragen; bei Zwei-Faktor-Anmeldung App-Passwort verwenden.
Unten der Satz „Ihr Passwort wird verschlüsselt gespeichert, nur für diesen Umzug verwendet und spätestens nach 7 Tagen
oder direkt nach Abschluss gelöscht.“
„Weiter“ ruft `POST /api/migration/jobs` auf (Job `draft`). Fehler im Feld anzeigen: `host_blocked` („Dieser Server ist nicht
erreichbar oder nicht erlaubt“), `host_unresolvable`, `port_not_allowed`, `not_allowed_for_source_type`, `mailbox_busy`.
Danach sofort `POST …/preflight`.

**Schritt 3 – Vorabprüfung.** Ladeanzeige „Verbindung wird geprüft …“ und `GET /api/migration/jobs/{id}` alle 2–3 s, bis
`preflight_state` `ok` oder `failed`. Bei `failed`: Text zu `preflight_error` (z. B. `source_auth_failed` → „Anmeldung
abgelehnt – App-Passwort und IMAP-Zugriff prüfen“), Knopf „Zugangsdaten ändern“ (`PUT …/credentials`, dann erneut
`POST …/preflight`). Bei `ok` Kacheln aus `preflight`: Ordner, Nachrichten, Größe, ausgewählte Größe, **geschätzte Dauer**
(`estimate_seconds`), freier Speicher im Ziel (`target.free_bytes`, Ampel nach `target.fits`). `warnings` als Hinweiskästen:
`quota_insufficient` (rot, „Ordner abwählen oder Speicher erhöhen“), `messages_too_large` („N Nachrichten über 50 MB werden
übersprungen“), `provider_daily_limit`, `too_many_folders`.

**Schritt 4 – Ordnerzuordnung.** Tabelle aus `GET …/folders` (Desktop: Tabelle; Tablet: kompakte Tabelle; Telefon:
Karten-Liste): Haken „übernehmen“, Quellordner, Pfeil, Zielordner (bearbeitbar), Nachrichten, Größe. Sonderordner mit
Symbol (Posteingang, Gesendet, Entwürfe, Papierkorb, Spam, Archiv). Ausgeschlossene Ordner grau mit Grund
(`exclude_reason`): `not_selectable` und `non_mail_folder` (Kalender, Kontakte, Aufgaben) ohne Haken; `spam_excluded`,
`trash_excluded`, `all_mail_excluded`, `virtual_folder` mit Haken änderbar. Projekt-Optionen „Spam übernehmen“,
„Papierkorb übernehmen“, bei Google „Alle Nachrichten: nur ohne Label archivieren / weglassen“ (Änderung = `PATCH
/api/migration/projects/{project_id}` + erneute Vorabprüfung). Speichern per `PATCH …/folders` (nur geänderte Zeilen);
Fehler `target_name` `invalid` direkt am Feld. Summe der ausgewählten Größe live neben dem freien Speicher.

**Schritt 5 – Zusammenfassung und Start.** Quelle, Ziel, Ordnerzahl, Größe, Dauer, Hinweis „Sie können währenddessen
weiterarbeiten. E-Mails, die nach dem Start im alten Konto eingehen, werden nur übernommen, solange ihr Ordner noch nicht
fertig ist – stellen Sie den Empfang (MX) am besten vor dem Start oder direkt danach um.“ Knopf
„Umzug starten“ → `POST …/start`. Mögliche Antworten: `queued` → weiter zur Detailseite; `target_pending_infrastructure` →
Detailseite mit gelbem Band; `409` mit Code → Text und zurück zum passenden Schritt.

## 4. Fortschritt (Job-Detail)

Kopfzeile: Quelle → Ziel, Statuschip (`migration.status.*`), Aktionen nur aus `actions` (Pausieren, Fortsetzen,
Abbrechen, Löschen, Vorabprüfung). Abbrechen fragt nach: „Bereits kopierte E-Mails bleiben erhalten. Das gespeicherte
Passwort wird gelöscht.“ Während `status` aktiv ist, `GET …/progress` alle 3–5 s (bei verborgenem Tab pausieren).
- Großer Fortschrittsbalken `progress` (%), darunter Nachrichten `messages_done / messages_total`, Datenmenge, Ordner
  `folders_done / folders_total`, Geschwindigkeit (`bytes_per_second`), Restzeit (`eta_seconds`, sonst „wird berechnet“).
- Zähler-Kacheln: kopiert, Dubletten übersprungen (`duplicates_skipped`), übersprungen, Fehler.
- Ordnerliste mit Mini-Balken je Ordner (Telefon: einklappbar).
- Wartezustände als Band: `target_pending_infrastructure` („Ziel wird noch eingerichtet“), `queued` + `wait_reason`
  (`retry_backoff` „Verbindung unterbrochen – neuer Versuch um {next_attempt_at}“, `provider_daily_limit` „Tageslimit des
  Anbieters erreicht – geht morgen automatisch weiter“), `paused` + `last_error` (`credentials_required` mit Knopf
  „Passwort erneut eingeben“, `target_quota_exceeded` mit Hinweis auf Speicher), `cancelling` („wird angehalten …“).
- `failed`: `last_error` als Text, Knöpfe „Fortsetzen“ und „Zugangsdaten ändern“.
- Kennzeichen „Zugangsdaten gespeichert bis {expires_at}“ bzw. „gelöscht“.

## 5. Bericht

Ab `completed`, `completed_with_errors`, `cancelled`, `failed`: Abschnitt „Bericht“ aus `GET …/report` (JSON):
Summen, Ordnertabelle, Gründe-Übersicht (`issues_by_reason`, z. B. „12 × zu groß“, „3 × zum Löschen markiert“), Liste der
Einzelfälle (Ordner, UID, Größe, Grund; virtuell gescrollt, max. 5000, Hinweis bei `issues_truncated`). Knöpfe
„Als CSV herunterladen“ (`?format=csv`) und „Als JSON herunterladen“. Hinweistexte aus `notes`
(`no_message_content`: „Der Bericht enthält keine Inhalte, Betreffe oder Absender.“, `calendar_not_migrated`,
`contacts_separate_import` mit Link zu Abschnitt 6).

## 6. Kontakte-Import

Seite mit zwei Wegen und Auswahl der Herkunft (Karten: vCard-Datei, Google Kontakte CSV, Outlook/Microsoft 365 CSV,
Zoho CSV; je kurze Export-Anleitung).

### 6.1 vCard (.vcf) – vorhandener Browser-Parser
Der Browser liest die Datei wie bisher und zeigt eine Vorschau. Senden an `POST /api/migration/contacts/import` mit
`{ contacts: [{ email, first_name, last_name, organisation, title, phone, salutation }], relationship? }` (max. 5000).
Alternativ darf die rohe Datei mit `Content-Type: text/vcard` geschickt werden. Antwort
`{ created, updated, unchanged, skipped: [{ index, reason }] }` → Ergebniskarte mit vier Zahlen und aufklappbarer Liste der
übersprungenen Zeilen (Index → Name/Adresse aus der eigenen Vorschau, Grund `email_invalid`, `duplicate_in_file`,
`value_invalid`, `invalid`). Bestehende Kontakte werden nur ergänzt, nie überschrieben.

### 6.2 CSV von Google/Outlook/Zoho
`POST /api/migration/contacts/imports` (multipart: `file`, `preset`) → danach **dieselbe Zuordnungs- und
Bestätigungsansicht wie der bestehende CSV-Import** (CCM1) mit `suggested_mapping`, abschließend
`POST /api/contacts/imports/{id}/commit`. `stats` als Hinweis („3 weitere E-Mail-Adressen pro Kontakt wurden nicht
übernommen“, „2 Geburtstage ohne Jahr übersprungen“).

### 6.3 Einwilligung – Pflichttext
Über beiden Wegen fest: **„Importierte Kontakte erhalten keine Marketing-Einwilligung. Newsletter und Kampagnen erst nach
Bestätigung per Double-Opt-in.“** (`marketing_consent: "none_imported"`). Kein Kästchen „Einwilligung liegt vor“.

## 7. Was nicht umzieht (Hinweisseite/Abschnitt im Assistenten)

Kalender, Aufgaben, Notizen, Regeln/Filter, Signaturen, Abwesenheitsnotizen und freigegebene Postfächer anderer Personen
werden nicht übernommen. Kalender: Export als `.ics` beim alten Anbieter und Import in den eigenen Kalender. Kontakte:
Abschnitt 6.

## 8. Codes (Texte anlegen)

Status: `draft`, `queued`, `running`, `paused`, `target_pending_infrastructure`, `cancelling`, `cancelled`, `completed`,
`completed_with_errors`, `failed`. Vorabprüfung: `none`, `requested`, `running`, `ok`, `failed`.
Fehler (`error`): siehe Tabelle in `migration.yaml` (`feature_disabled`, `mailbox_busy`, `mailbox_unavailable`, `job_busy`,
`job_not_draft`, `job_not_active`, `job_not_paused`, `job_finished`, `preflight_required`, `credentials_required`,
`oauth_not_configured`, `no_folders_selected`, `quota_insufficient`, `migration_active`, `project_archived`,
`migration_key_missing`, `limit_reached`, `rate_limited`, `file_too_large`, `too_many_contacts`, `file_invalid`,
`csv_no_email_column`).
Feldcodes: `host_invalid`, `host_blocked`, `host_unresolvable`, `port_not_allowed`, `not_allowed_for_source_type`,
`unknown_mailbox`, `calendar_not_supported`, `use_contacts_import`, `required`, `invalid`.
Grundcodes: `source_unreachable`, `source_timeout`, `source_tls_failed`, `starttls_unavailable`, `source_auth_failed`,
`source_connection_lost`, `folder_unavailable`, `too_many_folders`, `target_unreachable`, `target_auth_failed`,
`target_connection_lost`, `target_quota_exceeded`, `target_rejected`, `target_rejected_too_large`, `too_large`,
`marked_deleted`, `vanished`, `mailbox_unavailable`.
Warte-Gründe (`wait_reason`): `retry_backoff`, `provider_daily_limit`, `target_pending_infrastructure`. Pause durch das System: Grund in `last_error` (`credentials_required`, `target_quota_exceeded`, …); Pause durch Nutzer: `last_error` leer.
Hinweise: `provider_daily_limit`, `messages_too_large`, `quota_insufficient`, `too_many_folders`.
Ordner: `not_selectable`, `non_mail_folder`, `virtual_folder`, `all_mail_excluded`, `spam_excluded`, `trash_excluded`.
Hilfe (`notes`): `imap_generic_ask_provider`, `app_password_if_2fa`, `zoho_enable_imap_access`, `zoho_app_password_with_2fa`,
`zoho_region_host`, `zoho_business_imappro`, `google_app_password_requires_2sv`, `google_workspace_admin_may_block`,
`google_labels_become_folders`, `google_all_mail_archive`, `google_daily_download_limit`, `microsoft_basic_auth_disabled`,
`microsoft_oauth_required`, `microsoft_non_mail_folders_skipped`.

## 9. Geräte und Barrierefreiheit

- **Desktop (≥ 1024 px):** Assistent zweispaltig (Formular | Hilfe), Ordnertabelle volle Breite, Detailseite mit Kacheln
  in einer Reihe.
- **Tablet (768–1023 px):** Hilfe unter dem Formular, Tabelle kompakt (Größe/Anzahl in einer Spalte), Kacheln 2×2.
- **Telefon (< 768 px):** einspaltig, Schritte als „x von 5“, Ordner als Karten mit Schalter, Aktionsknöpfe unten fixiert,
  Bericht-Einzelfälle als Liste; Downloads funktionieren auch hier.
- Tastatur vollständig bedienbar; Fortschritt mit `role="progressbar"` und `aria-valuenow`; Status-Änderungen über eine
  höfliche Live-Region (nicht bei jedem Abfrage-Tick, nur bei Statuswechsel); Farbe nie allein (Symbol + Text).

## 10. Abnahme

- Anlegen, Vorabprüfung, Ordner ändern, Start, Pause, Fortsetzen, Abbrechen, Bericht (JSON/CSV) gegen den Server geklickt.
- Microsoft zeigt „Bald verfügbar“, kein Absenden. Kalender-Auswahl führt zur Erklärung, nicht zu einem Fehler.
- Passwort taucht nirgends auf (Netzwerk-Antworten, Storage, Query-Cache, Konsole).
- Kontakte: JSON-Import zeigt den Bericht; CSV-Voreinstellungen landen in der bestehenden Zuordnung; Einwilligungstext sichtbar.
- `npm run i18n:check` grün; Ansicht bei 360 px, 768 px und 1280 px geprüft.
