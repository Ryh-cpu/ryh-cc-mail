# RyhCC Mail – Auftrag CCM5: Nachrichten-Extras

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`).

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (bestehender Vertrag)
- `ryh-cc-mail/api/fragments/msgextras.yaml` (neuer Vertrag für dieses Modul)
- falls noch nicht im Projekt: `api/fragments/mailbox.yaml` und `api/fragments/contacts.yaml`

---

## 0. Worum es geht

Ergänzungen rund um den Composer und den Kontakt: Versandart wechseln, Priorität, geplanter Versand, Absender wählen
(auch in Vertretung), Senden rückgängig, Liste geplanter Nachrichten, Export als EML, Termineinladung anhängen,
Notizen und Verlauf beim Kontakt.

**Es gelten alle Regeln aus CCM1, Nachtrag 1, CCM2 bis CCM4 unverändert**, besonders:
- Nur Oberfläche. Kein Supabase, keine Lovable Cloud, keine Edge Functions, kein eigener Server-Code.
- Alle Aufrufe relativ (`/api/...`), `credentials: "same-origin"`, über den einen API-Client `src/lib/api.ts`.
  Jeder schreibende Aufruf (POST, PUT, PATCH, DELETE) schickt `X-CCM-Request: 1`.
- Typen aus dem Vertrag erzeugen (`openapi.yaml` **und** `fragments/msgextras.yaml`). Keine erfundenen Felder.
- Keine Beispieldaten. Mock-Adapter nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“.
- Rechte: Schaltflächen nach `me.permissions` ein- oder ausblenden; der Server prüft trotzdem (403 sauber anzeigen).

## 1. Zuordnung der gewünschten Pfade (`docs/api-wuensche.md`) zu den echten Endpunkten

**Die Pfade unter `/api/ext/*` gibt es nicht.** Bitte alle bisherigen Platzhalter durch die echten Endpunkte ersetzen:

| Wunsch (`/api/ext/...`) | Echter Endpunkt | Bemerkung |
|---|---|---|
| Entwurfsmodus ändern | `PATCH /api/messages/{id}/mode` `{mode, version, placeholders?}` | `group` = Alias für `conversation` |
| `GET /api/ext/messages/{id}/options` | `GET /api/messages/{id}/options` | |
| `PATCH /api/ext/messages/{id}/options` `{priority, send_at, identity_id}` | `PUT` **oder** `PATCH /api/messages/{id}/options` | nur Entwürfe; erhöht `version` |
| `GET /api/ext/sending/policy` | `GET /api/sending/policy` | Ändern: `PUT /api/sending/policy` (Recht `org.settings`) |
| `POST /api/ext/messages/{id}/recall` | `POST /api/messages/{id}/recall` | 409 `too_late` |
| `GET /api/ext/scheduled` | `GET /api/sending/scheduled` | **nicht** `/api/messages/scheduled` |
| Geplante Nachricht abbrechen | `DELETE /api/sending/scheduled/{id}` | Nachricht wird wieder Entwurf |
| `GET /api/ext/delegation` | `GET /api/delegations` | Plural |
| `POST /api/ext/delegation` `{user_id, mode}` | `POST /api/delegations` `{user_id, mode, sender_id?}` | |
| `DELETE /api/ext/delegation/{id}` | `DELETE /api/delegations/{id}` | 204 |
| `GET /api/ext/delegation/identities` | `GET /api/delegations/identities` | `{current, items:[{id,email,display_name,mode,kind,is_default}]}` |
| Auswahl der Vertretenden | `GET /api/delegations/candidates` | neu, ohne E-Mail-Adressen |
| `POST /api/ext/messages/{id}/invite` `{ics, title, …}` | `POST /api/messages/{id}/invite` `{title, starts_at, ends_at, location?, description?, timezone?}` | **`ics` wird ignoriert**, Server erzeugt die Datei |
| Einladung entfernen | `DELETE /api/messages/{id}/invite` | neu; `GET` liest die Einladung |
| `GET /api/ext/messages/{id}/eml` | `GET /api/messages/{id}/eml` | Download, kein JSON |
| EML aus einer Unterhaltung | `GET /api/conversations/{cid}/messages/{mid}/eml` | `mid` = eingegangene oder gesendete Mail |
| `GET/POST /api/ext/contacts/{id}/notes` | `GET/POST /api/contacts/{id}/notes` | dazu `PATCH`/`DELETE …/notes/{note_id}` |
| `GET /api/ext/contacts/{id}/history` | `GET /api/contacts/{id}/history` | `{items:[{id,kind,direction,subject,status,at}], next_cursor}` |

Markierungen, Tags und Suche sind **nicht** Teil dieses Auftrags.

## 2. Composer

### 2.1 Versandart wechseln
- Umschalter „Eine Mail an alle“ (`conversation`) / „Einzeln an jeden Kontakt“ (`individual`) im Entwurf.
- Aufruf `PATCH /api/messages/{id}/mode` mit der aktuellen `version`. Antwort ist die vollständige Nachricht plus `mode_change`;
  danach den Composer mit dieser Nachricht neu befüllen.
- Vor dem Umschalten einen Bestätigungsdialog zeigen:
  - zu „Einzeln“: „Adressen ohne Kontakt werden entfernt. Platzhalter wie {{first_name}} werden dann je Empfänger ersetzt.“
  - zu „An alle“: „Die Kontakte werden als Bcc eingetragen. Platzhalter werden nicht ersetzt.“ Mit Auswahl
    „Platzhalter stehen lassen“ (Standard) / „Platzhalter entfernen“ (`placeholders: "remove"`).
- Nach dem Wechsel anzeigen: `mode_change.dropped_addresses` (falls > 0) als Hinweis, `placeholders_inactive` als Warnung
  („Diese Platzhalter werden nicht ersetzt: …“). Die Erklärung „regulär“ ist zurückgesetzt – erneut abfragen.
- Fehler: 409 `version_conflict` → „Der Entwurf wurde inzwischen geändert“ + neu laden. 422 mit
  `details.fields.mode = "too_many_recipients"` → „Zu viele Empfänger für eine gemeinsame Mail (max. {details.max})“.
  Antworten (Entwurf mit Bezug) können nicht auf „Einzeln“ wechseln – Umschalter dort deaktivieren.

### 2.2 Optionen (Priorität, Absender, Zeitpunkt)
- Beim Öffnen eines Entwurfs `GET /api/messages/{id}/options` laden.
- Priorität: Auswahl Niedrig / Normal / Hoch → `PUT …/options {priority}`.
- Absender: Auswahl aus `GET /api/delegations/identities`. Anzeige „Name <adresse>“ plus Kennzeichen
  `send_as` → „senden als“, `on_behalf` → „im Auftrag von“. `null` = Standardabsender (`current`).
- Später senden: Datums-/Zeitauswahl (lokale Zeit, als ISO mit Zeitzone senden), 1 Minute bis 30 Tage → `PUT …/options {send_at}`.
  Ist `send_at` gesetzt, heißt die Senden-Schaltfläche „Planen für {Datum}“. Entfernen mit `send_at: null`.
- Jede Änderung erhöht `version`: danach die Prüfung vor dem Senden (`/check`) neu laden.
- 403 mit `details.code = "identity_not_allowed"` → „Diesen Absender dürfen Sie nicht verwenden“ und Auswahl zurücksetzen.

### 2.3 Senden rückgängig
- `POST /api/messages/{id}/send` liefert jetzt zusätzlich `undo_until` (oder `null`) und `scheduled_for`.
- Ist `undo_until` gesetzt: Toast „Wird gesendet … **Rückgängig**“ mit Countdown bis `undo_until`.
  Klick → `POST /api/messages/{id}/recall` → bei 200 den Entwurf wieder öffnen.
- 409 `too_late` → „Die Nachricht ist bereits unterwegs.“
- Einstellung in den Organisationseinstellungen (nur mit `org.settings`): „Senden rückgängig: 0 / 5 / 10 / 20 / 30 Sekunden“
  über `GET/PUT /api/sending/policy`.

### 2.4 Termineinladung
- Schaltfläche „Termin anhängen“ öffnet einen Dialog: Titel, Beginn, Ende, Ort, Beschreibung, Zeitzone
  (Vorbelegung aus dem Browser, z. B. `Europe/Berlin`).
- `POST /api/messages/{id}/invite` – **niemals selbst ICS erzeugen oder senden**. Antwort enthält die Nachricht (mit Anhang
  `invite.ics`) und `invite`. Erneutes Speichern ersetzt die Einladung. Entfernen: `DELETE …/invite`.
- Den Anhang `invite.ics` in der Anhangliste als „Termineinladung“ darstellen (nicht separat löschbar; nur über „Termin
  entfernen“).
- Hinweis klein im Dialog: „Teilnehmer sind die Empfänger in An und Cc. Manche Programme (z. B. Outlook) zeigen die Einladung
  als Anhang statt mit Zusage-Schaltflächen.“

## 3. Geplante Nachrichten
- Neuer Bereich „Geplant“ (Navigation unter Nachrichten): `GET /api/sending/scheduled` (Cursor-Blättern).
- Spalten: Betreff (`name`), geplant für (`scheduled_at`, lokale Zeit), Empfänger (`recipients`), „von mir“ (`mine`).
- Aktion „Planung aufheben“ → `DELETE /api/sending/scheduled/{id}` → Entwurf öffnen. 409 `too_late` wie oben.

## 4. Vertretung
- Neue Seite in den Einstellungen „Vertretung“:
  - Liste `GET /api/delegations` mit Spalten Person, Identität (`identity_email`), Art (`mode`), erteilt von (`grantor_name`)
    und Richtung (`granted` = „von mir erteilt“, `received` = „mir erteilt“).
  - „Vertretung erteilen“: Person aus `GET /api/delegations/candidates` (nur `can_send = true` für Sendemodi), Art
    „Senden als“ / „Im Auftrag senden“ / „Lesen“. owner/admin können zusätzlich eine Organisationsadresse (`sender_id`) wählen.
  - Entziehen → `DELETE /api/delegations/{id}` (bei `received` als „Vertretung abgeben“ beschriften).
- Fehler: 422 `details.code = "no_personal_identity"` → „Ihre Adresse liegt nicht auf einer verifizierten Versanddomain der
  Organisation“; `details.fields.user_id = "cannot_send"` → „Diese Person darf nicht senden“.
- Art „Lesen“ ist derzeit nur informativ (das Postfach ist für alle Mitglieder mit Leserecht sichtbar) – so beschriften.

## 5. Export als EML
- Menüpunkt „Als EML herunterladen“ an jeder Nachricht und jedem Eintrag einer Unterhaltung.
- Download direkt über einen Link (`<a href download>`) oder `fetch` + Blob; Dateiname vom Server übernehmen.
- Hinweis bei eingegangenen Mails: „Rekonstruiert aus den gespeicherten Teilen – keine Originalkopfzeilen oder Signaturen.“

## 6. Kontakt: Notizen und Verlauf
- Reiter „Notizen“: `GET/POST /api/contacts/{id}/notes`, Bearbeiten/Löschen nur wenn `can_edit` / `can_delete`.
  Notizen sind **Klartext** – nie als HTML rendern. Zähler „x / 5000“.
- Reiter „Verlauf“: `GET /api/contacts/{id}/history`. Symbol je `kind` (message, campaign, event, form, consent),
  Pfeil je `direction` (in/out), Betreff, Status, Zeitpunkt. Keine Inhalte. Verlauf zeigt nur, was die Rolle sehen darf.

## 7. Abnahme
- Alle Pfade aus Abschnitt 1 nutzen ausschließlich die echten Endpunkte; keine `/api/ext/*`-Aufrufe mehr im Code.
- Composer: Versandart, Priorität, Absender, Planung, Einladung funktionieren mit Fehlermeldungen wie beschrieben.
- Toast „Rückgängig“ mit Countdown; „Geplant“-Liste mit Planung aufheben.
- Vertretung erteilen/entziehen; Absenderauswahl zeigt danach die neue Identität.
- EML-Download für gesendete und eingegangene Mails; Notizen und Verlauf beim Kontakt.
- Viewer-Rolle: keine schreibenden Schaltflächen sichtbar.
