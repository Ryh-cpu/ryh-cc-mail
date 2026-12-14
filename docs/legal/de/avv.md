---
doc_key: avv
version: 0.1.0
language: de
status: draft
title: "Auftragsverarbeitungsvertrag (AVV) nach Art. 28 DSGVO – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung; ersetzt keine anwaltliche Prüfung. Vorlage für die automatische Erzeugung je
> Organisation (Platzhalter siehe `docs/legal/PLATZHALTER.md`).

**zwischen**

{{org_name}} ({{org_legal_form}}), {{org_address}}, {{org_country}}, Register/Kennung {{org_register}}, vertreten durch
{{org_representative}} – „Verantwortlicher“ bzw. „Kunde“ –

**und**

Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Deutschland, Amtsgericht Frankfurt am Main HRB 143014,
vertreten durch den Geschäftsführer Lars Kurjo – „Auftragsverarbeiterin“ bzw. „Betreiberin“.

Organisation in der Plattform: `{{org_id}}`. Vertragsdatum: {{contract_date}}. AVV-Version: {{doc_version}}.

## 1. Gegenstand und Geltung

1.1 Die Auftragsverarbeiterin verarbeitet personenbezogene Daten im Auftrag des Verantwortlichen bei der Bereitstellung der
Plattform RyhCC Mail nach dem Hauptvertrag (AGB, Abonnementbedingungen bzw. Pilotvereinbarung).

1.2 Dieser AVV konkretisiert die Pflichten nach Art. 28 Abs. 3 DSGVO. Bei Widersprüchen geht er in Datenschutzfragen dem
Hauptvertrag vor; Sonderbedingungen der Organisation (Anlage 4) gehen nur vor, soweit sie ausdrücklich vom AVV abweichen.

1.3 Hat der Verantwortliche seinen Sitz außerhalb der EU, gilt dieser AVV zusätzlich als Vertrag über die Datenverarbeitung im
Sinne des dort anwendbaren Rechts (für Vietnam siehe Ziffer 14).

## 2. Art, Zweck und Dauer der Verarbeitung

2.1 Art, Zweck, Datenkategorien und Betroffene beschreibt Anlage 1.

2.2 Die Verarbeitung dauert so lange wie der Hauptvertrag zuzüglich der Fristen nach Ziffer 10.

## 3. Weisungen

3.1 Die Auftragsverarbeiterin verarbeitet Daten nur auf dokumentierte Weisung des Verantwortlichen, auch hinsichtlich
Übermittlungen in Drittländer, es sei denn, sie ist gesetzlich zur Verarbeitung verpflichtet; dann teilt sie dies vorab mit,
soweit zulässig.

3.2 Weisungen sind insbesondere die Konfiguration und Bedienung der Plattform durch berechtigte Benutzer des Verantwortlichen
(z. B. Versand, Import, Löschen, „Kontakt vergessen“, Aufbewahrungsrichtlinie, KI- und Tracking-Einstellungen) sowie Weisungen
in Textform an {{org_contact_email}} bzw. support@ryh.de.

3.3 Hält die Auftragsverarbeiterin eine Weisung für rechtswidrig, informiert sie den Verantwortlichen unverzüglich und darf die
Ausführung bis zur Bestätigung aussetzen.

## 4. Vertraulichkeit

Die Auftragsverarbeiterin setzt nur Personen ein, die zur Vertraulichkeit verpflichtet sind oder einer gesetzlichen
Verschwiegenheitspflicht unterliegen. [OFFEN: schriftliche Vertraulichkeitsverpflichtung der eingesetzten Personen
nachweisen.]

## 5. Sicherheit der Verarbeitung

5.1 Die Auftragsverarbeiterin trifft die technischen und organisatorischen Maßnahmen nach Art. 32 DSGVO gemäß Anlage 2 (`tom`).

5.2 Maßnahmen dürfen weiterentwickelt werden, solange das Schutzniveau nicht unterschritten wird. Wesentliche Änderungen werden
dokumentiert.

## 6. Unterauftragsverarbeiter

6.1 Der Verantwortliche erteilt die allgemeine Genehmigung zum Einsatz der in Anlage 3 (`subprocessors`) genannten
Unterauftragsverarbeiter.

6.2 Über beabsichtigte Änderungen informiert die Auftragsverarbeiterin mindestens {{subprocessor_notice_days}} Tage vorher in
Textform. Der Verantwortliche kann aus wichtigem datenschutzrechtlichem Grund widersprechen; kommt keine Einigung zustande, kann
er den betroffenen Dienst bzw. den Vertrag kündigen. [OFFEN: Frist, Vorschlag 30 Tage.]

6.3 Die Auftragsverarbeiterin verpflichtet Unterauftragsverarbeiter vertraglich auf ein gleichwertiges Schutzniveau (Art. 28
Abs. 4 DSGVO) und haftet für deren Verschulden.

6.4 Funktionen mit eigenem Unterauftragsverarbeiter, die standardmäßig ausgeschaltet sind (KI), werden erst mit der
Aktivierung durch den Verantwortlichen genutzt.

## 7. Unterstützung bei Betroffenenrechten

7.1 Die Plattform stellt dem Verantwortlichen Funktionen bereit, mit denen er Betroffenenrechte selbst erfüllen kann:
Kontaktdaten einsehen und berichtigen, Einwilligungsverlauf mit Nachweis, Export (Kontakte als CSV, Organisationsexport),
„Kontakt vergessen“ (löscht den Kontakt und pseudonymisiert die Adresse im Versandverlauf; die Sperre bleibt als Hashwert),
Abmeldung und Widerspruch gegen Messung.

7.2 Geht ein Antrag bei der Auftragsverarbeiterin ein, leitet sie ihn unverzüglich weiter und beantwortet ihn nicht selbst.

## 8. Meldung von Verletzungen des Schutzes personenbezogener Daten

8.1 Die Auftragsverarbeiterin meldet dem Verantwortlichen eine Verletzung unverzüglich nach Kenntnis, angestrebt innerhalb von
{{breach_notice_hours}} Stunden, an {{org_security_contact}}. [OFFEN: Frist; Vorschlag 24 Stunden, damit der Verantwortliche die
72-Stunden-Fristen nach Art. 33 DSGVO und Art. 23 PDPL (Vietnam) einhalten kann.]

8.2 Die Meldung enthält, soweit bekannt, die Angaben nach Art. 33 Abs. 3 DSGVO; fehlende Angaben werden nachgereicht.

8.3 Meldungen an Behörden und Betroffene obliegen dem Verantwortlichen; die Auftragsverarbeiterin unterstützt.

## 9. Weitere Unterstützungspflichten

Die Auftragsverarbeiterin unterstützt den Verantwortlichen bei Datenschutz-Folgenabschätzungen, vorherigen Konsultationen und
– bei vietnamesischen Verantwortlichen – bei der Folgenabschätzung für die Verarbeitung und der Folgenabschätzung für die
grenzüberschreitende Übermittlung (Ziffer 14) durch Bereitstellung der erforderlichen Informationen (u. a. Anlagen 1–3,
Datenflussbeschreibung). [OFFEN: Vergütung des Aufwands.]

## 10. Löschung und Rückgabe nach Vertragsende

10.1 Der Verantwortliche kann seine Daten bis zum Vertragsende exportieren.

10.2 Mit Vertragsende wird die Organisation beendet (Versand gesperrt, Sitzungen und Einladungen beendet). Nach
{{post_contract_deletion_days}} Tagen löscht die Auftragsverarbeiterin die Daten, sofern keine gesetzliche Pflicht zur
Speicherung besteht. Die Löschung wird dokumentiert. [OFFEN: Frist; das endgültige Löschen ist derzeit ein manueller,
dokumentierter Betreiberschritt – siehe ARCHITEKTUR-ABGLEICH.]

10.3 Datensicherungen werden nicht gezielt bereinigt, sondern laufen nach ihrer Aufbewahrungszeit ab (täglich 14 Tage, vor
Updates 30 Tage); bis dahin sind sie gegen Zugriff geschützt.

10.4 Hashwerte der Sperrliste und das Sicherheitsprotokoll können zur Nachweisführung länger aufbewahrt werden. [OFFEN:
Zulässigkeit und Frist.]

## 11. Nachweise und Kontrollen

11.1 Die Auftragsverarbeiterin stellt die zum Nachweis erforderlichen Informationen bereit (insbesondere diesen AVV, die TOM,
das Unterauftragsverarbeiter-Verzeichnis und Auszüge des Sicherheitsprotokolls der Organisation).

11.2 Kontrollen vor Ort oder durch beauftragte Prüfer sind nach Anmeldung mit angemessener Frist (mindestens
{{notice_period_days}} Tage), während der Geschäftszeiten und unter Wahrung der Vertraulichkeit anderer Kunden möglich.

11.3 Die Auftragsverarbeiterin verfügt derzeit über **keine** Zertifizierung (z. B. ISO 27001, SOC 2) und behauptet keine.

## 12. Übermittlungen in Drittländer

12.1 Übermittlungen an Unterauftragsverarbeiter außerhalb des EWR erfolgen nur auf Grundlage von Art. 44 ff. DSGVO
(Angemessenheitsbeschluss einschließlich EU-US Data Privacy Framework, Standardvertragsklauseln nach Durchführungsbeschluss (EU)
2021/914 oder andere geeignete Garantien). Einzelheiten in Anlage 3.

12.2 Hat der Verantwortliche seinen Sitz in einem Drittland ohne Angemessenheitsbeschluss (z. B. Vietnam), erfolgt die
Rückübermittlung an ihn auf Grundlage der Standardvertragsklauseln Modul 4 (Auftragsverarbeiter an Verantwortlichen), die als
Anlage 5 Bestandteil dieses AVV werden. [OFFEN: Erforderlichkeit und Ausgestaltung anwaltlich prüfen.]

## 13. Haftung

Es gilt Art. 82 DSGVO. Im Übrigen gelten die Haftungsregeln des Hauptvertrags.

## 14. Zusatz für Verantwortliche mit Bezug zu Vietnam

14.1 Verarbeitet der Verantwortliche personenbezogene Daten im Anwendungsbereich des Gesetzes Nr. 91/2025/QH15 über den Schutz
personenbezogener Daten (PDPL, in Kraft seit 01.01.2026) und der Verordnung Nr. 356/2025/ND-CP, gilt ergänzend:

a) Der Verantwortliche ist „Bên kiểm soát dữ liệu cá nhân“ (Verantwortlicher), die Auftragsverarbeiterin „Bên xử lý dữ liệu cá
nhân“ (Auftragsverarbeiter) im Sinne von Art. 2 PDPL. Die Auftragsverarbeiterin verarbeitet nur nach diesem Vertrag.

b) Die Nutzung der außerhalb Vietnams betriebenen Plattform ist eine grenzüberschreitende Übermittlung. Die Erstellung und
Einreichung der Folgenabschätzung für die grenzüberschreitende Übermittlung bei der zuständigen Behörde des Ministeriums für
öffentliche Sicherheit (A05) obliegt dem Verantwortlichen; die Auftragsverarbeiterin liefert die nötigen Angaben (Ziffer 9).
[OFFEN: Rollen- und Pflichtenverteilung anwaltlich nach vietnamesischem Recht prüfen; siehe `docs/legal/VIETNAM-SHESLAYS.md`.]

c) Einwilligungen nach Art. 9 PDPL holt der Verantwortliche ein und weist sie nach; die Plattform speichert Zeitpunkt, Methode,
Textversion und Nachweis.

d) Verletzungen meldet die Auftragsverarbeiterin nach Ziffer 8, damit der Verantwortliche die Meldefrist von 72 Stunden an A05
einhalten kann.

e) Die Auftragsverarbeiterin arbeitet, soweit rechtlich zulässig, mit den zuständigen vietnamesischen Behörden zusammen und
informiert den Verantwortlichen über Anfragen, soweit zulässig. [OFFEN: Konflikt mit EU-Recht bei Behördenanfragen prüfen.]

## 15. Schlussbestimmungen

15.1 Es gilt das Recht des Hauptvertrags; Ziffer 14 und zwingendes Datenschutzrecht bleiben unberührt.

15.2 Änderungen bedürfen der Textform. Die {{governing_language}} Fassung ist maßgeblich. [OFFEN: Rangfolgeklausel der
Sprachfassungen prüfen.]

## Anlage 1 – Beschreibung der Verarbeitung

| Merkmal | Inhalt |
|---|---|
| Zwecke | {{processing_purposes}} – Standard: Bereitstellung einer E-Mail- und Kommunikationsplattform: Versand und Empfang von E-Mails, Verwaltung von Kontakten und Einwilligungen, Newsletter/Kampagnen, Automationen, Veranstaltungsmails, Formulare, Präferenzcenter, Statistik, Zusammenarbeit, ggf. Postfächer/Webmail und KI-Hilfen |
| Betroffene | {{data_subject_categories}} – Standard: Kontakte des Kunden (Kunden, Interessenten, Abonnenten, Geschäftspartner, Gäste), Empfänger und Absender von E-Mails, Benutzer (Mitarbeitende) des Kunden |
| Datenkategorien | {{data_categories}} – Standard: Stammdaten (Name, E-Mail, Telefon, Sprache, Felder nach Wahl des Kunden), Einwilligungs- und Abmeldedaten (Zeitpunkt, Methode, Textversion, gekürzte IP, Nachweis), Kommunikationsinhalte (Betreff, Text, Anhänge), Versand- und Zustelldaten (Status, Bounces, Beschwerden), Messdaten falls aktiviert (aggregierte Zähler; bei `per_recipient` empfängerbezogene Öffnungen/Klicks ohne IP/User-Agent), Nutzungs- und Protokolldaten der Benutzer |
| Besondere Kategorien (Art. 9 DSGVO) | nicht vorgesehen; der Kunde verarbeitet solche Daten nicht ohne gesonderte Vereinbarung |
| Freigeschaltete Module | {{enabled_modules}} |
| Messung | {{tracking_mode}} |
| KI | {{ai_enabled}} (Version KI-Bestätigung: {{ai_dpa_version}}) |
| Aufbewahrung | Papierkorb {{retention_trash_days}} Tage; Unterhaltungen {{retention_mail_years}} Jahre; Kampagneninhalte {{retention_campaign_years}} Jahre; im Übrigen `retention` |
| Ort der Verarbeitung | Server ryh-ccmail-01 [ZU BESTÄTIGEN: Anbieter und Standort; Repository deutet auf Hetzner hin] sowie Unterauftragsverarbeiter nach Anlage 3 |

## Anlage 2 – Technische und organisatorische Maßnahmen

Dokument `tom` in der bei Vertragsschluss gültigen Version.

## Anlage 3 – Unterauftragsverarbeiter

Dokument `subprocessors` in der bei Vertragsschluss gültigen Version.

## Anlage 4 – Sonderbedingungen der Organisation

{{special_terms_ref}} (Dokument `special_terms`), soweit vereinbart.

## Anlage 5 – Standardvertragsklauseln (nur bei Verantwortlichen in Drittländern ohne Angemessenheitsbeschluss)

[OFFEN: SCC Modul 4 nach Durchführungsbeschluss (EU) 2021/914 mit ausgefüllten Anhängen beifügen.]

## Unterschriften

| Verantwortlicher | Auftragsverarbeiterin |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | {{operator_signatory_name}}, {{operator_signatory_role}} |
| Ort/Datum: {{contract_place}}, {{contract_date}} | Ort/Datum: {{contract_place}}, {{contract_date}} |
