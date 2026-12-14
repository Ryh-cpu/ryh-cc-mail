# RyhCC Mail – Auftrag CCM4: Zusammenarbeit (Kommentare, Zuweisung, Status, Benachrichtigungen, gemeinsame Entwürfe, Freigaben)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/collab.yaml` (neuer Vertrag für dieses Modul)
- falls noch nicht im Projekt: `api/fragments/mailbox.yaml` (Postfach, Entwürfe, Papierkorb) und `api/fragments/org.yaml` (Einstellungen)

---

## 0. Worum es geht

Das Team arbeitet gemeinsam im Organisations-Posteingang und an Entwürfen – wie bei geteilten Postfächern in Zoho Mail/Workplace:
interne Kommentare mit @Erwähnungen neben jeder Unterhaltung und jedem Entwurf, Zuweisung an eine Person, Bearbeitungsstatus,
Stern, Schlagwörter und Zurückstellen (Snooze) für Unterhaltungen des Org-Posteingangs, Benachrichtigungseinstellungen,
Ansichten „Mir zugewiesen“ und „Nicht zugewiesen“, eine Glocke mit Benachrichtigungen, gemeinsames Bearbeiten von Entwürfen
(mit Anzeige, wer gerade schreibt) und ein Freigabeprozess: Ist er eingeschaltet, wird eine Mail erst nach Freigabe durch eine
berechtigte Person versendet. Zu jedem Element gibt es einen Verlauf (Kommentare, Zuweisung, Status, Freigaben, Mail-Ereignisse).

**Leitlinie: Interne Kommentare sind nie Teil einer Mail.** Sie stehen optisch klar getrennt vom Mailinhalt (eigene Spalte bzw.
eigenes Blatt, andere Hintergrundfarbe, Schloss-Symbol und Kennzeichnung „Intern – nur für Ihr Team sichtbar“). Kein Knopf
übernimmt einen Kommentar in eine Antwort.

**Es gelten alle Regeln aus CCM1, Nachtrag 1, CCM2 und CCM4 unverändert**, besonders:
- **Nur Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel,
  keine Push-Dienste von Drittanbietern.
- Alle Aufrufe **relativ** (`/api/...`), `credentials: "same-origin"`, über den **einen** API-Client `src/lib/api.ts`. Jeder schreibende
  Aufruf (POST, PATCH, PUT, DELETE) schickt `X-CCM-Request: 1`.
- Typen aus dem Vertrag erzeugen (`openapi.yaml` **und** `fragments/collab.yaml`). Keine erfundenen Felder oder Endpunkte. Fehlt etwas:
  `docs/api-wuensche.md`.
- Keine Beispieldaten. Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“.
- `body_html` von Kommentaren ist serverseitig bereinigt (nur `p, br, strong, em, code, a, ul, li, span.mention`). Trotzdem **nicht**
  mit `dangerouslySetInnerHTML` direkt einsetzen, sondern über eine kleine Render-Funktion, die genau diese Tags in React-Elemente
  umsetzt (z. B. `html-react-parser` mit Positivliste) – Links mit `target="_blank" rel="noopener noreferrer nofollow"`.
  Mail-HTML weiter nur im `<iframe sandbox="" srcdoc=...>`.
- `decision_comment` (Freigaben), Namen, Betreffe: **reiner Text**.
- Doppelklicks verhindern: jeder Knopf, der etwas ändert, ist gesperrt, solange die Anfrage läuft.
- Sprachen **en, de, vi** für alle neuen Texte (Abschnitt 13). Layout für **Desktop, Tablet, Telefon** (Abschnitt 12).

## 1. Daten beim Start, Rechte, Polling

Nach `/api/me` einmal laden und im Query-Cache halten (beim Organisationswechsel leeren):
- `GET /api/collab/settings` → `require_approval_for`, `approvers`, `me_is_approver`, `applies_to_me` (never | always | depends),
  `realtime.poll_after_s`, `lock_ttl_s`, `comment_edit_window_s`, `email_digest` (heute immer aus).
- `GET /api/collab/members` → Erwähnungsauswahl und Zuweisung (nur aktive Mitglieder, ohne E-Mail-Adressen; staleTime 5 min).
- `GET /api/collab/summary` → Zähler für Navigation und Glocke.

**Lesemodell je Unterhaltung/Nachricht:** `GET /api/collab/items/{kind}/{id}` liefert in einem Aufruf
`{ state, assignee_id, starred, tags[], snoozed_until, approval: { status: pending|approved|rejected, approver_id } | null }`
(plus Anzeige-Hilfen `assignee`, `state_changed_by`, `comment_count`). Das sind die Feldnamen, die die Oberfläche schon nutzt –
keine eigenen Zustände im Browser halten. Listen haben immer `{ items, next_cursor }`.

**Rechte** aus `me.permissions` (der Server prüft trotzdem):
| Recht | Rollen | sichtbar machen |
|---|---|---|
| `collab.comment` | owner, admin, sender | Kommentarfeld, Bearbeiten/Löschen eigener Kommentare |
| `collab.assign` | owner, admin, sender | Zuweisungs-Auswahl, Status-Chips anklickbar |
| `approvals.decide` (oder `settings.me_is_approver`) | owner, admin, eingetragene Freigebende | Freigabe-Eingang, Knöpfe Freigeben/Ablehnen |
| `org.settings` | owner, admin | Einstellungsseite „Freigaben“ |
Betrachter (viewer) sehen Kommentare, Verlauf, Status und Zuweisung **nur lesend** (Kommentarfeld ausgeblendet, Chips nicht klickbar).

**Echtzeit = Polling** (kein SSE/WebSocket): `GET /api/collab/changes?since=<cursor>` alle `poll_after_s` Sekunden (15 s), im
Hintergrund-Tab (`document.visibilityState === "hidden"`) alle 60 s, bei `navigator.onLine === false` pausieren. Erster Aufruf ohne
`since`; danach immer den `cursor` der letzten Antwort mitgeben. Antwort auswerten:
- `reset: true` → alle Zusammenarbeits-Abfragen invalidieren (nicht neu laden, was nicht sichtbar ist).
- `items[]` (`item_kind`, `item_id`) → Queries dieses Elements invalidieren (Zustand, Kommentare, Verlauf) und die Arbeitslisten.
- `drafts[]` → Zustand des geöffneten Entwurfs neu laden (Sperre, `version`, `last_edited_by`).
- `notifications_unread`, `approvals_to_decide` → Glocke und Zähler direkt setzen; `new_notifications: true` → Liste der Glocke invalidieren.
Einträge können doppelt kommen (Überlappung) – Invalidierung ist idempotent. **Nur ein** Poller je Tab (zentral im App-Layout).

## 2. Kommentar-Seitenleiste (Unterhaltung und Entwurf)

Neue Spalte rechts in der Unterhaltungsansicht (`/inbox/:conversationId`) und im Composer eines Entwurfs (`/drafts/:messageId`),
Titel „Intern“ mit Schloss-Symbol, Untertitel „Nur für Ihr Team sichtbar – wird nie gesendet“. Element: `conversation` bzw. `message`.

Kopf der Spalte (Abschnitt 3 und 4): **Zuweisungs-Auswahl** und **Status-Chips**. Darunter zwei Reiter: **Kommentare** | **Verlauf**.

**Kommentare** – `GET /api/collab/items/{kind}/{id}/comments` (älteste oben; „Ältere laden“ entfällt, stattdessen „Weitere laden“ unten
über `next_cursor`, automatisch beim Scrollen). Je Kommentar: Avatar (Initialen), Name (ehemalige Mitglieder: Name grau +
„(ehemalig)“), relative Zeit (Tooltip absolute Zeit in der Zeitzone der Organisation), „bearbeitet“ falls `edited_at`, Inhalt
`body_html`. Gelöschte Kommentare: kursiver Platzhalter „Kommentar gelöscht“. Erwähnungen (`span.mention`) als Chip hervorheben;
Erwähnung der eigenen Person farbig.
- Menü „⋯“ nur bei `can_edit`: **Bearbeiten** (Editor mit `body_md`, Senden = `PATCH /api/collab/comments/{id}` mit `version`),
  **Löschen** (Bestätigungsdialog; `DELETE`). Ein kleiner Countdown „noch {min} Min. bearbeitbar“ aus `editable_until`.
  `409 edit_window_closed` → Hinweis „Kommentare können nur 15 Minuten lang bearbeitet werden.“ und Menü ausblenden.
  `409 version_conflict` → Kommentar neu laden, Entwurf des Editors behalten.
- „Verlauf anzeigen“ (nur Autorin oder `org.audit`, bei `edited_at` oder gelöscht): `GET /api/collab/comments/{id}/history` in einem Dialog.
- **Eingabefeld** unten (nur mit `collab.comment`): mehrzeilig, Strg/Cmd+Enter sendet, max. 10 000 Zeichen (Zähler ab 9 000).
  Kleine Formatleiste: Fett, Kursiv, Code, Link, Liste – sie fügt nur Markdown-lite ein (`**…**`, `*…*`, `` `…` ``, `[Text](https://…)`, `- `).
  Vorschau-Umschalter zeigt die Formatierung lokal (gleiche Regeln) – maßgeblich ist das HTML vom Server.
  Senden: `POST …/comments` `{ body, mentions: [user_id, …] }` (`mentions` = IDs aller Chips; die Tokens im Text sind
  zusätzlich erlaubt, der Server nimmt die Vereinigung). Antwort einfügen (optimistisch erst nach 201), danach `notified` als dezenter Toast
  „{n} Personen benachrichtigt“ (nur wenn n > 0).
  Fehler `422` mit `details.fields.body = mention_invalid` → die ungültigen Erwähnungen (`details.invalid_mentions`) im Feld rot
  markieren, Text „Diese Person ist kein aktives Mitglied Ihrer Organisation.“; `too_many_mentions` → „Höchstens 20 Erwähnungen je Kommentar.“
  `429 rate_limited` → „Zu viele Kommentare. Bitte kurz warten.“

### 2.1 Erwähnungsauswahl (@)
Tippt man `@` (am Wortanfang), öffnet sich ein Popover mit den Mitgliedern aus `/api/collab/members` (Filter beim Tippen nach
`display_name`, Pfeiltasten, Enter/Tab wählt, Esc schließt; max. 8 Treffer, eigene Person zuletzt). Auswahl fügt im **Quelltext** das Token
`@[<user_id>]` ein (und die ID in `mentions[]`), im Eingabefeld aber als nicht editierbarer Chip „@Name“ (Rücktaste löscht den ganzen Chip). Beim Bearbeiten
eines bestehenden Kommentars Tokens aus `body_md` wieder als Chips darstellen (Namen aus der Mitgliederliste, sonst aus `mentions`).
Barrierefrei: `role="listbox"`, `aria-activedescendant`. Auf dem Telefon öffnet sich die Auswahl als Blatt oberhalb der Tastatur.

## 3. Zuweisung

Im Kopf der Seitenleiste und in der Unterhaltungsliste: Avatar der zugewiesenen Person oder „Nicht zugewiesen“.
Klick (nur mit `collab.assign`) öffnet eine Auswahl: „Mir zuweisen“ oben, dann alle Mitglieder (Suche), unten „Zuweisung aufheben“.
`PUT /api/collab/items/{kind}/{id}/assignment` `{ assignee_id | null }` → Antwort ersetzt den Zustand (`CollabItemState`).
`422 not_a_member` → „Diese Person ist kein aktives Mitglied mehr.“ und Mitgliederliste neu laden.
Tastenkürzel in der Unterhaltung: `a` = Mir zuweisen (nur Desktop, wenn kein Eingabefeld fokussiert ist).

## 4. Status-Chips

Vier Chips aus dem Feld `state`: **Offen** (`open`), **In Bearbeitung** (`in_progress`), **Wartet auf Kunde** (`waiting`),
**Erledigt** (`done`). Der aktive ist gefüllt; Klick setzt `PUT …/state` `{ state }` (nur mit `collab.assign`).
Zurückstellen ist **kein** Status, sondern persönlich (Abschnitt 4.1). Erledigt-Setzen in der Unterhaltung blendet
einen Toast „Als erledigt markiert“ mit **Rückgängig** (setzt den vorigen Status) ein. Farben: Offen neutral, In Bearbeitung blau,
Wartet auf Kunde gelb, Erledigt grün (Kontrast ≥ 4.5:1, Status zusätzlich als Text, nie nur über Farbe).

### 4.1 Stern, Schlagwörter, Zurückstellen (nur Unterhaltungen im Org-Posteingang)
- **Stern** (je Person, alle Rollen): Stern-Symbol in Liste und Kopfzeile, `PUT …/star { starred }`. Ansicht „Markiert“ = `?starred=true`.
- **Schlagwörter** (für die ganze Organisation, `collab.assign`): Chips unter dem Betreff, „+ Schlagwort“ öffnet ein Eingabefeld mit
  Vorschlägen aus den Schlagwörtern der geladenen Liste; Speichern `PUT …/tags { tags: [...] }` (ersetzt die Liste; max. 20, je
  1–40 Zeichen, kein Komma). Klick auf ein Schlagwort filtert die Liste (`?tag=`). Betrachter sehen die Chips nur.
- **Zurückstellen** (je Person): Knopf „Zurückstellen“ mit Auswahl „Später heute (+3 h)“, „Morgen 8:00“, „Nächste Woche (Mo 8:00)“,
  „Datum und Uhrzeit …“ (Zeitzone der Organisation, als ISO mit Offset senden): `PUT …/snooze { snoozed_until }`; „Zurückholen“ =
  `{ snoozed_until: null }`. Zurückgestellte verschwinden aus den eigenen Listen (Standard `snoozed=exclude`) und erscheinen unter
  „Zurückgestellt“ (`?snoozed=only`) mit Uhrzeit. Nach Ablauf erscheinen sie automatisch wieder (Server, etwa minütlich).
  `422 out_of_range` → „Bitte einen Zeitpunkt in der Zukunft (höchstens 1 Jahr) wählen.“
- Bei Nachrichten und Postfach-Fäden die drei Knöpfe nicht zeigen (Server: `422`, `fields.kind = conversation_only`).

## 5. Ansichten „Mir zugewiesen“, „Nicht zugewiesen“, Status-Filter

In der Seitenleiste des Posteingangs unter „Posteingang“ neue Einträge mit Zählern aus `/api/collab/summary`:
- **Mir zugewiesen** (`assigned_to_me_active`) → `GET /api/collab/items?kind=conversation&assigned=me&status=active`
- **Nicht zugewiesen** (`unassigned_inbox_active`, nur wenn nicht null) → `…&assigned=none&status=active&folder=inbox`
- **Erledigt** → `…&status=done`
- **Markiert** → `…&starred=true` · **Zurückgestellt** → `…&snoozed=only`
Darüber in jeder dieser Listen ein Status-Filter (Mehrfachauswahl → `state=` Komma-Liste), ein Schlagwort-Filter (`tag=`) und optional
„Zugewiesen an …“ (`assigned=<user_id>`).
Zeilen wie die normale Unterhaltungsliste (`title`, `last_from`, `snippet`, `unread`, `at`) plus Status-Chip (klein, `state`),
Stern (`starred`), Schlagwörter (`tags`, höchstens 2 + „+n“) und Avatar der zugewiesenen Person (`assignee_id`). Paging mit `next_cursor` (unendliches Scrollen). In der normalen Posteingangsliste ebenfalls Avatar + Status-Chip
anzeigen: dafür `GET /api/collab/items?kind=conversation&folder=<ordner>` parallel zur bestehenden Liste laden und per `item_id`
zusammenführen (gleiche Sortierung). Unter „Entwürfe“ zusätzlich **Geteilte Entwürfe** (`GET /api/collab/drafts`, Abschnitt 8).

## 6. Glocke und Benachrichtigungen

Glocken-Symbol oben rechts (neben Profil) mit rotem Zähler `notifications_unread` (ab 100: „99+“). Klick öffnet ein Panel
(Desktop/Tablet: Popover 380 px; Telefon: Vollbild-Seite `/notifications`):
- Reiter **Ungelesen** (`?unread=true`) | **Alle**; Knopf „Alle als gelesen markieren“ (`POST /api/collab/notifications/read {all:true}`).
- Eintrag: Avatar `actor`, Satz je `kind` (Abschnitt 13, Platzhalter `{actor}`, `{title}` = `item_title` oder „(ohne Betreff)“),
  relative Zeit, Punkt für ungelesen. Klick → als gelesen markieren (`{ids:[id]}`) und zum Element springen:
  `conversation` → `/inbox/:id` (Seitenleiste „Intern“ geöffnet, bei `comment_id` zum Kommentar scrollen und kurz hervorheben),
  `message` → Entwurf/Nachricht, bei `approval_request` → Freigabe-Dialog (Abschnitt 9.2).
- Kontextmenü je Eintrag: „Als ungelesen markieren“ (`{ids:[id], read:false}`).
- Ist das Element nicht mehr vorhanden (404 beim Öffnen): Toast „Dieses Element gibt es nicht mehr.“
- Optional: Browser-Tab-Titel mit „(n)“ bei ungelesenen Benachrichtigungen. **Keine** Browser-Push-Benachrichtigungen in diesem Auftrag.
- **Einstellungen → Benachrichtigungen** (jede Person, gilt je Organisation): `GET/PUT /api/collab/notification-prefs` mit fünf
  Schaltern **Neue E-Mails** (`new_mail`), **Erwähnungen** (`mentions`), **Zuweisungen** (`assignments`, umfasst auch Statusänderungen
  und Kommentare an mir zugewiesenen Elementen), **Kampagne abgeschlossen** (`campaign_done`), **Tägliche Zusammenfassung per E-Mail**
  (`digest`). Jede Änderung sofort speichern (nur das geänderte Feld senden). Unter `digest` Hinweis „E-Mail-Zusammenfassung folgt in einer
  späteren Version.“ – der Schalter wird gespeichert, versendet wird noch nichts.

## 7. Verlauf (Reiter „Verlauf“ in der Seitenleiste)

`GET /api/collab/items/{kind}/{id}/history` → `{ items: [{ id, actor, action, at, data }], next_cursor }` (neueste oben, „Weitere laden“
über `next_cursor`; `…/timeline` ist derselbe Endpunkt). Senkrechte Zeitleiste mit Symbol je `action`, Satz aus Abschnitt 13 (`{actor}`, bei `assigned` `{to}`, bei `status` `{from}`→`{to}` mit Statusnamen), Zeit. `comment`-Einträge
zeigen den Kommentar gekürzt (2 Zeilen, aus `comment.body_html`), gelöschte als Platzhalter. Mail-Ereignisse:
`mail_received` („E-Mail von {from} erhalten“ – Name, sonst Adresse), `mail_sent`/`mail_queued` („Antwort gesendet“ bzw. bei Nachrichten
Zustellübersicht aus `data.by_status` als kleine Zahlenreihe), `draft_created`. Filter-Chips über der Liste: Alle | Kommentare |
Änderungen | E-Mails (nur clientseitig filtern).

## 8. Gemeinsame Entwürfe und Mitbearbeitung

Im Composer eines Entwurfs (`/drafts/:messageId`) eine Kopfzeile „Zusammenarbeit“ aus `GET /api/collab/drafts/{id}`:
- **Teilen** (Knopf „Teilen“, sichtbar bei `can_share`): Dialog mit Mehrfachauswahl der Mitglieder (Rollen owner/admin/sender; Betrachter
  können nicht bearbeiten) → `PUT …/share { user_ids: [...] }` (ersetzt die Liste, `[]` = nicht mehr geteilt). Anzeige als Avatar-Reihe
  aus `shared_with`. Hinweis „{n} Personen können diesen Entwurf bearbeiten.“ `422 not_a_member` → betroffene Personen rot markieren.
  Liste „Geteilte Entwürfe“ (`GET /api/collab/drafts` → `{ items: [{ id, name, display_name, updated_at, … }], next_cursor }`;
  `name` = Betreff, `display_name` = Erstellerin) mit Spalten Betreff, erstellt von, zuletzt bearbeitet von, Zeit, ggf. Schloss
  „{name} bearbeitet gerade“ (`locked_by`). Sie enthält Entwürfe, die mit mir geteilt sind oder die ich geteilt habe.
- **Sperre/Mitbearbeitungs-Anzeige:** Beim ersten Tastendruck im Editor (nicht schon beim Öffnen) `POST …/lock {}`; danach alle
  30 s erneut (Lebenszeichen), solange der Editor fokussiert war und Änderungen kamen; nach 60 s Untätigkeit und beim Verlassen
  (`beforeunload`, Routenwechsel) `DELETE …/lock`. Antwort `lock.mine = true` → kleines grünes Badge „Sie bearbeiten“.
  - Hält jemand anderes die Sperre (`lock` gesetzt, `mine = false`, oder `409 draft_locked` mit `details.lock`): Editor **nur lesen**,
    gelbes Band „{name} bearbeitet diesen Entwurf gerade (bis {zeit}).“ mit Knöpfen **Aktualisieren** und **Bearbeitung übernehmen**
    (Bestätigungsdialog „{name} verliert die Bearbeitung. Nicht gespeicherte Änderungen von {name} können verloren gehen.“ →
    `POST …/lock {force:true}`).
  - Das Band verschwindet automatisch, wenn das Polling (`drafts[]`) eine freigegebene/abgelaufene Sperre meldet.
- **Speichern** bleibt `PATCH /api/messages/{id}` mit `version` (bestehendes Autospeichern). Neue Fehler:
  `403 draft_not_shared` → „Dieser Entwurf gehört {name} und ist nicht mit Ihnen geteilt.“ (Editor nur lesen);
  `409 draft_locked` → wie oben; `409 version_conflict` → Dialog „Der Entwurf wurde inzwischen von {last_edited_by} geändert.“ mit
  **Neu laden** (eigene Änderungen gehen verloren – vorher in die Zwischenablage kopieren anbieten) und **Abbrechen**.
- Anzeige „Zuletzt bearbeitet von {name} · {zeit}“ unter dem Betreff (`last_edited_by`, `updated_at`).
- Meldet das Polling eine höhere `version` als die geladene, während man **nicht** selbst bearbeitet: Entwurf still neu laden.

## 9. Freigaben

### 9.1 Senden mit Freigabepflicht
`approval_required` im Entwurfszustand (`GET /api/collab/drafts/{id}`) sagt, ob für **mich** jetzt eine Regel greift
(`all_external`, `marketing_only`, `role_sender`) – nach jedem Speichern neu laden (Empfänger können die Regel ändern).
Ist sie gesetzt: Senden-Knopf heißt **„Zur Freigabe senden“**, darüber ein Hinweis je Regel (Abschnitt 13). Der Ablauf bleibt
der bestehende (`/check`, Bestätigungsdialog, `POST /api/messages/{id}/send` mit neuem `Idempotency-Key` je Versuch).
Antwort **202 mit `status: "approval_pending"`** (statt Nachricht): Toast „Zur Freigabe gesendet.“, Composer schließt **nicht**,
sondern zeigt ein blaues Band „Wartet auf Freigabe (angefragt {zeit})“ mit **Anfrage zurückziehen** (`POST /api/collab/approvals/{id}/withdraw`).
Bearbeiten ist möglich, dann aber Warnbanner: „Wenn Sie den Entwurf ändern, wird die Freigabeanfrage abgebrochen.“
Fehler: `409 approval_pending` → „Für diesen Entwurf läuft bereits eine Freigabeanfrage.“ (Band anzeigen mit `details.approval_id`);
`409 approval_closed` → neuen `Idempotency-Key` erzeugen und erneut senden lassen.
**Geplanter Versand** mit Freigabepflicht: `409 approval_required` → „Geplanter Versand ist mit Freigabe noch nicht möglich. Bitte jetzt zur
Freigabe senden.“ (Planen-Knopf bei gesetztem `approval_required` gleich deaktivieren, Tooltip mit diesem Text).
Ist `latest_approval.status` = `rejected`: rotes Band „Abgelehnt von {name}: {Kommentar}“ (Kommentar aus `GET /api/collab/approvals/{id}`
als Text); `cancelled` mit `cancel_reason = edited`: graues Band „Freigabeanfrage abgebrochen, weil der Entwurf geändert wurde.“

### 9.1a Freigabe freiwillig anfragen
Knopf **„Freigabe anfragen“** im Composer neben Senden (immer mit `messages.send`, auch ohne Pflichtregel). Dialog: Auswahl
**Freigebende Person** (optional; Liste = Mitglieder mit `is_approver` außer mir, Standard „Alle Freigebenden“) und **Notiz** (optional,
max. 2 000 Zeichen, reiner Text) → `POST /api/collab/items/message/{id}/approval { approver_id, note }` mit neuem `Idempotency-Key`
je Dialog. Antwort 201 (`CollabApproval`): Band „Wartet auf Freigabe“ wie in 9.1. Die aktuellen Hinweise der Vorabprüfung werden der
freigebenden Person mit vorgelegt (sie sieht sie im Freigabe-Dialog). Fehler: `422 send_blocked` → Blocker anzeigen;
`422 not_an_approver` → „Diese Person kann nicht freigeben.“; `409 approval_pending` wie 9.1.
Im Lesemodell (`GET …/items/message/{id}`, bei Unterhaltungen für die neueste Antwort) steht `approval: { status, approver_id }`:
pending = blaues Band, approved = grünes Häkchen „Freigegeben von {approver}“, rejected = rotes Band.

### 9.2 Freigabe-Eingang (`/approvals`, nur Freigebende)
Navigationseintrag „Freigaben“ mit Zähler `approvals_to_decide`. Reiter **Offen** (`scope=to_decide&status=pending`),
**Erledigt** (`scope=to_decide&status=approved,rejected,cancelled,withdrawn`), **Meine Anfragen** (`scope=mine&status=any`, für alle).
Liste: Betreff, angefragt von, Zeit, Regel, Empfängerzahl (`confirm.recipient_count`), Klassifizierung, Badge „Geändert“ wenn
`still_valid === false`. Klick öffnet den **Freigabe-Dialog** (Telefon: Vollbild-Seite):
- Kopf: Betreff, „Angefragt von {name} · {zeit}“, Regel-Hinweis (`requested` = „Freiwillige Anfrage“), Notiz der anfragenden Person
  (`note`, reiner Text), ggf. „Gewünscht: {requested_approver}“.
- Vorschau der Mail wie im Composer (`POST /api/messages/{id}/preview`, sandbox-iframe) und Empfängerübersicht (`/check`, nur lesen).
- Interne Kommentare zum Entwurf (Seitenleiste aus Abschnitt 2) – Rückfragen werden dort gestellt.
- Feld „Kommentar (optional beim Freigeben, Pflicht beim Ablehnen)“, max. 2 000 Zeichen, reiner Text.
- Knöpfe **Freigeben und senden** (primär) und **Ablehnen** (sekundär, rot). Ohne `can_decide` keine Knöpfe (eigene Anfrage:
  Hinweis „Sie können Ihre eigene Anfrage nicht freigeben.“).
- `POST …/approve {comment}` → 200: Toast „Freigegeben – die Mail wird gesendet.“, Dialog schließen, Liste invalidieren.
  Fehler: `409 approval_stale` → „Der Entwurf wurde nach der Anfrage geändert. Die Anfrage wurde abgebrochen.“;
  `409 approval_not_pending` → „Über diese Anfrage wurde bereits entschieden.“ und neu laden;
  `422 send_blocked` → Blocker wie im Bestätigungsdialog (CCM1) anzeigen, Text „Die Mail kann derzeit nicht gesendet werden. Die Anfrage
  bleibt offen.“; `409 confirm_mismatch` → „Seit der Anfrage sind neue Hinweise aufgetreten. Bitte die Anfrage ablehnen, damit {name}
  neu senden kann.“; `429 limit_reached` → Limits-Text aus CCM1.
- `POST …/reject {comment}` (Kommentar Pflicht; leer → Feld rot „Bitte eine Begründung angeben.“).

### 9.3 Einstellungen → „Freigaben“ (nur `org.settings`)
Neue Seite unter Organisationseinstellungen. Formular aus `GET /api/collab/settings`, Speichern `PUT /api/collab/settings` (nur geänderte Felder):
- Auswahl (Radiogruppe) **Freigabe erforderlich für**: Keine | Alle Mails an externe Empfänger | Werbung und Serienversand |
  Alle Mails von Personen mit Rolle „Sender“ – jeweils mit Erklärung (Abschnitt 13).
- **Freigebende:** feste Zeile „Inhaber und Admins“ (nicht abwählbar) + Mehrfachauswahl weiterer Mitglieder (`approver_ids`).
- Schalter **Freigebende brauchen selbst keine Freigabe** (`approvers_exempt`, Standard an). Aus → Hinweis „Dann braucht jede Freigabe eine
  zweite freigebende Person. Bei nur einer Inhaberin kann sonst niemand senden.“
- `422 not_a_member` → betroffene Person in der Auswahl rot markieren.

## 10. Fehlercodes dieses Moduls

| Code | Status | Anzeige |
|---|---|---|
| `mention_invalid` (in `fields.body`) | 422 | Abschnitt 2 |
| `conversation_only` (in `fields.kind`) | 422 | Stern/Schlagwörter/Zurückstellen nur bei Unterhaltungen anbieten |
| `not_an_approver` (in `fields.approver_id`) | 422 | Abschnitt 9.1a |
| `not_a_member` (in `fields.user_ids`) | 422 | Abschnitt 8 |
| `edit_window_closed` | 409 | „Kommentare können nur 15 Minuten lang bearbeitet werden.“ |
| `draft_not_shared` | 403 | Abschnitt 8 |
| `draft_locked` | 409 | Abschnitt 8 |
| `not_a_draft` | 409 | „Dieser Entwurf wurde bereits gesendet.“ |
| `approval_pending`, `approval_closed`, `approval_required` | 409 | Abschnitt 9.1 |
| `approval_not_pending`, `approval_stale`, `confirm_mismatch`, `send_blocked` | 409/422 | Abschnitt 9.2 |
| `not_available_yet` | 403 | Seitenleiste „Intern“ bei Unterhaltungen ausblenden (Posteingang aus) |
| `not_found` | 404 | „Dieses Element gibt es nicht mehr.“ |
| `rate_limited` | 429 | „Zu viele Anfragen. Bitte kurz warten.“ (Polling: Intervall verdoppeln bis 120 s) |

## 11. Leere Zustände

- Kommentare: „Noch keine internen Kommentare. Erwähnen Sie Kolleginnen und Kollegen mit @.“
- Mir zugewiesen: „Ihnen ist gerade nichts zugewiesen.“ · Nicht zugewiesen: „Alles ist verteilt.“
- Glocke: „Keine Benachrichtigungen.“ · Freigaben offen: „Keine offenen Freigaben.“ · Geteilte Entwürfe: „Keine geteilten Entwürfe.“

## 12. Geräte und Layout

- **Desktop (≥ 1280 px):** Unterhaltung dreispaltig: Liste | Mail | Seitenleiste „Intern“ (360 px, ein-/ausklappbar, Zustand je Person in
  `localStorage`). Composer: Editor | Seitenleiste. Glocke als Popover.
- **Tablet (768–1279 px):** Liste | Mail; „Intern“ als einschiebbares Panel von rechts (Knopf „Intern ({n})“ in der Kopfzeile mit
  `comment_count`). Freigabe-Dialog als große Modale.
- **Telefon (< 768 px):** eine Spalte. Kopfzeile der Unterhaltung: Avatar (Zuweisung) und Status-Chip als kompakte Knöpfe, die je ein
  Blatt von unten öffnen. „Intern ({n})“ öffnet ein Vollbild-Blatt mit Reitern Kommentare | Verlauf, Eingabefeld unten fixiert
  (sicherer Bereich beachten). Glocke → `/notifications`. Freigaben → `/approvals` als Liste, Entscheidung als Vollbild-Seite mit fixierter
  Knopfleiste unten. Sperr-Band im Composer einzeilig mit „Mehr“.
- Touch-Ziele ≥ 44 px; Fokus-Reihenfolge Liste → Mail → Intern; alle Symbole mit `aria-label`.

## 13. Texte (en / de / vi)

| Schlüssel | en | de | vi |
|---|---|---|---|
| collab.internal | Internal | Intern | Nội bộ |
| collab.internalHint | Only visible to your team – never sent | Nur für Ihr Team sichtbar – wird nie gesendet | Chỉ nhóm của bạn thấy – không bao giờ được gửi đi |
| collab.tab.comments | Comments | Kommentare | Bình luận |
| collab.tab.timeline | History | Verlauf | Lịch sử |
| collab.comment.placeholder | Write an internal note… Use @ to mention | Interne Notiz schreiben … Mit @ erwähnen | Viết ghi chú nội bộ… Dùng @ để nhắc tên |
| collab.comment.send | Add note | Notiz hinzufügen | Thêm ghi chú |
| collab.comment.edited | edited | bearbeitet | đã sửa |
| collab.comment.deleted | Comment deleted | Kommentar gelöscht | Bình luận đã bị xóa |
| collab.comment.editableFor | Editable for {min} more min | Noch {min} Min. bearbeitbar | Có thể sửa thêm {min} phút |
| collab.comment.windowClosed | Comments can only be edited for 15 minutes. | Kommentare können nur 15 Minuten lang bearbeitet werden. | Bình luận chỉ có thể sửa trong 15 phút. |
| collab.comment.deleteConfirm | Delete this comment? | Diesen Kommentar löschen? | Xóa bình luận này? |
| collab.comment.history | Show earlier versions | Frühere Fassungen anzeigen | Xem các phiên bản trước |
| collab.comment.notified | {n} people notified | {n} Personen benachrichtigt | Đã thông báo cho {n} người |
| collab.mention.invalid | This person is not an active member of your organisation. | Diese Person ist kein aktives Mitglied Ihrer Organisation. | Người này không phải là thành viên đang hoạt động của tổ chức bạn. |
| collab.mention.tooMany | At most 20 mentions per comment. | Höchstens 20 Erwähnungen je Kommentar. | Tối đa 20 lượt nhắc tên mỗi bình luận. |
| collab.former | (former) | (ehemalig) | (cũ) |
| collab.assign.label | Assignee | Zuständig | Người phụ trách |
| collab.assign.none | Unassigned | Nicht zugewiesen | Chưa giao |
| collab.assign.me | Assign to me | Mir zuweisen | Giao cho tôi |
| collab.assign.clear | Remove assignment | Zuweisung aufheben | Bỏ giao việc |
| collab.status.open | Open | Offen | Mở |
| collab.status.in_progress | In progress | In Bearbeitung | Đang xử lý |
| collab.status.waiting | Waiting for customer | Wartet auf Kunde | Chờ khách hàng |
| collab.status.done | Done | Erledigt | Hoàn tất |
| collab.star | Star | Markieren | Gắn sao |
| collab.unstar | Remove star | Markierung entfernen | Bỏ gắn sao |
| collab.view.starred | Starred | Markiert | Đã gắn sao |
| collab.tags | Tags | Schlagwörter | Thẻ |
| collab.tags.add | + Tag | + Schlagwort | + Thẻ |
| collab.tags.invalid | Up to 20 tags, 1–40 characters each, no commas. | Höchstens 20 Schlagwörter, je 1–40 Zeichen, ohne Komma. | Tối đa 20 thẻ, mỗi thẻ 1–40 ký tự, không có dấu phẩy. |
| collab.snooze | Snooze | Zurückstellen | Tạm hoãn |
| collab.snooze.laterToday | Later today | Später heute | Cuối ngày hôm nay |
| collab.snooze.tomorrow | Tomorrow 8:00 | Morgen 8:00 | Ngày mai 8:00 |
| collab.snooze.nextWeek | Next week (Mon 8:00) | Nächste Woche (Mo 8:00) | Tuần sau (Thứ Hai 8:00) |
| collab.snooze.pick | Pick date and time… | Datum und Uhrzeit … | Chọn ngày và giờ… |
| collab.snooze.until | Snoozed until {time} | Zurückgestellt bis {time} | Tạm hoãn đến {time} |
| collab.snooze.unsnooze | Bring back now | Zurückholen | Đưa trở lại ngay |
| collab.snooze.outOfRange | Please pick a time in the future (at most 1 year). | Bitte einen Zeitpunkt in der Zukunft (höchstens 1 Jahr) wählen. | Vui lòng chọn thời điểm trong tương lai (tối đa 1 năm). |
| collab.view.snoozed | Snoozed | Zurückgestellt | Đã tạm hoãn |
| collab.t.tags | {actor} changed tags | {actor} hat die Schlagwörter geändert | {actor} đã thay đổi thẻ |
| collab.draft.shareWith | Share with… | Teilen mit … | Chia sẻ với… |
| collab.draft.sharedCount | {n} people can edit this draft. | {n} Personen können diesen Entwurf bearbeiten. | {n} người có thể chỉnh sửa bản nháp này. |
| collab.draft.notSharedWithYou | This draft belongs to {name} and is not shared with you. | Dieser Entwurf gehört {name} und ist nicht mit Ihnen geteilt. | Bản nháp này thuộc về {name} và chưa được chia sẻ với bạn. |
| collab.view.sharedDrafts | Shared drafts | Geteilte Entwürfe | Bản nháp được chia sẻ |
| collab.approval.request | Request approval | Freigabe anfragen | Yêu cầu phê duyệt |
| collab.approval.approverPick | Approver | Freigebende Person | Người phê duyệt |
| collab.approval.anyApprover | All approvers | Alle Freigebenden | Tất cả người phê duyệt |
| collab.approval.note | Note (optional) | Notiz (optional) | Ghi chú (không bắt buộc) |
| collab.approval.notAnApprover | This person cannot approve. | Diese Person kann nicht freigeben. | Người này không thể phê duyệt. |
| collab.approval.rule.requested | Voluntary request | Freiwillige Anfrage | Yêu cầu tự nguyện |
| collab.approval.approvedBy | Approved by {name} | Freigegeben von {name} | Được {name} phê duyệt |
| collab.approval.wished | Requested approver: {name} | Gewünscht: {name} | Người phê duyệt được đề xuất: {name} |
| collab.prefs.title | Notifications | Benachrichtigungen | Thông báo |
| collab.prefs.new_mail | New emails | Neue E-Mails | Email mới |
| collab.prefs.mentions | Mentions | Erwähnungen | Lượt nhắc tên |
| collab.prefs.assignments | Assignments (incl. status changes and comments on items assigned to me) | Zuweisungen (inkl. Statusänderungen und Kommentare an mir zugewiesenen Elementen) | Giao việc (gồm thay đổi trạng thái và bình luận trên mục được giao cho tôi) |
| collab.prefs.campaign_done | Campaign finished | Kampagne abgeschlossen | Chiến dịch hoàn tất |
| collab.prefs.digest | Daily email digest | Tägliche Zusammenfassung per E-Mail | Bản tóm tắt hằng ngày qua email |
| collab.status.doneToast | Marked as done | Als erledigt markiert | Đã đánh dấu hoàn tất |
| collab.undo | Undo | Rückgängig | Hoàn tác |
| collab.view.mine | Assigned to me | Mir zugewiesen | Giao cho tôi |
| collab.view.unassigned | Unassigned | Nicht zugewiesen | Chưa giao |
| collab.view.done | Done | Erledigt | Hoàn tất |
| collab.bell | Notifications | Benachrichtigungen | Thông báo |
| collab.bell.unread | Unread | Ungelesen | Chưa đọc |
| collab.bell.all | All | Alle | Tất cả |
| collab.bell.markAll | Mark all as read | Alle als gelesen markieren | Đánh dấu tất cả là đã đọc |
| collab.bell.markUnread | Mark as unread | Als ungelesen markieren | Đánh dấu là chưa đọc |
| collab.n.mention | {actor} mentioned you in “{title}” | {actor} hat Sie in „{title}“ erwähnt | {actor} đã nhắc đến bạn trong “{title}” |
| collab.n.assignment | {actor} assigned “{title}” to you | {actor} hat Ihnen „{title}“ zugewiesen | {actor} đã giao “{title}” cho bạn |
| collab.n.status_change | {actor} set “{title}” to {status} | {actor} hat „{title}“ auf {status} gesetzt | {actor} đã chuyển “{title}” sang {status} |
| collab.n.comment_on_assigned | {actor} commented on “{title}” (assigned to you) | {actor} hat „{title}“ kommentiert (Ihnen zugewiesen) | {actor} đã bình luận về “{title}” (được giao cho bạn) |
| collab.n.approval_request | {actor} requests approval to send “{title}” | {actor} bittet um Freigabe für „{title}“ | {actor} yêu cầu phê duyệt để gửi “{title}” |
| collab.n.approval_approved | {actor} approved “{title}” – it is being sent | {actor} hat „{title}“ freigegeben – wird gesendet | {actor} đã phê duyệt “{title}” – đang được gửi |
| collab.n.approval_rejected | {actor} rejected “{title}” | {actor} hat „{title}“ abgelehnt | {actor} đã từ chối “{title}” |
| collab.n.approval_cancelled | The approval request for “{title}” was cancelled ({reason}) | Die Freigabeanfrage für „{title}“ wurde abgebrochen ({reason}) | Yêu cầu phê duyệt cho “{title}” đã bị hủy ({reason}) |
| collab.reason.edited | draft changed | Entwurf geändert | bản nháp đã thay đổi |
| collab.reason.sent | sent another way | anders gesendet | đã được gửi theo cách khác |
| collab.reason.trashed | moved to trash | in den Papierkorb verschoben | đã chuyển vào thùng rác |
| collab.noTitle | (no subject) | (ohne Betreff) | (không có tiêu đề) |
| collab.gone | This item no longer exists. | Dieses Element gibt es nicht mehr. | Mục này không còn tồn tại. |
| collab.t.comment | {actor} added a note | {actor} hat eine Notiz hinzugefügt | {actor} đã thêm ghi chú |
| collab.t.comment_edited | {actor} edited a note | {actor} hat eine Notiz bearbeitet | {actor} đã sửa ghi chú |
| collab.t.comment_deleted | {actor} deleted a note | {actor} hat eine Notiz gelöscht | {actor} đã xóa ghi chú |
| collab.t.assigned | {actor} assigned to {to} | {actor} hat {to} zugewiesen | {actor} đã giao cho {to} |
| collab.t.unassigned | {actor} removed the assignment | {actor} hat die Zuweisung aufgehoben | {actor} đã bỏ giao việc |
| collab.t.status | {actor} changed status: {from} → {to} | {actor} hat den Status geändert: {from} → {to} | {actor} đã đổi trạng thái: {from} → {to} |
| collab.t.approval_requested | {actor} requested approval | {actor} hat um Freigabe gebeten | {actor} đã yêu cầu phê duyệt |
| collab.t.approval_approved | {actor} approved | {actor} hat freigegeben | {actor} đã phê duyệt |
| collab.t.approval_rejected | {actor} rejected | {actor} hat abgelehnt | {actor} đã từ chối |
| collab.t.approval_cancelled | Approval request cancelled ({reason}) | Freigabeanfrage abgebrochen ({reason}) | Yêu cầu phê duyệt đã bị hủy ({reason}) |
| collab.t.approval_withdrawn | {actor} withdrew the approval request | {actor} hat die Freigabeanfrage zurückgezogen | {actor} đã rút lại yêu cầu phê duyệt |
| collab.t.draft_shared | {actor} shared the draft with the team | {actor} hat den Entwurf mit dem Team geteilt | {actor} đã chia sẻ bản nháp với nhóm |
| collab.t.draft_unshared | {actor} stopped sharing the draft | {actor} hat das Teilen beendet | {actor} đã ngừng chia sẻ bản nháp |
| collab.t.draft_lock_taken | {actor} took over editing | {actor} hat die Bearbeitung übernommen | {actor} đã tiếp quản việc chỉnh sửa |
| collab.t.draft_created | {actor} created the draft | {actor} hat den Entwurf erstellt | {actor} đã tạo bản nháp |
| collab.t.mail_received | Email received from {from} | E-Mail von {from} erhalten | Đã nhận email từ {from} |
| collab.t.mail_sent | Email sent | E-Mail gesendet | Đã gửi email |
| collab.t.mail_queued | Email queued for sending | E-Mail zum Versand eingereiht | Email đã được xếp hàng để gửi |
| collab.filter.all | All | Alle | Tất cả |
| collab.filter.comments | Comments | Kommentare | Bình luận |
| collab.filter.changes | Changes | Änderungen | Thay đổi |
| collab.filter.emails | Emails | E-Mails | Email |
| collab.draft.youEdit | You are editing | Sie bearbeiten | Bạn đang chỉnh sửa |
| collab.draft.lockedBy | {name} is editing this draft (until {time}). | {name} bearbeitet diesen Entwurf gerade (bis {time}). | {name} đang chỉnh sửa bản nháp này (đến {time}). |
| collab.draft.refresh | Refresh | Aktualisieren | Làm mới |
| collab.draft.takeOver | Take over editing | Bearbeitung übernehmen | Tiếp quản chỉnh sửa |
| collab.draft.takeOverConfirm | {name} will lose editing. Unsaved changes by {name} may be lost. | {name} verliert die Bearbeitung. Nicht gespeicherte Änderungen von {name} können verloren gehen. | {name} sẽ mất quyền chỉnh sửa. Các thay đổi chưa lưu của {name} có thể bị mất. |
| collab.draft.conflict | The draft was changed by {name} in the meantime. | Der Entwurf wurde inzwischen von {name} geändert. | Bản nháp đã được {name} thay đổi trong lúc đó. |
| collab.draft.reload | Reload | Neu laden | Tải lại |
| collab.draft.lastEdited | Last edited by {name} · {time} | Zuletzt bearbeitet von {name} · {time} | Sửa lần cuối bởi {name} · {time} |
| collab.approval.sendForApproval | Send for approval | Zur Freigabe senden | Gửi để phê duyệt |
| collab.approval.rule.all_external | Emails to external recipients need approval in your organisation. | E-Mails an externe Empfänger brauchen in Ihrer Organisation eine Freigabe. | Email gửi người nhận bên ngoài cần được phê duyệt trong tổ chức của bạn. |
| collab.approval.rule.marketing_only | Promotional and personalised bulk emails need approval in your organisation. | Werbung und Serienversand brauchen in Ihrer Organisation eine Freigabe. | Email quảng cáo và gửi hàng loạt cá nhân hóa cần được phê duyệt trong tổ chức của bạn. |
| collab.approval.rule.role_sender | Your emails need approval before they are sent. | Ihre E-Mails brauchen vor dem Versand eine Freigabe. | Email của bạn cần được phê duyệt trước khi gửi. |
| collab.approval.sentToast | Sent for approval. | Zur Freigabe gesendet. | Đã gửi để phê duyệt. |
| collab.approval.waiting | Waiting for approval (requested {time}) | Wartet auf Freigabe (angefragt {time}) | Đang chờ phê duyệt (yêu cầu lúc {time}) |
| collab.approval.withdraw | Withdraw request | Anfrage zurückziehen | Rút lại yêu cầu |
| collab.approval.editWarning | If you change the draft, the approval request will be cancelled. | Wenn Sie den Entwurf ändern, wird die Freigabeanfrage abgebrochen. | Nếu bạn thay đổi bản nháp, yêu cầu phê duyệt sẽ bị hủy. |
| collab.approval.alreadyPending | An approval request is already running for this draft. | Für diesen Entwurf läuft bereits eine Freigabeanfrage. | Bản nháp này đã có một yêu cầu phê duyệt đang chờ. |
| collab.approval.noSchedule | Scheduled sending is not yet possible with approval. Please send for approval now. | Geplanter Versand ist mit Freigabe noch nicht möglich. Bitte jetzt zur Freigabe senden. | Chưa thể hẹn giờ gửi khi cần phê duyệt. Vui lòng gửi để phê duyệt ngay. |
| collab.approval.rejectedBy | Rejected by {name}: {comment} | Abgelehnt von {name}: {comment} | Bị {name} từ chối: {comment} |
| collab.approval.cancelledEdited | Approval request cancelled because the draft was changed. | Freigabeanfrage abgebrochen, weil der Entwurf geändert wurde. | Yêu cầu phê duyệt đã bị hủy vì bản nháp đã thay đổi. |
| collab.approval.inbox | Approvals | Freigaben | Phê duyệt |
| collab.approval.tab.open | Open | Offen | Đang chờ |
| collab.approval.tab.decided | Decided | Erledigt | Đã quyết định |
| collab.approval.tab.mine | My requests | Meine Anfragen | Yêu cầu của tôi |
| collab.approval.requestedBy | Requested by {name} · {time} | Angefragt von {name} · {time} | Được yêu cầu bởi {name} · {time} |
| collab.approval.changed | Changed | Geändert | Đã thay đổi |
| collab.approval.comment | Comment (optional when approving, required when rejecting) | Kommentar (optional beim Freigeben, Pflicht beim Ablehnen) | Bình luận (không bắt buộc khi phê duyệt, bắt buộc khi từ chối) |
| collab.approval.approve | Approve and send | Freigeben und senden | Phê duyệt và gửi |
| collab.approval.reject | Reject | Ablehnen | Từ chối |
| collab.approval.reasonRequired | Please give a reason. | Bitte eine Begründung angeben. | Vui lòng nêu lý do. |
| collab.approval.ownRequest | You cannot approve your own request. | Sie können Ihre eigene Anfrage nicht freigeben. | Bạn không thể tự phê duyệt yêu cầu của mình. |
| collab.approval.approvedToast | Approved – the email is being sent. | Freigegeben – die Mail wird gesendet. | Đã phê duyệt – email đang được gửi. |
| collab.approval.stale | The draft was changed after the request. The request has been cancelled. | Der Entwurf wurde nach der Anfrage geändert. Die Anfrage wurde abgebrochen. | Bản nháp đã thay đổi sau khi yêu cầu. Yêu cầu đã bị hủy. |
| collab.approval.notPending | This request has already been decided. | Über diese Anfrage wurde bereits entschieden. | Yêu cầu này đã được quyết định. |
| collab.approval.blocked | The email cannot be sent right now. The request stays open. | Die Mail kann derzeit nicht gesendet werden. Die Anfrage bleibt offen. | Hiện không thể gửi email. Yêu cầu vẫn đang mở. |
| collab.approval.newWarnings | New warnings appeared since the request. Please reject it so {name} can send again. | Seit der Anfrage sind neue Hinweise aufgetreten. Bitte die Anfrage ablehnen, damit {name} neu senden kann. | Có cảnh báo mới kể từ khi yêu cầu. Vui lòng từ chối để {name} có thể gửi lại. |
| collab.settings.title | Approvals | Freigaben | Phê duyệt |
| collab.settings.requireFor | Approval required for | Freigabe erforderlich für | Cần phê duyệt cho |
| collab.settings.none | No approval | Keine | Không cần phê duyệt |
| collab.settings.all_external | All emails to external recipients (outside your domains and members) | Alle Mails an externe Empfänger (außerhalb Ihrer Domains und Mitglieder) | Mọi email gửi người nhận bên ngoài (ngoài tên miền và thành viên của bạn) |
| collab.settings.marketing_only | Promotional and personalised bulk emails | Werbung und Serienversand | Email quảng cáo và gửi hàng loạt cá nhân hóa |
| collab.settings.role_sender | All emails from people with the “Sender” role | Alle Mails von Personen mit Rolle „Sender“ | Mọi email từ người có vai trò “Người gửi” |
| collab.settings.approvers | Approvers | Freigebende | Người phê duyệt |
| collab.settings.ownersAdmins | Owners and admins | Inhaber und Admins | Chủ sở hữu và quản trị viên |
| collab.settings.exempt | Approvers do not need approval themselves | Freigebende brauchen selbst keine Freigabe | Người phê duyệt không cần được phê duyệt |
| collab.settings.exemptOffHint | Then every approval needs a second approver. With a single owner, nobody else can send. | Dann braucht jede Freigabe eine zweite freigebende Person. Bei nur einer Inhaberin kann sonst niemand senden. | Khi đó mỗi lần phê duyệt cần người phê duyệt thứ hai. Nếu chỉ có một chủ sở hữu, sẽ không ai khác gửi được. |
| collab.settings.digestLater | Email digest will follow in a later version. | E-Mail-Zusammenfassung folgt in einer späteren Version. | Bản tóm tắt qua email sẽ có trong phiên bản sau. |
| collab.empty.comments | No internal notes yet. Mention colleagues with @. | Noch keine internen Kommentare. Erwähnen Sie Kolleginnen und Kollegen mit @. | Chưa có ghi chú nội bộ. Nhắc tên đồng nghiệp bằng @. |
| collab.empty.mine | Nothing is assigned to you right now. | Ihnen ist gerade nichts zugewiesen. | Hiện không có việc nào được giao cho bạn. |
| collab.empty.unassigned | Everything is assigned. | Alles ist verteilt. | Mọi việc đã được giao. |
| collab.empty.bell | No notifications. | Keine Benachrichtigungen. | Không có thông báo. |
| collab.empty.approvals | No open approvals. | Keine offenen Freigaben. | Không có yêu cầu phê duyệt nào đang chờ. |
| collab.empty.teamDrafts | No shared drafts. | Keine geteilten Entwürfe. | Không có bản nháp được chia sẻ. |
| collab.rateLimited | Too many requests. Please wait a moment. | Zu viele Anfragen. Bitte kurz warten. | Quá nhiều yêu cầu. Vui lòng đợi một chút. |

## 14. Nicht tun

- Keine Kommentare in Antworten/Weiterleitungen übernehmen, keine Kommentar-Inhalte in Benachrichtigungstexte schreiben (nur Titel).
- Keine E-Mail-Adressen von Mitgliedern anzeigen (die API liefert keine).
- Keine eigene Sperrlogik nur im Browser: maßgeblich sind `lock` und die 409-Antworten des Servers.
- Kein SSE/WebSocket, kein Service-Worker-Push, kein Polling schneller als `poll_after_s`.
- Den Senden-Knopf bei Freigabepflicht nicht ausblenden – er heißt „Zur Freigabe senden“.

## 15. Abnahme (prüft Claude am Server)

1. Sender kommentiert eine Unterhaltung mit `@Name`; die erwähnte Person sieht die Glocke (Zähler +1), Klick springt zum Kommentar.
2. Erwähnung einer gelöschten/fremden Person zeigt den Fehler am Chip; Kommentar bearbeiten geht 15 Minuten, danach Menü weg.
3. Stern (nur für mich), Schlagwörter (für alle), Zurückstellen bis „Später heute“ blendet die Unterhaltung nur bei mir aus.
   Zuweisen/Status in Unterhaltung, Liste und auf dem Telefon; „Mir zugewiesen“/„Nicht zugewiesen“ zählen richtig; Verlauf zeigt alles inkl. „E-Mail erhalten“.
4. Zwei Browser, Entwurf mit B geteilt (C sieht ihn nicht und kann ihn nicht bearbeiten): B sieht „A bearbeitet gerade“, Editor nur lesen; nach Freigabe der Sperre (oder 2 Min.) kann B schreiben;
   gleichzeitiges Speichern führt zum Konfliktdialog, nie zu stillem Überschreiben.
5. „Freigabe anfragen“ mit gewünschter Person und Notiz: nur diese Person bekommt die Glocke, sieht die Notiz, gibt frei.
   Freigabe „Rolle Sender“: Sender klickt „Zur Freigabe senden“ → Band „Wartet auf Freigabe“; Inhaberin sieht die Anfrage, gibt frei → Mail
   im Postausgang. Änderung nach der Anfrage → Anfrage abgebrochen (Band). Ablehnen ohne Begründung nicht möglich.
6. Benachrichtigungen → „Erwähnungen“ aus: eine Erwähnung erzeugt keinen Glockeneintrag mehr. Betrachter sieht alles lesend, ohne Eingabefeld und ohne klickbare Chips; Polling läuft im Hintergrund-Tab langsamer.
7. Alle neuen Texte in en/de/vi; Desktop, Tablet, Telefon wie Abschnitt 12.

## 16. Reihenfolge

1. Polling-Grundlage, Glocke, `/api/collab/summary` · 2. Seitenleiste Intern (Kommentare, Erwähnungen) · 3. Zuweisung, Status, Ansichten ·
4. Verlauf · 5. Gemeinsame Entwürfe und Sperre · 6. Freigaben (Senden, Eingang, Dialog, Einstellungen) · 7. Telefon-Feinschliff.
