#!/bin/bash
# Prüft die neueste Sicherung: Einspielen in eine Wegwerf-Postgres und Zählung der Kerntabellen. Ändert nichts am Betrieb.
# cron: 47 4 * * 0 bash /opt/ryh-ccmail/repo/deploy/restore-test.sh
set -euo pipefail
F=$(ls -t /opt/ryh-ccmail/backup/ccm-*.dump | head -1)
DB=ccm-restoretest-$$; trap 'docker rm -f $DB >/dev/null 2>&1' EXIT
docker run -d --rm --name $DB -e POSTGRES_PASSWORD=x -e POSTGRES_DB=ccm postgres:17.10-alpine >/dev/null
for _ in $(seq 1 30); do docker exec $DB pg_isready -U postgres -d ccm >/dev/null 2>&1 && break; sleep 1; done; sleep 2
for r in ccm_owner ccm_app ccm_worker; do docker exec $DB psql -q -U postgres -c "CREATE ROLE $r" >/dev/null; done
docker exec -i $DB pg_restore -U postgres -d ccm --exit-on-error < "$F"
docker exec $DB psql -U postgres -d ccm -tAc "SELECT 'orgs='||count(*) FROM ccm.orgs UNION ALL SELECT 'messages='||count(*) FROM ccm.messages UNION ALL SELECT 'audit='||count(*) FROM ccm.audit" | tr '\n' ' '
echo "ok $(basename "$F")"
