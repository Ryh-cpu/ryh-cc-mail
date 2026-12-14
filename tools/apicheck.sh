#!/bin/bash
# Vertragsprüfung: registrierte Routen des aktuellen core/-Stands (Image dev-<name> auf ryh-ccmail-01) gegen api/*.yaml.
#   bash tools/apicheck.sh [name]   (vorher: bash tools/servertest.sh <name>, baut das Image)
set -euo pipefail
N=${1:-main}
cd "$(git rev-parse --show-toplevel)"
ssh -o BatchMode=yes root@ryh-ccmail-01 "docker run --rm -e CCM_DB_DSN=postgresql://x@127.0.0.1/x -e CCM_SECRET_KEY=\$(openssl rand -hex 32) \
  -e CCM_UNSUB_KEY=\$(openssl rand -hex 32) -e CCM_TRACK_KEY=\$(openssl rand -hex 32) -e CCM_PUBLIC_URL=https://x ryh-ccmail/core:dev-$N python -c '
import json
from ccm.app import app
print(json.dumps([[r.path, sorted((getattr(r, \"methods\", None) or set()) - {\"HEAD\", \"OPTIONS\"})] for r in app.routes if getattr(r, \"methods\", None)]))'" \
  | node tools/apicheck.js
