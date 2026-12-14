#!/bin/bash
# Alle Tests gegen eine Wegwerf-Postgres in eigenem Netz. Keine externen Schlüssel, keine Verbindung zur produktiven DB.
# Der API-Vertrag (api/, nicht im Image) wird schreibgeschützt unter /spec eingebunden (Vertragsprüfung tests/contract):
#   API_DIR=<pfad/zu/api> (Standard: api/ neben diesem Skript), CONTRACT_STRICT=1 → Vertragsabweichungen lassen Tests scheitern.
set -euo pipefail
R=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
API_DIR=${API_DIR:-$R/api}
SPEC=()
if [ -f "$API_DIR/openapi.yaml" ]; then SPEC=(-v "$API_DIR:/spec:ro"); else echo "Hinweis: kein Vertrag unter $API_DIR – Vertragsprüfung wird übersprungen"; fi
NET=ccm-test-$$; DB=ccm-test-db-$$
trap 'docker rm -f $DB >/dev/null 2>&1; docker network rm $NET >/dev/null 2>&1' EXIT
docker network create $NET >/dev/null
docker run -d --rm --name $DB --network $NET -e POSTGRES_PASSWORD=test -e POSTGRES_DB=ccm_test postgres:17.10-alpine >/dev/null
for _ in $(seq 1 30); do docker exec $DB pg_isready -U postgres -d ccm_test >/dev/null 2>&1 && break; sleep 1; done
sleep 2
docker run --rm --network $NET "${SPEC[@]}" -e CCM_TEST_SUPER_DSN="postgresql://postgres:test@$DB:5432/ccm_test" \
  -e CCM_SECRET_KEY="$(openssl rand -base64 32)" -e RESEND_WEBHOOK_SECRET= -e CCM_OIDC_CLIENT_ID= \
  -e CONTRACT_STRICT="${CONTRACT_STRICT:-}" -e CONTRACT_COVERAGE="${CONTRACT_COVERAGE:-}" \
  -e CCM_UNSUB_KEY="$(openssl rand -hex 32)" -e CCM_TRACK_KEY="$(openssl rand -hex 32)" -e PYTHONDONTWRITEBYTECODE=1 "${IMAGE:-ryh-ccmail/core:local}" python -m pytest -q -p no:cacheprovider tests "$@"
