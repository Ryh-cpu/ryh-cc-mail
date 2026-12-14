#!/bin/bash
# Mandant anlegen bzw. ergänzen (wiederholbar). Kein Code je Kunde: alles Mandantenspezifische sind Daten.
#   bash provision-org.sh <org_id> "<Name>" "<Anzeigename>" <from_name> <from_email> <reply_to> <locale> <identity_org_id>
# Beispiel Pilot:
#   bash provision-org.sh sheslays "SheSlays" "SheSlays" "SheSlays" hallo@notify.sheslays.com.vn hallo@sheslays.com.vn en <zitadel-org-id>
# Startzustand: status=onboarding, sending_mode=locked, Marketing aus, Aufwärmstufe 1. Freigaben nur mit set-mode.sh.
set -euo pipefail
ORG=$1; NAME=$2; DISP=$3; FROMN=$4; FROME=$5; REPLY=$6; LOC=${7:-en}; IDORG=${8:-}
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
$C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q \
  -v org="$ORG" -v name="$NAME" -v disp="$DISP" -v fromn="$FROMN" -v frome="$FROME" -v reply="$REPLY" -v loc="$LOC" -v idorg="$IDORG" <<'SQL'
BEGIN;
INSERT INTO ccm.orgs(org_id, name, display_name, default_locale, identity_org_id)
VALUES (:'org', :'name', :'disp', :'loc', nullif(:'idorg', ''))
ON CONFLICT (org_id) DO UPDATE SET name = excluded.name, identity_org_id = coalesce(excluded.identity_org_id, ccm.orgs.identity_org_id);
INSERT INTO ccm.org_limits(org_id) VALUES (:'org') ON CONFLICT DO NOTHING;
INSERT INTO ccm.sender_identities(org_id, from_name, from_email, reply_to, domain, provider_team, is_default)
SELECT :'org', :'fromn', lower(:'frome'), lower(:'reply'), split_part(lower(:'frome'), '@', 2), 'resend-dergutachter', true
 WHERE NOT EXISTS (SELECT 1 FROM ccm.sender_identities WHERE org_id = :'org' AND is_default);
SELECT ccm.log(:'org', NULL, 'operator', 'org.provisioned', 'org', :'org', '{}'::jsonb, NULL);
COMMIT;
SELECT org_id, status, sending_mode, default_locale FROM ccm.orgs WHERE org_id = :'org';
SQL
