#!/bin/bash
# Anmeldung (Zitadel-Datenbank) aus einer Sicherung wiederherstellen. Hält Zitadel an, ersetzt nur die Datenbank "zitadel".
#   bash restore.sh <zitadel-….dump> WIEDERHERSTELLEN
# Voraussetzung: derselbe ZITADEL_MASTERKEY wie zum Zeitpunkt der Sicherung (.env bzw. offline hinterlegt) – sonst sind
# Schlüssel, SMTP-Zugang und Tokens in der Datenbank nicht lesbar. Sicherungen: deploy/backup.sh (zitadel-<art>-<zeit>.dump,
# zusätzlich verschlüsselt im restic-Repository unter db/zitadel.dump).
set -euo pipefail
F=${1:?Sicherungsdatei fehlt}; [ "${2:-}" = "WIEDERHERSTELLEN" ] || { echo "Bestätigung fehlt: zweites Argument WIEDERHERSTELLEN"; exit 1; }
[ -f "$F.sha256" ] && [ "$(sha256sum "$F" | cut -d' ' -f1)" = "$(cat "$F.sha256")" ] || { echo "Prüfsumme fehlt oder falsch"; exit 1; }
R=/opt/ryh-ccmail/repo; C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f $R/deploy/compose.yml"
grep -q '^ZITADEL_MASTERKEY=.\{32\}$' /opt/ryh-ccmail/.env || { echo "ZITADEL_MASTERKEY fehlt in .env (offline hinterlegten Wert eintragen)"; exit 1; }
bash "$R/deploy/backup.sh" pre-restore
$C --profile auth stop zitadel || true
ZPW=$(grep '^ZITADEL_DB_PASS=' /opt/ryh-ccmail/.env | cut -d= -f2-)
# Nach Totalverlust fehlt die Rolle (initdb.sh legt nur die ccm-Rollen an): mit dem Passwort aus .env neu anlegen
$C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres -v pw="$ZPW" <<'SQL'
SELECT format('CREATE ROLE zitadel LOGIN PASSWORD %L', :'pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'zitadel') \gexec
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'zitadel' AND pid <> pg_backend_pid();
DROP DATABASE IF EXISTS zitadel;
CREATE DATABASE zitadel OWNER zitadel;
SQL
$C exec -T postgres pg_restore -U postgres -d zitadel --exit-on-error < "$F"
$C --profile auth up -d zitadel
echo "Anmeldung wiederhergestellt aus $(basename "$F"); Zustand: bash $R/deploy/auth/setup.sh status"
