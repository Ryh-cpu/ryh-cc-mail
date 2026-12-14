# RyhCC Mail – Auftrag CCM2: Postfach (Papierkorb, Ordner, Weiterleiten, Signaturen, Vorlagen, Suche, Sammelaktionen)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/mailbox.yaml` (neuer Vertrag für dieses Modul)

---

## 0. Worum es geht

Das Postfach wird vollständig: Papierkorb, eigene Ordner mit Zählern in der Seitenleiste, Allen antworten und Weiterleiten, Signaturen, Vorlagen, Suche über das ganze Postfach und Sammelaktionen in der Liste.

**Es gelten alle Regeln aus CCM1 und Nachtrag 1 unverändert**, besonders:
- **Nur Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel.
- Alle Aufrufe **relativ** (`/api/...`), `credentials: "same-origin"`, über den **einen** API-Client `src/lib/api.ts`. Jeder schreibende Aufruf (POST, PATCH, PUT, DELETE) schickt `X-CCM-Request: 1`.
- Typen aus dem Vertrag erzeugen (`openapi.yaml` **und** `fragments/mailbox.yaml`). Keine erfundenen Felder oder Endpunkte. Fehlt etwas: `docs/api-wuensche.md`.
- Keine Beispieldaten, keine erfundenen Zahlen. Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“.
- Mail-HTML (Vorschau, empfangene Mails, zitierte Originale) **nur** im `<iframe sandbox="" srcdoc=...>` ohne `allow-*`. Nie `dangerouslySetInnerHTML` für Mailinhalte.
- Doppelklicks verhindern: jeder Knopf, der etwas ändert, ist gesperrt, solange die Anfrage läuft.

## 1. Funktionsschalter für dieses Modul

`GET /api/me` → `features.templates` und `features.signatures` stehen dort noch auf `not_available_yet`. **Für alles in diesem Auftrag gilt stattdessen `GET /api/mailbox/features`** (einmal nach `/api/me` laden, im Query-Cache halten, beim Organisationswechsel mit leeren):

| Schlüssel | steuert |
|---|---|
| `trash` | Papierkorb (Ordner, Knöpfe „Delete“, „Restore“) |
| `custom_folders` | eigene Ordner in der Seitenleiste, „Move to folder“ |
| `counters` | Zähler in der Seitenleiste |
| `reply_all` | Knopf „Reply all“ |
| `forward` | Knopf „Forward“ (bei gesendeten Nachrichten auch ohne Posteingang) |
| `signatures` | Einstellungsseite Signaturen, Knopf „Signature“ im Composer |
| `templates` | Seite Vorlagen, „From template“ |
| `search` | Suchfeld oben |
| `bulk_actions` | Auswahl-Checkboxen in der Unterhaltungsliste |
| `trash_retention_days` | Zahl im Hinweis „Items in Trash are deleted after {days} days.“ |

`enabled: false` → Funktion ausblenden bzw. ruhigen Hinweis mit `reason` (Texte wie CCM1 Abschnitt 6). Schaltet der Integrator die Werte später in `/api/me` frei, gilt weiter dieser Endpunkt.

**Neue Rechte** in `me.permissions`: `templates.manage_org`, `signatures.manage_org`, `mailbox.delete` (nur owner/admin). Sichtbarkeit danach, der Server prüft trotzdem.

## 2. Seitenleiste mit Ordnern und Zählern

`GET /api/mailbox/counters` beim Start, nach jeder Aktion, die Ordner ändert (Query invalidieren), und alle 30 s, solange das Fenster sichtbar ist.

Reihenfolge der Navigation:
1. **Compose** (Knopf)
2. **Inbox** – Plakette `folders.inbox.unread` (nur wenn > 0)
3. **Drafts** – Plakette `messages.drafts` (Gesamtzahl, grau)
4. **Sent**
5. **Archive** – Plakette `folders.archive.unread` (nur wenn > 0)
6. **Spam** – Plakette `folders.spam.unread` (gedämpft)
7. **Trash** – Plakette `trash_total` (grau)
8. Überschrift **Folders** mit Knopf „+“ (nur mit `inbox.write`), darunter die eigenen Ordner aus `GET /api/mailbox/folders` in Server-Reihenfolge, je Ordner ein Farbpunkt (`color`, sonst neutral) und Plakette `custom[].unread`
9. **Templates**, **Contacts**, **Settings**

- `folders` ist `null`, wenn der Posteingang aus ist: dann keine Posteingangs-Ordner und keine eigenen Ordner.
- `messages` ist `null` ohne `messages.read`.
- Plaketten ab 1000 als „999+“.

**Eigene Ordner verwalten** (Recht `inbox.write`):
- „+“ öffnet einen kleinen Dialog: Name (1–60 Zeichen, keine `<` `>`), Farbe aus 8 festen Farben (Hex), Position ergibt sich aus dem Ziehen.
- Kontextmenü am Ordner (Rechtsklick bzw. „…“ am Handy): Rename, Color, Delete.
  - Delete mit Bestätigung: „Delete folder ‘{name}’? Conversations stay in Inbox or Archive.“
- Sortieren per Ziehen (Tastatur: Pfeile mit Alt) → `PATCH /api/mailbox/folders/{id} { position }` für die geänderten Ordner.
- Fehler: `folder_exists` am Namensfeld „A folder with this name already exists.“, `too_many_folders` „You can have up to {max} folders.“

## 3. Unterhaltungsliste (Inbox, Archive, Spam, Trash, eigene Ordner)

Die Oberfläche nutzt für alle Ordner **`GET /api/mailbox/conversations`** (nicht mehr `/api/conversations`):
- Systemordner: `?folder=inbox|archive|spam|trash`
- Eigener Ordner: `?custom_folder_id=<id>` (zeigt nur Unterhaltungen in Inbox und Archive)
- Filter „Unread only“: `&unread=true`
- „Load more“ über `next_cursor`
- Route: `/inbox`, `/archive`, `/spam`, `/trash`, `/folders/:folderId`

Pro Zeile wie bisher (Absender, Betreff, Vorschau, Zeit, Anhang-Symbol, ungelesen fett), dazu:
- Farbetikett des eigenen Ordners (`custom_folder_id`), wenn die Liste nicht schon dieser Ordner ist
- Im Papierkorb: „Deleted on {date}“ = `trashed_at + trash_retention_days`

**Aktionen an einer Unterhaltung** (Kopf der Lesespalte und Kontextmenü):
- **Delete** (Papierkorb): `POST /api/mailbox/conversations/{id}/trash`. Toast „Moved to Trash“ mit Knopf „Undo“ (= `/restore`), 6 s sichtbar.
- **Move to folder…**: Auswahlliste der eigenen Ordner plus „No folder“ → `PUT /api/mailbox/conversations/{id}/custom-folder { custom_folder_id, archive: true }`. Mit „No folder“: `custom_folder_id: null, archive: false`.
- **Archive / Spam / Inbox**: wie bisher `PATCH /api/conversations/{id} { folder }`.
- **Mark as read/unread**: wie bisher `PATCH /api/conversations/{id} { read }`.
- Im Papierkorb stattdessen: **Restore** (`POST …/restore`) und **Delete forever** (nur mit `mailbox.delete`): Bestätigungsdialog „Delete this conversation forever? This cannot be undone.“ → `DELETE /api/mailbox/conversations/{id}`.

**Kopfband im Papierkorb:** „Items in Trash are deleted after {days} days.“ und, mit `mailbox.delete`, Knopf **Empty trash**:
- Bestätigung „Delete all items in Trash forever? This cannot be undone.“
- `POST /api/mailbox/trash/empty` so lange wiederholen, wie `remaining > 0` und `deleted > 0` (Fortschritt anzeigen).
- `in_use > 0` → Hinweis „{n} items are still used elsewhere and were kept.“
- `too_recent > 0` → Hinweis „{n} sent messages were kept: they can be deleted 7 days after sending.“

**Tastatur (Desktop):** `#` oder `Entf` = Delete, `e` = Archive, `v` = Move to folder, `Shift+U` = unread, `r` = Reply, `a` = Reply all, `f` = Forward, `/` = Suche. Keine Kürzel in Eingabefeldern.

## 4. Sammelaktionen

Nur wenn `features.bulk_actions.enabled` und Recht `inbox.write`.
- Checkbox je Zeile (am Handy: langes Drücken startet den Auswahlmodus), oben „Select all on this page“.
- Höchstens **200** ausgewählt. Bei mehr: Hinweis „You can select up to 200 conversations at once.“ und weitere Checkboxen gesperrt.
- Werkzeugleiste ersetzt den Listenkopf, solange etwas ausgewählt ist: „{n} selected“, **Mark read**, **Mark unread**, **Archive**, **Move to folder…**, **Spam**, **Delete** (im Papierkorb: **Restore**, **Delete forever** mit `mailbox.delete`).
- Aufruf: `POST /api/mailbox/conversations/bulk { ids, action, folder?, custom_folder_id? }`
  - `mark_read` | `mark_unread` | `trash` | `restore`
  - `move` mit `folder: inbox|archive|spam`
  - `set_custom_folder` mit `custom_folder_id` (oder `null`)
- Ergebnis: Toast „{updated} conversations updated.“ Ist `skipped` nicht leer: „{n} could not be changed.“ (keine IDs anzeigen). Danach Liste und Zähler neu laden, Auswahl leeren.
- „Delete forever“ im Papierkorb gibt es nicht als Sammelaktion des Servers: nacheinander `DELETE` je Unterhaltung (max. 200), mit Fortschritt; vorher eine Bestätigung für alle.

## 5. Entwürfe, Gesendet, Fehlgeschlagen: Papierkorb für Nachrichten

Listen ab jetzt über **`GET /api/mailbox/messages?folder=drafts|outbox|sent|failed|trash`** (blendet Nachrichten im Papierkorb aus; `trash` zeigt sie). Felder siehe `MailboxMessageItem`.

- In der Detailansicht und in Listenzeilen: **Delete** → `POST /api/mailbox/messages/{id}/trash`, Toast mit „Undo“ (`/restore`).
  - Nicht bei `state` = `queued`/`sending` (Knopf gesperrt, Hinweis „Sending in progress – cancel first.“); der Server antwortet sonst `message_in_progress`.
- **Entwürfe** wie bisher endgültig löschen ist weiter möglich (`DELETE /api/messages/{id}`), aber der Standard-Knopf ist jetzt „Move to Trash“.
- Der Papierkorb (Abschnitt 3) zeigt **zwei Reiter**: „Conversations“ und „Messages“ (Reiter „Conversations“ nur mit Posteingang).
  - Reiter Messages: **Restore** und **Delete forever** (`DELETE /api/mailbox/messages/{id}`, Recht `mailbox.delete`).
- Ein Entwurf im Papierkorb kann nicht gesendet werden: Öffnet die Person ihn, zeigt der Composer ein Band „This draft is in Trash.“ mit Knopf „Restore“; „Send…“ ist gesperrt. (Der Server blockt zusätzlich mit Blocker `message_in_trash`.)

## 6. Antworten, Allen antworten, Weiterleiten

Alle drei legen einen vorbefüllten Entwurf an und öffnen ihn im Composer (`/compose/:messageId`):

`POST /api/mailbox/drafts { reply_mode, conversation_id | inbound_id | message_id }`

| Knopf | Body | Wo |
|---|---|---|
| **Reply** | `{ reply_mode: "reply", inbound_id }` | an jeder eingegangenen Mail der Unterhaltung; im Kopf der Unterhaltung mit `conversation_id` (letzte eingegangene Mail) |
| **Reply all** | `{ reply_mode: "reply_all", inbound_id }` bzw. `conversation_id` | wie Reply; nur wenn die Mail weitere Empfänger hatte (To + Cc > 1) |
| **Forward** | `{ reply_mode: "forward", inbound_id }` | an eingegangenen Mails |
| **Forward** | `{ reply_mode: "forward", message_id }` | in der Detailansicht gesendeter Nachrichten (nicht bei Entwürfen) |

- Reply all: Der Server setzt Cc ohne die eigenen Adressen der Organisation und ohne Doppelte. Die Oberfläche zeigt die Cc-Zeile danach ausgeklappt.
- Forward: An ist leer, Fokus springt ins An-Feld. Der Text enthält das zitierte Original. Die Oberfläche zeigt im Editor alles normal an (TipTap-Schema wie CCM1, `blockquote` ist erlaubt).
- `skipped_attachments` nicht leer → gelbes Band im Composer: „{n} attachments were not forwarded:“ mit Dateiname und Grund:
  - `attachment_not_clean` „not checked or blocked by the virus scan“
  - `file_type_not_allowed` „file type not allowed for sending“
  - `too_many_attachments` „more than 10 attachments“
- Klassifizierung ist bei allen drei **leer**. Die Person wählt sie wie bei jedem Entwurf (CCM1 4.2). Kein Vorauswählen.
- Der bisherige Weg `POST /api/messages { reply_to_conversation_id }` funktioniert weiter, neue Oberfläche nutzt nur `/api/mailbox/drafts`.
- Fehler: `not_found` → „This message is no longer available.“; `not_sent` → „Only sent messages can be forwarded.“; `not_available_yet` → Inbox-Hinweis.

## 7. Signaturen

### 7.1 Einstellungen → „Signatures“ (`/settings/signatures`)

Nur wenn `features.signatures.enabled`.
- Zwei Abschnitte:
  1. **My signatures** (Recht `messages.write`) – Liste mit Name, Kennzeichen „Default“, Knöpfe Edit, Delete, „Make default“.
  2. **Organisation signature** – für alle lesbar; bearbeiten nur mit `signatures.manage_org`. Hinweis: „Used when a member has no own default signature.“
- `GET /api/mailbox/signatures` liefert beides (`scope: personal | org`).
- Bearbeiten im Seitenpanel: Name (1–80), Editor (TipTap, gleiches Schema wie der Composer, ohne Überschriften), Schalter „Default“.
  - Zeichenzähler für das gespeicherte HTML: Der Server erlaubt nach Bereinigung **5000 Zeichen**. Zähler ab 90 % orange. Fehler `too_long` am Editor: „Signature is too long (max. 5000 characters).“
  - Speichern: neu `POST /api/mailbox/signatures { name, body_html, is_default, scope }`, ändern `PATCH /api/mailbox/signatures/{id}`.
  - „Make default“ = `PATCH { is_default: true }` (der Server nimmt den alten Standard weg).
  - Löschen mit Bestätigung → `DELETE`.
- Vorschau der Signatur im Sandbox-iframe.
- Leerer Zustand: „No signatures yet. Add one to insert it quickly when writing.“
- `too_many_signatures` → „You can have up to {max} signatures.“

### 7.2 Im Composer

- **Der Server hängt nie eine Signatur an.** Die Oberfläche fügt sie ein, **einmal**:
  - Beim **Anlegen** eines neuen Entwurfs (Compose, Reply, Reply all, Forward, From template) `GET /api/mailbox/signatures/insert` aufrufen. Ist `signature` nicht `null`, deren `body_html` einfügen:
    - neue Mail / Vorlage: ans Ende des Textes, mit einer Leerzeile davor
    - Reply/Reply all/Forward: **über** dem zitierten Original
  - Die eingefügte Signatur als Block mit Markierung (`<div data-ccm-signature>` im Editor, Ausgabe als normale Absätze) halten, damit sie ersetzt werden kann.
  - Beim **Öffnen eines bestehenden Entwurfs** nichts einfügen.
- Knopf **„Signature ▾“** in der Werkzeugleiste: Liste aller Signaturen und „None“. Auswahl ersetzt den markierten Block (`GET /api/mailbox/signatures/insert?signature_id=...`) bzw. entfernt ihn.
- Platzhalter in Signaturen werden nicht ersetzt (es sind normale Texte).

## 8. Vorlagen (`/templates`)

Nur wenn `features.templates.enabled`. Nur Vorlagen für reguläre Nachrichten; Newsletter-Vorlagen gehören zum späteren Modul Kampagnen und erscheinen hier nie.

- **Liste** `GET /api/mailbox/templates?scope=&q=` mit Reitern „All“, „Organisation“, „Mine“, Suchfeld (Name), „Load more“.
  - Je Eintrag: Name, Betreff, Etikett „Organisation“ oder „Personal“, verwendete Platzhalter als Chips, zuletzt geändert.
  - Leer: „No templates yet. Save text you send often, like meeting reminders.“
- **Anlegen/Bearbeiten** (`/templates/new`, `/templates/:id`):
  - Felder: Name (1–120), Bereich „Only me“ / „Whole organisation“ (zweites nur mit `templates.manage_org`; nach dem Anlegen nicht änderbar), Betreff, Editor (wie Composer).
  - Knopf „Insert field“ wie im Composer mit den sechs Platzhaltern. Hinweis: „Fields are filled in only for *Personal message to several contacts*. In a normal email they stay as text.“
  - Fehler `unknown_placeholder` mit `details.unknown_placeholders`: „Unknown field: {{name}}. Allowed: first_name, last_name, full_name, salutation, email, org_name.“
  - Organisationsvorlagen ohne `templates.manage_org`: nur lesbar, Knöpfe ausgeblendet.
  - Löschen mit Bestätigung.
- **„Use template“** (Liste, Detail und im Composer-Menü „From template…“ bei einem leeren neuen Entwurf):
  1. Versandart wählen (die zwei Karten aus CCM1 4.2; „Personal message“ nur mit `messages.send_individual`).
  2. `POST /api/mailbox/templates/{id}/draft { mode }` → neuer Entwurf, Composer öffnen, Signatur einfügen (7.2).
  - Klassifizierung bleibt leer; alle Versandregeln gelten wie immer.

## 9. Suche

Nur wenn `features.search.enabled`.
- Suchfeld oben in der Kopfzeile (am Handy: Lupe öffnet Vollbild-Suche). Ab **2 Zeichen**, 300 ms Verzögerung, max. 100 Zeichen.
- `GET /api/mailbox/search?q=&scope=all|conversations|messages` (Filter-Chips „All“, „Inbox“, „Sent & drafts“), „Load more“ über `next_cursor`.
- Ergebnis (`MailboxSearchHit`):
  - `kind = conversation`: Absender (`party`), Betreff, `snippet`, Ordner-Etikett (`folder`), ungelesen fett → Klick öffnet die Unterhaltung.
  - `kind = message`: Empfänger (`party`), Betreff, Vorschau, Ordner-Etikett (Drafts/Sent/…; Trash grau) → Klick: Entwurf im Composer, sonst Detailansicht.
- Suchbegriff im Ergebnis hervorheben (nur Text, React escaped).
- Leer: „No results for “{q}”.“ Fehler `invalid` → „Enter at least 2 characters.“

## 10. Fehlercodes dieses Moduls

Zusätzlich zu CCM1 (gleiche Behandlung, Texte in i18n):

| Code | Status | Text (en) |
|---|---|---|
| `not_in_trash` | 409 | „This item is not in Trash anymore.“ (Liste neu laden) |
| `in_use` | 409 | „This item is still used elsewhere and can't be deleted.“ |
| `too_recent` | 409 | „Sent messages can be deleted forever 7 days after sending (delivery reports may still arrive). It stays in Trash until then.“ |
| `message_in_progress` | 409 | „Sending in progress – cancel first.“ |
| `not_sent` | 409 | „Only sent messages can be forwarded.“ |
| `folder_exists` | 409 | „A folder with this name already exists.“ |
| `too_many_folders` | 409 | „You can have up to {max} folders.“ |
| `too_many_signatures` | 409 | „You can have up to {max} signatures.“ |
| `not_available_yet` | 403 | Hinweis „Coming soon.“ (Posteingang nicht freigeschaltet) |
| `send_blocked` mit Blocker `message_in_trash` | 422 | „This draft is in Trash. Restore it to send.“ |
| `invalid` (`details.fields`) | 422 | am Feld; Codes `invalid`, `required`, `too_long`, `unknown_placeholder` |
| `rate_limited` | 429 | wie CCM1 |

## 11. Sprache (i18n) – en, de, vi

- Ab diesem Auftrag gibt es **drei** Dateien: `src/i18n/en.json` (vollständig), `src/i18n/de.json` (**vollständig**, Deutsch), `src/i18n/vi.json` (dieselben Schlüssel; Werte dürfen leer sein, Fallback Englisch).
- `npm run i18n:check` prüft alle drei Dateien auf gleiche Schlüssel. Die neuen Schlüssel dieses Auftrags liegen unter `mailbox.*`, `trash.*`, `folders.*`, `bulk.*`, `compose.reply.*`, `compose.forward.*`, `signatures.*`, `templates.*`, `search.*`, `errors.*`.
- Sprachumschalter: English / Deutsch / Tiếng Việt. Der Server speichert derzeit nur `en` und `vi` (`PATCH /api/me/preferences`). Wählt die Person Deutsch, speichert die Oberfläche die Wahl nur lokal (`localStorage`, Ansichtseinstellung) und schickt nichts an den Server; Wunsch „locale de“ in `docs/api-wuensche.md` eintragen.
- Umschalter je Sprache nur zeigen, wenn die Datei zu mindestens 95 % befüllt ist (Regel aus CCM1).
- Mengen mit i18next-Plural (`_one`/`_other`), z. B. „{{count}} selected“. Vietnamesisch hat keine Pluralformen (nur `_other`).
- Datumsangaben („Deleted on …“) mit `Intl.DateTimeFormat` in der aktiven Sprache.
- Die Kopfzeilen im zitierten Original („Forwarded message“, „From:“, „Date:“) kommen vom Server auf Englisch und gehören zum Mailtext; nicht übersetzen.

## 12. Geräte und Layout

- **Desktop (≥ 1200 px):** drei Spalten – Seitenleiste (Ordner, Zähler), Liste, Lesespalte. Sammelaktions-Leiste über der Liste. Suche in der Kopfzeile mit Ergebnis-Dropdown (die ersten 8) und „Show all results“ (eigene Seite `/search?q=`).
- **Tablet (768–1199 px):** Seitenleiste einklappbar (nur Symbole und Plaketten), Liste und Lesespalte nebeneinander; im Hochformat öffnet die Unterhaltung als Vollansicht mit Zurück-Pfeil.
- **Handy (< 768 px):** Seitenleiste als Schublade (Ordner mit Plaketten), untere Leiste: Inbox, Sent, Compose, Search, More. Liste als Karten; Wischen nach links = Delete (Papierkorb, mit Undo), nach rechts = Archive (bei `prefers-reduced-motion` ohne Animation). Auswahlmodus per langem Drücken, Aktionen in einer unteren Leiste. Composer, Signatur- und Vorlagen-Editor in voller Breite.
- Alle Flächen müssen mit 40 % längeren Texten funktionieren (Vietnamesisch, Deutsch). Ordnernamen kürzen mit Auslassungspunkten und `title`.
- Tastatur vollständig bedienbar, sichtbarer Fokus, Kontextmenüs auch über `Shift+F10`/Menütaste.

## 13. Leere Zustände (en)

| Ort | Text |
|---|---|
| Inbox leer | „No conversations here.“ |
| Eigener Ordner leer | „This folder is empty. Use ‘Move to folder’ on a conversation.“ |
| Papierkorb leer | „Trash is empty.“ |
| Entwürfe leer | „No drafts.“ |
| Suche ohne Treffer | „No results for “{q}”.“ |
| Signaturen leer | „No signatures yet. Add one to insert it quickly when writing.“ |
| Vorlagen leer | „No templates yet. Save text you send often, like meeting reminders.“ |
| Posteingang nicht freigeschaltet | Ordner, Sammelaktionen, Reply all ausgeblendet; Forward nur bei gesendeten Nachrichten |

## 14. Abnahme (prüft Claude am Server)

- Build fehlerfrei, `npm run i18n:check` grün für **en, de, vi**, `de.json` vollständig.
- Nur Aufrufe an `/api/*` und `/auth/*`, alle schreibenden mit `X-CCM-Request: 1`.
- Signatur wird beim Anlegen eines Entwurfs genau einmal eingefügt, beim Öffnen eines bestehenden Entwurfs nie.
- Zitierte Originale und Signatur-Vorschau nur im Sandbox-iframe bzw. im TipTap-Editor, nie per `dangerouslySetInnerHTML`.
- Papierkorb: Undo-Toast funktioniert; „Delete forever“ und „Empty trash“ nur mit `mailbox.delete` sichtbar und immer mit Bestätigung.
- Sammelaktionen nie mit mehr als 200 IDs.
- Handy (375 px), Tablet (768 px) und Desktop (1280 px) bedienbar.

## 15. Reihenfolge

1. API-Typen aus `fragments/mailbox.yaml`, `GET /api/mailbox/features`, i18n auf drei Sprachen umstellen (11)
2. Seitenleiste mit Zählern und eigenen Ordnern (2), Listen über `/api/mailbox/conversations` und `/api/mailbox/messages` (3, 5)
3. Papierkorb für Unterhaltungen und Nachrichten (3, 5)
4. Reply all und Forward (6)
5. Signaturen (7)
6. Vorlagen (8)
7. Suche (9) und Sammelaktionen (4)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist.
