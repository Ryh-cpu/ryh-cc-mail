# RyhCC Mail – Auftrag CCM4: Webmail für Business-Postfächer

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1–CCM3 und
CCM4 „Domains, Postfächer“ auf.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/domains.yaml` (Postfächer, Mitglieder – schon bekannt)
- `ryh-cc-mail/api/fragments/webmail.yaml` (Vertrag dieses Auftrags)

---

## 0. Worum es geht

Ein vollwertiges **Webmail** für die Business-Postfächer der Organisation (persönliche und gemeinsame Postfächer auf eigener
Domain) – auf Augenhöhe mit Zoho Mail/Gmail: Ordner, Unterhaltungen, Suche mit Operatoren, Etiketten, Stern, Snooze,
Verfassen mit Rückgängig und geplantem Versand, Signaturen, Filterregeln, Abwesenheit, Weiterleitung, Absenderlisten,
Quarantäne und Spam-Schwellen.

**Ehrlicher Zustand:** Der Mailserver ist **noch nicht angebunden**. Dann liefert `GET /api/webmail/status`
`state: "mail_infrastructure_pending"`, und alle Aufrufe, die Mails brauchen, antworten `503 mail_infrastructure_pending`.
Die Oberfläche zeigt dafür einen klaren Leerzustand (Abschnitt 9) und **täuscht nie ein funktionierendes Postfach vor**.
Einstellungen (Regeln, Abwesenheit, Weiterleitung, Absenderlisten, Etiketten, Versandrichtlinie, Benachrichtigungen) sind
trotzdem bedienbar und zeigen „wird angewendet, sobald der Mailserver verbunden ist“.

Es gelten **alle Regeln aus CCM1–CCM4 unverändert**, insbesondere:
- **Du baust nur die Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener
  Server-Code, keine IMAP/SMTP-Bibliotheken im Browser, keine Aufrufe an fremde Dienste.
- Alle Aufrufe relativ (`/api/...`) über den einen API-Client (`src/lib/api.ts`), `credentials: "same-origin"`,
  `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE.
- Typen aus dem Vertrag erzeugen. Keine erfundenen Felder oder Endpunkte; Fehlendes in `docs/api-wuensche.md`.
- Keine Beispieldaten, keine Knöpfe, die Erfolg vortäuschen. Mock-Adapter nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- Strenge CSP: keine Inline-Skripte, keine externen Ressourcen (keine Schriften/Icons von CDNs).
- Sichtbarkeit nach `me.permissions` (`webmail.use`, `webmail.send`, `webmail.admin`) **und** nach `my_rights` je Postfach
  (`read`, `send`, `manage`). Der Server prüft trotzdem; 403 zeigt „Keine Berechtigung“ statt eines Fehlers.

### 0.1 Sicherheitsregel: nichts dauerhaft im Browser (verbindlich, ersetzt frühere Offline-Ideen)

- **Keine dauerhafte Speicherung** von Mails, Anhängen, Entwürfen, Suchergebnissen oder Zugangsdaten im Browser: **kein
  IndexedDB, kein localStorage/sessionStorage, kein Cache Storage, kein Service-Worker-Cache für `/api/*` – auch nicht
  verschlüsselt.** Kein `persistQueryClient`.
- Erlaubt ist nur ein **Sitzungs-Cache im Arbeitsspeicher** (TanStack Query, Standard-Speicher). Neuladen, Abmelden, Tab
  schließen → alles weg. Beim Abmelden zusätzlich `queryClient.clear()`.
- Der Service Worker der PWA darf nur die App-Hülle (JS/CSS/Icons, versioniert) cachen und muss `/api/*` **immer** ans Netz
  durchreichen (NetworkOnly). Keine Background-Sync-Warteschlange für Mails.
- **Offline** = nur eine Verbindungsanzeige (Abschnitt 8). Kein Offline-Lesen, keine Offline-Postausgänge.
- Was im Editor steht, lebt nur im Arbeitsspeicher. Gesichert wird ausschließlich über „Entwurf speichern“ (Server).
  Beim Verlassen mit ungespeichertem Inhalt: Bestätigungsdialog.
- Nichts aus Mails in Logs, Analytics, Fehlerberichte, URL oder Seitentitel (Titel nur „Posteingang (3)“, nie den Betreff).

## 1. Sprachen

Alle neuen Texte in `en.json`, `de.json`, `vi.json` (gleiche Schlüssel). **Du füllst Englisch und Deutsch vollständig**
(Deutsch: Sie-Form, sachlich, kurz); `vi.json` bekommt die Schlüssel mit leeren Werten (Übersetzung über `docs/lovable/i18n`).
`npm run i18n:check` grün. Texte müssen 40 % länger ins Layout passen (Vietnamesisch ist länger).
Neue Schlüsselgruppen: `webmail.*`, `compose.*`, `folders.*`, `search.*`, `filters.*`, `vacation.*`, `forwarding.*`,
`senders.*`, `quarantine.*`, `notify.*`, `shortcuts.*`. Für **jeden Fehlercode** aus `webmail.yaml` einen Text; unbekannte
Codes: allgemeiner Text plus Code klein in grau.
Datum/Uhrzeit mit `Intl` in der Sprache der Oberfläche und der Zeitzone der Organisation; „Heute 14:05“, „Gestern“, „12. Dez.“.
Abwesenheitsvorlagen kommen vom Server in en/de/vi (`GET /api/webmail/vacation/templates`) – die Sprache wählt der Benutzer
im Dialog (Standard = Sprache der Oberfläche).

## 2. Routen und Navigation

Neuer Hauptpunkt **„Mail“** (für alle mit `webmail.use`), ganz oben in der Navigation.

| Route | Inhalt |
|---|---|
| `/webmail` | weiter zum ersten Postfach, Ordner Posteingang |
| `/webmail/:mailboxId/:folderId` | Liste (+ Lesebereich je nach Breite) |
| `/webmail/:mailboxId/:folderId/:uid` | Mail geöffnet |
| `/webmail/:mailboxId/search?q=` | Suchergebnisse (q nur der Suchtext, nie Mailinhalte) |
| `/webmail/:mailboxId/settings/{filters,vacation,forwarding,senders,quarantine,spam}` | Postfach-Einstellungen |
| `/settings/webmail` | Versandrichtlinie, Etiketten (`webmail.admin`), Benachrichtigungen, Signatur je Postfach |

`folderId` ist die `folder_id` aus der API (base64url). Kein Ordnername im Klartext in der URL.

## 3. Aufbau je Bildschirmbreite

**Desktop (≥ 1200 px): drei Spalten**
1. Links (240 px, einklappbar auf Symbole): Postfach-Umschalter (Avatar + Adresse, Zähler ungelesen je Postfach aus
   `inbox_unseen`), „Verfassen“-Knopf, Ordnerbaum (Sonderordner zuerst mit festen Symbolen: Posteingang, Snoozed, Entwürfe,
   Gesendet, Archiv, Spam, Papierkorb; danach eigene Ordner alphabetisch, Unterordner eingerückt, aufklappbar), Etiketten mit Farbpunkt.
2. Mitte (360–480 px, verstellbar): Werkzeugleiste (Auswahl-Checkbox, Aktionen, Sortierung, Filter „Ungelesen“/„Markiert“,
   Unterhaltungen an/aus), Nachrichtenliste (virtualisiert).
3. Rechts: Lesebereich bzw. Editor (Verfassen öffnet zusätzlich als Fenster unten rechts, mehrere Entwürfe als Tabs, maximierbar).

**Tablet (768–1199 px): zwei Spalten** – Liste + Lesebereich; Ordnerbaum als ausziehbare Seitenleiste (Hamburger).

**Telefon (< 768 px): eine Spalte** – Liste → Mail → zurück; Ordner in einem Bottom-Sheet; „Verfassen“ als schwebender Knopf;
Wischen nach links = archivieren, nach rechts = gelesen/ungelesen (einstellbar, mit Rückgängig-Toast); Verfassen im Vollbild.

### 3.1 Nachrichtenliste
Zeile: Auswahl, Stern, Absender (fett wenn ungelesen; in „Gesendet“/„Entwürfe“ die Empfänger), Betreff + Textanfang (kein
Textanfang vom Server → nur Betreff), Etiketten-Chips, Büroklammer (`has_attachments` – Näherung, kann irren), Priorität „!“
bei `high`, Datum. Mit `threads=true`: Anzahl in der Unterhaltung, ungelesene hervorgehoben.
Blättern: unendliches Scrollen mit `next_cursor`. `409 cursor_expired` → Liste still neu laden, Auswahl verwerfen.
Mehrfachauswahl: Shift-Klick, Strg/Cmd-Klick, „alle auf dieser Seite“. Aktionen über
`POST …/folders/{folder_id}/actions` (höchstens 500 UIDs; größere Auswahl in Blöcken).

### 3.2 Lesebereich
- Kopf: Absender (Name + Adresse), An/Cc (eingeklappt), Datum, Etiketten, Aktionen (Antworten, Allen antworten, Weiterleiten,
  Archivieren, Löschen, Spam, Verschieben, Etikett, Stern, Snooze, Als ungelesen, Mehr: Original herunterladen (`/raw`),
  Drucken).
- Inhalt: `html` ausschließlich in `<iframe sandbox="allow-popups allow-popups-to-escape-sandbox" srcdoc=…>` **ohne**
  `allow-scripts` und `allow-same-origin`; Höhe über `ResizeObserver` auf das iframe-Element (nicht hineingreifen); Links öffnen
  in neuem Tab mit `rel="noopener noreferrer"`. Fehlt `html`, `text` als vorformatierten Text mit erkannten Links.
- **Bilder:** Ist `remote_images_blocked > 0`, Hinweisleiste „Bilder wurden zum Schutz Ihrer Privatsphäre blockiert“ mit
  „Bilder laden“ (lädt die Mail mit `load_images=true` neu, nur für diese Mail, nicht merken) und dem Hinweis „Der Absender sieht
  dann, dass und wann Sie die Mail geöffnet haben“. Die CSP der Seite erlaubt entfernte Bilder derzeit nicht – wenn nach
  „Bilder laden“ keine Bilder erscheinen, den Knopf ausblenden und `docs/api-wuensche.md` vermerken (Entscheidung offen).
- Anhänge: Kacheln mit Dateiname, Typ-Symbol, Größe; Klick = Download über
  `…/attachments/{part_id}` (Link mit `download`-Attribut, kein Vorschau-Rendering im eigenen Ursprung). Bilder-Vorschau nur
  als `blob:` aus dem heruntergeladenen Inhalt, nach dem Schließen `URL.revokeObjectURL`.
- `list_unsubscribe: true` → kleiner Hinweis „Newsletter“; `auto_submitted` → „Automatische Antwort“.
- Unterhaltung: `GET …/messages/{uid}/thread` → ältere Mails eingeklappt (Absender + Datum + Anfang), neueste offen.
- Öffnen markiert als gelesen (Standard des Servers). Einstellung „nicht automatisch als gelesen markieren“ → `mark_read=false`.

## 4. Verfassen (TipTap)

Editor: **TipTap** (StarterKit, Link, Underline, TextAlign, Placeholder, Image nur für eingefügte `data:`/`cid:`-Bilder aus
Signaturen, Table aus, keine HTML-Quellansicht). Werkzeugleiste: Fett, Kursiv, Unterstrichen, Liste, nummerierte Liste,
Zitat, Link, Ausrichtung, Formatierung entfernen. Einfügen aus Word/Web: Formatierung bereinigen (der Server bereinigt
zusätzlich).

- Felder: Von (Postfächer mit `my_rights.send`), An/Cc/Bcc mit Adress-Chips (Autovervollständigung aus `/api/contacts`,
  ungültige Adressen rot, externe Domains mit kleinem Hinweis „extern“), Betreff (keine Zeilenumbrüche), Text, Anhänge.
- **Antworten/Allen antworten/Weiterleiten:** `GET …/messages/{uid}/compose?mode=` liefert Empfänger, Betreff, `quote_html`.
  Zitat unter einem Trenner einfügen, Cursor darüber. Beim Senden `source { folder_id, uid, mode }` mitschicken.
  Weiterleiten: Auswahl „Inline“ (Standard), „Als Anhang (.eml)“ (`forward_as_attachment`), „Mit Originalanhängen“
  (`include_original_attachments`); Originalanhänge als nicht entfernbare Chips anzeigen (nur Info).
- **Entwurf öffnen:** `…/compose?mode=draft` aus dem Ordner Entwürfe; beim Senden `draft_uid` mitschicken.
- **Signatur:** beim Öffnen des Editors **einmal** einfügen (`signature` aus der Vorbelegung bzw. Standard des Postfachs aus
  `GET /api/webmail/mailboxes` → `default_signature_id`, Inhalte aus `/api/mailbox/signatures`), unter dem Text, über dem Zitat;
  Auswahlmenü zum Wechseln (ersetzt den Signaturblock). Der Server hängt **nie** selbst etwas an.
- **Anhänge:** Hochladen über `POST /api/attachments` (wie im Postfach-Modul), Fortschritt, Status „wird geprüft“ bis
  `scan_status = clean` (abfragen); `infected` → rot, entfernen erzwingen. Senden erst, wenn alle sauber sind
  (`409 attachment_scan_pending` sonst). Höchstens 20 Anhänge, Gesamt 25 MB.
- **Entwurf speichern:** manuell (Strg/Cmd+S) und automatisch alle 30 s bei Änderungen über `POST …/drafts`
  (`replace_uid` = letzte UID). Anzeige „Gespeichert 14:05“. **Nie lokal speichern.**
- **Optionen** (Menü am Senden-Knopf): Priorität (`options.priority`: niedrig/normal/hoch), „Später senden“ mit
  Schnellwahl (Morgen 8:00, Montag 8:00, eigenes Datum/Uhrzeit in der Zeitzone der Organisation) → `options.send_at`
  (1 min – 30 Tage).
- **Senden:** `POST …/send` mit Header `Idempotency-Key` (UUID je Entwurf, beim erneuten Versuch gleich). Antwort `202` mit
  `undo_until` → Toast „Gesendet · Rückgängig“ mit Countdown bis `undo_until`. Rückgängig = `POST /api/webmail/outbox/{id}/recall`
  → Editor wieder öffnen mit `draft` (Empfänger, Betreff, Text; Anhänge müssen neu hinzugefügt werden – Hinweis).
  `409 too_late` → „Die Mail wird bereits gesendet“.
- Geplante Mails: Ansicht „Geplant“ unter Postausgang (`GET /api/webmail/outbox?state=pending`, `scheduled: true`) mit
  „Versand abbrechen“ (gleicher Recall) und „Bearbeiten“ (Recall + Editor).
- Fehlgeschlagen: `GET /api/webmail/outbox?state=all` → Einträge `failed` mit verständlichem Text je `last_error`
  (`interrupted` = „Versand unterbrochen – bitte im Ordner Gesendet prüfen“, `revalidation_failed` = „Keine Berechtigung mehr“,
  `smtp_5xx` = „Vom Mailserver abgelehnt“). Badge am Postausgang bei Fehlern.
- Limits: `too_many_recipients`, `too_many_external_recipients` (mit Zahl), `limit_reached` (Stunde/Tag) mit Text „Für Rundschreiben
  an viele Empfänger nutzen Sie bitte Kampagnen“ und Link zu Kampagnen. **Massenversand gehört nie ins Webmail.**

## 5. Ordnen, Etiketten, Snooze, Suche

- Verschieben: Dialog mit Ordnerbaum + Suche; Ziehen & Ablegen von Mails auf Ordner (Desktop).
- Löschen = Papierkorb; im Papierkorb „Endgültig löschen“ mit Bestätigung (`permanent: true`). „Papierkorb leeren“ nicht
  anbieten (keine Server-Funktion).
- Spam / Kein Spam: Toast „Der Spamfilter lernt daraus“.
- Etiketten: Menü mit Häkchen je Etikett (`tag`/`untag`), „Etiketten verwalten“ nur mit `webmail.admin`.
- Snooze: Schnellwahl (Später heute 18:00, Morgen 8:00, Wochenende Sa 9:00, Nächste Woche Mo 8:00, eigenes Datum) →
  `action: snooze, until`. Ordner „Snoozed“ zeigt die Weckzeit (aus `GET …/snoozed`, Zuordnung über `snoozed_uid`) und
  „Jetzt aufwecken“ (`DELETE /api/webmail/snoozes/{id}`).
- Ordner anlegen/umbenennen/löschen über Kontextmenü (nur `my_rights.manage`); Sonderordner ohne diese Einträge;
  `folder_not_empty` → „Bitte zuerst leeren oder verschieben“.
- **Suche:** Suchfeld oben mit Operator-Hilfe (Dropdown beim Fokus): `from:` `to:` `subject:` `tag:` `after:YYYY-MM-DD`
  `before:YYYY-MM-DD` `has:attachment` `is:starred` `is:unread` – Text in „…“ für Leerzeichen. Erweiterte Suche als Formular
  (Felder aus `WebmailSearch`), das den gleichen Aufruf baut. „In allen Ordnern“ (ohne Papierkorb/Spam, Schalter zum Einbeziehen).
  `truncated: true` → „Es gibt mehr Treffer – bitte Suche eingrenzen“. Fehler `details.fields.q` je Grund übersetzen.

## 6. Einstellungen je Postfach

Alle Seiten zeigen oben den Abgleichstatus aus `sync`: `pending_infrastructure` „Wird angewendet, sobald der Mailserver verbunden
ist“, `pending` „Wird übernommen …“, `synced` „Aktiv seit …“, `error` „Konnte nicht übernommen werden (wird erneut versucht)“.
Bearbeiten nur mit `my_rights.manage`, sonst nur lesen.

- **Filter** (`/filters`): Liste der Regeln (Ziehen zum Sortieren, an/aus), Editor: Name, „alle/eine der Bedingungen“, Bedingungen
  (Feld: Von, An, Cc, Empfänger, Betreff, Kopfzeile + Name, Text; Vergleich: enthält, enthält nicht, ist, ist nicht; Wert), Aktionen
  (Verschieben in Ordner, Markieren, Etikett, Weiterleiten an – nur eigene Domains, Kopie behalten –, Als gelesen, Löschen,
  Weitere Regeln nicht anwenden). Speichern ersetzt die ganze Liste (`PUT`). „Skript ansehen“ für Fortgeschrittene (`GET …/sieve`,
  nur lesen, Monospace).
- **Abwesenheit** (`/vacation`): An/aus, Von/Bis (`starts`, `ends`, Datum), Betreff, Nachricht (`message`, einfacher Text),
  „Nur Absendern aus meiner Organisation antworten“ (`internal_only`), „Höchstens eine Antwort je Absender alle N Tage“ (`days`),
  Vorlage einfügen (Sprache wählen; `{end_date}` und `{contact}` vor dem Einfügen ersetzen). Aktive Abwesenheit → gelbes Band
  über der Liste „Abwesenheitsnotiz aktiv bis …“ mit „Ausschalten“.
- **Weiterleitung** (`/forwarding`): An/aus, Zieladresse (`target`), „Kopie im Postfach behalten“ (`keep_copy`).
  `target_status`: `confirmed` → aktiv; `pending_confirmation` → gelb „Das Ziel muss die Weiterleitung bestätigen. Die Bestätigung
  wird noch nicht unterstützt – die Weiterleitung ist bis dahin nicht aktiv.“ (`effective: false` immer ehrlich anzeigen).
  `external_forwarding_disabled` → „Ihre Organisation erlaubt keine Weiterleitung nach außen“. `mailbox_forward_active: true` →
  Hinweis „Zusätzlich ist eine Weiterleitung durch die Verwaltung eingerichtet“.
- **Absender** (`/senders`): zwei Listen (Gesperrt → Spam, Immer erlauben) mit Eingabe von Adressen oder `@domain`, Import
  aus der geöffneten Mail („Absender sperren“ im Lesebereich).
- **Quarantäne** (`/quarantine`): Tabelle Absender, Betreff, Punktzahl, Datum, Virus-Hinweis; „Freigeben“ (Bestätigung, bei
  `has_virus` gesperrt), „Löschen“. 503 → „Quarantäne nicht verfügbar“.
- **Spam-Schwellen** (`/spam`): zwei Regler (In Spam verschieben ab `low`, Ablehnen ab `high`, 1–50, `low < high`),
  „Standard verwenden“ zeigt `default: true`.

## 7. Organisation und eigene Einstellungen (`/settings/webmail`)

- **Versandrichtlinie** (`webmail.admin`, `GET/PUT /api/webmail/sending-policy`): Rückgängig-Zeit 5–30 s (`undo_seconds`),
  Empfänger je Mail, davon extern, je Postfach pro Stunde/Tag.
- **Etiketten** (`webmail.admin`): Name, Farbe (Palette mit 12 Farben, kontrastgeprüft), löschen mit Hinweis „Mails behalten das
  Etikett im Mailprogramm, es wird hier nicht mehr angezeigt“.
- **Benachrichtigungen** (`GET/PUT /api/webmail/notification-settings`): `new_mail`, `mentions`, `assignments`,
  `campaign_done`, `digest` (aus/täglich/wöchentlich).
- **Push** (`/push/config`): nur wenn `enabled`; „Benachrichtigungen auf diesem Gerät“ → Berechtigung anfragen (erst auf Klick),
  `pushManager.subscribe({ applicationServerKey: vapid_public_key })`, `POST /push/subscriptions`. Hinweis solange
  `sending: false`: „Push-Nachrichten werden in Kürze aktiviert“. Geräte-Liste (`endpoint_host`) mit Entfernen.
- **Signatur je Postfach:** Auswahl aus den Signaturen (`/api/mailbox/signatures`) → `PUT …/signature-default`.

## 8. Aktualisierung und Verbindungsstatus

- Solange die Mail-Seite sichtbar ist: alle `poll_after_seconds` (30 s) `GET /api/webmail/changes?since=<cursor>`; Cursor nur im
  Arbeitsspeicher. Änderungen → Ordnerzähler aktualisieren; betrifft es den offenen Ordner → `GET …/sync?uidvalidity=&modseq=`
  und den Sitzungs-Cache anpassen (Flags ändern, `vanished` entfernen, neue UIDs am Anfang nachladen). `reset: true` → Ordner neu
  laden. Seite unsichtbar (`visibilitychange`) → Abfrage pausieren.
- Neue Mail im Posteingang: dezenter Hinweis „1 neue Mail“ oben in der Liste (nicht automatisch springen), Zähler im Titel.
- **Verbindungsstatus:** `navigator.onLine` + fehlgeschlagene Abfragen → Band „Offline – Inhalte werden nach der Verbindung neu
  geladen“; Aktionen und Senden deaktiviert (nicht in eine Warteschlange legen). Zurück online → `changes` + offenen Ordner
  neu laden.

## 9. Zustände und Fehler

- `GET /api/webmail/status` → `mail_infrastructure_pending`: Leerzustand mit Erklärung „Ihr Mailserver wird gerade eingerichtet.
  Postfächer und Einstellungen sind gespeichert und werden aktiv, sobald die Verbindung steht.“ Keine leere Liste vortäuschen.
- Postfach `ready: false` → „Postfach wird eingerichtet“ (Status aus Strang Domains).
- `GET /api/webmail/mailboxes` leer → „Ihnen ist noch kein Postfach zugewiesen“ (+ Link zu Mail & Domains für Admins).
- 403 → „Keine Berechtigung für dieses Postfach“; 404 → „Nicht gefunden“; `mail_server_error` → „Der Mailserver antwortet
  nicht – bitte später erneut versuchen“ mit Wiederholen.
- Lade-Skelette statt Spinner; Fehlermeldungen nie mit Mailinhalten.

## 10. Tastenkürzel

Abschaltbar in den eigenen Einstellungen; Hilfe mit `?`. Nicht aktiv in Eingabefeldern/Editor (außer Strg/Cmd-Kombinationen).

| Taste | Aktion | Taste | Aktion |
|---|---|---|---|
| `c` | Verfassen | `r` / `a` / `f` | Antworten / Allen antworten / Weiterleiten |
| `j` / `k` | nächste / vorige Mail | `o` / `Enter` | öffnen |
| `u` | zurück zur Liste | `x` | auswählen |
| `e` | archivieren | `#` | löschen |
| `!` | Spam | `s` | Stern |
| `Shift+i` / `Shift+u` | gelesen / ungelesen | `l` | Etikett |
| `v` | verschieben | `b` | Snooze |
| `/` | Suche | `g i` / `g s` / `g d` / `g t` | gehe zu Posteingang / Gesendet / Entwürfe / Papierkorb |
| `Strg/Cmd+Enter` | senden | `Strg/Cmd+S` | Entwurf speichern |
| `Strg/Cmd+Shift+C` / `B` | Cc / Bcc einblenden | `Esc` | Editor minimieren / Dialog schließen |
| `z` | letzte Aktion rückgängig (solange Toast sichtbar) | `?` | Hilfe |

## 11. Barrierefreiheit und Qualität

- Liste als `role="grid"` mit Zeilenfokus, Screenreader-Text je Zeile („ungelesen, markiert, von …, Betreff …, 14:05“).
- Kontrast AA, Fokus sichtbar, alle Aktionen per Tastatur, Ziehen & Ablegen hat Menü-Alternative.
- Virtualisierte Liste (10 000 Einträge flüssig), Lesebereich lädt nur die geöffnete Mail.
- Tests (Vitest/Playwright mit Mock-Adapter): Rückgängig-Countdown und Recall, `too_late`, Offline-Band, keine Einträge in
  IndexedDB/localStorage/Cache Storage nach einer Sitzung (Test prüft das ausdrücklich), iframe ohne `allow-scripts`.

## 12. Nicht bauen

- Keine eigene Mailspeicherung, keine Offline-Mails, keine verschlüsselten lokalen Caches.
- Kein Bild-Proxy, keine eigene Vorschau für Office/PDF im eigenen Ursprung.
- Keine Serienmails/Massenversand im Webmail, keine Tracking-Pixel.
- Keine Passwörter für Postfächer (App-Passwörter bleiben im Bereich Mail & Domains).
