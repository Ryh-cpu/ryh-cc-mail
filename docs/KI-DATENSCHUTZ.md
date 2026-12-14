# RyhCC Mail – KI-Funktionen: Datenschutz und Betrieb

Stand: 2026-12-14. Gilt für den Strang KI (`core/sql/120_ai.sql`, `core/ccm/ai.py`, `core/ccm/r_ai.py`, Vertrag `api/fragments/ai.yaml`).
**Rechtsprüfung offen** (DSGVO Art. 28/44 ff., Vietnam Dekret 13/2023) – siehe Abschnitt 8.

## 1. Grundsätze

1. **Standardmäßig aus – dreifach.**
   - Betreiber global: Umgebungsvariable `CCM_AI_ENABLED=1` nötig. Fehlt sie oder ist sie `0`, antworten alle `/api/ai/*` mit 404,
     die Oberfläche zeigt keine KI.
   - Betreiber je Tarif: `ccm.org_feature(org, 'ai')` (Betreiber-Strang 090). Gibt es die Funktion nicht, gilt KI als
     **nicht** freigeschaltet (bewusst kein Platzhalter mit `true`).
   - Organisation: `ccm.ai_settings.enabled` ist `false`, bis der **Inhaber** (Recht `ai.settings`) einschaltet.
2. **Einschalten nur mit Bestätigung.** Der Inhaber bestätigt den Text zur KI-Auftragsverarbeitung in der aktuellen Version
   (`DPA_VERSION` in `core/ccm/ai.py`, derzeit `2026-12-ai-1`). Gespeichert werden Benutzer, Zeitpunkt und Version
   (`data_processing_confirmed_by/at`, `dpa_version`). Die Datenbank verhindert `enabled = true` ohne Bestätigung (CHECK).
   Ändert sich der Text, wird die Version erhöht: KI ist dann gesperrt (`ai_confirmation_required`), bis neu bestätigt wird.
3. **Nur auf ausdrückliche Benutzeraktion.** Jeder Aufruf ist ein Klick eines angemeldeten Benutzers (POST mit Sitzung und
   `X-CCM-Request`). Es gibt **keine** KI-Worker-Runde: eingehende Mails werden nie automatisch an einen Anbieter geschickt,
   nichts wird im Hintergrund zusammengefasst oder klassifiziert.
4. **Vorhandene Mail-Inhalte nur mit eigener Freigabe.** Funktionen, die gespeicherte Mails verwenden (Antwortvorschlag,
   Zusammenfassung, Übersetzung einer eingegangenen Mail), brauchen `allow_mail_content = true` (Standard `false`),
   sonst 403 `ai_mail_content_not_allowed`. Zusätzlich Posteingang aktiv und Recht `inbox.read`.
   Die Suchhilfe (`search_assist`) wandelt nur die eingegebene Suchanfrage um und sieht keine Mails.
5. **Schwärzung (Standard an, `redact_pii`).** Vor dem Senden werden ersetzt: E-Mail-Adressen (`[[EMAIL_n]]`),
   IBAN-ähnliche Kennungen (`[[IBAN_n]]`), Telefonnummern ab 8 Ziffern (`[[PHONE_n]]`, Datumsangaben ausgenommen),
   lange Ziffernfolgen ab 6 Stellen (`[[NUMBER_n]]`). Die Zuordnung liegt nur im Arbeitsspeicher des einen Aufrufs und
   wird in der Antwort wiederhergestellt. Namen, Anschriften und Freitext werden **nicht** erkannt – das ist keine
   Anonymisierung, sondern eine Minimierung.
6. **Ergebnisse sind Vorschläge.** Nichts wird automatisch gesendet, gespeichert oder geändert. Jede Antwort trägt
   `suggestion_only/review_required`. Zurückgegebenes HTML wird mit `content.clean_html` bereinigt (gleiche erlaubte Tags wie
   im Composer, keine Skripte, Ereignisse, Bilder, `javascript:`-Links); Listen und Betreffzeilen sind reiner Text.
   Suchfilter werden gegen die zulässigen Parameter der bestehenden Endpunkte geprüft.
7. **Keine Inhalte in Protokoll, Logs oder Datenbank.**
   - `ccm.audit` (`ai.call`): nur Funktion, Ergebnis (`ok` oder Fehlercode), Token ein/aus, Modell, Anzahl Schwärzungen,
     Kennzeichen „Mail-Inhalt verwendet“. Keine Eingaben, Ausgaben, Adressen oder Nachrichten-IDs.
   - `ccm.ai_usage`: Zähler je Monat und Funktion (Aufrufe, Token).
   - Server-Log: nur HTTP-Status/Fehlerart des Anbieters, nie Text der Anfrage oder Antwort (auch keine Fehlermeldung des Anbieters).
   - `retention` ist fest `none`.
8. **Kein Training mit Kundendaten.** Nach den kommerziellen Bedingungen von Anthropic werden Eingaben/Ausgaben der API
   standardmäßig nicht zum Training verwendet (**vertraglich zu bestätigen**, siehe 8).
9. **Schutz vor eingeschleusten Anweisungen.** Mail-Inhalte gehen als markierte Daten (`<data>`) an das Modell, mit der
   Systemanweisung, darin enthaltene Anweisungen nicht zu befolgen. Da das Ergebnis nur ein bereinigter Vorschlag ist, den ein
   Mensch prüft, kann ein manipuliertes Ergebnis nichts auslösen.

## 2. Anbieter

| | |
|---|---|
| Anbieter | Anthropic PBC (Claude, Messages API `https://api.anthropic.com/v1/messages`, `anthropic-version: 2023-06-01`) |
| Modelle | Standard `claude-sonnet-5-5`; je Organisation wählbar `claude-opus-5-5`, `claude-haiku-5-5` (`CCM_AI_MODEL` setzt den Betreiber-Standard) |
| Schlüssel | `CCM_AI_ANTHROPIC_KEY` nur in der Server-Umgebung (`.env`), nie in DB, Protokoll oder Oberfläche |
| Region | Verarbeitung beim Anbieter, derzeit USA (**zu prüfen**: Datenresidenz-/Regionsoptionen von Anthropic) |
| Aufbewahrung | Ziel „keine“. **Zu prüfen:** Zero-Data-Retention ist eine vertragliche Vereinbarung mit Anthropic, kein Schalter im API-Aufruf. Ohne ZDR gelten die Standardfristen des Anbieters (Missbrauchsüberwachung). |
| Übermittelt | nur der Aufgabentext (Anweisung, Entwurf, ggf. freigegebene Mail-Inhalte, geschwärzt). Keine Benutzer-, Organisations- oder Kontakt-IDs, kein `metadata`-Feld. |
| Abstraktion | `ai.Provider.generate(task, inputs, locale)`; `AnthropicProvider` (httpx) und `MockProvider` (`CCM_AI_PROVIDER=mock`, nur Entwicklung). Weitere Anbieter (z. B. EU-gehostet) lassen sich ergänzen. |

## 3. Grenzen und Kontingente

| Umgebungsvariable | Standard | Wirkung |
|---|---|---|
| `CCM_AI_ENABLED` | `0` | globaler Schalter (nur `1` schaltet ein) |
| `CCM_AI_ANTHROPIC_KEY` | – | ohne Schlüssel: `ai_provider_unavailable` |
| `CCM_AI_MODEL` | `claude-sonnet-5-5` | Betreiber-Standardmodell |
| `CCM_AI_TIMEOUT` | `30` s | Zeitlimit je Anfrage (`ai_timeout`) |
| `CCM_AI_MAX_INPUT_CHARS` | `20000` | größere Eingaben → 413; Unterhaltungen werden von vorn gekürzt (neueste bleiben) |
| `CCM_AI_MAX_OUTPUT_TOKENS` | `4000` | Obergrenze; je Funktion kleiner (z. B. Betreff 300, Newsletter 3000) |
| `CCM_AI_RATE_PER_MIN` | `20` | Aufrufe je Benutzer und Minute (im Prozess; bei mehreren API-Prozessen je Prozess) |
| `CCM_AI_DEFAULT_MONTHLY_TOKENS` | `200000` | Monatskontingent (Token ein+aus) je Organisation, wenn der Tarif nichts festlegt |

Tarif-Kontingent: `ccm.plans.features.ai_tokens_month` (Zahl). Ist es erreicht: 429 `ai_quota_exceeded` bis Monatsende (UTC).
Das Kontingent ist „weich“: gleichzeitige Aufrufe können es um einen Aufruf überschreiten.

## 4. Rechte

| Recht | Rollen | erlaubt |
|---|---|---|
| `ai.use` | owner, admin, sender | KI-Funktionen nutzen, Verbrauch sehen |
| `ai.settings` | owner | Einschalten, Bestätigung, erlaubte Funktionen, Mail-Inhalte, Schwärzung, Modell |
| `campaigns.write` | (bestehend) | zusätzlich für den Newsletter-Entwurf |
| `inbox.read` | (bestehend) | zusätzlich für Funktionen mit Mail-Inhalten |

## 5. Funktionen

| Funktion | Pfad | Mail-Inhalt |
|---|---|---|
| Schreiben aus Stichpunkten | `POST /api/ai/compose` | nein |
| Antwortvorschlag | `POST /api/ai/reply` | ja |
| Verbessern | `POST /api/ai/improve` | nein (eigener Entwurf) |
| Übersetzen | `POST /api/ai/translate` | nur mit `inbound_id` |
| Zusammenfassen | `POST /api/ai/summarise` | ja |
| Betreffvorschläge | `POST /api/ai/subject-suggestions` | nein |
| Newsletter-Entwurf | `POST /api/ai/newsletter-draft` | nein |
| Suchhilfe | `POST /api/ai/search-assist` | nein |

Dazu `GET /api/ai/features` (was geht und warum nicht), `GET/PUT /api/ai/settings`, `GET /api/ai/data-processing`, `GET /api/ai/usage`.

## 6. Ablauf eines Aufrufs

Betreiberschalter → `ai.use` → Tarif → Organisation eingeschaltet und bestätigt → Funktion erlaubt → Anbieter vorhanden →
ggf. Mail-Inhalt freigegeben (RLS: fremde IDs → 404) → Kontingent → Ratenlimit → Schwärzung → Anbieter (ohne offene
DB-Transaktion) → Antwort prüfen (JSON), Platzhalter zurücksetzen, HTML bereinigen → Verbrauch zählen, Protokoll ohne Inhalte.
Fehler des Anbieters werden mit Fehlercode protokolliert; Token einer unbrauchbaren Antwort werden gezählt.

## 7. Betrieb

- Einschalten (Betreiber): `CCM_AI_ANTHROPIC_KEY` und `CCM_AI_ENABLED=1` in die Umgebung der API (Patch
  `docs/patches/ai-deploy-env.patch`), Tarif freischalten (Strang 090), Neustart.
- Abschalten im Notfall: `CCM_AI_ENABLED=0` + Neustart → sofort alles 404; gespeicherte Einstellungen bleiben.
- Schlüsselwechsel: neuen Schlüssel setzen, Neustart; alten bei Anthropic widerrufen.
- Nach Änderung des AVV-Textes: `DPA_VERSION` erhöhen (Deploy) → Inhaber müssen neu bestätigen.

## 8. Offene Punkte (vor Freischaltung für Kunden)

- [ ] **AVV/DPA mit Anthropic** abschließen (Unterauftragsverarbeiter, Standardvertragsklauseln/Drittlandübermittlung USA).
- [ ] **Zero Data Retention** bei Anthropic beantragen/bestätigen lassen (zu prüfen: Verfügbarkeit für das Konto).
- [ ] Nicht-Training mit Kundendaten schriftlich bestätigen (kommerzielle Bedingungen).
- [ ] Datenresidenz/Region prüfen (zu prüfen: Angebot von Anthropic für Verarbeitung außerhalb der USA).
- [ ] **Text der KI-Auftragsverarbeitung für Kunden** (de/en/vi) erstellen und unter `/legal/ai-data-processing` veröffentlichen;
      Version = `DPA_VERSION`.
- [ ] Datenschutzhinweise/Verzeichnis der Verarbeitungstätigkeiten um KI ergänzen; Unterauftragsverarbeiterliste.
- [ ] Rechtliche Prüfung Vietnam (Dekret 13/2023: grenzüberschreitende Übermittlung, Folgenabschätzung).
