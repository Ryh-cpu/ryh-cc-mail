---
doc_key: subprocessors
version: 1.0.0
language: de
status: published
title: "Unterauftragsverarbeiter – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

## 1. Erläuterung

Dieses Verzeichnis ist Anlage 3 zum AVV. Aufgeführt sind Dienstleister, die personenbezogene Daten der Kunden im Auftrag der
Keyperion Germany GmbH verarbeiten oder verarbeiten können. Status: **aktiv** = wird für Kundendaten genutzt; **bedingt** = nur
wenn die Organisation die Funktion selbst einschaltet.

## 2. Verzeichnis

| Nr. | Dienstleister | Zweck | Datenkategorien | Standort | Übermittlungsgrundlage | Status |
|---|---|---|---|---|---|---|
| 1 | Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Deutschland | Hosting des Servers ryh-ccmail-01 (Datenbank, Anwendung, Anmeldedienst Ryh Identity, Datensicherungen) | alle Kundendaten sowie Benutzer- und Anmeldedaten | Rechenzentrum Nürnberg, Deutschland | keine Drittlandübermittlung | aktiv |
| 2 | Resend, Inc., USA | Versand ausgehender E-Mails, Zustell- und Beschwerdeereignisse (Webhook), optional Abruf eingehender E-Mails | Empfängeradresse, Absender, Betreff, Inhalt, Anhänge, Zustellstatus | Unternehmenssitz USA; Versand über Kundendomains in Region EU (Irland); Systemmails (Einladungen, Anmeldung) über `system.ccmail.beryh.com` in Region Japan | Auftragsverarbeitungsvertrag von Resend einschließlich EU-Standardvertragsklauseln; für Japan Angemessenheitsbeschluss | aktiv |
| 3 | OpenAI Ireland Ltd., Dublin, Irland; Verarbeitung auch durch OpenAI, L.L.C., USA | KI-Hilfen (Schreiben, Antwortvorschlag, Zusammenfassen, Übersetzen u. a.) auf Benutzeraktion | Aufgabentext, ggf. freigegebene Mail-Inhalte, geschwärzt; keine Kennungen | Irland, USA | Art. 44 ff. DSGVO | bedingt (standardmäßig aus; nur wenn die Organisation KI selbst einschaltet; derzeit plattformweit nicht aktiv) |

Ein eigener Mailserver für Postfächer ist noch nicht in Betrieb. Vor seiner Inbetriebnahme wird dieses Verzeichnis als neue
Version ergänzt.

## 3. Keine Unterauftragsverarbeiter (zur Klarstellung)

| Dienst | Begründung |
|---|---|
| Ryh Identity (auth.ccmail.beryh.com) | eigener Anmeldedienst der Betreiberin (Zitadel), betrieben auf demselben Server wie die Plattform; kein weiterer Unterauftragsverarbeiter |
| HeyData GmbH | externer Datenschutzbeauftragter, kein Auftragsverarbeiter |
| Tailscale | privates Verwaltungsnetz (Ende-zu-Ende verschlüsselt); verarbeitet Geräte- und Verbindungsmetadaten, keine Kundendaten im Klartext |
| Öffentliche DNS-Resolver (1.1.1.1, 9.9.9.9, 8.8.8.8) | Prüfung von DNS-Einträgen der Kundendomains; nur Domainnamen |
| GitHub, Lovable | Quellcode, Tests mit synthetischen Daten, Oberflächen-Build; keine Kundendaten |
| ClamAV (lokal) | Virenprüfung auf dem eigenen Server; nur Signatur-Updates aus dem Internet |
| Zoho (des Kunden) | E-Mail-Dienst des Kunden für seine Hauptdomain; vom Kunden selbst beauftragt |
| RyhPay | Abrechnungsdienst; Anbindung vorbereitet, ohne externe Aufrufe; keine Kontaktdaten |

## 4. Änderungen

Änderungen werden gemäß AVV Ziffer 6 mindestens 30 Tage vorher angekündigt. Jede Änderung dieses Verzeichnisses ist eine neue
Version.
