---
doc_key: retention
version: 1.0.0
language: de
status: published
title: "Aufbewahrungs- und Löschkonzept – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

## 1. Grundsätze

1. Daten werden nur so lange gespeichert, wie es für den Zweck oder gesetzliche Pflichten erforderlich ist.
2. Der Kunde bestimmt als Verantwortlicher die Aufbewahrung seiner Inhalte über die Aufbewahrungsrichtlinie der Organisation.
3. Ein Legal Hold der Organisation verhindert jedes endgültige Löschen in der Datenbank, bis er aufgehoben wird.
4. Das Sicherheitsprotokoll (Hash-Kette) wird von Aufbewahrungsläufen nie verändert.

## 2. Automatische Fristen der Plattform

| Daten | Frist | Mechanismus |
|---|---|---|
| Sitzungen | höchstens 12 Stunden ab Anmeldung (je Organisation kürzer einstellbar); gelöscht nach Ablauf oder 2 Stunden Inaktivität | automatische Bereinigung |
| Anmeldevorgänge (OIDC) | bis Ablauf | automatische Bereinigung |
| Rohdaten von Importen | bis Ablaufzeitpunkt des Imports, danach geleert | automatische Bereinigung |
| Nicht verwendete Anhänge nicht versendeter Nachrichten | 7 Tage | automatische Bereinigung |
| Papierkorb (Unterhaltungen, eigene Nachrichten) | 30 Tage (Standard; je Organisation einstellbar 1–90 Tage), danach endgültig gelöscht | automatische Bereinigung je Organisation |
| Gesendete Nachrichten beim endgültigen Löschen | frühestens 7 Tage nach letztem Versand; Inhalte, Adresslisten, Anhänge gelöscht; pseudonyme Betriebsdaten (Versandjob, Zustellereignis) bleiben | Löschfunktion der Datenbank |
| Einwilligungs-Token (Double-Opt-in) | 90 Tage nach Nutzung bzw. Ablauf | automatische Bereinigung |
| Systemmails (z. B. Bestätigungsmails) | 180 Tage nach Abschluss | automatische Bereinigung |
| Rohereignisse der empfängerbezogenen Messung | 90 Tage; aggregierte Zähler bleiben | automatische Bereinigung |
| Registrierungen (derzeit geschlossen) | Personenangaben nach Bestätigung gelöscht, Einträge nach 30 Tagen | automatische Bereinigung |
| KI-Eingaben und -Ausgaben | werden nicht gespeichert; nur Zähler (Aufrufe, Token) je Monat | – |
| Datenbanksicherungen (verschlüsselt; Speicherort derzeit derselbe Server) | täglich: 14 Tage; vor Updates: 30 Tage | automatische Sicherung |

## 3. Aufbewahrungsrichtlinie der Organisation

| Einstellung | Wirkung |
|---|---|
| `mail_years` | Alter, ab dem Unterhaltungen archiviert bzw. gelöscht werden |
| `campaign_years` | Alter, ab dem Inhalte versendeter Kampagnen geleert werden (Name, Zahlen, Versandnachweise bleiben) |
| `delete_after` | `never` (Standard), `archive` oder `delete` (Papierkorb, dann endgültig nach Papierkorbfrist) |
| `legal_hold` | kein endgültiges Löschen |

Die Richtlinie läuft höchstens einmal je 20 Stunden je Organisation; ein Probelauf zeigt die Wirkung vorab. Ändern darf nur
der Inhaber.

## 4. Löschung auf Anfrage betroffener Personen

„Kontakt vergessen“ löscht den Kontakt einschließlich Einwilligungen, Gruppen und Token, ersetzt die Adresse im Versandverlauf
und in Adresslisten durch ein Pseudonym, löscht Messrohdaten des Empfängers und bricht noch nicht vergebene Versandjobs ab.
Inhalte (Betreff/Text) bereits versendeter Nachrichten bleiben unverändert.

## 5. Dauerhaft gespeicherte Daten

| Daten | Derzeit | Begründung |
|---|---|---|
| Sperrliste (Hash) | unbefristet | notwendig, um Abmeldungen, Bounces und Beschwerden dauerhaft zu beachten |
| Sicherheitsprotokoll | derzeit unbefristet | Nachweis und Missbrauchsabwehr; eine Löschfrist ist derzeit nicht festgelegt |
| Einwilligungsnachweise | solange der Kontakt besteht; mit dem Kontakt gelöscht | Nachweis der Einwilligung |
| Supportanfragen | keine automatische Löschung; Löschung auf Anfrage | Bearbeitung und Nachvollziehbarkeit von Anfragen |
| Abrechnungsdaten, Rechnungen | gesetzliche Fristen nach HGB/AO (bis zu 10 Jahre) | handels- und steuerrechtliche Aufbewahrung |
| Pseudonyme Versand- und Zustelldaten | unbefristet | Missbrauchsabwehr, Notbremse, Limits |

## 6. Vertragsende

Nach Vertragsende wird die Organisation beendet (Status `ended`, Versand gesperrt, Sitzungen und Einladungen beendet). Die
endgültige Löschung der Daten ist ein eigener, dokumentierter Arbeitsschritt der Betreiberin 30 Tage nach Vertragsende.
