# RyhCC Mail – Funktionsmatrix (Stand 14.12.2026, Runde 3)

Grundlage: funktionaler Vergleich mit Zoho Mail, Zoho Workplace und Zoho Campaigns. Zustände: implementiert (Oberfläche fertig, ruft vorhandenen Vertragsendpunkt), getestet (zusätzlich automatisierter Regeltest), teilweise (Oberfläche vorhanden, Teilfunktionen fehlen), vorbereitet (Oberfläche fertig, ruft vorgeschlagenen Endpunkt, zeigt bis dahin „Vorbereitet“), offen (weder Oberfläche noch Server).

## Klassische E-Mail
- Posteingang, Konversationen, Lesen in Sandbox-iframe: implementiert, getestet
- Verfassen mit Editor, Autosave, Versandbestätigung mit Idempotenzschlüssel: implementiert, getestet
- Entwürfe, Gesendet, Archiv, Spam, Papierkorb, Ordner: implementiert
- Geplante Nachrichten: vorbereitet
- Erweiterte Suche: implementiert im Frontend (Operatoren, Formular, Chips; getestet), Auswertung serverseitig vorbereitet
- Tags: vorbereitet (/api/ext/tags)
- Favoriten: vorbereitet (Stern im Lesefenster, Favoritenfilter in der Suche)
- Filter und Regeln: vorbereitet (/api/ext/rules)
- Abwesenheitsassistent: vorbereitet (/api/ext/vacation, Formular vollständig)
- Automatische Weiterleitung: vorbereitet (/api/ext/forwarding)
- Mehrere Signaturen: vorbereitet (/api/ext/signatures)
- Snooze: vorbereitet (Aktion im Lesefenster mit Vorschlägen, getestet; Liste)
- Später senden, Priorität, Signatur- und Vorlagenauswahl: vorbereitet; Versandrücknahme: vorbereitet (Zeitfenster vom Server)
- Anhangsverwaltung: implementiert (Upload, Anhangsübersicht mit Bildvorschau je Konversation)
- Spamfilter, Quarantäne: vorbereitet (/api/ext/quarantine)
- Absender-Sperrlisten: vorbereitet (/api/ext/blocklist)
- Benachrichtigungen: vorbereitet (/api/ext/notifications)
- EML-Export im Lesefenster: vorbereitet (GET /api/ext/messages/{id}/eml)
- ICS-Veranstaltungseinladung beim Verfassen: implementiert im Frontend (RFC-5545-Erzeugung, getestet), Anhängen vorbereitet
- Wiederherstellung gelöschter Nachrichten: vorbereitet (Wiederherstellen-Knopf im Papierkorb)
- E-Mail-Delegation (Lesen, Senden als, Senden im Auftrag) und Absenderwahl beim Verfassen: vorbereitet
- Sichere Offline-Nutzung: offen – bewusst keine dauerhafte Speicherung von Inhalten im Browser (Sicherheitsregel); nur Status bei fehlender Verbindung

## Domain- und Postfachverwaltung
- Versanddomains: vorbereitet
- DNS-Assistent MX/SPF/DKIM/DMARC: vorbereitet (POST /api/ext/dns/check)
- Persönliche und gemeinsame Postfächer, Speicher: vorbereitet (/api/ext/mailboxes, /api/ext/shared)
- Aliase: vorbereitet (/api/ext/aliases)
- Verteiler: vorbereitet (/api/ext/lists)
- Kontingente, Tarif: implementiert
- Rollen- und Berechtigungsmatrix, Sicherheit, Aufbewahrungsrichtlinien, Rechnungen, Zusatzpakete: vorbereitet
- Mitglieder: implementiert (/api/org/members)

## Zusammenarbeit
- Gemeinsame Postfächer: vorbereitet
- Zuweisungen mit Status: vorbereitet (/api/ext/assignments)
- Interne Kommentare mit @Erwähnungen (getestet), Zuweisung, Status, Freigabe, Verlauf: vorbereitet im Lesefenster
- Gemeinsame Entwürfe (Teilen beim Verfassen, eigene Liste): vorbereitet

## Newsletter und Kampagnen
- Visueller Blockeditor (13 Blocktypen, Design, Undo/Redo, Vorschau): implementiert, getestet
- Vorlagenbibliothek (7 Vorlagen): implementiert, getestet
- Medienbibliothek: vorbereitet (/api/ext/media)
- Wiederverwendbare Blöcke: vorbereitet (/api/ext/blocks)
- A/B-Tests: vorbereitet (/api/ext/abtests)
- Umfragen: vorbereitet (/api/ext/surveys)
- Präferenzcenter: vorbereitet (/api/ext/preferences)
- Kampagnenarchiv, exportierbare Berichte: vorbereitet (/api/ext/reports)
- Segmente, Formulare, Veranstaltungseinladungen, Automatisierungen, Statistik: vorbereitet
- HTML-Import (getestet), Duplizieren: implementiert; Testversand, dynamische Inhalte, Empfängerzeitzone, Folgeversand: vorbereitet; Kampagnenprüfung: implementiert, getestet; Assistent Gestaltung → Empfänger → Personalisierung → Prüfung → Terminierung → Auswertung: implementiert

## Migrationscenter
- Anbieterwahl Zoho/Google/Microsoft 365/IMAP, Umfang, Dublettenhinweis, Fortschrittsliste: vorbereitet (/api/ext/migrations)
- Zugangsdaten: werden nie im Browser gespeichert; OAuth bzw. Passwortabfrage muss der Server übernehmen

## KI
- Einstellungen mit Organisationsfreigabe und Einzelschaltern: vorbereitet (/api/ext/ai), Freigaberegel getestet
- KI-Aktionen im Verfassen, Lesefenster und Newsletter-Editor: vorbereitet, nur bei Serverfreigabe aktiv

## Infrastruktur (Claude)
- Klassischer Mailserver (z. B. Mailcow) für Postfächer, IMAP, Spamfilter; Resend nur für Marketingversand, getrennte IP/Domains
- Alle oben genannten /api/ext-Endpunkte in api/openapi.yaml aufnehmen

## Kontakte
- Kontraktfelder (Anrede, Name, Organisation, Sprache, Tags, Beziehung, Einwilligung mit Datum, Herkunft, Sperre): implementiert
- Position, Abteilung, Telefon, Gruppen, individuelle Felder, Notizen, Kommunikationshistorie: vorbereitet im Kontaktprofil
- vCard-Export: implementiert (aus geladener Liste, getestet); vCard-Import: Einlesen implementiert und getestet, Übernahme vorbereitet

## Öffentliche Website und Einstieg
- Produktwebsite /product mit sechs Bereichen, ehrlicher Verfügbarkeitskennzeichnung, Grundsätzen, Tarifübersicht ohne Preise, FAQ: implementiert
- Nicht angemeldete Besucher von / → /product, angemeldete → Arbeitsbereich: implementiert
- Onboarding-Assistent mit 11 Schritten (Pflicht: Konto, Typ, Daten; Rest überspringbar mit Merkliste): implementiert, getestet; Anlegen vorbereitet (Registrierung geschlossen bis Marktstart)
- Hilfe- und Supportcenter mit Suche, kontextbezogener Hilfe je Seite (getestet) und Supportanfrage: implementiert; Anfrage vorbereitet

## Betreiberbereich
- Organisationen, Tarife, Kontingente, Abonnements, Versandqualität, Domains, Systemmeldungen, Missbrauchsfälle, Betriebszustand, Mitarbeitende, Protokoll: vorbereitet (/api/operator/*), Zugang ausschließlich nach serverseitiger Prüfung (403 sonst)
