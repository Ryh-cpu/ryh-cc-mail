#!/bin/bash
# Rollback von API und Worker auf ein früheres, bereits gebautes Image (Commit-Tag aus /opt/ryh-ccmail/deploy.log).
#   bash rollback.sh            -> vorletzter Stand
#   bash rollback.sh <commit12>
# Migrationen sind vorwärtsgerichtet und additiv; ältere Stände laufen gegen das neuere Schema. Ist das nicht der Fall,
# zusätzlich die Sicherung "pre-deploy" einspielen (deploy/restore.sh) – dabei gehen Daten seit dem Deploy verloren.
set -euo pipefail
R=/opt/ryh-ccmail/repo; E=/opt/ryh-ccmail/.env; LOG=/opt/ryh-ccmail/deploy.log
C="docker compose -p ryh-ccmail --env-file $E -f $R/deploy/compose.yml"
REV=${1:-$(awk '{print $2}' "$LOG" | uniq | tail -2 | head -1)}
docker image inspect "ryh-ccmail/core:$REV" >/dev/null 2>&1 || { echo "Image ryh-ccmail/core:$REV fehlt"; exit 1; }
echo "Rollback auf $REV"
docker tag "ryh-ccmail/core:$REV" ryh-ccmail/core:local
$C up -d --no-build --force-recreate api worker
echo "$(date -u +%FT%TZ) $REV rollback" >> "$LOG"
echo "Hinweis: Repo-Stand bleibt; nächster deploy.sh baut wieder den aktuellen Stand."
