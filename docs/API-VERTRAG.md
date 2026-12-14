# API-Vertrag RyhCC Mail – Regeln, Prüfungen, Übergabe an Lovable

Der Vertrag ist OpenAPI 3.1 (Schemas = JSON Schema 2020-12) und liegt in Teilen im Repository:

| Datei | Inhalt |
|---|---|
| `api/openapi.yaml` | Kern (Anmeldung, Nachrichten, Kontakte, Import, Anhänge, Posteingang, Organisation), Grundregeln, `x-common-responses`, `x-annotations` |
| `api/fragments/<bereich>.yaml` | je Strang ein Fragment (gleiche Regeln, Schemanamen mit Präfix des Strangs) |
| `api/fragments/errors.yaml` | Fehlercode-Katalog `ErrorCode` (Status, de/en) und `ErrorBody` |
| `api/VERSION` | Version des Vertrags (SemVer), maßgeblich für das Bündel |
| `api/CHANGELOG.md` | Änderungen je Version, Freigaben brechender Änderungen |

Lovable bekommt **nie** die Einzeldateien, sondern ein Bündel (eine Datei, siehe unten).

## 1. Regeln für Vertragsänderungen

**Standard: nur additiv.** Erlaubt ohne Abstimmung:
- neue Operationen, neue optionale Parameter, neue optionale Felder im Anfrage-Body,
- neue Felder in Antworten, neue Antwort-Status, neue Fehlercodes (im Katalog!),
- neue Enum-Werte in Antworten (die Oberfläche muss unbekannte Werte tolerieren und neutral anzeigen),
- Lockerungen (Pflichtfeld wird optional, Grenze wird größer, `null` zusätzlich erlaubt in Anfragen).

**Brechend** (Erkennung durch `tools/apidiff.js`, Kennungen in Klammern):
- Operation entfernt (`removed-operation`), Antwort-Status entfernt (`removed-status`), JSON-Antwort entfernt (`removed-response-body`),
- Antwort-Eigenschaft entfernt (`removed-response-property`) oder Typ geändert, auch `null` neu (`response-type-changed`),
- Enum-Wert entfernt – Anfrage oder Antwort (`request-enum-removed`, `response-enum-removed`),
- neue Pflicht-Eigenschaft im Anfrage-Body (`new-required-request-property`), Body neu Pflicht (`request-body-required`),
- neuer Pflicht-Parameter in Query/Header (`new-required-param`).

Brechende Änderungen nur, wenn
1. vorher abgekündigt: Operation bzw. Feld `deprecated: true` und `x-deprecated-since: <version>` – mindestens **zwei Releases**
   (zwei Versionsabschnitte im CHANGELOG) vor dem Entfernen, und
2. mit der Oberfläche abgestimmt und im Abschnitt der neuen Version in `api/CHANGELOG.md` je Kennung freigegeben:
   `- BREAKING (abgestimmt): \`<kennung aus apidiff>\` – Begründung, mit wem/wann`.

Korrekturen, bei denen der Vertrag nicht dem tatsächlichen Verhalten entsprach (Server liefert seit jeher `null`, weitere
Codes, mehr Rechte …), sind Angleichungen an die Wirklichkeit: im CHANGELOG unter „Korrekturen“ notieren; meldet `apidiff`
sie als brechend, wie oben freigeben.

**Versionen** (`api/VERSION`, SemVer):
- PATCH (2.1.x): nur Beschreibungen, Beispiele, Korrekturen ohne Wirkung auf Typen.
- MINOR (2.x.0): additive Änderungen, neue Bereiche/Fragmente, Abkündigungen.
- MAJOR (x.0.0): brechende Änderungen (nach Frist und Freigabe).
Jede Version bekommt einen CHANGELOG-Abschnitt `## <version> – <datum>`; das Bündel trägt die Version und den Commit.

**Pflichten je Operation** (geprüft): `x-permission`, `x-feature`, `x-gates` (Vokabular in `openapi.yaml` → `x-annotations`),
dokumentierte Status für alles, was nicht unter `x-common-responses` fällt (401 Sitzung, 403 `csrf`/`forbidden`, 404 bei
Pfad-Parametern, 413, 422 `invalid`), JSON-Antworten mit Schema, jeder ausgegebene Fehlercode im Katalog.

**Neue Fragmente** (Integratoren): Schemanamen mit Präfix des Strangs; gleiche Namen nur bei identischem Inhalt
(sonst bricht das Bündel ab). Querverweise auf Komponenten anderer Dateien als `#/components/...` – im Bündel liegt alles
in einem Dokument. Eigenes globales `security` im Fragment gilt nur für dessen Operationen.

## 2. Prüfungen

### Lokal (Node, ohne Python, ohne Server)
| Befehl | Zweck |
|---|---|
| `node tools/apibundle.js [--json] [--out datei]` | Bündel erzeugen (Standard `api/dist/ryhcc-mail-api.yaml`); bricht bei Kollisionen, doppelten Operationen, offenen `$ref`, YAML-Fehlern ab |
| `node tools/apidiff.js <grundlinie> [aktuell] [--out bericht.md]` | brechende Änderungen gegen Grundlinie (Bündeldatei, api-Verzeichnis oder `git:<ref>`), Exit 1 bei nicht freigegebenen |
| `node tools/bundlecompare.js a.yaml b.yaml` | zwei Bündel semantisch vergleichen (Python- vs. JS-Bündler; Regeln für beide in `tools/bundle-rules.json`), Exit 1 bei Unterschied |
| `node tools/apierrors.js --doc` | Tabelle unten aus `errors.yaml` neu schreiben (`--format`: errors.yaml neu formatieren) |

### Auf dem Testserver (Wegwerf-DB, keine Wirkung auf den Betrieb)
```
bash tools/servertest.sh <name> [pytest-args]                     # alle Tests + Vertragsbericht am Ende
CONTRACT_STRICT=1 bash tools/servertest.sh <name>                 # jede Vertragsabweichung lässt Tests scheitern
bash tools/apicheck.sh <name>                                     # Routen ↔ Vertrag (nach servertest, nutzt dessen Image)
```
`servertest.sh` kopiert `core/`, `api/` und `deploy/test.sh`; `deploy/test.sh` bindet `api/` schreibgeschützt unter `/spec`
ein (`API_DIR`, Standard `api/` neben dem Skript – beim Deploy also der Repo-Stand). Ohne `/spec` werden die Vertragstests
mit Hinweis übersprungen. Testabhängigkeiten (PyYAML, jsonschema) stehen fest in `core/requirements-test.txt` und sind wie
pytest im Image.

Die Tests in `core/tests/contract/`:
- **test_static** – Vertrag zusammenführbar; Routen ↔ Operationen; Fehlercode-Katalog vollständig (AST über `core/ccm`:
  `Fail`, `AIError`, `_jerr`, `{"error": …}`, `*STATUS`/`CODES`-Tabellen; `ccm.fail('…')` in `core/sql`) mit passendem
  Status; `x-permission`/`x-permission-conditional`/`x-feature`/`x-gates` je Operation gegen den Code (Aufrufgraph ab dem
  Endpunkt inkl. Hilfsfunktionen und aufgerufener SQL-Funktionen; `need()` in `if`/Schleifen/`except` oder nach
  `if …: return` gilt als bedingt). Was nur in SQL-Triggern geprüft wird: `x-enforced-in-db`.
- **test_permissions** – Stichprobe: jede Operation mit Recht wird mit einer Rolle ohne dieses Recht aufgerufen
  (Rollenmatrix live aus `ccm.role_permissions`), erwartet 403 `forbidden`; 2xx ist immer ein Fehler. Bericht mit Abdeckung
  je Recht. Betreiber: Mandant → 404, `operator_readonly` auf `operator_admin`-Operationen → 403.
- **test_static / x-plan-gate** – jede Operation, deren `x-feature` eine Funktion aus `x-annotations.plan_gate_features`
  enthält, beschreibt die Wirkung maschinenlesbar: `x-plan-gate: [{ feature, effect, status?, error? }]` mit `effect`
  `deny` (403 `feature_disabled`), `not_found` (404, öffentliche Seiten), `blocker` (Prüfergebnis meldet
  `feature_disabled`) oder `field` (nur Inhalt ändert sich). Für deny/not_found muss die Antwort dokumentiert sein.
- **test_plan_gates** (`core/tests/test_plan_gates.py`) – schaltet jede dieser Funktionen für eine Testorganisation
  tatsächlich ab (`ccm.org_feature_overrides`) und prüft die deklarierte Wirkung, die Gegenprobe bei eingeschalteter
  Funktion und dass eine andere Organisation unberührt bleibt. Ein neuer `x-plan-gate`-Eintrag ohne Aufruf dort lässt den
  Test scheitern.
- **test_runtime** (läuft zuletzt) – jede Anfrage/Antwort aller TestClients der Sitzung (Aufzeichnung über einen Hook in
  `conftest.py`, rein beobachtend) gegen den Vertrag: Operation dokumentiert, Status dokumentiert, Medientyp, JSON-Schema der
  Antwort, Fehlerkörper `ErrorBody` mit Code aus dem Katalog, angenommene JSON-Anfragen (2xx) gegen das Anfrageschema.

Standard: nur Bericht (Abschnitt „Vertragsprüfung (api/)“ am Ende der pytest-Ausgabe). `CONTRACT_STRICT=1`: Abweichungen
lassen den jeweiligen Test scheitern. `CONTRACT_COVERAGE=1`: jede Vertragsoperation muss mindestens einmal von einem Test
aufgerufen worden sein (nur für volle Läufe sinnvoll).

**Verpflichtend bei jedem Deploy (`deploy/deploy.sh`) und in der CI:** `CONTRACT_STRICT=1` + `CONTRACT_COVERAGE=1`; danach
`apidiff` gegen den zuletzt veröffentlichten Vertrag (keine unabgestimmten Brüche) und `bundlecompare` (Python- und
JS-Bündel identisch). Jede dieser Prüfungen bricht den Deploy vor Sicherung und Migration ab.

**Annotationen nachtragen** (neue Operationen): der statische Test schreibt Vorschläge als `CONTRACT-ANNOTATE {...}`-Zeilen;
`bash tools/servertest.sh x > log.txt; node tools/apiannotate.js log.txt` trägt sie ein (nur die vier Schlüssel; `--dry` zeigt
nur an). Danach prüfen, ob die Vorschläge fachlich stimmen. **Neue Fehlercodes**: `node tools/apierrors.js log.txt` ergänzt
`errors.yaml` (Texte `TODO` → de/en von Hand) und die Tabelle unten.

## 3. Übergabe an Lovable

1. `CONTRACT_STRICT=1 bash tools/servertest.sh release` grün.
2. `node tools/apidiff.js <zuletzt übergebenes Bündel>` – keine offenen brechenden Änderungen.
3. `api/VERSION` erhöhen, CHANGELOG-Abschnitt schreiben, committen (das Bündel trägt den Commit; `+dirty` = nicht committet,
   so nicht weitergeben).
4. `node tools/apibundle.js` → `api/dist/ryhcc-mail-api.yaml` (bzw. `--json`). Diese eine Datei bekommt Lovable
   (z. B. als `src/api/ryhcc-mail-api.yaml` für Typgenerierung), zusammen mit dem CHANGELOG-Abschnitt.
5. Das übergebene Bündel als Grundlinie für den nächsten Vergleich aufheben (z. B. Release-Anhang oder `git:<tag>`).

Für die Oberfläche maßgeblich im Bündel:
- Rechte: `x-permission` (Knopf nur zeigen, wenn `GET /api/me` → `permissions` das Recht enthält; Listen: alle nötig),
  `x-permission-conditional` (nur in bestimmten Fällen nötig, z. B. personalisierter Versand).
- Tarif und Schranken: `x-feature` (Tarif-Funktion), `x-gates` (z. B. `sending_mode`, `marketing_enabled`, `ai_consent`) –
  Zustand liefern die jeweiligen `…/features`-Endpunkte bzw. `GET /api/me` → `features`.
- Fehler: immer `ErrorBody`; Meldung anhand `ErrorCode` (Tabelle unten), nie Rohtext anzeigen; unbekannte Codes neutral.

## 4. Fehlercodes

<!-- ERRORCODES:BEGIN -->
| Code | HTTP | Bedeutung | Meaning |
|---|---|---|---|
| `account_disabled` | 403 | Konto gesperrt | Account disabled |
| `addon_active` | 409 | Zusatzpaket bereits aktiv | Add-on already active |
| `address_taken` | 409 | Adresse bereits vergeben | Address already taken |
| `ai_bad_output` | 502 | KI-Antwort unbrauchbar | AI returned unusable output |
| `ai_confirmation_required` | 403, 409 | Auftragsverarbeitung (KI) noch nicht bestätigt | AI data-processing terms not yet confirmed |
| `ai_disabled` | 403 | KI für die Organisation ausgeschaltet | AI disabled for the organisation |
| `ai_dpa_version_mismatch` | 409 | Bestätigte AV-Version veraltet | Confirmed DPA version is outdated |
| `ai_feature_not_allowed` | 403 | Diese KI-Funktion ist nicht freigegeben | This AI feature is not allowed |
| `ai_mail_content_not_allowed` | 403 | KI darf keine Mailinhalte verwenden | AI may not use mail content |
| `ai_not_in_plan` | 403 | KI nicht im Tarif | AI not included in plan |
| `ai_provider_busy` | 503 | KI-Anbieter ausgelastet, später erneut | AI provider busy, retry later |
| `ai_provider_error` | 502 | Fehler beim KI-Anbieter | AI provider error |
| `ai_provider_unavailable` | 503 | Kein KI-Anbieter verfügbar | No AI provider available |
| `ai_quota_exceeded` | 429 | KI-Kontingent des Monats erschöpft | Monthly AI quota exceeded |
| `ai_timeout` | 504 | KI-Anbieter antwortet nicht rechtzeitig | AI provider timed out |
| `already_cancelled` | 409 | Bereits abgebrochen | Already cancelled |
| `already_sent` | 409 | Bereits versendet bzw. gestartet | Already sent or started |
| `append_only` | 409 | Verlauf kann nur ergänzt, nicht geändert werden | Activity log is append-only |
| `approval_closed` | 409 | Freigabe bereits abgeschlossen (details.status) | Approval already closed (details.status) |
| `approval_not_pending` | 409 | Freigabe nicht mehr offen (details.status) | Approval no longer pending (details.status) |
| `approval_pending` | 409 | Freigabe steht noch aus | Approval still pending |
| `approval_required` | 409 | Freigabe erforderlich (details.rule) | Approval required (details.rule) |
| `approval_stale` | 409 | Freigabe veraltet – Inhalt seither geändert | Approval stale – content changed since |
| `attachment_in_use` | 409 | Anhang wird noch verwendet | Attachment still in use |
| `attachment_not_clean` | 409 | Anhang nicht (oder noch nicht) als sauber geprüft | Attachment not (yet) scanned clean |
| `attachment_scan_pending` | 409 | Virenprüfung des Anhangs läuft noch | Attachment virus scan still pending |
| `attachments_unavailable` | 503 | Anhänge zurzeit nicht verfügbar (Virenprüfung) | Attachments unavailable (virus scanner) |
| `automation_active` | 409 | Automation aktiv – erst pausieren | Automation is active – pause it first |
| `confirm_mismatch` | 409 | Bestätigung passt nicht zu den offenen Warnungen | Confirmation does not match open warnings |
| `confirm_permanent` | 409 | Endgültiges Löschen muss bestätigt werden (permanent=true) | Permanent deletion must be confirmed (permanent=true) |
| `conflict` | 409 | Konflikt mit vorhandenen Daten (Eindeutigkeit) | Conflict with existing data (uniqueness) |
| `consent_already_granted` | 409 | Einwilligung liegt bereits vor | Consent already granted |
| `contact_exists` | 409 | Kontakt mit dieser Adresse existiert | Contact with this address exists |
| `credentials_required` | 409 | Zugangsdaten fehlen oder sind ungültig – bitte erneut eingeben | Credentials missing or invalid – please re-enter |
| `csrf` | 403 | Schreibender Aufruf ohne X-CCM-Request: 1 oder fremde Herkunft | Write call without X-CCM-Request: 1 or foreign origin |
| `csv_invalid` | 422 | CSV-Datei nicht lesbar | CSV file unreadable |
| `csv_no_email_column` | 422 | CSV ohne E-Mail-Spalte | CSV has no e-mail column |
| `csv_too_many_rows` | 422 | CSV hat zu viele Zeilen | CSV has too many rows |
| `cursor_expired` | 409 | Blättermarke veraltet (Ordner geändert) – Liste neu laden | Cursor expired (folder changed) – reload list |
| `custom_invalid` | 422 | Wert eines Kontaktfelds ungültig | Custom field value invalid |
| `document_immutable` | 409 | Dokument/Vertrag ab Veröffentlichung bzw. Unterschrift unveränderlich (details.status) | Document/contract immutable once published or signed (details.status) |
| `document_not_released` | 409 | Dokumentversion nicht veröffentlicht – Annahme/Vertrag nicht möglich (details.missing) | Document version not released – acceptance/contract not possible (details.missing) |
| `domain_blocked` | 422 | Domain nicht zulässig | Domain not allowed |
| `domain_exists` | 409 | Domain bereits angelegt | Domain already exists |
| `domain_in_use` | 409 | Domain wird noch verwendet | Domain still in use |
| `domain_not_verified` | 409 | Domain noch nicht bestätigt | Domain not verified yet |
| `domain_taken` | 409 | Domain gehört einer anderen Organisation | Domain belongs to another organisation |
| `draft_locked` | 409 | Entwurf wird gerade von jemand anderem bearbeitet (details.lock) | Draft is locked by someone else (details.lock) |
| `draft_not_shared` | 403 | Entwurf ist nicht geteilt | Draft is not shared |
| `dynamic_content_invalid` | 400, 422 | Feldgrund bei invalid (details.fields): dynamischer Inhalt ungültig | Field reason for invalid (details.fields): dynamic content invalid |
| `edit_window_closed` | 409 | Bearbeitungszeitraum abgelaufen | Edit window closed |
| `error` | 400 | Allgemeiner Fehler (Protokollfehler, unerwarteter Status) | Generic error (protocol error, unexpected status) |
| `external_forwarding_disabled` | 403 | Weiterleitung an externe Adressen nicht erlaubt | Forwarding to external addresses disabled |
| `feature_disabled` | 403 | Funktion im Tarif nicht freigeschaltet | Feature not enabled in plan |
| `feature_unavailable` | 403 | Funktion im Tarif nicht verfügbar (details.feature) | Feature not available in plan (details.feature) |
| `field_exists` | 409 | Feld existiert bereits | Field already exists |
| `field_in_use` | 409 | Feld wird noch verwendet | Field still in use |
| `field_in_use_by_segments` | 409 | Feld wird von Segmenten verwendet | Field used by segments |
| `field_limit_reached` | 409 | Höchstzahl an Kontaktfeldern erreicht | Custom field limit reached |
| `file_invalid` | 422 | Datei nicht lesbar (details.reason) | File unreadable (details.reason) |
| `file_too_large` | 413 | Datei zu groß | File too large |
| `file_type_blocked_by_policy` | 415 | Dateityp durch Richtlinie der Organisation gesperrt | File type blocked by organisation policy |
| `file_type_not_allowed` | 415 | Dateityp nicht erlaubt | File type not allowed |
| `folder_exists` | 409 | Ordner existiert bereits | Folder already exists |
| `folder_not_empty` | 409 | Ordner ist nicht leer (details.messages) | Folder is not empty (details.messages) |
| `folder_not_found` | 404 | Ordner nicht gefunden | Folder not found |
| `forbidden` | 403 | Recht fehlt | Missing permission |
| `group_exists` | 409 | Gruppe existiert bereits | Group already exists |
| `https_required` | 400, 422 | Feldgrund bei invalid (details.fields): Adresse muss mit https:// beginnen | Field reason for invalid (details.fields): URL must use https:// |
| `idempotency_key_reused` | 409 | Idempotency-Key bereits für andere Aktion verwendet | Idempotency key reused for another action |
| `import_already_committed` | 409 | Import bereits übernommen oder verworfen | Import already committed or discarded |
| `in_use` | 409 | Wird noch verwendet | Still in use |
| `invalid` | 400, 422 | Eingabe ungültig (details.fields: Feld → Grund) | Invalid input (details.fields: field → reason) |
| `invalid_signature` | 401 | Webhook-Signatur ungültig | Invalid webhook signature |
| `invalid_state` | 409 | Aktion im aktuellen Zustand nicht möglich | Action not possible in current state |
| `invite_email_mismatch` | 403 | Einladung gilt für eine andere Adresse | Invitation is for a different address |
| `invite_email_unverified` | 403 | E-Mail-Adresse beim Anmeldedienst nicht bestätigt | E-mail not verified at identity provider |
| `invite_exists` | 409 | Offene Einladung existiert bereits | Open invitation already exists |
| `invite_expired` | 410 | Einladung abgelaufen | Invitation expired |
| `invite_invalid` | 410 | Einladung ungültig | Invitation invalid |
| `invite_not_open` | 409 | Einladung nicht mehr offen | Invitation no longer open |
| `invite_org_mismatch` | 403 | Einladung gehört zu einer anderen Organisation | Invitation belongs to another organisation |
| `invite_used` | 410 | Einladung bereits verwendet | Invitation already used |
| `job_busy` | 409 | Auftrag wird gerade bearbeitet | Job is busy |
| `job_finished` | 409 | Auftrag bereits beendet | Job already finished |
| `job_not_active` | 409 | Auftrag läuft nicht (details.status) | Job not running (details.status) |
| `job_not_draft` | 409 | Auftrag ist kein Entwurf mehr (details.status) | Job is no longer a draft (details.status) |
| `job_not_paused` | 409 | Auftrag ist nicht pausiert (details.status) | Job is not paused (details.status) |
| `last_owner` | 409 | Letzte Eigentümerrolle kann nicht entfernt werden | Cannot remove the last owner |
| `legal_hold` | 409 | Aufbewahrungssperre (Legal Hold) aktiv – Löschen nicht möglich | Legal hold active – deletion not possible |
| `legal_not_ready` | 409 | Rechtliche Voraussetzungen fehlen (Annahmen, AVV gegengezeichnet; details.missing) | Legal prerequisites missing (acceptances, countersigned DPA; details.missing) |
| `limit_reached` | 409, 429 | Limit oder Kontingent erreicht (details: Art, Grenze) | Limit or quota reached (details: kind, limit) |
| `link_expired` | 403 | Link abgelaufen oder ungültig | Link expired or invalid |
| `mail_infrastructure_pending` | 503 | Mailserver für die Organisation noch nicht eingerichtet | Mail infrastructure not set up yet |
| `mail_server_error` | 502 | Fehler beim Mailserver (details.code) | Mail server error (details.code) |
| `mailbox_busy` | 409 | Postfach ist gerade belegt, später erneut | Mailbox busy, retry later |
| `mailbox_deleting` | 409 | Postfach wird gerade gelöscht | Mailbox is being deleted |
| `mailbox_not_ready` | 409 | Postfach noch nicht bereit | Mailbox not ready |
| `mailbox_unavailable` | 409 | Postfach nicht verfügbar (nicht aktiv) | Mailbox unavailable (not active) |
| `mailcow_error` | 502 | Fehler beim Mailserver (Mailcow) | Mail server (Mailcow) error |
| `marketing_locked` | 403 | Marketing für die Organisation nicht freigeschaltet | Marketing not enabled for the organisation |
| `media_in_use` | 409 | Medium wird noch verwendet (details.usage) | Media still in use (details.usage) |
| `message_in_progress` | 409 | Nachricht wird gerade versendet | Message is being sent |
| `message_too_large` | 413 | Nachricht zu groß | Message too large |
| `mfa_required` | 403 | Betreiberkonsole verlangt Anmeldung mit MFA | Operator console requires MFA sign-in |
| `migration_active` | 409 | Eine Übernahme läuft noch | A migration is still active |
| `migration_key_missing` | 503 | Schlüssel für Zugangsdaten nicht konfiguriert | Credential encryption key not configured |
| `no_folders_selected` | 409 | Keine Ordner ausgewählt | No folders selected |
| `no_membership` | 403 | Keine Mitgliedschaft in dieser Organisation | No membership in this organisation |
| `not_a_draft` | 409 | Kein Entwurf mehr | Not a draft anymore |
| `not_allowed_in_columns` | 400, 422 | Feldgrund bei invalid (details.fields): Baustein in Spalten nicht erlaubt | Field reason for invalid (details.fields): block not allowed in columns |
| `not_available_yet` | 403 | Funktion (noch) nicht verfügbar, z. B. Posteingang | Feature not available yet, e.g. inbox |
| `not_found` | 404, 405 | Nicht gefunden (auch fremde Daten) | Not found (also other tenants' data) |
| `not_in_trash` | 409 | Nicht im Papierkorb | Not in trash |
| `not_queued` | 409 | Nachricht ist nicht eingeplant | Message is not queued |
| `not_restorable` | 409 | Nicht wiederherstellbar | Not restorable |
| `not_sent` | 409 | Noch nicht versendet | Not sent yet |
| `not_shared` | 422 | Postfach ist nicht geteilt | Mailbox is not shared |
| `oauth_not_configured` | 409 | OAuth-Anmeldung für diesen Anbieter nicht eingerichtet | OAuth not configured for this provider |
| `option_in_use` | 409 | Auswahlwert wird von Kontakten verwendet | Option value used by contacts |
| `org_ended` | 409 | Organisation beendet | Organisation ended |
| `org_paused` | 403 | Organisation pausiert | Organisation paused |
| `origin_not_allowed` | 403 | Herkunft für dieses Formular nicht erlaubt | Origin not allowed for this form |
| `owner_not_permitted` | 422 | Verantwortliche Person hat das nötige Recht nicht | Responsible user lacks the required permission |
| `pending_infrastructure` | 503 | Mailserver noch nicht angebunden | Mail server not connected yet |
| `preflight_required` | 409 | Erst Vorprüfung durchführen | Preflight check required first |
| `project_archived` | 409 | Projekt ist archiviert | Project is archived |
| `purpose_mismatch` | 422 | Domain für diesen Zweck nicht vorgesehen | Domain not intended for this purpose |
| `quota_insufficient` | 409 | Speicherplatz reicht nicht (details: benötigt/verfügbar) | Insufficient storage quota (details: required/available) |
| `rate_limited` | 429 | Zu viele Anfragen, später erneut | Too many requests, retry later |
| `registration_closed` | 403 | Registrierung geschlossen | Registration closed |
| `request_closed` | 409 | Anfrage bereits entschieden | Request already decided |
| `request_exists` | 409 | Offene Anfrage existiert bereits | Open request already exists |
| `required` | 400, 422 | Feldgrund bei invalid (details.fields): Pflichtangabe fehlt | Field reason for invalid (details.fields): required |
| `requires_double_opt_in` | 409 | Einwilligung verlangt Double-Opt-in | Consent requires double opt-in |
| `role_in_use` | 409 | Rolle ist noch Mitgliedern zugewiesen (details.members) | Role still assigned to members (details.members) |
| `segment_exists` | 409 | Segment existiert bereits | Segment already exists |
| `segment_in_use` | 409 | Segment wird noch verwendet | Segment still in use |
| `segment_timeout` | 422 | Segment zu aufwendig (Zeitlimit) | Segment too expensive (time limit) |
| `send_blocked` | 422 | Versand blockiert (details.blockers) | Sending blocked (details.blockers) |
| `sender_unverified` | 409 | Absender noch nicht bestätigt | Sender not verified |
| `sending_locked` | 403 | Versand für die Organisation gesperrt | Sending locked for the organisation |
| `signup_invalid` | 410 | Registrierungslink ungültig oder abgelaufen | Sign-up link invalid or expired |
| `slug_taken` | 409 | Kennung bereits vergeben | Identifier already taken |
| `special_folder` | 409 | Systemordner kann nicht geändert oder gelöscht werden | Special folder cannot be changed or deleted |
| `stats_timeout` | 503 | Statistik zu aufwendig, später erneut | Statistics timed out, retry later |
| `suppressed` | 409 | Adresse gesperrt (Sperrliste) | Address suppressed |
| `suppression_not_removable` | 409 | Sperre kann nicht aufgehoben werden (Bounce/Beschwerde) | Suppression cannot be removed (bounce/complaint) |
| `system_role_immutable` | 409 | Systemrolle kann nicht geändert werden | System role cannot be changed |
| `tag_exists` | 409 | Schlagwort existiert bereits | Tag already exists |
| `token_invalid` | 422 | Formular-Token ungültig oder abgelaufen | Form token invalid or expired |
| `too_large` | 413 | Anfrage zu groß | Request too large |
| `too_late` | 409 | Zu spät – bereits in Bearbeitung oder versendet (details.state) | Too late – already processing or sent (details.state) |
| `too_long` | 400, 422 | Feldgrund bei invalid (details.fields): zu lang | Field reason for invalid (details.fields): too long |
| `too_many_contacts` | 422 | Zu viele Kontakte (details.max) | Too many contacts (details.max) |
| `too_many_external_recipients` | 422 | Zu viele externe Empfänger (details.limit) | Too many external recipients (details.limit) |
| `too_many_folders` | 409 | Zu viele Ordner | Too many folders |
| `too_many_recipients` | 422 | Zu viele Empfänger (details.limit) | Too many recipients (details.limit) |
| `too_many_signatures` | 409 | Zu viele Signaturen | Too many signatures |
| `too_recent` | 409 | Zu kurz nach der letzten Aktion | Too soon after the last action |
| `two_or_three_required` | 400, 422 | Feldgrund bei invalid (details.fields): zwei oder drei Spalten nötig | Field reason for invalid (details.fields): two or three columns required |
| `unauthenticated` | 401 | Nicht angemeldet | Not signed in |
| `unavailable` | 503 | Vorübergehend nicht verfügbar | Temporarily unavailable |
| `unsubscribe_unavailable` | 503 | Abmeldelinks nicht konfiguriert – Versand nicht möglich | Unsubscribe links not configured – cannot send |
| `unsupported_media_type` | 415 | Medientyp nicht unterstützt | Unsupported media type |
| `url_invalid` | 400, 422 | Feldgrund bei invalid (details.fields): Adresse ungültig | Field reason for invalid (details.fields): URL invalid |
| `version_conflict` | 409 | Zwischenzeitlich geändert (Version veraltet) | Changed meanwhile (stale version) |
<!-- ERRORCODES:END -->
