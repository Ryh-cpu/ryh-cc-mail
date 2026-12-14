# Grenzüberschreitende Datenverarbeitung für SheSlays (Vietnam) – Analyse

> **ENTWURF – rechtlich zu prüfen.** Stand 2026-12-14. Keine Rechtsberatung. Die Analyse beruht auf einer **nicht amtlichen
> englischen Übersetzung** des PDPL (LuatVietnam) und auf **Sekundärquellen** zur Verordnung 356/2025/ND-CP (EY Vietnam); die
> amtlichen Texte waren nicht abrufbar (`QUELLEN.md` Abschn. 4). Vor Freischaltung echter Daten ist eine Prüfung durch eine in
> Vietnam zugelassene Kanzlei erforderlich.

## 1. Sachverhalt (aus dem Repository)

| Punkt | Inhalt | Fundstelle |
|---|---|---|
| Kunde | SheSlays, vietnamesische Organisation; Domain `sheslays.com.vn` | `docs/INBETRIEBNAHME.md`, `docs/betrieb-freigabe.md` |
| Betroffene | Kontakte/Kunden von SheSlays, überwiegend in Vietnam (Annahme aus Auftrag; Zeitzone Standard Asia/Ho_Chi_Minh) | `docs/ENTSCHEIDUNGEN.md` (Organisation) |
| Verarbeitung | Server ryh-ccmail-01 außerhalb Vietnams [ZU BESTÄTIGEN: Land, vermutlich EU] | `deploy/compose.yml` |
| Versand | Resend (US-Unternehmen), Versanddomain `notify.sheslays.com.vn`, EU-Region | `docs/betrieb-freigabe.md` 3 |
| Antworten | Reply-To `hallo@sheslays.com.vn` → Zoho des Kunden (Entscheidung E1 offen) | `docs/INBETRIEBNAHME.md` E1 |
| Anmeldung | Ryh Identity, Organisation SheSlays mit MFA-Pflicht | `docs/INBETRIEBNAHME.md` A |
| KI, Tracking | standardmäßig aus | `docs/SAAS.md` 1 |
| Status | Versand `internal_only` (Testempfänger); Live und Marketing erst nach AVV, Prüfung und Freigabe durch Lars | `docs/INBETRIEBNAHME.md` B, E2, E3 |

## 2. Anwendbarkeit

1. **PDPL (Gesetz 91/2025/QH15, seit 01.01.2026)** gilt für vietnamesische Organisationen und nach Art. 1 Abs. 2 lit. c auch für
   ausländische Organisationen, die unmittelbar an der Verarbeitung von Daten vietnamesischer Bürger beteiligt sind → SheSlays
   **und** voraussichtlich Keyperion als Auftragsverarbeiter.
2. **DSGVO** gilt für Keyperion als in der EU niedergelassenen Auftragsverarbeiter (Art. 3 Abs. 1), unabhängig vom Sitz des
   Kunden. Pflichten nach Art. 28 Abs. 3, 32, 33 Abs. 2 gelten für Keyperion.
3. **Dekret 91/2020/ND-CP** (Spam) gilt für Werbe-E-Mails an Empfänger in Vietnam (siehe `MARKETING-PRUEFUNG.md` 2.4).
4. **Cybersicherheitsgesetz 116/2025/QH15 / Verordnung 333/2026/ND-CP:** Pflicht zur Datenlokalisierung für ausländische
   Unternehmen nur nach Verstoß, mehrfacher unbeantworteter Aufforderung des Ministeriums für öffentliche Sicherheit und
   Entscheidung des Ministers → **derzeit keine Lokalisierungspflicht** (Sekundärquelle EY; [OFFEN: bestätigen]).

## 3. Rollen nach PDPL

| Beteiligter | Rolle (Vorschlag) | Begründung |
|---|---|---|
| SheSlays | Bên kiểm soát dữ liệu cá nhân (Verantwortlicher) | bestimmt Zwecke und Mittel (Kontakte, Kampagnen) |
| Keyperion Germany GmbH | Bên xử lý dữ liệu cá nhân (Auftragsverarbeiter) | verarbeitet nur auf Vertrag/Weisung (Art. 2, Art. 37 PDPL) |
| Resend, Hosting-Anbieter, ggf. Anthropic | weitere Auftragsverarbeiter (Unterauftragsverarbeiter) | im Auftrag von Keyperion |
| Keyperion für Benutzerkonten/Ryh Identity | eigener Verantwortlicher („Bên kiểm soát và xử lý“) für Konto- und Sicherheitsdaten der SheSlays-Mitarbeitenden | [OFFEN: prüfen] |

## 4. Pflichten und Aufgabenteilung

| Pflicht | Rechtsgrundlage (Sekundärquelle) | SheSlays | Keyperion |
|---|---|---|---|
| Vertrag vor Datenweitergabe an Auftragsverarbeiter | PDPL Art. 37 Abs. 2 | unterzeichnet AVV (inkl. Ziffer 14) | stellt AVV, verarbeitet nur vertragsgemäß |
| Einwilligung der Betroffenen (freiwillig, informiert, je Zweck, nachweisbar; Schweigen ≠ Einwilligung) | PDPL Art. 9; VO 356/2025 | holt ein, formuliert Texte (vi) | stellt DOI, Nachweisspeicherung bereit |
| Werbung nur mit Einwilligung, Information über Inhalt/Art/Häufigkeit, Opt-out | PDPL Art. 28; Dekret 91/2020 | Inhalte, Kennzeichnung, Frequenz | Technik (Abmeldung; Lücken T2, T4, T5 in MARKETING-PRUEFUNG) |
| **Folgenabschätzung für die grenzüberschreitende Übermittlung** (Hồ sơ đánh giá tác động chuyển dữ liệu cá nhân ra nước ngoài, Formular 10 VO 356) | PDPL Art. 20; VO 356/2025 | erstellt und reicht bei A05 (Ministerium für öffentliche Sicherheit) ein – Nutzung einer Plattform außerhalb Vietnams gilt als Übermittlung (Art. 20 Abs. 1 lit. c) | liefert Datenflussdiagramm, Rollen, Datenkategorien, TOM, Unterauftragsverarbeiter, Standorte |
| Frist der Einreichung | PDPL: binnen 60 Tagen ab erster Übermittlung; VO 356: Vorprüfung durch A05 binnen 15 Tagen, Nachbesserung binnen 30 Tagen | [OFFEN: ob Einreichung **vor** der ersten Übermittlung echter Daten nötig ist – Empfehlung: vorher einreichen] | – |
| Aktualisierung des Dossiers | PDPL Art. 22; VO 356 | alle 6 Monate bei Änderungen (z. B. neuer Unterauftragsverarbeiter); binnen 10 Tagen bei Umstrukturierung, Wechsel des DSB-Dienstleisters, neuen Geschäftsfeldern | meldet Änderungen der Unterauftragsverarbeiter rechtzeitig (AVV Ziffer 6) |
| Folgenabschätzung der Verarbeitung (DPIA, Formular 09) | PDPL Art. 21 | als Verantwortlicher | Auftragsverarbeiter erstellt/führt eigene DPIA „wie mit dem Verantwortlichen vereinbart“ [OFFEN: Umfang] |
| Datenschutzbeauftragter/-abteilung | PDPL Art. 33 Abs. 2; VO 356 (Qualifikation) | benennt oder beauftragt Dienstleister | [OFFEN: ob Keyperion als ausländischer Auftragsverarbeiter eine vietnamesische Stelle benennen muss] |
| Ausnahmen für Klein-/Start-up-Unternehmen (5 Jahre) | PDPL Art. 38 | [OFFEN: greift nicht für Anbieter von Verarbeitungsleistungen, bei sensiblen Daten oder ≥ 100.000 Betroffenen] | voraussichtlich nicht anwendbar (Anbieter von Verarbeitungsleistungen) |
| Meldung von Verletzungen | PDPL Art. 23 | meldet an A05 binnen 72 h nach Feststellung | meldet SheSlays unverzüglich (AVV Ziffer 8, Vorschlag ≤ 24 h) |
| Betroffenenanfragen | PDPL; VO 356 (ca. 15–30 Tage) | beantwortet | stellt Funktionen bereit (Export, Löschen, Abmeldung) |
| Datenlokalisierung | CSL 116/2025, VO 333/2026 | – | derzeit nicht ausgelöst |

## 5. EU-Sicht (Rückübermittlung)

Vietnam hat keinen Angemessenheitsbeschluss der EU. Die Rückübermittlung der in der EU verarbeiteten Daten an SheSlays ist eine
Übermittlung eines EU-Auftragsverarbeiters an einen Verantwortlichen im Drittland; dafür kommen die SCC Modul 4 in Betracht
(AVV Anlage 5). [OFFEN: Erforderlichkeit und Ausgestaltung anwaltlich prüfen.]

## 6. Sanktionsrahmen (zur Einordnung)

PDPL Art. 8 (Sekundär-/Übersetzungsquelle): bei Verstößen gegen Regeln zur grenzüberschreitenden Übermittlung bis zu 5 % des
Vorjahresumsatzes; sonst bis 3 Mrd. VND; Verordnung 330/2026/ND-CP mit Einzelbußgeldern (z. B. Schweigen als Einwilligung
werten, verspätete Meldung). [OFFEN: Bezugsgröße „Umsatz“ (Vietnam oder weltweit) ungeklärt.]

## 7. Checkliste vor Freischaltung echter Daten (Stufe 2 der Pilotvereinbarung)

**Vertrag**
- [ ] Pilotvereinbarung unterzeichnet; Laufzeit von Lars bestätigt (Entwurf: 90 Tage)
- [ ] AVV inkl. Ziffer 14 (Vietnam) und Anlagen 1–3 unterzeichnet; ggf. SCC Modul 4 (Anlage 5)
- [ ] Resend-DPA abgeschlossen (Vertragspartner Keyperion), Übermittlungsgrundlage (DPF/SCC) dokumentiert
- [ ] AVV mit Hosting-Anbieter bestätigt; Standort von ryh-ccmail-01 dokumentiert

**Vietnam (Aufgabe SheSlays, Unterstützung Keyperion)**
- [ ] Keyperion übergibt Informationspaket: Datenflussdiagramm, Rollen, Datenkategorien, TOM, Unterauftragsverarbeiter, Standorte
- [ ] SheSlays erstellt Folgenabschätzung Übermittlung (Formular 10) und DPIA (Formular 09) bzw. lässt sie erstellen
- [ ] Einreichung bei A05 erfolgt (Datum, Aktenzeichen dokumentiert) – Empfehlung: vor erster echter Übermittlung
- [ ] SheSlays hat DSB/Datenschutzabteilung benannt oder Dienstleister beauftragt
- [ ] Einwilligungstexte (vi) für Newsletter mit Inhalt, Häufigkeit, Verantwortlichem, Rechten, ggf. Übermittlung ins Ausland
- [ ] Datenschutzhinweis von SheSlays nennt Keyperion/Plattform und Übermittlung ins Ausland
- [ ] Bestandsdaten: Herkunft und Einwilligungsnachweise der zu importierenden Kontakte geprüft (sonst nur per DOI aufnehmen)

**Technik**
- [ ] Impressum/Absenderangaben (Firma, Anschrift) hinterlegt; für Werbung zusätzlich Telefon, E-Mail, Website (T5)
- [ ] Betreffkennzeichnung [QC] und Frequenzgrenze umgesetzt, bevor Marketing freigegeben wird (T2, T4)
- [ ] DMARC für `notify.sheslays.com.vn`, SPF/DKIM grün (`docs/betrieb-freigabe.md` 5)
- [ ] Testversand, Bounce, Statusanzeige, Wiederherstellungstest bestanden
- [ ] KI und Tracking bleiben aus (oder gesonderte Prüfung)
- [ ] Freigabe `set-mode.sh sheslays live "<Name>"` durch Lars, protokolliert

## 8. Unsicherheiten

1. Amtliche Texte von PDPL und VO 356 nicht geladen; nur Übersetzung/Sekundärquellen.
2. Zeitpunkt der Dossier-Einreichung (vor oder binnen 60 Tagen nach erster Übermittlung; Vorprüfung durch A05).
3. Ob Keyperion als ausländischer Auftragsverarbeiter eigene Pflichten gegenüber A05 hat (eigenes Dossier, DSB, Kooperation).
4. Einordnung der Rückübermittlung nach EU-Recht (SCC Modul 4).
5. Konflikt zwischen Kooperationspflicht gegenüber vietnamesischen Behörden (PDPL Art. 37) und DSGVO bei Behördenanfragen.
6. Stand der Nachfolgeregelung zu Dekret 91/2020 (Entwurf 2026).
7. Ob SheSlays sensible Daten verarbeitet (z. B. Gesundheits- oder Finanzangaben in Kontaktfeldern) – dann strengere Regeln.

## English summary

Under the Vietnamese PDPL (Law 91/2025/QH15, in force since 1 Jan 2026) SheSlays is the controller and Keyperion Germany GmbH the
processor; using a platform hosted outside Vietnam counts as a cross-border transfer. SheSlays must prepare and file the
cross-border transfer impact assessment (Form 10, Decree 356/2025/ND-CP) with A05 (Ministry of Public Security) – by law within
60 days of the first transfer, with prior review by A05; filing before go-live is recommended – and update it on changes. Keyperion
supplies data-flow, role, TOM and sub-processor information, notifies breaches without undue delay so SheSlays can meet the 72-hour
notice to A05, and processes only under the DPA. No data localisation is currently triggered. Fines for transfer violations up to
5 % of prior-year revenue. Sources are an unofficial translation and secondary sources; review by Vietnamese counsel is required
before real data is processed. Checklist in section 7.
