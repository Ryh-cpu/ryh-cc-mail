# Migrationscenter

Umzug von E-Mails (IMAP → IMAP) und Kontakten aus Zoho Mail, Google Workspace/Gmail, Microsoft 365 oder einem beliebigen
IMAP-Server in RyhCC Mail. Vertrag: `api/fragments/migration.yaml`; Oberfläche: `docs/lovable/ccm4-migration.md`.

## Dateien

| Teil | Datei |
|---|---|
| Schema, Rechte, Claim-/Housekeeping-Funktionen, Kontaktfelder | `core/sql/160_migration.sql` |
| API | `core/ccm/r_migration.py` |
| Worker (Vorabprüfung, Kopieren, Aufräumen) | `core/ccm/w_migration.py` (`ROUNDS`) |
| IMAP, Anbieter-Voreinstellungen, Ordnerzuordnung, Dubletten-Schlüssel, SSRF-Prüfung | `core/ccm/migrate_imap.py` |
| vCard- und CSV-Voreinstellungen | `core/ccm/vcard.py` |
| Tests (IMAP-Attrappen im Speicher) | `core/tests/test_migration.py` |
| Gemeinsame Dateien | `docs/patches/migration-deploy.patch`, `migration-contact-fields.patch`, `migration-docs.patch` |

## Modell

- **Projekt** (`ccm.migration_projects`): eine Quelle (Anbieter, Host, Port, TLS-Art, Anmeldeart) mit Optionen
  (`exclude_spam`, `exclude_trash`, `gmail_all_mail`, `max_message_bytes` ≤ 50 MB).
- **Job** (`ccm.migration_jobs`): Quellkonto → Ziel-Postfach (`ccm.mailboxes`). Höchstens ein aktiver Job je Postfach.
  Zähler, Merkpunkt, Lease, Wiederholungen, verschlüsselte Zugangsdaten.
- **Ordner** (`ccm.migration_folders`): Plan aus der Vorabprüfung (Zielname, Auswahl, Ausschlussgrund) und Merkpunkt
  je Ordner (`uidvalidity`, `last_uid`, `inflight_uid`).
- **Dubletten** (`ccm.migration_dedupe`): nur HMAC-SHA256-Werte (Salz je Job) aus Message-ID + Größe + INTERNALDATE
  (ohne Message-ID: Hash der Kopfzeilen Date/Subject/Message-ID); keine Inhalte. 30 Tage nach Abschluss gelöscht.
- **Einzelfälle** (`ccm.migration_issues`): Ordner, UID, Größe, Grundcode – nie Betreff, Absender, Message-ID.

## Ablauf

1. `POST /api/migration/jobs` (oder Projekt + Job) → `draft`, Zugangsdaten verschlüsselt.
2. `POST …/preflight` → Worker (`preflight_round`) verbindet sich, listet Ordner mit STATUS (Anzahl) und Größen (bis
   20 000 Nachrichten je Ordner exakt, darüber hochgerechnet), plant die Zuordnung, schätzt Dauer (2 MB/s, Google-Tageslimit
   eingerechnet) und prüft das Kontingent des Ziel-Postfachs.
3. Ordner anpassen (`PATCH …/folders`; Nutzer-Änderungen bleiben bei erneuter Vorabprüfung erhalten).
4. `POST …/start` → `queued` (oder `target_pending_infrastructure`). `copy_round` holt sich per
   `ccm.migration_claim('copy', …)` (SKIP LOCKED, höchstens `CCM_MIGRATION_MAX_PER_ORG` gleichzeitig je Organisation) einen
   Job für eine Zeitscheibe (`CCM_MIGRATION_SLICE_SECONDS`, Standard 20 s) und kopiert Ordner für Ordner in UID-Blöcken
   (100): FETCH Größe/Flags/INTERNALDATE/Kopfzeilen → Dublettenprüfung → `BODY.PEEK[]` (Quelle bleibt ungelesen) →
   APPEND mit Flags (`\Seen \Answered \Flagged \Draft` + Schlüsselwörter) und Originaldatum → Merkpunkt je Nachricht.
5. Pause/Abbruch wirken nach der laufenden Nachricht. Abbruch lässt Kopiertes im Ziel und löscht die Zugangsdaten.
6. Abschluss: `completed` oder `completed_with_errors`; Bericht `GET …/report` (JSON/CSV).

### Ausfallsicherheit
- **Absturz mitten im Ordner:** Merkpunkt `last_uid` je Nachricht festgeschrieben; Fortsetzung danach.
- **APPEND gelungen, Festschreiben nicht:** `inflight_uid` wird vor dem APPEND gesetzt; bei Wiederaufnahme sucht der Worker
  die Message-ID im Zielordner (`SEARCH HEADER Message-ID`) und überspringt die Nachricht, wenn sie schon da ist.
- **UIDVALIDITY geändert:** Ordner wird von vorn gelesen; die Dublettenprüfung verhindert doppelte Kopien
  (`uidvalidity_resets` im Bericht).
- **Fehler:** wiederholbare (Verbindung, Zeitüberschreitung) → `queued` mit Backoff (1, 2, 5, 10, 20, 30, 60 Min.),
  nach 10 Versuchen `failed`; nicht wiederholbare (Anmeldung, Kontingent voll) → `paused` mit Grund in `last_error`.
- **Drosselung:** je Job höchstens `CCM_MIGRATION_MAX_MPS` Nachrichten/s und `CCM_MIGRATION_MAX_BPS` Bytes/s; Google:
  Tagesfenster 2,4 GB, danach `queued` mit `wait_reason = provider_daily_limit`.
- **Größe:** Nachrichten über `max_message_bytes` (Standard 50 MB) werden mit Grund `too_large` übersprungen;
  Anhänge sind Teil der Nachricht (keine eigene Behandlung).

### Ordnerzuordnung
Sonderordner nach RFC 6154 (`\Sent`, `\Drafts`, `\Trash`, `\Junk`, `\Archive`, `\All`), sonst nach Namen
(en/de/vi/fr/es/it/nl, u. a. „Gesendete Elemente“, „Gelöschte Elemente“, „Junk-E-Mail“, „Thư đã gửi“). Ziel: `INBOX`,
`Sent`, `Drafts`, `Trash`, `Junk`, `Archive` (Dovecot/Mailcow-Standard), übrige Ordner mit „/“ als Trenner, Namensteile
bereinigt. Gmail: Labels werden Ordner; `[Gmail]/Alle Nachrichten` zuletzt und global dedupliziert → nur Nachrichten ohne
anderes Label landen in `Archive` (Option `exclude`); `Starred`/`Important` (virtuell) und Chats ausgeschlossen. Microsoft:
Kalender, Kontakte, Aufgaben, Notizen, Journal, Synchronisierungsprobleme, Unterhaltungsverlauf ausgeschlossen.
Spam und Papierkorb standardmäßig ausgeschlossen (Option).

## Sicherheit

- **SSRF:** Host muss ein DNS-Name sein (keine IP-Literale), keine internen Endungen (`localhost`, `.internal`, `.local`,
  `.ts.net`, `.test`, `.example`, `.onion`, `.arpa`, …). Alle aufgelösten Adressen müssen öffentlich sein (gesperrt: privat, Loopback, Link-Local, CGNAT,
  Cloud-Metadaten, Multicast, ULA, Dokumentationsnetze, IPv4-in-IPv6/NAT64/6to4/Teredo-Einbettungen privater Adressen).
  Die Verbindung geht an die geprüfte IP (kein zweites DNS → kein Rebinding), TLS mit SNI und Hostnamenprüfung.
  Ports nur 993 (TLS) oder 143 (STARTTLS Pflicht; ohne STARTTLS Abbruch `starttls_unavailable`). Zertifikatsprüfung
  immer an; es gibt keine „unsicher“-Option. Zeitlimit je Operation `CCM_MIGRATION_TIMEOUT` (60 s).
- **Zugangsdaten:** AES-256-GCM (`security.seal`) mit eigenem Schlüssel `CCM_MIGRATION_KEY`, AAD = `ccm-migration:<job_id>`.
  `ccm_app` darf `cred_enc` schreiben, aber nicht lesen (Spaltenrechte); Antworten zeigen nur `has_credentials`.
  Gelöscht nach Abschluss/Abbruch und spätestens 7 Tage nach dem Setzen (`ccm.migration_housekeeping`, alle 10 Min.).
  Nie in Audit/Protokoll/Fehlertexten. Im Worker liegt das Klartext-Passwort nur während des Logins im Speicher
  (Python kann Strings nicht sicher überschreiben – „wo praktikabel“: Referenzen werden sofort verworfen).
- **Ziel:** Dovecot-Master-Benutzer (`<adresse>*<master>`), nur über das private Netz; das Master-Passwort hat nur der
  Worker. Fehlt die Konfiguration: Jobs warten in `target_pending_infrastructure`.
- **Mandanten:** RLS FORCE auf allen fünf Tabellen; Trigger prüft, dass Postfach und Projekt zur Organisation gehören;
  Worker-Funktionen SECURITY DEFINER mit `search_path = ''`.
- **Bericht:** keine Inhalte, Betreffe, Absender, Empfänger, Message-IDs; Adressen nur Quellkonto und Ziel-Postfach.
  CSV-Zellen gegen Formel-Injektion entschärft.

## Kontakte

- `POST /api/migration/contacts/imports` (multipart, `preset` = `vcard`, `google_csv`, `outlook_csv`, `zoho_csv`) wandelt
  die Datei in das Format des bestehenden CSV-Imports und legt eine Import-Vorschau an; Übernahme über den bestehenden
  `POST /api/contacts/imports/{id}/commit` (Zuordnung, Beziehung, Herkunftsnotiz, Kontingent).
- `POST /api/migration/contacts/import` (JSON `{contacts:[…]}` aus dem Browser-Parser oder rohe `.vcf`) importiert direkt
  und liefert `{created, updated, unchanged, skipped:[{index, reason}]}`; bestehende Kontakte werden nur ergänzt.
- vCard 2.1/3.0/4.0: Faltung, Quoted-Printable, Escapes, Zeichensätze (UTF-8/UTF-16/cp1252); bevorzugte E-Mail; N/FN;
  ORG; TITLE → Position; TEL; BDAY (ohne Jahr → übersprungen); CATEGORIES → Tags; NOTE/PHOTO werden verworfen.
  Werte bereinigt (Steuer-/Bidi-Zeichen, Formelanfänge `= + - @ |`).
- **Keine Marketing-Einwilligung** wird importiert oder angelegt – Marketing erst nach Double-Opt-in.
- Neue Kontaktfelder `position`, `department`, `phone` (160, optional, längen- und formatgeprüft); API-Anbindung per
  `docs/patches/migration-contact-fields.patch`.

## Außerhalb des Umfangs

- **Kalender, Aufgaben, Notizen** (CalDAV/EWS/Graph) – nicht übernommen; Empfehlung `.ics`-Export/-Import.
- Regeln/Filter, Signaturen, Abwesenheitsnotizen, Freigaben.
- **OAuth2** (Microsoft 365 Pflicht, Google optional): Schnittstelle vorbereitet (`auth_method = oauth2`,
  `migrate_imap.xoauth2`, `oauth_configured()` = false, `POST …/oauth/start` → 409 `oauth_not_configured`). Für die
  Anbindung nötig: App-Registrierung (Entra ID: `IMAP.AccessAsUser.All`, `offline_access`; Google: `https://mail.google.com/`),
  Redirect-Endpunkt, verschlüsselte Ablage von Refresh-Tokens im selben Feld `cred_enc`.
- Delta-Sync nach dem Umzug: ein neuer Job hat ein neues Dubletten-Salz und kennt die Hashes des alten Jobs nicht; ein
  zweiter Lauf in dasselbe Postfach würde bereits kopierte Nachrichten erneut anlegen. Nachlauf = späterer Ausbau
  (z. B. Ziel-Message-IDs vorab einlesen).

## Echt vs. Attrappe

| Teil | Stand |
|---|---|
| Schema, RLS, Rechte, Claim, Housekeeping | echt, gegen Postgres 17 getestet |
| API, Zustandsmaschine, Bericht, Kontakte-Import | echt, getestet |
| Kopier-Logik (Merkpunkte, Dubletten, UIDVALIDITY, Größe, Pause/Abbruch, Drosselung) | echt, getestet mit IMAP-Attrappen im Speicher |
| IMAP-Protokoll (`ImapConnection`, `imaplib`, Parser, mUTF-7, TLS/STARTTLS, Pinning) | echter Code, Parser mit Beispielantworten getestet; **nie gegen echte Server (Gmail, Exchange, Zoho, Dovecot) gelaufen** |
| DNS-Auflösung | echt (`getaddrinfo`), in Tests ersetzt |
| OAuth2 | nur Schnittstelle |

## Betrieb (Lars)

1. Patches einspielen: `git apply docs/patches/migration-deploy.patch`, `…/migration-contact-fields.patch`,
   `…/migration-docs.patch`.
2. `bash deploy/gen-env.sh` (ergänzt `CCM_MIGRATION_KEY`).
3. Wenn der Mailserver steht: in Dovecot einen Master-Benutzer anlegen (Mailcow: `dovecot-master` / `extra.conf`,
   `auth_master_user_separator = *`), IMAP vom Worker aus nur über das private Netz erreichbar.
   In `/opt/ryh-ccmail/.env`: `CCM_IMAP_HOST`, ggf. `CCM_IMAP_PORT`, `CCM_IMAP_MASTER_USER`; Passwort mit
   `bash deploy/set-secret.sh CCM_IMAP_MASTER_PASS`. Danach `up -d api worker`.
4. Ausgehender Verkehr des Workers zu Port 993/143 im Internet muss erlaubt sein.
5. Freischaltung je Organisation: Tarif mit `features.migration = true` (pilot) oder Override in `org_feature_overrides`.

| Variable | Container | Standard |
|---|---|---|
| `CCM_MIGRATION_KEY` | api, worker | – (leer = 503 `migration_key_missing`) |
| `CCM_IMAP_HOST`, `CCM_IMAP_MASTER_USER` | api, worker | – |
| `CCM_IMAP_PORT`, `CCM_IMAP_TLS_VERIFY` | worker | 993, 1 |
| `CCM_IMAP_MASTER_PASS`, `CCM_IMAP_MASTER_SEPARATOR` | worker | –, `*` |
| `CCM_MIGRATION_MAX_PER_ORG`, `CCM_MIGRATION_MAX_MPS`, `CCM_MIGRATION_MAX_BPS` | worker | 2, 20, 10 MB/s |
| `CCM_MIGRATION_SLICE_SECONDS`, `CCM_MIGRATION_TIMEOUT`, `CCM_MIGRATION_EST_BPS` | worker | 20, 60, 2 MB/s |
