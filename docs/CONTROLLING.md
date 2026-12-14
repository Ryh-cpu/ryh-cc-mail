# Controlling – Verbrauch, Kosten, Ergebnis je Organisation

Stand: Vertrag 2.4.0, Migration `core/sql/198_controlling.sql`, API `core/ccm/r_controlling.py` (Vertrag
`api/fragments/controlling.yaml`), Worker `core/ccm/w_controlling.py`, Tests `core/tests/test_controlling.py`,
Oberfläche `docs/lovable/ccm6-controlling.md`.

Ziel: Für jede Organisation sehen, was sie verbraucht, was das im Einkauf kostet, was sie (kalkulatorisch) einbringt, und
früh gewarnt werden, wenn etwas unwirtschaftlich wird oder ausreißt. **Keine Buchung, keine Zahlungsabwicklung, keine
RyhPay-Anbindung, keine automatischen Sperren.**

## 1. Zugriff

| Was | operator_admin | operator_support / operator_readonly | Mandant |
|---|---|---|---|
| Verbrauch (`usage`, `usage/{org_id}`), Währungen | lesen | lesen | 404 |
| Warnungen | lesen, bestätigen, schließen | lesen (ohne „unwirtschaftlich“, ohne Beträge) | 404 |
| Ergebnis, Einkaufs-/Verkaufspreise, Kurse, Rechnungen, Einstellungen | lesen + schreiben | 403 `forbidden` | 404 |
| eigener freigegebener Preis | – | – | `GET /api/org/plan` → `price` |

Wie die übrige Konsole: Nicht-Betreiber 404, ohne MFA 403 `mfa_required`. Jede Handlung (auch Lesen) wird über
`ccm.op_log` protokolliert; Schreiben mit Pflichtgrund, im Protokoll stehen Art, Version/ID, Betreiber und Grund – keine
Beträge. Tabellen sind für `ccm_app`/`ccm_worker` nicht lesbar (RLS FORCE, nur Policy für `ccm_owner`); Zugriff nur über
`ccm.admin_ctl_read`/`ccm.admin_ctl_write` (SECURITY DEFINER, prüfen den Betreiber selbst), den Worker über
`ccm.ctl_collect_due` und den Mandanten über `ccm.org_plan_price` (Mandantenprüfung `org_guard`).

## 2. Verbrauch

Tabellen: `ccm.usage_monthly(org_id, month, metric, dimension, quantity, source, computed_at)`,
`ccm.usage_daily(org_id, day, metric, dimension, quantity, mtd, source, computed_at)` (Tageswert; bei Flussgrößen Zuwachs
des Tages, `mtd` = Monatsstand), `ccm.ctl_org_months(org_id, month, plan_id, addons, org_status, computed_at, frozen, frozen_at)`.

| Kennzahl | Quelle | Art |
|---|---|---|
| `members` (aktive Mitglieder), `contacts`, `mailboxes`, `domains_sending` (Absenderdomains), `domains_mail` (Postfachdomains) | Datenbank | Bestand |
| `storage_attachments_bytes`, `attachments_count`, `storage_media_bytes`, `media_count` | `attachments`, `media` | Bestand |
| `storage_mailboxes_bytes` | `mailboxes.used_bytes` (Mailserver-Abgleich) | Bestand |
| `storage_total_bytes` | Summe der drei Speicherarten | Bestand |
| `emails_sent_regular`, `emails_sent_marketing`, `emails_system_automation`, `emails_system_event`, `emails_system_other`, `emails_received` | `usage_ledger` (Empfänger je Sendung) | Fluss |
| `automation_runs`, `event_mailings`, `attachments_added_count/_bytes`, `migration_bytes`, `migration_messages`, `tracking_events`, `delivery_events` (Webhook) | Datenbank | Fluss |
| `ai_requests`, `ai_tokens_in`, `ai_tokens_out` (gesamt und je Funktion als `dimension`), `translation_tokens` (Funktion `translate`, ein + aus) | `ai_usage` | Fluss |

Zuordnung des Versands (`usage_ledger.kind = 'email_sent'`): Systemmail (`system_mails`, z. B. Double-Opt-in) → `system_other`;
Sendung einer Kampagne → `marketing`; Nachricht einer Automation → `system_automation`; Nachricht einer Veranstaltungsmail →
`system_event`; sonst `regular` (auch gelöschte Sendungen). Testsendungen zählen mit (sie verursachen Kosten).

Quelle `source`: `ledger`, `db`, `ai_usage`, `mailserver` (Postfachgrößen vollständig gemessen), `partial` (nur ein Teil
gemessen – Wert ist die Summe des Gemessenen), `unavailable` (nicht messbar, Wert 0 – **nie geschätzt**). Ohne Postfächer ist
`storage_mailboxes_bytes` eine echte 0 (`db`). `storage_total_bytes` ist `partial`, solange der Postfachanteil nicht
vollständig gemessen ist.

Erfassung (`ccm.ctl_collect_due`, Worker-Runde alle 5 Minuten, je Organisation höchstens einmal je Stunde):
- Offene Vormonate werden einmal endgültig berechnet (Flussgrößen exakt nach Monatsgrenzen UTC) und **eingefroren**; der
  Trigger `ctl_frozen_guard` sperrt danach jede Änderung. Bestände eines Vormonats bleiben auf dem letzten Stand im Monat.
- Laufender Monat wird fortgeschrieben (nur geänderte Zeilen werden geschrieben → idempotent).
- Erster Lauf einer Organisation: Flussgrößen der letzten 12 Monate (ab Anlage) werden nachgerechnet und eingefroren.
- Pilotorganisationen werden genauso erfasst. Beendete Organisationen (`ended`) nicht mehr.
- Fehler je Organisation → `ops_event('controlling','collect_failed', org, 'error')`, die übrigen laufen weiter.
- Sofort berechnen: `POST /api/admin/controlling/collect` (operator_admin, ohne Stundendrossel).

## 3. Einkauf

`ccm.cost_prices` – versioniert über `valid_from` (Datum), nie überschrieben (Trigger `ctl_immutable` → `append_only`).
Gleiches `valid_from` zweimal: die zuletzt angelegte Version gilt.

| `cost_type` | Einheit | `dimension` |
|---|---|---|
| `storage_gb_month` | je GB-Monat (GB = 10^9 Byte, Monatswert = Bestand) | – |
| `mail_regular_1000`, `mail_marketing_1000`, `mail_system_1000`, `mail_received_1000` | je 1000 Mails | – |
| `ai_tokens_in_1m`, `ai_tokens_out_1m` | je 1 Mio. Tokens | Modell (`claude-sonnet-5-5` …) |
| `translation_tokens_1m` | je 1 Mio. Tokens (ein + aus) der Funktion `translate` | – |
| `domain_month`, `mailbox_month` | je Domain bzw. Postfach und Monat | – |
| `payment` | `percent_bp` vom Umsatz + Fixbetrag `unit_price_micros` je Monatszahlung (nur bei Umsatz > 0) | – |
| `infrastructure_month`, `other_month` | Betrag je Monat, Verteilschlüssel `allocation` | frei wählbarer Name |

Ersatzregeln: Marketing- und Systemmails ohne eigenen Preis → Preis für regulären Versand. KI: Modell der Organisation
(`ai_settings.model`), sonst Einstellung `ai_default_model`; ohne Preis für das Modell → Preis ohne Dimension. Gibt es einen
Übersetzungspreis, werden `translate`-Tokens getrennt bewertet und aus den KI-Tokens herausgerechnet. Fehlt ein Preis bei
vorhandener Menge, meldet der Bericht `price_missing` (Kosten 0, nicht geschätzt).

## 4. Geld, Währungen, Rundung

- Geld ist **immer ganzzahlig**: Verkaufspreise, Rechnungen und Berichtswerte in der kleinsten Einheit der Währung
  (`amount_minor`, Nachkommastellen aus `ccm.ctl_currencies`), Einkaufs-Stückpreise in Mikro-Einheiten
  (`unit_price_micros` = 10^-6 der Währungseinheit). Kurse `numeric(24,12)`. Kein float in Datenbank, API oder Oberfläche.
- Wechselkurse `ccm.fx_rates(base, quote, rate, valid_from)`: 1 base = rate quote; fehlt der direkte Kurs, gilt der Kehrwert
  der Gegenrichtung. Stichtag ist das Monatsende (im laufenden Monat heute). Fehlt jeder Kurs → `fx_missing`, Betrag fehlt.
- Berichtswährung: Einstellung `report_currency` (Standard EUR), versioniert.
- Rechenweg: alles exakt in `numeric` (Mikro-Einheiten der Berichtswährung), **gerundet wird je Berichtszeile**
  (Organisation × Kostenart × Dimension) auf die kleinste Einheit der Berichtswährung, kaufmännisch (ab ,5 vom Nullpunkt weg,
  PostgreSQL `round(numeric)`). Summen (je Organisation, Tarif, Kostenart, gesamt) sind Summen der gerundeten Zeilen. Eine
  Rundungsdifferenz bei der Umlage (z. B. 1,01 € auf zwei Organisationen = 2 × 0,51 €) bleibt sichtbar und wird nicht verteilt.
- Marge in Basispunkten: `round(Deckungsbeitrag × 10000 / Umsatz)`; ohne Umsatz `null`.

## 5. Preiswechsel mitten im Monat

Alle Preise (Einkauf, Verkauf, Vereinbarungen, Fixkosten) wirken **tagesanteilig**: Jede Version gilt ab ihrem `valid_from`
bis zum Tag vor der nächsten Version; Kosten = Menge × Σ(Preis × Tage) / Tage des Monats. Für Mengen wird dabei
Gleichverteilung über den Monat angenommen (der Verbrauch ist nur monatsweise exakt bekannt). Berichte werden bei jedem
Abruf neu berechnet: ein nachträglich angelegter Preis mit früherem `valid_from` wirkt rückwirkend – nachvollziehbar, weil
jede Version mit Zeitpunkt, Betreiber und Grund erhalten bleibt.

## 6. Verkauf

- `ccm.plans` und `ccm.addons` sind erweitert (nicht ersetzt): `visibility` (`public` | `private` | `individual`, Standard
  `private`) und `bookable` (per CHECK immer `false`).
- Enthaltene Kontingente sind die bestehenden Tarifgrenzen (`monthly_cap`, `daily_cap`, `max_members`, `max_contacts`,
  `storage_bytes`, `features`) – keine zweite Wahrheit. Individuelle Kontingente weiterhin über `org_limits` und
  Funktions-Overrides.
- Preisversionen `ccm.plan_prices` / `ccm.addon_prices` je Währung, Region (`*`, ISO-Land oder Kennung) und Intervall
  (`month` | `year`, Jahrespreis zählt als 1/12 je Monat). `plan_version` hält die Tarifversion beim Anlegen fest.
- Individuelle Vereinbarungen `ccm.org_price_agreements` (Betrag 0 möglich) ersetzen für ihre Tage den Tarifpreis;
  `active = false` beendet sie. Preisprofil je Organisation `ccm.ctl_org_pricing` (Region, Währung; sonst `*` und
  Berichtswährung). Auswahl der Preisspur: Region der Organisation, sonst `*`; Monatspreis vor Jahrespreis.
- Zusatzpakete zählen voll für den Monat, wenn sie bei der letzten Berechnung des Monats aktiv waren.
- **Freigabe**: Neue Preise sind Entwürfe. `POST …/sales/prices/{plan|addon|agreement}/{id}/release` mit
  `confirm = "RELEASE <id>"` setzt `released_at/released_by` (endgültig). Mandanten sehen in `GET /api/org/plan` → `price`
  nur die **heute gültige** Version und nur, wenn sie freigegeben ist (Vereinbarung vor Tarif); sonst `null`.
- Umsatzstatus im Bericht: `released` (alle verwendeten Preise freigegeben), `calculated` (kalkulatorisch – mindestens einer
  nicht freigegeben), `none` (kein Preis).

## 7. Kosten- und Ergebnisrechnung

`GET /api/admin/controlling/report?month=JJJJ-MM[&org_id=]` (JSON) bzw. `report.csv` (UTF-8 mit BOM, Texte gegen
Formel-Injection mit `'` entschärft, Zahlen unverändert). Je Organisation (alle mit erfasstem Monat):
- direkte Kosten je Kostenart aus Verbrauch × Einkaufspreis,
- **Umlage** der Fix-/sonstigen Kosten je Version nach Schlüssel: `equal` (gleichmäßig auf alle erfassten Organisationen des
  Monats), `storage` (Anteil `storage_total_bytes`), `sending` (Anteil aller versendeten Mails), `direct` (einer
  Organisation); ist die Bezugsgröße aller Organisationen 0, wird gleichmäßig verteilt; ohne erfasste Organisation erscheint
  der Betrag als `unallocated`,
- Zahlungsabwicklung auf den Umsatz,
- Umsatz, Deckungsbeitrag, Marge; Summen je Tarif, je Kostenart und gesamt.

Tatsächliche Kosten: `ccm.provider_invoices` (Anbieter, Referenz, Zeitraum ≤ 400 Tage, Betrag, Währung, Kostenart,
Zuordnung `direct` oder Schlüssel). Der Betrag wird tagesanteilig auf die Monate des Zeitraums verteilt und wie die Umlage
den Organisationen zugeordnet. Bericht: `actual_*`, Abweichung `deviation_minor` (tatsächlich − geschätzt) und
`deviation_bp`. Stornieren (`void`) statt löschen.

## 8. Warnungen

`ccm.ctl_alerts` – höchstens **eine offene** Warnung je Organisation, Art und Kennzahl (Unique-Index); eine erneute Erkennung
erhöht `count`/`last_seen`. Neue Warnung → `ops_event('controlling','alert_<art>', org, 'warn')`. Bestätigen
(`acknowledged`) und Schließen (`closed`, Grund) nur durch operator_admin; für denselben Zeitraum wird eine geschlossene
Warnung nicht erneut angelegt. **Keine Sperren.**

| Art | Regel (Standard, Einstellung versioniert) |
|---|---|
| `unprofitable` | abgeschlossener Monat: Deckungsbeitrag < `min_contribution_minor` (0) oder Marge < `min_margin_bp` (aus); `include_zero_revenue` (an) prüft auch Organisationen ohne Umsatz (Pilot). Geprüft beim Einfrieren. |
| `increase` | Tageswert > `factor_bp` (30000 = 3-fach) × Mittel der Vortage (`window_days` 7, mind. 3 Werte, Vortag vorhanden) bzw. Monatswert > Faktor × Mittel der Vormonate (`window_months` 3); nur ab `min_quantity` (100); Kennzahlen `metrics`. |
| `quota` | Verbrauch ≥ `warn_bp` (8000 = 80 %) der wirksamen Grenze (wie `quota_check`/`effective_limits`: Mitglieder inkl. offener Einladungen, Kontakte, Anhang-Speicher, Mails im Monat inkl. Override); Grenze 0 bei Verbrauch > 0 gilt als ausgeschöpft. |

## 9. SheSlays (Pilot) – was die Migration auf der Live-DB tut

1. Legt den individuellen, nicht buchbaren Tarif **`sheslays-pilot`** an (`visibility = individual`) als Kopie der heute
   wirksamen Grenzen und Funktionen des aktuellen Tarifs der Organisation `sheslays` (sonst von `pilot`).
2. Legt – nur wenn die Organisation `sheslays` existiert und noch keine Vereinbarung hat – eine **kostenlose Vereinbarung**
   (0 EUR/Monat, ab Anlagemonat, **nicht freigegeben**) an. Damit erscheint SheSlays im Bericht mit Umsatz 0
   (kalkulatorisch) und vollen Kosten.
3. **Ändert die Tarifzuordnung nicht.** Grund: Spätere Migrationen ergänzen Funktionen ausdrücklich am Tarif `pilot`
   (`WHERE plan_id = 'pilot'`). Nach einer Umstellung würde SheSlays davon abgekoppelt und der Funktionsumfang könnte sich
   künftig unbemerkt unterscheiden. Die Zuordnung ist ein bewusster Betreiberschritt (siehe 10.).

## 10. Schritte für Lars (Betreiber, nach dem Deploy)

1. **Einkaufspreise eintragen** (Konsole → Controlling → Einkauf, je mit Grund): Speicher je GB-Monat, Versand je 1000
   (regulär, optional Marketing/System/Empfang), KI je 1 Mio. Tokens ein/aus je Modell, ggf. Übersetzung, Domains,
   Postfächer, Zahlungsabwicklung (% + fix), Infrastruktur-Fixkosten mit Verteilschlüssel, sonstige Kosten.
2. **Wechselkurse** für jede Einkaufswährung ≠ Berichtswährung (z. B. USD→EUR, VND→EUR) eintragen; Berichtswährung prüfen.
3. **Verkaufspreise** je Tarif/Zusatzpaket als Entwurf anlegen, Sichtbarkeit setzen. Erst wenn sie gegenüber Kunden gelten
   sollen: **freigeben** (`RELEASE <id>`). Vorher sieht kein Mandant einen Preis.
4. **SheSlays**: Vereinbarung prüfen (0 EUR, Entwurf) und bei Bedarf freigeben. Tarif `sheslays-pilot` nur zuordnen
   (`POST /api/admin/orgs/sheslays/plan`), wenn Grenzen und Funktionen identisch zu `pilot` sind und künftige
   `pilot`-Erweiterungen bewusst nachgezogen werden – sonst bei `pilot` bleiben (Bericht und Vereinbarung funktionieren so).
5. Schwellen für Warnungen bei Bedarf anpassen (Einstellungen).
6. Nach einer Stunde: Verbrauch aller Organisationen prüfen (Worker füllt die Monate, erster Lauf rechnet 12 Monate nach).

## 11. Offene Punkte

- Postfachgrößen kommen nur mit Mailserver-Abgleich (`w_domains`); bis dahin `unavailable`/`partial`.
- Versanddomains zählen Absenderdomains (`sender_identities.domain`) und Postfachdomains getrennt; dieselbe Domain in beiden
  zählt zweimal (Kostenart `domain_month` gilt für beide).
- Zuordnung des Versands zu Veranstaltungen über `event_mailings.message_id`; Erinnerungen ohne Nachricht zählen nicht.
- Webhook-Ereignisse zählen nur zugeordnete (`delivery_events.org_id`).
- Rückwirkende Preisänderungen ändern gespeicherte Berichte nicht – es gibt keine; Berichte werden immer neu berechnet.
