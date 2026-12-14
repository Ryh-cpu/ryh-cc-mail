# RyhCC Mail – Funktionsmatrix und Wettbewerbsvergleich (Zoho Mail / Workplace / Campaigns)

Stand 2026-12-14. Zustände: **I+T** implementiert und automatisiert getestet (auf ryh-ccmail-01 eingespielt) ·
**IA** implementiert, Integration/Deploy läuft · **E** in Entwicklung (Strang läuft) · **V** vorbereitet (Architektur/Schnittstelle,
noch ohne Infrastruktur) · **O** offen (geplant, noch nicht begonnen). Backend = Claude, Oberfläche = Lovable (Spalte „UI“:
CCM1 = gebaut, Brief = Lovable-Auftrag liegt vor, – = noch kein Auftrag).

Wichtig: Die Backend-Tests laufen gegen eine echte Postgres; externe Dienste (Resend, Ryh Identity, Mailcow, KI-Anbieter, DNS)
sind in Tests **gemockt**. Echt geprüft ist die Integration erst nach der Inbetriebnahme (siehe INBETRIEBNAHME.md).

## 1. Grundlagen, Sicherheit, Betrieb
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Mandantentrennung (RLS FORCE, Definer-Funktionen mit org_guard) | ✓ | I+T | – |
| Anmeldung SSO/OIDC, MFA-Pflicht | ✓ | I+T (Ryh Identity; Einrichtung wartet auf Token) | CCM1 |
| Rollen owner/admin/sender/viewer, Rechte-Matrix | ✓ | I+T | Brief |
| Einladungen mit Identitätsbindung | ✓ | I+T | Brief |
| Audit-Protokoll mit Hash-Kette | ✓ | I+T | CCM1 |
| Sitzungsverwaltung, Abmeldung anderer Geräte | ✓ | I+T | Brief |
| Sprachen en/de/vi | ✓ (viele) | I+T (Backend-Seiten), Übersetzungen CCM1 fertig | Brief |
| Sicherung, Wiederherstellungstest, Rollback, CI | – | I+T | – |
| Betreiberkonsole (Organisationen, Qualität, Missbrauch, Tarife) | ✓ | E | Brief folgt |
| Tarife ohne Preise, Kontingente, RyhPay-Ereignisse | ✓ | I+T (Tarife/Kontingente), V (RyhPay) | Brief |

## 2. Versand
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Einzel-/Gruppenmail (To/Cc/Bcc) | ✓ | I+T | CCM1 |
| Personalisierte Einzelversendung | ✓ (Mail Merge) | I+T | CCM1 |
| Anhänge mit Virenprüfung | ✓ | I+T | CCM1 |
| Idempotenz, Limits, Aufwärmstufen, Notbremse | teilw. | I+T | CCM1 |
| Geplanter Versand | ✓ | I+T | Brief |
| Verzögerter Versand mit Rückgängig | ✓ | O (Stufe 4 Webmail) | – |
| Mehrere Signaturen, Org-Signatur | ✓ | I+T | Brief |
| Vorlagen | ✓ | I+T | Brief |
| KI: schreiben, verbessern, übersetzen, Betreff | ✓ (Zia) | E | Brief folgt |

## 3. Posteingang und klassische Mailfunktionen
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Organisations-Posteingang (Resend Inbound), Threading | ✓ | I+T | CCM1 |
| Antworten, Allen antworten, Weiterleiten | ✓ | I+T | Brief |
| Ordner, Archiv, Spam, Papierkorb (30 Tage) | ✓ | I+T | Brief |
| Suche (Betreff/Absender/Vorschau) | ✓ | I+T | Brief |
| Erweiterte Suche (Operatoren, Datum, Anhang, Größe) | ✓ | O (Stufe 4) | – |
| Sammelaktionen | ✓ | I+T | Brief |
| Persönliche Postfächer (IMAP/SMTP, eigene Domain) | ✓ | V (Mailserver-Strang: Mailcow-Steuerung) | Brief folgt |
| Tags/Etiketten, Favoriten (Stern) | ✓ | teilw. (eigene Ordner als Etiketten) – O (Stufe 4) | – |
| Filter und Regeln (Sieve) | ✓ | O (Stufe 4) | – |
| Abwesenheitsassistent | ✓ | O (Stufe 4, Sieve vacation) | – |
| Automatische Weiterleitung | ✓ | E (Mailserver-Strang, mit Admin-Freigabe) | Brief folgt |
| Snooze | ✓ | O (Stufe 4) | – |
| Anhangsverwaltung (alle Anhänge, Suche) | ✓ | O (Stufe 4) | – |
| Spamfilter, Quarantäne, Freigabe | ✓ | V (Rspamd im Mailserver), Org-Posteingang: DMARC-Fail → Spam I+T | – |
| Absender-Sperrliste (eingehend) | ✓ | O (Stufe 4) | – |
| Benachrichtigungen (Web-Push, E-Mail-Digest) | ✓ | O (Stufe 4) | – |
| Sichere Offline-Nutzung | ✓ (App) | O (Stufe 4: Delta-Sync-API; PWA-Cache ohne Mailinhalte im Klartext auf Geräten ohne Sperre) | – |
| KI: Zusammenfassen, Antwortvorschlag, Suche in natürlicher Sprache | ✓ | E | Brief folgt |

## 4. Domains und Postfachverwaltung
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Eigene Domains je Organisation, Eigentumsnachweis | ✓ | E | Brief folgt |
| DNS-Assistent mit SPF/DKIM/DMARC/MX-Prüfung | ✓ | E | Brief folgt |
| Persönliche und gemeinsame Postfächer | ✓ | E (Steuerung) / V (Server) | Brief folgt |
| Aliase, Verteiler, Weiterleitungen | ✓ | E / V | Brief folgt |
| Speicherplatz je Postfach/Organisation | ✓ | E | Brief folgt |
| App-Passwörter für externe Clients | ✓ | E | Brief folgt |
| Trennung Geschäftsmail (Mailcow) / Marketing (Resend) | – | V (Architektur in MAILSERVER.md) | – |

## 5. Zusammenarbeit
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Gemeinsame Postfächer | ✓ | V | – |
| Interne Kommentare, Erwähnungen | ✓ (Streams) | O (Stufe 4) | – |
| Zuweisung, Bearbeitungsstatus | ✓ | O (Stufe 4) | – |
| Gemeinsame Entwürfe, Freigabeprozesse | ✓ | O (Stufe 4) | – |
| Bearbeitungshistorie | ✓ | teilw. (Audit) – O (Stufe 4) | – |

## 6. Kontakte
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Kontakte, Tags, Beziehung, CSV-Import mit Zuordnung | ✓ | I+T | CCM1 |
| CSV-Export (formelsicher) | ✓ | I+T | Brief |
| Gruppen | ✓ | I+T | Brief |
| Benutzerdefinierte Felder, Geburtstag | ✓ | E | Brief folgt |
| Segmente (Regel-Editor) | ✓ | E | Brief folgt |
| Einwilligungen mit Nachweis, Double-Opt-in | ✓ | I+T | Brief |
| Sperrliste, Abmeldung One-Click | ✓ | I+T | Brief |
| Betroffenenrechte (Export, Vergessen) | teilw. | I+T | Brief |

## 7. Newsletter und Kampagnen
| Funktion | Zoho Campaigns | RyhCC Mail | UI |
|---|---|---|---|
| Kampagnen mit Zielgruppe, Einwilligungsprüfung, Impressum | ✓ | I+T (Freischaltung je Org durch Betreiber) | Brief |
| Testversand, Duplizieren, Planen, Pausieren | ✓ | I+T | Brief |
| Sprachvarianten je Empfänger | teilw. | I+T | Brief |
| Anmeldeformulare (einbettbar) | ✓ | E | Brief folgt |
| Automationen (Willkommen, Geburtstag, Abläufe, Erinnerungen) | ✓ | E | Brief folgt |
| Veranstaltungen mit Zu-/Absagen, ICS | teilw. | E | Brief folgt |
| Öffnungen/Klicks (Opt-in, datenschutzfreundlich), Berichte | ✓ | E | Brief folgt |
| Versandstatistik (Zustellung, Bounces, Beschwerden) | ✓ | I+T | Brief |
| HTML-Import, Medienbibliothek, Inhaltsblöcke | ✓ | O (Stufe 4) | – |
| A/B-Tests, dynamische Inhalte, Empfängerzeitzonen | ✓ | O (Stufe 4) | – |
| Folgeversand, Umfragen, Präferenzcenter | ✓ | O (Stufe 4) | – |
| Kampagnenarchiv (Webversion), exportierbare Berichte | ✓ | O (Stufe 4) | – |
| KI-Newsletter-Entwurf | ✓ | E | Brief folgt |

## 8. Migration
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Migrationscenter IMAP (Zoho, Google, Microsoft, andere) | ✓ | O (Stufe 4, setzt Postfächer voraus) | – |
| Kontakte-Import (CSV) | ✓ | I+T; vCard O | CCM1 |
| Dublettenvermeidung, Fortschritt, Wiederaufnahme, Bericht | ✓ | O (Stufe 4) | – |

## Stufenplan
- **Stufe 1–2 (live, versandgesperrt):** Grundlagen, Versand, Org-Posteingang, Kontakte/Einwilligung, Kampagnen, Organisation.
- **Stufe 3 (läuft):** Sicherheitskorrekturen, Betreiberkonsole, Felder/Segmente, Formulare/Automationen, Veranstaltungen, Tracking/Statistik.
- **Stufe 4 (gestartet/folgt):** Mailserver + Domains/Postfächer, KI; danach Webmail-Gateway (klassische Funktionen, Offline),
  Zusammenarbeit, Kampagnen-Ausbau, Migrationscenter.
