#!/bin/bash
# Prüft neue Migrationen gegen eine Kopie des Live-Stands (neueste Sicherung) in einer Wegwerf-Postgres – in der Reihenfolge,
# in der deploy.sh sie auf dem Server ausführen würde. Ändert nichts am Betrieb.
#   bash migrate-test.sh <verzeichnis-mit-sql>   (Standard: /opt/ryh-ccmail/repo/core/sql)
set -euo pipefail
SQLD=${1:-/opt/ryh-ccmail/repo/core/sql}
F=$(ls -t /opt/ryh-ccmail/backup/ccm-*.dump | head -1)
DB=ccm-migtest-$$; trap 'docker rm -f $DB >/dev/null 2>&1' EXIT
docker run -d --rm --name $DB -e POSTGRES_PASSWORD=x -e POSTGRES_DB=ccm postgres:17.10-alpine >/dev/null
for _ in $(seq 1 30); do docker exec $DB pg_isready -U postgres -d ccm >/dev/null 2>&1 && break; sleep 1; done; sleep 2
docker exec $DB psql -q -U postgres -d ccm -c "CREATE ROLE ccm_owner NOLOGIN; CREATE ROLE ccm_app LOGIN; CREATE ROLE ccm_worker LOGIN; GRANT CREATE, TEMPORARY ON DATABASE ccm TO ccm_owner;" >/dev/null
docker exec -i $DB pg_restore -U postgres -d ccm --exit-on-error < "$F"
for f in "$SQLD"/*.sql; do
  n=$(basename "$f")
  if ! docker exec $DB psql -U postgres -d ccm -tAc "SELECT 1 FROM public.ccm_migrations WHERE name='$n'" | grep -q 1; then
    echo "Migration $n"
    { echo "BEGIN;"; cat "$f"; echo "INSERT INTO public.ccm_migrations(name) VALUES ('$n'); COMMIT;"; } \
      | docker exec -i $DB psql -v ON_ERROR_STOP=1 -q -U postgres -d ccm
  fi
done
echo "ok gegen $(basename "$F")"
