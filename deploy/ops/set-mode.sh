#!/bin/bash
# Versandmodus setzen. 'live' nur mit ausdrücklicher Freigabe (Name des Freigebenden wird protokolliert; DB erzwingt ihn).
#   bash set-mode.sh <org_id> locked|internal_only|live [freigegeben_von]
#   bash set-mode.sh <org_id> test-add <email>      Testadresse für internal_only freigeben
#   bash set-mode.sh <org_id> inbox-on|inbox-off     Posteingang ein/aus (Reply-To muss auf der Absenderdomain liegen)
#   bash set-mode.sh <org_id> domain-verified        nach grüner Domainprüfung im Resend-Team (Dashboard)
set -euo pipefail
ORG=$1; MODE=$2; ARG=${3:-}
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
# SQL über stdin: psql setzt :'var' nur dort ein, nicht in -c. Werte als eigene Argumente (Leerzeichen erlaubt).
q() { local sql=$1; shift; echo "$sql" | $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -v org="$ORG" -v arg="$ARG" "$@" -f -; }
case "$MODE" in
  test-add) q "INSERT INTO ccm.test_recipients(org_id, email_norm, added_by) VALUES (:'org', lower(:'arg'), 'operator') ON CONFLICT DO NOTHING" ;;
  inbox-on|inbox-off) q "UPDATE ccm.orgs SET inbox_enabled = :'v'::boolean WHERE org_id = :'org'" -v v="$([ "$MODE" = inbox-on ] && echo true || echo false)" ;;
  domain-verified) q "UPDATE ccm.sender_identities SET domain_status = 'verified' WHERE org_id = :'org' AND is_default" ;;
  locked|internal_only) q "UPDATE ccm.orgs SET sending_mode = :'mode', status = 'active' WHERE org_id = :'org'" -v mode="$MODE" ;;
  live) [ -n "$ARG" ] || { echo "live braucht den Namen der freigebenden Person"; exit 1; }
        read -r -p "AVV unterschrieben, Domain verifiziert, Tests grün? Tippe LIVE: " OK; [ "$OK" = LIVE ] || exit 1
        q "SELECT ccm.legal_assert_ready(:'org')" >/dev/null   # 199: Recht (Annahmen, AVV gegengezeichnet) zusätzlich
        q "UPDATE ccm.orgs SET sending_mode = 'live', status = 'active', live_approved_by = :'arg', live_approved_at = now() WHERE org_id = :'org'" ;;
  *) echo "Modus ungültig"; exit 1 ;;
esac
q "SELECT ccm.log(:'org', NULL, 'operator', 'org.mode', 'org', :'org', jsonb_build_object('mode', '$MODE'), NULL)" >/dev/null
echo "ok"
