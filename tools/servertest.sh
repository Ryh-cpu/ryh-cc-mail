#!/bin/bash
# Lokalen Stand von core/ auf ryh-ccmail-01 testen (eigene Kopie und Image je Name, Wegwerf-DB). Ändert nichts am Betrieb.
# Mit kopiert: api/ (Vertrag, für tests/contract unter /spec) und deploy/test.sh dieses Stands.
#   bash tools/servertest.sh <name> [pytest-args]          CONTRACT_STRICT=1 bash tools/servertest.sh <name>  → Vertrag streng
set -euo pipefail
N=${1:?name}; shift || true
cd "$(git rev-parse --show-toplevel)"
if git grep -nE "^(<<<<<<<|>>>>>>>) " -- . ":!*.patch"; then echo "FEHLER: Konfliktmarker"; exit 1; fi
tar czf - core api deploy/test.sh | ssh -o BatchMode=yes root@ryh-ccmail-01 "set -e; rm -rf /root/dev/$N && mkdir -p /root/dev/$N && tar xzf - -C /root/dev/$N \
 && docker build -q -t ryh-ccmail/core:dev-$N /root/dev/$N/core >/dev/null \
 && IMAGE=ryh-ccmail/core:dev-$N API_DIR=/root/dev/$N/api CONTRACT_STRICT=${CONTRACT_STRICT:-} CONTRACT_COVERAGE=${CONTRACT_COVERAGE:-} bash /root/dev/$N/deploy/test.sh $*"
