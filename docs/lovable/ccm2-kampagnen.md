# RyhCC Mail – Auftrag CCM2: Kampagnen (Newsletter), geplanter Versand, Statistik

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 auf (`ccm1-versandoberflaeche.md` und `ccm1-nachtrag-1-design.md`); alle dortigen Regeln gelten unverändert weiter.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/campaigns.yaml` (Vertrag für diesen Auftrag)

---

## 0. Worum es geht

Organisationen können jetzt
1. **Newsletter-Kampagnen** an Kontakte mit Einwilligung schreiben, testen, sofort senden oder planen und auswerten,
2. **normale Nachrichten zeitgesteuert** senden („Später senden“),
3. eine **Statistik** über Versand und Zustellung ansehen.

Newsletter sind rechtlich heikel. Der Server erlaubt sie nur, wenn
- der Betreiber das Modul für die Organisation freigeschaltet hat,
- jeder Empfänger eine aktive Newsletter-Einwilligung hat und nicht gesperrt ist (Bounce, Spam-Beschwerde, Abmeldung),
- jede Mail einen Abmeldelink (auch One-Click im Mailprogramm) und das Impressum der Organisation enthält.

Das alles prüft und erzeugt **der Server**. Die Oberfläche erklärt es ruhig und verständlich und verhindert Fehlbedienung.

**Arbeitsteilung und Grundsätze wie in CCM1:**
- Du baust **nur die Oberfläche**. Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an Resend oder andere Dienste. Nicht veröffentlichen.
- Keine Beispieldaten, keine erfundenen Zahlen, keine Knöpfe, die Erfolg vortäuschen. Ist etwas laut API gesperrt, zeigt die Oberfläche einen ruhigen Hinweis mit Grund.
- Alle Aufrufe über den bestehenden API-Client (`src/lib/api.ts`, `X-CCM-Request: 1`, Fehlerbehandlung, 401). Typen aus beiden Verträgen erzeugen (`openapi.yaml` + `fragments/campaigns.yaml`). Erfinde keine Felder oder Endpunkte; Wünsche in `docs/api-wuensche.md`.
- Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` (dynamischer Import), mit Band „MOCK DATA – not connected“.
- **Keine Öffnungs- oder Klickmessung.** Das ist eine bewusste Datenschutzentscheidung. Nirgends „Open rate“ oder „Click rate“ anzeigen, auch nicht als „coming soon“. Wer danach fragt, liest in der Statistik den kurzen Hinweis (Texte in 7).

## 1. Technik (Ergänzungen)

- Editor: **TipTap** wie im Composer (gleiche Erweiterungen, gleiche Werkzeugleiste, gleiche Einfüge-Regeln, gleiche Platzhalter-Chips `{{first_name}}`, `{{last_name}}`, `{{full_name}}`, `{{salutation}}`, `{{email}}`, `{{org_name}}`). Bau ihn als gemeinsame Komponente, falls noch nicht geschehen.
- Diagramme: **recharts** (ist schon in den Abhängigkeiten). Keine weitere Diagramm-Bibliothek.
- Zeitzonen: `Intl.DateTimeFormat` mit `timeZone`. Für die Planung brauchst du die Umrechnung „Datum + Uhrzeit in Zeitzone X → ISO mit Offset“. Nimm dafür **`date-fns-tz`** (fest versioniert) oder eine kleine eigene Funktion mit `Intl`; keine Moment.js.
- Mail-HTML (Vorschau) nur im `<iframe sandbox="" srcdoc=...>` – exakt wie in CCM1, ohne jede `allow-*`-Freigabe.

## 2. Sprache (i18n)

- Ab jetzt **drei Sprachen**: `en.json` (vollständig, maßgeblich), `de.json` und `vi.json` mit denselben Schlüsseln.
  - `de.json` bitte **vollständig auf Deutsch** befüllen (auch die CCM1-Schlüssel).
  - `vi.json`: Schlüssel vollständig, Werte dürfen vorerst leer bleiben (Rückfall auf Englisch).
- `npm run i18n:check` prüft alle drei Dateien.
- Sprachumschalter im Benutzermenü: English / Deutsch / Tiếng Việt. Eine Sprache erscheint nur, wenn ihre Datei zu mindestens 95 % befüllt ist (wie in CCM1). Speichern über `PATCH /api/me/preferences`; nimmt der Server die Sprache nicht an (422), bleibt die Wahl nur im Browser (`localStorage`, nur Ansichtseinstellung) und es erscheint kein Fehler.
- Unterscheide zwei Dinge sauber:
  - **Sprache der Oberfläche** (i18n, oben).
  - **Sprachfassungen einer Kampagne** (`locale_variants` en/de/vi): Inhalt der Mail je nach Sprache des Kontakts. Das ist Inhalt, keine Übersetzung der Oberfläche.

## 3. Navigation und Freischaltung

- Neue Menüpunkte **„Campaigns“** und **„Statistics“** (in CCM1 evtl. als gesperrte Punkte angelegt). Reihenfolge: Compose, Inbox, Sent, Drafts, **Campaigns**, Contacts, **Statistics**, Settings. Am Handy: untere Leiste mit Compose, Inbox/Sent, Campaigns, Contacts und „More“ (Statistics, Drafts, Settings).
- Beim Start und beim Organisationswechsel zusätzlich `GET /api/campaigns/features` laden (mit TanStack Query, Schlüssel je Organisation).
- **Campaigns:**
  - `enabled: true` → normal nutzbar.
  - `enabled: false` → Menüpunkt sichtbar mit Schloss-Symbol. Die Seite zeigt nur eine ruhige Erklärkarte (Text je `reason`, siehe 7) und darunter „What you need for newsletters“ als Liste: Einwilligung der Empfänger, Abmeldelink in jeder Mail, Impressum der Organisation, Freischaltung durch RyhCC-Support. Kein Editor, keine Liste, keine Knöpfe.
  - Zusätzlich: `legal_info_complete: false` → gelbes Band auf allen Kampagnen-Seiten „Your organisation's legal name and address are missing. They are required in every newsletter. Add them under Settings → Organisation.“ (Link auf die Einstellungen; falls das Feld dort noch nicht bearbeitbar ist, Text „Contact RyhCC support.“).
- **Statistics:** sichtbar, wenn `features.statistics.enabled` (Recht `stats.read`). Statistik der normalen Nachrichten ist **auch ohne** Newsletter-Freischaltung verfügbar; Kampagnenteile erscheinen dann einfach mit 0 bzw. werden ausgeblendet.
- Rechte (aus `me.permissions`):
  - `campaigns.read` – Liste, Details, Vorschau, Statistik einer Kampagne.
  - `campaigns.write` – anlegen, bearbeiten, löschen, duplizieren, Testversand.
  - `campaigns.send` – senden, planen, Planung zurücknehmen, anhalten, fortsetzen, abbrechen (nur Owner/Admin). Fehlt es, sind diese Knöpfe sichtbar, aber gesperrt mit Hinweis „Sending newsletters needs the Owner or Admin role. You can prepare and test the campaign.“
  - `stats.read` – Statistik-Seite.
- Bänder aus CCM1 (Testmodus `internal_only`, gesperrt `locked`) gelten auch hier. Im Testmodus zusätzlich im Kampagnen-Editor: „Test mode: this campaign will only reach approved test addresses (n of m).“ mit den Zahlen aus `/check` bzw. `audience/preview` (`recipient_count` von `eligible`).

## 4. Kampagnen

### 4.1 Liste (`/campaigns`)

- `GET /api/campaigns` mit Reitern: **Drafts** (`draft`), **Scheduled** (`scheduled`), **Sending** (`sending,paused`), **Sent** (`sent,cancelled`). Suche `q`, „Load more“ über `next_cursor`.
- Pro Eintrag (Desktop Tabelle, Tablet kompakte Tabelle, Handy Karte): Name, Betreff, Status-Etikett, Zeit (geplant für / gestartet / beendet), Empfängerzahl (`confirmed_count`), Kurzwerte aus `stats` (delivered / sent, Problemzahl rot = bounced + complained + failed).
- `last_error` vorhanden → rotes Ausrufezeichen mit Tooltip „Scheduled sending was stopped: {reason}“ (reason-Text aus Fehlercodes, siehe 7).
- Knopf **„New campaign“** (Recht `campaigns.write`).
- Aktionen pro Zeile (Menü): Open, Duplicate (`POST .../duplicate`), Delete (nur Entwurf, mit Bestätigung).
- Statusfarben: draft grau, scheduled blau, sending blau mit Puls (bei `prefers-reduced-motion` ohne), paused gelb, sent grün, cancelled grau.

### 4.2 Neue Kampagne

- Dialog: Name (Pflicht) und optional „Start from template“. Vorlagen nur anbieten, wenn es im Grundvertrag einen Endpunkt für Vorlagen der Art `newsletter` gibt; sonst Auswahl weglassen (nicht erfinden). Anlage mit `POST /api/campaigns { name, template_id? }`, danach Editor öffnen.

### 4.3 Editor (`/campaigns/:id`)

Aufbau Desktop: links der Inhalt, rechts eine Seitenleiste „Audience“ und „Send“. Tablet: Seitenleiste unter den Inhalt. Handy: drei Schritte als Reiter „Content“, „Audience“, „Review & send“.

Ist die Kampagne nicht mehr `draft`, ist der Editor **nur lesbar** und oben steht der Status mit den passenden Aktionen (siehe 4.6).

**Inhalt**
- **Name** (intern, nicht in der Mail).
- **Absender:** Auswahl aus `features.senders` (Standard vorausgewählt = `sender_id: null`). Bei nur einem Absender nur Anzeige.
- **Betreff** (max. 250) mit Zähler. Platzhalter möglich.
- **Vorschauzeile** (`preheader`, max. 200) mit Erklärung „Shown next to the subject in most inboxes.“
- **Text** im TipTap-Editor mit Platzhaltern.
- **Sprachfassungen** (optional): Reiter „Default“ und „+ Language“ (en / de / vi). Jede Fassung hat eigenen Betreff, Vorschauzeile und Text. Erklärung: „Contacts receive the version in their language (contact language). Everyone else receives the default version.“ Leere Felder einer Fassung fallen auf die Standardfassung zurück. Fassung entfernen = alle drei Felder leeren.
- Hinweis unter dem Editor (nicht editierbar, grau): „Every newsletter automatically ends with an unsubscribe link and your organisation's legal information.“
- **Automatisch speichern** wie im Composer: `PATCH /api/campaigns/{id}` mit `version` nach 1,5 s Ruhe und beim Verlassen. 409 `version_conflict` → nicht überschreiben, Hinweis mit „Reload“. 409 `not_a_draft` → Seite neu laden (Status hat sich geändert).

**Zielgruppe (Audience)**
- Zwei Auswahlen: **Groups** (Mehrfachauswahl mit Suche; Gruppenliste aus dem Kontakte-Vertrag, falls vorhanden, sonst nur Tags) und **Tags** (Chips mit Vorschlägen aus den Kontakten). Empfänger = Kontakte in **irgendeiner** gewählten Gruppe **oder** mit **irgendeinem** gewählten Tag.
- **Live-Zählung:** nach jeder Änderung (Verzögerung 400 ms) `POST /api/campaigns/audience/preview { group_ids, tags }`. Anzeige:
  - groß: „**n** recipients“ (`recipient_count`)
  - darunter klein: „m contacts selected · x without newsletter consent or blocked“ (`matching`, `excluded_no_consent_or_suppressed`)
  - im Testmodus zusätzlich: „y not approved as test address“ (`excluded_test_mode`)
  - bis zu 5 Beispiele (`sample`) als Liste „e.g. Lan Nguyen, lan@…“
- Erklärkasten (aufklappbar) „Who receives this newsletter?“: „Only contacts who have agreed to receive newsletters and have not unsubscribed. Addresses that bounced or marked a mail as spam are never contacted. Consent is checked again when the campaign is sent.“
- Ist `recipient_count` 0: ruhiger Hinweis „Nobody in this selection has newsletter consent yet.“

**Vorschau**
- Knopf „Preview“ → `POST /api/campaigns/{id}/preview { locale?, recipient_index? }`. Sandbox-iframe, darüber Betreff und Vorschauzeile wie im Postfach. Umschalter Sprache (Default/en/de/vi) und Pfeile für Beispielempfänger. Gerätevorschau Desktop/Handy (nur Breite des iframes ändern). `missing_fields` als gelber Hinweis („Some recipients have no first name; the field stays empty.“).

**Testversand**
- Knopf „Send test“ (Recht `campaigns.write`). Dialog mit Auswahl der Testadressen (freie Eingabe von max. 10 Adressen; leer = alle freigegebenen Testadressen). Text: „Test emails go only to addresses approved for your organisation. The subject starts with [Test].“
- `POST /api/campaigns/{id}/test { emails }` → Toast „Test email queued (n)“. Fehler `send_blocked` mit `recipient_not_allowed_in_test_mode` → „Only approved test addresses can receive test emails. Ask RyhCC support to add an address.“
- Doppelklick verhindern; Knopf während der Anfrage gesperrt.

### 4.4 Senden und Planen (Bestätigungsdialog)

1. Knopf **„Review & send…“** speichert zuerst, dann `POST /api/campaigns/{id}/check`.
2. Dialog zeigt:
   - Empfängerzahl `recipient_count` groß, darunter `audience`-Zahlen wie oben.
   - Absender, Betreff, Sprachfassungen (Liste), Versandmodus.
   - „Remaining today: n“ (`remaining_today`), Tageslimit `daily_cap`, geschätzte Dauer `estimated_minutes` („Sending is spread over about n hours to protect your sender reputation.“ wenn > 60).
   - **Blocker** rot (Texte in 7). Gibt es einen, sind Senden und Planen gesperrt. Besonders:
     - `limit_reached` mit `exceeds_daily_cap: true` → „This audience (required) is larger than your current daily limit (daily_cap). Reduce the audience or wait until your sending limit grows.“
     - `limit_reached` sonst → „Today's limit is almost used (remaining left). Schedule the campaign for another day.“ mit Knopf, der direkt die Planung öffnet.
     - `legal_info_missing`, `marketing_locked`, `sending_locked`, `sender_missing`, `audience_required`, `no_recipients`, `subject_required`, `body_required`, `permission_missing`, `org_paused`.
   - Rechtlicher Kasten (immer, nicht wegklickbar): „You confirm that all recipients agreed to receive newsletters from your organisation. Each email contains an unsubscribe link and your legal information.“ mit Checkbox (Pflicht).
   - Ab 20 Empfängern muss die Person die Empfängerzahl eintippen (wie CCM1).
3. Zwei Wege:
   - **„Send now“** → `POST /api/campaigns/{id}/send` mit `{ confirm: { version, recipient_count } }`.
   - **„Schedule…“** → Datum/Uhrzeit-Wahl (siehe 4.5) → `POST /api/campaigns/{id}/schedule` mit `{ send_at, confirm }`.
4. **Idempotenz (verbindlich, wie CCM1):** beim Öffnen des Dialogs genau **einen** `Idempotency-Key` (`crypto.randomUUID()`) im State des Dialogs erzeugen; jeder Klick und jede automatische Wiederholung nach Netzwerkfehler schickt denselben Schlüssel. Neuer Schlüssel nur, wenn der Dialog geschlossen und neu geöffnet wird. Zwischen „Send now“ und „Schedule“ zu wechseln erzeugt einen neuen Schlüssel.
5. Antwort `202`:
   - Send now → Toast „Sending started“ (nicht „Sent“), weiter zur Detailansicht.
   - Schedule → Toast „Campaign scheduled for {Datum Uhrzeit Zeitzone}“.
   - `replay: true` → gleiche Darstellung, kein Fehler.
6. Fehler: `confirm_mismatch` → „The audience changed. Please review again.“ und Check neu laden; `already_sent` / `idempotency_key_reused` → Seite neu laden, nicht erneut senden; `unsubscribe_unavailable` (503) → „Newsletters are temporarily unavailable. Please try again later.“

### 4.5 Zeitwahl (Kampagnen und Nachrichten gleich)

- Gemeinsame Komponente `ScheduleDialog`.
- Zeitzone: Vorgabe aus der Organisation, wenn der Grundvertrag sie liefert; sonst `features.default_timezone` (**Asia/Ho_Chi_Minh**). Auswahl änderbar (Liste der IANA-Zonen mit Suche; oben: Organisation, Browser-Zone, UTC).
- Datum (Kalender) und Uhrzeit (15-Minuten-Schritte, freie Eingabe erlaubt). Schnellwahl: „Tomorrow 8:00“, „Tomorrow 18:00“, „Next Monday 8:00“ (in der gewählten Zone).
- Erlaubt: mindestens 5 Minuten in der Zukunft (Server: 1 Minute) und höchstens `scheduling.max_days` (30) Tage. Außerhalb ist „Schedule“ gesperrt mit Hinweis.
- Anzeige zur Kontrolle: „Sends on Tue, 16 Dec 2026, 08:00 (Asia/Ho_Chi_Minh) – that is 02:00 in your browser's time zone.“
- An den Server: ISO 8601 **mit Offset** (z. B. `2026-12-16T08:00:00+07:00`). Ohne Offset lehnt der Server ab.
- Hinweis bei Kampagnen: „Consent is checked again at the scheduled time. People who unsubscribe before then will not receive it. If more people would receive it than you confirmed, or a limit is reached, the campaign is not sent and returns to drafts.“

### 4.6 Detail und Fortschritt (`/campaigns/:id`, Status ≠ draft)

- Kopf: Name, Status, Zeiten, Absender, Empfängerzahl, ggf. „Scheduled for …“ in Organisations-Zeitzone und Browser-Zeit.
- Aktionen je Status (nur mit `campaigns.send`, jeweils mit Bestätigung):
  - `scheduled`: „Edit schedule / unschedule“ (`POST .../unschedule` → zurück zum Entwurf; danach neu bestätigen), „Cancel campaign“ (`.../cancel`).
  - `sending`: „Pause“ (`.../pause`), „Cancel remaining“ (`.../cancel`).
  - `paused`: „Resume“ (`.../resume`), „Cancel remaining“.
  - `sent`, `cancelled`: „Duplicate“.
- Erklärung bei Pause: „Emails already handed to the mail server are not recalled.“
- **Fortschritt** aus `progress` (live) als Balken: queued / sending / sent / failed / cancelled. Solange `sending` oder `paused` mit offenen Jobs: alle 5 s `GET /api/campaigns/{id}` neu laden, sonst nicht.
- **Zustellung** aus `GET /api/campaigns/{id}/stats` (alle 60 s, solange `sending`): Kacheln Sent, Delivered (mit Rate), Bounced, Marked as spam, Failed, Not sent (suppressed), Unsubscribed. Darunter Tagesdiagramm (siehe 5).
- **Empfängertabelle** `GET /api/campaigns/{id}/recipients` (Filter nach Status, „Load more“). Statusfarben/-texte wie CCM1; zusätzlich `detail = consent_withdrawn` → „Not sent – consent withdrawn“, `recipient_suppressed` → „Not sent – address blocked“.
- `last_error` (bei Entwürfen nach abgelehntem Termin) als rotes Band oben im Editor: „Scheduled sending did not start: {Text zum code}. Review and send again.“

### 4.7 Später senden im normalen Composer

- Im Bestätigungsdialog des Composers (CCM1, 4.2) neben „Send now“ der Knopf **„Schedule…“** (gleicher `ScheduleDialog`, nur wenn `features.scheduling.enabled`).
- Aufruf `POST /api/messages/{id}/schedule` mit `{ send_at, confirm: { version, recipient_count, classification, accept_warnings } }` und demselben Idempotenz-Verfahren.
- Hinweis im Dialog: „The emails count towards today's sending limit, even if they are sent later.“
- Nach 202: Toast „Scheduled for …“. Die Nachricht steht im Reiter „Sending“ (outbox, `state = queued`) mit Uhr-Symbol und „Scheduled for …“. Die Zeiten holst du über `GET /api/scheduled/messages` (Liste) bzw. `GET /api/messages/{id}/schedule` (Detail).
- „Cancel scheduled sending“ = bestehendes `POST /api/messages/{id}/cancel` (mit Bestätigung).

## 5. Statistik (`/statistics`)

- Oben Zeitraum: Voreinstellungen 7 / 30 / 90 Tage, „This month“, „Last month“, eigener Bereich (max. 366 Tage) und Zeitzone (wie 4.5). Aufruf `GET /api/stats/overview?from=YYYY-MM-DD&to=YYYY-MM-DD&tz=…`.
- **Kacheln** (aus `all.totals`): Sent, Delivered + Rate, Bounced + Rate, Marked as spam + Rate, Failed, Not sent (blocked), Unsubscribed. Raten in % mit einer Nachkommastelle; `null` als „–“.
- Ampel-Hinweise (nur Text, keine Panik): Bounce-Rate ≥ 2 % gelb, ≥ 4 % rot („High bounce rate – check your contact lists.“); Spam-Rate ≥ 0,05 % gelb, ≥ 0,08 % rot („Recipients marked emails as spam – send only to people who expect your emails.“).
- **Diagramme (recharts):**
  - Gestapelte Säulen je Tag: `sent_messages` und `sent_campaigns` (Legende „Messages“, „Newsletters“).
  - Linien je Tag: delivered, bounced, complained.
  - Säulen je Tag: unsubscribes.
  - Achsen mit `Intl`-Datumsformat der Oberflächensprache; Tooltip mit allen Werten des Tages; Farben aus dem Design-Nachtrag, Markenfarbe für „Newsletters“. Am Handy: ein Diagramm pro Karte, horizontal wischbar nicht nötig – Höhe 220 px, Achsenbeschriftung jede n-te.
- **Aufteilung** darunter als zwei Spalten (Handy untereinander): „Messages“ (`messages`) und „Newsletters“ (`campaigns`) mit denselben Kennzahlen.
- **Letzte Kampagnen**: die 5 neuesten gesendeten Kampagnen aus `GET /api/campaigns?status=sent,sending&limit=5` mit Kurzwerten, Klick führt zur Kampagne.
- Fußnote (immer sichtbar, klein): „We do not track opens or clicks. Your recipients' reading behaviour stays private.“ und „Statuses update as mail servers report back; numbers for the last 48 hours can still change.“
- Leerer Zeitraum: „No emails sent in this period.“ – keine Null-Diagramme mit erfundenen Achsen.

## 6. Geräte

- **Desktop (≥ 1024 px):** Editor zweispaltig, Tabellen.
- **Tablet (768–1023 px):** Editor einspaltig mit fester Aktionsleiste unten, Tabellen kompakt.
- **Handy (< 768 px, getestet mit 375 px):** Editor als Schritte, Listen als Karten, Dialoge als Vollbild-Sheets, Bestätigungsdialog scrollbar mit fester Knopfleiste. Diagramme in voller Breite.
- Alle Texte müssen 40 % länger (Vietnamesisch, Deutsch) ins Layout passen. Keine Großbuchstaben-Transformation.

## 7. Texte (en; de/vi über i18n)

| Code / reason | Text (en) |
|---|---|
| `marketing_requires_consent` / `marketing_locked` | „Newsletters are not enabled for your organisation yet. They need consent management, unsubscribe handling and your legal information. Contact RyhCC support to enable them.“ |
| `sending_locked` | „Sending is not yet enabled for your organisation.“ |
| `org_paused` | „Sending is paused for your organisation. Contact RyhCC support.“ |
| `legal_info_missing` | „Your organisation's legal name and address are missing. They are required in every newsletter.“ |
| `sender_missing` | „No verified sender address. Contact RyhCC support.“ |
| `audience_required` | „Choose at least one group or tag. There is no “all contacts” option.“ |
| `no_recipients` | „Nobody in this selection can receive newsletters (consent missing or address blocked).“ |
| `subject_required` / `body_required` | „Add a subject.“ / „Add some content.“ |
| `permission_missing` | „Sending newsletters needs the Owner or Admin role.“ |
| `recipient_not_allowed_in_test_mode` | „Test mode: only approved test addresses can receive emails.“ |
| `limit_reached` | siehe 4.4 |
| `confirm_mismatch` | „The audience changed since you confirmed. Please review again.“ |
| `invalid_state` | „This action is not possible in the current status. The page was reloaded.“ |
| `unsubscribe_unavailable` | „Newsletters are temporarily unavailable. Please try again later.“ |
| `rate_limited` (Statistik) | „Too many statistics requests. Please wait a few minutes.“ (60 je Stunde und Benutzer) |
| `stats_timeout` (503) | „The statistics took too long. Choose a shorter period.“ |
| `recipient_changed` (Empfänger-`detail`) | „Not sent: the contact's email address changed after the newsletter was queued.“ |
| `revalidation_failed` (Empfänger-`detail`, geplante Nachrichten) | „Not sent: at the scheduled time the sender no longer had permission or the organisation's sending mode no longer allowed it.“ |
| `error` (in `last_error`) | „An unexpected problem occurred. Please try again.“ |
| Tracking-Hinweis | „We do not track opens or clicks. Your recipients' reading behaviour stays private.“ |

Die deutschen Texte in `de.json` sinngemäß, freundlich und in Sie-Form (z. B. „Newsletter sind für Ihre Organisation noch nicht freigeschaltet. …“).

## 8. Abnahme (prüft Claude am Server)

- Build ohne Fehler, `npm run i18n:check` grün für en/de/vi, kein Mock-Code im Produktions-Build.
- Ohne Freischaltung ist von Kampagnen nur die Erklärkarte erreichbar (auch per direkter URL `/campaigns/:id`).
- Senden und Planen schicken bei Doppelklick und Netzwerkabbruch immer denselben `Idempotency-Key`.
- `send_at` geht immer mit Offset an den Server; die angezeigte Zeit stimmt in Organisations- und Browser-Zeitzone.
- Keine Anzeige von Öffnungs- oder Klickraten.
- Mail-HTML nur im Sandbox-iframe ohne `allow-*`.
- Alle Seiten am Handy (375 px), Tablet (768 px) und Desktop bedienbar; keine Texte außerhalb der i18n-Dateien.

## 9. Reihenfolge

1. `features` laden, Navigation, gesperrte Zustände und Erklärkarte, Sprachen de/vi (3, 2)
2. Liste und Editor mit Autospeichern, Zielgruppe mit Live-Zählung, Vorschau, Testversand (4.1–4.3)
3. Bestätigungsdialog, Senden, `ScheduleDialog`, Detail mit Fortschritt (4.4–4.6)
4. Später senden im Composer (4.7)
5. Statistik (5)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist. Claude baut ihn auf dem Server und meldet Abweichungen vom Vertrag.
