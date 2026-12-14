# RyhCC Mail – Auftrag CCM3: Anmeldeformulare und Automationen

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 und CCM2 auf (`ccm1-versandoberflaeche.md`, `ccm1-nachtrag-1-design.md`, `ccm2-*.md`); alle dortigen Regeln gelten unverändert weiter.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/automation.yaml` (Vertrag für diesen Auftrag)
- `ryh-cc-mail/api/fragments/contacts.yaml` (Gruppen, Kontakte – für Auswahllisten)

---

## 0. Worum es geht

Organisationen können jetzt
1. **Anmeldeformulare** für ihren Newsletter erstellen und auf ihrer eigenen Website einbetten (iframe oder HTML-Code). Wer sich einträgt, bekommt immer eine Bestätigungsmail (Double-Opt-in). Erst nach dem Klick auf den Bestätigungslink gilt die Einwilligung.
2. **Automationen** bauen: Mails, die bei einem Ereignis automatisch an einzelne Kontakte gehen – z. B. eine Willkommensmail, wenn jemand in eine Gruppe kommt, ein Geburtstagsgruß oder eine Erinnerung vor einem Termin.

Wichtig für das Verständnis (bitte in der Oberfläche so erklären):
- Der **Server** entscheidet bei jedem einzelnen Versand neu, ob er erlaubt ist (Versandmodus, Einwilligung, Sperrliste, Kontingente, Rechte der verantwortlichen Person). Die Oberfläche zeigt nur an und erklärt.
- Eine Automation verschickt nie sofort beim Speichern. Erst nach **„Activate“** werden neue Ereignisse erkannt; frühere Ereignisse werden **nicht** nachgeholt.
- Es gibt zwei Arten: **„Regular“** (normale, persönliche Mitteilungen an Mitglieder, Partner usw. – z. B. Willkommensmail an neue Mitglieder) und **„Marketing“** (Newsletter-artig; nur mit Newsletter-Freischaltung und nur an Kontakte mit Einwilligung, mit Abmeldelink).

**Arbeitsteilung und Grundsätze wie in CCM1/CCM2:**
- Du baust **nur die Oberfläche**. Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an Resend oder andere Dienste. Nicht veröffentlichen.
- Die **öffentliche Formularseite** (`/f/...`) rendert der **Server**. Du baust sie **nicht** nach. In der Oberfläche gibt es nur Editor, Vorschau (vom Server geliefertes HTML) und Einbettungscode.
- Keine Beispieldaten, keine erfundenen Zahlen, keine Knöpfe, die Erfolg vortäuschen. Ist etwas laut API gesperrt, zeigt die Oberfläche einen ruhigen Hinweis mit Grund.
- Alle Aufrufe über den bestehenden API-Client (`src/lib/api.ts`, `X-CCM-Request: 1`, Fehlerbehandlung, 401). Typen aus den Verträgen erzeugen (`openapi.yaml` + `fragments/automation.yaml` + `fragments/contacts.yaml`). Erfinde keine Felder oder Endpunkte; Wünsche in `docs/api-wuensche.md`.
- Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` (dynamischer Import), mit Band „MOCK DATA – not connected“.
- Keine Öffnungs- oder Klickmessung (wie CCM2).

## 1. Technik (Ergänzungen)

- Mail-Texte in Versandschritten: derselbe **TipTap**-Editor wie im Composer/Kampagnen (gleiche Werkzeugleiste, gleiche Platzhalter-Chips `{{first_name}}`, `{{last_name}}`, `{{full_name}}`, `{{salutation}}`, `{{email}}`, `{{org_name}}`). Für Automationen mit Auslöser „Scheduled for contact“ zusätzlich ein Chip **„Context value…“**, der `{{ctx.<key>}}` einfügt (Eingabe des Schlüssels: Kleinbuchstaben, Ziffern, `_`; Liste der üblichen Schlüssel aus der Vorlage „Reminder“: `title`, `date`).
- Vorschau des Formulars: `POST /api/forms/preview` liefert vollständiges HTML → **`<iframe sandbox="" srcdoc=...>`**, ohne jede `allow-*`-Freigabe (wie Mail-Vorschau in CCM1). Breite umschaltbar: Desktop (560 px Inhalt), Tablet, Phone (375 px).
- Kopieren in die Zwischenablage: `navigator.clipboard.writeText`, mit Rückmeldung „Copied“ (Toast, 2 s). Fallback: Text markiert anzeigen.
- Code-Anzeige: `<pre><code>` mit Monospace, horizontal scrollbar; **kein** Syntax-Highlighting-Paket nötig.
- Ablaufdarstellung der Schritte: eigene Komponenten (Karten untereinander mit Verbindungslinie), **keine** Diagramm-/Flow-Bibliothek. Umordnen mit Pfeil-Knöpfen „Move up/down“ (tastaturbedienbar); Drag & Drop optional zusätzlich mit `@dnd-kit` (fest versioniert), nie als einziger Weg.
- Zeitangaben: Zeitzone der Organisation aus `GET /api/automations/features` (`timezone`), Anzeige mit `Intl.DateTimeFormat`.

## 2. Sprache (i18n)

- Neue Schlüssel in `en.json` (maßgeblich), `de.json` (vollständig auf Deutsch) und `vi.json` (Schlüssel vollständig, Werte dürfen leer bleiben). `npm run i18n:check` muss grün sein.
- Sauber unterscheiden:
  - **Sprache der Oberfläche** (i18n).
  - **Sprachen des Formulars**: Ein Formular wird in jeder Sprache angeboten, für die ein Einwilligungstext hinterlegt ist (`consent_text.en/de/vi`). Eigene Texte (`texts.<sprache>.title/intro/button/success`) sind optional; leer = Standardtext des Servers.
  - **Sprachfassungen eines Versandschritts** (`locale_variants` en/de/vi): Inhalt der Mail je nach Sprache des Kontakts.

## 3. Navigation, Freischaltung, Rechte

- Neuer Menüpunkt **„Automations“** mit zwei Reitern: **„Automations“** und **„Sign-up forms“**. Reihenfolge im Menü: Compose, Inbox, Sent, Drafts, Campaigns, **Automations**, Contacts, Statistics, Settings. Am Handy unter „More“.
- Beim Start und beim Organisationswechsel `GET /api/automations/features` laden (TanStack Query, Schlüssel je Organisation).
  - `enabled: false` → Menüpunkt mit Schloss. Seite zeigt nur eine Erklärkarte (Text je `reason`, siehe 8). Formulare bleiben sichtbar und nutzbar (sie hängen nicht an der Freigabe).
  - `sending_mode: "locked"` → gelbes Band „Sending is locked for your organisation. Automations wait and sign-up forms are offline until sending is enabled.“
  - `sending_mode: "internal_only"` → blaues Band „Test mode: automated emails and confirmation emails only go to approved test addresses. Other contacts are skipped.“
  - `marketing_enabled: false` → Art „Marketing“ im Editor sichtbar, aber deaktiviert mit Hinweis „Newsletter module not enabled for your organisation.“
- Rechte (aus `me.permissions` bzw. `features.can_write` / `features.can_manage_forms`):
  - `automation.read` (alle Rollen): alles ansehen, Statistik, Läufe, Einbettungscode, Vorschau.
  - `automation.write` (owner, admin): Automationen anlegen, ändern, aktivieren, pausieren, löschen, Kontakte einschreiben, Läufe abbrechen, Testversand.
  - `forms.write` (owner, admin): Formulare anlegen, ändern, pausieren, löschen.
  - Ohne Recht: Knöpfe **nicht** anzeigen (nicht nur deaktivieren); Editoren schreibgeschützt.

## 4. Anmeldeformulare

### 4.1 Liste („Sign-up forms“)
- `GET /api/forms` (Cursor-Paginierung „Load more“).
- Desktop: Tabelle mit Name, Status (Badge „Active“ grün / „Paused“ grau), Sprachen (Kürzel), Anmeldungen heute, Bestätigt (30 Tage), Ausstehend, Abgewiesen, Zuletzt geändert. Tablet: Karten zweispaltig. Phone: Karten einspaltig mit Name, Status, „Confirmed 30 d“.
- Knopf **„New form“** (nur `forms.write`). Leerer Zustand: kurze Erklärung + Knopf.
- Zeilenaktionen: Open, Embed code, Pause/Activate (`PATCH status`), Delete (Bestätigungsdialog: „Existing contacts and consents are kept.“).

### 4.2 Editor (zweispaltig; Tablet/Phone: Reiter „Settings“ / „Preview“)
Links die Einstellungen, rechts die **Live-Vorschau** (bei jeder Änderung 400 ms entprellt `POST /api/forms/preview`, Sprachumschalter über der Vorschau, Gerätebreite Desktop/Tablet/Phone).

Abschnitte:
1. **Basics**: Name (Pflicht, intern), Standard-Sprache.
2. **Fields**: E-Mail (immer Pflicht, nicht abschaltbar, als feste Zeile anzeigen), Vorname, Nachname, Bevorzugte Sprache – je Segmentschalter „Off / Optional / Required“.
3. **Consent** (Pflicht): Je Sprache (Reiter en/de/vi) ein Textfeld für den Einwilligungstext (10–2000 Zeichen), dazu **„Text version“** (Pflicht, z. B. `newsletter-2026-12`). Hinweis: „Change the version whenever you change the wording. The version is stored with each consent.“ Darunter fester Hinweis (nicht abschaltbar): „Double opt-in is always on: people receive a confirmation email and are only subscribed after they click the link.“
4. **Texts** (optional, je Sprache): Titel, Einleitung, Knopftext, Erfolgsmeldung. Platzhaltertext im Feld = Standardtext des Servers („leave empty for default“).
5. **After confirmation**: Gruppen (Mehrfachauswahl aus `GET /api/contact-groups`, max. 20), Schlagworte (max. 20), Beziehung für neue Kontakte (Member, Volunteer, …; Hinweis: „Needed if regular automations should email these contacts.“). Erklärung: „Groups are assigned after the person confirms.“
6. **Protection**: Erlaubte Websites (`allowed_origins`, Liste von `https://…`-Adressen, max. 10; Validierung im Client nur als Hilfe, maßgeblich ist der Server-Fehler `https_origin_required`), Tageshöchstzahl (1–10 000, Standard 500). Erklärtext: „Only these websites may embed the form. Spam protection (hidden field, minimum fill time, rate limits) is always on.“
7. **Status**: Active / Paused.

Speichern: `POST /api/forms` bzw. `PATCH /api/forms/{id}`. Fehler `invalid` mit `details.fields` an die Felder schreiben (Schlüssel wie `consent_text`, `texts.de.title`, `allowed_origins`, `group_ids: group_not_found`).

Statistik-Karte (bestehendes Formular, `stats_30_days`): Anmeldungen, Bestätigungsmails, Bestätigt, Ausstehend, Abgewiesen (Spam-Schutz), Übersprungen (z. B. gesperrte Adressen, Tagesgrenze, Testmodus). Hinweis: „For privacy, the public form never reveals whether an address already exists.“

### 4.3 Einbettungscode („Embed code“)
`GET /api/forms/{id}/embed?lang=…` – Dialog bzw. eigene Seite mit drei Reitern:
- **iframe** (empfohlen): `iframe_html`, Knopf „Copy“.
- **HTML form**: `html_form`, Knopf „Copy“, Hinweis: „Posts directly to RyhCC. Visitors confirm once more on the RyhCC page.“
- **Link**: `urls.page` (zum Teilen, z. B. Social Media), Knopf „Copy“ und „Open“ (neuer Tab, `rel="noopener noreferrer"`).
- Zusätzlich aufklappbar „For developers (JSON)“: `urls.token_json`, `urls.submit_json` und die Hinweise aus `notes`.
- Ist `allowed_origins` leer: gelber Hinweis „No website is allowed yet. The iframe and HTML form only work on websites listed under Protection.“

## 5. Automationen

### 5.1 Liste
- `GET /api/automations` (Filter Status: All / Active / Paused / Draft).
- Karte bzw. Tabellenzeile: Name, Auslöser (Symbol + Text, z. B. „When added to group *Mitglieder*“ – Gruppenname aus der Gruppenliste), Art (Badge „Regular“ / „Marketing“), Status (Draft grau, Active grün, Paused gelb), Kennzahlen aus `stats`: Eingeschrieben, Aktiv, Abgeschlossen, Fehlgeschlagen.
- **Gesperrte Zustände** deutlich zeigen:
  - `paused_reason = owner_not_permitted | owner_not_member` → rotes Band in der Karte: „Paused automatically: the responsible person can no longer send. Choose another responsible person and activate again.“
  - `owner_problem` gesetzt (auch bei Entwurf) → Warnsymbol mit Tooltip gleichen Inhalts.
  - `stats.blocked > 0` → gelber Hinweis „{n} waiting“ (Link zu den Läufen, Filter blocked).
- Knopf **„New automation“** (nur `automation.write`) öffnet die **Vorlagenwahl**.

### 5.2 Vorlagen
`GET /api/automations/templates` → drei Karten **„Welcome“**, **„Birthday“**, **„Reminder“** (Name in der Oberflächensprache aus `name.<lang>`, sonst `en`) plus **„Start from scratch“**. Auswahl füllt den Editor (Auslöser, Schritte, Sprachfassungen); bei „Welcome“ muss noch die Gruppe gewählt werden. Gespeichert wird erst mit „Save draft“.

### 5.3 Editor
Kopf: Name, Beschreibung, Status-Badge, Knöpfe „Save draft“, „Send test…“, „Activate“ bzw. „Pause“.
- **Aktive Automationen sind schreibgeschützt.** Über dem Editor: „Pause the automation to make changes.“ (Server antwortet sonst `409 automation_active`).
- Gleichzeitige Änderung: `version` mitsenden; bei `409 version_conflict` Dialog „Someone else changed this automation. Reload?“.

**Einstellungen (Seitenleiste bzw. oben am Handy):**
- **Type**: Regular / Marketing (Erklärung je Art; Marketing deaktiviert ohne Freischaltung).
- **Responsible person** (`owner_user_id`): Auswahl aus den Mitgliedern (owner/admin/sender). Hinweis: „Emails are sent on behalf of this person and count towards their hourly sending limit. If the person loses access, the automation pauses.“ Fehler `owner_not_permitted` mit `details.reason` als Feldfehler.
- **Sender** (optional): Absender aus den bestätigten Absendern, sonst Standardabsender.

**Auslöser (oberste Karte im Ablauf, Symbol Blitz):**
- „When a contact is added to a group“ → Gruppe wählen.
- „When a contact confirms the newsletter consent“.
- „On the contact's birthday“ → Uhrzeit (Stunde 0–23, Standard 9:00) in der Zeitzone der Organisation (anzeigen: „Asia/Ho_Chi_Minh“ o. ä.). Hinweis: „Uses the contact's birthday field.“
- „On a date in a custom field“ → nur wenn `features.triggers[].available` für `date_field`; Feldschlüssel, Versatz in Tagen (−365…365, z. B. „3 days before“), Uhrzeit. Sonst deaktiviert mit „Custom fields are not available yet.“
- „Scheduled for a contact (by another module)“ → Erklärung: „Other RyhCC modules (e.g. events) schedule this automation for individual contacts. Use {{ctx.…}} placeholders for their values.“
- „Manual“ → Erklärung: „You add contacts yourself.“

**Schritte (vertikaler Ablauf):** Karten untereinander, verbunden durch eine Linie, am Ende „End“. Zwischen den Karten ein „+“-Knopf („Add step“) mit Menü. Max. 20 Schritte (`features.max_steps`); danach „+“ deaktiviert mit Hinweis.
- **Send email** (Symbol Umschlag): Betreff, Inhalt (TipTap), Sprachfassungen als Reiter en/de/vi („Add language version“). Zusammenfassung in der eingeklappten Karte: Betreff + Sprachen.
- **Wait** (Symbol Uhr): entweder „for“ (Tage/Stunden/Minuten, mindestens 1 Minute, max. 365 Tage) oder „until“ (Wochentage als Chips Mo–So, ISO 1–7, und Uhrzeit HH:MM in Zeitzone der Organisation).
- **Condition** (Symbol Weiche): „Has newsletter consent“, „Is in group …“, „Field equals …“ (Feldauswahl aus `features.condition_fields`, Wert). „If not:“ → „End“ oder „Skip to step …“ (nur spätere Schritte wählbar). Darstellung: Karte mit zwei Ausgängen „Yes“ (weiter nach unten) und „No“ (Text „ends“ bzw. „continues at step n“ mit Pfeil-Symbol).
- **Add to group** / **Remove from group**: Gruppe wählen.
- **End**: beendet den Ablauf.
- Jede Karte: Kopfzeile „Step n · Typ“, Knöpfe Move up/down, Duplicate, Delete. Fehler aus `details.fields` (`steps.<n>.<feld>`) direkt an der Karte anzeigen und die Karte aufklappen.

**Aktivieren:** `POST …/activate`. Fehler verständlich anzeigen:
- `invalid` mit `steps: send_email_required` → „Add at least one Send email step.“
- `marketing_locked`, `feature_disabled`, `owner_not_permitted` → Texte in 8.
- Vor dem Aktivieren Bestätigungsdialog: „From now on, matching events start this automation. Earlier events are not processed.“ (+ bei Test-Modus der Hinweis aus 3).

**Testversand** („Send test…“): Dialog mit Auswahl der Testadresse (freigegebene Testadressen der Organisation; nur diese sind erlaubt) und des Versandschritts. `POST …/test`. Erfolg: „Test email queued.“ Fehler `send_blocked` mit `recipient_not_allowed_in_test_mode`: „Only approved test addresses can receive tests.“

### 5.4 Läufe und Statistik
Reiter **„Activity“** in der Automation:
- Kennzahlen-Kacheln aus `GET …/stats`: Enrolled, Active, Waiting (blocked), Completed, Failed, Cancelled, Emails queued, Emails sent. Keine Öffnungs-/Klickraten.
- Tabelle `GET …/runs` (Filter Status, „Load more“): Kontakt (Name/E-Mail, Link zum Kontakt), Instanz (z. B. „Birthday 2027“, „Group“, „Manual 2026-12-14“ – aus `instance_key` lesbar gemacht), Status-Badge, aktueller Schritt („Step 3 of 5 · Wait“), nächster Zeitpunkt (`next_at`), Grund (`last_reason` → Text aus 8).
- Klick auf eine Zeile → Seitenleiste mit `history` (Zeitstrahl: Schritt, Ergebnis, Grund, Links auf Nachricht/Kampagne falls vorhanden).
- Aktion „Cancel run“ (nur `automation.write`, nur active/blocked) mit Bestätigung.
- Bei Auslöser „Manual“: Knopf **„Add contacts…“** → Kontaktauswahl (Suche über `GET /api/contacts`, Mehrfachauswahl bis 1000) → `POST …/enroll`. Ergebnis anzeigen: „{enrolled} added, {already_enrolled} already enrolled, {not_found} not found.“

## 6. Responsiv und Barrierefreiheit
- Desktop ≥ 1024 px: Editor zweispaltig (Einstellungen links 320 px, Ablauf rechts). Formular-Editor zweispaltig mit Vorschau.
- Tablet 768–1023 px: Einstellungen über dem Ablauf; Formular-Vorschau als Reiter.
- Phone < 768 px: alles einspaltig; Schrittkarten volle Breite, Aktionen im Kebab-Menü; Kopfknöpfe in einer festen unteren Leiste („Save“, „Activate/Pause“).
- Tastatur: alle Aktionen erreichbar, sichtbarer Fokus, Dialoge mit Fokusfalle; Statusfarben immer mit Text oder Symbol.

## 7. Zustände
- Laden: Skelette. Fehler: bestehende Fehlerkomponente mit „Retry“.
- Leere Zustände mit einem Satz Erklärung und – nur mit Recht – einem Knopf.
- Nach Aktivieren/Pausieren die Liste und die Feature-Abfrage neu laden.

## 8. Texte (en; de/vi entsprechend)
| Schlüssel / Code | Text (en) |
|---|---|
| `reason.plan_feature_missing` | Automations are not included in your plan. Contact RyhCC support. |
| `error.feature_disabled` | Automations are not included in your plan. |
| `error.marketing_locked` | The newsletter module is not enabled for your organisation. |
| `error.owner_not_permitted` / `owner_not_member` | The responsible person is no longer a member of this organisation. |
| `error.owner_not_permitted` / `owner_not_permitted` | The responsible person is not allowed to send these emails. |
| `error.automation_active` | Pause the automation to make changes. |
| `error.invalid_state` | This action is not possible in the current state. |
| `run.reason.sending_locked` | Waiting: sending is locked for your organisation. |
| `run.reason.marketing_locked` | Waiting: newsletter module not enabled. |
| `run.reason.limit_reached` | Waiting: sending limit reached, will retry. |
| `run.reason.owner_not_permitted` | Waiting: the responsible person can no longer send. |
| `run.reason.org_paused` | Waiting: your organisation is paused. |
| `run.reason.recipient_not_allowed_in_test_mode` | Skipped: test mode, not an approved test address. |
| `run.reason.consent_missing` | Skipped: no newsletter consent. |
| `run.reason.suppressed` | Skipped: address is blocked (unsubscribed, bounced or complaint). |
| `run.reason.relationship_missing` | Failed: the contact has no relationship (member, partner, …). Regular emails need one. |
| `run.reason.legal_info_missing` | Failed: legal name and address of your organisation are missing. |
| `run.reason.condition_not_met` | Ended: condition not met. |
| `run.reason.blocked_too_long:*` | Failed: waited too long ({reason}). |
| sonstige Gründe | Not sent ({code}). |
| `forms.doi_always_on` | Double opt-in is always on. |
| `forms.privacy_note` | For privacy, the public form never reveals whether an address already exists. |

## 9. Abnahme
- `npm run build`, `npm run lint`, `npm run i18n:check` grün.
- Mit `VITE_CCM_MOCK=1`: Liste, Editor (alle Schrittarten, alle Auslöser), Vorlagen, Aktivieren/Pausieren, Läufe, Formular-Editor mit Vorschau und Einbettungscode klickbar; Band „MOCK DATA“ sichtbar.
- Ohne Mock: keine Aufrufe außer den in den Verträgen beschriebenen.
- Drei Breiten geprüft (1280, 820, 375 px).
