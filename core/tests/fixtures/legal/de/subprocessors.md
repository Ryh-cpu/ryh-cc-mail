---
doc_key: subprocessors
version: 0.1.0
language: de
status: draft
title: "Unterauftragsverarbeiter – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung. Anlage 3 zum AVV. Ausführliche Herleitung mit Fundstellen:
> `docs/legal/UNTERAUFTRAGSVERARBEITER.md`.

## 1. Erläuterung

Aufgeführt sind Dienstleister, die personenbezogene Daten der Kunden im Auftrag der Keyperion Germany GmbH verarbeiten oder
verarbeiten können. Status: **aktiv** = wird für Kundendaten genutzt; **bedingt** = nur wenn der Kunde die Funktion aktiviert;
**vorgesehen** = angebunden bzw. geplant, derzeit nicht aktiv.

## 2. Verzeichnis

| Nr. | Dienstleister | Zweck | Datenkategorien | Standort | Übermittlungsgrundlage | Status |
|---|---|---|---|---|---|---|
| 1 | [ZU BESTÄTIGEN: Hetzner (genaue Firma)] | Hosting des Servers ryh-ccmail-01 (Datenbank, Anwendung, Sicherungen), Server-Sicherungen | alle Kundendaten | [ZU BESTÄTIGEN: Rechenzentrum, EU] | innerhalb EU/EWR [ZU BESTÄTIGEN] | aktiv |
| 2 | Resend [OFFEN: genaue Firma, vermutlich Resend, Inc., USA] | Versand ausgehender E-Mails, Zustell- und Beschwerdeereignisse (Webhook), optional Abruf eingehender E-Mails | Empfängeradresse, Absender, Betreff, Inhalt, Anhänge, Zustellstatus | Unternehmenssitz USA; Versanddomain in EU-Region eingerichtet | [OFFEN: EU-US DPF-Zertifizierung oder SCC Modul 3 bestätigen; DPA abschließen] | aktiv (derzeit nur Testempfänger) |
| 3 | Anthropic PBC, USA | KI-Hilfen (Schreiben, Antwortvorschlag, Zusammenfassen, Übersetzen u. a.) auf Benutzeraktion | Aufgabentext, ggf. freigegebene Mail-Inhalte, geschwärzt; keine Kennungen | USA | [OFFEN: DPA, DPF/SCC, Zero Data Retention] | bedingt (Standard aus; global deaktiviert) |
| 4 | [ZU BESTÄTIGEN: Hetzner Storage Box (genaue Firma)] | externe verschlüsselte Sicherungskopie | verschlüsselte Datenbanksicherung | [ZU BESTÄTIGEN] | innerhalb EU [ZU BESTÄTIGEN] | vorgesehen |
| 5 | [OFFEN: Anbieter des eigenen Mailservers] | Postfächer, Webmail, IMAP/SMTP (Mailcow) | Postfachinhalte | [OFFEN] | [OFFEN] | vorgesehen (nicht in Betrieb) |

## 3. Keine Unterauftragsverarbeiter (zur Klarstellung)

| Dienst | Begründung |
|---|---|
| Ryh Identity (identity.beryh.com) | eigener Anmeldedienst der Betreiberin (Zitadel, Server ryh-identity-01). [ZU BESTÄTIGEN: Hosting-Anbieter dieses Servers – wäre ggf. weiterer Unterauftragsverarbeiter für Benutzerdaten.] |
| HeyData GmbH | externer Datenschutzbeauftragter, kein Auftragsverarbeiter |
| Tailscale | privates Verwaltungsnetz (Ende-zu-Ende verschlüsselt); verarbeitet Geräte- und Verbindungsmetadaten, keine Kundendaten im Klartext. [OFFEN: rechtlich einordnen] |
| Öffentliche DNS-Resolver (1.1.1.1, 9.9.9.9, 8.8.8.8) | Prüfung von DNS-Einträgen der Kundendomains; nur Domainnamen |
| GitHub, Lovable | Quellcode, Tests mit synthetischen Daten, Oberflächen-Build; keine Kundendaten |
| ClamAV (lokal) | Virenprüfung auf dem eigenen Server; nur Signatur-Updates aus dem Internet |
| Zoho (des Kunden) | E-Mail-Dienst des Kunden für seine Hauptdomain; vom Kunden selbst beauftragt |
| RyhPay | Abrechnungsdienst; Anbindung vorbereitet, ohne externe Aufrufe; keine Kontaktdaten |

## 4. Änderungen

Änderungen werden gemäß AVV Ziffer 6 angekündigt. Jede Änderung dieses Verzeichnisses ist eine neue Version.
