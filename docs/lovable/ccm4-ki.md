# RyhCC Mail – Auftrag CCM4: KI-Assistent (optional, standardmäßig aus)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/ai.yaml` (neuer Vertrag für dieses Modul)
- falls noch nicht im Projekt: `api/fragments/mailbox.yaml` und `api/fragments/campaigns.yaml` (Composer, Unterhaltung, Newsletter, Suche)

---

## 0. Worum es geht

Optionale KI-Hilfen beim Schreiben und Lesen: Text aus Stichpunkten, Verbessern, Übersetzen, Betreffvorschläge,
Antwortvorschlag, Zusammenfassung einer Unterhaltung, Newsletter-Entwurf und Suche in natürlicher Sprache.

**Leitlinie für die gesamte Oberfläche: Die KI macht nur Vorschläge.** Nichts wird automatisch gesendet, gespeichert oder
ersetzt. Jeder Vorschlag erscheint in einer klar markierten Vorschau mit dem Hinweis „Vorschlag – vor dem Senden prüfen“
und wird erst durch einen Klick des Benutzers in den Editor übernommen.

**Es gelten alle Regeln aus CCM1, Nachtrag 1 und CCM2 unverändert**, besonders:
- **Nur Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code,
  **keine KI-Schlüssel und keine direkten Aufrufe an KI-Anbieter** (kein OpenAI/Anthropic-SDK, kein Lovable AI). Alle KI-Aufrufe
  laufen ausschließlich über `/api/ai/*`.
- Alle Aufrufe **relativ** (`/api/...`), `credentials: "same-origin"`, über den **einen** API-Client `src/lib/api.ts`.
  Jeder schreibende Aufruf (POST, PUT) schickt `X-CCM-Request: 1`.
- Typen aus dem Vertrag erzeugen (`openapi.yaml` **und** `fragments/ai.yaml`). Keine erfundenen Felder oder Endpunkte.
  Fehlt etwas: `docs/api-wuensche.md`.
- Keine Beispieldaten. Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“.
- Vorschläge mit HTML (`body_html`, `blocks[].html`) sind serverseitig bereinigt, werden aber **nur über den Editor**
  übernommen (dessen Import-Funktion), nie mit `dangerouslySetInnerHTML`. In der Vorschau: `<iframe sandbox="" srcdoc=...>`
  ohne `allow-*` wie bei Mail-Vorschauen. Listen/Betreff/Zusammenfassung sind reiner Text → als Text rendern.
- Sprachen **en, de, vi** für alle neuen Texte (Abschnitt 10). Layout für **Desktop, Tablet, Telefon**.
- Doppelklicks verhindern: Knöpfe, die eine KI-Anfrage auslösen, sind gesperrt, solange die Anfrage läuft (Spinner im Knopf).
  Anfragen dauern bis zu 30 s: Fortschrittsanzeige „KI schreibt …“ und Knopf **Abbrechen** (AbortController; der Server
  zählt den Aufruf trotzdem).

## 1. Funktionsschalter: `GET /api/ai/features`

Einmal nach `/api/me` laden, im Query-Cache halten (staleTime 60 s), bei Organisationswechsel und nach Änderung der
Einstellungen invalidieren.

- **404** → KI ist auf dem Server abgeschaltet. **Alles zu KI komplett ausblenden** (kein Menüpunkt, keine Knöpfe, keine Hinweise).
- Sonst: `enabled`, `reason` (gesamt) und `features.{name}.enabled/reason` je Funktion:
  `compose`, `reply`, `improve`, `translate`, `summarise`, `subject_suggestions`, `newsletter_draft`, `search_assist`.

Darstellung je `reason` (für Gesamt- und Funktionsgrund gleich):

| reason | Anzeige |
|---|---|
| `forbidden` | KI-Elemente ausblenden (Rolle viewer) |
| `ai_not_in_plan` | KI-Knöpfe ausgeblendet; in Einstellungen → KI ruhiger Hinweis „Nicht in Ihrem Tarif enthalten.“ |
| `ai_disabled` | Knöpfe **sichtbar, aber deaktiviert** mit Tooltip „KI ist für Ihre Organisation ausgeschaltet.“; Inhaber zusätzlich Link „Einstellungen öffnen“ |
| `ai_confirmation_required` | wie oben, Text „Die Bestätigung zur KI-Datenverarbeitung muss (erneut) erteilt werden.“; Inhaber: Link zur Bestätigung |
| `ai_feature_not_allowed` | diese Funktion ausblenden |
| `ai_mail_content_not_allowed` | Knopf deaktiviert, Tooltip „Ihre Organisation erlaubt der KI keinen Zugriff auf Mail-Inhalte.“ |
| `not_available_yet` | Knopf ausblenden (Posteingang nicht aktiv) |
| `ai_provider_unavailable` | Knopf deaktiviert, „KI ist vorübergehend nicht verfügbar.“ |
| `ai_quota_exceeded` | Knopf deaktiviert, „Das KI-Kontingent für diesen Monat ist aufgebraucht.“ |

**Rechte** in `me.permissions`: `ai.use` (owner, admin, sender) und `ai.settings` (nur owner). Sichtbarkeit danach; der Server prüft trotzdem.

## 2. Einstellungen → „KI-Assistent“ (nur mit `ai.settings`)

Neuer Punkt in den Organisationseinstellungen. Daten: `GET /api/ai/settings`, `GET /api/ai/data-processing`, `GET /api/ai/usage`.
Speichern: `PUT /api/ai/settings` (nur geänderte Felder).

Aufbau (eine Seite, auf Telefon einspaltig, Abschnitte als Karten):

1. **Status-Kopf:** Schalter „KI-Assistent für die Organisation aktivieren“ (`enabled`). Darunter Kurzstatus:
   „Aus“ / „An – bestätigt am {data_processing_confirmed_at} (Version {dpa_version})“.
   Ist `plan_allows_ai = false`: Schalter deaktiviert, Hinweis „Nicht in Ihrem Tarif enthalten.“
2. **Bestätigung (Pflicht beim Einschalten):** Wird der Schalter eingeschaltet und `dpa_confirmed = false`, öffnet sich ein
   **Dialog** (auf Telefon Vollbild-Blatt) mit:
   - Überschrift „KI-Datenverarbeitung bestätigen“
   - Klartext-Punkte aus `/api/ai/data-processing`: Anbieter (`subprocessor`), Verarbeitungsregion (`processing_region`),
     „Keine Speicherung der Inhalte durch RyhCC Mail“ (`retention: none`), „Keine Verwendung zum Training“
     (`training_on_customer_data: false`), „Daten werden nur gesendet, wenn ein Benutzer eine KI-Funktion auslöst“,
     „E-Mail-Adressen, Telefonnummern und Kontonummern werden vorher ersetzt (wenn aktiviert)“.
   - Link „Vollständigen Text lesen“ → `document_url` (neuer Tab).
   - Pflicht-Checkbox „Ich habe die Vereinbarung zur KI-Datenverarbeitung (Version {version}) gelesen und stimme ihr im Namen
     meiner Organisation zu.“
   - Knöpfe „Abbrechen“ (Schalter zurück) und „Bestätigen und aktivieren“ (erst mit Checkbox aktiv) →
     `PUT {enabled: true, confirm_data_processing: {accepted: true, version}}`.
   - 409 `ai_dpa_version_mismatch` → Daten neu laden, Dialog mit neuer Version erneut zeigen.
3. **Funktionen:** Checkbox-Liste (`allowed_features`) mit je einer Zeile Erklärung; Funktionen mit Mail-Inhalt
   (`reply`, `summarise`, Übersetzen empfangener Mails) mit Symbol „Briefumschlag“ markieren. Schnellwahl „Alle“ / „Keine“.
4. **Datenschutz:**
   - Schalter „Personenbezogene Daten vor dem Senden ersetzen“ (`redact_pii`, Standard an). Beim Ausschalten Bestätigungsdialog:
     „E-Mail-Adressen, Telefonnummern und Kontonummern werden dann unverändert an den KI-Anbieter übermittelt.“
   - Schalter „KI darf vorhandene E-Mails lesen (Antwortvorschläge, Zusammenfassungen, Übersetzen empfangener Mails)“
     (`allow_mail_content`, Standard aus). Beim Einschalten Bestätigungsdialog: „Inhalte der ausgewählten Unterhaltung werden
     an den KI-Anbieter gesendet, wenn ein Benutzer die Funktion auslöst. Es gibt keine automatische Verarbeitung.“
5. **Modell:** Auswahl „Standard“ (`null`) / `claude-sonnet-5-5` „Ausgewogen“ / `claude-opus-5-5` „Höchste Qualität (langsamer)“ /
   `claude-haiku-5-5` „Schnell“.
6. **Verbrauch:** Fortschrittsbalken `used_tokens / limit_tokens` („{used} von {limit} Token in {month}“) und Tabelle je Funktion
   (Aufrufe, Token). Keine Kosten anzeigen.
7. Fußzeile: „Alle KI-Aufrufe werden im Protokoll der Organisation vermerkt (ohne Inhalte).“

Fehler: 403 → Hinweis „Nur Inhaber können das ändern.“; 422 → Feldfehler.

## 3. Composer: KI-Panel (Postfach-Composer und Newsletter-Editor)

Knopf **„✦ KI“** in der Werkzeugleiste des Composers (nur wenn mind. eine der Funktionen `compose`, `improve`, `translate`,
`subject_suggestions` sichtbar ist). Öffnet auf **Desktop** ein Seitenpanel rechts (360 px), auf **Tablet** ein überlagerndes
Panel, auf **Telefon** ein Bottom-Sheet (90 % Höhe). Panel mit Reitern (nur erlaubte Funktionen):

- **Schreiben** (`POST /api/ai/compose`): Textfeld „Stichpunkte oder Anweisung“ (mehrzeilig, Zähler bis `max_input_chars`),
  Ton (`neutral`, `friendly`, `formal`, `concise`, `warm`, `persuasive`), Länge (`short`, `medium`, `long`),
  Sprache (Standard: Sprache der Oberfläche; Liste aus `features.locales`). Knopf „Entwurf erstellen“.
- **Verbessern** (`POST /api/ai/improve`): nimmt den aktuellen Editorinhalt (`text` = HTML des Editors) + optional Anweisung und Ton.
  Ergebnis zeigt zusätzlich `changes` als Liste „Was geändert wurde“. Ist der Editor leer: Knopf deaktiviert.
- **Übersetzen** (`POST /api/ai/translate`): Zielsprache (Pflicht), nimmt Betreff + Editorinhalt.
- **Betreff** (`POST /api/ai/subject-suggestions`): nimmt den Editorinhalt; zeigt 3–5 Vorschläge als klickbare Chips
  („Übernehmen“ setzt den Betreff; der alte Betreff bleibt per Rückgängig erreichbar).

**Ergebniskarte** (für alle Reiter gleich):
- Rahmen in Akzentfarbe mit Kopfzeile „✦ KI-Vorschlag – vor dem Senden prüfen“ (immer sichtbar, nicht wegklickbar).
- Vorschau des Vorschlags (Betreff als Text, Text im sandboxed iframe).
- Wenn `redactions > 0`: kleiner Hinweis „{n} persönliche Angaben wurden vor dem Senden an die KI ersetzt und hier wieder eingesetzt.“
- Knöpfe: **„Einfügen“** (an der Cursorposition), **„Ersetzen“** (ganzer Editorinhalt; mit Rückgängig-Toast 10 s),
  „Neu erzeugen“, „Verwerfen“. Bei `compose`/`translate` zusätzlich Checkbox „Betreff übernehmen“ (an, wenn Betreff leer ist).
- Nach dem Übernehmen bleibt der Text normal bearbeitbar; der Versand läuft wie immer über die bestehenden Prüfungen.
  **Nie automatisch senden oder speichern**; der Entwurf wird erst mit der normalen Speicherlogik des Composers gespeichert.
- Platzhalter wie `{{first_name}}` im Vorschlag unverändert lassen (bestehende Platzhalter-Anzeige des Editors).

## 4. Unterhaltung: Antwortvorschlag und Zusammenfassung

In der Unterhaltungsansicht (Postfach), Kopfbereich:

- Knopf **„✦ Zusammenfassen“** (`features.summarise`): `POST /api/ai/summarise {conversation_id}`. Ergebnis als ausklappbare
  Karte über dem Verlauf: „Zusammenfassung (KI)“ mit `summary`, Abschnitte „Wichtige Punkte“, „Offene Fragen“, „Aufgaben“
  (leere Abschnitte ausblenden). Kopfzeile „✦ KI-Zusammenfassung – kann Fehler enthalten“. Knöpfe „Kopieren“, „Schließen“.
  Nicht zwischenspeichern über die Sitzung hinaus (nur im React-State; beim Verlassen weg).
- Im Antwortbereich neben „Antworten“: Knopf **„✦ Antwort vorschlagen“** (`features.reply`). Kleines Formular:
  optionale Anweisung („z. B. zusagen und Dienstag vorschlagen“), Ton, Länge, Sprache. `POST /api/ai/reply {conversation_id, …}`.
  Ergebnis in der Ergebniskarte (Abschnitt 3); „Als Antwort übernehmen“ öffnet den **bestehenden** Antwortentwurf
  (gleicher Weg wie „Antworten“) und fügt den Text ein. Betreff kommt vom bestehenden Antwortentwurf, nicht von der KI.
- Bei einer einzelnen eingegangenen Mail im Menü „…“: **„✦ Übersetzen“** → `POST /api/ai/translate {inbound_id, target_locale}`.
  Ergebnis als Karte unter der Mail („Übersetzung (KI)“), Original bleibt sichtbar.
- Ist `reason = ai_mail_content_not_allowed`: Knöpfe deaktiviert mit Tooltip (Abschnitt 1). Inhaber sehen zusätzlich
  „In den KI-Einstellungen erlauben“.
- Vor dem **ersten** Mail-Inhalt-Aufruf je Benutzer und Organisation einmaliger Hinweisdialog (lokal gemerkt, `localStorage`):
  „Der Inhalt dieser Unterhaltung wird an den KI-Anbieter gesendet. Persönliche Angaben werden vorher ersetzt (falls aktiviert).“
  Knöpfe „Fortfahren“ / „Abbrechen“.

## 5. Newsletter-Entwurfsassistent (`features.newsletter_draft`, Recht `campaigns.write`)

Auf der Kampagnenliste Knopf **„✦ Entwurf mit KI“** und im leeren Kampagnen-Editor als Option. Assistent in 3 Schritten
(Desktop: Dialog 720 px; Telefon: Vollbild mit Schrittanzeige):

1. **Thema** (Pflicht, mehrzeilig), **Zielgruppe** (z. B. „Mitglieder und Unterstützer“), optionale Hinweise.
2. **Stil:** Ton, Länge, Sprache. Knopf „Entwurf erstellen“ → `POST /api/ai/newsletter-draft`.
3. **Vorschau:** Betreff, Preheader und Blöcke (`heading`, `text`, `list`, `cta`) in der Reihenfolge; je Block Checkbox
   „übernehmen“ (Standard an) und „Neu erzeugen“ für den ganzen Entwurf. Kopfzeile „✦ KI-Vorschlag – vor dem Senden prüfen“.
   Knopf „Als neue Kampagne anlegen“ → **bestehender** Aufruf zum Anlegen einer Kampagne (`campaigns.yaml`) mit Betreff,
   Preheader und den ausgewählten Blöcken als `body_html`; danach öffnet der normale Kampagnen-Editor.
   Hinweis darunter: „Abmeldelink und Impressum fügt RyhCC Mail beim Versand automatisch hinzu.“
   Nichts wird geplant oder gesendet.

## 6. Suche in natürlicher Sprache (`features.search_assist`)

Im bestehenden Suchfeld oben ein Umschalter **„✦“** („Mit KI suchen“). Aktiv: Platzhalter „z. B. ungelesene Mails im Posteingang“.
Enter → `POST /api/ai/search-assist {query}`. Ergebnis:
- Zeile „KI-Filter:“ mit Chips aus `params` (z. B. „Ordner: Posteingang“, „Ungelesen“, „Text: Rechnung“) und `explanation` klein darunter.
- Knöpfe „Anwenden“ (ruft `suggestion.endpoint` mit `suggestion.params` über die **bestehenden** Listen-/Suchansichten auf:
  `/api/mailbox/search` → Suchergebnisse, `/api/mailbox/conversations` → Postfachliste mit Filtern, `/api/contacts` → Kontaktliste)
  und „Bearbeiten“ (Chips entfernen/ändern vor dem Anwenden). Nie automatisch anwenden.
- Hinweis im Umschalter-Tooltip: „Nur Ihre Suchanfrage wird an die KI gesendet, keine E-Mails.“

## 7. Fehler und Zustände

| Antwort | Anzeige (Toast oder in der Karte) |
|---|---|
| 404 auf `/api/ai/*` | KI ausblenden, Feature-Cache leeren |
| 403 `ai_*`/`forbidden` | Text aus Tabelle Abschnitt 1, Features neu laden |
| 409 `ai_confirmation_required` | Inhaber: Bestätigungsdialog öffnen; sonst Hinweis |
| 413 `too_large` | „Der Text ist zu lang für die KI (max. {details.max_chars} Zeichen).“ |
| 422 `invalid` | Feldfehler am Formular |
| 429 `rate_limited` | „Zu viele KI-Anfragen. Bitte kurz warten.“ |
| 429 `ai_quota_exceeded` | „Das KI-Kontingent für diesen Monat ist aufgebraucht.“ |
| 502 `ai_provider_error` / `ai_bad_output` | „Die KI konnte keinen brauchbaren Vorschlag liefern. Bitte erneut versuchen.“ |
| 503 `ai_provider_busy` / `ai_provider_unavailable` | „Die KI ist gerade ausgelastet bzw. nicht verfügbar.“ |
| 504 `ai_timeout` | „Die KI hat zu lange gebraucht. Bitte erneut versuchen.“ |

Leerer Vorschlag (z. B. `body_html` leer): Karte mit „Kein Vorschlag erhalten“ + „Neu erzeugen“.

## 8. Barrierefreiheit und Gestaltung

- Einheitliches Symbol „✦“ + Wort „KI“ (nie nur Symbol); Akzentfarbe der Organisation nur für Rahmen, nicht für Text.
- Ergebniskarte `role="region"` mit `aria-label="KI-Vorschlag"`; Ladezustand `aria-live="polite"`.
- Tastatur: Panel mit `Esc` schließen, Fokus zurück auf den KI-Knopf; Vorschläge mit Tab erreichbar.
- Touch-Ziele mindestens 44 px; auf Telefon Aktionen der Ergebniskarte als feste Leiste unten.

## 9. Nicht tun

- Keine automatische KI beim Öffnen einer Mail/Unterhaltung, kein Vorladen, keine Hintergrund-Zusammenfassungen.
- Keine Speicherung von Vorschlägen im `localStorage`/IndexedDB (nur Hinweis-Bestätigung aus Abschnitt 4).
- Keine Anzeige von Kosten in Geld, keine Modell-Interna außer dem Namen.
- Keine eigenen Prompts/Systemtexte im Frontend; nur die Felder des Vertrags.

## 10. Texte (en / de / vi)

| Schlüssel | en | de | vi |
|---|---|---|---|
| ai.button | ✦ AI | ✦ KI | ✦ AI |
| ai.suggestionBanner | ✦ AI suggestion – review before sending | ✦ KI-Vorschlag – vor dem Senden prüfen | ✦ Gợi ý từ AI – vui lòng kiểm tra trước khi gửi |
| ai.summaryBanner | ✦ AI summary – may contain mistakes | ✦ KI-Zusammenfassung – kann Fehler enthalten | ✦ Tóm tắt bằng AI – có thể có sai sót |
| ai.working | AI is writing… | KI schreibt … | AI đang soạn… |
| ai.cancel | Cancel | Abbrechen | Hủy |
| ai.insert | Insert | Einfügen | Chèn |
| ai.replace | Replace | Ersetzen | Thay thế |
| ai.regenerate | Regenerate | Neu erzeugen | Tạo lại |
| ai.discard | Discard | Verwerfen | Bỏ qua |
| ai.tab.write | Write | Schreiben | Soạn |
| ai.tab.improve | Improve | Verbessern | Cải thiện |
| ai.tab.translate | Translate | Übersetzen | Dịch |
| ai.tab.subject | Subject | Betreff | Tiêu đề |
| ai.summarise | ✦ Summarise | ✦ Zusammenfassen | ✦ Tóm tắt |
| ai.suggestReply | ✦ Suggest reply | ✦ Antwort vorschlagen | ✦ Gợi ý trả lời |
| ai.newsletterDraft | ✦ Draft with AI | ✦ Entwurf mit KI | ✦ Soạn nháp bằng AI |
| ai.searchToggle | Search with AI | Mit KI suchen | Tìm kiếm bằng AI |
| ai.searchHint | Only your search request is sent to the AI, no emails. | Nur Ihre Suchanfrage wird an die KI gesendet, keine E-Mails. | Chỉ yêu cầu tìm kiếm của bạn được gửi tới AI, không gửi email. |
| ai.redacted | {n} personal details were replaced before sending to the AI and restored here. | {n} persönliche Angaben wurden vor dem Senden an die KI ersetzt und hier wieder eingesetzt. | {n} thông tin cá nhân đã được thay thế trước khi gửi tới AI và được khôi phục tại đây. |
| ai.reason.ai_disabled | AI is turned off for your organisation. | KI ist für Ihre Organisation ausgeschaltet. | AI đang tắt cho tổ chức của bạn. |
| ai.reason.ai_not_in_plan | Not included in your plan. | Nicht in Ihrem Tarif enthalten. | Không có trong gói dịch vụ của bạn. |
| ai.reason.ai_confirmation_required | The AI data processing confirmation must be (re)granted. | Die Bestätigung zur KI-Datenverarbeitung muss (erneut) erteilt werden. | Cần xác nhận (lại) thỏa thuận xử lý dữ liệu AI. |
| ai.reason.ai_mail_content_not_allowed | Your organisation does not allow AI access to email content. | Ihre Organisation erlaubt der KI keinen Zugriff auf Mail-Inhalte. | Tổ chức của bạn không cho phép AI truy cập nội dung email. |
| ai.reason.ai_provider_unavailable | AI is temporarily unavailable. | KI ist vorübergehend nicht verfügbar. | AI tạm thời không khả dụng. |
| ai.reason.ai_quota_exceeded | This month's AI quota is used up. | Das KI-Kontingent für diesen Monat ist aufgebraucht. | Hạn mức AI của tháng này đã hết. |
| ai.error.rate | Too many AI requests. Please wait a moment. | Zu viele KI-Anfragen. Bitte kurz warten. | Quá nhiều yêu cầu AI. Vui lòng đợi một chút. |
| ai.error.provider | The AI could not produce a usable suggestion. Please try again. | Die KI konnte keinen brauchbaren Vorschlag liefern. Bitte erneut versuchen. | AI không tạo được gợi ý phù hợp. Vui lòng thử lại. |
| ai.error.timeout | The AI took too long. Please try again. | Die KI hat zu lange gebraucht. Bitte erneut versuchen. | AI phản hồi quá lâu. Vui lòng thử lại. |
| ai.error.tooLarge | The text is too long for the AI (max. {max} characters). | Der Text ist zu lang für die KI (max. {max} Zeichen). | Văn bản quá dài cho AI (tối đa {max} ký tự). |
| ai.settings.title | AI assistant | KI-Assistent | Trợ lý AI |
| ai.settings.enable | Enable the AI assistant for the organisation | KI-Assistent für die Organisation aktivieren | Bật trợ lý AI cho tổ chức |
| ai.settings.redact | Replace personal data before sending | Personenbezogene Daten vor dem Senden ersetzen | Thay thế dữ liệu cá nhân trước khi gửi |
| ai.settings.mailContent | Allow AI to read existing emails (reply suggestions, summaries, translating received emails) | KI darf vorhandene E-Mails lesen (Antwortvorschläge, Zusammenfassungen, Übersetzen empfangener Mails) | Cho phép AI đọc email hiện có (gợi ý trả lời, tóm tắt, dịch email đã nhận) |
| ai.dpa.title | Confirm AI data processing | KI-Datenverarbeitung bestätigen | Xác nhận xử lý dữ liệu AI |
| ai.dpa.checkbox | I have read the AI data processing agreement (version {version}) and accept it on behalf of my organisation. | Ich habe die Vereinbarung zur KI-Datenverarbeitung (Version {version}) gelesen und stimme ihr im Namen meiner Organisation zu. | Tôi đã đọc thỏa thuận xử lý dữ liệu AI (phiên bản {version}) và đồng ý thay mặt tổ chức của mình. |
| ai.dpa.confirm | Confirm and enable | Bestätigen und aktivieren | Xác nhận và bật |
| ai.dpa.onlyOnAction | Data is only sent when a user triggers an AI function. | Daten werden nur gesendet, wenn ein Benutzer eine KI-Funktion auslöst. | Dữ liệu chỉ được gửi khi người dùng chủ động dùng chức năng AI. |
| ai.dpa.noTraining | Not used for training. | Keine Verwendung zum Training. | Không dùng để huấn luyện. |
| ai.dpa.noStorage | No storage of content by RyhCC Mail. | Keine Speicherung der Inhalte durch RyhCC Mail. | RyhCC Mail không lưu trữ nội dung. |
| ai.mailContentNotice | The content of this conversation will be sent to the AI provider. Personal details are replaced beforehand (if enabled). | Der Inhalt dieser Unterhaltung wird an den KI-Anbieter gesendet. Persönliche Angaben werden vorher ersetzt (falls aktiviert). | Nội dung cuộc hội thoại này sẽ được gửi tới nhà cung cấp AI. Thông tin cá nhân sẽ được thay thế trước (nếu đã bật). |
| ai.usage | {used} of {limit} tokens in {month} | {used} von {limit} Token in {month} | {used} / {limit} token trong {month} |
| ai.newsletter.footerNote | Unsubscribe link and legal notice are added automatically when sending. | Abmeldelink und Impressum fügt RyhCC Mail beim Versand automatisch hinzu. | Liên kết hủy đăng ký và thông tin pháp lý được tự động thêm khi gửi. |

## 11. Abnahme

- [ ] Server-KI aus (404): keinerlei KI-Elemente sichtbar.
- [ ] Organisation aus: Knöpfe deaktiviert mit Grund; Inhaber kommt über den Link zur Einstellung.
- [ ] Einschalten nur über den Bestätigungsdialog mit Checkbox; Version wird angezeigt.
- [ ] Jeder Vorschlag trägt den Hinweis „vor dem Senden prüfen“; nichts wird ohne Klick übernommen, gespeichert oder gesendet.
- [ ] Mail-Inhalt-Funktionen nur bei Freigabe; Hinweisdialog beim ersten Mal.
- [ ] Alle Fehlercodes aus Abschnitt 7 haben einen Text in en/de/vi.
- [ ] Telefon: Bottom-Sheet/Vollbild, Aktionen erreichbar; Tablet: überlagerndes Panel; Desktop: Seitenpanel.
- [ ] viewer sieht keine KI-Elemente.
