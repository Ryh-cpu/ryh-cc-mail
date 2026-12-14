# Platzhalter der Vertragsvorlagen (RyhCC Mail)

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.** Stand 2026-12-14.

Alle Vorlagen unter `docs/legal/<sprache>/<doc_key>.md` verwenden ausschließlich die folgenden Platzhalter in der Form
`{{name}}` (Kleinbuchstaben, Unterstrich, keine Leerzeichen). Das technische Vertragsmanagement ersetzt sie je Organisation.
Nicht ersetzte Platzhalter dürfen in einem erzeugten Dokument nicht stehen bleiben (Prüfung vor Ausgabe empfohlen).

Kennzeichnungen im Fließtext, die **keine** Platzhalter sind und nicht automatisch ersetzt werden dürfen:
`[OFFEN: …]` (Klärung durch Lars/Anwalt nötig), `[ENTWURF – …]` (Vorbehalt), `[ZU BESTÄTIGEN: …]` (technische Angabe, die der
Betreiber bestätigen muss).

## 1. Angaben der Betreiberin (fest im Text, keine Platzhalter)

Die Angaben der Keyperion Germany GmbH stehen als fester Text in den Dokumenten (Quelle: https://legal.beryh.com/impressum,
abgerufen 2026-12-14). Ändern sie sich, wird eine neue Dokumentversion erstellt. Fehlende Angaben (USt-IdNr., Aufsichtsbehörde,
Abuse-/Sicherheitskontakt) sind als `[OFFEN: …]` markiert.

## 2. Organisation (Kunde)

| Platzhalter | Bedeutung | Quelle im System (Vorschlag) | Pflicht in |
|---|---|---|---|
| `{{org_id}}` | technische Kennung der Organisation (Slug) | `ccm.orgs.org_id` | alle Verträge |
| `{{org_name}}` | vollständige Firma des Kunden | `ccm.orgs.legal_name` | alle Verträge |
| `{{org_legal_form}}` | Rechtsform (z. B. GmbH, Công ty TNHH) | manuell | avv, pilot_agreement |
| `{{org_address}}` | Anschrift (Straße, PLZ, Ort) | `ccm.orgs.legal_address` | alle Verträge |
| `{{org_country}}` | Sitzstaat | manuell | avv, pilot_agreement |
| `{{org_register}}` | Register/Registernummer bzw. Unternehmenskennung (VN: mã số doanh nghiệp) | manuell | avv, pilot_agreement |
| `{{org_tax_id}}` | Steuer-/USt-Kennung des Kunden | manuell | subscription_terms |
| `{{org_representative}}` | gesetzliche Vertretung | manuell | avv, pilot_agreement |
| `{{org_contact}}` | Ansprechperson (Name, Funktion) | manuell | alle Verträge |
| `{{org_contact_email}}` | E-Mail der Ansprechperson | manuell | alle Verträge |
| `{{org_privacy_contact}}` | Datenschutzkontakt / DSB / VN-Datenschutzverantwortliche Stelle | manuell | avv |
| `{{org_security_contact}}` | Kontakt für Sicherheitsvorfälle beim Kunden | manuell | avv, security_policy |
| `{{signatory_name}}` | unterzeichnende Person des Kunden | Vertragsmanagement | avv, pilot_agreement, special_terms |
| `{{signatory_role}}` | Funktion der unterzeichnenden Person | Vertragsmanagement | dto. |
| `{{operator_signatory_name}}` | unterzeichnende Person der Betreiberin | Vertragsmanagement | dto. |
| `{{operator_signatory_role}}` | Funktion (z. B. Geschäftsführer) | Vertragsmanagement | dto. |

## 3. Vertrag und Tarif

| Platzhalter | Bedeutung | Quelle (Vorschlag) |
|---|---|---|
| `{{contract_date}}` | Datum des Vertragsschlusses | Vertragsmanagement |
| `{{contract_place}}` | Ort des Vertragsschlusses (optional) | Vertragsmanagement |
| `{{contract_start}}` | Beginn der Leistungen | Vertragsmanagement |
| `{{plan_name}}` | Tarifname | `ccm.plans.name` / `orgs.plan_id` |
| `{{plan_limits}}` | Grenzen des Tarifs (Mitglieder, Kontakte, Speicher, E-Mails/Monat) | `ccm.plans` |
| `{{fee_amount}}` | Vergütung (Betrag) | RyhPay / manuell |
| `{{currency}}` | Währung | manuell |
| `{{billing_interval}}` | Abrechnungszeitraum (monatlich/jährlich) | manuell |
| `{{payment_terms_days}}` | Zahlungsziel in Tagen | manuell |
| `{{term_months}}` | Mindestlaufzeit in Monaten | manuell |
| `{{notice_period_days}}` | Kündigungsfrist in Tagen | manuell |
| `{{special_terms_ref}}` | Kennung/Version der Sonderbedingungen der Organisation | `special_terms` |
| `{{special_terms_list}}` | Liste der vereinbarten Abweichungen | `special_terms` |
| `{{special_term_n_ref}}`, `{{special_term_n_text}}`, `{{special_term_n_period}}` | je Abweichung n = 1, 2, … (betroffene Ziffer, Text, Geltungszeitraum); Tabelle beliebig erweiterbar | `special_terms` |
| `{{doc_version}}` | Version des erzeugten Dokuments | Frontmatter `version` |
| `{{avv_version}}` | Version des zugrunde liegenden AVV | Frontmatter `avv.version` |
| `{{ai_dpa_version}}` | Version des KI-Bestätigungstexts | `core/ccm/ai.py` `DPA_VERSION` (derzeit `2026-12-ai-1`) |

## 4. Pilot

| Platzhalter | Bedeutung |
|---|---|
| `{{pilot_start}}` | Beginn der Pilotphase |
| `{{pilot_end}}` | Ende der Pilotphase |
| `{{pilot_duration_days}}` | Laufzeit in Tagen (Vorschlag 90, **vorbehaltlich Bestätigung durch Lars**) |
| `{{pilot_fee}}` | „kostenfrei“ oder individuelle Vergütung |
| `{{test_recipients}}` | Liste der freigegebenen Testempfänger (höchstens drei, siehe `set-mode.sh test-add`) |
| `{{sending_domain}}` | Versand-Subdomain (bei SheSlays `notify.sheslays.com.vn`) |
| `{{reply_to}}` | Antwortadresse (bei SheSlays derzeit `hallo@sheslays.com.vn`, Entscheidung E1 offen) |

## 5. Verarbeitung (Anlage 1 AVV)

| Platzhalter | Bedeutung | Vorbelegung |
|---|---|---|
| `{{processing_purposes}}` | Zwecke | siehe AVV Anlage 1, Standardtext |
| `{{data_subject_categories}}` | Kategorien betroffener Personen | siehe AVV Anlage 1 |
| `{{data_categories}}` | Datenkategorien | siehe AVV Anlage 1 |
| `{{enabled_modules}}` | freigeschaltete Module (Versand, Marketing, Posteingang, Postfächer, KI, Tracking …) | `GET /api/features` |
| `{{tracking_mode}}` | `off` / `aggregate` / `per_recipient` | `ccm.tracking_settings.mode` |
| `{{ai_enabled}}` | KI ja/nein | `ccm.ai_settings.enabled` |
| `{{retention_trash_days}}` | Papierkorbfrist | `ccm` Aufbewahrung (`trash_days`, Standard 30) |
| `{{retention_mail_years}}` | Aufbewahrung Unterhaltungen (Jahre) | `mail_years` |
| `{{retention_campaign_years}}` | Aufbewahrung Kampagneninhalte (Jahre) | `campaign_years` |
| `{{post_contract_deletion_days}}` | Löschfrist nach Vertragsende | [OFFEN: Frist festlegen] |
| `{{breach_notice_hours}}` | Meldefrist Betreiberin → Kunde bei Datenschutzverletzungen | [OFFEN: Vorschlag 24] |
| `{{subprocessor_notice_days}}` | Ankündigungsfrist neuer Unterauftragsverarbeiter | [OFFEN: Vorschlag 30] |

## 6. Recht und Sprache

| Platzhalter | Bedeutung |
|---|---|
| `{{governing_language}}` | maßgebliche Sprachfassung (Vorschlag: Deutsch; [OFFEN]) |
| `{{jurisdiction}}` | Gerichtsstand (Vorschlag: Frankfurt am Main; [OFFEN]) |
| `{{support_hours}}` | Supportzeiten |
| `{{support_channel}}` | Supportweg (In-App `POST /api/support`, E-Mail) |
