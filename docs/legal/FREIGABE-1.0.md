# Freigabe Version 1.0.0 – Pilotbetrieb (intern, nicht veröffentlicht)

Betriebliche Freigabe durch Lars Kurjo (Geschäftsführer Keyperion Germany GmbH) am 2026-12-16 im Chat: vorhandene Rechtsdokumente
als Erstfassung für den geschlossenen Pilotbetrieb mit SheSlays (Vietnam). Gültig ab **2026-12-16**. Keine anwaltliche Prüfung
erfolgt; sie folgt vor dem öffentlichen Marktstart in Deutschland. Die Dokumente behaupten keine anwaltliche Prüfung.
Historie: Entwürfe 0.1.0 bleiben in Git (`docs/legal`, Commit vor dieser Freigabe) erhalten; Version 1.0.0 wird im System
versioniert importiert und freigegeben (spätere Fassungen = neue Version, alte werden „abgelöst“).

## 1. Festgelegte Werte (gelten in allen Sprachfassungen gleich)

| Punkt | Wert 1.0 | Quelle |
|---|---|---|
| Betreiberin | Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Deutschland; GF Lars Kurjo; AG Frankfurt am Main HRB 143014 | legal.beryh.com/impressum |
| Kontakt Support | support@ryh.de, Telefon +49 69 94323281, https://help.ryh.de | veröffentlicht |
| Kontakt Missbrauch und Sicherheit | support@keyperion.de (Betreff „Abuse“ bzw. „Security“) | veröffentlichte Adresse, bis eigene Adressen bestehen |
| Datenschutzbeauftragter | HeyData GmbH, Schützenstraße 5, 10117 Berlin, datenschutz@heydata.eu | veröffentlicht |
| Aufsichtsbehörde | Der Hessische Beauftragte für Datenschutz und Informationsfreiheit, Gustav-Stresemann-Ring 1, 65189 Wiesbaden (Sitz Frankfurt am Main) | Sitzland |
| USt-IdNr. | **fehlt – von Lars nachzureichen**; Zeile bis dahin nicht aufgeführt (wie auf legal.beryh.com) | – |
| Hosting | Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Deutschland; Rechenzentrum Nürnberg (nbg1), Deutschland; keine Drittlandübermittlung | Server-Metadaten 2026-12-16 |
| Sicherungen | täglich, verschlüsselt (AES-256 bzw. restic), 14 Tage aufbewahrt, zusätzlich vor Updates (30 Tage); wöchentlicher automatischer Wiederherstellungstest; Speicherort derzeit derselbe Server (externes Sicherungsziel noch nicht aktiv – nicht als vorhanden darstellen) | deploy/backup.sh, cron |
| Verschlüsselung | Transport TLS; Datenträger **nicht** zusätzlich verschlüsselt (nicht behaupten); Zugangsdaten für Migrationen und Postfächer verschlüsselt gespeichert; Sicherungen verschlüsselt | Server |
| Anmeldung | eigener Anmeldedienst (Zitadel) auf demselben Server, Zwei-Faktor-Pflicht; kein weiterer Unterauftragsverarbeiter | Betrieb |
| E-Mail-Versand | Resend, Inc., USA. Kundendomain-Versand in Region EU (Irland); Systemmails (Einladungen, Anmeldung) über `system.ccmail.beryh.com`, Region Japan (Angemessenheitsbeschluss). Grundlage: Auftragsverarbeitungsvertrag von Resend einschließlich EU-Standardvertragsklauseln | Resend-Konten |
| KI | OpenAI (OpenAI Ireland Ltd., Dublin; Verarbeitung auch durch OpenAI, L.L.C., USA). **Nur wenn eine Organisation KI selbst einschaltet**; standardmäßig aus; derzeit plattformweit nicht aktiv. Anthropic entfällt. | Entscheidung 2026-12-16 |
| Eigener Mailserver (Postfächer) | noch nicht in Betrieb; Liste wird vor Inbetriebnahme als neue Version ergänzt | – |
| Gerichtsstand / Recht | Frankfurt am Main; deutsches Recht unter Ausschluss des UN-Kaufrechts | Vorschlag Entwurf |
| Maßgebliche Sprache | Deutsch; englische und vietnamesische Fassung sind Übersetzungen | Entwurf |
| Meldung von Datenschutzverletzungen an Kunden | unverzüglich, spätestens 24 Stunden nach Kenntnis | Vorschlag Entwurf |
| Einspruchsfrist neue Unterauftragsverarbeiter | Ankündigung 30 Tage vorher, Einspruch innerhalb dieser 30 Tage | Vorschlag Entwurf |
| Löschung nach Vertragsende | 30 Tage nach Vertragsende (dokumentierter Betreiberschritt) | festgelegt |
| Pilot | 90 Tage, kostenfrei, Beendigung mit 14 Tagen Frist in Textform | Entwurf / Lars |
| Haftung | Ziffern wie Entwurf (unbeschränkt bei Vorsatz/grober Fahrlässigkeit usw.; Kardinalpflichten begrenzt auf vertragstypischen, vorhersehbaren Schaden); **kein zusätzlicher Höchstbetrag** | – |
| Reaktionsziele | Missbrauchsmeldung 2 Werktage, Sicherheitsmeldung 3 Werktage Eingang / 10 Werktage Bewertung, Support 1 Werktag Eingang / 3 Werktage Lösungsziel – alle „angestrebt, nicht zugesichert“ | Entwurf |
| Verfügbarkeit | keine zugesicherte Verfügbarkeit (kein Prozentwert) | Entwurf |
| Aufbewahrung | wie tatsächlich umgesetzt: Sperrliste (Hash) unbefristet zur Beachtung von Abmeldungen; Sicherheitsprotokoll derzeit unbefristet; Einwilligungsnachweise solange Kontakt besteht; Supportanfragen keine automatische Löschung, Löschung auf Anfrage; Rechnungen gesetzliche Fristen nach HGB/AO (bis 10 Jahre); pseudonyme Versanddaten unbefristet zur Missbrauchsabwehr | System |
| Vietnam | AVV bezieht die EU-Standardvertragsklauseln Modul 4 (Durchführungsbeschluss (EU) 2021/914) durch Verweis ein; Anhänge ergeben sich aus dem AVV | – |

## 2. Fehlende Pflichtangaben (nicht erfunden)

1. USt-IdNr. der Keyperion Germany GmbH (§ 5 DDG, falls vorhanden).
2. Bestätigung durch Lars: AVV mit Hetzner im Hetzner-Konto abgeschlossen; DPA von Resend für das genutzte Team akzeptiert.
3. SheSlays (Verantwortliche): Folgenabschätzung zur grenzüberschreitenden Übermittlung nach vietnamesischem Recht (A05) –
   Pflicht der Verantwortlichen, siehe `VIETNAM-SHESLAYS.md`.

## 3. Prüfliste für spätere anwaltliche Prüfung (aus den entfernten Markierungen)

Siehe `README.md` Abschnitt 5.2 und 5.3 (unverändert gültig) – dort bleiben alle bisherigen `[OFFEN]`-Punkte als Prüfauftrag
erhalten. Die veröffentlichten Dokumente enthalten keine dieser Markierungen.
