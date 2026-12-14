# RyhCC Mail – Auftrag CCM9: Operations Center (Betreiberkonsole) – Betrieb, Sicherungen, Störungen

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`**.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/fragments/ops.yaml` (neu)
- `ryh-cc-mail/api/fragments/saas.yaml` (erweitert: Systemmeldungen, Domainübersicht)
- `ryh-cc-mail/api/fragments/admin.yaml`, falls noch nicht im Projekt

---

## 0. Regeln

Alle Regeln aus CCM1–CCM5 gelten unverändert: nur Oberfläche, ein API-Client `src/lib/api.ts`, relative Pfade,
`credentials: "same-origin"`, `X-CCM-Request: 1` bei jedem schreibenden Aufruf, Typen aus dem Vertrag, **keine erfundenen
Felder oder Werte**, Mock nur hinter `VITE_CCM_MOCK === "1"` mit Band „MOCK DATA – not connected“, Sprachen en/de/vi,
Desktop/Tablet/Telefon. Betreiberbereich wie bisher: 404 → Bereich nicht anzeigen; 403 `mfa_required` → Hinweis „Mit MFA
anmelden“; 403 `forbidden` → Aktion ausblenden (nur `operator_admin` darf schreiben). Jede schreibende Aktion verlangt
einen Grund (5–500 Zeichen, Dialog).

**Nicht ändern** (bereits angebunden, bleibt gültig): `GET /api/admin/health`, `GET /api/admin/orgs/{org_id}`,
`GET /api/admin/domains/overview`, `GET/POST/PUT/DELETE /api/admin/notices`, `/api/me/sessions*`. Alle Erweiterungen sind
zusätzliche Felder – bestehender Code bleibt lauffähig.

## 1. Seite „Operations“ (`/admin/ops`), Reiter

### 1.1 System – `GET /api/admin/ops/system`
- Kopf: Ampel aus `status` (`ok` grün, `degraded` gelb, `unknown` grau) und Liste `problems` (Codes übersetzen, Tabelle unten).
- Karten: Dienste (`host.services[]`: Name, state, health, restarts), Platte (`host.disk.root.used_pct`, Balken, ab 85 % gelb),
  Last (`host.load`), Speicher, Zertifikat (`host.cert.days_left`, unter 21 gelb), Version (`host.version.commit`, `deployed_at`,
  `contract`), Datenbank (`database.*`), Worker (`worker.age_s`).
- `host` kann `null` sein → „Noch keine Hostdaten“ (Code `host_report_missing`). Alle Felder können `null` sein → „–“.
- Ergänzend die bestehende Karte aus `GET /api/admin/health` (Warteschlangen, Fehler) weiter anzeigen.

### 1.2 Mailserver – `GET /api/admin/ops/mailservers`
- `status: not_configured` → leerer Zustand „Kein Mailserver eingerichtet“. **Keine Platzhalterwerte.**
- Sonst je Eintrag in `items[]` eine Zeile: `label`, Ampel `status`, `version`, `cert_days_left`, `load_1m`, `disk_used_pct`,
  `findings`, `codes[]` (Liste), Alter (`age_s`). `null` → „–“.
- `recent_events[]` als kleine Liste (Code, Stufe, Anzahl, zuletzt).
- Warteschlangen/Zustellstatistik je Mailserver kommen aus einem anderen Auftrag – hier nicht bauen.

### 1.3 Speicher – `GET /api/admin/ops/storage`
- Oben: Datenbank (`database.size_bytes`, `largest_tables[]`), Sicherungen (`backups.*`).
- Tabelle je Organisation (`items[]`): Anhänge, Medien, Postfächer (Anzahl, Quota, belegt), Speicherlimit des Tarifs.
  Sortierbar im Client. Bytes menschenlesbar (KB/MB/GB).
- Klick auf eine Organisation → `GET /api/admin/ops/storage/orgs/{org_id}`: Tabelle `mailbox_items[]` (Adresse, Art, Quota,
  belegt, `used_ratio` als Balken, `sync_state`). `address` kann `null` sein (Rolle ohne Berechtigung) → „verborgen“.
  Klick auf ein Postfach → Diagnose (1.4).

### 1.4 Postfachdiagnose – `GET /api/admin/ops/mailboxes/{mailbox_id}`
- Abschnitte: Abgleich (`sync.state`, `last_error`, `attempts`, `next_attempt_at`, `synced_at`), Quota, Domainprüfung
  (`domain_state`), Weiterleitung, Mailserver-Zustand.
- „Letzte Zustellfehler“ (`delivery_failures.items[]`): nur Zeit, Empfängerdomain, Status, SMTP-Code. `source:
  not_attributable` (gemeinsames Postfach) → Hinweis „Für gemeinsame Postfächer nicht zuordenbar“.

### 1.5 Sicherungen – `GET /api/admin/ops/backups`
- Kopf: Ampel `status` (`ok`/`warning`/`error`) und `problems`.
- Karten: Letzte erfolgreiche Sicherung (`last_success`: Zeit, Alter, Dauer, Größe), Ziele (`targets[]`: „Lokal
  (verschlüsselt)“, „Extern – S3/SFTP/…“ aus `kind`, Status; `not_configured` deutlich gelb mit Text „Externe Sicherung nicht
  eingerichtet“), Wiederherstellungstest (`restore_test`: Zeit, ok/Fehler, **RTO** `rto_s`, **RTO DB** `db_rto_s`,
  **RPO** `rpo_s` in h/min, Alter der Sicherung), Plan (`schedule`).
- Tabellen `items[]` (Sicherungen) und `restore_tests[]`. Parameter `limit` (Standard 30).

### 1.6 Störungen & Wartungen (bestehende Systemmeldungen, erweitert)
- Liste aus `GET /api/admin/notices` mit neuen Feldern `kind`, `status`, `components`, `public`, `resolved_at`, `updates[]`.
  Filter: Art (Hinweis/Störung/Wartung), offen/abgeschlossen, öffentlich.
- Formular Neu/Bearbeiten (`POST`/`PUT /api/admin/notices`): zusätzlich `kind` (nur beim Anlegen, danach gesperrt),
  `components` (Mehrfachauswahl: Versand, Postfächer, Webmail, API), `public` (Schalter „auf der Statusseite zeigen“ – nur ohne
  Organisationsauswahl möglich, sonst 422 mit `details.fields.public = targeted_notice`), `internal_notes` (deutlich als „nur
  intern“ markiert), bei Wartung `window_starts_at`/`window_ends_at`, optional `security_incident_id` (Verknüpfung mit einem
  Sicherheitsvorfall aus dem Rechts-Auftrag, nur ID), `update_message` (erste öffentliche Mitteilung).
- Detail: Zeitleiste aus `updates[]` (Zeit, Status, öffentliche Mitteilung, interne Notiz klein/grau). Knopf
  „Fortschritt melden“ → `POST /api/admin/notices/{id}/updates` mit `status` (Störung: investigating/identified/monitoring/
  resolved; Wartung: scheduled/in_progress/completed/cancelled), `message`, `internal_note`, `reason` (Pflicht). Antwort 201
  = aktualisierte Meldung. Für `kind: notice` Knopf ausblenden.
- Abgeschlossene Meldungen (`resolved_at` gesetzt) sind für Mandanten automatisch ausgeblendet.

### 1.7 Domainübersicht (bestehend, erweitert)
`GET /api/admin/domains/overview` liefert je Zeile `dns` {spf, dkim, dmarc, mx, checked_at, source}. Als vier kleine
Abzeichen anzeigen (pass/ok grün, warning gelb, fail/missing/error rot, `null` grau „ungeprüft“).

## 2. Fehlercodes/Problemcodes übersetzen (de/en/vi)

`host_report_missing` Keine Hostdaten · `host_report_stale` Hostdaten veraltet · `service_down:<x>` Dienst <x> läuft nicht ·
`service_unhealthy:<x>` Dienst <x> ungesund · `disk_high` Platte fast voll · `cert_expiring` Zertifikat läuft bald ab ·
`worker_stale` Hintergrunddienst reagiert nicht · `no_successful_backup` Keine erfolgreiche Sicherung · `backup_stale`
Letzte Sicherung älter als 26 h · `last_backup_failed` Letzte Sicherung fehlgeschlagen · `external_not_configured` Externe
Sicherung nicht eingerichtet · `external_failed` Externe Sicherung fehlgeschlagen · `no_restore_test` Noch kein
Wiederherstellungstest · `restore_test_failed` Wiederherstellungstest fehlgeschlagen · `restore_test_stale` Letzter Test
älter als 8 Tage.

## 3. Öffentliche Statusseite

Die Statusseite `status.ccmail.beryh.com` ist **nicht** Teil der Lovable-App (läuft getrennt). In der App nur: im
Betreiberbereich einen Link „Öffentliche Statusseite“ und im Fußbereich der App einen Link „Status“ auf diese Adresse.
`GET /api/public/status` nicht aus der App abfragen.

## 4. Abnahme

- Ohne Mailserver: Reiter Mailserver zeigt nur „nicht eingerichtet“, keine Zahlen.
- Rolle `operator_readonly`: alles sichtbar, keine Schreibknöpfe; Adressen in 1.3 „verborgen“.
- Störung anlegen → Fortschritt melden → abschließen: Zeitleiste vollständig, Meldung bei Mandanten verschwunden.
- Alle Felder mit `null` brechen die Anzeige nicht.
