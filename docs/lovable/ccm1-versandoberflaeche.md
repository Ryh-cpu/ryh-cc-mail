# RyhCC Mail – Auftrag CCM1: Weboberfläche (Phase 1: Versand, Kontakte, Verlauf; Posteingang vorbereitet)

Für ein **neues Lovable-Projekt `ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (der verbindliche API-Vertrag)
- die Ryh-Markenbilder aus `ryh-cc/console/brand/`: `mark-256.png`, `wordmark-96.png`, `favicon.ico`, `icon-192.png`, `icon-512.png`

---

## 0. Worum es geht

**RyhCC Mail** ist das mandantenfähige E-Mail-Modul des Ryh Communication Centers. Organisationen schreiben und versenden damit E-Mails von ihrer eigenen Absenderadresse. Später folgen Posteingang, Newsletter und Kampagnen.

**Wer es benutzt:** Externe Organisationen (Vereine, Netzwerke, Unternehmen), keine Ryh-Mitarbeiter. Der erste Pilotkunde ist ein Frauennetzwerk in Vietnam. **Es ist ein Produkt, keine Kundenanfertigung:**
- Keine Kundennamen im Code.
- Name, Logo, Farbe und Absender der Organisation kommen immer aus der API (`/api/me`, `/api/org`).

**Arbeitsteilung:**
- **Du baust nur die Oberfläche.**
- Server, Datenbank, Anmeldung, Versand, Virenprüfung und alle Prüfungen macht der RyhCC-Mail-Server (Claude).
- Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an Resend oder andere Dienste.
- Nicht veröffentlichen. Der Server baut die Oberfläche selbst aus GitHub.

**Grundsätze:**
- **Keine Beispieldaten, keine erfundenen Zahlen, keine Knöpfe, die Erfolg vortäuschen.** Ist eine Funktion laut API nicht freigeschaltet, zeigt die Oberfläche einen ruhigen Hinweis mit Grund statt der Funktion.
- **Die Sicherheit entscheidet der Server.** Prüfungen in der Oberfläche dienen nur der Bedienung. Der Server prüft alles noch einmal.

## 1. Technik

- React, Vite, TypeScript, Tailwind, shadcn/ui, lucide-Icons. React Router mit normalen Routen (keine Hash-Routen). Der Server liefert für unbekannte Pfade `index.html`.
- Datenabruf mit TanStack Query.
- **Gleiche Herkunft:** produktiv `https://ccmail.beryh.com`. Alle API-Aufrufe sind **relativ** (`/api/...`, `/auth/...`), ohne Basis-URL und ohne CORS. `fetch` mit `credentials: "same-origin"`.
- **Anmeldung per Cookie:**
  - Der Server setzt `__Host-ccm` (HttpOnly). Die Oberfläche sieht nie Tokens und speichert keine.
  - Kein `localStorage` und kein `sessionStorage` für Zugangsdaten oder Inhalte (Mails, Kontakte).
  - Für Ansichtseinstellungen (eingeklappte Navigation, Spaltenbreiten) ist `localStorage` erlaubt.
- **Jeder schreibende Aufruf** (POST, PATCH, PUT, DELETE) braucht den Header `X-CCM-Request: 1`. Ohne ihn antwortet der Server mit 403 `csrf`. Lege dafür **einen** API-Client an (`src/lib/api.ts`), durch den alle Aufrufe laufen. Er setzt den Header, wertet Fehler aus und behandelt 401.
- **Typen aus dem Vertrag:** Erzeuge die TypeScript-Typen aus `openapi.yaml` (z. B. mit `openapi-typescript`) nach `src/lib/api-types.ts`. Weicht etwas vom Vertrag ab, gilt der Vertrag. Erfinde keine Felder oder Endpunkte. Brauchst du etwas, das fehlt, schreib es in `docs/api-wuensche.md`.
- **Entwicklung ohne Server:**
  - Ein Mock-Adapter mit den Antworten aus dem Vertrag ist **nur** erlaubt, wenn `import.meta.env.VITE_CCM_MOCK === "1"` gilt.
  - Im Produktions-Build darf er nicht enthalten sein: Import nur dynamisch hinter dieser Bedingung.
  - Im Mock-Modus zeigt jede Seite ein auffälliges Band „MOCK DATA – not connected“.
- `npm run build` erzeugt einen rein statischen Build in `dist/`. Er darf keine externen Laufzeit-Ressourcen laden: keine Google Fonts, keine CDNs, keine Analytics, keine Tracking-Pixel. Die Schrift ist die System-Schrift oder eine selbst gehostete.
- Der Server setzt eine strenge Content Security Policy (`script-src 'self'`, keine Inline-Skripte, keine `eval`). Baue so, dass das funktioniert.

### Fehler

Fehler kommen immer als `{ "error": "<code>", "details"?: {...} }` mit HTTP-Status. Jeder Code bekommt einen eigenen Text (englisch, Schlüssel in i18n):

| Code | Status | Verhalten |
|---|---|---|
| `unauthenticated` | 401 | Weiter zu `/auth/login?return_to=<aktueller Pfad>`. Ungespeicherte Entwürfe gehen nicht verloren, weil sie automatisch gespeichert werden (siehe 4.2). |
| `csrf` | 403 | „Please reload the page.“ |
| `forbidden` | 403 | „You don't have permission for this.“ |
| `not_found` | 404 | Leerer Zustand „Not found“ |
| `invalid` | 422 | Fehler pro Feld aus `details.fields` am jeweiligen Feld anzeigen |
| `version_conflict` | 409 | „This draft was changed in another window.“ mit Knopf „Reload“ |
| `already_sent`, `idempotency_key_reused`, `confirm_mismatch` | 409 | Nachricht neu laden, Hinweis zeigen, **nicht** automatisch erneut senden |
| `send_blocked` | 422 | Blocker aus `details.blockers` anzeigen (wie bei /check) |
| `limit_reached` | 429 | „Sending limit reached ({limit}). Resets at {resets_at}.“ |
| `rate_limited` | 429 | „Too many requests, please wait a moment.“ |
| `sending_locked`, `marketing_locked`, `org_paused` | 403 | Erklärender Hinweis (Texte in 6) |
| `file_too_large`, `file_type_not_allowed`, `attachments_unavailable` | 413/415/503 | Am Anhang anzeigen |
| `csv_invalid`, `csv_too_many_rows`, `csv_no_email_column`, `import_already_committed` | 4xx | Im Import-Assistenten anzeigen |
| alles andere, 5xx, Netzwerk | – | „Something went wrong. Please try again.“ Rohe Server-Texte nie anzeigen. |

### Sicherheit in der Oberfläche (verbindlich)

- **HTML von Mails** (Vorschau, empfangene Mails) **nur** in einem `<iframe sandbox="" srcdoc=...>` anzeigen: **ohne** `allow-scripts`, ohne `allow-same-origin`, ohne `allow-forms`, ohne `allow-popups`. Niemals `dangerouslySetInnerHTML` für Mail-Inhalte. Links in der Vorschau sind nicht klickbar (Sandbox).
- Nutzereingaben nie als HTML einsetzen, React escaped sie.
- Downloads nur über `/api/attachments/{id}/download`. Nie selbst Blob-URLs aus Mail-Inhalten bauen.
- Doppelklicks verhindern: Knöpfe für Senden, Importieren und Löschen sind gesperrt, solange die Anfrage läuft.
- **Idempotenz beim Senden** (siehe 4.3) genau so umsetzen, wie beschrieben.

## 2. Design

- **Ruhig, hell, freundlich, professionell.** Zielgruppe sind Ehrenamtliche und kleine Teams, oft am Handy. Keine dunkle Kommandozentrale wie im internen CC.
- **Markenfarbe der Organisation:** `org.primary_color` als CSS-Variable `--brand` für Hauptknöpfe, aktive Navigation und Fokus. Sie muss auf Weiß WCAG AA erreichen. Liegt der Kontrast unter 4.5:1, verwende automatisch eine abgedunkelte Variante.
- **Kopfzeile:** Logo der Organisation (`org.logo_url`) und `org.display_name`. Klein im Fußbereich der Navigation steht „RyhCC Mail“ mit dem Ryh-Zeichen (`mark-256.png`).
- **Anmeldeseite** (vor dem Login sind keine Organisationsdaten bekannt): neutral, Ryh-Zeichen, „RyhCC Mail“, Knopf „Sign in with Ryh Identity“, der zu `/auth/login` führt.
- **Geräte:** Desktop und **Handy gleichwertig**. Am Handy wird die Navigation zur unteren Leiste, Listen werden zu Karten, der Editor nutzt die volle Breite.
- Tastatur vollständig bedienbar, sichtbarer Fokus, Animationen ≤ 200 ms, bei `prefers-reduced-motion` keine.
- Seitentitel „RyhCC Mail“, `robots noindex`. Favicon und Icons aus den Ryh-Markenbildern.

## 3. Sprache (i18n)

- Bibliothek `i18next` + `react-i18next`. Texte nur über Schlüssel, **keine festen Texte in Komponenten**.
- Dateien: `src/i18n/en.json` (**vollständig**) und `src/i18n/vi.json`.
  - `vi.json` hat **dieselben Schlüssel**, die Werte bleiben vorerst leer.
  - Fehlt ein Wert, fällt die Oberfläche auf Englisch zurück.
  - Die Übersetzung liefern wir später.
- Ein Skript `npm run i18n:check` meldet Schlüssel, die in einer der beiden Dateien fehlen.
- **Sprachwahl:**
  - Reihenfolge: `me.locale`, dann `org.default_locale`, dann `en`.
  - Umschalter im Benutzermenü (English / Tiếng Việt), speichert über `PATCH /api/me/preferences`.
  - Den Umschalter nur zeigen, wenn `vi.json` mindestens 95 % befüllt ist. Die Prüfung läuft im Build.
- Datum, Uhrzeit und Zahlen mit `Intl` in der aktiven Sprache. Zeitzone ist die des Browsers.
- Alle Texte müssen auch 40 % länger noch ins Layout passen (Vietnamesisch). Keine Großbuchstaben-Transformation bei vietnamesischen Texten.

## 4. Seiten

Navigation: **Compose** (Knopf), **Inbox** (nur wenn `features.inbox.enabled`), **Sent**, **Drafts**, **Contacts**, **Settings**.

Ist `me.sending_mode` gleich `internal_only`, zeigt jede Seite dauerhaft ein gelbes Band „Test mode – emails are only delivered to approved test addresses.“ Bei `locked` steht dort „Sending is not yet enabled for your organisation.“, und der Senden-Knopf ist gesperrt.

### 4.1 Start

`GET /api/me`:
- Bei 401 zur Anmeldeseite.
- Mit mehreren `memberships` gibt es im Benutzermenü einen Organisations-Umschalter (`POST /api/session/org`). Danach den ganzen Query-Cache leeren.
- Startseite ist **Sent**, bzw. **Inbox**, wenn diese freigeschaltet ist.

### 4.2 Verfassen (`/compose`, `/compose/:messageId`)

**Zuerst die Versandart wählen.** Sie wird vorab gewählt und lässt sich bei einem Entwurf wechseln, solange er nicht gesendet ist. Zwei große, klar erklärte Karten:

1. **„Email“** (`mode: conversation`): eine normale Mail, auch an mehrere Personen.
   - Felder **To**, **Cc**, **Bcc** (Cc/Bcc über „Cc Bcc“ einblendbar).
   - Alle sehen To und Cc. Antworten landen in einer gemeinsamen Unterhaltung.
   - Höchstens `limits.max_conversation_recipients` Empfänger zusammen. Der Zähler wird ab 80 % orange.
2. **„Personal message to several contacts“** (`mode: individual`): jede Person bekommt eine eigene Mail und sieht die anderen nicht.
   - Platzhalter sind möglich.
   - Empfänger sind Kontakte oder Tags, nur aus den Kontakten.
   - Nur sichtbar mit dem Recht `messages.send_individual` und wenn `features.send_individual.enabled` gilt.
   - Höchstens `limits.max_individual_recipients` Empfänger.

Erklärtext unter den Karten (en): „Use *Email* for normal conversations, also with several people. Use *Personal message* when each person should receive their own copy, for example a reminder to all members. Newsletters and promotions are a separate feature.“

**Klassifizierung (Pflicht, ausdrücklich):** eine Auswahl mit zwei Optionen, ohne Vorauswahl.
- „Organisational message“ (`regular`): Termine, Organisatorisches, Antworten, Informationen für Mitglieder.
  - Bei `individual` kommt eine Checkbox (`declaration_regular`) hinzu: „I confirm this message is organisational and not promotional (no advertising, fundraising appeal or newsletter).“
- „Newsletter / promotion“ (`marketing`).
  - Solange `features.marketing.enabled = false`, ist die Option sichtbar, aber gesperrt, mit Hinweis: „Promotional emails need consent and unsubscribe management. This feature is coming soon.“

**Empfängerfeld:**
- Chips mit Vorschlägen aus `GET /api/contacts/suggest?q=` (Verzögerung 200 ms).
- Freie Adressen sind nur bei `conversation` erlaubt.
- Gesperrte Kontakte (`suppressed`) erscheinen grau mit Hinweis „Not deliverable (bounced/complaint)“ und lassen sich nicht hinzufügen.
- Bei `individual`: Auswahl „Contacts“ (Mehrfachauswahl mit Suche) oder „Tags“, dazu die Anzahl aus `recipients.resolved_count`.

**Betreff, Editor:**
- **TipTap** (`@tiptap/react`, `starter-kit`, `extension-link`, `extension-placeholder`, `extension-underline`).
  - Werkzeugleiste: Fett, Kursiv, Unterstrichen, Überschrift 2/3, Liste, nummerierte Liste, Zitat, Link, Rückgängig/Wiederholen.
  - **Keine** Bilder per URL, keine HTML-Quellansicht, kein Einfügen von Skripten. Beim Einfügen alles außer dem erlaubten Format verwerfen (TipTap-Schema).
  - Links nur `https:`, `http:` und `mailto:`.
- **Platzhalter** (nur `individual`): Knopf „Insert field“ mit `{{first_name}}`, `{{last_name}}`, `{{full_name}}`, `{{salutation}}`, `{{email}}` und `{{org_name}}`. Sie erscheinen als nicht editierbare Chips und werden als Text `{{feld}}` gespeichert.
  - Hinweis zur Anrede: „Salutation uses the contact's salutation field (e.g. ‘Chị Lan’), otherwise ‘Hello’.“

**Anhänge:**
- Knopf „Attach“ und Drag-and-drop auf den Editor. Jede Datei geht einzeln an `POST /api/attachments`, mit Fortschrittsbalken.
- Danach `GET /api/attachments/{id}` alle 2 s abfragen, solange `scan_status = pending`. Anzeige: „Checking…“, dann „Ready“, oder rot „Blocked: virus found“ bzw. „Check failed“.
- Summe und Limit anzeigen (`limits.max_attachment_bytes`).
- Ist `features.attachments.enabled = false`, ist der Knopf gesperrt, mit Grund.

**Automatisch speichern:**
- Neuer Entwurf: `POST /api/messages { mode }`.
- Danach `PATCH /api/messages/{id}` mit `version` nach 1,5 s Ruhe und beim Verlassen der Seite. Antwortet der Server mit 409 `version_conflict`, wird **nicht** blind überschrieben (siehe Fehler).
- Statusanzeige „Saved“ / „Saving…“ / „Not saved – retry“.

**Vorschau:** Knopf „Preview“ ruft `POST /api/messages/{id}/preview` auf. Das HTML erscheint im Sandbox-iframe (siehe 1). Bei `individual` lässt sich mit Pfeilen durch die Empfänger blättern, mit Hinweis auf `missing_fields`.

**Senden:**
1. Knopf „Send…“ speichert zuerst, dann `POST /api/messages/{id}/check`.
2. **Bestätigungsdialog:**
   - Empfängerzahl, Klassifizierung, Versandart, Absender (`org.sender.from_name <from_email>`, Reply-To), „Remaining today: n“, geschätzte Dauer.
   - **Blocker** in Rot, mit Anzahl und Beispielen. Gibt es einen, bleibt Senden gesperrt.
   - **Warnungen** in Gelb, jede mit eigener Checkbox. Senden ist erst möglich, wenn alle bestätigt sind.
   - Bei mehr als 20 Empfängern muss die Person die Empfängerzahl eintippen.
3. **Idempotenz (verbindlich):**
   - Beim Öffnen des Dialogs genau **einen** `Idempotency-Key` mit `crypto.randomUUID()` erzeugen und **im React-State des Dialogs** halten.
   - Jeder Klick auf „Send now“ und jede automatische Wiederholung nach Netzwerkfehler oder Zeitüberschreitung schickt **denselben** Schlüssel.
   - Einen neuen Schlüssel gibt es nur, wenn der Dialog geschlossen und nach einer Änderung am Entwurf neu geöffnet wird.
   - Body: `{ confirm: { version, recipient_count, classification, accept_warnings } }` mit den Werten aus dem Check.
4. Bei `202` weiter zur Detailansicht der Nachricht, Toast „Sending started“. Den Toast **nicht** „Sent“ nennen, das sagt erst der Status.

### 4.3 Gesendet (`/sent`) und Entwürfe (`/drafts`)

- **Liste** `GET /api/messages?folder=sent|outbox|failed|drafts`. Reiter „Sent“, „Sending“, „Failed“. Pro Eintrag: Betreff, `recipient_summary`, Versandart als Icon, Klassifizierung als kleines Etikett, Zeit, Fortschritt `delivered/total` und Problemzahl rot.
- Suche über `q`, Seiten per „Load more“ (`next_cursor`).
- **Detail** `/messages/:id`:
  - Kopf mit Betreff, Absender, Zeit, Versandart, Klassifizierung und Status. Darunter der Inhalt als Vorschau (Sandbox-iframe) und die Anhänge.
  - **Zustellstatus:** Balken mit Anteilen pro Status, darunter eine Tabelle `GET /api/messages/{id}/recipients` (filterbar nach Status). Pro Empfänger: Adresse, Rolle (To/Cc/Bcc/Individual), Status-Etikett und aufklappbarer Ereignisverlauf.
  - Solange etwas `queued` oder `sending` ist, alle 5 s neu laden, danach nicht mehr.
  - Knopf „Cancel remaining“ (`/cancel`), solange Jobs warten. Vorher bestätigen.
- **Statusfarben und Texte (en):** queued „Queued“, sending „Sending“, sent „Accepted by mail server“, delivered „Delivered“ (grün), delayed „Delayed“ (gelb), bounced „Bounced“ (rot), complained „Marked as spam“ (rot), failed „Failed“ (rot), suppressed „Not sent – address blocked“ (grau), cancelled „Cancelled“ (grau), unknown „Unknown – check later“ (gelb).
- **Entwürfe:** Liste, Klick öffnet `/compose/:id`, Löschen mit Bestätigung.

### 4.4 Kontakte (`/contacts`)

- **Tabelle** (am Handy Karten): Name, E-Mail, Anrede, Beziehung, Tags, Einwilligung (nur Anzeige), Sperre.
- Suche, Filter nach Tag und Beziehung, „Load more“. Gesamtzahl aus `total`.
- **Kontakt anlegen und bearbeiten:** Seitenleiste mit Formular (`ContactInput`).
  - `relationship` als Auswahl: Member, Volunteer, Partner, Participant, Supporter, Other.
  - Erklärung: „Needed for personal messages: shows why this person receives organisational emails from you.“
  - Die Einwilligung ist nur lesbar: „Managed with the newsletter feature (coming soon).“
- **Löschen** mit Bestätigung (Recht `contacts.delete`).
- **Import** (`/contacts/import`, Recht `contacts.import`, `features.contacts_import`), als Assistent:
  1. **Datei:** CSV hochladen (max. 2 MB). Hinweistext: „CSV with a header row. Required column: email. Optional: first_name, last_name, salutation, organisation, locale, tags (separated by |).“ Dazu ein Knopf „Download template“, der clientseitig eine Vorlage-CSV erzeugt.
  2. **Zuordnung:**
     - Spalten aus `columns` und `sample` (max. 5 Zeilen) als Tabelle. Je Spalte eine Auswahl (Feld oder „Ignore“), vorbelegt mit `suggested_mapping`.
     - Darunter **Pflicht**: Beziehung aller importierten Kontakte (`relationship`), Herkunft der Liste (`source_note`, z. B. „Member list 2026 exported from Zoho“) und optional Tags.
     - Checkbox „Update existing contacts“ (Standard aus).
     - Hinweis: „Imported contacts have no newsletter consent. Promotional emails need separate consent.“
  3. **Ergebnis** nach `POST .../commit`: angelegt, aktualisiert, unverändert, übersprungen, dazu die Fehlerliste mit Zeile und Code.
  - Der Server lehnt Wiederholungen ab (`import_already_committed`). Abbrechen verwirft den Import (`DELETE`).

### 4.5 Posteingang (vorbereitet, `/inbox`)

Nur, wenn `features.inbox.enabled`. Sonst taucht der Punkt nicht in der Navigation auf.

- **Layout:** zwei bzw. drei Spalten. Liste `GET /api/conversations` (Ordner Inbox/Archive/Spam, „Unread only“), daneben die Unterhaltung `GET /api/conversations/{id}`, chronologisch mit ein- und ausgehenden Mails.
- **Eingehende Mails:**
  - Inhalt über `GET /api/inbound/{id}/body` im Sandbox-iframe.
  - Externe Bilder sind blockiert. Band „Remote images blocked (n) – Show“, das mit `?remote_images=1` neu lädt.
  - Bei `auth.dmarc = fail` oder `auth.spf = fail`: Warnband „This sender could not be verified. Be careful with links and attachments.“
- **Aktionen:** Reply, Reply all, Forward. Jede legt mit `POST /api/messages { mode: "conversation", reply_to_conversation_id, reply_kind }` einen vorbefüllten Entwurf an und öffnet ihn im Composer. Dazu Archivieren, Spam, Gelesen/Ungelesen (`PATCH`).
- Neue Mails: Liste alle 30 s neu laden, während das Fenster sichtbar ist.

### 4.6 Einstellungen (`/settings`)

- **Organisation** (bearbeitbar mit Recht `org.settings`): Anzeigename, Markenfarbe mit Vorschau und Kontrastprüfung, Logo (`PUT /api/org/logo`), Standardsprache, Fußzeilentext.
- **Absender** (nur lesbar): Name, Adresse, Reply-To, Domain-Status. Hinweis: „Sender changes are made by RyhCC support.“
- **Usage** (`GET /api/org/usage`):
  - heute und Monat als Fortschrittsbalken
  - Aufwärmstufe mit Erklärung: „New sending domains start with low limits that grow as long as delivery quality is good.“
  - Zustellqualität der letzten 7 Tage: Zustellrate, Bounce-Rate, Spam-Rate, Stichprobengröße
  - Hält der Server die Stufe an (`held`), wird der Grund angezeigt.
- **Members** (Recht `org.members`): nur lesbare Liste. Hinweis: „To add members, contact RyhCC support.“
- **Audit log** (Recht `org.audit`): Tabelle mit „Load more“.
- **Benutzermenü:** Name, Sprache und „Sign out“. Abmelden läuft über `POST /auth/logout` und leitet dann zu `logout_url` weiter.

## 5. Rechte in der Oberfläche

Sichtbarkeit nach `me.permissions`. Der Server prüft trotzdem selbst.
- Fehlt `messages.send`, ist der Senden-Knopf gesperrt mit Hinweis „You can prepare drafts; sending needs the Sender role.“
- Ohne `contacts.write` bleibt die Kontaktliste nur lesbar.
- Die anderen Rechte gelten entsprechend.

## 6. Feste Texte für gesperrte Funktionen (en)

| reason | Text |
|---|---|
| `sending_locked` | „Sending is not yet enabled for your organisation.“ |
| `internal_only` | „Test mode: only approved test addresses receive emails.“ |
| `marketing_requires_consent` | „Promotional emails need consent and unsubscribe management. Coming soon.“ |
| `attachments_scanner_down` | „Attachments are temporarily unavailable.“ |
| `not_available_yet` | „Coming soon.“ |
| `not_in_plan` | „Not included in your plan.“ |
| unbekannter Grund | „Not available.“ |

## 7. Abnahme (prüft Claude am Server)

- Der Build läuft ohne Fehler, `npm run i18n:check` ist grün, im Produktions-Build ist kein Mock-Code enthalten (`grep -r MOCK dist/` liefert nur den Banner-Text, wenn überhaupt).
- Kein Aufruf außer `/api/*` und `/auth/*`. Keine externen Ressourcen.
- Mail-HTML erscheint nur in Sandbox-iframes ohne `allow-scripts`.
- Senden ist mit Doppelklick und Netzwerkabbruch getestet und schickt immer denselben `Idempotency-Key`.
- Alle Seiten sind am Handy (375 px) bedienbar.
- Keine Texte außerhalb von `en.json`.

## 8. Reihenfolge

1. Grundgerüst, API-Client, Typen, i18n, Anmeldung und Start (4.1), Bänder für Test- und Sperrmodus
2. Verfassen mit Versandart, Klassifizierung, Editor, Autospeichern und Senden mit Bestätigung (4.2)
3. Gesendet, Detail, Zustellstatus (4.3)
4. Kontakte und Import (4.4)
5. Einstellungen (4.6)
6. Posteingang (4.5)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist. Claude baut ihn auf dem Server und meldet Abweichungen vom Vertrag.
