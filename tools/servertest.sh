#!/bin/bash
# Lokalen Stand von core/ auf ryh-ccmail-01 testen (eigene Kopie und Image je Name, Wegwerf-DB). Ändert nichts am Betrieb.
#   bash tools/servertest.sh <name> [pytest-args]
set -euo pipefail
N=${1:?name}; shift || true
cd "$(git rev-parse --show-toplevel)"
if git grep -nE "^(<<<<<<<|>>>>>>>) " -- . ":!*.patch"; then echo "FEHLER: Konfliktmarker"; exit 1; fi
tar czf - core | ssh -o BatchMode=yes root@ryh-ccmail-01 "set -e; rm -rf /root/dev/$N && mkdir -p /root/dev/$N && tar xzf - -C /root/dev/$N \
 && docker build -q -t ryh-ccmail/core:dev-$N /root/dev/$N/core >/dev/null && IMAGE=ryh-ccmail/core:dev-$N bash /opt/ryh-ccmail/repo/deploy/test.sh $*"
