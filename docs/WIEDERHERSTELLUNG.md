# RyhCC Mail – Datensicherung und Wiederherstellung

Stand 14.12.2026. Bestandsaufnahme: `docs/BETRIEB-BESTAND.md`. Mailserver: `docs/MAILSERVER-RUNBOOK.md` (eigene Sicherung).
In diesem Dokument stehen nur Zahlen, Zeiten und Status, keine Inhalte.

## 1. Was gesichert wird

| Teil | Quelle | Sicherung |
|---|---|---|
| Datenbank (alle Mandantendaten, Anhänge, Medien, Audit) | `pg_dump -Fc` von `ccm` | jede Sicherung |
| Konfiguration `.env` (Schlüssel, Zugangsdaten) | `/opt/ryh-ccmail/.env` | nur verschlüsselt im restic-Repo (`INCLUDE_ENV=1`, Standard) |
| Deploy-Verlauf | `/opt/ryh-ccmail/deploy.log` | jede Sicherung |
| Volumes | `caddy-data` (Zertifikate, ACME-Konto) | als `caddy-data.tgz` (`INCLUDE_VOLUMES=1`, Standard) |
| Nicht gesichert | `pgdata` (wird durch den Dump abgedeckt), `clamav`-Signaturen, Images (werden aus dem Repo gebaut), `web` (aus dem Lovable-Build) | – |

Anhänge und Medien liegen in der Datenbank (bytea); es gibt keine Dateiablage außerhalb.

## 2. Ablauf `deploy/backup.sh`

Aufrufe wie bisher: `backup.sh [daily|pre-deploy|pre-restore|manual]` (deploy.sh/restore.sh rufen es selbst auf; cron täglich 03:17 UTC).

1. `pg_dump -Fc` → `ccm-<art>-<zeit>.dump` + `.sha256`; Prüfung mit `pg_restore --list` (Container ohne Netz). Unlesbarer Dump = Exit 1.
2. **Lokal verschlüsselt:** restic 0.18.0 (Image `restic/restic:0.18.0`, gepinnt) in `/opt/ryh-ccmail/backup/restic`,
   Schlüssel `/opt/ryh-ccmail/backup.key` (wird beim ersten Lauf erzeugt, 0600, liegt nur auf dem Host).
   Aufbewahrung: alles der letzten 14 Tage, dazu 14 täglich / 8 wöchentlich / 12 monatlich; `restic check` bei jedem Lauf,
   sonntags `--read-data-subset=10%`.
3. **Extern:** wenn `BACKUP_RESTIC_REPOSITORY` in `/opt/ryh-ccmail/.env` steht (S3: `s3:https://…/bucket/ccmail` mit
   `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`, optional `AWS_DEFAULT_REGION`; SFTP: `sftp:user@host:/pfad` mit Schlüssel
   unter `/root/.ssh`). Dasselbe Passwort wie lokal; Aufbewahrung gleich, sonntags prune + `check --read-data-subset=2%`.
   Ohne Ziel: lokal weiter und Warnung `external_not_configured` (Betreiberkonsole, `ops_events`).
   Der alte Weg `BACKUP_REMOTE` (openssl + rsync) bleibt als Ausweichweg erhalten.
4. Klartext-Dumps bleiben nur kurz liegen (daily/manual 3 Tage, pre-deploy/pre-restore 30 Tage) – für schnelle Rollbacks.
5. Ergebnis: `/opt/ryh-ccmail/ops/backup.last.json` und `ccm.ops_backup_report` → `GET /api/admin/ops/backups`.
   Fehler: `ops_event` `backup_failed`, `external_failed`, `check_failed`.

Gemessen (Sandbox auf ryh-ccmail-01, Dump 1,3 MB): erster Lauf mit Schlüssel und Repo-Anlage 9 s, Folgeläufe 5 s;
`lokal=ok check=ok extern=not_configured`, 2 329 Einträge im Dump.

## 3. Wiederherstellungsschlüssel (manuell, Lars)

Der Host-Schlüssel allein reicht bei Verlust des Servers nicht – er liegt auf demselben Server. Deshalb:

1. `bash /opt/ryh-ccmail/repo/deploy/ops/backup-key.sh add-recovery` – fragt zweimal nach einem neuen, langen Passwort
   (Passphrase, mind. 6 Wörter) und trägt es als **zweiten Schlüssel** in das lokale und das externe Repo ein.
2. Passwort **offline** aufbewahren (Papier im Safe + Passwortmanager von Lars); nicht auf dem Server, nicht im Repo.
3. `backup-key.sh test` prüft, ob das Passwort das externe Repo öffnet (vierteljährlich wiederholen).
4. `backup-key.sh list` zeigt die eingetragenen Schlüssel (IDs, Zeitpunkte).

Ohne diesen Schritt ist ein externes Backup bei Totalverlust des Hosts **nicht** lesbar.

## 4. Wiederherstellungstests

`deploy/ops/restore-test.sh [db|app|all]` (cron sonntags 04:47 UTC über `deploy/restore-test.sh`, Modus all).
- Wegwerf-Compose-Projekt `ccm-restore-test-<zeit>` unter `/root/restore-test/`, eigenes internes Netz ohne Internet und
  ohne veröffentlichte Ports, kein Caddy, Postgres 17.10 mit `initdb.sh` wie produktiv, Speicher begrenzt.
- Quelle: neuestes restic-Snapshot (Standard, wenn Repo vorhanden) oder neuester Klartext-Dump (`SOURCE=plain`).
  Prüfsumme wird vor dem Einspielen verglichen.
- Einspielen wie `restore.sh` (`pg_restore --exit-on-error`), dann Prüfungen: Anzahl Tabellen/Funktionen, Migrationen
  gegen `core/sql` (fehlend/unbekannt), Zeilen gesamt, ungültige Constraints = 0, **Audit-Hash-Kette** vollständig
  nachgerechnet (Hash und Verkettung), Stichprobe Fremdschlüssel und Systemfunktion, RLS: `ccm_app` sieht ohne Mandant 0 Zeilen.
- Modus app/all: API und Worker aus dem aktuellen Image `ryh-ccmail/core:local` gegen die wiederhergestellte DB; intern
  `/healthz` = 200, `/api/me` = 401, `/api/admin/me` = 404, Worker-Lebenszeichen in der DB.
- Danach wird alles entfernt (Container, Volumes, Netz, Arbeitsverzeichnis) – auch bei Abbruch.
- Läuft nicht, wenn gerade deploy/restore/rollback läuft oder zu wenig Platz frei ist (20 × Sicherungsgröße + 2 GB, im Arbeitsverzeichnis und unter /var/lib/docker).
- Ergebnis: `/root/restore-test/results/*.json`, `/opt/ryh-ccmail/ops/restore-test.last.json`, `ccm.ops_restore_report` →
  `GET /api/admin/ops/backups` (`restore_test`). Fehler → `ops_event` `restore_test_failed`.

### Messwerte (ryh-ccmail-01, 4 CPU, 7,7 GB RAM)

| Zeitpunkt (UTC) | Modus | Quelle | Sicherung (Größe, Alter) | DB bereit | eingespielt | geprüft = **RTO DB** | API gesund | **RTO gesamt** | Ergebnis |
|---|---|---|---|---|---|---|---|---|---|
| 14.12. 22:18:11 | all | Klartext pre-deploy | 1,31 MB, 5 144 s | 5,0 s | 7,6 s | **9,6 s** | 13,8 s | **14,4 s** | ok |
| 14.12. 22:29:26 | all | Klartext pre-deploy | 1,32 MB, 494 s | 4,9 s | 7,3 s | **9,1 s** | 12,2 s | **12,7 s** | ok |
| 14.12. 22:30:21 | all | restic (lokal, verschlüsselt) | 1,32 MB, 5 s | 4,5 s | 6,8 s | **8,7 s** | 11,6 s | **12,1 s** | ok |

Prüfwerte (letzter Lauf): 2 329 Dump-Einträge, 131 Tabellen, 342 Funktionen, 32 Migrationen (letzte `197_…`; 1 im Repo neuer
als die Sicherung = nicht ausgerollter Strang, 0 unbekannt), 333 Zeilen, 2 Organisationen, 0 ungültige Constraints,
Audit-Kette 3 Zeilen / 0 falsche Hashes / 0 Brüche, Stichproben ok, RLS 0 Zeilen, HTTP 200/401/404, Worker-Lebenszeichen 1.
12 Tabellen ohne RLS (Systemtabellen wie Migrationsliste, Pläne) werden nur gezählt. Restic-Wiederherstellung des Snapshots:
0,8 s. Nach jedem Lauf: 0 Container, 0 Netze, 0 Volumes übrig.

### RTO/RPO – Bewertung

- **RTO (Datenbank, gemessen):** 9–10 s bei heutiger Datenmenge (1,3 MB). Wächst etwa linear mit der Dumpgröße; bei
  1 GB grob 5–10 min (Schätzung, beim wöchentlichen Test nachverfolgen – der Wert steht in der Betreiberkonsole).
- **RTO (Anwendung auf vorhandenem Host, gemessen):** 12–15 s für DB + API + Worker.
- **RTO (Totalverlust Host, Schätzung):** neuer Server + Docker + Repo + `.env` aus Sicherung + Image-Bau ≈ 45–90 min,
  dominiert vom Bereitstellen des Servers und vom Image-Bau; DNS (Cloudflare) bei gleicher IP entfällt.
- **RPO:** tägliche Sicherung → höchstens 24 h + Laufzeit; vor jedem Deploy zusätzlich `pre-deploy`. Gemessen: Alter der
  jüngsten Sicherung beim Test 5 s bis 86 min (viele Deploys am 14.12.). Extern (sobald eingetragen): ebenfalls 24 h.
  Wer weniger will: zweiten Cronlauf einrichten oder WAL-Archivierung (nicht umgesetzt, Entscheidung offen).

## 5. Ernstfall

**Datenbank defekt, Host intakt** (Rollback eines Deploys, Bedienfehler):
`bash deploy/restore.sh /opt/ryh-ccmail/backup/ccm-<…>.dump WIEDERHERSTELLEN` (sichert vorher `pre-restore`).
Klartext-Dump älter als 3 Tage? Aus restic holen:
```
docker run --rm -v /opt/ryh-ccmail/backup/restic:/repo:ro -v /opt/ryh-ccmail/backup.key:/run/key:ro \
  -v /root/restore-in:/out -e RESTIC_PASSWORD_FILE=/run/key restic/restic:0.18.0 -r /repo snapshots
docker run … restore <snapshot-id> --include /db --target /out      # → /root/restore-in/db/ccm.dump (+ .sha256 prüfen)
```

**Totalverlust des Hosts:**
1. Neuen Server nach `docs/INBETRIEBNAHME.md` bis „Docker + Repo“ aufsetzen (noch nicht `deploy.sh`).
2. Externes Repo mit dem Wiederherstellungspasswort öffnen (Passwort per Hand eingeben, Datei in `/dev/shm`):
   `restic -r <BACKUP_RESTIC_REPOSITORY> restore latest --target /root/restore-in` (Zugangsdaten S3/SFTP von Lars).
3. `/root/restore-in/config/ryh-ccmail.env` nach `/opt/ryh-ccmail/.env` (0600); Host-Schlüssel `backup.key` neu erzeugen lassen
   (erster `backup.sh`-Lauf) und das Wiederherstellungspasswort wieder als Schlüssel eintragen.
4. `caddy-data.tgz` in das Volume `ryh-ccmail_caddy-data` entpacken (spart neue Zertifikate; optional).
5. `deploy/deploy.sh` (baut Images, startet leere DB), dann `deploy/restore.sh /root/restore-in/db/ccm.dump WIEDERHERSTELLEN`.
6. DNS prüfen, `deploy/cron.sh`, `deploy/ops/restore-test.sh db` als Abschlussprüfung.
