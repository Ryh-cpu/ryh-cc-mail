# RyhCC Mail – Auftrag CCM3: Öffnungs-/Klickmessung (Opt-in) und erweiterte Statistik

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 und CCM2 auf (`ccm1-versandoberflaeche.md`, `ccm1-nachtrag-1-design.md`, `ccm2-*.md`). Alle dortigen Regeln gelten weiter, **mit einer Ausnahme**: Die Regel aus CCM2 „Keine Öffnungs- oder Klickmessung, nirgends Open/Click rate anzeigen“ wird durch diesen Auftrag ersetzt. Messung gibt es jetzt, aber **nur als Opt-in** und nur so, wie hier beschrieben.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/campaigns.yaml` (CCM2)
- `ryh-cc-mail/api/fragments/tracking.yaml` (Vertrag für diesen Auftrag)

---

## 0. Worum es geht

1. **Einstellung „Öffnungen und Klicks messen“** für die Organisation (Standard: aus) mit verständlicher Datenschutz-Erklärung und – für die empfängerbezogene Messung – Bestätigung der Rechtsgrundlage.
2. **Schalter je Kampagne** im Kampagnen-Editor (Standard: aus).
3. **Kampagnenbericht** mit Kennzahl-Kacheln, Diagrammen, Linkkarte, Aufschlüsselung nach Mail-Anbieter und Sprache, Zeit bis zur Öffnung und dem Hinweis auf maschinelle Öffnungen.
4. **Statistik der Organisation** mit Verlauf (7/30/90/365 Tage), Zustellbarkeit mit Ampel und Sendezeit-Hinweis.
5. **CSV-Export** für beides.

Die drei Messstufen (Werte aus der API, Texte in 8):

| `mode` | Bedeutung |
|---|---|
| `off` | Keine Messung. Mails werden nicht verändert. **Standard.** |
| `aggregate` | Nur Summen je Kampagne und Link (z. B. „120 Klicks auf Link 2“). Niemand kann sehen, wer geklickt oder geöffnet hat. |
| `per_recipient` | Eindeutige Öffnungen/Klicks je Empfänger werden gezählt (für Öffnungsrate, CTR). Nur für Newsletter, nur mit bestätigter Rechtsgrundlage und nur bei Empfängern, deren Einwilligung die Messung abdeckt. Auch dann zeigt RyhCC **keine Liste**, wer geöffnet oder geklickt hat. |

Was der Server immer garantiert (die Oberfläche erklärt es, prüft es aber nicht selbst): keine IP-Adressen, keine Geräteprofile; maschinelle Öffnungen (Apple Mail Datenschutz, Sicherheits-Scanner) werden getrennt gezählt; Rohdaten werden nach 90 Tagen gelöscht; Abmelde-, Bestätigungs- und Antwortlinks werden nie verändert; Empfänger können der Messung auf der Abmeldeseite widersprechen; normale Nachrichten werden nie empfängerbezogen gemessen.

**Arbeitsteilung und Grundsätze wie in CCM1/CCM2:**
- Du baust **nur die Oberfläche**. Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel. Nicht veröffentlichen.
- Keine Beispieldaten, keine erfundenen Zahlen. `null` aus der API heißt „nicht verfügbar“ und wird als „–“ mit Erklärung (Tooltip) gezeigt, **nie als 0**.
- Alle Aufrufe über `src/lib/api.ts` (`X-CCM-Request: 1`, Fehlerbehandlung `{ error, details }`, 401). Typen aus allen drei Verträgen erzeugen. Keine Felder oder Endpunkte erfinden; Wünsche in `docs/api-wuensche.md`.
- Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` (dynamischer Import), mit Band „MOCK DATA – not connected“.
- **Niemals** Empfängerlisten „opened/clicked“, keine Filter „hat geöffnet“, keine Segmente aus Öffnungen bauen – auch nicht, wenn es naheliegt. Die API liefert dafür bewusst nichts.

## 1. Technik

- Diagramme ausschließlich **recharts** (wie CCM2). Farben aus dem Design-Nachtrag; maschinelle Werte immer in einem gedämpften Grau, menschliche in der Markenfarbe.
- Datenabruf mit TanStack Query; Schlüssel je Organisation, Kampagne, Zeitraum, Zeitzone. Berichte nicht automatisch neu laden, außer die Kampagne ist `sending` (dann alle 60 s, wie CCM2).
- Zahlen und Prozente mit `Intl.NumberFormat` der Oberflächensprache; Raten kommen als Anteil 0..1 → in % mit einer Nachkommastelle.
- Zeitzone: Parameter `tz` wie in CCM2 (Standard = Zeitzone der Organisation, umschaltbar auf Browser-Zeitzone). Unbekannte Zone → 422 → Hinweis und zurück auf Organisationszeit.
- CSV: Download per `fetch` mit Sitzung und dann `Blob`/`URL.createObjectURL` (nicht über einen Link mit Token in der URL). Dateiname aus `Content-Disposition`.

## 2. Sprache (i18n)

- `en.json` maßgeblich, `de.json` vollständig auf Deutsch (Sie-Form), `vi.json` vollständig auf Vietnamesisch. **Für diesen Auftrag alle drei Sprachen befüllen** – die Datenschutz-Erklärung muss in jeder Sprache vollständig sein.
- `npm run i18n:check` grün für alle drei.
- Neue Schlüssel unter `tracking.*` und `stats.*`. Fachbegriffe einheitlich: en „opens / clicks / click-through rate“, de „Öffnungen / Klicks / Klickrate“, vi „lượt mở / lượt nhấp / tỷ lệ nhấp“.

## 3. Rechte und Sichtbarkeit

- `GET /api/tracking/settings` beim Laden der Statistik- und Einstellungsseiten (Recht `stats.read`).
- Bearbeiten der Organisationseinstellung nur mit `can_edit: true` (Recht `org.settings`, Owner/Admin). Sonst Formular nur lesend mit Hinweis „Only Owners and Admins can change this.“
- Schalter je Kampagne: `campaigns.write`, nur im Entwurf (`editable: true`).
- `plan_allows: false` → Stufen `aggregate`/`per_recipient` gesperrt mit Hinweis „Measuring opens and clicks is not included in your plan.“ (keine Werbung, kein Upgrade-Knopf, solange es dafür keinen Endpunkt gibt).
- `key_configured: false` → gelbes Band „Measurement is not active on this server yet. Your settings are saved, but emails are not changed.“

## 4. Einstellungen → „Opens & clicks“ (`/settings/tracking`)

Neuer Unterpunkt in Settings (unter „Organisation“).

### 4.1 Aufbau

1. **Erklärkarte** (immer sichtbar, oben, ruhig):
   - Titel „Measuring opens and clicks“.
   - Drei kurze Absätze (Texte in 8): was gemessen wird (Pixel und umgeleitete Links), was **nicht** gespeichert wird (keine IP-Adresse, kein Gerät, kein Standort; Rohdaten nach 90 Tagen gelöscht), und dass Empfänger widersprechen können.
   - Hinweis zu Apple Mail: „Many email apps load images automatically. These ‚machine opens' are shown separately and are never counted as real opens.“
   - Link „Why is this off by default?“ öffnet ein Sheet mit dem längeren Text (8, `tracking.why_off`).
2. **Stufe wählen** als drei große Auswahlkarten (Radio), je mit Titel, einem Satz und Etikett:
   - „Off“ – Etikett „Recommended“ (neutral, nicht grün).
   - „Totals only“ (`aggregate`) – Etikett „No personal data“.
   - „Per recipient“ (`per_recipient`) – Etikett „Needs consent“; darunter klein: „Only for newsletters. Only recipients whose consent covers measurement.“
3. **Nur bei `per_recipient` sichtbar: Rechtsgrundlage**
   - Textfeld „Legal basis“ (mehrzeilig, 20–2000 Zeichen, Zeichenzähler). Platzhaltertext: „e.g. Consent under Art. 6(1)(a) GDPR – consent text version 2026-03, section ‚Newsletter analytics'.“
   - Auswahl „Consent text versions that cover measurement“: Mehrfachauswahl aus `known_consent_versions`, plus freie Eingabe (max. 20, je 1–100 Zeichen). Hilfetext: „Recipients whose newsletter consent was given with one of these versions are measured individually. Everyone else is only counted in totals.“ Ist die Liste leer: Warnung „No version selected – nobody will be measured individually.“
   - Pflicht-Checkbox (nicht vorausgewählt): „I confirm that we have a valid legal basis for measuring opens and clicks per recipient and that our privacy notice describes it.“ → sendet `confirm_legal_basis: true`.
   - Ist bereits bestätigt (`legal_basis_confirmed`): Zeile „Confirmed by {legal_basis_confirmed_by} on {date}“. Wird der Text geändert, Checkbox wieder leer und Pflicht (der Server verlangt die neue Bestätigung).
4. **Feineinstellungen** (Schalter, nur aktiv bei Stufe ≠ off):
   - „Measure opens (tracking pixel)“ → `track_opens` (Standard an). Hilfetext: „Off = only clicks are counted.“
   - „Count clicks in regular messages (totals only)“ → `regular_clicks` (Standard aus). Hilfetext: „Regular messages are never measured per person and never get a tracking pixel.“
   - „Count email links (mailto:)“ → `track_mailto` (Standard aus).
5. **Speichern**: `PUT /api/tracking/settings` nur mit geänderten Feldern. Vor dem Wechsel auf `per_recipient` ein Bestätigungsdialog mit der Zusammenfassung (Stufe, Anzahl Versionen, Rechtsgrundlage gekürzt). Beim Wechsel auf `off`: Hinweis „Links in emails already sent keep working. Counting stops immediately.“
6. Fußzeile: „Raw measurement data is deleted after {retention_days} days. Totals are kept.“

### 4.2 Fehler

- 422 `details.fields.legal_basis = required` → Feld rot, Text „Describe the legal basis (at least 20 characters).“
- 422 `details.fields.confirm_legal_basis = required` → Checkbox rot, „Please confirm the legal basis.“
- 422 `unknown_field`/`invalid` → allgemeiner Formularfehler (sollte nicht vorkommen).
- 403 `details.reason = plan_feature_missing` → Text aus 3.
- 429 → „Too many changes. Please try again in an hour.“

## 5. Kampagnen-Editor: Schalter je Kampagne

- Im Editor (CCM2 4.3) neuer Abschnitt **„Measurement“** unterhalb der Zielgruppe. Daten: `GET /api/tracking/campaigns/{id}`.
- Segmentierte Auswahl mit `allowed_modes` (nur erlaubte Stufen anklickbar; andere grau mit Tooltip „Enable this level under Settings → Opens & clicks first.“ und Link dorthin, wenn `can_edit`).
- Standard `off`. Wechsel → `PUT /api/tracking/campaigns/{id} { mode }`. Antwort enthält neue `version` → im Editor-Zustand übernehmen (sonst schlägt die Versandbestätigung mit `version_conflict` fehl). Danach Zielgruppe/Prüfung neu laden.
- Unter der Auswahl eine Zeile je `effective_mode`:
  - `off`: „This campaign is not measured. Emails are sent unchanged.“
  - `aggregate`: „Links are redirected through RyhCC to count clicks. Nobody can see who clicked.“
  - `per_recipient`: „Opens and clicks are counted per recipient where consent covers it. You will not see who opened.“
- Im **Bestätigungsdialog** (CCM2 4.4) eine Zeile „Measurement: {Stufe}“.
- Nicht-Entwurf (`editable: false`): Stufe nur lesend.
- 409 `invalid_state` → Text aus CCM2 und Neuladen. 422 `not_allowed_by_org` → „Your organisation's setting does not allow this level.“ und Neuladen.

## 6. Kampagnenbericht (`/campaigns/:id`, Reiter „Report“)

Daten: `GET /api/tracking/campaigns/{id}/report?tz=…`. Ersetzt den Zustellungsteil aus CCM2 4.6 (die Felder `totals`/`series` sind identisch); Fortschritt und Empfängertabelle bleiben.

### 6.1 Kopf

- Etikett mit `tracking.effective_mode` („Not measured“ / „Totals only“ / „Per recipient“).
- Wenn `effective_mode = off` und keine Messdaten (`opens.total = 0` und `clicks.total = 0`): nur Zustellung zeigen und den Satz „This campaign was sent without measurement.“ Keine leeren Öffnungs-Diagramme.

### 6.2 KPI-Kacheln

Erste Reihe (Zustellung, aus `totals`): Delivered (+ Rate), Bounced (+ Rate), Marked as spam, Unsubscribed.

Zweite Reihe (Messung, nur wenn gemessen):
- **Opens (people)**: `rates.unique_open_rate_human` als %, darunter „{opens.unique_human} people“. Bei `null`: „–“ mit Tooltip „Only available with per-recipient measurement.“ und darunter stattdessen „{opens.human} opens“.
- **Click-through rate**: `rates.ctr` (sonst „–“ und darunter „{clicks.human} clicks“).
- **Click-to-open**: `rates.ctor` (nur per recipient).
- **Machine opens**: `opens.machine` mit Anteil `rates.machine_open_share`, gedämpft. Tooltip mit Aufteilung „Apple Mail privacy: {apple_mpp} · Security scanners / bots: {bot}“.

Kacheln: Desktop 4 je Reihe, Tablet 2, Handy 2 (kompakt). Nie Werte addieren oder selbst Raten rechnen – alles kommt aus der API.

### 6.3 Hinweis maschinelle Öffnungen

Info-Karte (immer, sobald `opens.machine > 0`): „{n} opens came from email apps or security scanners that load images automatically (e.g. Apple Mail Privacy Protection). They are shown separately, excluded from the open rate and never used for automation.“ Zusätzlich bei `clicks.flagged_scanner > 0`: „{n} clicks happened within 2 seconds of delivery or without opening the page – typical for link scanners. They are not counted as real clicks.“

### 6.4 Diagramme (recharts)

- **Zeit bis zur Öffnung** (`time_to_open`): Säulen mit den 8 Klassen (`label` übersetzen: „< 1 h“, „1–3 h“, …, „> 7 days“). Untertitel je nach `per_recipient_data`: „First real open per recipient“ bzw. „Real opens after the campaign started“.
- **Verlauf** (`series`): wie CCM2 (Linien delivered/bounced/complained je Tag).
- Am Handy: ein Diagramm je Karte, Höhe 220 px.

### 6.5 Linkkarte („Link click map“)

- Tabelle aus `links` (bereits sortiert): Position (#), URL (gekürzt in der Mitte, voll im Tooltip, **nicht** als anklickbarer Link – nur „Copy“), menschliche Klicks, Anteil als horizontaler Balken (`share`), gemeldete Scanner-Klicks klein grau (`flagged_clicks`).
- Zusätzlich optional rechts eine Miniatur der Mail im Sandbox-iframe (wie CCM1, `sandbox=""`) – **nur** wenn einfach machbar; die Zuordnung erfolgt über die Position („Link 1“, „Link 2“ …). Keine Skripte im iframe, keine Overlays im iframe.
- Leer: „No clicks yet.“ / bei `off`: Abschnitt ausblenden.
- Am Handy: Karten statt Tabelle.

### 6.6 Aufschlüsselung

- **Nach Mail-Anbieter** (`by_domain`, immer gmail/outlook/yahoo/other in dieser Reihenfolge, Anzeige „Gmail“, „Outlook/Hotmail“, „Yahoo“, „Other“): Spalten Recipients, Delivered, Bounce rate, Opens (people), Clicks (people). `small_group: true` → Zellen „–“ mit Tooltip „Fewer than 5 recipients – hidden to protect privacy.“ `null` ohne `small_group` → „–“ mit Tooltip aus 6.2.
- **Nach Sprache** (`by_locale`, en/de/vi, Anzeige in der Oberflächensprache): gleiche Spalten ohne Bounce rate.
- Darstellung: Desktop zwei Tabellen nebeneinander, Tablet/Handy untereinander; optional gestapelter Balken Delivered/Bounced je Gruppe.

### 6.7 Export

Knopf „Export CSV“ (Recht `stats.read`) → `GET /api/tracking/campaigns/{id}/report.csv?tz=…`. 429 → „Export limit reached. Please try again later.“

## 7. Statistik der Organisation (`/statistics`)

Ergänzt die CCM2-Seite. Daten: `GET /api/tracking/report?days=…&tz=…`.

- **Zeitraum-Auswahl** für diesen Teil: 7 / 30 / 90 / 365 Tage (nur diese Werte). Die CCM2-Übersicht (`/api/stats/overview`) bleibt für eigene Bereiche erhalten; wählt der Nutzer einen der vier Standardzeiträume, laden beide.
- **Zustellbarkeit** (Karte oben, `deliverability`):
  - Ampel aus `status`: `ok` grün „Good“, `warning` gelb, `critical` rot, `insufficient_data` grau „Not enough emails yet ({sample} of 50)“.
  - Zwei Messbalken Bounce-Rate und Spam-Rate mit Markierungen bei den Schwellen aus `thresholds` (nicht im Code fest verdrahten).
  - `paused_reason` gesetzt → rotes Band mit Text aus CCM2 (`org_paused`).
- **Verlauf** (`series`, immer genau `days` Einträge):
  - Säulen sent (davon Newsletter), Linien delivered/bounced/complained.
  - Wenn `tracking.mode ≠ off`: zusätzliches Diagramm „Engagement“ mit Linien `opens_human` und `clicks_human` (Markenfarbe) sowie `opens_machine` gestrichelt grau, Legende „Machine opens (not counted)“.
  - Bei 365 Tagen Achse monatlich beschriften; Tooltip zeigt den Tag.
- **Summen** (`totals`) als kleine Kacheln.
- **Beste Sendezeit** (`best_send_time`):
  - `available: true` → „Your recipients open most often around {best_hours[0]}:00, {best_hours[1]}:00 and {best_hours[2]}:00 ({tz}).“ und ein kleines Säulendiagramm `by_hour` (0–23). Darunter klein: „Based on {sample} real opens. Machine opens are excluded. This is a hint, not a guarantee.“
  - `reason = sample_too_small` → „Not enough real opens yet ({sample} of {min_sample}).“
  - `reason = tracking_off` → Karte ausblenden (kein Werbetext).
- **Export** „Export CSV“ → `GET /api/tracking/report.csv?days=…&tz=…`.
- Fußnote ersetzt die CCM2-Fußnote: je nach Modus „We do not track opens or clicks.“ (off) bzw. „Opens and clicks are measured without IP addresses. Raw data is deleted after 90 days.“

## 8. Texte (en; de/vi vollständig über i18n)

| Schlüssel | Text (en) |
|---|---|
| `tracking.title` | „Measuring opens and clicks“ |
| `tracking.intro.what` | „When measurement is on, RyhCC adds a tiny invisible image to newsletters and sends links through a RyhCC address before forwarding to the original page. This lets us count opens and clicks.“ |
| `tracking.intro.not_stored` | „We never store IP addresses, device details or locations. Raw measurement data is deleted after 90 days; only totals are kept.“ |
| `tracking.intro.optout` | „Recipients can stop measurement at any time from the unsubscribe page in every newsletter. Unsubscribe, confirmation and reply links are never changed.“ |
| `tracking.why_off` | „Opens and clicks reveal when and how people read your emails. In many countries, measuring this per person requires consent. That's why measurement is off by default, ‚Totals only' works without personal data, and ‚Per recipient' needs a confirmed legal basis and matching consent.“ |
| `tracking.mode.off` | „Off – emails are sent unchanged.“ |
| `tracking.mode.aggregate` | „Totals only – counts opens and clicks per campaign and link. Nobody can see who opened or clicked.“ |
| `tracking.mode.per_recipient` | „Per recipient – counts unique opens and clicks for open rate and click-through rate. Only for newsletters and only for recipients whose consent covers it.“ |
| `tracking.confirm` | „I confirm that we have a valid legal basis for measuring opens and clicks per recipient and that our privacy notice describes it.“ |
| `tracking.machine_note` | siehe 6.3 |
| `tracking.small_group` | „Fewer than 5 recipients – hidden to protect privacy.“ |
| `tracking.not_per_recipient` | „Only available with per-recipient measurement.“ |
| `stats.best_time.hint` | siehe 7 |
| `stats.deliverability.*` | siehe 7 und CCM2 5 (Ampeltexte) |

Deutsch in Sie-Form, sachlich, ohne Juristendeutsch (z. B. `tracking.intro.not_stored`: „Wir speichern nie IP-Adressen, Geräteangaben oder Standorte. Rohdaten der Messung werden nach 90 Tagen gelöscht; nur Summen bleiben erhalten.“). Vietnamesisch höflich (Anrede „Quý vị“), gleiche Bedeutung, keine Kürzung.

## 9. Geräte

- **Desktop (≥ 1024 px):** Bericht zweispaltig (Kacheln + Diagramme links, Linkkarte/Aufschlüsselung rechts), Einstellungsseite max. 760 px breit.
- **Tablet (768–1023 px):** einspaltig, Kacheln 2 je Reihe, Tabellen kompakt.
- **Handy (< 768 px, getestet mit 375 px):** Kacheln 2 je Reihe, Tabellen als Karten, Diagramme volle Breite, Auswahlkarten der Stufen untereinander, Bestätigungsdialog als Vollbild-Sheet mit fester Knopfleiste.
- Texte müssen 40 % länger passen (de, vi). Tooltips am Handy per Tippen (kein Hover-Zwang). Alle Diagramme mit Textalternative (Tabelle „Show data“ einklappbar) für Screenreader.

## 10. Abnahme (prüft Claude am Server)

- Build ohne Fehler, `npm run i18n:check` grün, en/de/vi vollständig für `tracking.*`/`stats.*`.
- Ohne Opt-in (Standard) erscheinen nirgends Öffnungs- oder Klickraten; Bericht zeigt nur Zustellung.
- `per_recipient` lässt sich nur mit Rechtsgrundlage und angehakter Bestätigung speichern; Textänderung verlangt neue Bestätigung.
- Raten `null` werden als „–“ gezeigt, nie als 0 %; `small_group` versteckt Werte.
- Maschinelle Öffnungen und Scanner-Klicks sind sichtbar getrennt und nie in Raten eingerechnet.
- Es gibt keine Ansicht, Filterung oder Exportzeile mit einzelnen Empfängern und ihrem Öffnungs-/Klickverhalten.
- Kampagnen-Stufe ändern übernimmt die neue `version`; Versand danach ohne `version_conflict`.
- CSV-Download über `fetch` mit Sitzung; keine Tokens in URLs.
- Alle Seiten am Handy (375 px), Tablet (768 px) und Desktop bedienbar.

## 11. Reihenfolge

1. Einstellungsseite mit Erklärung, Stufen, Rechtsgrundlage, Fehlern (4, 8)
2. Schalter im Kampagnen-Editor und Zeile im Bestätigungsdialog (5)
3. Kampagnenbericht: Kacheln, Hinweis, Diagramme, Linkkarte, Aufschlüsselung, Export (6)
4. Statistik der Organisation: Zustellbarkeit, Verlauf, Sendezeit, Export (7)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist. Claude baut ihn auf dem Server und meldet Abweichungen vom Vertrag.
