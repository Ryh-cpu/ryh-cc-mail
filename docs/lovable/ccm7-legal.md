# CCM7 – Legal Center (Brief für Lovable)

Vertrag: `api/fragments/legal.yaml` (im Bündel, Abschnitt „Unreleased – legal“ im CHANGELOG). Alles additiv; bestehende Pfade der
Oberfläche bleiben. Alle Aufrufe relativ, Schreiben mit `X-CCM-Request: 1`, Fehler `{error, details}`.

## 1. Zuordnung zu `src/lib/legal.ts`

| ui_key | doc_key (Server) | Pflicht | Hinweis |
|---|---|---|---|
| `terms` | `agb` | ja | Annahme per Klick |
| `privacy` | `datenschutz` | ja | Annahme per Klick |
| `dpa` | `avv` (+ `tom` als Anlage) | ja | wird als Vertrag unterzeichnet, nicht per Klick |
| `security` | `security_policy` | nein | nur lesen |
| `subprocessors` | `subprocessors` + Liste | nein | Liste zur Kenntnis nehmen |
| `sending` | `anti_spam` (+ `aup`) | nein | nur lesen |
| `ai` | `ai_terms` | nein | nur lesen |
| `history` | – | – | `GET /api/legal/history?doc_key=` |

`GET /api/legal/catalog?language=de|en|vi` liefert je ui_key: `status` (`released` | `not_released`), `version`, `released_at`,
`required`, `accepted`, `sha256`, `documents[]`; bei `dpa` zusätzlich `contract_status`, bei `subprocessors` `list_version`.
Den feinen Lebenszyklus (Entwurf, Prüfung …) sieht nur die Betreiberkonsole – die Oberfläche zeigt nur „freigegeben / noch nicht
freigegeben“. Text: `GET /api/legal/documents/{doc_key}?language=`; PDF: `…/pdf`.

## 2. Annahme (Klick)

`POST /api/legal/acceptances` mit `{ui_key|doc_key, version, language, sha256, signatory: {name, role, email, authorised: true}}`.
- `authorised` = Checkbox „Ich bin berechtigt, die Organisation zu vertreten“ (Pflicht).
- 201 neu, 200 bereits angenommen; 409 `document_not_released` (nicht freigegeben), 409 `version_conflict` (Text geändert → neu laden).
- Nur Rollen mit `org.security` (Owner/Admin); andere sehen den Stand ohne Knopf.
- Unterauftragsverarbeiter: `doc_key: "subprocessor_list"`, `version` = `list_version`, `sha256` aus `GET /api/legal/subprocessors`.

## 3. AVV (dpa)

1. Vorschau ohne Speichern: `POST /api/legal/contracts/preview` mit
   `{kind: "avv", language, controller: {legal_name}, address: {address, country}, signatory: {name, role}, contact: {email}}`.
   Antwort: `rendered_text`, `missing[]` (fehlende Angaben, im Text als `[name]` markiert), `draft: true`.
   Optional `fields` mit Kundenangaben (Rechtsform, Register, USt-ID, Datenschutz-/Sicherheitskontakt, Ort).
2. Speichern: `POST /api/legal/contracts` (gleiche Felder) → 201 Entwurf; fehlen Angaben → 422 mit `details.missing`.
3. Unterschreiben: `POST /api/legal/contracts/{id}/sign` mit `{sha256, signatory: {name, role, email, authorised: true}}`; der Name muss
   dem im Entwurf entsprechen. Danach Status `signed_customer` – „wartet auf Gegenzeichnung durch RyhCC“. Die Gegenzeichnung macht
   der Betreiber; erst dann ist das PDF ohne ENTWURF.
4. PDF: `GET /api/legal/contracts/{id}/pdf`.

Pilotvereinbarung analog mit `kind: "pilot_agreement"` (nur Tarif Pilot; Konditionen kommen vom Betreiber).

## 4. Stand und Hinweise

- `GET /api/legal/status` → `ready`, `items[]` (je Anforderung `ok`, `reason`), `sending_mode`, `marketing_enabled`.
  Solange `ready = false`, kann der Betreiber Live-Versand/Marketing nicht freischalten (409 `legal_not_ready`).
- `GET /api/legal/incidents` – freigegebene Sicherheitshinweise (nur Lesen).
- `GET /api/legal/operator-access` – Zugriffe des Betriebs auf die Organisation (ohne Namen) + `support_content_access`.
- `GET/PUT /api/legal/support-access` – befristete Zustimmung zu inhaltlichem Support (`enabled`, `reason`, `hours` 1–168), widerrufbar.
- `GET /api/legal/terms` – individuelle Bedingungen der Organisation (PDF unter `…/terms/{id}/pdf`).

## 5. Datenschutz-Bereich

- Betroffenenanfragen: `GET/POST /api/privacy/requests`, `GET/PATCH /api/privacy/requests/{id}`, Ausführen `POST …/execute`
  (Auskunft liefert die Exportdatei; Löschung verlangt `confirm_email`; Berichtigung `changes`; Einschränkung `lift`).
  Frist `due_at`, `overdue` anzeigen. Recht `contacts.export` (+ je Aktion contacts.write / contacts.delete).
- Aufbewahrung: `GET /api/privacy/retention` (Recht org.settings), nur Anzeige.
- Einwilligung: Mustertexte `GET /api/privacy/consent-templates` (Entwurf, rechtlich zu prüfen), verwendeten Wortlaut festhalten
  `POST /api/privacy/consent-texts`, manuelle Einwilligung mit Nachweis `POST /api/privacy/consents`
  (`evidence: {source, date, text_version, evidence_hash}`, Zweck `marketing` oder `tracking`), Statistik `GET /api/privacy/consent-stats`
  („mit DOI“ / „ohne DOI“ getrennt anzeigen).
- Organisationsexport und Löschantrag der Organisation bleiben `GET /api/org/export` und `POST /api/org/deletion-request`
  (`confirm_org_id`, `reason`).

## 6. Texte und Verhalten

- Ruhige, sachliche Hinweise; keine Formulierung, als sei etwas rechtlich geprüft, solange `review_required` gilt.
- Unbekannte Fehlercodes tolerieren. Neue: `legal_not_ready`, `document_not_released`, `document_immutable`.
- `legal.ccmail.beryh.com` nur als Information anzeigen (keine Weiterleitung einbauen).
