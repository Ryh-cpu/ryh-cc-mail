# RyhCC Mail – Bestandsaufnahme Betrieb (Stand 14.12.2026, vor Strang „ops“)

Erhoben aus dem Repository (main 944522b) und lesend auf ryh-ccmail-01 (Dateinamen, Größen, Zeitstempel, Containerzustand;
keine Dateiinhalte aus `/opt`, `.env` nicht gelesen). Was der Strang ops daraus gemacht hat: Spalte „ops“.

## 1. Datensicherung

| Thema | Vorgefunden | ops |
|---|---|---|
| Was | `deploy/backup.sh`: nur `pg_dump -Fc` der DB + `.sha256` | zusätzlich `.env`, `deploy.log`, Volume `caddy-data` (verschlüsselt) |
| Wie oft | cron täglich 03:17 UTC (`deploy/cron.sh`), zusätzlich `pre-deploy` (deploy.sh) und `pre-restore` (restore.sh) | unverändert |
| Wohin | lokal `/opt/ryh-ccmail/backup`; optional `BACKUP_REMOTE` (openssl AES-256 + rsync) | restic-Repo lokal + extern (S3/SFTP) über `BACKUP_RESTIC_REPOSITORY`; alter Weg bleibt als Ausweichweg |
| Verschlüsselung | lokal **keine** (Klartext-Dumps, Verzeichnis 0700); extern openssl mit Passwortdatei | restic (AES-256, authentifiziert) lokal und extern; Klartext nur noch 3 bzw. 30 Tage |
| Aufbewahrung | `find -mtime`: daily 14 Tage, pre-* 30 Tage | restic 14 Tage alles + 14 d / 8 w / 12 m |
| Prüfsummen / Integrität | `.sha256` beim Schreiben; keine spätere Prüfung, keine Lesbarkeitsprüfung | `pg_restore --list` je Dump, `restic check` je Lauf, sonntags Stichprobe der Daten |
| Wiederherstellungstest | `deploy/restore-test.sh` (Wegwerf-Postgres, Tabellen zählen); Cron sonntags 04:47 eingetragen | ersetzt durch `deploy/ops/restore-test.sh` (DB + Anwendung, Audit-Kette, RTO/RPO, Ergebnis in die API); alter Pfad leitet weiter |
| Status für Betreiber | keiner | `ccm.ops_backups`, `ccm.ops_restore_tests`, `GET /api/admin/ops/backups` |
| Schlüssel | `BACKUP_PASSPHRASE_FILE` nur für extern | Host-Schlüssel + Offline-Wiederherstellungsschlüssel (`deploy/ops/backup-key.sh`) |

**Befunde auf dem Host:**
- `/opt/ryh-ccmail/backup`: 15 `ccm-daily-*` und 17 `ccm-pre-deploy-*` (alle vom 14.12., durch viele Deploys/Tests), zusammen
  19 MB, alles Klartext. Ein externes Ziel ist nach Lage der Dinge **nicht** eingerichtet (`.env` 587 Byte, nicht gelesen).
- `/etc/cron.d/ryh-ccmail` enthält Backup und Restore-Test; die mailops-Zeile aus `cron.sh` fehlt (cron.sh nach der
  Ergänzung nicht erneut ausgeführt). `/var/log/ryh-ccmail-*` existiert nicht: die Cronjobs sind seit der Einrichtung
  (14.12. 16:00) noch nicht gelaufen (erster Lauf 03:17).
- **242 verwaiste anonyme Docker-Volumes, ≈ 16,9 GB** (Postgres-Volumes von Testläufen, `docker rm -f` ohne `-v`).
  Empfehlung: `docker volume prune` (manuell, prüft nur unbenutzte Volumes) – Freigabe durch Lars.

## 2. Monitoring, Health, Alarme

| Vorgefunden | Bewertung | ops |
|---|---|---|
| Compose-Healthchecks für postgres, api, clamav (Worker über Lebenszeichen in der DB); `restart: unless-stopped` überall | gut | unverändert |
| `GET /healthz` (öffentlich, nur ok) | gut | Statusseite prüft ihn von außen |
| `GET /api/admin/health` (170, SaasHealth): DB-Latenz, Versandwarteschlange, Systemmails, Worker-Lebenszeichen (`worker_heartbeats`), Mailinfrastruktur, KI, ops_events | gut, bleibt Quelle für Warteschlangen/Worker | unverändert; nicht doppelt gebaut |
| `ccm.ops_events` (090) + Betreiberkonsole | gut | genutzt für backup_* / restore_test_failed |
| Hostkennzahlen (Platte, Last, Speicher, Zertifikat, Version) | **fehlten** | `deploy/ops/ops-collect.sh` → `GET /api/admin/ops/system` |
| Alarme nach außen | **keine** (nur Konsole) | externer Check per GitHub Action (Statusseite, Fehlschlag = Mail an Repo-Beobachter) |
| Docker-Logs | json-file, 20 MB × 5 je Container (`/etc/docker/daemon.json`) | unverändert |
| Skript-Logs | sollten nach `/var/log/ryh-ccmail-*.log`, ohne Rotation | `cron.sh` legt `/etc/logrotate.d/ryh-ccmail` an (wöchentlich, 8) |

## 3. Mailserver-Skripte (`deploy/mailcow/`, Business-Mailserver, noch nicht vorhanden)

install/configure/upgrade, `backup.sh` (Mailcow-Helfer + restic extern, 14/8/12, sonntags check), `health.sh` (status.json/
status.txt alle 5 min), `cert-check.sh` (21/7 Tage), `pull-status.sh` (holt status.txt per eingeschränktem SSH nach
ryh-ccmail-01 → `ops_events`), `itest.sh`, Runbook `docs/MAILSERVER-RUNBOOK.md`. Vollständig; ops nutzt `status.txt` für
`GET /api/admin/ops/mailservers` mit. Ohne `MAILOPS_HOST` meldet die API `not_configured` (keine erfundenen Werte).

## 4. Wartung, Störungen, Zertifikate

- Wartungs-/Störungshinweise: `ccm.system_notices` + `/api/admin/notices` (170) für Mandanten. Kein Status, keine
  Komponenten, kein Verlauf, keine öffentliche Seite. → ops erweitert diese Tabelle (kind/status/components/public/Verlauf),
  keine zweite Struktur. Sicherheits-/Datenschutzvorfälle: Rechtsstrang (`ccm.security_incidents`, 199), ops verweist nur.
- Deploy/Rollback: `deploy.sh` (Tests, pre-deploy-Sicherung, Migrationen), `rollback.sh`, `restore.sh` – unverändert.
- Zertifikate: Caddy (ACME, automatisch); bisher keine Überwachung der Laufzeit → `ops-collect.sh` liest sie über 127.0.0.1:443.
- Statusseite: **keine**. → `deploy/status/` (statisch, außerhalb von ryh-ccmail-01), `docs/STATUSSEITE.md`.
