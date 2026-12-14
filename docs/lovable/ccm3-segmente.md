# RyhCC Mail – Auftrag CCM3: Eigene Kontaktfelder und Segmente

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 (`ccm1-versandoberflaeche.md`, `ccm1-nachtrag-1-design.md`), CCM2 (`ccm2-00-uebersicht.md` mit Sprachen und Geräten, `ccm2-kontakte-einwilligung.md`, `ccm2-kampagnen.md`) auf. Alles von dort gilt unverändert weiter (Technik, API-Client, Fehlerbehandlung, Sicherheit, Design, drei Sprachen, drei Gerätegrößen), soweit hier nichts anderes steht.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/segments.yaml` (Vertrag dieses Auftrags)
- `ryh-cc-mail/api/fragments/campaigns.yaml` und `contacts.yaml` (falls noch nicht in `openapi.yaml` eingebaut)

---

## 0. Worum es geht

Organisationen speichern zu ihren Kontakten mehr als Name und E-Mail: Mitgliedsnummer, Tarif, Eintrittsdatum, Interessen, Geburtstag. Diese **eigenen Kontaktfelder** legt jede Organisation selbst an. Mit **Segmenten** beschreibt sie eine Zielgruppe über Regeln („alle Mitglieder mit Tarif Gold, die in den letzten 90 Tagen eine Mail erhalten haben“) und verwendet sie als Empfänger einer Kampagne. Feldwerte lassen sich als **Platzhalter** in Mails einsetzen (`{{custom.tarif}}`).

Wichtig in einfachen Worten:
- Ein Segment ist **keine Einwilligung**. Newsletter gehen weiterhin nur an Personen mit Einwilligung und ohne Sperre – der Server filtert das immer. Die Oberfläche zeigt deshalb zwei Zahlen: „passen zum Segment“ und „davon erhalten Newsletter“.
- Ein Segment hat einen **Stand** (Mitgliederliste zu einem Zeitpunkt). Der Server berechnet ihn beim Speichern, auf Knopfdruck und vor dem Versand einer Kampagne neu.
- Werte prüft der **Server** (Typ, Optionen, Länge). Die Oberfläche prüft vorab freundlich, verlässt sich aber auf die Antwort des Servers.

**Arbeitsteilung wie bisher:** Du baust nur die Oberfläche. Keine Beispieldaten, keine erfundenen Zahlen, keine eigene Regel-Auswertung im Browser (Zahlen kommen immer vom Server).

## 1. Technik (Ergänzungen)

- Alle Aufrufe über den bestehenden API-Client (`src/lib/api.ts`), Header `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE. Nur relative Pfade `/api/...`. Kein Supabase, keine externen Dienste, keine neuen Abhängigkeiten außer bereits vorhandenen (Drag-and-drop: vorhandene Bibliothek oder einfache Pfeil-Knöpfe „nach oben/unten“).
- Typen aus dem Vertrag neu erzeugen. Schema-Namen dieses Auftrags beginnen mit `Segments…`.
- Fehlerformat `{"error": "<code>", "details": {...}}`; Listen `items` + `next_cursor`.
- Datenabruf mit dem vorhandenen Query-Cache; nach Änderungen gezielt neu laden (Felder, Segmentliste, Kontakt).
- **Live-Zahl** im Segment-Editor: `POST /api/segments/preview` entprellt (600 ms nach der letzten Änderung), nur bei gültiger Definition (alle Pflichtangaben ausgefüllt), laufende Anfrage abbrechen, wenn eine neue startet (`AbortController`). Der Server erlaubt 30 Vorschauen pro Minute; bei `429 rate_limited` die letzte Zahl grau mit „Zahl wird gleich aktualisiert“ zeigen und nach 10 s erneut versuchen.
- **Platzhalter** immer als Text einfügen, nie HTML aus Feldwerten erzeugen. Feldwerte in der Oberfläche als Text rendern (React-Standard), nie `dangerouslySetInnerHTML`.
- Datumswerte: Server liefert und erwartet `YYYY-MM-DD`. Anzeige über `Intl.DateTimeFormat` in der aktiven Sprache, **ohne Zeitzonenumrechnung** (als reines Datum behandeln, nicht als `Date` in UTC parsen – sonst verschiebt sich der Tag).
- Zahlen: Eingabe tolerant (Komma oder Punkt), an den Server als JSON-Zahl. Anzeige über `Intl.NumberFormat`.

## 2. Sprache (i18n)

- Alle neuen Texte in `src/i18n/en.json`, `de.json`, `vi.json`, gleiche Schlüssel, alle befüllt; `npm run i18n:check` bleibt grün. Englisch ist verbindlich, Deutsch (Sie-Form) und Vietnamesisch (höflich-neutral, „bạn“) übersetzt du sinngemäß, kurz und freundlich. Texte müssen auch 40 % länger ins Layout passen.
- **Feldbezeichnungen** sind Daten der Organisation und je Sprache gespeichert (`label.en`, `label.de`, `label.vi`). Anzeige: aktive Sprache, sonst `en`, sonst `de`, sonst `vi`, sonst `key`. Gleiches für Optionen (`options[].label`, sonst `value`).
- Neue Schlüssel unter `fields.*`, `segments.*`, `rules.*`, `placeholders.*` (Liste in Abschnitt 9).

## 3. Rechte und Sichtbarkeit

| Recht | Rollen | erlaubt |
|---|---|---|
| `contacts.fields` | owner, admin | Kontaktfelder anlegen, ändern, archivieren, löschen |
| `segments.read` | alle | Segmente und Vorschau ansehen |
| `segments.write` | owner, admin, sender | Segmente anlegen, ändern, löschen, Stand aktualisieren |
| `contacts.write` (bestehend) | owner, admin, sender | Feldwerte und Geburtstag eines Kontakts ändern |

Fehlt ein Recht, ist die Aktion **sichtbar, aber gesperrt** mit Hinweis (z. B. `common.owner_admin_only` „Only owners and admins can do this.“). Bei `403 feature_unavailable` (Tarif) zeigt der Bereich einen ruhigen Gesperrt-Zustand: „Custom fields and segments are not included in your plan.“ – kein Fehler, kein leerer Bildschirm.

## 4. Navigation

- **Einstellungen → Kontaktfelder** (`/settings/contact-fields`): neuer Punkt in der Einstellungsnavigation.
- **Kontakte → Segmente** (`/contacts/segments`, `/contacts/segments/new`, `/contacts/segments/:segmentId`): vierter Unterpunkt neben All contacts / Groups / Blocked addresses (Desktop: Reiter oben; Handy: Segment-Umschalter, bei Platzmangel horizontal scrollbar).

## 5. Kontaktfelder verwalten (`/settings/contact-fields`)

Liste aller Felder (`GET /api/contact-fields?include_archived=true`), sortiert nach `position`:
- Spalten: Bezeichnung (aktive Sprache), Schlüssel (monospace, klein, z. B. `tarif`), Typ (Symbol + Text), Pflicht (Häkchen), Status (aktiv/archiviert).
- Zähler oben: „12 of 50 fields used“ (`max` aus der Antwort; archivierte zählen mit). Bei 50: Knopf „New field“ gesperrt mit Hinweis.
- Archivierte Felder standardmäßig eingeklappt („Show archived (3)“).
- Reihenfolge ändern: Ziehen (Desktop/Tablet) bzw. Pfeile „nach oben/unten“ (Handy); speichert `position` je verschobenem Feld (`PATCH`, Schritte von 10).

**Neues Feld / Bearbeiten** (Seitenleiste rechts, Handy: Vollbild-Blatt):
1. **Bezeichnung** in drei Eingaben (English, Deutsch, Tiếng Việt); mindestens eine Pflicht, je max. 80 Zeichen.
2. **Schlüssel**: wird beim Tippen der englischen (sonst ersten) Bezeichnung vorgeschlagen: klein, Umlaute/Diakritika entfernt (ä→ae, ö→oe, ü→ue, ß→ss, đ→d, sonst Akzente weg), Leer- und Sonderzeichen → `_`, muss mit Buchstaben beginnen, 2–40 Zeichen (`^[a-z][a-z0-9_]{1,39}$`). Frei änderbar **nur beim Anlegen**; danach schreibgeschützt mit Hinweis „The key is used in placeholders and segments and cannot be changed.“ Daneben die Vorschau des Platzhalters `{{custom.<key>}}` mit Kopier-Knopf.
3. **Typ** (nur beim Anlegen): Text, Zahl, Datum, Ja/Nein, Auswahl (eine Option), Mehrfachauswahl. Danach schreibgeschützt.
4. **Optionen** (nur Auswahl/Mehrfachauswahl, 1–100): Liste mit Wert (max. 80 Zeichen, eindeutig) und optionalen Bezeichnungen je Sprache (aufklappbar „Translations“). Hinzufügen, umsortieren, entfernen. Entfernen einer Option, die bei Kontakten gesetzt ist, lehnt der Server mit `409 option_in_use` ab → Meldung „This option is used by {count} contacts. Change those contacts first or archive the field.“
5. **Pflichtfeld** (Schalter) mit Erklärung: „Required fields must be filled in the contact form. Contacts imported without a value are kept.“
6. Speichern → `POST /api/contact-fields` bzw. `PATCH /api/contact-fields/{id}` (nur geänderte Angaben).

**Archivieren / Löschen** (Menü „…“ je Feld):
- „Archive“ (`PATCH {archived: true}`): Feld verschwindet aus Formularen, Werte bleiben erhalten, Segmente funktionieren weiter. „Restore“ macht es rückgängig.
- „Delete“: Bestätigungsdialog. Antwort `409 field_in_use` → zweiter Dialog: „{count} contacts have a value in this field. Delete the field and all its values? This cannot be undone.“ mit Eingabe des Schlüssels zur Bestätigung; dann `DELETE ...?purge=true`. Antwort `409 field_in_use_by_segments` → „This field is used in segments: {Namen}. Change those segments first.“ mit Links zu den Segmenten (`details.segment_ids`).

Fehler `409 field_exists` am Schlüsselfeld: „A field with this key already exists.“; `409 field_limit_reached`: „Your organisation already has 50 fields. Archive or delete a field first.“; `422 invalid` mit `details.fields.*` an den jeweiligen Eingaben.

## 6. Eigene Felder am Kontakt

### 6.1 Kontaktformular (Anlegen/Bearbeiten, Seitenleiste aus CCM1)
- Unter den Standardfeldern neuer Abschnitt **„More details“** mit **Geburtstag** (Datumsauswahl, optional, 1900–2100) und allen **aktiven** Feldern in `position`-Reihenfolge.
- Eingabe je Typ: Text (einzeilig; mehrzeilig ab 120 Zeichen Inhalt, max. 500), Zahl, Datum, Ja/Nein (Schalter mit drei Zuständen: ja / nein / leer), Auswahl (Dropdown mit „—“ für leer), Mehrfachauswahl (Chips mit Suche; Handy: Liste mit Häkchen).
- Pflichtfelder mit Sternchen; beim Speichern im Formular als Pflicht prüfen.
- Speichern: zuerst Standardfelder wie bisher (`POST`/`PATCH /api/contacts`), danach – nur wenn sich etwas geändert hat – `PATCH /api/contacts/{id}/custom` mit `{"values": {geänderte Schlüssel: Wert oder null}, "birthday": ...}`. Leeren eines Feldes sendet `null`.
- Fehler `422` mit `details.fields.custom.<key>` am jeweiligen Feld anzeigen: `invalid_type`/`invalid_value` „Please check this value.“, `not_an_option` „Please choose one of the options.“, `too_long` „Too long (max. 500 characters).“, `required` „This field is required.“, `field_archived` „This field was archived in the meantime.“, `unknown_field` „This field no longer exists.“ (dann Felder neu laden).

### 6.2 Kontaktdetail (`/contacts/:contactId`)
- Karte **„More details“** im Überblick: Geburtstag (Tag und Monat, Jahr kleiner) und alle Felder mit Wert; leere Felder ausgeblendet mit Link „Show empty fields“. Archivierte Felder mit Wert grau mit Hinweis „archived“.
- Ja/Nein als „Yes/No“ (übersetzt), Auswahl mit Optionsbezeichnung, Mehrfachauswahl als Chips, Datum und Zahl lokalisiert.
- Bearbeiten-Stift öffnet das Formular aus 6.1 an dieser Stelle.

### 6.3 Kontaktliste
- Spaltenauswahl (Desktop/Tablet: Menü „Columns“) bietet zusätzlich Geburtstag und aktive Felder an; Auswahl lokal speichern (`localStorage`, nur Ansichtseinstellung). Werte stammen aus `contact.custom`/`contact.birthday` der Listenantwort (sind diese Eigenschaften noch nicht vorhanden, Spalten ausblenden, kein Fehler).

## 7. Import: Spalten zuordnen (Erweiterung des CCM1-Imports)

- Im Zuordnungsschritt sind die Ziele jetzt gruppiert: **Standard** (E-Mail, Vorname, Nachname, Anrede, Organisation, Sprache, Tags), **Geburtstag** (`birthday`), **Eigene Felder** (`custom.<key>` für jedes aktive Feld, Anzeige mit Bezeichnung und Typ-Symbol), **Ignorieren**.
- Der Server schlägt passende Ziele vor (`suggested_mapping`, auch nach Schlüssel oder Bezeichnung eines Feldes); Vorschlag übernehmen, Person kann ändern. Jedes Ziel außer „Ignorieren“ höchstens einmal.
- Hinweise unter der Tabelle: „Dates: 2024-12-31, 31.12.2024 or 31/12/2024. Yes/No: yes, no, ja, nein, có, không, 1, 0. Multiple choices: separate with |. Choices match the value or a translation.“
- Ergebnis: Zeilen mit ungültigem Wert werden übersprungen (`errors[]` mit `code: value_invalid` und `field`, z. B. `custom.tarif`). In der Fehlerliste: „Row {row}: invalid value for {Feldbezeichnung}“.
- Bei „Update existing contacts“ ergänzt der Server nur leere Werte (bestehende bleiben) – Text dazu: „Existing values are kept; only empty fields are filled.“

## 8. Segmente

### 8.1 Liste (`/contacts/segments`)
- `GET /api/segments` (Suche `q`, Paging mit `next_cursor`).
- Je Segment: Name, Beschreibung (eine Zeile), **Anzahl** aus `snapshot.count` mit „as of {relative Zeit}“ (`snapshot.computed_at`), Kennzeichen „outdated“, wenn `snapshot.stale`, zuletzt geändert.
- Aktionen: Öffnen, „Refresh count“ (`POST /refresh`, Knopf dreht sich während der Anfrage), Duplizieren (nur Oberfläche: Editor mit kopierter Definition und Name „… (copy)“), Löschen (Bestätigung; `409 segment_in_use` → „This segment is used by campaigns: {Links}“).
- Leerer Zustand: kurze Erklärung + Knopf „Create segment“ + drei Vorlagen zum Start (nur als vorausgefüllte Definition, nicht gespeichert): „Birthday this month“ (`birthday month_eq` aktueller Monat), „New in the last 30 days“ (`created_at within_last_days 30`), „Subscribed to the newsletter“ (`consent_marketing eq granted`).

### 8.2 Segment-Editor (`/contacts/segments/new`, `/contacts/segments/:segmentId`)
Aufbau Desktop: links der **Regel-Baukasten**, rechts eine feste Karte **„Who matches“** (Live-Zahl). Tablet: Karte oben als schmale Leiste. Handy: Live-Zahl als fixe Leiste unten über dem Speichern-Knopf.

**Kopf:** Name (Pflicht, max. 80), Beschreibung (optional, max. 300).

**Regel-Baukasten (Gruppen mit UND/ODER):**
- Die Wurzel ist eine Gruppe. Jede Gruppe hat oben einen Umschalter **„Match ALL of these“ / „Match ANY of these“** (`op: all|any`) und darunter Zeilen.
- Jede Zeile ist eine **Bedingung** (Feld → Operator → Wert) oder eine **verschachtelte Gruppe** (eingerückt, farbig abgesetzter Rand). Knöpfe je Gruppe: „Add condition“, „Add group“. Je Zeile: Entfernen, Duplizieren.
- Grenzen sichtbar durchsetzen: höchstens **3 Ebenen** (auf Ebene 3 ist „Add group“ gesperrt mit Tooltip), höchstens **30 Bedingungen** insgesamt (Zähler „12/30 conditions“), jede Gruppe mindestens eine Zeile (leere Gruppe beim Entfernen der letzten Zeile mit entfernen).
- Zwischen den Zeilen einer Gruppe steht klein „and“ bzw. „or“, damit der Satz lesbar ist.

**Felder und Operatoren** (genau diese; Werte gemäß Vertrag `SegmentsCondition`):

| Feld (Anzeige) | `field` | Operatoren (Anzeige) | Werteingabe |
|---|---|---|---|
| E-Mail-Domain | `email_domain` | is / is not (`eq`/`neq`), is one of / is none of (`in`/`not_in`) | Text bzw. Chips (z. B. `example.org`) |
| Tags | `tags` | has any of / has all of / has none of | Chips mit Vorschlägen aus vorhandenen Tags |
| Beziehung | `relationship` | is / is not / is one of / is set / is empty | Auswahl der sechs Beziehungen |
| Sprache | `locale` | is / is not / is one of / is set / is empty | en / de / vi (+ freie zweistellige Eingabe) |
| Gruppe | `group` | is in any of / is in none of (`in_any`/`in_none`) | Mehrfachauswahl der Gruppen (`GET /api/contact-groups`) |
| Eigenes Feld | `custom` + `key` | je Typ (unten) | je Typ |
| Geburtstag | `birthday` | in month (`month_eq`) / on day (`month_day_eq`) / is set / is empty | Monat (1–12) bzw. Tag + Monat |
| Angelegt | `created_at` | in the last … days / more than … days ago | Zahl 1–3650 |
| Newsletter-Einwilligung | `consent_marketing` | is / is not / is one of | none / pending / granted / withdrawn (übersetzt: „no answer“, „waiting for confirmation“, „subscribed“, „withdrawn“) |
| Kampagne erhalten | `campaign` | received / did not receive | Auswahl einer versendeten Kampagne (`GET /api/campaigns?status=sent,sending`) |
| Mail zugestellt | `delivered` | in the last … days / not in the last … days | Zahl 1–3650 |

Eigene Felder (nur aktive und archivierte mit Kennzeichen; Typ bestimmt Operatoren):
- Text: is / is not / contains / is set / is empty
- Zahl, Datum: = / ≠ / > / ≥ / < / ≤ / is set / is empty (Datum mit Datumsauswahl, „before/after“ als Anzeige für `lt`/`gt`)
- Ja/Nein: is yes / is no (`eq true/false`) / is set / is empty
- Auswahl: is / is not / is one of / is set / is empty
- Mehrfachauswahl: contains / contains any of (`in`) / contains all of (`has_all`) / is set / is empty

Hinweise im Editor: „is not“ schließt Kontakte ohne Wert ein (Tooltip). „Newsletter consent“ und „blocked addresses“ werden bei Kampagnen ohnehin geprüft – das Segment muss sie nicht enthalten (Info-Text in der Karte).

**Live-Zahl („Who matches“):** große Zahl `count`, darunter „{marketing_eligible} of them can receive newsletters“ und bis zu 5 Beispiele (Name, E-Mail) aus `sample`. Während der Anfrage dezenter Ladezustand (alte Zahl bleibt sichtbar). Unvollständige Bedingungen: Zahl ausgeblendet, Hinweis „Complete the highlighted conditions.“; die betroffenen Zeilen rot umrandet. Serverfehler `422` mit `details.path` (z. B. `$.rules[1].rules[0].operator`) auf die Zeile abbilden und dort anzeigen; `segment_timeout`: „This segment is too complex to count right now. Simplify the rules.“

**Speichern:** neu `POST /api/segments`, sonst `PATCH` mit `version` (bei `409 version_conflict`: „This segment was changed by someone else. Reload?“). Nach dem Speichern zeigt die Seite den Stand (`snapshot.count`, Zeitpunkt). Unterhalb der Regeln: Reiter **„Members“** – `GET /api/segments/{id}/contacts` mit Umschalter „Saved list / Live“ (`source=snapshot|live`), Tabelle wie die Kontaktliste (Name, E-Mail, Einwilligung, gesperrt), Paging. Knopf „Refresh count“.

Nur Leserecht (`viewer`): Editor schreibgeschützt (Felder deaktiviert), Live-Zahl und Mitglieder sichtbar.

### 8.3 Verwendung in Kampagnen (Erweiterung `ccm2-kampagnen.md`, Zielgruppe im Editor)
- Im Zielgruppen-Wähler neben Gruppen und Tags ein dritter Abschnitt **„Segments“**: Mehrfachauswahl (höchstens 20) mit Name und Stand-Zahl; Link „Create segment“ öffnet den Editor in neuem Reiter.
- Text über der Auswahl: „Recipients are everyone in the selected groups, tags **or** segments – and only those who agreed to receive newsletters and are not blocked.“
- Speichern in `audience.segment_ids` (`POST`/`PATCH /api/campaigns`). Vorschau der Zahlen weiter über `POST /api/campaigns/audience/preview` mit `segment_ids` (der Server berechnet die Segmente dabei neu).
- Fehler `422 details.fields.audience = segment_not_found` → „One of the selected segments no longer exists.“ und Auswahl bereinigen.
- Im Bestätigungsdialog „Send/Schedule“ zusätzlich: „Segments are recalculated now. If the number changed, please confirm again.“ (Antwort `409 confirm_mismatch` wie bisher behandeln: neue Zahl zeigen, erneut bestätigen lassen). Bei geplantem Versand Hinweis: „For scheduled campaigns the segment list from now is used; consent and blocks are checked again at sending time.“

## 9. Platzhalter-Auswahl (Kampagnen-Editor, Composer, Vorlagen)

- Der bestehende Platzhalter-Knopf („Insert placeholder“) bekommt eine zweite Gruppe **„Contact fields“** mit allen aktiven Feldern der Typen Text, Zahl, Datum, Auswahl, Mehrfachauswahl (Ja/Nein nicht anbieten). Einfügen als `{{custom.<key>}}` an der Cursor-Position (in Betreff, Vorschauzeile und Text).
- Im Editor werden Platzhalter als nicht editierbare „Chips“ angezeigt (Bezeichnung des Feldes, Tooltip mit `{{custom.<key>}}`); gespeichert wird der Text `{{custom.<key>}}`.
- Hinweis unter der Gruppe: „If a contact has no value, the placeholder stays empty. Check the preview.“ Die Vorschau (`/preview`) liefert `missing_fields` – dort auch `custom.<key>` übersetzen: „{Feldbezeichnung} is empty for this recipient.“
- Platzhalter in normalen Unterhaltungen (Modus `conversation`) werden wie bisher nicht ersetzt – vorhandene Warnung gilt auch für `{{custom.*}}`.

## 10. Geräte

- **Desktop (≥ 1200 px):** Feldverwaltung als Tabelle mit Seitenleiste; Segment-Editor zweispaltig (Baukasten | Live-Zahl, Karte bleibt beim Scrollen sichtbar).
- **Tablet (768–1199 px):** Feldtabelle ohne Schlüsselspalte (Schlüssel im Detail); Segment-Editor einspaltig, Live-Zahl als schmale Leiste oben (sticky). Verschachtelte Gruppen mit 12 px Einrückung je Ebene.
- **Handy (< 768 px, geprüft in 375 × 812):** Felder als Karten, Bearbeiten als Vollbild-Blatt. Jede Bedingung als Karte mit drei untereinander stehenden Auswahlen (Feld, Operator, Wert); Gruppen mit farbigem linkem Rand statt Einrückung; Live-Zahl als fixe Leiste unten. Mehrfachauswahlen als Vollbild-Liste mit Suche. Alle Knöpfe mindestens 44 px hoch, Umschalter UND/ODER als großer Segment-Umschalter.
- Prüfen in 375 × 812, 768 × 1024, 1024 × 768, 1440 × 900.

## 11. Texte (en verbindlich; de/vi über i18n)

| Schlüssel | en |
|---|---|
| `fields.title` | Contact fields |
| `fields.intro` | Add your own fields to contacts, for example a membership number or a plan. You can use them in segments and as placeholders in emails. |
| `fields.new` | New field |
| `fields.used` | {used} of {max} fields used |
| `fields.key` | Key |
| `fields.key_locked` | The key is used in placeholders and segments and cannot be changed. |
| `fields.type.text` / `.number` / `.date` / `.boolean` / `.select` / `.multiselect` | Text / Number / Date / Yes/No / Choice / Multiple choice |
| `fields.options` | Options |
| `fields.required` | Required |
| `fields.required_hint` | Required fields must be filled in the contact form. Contacts imported without a value are kept. |
| `fields.archive` / `fields.restore` / `fields.delete` | Archive / Restore / Delete |
| `fields.delete_values` | {count} contacts have a value in this field. Delete the field and all its values? This cannot be undone. |
| `fields.in_segments` | This field is used in segments: {names}. Change those segments first. |
| `fields.option_in_use` | This option is used by {count} contacts. Change those contacts first or archive the field. |
| `fields.limit` | Your organisation already has 50 fields. Archive or delete a field first. |
| `fields.more_details` | More details |
| `fields.birthday` | Birthday |
| `segments.title` | Segments |
| `segments.intro` | A segment finds contacts by rules. Use it as the audience of a campaign. |
| `segments.new` | Create segment |
| `segments.match_all` / `segments.match_any` | Match ALL of these / Match ANY of these |
| `segments.and` / `segments.or` | and / or |
| `segments.add_condition` / `segments.add_group` | Add condition / Add group |
| `segments.limits` | {count}/30 conditions · up to 3 levels |
| `segments.matches` | Who matches |
| `segments.eligible` | {count} of them can receive newsletters |
| `segments.as_of` | as of {time} |
| `segments.outdated` | outdated |
| `segments.refresh` | Refresh count |
| `segments.members` | Members |
| `segments.saved_list` / `segments.live` | Saved list / Live |
| `segments.incomplete` | Complete the highlighted conditions. |
| `segments.timeout` | This segment is too complex to count right now. Simplify the rules. |
| `segments.in_use` | This segment is used by campaigns: {names} |
| `segments.consent_note` | Newsletter consent and blocked addresses are always checked when sending. |
| `segments.neq_hint` | “is not” also includes contacts without a value. |
| `segments.audience_text` | Recipients are everyone in the selected groups, tags or segments – and only those who agreed to receive newsletters and are not blocked. |
| `segments.recalculated` | Segments are recalculated now. If the number changed, please confirm again. |
| `segments.scheduled_note` | For scheduled campaigns the segment list from now is used; consent and blocks are checked again at sending time. |
| `segments.not_found` | One of the selected segments no longer exists. |
| `placeholders.contact_fields` | Contact fields |
| `placeholders.empty_hint` | If a contact has no value, the placeholder stays empty. Check the preview. |
| `placeholders.missing` | {field} is empty for this recipient. |
| `rules.*` | Anzeigetexte der Felder und Operatoren aus der Tabelle in 8.2 |
| `feature.segments_locked` | Custom fields and segments are not included in your plan. |

## 12. Neue Fehlercodes

| Code | Status | Verhalten (en) |
|---|---|---|
| `field_exists` | 409 | Am Schlüssel: „A field with this key already exists.“ |
| `field_limit_reached` | 409 | `fields.limit` |
| `option_in_use` | 409 | `fields.option_in_use` |
| `field_in_use` | 409 | Dialog `fields.delete_values` |
| `field_in_use_by_segments` | 409 | `fields.in_segments` mit Links |
| `segment_exists` | 409 | Am Namen: „A segment with this name already exists.“ |
| `segment_in_use` | 409 | `segments.in_use` mit Links |
| `segment_timeout` | 422 | `segments.timeout` |
| `feature_unavailable` | 403 | Gesperrt-Zustand `feature.segments_locked` |
| `invalid` mit `details.fields.definition` | 422 | Zeile über `details.path` markieren; `group_not_found` „This group no longer exists.“, `campaign_not_found` „This campaign no longer exists.“, `unknown_field` „This field no longer exists.“, sonst „Please check this condition.“ |
| `invalid` mit `details.fields.custom.<key>` | 422 | siehe 6.1 |
| `rate_limited` | 429 | Live-Zahl: grau, nach 10 s erneut (siehe 1) |

## 13. Abnahme (prüft Claude am Server)

- Build fehlerfrei, `npm run i18n:check` grün für **en, de und vi** (keine leeren Werte).
- Kein Aufruf außer `/api/*` und `/auth/*`; keine Auswertung von Regeln im Browser; Zahlen nur aus Server-Antworten.
- Segment-Editor erzeugt genau die Struktur aus `SegmentsGroup`/`SegmentsCondition` (keine zusätzlichen Eigenschaften); Grenzen 3 Ebenen / 30 Bedingungen in der Oberfläche durchgesetzt.
- Live-Zahl entprellt, bricht veraltete Anfragen ab und übersteht `429`.
- Feldwerte nie als HTML gerendert; Platzhalter als Text `{{custom.<key>}}` eingefügt.
- Datum ohne Zeitzonenverschiebung (Test: 1. Januar in Zeitzone UTC−8 und UTC+7).
- Rollen: `viewer` kann Segmente ansehen, aber nichts ändern; `sender` kann Segmente, aber keine Felddefinitionen ändern.
- Alle Seiten auf 375 px, 768 px und Desktop bedienbar.

## 14. Reihenfolge

1. i18n-Schlüssel (alle drei Sprachen) und Rechte-/Freischaltungslogik
2. Kontaktfelder verwalten (5)
3. Felder im Kontaktformular und -detail (6), Spalten der Kontaktliste
4. Import-Zuordnung (7)
5. Segmentliste und Segment-Editor mit Live-Zahl (8.1, 8.2)
6. Zielgruppe in Kampagnen (8.3) und Platzhalter-Auswahl (9)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist. Teile 6.3, 7, 8.3 und 9 setzen serverseitige Ergänzungen voraus (Patches `segments-import`, `segments-campaign-audience`, `segments-placeholders`); fehlen sie noch, blendet die Oberfläche die jeweilige Ergänzung aus, ohne Fehler zu zeigen (z. B. kein `custom` in der Kontaktliste, kein `segment_ids` in der Kampagnenantwort).
