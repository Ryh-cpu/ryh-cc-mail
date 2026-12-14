# RyhCC Mail – Entwicklungsregeln (verbindlich für alle Ausbaustränge)

## Architektur
- Python 3.12, FastAPI, psycopg 3 (sync), Postgres 17, Schema `ccm`. Rollen: `ccm_owner` (Eigentümer, NOLOGIN), `ccm_app` (API), `ccm_worker` (Worker).
- Mandant (`org_id`) nur aus der Sitzung. Mandantendaten nur in `db.tenant(org_id)` (RLS FORCE, Policy `tenant` + `system` TO ccm_owner).
- Mandantenübergreifendes nur über `SECURITY DEFINER`-Funktionen mit `SET search_path = ''`; Funktionen, die die API mit `_org` aufruft,
  prüfen `ccm.org_guard(_org)`. Fehler aus SQL: `PERFORM ccm.fail('code', jsonb)` → HTTP-Status über `db.STATUS` (ggf. Mapping ergänzen im eigenen Modul nicht möglich → Code wählen, der passt: not_found, forbidden, conflict, invalid…).
- Rechte minimal: GRANT je Tabelle/Spalte nur, was die Rolle braucht. Neue Tabellen: RLS ENABLE + FORCE + beide Policies.
- Protokoll: `audit(cur, c, action, ttype, tid, details, req)` aus `ccm.app` (append-only Hash-Kette). Nie Inhalte, Adressen, Schlüssel ins Protokoll.

## Dateien je Strang (keine gemeinsamen Dateien ändern!)
| Strang | Migration | API-Modul | Worker-Modul | Tests | Vertrag | Lovable |
|---|---|---|---|---|---|---|
| Postfach | `core/sql/010_mailbox.sql` | `core/ccm/r_mailbox.py` | `core/ccm/w_mailbox.py` | `core/tests/test_mailbox.py` | `api/fragments/mailbox.yaml` | `docs/lovable/ccm2-postfach.md` |
| Kontakte/Einwilligung | `020_contacts.sql` | `r_contacts.py` | `w_contacts.py` | `test_contacts.py` | `contacts.yaml` | `ccm2-kontakte-einwilligung.md` |
| Kampagnen/Planung | `030_campaigns.sql` | `r_campaigns.py` | `w_campaigns.py` | `test_campaigns.py` | `campaigns.yaml` | `ccm2-kampagnen.md` |
| Organisation/RyhPay | `040_org.sql` | `r_org.py` | `w_org.py` | `test_org.py` | `org.yaml` | `ccm2-organisation.md` |
| Betreiber-Admin | `090_admin.sql` | `r_admin.py` | `w_admin.py` | `test_admin.py` | `admin.yaml` | `ccm2-betreiber.md` |
| Kontaktfelder/Segmente | `060_segments.sql` | `r_segments.py` | – | `test_segments.py` | `segments.yaml` | `ccm3-segmente.md` |
| Formulare/Automationen | `070_automation.sql` | `r_automation.py` | `w_automation.py` | `test_automation.py` | `automation.yaml` | `ccm3-automation.md` |
| Öffnungen/Klicks |`100_tracking.sql` | `r_tracking.py` | `w_tracking.py` | `test_tracking.py` | `tracking.yaml` | `ccm3-statistik.md` |
| Veranstaltungen | `080_events.sql` | `r_events.py` | `w_events.py` | `test_events.py` | `events.yaml` | `ccm3-veranstaltungen.md` |
| Domains/Postfächer (Mailcow) | `110_domains.sql` | `r_domains.py` (+ `mailcow.py`, `dnscheck.py`) | `w_domains.py` | `test_domains.py` | `domains.yaml` | `ccm4-domains-postfaecher.md` |
| KI (optional) | `120_ai.sql` | `r_ai.py` (+ `ai.py`) | – (bewusst keiner) | `test_ai.py` | `ai.yaml` | `ccm4-ki.md` |
| Migrationscenter | `160_migration.sql` | `r_migration.py` (+ `migrate_imap.py`, `vcard.py`) | `w_migration.py` | `test_migration.py` | `migration.yaml` | `ccm4-migration.md` |
| Webmail-Gateway (IMAP/SMTP/Sieve) | `150_webmail.sql` | `r_webmail.py` (+ `imapgw.py`, `webmail_mime.py`, `webmail_sieve.py`, `webmail_mailcow.py`, `searchq.py`) | `w_webmail.py` | `test_webmail.py` (+ `webmail_fake.py`) | `webmail.yaml` | `ccm4-webmail.md` |
Ausnahme: Strang Kampagnen darf in `core/ccm/worker.py` nur `build_payload` erweitern (List-Unsubscribe, Planung).
Bestehende Migrationen 001–006 nie ändern; Änderungen an bestehenden Funktionen per `CREATE OR REPLACE` in der eigenen Migration.

- API-Modul: `router = APIRouter()`, Hilfen `from .app import ctx, need, body_json, audit, lim, enc_cursor, dec_cursor, addr_list, client_ip, LIMIT, Fail`
  (wird automatisch eingebunden). Endpunkte synchron (`def`), Body über `body_json(await req.body())` nur in `async def`.
- Worker-Modul: `ROUNDS = [fn, ...]`, jede Funktion gibt die Zahl bearbeiteter Einträge zurück, fängt eigene Fehler, loggt ohne Inhalte.
- Neue Rechte (Permissions) über `INSERT INTO ccm.role_permissions` in der eigenen Migration (owner/admin/sender/viewer).
- Feature-Schalter je Mandant als Spalte in der eigenen Migration (`ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS …`) oder eigene Tabelle.

## Fehlerformat und Vertrag
- Antwort bei Fehler: `{"error": "<code>", "details": {...}}` (Klasse `Fail(status, code, details)`).
- Listen: `{"items": [...], "next_cursor": str|null}`; Cursor mit `enc_cursor/dec_cursor`.
- Schreibende Aufrufe verlangen Header `X-CCM-Request: 1` (Middleware). Uploads multipart.
- Vertrag als OpenAPI-3.1-Fragment (YAML) mit `paths` und `components.schemas`; Schema-Namen mit Präfix des Strangs vermeiden Kollisionen.

## Tests
- `core/tests/conftest.py`: Fixtures `su` (Superuser), `orgs` (zwei Mandanten), `api(org, role)` → TestClient mit Sitzung.
  Hilfen `make_org`, `contact`, `add_test_recipient`, `connect(role)`.
- Pflicht je Strang: Mandantentrennung (fremde IDs → 404), Rechte je Rolle (viewer darf nicht schreiben), Eingabeprüfung, Kernabläufe.
- Ausführen: `bash tools/servertest.sh <strang>` (kopiert `core/` auf ryh-ccmail-01, eigenes Image, Wegwerf-DB, keine Wirkung auf den Betrieb).
- Externe Dienste (Resend, Zitadel) nur gemockt (httpx.MockTransport). Gemockte Tests nie als echte Integration ausweisen.

## Produktregeln
- Kein kundenspezifischer Code; alles Mandantenspezifische sind Daten.
- Marketing/Newsletter nur mit `orgs.marketing_enabled` (Betreiber schaltet frei) UND aktiver Einwilligung je Empfänger UND nicht gesperrt;
  immer List-Unsubscribe (One-Click) + sichtbarer Abmeldelink + Impressum. `ccm.unsub` ist die gemeinsame Token-Schnittstelle.
- Regulärer Versand: bestehende Regeln (Klassifizierung, Erklärung, Limits, Idempotenz) bleiben; nichts darf sie umgehen.
- Sprachen: en, de, vi (Mails/Seiten des Backends, z. B. Abmeldeseite, in allen drei).
- Keine neuen externen Abhängigkeiten ohne Not; Versionen fest.

## Gemeinsame Regeln für Stränge der Stufe 3 (Segmente, Automationen, Veranstaltungen, Tracking)
- Versand nur über die bestehenden Wege – keine neue Warteschlange:
  regulär → Nachricht im Modus individual + ccm.enqueue_message (alle Limits, Idempotenz, Klassifizierung);
  Marketing → Kampagne + ccm.enqueue_campaign (Einwilligung, Sperre, marketing_enabled).
  Worker-Aufrufe über eigene SECURITY DEFINER-Wrapper in der eigenen Migration, die Rechte des verantwortlichen Benutzers prüfen.
- Tarif-Funktionen: `ccm.org_feature(_org, _feature)` kommt aus dem Betreiber-Strang (090). Bis dahin in der eigenen Migration
  nur anlegen, wenn nicht vorhanden (DO-Block, pg_proc), Rückgabe true.
- Eigenständiges Produkt: keine Abhängigkeit und keine Bezüge zu anderen Ryh-Produkten (außer Ryh Identity/RyhPay im Hintergrund).

## Gemeinsame Funktionen aus dem Betreiber-Strang (090)
- `ccm.org_feature(_org text, _feature text) -> boolean` (Org-Ausnahme, sonst Tarif-Features, sonst false); `ccm.org_features(_org) -> jsonb`.
  Schlüssel: campaigns, automation, events, tracking, custom_fields, forms, api_access, inbox, attachments, contacts_import, ai, mailboxes.
- `db.ops_event(component, code, org=None, level)` in Python (gedrosselt, fehlertolerant) bzw. `ccm.ops_event(...)` in SQL – nie Inhalte/Adressen.

Weitere Stränge (Stufe 4/5): Ende-zu-Ende-Abläufe `core/tests/test_e2e_flows.py` (+ `e2e_helpers.py`, Beschreibung `docs/E2E-TESTS.md`),
Mailserver-Betrieb `deploy/mailcow/*` (Runbook `docs/MAILSERVER-RUNBOOK.md`, statische Prüfungen `test_mailserver_scripts.py`).
Regel: Bereits produktiv eingespielte Migrationen werden nie geändert – Korrekturen kommen als neue Datei (z. B. 196).
