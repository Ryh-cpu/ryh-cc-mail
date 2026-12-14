---
doc_key: security_policy
version: 0.1.0
language: de
status: draft
title: "Sicherheitsrichtlinie und Meldung von Schwachstellen – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung; ersetzt keine anwaltliche Prüfung.

## 1. Zweck

Diese Richtlinie beschreibt die Sicherheitsgrundsätze von RyhCC Mail, die Pflichten der Kunden und den Weg zur Meldung von
Schwachstellen. Die konkreten Maßnahmen stehen in den TOM (`tom`).

## 2. Sicherheitsgrundsätze

1. Minimaler öffentlicher Zugang: nur HTTPS; Verwaltung nur über ein privates Netz.
2. Starke Anmeldung: Ryh Identity mit erzwungener Mehr-Faktor-Anmeldung; keine Token im Browser.
3. Mandantentrennung in der Datenbank (Row Level Security) und minimale Rechte.
4. Verschlüsselung im Transport (TLS, HSTS) und Verschlüsselung gespeicherter Geheimnisse (AES-256-GCM).
5. Nachvollziehbarkeit: manipulationsgeschütztes Protokoll ohne Inhalte.
6. Sichere Voreinstellungen: Versand, Marketing, KI und Messung standardmäßig aus.
7. Tests vor jedem Deployment, Rückfall auf den vorherigen Stand, tägliche Sicherung mit wöchentlichem Wiederherstellungstest.

## 3. Pflichten der Kunden

1. Rollen nach minimalen Rechten vergeben; ausgeschiedene Mitglieder unverzüglich entfernen.
2. Zulässige Einladungsdomains und Sitzungsdauer in den Sicherheitseinstellungen festlegen.
3. Anhangsrichtlinie (`block_risky`) nutzen, wenn riskante Dateitypen nicht benötigt werden.
4. Verdacht auf Kontoübernahme oder Datenabfluss sofort melden ({{org_security_contact}} → Betreiberin).

## 4. Meldung von Schwachstellen

4.1 Meldeweg: [OFFEN: Sicherheitskontakt festlegen. legal.beryh.com verweist auf eine Seite „Sicherheit melden“
(https://legal.beryh.com/sicherheit), deren Inhalt für diesen Entwurf nicht ausgewertet wurde; eine eigene Sicherheitsadresse
ist nicht veröffentlicht.]

4.2 Bitte melden Sie: betroffene Adresse/Funktion, Schritte zur Reproduktion, mögliche Auswirkung, Ihre Kontaktdaten.

4.3 Bitte unterlassen Sie: Zugriff auf Daten anderer, Veränderung oder Löschung von Daten, Denial-of-Service, Social
Engineering, Spam-Versand, automatisierte Massenscans.

4.4 Angestrebte Reaktionszeiten (nicht zugesichert): Eingangsbestätigung innerhalb von 3 Werktagen, erste Bewertung innerhalb
von 10 Werktagen. [OFFEN: Zielwerte bestätigen.]

4.5 Wer sich an diese Regeln hält und Schwachstellen vertraulich meldet, wird von der Betreiberin nicht rechtlich verfolgt.
[OFFEN: Safe-Harbor-Formulierung rechtlich prüfen.]

## 5. Sicherheitsvorfälle

Bei Vorfällen mit Personenbezug informiert die Betreiberin betroffene Kunden nach AVV Ziffer 8. Organisationsweite Hinweise
erscheinen als Systemmeldung in der Plattform.

## 6. Zertifizierungen

Die Betreiberin verfügt derzeit über keine Sicherheitszertifizierung und keinen externen Penetrationstest.
