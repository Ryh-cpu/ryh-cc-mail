# RyhCC Mail – Auftrag CCM4: Kampagnen-Ausbau (Editor, Medien, A/B, dynamische Inhalte, Folgeversand, Umfragen, Präferenzcenter, Archiv, Berichte)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/campaigns_plus.yaml` (neuer Vertrag für dieses Modul, Präfix `CampaignsPlus`)
- falls noch nicht im Projekt: `api/fragments/campaigns.yaml`, `api/fragments/tracking.yaml`, `api/fragments/segments.yaml`

---

## 0. Worum es geht

Der Newsletter-Bereich wird zu einem vollständigen Kampagnenwerkzeug: visueller Baustein-Editor mit Medienbibliothek und
wiederverwendbaren Inhaltsblöcken, HTML-Import, dynamische Inhalte je Empfänger, A/B-Tests, Versand zur Ortszeit der
Empfänger, Folgeversand, Umfragen in der Mail, Präferenzcenter, öffentliches Archiv sowie Berichte (CSV, Druckfassung).

**Es gelten alle Regeln aus CCM1, Nachtrag 1, CCM2 und CCM3 unverändert**, besonders:
- **Nur Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code.
- Alle Aufrufe **relativ** (`/api/...`), `credentials: "same-origin"`, über den **einen** API-Client `src/lib/api.ts`.
  Jeder schreibende Aufruf (POST, PUT, PATCH, DELETE) schickt `X-CCM-Request: 1`.
- Typen aus dem Vertrag erzeugen (`openapi.yaml` **und** `fragments/campaigns_plus.yaml`). **Keine erfundenen Felder oder
  Endpunkte.** Fehlt etwas: Eintrag in `docs/api-wuensche.md`, nicht selbst bauen.
- Keine Beispieldaten. Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“.
- **HTML nie mit `dangerouslySetInnerHTML`.** Jede Vorschau (Editor, Import, Inhaltsblock, Archiv, Variante) in
  `<iframe sandbox="" srcdoc=...>` ohne `allow-*`. Das HTML kommt immer vom Server (bereinigt); die Oberfläche rendert
  Bausteine **nicht selbst zu Mail-HTML**, sondern ruft `POST /api/campaigns-plus/blocks/render` (Vorschau) bzw.
  `PUT /api/campaigns/{id}/blocks` (Speichern) auf.
- Sprachen **en, de, vi** für alle neuen Texte (Abschnitt 14). Layout für **Desktop (≥ 1024 px), Tablet (768–1023 px),
  Telefon (< 768 px)** – Details je Seite unten.
- Listen haben die Form `{ items, next_cursor }`: „Mehr laden“ bzw. unendliches Scrollen mit `cursor`.
- Doppelklicks verhindern: auslösende Knöpfe sind gesperrt, solange die Anfrage läuft (Spinner im Knopf).
  Start/Planen schicken einen `Idempotency-Key` (UUID, einmal je Dialog erzeugt, bei Wiederholung derselbe).
- Fehler `{ error, details? }` mit den bestehenden Meldungen; neue Codes in Abschnitt 13.

## 1. Schalter: `GET /api/campaigns-plus/features`

Einmal beim Öffnen des Newsletter-Bereichs laden (Query-Cache, staleTime 60 s, invalidieren bei Organisationswechsel und
nach Änderung der Messeinstellungen bzw. des Präferenzcenters).

- `ab_tests`, `polls`, `preference_center`, `archive`: false → zugehörige Bereiche **ausblenden** (nicht nur sperren).
- `ab_criteria`: erlaubte Gewinnkriterien (`manual` immer; `clicks` ab Messung `aggregate`; `opens` nur bei `per_recipient`).
  Nicht enthaltene Kriterien im Auswahlfeld deaktiviert mit Hinweis „Erfordert Öffnungs-/Klickmessung“ und Link zu den
  Messeinstellungen (nur mit Recht `org.settings`).
- `followup_audiences`: erlaubte Zielgruppen für Folgeversand (Servernamen: `all_received` = Bedingung `all`, `non_openers` = `not_opened`, `non_clickers` = `not_clicked`; die beiden letzten nur bei `per_recipient`; `segment` nur im Reiter „Folgeversand“).
- `media`: `{ used_bytes, count, max_file_bytes, types, storage_limit, storage_used_attachments }` für die Kontingentanzeige der Medienbibliothek (`storage_limit` null = unbegrenzt).

Rechte aus `/api/me` (`permissions`): `campaigns.write` (bearbeiten), `campaigns.send` (starten, planen, scharf schalten,
A/B-Gewinner), `media.write` (hochladen/löschen), `org.settings` (Präferenzcenter, Archiv-Einleitung). Ohne Recht: Knöpfe
ausblenden, Ansichten nur lesend.

## 2. Kampagnenliste

Quelle: `GET /api/campaigns-plus/campaigns` (`items`, `next_cursor`). Spalten: **Name**, **Status** (Badge),
**Empfänger** (`recipients`, „–“ wenn null), **Öffnungsrate** (`open_rate` 0..1 als Prozent mit einer Nachkommastelle;
`null` → „–“ mit Tooltip „Erst ab 5 erreichten Empfängern und mit empfängerbezogener Messung“), Zeitpunkt
(geplant/gestartet/aktualisiert). Zusätzlich: Badge **A/B** wenn `ab_state` gesetzt (Tooltip = Zustand), Badge
**Folgeversand** wenn `followup_of` gesetzt (Link zur Ausgangskampagne).

- Desktop: Tabelle. Tablet: Tabelle ohne Zeitspalte. Telefon: Karten (Name, Status, darunter „Empfänger · Öffnungsrate“).
- Filter Status (Mehrfachauswahl) und Suche `q` (300 ms Verzögerung).
- Zeilenmenü: Öffnen, **Duplizieren** (`POST /api/campaigns/{id}/duplicate-plus` → zur neuen Kampagne; Toast „Kopie
  angelegt (mit Varianten, Umfragen, Bausteinen)“), Bericht.

## 3. Visueller Editor (bestehende Drag-and-Drop-Bibliothek)

Den vorhandenen Editor und seine Drag-and-Drop-Bibliothek **weiterverwenden** (keine neue Bibliothek). Er erzeugt
`blocks[]` der Typen `heading, text, image, button, greeting, divider, spacer, columns, quote, event, social, footer` mit
`align` (`left|center`) und `tone` (`plain|soft|brand`). Felder je Typ: siehe Schema `CampaignsPlusBlock`.

- **Laden:** `GET /api/campaigns/{id}/blocks` → `blocks` (Standard) bzw. `locale_blocks[locale]` je Sprachfassung.
  Leer → Editor leer mit Vorlage „Begrüßung + Text + Footer“.
- **Vorschau** (rechte Spalte, 600 px Rahmen, Umschalter Desktop/Telefon 375 px): nach jeder Änderung (500 ms Verzögerung)
  `POST /api/campaigns-plus/blocks/render { blocks }` → `html` im sandboxed iframe. Platzhalter bleiben in der
  Vorschau sichtbar (`{{first_name}}` usw.); „Mit Empfänger ansehen“ nutzt `POST /api/campaigns/{id}/preview-plus`.
- **Speichern:** `PUT /api/campaigns/{id}/blocks { version, blocks, locale? }`. Antwort enthält neue `version`
  (für weitere Speicherungen und PATCH der Kampagne übernehmen). 409 `version_conflict` → Dialog „Kampagne wurde
  inzwischen geändert – neu laden?“.
- **Fehler 422** `details.fields` hat Pfade wie `blocks.3.src` oder `blocks.2.columns.1.blocks.0.href` → betroffenen
  Baustein rot umranden, Feld markieren, Meldung aus Abschnitt 13 (`https_required`, `url_invalid`, `too_long`,
  `invalid`, `not_found`).
- **Bilder nur https**: Eingabefeld akzeptiert nur `https://…`; Knopf „Aus Medienbibliothek“ (Abschnitt 4) setzt `src`
  und `alt`. Kein Hochladen in den Baustein selbst, immer über die Bibliothek.
- **Footer-Baustein**: Freitext. Hinweis im Baustein (nicht entfernbar, grau): „Abmeldelink und Impressum fügt der Server
  bei jeder Mail automatisch an.“ Der Footer-Baustein kann gelöscht werden, der Pflicht-Footer nicht.
- **Zielgruppe je Baustein** (Menü „Nur zeigen für …“): Gruppe (`GET /api/groups`) oder Segment (`GET /api/segments`)
  → `audience: { group_id }` bzw. `{ segment_id }`. Baustein zeigt Badge „Nur: VIP“. Nicht in `columns` erlaubt (dort
  Menüpunkt ausblenden). Hinweis: „Wird beim Versand je Empfänger geprüft.“
- **Platzhalter-Menü** im Text: `{{salutation}}`, `{{first_name}}`, `{{last_name}}`, `{{org_name}}`, `{{email}}`,
  `{{custom.<feld>}}` (Felder aus `GET /api/campaigns-plus/dynamic/fields`).
- **Inhaltsblöcke einfügen** (Seitenleiste „Meine Blöcke“, Abschnitt 5): fügt einen `text`-Baustein mit dem gerenderten
  `html` des Blocks ein (`POST /api/content-blocks/{id}/render`).
- **HTML importieren** (Menü des Editors): Abschnitt 6.
- Layout: Desktop drei Spalten (Bausteinpalette | Arbeitsfläche | Vorschau). Tablet: Palette als einklappbare Leiste,
  Vorschau als Tab neben „Bearbeiten“. Telefon: nur Bearbeiten in einer Spalte (Bausteine per „+ Baustein“-Liste statt
  Ziehen; Reihenfolge mit Pfeilen hoch/runter), Vorschau als Vollbild-Tab.

## 4. Medienbibliothek

Eigene Seite „Medien“ (Navigationspunkt unter Newsletter) und als Dialog aus dem Editor.

- Raster mit Vorschaubildern (`url` direkt als `<img>`, `loading="lazy"`), Name, Größe, Abmessungen. Suche `q`,
  Filter Typ. `GET /api/media` (`items`, `next_cursor`).
- **Hochladen** (Knopf + Ziehen in die Fläche): `POST /api/media` als `multipart/form-data` (`file`, optional `alt`).
  Vorab im Browser prüfen: Typ png/jpeg/gif/webp, höchstens 2 MB (sonst Meldung, kein Upload). Antwort 200 mit
  `duplicate: true` → Toast „Bild war schon vorhanden“. 413/415/429 → Meldungen aus Abschnitt 13.
- Kontingentbalken `used_bytes / storage_limit` (aus `features.media`; ohne Limit nur „x MB belegt“).
- Detail-Seitenleiste: großes Bild, **Alt-Text** bearbeiten (`PATCH /api/media/{id} { alt }`), URL kopieren,
  **Verwendung** (`usage`: Kampagnen, Vorlagen, Blöcke). **Löschen** nur wenn unbenutzt; 409 `media_in_use` →
  „Wird noch verwendet in …“.
- Im Editor-Dialog: Klick auf Bild → übernimmt `url` und `alt`.
- Layout: Desktop 5–6 Spalten + Seitenleiste; Tablet 3–4 Spalten, Detail als Schublade; Telefon 2 Spalten, Detail als Vollbild.

## 5. Inhaltsblöcke (wiederverwendbar)

Seite „Inhaltsblöcke“: Liste (`GET /api/content-blocks?kind&q`), Arten `header, footer, cta, text, image, social, divider`.
Bearbeiten: Name, Art, HTML (Code-Feld mit Vorschau rechts), **Variablen** als Tabelle Name → Standardwert. Variablen im
HTML als `[[name]]`. Vorschau über `POST /api/content-blocks/{id}/render { values }` (Werte aus einem Testformular).
422 `undeclared` → „Variable nicht angelegt: …“. PATCH braucht `version`.

## 6. HTML-Import

Dialog „HTML importieren“: Datei (.html, höchstens 500 KB) oder Einfügen. Erst `POST /api/campaigns-plus/import-html/check`
→ Vorschau (iframe) + **Warnungen** als Liste (Texte in Abschnitt 14, Schlüssel `cplus.import.warn.*`) + Liste
**externer Bilder** („Diese Bilder werden von fremden Servern geladen – besser in die Medienbibliothek hochladen“).
Dann **Übernehmen** → `POST /api/campaigns/{id}/import-html { html, version, locale? }`. Hinweis: Importiertes HTML ersetzt
den Inhalt; der Baustein-Editor zeigt danach „Inhalt aus HTML-Import – Bearbeitung im Code-Modus“ (Bausteine bleiben
gespeichert, werden aber erst beim nächsten Speichern im Editor wieder in den Inhalt gerendert).

## 7. Dynamische Inhalte

Im Editor (Text-Baustein, Code-Modus, Betreff) Knopf **„Bedingung“**: Assistent mit Feld (`locale`, `relationship`,
`tags`, `group`, `segment`, `custom.<key>`), Operator (`=`, `!=`, `~` enthält; „ist gesetzt“/„ist leer“), Wert(en)
(Komma = oder). Fügt `{{#if feld=wert}} … {{else}} … {{/if}}` ein. Höchstens 3 Ebenen.

- Live-Prüfung: `POST /api/campaigns-plus/dynamic/check { subject, preheader, body_html, sample }` → `valid`, `errors`,
  `rendered`. Fehler unter dem Feld (Abschnitt 13, `cplus.dyn.*`).
- Vorschau „Als Empfänger ansehen“: Auswahl Empfänger 1…n bzw. Kontakt → `POST /api/campaigns/{id}/preview-plus`.
- Hilfetext: „Bedingungen werden für jeden Empfänger beim Versand ausgewertet. Werte aus Kontaktdaten werden nie als
  Code ausgeführt.“

## 8. A/B-Test

Reiter „A/B-Test“ in der Kampagne (nur wenn `features.ab_tests`).

- Einrichten (`PUT /api/campaigns/{id}/ab`): 2–4 Varianten (A–D), je Variante optional Betreff, Vorschauzeile, Inhalt
  (leer = wie Hauptkampagne; Inhalt über den Editor „Variante bearbeiten“). **Testanteil** Schieberegler 5–50 %,
  **Kriterium** (Klicks/Öffnungen/Von Hand, siehe `ab_criteria`), **Wartezeit** 1–168 Stunden.
- Prüfen: `POST /ab/check` → „12 Empfänger: 6 im Test (3 je Variante), 6 erhalten den Gewinner“ + `blockers`.
- Starten (`campaigns.send`): Bestätigungsdialog mit Zahlen; `POST /ab/start` mit `Idempotency-Key` und
  `confirm {version, recipient_count}`. Der normale Knopf „Senden/Planen“ ist bei eingerichtetem A/B-Test **ausgeblendet**
  (Server antwortet sonst 409), stattdessen „A/B-Test starten“.
- Laufend: Zustand (`testing` „Test läuft – Entscheidung um …“, `awaiting_choice` „Bitte Gewinner wählen“,
  `winner_pending` „Rest wird versendet“ + ggf. `next_try_at` „wartet auf Tageskontingent bis …“, `done`, `cancelled`,
  `failed` mit `last_error`). Ergebnis-Tabelle je Variante (`results`): versandt, zugestellt, menschliche Klicks,
  eindeutige Klicks, eindeutige Öffnungen. Gruppen < 5 zeigen „–“. Gewinner-Badge.
- Von Hand: Knopf **„Als Gewinner wählen“** je Variante (`POST /ab/winner`).
- Desktop: Varianten nebeneinander; Tablet: 2 je Zeile; Telefon: untereinander als Karten.

## 9. Planen: Zeitpunkt, Ortszeit der Empfänger, Folgeversand

Planen-Dialog in der Form `POST /api/campaigns/{id}/schedule-plus` (Idempotency-Key):
`{ send_at, recipient_timezone, follow_up: { days, condition, subject } | null, confirm }`.

- **Zeitpunkt** (Datum/Uhrzeit in Zeitzone der Organisation, als ISO mit Offset senden).
- Schalter **„Zur Ortszeit der Empfänger senden“** (`recipient_timezone`): Erklärung „Jeder Empfänger erhält die Mail
  um diese Uhrzeit in seiner Zeitzone (sonst Zeitzone der Organisation). Höchstens 30 Tage im Voraus; das
  Tageskontingent wird heute reserviert.“ Vorschau „Versandzeitpunkte“ über
  `POST /api/campaigns/{id}/local-time/preview { local_time }` als Liste Zeitzone → Uhrzeit (UTC/Org) → Empfänger.
- **Folgeversand** (aufklappbar): nach `days` Tagen an `condition` = Nicht geöffnet / Nicht geklickt / Alle
  (deaktivierte Optionen gemäß `features.followup_audiences`), eigener Betreff. Hinweis: „Die Folgekampagne wird als
  Kopie angelegt und kann bis zum Versand bearbeitet werden.“ Antwort `created_follow_up` → Link „Folgekampagne bearbeiten“.
- Kontakt-Detailseite: Feld **Zeitzone** (Auswahl IANA, Suche) → `PUT /api/contacts/{id}/timezone`.
- Folgekampagnen verwalten (Reiter „Folgeversand“): `GET /api/campaigns/{id}/followups`; je Eintrag Zielgruppe, Tage,
  Zustand, `due_at`, Schätzung; Aktionen Scharf schalten / Zurück auf Entwurf (`/followup/arm`, `/followup/disarm`).
- Telefon: Dialog als Vollbild-Seite, Abschnitte untereinander.

## 10. Umfragen (Umfrage-Baustein)

Im Editor Seitenleiste „Umfrage“ (nur wenn `features.polls`): Frage + 2–6 Antworten → `POST /api/campaigns/{id}/polls`.
Die Antwort enthält `snippet_html`: als `text`-Baustein mit `html` einfügen (bereinigt, nur Links). Liste der Umfragen
mit „im Inhalt“ (`in_content`) – fehlt der Baustein, Warnung „Umfrage ist nicht im Inhalt“.
Ergebnisse (`GET /api/polls/{id}/results`): Balken je Antwort mit Anzahl und Anteil, „davon empfängerbezogen / anonym“.
Hinweis: „Antworten zählen erst nach Klick auf ‚Antwort senden‘ auf der Umfrageseite – Link-Scanner zählen nicht.“
Schließen/Öffnen per `PATCH { status }`.

## 11. Präferenzcenter (Einstellungen)

Einstellungsseite „Präferenzcenter“ (Recht `org.settings`, nur wenn `features.preference_center`):
- Schalter **Aktiv**, „Pause erlauben (30/90 Tage)“, „Sprachwahl erlauben“, Einleitung je Sprache (en/de/vi, je ≤ 1000
  Zeichen) → `PUT /api/preference-center/settings`.
- **Themen**: Liste der Kontaktgruppen (`GET /api/preference-center/topics`) mit Schalter „öffentlich als Thema“ und
  Bezeichnung/Beschreibung je Sprache → `PUT /api/preference-center/topics/{group_id}`.
- Hinweis: „Präferenzen sind keine Einwilligung. Abmelden im Präferenzcenter wirkt wie der Abmeldelink.“
- Die öffentliche Seite `/pc/...` rendert der Server; die Oberfläche baut sie **nicht** nach.

## 12. Archiv und Berichte

- Reiter „Archiv“ in versandten Kampagnen (nur wenn `features.archive`): Schalter **Im Archiv veröffentlichen**, Slug
  (Kleinbuchstaben, Ziffern, Bindestrich) → `PUT /api/campaigns/{id}/archive`. Anzeige der URL (`url`) mit Kopieren;
  `visible: false` → „Erscheint nach dem Versand“. 409 → „Adresse bereits vergeben“.
- **Bericht** (`GET /api/campaigns/{id}/report`): Kacheln Zustellung (versandt, zugestellt, Bounces, Beschwerden,
  Abmeldungen), Interaktion (wenn Messung; Gruppen < 5 „–“), A/B-Ergebnis, Umfragen, Folgeversand.
  Knöpfe **CSV herunterladen** (`/report.csv`, als Datei-Link) und **Drucken** (öffnet `/report.html` in neuem Tab;
  die Seite hat eigenes Druck-Layout – nicht in der App nachbauen).
- Layout: Desktop Kachelraster 4 Spalten, Tablet 2, Telefon 1.

## 13. Fehlercodes (neu)

| Code / Feld | Meldung |
|---|---|
| `feature_disabled` (403, `details.feature`) | „Diese Funktion ist in Ihrem Tarif nicht enthalten.“ |
| `media_in_use` (409) | „Das Bild wird noch verwendet.“ |
| `file_too_large` (413) | „Datei zu groß (höchstens 2 MB bzw. 500 KB für HTML).“ |
| `file_type_not_allowed` (415) | „Nur PNG, JPEG, GIF oder WebP.“ |
| `limit_reached` (429) | „Speicher- bzw. Versandkontingent erreicht.“ |
| `https_required` | „Nur https-Adressen sind erlaubt.“ |
| `url_invalid` | „Ungültige Adresse.“ |
| `dynamic_content_invalid`, `unclosed_if`, `unexpected_else`, `unexpected_endif`, `nesting_too_deep`, `condition_invalid`, `value_invalid`, `syntax_invalid` | „Bedingung fehlerhaft: …“ |
| `criterion_requires_per_recipient_tracking` | „Dieses Kriterium braucht empfängerbezogene Messung.“ |
| `details.fields.local_time = out_of_range` | „Zeitpunkt muss in der Zukunft und höchstens 30 Tage entfernt liegen.“ |
| `send_blocked` | bestehende Blocker-Liste anzeigen |

## 14. Texte (en / de / vi)

Neue Schlüssel unter `cplus.*` in `src/i18n/{en,de,vi}.json` anlegen, mindestens:

| Schlüssel | en | de | vi |
|---|---|---|---|
| cplus.editor.title | Visual editor | Visueller Editor | Trình soạn thảo trực quan |
| cplus.editor.footerNote | Unsubscribe link and legal footer are added automatically. | Abmeldelink und Impressum werden automatisch angefügt. | Liên kết hủy đăng ký và thông tin pháp lý được tự động thêm. |
| cplus.editor.audience | Only show for … | Nur zeigen für … | Chỉ hiển thị cho … |
| cplus.media.title | Media library | Medienbibliothek | Thư viện ảnh |
| cplus.media.upload | Upload image | Bild hochladen | Tải ảnh lên |
| cplus.media.inUse | This image is still in use. | Das Bild wird noch verwendet. | Ảnh này vẫn đang được sử dụng. |
| cplus.blocks.title | Content blocks | Inhaltsblöcke | Khối nội dung |
| cplus.import.title | Import HTML | HTML importieren | Nhập HTML |
| cplus.import.warn.scripts_removed | Scripts were removed. | Skripte wurden entfernt. | Đã xóa mã script. |
| cplus.import.warn.external_images | External images are loaded from other servers. | Externe Bilder werden von fremden Servern geladen. | Ảnh bên ngoài được tải từ máy chủ khác. |
| cplus.import.warn.insecure_images_removed | Non-https images were removed. | Bilder ohne https wurden entfernt. | Đã xóa ảnh không dùng https. |
| cplus.dyn.insert | Insert condition | Bedingung einfügen | Chèn điều kiện |
| cplus.ab.title | A/B test | A/B-Test | Thử nghiệm A/B |
| cplus.ab.start | Start A/B test | A/B-Test starten | Bắt đầu thử nghiệm A/B |
| cplus.ab.pickWinner | Choose as winner | Als Gewinner wählen | Chọn làm phương án thắng |
| cplus.schedule.recipientTz | Send at recipients' local time | Zur Ortszeit der Empfänger senden | Gửi theo giờ địa phương của người nhận |
| cplus.followup.title | Follow-up | Folgeversand | Gửi tiếp theo |
| cplus.followup.not_opened | Did not open | Nicht geöffnet | Chưa mở |
| cplus.followup.not_clicked | Did not click | Nicht geklickt | Chưa nhấp |
| cplus.followup.all | Everyone who received it | Alle Empfänger | Tất cả người đã nhận |
| cplus.poll.title | Poll | Umfrage | Khảo sát |
| cplus.pc.title | Preference center | Präferenzcenter | Trung tâm tùy chọn |
| cplus.pc.notConsent | Preferences are not consent. | Präferenzen sind keine Einwilligung. | Tùy chọn không phải là sự đồng ý. |
| cplus.archive.publish | Publish in archive | Im Archiv veröffentlichen | Đăng lên kho lưu trữ |
| cplus.report.csv | Download CSV | CSV herunterladen | Tải CSV |
| cplus.report.print | Print | Drucken | In |
| cplus.list.openRateNA | From 5 reached recipients with per-recipient tracking | Erst ab 5 erreichten Empfängern mit empfängerbezogener Messung | Chỉ từ 5 người nhận với theo dõi theo từng người nhận |

Weitere Texte (Tooltips, Leerzustände, Fehlermeldungen aus Abschnitt 13) in allen drei Sprachen ergänzen.

## 15. Abnahme

- Keine Mail-HTML-Erzeugung im Browser; alle Vorschauen sandboxed.
- Ohne Schalter/Recht sind die Bereiche nicht sichtbar.
- Telefon: Editor, Medien, A/B, Planen, Bericht bedienbar ohne horizontales Scrollen.
- Keine erfundenen Felder; Abweichungen in `docs/api-wuensche.md`.
