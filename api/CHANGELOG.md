# API-Vertrag RyhCC Mail – Änderungen

Regeln: docs/API-VERTRAG.md. Version in `api/VERSION`; jede Version hat hier einen Abschnitt `## <version> – <datum>`.
Brechende Änderungen nur nach Abstimmung mit der Oberfläche (Lovable) und nur mit einer Zeile je Kennung aus
`node tools/apidiff.js` im Abschnitt der Version:

    - BREAKING (abgestimmt): `<kennung>` – Begründung, mit wem/wann abgestimmt

## 2.13.0 – 2026-12-16 (Inbetriebnahme: Rechtstexte öffentlich, OAuth-Umzug, Push, Land → MINOR)
- Öffentliche Rechtstexte ohne Anmeldung: `GET /api/public/legal`, `/api/public/legal/{doc_key}`, `…/pdf` (nur gültige
  Fassungen öffentlicher Dokumente; AVV, TOM, Pilotvereinbarung, Sonderbedingungen, Aufbewahrung nur mit Sitzung).
- Umzug mit OAuth2 (Google, Microsoft): `POST /api/migration/jobs/{job_id}/oauth/start` liefert `authorize_url`;
  `GET /api/migration/oauth/callback` (öffentlich) leitet auf `/migration?job=…&oauth=connected|denied|expired|account_mismatch|failed`.
- Organisationseinstellungen: `country` (ISO 3166-1 alpha-2).
- Betreiber: typisierte Supportliste (`AdminSupportTicketSummary`, `AdminSupportTicket`) und Rechtsstand einer Organisation
  (`LegalAdminOrg`).
- `POST /api/signup/verify`: Link-Format `{PUBLIC_URL}/signup/verify#<token>` dokumentiert.
- Web-Push: `sending = true`, sobald der Betreiber Push eingeschaltet hat (Inhalt ohne Mailinhalt: `{t, n, mb}`).

## 2.12.0 – 2026-12-16 (KI über OpenAI → MINOR)
- KI-Anbieter `openai` (Standard für neue Organisationen); Modelle je Anbieter in `models` der KI-Einstellungen
  (Betreiber pflegt sie), `model` ist dafür kein fester Aufzählungstyp mehr. Bestätigung der Auftragsverarbeitung je Anbieter
  (`dpa_version_current`). KI bleibt standardmäßig aus: Betreiberschalter, Freigabe je Organisation und je Funktion.

## 2.11.0 – 2026-12-16 (Einrichtung: eigener Name, Fortschritt → MINOR)
- `PUT /api/me/profile` (given_name, family_name): Name in RyhCC Mail und im Anmeldekonto.
- `GET /api/onboarding`: zusätzlich `personal` (Schritte name, signature) und `overall_completeness` (dauerhafte Anzeige
  „bisher xx % ausgefüllt“).

## 2.10.0 – 2026-12-15 (Eigenständige Anmeldung, Systemversand für Einladungen → MINOR)
- Anmeldung über die eigene RyhCC-Mail-Instanz (auth.ccmail.beryh.com) statt Ryh Identity; `/auth/login`, `/auth/callback`,
  `/auth/logout`, Sitzungen, Rollen und Rechte unverändert. MFA ist Pflicht (`CCM_REQUIRE_MFA=1`).
- `POST /api/org/invitations`: optionales Feld `language` (de|en|vi); Antwort und `…/renew` mit `system_delivery`
  ({mail, account, language}). `delivery: share_link` bleibt unverändert.

## 2.9.0 – 2026-12-15 (Tarifstruktur, Stripe-Zuordnung vorbereitet → MINOR)
- Tarife `free`, `essential`, `business`, `professional`, `enterprise` und `founding-partner` (individuell) mit Preisen als **Entwurf**
  (nicht freigegeben, nicht buchbar). `trial` erhält Business-Funktionen und 14 Tage Laufzeit. Zusatzleistungen hinterlegt.
- Neues Feld `included_quotas` (Postfächer, Domains, Marketing-E-Mails, Trial-Tage) in AdminPlan, AdminPlanInput und
  `GET /api/org/plan` → `plan`.
- Neu (nur Betreiber): `GET`/`PUT /api/admin/billing/stripe-refs` – optionale Zuordnung zu Stripe-Produkt-, Preis-, Kunden- und
  Abo-IDs. Keine Stripe-Anbindung (`integration_active: false`).

## 2.8.0 – 2026-12-15 (Recht und Vertragsmanagement: neue Operationen und Felder → MINOR)

Additiv (keine brechende Änderung laut `node tools/apidiff.js`); Version setzt die Zusammenführung.

- **Neu: Legal Center (Mandant)** `/api/legal/*`: `catalog` (ui_key terms/privacy/dpa/security/subprocessors/sending/ai,
  status released|not_released, version, released_at; Pflicht: terms, privacy, dpa), `history`, `documents` (+ `/{doc_key}`, `/pdf`),
  `status` (legal_ready), `acceptances` (click-wrap, append-only, signatory{name, role, email, authorised}),
  `subprocessors`, `contracts` (AVV mit Anlagen TOM und Unterauftragsverarbeitern, Pilotvereinbarung; `preview` ohne Speichern,
  `sign`, `pdf` mit SHA-256 im Fuß, ENTWURF bis zur Gegenzeichnung), `terms` (+ `/pdf`), `incidents` (nur freigegebene Hinweise),
  `operator-access`, `support-access` (GET/PUT).
- **Neu: Betroffenenrechte** `/api/privacy/*`: `requests` (Frist je Rechtsordnung, Ausführung über die bestehenden Kontakt-Endpunkte),
  `retention`, `consent-texts`, `consent-templates` (de/en/vi, versioniert), `consents` (manuelle Einwilligung mit strukturiertem
  Nachweis, Zweck marketing|tracking, „ohne DOI“), `consent-stats`.
- **Neu: Betreiber** `/api/admin/legal/*`: Dokumente (Import, Lebenszyklus draft→review→approved→published→in_force→superseded→archived,
  PDF), Rechtsstand je Organisation, Vertragsangaben (`contract-fields`), Verträge (Entwurf, Gegenzeichnung, Beendigung), individuelle
  Bedingungen (PDF ≤ 5 MB), Unterauftragsverarbeiter (versioniert, Listen), Vorfälle (72 h), DSR-Übersicht und Fristen.
- **Neue Fehlercodes** `legal_not_ready`, `document_not_released`, `document_immutable` (409).
  `POST /api/admin/orgs/{org_id}/sending-mode` (live) und `/marketing` (an) antworten zusätzlich 409 `legal_not_ready`, solange der
  Rechtsstand fehlt (bestehende Organisationen behalten ihren Modus).
- `GET /api/contacts/{contact_id}/data-export`: zusätzliche Bereiche (contact_extra, form_signups, automation_runs, event_invitations,
  poll_answers, tracking_events, tracking_opt_out, notes, segments, mail_lists, data_subject_requests).
- `GET /api/ai/data-processing`: zusätzlich `contract_status` ("unconfirmed"), `retention_confirmed`, `training_exclusion_confirmed`,
  `notice` {de, en}; bestehende Felder unverändert.

## 2.7.0 – 2026-12-15 (Betrieb: neue Operationen und Felder, öffentliche Statusschnittstelle → MINOR)

Betrieb, Datensicherung, Statusseite (Fragment `api/fragments/ops.yaml`, SQL 201). Nur additiv (`apidiff`: 0 brechend).
- **Neu (Betreiber):** `GET /api/admin/ops/system` (Dienste, Platte, Last, Zertifikat, Version, Datenbank, Worker),
  `GET /api/admin/ops/mailservers` (je Host; ohne Mailserver `status: not_configured`, keine erfundenen Werte),
  `GET /api/admin/ops/storage` und `…/storage/orgs/{org_id}` (Speicher je Organisation und je Postfach),
  `GET /api/admin/ops/mailboxes/{mailbox_id}` (Postfachdiagnose: Abgleich, Quota, letzte Zustellfehler nur mit Zeit,
  Empfängerdomain, SMTP-Code), `GET /api/admin/ops/backups` (letzter Erfolg, Dauer, Ziele nur als Art, letzter
  Wiederherstellungstest mit RTO/RPO).
- **Störungen/Wartungen als Erweiterung der Systemmeldungen:** `/api/admin/notices` kennt jetzt `kind`
  (notice|incident|maintenance), `status`, `components` (sending|mailboxes|webmail|api), `public`, `internal_notes`,
  Wartungsfenster, `resolved_at`, `updates` (Verlauf) und optional `security_incident_id` (Verweis auf den Rechtsstrang).
  Eingabe `update_message` legt zugleich einen öffentlichen Verlaufseintrag an. Neu: `POST /api/admin/notices/{id}/updates`
  (operator_admin, Pflichtgrund). Bestehende Aufrufe ohne die neuen Felder verhalten sich wie bisher (`kind: notice`).
- `GET /api/admin/domains/overview`: neues Feld `dns` je Zeile (SPF/DKIM/DMARC/MX, Prüfzeitpunkt, Quelle).
- **Neu (öffentlich):** `GET /api/public/status` – Gesamtzustand, Bereiche `sending`, `mailboxes`, `webmail`, `api`,
  öffentliche Störungen und Wartungen; `Cache-Control: public, max-age=30`, 60/min je IP. Speist die statische Statusseite.

## 2.6.0 – 2026-12-15 (Härtung: neue Operationen und Felder → MINOR)

Additiv, keine brechende Änderung (`node tools/apidiff.js git:944522b`). Fragment `api/fragments/hardening.yaml`.

- **Neu Betreiber:** `GET /api/admin/queues` (Warteschlangen je Strom, Mailserver-Status `not_configured`),
  `GET /api/admin/queues/dead-letter`, `POST /api/admin/queues/dead-letter/{stream}/{item_id}/requeue`,
  `GET /api/admin/delivery/stats` (Tagesreihe/Organisation/Domain/Strom inkl. `deferred`),
  `GET /api/admin/delivery/messages/{message_id}` (inhaltsfreies Zustellprotokoll, Empfänger nur als Domain),
  `GET /api/admin/reputation`, `POST /api/admin/reputation/{org_id}/marketing/pause|release`,
  `GET|POST /api/admin/security/blocks`, `POST /api/admin/security/blocks/{block_id}/release`, `GET /api/admin/security/events`.
- **Neu Mandant:** `GET /api/org/security/sending`, `POST /api/org/security/blocks/{block_id}/release`,
  `GET|PUT /api/org/marketing-rules`, `GET /api/messages/{message_id}/delivery-log`, `GET /api/me/login-history`.
- Additive Felder: `GET /api/me` → `session_mfa`, `identity_account_url`; `GET /api/admin/quality` → `by_stream`;
  `OrgSettings`/`OrgSettingsPatch` → `legal_phone`; Weiterleiten-Entwurf `skipped_attachments[].reason` →
  `file_type_blocked_by_policy`.
- Verhalten (neu, ohne Vertragsänderung): Kampagnenstart/-planung/-fortsetzung bei Reputationspause 403 `marketing_locked`
  (`details.reason = reputation_pause`); gesperrte Konten/Postfächer 403 `sending_locked` (`details.reason = account_blocked`)
  beim Einreihen, Kampagnenstart und Webmail-Versand; Organisationen mit `country = VN` ohne `legal_phone` → 422
  `send_blocked` (`legal_info_missing`); Kampagnenbetreff mit `[QC]`/`[AD]` und Frequenzgrenze je Empfänger nach
  `/api/org/marketing-rules`; im Tracking-Modus `aggregate` kein Öffnungspixel mehr; `/auth/callback` und ungültige
  Webhook-Signaturen werden begrenzt (429 `rate_limited`); mit `CCM_REQUIRE_MFA=1` Anmeldung ohne zweiten Faktor →
  `/login?error=mfa_required`.

## 2.5.0 – 2026-12-15 (neue Operationen Controlling, neues Feld → MINOR)

- **Neu: Controlling in der Betreiberkonsole** (`api/fragments/controlling.yaml`, 27 Operationen unter
  `/api/admin/controlling/*`): Verbrauch je Organisation und Monat (alle Betreiberrollen), Kosten- und Ergebnisrechnung
  (JSON und CSV), versionierte Einkaufspreise, Wechselkurse, Einstellungen/Schwellen, Verkaufspreise je Tarif/Zusatzpaket
  mit Freigabe, individuelle Vereinbarungen, Preisprofile, Anbieterrechnungen und Warnungen (nur `operator_admin`).
  Oberfläche: docs/lovable/ccm6-controlling.md. Keine Buchung, keine Zahlungsabwicklung.
- `GET /api/org/plan`: neues Feld `price` (additiv) – Preis des Tarifs bzw. der individuellen Vereinbarung, nur wenn vom
  Betreiber freigegeben, sonst `null`. Ganzzahlig in der kleinsten Einheit der Währung.
- `GET /api/admin/plans` (`AdminPlan`): Felder `visibility` und `bookable` (immer `false`) dokumentiert.
- Keine neuen Fehlercodes; genutzt werden `not_found`, `mfa_required`, `forbidden`, `invalid`, `confirm_mismatch`,
  `invalid_state`, `append_only`.

## 2.4.0 – 2026-12-15 (additiv → MINOR)

- **Neu: serverbestätigte Vorlagenkollektionen.** `GET /api/me` liefert `collection_grants`
  (`[{collection_key, org_id, can_use, server_confirmed: true}]`, nur aktive Organisation, nur nutzbare). Betreiber:
  `GET /api/admin/orgs/{org_id}/collections`, `PUT /api/admin/orgs/{org_id}/collections/{collection_key}` (operator_admin,
  Pflichtgrund, protokolliert). Für SheSlays ist `sheslays-collection` zugewiesen.
- **Neu: `accent_color`** (dritte Markenfarbe, optional, `null` entfernt) in `GET`/`PATCH /api/org/settings`.

## 2.3.0 – 2026-12-15 (neue Vertragsstruktur x-plan-gate → MINOR)

- **Neu: `x-plan-gate`** an 14 Operationen (A/B-Tests, Umfragen, Archiv, Präferenzcenter): maschinenlesbare Wirkung
  abgeschalteter Tarif-Funktionen (`deny` 403 `feature_disabled`, `not_found` 404, `blocker`, `field`). Vokabular in
  `x-annotations.plan_gate_features` / `plan_gate_effects`. Bitte für die Anzeige gesperrter Funktionen nutzen.
- `x-feature` jetzt korrekt an `PUT …/ab`, `POST …/ab/check`, `POST …/ab/start`, `POST …/polls`, `PUT …/archive`,
  `PUT /api/preference-center/settings` und den öffentlichen Seiten `/p`, `/pc`, `/archive` (bisher `none`).
- 403 `feature_disabled` an `POST …/ab/start` und `POST …/polls` dokumentiert (wurde bereits so geliefert).
- Verhalten: `GET /archive/{org_id}` antwortet bei abgeschaltetem Archiv jetzt 404 (wie dokumentiert) statt einer leeren
  Archivseite.
- Bündel: fehlende Antwort-Beschreibungen und Pfadparameter ergänzen beide Bündler nach denselben Regeln.
- Dokumentiert: 422 `not_shared` auch an `PUT`/`DELETE /api/mail/mailboxes/{id}/members/{user_id}` (wurde bereits geliefert).
- Verhalten an den Vertrag angeglichen: `GET /api/contacts/suggest` lehnt leeres oder überlanges `q` mit 422 ab (bisher
  lieferte leeres `q` beliebige Kontakte); `GET /brand/{org_id}/logo.png` ist wieder zwischenspeicherbar
  (`Cache-Control: public, max-age=3600` statt `no-store`).
- Testabdeckung: jede der 527 Operationen wird von mindestens einem Test aufgerufen und gegen den Vertrag geprüft.

## 2.2.0 – 2026-12-14 (Präzisierung; neue Felder am Kontakt → MINOR)

- BREAKING (abgestimmt): `response-enum-removed GET /api/campaigns-plus/features 200.tracking_mode=false` – Korrektur, kein echter Bruch: die bis 2.1.0 veröffentlichte gebündelte Datei enthielt durch einen YAML-1.1-Fehler des Bündlers `false` statt `"off"`; der Server lieferte immer `"off"`. Wer Typen aus der alten Datei erzeugt hat, bitte neu erzeugen.

Präzisierung des Vertrags nach der strengen Laufzeitprüfung (`CONTRACT_STRICT=1`): Der Vertrag beschreibt jetzt jede in
den Tests beobachtete Antwort. Das Verhalten der API ist unverändert. `apidiff` gegen 2.1.0 meldet nichts Brechendes.

Korrekturen (Vertrag an das tatsächliche Verhalten angeglichen):
- `collab.yaml`: doppelter Schlüssel `state` in `CollabListItem` entfernt. js-yaml brach daran ab, PyYAML nahm den
  zweiten Wert. Wirksam bleibt `type: string`; die Beschreibung nennt beide Bedeutungen.
- Antwortschemata ergänzt, wo bisher nur eine Beschreibung stand:
  - Kampagnen-Ausbau (`campaigns_plus.yaml`): Medien, Bausteine, dynamische Inhalte, A/B, Ortszeit, Folgeversand,
    Umfragen, Präferenzcenter, Archiv, Berichte (JSON, `text/csv`, `text/html`), Duplizieren, Test, HTML-Import.
  - Übernahme (`migration.yaml`): start, pause, resume, cancel → `MigrationJob`; Ordnerauswahl ändern → Ordnerliste.
  - Nachrichten-Extras (`msgextras.yaml`): Planung aufheben → `Message` + `recall`; Einladung entfernen → `Message`.
  - Webhook `/hooks/resend`: Anfrageformat und `stored`.
- Anfrage-Bodies ergänzt: für die Operationen des Kampagnen-Ausbaus, die JSON annehmen; `POST /api/media` als
  `multipart/form-data`.
- Fehlende Annotationen ergänzt: `x-permission`, `x-feature`, `x-gates` für 21 Operationen des Kampagnen-Ausbaus.
  Vokabular `x-annotations.features` um `migration` und `preference_center` erweitert.
- Fehlende, aber gelieferte Status ergänzt:
  - Webmail: 404 `folder_not_found`, 409 `mailbox_not_ready` / `special_folder` / `folder_exists` / `folder_not_empty` /
    `confirm_permanent` / `attachment_scan_pending` / `attachment_not_clean`, 413 `message_too_large`,
    422 `too_many_recipients` / `too_many_external_recipients`, 502 `mail_server_error` bzw. `mailcow_error`,
    503 `mail_infrastructure_pending`.
  - Übernahme: 403 `feature_disabled` an allen Operationen mit Tarif-Funktion `migration`, dazu 409 `job_*`,
    `credentials_required`, `oauth_not_configured`, `mailbox_unavailable`, `project_archived`, `migration_active`,
    429 `limit_reached` / `rate_limited`, 503 `migration_key_missing`.
  - Weitere Bereiche:
    - 409 `attachment_not_clean` beim Anhang-Download;
    - 403 `draft_not_shared` und 409 `draft_locked` bei `PATCH /api/messages/{id}`;
    - 413/415 beim Logo;
    - 403 `not_available_yet` an allen Operationen mit Schranke `inbox_enabled`;
    - 404 mit `text/html` bei `/p`, `/pc`, `/archive`.
- Kontakte (`Contact`, `ContactInput`):
  - Neue Felder `position`, `department`, `phone`, als Eingabe höchstens 120/120/40 Zeichen; für `phone` gilt ein Muster.
  - Antwort zusätzlich mit `custom` und `birthday`. Ändern nur über `PATCH /api/contacts/{id}/custom`; in
    `POST`/`PATCH /api/contacts` werden beide ignoriert.
  - `source` um `form` ergänzt.
  - CSV-Zuordnung auch für `position`, `department`, `phone`.
- Gelockerte oder präzisierte Schemata:
  - `PATCH /api/campaigns/{id}` verlangt `name` nicht mehr: neues gemeinsames Schema `CampaignsFields`.
  - Bearbeitungsstatus (`CollabStateInput`): `state` oder das Alias-Feld `status`.
  - `POST /api/migration/contacts/import`: ungültige Einträge erscheinen im Bericht unter `skipped`, statt die Anfrage
    abzulehnen (`MigrationContactsDirectItem`).
  - Nachrichtenoptionen `identity`: Platzhalter `MsgxIdentityUnavailable` (`available: false`).
  - `POST /api/messages/{id}/send` 202: `anyOf` statt `oneOf`. Beide Formen waren gleichzeitig gültig; Unterscheidung
    über `status = approval_pending`.
- Fehlercode-Katalog:
  - Alle 58 `TODO`-Texte durch deutsche und englische Texte ersetzt.
  - `dynamic_content_invalid`, `https_required`, `not_allowed_in_columns`, `required`, `too_long`,
    `two_or_three_required` und `url_invalid` sind keine eigenen Fehlerantworten. Sie erscheinen nur als Feldgrund in
    `details.fields` bei 422 `invalid`. Status deshalb 422 statt der Platzhalter-400.
  - `error` bleibt 400: Rückfall für sonstige HTTP-Fehler von Starlette.

## 2.1.0 – 2026-12-14

Erster versionierter Stand des Vertrags (vorher `2.0.0-pilot` ohne Versionsführung). Ab hier gelten die Regeln aus
docs/API-VERTRAG.md (additiv, Abkündigung mit zwei Releases Vorlauf, Bündel für Lovable).

Bereiche (288 Operationen, ein Bündel aus `api/openapi.yaml` + 13 Fragmenten):
- Kern (`openapi.yaml`): Anmeldung (OIDC), `/api/me`, Organisation wechseln, Kontakte, CSV-Import, Anhänge, Nachrichten
  (Entwurf, Prüfung, Vorschau, Versand, Empfänger), Posteingang, Organisation (Einstellungen, Logo, Mitglieder, Nutzung, Protokoll).
- `mailbox`: Ordner, Papierkorb, Suche, Signaturen, Vorlagen, Zähler.
- `contacts`: Gruppen, Einwilligungen (inkl. Double-Opt-in), Export, Auskunft/Löschung, Sperrliste.
- `campaigns`: Newsletter/Kampagnen, Zielgruppe, Test, Versand und Planung, Statistik, geplante Einzelnachrichten.
- `org`: Einstellungen, Rollen, Einladungen, Mitglieder, Änderungsanträge, Datenexport, RyhPay-Status.
- `admin`: Betreiberkonsole (Organisationen, Tarife, Limits, Freigaben, Domains, Qualität, Fehler, Protokoll).
- `segments`: Kontaktfelder, Feldwerte, Segmente.
- `automation`: Formulare (inkl. öffentlicher Formularseiten), Automationen, Läufe.
- `tracking`: Öffnungs-/Klickmessung (Einstellungen, Berichte, Widerspruch).
- `events`: Veranstaltungen, Einladungen, Rückmeldungen.
- `domains`: eigene Domains, Postfächer, Aliase, Verteiler (Mailcow).
- `ai`: KI-Assistenz (optional, standardmäßig aus).
- `public`: öffentliche Seiten (Abmeldung, Double-Opt-in, Veranstaltung, Klick/Pixel, Logo) und Webhook.
- `errors` (neu): Fehlercode-Katalog `ErrorCode` (106 Codes mit HTTP-Status, de/en) und `ErrorBody`.

Neu im Vertrag (additiv):
- Je Operation `x-permission`, `x-permission-conditional`, `x-feature`, `x-gates` (gegen den Code geprüft);
  Vokabular in `x-annotations` (openapi.yaml), allgemeine Fehlerantworten in `x-common-responses`.
- `OkResult`, Schemas für bisher nur beschriebene Antworten (Papierkorb/Wiederherstellen/Entwurf aus Vorlage → `Message`,
  Betreiber: Änderungsantrag entscheiden, DNS-Prüfung festhalten, Webhook), Medientypen der öffentlichen Seiten
  (text/html, text/calendar, image/gif, image/png, text/plain).
- Fehlende, aber gelieferte Antwort-Status ergänzt: 429 `limit_reached` (Kontakt anlegen, Import übernehmen, Anhang,
  Postfach ändern), 403 `external_forwarding_disabled` und 409 `address_taken` (Aliase, Verteiler), 404 (Postfach anlegen,
  Zielgruppen-Vorschau, alle `/api/ai/*` bei global abgeschalteter KI), 404/503 öffentliche Formularseite, 410 Double-Opt-in,
  422 Rückmeldung Veranstaltung.

Korrekturen (Vertrag an das tatsächliche Verhalten angeglichen, für die Oberfläche nicht brechend):
- `openapi.yaml` war kein gültiges YAML (Zusammenfassung mit `: ` in Zeile 268) – strenge Parser (js-yaml, PyYAML) brachen ab.
- `Me.permissions`: feste Aufzählung (nur Kernrechte) ersetzt durch Muster `bereich.recht` – der Server liefert längst auch
  campaigns.*, automation.*, events.*, ai.* usw.
- `null` zugelassen, wo der Server `null` liefert: `Message.recipients.resolved_count`, Vorschau `recipient`,
  `/api/org/usage` → `quality_7d.*_rate`.
- `PATCH /api/org/settings` `legal_website`: leerer Text (Wert entfernen) zulässig.
- `PATCH /api/contacts/{id}/custom`: `[]` zum Entfernen eines Mehrfachauswahl-Werts zulässig (wie beschrieben).
- Import-Zuordnung (`mapping`): auch `birthday` und `custom.<key>` (Kontaktfelder).
- Fragmente ohne eigene `security` (`public.yaml`): beim Bündeln bekommt jede ihrer Operationen ausdrücklich
  `security: []` – sonst hätten die öffentlichen Seiten im Bündel die Sitzungspflicht des Kerns geerbt.

Abweichungen gegenüber den Wünschen der Oberfläche (`/api/ext`-Vorschläge aus docs/lovable-stand/api-wuensche.md):
siehe Mapping-Dokument.
