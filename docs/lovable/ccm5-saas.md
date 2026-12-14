# RyhCC Mail – Auftrag CCM5: SaaS-Organisationsebene (Registrierung, Onboarding, Rollen, Richtlinien, Abrechnung, Support)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/saas.yaml` (neuer Vertrag für dieses Modul)
- `ryh-cc-mail/api/fragments/admin.yaml` und `org.yaml`, falls noch nicht im Projekt

---

## 0. Worum es geht

In Runde 3 hat die Oberfläche Endpunkte unter `/api/ext/*` und `/api/operator/*` vorgeschlagen. Der Kern baut **keine** solchen
Aliase. Es gibt jetzt echte Endpunkte; die Feldnamen folgen weitgehend den Vorschlägen. Dieser Auftrag stellt die Oberfläche
auf die echten Endpunkte um und entfernt alle `/api/ext/*`- und `/api/operator/*`-Aufrufe.

Es gelten alle Regeln aus CCM1–CCM4 unverändert: nur Oberfläche, ein API-Client `src/lib/api.ts`, relative Pfade,
`credentials: "same-origin"`, `X-CCM-Request: 1` bei jedem schreibenden Aufruf, Typen aus dem Vertrag (`openapi.yaml` **und**
`fragments/saas.yaml`), keine erfundenen Felder, Mock nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“,
Sprachen en/de/vi, Desktop/Tablet/Telefon.

## 1. Zuordnung vorgeschlagen → echt

| Vorschlag (Runde 3) | Echter Endpunkt | Recht | Unterschiede |
|---|---|---|---|
| `POST /api/signup` | `POST /api/signup` | öffentlich | zusätzlich `form_token` (aus `GET /api/signup/form`) und unsichtbares Feld `website` (leer lassen); Antwort **202** `pending_verification` – die Organisation entsteht erst nach Bestätigung der E-Mail. `invites[]` als E-Mail oder `{email, role}`. Geschlossen → 403 `registration_closed`. |
| – | `GET /api/signup/status` | öffentlich | `{open}` – Registrierungsseite nur anzeigen, wenn `open` true; sonst Hinweis „Registrierung derzeit nur auf Einladung“ |
| – | `GET /api/signup/slug?value=` | öffentlich | `{value, available, reason: invalid_format|reserved|taken|null}`; 300 ms entprellen |
| – | `POST /api/signup/verify {token}` | öffentlich | Seite `/signup/verify#<token>` (Token aus dem Fragment lesen, nie in Logs/Query). 201 → auf `invite_url` weiterleiten |
| `POST /api/signup/logo` | **entfällt** – `PUT /api/org/logo` nach der Anmeldung (Onboarding-Schritt „branding“) | `org.settings` | PNG/JPEG (WebP nach Freigabe), ≤ 512 KB, **kein SVG**; Server kodiert neu als PNG |
| `GET /api/ext/plan`, Feature-Abfragen | `GET /api/features` | jedes Mitglied | je Funktion `{entitled, enabled, blocked_by[], notes[]}` (Abschnitt 2) |
| `GET/PUT /api/ext/roles`, `PUT /api/ext/roles/{id}` | `GET/POST /api/roles`, `PUT/DELETE /api/roles/{id}`, `POST /api/roles/{id}/members` | lesen: alle; ändern: `org.roles` | `{items:[{id, name, system, members, permissions[]}]}` wie vorgeschlagen, dazu `catalogue[]`, `description`, `role_key`. Systemrollen nur lesbar (409 `system_role_immutable`) |
| `GET/PUT /api/ext/security` | `GET/PUT /api/org/security` | `org.security` | Felder wie vorgeschlagen; `require_mfa` immer true und **nicht änderbar** (Schalter deaktiviert mit Hinweis „von Ryh Identity erzwungen“); zusätzlich `session_hours_effective`, `attachment_scan: "always"` |
| `GET/PUT /api/ext/retention` | `GET/PUT /api/org/retention`, `GET /api/org/retention/preview` | lesen `org.settings`, ändern `org.retention` (nur Inhaber) | zusätzlich `legal_hold_reason`, `last_run_at`, `last_result`; `restore_days ≤ trash_days` |
| `GET /api/ext/trash`, Wiederherstellen | bestehende Postfach-Endpunkte (`/api/mailbox/...` Ordner `trash`, `.../restore`) | wie bisher | keine neuen Endpunkte |
| `GET /api/ext/invoices` | `GET /api/billing/invoices` | `billing.read` | `{id, name, status, updated_at, download_url}` wie vorgeschlagen, dazu `number`, Zeitraum, `issued_at`, `due_at`; `download_url` gilt 5 min → bei 403 `link_expired` Liste neu laden; `null` = kein PDF |
| `GET /api/ext/billing/addons` | `GET /api/billing/addons` | `billing.read` | `{id, name, description, active, requested}` wie vorgeschlagen (Texte bereits in der Sprache des Benutzers) |
| `POST /api/ext/billing/addons/{id}/request` | `POST /api/billing/addons/{id}/request` | `billing.manage` (nur Inhaber) | 201 `{request_id, status: pending}`; 409 `request_exists` / `addon_active` |
| `POST /api/ext/support` | `POST /api/support` | `support.write` (alle) | Felder wie vorgeschlagen; dazu Liste/Detail/Antwort/Schließen (`GET /api/support`, `GET /api/support/{id}`, `POST .../replies`, `POST .../close`). Keine Dateien |
| – | `GET /api/notices` | alle | Band oben (critical rot, warning gelb, info neutral), schließbar je Sitzung |
| – | `GET/PATCH /api/onboarding` | lesen alle, ändern `org.settings` | Checkliste (Abschnitt 4) |
| `GET /api/operator/me` | `GET /api/admin/me` | Betreiber | wie CCM2-Betreiber |
| `GET /api/operator/quotas` | `GET /api/admin/quotas` | Betreiber | statt `{used, cap}` flach: je Organisation `members`, `contacts`, `storage_bytes`, `emails_month`, `emails_today` jeweils `{used, cap}`; `org` → `org_id`, `name` → `display_name` |
| `GET /api/operator/subscriptions` | `GET /api/admin/subscriptions` | Betreiber | `plan` → `plan_id` + `plan_name`; `renews_at` (kann `null` sein); dazu `addons[]`, `pending_requests`, `last_invoice` |
| `GET /api/operator/domains` | `GET /api/admin/domains/overview` | Betreiber | `kind: sending|mail`; `/api/admin/domains` bleibt die Absenderliste aus CCM2 |
| `GET /api/operator/notices` (+ Pflege) | `GET/POST /api/admin/notices`, `PUT/DELETE /api/admin/notices/{id}` | lesen: Betreiber; ändern: `operator_admin` | `title`, `body`, `severity`, `org_ids` (null = alle), `starts_at`, `ends_at`, `active`; Kennung heißt `notice_id` |
| `GET /api/operator/health` | `GET /api/admin/health` | Betreiber | `{status: ok|degraded, items:[{component, status, latency_ms, at, detail}]}`; kein `score` |
| – | `GET /api/admin/support`, `GET /api/admin/support/{id}`, `POST .../reply`, `POST .../close` | Betreiber; antworten `operator_admin`/`operator_support` | |

Alle Betreiberpfade: Nicht-Betreiber → 404, ohne MFA → 403 `mfa_required` (wie CCM2-Betreiber).

## 2. Funktionsübersicht `GET /api/features` – Tarif ist nicht gleich freigeschaltet

Nach `/api/me` laden, im Query-Cache halten (staleTime 60 s), bei Organisationswechsel neu laden.

- `entitled: false` → Funktion im Menü ausgegraut mit „Nicht in Ihrem Tarif“ und Knopf „Paket anfragen“ (→ Abrechnung).
- `entitled: true, enabled: false` → Funktion sichtbar, Aktion gesperrt, darunter **je Code in `blocked_by` ein Satz**:

| Code | Text (en) | Wer kann es lösen |
|---|---|---|
| `plan` | Not included in your plan. | Inhaber: Paket anfragen |
| `org_paused` | Sending is paused for your organisation. | Betreiber |
| `sending_locked` | Sending is not yet enabled. | Betreiber (nach Prüfung) |
| `internal_only` | Test mode: only internal test recipients. | Betreiber |
| `marketing_not_approved` | Newsletters are not yet approved. | Betreiber |
| `mail_infrastructure_pending` | Mailboxes are being set up. | Betreiber |
| `inbox_not_enabled` | Inbox is not enabled. | Betreiber |
| `attachments_unavailable` | Attachments are temporarily unavailable. | Betreiber |
| `ai_global_off` | AI assistant is not available yet. | Betreiber |
| `ai_provider_missing` | AI assistant is not configured. | Betreiber |
| `ai_org_consent_missing` | The owner must enable the AI assistant first. | Inhaber: Einstellungen → KI |
| `tracking_org_off` | Tracking is off for your organisation. | Inhaber/Admin: Einstellungen → Tracking |
| `tracking_legal_basis_missing` | A legal basis must be confirmed first. | Inhaber/Admin |

`notes[]` sind Hinweise ohne Sperre (z. B. `tracking_per_campaign_opt_in`: „Tracking wird je Kampagne eingeschaltet“).
**Wichtig:** Diese Antwort steuert nur die Anzeige. Der Server prüft jede Aktion selbst; Fehler aus den Endpunkten trotzdem anzeigen.

## 3. Registrierung

Nur anzeigen, wenn `GET /api/signup/status` → `open: true` (im Pilot **false**: Seite zeigt „Registrierung nur auf Einladung“
und einen Link zur Anmeldung). Ablauf:
1. Beim Öffnen `GET /api/signup/form` → `form_token` merken. Unsichtbares Feld `website` (CSS verborgen, `tabindex=-1`,
   `autocomplete=off`) – nie befüllen.
2. Schritte wie in Runde 3 (Person, Organisation, Absender-Wunsch, Domain, Migration, Einladungen, „später“). Kennung live mit
   `GET /api/signup/slug` prüfen. Logo **nicht** hier, sondern im Onboarding.
3. Absenden → 202: Seite „Bitte bestätigen Sie Ihre E-Mail-Adresse“ (keine weiteren Daten anzeigen). 422 `too_fast` → kurz warten
   und erneut senden; `invalid` → Felder aus `details.fields` (Schlüssel mit Punkt, z. B. `org.slug`) markieren.
4. `/signup/verify#<token>` → `POST /api/signup/verify` → 201: auf `invite_url` weiterleiten (Anmeldung bei Ryh Identity mit
   derselben E-Mail). 410 `signup_invalid` → „Link abgelaufen oder bereits verwendet“; 409 `slug_taken` → „Kennung inzwischen vergeben,
   bitte neu registrieren“.

## 4. Onboarding

Seite „Einrichtung“ (für alle sichtbar, ändern nur mit `org.settings`): Fortschrittsbalken `completeness` %, Liste der Schritte in
der Reihenfolge des Vertrags. Je Schritt: Status (erledigt/übersprungen/offen), Link zur passenden Seite (profile → Organisation,
branding → Logo/Farben, sender/domain → Domains, team → Mitglieder, contacts → Kontakte/Import, migration → Migration,
consent_texts → Einwilligungstexte, test_mail → Testversand), Menü „Als erledigt markieren“, „Überspringen“, „Später erinnern“
(`PATCH /api/onboarding`). Schritte mit `computed: true` nicht manuell zurücksetzen lassen. `data` (nur mit `org.settings`) zeigt
die Angaben aus der Registrierung als Vorschlag (z. B. Einladungen mit einem Klick versenden über `POST /api/org/invitations`).
Banner auf dem Dashboard, solange `completeness < 100` und Organisation `onboarding`.

## 5. Rollen

Seite Einstellungen → Rollen: Tabelle aus `GET /api/roles` (Name, System-Abzeichen, Mitglieder, Rechte als Chips). Systemrollen nur
lesen. „Eigene Rolle“ (nur mit `org.roles`): Name + Rechte als Checkboxen **ausschließlich aus `catalogue`**, gruppiert nach
Präfix (contacts, campaigns, messages, …). 403 `exceeds_own_permissions` → „Sie können keine Rechte vergeben, die Sie selbst nicht
haben“ (`details.permissions` auflisten); 422 `not_assignable`. Löschen mit Bestätigung; 409 `role_in_use` → „Rolle hat noch
Mitglieder“. In der Mitgliederliste: Rollenauswahl = Systemrollen + eigene Rollen; Zuweisen über
`POST /api/roles/{id}/members {user_id}`. Mitglieder mit `role` `c_…` zeigen den Namen der eigenen Rolle (über `role_key`).
Inhaber können keine eigene Rolle erhalten (Auswahl deaktiviert).

## 6. Sicherheit und Aufbewahrung

- Sicherheit (`org.security`): MFA-Schalter fest an + deaktiviert; Sitzungsdauer (1–720 h, Hinweis „wirksam höchstens
  `session_hours_effective` h“); erlaubte Domains (Chips); externe Freigabe; Weiterleitung sperren; Anhänge `allow|scan|block_risky`
  mit Erklärung „Prüfung ist immer aktiv; block_risky sperrt Office-/CSV-Dateien“; Protokoll-Aufbewahrung (365–3650 Tage).
  Upload-Fehler 415 `file_type_blocked_by_policy` → „Dieser Dateityp ist in Ihrer Organisation gesperrt“.
- Aufbewahrung (lesen `org.settings`, ändern nur Inhaber): Papierkorb-Tage, Wiederherstellungsfrist, Jahre für Mails/Kampagnen,
  „danach“ (nie/archivieren/löschen), rechtliche Aufbewahrung mit Grund. Knopf „Vorschau“ → `GET /api/org/retention/preview`
  (Zahlen anzeigen, nichts ändern). Letzter Lauf aus `last_run_at`/`last_result`. Während `legal_hold` Hinweis im Papierkorb:
  „Endgültiges Löschen ist gesperrt“; Fehler `legal_hold` entsprechend anzeigen.

## 7. Abrechnung und Support

- Abrechnung (`billing.read`): Rechnungen (Name, Nummer, Zeitraum, Status-Badge, Download über `download_url` als normaler Link –
  bei 403 Liste neu laden). Zusatzpakete mit Status „aktiv“/„angefragt“/Knopf „Anfragen“ (nur `billing.manage`). **Keine Preise**
  anzeigen oder erfinden.
- Support: Knopf „Hilfe“ im Kopf → Dialog (Betreff, Nachricht, automatisch `page` = aktueller Pfad, `context` = z. B.
  `{campaign: "<id>"}` auf Detailseiten; nie Mail-Inhalte oder Adressen). Seite „Meine Anfragen“ mit Verlauf, Antworten, Schließen.

## 8. Betreiberkonsole (`/admin`)

Neue Reiter: Kontingente (`/api/admin/quotas`, Balken used/cap, rot ab 90 %), Abos (`/api/admin/subscriptions`), Domains
(`/api/admin/domains/overview`, Filter kind), Meldungen (`/api/admin/notices` CRUD, nur `operator_admin` schreibt), Zustand
(`/api/admin/health`, Ampel je Komponente, `latency_ms`, Auto-Aktualisierung 30 s), Support (`/api/admin/support`, Antworten nur
`operator_admin`/`operator_support`).

## 9. Fehler

Codes und Status siehe Tabelle in `fragments/saas.yaml`. Unbekannte Codes generisch („Aktion nicht möglich“) anzeigen.

## 10. Texte

Alle neuen Texte in en/de/vi in `src/i18n` (Schlüssel `saas.*`). Keine Texte vom Server übersetzen außer `addons[].name/description`
(kommen bereits lokalisiert) und Systemmeldungen (vom Betreiber geschrieben, unverändert anzeigen, als Text – nie als HTML).
