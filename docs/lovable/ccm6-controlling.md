# RyhCC Mail – Auftrag CCM6: Controlling in der Betreiberkonsole (`/admin/controlling`)

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM2-Betreiber auf
(Betreiberkonsole `/admin`, gleiche Regeln, gleiches Layout).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- den gebündelten Vertrag ab Version **2.5.0** (`api/dist/ryhcc-mail-api.yaml`, erzeugt mit `node tools/apibundle.js`)
  oder `api/openapi.yaml` + `api/fragments/controlling.yaml` + `api/fragments/admin.yaml` + `api/fragments/errors.yaml`.

---

## 0. Worum es geht

Ein Bereich **Controlling** in der Betreiberkonsole: Was verbraucht jede Organisation (Versand, Speicher, KI, Postfächer …),
was kostet uns das im Einkauf, was nehmen wir (kalkulatorisch) ein, wie hoch sind Deckungsbeitrag und Marge, und wo laufen
Kosten aus dem Ruder (Warnungen). Dazu die Pflege von Einkaufspreisen, Wechselkursen, Verkaufspreisen und Schwellen.

**Keine Buchung, keine Zahlung.** Es gibt keinen Kauf-/Buchen-Knopf, keine Zahlungsmaske, keine Anbindung an RyhPay. Preise
erscheinen bei Mandanten nur, wenn ein Betreiber sie ausdrücklich freigegeben hat (dann in `GET /api/org/plan` → `price`).

Es gelten **alle Regeln aus CCM1 und CCM2-Betreiber unverändert**, insbesondere:
- Nur Oberfläche: kein Supabase/Cloud/Edge Functions/eigener Server-Code, keine Schlüssel, keine fremden Dienste.
- Alle Aufrufe relativ (`/api/admin/controlling/...`) über den API-Client, `credentials: "same-origin"`, `X-CCM-Request: 1` bei
  POST/PUT. Typen aus dem Vertrag erzeugen; keine erfundenen Felder/Endpunkte (Fehlendes in `docs/api-wuensche.md`).
- Keine Beispieldaten; Mock nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- Kein `localStorage`/`sessionStorage` für Inhalte; Filter (Monat, Organisation) dürfen in die URL, **nie Gründe/Bestätigungen**.
- Diagramme mit **recharts**. Die Sicherheit entscheidet der Server; die Oberfläche blendet nur aus.

## 1. Sichtbarkeit und Rollen

- Eintrag **„Controlling“** (Icon Diagramm/Münze) in der linken Navigation der Konsole, für alle Betreiberrollen.
- `GET /api/admin/me` liefert `role`:
  - **`operator_admin`**: alle Tabs (Verbrauch, Ergebnis, Einkauf, Verkauf, Rechnungen, Warnungen, Einstellungen), alle Aktionen.
  - **`operator_support` / `operator_readonly`**: **nur** die Tabs **Verbrauch** und **Warnungen** (ohne Art „unprofitable“),
    keine Aktionsknöpfe. Tabs mit Geldbeträgen **nicht anzeigen** (nicht nur deaktivieren). Liefert ein Aufruf trotzdem 403
    `forbidden` → Karte „Only operator admins can see costs and prices.“
- 404 / 403 `mfa_required` wie in CCM2 (Konsole verlassen bzw. MFA-Karte).

## 2. Routen

| Route | Inhalt | API |
|---|---|---|
| `/admin/controlling` | weiter zu `/admin/controlling/usage` | – |
| `/admin/controlling/usage` | Verbrauch aller Organisationen (Monat) | `GET /api/admin/controlling/usage?month=` |
| `/admin/controlling/usage/:orgId` | Verlauf einer Organisation | `GET /api/admin/controlling/usage/{org_id}?months=` |
| `/admin/controlling/report` | Ergebnisrechnung (Monat) | `GET …/report?month=&org_id=`, `GET …/report.csv` |
| `/admin/controlling/costs` | Einkaufspreise, Wechselkurse | `GET/POST …/cost-prices`, `GET/POST …/fx-rates`, `GET …/currencies` |
| `/admin/controlling/sales` | Tarife/Zusatzpakete, Preise, Vereinbarungen | `GET …/sales`, `PUT …/sales/plans/{id}`, `POST …/sales/plans/{id}/prices`, `PUT …/sales/addons/{id}`, `POST …/sales/addons/{id}/prices`, `POST …/sales/prices/{kind}/{price_id}/release`, `GET/POST …/sales/agreements`, `PUT …/orgs/{org_id}/pricing` |
| `/admin/controlling/invoices` | Anbieterrechnungen (tatsächliche Kosten) | `GET/POST …/provider-invoices`, `POST …/provider-invoices/{id}/void` |
| `/admin/controlling/alerts` | Warnungen | `GET …/alerts`, `POST …/alerts/{id}/acknowledge`, `POST …/alerts/{id}/close` |
| `/admin/controlling/settings` | Berichtswährung, KI-Standardmodell, Schwellen | `GET …/config`, `PUT …/config/{key}` |

Oben auf jeder Seite: **Monatsauswahl** (`month` = `JJJJ-MM`, Standard laufender Monat; Liste der letzten 24 Monate) und
Organisationsfilter. Der laufende Monat trägt das Etikett **„vorläufig“** (`report.running = true`), eingefrorene Monate ein
Schloss (`frozen = true`).

Layout wie CCM2: Desktop dichte Tabellen, Tablet horizontal scrollbar mit fixierter erster Spalte, Handy Karten.

## 3. Geld richtig anzeigen

- Beträge sind **ganze Zahlen**: `*_minor` in der kleinsten Einheit der Währung, `minor_units` nennt die Nachkommastellen
  (EUR 2, VND 0, JPY 0). Anzeige: `amount_minor / 10^minor_units` mit `Intl.NumberFormat(locale, { style: "currency",
  currency })`. **Nie** mit Gleitkomma rechnen oder runden – nur formatieren. Summen kommen fertig vom Server.
- Einkaufs-Stückpreise `unit_price_micros` = Millionstel der Währungseinheit (z. B. 20000 = 0,02 € je GB-Monat). Eingabe als
  Dezimaltext („0,02“), vor dem Senden als Ganzzahl umrechnen: Text an Komma/Punkt teilen, Nachkommastellen auf 6 auffüllen,
  zusammensetzen → BigInt → Zahl. Mehr als 6 Nachkommastellen → Feldfehler, nicht runden.
- Wechselkurse sind **Texte** (`rate: "1.0850"`) und werden als Text gesendet.
- Prozente in Basispunkten: `margin_bp` 1234 → „12,34 %“; `percent_bp` 250 → „2,5 %“.
- Negative Beträge (Verlust) rot mit Minus, nie in Klammern.

## 4. Seiten

### 4.1 Verbrauch
- Tabelle je Organisation (`items`): Anzeigename, Tarif, Mitglieder, Postfächer, Domains (Versand + Postfach), Kontakte,
  Speicher gesamt (mit Aufteilung Anhänge/Medien/Postfächer im Tooltip), Mails regulär / Marketing / System (Automation,
  Veranstaltungen, Sonstiges), empfangen, Automationsläufe, KI-Anfragen und Tokens ein/aus, Übersetzungs-Tokens, Migration
  (Bytes, Mails), Tracking-/Webhook-Ereignisse. Werte aus `metrics.<kennzahl>.quantity`; Bytes menschenlesbar (GB = 10^9).
- **Quelle** (`metrics.*.source`): `unavailable` → Wert „—“ mit Hinweis „not measurable (mail server not connected)“; `partial`
  → Wert mit Zeichen „≈“ und Hinweis „partially measured“. **Nie** eine 0 als echten Wert zeigen, wenn `unavailable`.
- Klick → `/admin/controlling/usage/:orgId`: Monatsverlauf (Linien je Kennzahl, recharts) aus `months`, Tageswerte der letzten
  30 Tage aus `daily`, KI je Funktion aus `ai_features`.
- `operator_admin` hat zusätzlich **„Jetzt berechnen“** (Dialog mit Grund) → `POST /collect` `{ org_id, reason }`; danach neu laden.
  Anzeige `computed_at` („zuletzt berechnet …“).

### 4.2 Ergebnis (nur operator_admin)
- Kopf: Kacheln Umsatz, geschätzte Kosten, Deckungsbeitrag, Marge (`totals`), tatsächliche Kosten (wenn erfasst), Etikett
  **„kalkulatorisch“**, wenn `totals.calculated` (mindestens ein Preis nicht freigegeben). Berichtswährung aus `report_currency`.
- Tabelle je Organisation (`orgs`): Umsatz mit Etikett nach `revenue_status` (`released` grün „freigegeben“, `calculated` grau
  „kalkulatorisch“, `none` „kein Preis“), geschätzte Kosten, Deckungsbeitrag, Marge, tatsächlich, Abweichung (`deviation_minor`,
  `deviation_bp`). Aufklappen → `costs` je Kostenart (Menge, geschätzt, tatsächlich).
- Reiter „Nach Tarif“ (`plans`) und „Nach Kostenart“ (`cost_types`, Balken geschätzt vs. tatsächlich).
- `unallocated` (Kosten ohne Organisation) als Hinweiszeile, wenn ≠ 0. `warnings`: `price_missing` → „Kein Einkaufspreis für
  <Kostenart> – Kosten fehlen im Bericht“, `fx_missing` → „Kein Wechselkurs für <Währung>“; jeweils Link zu „Einkauf“.
- Knopf **„CSV exportieren“** → Download `GET …/report.csv?month=…` (Datei vom Server, nicht im Browser bauen).

### 4.3 Einkauf (nur operator_admin)
- Liste der Einkaufspreise gruppiert nach Kostenart (`cost_type`) und `dimension`, neueste Version oben, aktuelle markiert
  (`current`). Versionen werden **nie bearbeitet oder gelöscht** – nur „Neue Version“.
- Dialog „Neue Version“: Kostenart (Liste aus `CtlCostType` mit verständlichen Namen, z. B. `storage_gb_month` „Speicher je
  GB-Monat“, `mail_regular_1000` „Versand regulär je 1000“, `ai_tokens_in_1m` „KI Eingabe je 1 Mio. Tokens“), Dimension
  (bei KI das Modell, bei Fix-/sonstigen Kosten ein Name), Währung (`GET /currencies`), Stückpreis, gültig ab (Datum), bei
  `payment` zusätzlich Prozent, bei `infrastructure_month`/`other_month` Verteilschlüssel (gleichmäßig / nach Speicher / nach
  Versand / direkt einer Organisation) und Bezeichnung, **Grund** (Pflicht, 5–500 Zeichen).
- Wechselkurse: Tabelle (Basis, Ziel, Kurs, gültig ab) und Dialog „Neuer Kurs“ (Grund Pflicht). Hinweis: „1 Basis = Kurs Ziel“.

### 4.4 Verkauf (nur operator_admin)
- Je Tarif eine Karte: Name, Sichtbarkeit (`public` / `private` / `individual`, Auswahl → `PUT …/sales/plans/{id}` mit Grund),
  **„Nicht buchbar“** (fest, `bookable` ist immer `false` – keinen Schalter anbieten), enthaltene Kontingente aus `included`
  (Mails/Monat, Mitglieder, Kontakte, Speicher, Funktionen), Anzahl Organisationen.
- Preisversionen je Tarif (Währung, Region, Intervall, Betrag, gültig ab, Status „Entwurf“/„freigegeben“). „Neue Preisversion“
  → `POST …/prices` (Grund Pflicht).
- **Freigeben**: Dialog mit Warnung „Customers of this plan will see this price.“, Eingabe der Phrase **`RELEASE <price_id>`**
  (exakt) und Grund → `POST …/sales/prices/{kind}/{price_id}/release`. 409 `confirm_mismatch` → Phrase prüfen; 409
  `invalid_state` → „bereits freigegeben“. Freigabe ist endgültig (kein Zurücknehmen; neue Version anlegen).
- Zusatzpakete analog (`addons`).
- **Individuelle Vereinbarungen** (`GET/POST …/sales/agreements`): je Organisation Versionen (Betrag, auch 0 für Pilot, Währung,
  Intervall, gültig ab, Notiz, aktiv/beendet), Freigabe wie oben mit `kind = agreement`. Preisprofil einer Organisation
  (Region, Währung) → `PUT …/orgs/{org_id}/pricing`.

### 4.5 Rechnungen (nur operator_admin)
- Liste der erfassten Anbieterrechnungen (Anbieter, Referenz, Zeitraum, Betrag, Kostenart, Zuordnung), stornierte durchgestrichen.
- „Rechnung erfassen“ (Zeitraum höchstens 400 Tage, Zuordnung direkt oder Verteilschlüssel, Grund) und „Stornieren“ (Grund).

### 4.6 Warnungen
- Liste mit Filter Status (offen / bestätigt / geschlossen / alle) und Art: `unprofitable` „Unwirtschaftlich“ (nur Admin),
  `increase` „Ungewöhnlicher Anstieg“, `quota` „Kontingent“. Spalten: Organisation, Art, Kennzahl, Zeitraum, Details
  (z. B. Anteil `ratio_bp` am Kontingent, Tageswert vs. Mittel), wie oft (`count`), zuletzt gesehen.
- Admin: „Bestätigen“ und „Schließen“ (Dialog mit Grund). Hinweis: Warnungen sperren nichts automatisch.
- Badge in der Navigation: Anzahl offener Warnungen (`GET …/alerts`, Länge `items`).

### 4.7 Einstellungen (nur operator_admin)
- Wirksame Werte aus `effective`, Verlauf aus `history`. Ändern legt eine neue Version an (`PUT …/config/{key}` mit `value`,
  optional `valid_from`, Grund):
  - Berichtswährung (Auswahl aus `currencies`), KI-Standardmodell (Text).
  - Unwirtschaftlich: Mindest-Deckungsbeitrag (Betrag), Mindestmarge (%), „auch ohne Umsatz (Pilot)“.
  - Anstieg: Faktor (z. B. 3-fach = `factor_bp` 30000), Fenster Tage/Monate, Mindestmenge, Kennzahlen.
  - Kontingent: Warnen ab % (`warn_bp`).

## 5. Fehler

| Code | Anzeige |
|---|---|
| 403 `forbidden` | „Only operator admins can do this.“ |
| 403 `mfa_required` | MFA-Karte wie CCM2 |
| 404 `not_found` | auf Listenebene Konsole verlassen, sonst „Not found“ |
| 422 `invalid` | Feldfehler aus `details.fields` (`required`, `invalid`, `unknown`, `not_allowed`) am Feld |
| 409 `confirm_mismatch` | „Confirmation phrase does not match“ (erwartet: `details.expected`) |
| 409 `invalid_state` | „Already released / already voided / not open“ |
| 409 `append_only` | „Versions cannot be changed – create a new version.“ |

## 6. Mandantenansicht (klein)

In den Einstellungen der Organisation (Tarif/Usage): Wenn `GET /api/org/plan` → `price` **nicht null** ist, Preis anzeigen
(„49,00 € / month“, aus `amount_minor`, `currency`, `minor_units`, `billing_interval`). Ist `price` null: **nichts** zum Preis
anzeigen (auch keinen Platzhalter). Kein Buchen-/Bezahlen-Knopf.

## 7. Abnahme

- Support/Read-only sehen keine Beträge (auch nicht im DOM), Admin sieht alles.
- Keine Gleitkomma-Rechnung mit Geld im Code (Review: kein `parseFloat` auf Beträgen, keine Summen im Browser).
- „unavailable“-Werte erscheinen als „—“, nie als 0.
- Freigabe nur mit exakter Phrase; nach Freigabe sieht der Mandant den Preis, vorher nicht.
- Prüfen in 375×812, 768×1024, 1440×900; de/en/vi-Texte vollständig.
