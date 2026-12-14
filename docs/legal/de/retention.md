---
doc_key: retention
version: 0.1.0
language: de
status: draft
title: "Aufbewahrungs- und Löschkonzept – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung. Fristen und Mechanismen sind aus dem Code abgeleitet (Fundstellen in
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Wo keine Frist implementiert ist, steht [OFFEN].

## 1. Grundsätze

1. Daten werden nur so lange gespeichert, wie es für den Zweck oder gesetzliche Pflichten erforderlich ist.
2. Der Kunde bestimmt als Verantwortlicher die Aufbewahrung seiner Inhalte über die Aufbewahrungsrichtlinie der Organisation.
3. Ein Legal Hold der Organisation verhindert jedes endgültige Löschen in der Datenbank, bis er aufgehoben wird.
4. Das Sicherheitsprotokoll (Hash-Kette) wird von Aufbewahrungsläufen nie verändert.

## 2. Automatische Fristen der Plattform

| Daten | Frist | Mechanismus |
|---|---|---|
| Sitzungen | höchstens 12 Stunden ab Anmeldung (je Organisation kürzer einstellbar); gelöscht nach Ablauf oder 2 Stunden Inaktivität | Worker-Bereinigung |
| Anmeldevorgänge (OIDC) | bis Ablauf | Worker-Bereinigung |
| Rohdaten von Importen | bis Ablaufzeitpunkt des Imports, danach geleert | Worker-Bereinigung |
| Nicht verwendete Entwurfsanhänge | 7 Tage | Worker-Bereinigung |
| Papierkorb (Unterhaltungen, eigene Nachrichten) | {{retention_trash_days}} Tage (1–90, Standard 30), danach endgültig gelöscht | Worker je Organisation |
| Gesendete Nachrichten beim endgültigen Löschen | frühestens 7 Tage nach letztem Versand; Inhalte, Adresslisten, Anhänge gelöscht; pseudonyme Betriebsdaten (Versandjob, Zustellereignis) bleiben | Datenbankfunktion |
| Einwilligungs-Token (Double-Opt-in) | 90 Tage nach Nutzung bzw. Ablauf | Worker |
| Systemmails (z. B. Bestätigungsmails) | 180 Tage nach Abschluss | Worker |
| Rohereignisse der empfängerbezogenen Messung | 90 Tage; aggregierte Zähler bleiben | Worker |
| Registrierungen (derzeit geschlossen) | Personenangaben nach Bestätigung gelöscht, Einträge nach 30 Tagen | Worker |
| KI-Eingaben und -Ausgaben | werden nicht gespeichert; nur Zähler (Aufrufe, Token) je Monat | – |
| Datenbanksicherungen | täglich: 14 Tage; vor Updates: 30 Tage | Sicherungsskript |

## 3. Aufbewahrungsrichtlinie der Organisation

| Einstellung | Wirkung |
|---|---|
| `mail_years` ({{retention_mail_years}}) | Alter, ab dem Unterhaltungen archiviert bzw. gelöscht werden |
| `campaign_years` ({{retention_campaign_years}}) | Alter, ab dem Inhalte versendeter Kampagnen geleert werden (Name, Zahlen, Versandnachweise bleiben) |
| `delete_after` | `never` (Standard), `archive` oder `delete` (Papierkorb, dann endgültig nach Papierkorbfrist) |
| `legal_hold` | kein endgültiges Löschen |

Die Richtlinie läuft höchstens einmal je 20 Stunden je Organisation; ein Probelauf zeigt die Wirkung vorab. Ändern darf nur
der Inhaber.

## 4. Löschung auf Anfrage betroffener Personen

„Kontakt vergessen“ löscht den Kontakt einschließlich Einwilligungen, Gruppen und Token, ersetzt die Adresse im Versandverlauf
und in Adresslisten durch ein Pseudonym, löscht Messrohdaten des Empfängers und bricht noch nicht vergebene Versandjobs ab.
Inhalte (Betreff/Text) bereits versendeter Nachrichten bleiben unverändert. [OFFEN: Prüfen, ob Inhalte gesendeter Nachrichten,
die die Person nennen, zusätzlich gelöscht werden müssen.]

## 5. Dauerhaft gespeicherte Daten (Begründung erforderlich)

| Daten | Derzeit | Begründung / offen |
|---|---|---|
| Sperrliste (Hash) | unbefristet | notwendig, um Abmeldungen, Bounces und Beschwerden dauerhaft zu beachten. [OFFEN: Frist und Rechtsgrundlage bestätigen] |
| Sicherheitsprotokoll | unbefristet; Einstellung `audit_retention_days` (365–3650) gespeichert, aber noch ohne Wirkung | [OFFEN: Frist festlegen und technisch umsetzen, ohne die Hash-Kette zu brechen] |
| Einwilligungsnachweise | solange der Kontakt besteht; mit dem Kontakt gelöscht | [OFFEN: Nachweis nach Widerruf/Löschung ggf. länger erforderlich (Beweislast, Dekret 91/2020: mind. 1 Jahr)] |
| Supportanfragen | keine automatische Löschung | [OFFEN: Frist] |
| Abrechnungsdaten, Rechnungen | keine automatische Löschung | handels- und steuerrechtliche Aufbewahrung [OFFEN: Fristen nach HGB/AO bestätigen] |
| Pseudonyme Versand- und Zustelldaten | unbefristet | Missbrauchsabwehr, Notbremse, Limits [OFFEN: Frist] |

## 6. Vertragsende

Nach Vertragsende wird die Organisation beendet (Status `ended`, Versand gesperrt, Sitzungen und Einladungen beendet). Die
endgültige Löschung der Daten ist ein eigener, dokumentierter Betreiberschritt nach {{post_contract_deletion_days}} Tagen.
[OFFEN: Frist festlegen; technisches Verfahren für die vollständige Löschung einer Organisation ist im Repository nicht als
Funktion umgesetzt.]
