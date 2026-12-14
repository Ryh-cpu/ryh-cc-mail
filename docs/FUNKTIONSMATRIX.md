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
| Eigene Rollen (nur zuweisbare Rechte, höchstens eigene Rechte) | ✓ | I+T | Brief (ccm5-saas) |
| Organisationsregistrierung mit Slug-Prüfung, Onboarding | ✓ | I+T (Registrierung **gesperrt** bis Marktstart und Plattform-Absender) | Brief (ccm5-saas) |
| Sicherheitsrichtlinien (Sitzungsdauer, erlaubte Domains, Anhangsrichtlinie, Weiterleitungssperre) | ✓ | I+T (externe Versandfreigabe gespeichert, Durchsetzung folgt) | Brief (ccm5-saas) |
| Aufbewahrungsrichtlinien, Legal Hold | ✓ | I+T (Audit-Kette bleibt unberührt) | Brief (ccm5-saas) |
| Delegation (lesen, senden als, im Auftrag) | ✓ | I+T | Brief (ccm5-nachrichten) |
| EML-Export, ICS-Einladung in Nachrichten | ✓ | I+T | Brief (ccm5-nachrichten) |
| Rechnungen, Zusatzpakete (Anfrage statt Kauf, keine Preise in der API) | ✓ | I+T (Abrechnungsvorbereitung; RyhPay-Anbindung O) | Brief (ccm5-saas) |
| Support-Anfragen, Betreiber-Hinweise, Betreiber-Kontingente/-Gesundheit | ✓ | I+T | Brief (ccm5-saas) |
| Einladungen mit Identitätsbindung | ✓ | I+T | Brief |
| Audit-Protokoll mit Hash-Kette | ✓ | I+T | CCM1 |
| Sitzungsverwaltung, Abmeldung anderer Geräte | ✓ | I+T | Brief |
| Sprachen en/de/vi | ✓ (viele) | I+T (Backend-Seiten), Übersetzungen CCM1 fertig | Brief |
| Sicherung, Wiederherstellungstest, Rollback, CI | – | I+T | – |
| Betreiberkonsole (Organisationen, Qualität, Missbrauch, Tarife) | ✓ | I+T | Brief |
| Tarife ohne Preise, Kontingente, RyhPay-Ereignisse | ✓ | I+T (Tarife/Kontingente), V (RyhPay) | Brief |

## 2. Versand
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Einzel-/Gruppenmail (To/Cc/Bcc) | ✓ | I+T | CCM1 |
| Personalisierte Einzelversendung | ✓ (Mail Merge) | I+T | CCM1 |
| Anhänge mit Virenprüfung | ✓ | I+T | CCM1 |
| Idempotenz, Limits, Aufwärmstufen, Notbremse | teilw. | I+T | CCM1 |
| Geplanter Versand | ✓ | I+T | Brief |
| Verzögerter Versand mit Rückgängig | ✓ | I+T (Rückgängig-Fenster 0–30 s, Planung; Webmail-Postausgang ebenso) | Brief |
| Mehrere Signaturen, Org-Signatur | ✓ | I+T | Brief |
| Vorlagen | ✓ | I+T | Brief |
| KI: schreiben, verbessern, übersetzen, Betreff | ✓ (Zia) | I+T (standardmäßig aus; Freigabe je Org, nichts Vertrauliches ohne Zustimmung) | Brief |

## 3. Posteingang und klassische Mailfunktionen
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Organisations-Posteingang (Resend Inbound), Threading | ✓ | I+T | CCM1 |
| Antworten, Allen antworten, Weiterleiten | ✓ | I+T | Brief |
| Ordner, Archiv, Spam, Papierkorb (30 Tage) | ✓ | I+T | Brief |
| Suche (Betreff/Absender/Vorschau) | ✓ | I+T | Brief |
| Erweiterte Suche (Operatoren, Datum, Anhang, Größe) | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Sammelaktionen | ✓ | I+T | Brief |
| Persönliche Postfächer (IMAP/SMTP, eigene Domain) | ✓ | I+T Steuerung (Mailcow gemockt) · V Server | Brief |
| Tags/Etiketten, Favoriten (Stern) | ✓ | teilw. (eigene Ordner als Etiketten); Postfächer: I+T (Webmail-Gateway) | Brief |
| Filter und Regeln (Sieve) | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Abwesenheitsassistent | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Automatische Weiterleitung | ✓ | I+T Postfach-Weiterleitung (Admin-Freigabe für extern) · E Sieve-Regeln | Brief |
| Snooze | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Anhangsverwaltung (alle Anhänge, Suche) | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Spamfilter, Quarantäne, Freigabe | ✓ | V (Rspamd im Mailserver), Org-Posteingang: DMARC-Fail → Spam I+T | – |
| Absender-Sperrliste (eingehend) | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Benachrichtigungen (Web-Push, E-Mail-Digest) | ✓ | I+T (Webmail-Gateway; echter Betrieb wartet auf den eigenen Mailserver) | Brief |
| Sichere Offline-Nutzung | ✓ (App) | I+T (Delta-Sync-API; keine dauerhafte Speicherung von Mailinhalten, Anhängen oder Zugangsdaten im Browser, Antworten `no-store`) | Brief |
| KI: Zusammenfassen, Antwortvorschlag, Suche in natürlicher Sprache | ✓ | I+T (Zusammenfassen, Antwort; Suche: O) | Brief |

## 4. Domains und Postfachverwaltung
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Eigene Domains je Organisation, Eigentumsnachweis | ✓ | I+T (DNS/Mailcow gemockt) | Brief |
| DNS-Assistent mit SPF/DKIM/DMARC/MX-Prüfung | ✓ | I+T (DNS/Mailcow gemockt) | Brief |
| Persönliche und gemeinsame Postfächer | ✓ | I+T (Steuerung) / V (Server) | Brief |
| Aliase, Verteiler, Weiterleitungen | ✓ | I+T (Steuerung; moderierte Listen O) / V (Server) | Brief |
| Speicherplatz je Postfach/Organisation | ✓ | I+T (DNS/Mailcow gemockt) | Brief |
| App-Passwörter für externe Clients | ✓ | I+T (DNS/Mailcow gemockt) | Brief |
| Trennung Geschäftsmail (Mailcow) / Marketing (Resend) | – | V (Architektur in MAILSERVER.md) | – |

## 5. Zusammenarbeit
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Gemeinsame Postfächer | ✓ | I+T (Steuerung, Rechte je Mitglied) / V (Server) | Brief |
| Interne Kommentare, Erwähnungen | ✓ (Streams) | I+T (Zusammenarbeit) | Brief |
| Zuweisung, Bearbeitungsstatus | ✓ | I+T (Zusammenarbeit) | Brief |
| Gemeinsame Entwürfe, Freigabeprozesse | ✓ | I+T (Zusammenarbeit) | Brief |
| Bearbeitungshistorie | ✓ | teilw. (Audit) – I+T (Zusammenarbeit) | Brief |

## 6. Kontakte
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Kontakte, Tags, Beziehung, CSV-Import mit Zuordnung | ✓ | I+T | CCM1 |
| CSV-Export (formelsicher) | ✓ | I+T | Brief |
| Gruppen | ✓ | I+T | Brief |
| Benutzerdefinierte Felder, Geburtstag | ✓ | I+T | Brief |
| Segmente (Regel-Editor) | ✓ | I+T | Brief |
| Einwilligungen mit Nachweis, Double-Opt-in | ✓ | I+T | Brief |
| Sperrliste, Abmeldung One-Click | ✓ | I+T | Brief |
| Betroffenenrechte (Export, Vergessen) | teilw. | I+T | Brief |

## 7. Newsletter und Kampagnen
| Funktion | Zoho Campaigns | RyhCC Mail | UI |
|---|---|---|---|
| Kampagnen mit Zielgruppe, Einwilligungsprüfung, Impressum | ✓ | I+T (Freischaltung je Org durch Betreiber) | Brief |
| Testversand, Duplizieren, Planen, Pausieren | ✓ | I+T | Brief |
| Sprachvarianten je Empfänger | teilw. | I+T | Brief |
| Anmeldeformulare (einbettbar) | ✓ | I+T | Brief |
| Automationen (Willkommen, Geburtstag, Abläufe, Erinnerungen) | ✓ | I+T | Brief |
| Veranstaltungen mit Zu-/Absagen, ICS | teilw. | I+T | Brief |
| Öffnungen/Klicks (Opt-in, datenschutzfreundlich), Berichte | ✓ | I+T | Brief |
| Versandstatistik (Zustellung, Bounces, Beschwerden) | ✓ | I+T | Brief |
| HTML-Import, Medienbibliothek, Inhaltsblöcke | ✓ | I+T (Kampagnen-Ausbau) | Brief |
| A/B-Tests, dynamische Inhalte, Empfängerzeitzonen | ✓ | I+T (Kampagnen-Ausbau) | Brief |
| Folgeversand, Umfragen, Präferenzcenter | ✓ | I+T (Kampagnen-Ausbau) | Brief |
| Kampagnenarchiv (Webversion), exportierbare Berichte | ✓ | I+T (Kampagnen-Ausbau) | Brief |
| KI-Newsletter-Entwurf | ✓ | I+T | Brief |

## 8. Migration
| Funktion | Zoho | RyhCC Mail | UI |
|---|---|---|---|
| Migrationscenter IMAP (Zoho, Google, Microsoft, andere) | ✓ | I+T (Ziel-IMAP/Dovecot-Master wartet auf Infrastruktur, sonst `target_pending_infrastructure`; Microsoft/Google-OAuth2 V) | Brief |
| Kontakte-Import (CSV) | ✓ | I+T; vCard und Google-/Outlook-/Zoho-CSV I+T; Position/Abteilung/Telefon I+T | CCM1; Brief |
| Dublettenvermeidung, Fortschritt, Wiederaufnahme, Bericht | ✓ | I+T (mit IMAP-Attrappen getestet) | Brief |
| Kalender-Umzug | teilw. | bewusst außerhalb des Umfangs (docs/MIGRATION.md) | – |

## Stufenplan
- **Stufe 1–5 (live auf ryh-ccmail-01, Versand und Registrierung gesperrt):** Grundlagen, Versand, Org-Posteingang,
  Kontakte/Einwilligung, Kampagnen, Organisation, Betreiberkonsole, Felder/Segmente, Formulare/Automationen, Veranstaltungen,
  Öffnungen/Klicks (Opt-in), KI (aus), Domains/Postfächer-Steuerung, Webmail-Gateway, Zusammenarbeit, Kampagnen-Ausbau,
  Migrationscenter, Nachrichten-Extras, Schutzgrenzen für Automationen/Veranstaltungen, Organisation/SaaS,
  Ende-zu-Ende-Abläufe und Vertragsprüfung. 426 Tests grün bei jedem Deploy; alle 527 Operationen des Vertrags (2.3.0)
  werden mindestens einmal aufgerufen und streng gegen den Vertrag geprüft.
- **Vorbereitet, nicht in Betrieb:** Mailserver-Betrieb (Installation, DNS, TLS, Sicherung, Monitoring – `docs/MAILSERVER-RUNBOOK.md`).
- **Nach der Landung:** Mailserver (eigener Server, Port 25), Identity-Client, Resend-Schlüssel – siehe INBETRIEBNAHME.md.
