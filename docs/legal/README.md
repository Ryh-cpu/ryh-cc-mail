# Rechtstexte RyhCC Mail – Übersicht

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.** Stand 2026-12-14. Alle Dokumente haben `status: draft`,
> `valid_from: null` und `review_required: true`. Nichts davon ist veröffentlicht oder rechtsverbindlich; es handelt sich um
> Arbeitsentwürfe ohne Rechtsberatung. Eine rechtliche Freigabe durch Claude erfolgt nicht.

## 1. Struktur

```
docs/legal/
  README.md                    diese Übersicht, Versionierung, Freigabe, offene Punkte
  PLATZHALTER.md               alle {{platzhalter}} für die automatische Erzeugung
  QUELLEN.md                   Rechts- und Unternehmensquellen mit URL, Abrufdatum, Ladestatus
  UNTERAUFTRAGSVERARBEITER.md  Verzeichnis mit Herleitung (im Code angebunden vs. aktiv)
  ARCHITEKTUR-ABGLEICH.md      Beleg jeder Zusage im Code/Doku
  VIETNAM-SHESLAYS.md          PDPL-/Übermittlungsanalyse SheSlays, Checkliste
  MARKETING-PRUEFUNG.md        UWG/DSGVO/TDDDG/Vietnam/CAN-SPAM/CASL, Empfehlungen T1–T10
  de/<doc_key>.md              Referenzfassung (maßgeblich vorbehaltlich Rangfolgeklausel)
  en/<doc_key>.md              englische Arbeitsübersetzung
  vi/<doc_key>.md              vietnamesische, nicht geprüfte Übersetzung
```

| doc_key | Titel | Zweck |
|---|---|---|
| `impressum` | Impressum | Anbieterkennzeichnung (§ 5 DDG) |
| `agb` | AGB (B2B) | Hauptvertrag, nur Unternehmer |
| `datenschutz` | Datenschutzhinweise | Website/Plattform, Hinweise für Empfänger |
| `avv` | Auftragsverarbeitungsvertrag | Art. 28 DSGVO, Vietnam-Zusatz, Anlagen 1–5 |
| `tom` | TOM | Anlage 2 zum AVV |
| `subprocessors` | Unterauftragsverarbeiter | Anlage 3 zum AVV |
| `aup` | Nutzungsrichtlinie | zulässige Nutzung |
| `anti_spam` | Anti-Spam-Richtlinie | Einwilligung, Pflichtangaben, Länderhinweise |
| `retention` | Löschkonzept | Fristen und Mechanismen |
| `ai_terms` | KI-Zusatzbedingungen | Text für `/legal/ai-data-processing` (`DPA_VERSION`) |
| `subscription_terms` | Abonnementbedingungen | Tarif, Grenzen, Vergütung, Laufzeit |
| `security_policy` | Sicherheitsrichtlinie | Grundsätze, Schwachstellenmeldung |
| `abuse_reporting` | Missbrauch melden | Meldeweg und Bearbeitung |
| `sla` | Service-Beschreibung | Zielwerte, angestrebt, nicht zugesichert |
| `pilot_agreement` | Pilotvereinbarung | SheSlays; [ENTWURF – Laufzeit 90 Tage vorbehaltlich Bestätigung] |
| `special_terms` | Sonderbedingungen | Vorlage für Abweichungen je Organisation |

Jede Datei beginnt mit YAML-Frontmatter (`doc_key`, `version`, `language`, `status`, `title`, `valid_from`, `replaces`,
`review_required`) und hat in allen drei Sprachen dieselbe Abschnittsnummerierung (`## 1.`, `### 2.1`, Ziffern `1.1`).

## 2. Versionierung

1. Semantische Versionierung **je Dokument und Sprache** (`MAJOR.MINOR.PATCH`), alle drei Sprachfassungen eines Dokuments tragen
   dieselbe Version.
   - PATCH: Schreib-/Übersetzungskorrekturen ohne inhaltliche Änderung.
   - MINOR: inhaltliche Ergänzung ohne Verschlechterung für den Kunden (z. B. neuer Unterauftragsverarbeiter nach Ankündigung).
   - MAJOR: Änderung von Rechten/Pflichten.
2. Eine in Kraft gesetzte Version wird **nie geändert**. Änderungen nur als neue Version; `replaces` nennt die Vorversion
   (`<doc_key>@<version>`), die alte Fassung bleibt für bestehende Verträge abrufbar (Ablage z. B. unter
   `docs/legal/archive/<doc_key>/<version>/<sprache>.md` – Vorschlag für den Technikstrang).
3. Erzeugte Kundendokumente speichern Dokumentversion, Platzhalterwerte und Prüfsumme (Nachweis, welche Fassung vereinbart wurde).
4. `ai_terms`: Bei inhaltlicher Änderung `DPA_VERSION` in `core/ccm/ai.py` erhöhen (Inhaber müssen neu bestätigen).

## 3. Freigabeprozess

1. **Entwurf** (`status: draft`, `review_required: true`, `valid_from: null`) – jetzt.
2. **Juristische Prüfung** durch eine Kanzlei (deutsches/EU-Recht) und – für SheSlays – durch eine in Vietnam zugelassene Kanzlei;
   Klärung aller [OFFEN]-Punkte; vietnamesische Übersetzung fachlich prüfen lassen.
3. **Freigabe durch Lars** (Geschäftsführer) in Textform mit Version.
4. Erst dann: `status: released`, `valid_from: <Datum>`, `review_required: false`; Veröffentlichung bzw. Verwendung in Verträgen.
5. Keine Veröffentlichung, kein Einsatz gegenüber Kunden vor Schritt 4.

## 4. Abweichungen zu legal.beryh.com

- Betreiberin laut legal.beryh.com: **Keyperion Germany GmbH** (Ryh ist eine Marke der Gesellschaft) – stimmt mit der Vorgabe
  überein; Firma, Anschrift, Geschäftsführer, Register, Telefon, E-Mails und DSB stimmen mit `ryh-legal-core/src/lib/compliance/company.ts` überein.
- Nicht veröffentlicht und daher offen: USt-IdNr., zuständige Aufsichtsbehörde, Abuse-/Sicherheitsadresse, Hosting-Anbieter.
- `ryh-legal-core` enthält zusätzlich Mobil- und Faxnummer, die nicht veröffentlicht sind und **nicht** übernommen wurden.
- legal.beryh.com nennt Anthropic bereits als Auftragsverarbeiter für ein „Ryh Communication Center“; die dortige
  Übermittlungsgrundlage ist ebenfalls offen (`[MISSING_TRANSFER_BASIS]`).

## 5. Gesammelte offene Punkte

### 5.1 Nur Lars kann klären (Fakten/Entscheidungen)

1. USt-IdNr. der Keyperion Germany GmbH (oder Bestätigung, dass keine vorhanden ist).
2. Hosting-Anbieter, Vertragspartner und Rechenzentrumsstandort von ryh-ccmail-01 (Repo deutet auf Hetzner) und von
   ryh-identity-01; AVV mit dem Hosting-Anbieter vorhanden?
3. Sind Hetzner-Server-Sicherungen aktiv? Externe Sicherung (Storage Box) bestellen/aktivieren?
4. Verschlüsselung der Datenträger/Datenbank im Ruhezustand vorhanden?
5. Resend: Vertragspartner, ist das Team „dergutachter“ der Keyperion zugeordnet? DPA abschließen; DPF-Status.
6. Anthropic: DPA, Zero Data Retention, Nicht-Training schriftlich, Region – vor jeder KI-Freischaltung.
7. Produktspezifische Adressen: Support, Abuse, Sicherheit (legal.beryh.com/sicherheit prüfen).
8. Pilotlaufzeit 90 Tage bestätigen; kostenfrei oder individuelle Vergütung; Kündigungsfrist im Pilot.
9. Fristen: Löschung nach Vertragsende, Meldefrist an Kunden (Vorschlag 24 h), Ankündigung neuer Unterauftragsverarbeiter
   (Vorschlag 30 Tage), Supportzeiten und Reaktionsziele, Aufbewahrung Sicherheitsprotokoll, Supportanfragen, Sperrliste.
10. Haftungshöchstbetrag, Gerichtsstand, maßgebliche Sprache.
11. Entscheidung E1 (Reply-To) – wirkt auf Datenflüsse (Zoho vs. RyhCC-Posteingang).

### 5.2 Anwalt (Deutschland/EU)

1. Zuständige Aufsichtsbehörde (Hessen?) und Benennung im Impressum/Datenschutz.
2. Rangfolge der Vertragsdokumente und der Sprachfassungen; Zustimmungsfiktion bei AGB-Änderungen (B2B).
3. Haftungsbeschränkungen (auch im kostenfreien Pilot) nach § 307 BGB.
4. Übermittlungsgrundlagen: Resend, Anthropic (DPF/SCC Modul 3); Rückübermittlung an vietnamesische Kunden (SCC Modul 4).
5. TDDDG § 25 für Öffnungspixel im Modus `aggregate`; Kopplung der Messungs-Einwilligung an die Newsletter-Einwilligung.
6. Aufbewahrung von Einwilligungsnachweisen nach „Kontakt vergessen“; Dauer der Sperrlisten-Hashes; Protokollfrist.
7. Einordnung nach KI-VO Art. 50 (Anbieter/Betreiber, Kennzeichnung KI-Text) und Omnibus (EU) 2026/1744.
8. NIS2/BSIG: Betroffenheit nach Mitarbeiterzahl/Umsatz (voraussichtlich unter den Schwellen).
9. Safe-Harbor-Klausel der Sicherheitsrichtlinie; DSA-Einordnung öffentlicher Archiv-/Formularseiten.
10. Steuerliche Behandlung bei Kunden in Vietnam.

### 5.3 Anwalt (Vietnam)

1. Rollen nach PDPL und eigene Pflichten der Keyperion als ausländischer Auftragsverarbeiter (eigenes Dossier, DSB, Kooperation
   mit A05).
2. Zeitpunkt der Einreichung der Folgenabschätzung Übermittlung (vor oder binnen 60 Tagen nach erster Übermittlung; Vorprüfung).
3. Anwendbarkeit der Ausnahmen nach PDPL Art. 38; Bezugsgröße der 5-%-Sanktion.
4. Dekret 91/2020 und Nachfolgeentwurf: Betreffkennzeichnung, Frequenzgrenze, Absenderangaben, Bestätigung der Abmeldung.
5. Datenlokalisierung (CSL 116/2025, VO 333/2026) – Bestätigung, dass derzeit nicht ausgelöst.
6. Fachliche Prüfung der vietnamesischen Übersetzungen.

### 5.4 Technikstrang (aus ARCHITEKTUR-ABGLEICH und MARKETING-PRUEFUNG)

T1 Pixel in `aggregate` nur mit Einwilligung · T2 Betreff-Präfix [QC]/[AD] · T3 strukturierte Evidenz für manuelle Einwilligungen ·
T4 Frequenzgrenze je Empfänger · T5 Telefon/E-Mail/Website im Absenderblock · T6 minimierter Einwilligungsnachweis nach
„vergessen“ · T7 sichere Rotation `CCM_UNSUB_KEY` · T8 Mustertexte Einwilligung/Datenschutz (de/en/vi) · T9 eigener
Messungszweck · T10 Präferenzcenter · außerdem: `ai_dpa()`-Werte als unbestätigt ausweisen, Verfahren „Organisation endgültig
löschen“, wirksame Protokollfrist, Löschfristen Support/Versanddaten, lokale Sicherungen verschlüsseln, externe Sicherung aktivieren.
