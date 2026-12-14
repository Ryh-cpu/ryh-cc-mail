#!/bin/bash
# Veröffentlicht den verbindlichen API-Vertrag des produktiven Stands für Lovable:
#   https://<host>/contract/<CCM_CONTRACT_TOKEN>/   (nicht erratbarer Pfad, nur lesend, keine Geheimnisse, noindex)
# Inhalt: openapi.yaml + fragments/ (bzw. gebündelte Datei, sobald tools/apibundle.js existiert), CHANGELOG.md,
# features.json (Funktionsübersicht aus dem Betrieb), lovable/ (Aufträge), index.json (Dateien, Prüfsummen, Stand).
# Frühere Stände bleiben unter versions/<commit>/ (letzte 30), damit Änderungen nachvollziehbar sind.
set -euo pipefail
R=/opt/ryh-ccmail/repo; E=/opt/ryh-ccmail/.env; OUT=/opt/ryh-ccmail/contract
C="docker compose -p ryh-ccmail --env-file $E -f $R/deploy/compose.yml"
grep -q '^CCM_CONTRACT_TOKEN=.\{16,\}' "$E" || { echo "CCM_CONTRACT_TOKEN fehlt (deploy/gen-env.sh)"; exit 1; }
REV=$(git -C "$R" rev-parse --short=12 HEAD)
VER=$(cat "$R/api/VERSION" 2>/dev/null || echo "2.1.0")
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/fragments" "$TMP/lovable"
cp "$R/api/openapi.yaml" "$TMP/"
cp "$R"/api/fragments/*.yaml "$TMP/fragments/"
[ -f "$R/api/CHANGELOG.md" ] && cp "$R/api/CHANGELOG.md" "$TMP/"
[ -f "$R/docs/API-VERTRAG.md" ] && cp "$R/docs/API-VERTRAG.md" "$TMP/"
cp "$R"/docs/lovable/*.md "$TMP/lovable/" 2>/dev/null || true
if [ -f "$R/tools/apibundle.js" ] && command -v node >/dev/null; then
  node "$R/tools/apibundle.js" > "$TMP/ryhcc-mail-openapi.yaml"
elif [ -f "$R/tools/apibundle.js" ]; then
  docker run --rm -v "$R:/w:ro" -w /w node:22.12.0-alpine node tools/apibundle.js > "$TMP/ryhcc-mail-openapi.yaml" || rm -f "$TMP/ryhcc-mail-openapi.yaml"
fi
$C exec -T -e CCM_REVISION="$REV" -e CCM_CONTRACT_VERSION="$VER" api python -m ccm.featuremap > "$TMP/features.json"
python3 - "$TMP" "$REV" "$VER" <<'PY'
import hashlib, json, os, sys, time
d, rev, ver = sys.argv[1:4]
files = []
for root, _, fs in os.walk(d):
    for f in sorted(fs):
        p = os.path.join(root, f); rel = os.path.relpath(p, d).replace(os.sep, "/")
        files.append({"path": rel, "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest(), "bytes": os.path.getsize(p)})
json.dump({"revision": rev, "contract_version": ver, "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "entry": "ryhcc-mail-openapi.yaml" if any(x["path"] == "ryhcc-mail-openapi.yaml" for x in files) else "openapi.yaml",
           "files": sorted(files, key=lambda x: x["path"])}, open(os.path.join(d, "index.json"), "w"), indent=2)
PY
mkdir -p "$OUT/versions"
rm -rf "$OUT/versions/$REV"; cp -r "$TMP" "$OUT/versions/$REV"
rm -rf "$OUT/current.new"; cp -r "$TMP" "$OUT/current.new"; rm -rf "$OUT/current"; mv "$OUT/current.new" "$OUT/current"
ls -1t "$OUT/versions" | tail -n +31 | while read -r v; do rm -rf "${OUT:?}/versions/$v"; done
chmod -R a+rX "$OUT"
echo "Vertrag veröffentlicht: Stand $REV, Version $VER ($(ls "$OUT/current" | wc -l) Einträge)"
