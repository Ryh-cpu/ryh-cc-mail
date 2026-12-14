---
doc_key: tom
version: 0.1.0
language: de
status: draft
title: "Technische und organisatorische Maßnahmen (Art. 32 DSGVO) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung. Anlage 2 zum AVV. Beschrieben ist nur, was im Repository belegt ist (Fundstellen in
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Nicht Belegtes ist als [OFFEN] oder [ZU BESTÄTIGEN] markiert. Es bestehen keine
> Zertifizierungen.

## 1. Geltungsbereich

Die Maßnahmen gelten für die Plattform RyhCC Mail (API, Worker, Datenbank, Virenprüfung, Webserver) auf dem Server
ryh-ccmail-01 sowie für den Betrieb durch die Keyperion Germany GmbH. Für Unterauftragsverarbeiter gelten deren eigene
Maßnahmen (Anlage 3).

## 2. Vertraulichkeit

### 2.1 Zutrittskontrolle
Rechenzentrum des Hosting-Anbieters. [ZU BESTÄTIGEN: Anbieter, Standort und dessen Zutrittsmaßnahmen; das Repository nennt
Hetzner-Sicherungen des Servers, aber keinen Standort.]

### 2.2 Zugangskontrolle
- Öffentlich erreichbar sind nur HTTP/HTTPS (Ports 80/443); alle anderen Dienste nur intern bzw. auf 127.0.0.1.
- Administrativer Zugang (SSH) nur über das private Netz Tailscale; kein öffentlicher SSH-Zugang.
- Anmeldung der Benutzer ausschließlich über Ryh Identity (OpenID Connect, Authorization Code mit PKCE, vertraulicher
  Client); Mehr-Faktor-Anmeldung wird für alle Kundenorganisationen erzwungen.
- Betreiberkonsole nur für eingetragene Betreiber und nur mit MFA; jeder lesende Zugriff wird protokolliert.
- Sitzungstoken: 32 Byte Zufall, in der Datenbank nur als SHA-256-Hash; Sitzung höchstens 12 Stunden.
- Geheimnisse werden über eine Einmal-Eingabeseite übernommen (nur Eingabe, 30 Minuten gültig) und nicht angezeigt.

### 2.3 Zugriffskontrolle
- Mandantentrennung in der Datenbank durch Row Level Security (erzwungen, `FORCE`) auf allen Mandantentabellen; Mandant nur aus
  der Sitzung.
- Getrennte Datenbankrollen für API und Worker mit minimalen Rechten; mandantenübergreifende Funktionen nur als geprüfte
  `SECURITY DEFINER`-Funktionen mit zusätzlicher Mandantenprüfung (`org_guard`).
- Rollen- und Rechtekonzept je Organisation (owner, admin, sender, viewer, eigene Rollen ohne Rechteausweitung; durch
  Datenbank-Trigger abgesichert).
- Automatisierte Tests prüfen je Funktionsbereich, dass fremde Kennungen nicht zugänglich sind.

### 2.4 Trennungskontrolle
Mandantenfähige Datenhaltung mit RLS (siehe 2.3); Test- und Entwicklungsläufe auf Wegwerf-Datenbanken, nicht auf
Produktivdaten.

### 2.5 Pseudonymisierung und Datenminimierung
- Sperrliste nur als SHA-256-Hash von Organisation und Adresse.
- „Kontakt vergessen“ ersetzt Adressen im Versandverlauf durch Pseudonyme.
- IP-Adressen nur gekürzt (/24, /48) im Protokoll; bei der Öffnungs-/Klickmessung keine IP und kein User-Agent in der Datenbank.
- Keine Zugriffsprotokolle von Webserver und Anwendungsserver.
- KI: Schwärzung von E-Mail-Adressen, Telefonnummern, IBAN-ähnlichen Kennungen und langen Ziffernfolgen vor der Übermittlung
  (Minimierung, keine Anonymisierung).

## 3. Integrität

- Transportverschlüsselung: HTTPS mit automatisch verwalteten Zertifikaten, HSTS (1 Jahr, inkl. Subdomains); Mailserver-
  und IMAP-Verbindungen mit TLS-Prüfung über das private Netz.
- Verschlüsselung gespeicherter Geheimnisse (Provider-Schlüssel, Postausgang für Rückruf/geplanten Versand) mit AES-256-GCM,
  an den Datensatz gebunden.
- Einmal-Token (Einladung, Double-Opt-in, Abmeldung, Messung) als HMAC bzw. nur als Hash gespeichert.
- Protokoll (`ccm.audit`) nur ergänzbar und durch eine SHA-256-Hash-Kette gesichert; Aufbewahrungsläufe verändern es nicht.
- Eingaben werden geprüft; HTML wird bereinigt; strenge Content-Security-Policy ohne fremde Quellen; Webmail lädt keine
  externen Bilder.
- Anhänge werden auf Viren geprüft (lokaler ClamAV-Dienst).
- Schreibende API-Aufrufe verlangen einen eigenen Anfrage-Header (CSRF-Schutz).

## 4. Verfügbarkeit und Belastbarkeit

- Tägliche Datenbanksicherung (03:17 UTC), Aufbewahrung 14 Tage; Sicherung vor jedem Update, 30 Tage; Prüfsumme je Datei;
  Sicherungsverzeichnis nur für root lesbar.
- Wöchentlicher automatischer Wiederherstellungstest in einer Wegwerf-Datenbank.
- Externe, verschlüsselte Kopie (AES-256, Schlüsselableitung PBKDF2) **vorbereitet**, aber nur aktiv, wenn ein Ziel
  konfiguriert ist. [ZU BESTÄTIGEN: externes Sicherungsziel aktiv? Empfehlung INBETRIEBNAHME E6: Hetzner Storage Box.]
- Zusätzliche Sicherungen des gesamten Servers beim Hosting-Anbieter. [ZU BESTÄTIGEN: aktiviert, Aufbewahrung.]
- Gesundheitsprüfungen der Dienste, Lebenszeichen der Worker, Betriebsereignisse ohne Inhalte.
- Rückfall auf den vorherigen Stand je Commit (Rollback), additive Datenbankmigrationen, Tests vor jedem Deployment.
- Versandschutz: Tages-, Monats-, Stunden- und Aufwärmgrenzen, automatische Notbremse bei hohen Bounce- oder
  Beschwerdequoten, faire Verteilung zwischen Organisationen.
- Es werden keine Verfügbarkeitszahlen zugesichert (siehe `sla`). Für den geplanten eigenen Mailserver gelten Zielwerte
  RPO 24 h / RTO 4 h (noch nicht in Betrieb).

## 5. Verfahren zur regelmäßigen Überprüfung

- Kontinuierliche Integration bei jedem Push (Tests mit Datenbank, Shellcheck, Konfigurationsprüfung, Geheimnissuche).
- Automatisierte Tests vor jedem Deployment (derzeit 426 Tests, alle 527 API-Operationen abgedeckt) und Vertragsprüfung.
- Neue Migrationen werden vorher gegen eine Kopie des Live-Stands geprüft.
- Interne Sicherheitsprüfung des Gesamtstands mit dokumentierten Korrekturen. [OFFEN: externer Penetrationstest – nicht
  erfolgt.]

## 6. Datenschutzfreundliche Voreinstellungen

Externer Versand gesperrt bis zur Freigabe; Marketing aus; KI dreifach aus (Betreiber, Tarif, Inhaber); Öffnungs-/Klickmessung
aus; Registrierung geschlossen; externe Weiterleitung aus; externe Bilder blockiert; keine Zugriffsprotokolle.

## 7. Löschung

Siehe Löschkonzept (`retention`): automatische Fristen für Sitzungen, Token, Entwurfsanhänge, Papierkorb, Messrohdaten,
Registrierungen; Aufbewahrungsrichtlinie je Organisation; Legal Hold.

## 8. Organisatorische Maßnahmen

- Betreiberrollen (`operator_admin`, `operator_support` u. a.) mit getrennten Rechten; Betreiberhandlungen protokolliert.
- Freigaben mit Personenbezug (z. B. Live-Versand, Marketing) werden mit Name und Zeitpunkt gespeichert.
- [OFFEN: Vertraulichkeitsverpflichtung, Schulung, Notfall- und Incident-Prozess, Berechtigungsüberprüfung in Textform
  dokumentieren.]

## 9. Nicht zugesichert / offen

- [OFFEN: Verschlüsselung der Datenträger bzw. der Datenbank im Ruhezustand – im Repository nicht belegt.]
- [OFFEN: Standort und Zertifizierungen des Rechenzentrums.]
- Keine Zertifizierung der Betreiberin (ISO 27001, SOC 2 o. Ä.).
