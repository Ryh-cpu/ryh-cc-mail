# CCM10 – Abschluss: letzte Schnittstellen anbinden (Vertrag ab 2.8.0)

Verbindlich ist nur die veröffentlichte Datei `ryhcc-mail-openapi.yaml` (Vertragslink wie bisher, INBETRIEBNAHME D0).
Typen neu erzeugen (`bun scripts/sync-contract.ts <datei>`). Alles unten ist produktiv bereitgestellt. Bereiche, die
Infrastruktur brauchen (Mailserver, Versand), melden das selbst (`not_configured` / `not_available`); nie Werte erfinden.

## SheSlays Collection (und jede weitere Kollektion)
- `GET /api/me` → `collection_grants: [{collection_key, org_id, can_use, server_confirmed: true}]`. Die Liste enthält
  nur nutzbare Freigaben der aktiven Organisation. `collectionGrantsFromSession(me)` gibt genau diese Liste zurück.
  Allgemein für jede Organisation und jeden Kollektionsschlüssel. Ein Slug ist nie eine Zugriffsgrundlage.
- Betreiberkonsole: `GET /api/admin/orgs/{org_id}/collections`, `PUT /api/admin/orgs/{org_id}/collections/{collection_key}`
  `{can_use: true|false|null, reason}` (operator_admin).
- Akzentfarbe: `accent_color` in `GET`/`PATCH /api/org/settings` (`#RRGGBB` oder `null`).
- Für SheSlays ist `sheslays-collection` bereits zugewiesen.

## Operations Center (docs/ops-api-wuensche.md)
| Wunsch | Endpunkt |
|---|---|
| Mailserver je Host | `GET /api/admin/ops/mailservers` |
| Systemzustand, Platte, Zertifikat, Worker | `GET /api/admin/ops/system` (zusätzlich zu `/api/admin/health`) |
| Versandwarteschlangen | `GET /api/admin/queues`, Dead-Letter `GET /api/admin/queues/dead-letter`, `POST …/{stream}/{item_id}/requeue` |
| Zustellstatistik plattformweit | `GET /api/admin/delivery/stats` (Tagesreihe, Filter Strom/Org/Domain); je Org weiter `/api/admin/quality` (+`by_stream`) |
| Speicher je Org und Postfach | `GET /api/admin/ops/storage`, `GET /api/admin/ops/storage/orgs/{org_id}` |
| Backups und Wiederherstellungsprüfung | `GET /api/admin/ops/backups` |
| Sicherheitsvorfälle | `GET /api/admin/legal/incidents` (Datenschutz-Vorfälle), `GET /api/admin/security/events`, Sperren `GET /api/admin/security/blocks` |
| Postfachdiagnose | `GET /api/admin/ops/mailboxes/{mailbox_id}` |
| Zustellprotokoll ohne Inhalt | Betreiber `GET /api/admin/delivery/messages/{message_id}`; Mandant `GET /api/messages/{message_id}/delivery-log` |
| Wartung/Störungen | `GET /api/admin/notices` (erweitert: kind, status, components, public), Fortschritt `POST /api/admin/notices/{notice_id}/updates` |
| Reputation, Marketing-Pause | `GET /api/admin/reputation`, `POST /api/admin/reputation/{org_id}/marketing/pause|release` |
| Öffentliche Statusseite | `GET /api/public/status` (öffentlich; `components.sending|mailboxes|webmail|api`, `incidents`, `maintenance`) |

## Benutzersicherheit
Zwei-Faktor-Anmeldung, Geräte und Passwort verwaltet die RyhCC-Mail-Anmeldung (ab 2.10.0 eigene Instanz, siehe CCM11). Es gibt keine parallele Verwaltung in der Oberfläche.
- `GET /api/me` → `session_mfa` (Sitzung mit zweitem Faktor angemeldet) und `identity_account_url` (Link „Konto und Sicherheit verwalten“).
- Anmeldehistorie: `GET /api/me/login-history` (Zeit, Ergebnis, gekürzte IP; das Gerät liefert die Anmeldung nicht → `null`).
- Sitzungen wie bisher `/api/me/sessions*`. Sicherheitsbenachrichtigungen: verschickt die Anmeldung selbst (z. B. bei Passwortänderung). Bitte als
  „über das RyhCC-Mail-Konto“ kennzeichnen, ohne eigene Einstellungen anzubieten.
- Versandschutz der Organisation: `GET /api/org/security/sending`, Sperre aufheben `POST /api/org/security/blocks/{block_id}/release`.
- Marketingregeln (Betreff-Präfix, Frequenzgrenze): `GET`/`PUT /api/org/marketing-rules`. Neues Organisationsfeld `legal_phone`.

## Legal Center und Recht (ccm7-legal.md)
- Katalog: `GET /api/legal/catalog`. Je Dokument `ui_key` (terms, privacy, dpa, security, subprocessors, sending, ai),
  `status` (released/not_released), `version`, `released_at`. Historie: `GET /api/legal/history`.
- Annahme: `POST /api/legal/acceptances` (Unterzeichner name, role, email, authorised), Status `GET /api/legal/status`.
- Individueller AVV: Vorschau `POST /api/legal/contracts/preview`; Verträge, Unterschrift, PDF unter `/api/legal/contracts…`.
- Sonderbedingungen: `GET /api/legal/terms`. Unterauftragsverarbeiter: `GET /api/legal/subprocessors`.
- Datenschutzanfragen: `/api/privacy/requests…`. Datenexport und Löschantrag weiter über `GET /api/org/export` und
  `POST /api/org/deletion-request`.
- Betreiber: `/api/admin/legal/…` (Lebenszyklus draft → review → approved → published → in_force → superseded → archived).
- Alle Dokumente sind Entwürfe, bis Lars sie freigibt. Die Oberfläche zeigt bis dahin „not_released“.

## Kostencontrolling (ccm6-controlling.md)
Nur Betreiber: `/api/admin/controlling/…`. Mandanten bekommen ausschließlich freigegebene Preise über `GET /api/org/plan` → `price`
(bis zur Freigabe `null`). Keine Verkaufspreise im Frontend.

## Tarife (ab 2.9.0)
- `included_quotas` (mailboxes, domains, marketing_emails_month, trial_days) in `GET /api/admin/plans`, `PUT /api/admin/plans/{plan_id}`
  und `GET /api/org/plan` → `plan`. Anzeigen ja, Preise nur aus `price` (bis zur Freigabe `null`).
- Betreiber: `GET`/`PUT /api/admin/billing/stripe-refs` (optionale Stripe-IDs; `integration_active` immer false). Keine Bezahl- oder Buchungsoberfläche bauen.
