#!/bin/bash
# Marketing/Newsletter für eine Organisation frei- oder abschalten (nur Betreiber, mit Namen, protokolliert).
#   bash marketing.sh <org_id> on  "<Name der freigebenden Person>"
#   bash marketing.sh <org_id> off "<Name>"
# Freischalten nur, wenn Einwilligung (Double-Opt-in), Abmeldung (List-Unsubscribe + Link), Sperrliste und Impressum
# produktiv geprüft sind. Ausschalten ist jederzeit möglich und braucht kein Bestätigungswort.
set -euo pipefail
ORG=${1:?org_id}; MODE=${2:?on|off}; BY=${3:-}
[ -n "$BY" ] || { echo "Name der freigebenden Person fehlt"; exit 1; }
case "$MODE" in on|off) ;; *) echo "Modus ungültig"; exit 1 ;; esac
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
if [ "$MODE" = on ]; then
  echo "Freigabe Marketing für $ORG durch $BY."
  echo "Voraussetzungen: Einwilligung mit Nachweis, One-Click-Abmeldung, Sperrliste, Impressum (legal_*) gepflegt, AVV."
  read -r -p "Alle Voraussetzungen erfüllt? Tippe MARKETING: " OK; [ "$OK" = MARKETING ] || { echo "abgebrochen"; exit 1; }
fi
$C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -v org="$ORG" -v on="$([ "$MODE" = on ] && echo true || echo false)" \
  -v by="$BY" <<'SQL'
BEGIN;
SELECT CASE WHEN :'on'::boolean THEN ccm.legal_assert_ready(:'org') END;   -- 199: Recht zusätzlich (nur beim Einschalten)
UPDATE ccm.orgs SET marketing_enabled = :'on'::boolean,
       marketing_approved_by = CASE WHEN :'on'::boolean THEN :'by' END,
       marketing_approved_at = CASE WHEN :'on'::boolean THEN now() END
 WHERE org_id = :'org';
SELECT ccm.log(:'org', NULL, 'operator', 'org.marketing', 'org', :'org',
               jsonb_build_object('enabled', :'on'::boolean, 'by', :'by'), NULL);
COMMIT;
SELECT org_id, marketing_enabled, marketing_approved_by, marketing_approved_at FROM ccm.orgs WHERE org_id = :'org';
SQL
