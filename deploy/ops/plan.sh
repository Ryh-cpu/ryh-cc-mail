#!/bin/bash
# Tarife pflegen und zuweisen, Vertragsgrenzen je Organisation setzen. '-' = unbegrenzt (NULL).
#   bash plan.sh list
#   bash plan.sh define <plan_id> "<Name>" <monthly_cap> <max_members|-> <max_contacts|-> <storage_bytes|-> [price_ref]
#   bash plan.sh assign <org_id> <plan_id>
#   bash plan.sh cap <org_id> <contract_daily_cap|-> [max_individual_recipients]
# price_ref = Preis-ID in RyhPay (später). Jede Änderung wird protokolliert.
set -euo pipefail
CMD=${1:?Befehl: list|define|assign|cap}; shift || true
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
# SQL über stdin: psql setzt :'var' nur dort ein, nicht in -c.
q() { local sql=$1; shift; echo "$sql" | $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q "$@" -f -; }
case "$CMD" in
  list)
    q "SELECT p.plan_id, p.name, p.monthly_cap, p.max_members, p.max_contacts, p.storage_bytes, p.price_ref,
              (SELECT count(*) FROM ccm.orgs o WHERE o.plan_id = p.plan_id) AS orgs
         FROM ccm.plans p ORDER BY p.plan_id" ;;
  define)
    PID=${1:?plan_id}; NAME=${2:?Name}; CAP=${3:?monthly_cap}; MM=${4:--}; MC=${5:--}; ST=${6:--}; PR=${7:-}
    q "BEGIN;
       INSERT INTO ccm.plans(plan_id, name, monthly_cap, max_members, max_contacts, storage_bytes, price_ref)
       VALUES (:'pid', :'name', :'cap'::int, nullif(:'mm', '-')::int, nullif(:'mc', '-')::int, nullif(:'st', '-')::bigint, nullif(:'pr', ''))
       ON CONFLICT (plan_id) DO UPDATE SET name = excluded.name, monthly_cap = excluded.monthly_cap, max_members = excluded.max_members,
         max_contacts = excluded.max_contacts, storage_bytes = excluded.storage_bytes, price_ref = coalesce(excluded.price_ref, ccm.plans.price_ref);
       SELECT ccm.log(NULL, NULL, 'operator', 'plan.defined', 'plan', :'pid',
                      jsonb_build_object('monthly_cap', :'cap'::int, 'max_members', nullif(:'mm', '-')::int,
                                         'max_contacts', nullif(:'mc', '-')::int, 'storage_bytes', nullif(:'st', '-')::bigint), NULL);
       COMMIT;" -v pid="$PID" -v name="$NAME" -v cap="$CAP" -v mm="$MM" -v mc="$MC" -v st="$ST" -v pr="$PR" >/dev/null ;;
  assign)
    ORG=${1:?org_id}; PID=${2:?plan_id}
    q "BEGIN;
       UPDATE ccm.orgs SET plan_id = :'pid' WHERE org_id = :'org';
       SELECT ccm.log(:'org', NULL, 'operator', 'plan.assigned', 'org', :'org', jsonb_build_object('plan_id', :'pid'), NULL);
       COMMIT;" -v org="$ORG" -v pid="$PID" >/dev/null
    # Hinweis, falls die Organisation schon mehr Mitglieder/Kontakte hat als der Tarif erlaubt (nichts wird gelöscht)
    q "SELECT ccm.quota_check(:'org', 'members', 0) AS members, ccm.quota_check(:'org', 'contacts', 0) AS contacts" -v org="$ORG" ;;
  cap)
    ORG=${1:?org_id}; DAILY=${2:--}; IND=${3:-}
    q "BEGIN;
       UPDATE ccm.org_limits SET contract_daily_cap = nullif(:'daily', '-')::int,
              max_individual_recipients = coalesce(nullif(:'ind', '')::int, max_individual_recipients) WHERE org_id = :'org';
       SELECT ccm.log(:'org', NULL, 'operator', 'limits.set', 'org', :'org',
                      jsonb_build_object('contract_daily_cap', nullif(:'daily', '-')::int, 'max_individual_recipients', nullif(:'ind', '')::int), NULL);
       COMMIT;" -v org="$ORG" -v daily="$DAILY" -v ind="$IND" >/dev/null ;;
  *) echo "Befehl ungültig"; exit 1 ;;
esac
echo "ok"
