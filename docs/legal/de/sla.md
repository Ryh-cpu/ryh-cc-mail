---
doc_key: sla
version: 1.0.0
language: de
status: published
title: "Service-Beschreibung und Zielwerte – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

**Alle Zielwerte sind angestrebt und nicht zugesichert.** Eine garantierte Verfügbarkeit wird erst vereinbart, wenn sie durch
Messung belegt ist.

## 1. Leistungsumfang

Bereitstellung der Plattform RyhCC Mail unter https://ccmail.beryh.com (Oberfläche, API, Hintergrundverarbeitung,
öffentliche Seiten für Abmeldung, Einwilligung, Formulare, Präferenzcenter, Archiv) für die Organisation des Kunden im
vereinbarten Tarif.

## 2. Betriebsumgebung

Ein Server (ryh-ccmail-01) der Hetzner Online GmbH im Rechenzentrum Nürnberg, Deutschland, mit Datenbank, Anwendung, Worker und
dem Anmeldedienst Ryh Identity; E-Mail-Versand über Resend. Die Plattform ist derzeit nicht redundant über mehrere Standorte
ausgelegt.

## 3. Verfügbarkeit

3.1 Verfügbarkeitsziel: Es wird keine Verfügbarkeit zugesichert; ein Prozentwert ist nicht festgelegt.

3.2 Abhängigkeiten außerhalb des Einflusses der Betreiberin (Versanddienstleister, Internet, Empfänger-Mailserver) sind nicht
Teil des Ziels.

## 4. Wartung

Updates werden nach automatisierten Tests eingespielt; vor jeder Datenbankänderung wird gesichert. Angestrebt sind kurze
Unterbrechungen außerhalb der üblichen Geschäftszeiten des Kunden; maßgeblich ist die Zeitzone der Organisation (Standard
Asia/Ho_Chi_Minh). Geplante längere Wartungen werden als Systemmeldung angekündigt.

## 5. Datensicherung und Wiederherstellung

| Kennzahl | Zielwert (angestrebt) | Grundlage |
|---|---|---|
| Sicherungsintervall Datenbank | täglich (03:17 UTC) und vor jedem Update | automatische, verschlüsselte Sicherung |
| Datenverlust im Störfall (RPO) | bis zu 24 Stunden | tägliche Sicherung |
| Wiederherstellungszeit (RTO) | kein Zielwert festgelegt | wöchentlicher Wiederherstellungstest belegt Machbarkeit, nicht Dauer |
| Aufbewahrung der Sicherungen | 14 Tage (täglich), 30 Tage (vor Updates) | Speicherort derzeit derselbe Server; ein externes Sicherungsziel ist noch nicht aktiv |

## 6. Support

| Thema | Zielwert (angestrebt) |
|---|---|
| Kanal | Supportfunktion in der Plattform; E-Mail support@ryh.de; Telefon +49 69 94323281; Hilfe-Center https://help.ryh.de |
| Supportzeiten | Werktage; feste Supportzeiten werden nicht zugesichert |
| Eingangsbestätigung einer Supportanfrage | 1 Werktag |
| Lösungsziel | 3 Werktage |

## 7. Störungskommunikation

Störungen und Wartungen werden als Systemmeldung in der Plattform angezeigt; bei Datenschutzverletzungen gilt AVV Ziffer 8.

## 8. Keine Gutschriften

Solange keine Verfügbarkeit zugesichert ist, bestehen keine Service-Gutschriften. Gesetzliche Rechte bleiben unberührt.
Abweichende Zusagen nur in Sonderbedingungen (`special_terms`).
