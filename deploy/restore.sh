#!/bin/bash
# Wiederherstellung der Datenbank aus einer Sicherung. Hält API und Worker an, ersetzt die DB komplett.
#   bash restore.sh <datei.dump> WIEDERHERSTELLEN
# Vorher wird automatisch eine Sicherung des aktuellen Zustands (pre-restore) angelegt.
set -euo pipefail
F=${1:?Sicherungsdatei fehlt}; [ "${2:-}" = "WIEDERHERSTELLEN" ] || { echo "Bestätigung fehlt: zweites Argument WIEDERHERSTELLEN"; exit 1; }
[ -f "$F.sha256" ] && [ "$(sha256sum "$F" | cut -d' ' -f1)" = "$(cat "$F.sha256")" ] || { echo "Prüfsumme fehlt oder falsch"; exit 1; }
R=/opt/ryh-ccmail/repo; C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f $R/deploy/compose.yml"
bash "$R/deploy/backup.sh" pre-restore
$C stop api worker
$C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres <<'SQL'
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'ccm' AND pid <> pg_backend_pid();
DROP DATABASE ccm;
CREATE DATABASE ccm OWNER postgres;
REVOKE ALL ON DATABASE ccm FROM PUBLIC;
GRANT CREATE, TEMPORARY ON DATABASE ccm TO ccm_owner;
GRANT CONNECT ON DATABASE ccm TO ccm_app, ccm_worker;
SQL
$C exec -T postgres pg_restore -U postgres -d ccm --exit-on-error < "$F"
$C up -d api worker
echo "wiederhergestellt aus $(basename "$F")"
