---
doc_key: anti_spam
version: 0.1.0
language: de
status: draft
title: "Anti-Spam-Richtlinie – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung; ersetzt keine anwaltliche Prüfung. Länderhinweise sind Kurzfassungen, keine
> vollständige Darstellung (Quellen in `docs/legal/QUELLEN.md`).

## 1. Grundsatz

Werbe-E-Mails (Newsletter, Kampagnen, werbliche Automationen) versendet der Kunde nur an Empfänger, die vorher ausdrücklich
eingewilligt haben oder für die eine gesetzliche Ausnahme nachweislich greift. Die Plattform setzt für Newsletter technisch
eine erteilte Einwilligung voraus; die rechtliche Verantwortung bleibt beim Kunden.

## 2. Einwilligung und Nachweis

2.1 Empfohlenes Verfahren ist Double-Opt-in: Die Plattform versendet eine Bestätigungsmail; die Einwilligung gilt erst nach
ausdrücklicher Bestätigung auf der Bestätigungsseite (Klick, kein bloßer Linkaufruf).

2.2 Gespeichert werden je Einwilligung: Zeitpunkt, Methode (`double_opt_in`, `form`, `imported_evidence`), Version des
Einwilligungstexts, gekürzte IP-Adresse und Nachweis. Maßgeblich ist der jüngste Eintrag je Kontakt.

2.3 Manuell erfasste oder importierte Einwilligungen (`form`, `imported_evidence`) sind nur zulässig, wenn der Kunde einen
belastbaren Nachweis (z. B. unterschriebenes Formular, Protokoll des früheren Systems) besitzt und dessen Fundstelle angibt.
Nach einer Abmeldung kann eine Einwilligung nur durch erneutes Double-Opt-in der Person wiederhergestellt werden.

2.4 Ändert sich die Adresse eines Kontakts, gilt die Einwilligung als widerrufen.

## 3. Pflichtangaben in jeder Werbe-E-Mail

1. Erkennbarer Absender und vollständiges Impressum des Kunden (Firma und Anschrift; ohne diese Angaben startet keine
   Kampagne).
2. Sichtbarer Abmeldelink in der Sprache der Nachricht (en/de/vi) und Kopfzeile `List-Unsubscribe` mit One-Click (RFC 8058).
3. Kein irreführender Betreff, keine verschleierten Kopfzeilen.

## 4. Abmeldung und Sperrliste

Abmeldungen wirken sofort und dauerhaft; sie werden als Hashwert gespeichert und überdauern das Löschen des Kontakts. Harte
Bounces und Beschwerden sperren die Adresse; sie können nicht entsperrt werden.

## 5. Listenhygiene und Grenzwerte

1. Keine gekauften oder fremden Listen (siehe `aup`).
2. Warnschwellen: Bounce-Quote 2 % (kritisch 4 %), Beschwerdequote 0,05 % (kritisch 0,08 %).
3. Automatische Notbremse: Erreicht die Bounce-Quote der letzten 7 Tage 4 % oder die Beschwerdequote 0,08 % (ab 50 versendeten
   E-Mails), wird der Versand der Organisation angehalten, bis die Betreiberin ihn wieder freigibt.
4. Neue Organisationen beginnen mit Aufwärmstufen (Start 150 E-Mails pro Tag).

## 6. Länderhinweise (Kurzfassung)

| Recht | Kernpflichten | Umsetzung in der Plattform |
|---|---|---|
| Deutschland – § 7 UWG | vorherige ausdrückliche Einwilligung, auch B2B; Ausnahme für Bestandskunden nur unter allen Voraussetzungen des § 7 Abs. 3 UWG (Hinweis bei Erhebung und in jeder Mail) | Einwilligung Pflicht; eine Bestandskunden-Ausnahme ist technisch **nicht** vorgesehen |
| EU – DSGVO / TDDDG § 25 | Rechtsgrundlage; Einwilligung für Zugriffe auf Endgeräte (z. B. Zählpixel) | Messung standardmäßig aus; empfängerbezogen nur mit Einwilligung |
| Vietnam – Dekret 91/2020/ND-CP; PDPL Art. 28 | vorherige Zustimmung; Kennzeichnung „[QC]“ oder „[AD]“ zu Beginn des Betreffs; höchstens 3 Werbe-E-Mails je Empfänger und 24 Stunden, soweit nicht anders vereinbart; Absenderangaben (Name, Telefon, E-Mail, Anschrift, Website) vor dem Abmeldebereich; Nachweise mindestens 1 Jahr | [OFFEN: Kennzeichnung im Betreff, Frequenzgrenze und Telefon/Website im Absenderblock fehlen technisch – siehe MARKETING-PRUEFUNG] |
| USA – CAN-SPAM | keine irreführenden Kopfzeilen/Betreffs, Kennzeichnung als Werbung, Postanschrift, Abmeldung binnen 10 Werktagen umsetzen und 30 Tage funktionsfähig halten | Impressum mit Anschrift, sofortige Abmeldung |
| Kanada – CASL | ausdrückliche oder (befristet) stillschweigende Einwilligung, Identifikation, Abmeldung binnen 10 Werktagen | Einwilligung Pflicht, sofortige Abmeldung |

[OFFEN: Die Angaben zu Vietnam beruhen auf Sekundärquellen und einer nicht amtlichen Übersetzung; ein Nachfolger von Dekret
91/2020 liegt im Entwurf vor.]

## 7. Verantwortung

Der Kunde ist für die Rechtmäßigkeit seines Versands verantwortlich. Verstöße können zur Pause des Versands und zur Kündigung
führen (`aup` Ziffer 5).
