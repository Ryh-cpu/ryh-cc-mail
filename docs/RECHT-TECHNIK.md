# Recht – technische Umsetzung (Strang „legal“)

Stand: Migration `core/sql/199_legal.sql`, Router `core/ccm/r_legal.py`, `core/ccm/r_privacy.py`, Worker `core/ccm/w_legal.py`,
Vertrag `api/fragments/legal.yaml`, Import `tools/legal-import`. Die Rechtstexte liegen als Entwürfe in `docs/legal/<sprache>/`.

## Grundsätze

- Nichts wird automatisch freigegeben, veröffentlicht, angenommen, unterzeichnet oder gegengezeichnet. Jeder Statuswechsel nur durch
  `operator_admin` mit MFA, Pflichtgrund und Audit (`ccm.op_log`); Veröffentlichung/Gegenzeichnung zusätzlich mit Bestätigungstext.
- Kein Versand an Kunden: Vorfallhinweise erscheinen nur in der App, nachdem der Betreiber sie freigegeben hat.
- Mandantentrennung über RLS; Mandanten lesen Dokumente nur ab `published`. Audit ohne Inhalte und Adressen, IPs gekürzt.
- Die Migration ist wiederholbar, legt keine Dokumente/Annahmen/Verträge an und ändert keine Modi (Test
  `test_migration_rerun_keeps_modes_and_releases_nothing`).

## Datenmodell (Schema `ccm`)

| Tabelle | Zweck | Schutz |
|---|---|---|
| `legal_documents` | Register je (doc_key, version, language); Frontmatter, Text, SHA-256 | Inhalt nur im Entwurf änderbar; Übergänge per Trigger; Löschen nur Entwurf |
| `legal_requirements` | Was für `legal_ready` nötig ist (agb, datenschutz annehmen; avv Vertrag; Unterauftragsverarbeiterliste zur Kenntnis; pilot_agreement für Tarif pilot) | nur System |
| `legal_acceptances` | Click-wrap/Kenntnisnahme: Version, Hash, Rolle, Unterzeichner (Name, Funktion, E-Mail), gekürzte IP, UA-Hash | append-only, RLS |
| `legal_contracts` | Individuelle Verträge (avv, pilot_agreement): Text, Hash, Quellen, Status draft→signed_customer→countersigned→terminated (superseded für ersetzte Entwürfe) | Text unveränderlich; Gegenzeichnung/Beendigung nur über Betreiberfunktionen |
| `legal_contract_fields` | Vertragsangaben je Organisation (Platzhalter aus `docs/legal/PLATZHALTER.md`, z. B. Vergütung, Pilotzeitraum) | nur Betreiber |
| `legal_org_terms` | Individuelle Bedingungen/Anlagen (Text und/oder PDF ≤ 5 MB) | unveränderlich ab published; Mandant sieht nur published+ |
| `legal_subprocessors` / `_history` / `_lists` | Unterauftragsverarbeiter versioniert, Historie, veröffentlichte Listen (Snapshot + Hash) | Historie und Listen append-only |
| `dsr_deadlines`, `dsr_requests` | Betroffenenanfragen: Adresse nur als Hash + verschlüsselt (AAD `dsr:<id>`), Frist je Rechtsordnung (eu/vn/other = 30 Tage, Betreiber pflegt) | RLS |
| `consent_text_versions` | Wortlaut je Textversion (Nachweis zu `consents.text_version`) | append-only |
| `consent_evidence_archive` | Minimierter Einwilligungsnachweis nach Löschen eines Kontakts (Hash, Zweck, Status, Methode, Textversion, Quelle, Nachweis-Hash, Zeitpunkt) | nur System; Löschung nach ≥ 365 Tagen durch Worker |
| `retention_catalog` | Bericht, welche Frist welcher Job durchsetzt (keine doppelten Löschjobs) | nur System |
| `security_incidents` | Vorfälle mit 72-h-Frist, Kundenhinweis erst nach Freigabe | nur Betreiber |
| `support_access_grants` | Befristete Zustimmung der Organisation zu inhaltlichem Support-Zugriff (≤ 7 Tage, widerrufbar) | RLS |

Erweiterungen bestehender Tabellen (additiv): `contacts.processing_restricted`, `contacts.restricted_at`; `consents.purpose` erlaubt
zusätzlich `tracking` (Messungs-Einwilligung als eigener Zweck); Trigger `consents_archive` (am Kontakt, vor dem Löschen),
`automation_runs_restricted`, `suppressions_restriction_guard`, `orgs_legal_gate`.

## Gate `legal_ready`

`ccm.legal_ready(org)` ist wahr, wenn alle aktiven Anforderungen erfüllt sind (jeweils aktuellste veröffentlichte Version).
Der Trigger `orgs_legal_gate` prüft nur den **Übergang** auf `sending_mode = 'live'` bzw. `marketing_enabled = true` – zusätzlich zu den
bestehenden Bedingungen. Bestehende Organisationen (z. B. sheslays) behalten ihren Zustand; Superuser-Sitzungen (psql-Wartung) sind
ausgenommen, deshalb prüfen `deploy/ops/set-mode.sh` und `deploy/ops/marketing.sh` ausdrücklich mit `ccm.legal_assert_ready`.

## Dokumente

- Import: `tools/legal-import` (Server, psql) oder `POST /api/admin/legal/documents/import`. Immer `draft`; gleicher Hash → `unchanged`,
  geänderter Entwurf → `updated`, veröffentlichte Version mit anderem Text → 409 `conflict` (neue Version im Frontmatter nötig).
  Getestet gegen alle 48 Dateien aus `docs/legal` (Kopie unter `core/tests/fixtures/legal`, da nur `core/` ins Test-Image kommt).
- Lebenszyklus: draft → review → approved → published (Bestätigung `PUBLISH <doc_key> <version> <language>`) → in_force (Worker, ab
  `valid_from`, nur published) → superseded (Worker, wenn eine neuere Version in Kraft tritt) → archived.
- PDF: reportlab 4.2.5 (`invariant=1`, deterministisch), SHA-256 im Fuß und in den Metadaten, Entwürfe mit Wasserzeichen ENTWURF.

## Verträge (AVV, Pilotvereinbarung)

Text = veröffentlichte Vorlage + bei AVV Anlage TOM + Anlage Unterauftragsverarbeiterliste (aktuelle Liste) + veröffentlichte
individuelle Bedingungen. Platzhalter `{{name}}` werden gefüllt aus: Systemdaten (Organisation, Tarif, Grenzen, Aufbewahrung,
Messung, KI, Absenderdomain, Module, Versionen) < Vertragsangaben des Betreibers (`contract-fields`) < Angaben im Aufruf
(Legal Center: controller, address, signatory, contact; `fields` – Mandant nur Kundenfelder). Fehlt ein Wert: Vorschau markiert
`[name]`, Speichern → 422 mit `details.missing`. Unterschrift der Organisation nur mit `org.security`, gleichem Hash, gleichem
Namen und Bestätigung der Vertretungsbefugnis; Gegenzeichnung nur durch `operator_admin` (`COUNTERSIGN <id>`).

## Betroffenenrechte

`/api/privacy/requests` erfasst Anfragen (Art. 15–21 DSGVO; Vietnam Dekret 13/2023 entsprechend) und führt sie über die bestehenden
Endpunkte aus: Auskunft/Übertragbarkeit → `GET /api/contacts/{id}/data-export` (ergänzt), Berichtigung → `PATCH /api/contacts/{id}`,
Löschung → `POST /api/contacts/{id}/forget` (+ Einladungen ohne Kontakt, Sperre per Hash), Widerspruch → Widerruf + Marketing-Sperre +
Messungs-Widerspruch, Einschränkung → Kennzeichen (kein Versand, keine neue Automation, Sperre nicht über die Sperrliste aufhebbar).
Worker warnt 7 Tage vor Fristende und bei Überschreitung (Betriebsereignis, kein Versand). Adressen abgeschlossener Anfragen werden
nach 1095 Tagen entfernt.

## Gefundene Lücken und Behebung

| Bereich | Lücke | Behebung |
|---|---|---|
| Export | Telefon, Position, Abteilung, Geburtstag, Zeitzone, Notizen, Formulareingänge, Automationen, Einladungen, Umfrageantworten, Messereignisse, Messungs-Widerspruch, Segmente, Listen, Anfragen fehlten | `ccm.privacy_export_extras` (SECURITY DEFINER, da ccm_app einige Tabellen nicht lesen darf), additiv im Export |
| Löschung | Einladungen per Adresse ohne Kontakt blieben | `ccm.privacy_erase_extras` |
| Löschung | Einwilligungsnachweis ging mit dem Kontakt verloren | `consent_evidence_archive` (minimiert, ≥ 1 Jahr) |
| Marketing | Manuelle Einwilligung ohne strukturierten Nachweis | `POST /api/privacy/consents` (Quelle, Datum, Textversion, Nachweis-Hash, „ohne DOI“); Verschärfung des alten Endpunkts als Patch `docs/patches/legal-consent-evidence.patch` (brechend) |
| Marketing | Messungs-Einwilligung nicht getrennt | Zweck `tracking` in `consents` |
| KI | Eingeschränkte Personen könnten an den KI-Anbieter gehen | `ccm.privacy_ai_blocked`; Einbau als Patch `docs/patches/legal-ai-restricted.patch` |
| KI | `ai_dpa` wirkte bestätigt | `contract_status: "unconfirmed"`, `retention_confirmed`/`training_exclusion_confirmed: false`, vorsichtiger Hinweis |
| Aufbewahrung | `audit_retention_days` ohne Wirkung | im Aufbewahrungsbericht ausgewiesen; Protokoll wird nie gelöscht (Hash-Kette), Mindestfrist damit erfüllt – echtes Kürzen bräuchte eine Entscheidung |

## Betrieb

- Worker `w_legal.legal_round` alle 10 Minuten (Rolle ccm_worker, nur `ccm.legal_worker_round()`).
- Schriften: DejaVu, falls im Image vorhanden, sonst Vera (ohne vietnamesische Sonderzeichen) – für vi-PDFs `fonts-dejavu-core` ins Image.
- Domain `legal.ccmail.beryh.com` ist nur Information im Text; keine DNS-Änderung durch diesen Strang.
