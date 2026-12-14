#!/bin/bash
# Mitglied zuordnen: Benutzer über (Issuer, Zitadel-User-ID) – nie über die E-Mail. Rolle: owner|admin|sender|viewer.
#   bash member.sh <org_id> <zitadel_user_id> <role> "<Anzeigename>"
set -euo pipefail
ORG=$1; SUB=$2; ROLE=$3; NAME=${4:-}
case "$ROLE" in owner|admin|sender|viewer) ;; *) echo "Rolle ungültig"; exit 1;; esac
ISS=$(grep '^CCM_OIDC_ISSUER=' /opt/ryh-ccmail/.env | cut -d= -f2-)
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
$C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -v org="$ORG" -v sub="$SUB" -v role="$ROLE" -v name="$NAME" -v iss="$ISS" <<'SQL'
BEGIN;
INSERT INTO ccm.users(identity_issuer, identity_subject, display_name) VALUES (:'iss', :'sub', :'name')
ON CONFLICT (identity_issuer, identity_subject) DO NOTHING;
INSERT INTO ccm.memberships(org_id, user_id, role, granted_by)
SELECT :'org', user_id, :'role', 'operator' FROM ccm.users WHERE identity_issuer = :'iss' AND identity_subject = :'sub'
ON CONFLICT (org_id, user_id) DO UPDATE SET role = excluded.role, status = 'active';
SELECT ccm.log(:'org', NULL, 'operator', 'member.set', 'user', :'sub', jsonb_build_object('role', :'role'), NULL);
COMMIT;
SQL
echo "ok"
