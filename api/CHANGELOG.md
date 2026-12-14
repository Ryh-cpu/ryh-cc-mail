# API-Vertrag RyhCC Mail – Änderungen

Regeln: docs/API-VERTRAG.md. Version in `api/VERSION`; jede Version hat hier einen Abschnitt `## <version> – <datum>`.
Brechende Änderungen nur nach Abstimmung mit der Oberfläche (Lovable) und nur mit einer Zeile je Kennung aus
`node tools/apidiff.js` im Abschnitt der Version:

    - BREAKING (abgestimmt): `<kennung>` – Begründung, mit wem/wann abgestimmt

## 2.1.0 – 2026-12-14

Erster versionierter Stand des Vertrags (vorher `2.0.0-pilot` ohne Versionsführung). Ab hier gelten die Regeln aus
docs/API-VERTRAG.md (additiv, Abkündigung mit zwei Releases Vorlauf, Bündel für Lovable).

Bereiche (288 Operationen, ein Bündel aus `api/openapi.yaml` + 13 Fragmenten):
- Kern (`openapi.yaml`): Anmeldung (OIDC), `/api/me`, Organisation wechseln, Kontakte, CSV-Import, Anhänge, Nachrichten
  (Entwurf, Prüfung, Vorschau, Versand, Empfänger), Posteingang, Organisation (Einstellungen, Logo, Mitglieder, Nutzung, Protokoll).
- `mailbox`: Ordner, Papierkorb, Suche, Signaturen, Vorlagen, Zähler.
- `contacts`: Gruppen, Einwilligungen (inkl. Double-Opt-in), Export, Auskunft/Löschung, Sperrliste.
- `campaigns`: Newsletter/Kampagnen, Zielgruppe, Test, Versand und Planung, Statistik, geplante Einzelnachrichten.
- `org`: Einstellungen, Rollen, Einladungen, Mitglieder, Änderungsanträge, Datenexport, RyhPay-Status.
- `admin`: Betreiberkonsole (Organisationen, Tarife, Limits, Freigaben, Domains, Qualität, Fehler, Protokoll).
- `segments`: Kontaktfelder, Feldwerte, Segmente.
- `automation`: Formulare (inkl. öffentlicher Formularseiten), Automationen, Läufe.
- `tracking`: Öffnungs-/Klickmessung (Einstellungen, Berichte, Widerspruch).
- `events`: Veranstaltungen, Einladungen, Rückmeldungen.
- `domains`: eigene Domains, Postfächer, Aliase, Verteiler (Mailcow).
- `ai`: KI-Assistenz (optional, standardmäßig aus).
- `public`: öffentliche Seiten (Abmeldung, Double-Opt-in, Veranstaltung, Klick/Pixel, Logo) und Webhook.
- `errors` (neu): Fehlercode-Katalog `ErrorCode` (106 Codes mit HTTP-Status, de/en) und `ErrorBody`.

Neu im Vertrag (additiv):
- Je Operation `x-permission`, `x-permission-conditional`, `x-feature`, `x-gates` (gegen den Code geprüft);
  Vokabular in `x-annotations` (openapi.yaml), allgemeine Fehlerantworten in `x-common-responses`.
- `OkResult`, Schemas für bisher nur beschriebene Antworten (Papierkorb/Wiederherstellen/Entwurf aus Vorlage → `Message`,
  Betreiber: Änderungsantrag entscheiden, DNS-Prüfung festhalten, Webhook), Medientypen der öffentlichen Seiten
  (text/html, text/calendar, image/gif, image/png, text/plain).
- Fehlende, aber gelieferte Antwort-Status ergänzt: 429 `limit_reached` (Kontakt anlegen, Import übernehmen, Anhang,
  Postfach ändern), 403 `external_forwarding_disabled` und 409 `address_taken` (Aliase, Verteiler), 404 (Postfach anlegen,
  Zielgruppen-Vorschau, alle `/api/ai/*` bei global abgeschalteter KI), 404/503 öffentliche Formularseite, 410 Double-Opt-in,
  422 Rückmeldung Veranstaltung.

Korrekturen (Vertrag an das tatsächliche Verhalten angeglichen, für die Oberfläche nicht brechend):
- `openapi.yaml` war kein gültiges YAML (Zusammenfassung mit `: ` in Zeile 268) – strenge Parser (js-yaml, PyYAML) brachen ab.
- `Me.permissions`: feste Aufzählung (nur Kernrechte) ersetzt durch Muster `bereich.recht` – der Server liefert längst auch
  campaigns.*, automation.*, events.*, ai.* usw.
- `null` zugelassen, wo der Server `null` liefert: `Message.recipients.resolved_count`, Vorschau `recipient`,
  `/api/org/usage` → `quality_7d.*_rate`.
- `PATCH /api/org/settings` `legal_website`: leerer Text (Wert entfernen) zulässig.
- `PATCH /api/contacts/{id}/custom`: `[]` zum Entfernen eines Mehrfachauswahl-Werts zulässig (wie beschrieben).
- Import-Zuordnung (`mapping`): auch `birthday` und `custom.<key>` (Kontaktfelder).
- Fragmente ohne eigene `security` (`public.yaml`): beim Bündeln bekommt jede ihrer Operationen ausdrücklich
  `security: []` – sonst hätten die öffentlichen Seiten im Bündel die Sitzungspflicht des Kerns geerbt.

Abweichungen gegenüber den Wünschen der Oberfläche (`/api/ext`-Vorschläge aus docs/lovable-stand/api-wuensche.md):
siehe Mapping-Dokument.
