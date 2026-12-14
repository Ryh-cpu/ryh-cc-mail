# Prüfung der Marketing-Schutzmaßnahmen – RyhCC Mail

> **ENTWURF – rechtlich zu prüfen.** Stand 2026-12-14, Repository main 944522b. Keine Rechtsberatung; Ergebnis einer
> technischen Vorprüfung gegen die in `QUELLEN.md` genannten Normen. Vietnamesische Normen nur über Sekundärquellen bzw.
> nicht amtliche Übersetzungen ausgewertet.

## 1. Geprüfte Maßnahmen und Fundstellen

| Nr. | Maßnahme | Fundstelle |
|---|---|---|
| M1 | Marketing nur mit Betreiberfreigabe `orgs.marketing_enabled` | `docs/ENTWICKLUNG.md` Produktregeln, `deploy/ops/marketing.sh` |
| M2 | Newsletter nur bei jüngster Einwilligung `granted` und ohne Sperre; Prüfung beim Start und unmittelbar vor jedem Versand | `docs/ENTSCHEIDUNGEN.md` (Kampagnen), `core/ccm/worker.py` Z. 38 |
| M3 | Double-Opt-in: Token aus `CCM_UNSUB_KEY` abgeleitet, nur Hash gespeichert, Bestätigung per POST | `docs/ENTSCHEIDUNGEN.md` (Kontakte), `core/ccm/w_contacts.py` |
| M4 | `granted` nur über DOI oder mit Nachweis (`form`, `imported_evidence`) | `core/sql/020_contacts.sql` Z. 69–73, `core/ccm/r_contacts.py` Z. 405–442 |
| M5 | Einwilligungsnachweis: Zeitpunkt, Methode, Textversion, IP-Präfix, Evidenz | `core/sql/001_ccm_core.sql` Z. 178–188 |
| M6 | Abmeldung nur durch die Person umkehrbar (neues DOI) | `docs/ENTSCHEIDUNGEN.md` (050) |
| M7 | Adresswechsel = Widerruf | `docs/ENTSCHEIDUNGEN.md` (050) |
| M8 | List-Unsubscribe + One-Click (RFC 8058), sichtbarer Abmeldelink en/de/vi; Token ohne Ablauf | `core/ccm/unsub.py` Z. 34–49, `core/ccm/r_contacts.py` Z. 971, `core/ccm/w_campaigns.py` Z. 3 |
| M9 | Sperrliste als Hash, überdauert Kontaktlöschung; Bounces/Beschwerden nicht entsperrbar | `core/sql/001_ccm_core.sql` Z. 190–197, `core/sql/002_ccm_functions.sql` Z. 440–445 |
| M10 | Impressum (`legal_name`, `legal_address`) Pflicht für Kampagnenstart | `core/sql/030_campaigns.sql` Z. 222 |
| M11 | Keine Zielgruppe „alle Kontakte“ | `docs/ENTSCHEIDUNGEN.md` (050, `audience_required`) |
| M12 | Notbremse 4 % Bounce / 0,08 % Beschwerden (7 Tage, ab 50 Mails); Aufwärmstufen ab 150/Tag | `core/sql/002_ccm_functions.sql` Z. 447–455, `core/sql/001_ccm_core.sql` Z. 61–63 |
| M13 | Tracking `off` (Standard) / `aggregate` / `per_recipient`; empfängerbezogen nur Newsletter und nur bei Einwilligung, die Messung abdeckt; keine IP/User-Agent; Rohdaten 90 Tage; Widerspruch „Messung beenden“ | `docs/ENTSCHEIDUNGEN.md` (Strang 100), `core/sql/100_tracking.sql`, `core/ccm/tracking.py` |
| M14 | Präferenzcenter je Organisation, Standard aus | `core/sql/140_campaigns_plus.sql` Z. 199–205 |
| M15 | Externe Bilder im Webmail blockiert | `docs/ENTSCHEIDUNGEN.md` (Webmail), `deploy/Caddyfile` CSP |
| M16 | KI erzeugt nur Vorschläge, nie automatischer Versand | `docs/KI-DATENSCHUTZ.md` 1.6 |

## 2. Befunde

### 2.1 Deutschland – § 7 UWG

| Befund | Bewertung |
|---|---|
| Einwilligungspflicht für Werbe-E-Mails auch B2B technisch erzwungen (M1, M2) | erfüllt |
| DOI mit POST-Bestätigung und Protokoll (M3, M5) – entspricht der gängigen Nachweispraxis | erfüllt |
| Bestandskundenausnahme § 7 Abs. 3 UWG nicht vorgesehen | zulässig (strenger als Gesetz); Hinweis an Kunden, dass sie nicht genutzt werden kann |
| Manuelle Einwilligung `imported_evidence`/`form` nur mit Freitext-Nachweis (M4) – Beweisqualität hängt vom Kunden ab | **Risiko**: schwacher Nachweis möglich; Empfehlung T3 |
| Absenderkennung und Abmeldeadresse (§ 7 Abs. 2 Nr. 3 UWG) durch Impressum und Abmeldelink (M8, M10) | erfüllt |
| DOI-Bestätigungsmail selbst enthält keine Werbung (Text in `w_contacts.py` Z. 59) | erfüllt – Inhalt der Bestätigungsmail sollte werbefrei bleiben |

### 2.2 DSGVO

| Befund | Bewertung |
|---|---|
| Nachweis der Einwilligung (Art. 7 Abs. 1) durch M5 | erfüllt; aber Nachweis wird bei „Kontakt vergessen“ mitgelöscht (CASCADE) → **Spannungsfeld** Nachweis vs. Löschung (Empfehlung T6) |
| Widerruf so einfach wie Erteilung (Art. 7 Abs. 3) – One-Click | erfüllt |
| Datenminimierung bei Messung (keine IP/UA, Mindestgruppe 5) | erfüllt |
| Informationspflichten der Kunden (Art. 13) – Mustertexte fehlen | **offen**: Muster-Einwilligungstext und Datenschutzhinweis für Kunden erstellen (T8) |

### 2.3 TDDDG § 25 (Zählpixel, Klick-Weiterleitung)

| Befund | Bewertung |
|---|---|
| `per_recipient` nur mit Einwilligung, deren Textversion die Messung abdeckt (M13) | grundsätzlich geeignet; Einwilligung zur Messung ist an die Newsletter-Einwilligung gekoppelt (kein eigener Zweck) → **prüfen**, ob gesonderte Einwilligung nötig ist (Kopplung, Freiwilligkeit) |
| `aggregate` setzt ebenfalls ein Öffnungspixel (`tracking.py` Z. 228–262) – ohne Einwilligung des Empfängers | **Risiko**: Das Auslesen/Abrufen über ein Pixel kann unabhängig vom späteren Personenbezug unter § 25 TDDDG fallen (vgl. EDSA-Leitlinien 2/2023 zu Art. 5 Abs. 3 ePrivacy – nicht in diesem Lauf geladen). Empfehlung T1 |
| Klickzählung über Weiterleitung `/t/` ohne Speicherung auf dem Endgerät | geringeres Risiko; rechtlich prüfen |
| Widerspruch „Messung beenden“ unter der Abmeldeseite | erfüllt (über Einwilligungserfordernis hinaus) |

### 2.4 Vietnam – Dekret 91/2020/ND-CP und PDPL Art. 28

| Anforderung (Sekundärquellen) | Umsetzung | Bewertung |
|---|---|---|
| vorherige Zustimmung, Nachweis verifizierbar | M2–M5 | erfüllt |
| Kennzeichnung „[QC]“ oder „[AD]“ am Betreffanfang (Art. 18) | nicht vorhanden (keine Fundstelle) | **Lücke** – T2 |
| höchstens 3 Werbe-E-Mails je Empfänger und 24 h (Art. 13 Abs. 5) | keine empfängerbezogene Frequenzgrenze | **Lücke** – T4 |
| Absenderangaben Name, Telefon, E-Mail, Anschrift, Website vor dem Abmeldebereich (Art. 19) | nur `legal_name`, `legal_address` | **Lücke** – T5 |
| Abmeldung am Ende der Mail; eine werbefreie Bestätigung (Art. 20) | Abmeldelink + Bestätigungsseite | voraussichtlich erfüllt [OFFEN: ob Bestätigungsseite statt -mail genügt] |
| Nachweise mind. 1 Jahr aufbewahren (Art. 11 Abs. 7) | Nachweis wird mit Kontakt gelöscht; DOI-Token 90 Tage, Systemmails 180 Tage | **Lücke** – T6 |
| PDPL Art. 9: Schweigen ist keine Einwilligung, zweckgebunden | DOI, kein Opt-out-Modell | erfüllt |
| PDPL Art. 28: Information über Inhalt, Art und Häufigkeit; Tracking für zielgerichtete Werbung nur mit Einwilligung | Einwilligungstexte liegen beim Kunden; Tracking s. o. | **offen** – Mustertext T8 |

### 2.5 USA – CAN-SPAM, Kanada – CASL

| Anforderung | Bewertung |
|---|---|
| Postanschrift in jeder Werbemail | erfüllt über `legal_address` (Pflicht) |
| Abmeldung binnen 10 Werktagen, Link ≥ 30 Tage (CAN-SPAM) bzw. ≥ 60 Tage (CASL) funktionsfähig | erfüllt: sofortige Wirkung, Token ohne Ablauf (solange `CCM_UNSUB_KEY` nicht gewechselt wird – T7) |
| Kennzeichnung als Werbung (CAN-SPAM, „clear and conspicuous“) | nicht technisch erzwungen; Empfehlung T2 (optional global) |
| CASL: stillschweigende Einwilligung (befristet 2 Jahre) | nicht vorgesehen; nur ausdrückliche Einwilligung → strenger, zulässig |

### 2.6 KI-Funktionen im Marketing

Newsletter-Entwurf und Betreffvorschläge sind Vorschläge ohne automatischen Versand (M16). Kein Einfluss auf Einwilligung oder
Empfängerauswahl. [OFFEN: Kennzeichnungspflicht KI-erzeugter Texte nach Art. 50 KI-VO prüfen – siehe `ai_terms` 7.]

## 3. Technische Empfehlungen für den Technikstrang

| Nr. | Empfehlung | Priorität | Grund |
|---|---|---|---|
| T1 | `aggregate`: Öffnungspixel nur bei Empfängern mit messungsdeckender Einwilligung; sonst nur Klickzählung – oder Pixel in `aggregate` ganz entfernen | hoch (vor Aktivierung von Tracking) | § 25 TDDDG |
| T2 | Pro Organisation/Land einstellbares Betreff-Präfix (`[QC]`/`[AD]`), für Organisationen mit Vietnam-Bezug standardmäßig an (Kennzeichen je Organisation, z. B. neues Feld) und im Kampagnen-Blocker geprüft | hoch (vor Marketing-Freigabe SheSlays) | Dekret 91/2020 Art. 18 |
| T3 | Manuelle Einwilligung: Pflicht-Upload bzw. strukturierte Evidenz (Quelle, Datum, Formularversion, Nachweis-Hash); Kennzeichnung „ohne DOI“ in Statistik; optional Sperre für Marketing bis DOI | mittel | Beweislast UWG/DSGVO |
| T4 | Empfängerbezogene Frequenzgrenze für Werbe-E-Mails (Standard 3/24 h für VN, konfigurierbar) in `enqueue_campaign`/Worker | hoch (VN) | Dekret 91/2020 Art. 13 |
| T5 | Organisationsfelder `legal_phone`, `legal_email`, `legal_website`; Pflicht für VN-Organisationen; im Footer vor dem Abmeldelink | hoch (VN) | Dekret 91/2020 Art. 19 |
| T6 | Bei „Kontakt vergessen“ minimierten Einwilligungsnachweis aufbewahren (Hash der Adresse, Zeitpunkte, Methode, Textversion) mit Frist mind. 1 Jahr, danach löschen | mittel | Nachweis vs. Löschung |
| T7 | Rotation von `CCM_UNSUB_KEY` nur mit Übergangsprüfung alter Tokens (alte Abmeldelinks müssen gültig bleiben) | mittel | CAN-SPAM/CASL/UWG |
| T8 | Mustertexte (de/en/vi) für Einwilligung inkl. optionaler Messung, Häufigkeit und Inhalt; Muster-Datenschutzhinweis für Kunden | hoch (vor Marketing) | DSGVO Art. 13, PDPL Art. 9/28 |
| T9 | Messungs-Einwilligung als eigener Zweck in `consents` (statt Ableitung über Textversion) erwägen | niedrig | Freiwilligkeit/Kopplung |
| T10 | Präferenzcenter für VN-Kunden aktivieren lassen (Pause, Sprache) | niedrig | PDPL Art. 28 (Häufigkeit) |

## English summary

German UWG/GDPR requirements are largely met: consent is technically mandatory for newsletters (also B2B), double opt-in with POST
confirmation and evidence, one-click unsubscribe (RFC 8058) with non-expiring tokens, hashed suppression list, mandatory imprint,
emergency brake. Risks: manual consent entries rely on free-text evidence; the `aggregate` tracking mode still embeds an open pixel
without recipient consent (TDDDG § 25); consent evidence is deleted together with the contact. Vietnam (Decree 91/2020): missing
subject label "[QC]"/"[AD]", missing per-recipient frequency cap (3 per 24 h), missing phone/email/website in the sender block,
evidence retention of at least one year not guaranteed. Recommendations T1–T10 above (high priority before marketing release for
SheSlays: T2, T4, T5, T8; before any tracking: T1).
