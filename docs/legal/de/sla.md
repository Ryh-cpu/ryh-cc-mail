---
doc_key: sla
version: 0.1.0
language: de
status: draft
title: "Service-Beschreibung und Zielwerte – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung. **Alle Zielwerte sind angestrebt und nicht zugesichert.** Eine garantierte
> Verfügbarkeit wird erst vereinbart, wenn sie durch Messung belegt ist.

## 1. Leistungsumfang

Bereitstellung der Plattform RyhCC Mail unter https://ccmail.beryh.com (Oberfläche, API, Hintergrundverarbeitung,
öffentliche Seiten für Abmeldung, Einwilligung, Formulare, Präferenzcenter, Archiv) für {{org_name}} im Tarif {{plan_name}}.

## 2. Betriebsumgebung

Ein Server (ryh-ccmail-01) mit Datenbank, Anwendung und Worker; E-Mail-Versand über Resend; Anmeldung über Ryh Identity. Die
Plattform ist derzeit nicht redundant über mehrere Standorte ausgelegt. [ZU BESTÄTIGEN: Hosting-Anbieter und Standort.]

## 3. Verfügbarkeit

3.1 Verfügbarkeitsziel: [OFFEN: kein Wert, bis Messdaten vorliegen. Vorschlag nach drei Monaten Messung.]

3.2 Abhängigkeiten außerhalb des Einflusses der Betreiberin (Versanddienstleister, Anmeldedienst bei Ausfall des Servers
ryh-identity-01, Internet, Empfänger-Mailserver) sind nicht Teil des Ziels.

## 4. Wartung

Updates werden nach automatisierten Tests eingespielt; vor jeder Datenbankänderung wird gesichert. Angestrebt sind kurze
Unterbrechungen außerhalb der Hauptgeschäftszeit des Kunden ({{support_hours}}); Zeitzone der Organisation (Standard
Asia/Ho_Chi_Minh). Geplante längere Wartungen werden als Systemmeldung angekündigt.

## 5. Datensicherung und Wiederherstellung

| Kennzahl | Zielwert (angestrebt) | Grundlage |
|---|---|---|
| Sicherungsintervall Datenbank | täglich (03:17 UTC) und vor jedem Update | Sicherungsskript |
| Datenverlust im Störfall (RPO) | bis zu 24 Stunden | tägliche Sicherung |
| Wiederherstellungszeit (RTO) | [OFFEN] | wöchentlicher Wiederherstellungstest belegt Machbarkeit, nicht Dauer |
| Aufbewahrung der Sicherungen | 14 Tage (täglich), 30 Tage (vor Updates) | Sicherungsskript |

## 6. Support

| Thema | Zielwert (angestrebt) |
|---|---|
| Kanal | Supportfunktion in der Plattform; E-Mail support@ryh.de ({{support_channel}}) |
| Supportzeiten | {{support_hours}} [OFFEN] |
| Erste Reaktion bei Störung des Versands | [OFFEN: Vorschlag 1 Werktag] |
| Erste Reaktion bei sonstigen Anfragen | [OFFEN: Vorschlag 3 Werktage] |

## 7. Störungskommunikation

Störungen und Wartungen werden als Systemmeldung in der Plattform angezeigt; bei Datenschutzverletzungen gilt AVV Ziffer 8.

## 8. Keine Gutschriften

Solange keine Verfügbarkeit zugesichert ist, bestehen keine Service-Gutschriften. Gesetzliche Rechte bleiben unberührt.
Abweichende Zusagen nur in Sonderbedingungen (`special_terms`).
