#!/bin/bash
# Betreiber der Betreiberkonsole (/admin) verwalten. Nur über dieses Skript; die API kann keine Betreiber anlegen.
# Identität über (Issuer, Zitadel-User-ID) wie member.sh – nie über die E-Mail.
#   bash operator.sh list
#   bash operator.sh add <zitadel_user_id> "<Anzeigename>" <operator_admin|operator_support|operator_readonly> [heimat_org]
#   bash operator.sh role <zitadel_user_id> <operator_admin|operator_support|operator_readonly>
#   bash operator.sh disable|enable <zitadel_user_id>
# Rollen: operator_admin = lesen und alle Betreiberaktionen; operator_support = lesen inkl. Mitgliederlisten;
#         operator_readonly = lesen (Mitglieder nur als Anzahl).
# Anmeldung: Die Anmeldung verlangt (unverändert) eine Mitgliedschaft. [heimat_org] legt eine viewer-Mitgliedschaft in einer
# internen Organisation an (z. B. eigene Betreiber-Organisation mit sending_mode locked). Die Konsole verlangt außerdem eine
# Anmeldung mit MFA in Ryh Identity (amr mfa/otp/u2f/Passkey; docs/patches/app-admin.patch).
# Jede Änderung wird protokolliert (ccm.audit, actor 'operator').
set -euo pipefail
CMD=${1:?Befehl: list|add|role|disable|enable}; shift || true
ISS=$(grep '^CCM_OIDC_ISSUER=' /opt/ryh-ccmail/.env | cut -d= -f2-)
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
# SQL über stdin: psql setzt :'var' nur dort ein, nicht in -c. Werte als eigene Argumente (Leerzeichen erlaubt).
q() { local sql=$1; shift; echo "$sql" | $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -v iss="$ISS" "$@" -f -; }
role_ok() { case "$1" in operator_admin|operator_support|operator_readonly) ;; *) echo "Rolle ungültig"; exit 1 ;; esac; }
case "$CMD" in
  list)
    q "SELECT o.identity_subject AS zitadel_user_id, o.display_name, o.role, o.active, o.created_at, o.updated_at,
              u.last_login, (SELECT bool_or(s.mfa) FROM ccm.sessions s WHERE s.user_id = u.user_id AND s.expires_at > now()) AS mfa_session
         FROM ccm.operators o LEFT JOIN ccm.users u ON u.identity_issuer = o.identity_issuer AND u.identity_subject = o.identity_subject
        ORDER BY o.active DESC, o.display_name" ;;
  add)
    SUB=${1:?zitadel_user_id}; NAME=${2:?Anzeigename}; ROLE=${3:?Rolle}; HOME_ORG=${4:-}
    role_ok "$ROLE"
    if [ "$ROLE" = operator_admin ]; then
      echo "operator_admin darf Versand pausieren/freigeben, Tarife ändern, Marketing freischalten und Sitzungen beenden."
      read -r -p "Tippe OPERATOR, um $NAME als operator_admin anzulegen: " OK; [ "$OK" = OPERATOR ] || { echo "abgebrochen"; exit 1; }
    fi
    q "BEGIN;
       INSERT INTO ccm.users(identity_issuer, identity_subject, display_name) VALUES (:'iss', :'sub', :'name')
       ON CONFLICT (identity_issuer, identity_subject) DO NOTHING;
       INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
       VALUES (:'iss', :'sub', :'name', :'role', 'operator.sh')
       ON CONFLICT (identity_issuer, identity_subject) DO UPDATE
          SET display_name = excluded.display_name, role = excluded.role, active = true, updated_at = now();
       INSERT INTO ccm.memberships(org_id, user_id, role, granted_by)
       SELECT :'home', user_id, 'viewer', 'operator.sh' FROM ccm.users
        WHERE :'home' <> '' AND identity_issuer = :'iss' AND identity_subject = :'sub'
       ON CONFLICT (org_id, user_id) DO NOTHING;
       SELECT ccm.log(NULL, NULL, 'operator', 'operator.added', 'operator', :'sub',
                      jsonb_build_object('role', :'role', 'home_org', nullif(:'home', '')), NULL);
       COMMIT;" -v sub="$SUB" -v name="$NAME" -v role="$ROLE" -v home="$HOME_ORG" >/dev/null ;;
  role)
    SUB=${1:?zitadel_user_id}; ROLE=${2:?Rolle}; role_ok "$ROLE"
    if [ "$ROLE" = operator_admin ]; then
      read -r -p "Tippe OPERATOR, um die Rolle operator_admin zu vergeben: " OK; [ "$OK" = OPERATOR ] || { echo "abgebrochen"; exit 1; }
    fi
    q "BEGIN;
       UPDATE ccm.operators SET role = :'role', updated_at = now() WHERE identity_issuer = :'iss' AND identity_subject = :'sub';
       SELECT ccm.log(NULL, NULL, 'operator', 'operator.role', 'operator', :'sub', jsonb_build_object('role', :'role'), NULL);
       COMMIT;" -v sub="$SUB" -v role="$ROLE" >/dev/null ;;
  disable|enable)
    SUB=${1:?zitadel_user_id}
    q "BEGIN;
       UPDATE ccm.operators SET active = :'on'::boolean, updated_at = now() WHERE identity_issuer = :'iss' AND identity_subject = :'sub';
       SELECT ccm.log(NULL, NULL, 'operator', 'operator.' || :'cmd', 'operator', :'sub', '{}'::jsonb, NULL);
       COMMIT;" -v sub="$SUB" -v cmd="$CMD" -v on="$([ "$CMD" = enable ] && echo true || echo false)" >/dev/null ;;
  *) echo "Befehl ungültig"; exit 1 ;;
esac
echo "ok"
