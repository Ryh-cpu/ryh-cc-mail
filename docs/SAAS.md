# SaaS-Organisationsebene

Stand: Migration `core/sql/170_saas.sql`, API `core/ccm/r_saas.py`, Worker `core/ccm/w_saas.py`, Tests `core/tests/test_saas.py`,
Vertrag `api/fragments/saas.yaml`, Lovable-Auftrag `docs/lovable/ccm5-saas.md`.

RyhCC Mail ist ein mandantenfähiges SaaS. Pilotkunde ist SheSlays. Dieser Strang ergänzt, was eine Organisation über den Versand
hinaus braucht: Registrierung, Onboarding, Rollen, Richtlinien, Abrechnungsvorbereitung, Support und Betreiber-Übersichten.

## 1. Tarif-Berechtigung und Schranken sind zwei verschiedene Dinge

| Ebene | Quelle | Bedeutung | Wer ändert |
|---|---|---|---|
| **Tarif** (`entitled`) | `ccm.org_feature` = Override (`org_feature_overrides`) sonst `plans.features` | „Produktfunktion ist im Tarif enthalten“ | Betreiber (Tarif, Override) |
| **Versand** | `orgs.sending_mode` locked → internal_only → live, `org_limits.paused_reason` | darf überhaupt extern gesendet werden | Betreiber (mit AVV + Freigabe) |
| **Marketing** | `orgs.marketing_enabled` + Einwilligung je Empfänger + Sperrliste | Newsletter/Kampagnen | Betreiber-Freigabe; Einwilligung je Kontakt |
| **KI** | `CCM_AI_ENABLED` (Betreiber) + Anbieter-Schlüssel + Inhaber-Freigabe mit AVV-Version (`ai_settings`) + Schalter je KI-Funktion | KI-Hilfen | Betreiber + Inhaber |
| **Tracking** | `tracking_settings.mode` (Standard off) + Rechtsgrundlage für empfängerbezogen + Opt-in je Kampagne | Öffnungs-/Klickzählung | Inhaber/admin + je Kampagne |
| **Mail-Infrastruktur** | `MAILCOW_API_URL/KEY` | Postfächer, Webmail, Delegation, Migration | Betrieb |

Der Pilot-Tarif enthält ab 170 **alle entwickelten Produktfunktionen** (`ai`, `tracking`, `ab_tests`, `polls`,
`preference_center`, `archive`, `migration`, `collab`, `webmail`, `mailboxes`, `delegation`, `retention`, `support` …). Bestehende
Schlüssel werden ergänzt/überschrieben, keiner entfernt. Das ändert an den Schranken **nichts**: KI bleibt aus, solange der Betreiber
sie nicht einschaltet und der Inhaber nicht zustimmt; Tracking bleibt `off`, bis die Organisation es mit Rechtsgrundlage einschaltet
und je Kampagne aktiviert (`ccm.tracking_job_mode` prüft alle drei Bedingungen weiterhin). Tests:
`test_features_gates_block_despite_entitlement`.

`GET /api/features` liefert je Schlüssel `{entitled, enabled, blocked_by[], notes[]}` mit Codes `plan`, `org_paused`,
`sending_locked`, `internal_only`, `marketing_not_approved`, `mail_infrastructure_pending`, `inbox_not_enabled`,
`attachments_unavailable`, `ai_global_off`, `ai_provider_missing`, `ai_org_consent_missing`, `tracking_org_off`,
`tracking_legal_basis_missing`. Pseudo-Schlüssel `external_sending` und `marketing`. Die Antwort ist eine Erklärung für die
Oberfläche – geprüft wird weiter an jeder Stelle im Kern (Versand, KI, Tracking), nie anhand dieser Antwort.

Neuer Tarif `trial` (für Registrierungen): Kernfunktionen, ohne KI/Tracking/Postfächer, 3 Mitglieder, 500 Kontakte, 500 Mails/Monat,
50/Tag. Preise gibt es in diesem Repository nicht (RyhPay, `docs/ryhpay-contract.md`).

## 2. Registrierung (geschlossen)

- `CCM_SIGNUP_OPEN` (Standard `0`): geschlossen → `POST /api/signup`, `GET /api/signup/form`, `POST /api/signup/verify` antworten
  403 `registration_closed`. **Bleibt im Pilot geschlossen**; Organisationen legt der Betreiber an (`deploy/ops/provision-org.sh`).
- Offen (nur Tests bisher): Formular-Token (HMAC aus `CCM_SECRET_KEY`, max. 2 h) + Mindestzeit `SIGNUP_MIN_SECONDS` (3 s) +
  Honeypot-Feld `website` (still 202, nichts gespeichert) + Begrenzung 10/10 min je IP-Netz (/24 bzw. /48) im Prozess und 20/Tag je
  IP-Netz in der Datenbank. Kein Captcha.
- `POST /api/signup` speichert eine ausstehende Registrierung (`ccm.signups`, nur SHA-256 des Tokens, 24 h, Kennung solange
  reserviert) und ruft `r_saas.deliver_verification()`. **Es gibt noch keine Plattform-Absenderadresse**: `ccm.system_mails`
  verlangt eine Organisation und kennt nur `doi_confirm`. Bis dahin meldet die Funktion ein Betriebsereignis
  (`signup/verification_mail_unconfigured`) und versendet nichts. Vor dem Öffnen: Plattform-Systemmail einrichten (TODO unten).
- `POST /api/signup/verify {token}` legt an: Organisation `status onboarding`, `sending_mode locked`, `marketing_enabled false`,
  `inbox_enabled false`, Tarif `CCM_SIGNUP_PLAN` (Standard `trial`), `org_limits`, Onboarding-Daten, und eine **Inhaber-Einladung**
  (040, gebunden an die bestätigte E-Mail; Annahme wie jede Einladung: Ryh Identity mit verifizierter gleicher Adresse). Die
  Antwort enthält `invite_url` (direkt weiterleiten). Personenbezogene Angaben werden nach der Bestätigung aus `signups.payload`
  gelöscht, erledigte Einträge nach 30 Tagen (Worker).
- `GET /api/signup/slug?value=` – auch geschlossen erlaubt (60/min je IP-Netz): `invalid_format` (3–40, a-z 0-9 -, nicht am Rand,
  kein `--`), `reserved` (`ccm.reserved_slugs`: System-, Marken- und Missbrauchsnamen), `taken` (Organisation oder offene
  Registrierung).
- Logo: bestehender Endpunkt `PUT /api/org/logo` (angemeldet, `org.settings`). PNG/JPEG, mit Patch `saas-app-logo-webp` auch WebP,
  Prüfung der Signatur vor dem Dekodieren, ≤ 512 KB, **nie SVG**; wird immer neu als PNG (max. 600×200) kodiert. Ein Upload während
  der Registrierung (Lovable: `POST /api/signup/logo`) gibt es bewusst nicht – das Logo folgt im Onboarding.

## 3. Onboarding

`GET/PATCH /api/onboarding`. Schritte `profile, branding, sender, domain, team, contacts, migration, consent_texts, test_mail`.
Berechnet aus echten Daten: profile (legal_name + legal_address), branding (Logo oder Farben geändert), sender (Standardabsender
verifiziert), domain (verifizierte Versand- oder Postfachdomain), team (> 1 Mitglied oder offene Einladung), contacts (≥ 1 Kontakt),
test_mail (≥ 1 gesendete Nachricht). Nur manuell: migration, consent_texts. Manuelle Markierung `done|skipped|open`, `later[]` für
Erinnerungen. `completeness` = Anteil `done` in Prozent.

## 4. Rollen

- Systemrollen `owner, admin, sender, viewer` sind unveränderlich (409 `system_role_immutable`).
- Eigene Rollen je Organisation (`ccm.custom_roles`, höchstens 50). Ihr technischer Schlüssel `c_<32 hex>` steht in
  `ccm.role_permissions.role` und `ccm.memberships.role`. Dadurch gilt **jede bestehende Rechteprüfung unverändert** auch für eigene
  Rollen (Sitzung, Versand, Kampagnen, Postfach, Automationen …); `CHECK`-Bedingungen wurden entsprechend erweitert.
- Keine Rechteausweitung: Rechte ⊆ **Katalog** (`ccm.role_catalogue()` = Rechte von admin/sender/viewer ohne gesperrte) und ⊆ Rechte
  des Handelnden (403 `exceeds_own_permissions`), auch beim Zuweisen. Gesperrt: `org.delete, org.export, org.members, org.roles,
  org.security, org.retention, billing.read, billing.manage, support.read_org, ai.settings, suppressions.manage, contacts.consent,
  contacts.export`; Rechte nur des `owner` sind nie im Katalog. Trigger sichern das zusätzlich auf Datenbankebene (fremde
  Organisation, nicht zuweisbares Recht). Inhaber behalten ihre Rolle (`owner_role_fixed`).
- Rolle löschen nur ohne Mitglieder (409 `role_in_use`). Zurück auf eine Systemrolle: `POST /api/roles/{sender|…}/members` oder
  `PATCH /api/org/members/{id}`.
- Hinweis: Mit `CCM_ZITADEL_ROLE_MAPPING=1` setzt die Anmeldung die Systemrolle aus Zitadel – eigene Rollen wären dann überschrieben
  (im Pilot aus).

## 5. Sicherheit (`/api/org/security`, Recht `org.security`)

| Feld | Wirkung |
|---|---|
| `require_mfa` | immer `true`, nur lesbar (MFA erzwingt Ryh Identity für alle). `false` → 422 `read_only`. |
| `session_hours` 1–720 | Höchstalter einer Sitzung ab Anmeldung, geprüft in `ccm.session_resolve` (170 ersetzt die Funktion aus 002, gleiche Signatur). Die Plattform-Sitzung läuft ohnehin nach 12 h ab; Werte > 12 wirken erst, wenn `SESSION_TTL` steigt (`session_hours_effective`). |
| `allowed_domains` | Einladungen nur an diese Domains (Trigger auf `ccm.invitations`; Betreiber/Registrierung ausgenommen). Leer = alle. |
| `external_approval` | gespeichert für die geplante Freigabe externer Empfänger (noch ohne Wirkung im Versand – TODO). |
| `block_forwarding` | = `NOT mail_settings.external_forwarding` (110). |
| `attachment_policy` | `scan` (Standard) und `allow`: Prüfung bleibt immer an. `block_risky`: Office/OpenDocument/CSV werden beim Hochladen abgewiesen (415 `file_type_blocked_by_policy`, Patch `saas-app-attachment-policy`, Funktion `ccm.attachment_ext_allowed`). |
| `audit_retention_days` 365–3650 | gespeichert; das Protokoll wird derzeit nie gelöscht (Hash-Kette), der Wert begrenzt nur künftige Exporte/Löschung. |

## 6. Aufbewahrung (`/api/org/retention`)

- `trash_days` 1–90 (Standard 30): `ccm.mailbox_purge_due` (170 ersetzt 050) leert den Papierkorb je Organisation nach dieser Frist.
  `restore_days` ≤ `trash_days` (Anzeige „wiederherstellbar bis“).
- `mail_years`, `campaign_years`, `delete_after never|archive|delete`: Worker-Runde `w_saas.retention_round` (alle 15 min, je
  Organisation höchstens einmal in 20 h) → `ccm.retention_apply`: `archive` verschiebt alte Unterhaltungen ins Archiv; `delete`
  verschiebt alte Unterhaltungen/Nachrichten in den Papierkorb (endgültig nach `trash_days`) und leert Inhalte alter versendeter
  Kampagnen (Name, Zahlen und Versandnachweise bleiben). Ergebnis in `last_result`, Protokolleintrag `retention.applied`.
  `GET /api/org/retention/preview` ist ein Probelauf.
- `legal_hold`: nichts wird endgültig gelöscht – Papierkorb-Runde und Richtlinie überspringen die Organisation, Trigger blockieren
  `DELETE` von Unterhaltungen und versendeten Nachrichten sowie das Leeren von Nachrichten (Fehler `legal_hold`, mit Patch
  `saas-db-status` 409).
- Das Protokoll (`ccm.audit`, Hash-Kette) wird nie verändert (Test vergleicht alle Hashes vor/nach dem Lauf).
- Ändern nur `owner` (`org.retention`), lesen mit `org.settings`.

## 7. Abrechnung (Vorbereitung, keine Preise)

- `ccm.invoices`: von RyhPay übernommene Rechnungen inkl. PDF (≤ 5 MB). Anlegen nur durch den Betreiber/Webhook über
  `ccm.invoice_upsert(org, external_ref, number, title, status, period_start, period_end, issued_at, due_at, pdf)` (nicht für
  `ccm_app`/`ccm_worker`). Beispiel: `psql … -c "SELECT ccm.invoice_upsert('sheslays','in_123','R-1','Dezember 2026','paid',
  '2026-12-01','2026-12-31',now(),NULL,pg_read_binary_file('/tmp/r.pdf'))"`. `external_ref` ist eindeutig und kann die Organisation
  nicht wechseln.
- `GET /api/billing/invoices` (`billing.read`): `download_url` ist 5 min gültig (HMAC über id + Ablauf) **und** verlangt die Sitzung.
- `ccm.addons` (Betreiberkatalog, Name/Beschreibung je Sprache, `price_ref` nur intern), Pflege mit `ccm.addon_put(...)`.
  `POST /api/billing/addons/{id}/request` (`billing.manage`) → Änderungsantrag `addon_request` (ein offener je Paket) +
  Abrechnungsereignis `addon_requested`. Entscheidung wie jeder Antrag (`/api/admin/change-requests/{id}/decide`); angewendet →
  `ccm.org_addons` aktiv + Ereignis `addon_activated` (Trigger). `billing_events` erlaubt dafür mehrere Ereignisse je Monat; der
  Monatsverbrauch `emails_sent` bleibt einer je Organisation und Monat (partieller eindeutiger Index).

## 8. Support

`POST /api/support {subject ≤ 200, message ≤ 5000, context (≤ 20 einfache Werte), page}` – keine Dateien, keine Mail-Inhalte,
10/h je Person. Eigene Tickets; mit `support.read_org` (owner/admin) alle der Organisation. Antworten und Schließen. Betreiber:
`/api/admin/support…` (lesen alle Betreiberrollen, antworten/schließen `operator_admin`/`operator_support`). Neue Tickets und
Antworten melden `ops_event('support', 'ticket_created'|'ticket_reply', org, 'info')`.

## 9. Betreiber (unter `/api/admin`, gleiche Prüfung wie die Konsole)

Nicht-Betreiber → 404, ohne MFA → 403 `mfa_required`, Schreiben nur `operator_admin`, jedes Lesen protokolliert (`op_log`).
Lovable schlug `/api/operator/*` vor – es gibt nur `/api/admin/*`:

| Lovable | Kern |
|---|---|
| `/api/operator/me` | `/api/admin/me` |
| `/api/operator/quotas` | `/api/admin/quotas` |
| `/api/operator/subscriptions` | `/api/admin/subscriptions` |
| `/api/operator/domains` | `/api/admin/domains/overview` (Versand + Postfach; `/api/admin/domains` bleibt die Absenderliste aus 090) |
| `/api/operator/notices` | `/api/admin/notices` (+ POST/PUT/DELETE) |
| `/api/operator/health` | `/api/admin/health` |
| – | `/api/admin/support` |

Health: Datenbank-Latenz (`latency_ms`), Warteschlangen (`send_jobs`, `system_mails`, älteste fällige), Worker-Lebenszeichen
(`ccm.worker_heartbeats`, jede Minute von `w_saas.heartbeat_round`; älter als 5 min = `stale`), Fehler/Warnungen 24 h aus
`ops_events`, Mail-Infrastruktur, KI-Schalter.

Systemmeldungen (`ccm.system_notices`): `info|warning|critical`, optional gezielt (`org_ids`), Zeitfenster, aktiv/inaktiv.
Mandanten lesen `GET /api/notices`.

## 10. Entscheidungen und Abweichungen

- Keine `/api/ext/*`-Aliase; echte Endpunkte mit Lovable-Feldnamen, Abweichungen in `docs/lovable/ccm5-saas.md`.
- `session_hours` wirkt über `CREATE OR REPLACE ccm.session_resolve` in 170 (kein Patch nötig, Signatur unverändert).
- Legal-Hold-Fehler sind ohne Patch `saas-db-status` HTTP 400 (Code bleibt `legal_hold`).
- Eigene Rollen als Schlüssel in den bestehenden Tabellen statt eigener Rechteauflösung: keine Änderung der vielen Prüfstellen nötig.

## 11. Patches (`docs/patches/`)

| Patch | Datei | Inhalt |
|---|---|---|
| `saas-app-logo-webp.patch` | `core/ccm/app.py` | Logo: Signaturprüfung vor dem Dekodieren, WebP zulassen |
| `saas-app-attachment-policy.patch` | `core/ccm/app.py` | Anhang-Upload: `attachment_policy = block_risky` durchsetzen |
| `saas-db-status.patch` | `core/ccm/db.py` | HTTP-Status für `legal_hold`, `role_in_use`, `registration_closed`, `signup_invalid` |

## 12. Offen (Integrator)

1. Patches anwenden (Tests prüfen den gepatchten Zustand automatisch; ohne Patch werden 2 Tests übersprungen).
2. `r_mailbox` kopiert Anhänge beim Weiterleiten/Antworten ohne `attachment_ext_allowed` – bei `block_risky` dort ebenfalls prüfen.
3. Vor dem Öffnen der Registrierung: Plattform-Systemmail (Absender, Vorlage en/de/vi, Link `{PUBLIC_URL}/signup/verify#<token>`)
   in `deliver_verification` einbauen; Seite `/signup/verify` in der Web-App; Missbrauchsprüfung durch den Betreiber.
4. `external_approval` im Versand auswerten (Freigabe externer Empfänger durch owner/admin).
5. RyhPay-Webhook → `ccm.invoice_upsert` (Vertrag `docs/ryhpay-contract.md` ergänzen); `deploy/ops`-Skript für Rechnungen und
   Zusatzpakete.
6. `test_review_fixes.test_migration_050_rerunnable` spielt 050 ohne spätere Migrationen ein; `test_saas` spielt 170 deshalb erneut
   ein. Besser: dort wie in `test_campaigns` alle späteren Migrationen nachspielen.
7. `docs/ENTWICKLUNG.md`/`FUNKTIONSMATRIX.md`: neue Rechte und Endpunkte nachtragen; Worker-Runden `w_saas` im Betrieb beobachten.
