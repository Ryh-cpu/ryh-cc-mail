# RyhCC Mail – Auftrag CCM2: Betreiberkonsole (`/admin`)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 und CCM2-Organisation auf.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/admin.yaml` (Vertrag dieses Auftrags)

---

## 0. Worum es geht

Eine **Betreiberkonsole** für das RyhCC-Team innerhalb derselben Web-App unter **`/admin`**. Betreiber sehen alle
Organisationen (Mandanten) mit Kennzahlen, prüfen Zustellqualität, technische Fehler und Missbrauchsanzeichen, pflegen Tarife
(ohne Preise) und führen Betreiberaktionen aus (Versand anhalten/fortsetzen, Versandmodus, Aufwärmstufe, Tarif, Grenzen,
Marketing-Freigabe, Feature-Schalter, Sitzungen beenden, Domains, Änderungsanträge). Jede Aktion verlangt einen **Grund**;
heikle Aktionen zusätzlich eine **Bestätigungsphrase**.

Es gelten **alle Regeln aus CCM1 unverändert**, insbesondere:
- **Du baust nur die Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an fremde Dienste (auch nicht an Ryh Identity, Resend oder RyhPay).
- Alle Aufrufe relativ (`/api/admin/...`) über den einen API-Client (`src/lib/api.ts`), `credentials: "same-origin"`, `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE.
- Typen aus dem Vertrag erzeugen (beide Dateien). Keine erfundenen Felder oder Endpunkte; Fehlendes in `docs/api-wuensche.md`.
- Keine Beispieldaten, keine Knöpfe, die Erfolg vortäuschen. Mock-Adapter nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- Kein `localStorage`/`sessionStorage` für Inhalte der Konsole (auch keine Filter mit Organisationsnamen); Filter dürfen in der URL stehen (Query-Parameter), aber **nie Gründe oder Bestätigungsphrasen**.
- Strenge CSP: keine Inline-Skripte, keine externen Ressourcen (Schriften, Icons, Karten) – alles gebündelt.
- **Die Sicherheit entscheidet der Server.** Die Oberfläche blendet nur aus; jede Aktion prüft der Server erneut.
- Diagramme: **recharts** (schon in den Abhängigkeiten). Keine weitere Diagramm-Bibliothek.

## 1. Sichtbarkeit und Zugang

- Nach dem Laden der App (angemeldet, `GET /api/me` 200) **einmal** `GET /api/admin/me` abfragen (Query-Key `["admin","me"]`, `retry: false`, `staleTime` 5 min):
  - **200** → Betreiber. Im Benutzermenü erscheint der Eintrag **„Operator console“** (Icon Schild) → `/admin`. In der Konsole oben rechts ein Etikett mit `role` (`operator_admin` „Admin“, `operator_support` „Support“, `operator_readonly` „Read-only“).
  - **404** → kein Betreiber. **Nichts anzeigen**, keinen Fehler, keinen Hinweis, dass es eine Konsole gibt. Aufruf von `/admin*` → normale 404-Seite der App.
  - **403 `mfa_required`** → Menüeintrag erscheint; `/admin` zeigt nur eine Karte: „Two-factor sign-in required. Sign out and sign in again with your second factor or passkey in Ryh Identity.“ Knopf „Sign out“ (`POST /auth/logout`, dann `logout_url`). Keine weiteren Aufrufe.
- Jeder spätere `/api/admin/*`-Aufruf, der 404 mit `not_found` **auf Listen-/me-Ebene** liefert (z. B. Rolle entzogen), → Konsole verlassen, `["admin"]`-Cache leeren, zurück zu `/`. 404 auf Detailseiten (unbekannte Organisation) → „Not found“ innerhalb der Konsole.
- `me.can_write = false` → **alle Aktionsknöpfe ausblenden** (nicht nur deaktivieren) und oben ein dezentes Band „Read-only access“. `me.can_see_members = false` → im Organisationsdetail nur Mitgliederzahlen je Rolle.
- Die Konsole hat **eigenes Layout** (eigene linke Navigation, dunkle Kopfleiste mit Text „RyhCC Mail · Operator“), damit sie nie mit der Mandantenansicht verwechselt wird. Kein Branding der Organisation in der Konsole. Link „Back to app“ oben links.

## 2. Routen

| Route | Inhalt | API |
|---|---|---|
| `/admin` | weiter zu `/admin/orgs` | – |
| `/admin/orgs` | Organisationen (Tabelle mit Filtern) | `GET /api/admin/orgs` |
| `/admin/orgs/:orgId` | Organisationsdetail mit Tabs (`?tab=`) | `GET /api/admin/orgs/{org_id}` |
| `/admin/domains` | Absenderdomains | `GET /api/admin/domains` |
| `/admin/plans` | Tarife (Editor, Historie) | `GET /api/admin/plans`, `PUT /api/admin/plans/{plan_id}`, `GET …/history` |
| `/admin/requests` | Änderungsanträge | `GET /api/admin/change-requests` |
| `/admin/quality` | Zustellqualität (Dashboard) | `GET /api/admin/quality` |
| `/admin/usage` | Verbrauch | `GET /api/admin/usage` |
| `/admin/errors` | Technische Fehler | `GET /api/admin/errors` |
| `/admin/abuse` | Missbrauchsschutz | `GET /api/admin/abuse` |
| `/admin/audit` | Betreiberprotokoll | `GET /api/admin/audit` |

**Layout:** Desktop-first.
- **Desktop (≥ 1200 px):** feste linke Navigation (Einträge wie Tabelle oben, Zähler-Badges: offene Anträge aus `GET /api/admin/change-requests`, Anzahl `abuse.over_thresholds + abuse.emergency_brakes`), Inhalt bis 1440 px breit, dichte Tabellen (Zeilenhöhe 40 px), Spalten ein-/ausblendbar.
- **Tablet (768–1199 px):** Navigation als Icon-Leiste (einklappbar), Tabellen horizontal scrollbar mit fixierter erster Spalte (Organisation).
- **Handy (< 768 px):** Navigation als Menü hinter einem Knopf oben links; Tabellen werden zu **Karten** (Name, Status-Etiketten, 3 wichtigste Zahlen); Dialoge als Vollbild-Sheet von unten. Alle Aktionen bleiben erreichbar (Notfall vom Handy aus: Versand anhalten).
- Touch-Ziele mindestens 44 px. Prüfen in 375×812, 768×1024, 1024×768, 1440×900.

## 3. Sprache

- Alle Texte in `src/i18n/en.json`, `de.json`, `vi.json` unter dem Präfix `admin.*`. **Du füllst Englisch und Deutsch vollständig**, `vi.json` bekommt die Schlüssel mit leeren Werten (Fallback Englisch). `npm run i18n:check` bleibt grün.
- Technische Werte (org_id, plan_id, Fehlercodes, `component`, `code`, Aktionsnamen) werden **nicht übersetzt**, aber für bekannte Werte gibt es lesbare Etiketten (Abschnitt 9) mit dem technischen Wert im Tooltip.
- Zahlen/Datum mit `Intl` in der aktiven Sprache. **Zeiten in der Konsole in UTC** mit Kennzeichnung „UTC“ (Tagesreihen sind UTC-Tage); im Tooltip zusätzlich lokale Zeit.
- Raten kommen als Anteil 0–1 → als Prozent mit 2 Nachkommastellen anzeigen (`0.0008` → „0.08 %“); `null` → „–“.

## 4. Organisationen (`/admin/orgs`)

**Filterleiste** (Werte in der URL): Suche `q` (org_id/Name, 300 ms entprellt), Status (`onboarding|active|paused|ended`), Versandmodus (`locked|internal_only|live`), „Paused only“ (`paused=true`), Tarif (`plan_id`, Auswahl aus `GET /api/admin/plans`), Marketing (an/aus). Knopf „Reset filters“.

**Tabelle** (`items`, „Load more“ mit `next_cursor`, `limit=50`):
| Spalte | Quelle | Darstellung |
|---|---|---|
| Organisation | `display_name`, darunter `org_id` (mono, klein) | Klick → Detail |
| Status | `status`, `paused`, `paused_reason` | Etiketten: active grün, onboarding grau, paused orange, ended dunkelgrau; bei `paused` zusätzlich Etikett mit Grund (`operator` „Paused by operator“, `bounce_rate`/`complaint_rate` rot „Emergency brake“) |
| Modus | `sending_mode` | locked grau, internal_only blau „Test only“, live grün |
| Tarif | `plan_id` | Text |
| Aufwärmen | `warmup_stage`, `warmup_held` | „Stage 3“, bei held Schloss-Icon + Tooltip `warmup_reason` |
| Marketing | `marketing_enabled` | Häkchen |
| Mitglieder / Kontakte | `members`, `contacts` | Zahlen |
| Heute | `sends_today` / `daily_cap` | Mini-Balken, ab 80 % orange, ab 100 % rot |
| Monat | `sends_month` / `monthly_cap` | Mini-Balken wie oben |
| Bounces 7 T / 30 T | `quality.bounce_rate_7d`, `…_30d` | Prozent; ≥ 2 % orange, ≥ 4 % rot; Stichprobe `sent_7d` im Tooltip, < 50 → grau „small sample“ |
| Beschwerden 7 T / 30 T | `quality.complaint_rate_7d`, `…_30d` | Prozent; ≥ 0,05 % orange, > 0,08 % rot |
| Zuletzt aktiv | `last_activity` | relativ („3 h ago“), Tooltip absolut |

Sortierung clientseitig innerhalb der geladenen Einträge (Server liefert nach `org_id`). Zeilenmenü (nur `can_write`): Pause/Resume, Change mode…, Open detail.

## 5. Organisationsdetail (`/admin/orgs/:orgId`)

Kopf: Anzeigename, `org_id` (mit Kopieren), Status-/Modus-/Tarif-Etiketten wie in der Tabelle, „Created“. Rechts Aktionsleiste (nur `can_write`): **Pause sending** bzw. **Resume sending**, **Actions ▾** (alle Aktionen aus Abschnitt 8). Hinweis: Das Öffnen des Details wird protokolliert („Your access is logged.“ klein unter dem Kopf).

Tabs (`?tab=`):
1. **Overview** – Kacheln: Heute/Monat (Balken mit Grenze), Aufwärmstufe (+held/Grund), Qualität 7 T und 30 T (Bounces, Beschwerden, Stichprobe), letzte Aktivität. Darunter Diagramm **„Last 30 days“** aus `usage_series` (recharts `ComposedChart`: gestapelte Balken delivered/bounced/complained/failed, Linie `billed`). Leere Reihe → „No sending in the last 30 days“.
2. **Settings** – nur lesen aus `settings`: Sprache, Zeitzone, Farbe (Farbfeld), Impressum (`legal_*`, fehlende Felder als gelbes „missing“ – Hinweis: für Newsletter Pflicht), Identity-Organisation, `billing_ref` („RyhPay customer“), Live-Freigabe (`live_approved_by/at`), Marketing-Freigabe (`marketing_approved_by/at`).
3. **Senders & domains** – Tabelle aus `senders`: Absendername, Adresse, Reply-To, Domain, `domain_status` (verified grün / pending gelb / failed rot), Standard-Etikett, „API key stored“ (`has_api_key`), letzte Prüfung `last_check` (SPF/DKIM/DMARC als drei Punkte pass grün, fail rot, missing orange, unknown grau; Quelle, wer, wann). Aktionen: **Mark verified**, **Record DNS check** (Abschnitt 8).
4. **Limits & plan** – Tabelle „Effective“ (`limits.effective`: Tag, Stunde, Monat, verbraucht, Reset), „Organisation overrides“ (`limits.org`), „Plan“ (`limits.plan`: Name, Version, Grenzen, `price_ref`). Aktionen: **Change plan**, **Edit limits**, **Set warm-up stage**.
5. **Features** – Liste aller Schlüssel aus `features.effective` plus bekannte Schlüssel (Abschnitt 9) mit Schalter-Anzeige: „Plan“ (Wert aus dem Tarif), „Override“ (aus `features.overrides`, mit wer/warum/wann), „Effective“. Aktion je Zeile: **Force on / Force off / Use plan** → Dialog mit Grund.
6. **Members** – bei `can_see_members` Tabelle aus `members` (Name, E-Mail, Rolle, Status, letzte Anmeldung), sonst nur `members_by_role` als Zahlen. Nur lesen (Mitglieder verwalten Organisationen selbst). Aktion: **Sign out all sessions** (Abschnitt 8).
7. **Requests** – `change_requests` (Art, Status, Payload lesbar: sender_change → Name/Reply-To/Notiz; plan_change → Tarif; org_deletion → roter Hinweis), Aktionen bei `pending`: **Apply** / **Reject**.
8. **Operator log** – `operator_actions` (Zeit, Betreiber, Aktion lesbar, Grund, Details aufklappbar als Schlüssel/Wert-Liste) und darunter `ops_events` dieser Organisation (wie Abschnitt 11). Link „Full log“ → `/admin/audit?org_id=…`.

## 6. Domains (`/admin/domains`)

Filter `status` (verified/pending/failed). Tabelle: Domain, Organisation (Link), Absenderadresse, Status, Standard, Provider-Team, letzte DNS-Prüfung (drei Punkte + Datum), angelegt. Aktionen (nur `can_write`): **Mark verified** (Dialog mit Grund, Hinweis „Only after the domain shows as verified in the Resend team dashboard.“), **Record DNS check** (Dialog: SPF/DKIM/DMARC je Auswahl pass/fail/missing/unknown, Quelle manual/ops, Notiz bis 300 Zeichen; kein Grund nötig). Hinweis-Box: „DNS results are recorded manually for now; automatic checks will fill this list later.“

## 7. Tarife (`/admin/plans`)

**Liste** (Karten oder Tabelle): Name, `plan_id`, aktiv/inaktiv, Version, Organisationen (`orgs`), Monatsgrenze, Tagesgrenze, Mitglieder, Kontakte, Speicher (menschenlesbar, Basis 1024), Features als kleine Etiketten, `price_ref`. **Keine Preise, keine Währungen, keine Beträge** – nirgends.

**Editor** (Seitenpanel rechts, auf dem Handy Vollbild; nur `can_write`, sonst nur lesen):
- Neuer Tarif: Knopf „New plan“ → Feld `plan_id` (Muster `^[a-z][a-z0-9_-]{1,39}$`, danach nicht änderbar).
- Felder: Name (2–80), Aktiv (Schalter; Erklärung „Inactive plans cannot be assigned to new organisations. Existing assignments stay.“), Monatsgrenze E-Mails (Pflicht, ≥ 0), Tagesgrenze (optional, leer = keine), Max. Mitglieder / Max. Kontakte / Speicher (leer = unbegrenzt; Speicher-Eingabe in MB/GB, gesendet in Bytes), **Features** als Schalterliste der bekannten Schlüssel (Abschnitt 9) plus „Add feature key“ (Muster `^[a-z][a-z0-9_]{1,39}$`), **RyhPay reference** (`price_ref`, Freitext `^[A-Za-z0-9_.:/-]{1,100}$`, Hinweis „Product or price ID in RyhPay. Prices are managed in RyhPay only.“; leer = `null`).
- Speichern → Dialog **Grund** (Pflicht) → `PUT /api/admin/plans/{plan_id} { reason, plan: { nur geänderte Felder } }`. Antwort `changed = false` → Toast „No changes“. Sonst Toast „Saved as version {version}“. Hinweis im Dialog, wenn `orgs > 0`: „This plan is used by {orgs} organisations. Changes apply to them immediately.“
- **Historie** (Tab im Panel): `GET …/history` – Versionen mit Zeit, wer (`changed_by`: `operator:Name` → Name; `sql:…` → „Script“), Grund und **Unterschiede zur Vorversion** (Felder, alt → neu, aus `snapshot` berechnet; `updated_at`, `updated_by`, `version`, `created_at` ignorieren).
- Fehler `invalid` → Feldfehler aus `details.fields` (`invalid`, `required`, `unknown`).

## 8. Aktionsdialoge (nur `can_write`)

Gemeinsame Regeln für **jeden** Dialog:
- Pflichtfeld **„Reason“** (mehrzeilig, 5–500 Zeichen, Zähler). Hinweis: „Stored in the operator log. Not shown to the organisation.“ Knopf erst aktiv, wenn gültig.
- Zusammenfassung „What will happen“ in einem Satz und die betroffene Organisation (Name + `org_id`) gut sichtbar.
- **Bestätigungsphrase** (wo verlangt): Eingabefeld „Type {phrase} to confirm“, die Phrase steht darüber in Mono-Schrift; Knopf erst aktiv bei exakter Übereinstimmung (Groß/Klein beachten). Nicht vorausfüllen, kein Kopieren-Knopf.
- Gefährliche Aktionen mit rotem Primärknopf. Nach Erfolg: Toast, betroffene Queries neu laden (`["admin","orgs"]`, Detail, ggf. Pläne/Domains/Anträge). Bei Fehler Dialog offen lassen, Meldung im Dialog.

| Aktion | Endpunkt | Felder | Bestätigung |
|---|---|---|---|
| Pause sending | `POST /api/admin/orgs/{id}/pause` | reason | – (Erklärung: „No emails will be sent. Members can still sign in.“) |
| Resume sending | `POST …/resume` | reason | – ; ist `paused_reason` `bounce_rate`/`complaint_rate`: gelbe Warnung „This clears the emergency brake. Check delivery quality first.“ mit Link zum Overview-Tab |
| Change sending mode | `POST …/sending-mode` | mode (locked / internal_only / live), bei live zusätzlich `approved_by` (Name der freigebenden Person) | live: `LIVE {org_id}`; Checkliste vor dem Feld (nur Anzeige): „Data processing agreement signed“, „Domain verified“, „Tests passed“. Fehler `sender_unverified` → „The default sender domain is not verified.“ |
| Set warm-up stage | `POST …/warmup` | stage 1–10 (Auswahl mit Tagesgrenze je Stufe: 150, 250, 400, 700, 1000, 1500, 2000, 3000, 5000, 7500) | – |
| Change plan | `POST …/plan` | plan_id (nur aktive Tarife) | – ; Antwort `result.warnings` (`members_over_limit`, `contacts_over_limit`, `storage_over_limit`) als gelbe Hinweise nach dem Speichern |
| Edit limits | `PATCH …/limits` | `limits`: nur geänderte Felder; contract_daily_cap und monthly_cap_override mit „Use default“ (= `null`) | – |
| Enable marketing | `POST …/marketing` `{enabled:true}` | approved_by | `MARKETING {org_id}`; Checkliste (Anzeige): Double-opt-in, One-click unsubscribe, suppression list, legal details complete (aus `settings`, fehlende rot markieren) |
| Disable marketing | `POST …/marketing` `{enabled:false}` | – | – |
| Feature override | `PUT …/features/{feature}` | enabled true / false / null (Use plan) | – |
| Sign out all sessions | `POST …/revoke-sessions` | – | `{org_id}`; Toast „{n} sessions ended“ (`result.sessions_revoked`) |
| Mark domain verified | `POST /api/admin/domains/{sender_id}/verify` | reason | – |
| Record DNS check | `POST /api/admin/domains/{sender_id}/checks` | spf, dkim, dmarc, source, note | – (kein Grund) |
| Apply request | `POST /api/admin/change-requests/{id}/decide` `{decision:"apply"}` | reason | bei `org_deletion`: `END {org_id}` und roter Text „The organisation is ended: nobody can sign in or send anymore.“ |
| Reject request | `… {decision:"reject"}` | reason | – |

Fehler `confirm_mismatch` → Text „The confirmation does not match.“ (die erwartete Phrase steht in `details.expected`; nur anzeigen, wenn sie sich von der angezeigten unterscheidet). `org_ended` → „This organisation has ended. Only signing out sessions is possible.“

## 9. Lesbare Etiketten

- **Features:** `campaigns` Campaigns/Newsletter, `automation` Automations, `events` Events, `tracking` Tracking, `custom_fields` Custom fields, `forms` Forms, `api_access` API access, `inbox` Inbox, `attachments` Attachments, `contacts_import` Contact import. Unbekannte Schlüssel: technischer Name.
- **Pausengründe:** `operator` Paused by operator, `bounce_rate` Emergency brake: bounces, `complaint_rate` Emergency brake: complaints.
- **Betreiberaktionen** (Protokoll): `admin.org.pause`, `admin.org.resume`, `admin.org.sending_mode`, `admin.org.warmup_stage`, `admin.org.plan`, `admin.org.limits`, `admin.org.marketing`, `admin.org.feature`, `admin.org.revoke_sessions`, `admin.domain.verified`, `admin.domain.checked`, `admin.change_request.apply`, `admin.change_request.reject`, `admin.plan.created`, `admin.plan.updated`, Lesezugriffe `admin.view.*` („Viewed …“), Skriptaktionen `org.mode`, `org.marketing`, `plan.assigned`, `plan.defined`, `limits.set`, `member.set`, `operator.added`, `operator.role`, `operator.disable`, `operator.enable`, `change_request.applied`, `change_request.rejected`, `billing.exported`. Unbekannte: technischer Name.
- **ops_events-Codes:** `quality/complaint_rate_high` „Complaint rate above 0.08 %“, `quality/complaint_rate_elevated` „Complaint rate above 0.05 %“, `quality/bounce_rate_high` „Bounce rate above 4 %“, `quality/bounce_rate_elevated` „Bounce rate above 2 %“, `quality/emergency_brake` „Emergency brake active“, `worker/admin_quality_round_failed` „Quality aggregation failed“. Alle anderen: `component/code` technisch.

## 10. Zustellqualität (`/admin/quality`) und Verbrauch (`/admin/usage`)

**Qualität:** Zeitraum-Auswahl 7 / 30 / 90 Tage (`days`).
- Kacheln oben: gesendet, zugestellt (Anteil), Bounces (Anteil), Beschwerden (Anteil) über den Zeitraum, berechnet aus `series`.
- Diagramm 1 (recharts `AreaChart`, gestapelt): delivered / bounced / complained / failed / suppressed je Tag.
- Diagramm 2 (`LineChart`): `bounce_rate` und `complaint_rate` je Tag (zwei Y-Achsen, Prozent), mit gestrichelten Referenzlinien aus `thresholds` (`bounce_warn` 2 %, `bounce_brake` 4 %, `complaint_warn` 0,05 %, `complaint_brake` 0,08 %).
- Tabelle `by_org` (sortiert wie geliefert: höchste Beschwerderate zuerst): Organisation (Link), gesendet, zugestellt %, Bounces %, Beschwerden %, failed, suppressed; Farbregeln wie in Abschnitt 4; Zeilen unter `min_sample` grau mit „small sample“.
- Fußnote: „Updated hourly · last update {updated_at}“ (UTC).
- Farben: zugänglich, nicht nur Farbe (Muster/Legende), Dunkelmodus beachten.

**Verbrauch:** Kacheln aus `totals` (Organisationen nach Status und Modus, Mitglieder, Kontakte, reserviert heute/Monat, gesendet Monat, empfangen Monat), Balkendiagramm `series` (gesendet/empfangen je Tag), Tabelle `by_plan`, Tabelle `top_orgs` (verbraucht/Grenze Monat mit Balken, `month_ratio` ≥ 0,9 rot). Keine Preise.

## 11. Technische Fehler (`/admin/errors`)

- Filter: Zeitraum (1/7/30 Tage), Stufe (info/warn/error), Komponente (Auswahl aus `summary`), Organisation (`org_id`-Eingabe).
- Oben `summary` als kleine Kacheln je Komponente mit Stufe (Farbe) und Vorkommen.
- Tabelle: Stufe (Etikett: error rot, warn orange, info blau), Komponente, Code (lesbar laut Abschnitt 9, sonst technisch), Organisation (Link oder „–“), Anzahl `count`, zuerst/zuletzt gesehen, Tag. „Load more“ über `next_cursor`.
- Erklärung oben: „Errors are counted once per component, code, organisation and day.“ Keine Aktionen (nur lesen).

## 12. Missbrauchsschutz (`/admin/abuse`)

Eine Seite mit Abschnitten (leer → ruhiger Text „Nothing unusual.“):
1. **Over thresholds** (`over_thresholds`): Organisation, Gründe als Etiketten (`bounce_rate`, `complaint_rate`, `monthly_usage`), Raten, Monatsanteil. Schnellaktion **Pause sending** (Dialog aus 8).
2. **Emergency brakes** (`emergency_brakes`): Organisation, Grund, seit. Schnellaktionen Overview öffnen / **Resume sending** (mit Warnung aus 8).
3. **Rejected sends** (`rejected_sends`, `rejected_by_api`): Status/Grund/Anzahl bzw. Code/Organisation/Anzahl.
4. **Unsubscribe spikes** / **Complaint spikes**: Organisation, letzte 24 h, Tagesschnitt 30 T, Faktor.
5. **Large imports** (`large_imports`): Organisation, Zeilen, Kontaktgrenze des Tarifs, Status, Zeit.
6. **Rate limit hits** (`rate_limit_hits`).
Erklärung je Abschnitt in einem Satz (Schwellen wie im Vertrag beschrieben).

## 13. Änderungsanträge (`/admin/requests`) und Protokoll (`/admin/audit`)

- **Anträge:** Filter Status (Standard `pending`, „All“ = `status=all`). Tabelle Organisation, Art, Inhalt (lesbar), gestellt am, Status, entschieden von/am, Notiz. Aktionen Apply/Reject (Abschnitt 8). Badge in der Navigation = Anzahl offener Anträge.
- **Protokoll:** Filter Organisation, Schalter „Include views“ (`views=true`). Tabelle Zeit (UTC), Betreiber (`actor`), Organisation, Aktion (lesbar), Ziel, Grund, Details aufklappbar. „Load more“ über `next_cursor`. Kein Export, kein Löschen.

## 14. Fehlercodes

| Code | Status | Text (en) |
|---|---|---|
| `not_found` | 404 | Listen/me: Konsole verlassen (Abschnitt 1); Detail: „Not found.“ |
| `mfa_required` | 403 | „Two-factor sign-in required.“ (Abschnitt 1) |
| `forbidden` | 403 | „Your operator role cannot do this.“ |
| `invalid` | 422 | Feldfehler aus `details.fields`; `reason` → „Please enter a reason (5–500 characters).“ |
| `confirm_mismatch` | 409 | „The confirmation does not match.“ |
| `sender_unverified` | 409 | „The default sender domain is not verified.“ |
| `org_ended` | 409 | „This organisation has ended.“ |
| `request_closed` | 409 | „This request is already closed.“ |
| `csrf` | 403 | allgemeiner Fehler, Seite neu laden |
| andere | – | allgemeiner Text mit „Retry“ |

## 15. Abnahme (prüft Claude am Server)

- Build fehlerfrei, `i18n:check` grün (en/de vollständig, vi Schlüssel vorhanden).
- Als Nicht-Betreiber: kein Menüeintrag, `/admin` zeigt die normale 404-Seite, nur ein Aufruf `GET /api/admin/me` (404) im Netzwerk.
- Als `operator_readonly`: keine Aktionsknöpfe sichtbar, keine Mitgliederlisten; als `operator_support`: Mitglieder sichtbar, keine Aktionen.
- Jede Aktion verlangt einen Grund; `live`, Marketing an, Sitzungen beenden und Organisation beenden verlangen die exakte Phrase.
- Keine Preise/Beträge/Währungen irgendwo; `price_ref` nur als Referenzfeld.
- Alle Seiten auf 375 px, 768 px und 1440 px bedienbar; Tabellen am Handy als Karten; „Pause sending“ vom Handy aus erreichbar.
- Kein Aufruf außer `/api/*` und `/auth/*`; keine Inhalte der Konsole in Web Storage.

## 16. Reihenfolge

1. Zugang (`/api/admin/me`, Menüeintrag, MFA-Karte, eigenes Layout, Navigation)
2. Organisationen (Tabelle, Filter) und Detail (Tabs Overview, Settings, Senders, Limits, Members, Requests, Operator log)
3. Aktionsdialoge (Abschnitt 8)
4. Tarife (Liste, Editor, Historie) und Features-Tab
5. Qualität, Verbrauch
6. Fehler, Missbrauch, Anträge, Protokoll, Domains

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist.
