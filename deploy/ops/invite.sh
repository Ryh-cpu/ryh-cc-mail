#!/bin/bash
# Einladung von der Kommandozeile anlegen (z. B. erster owner einer neuen Organisation) und Link ausgeben.
#   bash invite.sh <org_id> <email> <owner|admin|sender|viewer>
# Der Link ist 7 Tage gültig und einmal nutzbar. Gespeichert wird nur der SHA-256 des Tokens.
# Die eingeladene Person meldet sich mit Ryh Identity an; die Adresse muss dort bestätigt sein und – falls der
# Organisation eine Zitadel-Organisation zugeordnet ist – das Konto zu dieser gehören.
set -euo pipefail
ORG=${1:?org_id}; EMAIL=${2:?email}; ROLE=${3:?role}
case "$ROLE" in owner|admin|sender|viewer) ;; *) echo "Rolle ungültig"; exit 1;; esac
PUB=$(grep '^CCM_PUBLIC_URL=' /opt/ryh-ccmail/.env | cut -d= -f2- || true); PUB=${PUB:-https://ccmail.beryh.com}
TOKEN=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n')
HASH=$(printf '%s' "$TOKEN" | sha256sum | cut -d' ' -f1)
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
$C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -tA -v org="$ORG" -v email="$EMAIL" -v role="$ROLE" -v h="$HASH" <<'SQL' >/dev/null
SELECT ccm.invite_create(:'org', NULL, :'email', :'role', decode(:'h', 'hex'));
SQL
echo "Einladung angelegt ($ROLE, 7 Tage gültig). Link nur an die eingeladene Person weitergeben:"
echo "${PUB%/}/auth/login?invite=$TOKEN"
