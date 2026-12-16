---
doc_key: datenschutz
version: 1.0.0
language: de
status: published
title: "Datenschutzhinweise RyhCC Mail (Website und Plattform)"
valid_from: 2026-12-16
replaces: null
review_required: false
---

## 1. Verantwortliche

Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Deutschland; vertreten durch den Geschäftsführer
Lars Kurjo; Telefon +49 69 94323281; E-Mail support@ryh.de.

## 2. Datenschutzbeauftragter

HeyData GmbH, Schützenstraße 5, 10117 Berlin, datenschutz@heydata.eu (externer Datenschutzbeauftragter).

## 3. Geltungsbereich und Rollen

3.1 Diese Hinweise gelten für die Plattform RyhCC Mail unter https://ccmail.beryh.com und die dazugehörigen öffentlichen Seiten.

3.2 **Verantwortliche** ist die Betreiberin für: Benutzerkonten und Anmeldung, Sitzungen, Sicherheits- und
Betriebsprotokolle, Support, Abrechnung und die Kommunikation mit Kunden.

3.3 **Auftragsverarbeiterin** ist die Betreiberin für alle Inhalte, die Kunden in der Plattform verarbeiten (Kontakte,
Einwilligungen, E-Mails, Kampagnen, Veranstaltungen, Formulare, Statistik). Verantwortlich ist dafür der jeweilige Kunde. Fragen
von Empfängern solcher E-Mails richten Sie bitte zuerst an den im Impressum der E-Mail genannten Absender (siehe Abschnitt 9).

## 4. Aufruf der Plattform

4.1 Beim Aufruf verarbeitet der Server technisch notwendig Ihre IP-Adresse, um die Verbindung herzustellen. Es werden **keine
Zugriffsprotokolle** gespeichert (weder Webserver noch Anwendungsserver führen ein Zugriffsprotokoll).

4.2 Wo IP-Adressen gespeichert werden (Sicherheitsprotokoll, Einwilligungsnachweis), nur gekürzt (/24 bei IPv4, /48 bei IPv6).

4.3 Cookies: Nach der Anmeldung wird ein technisch notwendiges Sitzungscookie (`__Host-ccm`) gesetzt (§ 25 Abs. 2 Nr. 2 TDDDG).
Es gibt keine Analyse-, Werbe- oder Drittanbieter-Cookies und keine Einbindung fremder Skripte, Schriften oder CDNs
(Content-Security-Policy ohne fremde Quellen).

4.4 Rechtsgrundlage: Art. 6 Abs. 1 lit. b DSGVO (Bereitstellung des Dienstes) und lit. f (Sicherheit des Betriebs).

## 5. Anmeldung über Ryh Identity

5.1 Die Anmeldung erfolgt über Ryh Identity (https://auth.ccmail.beryh.com), einen eigenen Anmeldedienst der Betreiberin auf Basis
von Zitadel (OpenID Connect), der auf demselben Server wie die Plattform betrieben wird. Die Plattform erhält ein geprüftes
ID-Token mit Kennung, E-Mail-Adresse und Bestätigungsstatus; der Browser erhält kein Token. Mehr-Faktor-Anmeldung wird von Ryh
Identity für alle Kundenorganisationen erzwungen.

5.2 Sitzungen laufen spätestens nach 12 Stunden ab und werden bei Inaktivität nach 2 Stunden entfernt. Anmeldevorgänge werden
nach Ablauf gelöscht.

5.3 Rechtsgrundlage: Art. 6 Abs. 1 lit. b und f DSGVO.

## 6. Benutzerkonten, Rollen und Sicherheitsprotokoll

6.1 Wir speichern Mitgliedschaften, Rollen und Einstellungen der Benutzer einer Organisation.

6.2 Sicherheitsrelevante Aktionen werden in einem nur ergänzbaren, per Hash-Kette gesicherten Protokoll festgehalten
(Handelnde, Aktion, Zeitpunkt, gekürzte IP). Inhalte von E-Mails, E-Mail-Adressen und Schlüssel werden dort nicht gespeichert.

6.3 Rechtsgrundlage: Art. 6 Abs. 1 lit. b, c und f DSGVO (Nachweis, Missbrauchsabwehr, Art. 5 Abs. 2 und Art. 32 DSGVO).

## 7. Support

Supportanfragen (Betreff, Nachricht, technischer Kontext, keine Dateien) werden zur Bearbeitung gespeichert; Rechtsgrundlage
Art. 6 Abs. 1 lit. b DSGVO. Eine automatische Löschung erfolgt nicht; auf Anfrage löschen wir Supportanfragen, soweit keine
gesetzlichen Aufbewahrungspflichten entgegenstehen.

## 8. Abrechnung

Für die Abrechnung werden Organisations- und Vertragsdaten sowie Nutzungszahlen (z. B. versendete E-Mails je Monat)
verarbeitet. Eine Anbindung an den Abrechnungsdienst RyhPay ist vorbereitet, aber noch nicht aktiv. Rechtsgrundlage Art. 6
Abs. 1 lit. b und c DSGVO (handels- und steuerrechtliche Aufbewahrung).

## 9. Hinweise für Empfänger von E-Mails unserer Kunden

9.1 Unsere Kunden versenden mit RyhCC Mail E-Mails und Newsletter. Verantwortlich ist der jeweilige Kunde; wir verarbeiten die
Daten in seinem Auftrag.

9.2 Abmeldung: Jeder Newsletter enthält einen sichtbaren Abmeldelink und die Kopfzeile `List-Unsubscribe` mit One-Click (RFC
8058). Die Abmeldung wird als Sperre gespeichert (nur Hashwert der Adresse), die auch nach Löschung des Kontakts wirkt.

9.3 Einwilligungsbestätigung (Double-Opt-in): Die Bestätigung erfolgt auf einer Seite per ausdrücklichem Klick (POST), damit
automatische Link-Scanner keine Einwilligung auslösen.

9.4 Öffnungs-/Klickmessung ist standardmäßig ausgeschaltet. Schaltet ein Kunde sie ein, gibt es eine anonyme Zählung
(`aggregate`) oder – nur mit Einwilligung des Empfängers – eine empfängerbezogene Messung (`per_recipient`). Es werden keine
IP-Adressen und keine User-Agents gespeichert. Unter der Abmeldeseite kann die Messung beendet werden.

9.5 Externe Bilder in der Webmail-Ansicht werden blockiert.

## 10. KI-Funktionen

Optionale KI-Hilfen sind standardmäßig ausgeschaltet und werden nur genutzt, wenn eine Organisation sie selbst einschaltet;
derzeit sind sie plattformweit nicht aktiv. Sie werden nur auf ausdrückliche Aktion eines Benutzers ausgeführt. Ist KI
eingeschaltet, wird der Aufgabentext (nach Schwärzung von E-Mail-Adressen, Telefonnummern, IBAN-ähnlichen Kennungen und langen
Ziffernfolgen) an die OpenAI Ireland Ltd., Dublin, übermittelt; die Verarbeitung erfolgt auch durch OpenAI, L.L.C., USA.
Details: KI-Zusatzbedingungen (`ai_terms`).

## 11. Empfänger und Unterauftragsverarbeiter

Wir setzen folgende Dienstleister ein: Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen (Hosting im Rechenzentrum
Nürnberg, Deutschland), Resend, Inc., USA (E-Mail-Versand) und – nur wenn eine Organisation KI selbst einschaltet – OpenAI
(KI-Hilfen). Ein eigener Mailserver für Postfächer ist noch nicht in Betrieb; vor seiner Inbetriebnahme wird das Verzeichnis als
neue Version ergänzt. Das aktuelle Verzeichnis steht im Dokument `subprocessors`.

## 12. Übermittlung in Drittländer

12.1 Hosting: Die Daten werden in Deutschland gespeichert; eine Übermittlung in Drittländer findet beim Hosting nicht statt.

12.2 E-Mail-Versand: Resend, Inc., USA. Der Versand über Kundendomains erfolgt in der Region EU (Irland); Systemmails
(Einladungen, Anmeldung) werden über `system.ccmail.beryh.com` in der Region Japan versendet, für die ein
Angemessenheitsbeschluss der EU-Kommission besteht. Grundlage ist der Auftragsverarbeitungsvertrag von Resend einschließlich der
EU-Standardvertragsklauseln.

12.3 KI (nur wenn von einer Organisation eingeschaltet): OpenAI Ireland Ltd., Dublin; Verarbeitung auch durch OpenAI, L.L.C.,
USA. Übermittlungen in die USA erfolgen nur auf Grundlage von Art. 44 ff. DSGVO.

12.4 Für Kunden außerhalb der EU (z. B. Vietnam) werden Daten an den Kunden selbst übermittelt; Grundlage siehe AVV.

## 13. Speicherdauer

Siehe Löschkonzept (`retention`). Kurzüberblick: Sitzungen höchstens 12 Stunden; Datensicherungen 14 Tage (täglich) bzw.
30 Tage (vor Updates); Sicherheitsprotokoll derzeit unbefristet; Supportanfragen bis zur Löschung auf Anfrage; Rechnungen nach
den gesetzlichen Fristen nach HGB/AO (bis zu 10 Jahre).

## 14. Ihre Rechte

Sie haben das Recht auf Auskunft (Art. 15), Berichtigung (Art. 16), Löschung (Art. 17), Einschränkung (Art. 18),
Datenübertragbarkeit (Art. 20) und Widerspruch (Art. 21 DSGVO). Erteilte Einwilligungen können Sie jederzeit mit Wirkung für die
Zukunft widerrufen.

## 15. Beschwerderecht

Sie können sich bei einer Datenschutzaufsichtsbehörde beschweren (Art. 77 DSGVO). Zuständig für die Betreiberin ist der
Hessische Beauftragte für Datenschutz und Informationsfreiheit, Gustav-Stresemann-Ring 1, 65189 Wiesbaden.

## 16. Änderungen

Wir passen diese Hinweise bei Änderungen der Plattform an; jede Änderung erhält eine neue Version.
