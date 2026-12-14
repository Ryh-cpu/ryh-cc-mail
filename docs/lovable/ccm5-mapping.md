# CCM5 – Verbindliche Zuordnung: Lovables Wünsche → echte Endpunkte

Stand: Vertrag 2.1.x (siehe `index.json` der Vertragsveröffentlichung). Quelle der Wünsche: `docs/api-wuensche.md` und
`docs/funktionsmatrix.md` im Lovable-Repository (Runden 1–3, Stand 14.12.2026).

**Grundregeln (gelten für alles unten)**

1. **Es gibt keine `/api/ext/*`- und keine `/api/operator/*`-Pfade.** Verbindlich ist nur die gebündelte Datei
   `ryhcc-mail-openapi.yaml` aus der Vertragsveröffentlichung. Typen bitte daraus erzeugen (`openapi-typescript` läuft
   fehlerfrei).
2. **Rechte, Funktionen, Freigaben** stehen je Operation im Vertrag:
   - `x-permission`: nötiges Recht. `session` heißt: nur angemeldet; `public` heißt: ohne Anmeldung; `operator`/`operator_admin` heißt: nur Ryh-Betreiber mit MFA.
   - `x-feature`: Tarifschlüssel. Er zeigt, ob die Funktion im Tarif enthalten ist.
   - `x-gates`: Sicherheits- und Einwilligungsfreigaben. Sie gelten unabhängig vom Tarif.
   Die Oberfläche blendet über `GET /api/me` (permissions) und `GET /api/features` aus. Der Server prüft trotzdem immer selbst.
3. **Funktionsstand:** `features.json` der Vertragsveröffentlichung gibt je Bereich an:
   - `implemented`, `deployed`, `entitled_plans`,
   - `blocked_by_gates`, `infrastructure_missing`, `usable_now`.
   Pro Organisation zur Laufzeit liefert `GET /api/features` je Funktion `{ entitled, enabled, blocked_by[], notes }`.
4. **Fehler** haben immer die Form `{ "error": "<code>", "message": "…", "details": {…}, "fields": {…} }`.
   - Die Codes stehen mit Status und deutschem/englischem Text in `fragments/errors.yaml` (`x-error-codes`).
   - Unbekannte Codes bitte generisch anzeigen.
   - Damit ist der Wunsch „stabile Codes mit dokumentierten Parametern“ erfüllt.
5. **Listen** liefern `{ items, next_cursor }`; wo angegeben, zusätzlich `total`. Gezählt wird nur, wo es billig ist.
6. **Schreibende Aufrufe** brauchen den CSRF-Header (siehe `API-VERTRAG.md`). Bei Versand und anderen nicht wiederholbaren Aktionen ist zusätzlich ein `Idempotency-Key` Pflicht.
7. **Externer Versand und öffentliche Registrierung sind serverseitig gesperrt.**
   - Versand wird nur an Testempfänger zugestellt (`sending_mode`).
   - `GET /api/signup/status` liefert `{ open: false }`.
   - Die Oberfläche muss beides sauber anzeigen, nicht umgehen.

---

## Runde 1 – Entwurf, Sprache, Vertragsquelle

| Wunsch | Echt | Abweichung / Hinweis |
|---|---|---|
| Entwurfsmodus ändern | `PATCH /api/messages/{id}/mode` `{ mode, version }` | Recht `messages.write`, für `individual` zusätzlich `messages.send_individual`. Antwort: Message + `warnings[]` (z. B. Platzhalter, die im Gesprächsmodus nicht ersetzt werden). Empfänger bleiben; 409 `version_conflict` wie beim Entwurf. |
| Stabile Fehler-/Ereigniscodes | `fragments/errors.yaml` | Siehe Grundregel 4. Audit-Aktionen und Warm-up-Gründe sind ebenfalls Codes. Text dazu kommt aus dem Katalog bzw. aus `API-VERTRAG.md`. |
| Vertragsquelle | gebündelte `ryhcc-mail-openapi.yaml` | Bitte nicht mehr händisch übertragen. Jede Veröffentlichung hat eine Revision und Prüfsummen (`index.json`). |
| Sprache Deutsch | `Locale` = `en \| de \| vi` | Wird gespeichert (`PATCH /api/me/preferences`, Organisation `default_locale`). |

## Runde 1 – vorbereitete Arbeitsbereiche

| Wunsch (`/api/ext/…`) | Echt | Abweichung / Hinweis |
|---|---|---|
| `scheduled` | `GET /api/sending/scheduled`, `DELETE /api/sending/scheduled/{message_id}` | Planen über `PUT/PATCH /api/messages/{id}/options { send_at }`, dann normal senden. Die Antwort enthält `scheduled_for`. Für Kampagnen gibt es eigene Planung (siehe unten). `GET /api/scheduled/messages` ist die ältere Liste und bleibt gültig. |
| `trash` + Wiederherstellen | `GET /api/mailbox/conversations?folder=trash`, `POST /api/mailbox/conversations/{id}/restore`, `POST /api/mailbox/trash/empty` | Kein eigener Papierkorb-Pfad. Endgültig löschen braucht `mailbox.delete`. Bei `legal_hold` antwortet der Server mit 409 `legal_hold`. |
| `folders` | `GET/POST /api/mailbox/folders`, `PATCH/DELETE /api/mailbox/folders/{id}`, `PUT /api/mailbox/conversations/{id}/custom-folder` | Ordner haben **keine Anzahl** (`{ folder_id, name, color, position }`). Ungelesene zählen über `GET /api/mailbox/conversations?custom_folder_id=…&unread=true`. |
| `groups` | `/api/contact-groups` (+ `/members`, `/members/remove`) | `members` heißt `member_count`. In Kampagnen und Veranstaltungen gibt es `group_ids[]` als Empfängerauswahl. |
| `templates` | `/api/mailbox/templates`, `POST …/{id}/draft` | Statt `category` gibt es `kind` und `scope` (`org\|personal`). `body_html` wird serverseitig bereinigt. |
| `signatures` | `/api/mailbox/signatures`, `GET /api/mailbox/signatures/insert` | `default` heißt `is_default`. Einfügen: `GET /api/mailbox/signatures/insert?signature_id=` liefert `{ signature }`. |
| `newsletters`, `campaigns` | `/api/campaigns` (+ `/check`, `/preview`, `/test`, `/send`, `/schedule`, `/stats`); Blöcke über `GET/PUT /api/campaigns/{id}/blocks` | Newsletter sind Kampagnen mit `classification: marketing`. `open_rate` gibt es nur bei aktivem Tracking (Freigabe `tracking`). Sonst ist der Wert `null` und `notes` erklärt den Grund. |
| `automations` | `/api/automations` (+ `/activate`, `/pause`, `/runs`, `/stats`, `/test`) | `trigger` heißt `trigger_type` (Aufzählung) plus `trigger_config` (Objekt, z. B. `group_id`). Der Katalog kommt von `GET /api/automations/templates`. |
| `stats` | `GET /api/stats/overview?from&to&tz`, `GET /api/tracking/report` | Antwort `{ from, to, tz, all, messages, campaigns, tracking }`, kein `days[]`. Öffnungs- und Klickraten stehen nur in `tracking` und nur mit Tracking-Freigabe. |
| `roles` | `GET /api/roles` (vollständig), `GET /api/org/roles` (nur Systemrollen) | Siehe Runde 3. |
| `domains` | `/api/domains` (Postfach-Domains) | Versanddomains über den Betreiber (`/api/admin/domains`). Kunden sehen den Versandstatus in `GET /api/org`. |
| `plan` | `GET /api/org/plan` | Antwort `{ plan, quotas, pending_plan_change }`. `seats`/`seats_used` stehen in `quotas`. **Preise liefert die API nie.** |
| Kontakt-Erweiterungen | Notizen `GET/POST /api/contacts/{id}/notes`; Verlauf `GET /api/contacts/{id}/history`; eigene Felder `/api/contact-fields` und `custom` am Kontakt | Siehe Runde 2 „profile“. |

## Runde 1b – Einstieg, Segmente, Veranstaltungen, Formulare, Betreiber

| Wunsch | Echt | Abweichung / Hinweis |
|---|---|---|
| `/auth/login` → Ryh Identity | ja, `GET /auth/login?return_to=` | `return_to` wird nur als **relativer** Pfad akzeptiert, sonst `/`. **Infrastruktur fehlt noch** (Identity-Client, `features.json` → `identity_client`). |
| `POST /api/signup`, Slug-Prüfung | siehe Runde 3 | |
| Organisationswechsel | `POST /api/session/org` | unverändert |
| `segments` | `/api/segments` (+ `/preview`, `/refresh`, `/contacts`) | `rule` heißt `definition` (Regelbaum). `members` steht in `snapshot.count` (mit `computed_at`, `stale`). Als Empfänger: `segment_ids[]`. Ohne Auswahl gibt es **niemanden**, nicht alle (`audience_required`). |
| `events` + Zu-/Absage | `/api/events` (+ `/publish`, `/invitees`, `/send-check`, `/send-invitations`, `/stats`, `/export.csv`, `/event.ics`) | `recipients` heißt `invitees`. Rückmeldungen laufen über die öffentliche Seite `/e/{org}/{tok}`: GET ändert nichts, POST speichert. Der Status je Gast steht in `invitees[].status`, Summen in `counts`. Es gibt keine `blocks[]`; der Inhalt ist `description_html`. |
| `forms` + Einbettung + DOI | `/api/forms` (+ `/preview`, `/embed`); öffentlich `GET/POST /f/{org}/{form_id}` | Bestätigung immer per Double-Opt-in (`/c/…`). `submissions` heißt `stats_30_days.submissions`; Einbettungs-URLs in `urls`. Lesen braucht `automation.read`, Schreiben `forms.write`. |
| Newsletter-Blöcke (spacer, columns, quote, event, social, footer; `align`, `tone`) | `PUT /api/campaigns/{id}/blocks`, `POST /api/campaigns-plus/blocks/render` | Alle Typen vorhanden. Platzhalter: `{{salutation}}`, `{{first_name}}`, `{{last_name}}`, `{{org_name}}`, `{{custom.<key>}}`. Den Abmeldelink setzt der Server selbst in die Fußzeile; ohne ihn ist Marketing gesperrt. |
| `/api/operator/me`, `tenants`, `plans`, `deliverability`, `abuse`, `staff`, `audit` | `/api/admin/me`, `/api/admin/orgs`, `/api/admin/plans`, `/api/admin/quality`, `/api/admin/abuse`, `/api/admin/audit` | **Präfix `/api/admin`.** Nicht-Betreiber bekommen **404** statt 403, damit die Existenz nicht verraten wird. Ohne MFA kommt 403 `mfa_required`. `staff`: kein Endpunkt; Betreiber werden per Server-Skript verwaltet. |

## Runde 1c – Arbeitsplatz-Erweiterung

| Wunsch (`/api/ext/…`) | Echt | Abweichung / Hinweis |
|---|---|---|
| `vacation` | `GET/PUT /api/webmail/mailboxes/{mailbox_id}/vacation`, `GET /api/webmail/vacation/templates` | Gilt **je Postfach** (Sieve). Antwort `{ vacation: { enabled, starts, ends, subject, message, internal_only, days }, sync }`. Infrastruktur: eigener Mailserver (503 `mail_infrastructure_pending`). |
| `forwarding` | `GET/PUT /api/webmail/mailboxes/{mailbox_id}/forwarding` | Externe Ziele nur mit Organisationsfreigabe (403 `external_forwarding_disabled`). Die Bestätigungsmail ans Ziel schickt der Server. |
| `notifications` | `GET/PUT /api/webmail/notification-settings` **und** `GET/PUT /api/collab/notification-prefs` | Zwei Bereiche: Webmail (neue Mail, Push) und Zusammenarbeit (Erwähnungen, Zuweisungen, Freigaben). Gleiche Felder; `digest` ist bei Webmail `off\|daily\|weekly`, bei Zusammenarbeit `boolean`. Bitte in einer Seite mit zwei Abschnitten darstellen. |
| `dns/check` | `POST /api/domains/{id}/check`, `GET /api/domains/{id}/dns`, `GET /api/domains/{id}/checks` | Nur für angelegte Domains, nicht für beliebige Namen. Soll-Einträge: `GET …/dns` → `{ records[], status, infrastructure_pending }`. Prüfläufe: `GET …/checks` → `items[{ check_id, checked_at, kind, overall, results }]`. |
| `migrations` | `/api/migration/projects`, `/api/migration/jobs` (+ `/credentials`, `/preflight`, `/folders`, `/start`, `/pause`, `/resume`, `/cancel`, `/progress`, `/report`, `/oauth/start`) | Ein Auftrag braucht ein **Zielpostfach** `mailbox_id`. Zugangsdaten nur über `PUT …/credentials`: verschlüsselt, write-only, nach Abschluss gelöscht. Lovables Felder `id`, `provider`, `status`, `progress`, `messages`, `duplicates_skipped` sind vorhanden; Details stehen in `progress_detail` und `messages_*`. Status zusätzlich `target_pending_infrastructure`. |
| `ai` | `GET/PUT /api/ai/settings`, `GET /api/ai/features`, `GET /api/ai/data-processing`, `GET /api/ai/usage` | Drei Ebenen: Tarif (`ai`), Organisationseinwilligung des Inhabers (`consent` + `dpa_version`), Plattform-Freigabe. Fehlt eine Ebene, kommt 403 mit Code (`ai_org_consent_missing`, `ai_disabled`, `ai_not_in_plan`). Derzeit ist KI plattformweit aus. |
| Listen `tags` | `/api/webmail/tags` (Webmail), `PUT /api/collab/items/{kind}/{id}/tags` (Zusammenarbeit) | |
| `snoozed` | `GET /api/webmail/mailboxes/{id}/snoozed`, `PUT /api/collab/items/{kind}/{id}/snooze` | |
| `rules` | `GET/PUT /api/webmail/mailboxes/{id}/filters` | Sieve, als ganze Liste ersetzen |
| `quarantine`, `blocklist` | `/api/webmail/mailboxes/{id}/quarantine`, `/senders` (`{ allow[], block[] }`), `/spam-settings` | |
| `shared`, `assignments` | `GET /api/collab/items?assigned=me\|unassigned\|any`, `GET /api/mail/mailboxes/{id}/members` | |
| `media`, `blocks` | `/api/media`, `/api/content-blocks` | |
| `abtests` | `/api/campaigns/{id}/ab` (+ `/check`, `/start`, `/winner`) | |
| `surveys` | `/api/campaigns/{id}/polls`, `/api/polls/{id}/results`; öffentlich `/p/{tok}` | GET auf `/p` zählt nie (Schutz vor Link-Scannern). |
| `preferences` | öffentlich `/pc/{org}/{ref}/{tok}` | Präferenzcenter. Präferenz ist keine Einwilligung. |
| `reports` | `GET /api/campaigns/{id}/report` (+ `.csv`, `.html`), `GET /api/tracking/report` | |
| `mailboxes`, `aliases`, `lists` | `/api/mail/mailboxes`, `/api/mail/aliases`, `/api/mail/lists` | Infrastruktur: eigener Mailserver |

## Runde 2 – Arbeitsfenster, Verfassen, Studio, Kontakte

| Wunsch (`/api/ext/…`) | Echt | Abweichung / Hinweis |
|---|---|---|
| `GET/PATCH conversations/{id}` (starred, tags, snoozed_until, assignee_id, state, approval) | `GET /api/collab/items/{kind}/{id}`; einzeln: `PUT …/star`, `…/tags`, `…/snooze`, `…/assignment`, `…/state` | `kind` = `conversation\|message\|campaign\|event`. Kein Sammel-PATCH: jede Änderung hat eigenes Recht und eigenen Audit-Eintrag. Alias `PUT …/status` wird angenommen, ist aber veraltet. |
| `snooze` | `PUT /api/collab/items/{kind}/{id}/snooze { until }` | `until: null` hebt auf |
| `comments` | `GET/POST /api/collab/items/{kind}/{id}/comments`, `PATCH/DELETE /api/collab/comments/{id}` | Nur intern. Erwähnte bekommen eine Benachrichtigung. Bearbeiten ist 15 min möglich (409 `edit_window_closed`). |
| `history` | `GET /api/collab/items/{kind}/{id}/timeline` (Alias `…/history`) | `{ items: [{ id, actor, action, at, details }] }` |
| `approval` | `POST /api/collab/items/{kind}/{id}/approval`, `/api/collab/approvals/{id}/approve\|reject\|withdraw` | Ist eine Freigabe Pflicht, antwortet `POST /api/messages/{id}/send` mit **202 `SendApprovalPending`** statt zu versenden. |
| Suchoperatoren | Webmail: `POST /api/webmail/mailboxes/{id}/search` mit strukturierten Feldern (`from`, `to`, `cc`, `subject`, `body`, `text`, `since`, `before`, `has_attachment`, `flagged`, `unread`, `answered`, `tag_id`, `larger`, `smaller`). Zuordnung: `after:` → `since`, `is:starred` → `flagged`, `tag:` → `tag_id`. | **Keine Textoperatoren** im `q`. Die Oberfläche zerlegt die Eingabe `from:` usw. selbst in Felder. `GET /api/conversations?q=` bleibt reine Volltextsuche. |
| `messages/{id}/options` | `GET/PUT/PATCH /api/messages/{id}/options { priority, send_at, identity_id, … }` | |
| `sending/policy`, `recall` | `GET/PUT /api/sending/policy { undo_seconds: 0\|5\|10\|20\|30 }`, `POST /api/messages/{id}/recall` | Zu spät: 409 `too_late`. |
| `signatures/{id}`, `templates/{id}` | `GET /api/mailbox/signatures/insert?signature_id=` → `{ signature }`, `GET /api/mailbox/templates/{id}` | |
| `ai/run { action }` | je Aktion ein eigener Pfad: `/api/ai/compose`, `/reply`, `/improve`, `/translate`, `/summarise`, `/subject-suggestions`, `/newsletter-draft`, `/search-assist` | Antwort: `{ text, usage, … }`. Inhalte aus Postfächern nur, wenn die Organisation das ausdrücklich erlaubt (`ai_mail_content_not_allowed`). |
| `{newsletters\|campaigns\|events}/test` | `POST /api/campaigns/{id}/test`, `/test-plus`; `POST /api/automations/{id}/test` | **Nur an hinterlegte Testempfänger.** Lovables Wunsch „an Mitglieder“ wird nicht umgesetzt; Mitglieder lassen sich vom Betreiber als Testempfänger eintragen. |
| `/schedule` mit `recipient_timezone`, `follow_up`, `fallbacks` | `POST /api/campaigns/{id}/schedule` (einfach), `/schedule-plus` (mit Folgekampagne), `/schedule-local` (Ortszeit), `/local-time/preview` | Folge-Bedingung heißt `condition: not_opened\|not_clicked\|all`, nicht `non_openers`. `not_opened`/`not_clicked` setzen die Tracking-Freigabe voraus. Fallbacks für Platzhalter: `{{first_name\|Freundin}}`, Prüfung über `POST /api/campaigns-plus/dynamic/check`. Blöcke mit `audience` prüft der Server bei jedem Versand erneut. |
| `contacts/{id}/profile` | `GET/PATCH /api/contacts/{id}` (Felder `position`, `department`, `phone`, `custom{}`, `birthday`), Gruppen über `/api/contact-groups/{id}/members`, Notizen `…/notes`, Verlauf `…/history` | `custom_fields[{key,value}]` heißt `custom: { key: value }`. Kein eigener `profile`-Pfad. Verlauf: `items[{ id, kind, direction, subject, status, at }]`. |

## Runde 3 – SaaS-Ausbau

| Wunsch | Echt | Abweichung / Hinweis |
|---|---|---|
| `/api/me` 401 für Anonyme | ja | unverändert |
| `POST /api/signup` | `GET /api/signup/status`, `GET /api/signup/form`, `GET /api/signup/slug?value=`, `POST /api/signup` (202), `POST /api/signup/verify` (201) | **Derzeit geschlossen:** alle außer `status` und `slug` antworten 403 `registration_closed`. Zusätzlich Pflicht: `form_token` (von `/form`) und das leere Honeypot-Feld `website`. Die Organisation entsteht erst bei `/verify`. `kind` = `business\|freelancer\|organisation\|clubs\|networks`. `later[]` erscheint danach im Onboarding. |
| `POST /api/signup/logo` | entfällt; im Onboarding `PUT /api/org/logo` | PNG, JPEG oder WebP; der Server prüft die Signatur. |
| Onboarding | `GET/PATCH /api/onboarding` | Schritte mit `done`/`skipped` |
| `roles` | `GET/POST /api/roles`, `PUT/DELETE /api/roles/{role_id}`, `POST /api/roles/{role_id}/members` | Antwort zusätzlich `catalogue[]` (zuweisbare Rechte) und `role_key`. Systemrollen sind unveränderlich (409 `system_role_immutable`). Eigene Rollen dürfen nur Rechte aus dem Katalog bekommen, und nur solche, die man selbst hat. Gesperrt sind u. a. `org.*`-Verwaltung, `billing.*`, `contacts.export`. Höchstens 50 eigene Rollen. Löschen einer belegten Rolle: 409 `role_in_use`. |
| `security` | `GET/PUT /api/org/security` | `require_mfa` ist nur lesbar (`false` gibt 422 `read_only`). `block_forwarding` wirkt auf externe Weiterleitungen. `external_approval` wird gespeichert; die Durchsetzung im Versand folgt (siehe `features.json` → `notes`). |
| `retention` | `GET /api/org/retention`, `PUT` (Recht `org.retention`), `GET /api/org/retention/preview` | Mit `legal_hold` scheitert jedes endgültige Löschen mit 409 `legal_hold`. Das Audit-Protokoll ist nie betroffen. |
| `trash` | siehe Runde 1 | |
| `invoices` | `GET /api/billing/invoices`, `GET /api/billing/invoices/{id}/pdf?exp&sig` | `download_url` ist ein signierter Link, 5 min gültig; Sitzung zusätzlich nötig. Zusätzlich `number`, `period_start/end`, `issued_at`, `due_at`. |
| `billing/addons` | `GET /api/billing/addons`, `POST /api/billing/addons/{id}/request` | Anfrage statt Kauf. Der Betreiber entscheidet. Ein offener Antrag je Paket; ein weiterer gibt 409 `request_exists`. **Keine Preise in der API.** |
| `delegation` | `GET/POST /api/delegations`, `DELETE /api/delegations/{id}`, `GET /api/delegations/identities`, `GET /api/delegations/candidates`; Absender wählen über `…/options { identity_id }` | `on_behalf` setzt den `Sender`-Header, `send_as` nur `From`. Der Server prüft bei jedem Versand. |
| `share`, `shareddrafts` | `PUT /api/collab/drafts/{id}/share { user_ids[] }`, `GET /api/collab/drafts`, `POST/DELETE /api/collab/drafts/{id}/lock` | Weiche Sperre beim Bearbeiten (409 `draft_locked` mit `details.holder`). Versionskonflikte wie bisher. |
| ICS | `GET/POST/DELETE /api/messages/{id}/invite` | Pflicht `title`, `starts_at`, `ends_at`; optional `location`, `description`, `timezone`. **Die ICS-Datei baut der Server**; ein mitgesendetes `ics` wird ignoriert. |
| EML | `GET /api/messages/{id}/eml`, `GET /api/conversations/{cid}/messages/{item_id}/eml` | `message/rfc822`, immer als Download |
| vCard | `POST /api/migration/contacts/import` (JSON aus dem Browser-Parser **oder** rohe `.vcf` mit `Content-Type: text/vcard`), `POST /api/migration/contacts/imports` (Vorschau) | Importbericht `{ created, updated, unchanged, skipped[{ index, reason }], skipped_count, marketing_consent }`. Einwilligung wird **nie** aus der Datei übernommen. |
| `support` | `POST/GET /api/support`, `GET /api/support/{id}`, `POST …/replies`, `POST …/close` | `context`/`page` werden angenommen. Nachrichteninhalte und Anhänge werden abgelehnt. |
| Betreiber `quotas\|subscriptions\|domains\|notices\|health` | `/api/admin/quotas`, `/api/admin/subscriptions`, `/api/admin/domains/overview`, `/api/admin/notices` (GET/POST/PUT/DELETE), `/api/admin/health`, `/api/admin/support` | `org` heißt `org_id`, `name` heißt `display_name`. Kontingente je Organisation: `{ org_id, display_name, status, plan_id, members, contacts, storage_bytes, emails_month, emails_today }` (Werte jeweils mit Verbrauch und Obergrenze). Health hat kein `score`; der Gesamtstatus steht in `status` (`ok\|degraded`), Einzelwerte in `items[{ component, status, latency_ms, at, detail }]`. Mandanten sehen aktive Hinweise unter `GET /api/notices`. |

---

## Bekannte offene Punkte (serverseitig, keine Aufgabe für Lovable)

- Registrierungs-Bestätigungsmail: braucht eine Plattform-Absenderadresse. Bis dahin bleibt die Registrierung geschlossen.
- `external_approval` (Organisationssicherheit) wird gespeichert, aber im Versand noch nicht ausgewertet.
- Webmail, Postfächer, Migration und Quarantäne antworten bis zum eigenen Mailserver mit 503 `mail_infrastructure_pending`. Die Oberfläche zeigt dann „Wird eingerichtet“.
- Anmeldung über Ryh Identity: der Client fehlt noch. `features.json` → `infrastructure.identity_client`.
