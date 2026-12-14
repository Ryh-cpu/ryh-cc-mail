---
doc_key: ai_terms
version: 0.1.0
language: de
status: draft
title: "KI-Zusatzbedingungen und Hinweise zur KI-Datenverarbeitung – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung; ersetzt keine anwaltliche Prüfung. Dieses Dokument ist als verbindlicher Text zur
> technischen Bestätigung vorgesehen (`/legal/ai-data-processing`, Version {{ai_dpa_version}}; derzeit im Code
> `2026-12-ai-1`). Ändert sich der Text, muss die Version im Code erhöht werden, damit Inhaber neu bestätigen.

## 1. Geltung

Diese Bedingungen ergänzen AGB und AVV, wenn eine Organisation KI-Funktionen von RyhCC Mail nutzt.

## 2. Aktivierung

KI-Funktionen sind standardmäßig ausgeschaltet. Sie stehen erst zur Verfügung, wenn (1) die Betreiberin sie global aktiviert
hat, (2) der Tarif sie enthält und (3) der Inhaber der Organisation sie einschaltet und diesen Text in der aktuellen Version
bestätigt. Gespeichert werden bestätigende Person, Zeitpunkt und Version. Der Inhaber legt fest, welche Funktionen erlaubt sind,
ob vorhandene Mail-Inhalte verwendet werden dürfen (Standard: nein) und ob Schwärzung aktiv ist (Standard: ja).

## 3. Funktionen

Schreiben aus Stichpunkten, Verbessern, Betreffvorschläge, Newsletter-Entwurf, Suchhilfe (ohne Mail-Inhalte); Antwortvorschlag,
Zusammenfassung und Übersetzung eingegangener Mails (nur mit Freigabe der Mail-Inhalte).

## 4. Datenverarbeitung

4.1 Jeder Aufruf erfolgt nur auf ausdrückliche Aktion eines angemeldeten Benutzers. Es gibt keine automatische Verarbeitung im
Hintergrund.

4.2 Übermittelt wird nur der Aufgabentext (Anweisung, Entwurf, ggf. freigegebene Mail-Inhalte). Vor der Übermittlung werden
E-Mail-Adressen, IBAN-ähnliche Kennungen, Telefonnummern ab 8 Ziffern und Ziffernfolgen ab 6 Stellen durch Platzhalter ersetzt
und in der Antwort wiederhergestellt. Namen, Anschriften und Freitext werden nicht erkannt; die Schwärzung ist eine
Minimierung, keine Anonymisierung.

4.3 Es werden keine Benutzer-, Organisations- oder Kontaktkennungen übermittelt.

4.4 Unterauftragsverarbeiter: Anthropic PBC (USA), Messages API. Verarbeitung in den USA. [OFFEN: DPA mit Anthropic,
Übermittlungsgrundlage (EU-US Data Privacy Framework oder Standardvertragsklauseln), Datenresidenz-Optionen.]

4.5 Aufbewahrung: RyhCC Mail speichert weder Eingaben noch Ausgaben, auch nicht in Protokollen; gespeichert werden nur Funktion,
Ergebnis, Tokenzahlen, Modell und Anzahl der Schwärzungen. Beim Anbieter gilt ohne gesonderte Vereinbarung dessen
Standardaufbewahrung (z. B. zur Missbrauchsüberwachung). [OFFEN: Zero-Data-Retention-Vereinbarung mit Anthropic.]

4.6 Kein Training: Nach den kommerziellen Bedingungen des Anbieters werden API-Eingaben und -Ausgaben standardmäßig nicht zum
Training verwendet. [OFFEN: schriftlich bestätigen lassen.] Die Betreiberin nutzt Kundendaten nicht zum Training.

## 5. Ergebnisse

5.1 KI-Ergebnisse sind Vorschläge. Nichts wird automatisch gesendet, gespeichert oder geändert. Der Benutzer prüft jedes
Ergebnis vor der Verwendung.

5.2 Ergebnisse können fehlerhaft, unvollständig oder unpassend sein. Eingeschleuste Anweisungen in Mail-Inhalten werden als Daten
behandelt; ein vollständiger Schutz ist nicht möglich.

## 6. Pflichten des Kunden

1. Keine besonderen Kategorien personenbezogener Daten und keine vertraulichen Daten Dritter ohne Rechtsgrundlage in KI-Aufrufe
   geben.
2. Ergebnisse vor Versand prüfen und verantworten.
3. Eigene Informationspflichten erfüllen (Datenschutzhinweise, ggf. Hinweis auf KI-Unterstützung).
4. Mitarbeitende im Umgang mit KI unterweisen (vgl. Art. 4 KI-Verordnung (EU) 2024/1689).

## 7. Einordnung nach der KI-Verordnung (EU) 2024/1689

Die Funktionen sind Assistenzfunktionen zur Texterstellung und keine Hochrisiko-Anwendungen. Transparenzpflichten nach Art. 50
gelten seit 2. August 2026. [OFFEN: Prüfen, ob die Betreiberin als Anbieterin oder Betreiberin im Sinne von Art. 50 gilt,
ob maschinenlesbare Kennzeichnung KI-erzeugter Texte (Art. 50 Abs. 2) erforderlich ist und welche Änderungen der
Omnibus-Verordnung (EU) 2026/1744 gelten.]

## 8. Kontingente und Grenzen

Monatliches Tokenkontingent je Organisation laut Tarif (ohne Tarifwert 200.000 Token), Ratenbegrenzung je Benutzer, Zeitlimit
je Aufruf. Bei Erreichen des Kontingents sind KI-Aufrufe bis Monatsende gesperrt.

## 9. Abschaltung

Der Inhaber kann KI jederzeit ausschalten. Die Betreiberin kann KI global sofort abschalten (z. B. bei Sicherheitsvorfällen
oder Wegfall der Vertragsgrundlage mit dem Anbieter).

## 10. Haftung

Es gelten die Haftungsregeln der AGB. Die Betreiberin übernimmt keine Gewähr für Richtigkeit oder Eignung der KI-Ergebnisse.
