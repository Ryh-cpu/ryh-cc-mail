# API-Wünsche und Vertragsabweichungen

## Entwurfsmodus ändern
Der Auftrag erlaubt den Wechsel der Versandart bei einem bestehenden Entwurf. `MessageDraftInput` enthält kein `mode`, und kein anderer Endpunkt erlaubt diese Änderung. Die Oberfläche legt neue Entwürfe mit ausdrücklich gewähltem Modus an und zeigt bei bestehenden Entwürfen einen Hinweis statt ein nicht vorhandenes Feld zu senden. Gewünscht: vertraglich definierte Modusänderung einschließlich Umgang mit Empfängern und Personalisierungsfeldern.

## Dynamische Nachrichten vom Server
Warm-up-Gründe, Audit-Aktionen, Feldfehlercodes und einige Event-Details haben keine abschließende Code-Liste oder lokalisierten Texte. Bekannte Fehler werden übersetzt; unbekannte Fehler zeigen einen sicheren allgemeinen Hinweis. Für volle Übersetzbarkeit sind stabile Codes mit dokumentierten Parametern nötig.

## Vertragsquelle
`api/openapi.yaml` ist eine JSON-kompatible YAML-Strukturübertragung des im Chat gelieferten Vertrags. Schemafelder, Endpunkte und optionale Eigenschaften sind daraus generiert; Beschreibungstexte und zusätzliche Fehlerantwort-Dokumentation sind nicht vollständig übernommen. Für eine bytegenaue, künftig synchronisierte Vertragsquelle bitte die Originaldatei bereitstellen und `bun run api:types` ausführen.

## Vorbereitete Arbeitsbereiche ohne Vertrag (Stand CCM1-Ausbau)

Die Oberfläche für diese Bereiche ist fertig. Im Kundenbetrieb zeigt sie „Vorbereitet – wartet auf den RyhCC-Server“ und ruft nichts auf. Die Adapter liegen in `src/lib/modules.ts`; sobald ein Endpunkt in `api/openapi.yaml` steht, wird er dort als `contract` eingetragen. Vorgeschlagene Endpunkte (Listen jeweils `{ items, next_cursor, total }`, Felder wie `ModuleRow`):

- Geplante Nachrichten: `GET /api/ext/scheduled` (name, scheduled_at, recipients); Versand mit `scheduled_at` beim Senden einer Nachricht.
- Papierkorb: `GET /api/ext/trash` (name, deleted_at) plus Wiederherstellen.
- Eigene Ordner: `GET/POST /api/ext/folders` (name, count); Gespräch in Ordner verschieben.
- Kontaktgruppen: `GET/POST /api/ext/groups` (name, members, updated_at); Empfängerauswahl per Gruppe.
- Vorlagen: `GET/POST /api/ext/templates` (name, category, body_html).
- Signaturen: `GET/POST /api/ext/signatures` (name, default, body_html).
- Newsletter und Kampagnen: `GET/POST /api/ext/newsletters`, `/api/ext/campaigns` (name, status, recipients, open_rate, blocks[]). Der Editor erzeugt Blöcke vom Typ heading, text, image (nur https), button, greeting, divider.
- Automatisierungen: `GET /api/ext/automations` (name, trigger, status).
- Statistiken: `GET /api/ext/stats` (days[{day, sent, delivered}], open_rate, click_rate). Zustellqualität kommt bereits aus `/api/org/usage`.
- Rollen: `GET /api/ext/roles` (name, members); Versanddomains: `GET /api/ext/domains` (name, status); Tarif: `GET /api/ext/plan` (name, seats, seats_used).
- Kontakt-Erweiterungen: Notizen, benutzerdefinierte Felder, Kommunikationshistorie je Kontakt.
- Sprache Deutsch: `Locale` im Vertrag kennt nur `en` und `vi`. Deutsch wird bis zur Vertragsänderung nur lokal umgeschaltet und nicht gespeichert.

Bereits aus dem Vertrag angebunden: Benutzer (`/api/org/members`), Archiv und Spam (`/api/conversations?folder=`), Kontingente (`/api/org/usage`, `/api/org`), Branding (`/api/org`).

## Produkteinstieg, neue Arbeitsbereiche und Betreiberadministration (Stand Dezember 2026)

- Anmeldung: Die Seite `/login` leitet über den bestehenden Endpunkt `/auth/login` zu Ryh Identity. Gewünscht: Bestätigung, dass `/auth/login` an Ryh Identity (OIDC) weiterleitet und `return_to` respektiert.
- Registrierung und Organisationseinrichtung: `POST /api/signup` mit `{ display_name, email, org: { display_name, slug, kind (business|clubs|networks), default_locale, primary_color } }`, Antwort 202 und Bestätigungsmail. Die Oberfläche sendet erst, wenn `registrationOpen` in `src/lib/launch.ts` auf `true` gestellt wird (Marktstart). Slug-Prüfung als `GET /api/signup/slug?value=` wäre hilfreich.
- Organisationswechsel: nutzt bereits `memberships` aus `/api/me` und `POST /api/session/org`; Seite `/select-org`.
- Segmente: `GET/POST /api/ext/segments` (name, rule, members, updated_at); als Newsletter-Empfänger wählbar wie Gruppen.
- Veranstaltungseinladungen: `GET/POST /api/ext/events` (name, starts_at, recipients, status, blocks[]) plus Rückmeldungen (Zusage/Absage) je Kontakt.
- Anmeldeformulare: `GET/POST /api/ext/forms` (name, submissions, status, updated_at), öffentlicher Einbettungs-Endpunkt mit Double-Opt-in.
- Newsletter-Blöcke: zusätzlich spacer, columns, quote, event, social, footer; Stilfelder `align` (left|center) und `tone` (plain|soft|brand). Personalisierungsplatzhalter `{{salutation}}`, `{{first_name}}`, `{{last_name}}`, `{{org_name}}` ersetzt der Server je Empfänger; die Fußzeile braucht einen Server-Abmeldelink.
- Betreiberadministration (nur Ryh-Mitarbeiter, getrennt von Mandantenrechten): `GET /api/operator/me` (403 für alle anderen), `GET /api/operator/tenants|plans|deliverability|abuse|staff|audit` jeweils `{ items }` mit Feldern id, name, status, plan, members, sent_30d, created_at, email, role, actor, action, at. Die Oberfläche `/operator` hat ein eigenes Layout und wird nicht aus dem Mandanten-Arbeitsbereich verlinkt.

## Arbeitsplatz-Erweiterung (14.12.2026)
Alle Listen liefern { items: [...] } mit den Spalten aus src/components/mail/modules.tsx. Einstellungen: GET/PUT liefern bzw. nehmen das Objekt.
- GET/PUT /api/ext/vacation { enabled, starts, ends, subject, message, internal_only }
- GET/PUT /api/ext/forwarding { enabled, target, keep_copy } – Ziel per Bestätigungsmail
- GET/PUT /api/ext/notifications { new_mail, mentions, assignments, campaign_done, digest }
- POST /api/ext/dns/check { domain } → { checks: [{ type: MX|SPF|DKIM|DMARC, status: ok|missing|error, host?, expected? }] }
- GET/POST /api/ext/migrations { provider: zoho|google|microsoft|imap, scope, source } → Jobs { id, provider, status, progress, messages, duplicates_skipped }; Passwort/OAuth serverseitig
- GET/PUT /api/ext/ai { enabled, consent, features } – Server darf ohne enabled+consent+feature nichts an KI-Anbieter senden
- Listen: tags, snoozed, rules, quarantine, blocklist, shared, assignments, media, blocks, abtests, surveys, preferences, reports, mailboxes, aliases, lists

## Arbeitsfenster, Verfassen, Studio, Kontakte (14.12.2026, Runde 2)
- GET/PATCH /api/ext/conversations/{id} { starred, tags[], snoozed_until, assignee_id, state: open|in_progress|waiting|done, approval { status: pending|approved|rejected, approver_id } }
- POST /api/ext/conversations/{id}/snooze { until }
- GET/POST /api/ext/conversations/{id}/comments { body, mentions[user_id] } – nur intern, Erwähnte benachrichtigen
- GET /api/ext/conversations/{id}/history → { items: [{ id, actor, action, at }] }
- POST /api/ext/conversations/{id}/approval { approver_id, note }
- Suche: /api/conversations?q= soll Operatoren from:, to:, subject:, tag:, after:JJJJ-MM-TT, before:, has:attachment, is:starred, is:unread auswerten
- GET/PUT /api/ext/messages/{id}/options { priority: low|normal|high, send_at }
- GET /api/ext/sending/policy { undo_seconds } – Versand wird so lange zurückgehalten; POST /api/ext/messages/{id}/recall (409 wenn zu spät)
- GET /api/ext/signatures/{id} und /api/ext/templates/{id} → { html } bzw. { body_html }
- POST /api/ext/ai/run { action: write|reply|translate|summarise|improve|tone, context, text, ref_id?, tone?, language? } → { text }; Server prüft Freigabe aus /api/ext/ai
- POST /api/ext/{newsletters|campaigns|events}/test { to, … } und /schedule { …, send_at, recipient_timezone, follow_up { days, condition, subject }, fallbacks }; Blöcke mit audience werden nur dieser Gruppe/diesem Segment zugestellt; Server wiederholt die Prüfung
- GET/PUT /api/ext/contacts/{id}/profile { position, department, phone, groups[], custom_fields[{key,value}] }; GET/POST …/notes; GET …/history { items: [{ id, kind, subject, at }] }

## SaaS-Ausbau (14.12.2026, Runde 3)
- Einstieg: GET /api/me liefert 401 für Anonyme; das Frontend leitet dann von / auf /product (öffentliche Website), sonst auf die Anmeldung.
- POST /api/signup { display_name, email, org { display_name, slug, kind: business|freelancer|organisation|clubs|networks, legal_name, country, address, default_locale, timezone, primary_color?, secondary_color?, sender? { from_name, from_email, reply_to }, domain? }, migration? { provider }, invites[], later[] } – nur bei offener Registrierung; POST /api/signup/logo (multipart file) nach erfolgreichem Anlegen; later[] als Erinnerungen im Arbeitsbereich anzeigen
- Rollen: GET /api/ext/roles { items: [{ id, name, system, members, permissions[] }] }, PUT /api/ext/roles/{id} { permissions[] } – Rechtenamen wie Me.permissions; Systemrollen unveränderlich
- Sicherheit: GET/PUT /api/ext/security { require_mfa, session_hours, allowed_domains, external_approval, block_forwarding, attachment_policy: allow|scan|block_risky, audit_retention_days }
- Aufbewahrung: GET/PUT /api/ext/retention { trash_days, restore_days, mail_years, campaign_years, legal_hold, delete_after: never|archive|delete }
- Papierkorb: GET /api/ext/trash { items: [{ id, name, deleted_at }] }, POST /api/ext/trash/{id}/restore
- Abrechnung: GET /api/ext/invoices { items: [{ id, name, status, updated_at, download_url }] }, GET /api/ext/billing/addons { items: [{ id, name, description, active, requested }] }, POST /api/ext/billing/addons/{id}/request – Preise und Bedingungen ausschließlich serverseitig
- Delegation: GET/POST /api/ext/delegation { user_id, mode: read|send_as|on_behalf }, DELETE /api/ext/delegation/{id}; GET /api/ext/delegation/identities { current, items: [{ id, email, display_name, mode }] }; PATCH /api/ext/messages/{id}/options { identity_id } – Server prüft Berechtigung und setzt Sender/From korrekt (on_behalf: Sender-Header)
- Gemeinsame Entwürfe: GET/PUT /api/ext/messages/{id}/share { user_ids[] }, GET /api/ext/shareddrafts { items: [{ id, name, display_name, updated_at }] } – Versionskonflikte weiter über die bestehende Entwurfsversion
- ICS: POST /api/ext/messages/{id}/invite { ics, title, starts_at, ends_at, location } – Server hängt text/calendar; method=REQUEST an
- EML: GET /api/ext/messages/{id}/eml → message/rfc822
- vCard: POST /api/ext/contacts/vcard { contacts: [{ first_name, last_name, email, organisation, title, phone, salutation }] } → Importbericht; Dubletten und Einwilligung serverseitig
- Support: POST /api/ext/support { subject, message, context, page } – ohne Nachrichteninhalte
- Betreiber zusätzlich: GET /api/operator/quotas|subscriptions|domains|notices|health mit Feldern org, name, used, cap, plan, status, renews_at, domain, title, severity, component, latency_ms, score, at; alle nur nach serverseitiger Betreiberprüfung
