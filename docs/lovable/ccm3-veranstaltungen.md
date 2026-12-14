# RyhCC Mail – Auftrag CCM3: Veranstaltungen (Einladungen, Zu-/Absagen, Erinnerungen)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 und CCM2 auf; alle dortigen Regeln (Technik, Design, i18n en/de/vi, Mock-Adapter, Fehlerbehandlung) gelten unverändert weiter.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/events.yaml` (Vertrag für diesen Auftrag)

---

## 0. Worum es geht

Organisationen (Vereine, Firmen, Schulen, Netzwerke) laden zu **Veranstaltungen** ein – Sommerfest, Mitgliederversammlung, Workshop, Online-Treffen – und sehen live, wer kommt:

1. Veranstaltung anlegen (Titel, Zeit, Ort und/oder Online-Link, Kapazität, Rückmeldefrist, Begleitpersonen),
2. Gäste aus den Kontakten wählen (einzeln, Gruppen, Tags),
3. Einladungen senden – jede Person bekommt eine persönliche Mail mit den Knöpfen **Zusagen / Vielleicht / Absagen** und einer Kalenderdatei (.ics),
4. Rückmeldungen live verfolgen (Zusagen, Absagen, Vielleicht, Warteliste), bei Bedarf von Hand korrigieren, als CSV exportieren,
5. automatische **Erinnerungen** vor Beginn,
6. Veranstaltung absagen, optional mit Absagemail.

Die Gäste antworten auf einer Seite, die **der Server** ausliefert (`/e/...`). Diese Seite baust du **nicht**; lege unter `/e/` keine eigenen Routen an.

**Arbeitsteilung und Grundsätze wie bisher:**
- Du baust **nur die Oberfläche**. Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an Resend oder andere Dienste. Nicht veröffentlichen.
- Keine Beispieldaten, keine erfundenen Zahlen, keine Knöpfe, die Erfolg vortäuschen. Ist etwas gesperrt, zeigt die Oberfläche einen ruhigen Hinweis mit Grund.
- Alle Aufrufe über den bestehenden API-Client (`src/lib/api.ts`, `X-CCM-Request: 1`, Fehlerbehandlung, 401). Typen aus `openapi.yaml` + `fragments/events.yaml` erzeugen. Erfinde keine Felder oder Endpunkte; Wünsche in `docs/api-wuensche.md`.
- Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` (dynamischer Import), mit Band „MOCK DATA – not connected“.
- Keine Öffnungs- oder Klickmessung, auch nicht bei Einladungen.

## 1. Technik (Ergänzungen)

- Editor für Beschreibung und eigenen Einladungstext: der gemeinsame **TipTap**-Editor aus CCM2 (gleiche Werkzeugleiste, gleiche Einfüge-Regeln). Zusätzliche Platzhalter-Chips (nur im Einladungstext): `{{event.title}}`, `{{event.when}}`, `{{event.location}}`, `{{event.online_url}}`, `{{rsvp.url}}`, `{{rsvp.accept_url}}`, `{{rsvp.decline_url}}`, `{{rsvp.tentative_url}}` sowie die bekannten Kontaktplatzhalter (`{{first_name}}` …). Links mit `{{rsvp.accept_url}}` usw. sind erlaubt (Link-Dialog: Auswahl „Antwort-Link“).
- Zeitzonen: wie in CCM2 (`Intl.DateTimeFormat`, `date-fns-tz` oder eigene kleine Funktion). Eingabe „Datum + Uhrzeit in der Zeitzone der Veranstaltung“ → ISO mit Offset an den Server. Zeitzonenauswahl: durchsuchbare Liste der IANA-Namen (`Intl.supportedValuesOf('timeZone')`), Vorbelegung = Zeitzone der Organisation.
- Live-Board: TanStack Query mit `refetchInterval` 15 s, solange die Seite sichtbar ist (`document.visibilityState`); keine WebSockets.
- Mail-Vorschau nur im `<iframe sandbox="" srcdoc=...>` ohne jede `allow-*`-Freigabe (wie CCM1/CCM2).
- Datei-Downloads (CSV, ICS) per `fetch` mit Cookie und anschließendem Blob-Download; Dateiname aus `Content-Disposition`.

## 2. Sprache (i18n)

- Alle neuen Texte in `en.json` (maßgeblich), `de.json` (vollständig, Sie-Form) und `vi.json` (Schlüssel vollständig, Werte dürfen leer bleiben → Rückfall Englisch). `npm run i18n:check` bleibt grün.
- Unterscheide: **Sprache der Oberfläche** (i18n) und **Sprache der Mails/Gästeseite**. Letztere wählt der Server je Gast (Sprache des Kontakts, sonst Organisation). Die Vorschau hat deshalb einen eigenen Umschalter EN / DE / VI.
- Statusnamen (Anzeige): invited „No response yet“ / „Noch keine Antwort“, accepted „Attending“ / „Zusage“, tentative „Maybe“ / „Vielleicht“, declined „Not attending“ / „Absage“, waitlist „Waiting list“ / „Warteliste“.

## 3. Navigation, Freischaltung, Rechte

- Neuer Menüpunkt **„Events“ / „Veranstaltungen“** nach „Campaigns“. Am Handy über „More“.
- Beim Start und beim Organisationswechsel `GET /api/events/features` laden (Query-Schlüssel je Organisation).
  - `enabled: false` (`reason: feature_disabled`) → Menüpunkt mit Schloss-Symbol; die Seite zeigt nur eine Erklärkarte „Events are not included in your plan. Contact support to enable them.“ Kein Editor, keine Liste.
  - Antwortet ein anderer Endpunkt mit 403 `feature_disabled`, dieselbe Karte zeigen.
- Rechte aus `me.permissions`:
  - `events.read` – Liste, Details, Board, Statistik, Vorschau, ICS (alle Rollen).
  - `events.write` – anlegen, bearbeiten, veröffentlichen, absagen, löschen, Gäste hinzufügen/entfernen, Antworten von Hand ändern, CSV-Export.
  - `events.send` – Einladungen senden, Absagemail, Erinnerungen einstellen.
  - Fehlt ein Recht: Knopf sichtbar, aber gesperrt mit Tooltip „You don't have permission for this. Ask an owner or admin.“ – Ausnahme CSV-Export: ohne `events.write` ausblenden (enthält Adressen).
- Bänder aus CCM1 (Testmodus `internal_only`, gesperrt `locked`) gelten auch hier. Im Testmodus im Sendedialog zusätzlich: „Test mode: invitations only go to approved test addresses.“

## 4. Veranstaltungen

### 4.1 Liste (`/events`)
- Tabs **Upcoming** (`when=upcoming`, Standard) / **Past** (`when=past`) / **All**; Filter Status (Draft, Published, Cancelled); Suche im Titel (Debounce 300 ms, `q`). Endlos-Liste mit `next_cursor`.
- Karte/Zeile je Veranstaltung: Titel, Datum und Uhrzeit (in der Zeitzone der Veranstaltung, darunter klein die Browser-Zeit, falls abweichend), Ort oder „Online“, Status-Badge, Mini-Leiste der Antworten aus `counts` (Zusagen grün, Vielleicht gelb, Absagen grau, Warteliste violett, ohne Antwort hell) und „12 / 40 seats“ bei Kapazität (`counts.seats_taken` / `capacity`).
- Knopf **„New event“** (nur `events.write`).
- Leerer Zustand: „No events yet. Create your first event and invite your contacts.“

### 4.2 Editor (`/events/new`, `/events/:id/edit`)
Abschnitte (Desktop zweispaltig: links Formular, rechts Live-Vorschau der Einladung; Tablet/Handy untereinander, Vorschau als eigener Tab):

1. **Basics:** Titel (Pflicht, max. 200, einzeilig), Beschreibung (TipTap, optional).
2. **Date & time:** Beginn (Datum + Uhrzeit), Ende (Datum + Uhrzeit; Vorbelegung Beginn + 2 h), Zeitzone. Prüfung in der Oberfläche: Ende nach Beginn, höchstens 31 Tage. Anzeige „Shown to guests as: Saturday, 20 December 2026, 18:00–21:00 (Europe/Berlin)“ (aus Vorschau).
3. **Place:** Ort (Text, max. 300) und/oder Online-Link (nur `https://`, sonst Feldfehler „Please use a secure link starting with https://“).
4. **Responses:** Kapazität (leer = unbegrenzt; Hilfetext „Seats including additional guests. When full, new acceptances go to the waiting list.“), Rückmeldefrist (optional, Datum + Uhrzeit, nicht nach dem Ende; leer = „until the event starts“), Begleitpersonen erlaubt (0–5, Auswahl).
5. **Invitation text:** eigener Betreff (optional, leer = Standard „Invitation: {Titel}“ je Sprache) und eigener Text (optional, leer = Standardtext). Hinweis: „Date, place, description and the three answer buttons are always added below your text.“
6. **Reminders:** Liste von bis zu 5 Zeitpunkten (Chips) mit Vorschlägen „1 week before“ (168), „3 days before“ (72), „1 day before“ (24), „3 hours before“ (3), eigene Angabe in Stunden oder Tagen (1 h bis 90 Tage; an den Server immer in **Stunden**). Schalter „Also remind people who answered ‚Maybe‘“. Leere Liste = keine Erinnerungen. Hinweis: „Reminders go to everyone who has accepted. A reminder is sent once per person and time; times that have already passed are skipped.“
7. **External references (optional, eingeklappt):** Schlüssel-Wert-Liste für Verweise auf andere Systeme (z. B. Buchungsnummer, Kalender-ID, Link). Schlüssel klein, `a–z`, `0–9`, `_`, max. 40 Zeichen; Wert max. 300 Zeichen; höchstens 10. Nur Anzeige/Speichern, keine Funktion.

Speichern: Anlegen `POST /api/events`, danach Autospeichern per `PATCH` (Debounce 800 ms) mit `version`; bei 409 `version_conflict` Hinweis „This event was changed elsewhere. Reload to see the latest version.“ mit Knopf „Reload“. Feldfehler aus `details.fields` direkt am Feld anzeigen (Codes: `required`, `invalid`, `https_required`, `before_start`, `too_long`, `after_end`, `timezone_required`).

Abgesagte Veranstaltungen sind schreibgeschützt (Server: 409 `invalid_state`).

### 4.3 Detail (`/events/:id`)
Kopf: Titel, Status-Badge, Datum/Zeit, Ort/Online-Link, Aktionen je Status:
- **Draft:** „Edit“, „Publish“ (Bestätigung „Publish this event? You can then send invitations.“), „Delete“ (Bestätigung).
- **Published:** „Edit“, „Invite people“, „Send invitations“, „Cancel event“, „Add to calendar (.ics)“ (`GET /api/events/{id}/event.ics`).
- **Cancelled:** Hinweisband „This event was cancelled on {date}.“ (+ Grund), „Delete“.
Hinweis bei Änderungen an veröffentlichten Veranstaltungen: „Guests who were already invited are not informed automatically about changes.“

Darunter Tabs: **Responses** (Board, 4.5), **Invitees** (Liste, 4.4), **Reminders** (Kurzansicht der Einstellung + Zähler aus `stats.mailings.reminder`), **Preview** (Mailvorschau, 4.7).

### 4.4 Gäste hinzufügen (Invitee picker)
Dialog/Seitenleiste „Invite people“ (nur `events.write`, nicht bei abgesagten Veranstaltungen) mit drei Reitern:
- **Contacts:** Suche über die bestehende Kontaktliste (Mehrfachauswahl mit Häkchen, Auswahl bleibt beim Blättern erhalten).
- **Groups:** Liste der Kontaktgruppen mit Mitgliederzahl (Mehrfachauswahl).
- **Tags:** Tag-Auswahl (Mehrfachauswahl).
Unten Zusammenfassung „3 contacts, 1 group, 2 tags selected“ und Knopf „Add“. Ein Aufruf `POST /api/events/{id}/invitees` mit `contact_ids`, `group_ids`, `tags`. Ergebnis als Toast: „{added} added, {already_invited} were already invited.“ Fehler `too_many` → „An event can have at most 5,000 invitees.“
Hinweis im Dialog: „Only contacts with a relationship (member, volunteer, …) can receive invitations. Others stay on the list but are skipped when sending.“

### 4.5 Live-Board (Responses)
- Oben Kennzahlen aus `GET /api/events/{id}/stats` als Kacheln: Attending (mit „+n guests“ aus `plus_ones`), Maybe, Not attending, Waiting list, No response, Seats „taken / capacity“ und „left“ (nur mit Kapazität). Unter den Kacheln ein gestapelter Balken.
- Darunter Spalten (Desktop: 5 Spalten nebeneinander wie ein Kanban-Board – Attending, Maybe, Waiting list, Not attending, No response; Tablet: 2–3 Spalten mit horizontalem Scrollen; Handy: Segment-Umschalter statt Spalten). Jede Spalte lädt `GET /api/events/{id}/invitees?status=…` mit Endlos-Liste.
- Karte je Gast: Name (sonst Adresse), Adresse klein, Begleitpersonen „+1“, Kommentar (zwei Zeilen, aufklappbar), Zeitpunkt der Antwort relativ („2 h ago“), Kennzeichen „set by organiser“ bei `response_by = organiser`, Zustand der letzten Mail aus `last_mail` (Symbol + Tooltip; Fehlertexte siehe 7).
- Aktualisierung alle 15 s bei sichtbarer Seite; kleines „Updated 10 s ago“.
- **Antwort von Hand ändern** (nur `events.write`): Menü auf der Karte → Dialog mit Status (alle fünf), Begleitpersonen (0 bis `allow_plus_ones`), Kommentar. Hinweis „Changes are logged. Capacity is not enforced when you change answers manually.“ Bei Kapazitätsüberschreitung nach der Änderung gelber Hinweis im Board „More seats are taken than available.“ Kein Drag-and-drop zwischen Spalten (Fehlbedienung vermeiden).
- Warteliste: Hinweis „When a seat becomes free, move a person from the waiting list to ‚Attending‘ and let them know.“ Der Server rückt nicht automatisch nach.
- **Export CSV** (nur `events.write`): Knopf über dem Board, optional gefiltert nach Status. Hinweis „The file contains email addresses and comments. Handle it with care.“

### 4.6 Einladungen senden (Send dialog)
1. Öffnen lädt `GET /api/events/{id}/send-check` (Schalter „Also resend to people who were invited but haven't answered“ → `resend=true`, neu laden).
2. Anzeige: „{recipient_count} people will receive a personal invitation.“ Darunter aufklappbar „{n} skipped“ mit Gründen aus `skipped` (Texte siehe 7).
3. `blockers` → Knopf gesperrt, Grund als Text (siehe 7).
4. Bestätigung: Häkchen „I confirm that these people have a relationship with our organisation and expect this invitation.“ Erst dann ist „Send {n} invitations“ aktiv.
5. Senden: `POST /api/events/{id}/send-invitations` mit `Idempotency-Key` (eine UUID je geöffnetem Dialog; bei Doppelklick oder Wiederholung nach Netzwerkfehler **dieselbe**) und `{confirm: {recipient_count}, resend}`.
6. Antworten: 202 → Toast „Invitations are being sent.“; 409 `confirm_mismatch` → Prüfung neu laden, Hinweis „The list changed. Please check again.“; 403 `sending_locked` / `org_paused`; 422 `send_blocked` (`no_recipients`).
7. Hinweis unter dem Knopf: „Each invitation is sent as an individual email. Large lists may take a while because sending limits apply.“ Fortschritt danach im Board über `stats.mailings.invitation` („{queued} sent to the queue, {pending} waiting, {failed} failed, {skipped} skipped“).

### 4.7 Vorschau
`GET /api/events/{id}/preview?kind=invitation|reminder|cancellation&locale=en|de|vi` → Betreff, HTML (Sandbox-iframe), Text (umschaltbar), Name der Kalenderdatei als Anhang-Chip. Umschalter Mailart und Sprache. Hinweis: „Answer buttons link to each guest's personal page in the real email.“

### 4.8 Absagen
Dialog „Cancel event“: Grund (optional, max. 500, erscheint in der Mail und auf der Gästeseite), Schalter „Send a cancellation email to everyone who accepted or answered ‚Maybe‘“ (nur mit `events.send`; zeigt die Zahl aus `counts.accepted + counts.tentative`). Bestätigung rot „Cancel event“. Antwort `result.notified` als Toast „Event cancelled. {n} people will be informed.“ Noch nicht versendete Einladungen und Erinnerungen stoppt der Server.

## 5. Geräte

- **Desktop (≥ 1024 px):** Liste als Tabelle; Editor zweispaltig mit Vorschau; Board mit 5 Spalten.
- **Tablet (768–1023 px):** Liste als Karten in zwei Spalten; Editor einspaltig, Vorschau als Tab; Board 2–3 Spalten mit horizontalem Scrollen.
- **Handy (< 768 px, ab 375 px):** Karten einspaltig; Editor in einklappbaren Abschnitten; Board mit Segment-Umschalter und Liste; Dialoge als Vollbild-Sheets; Aktionsknöpfe in einer festen Leiste unten.
- Alles per Tastatur bedienbar, sichtbarer Fokus, Statusfarben immer zusätzlich mit Text/Symbol (nicht nur Farbe), Kontrast AA.

## 6. Datenschutz in der Oberfläche

- Keine Adressen oder Kommentare in URLs, Seitentiteln oder Logs; Suche per Query-Parameter `q` ist erlaubt (nur Suchtext).
- CSV-Export nur auf Klick, nie automatisch; keine Zwischenspeicherung im Browser.
- Keine Gäste-Links (`/e/...`) in der Oberfläche anzeigen oder kopierbar machen – sie sind persönlich und nur in der Mail.

## 7. Texte (en; de/vi über i18n)

| Code | Text (en) |
|---|---|
| `feature_disabled` | „Events are not included in your plan. Contact support to enable them.“ |
| `sending_locked` | „Sending is not yet enabled for your organisation.“ |
| `org_paused` | „Sending is paused for your organisation. Contact support.“ |
| `event_not_published` | „Publish the event before sending invitations.“ |
| `event_started` | „This event has already started.“ |
| `no_recipients` | „Nobody on the list can receive an invitation right now.“ |
| `permission_missing` | „Sending invitations needs the Owner, Admin or Sender role.“ |
| `invalid_state` | „This action is not possible in the current status. The page was reloaded.“ |
| `confirm_mismatch` | „The list changed. Please check again.“ |
| `idempotency_key_reused` | „This request was already used for something else. Please close the dialog and try again.“ |
| skipped `responded` | „already answered“ |
| skipped `pending` | „invitation already on its way“ |
| skipped `already_invited` | „already invited (use ‚resend‘ to invite again)“ |
| skipped `no_contact` | „contact no longer exists“ |
| skipped `relationship_missing` | „no relationship set on the contact“ |
| skipped `suppressed` | „address blocked (bounce, complaint or unsubscribed)“ |
| skipped `not_test_recipient` | „not an approved test address (test mode)“ |
| `last_mail.error` beginnt mit `limit_reached` | „Waiting for the sending limit – will be sent automatically.“ |
| `last_mail.error` = `event_cancelled` | „Not sent – event cancelled.“ |
| sonstige `last_mail.error` | „Could not be sent ({code}).“ |

Die deutschen Texte in `de.json` sinngemäß, freundlich und in Sie-Form (z. B. „Veranstaltungen sind in Ihrem Tarif nicht enthalten. Bitte wenden Sie sich an den Support.“).

## 8. Abnahme (prüft Claude am Server)

- Build ohne Fehler, `npm run i18n:check` grün für en/de/vi, kein Mock-Code im Produktions-Build.
- Ohne Freischaltung ist nur die Erklärkarte erreichbar (auch per direkter URL).
- Senden schickt bei Doppelklick und Netzwerkabbruch immer denselben `Idempotency-Key` und immer die zuletzt geprüfte `recipient_count`.
- Zeiten gehen immer mit Offset an den Server; angezeigte Zeiten stimmen in Veranstaltungs- und Browser-Zeitzone; Erinnerungen immer in Stunden.
- Online-Link nur `https://`; Feldfehler des Servers erscheinen am richtigen Feld.
- Kein Drag-and-drop im Board; Änderungen von Hand nur über den Dialog.
- Keine Routen unter `/e/`, keine Anzeige persönlicher Gäste-Links.
- Mail-HTML nur im Sandbox-iframe ohne `allow-*`.
- Alle Seiten am Handy (375 px), Tablet (768 px) und Desktop bedienbar; keine Texte außerhalb der i18n-Dateien.

## 9. Reihenfolge

1. `features`, Navigation, Erklärkarte, Rechte (3)
2. Liste und Editor mit Autospeichern, Vorschau (4.1, 4.2, 4.7)
3. Detail, Veröffentlichen, Gäste hinzufügen (4.3, 4.4)
4. Sendedialog (4.6)
5. Live-Board mit Änderung von Hand und Export (4.5)
6. Erinnerungen und Absage (4.2 Abschnitt 6, 4.8)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist. Claude baut ihn auf dem Server und meldet Abweichungen vom Vertrag.
