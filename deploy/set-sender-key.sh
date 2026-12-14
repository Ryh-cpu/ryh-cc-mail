#!/bin/bash
# Resend-API-Schlüssel (nur Senderechte, an die Domain gebunden) für den Standardabsender eines Mandanten verdeckt eingeben.
# Der Worker-Container verschlüsselt ihn (AES-256-GCM, Schlüssel CCM_SECRET_KEY, AAD = sender_id); gespeichert wird nur der Chiffretext.
#   bash set-sender-key.sh <org_id>
set -euo pipefail
ORG=${1:?org_id fehlt}
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
SID=$($C exec -T postgres psql -U postgres -d ccm -tAv org="$ORG" -c \
  "SELECT sender_id FROM ccm.sender_identities WHERE org_id = :'org' AND is_default" | tr -d '[:space:]')
[ -n "$SID" ] || { echo "kein Standardabsender für $ORG (erst ops/provision-org.sh)"; exit 1; }
read -r -s -p "Resend-API-Schlüssel für $ORG (re_…): " K; echo
HEX=$(printf '%s' "$K" | $C exec -T worker python -m ccm.ops seal "$SID")
unset K
[ -n "$HEX" ] || { echo "Verschlüsselung fehlgeschlagen"; exit 1; }
$C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -qv sid="$SID" -v hex="$HEX" -c \
  "UPDATE ccm.sender_identities SET api_key_enc = decode(:'hex', 'hex') WHERE sender_id = :'sid'::uuid"
$C exec -T postgres psql -U postgres -d ccm -qv org="$ORG" -c \
  "SELECT ccm.log(:'org', NULL, 'operator', 'sender.key_set', 'sender', '$SID', '{}'::jsonb, NULL)" >/dev/null
echo "Schlüssel für $ORG gespeichert (verschlüsselt)."
