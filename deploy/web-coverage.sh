#!/usr/bin/env bash
# Abdeckung der Web-Oberfläche gegen den Vertrag prüfen. Aufruf auf dem Server: bash deploy/web-coverage.sh [ref]
# Nutzt den Lese-Klon /opt/ryh-ccmail/web (Lovable-Repo) und, falls vorhanden, dessen docs/api-coverage.csv.
set -euo pipefail
REF=${1:-origin/main}
R=$(cd "$(dirname "$0")/.." && pwd)
W=/opt/ryh-ccmail/web
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
git -C "$W" fetch -q origin
git -C "$W" archive "$REF" src docs 2>/dev/null | tar x -C "$T" || git -C "$W" archive "$REF" src | tar x -C "$T"
python3 -c 'import sys,yaml,json; json.dump(yaml.safe_load(open(sys.argv[1])), open(sys.argv[2],"w"))' \
  /opt/ryh-ccmail/contract/current/ryhcc-mail-openapi.yaml "$T/contract.json"
echo "Web $(git -C "$W" rev-parse --short "$REF")"
python3 "$R/tools/uicoverage.py" "$T/contract.json" "$T/src" "$T/docs/api-coverage.csv"
