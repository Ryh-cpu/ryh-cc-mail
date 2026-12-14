#!/bin/bash
# Repo-Stand nach /opt/ryh-ccmail/repo (git pull), Tests auf Wegwerf-DB, Migration, Dienste starten. Bricht bei roten Tests ab.
#   bash /opt/ryh-ccmail/repo/deploy/deploy.sh
set -euo pipefail
R=/opt/ryh-ccmail/repo; E=/opt/ryh-ccmail/.env
C="docker compose -p ryh-ccmail --env-file $E -f $R/deploy/compose.yml"
git -C "$R" pull -q --ff-only
echo "Stand: $(git -C "$R" log -1 --format='%h %s')"
$C build -q api
bash "$R/deploy/test.sh"
$C up -d postgres clamav
for _ in $(seq 1 30); do $C exec -T postgres pg_isready -U postgres -d ccm >/dev/null 2>&1 && break; sleep 2; done
# Migrationen der Reihe nach, jede genau einmal (als Superuser, Dateien setzen selbst SET ROLE ccm_owner)
for f in "$R"/core/sql/*.sql; do
  n=$(basename "$f")
  if ! $C exec -T postgres psql -U postgres -d ccm -tAc "SELECT 1 FROM public.ccm_migrations WHERE name='$n'" | grep -q 1; then
    echo "Migration $n"
    { echo "BEGIN;"; cat "$f"; echo "INSERT INTO public.ccm_migrations(name) VALUES ('$n'); COMMIT;"; } \
      | $C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d ccm
  fi
done
$C up -d api worker caddy
$C ps
