#!/bin/bash
# Repo-Stand nach /opt/ryh-ccmail/repo (git pull), Tests auf Wegwerf-DB, Sicherung, Migration, Dienste starten.
# Bricht bei roten Tests ab. Jedes Image wird zusätzlich mit dem Commit getaggt (Rollback: deploy/rollback.sh).
#   bash /opt/ryh-ccmail/repo/deploy/deploy.sh [--no-pull]
set -euo pipefail
R=/opt/ryh-ccmail/repo; E=/opt/ryh-ccmail/.env; LOG=/opt/ryh-ccmail/deploy.log
C="docker compose -p ryh-ccmail --env-file $E -f $R/deploy/compose.yml"
[ "${1:-}" = "--no-pull" ] || git -C "$R" pull -q --ff-only
REV=$(git -C "$R" rev-parse --short=12 HEAD)
echo "Stand: $(git -C "$R" log -1 --format='%h %s')"
# Vorabprüfung: keine Konfliktmarker im Stand, Compose-Datei gültig (sonst nichts bauen, nichts migrieren)
if git -C "$R" grep -nE "^(<<<<<<<|>>>>>>>) " -- . ":!*.patch" >/dev/null; then echo "FEHLER: Konfliktmarker im Stand"; exit 1; fi
$C config -q
$C build -q api
docker tag ryh-ccmail/core:local "ryh-ccmail/core:$REV"
# Tests im strengen Vertragsmodus: jede Abweichung zwischen Antworten und API-Vertrag und jede Vertragsoperation ohne
# Testaufruf lässt den Deploy scheitern
IMAGE="ryh-ccmail/core:$REV" CONTRACT_STRICT=1 CONTRACT_COVERAGE=1 bash "$R/deploy/test.sh"
# Schutz der Frontend-Anbindung: keine unabgestimmte brechende Änderung gegenüber dem zuletzt veröffentlichten Vertrag
# (Freigabe nur per „BREAKING (abgestimmt)“-Zeile in api/CHANGELOG.md; Bericht: /opt/ryh-ccmail/contract/last-diff.md)
BASE=/opt/ryh-ccmail/contract/current/ryhcc-mail-openapi.yaml
if [ -f "$BASE" ] && [ "${CCM_SKIP_APIDIFF:-}" != 1 ]; then
  docker run --rm -v "$R:/w:ro" -v "$BASE:/base.yaml:ro" -w /w node:22.12.0-alpine node tools/apidiff.js /base.yaml api \
    > /opt/ryh-ccmail/contract/last-diff.md 2>&1 || { echo "FEHLER: brechende Vertragsänderung – siehe /opt/ryh-ccmail/contract/last-diff.md"; exit 1; }
fi
# Beide Bündler (Python für die Veröffentlichung, JS für Werkzeuge/CI) müssen semantisch identische Verträge liefern
BTMP=$(mktemp -d)
python3 "$R/tools/apibundle.py" "$R/api" "$REV" > "$BTMP/py.yaml"
docker run --rm -v "$R:/w:ro" -v "$BTMP:/b" -w /w node:22.12.0-alpine sh -c \
  "node tools/apibundle.js --out /b/js.yaml >/dev/null && node tools/bundlecompare.js /b/py.yaml /b/js.yaml" \
  || { rm -rf "$BTMP"; echo "FEHLER: Python- und JS-Bündel unterscheiden sich"; exit 1; }
rm -rf "$BTMP"
$C up -d postgres clamav
for _ in $(seq 1 30); do $C exec -T postgres pg_isready -U postgres -d ccm >/dev/null 2>&1 && break; sleep 2; done
# Sicherung vor jeder Migration (Wiederherstellung: deploy/restore.sh)
PENDING=0
for f in "$R"/core/sql/*.sql; do
  $C exec -T postgres psql -U postgres -d ccm -tAc "SELECT 1 FROM public.ccm_migrations WHERE name='$(basename "$f")'" | grep -q 1 || PENDING=1
done
[ $PENDING = 1 ] && { echo "Sicherung vor Migration"; bash "$R/deploy/backup.sh" pre-deploy; }
# Migrationen der Reihe nach, jede genau einmal (als Superuser, Dateien setzen selbst SET ROLE ccm_owner)
for f in "$R"/core/sql/*.sql; do
  n=$(basename "$f")
  if ! $C exec -T postgres psql -U postgres -d ccm -tAc "SELECT 1 FROM public.ccm_migrations WHERE name='$n'" | grep -q 1; then
    echo "Migration $n"
    { echo "BEGIN;"; cat "$f"; echo "INSERT INTO public.ccm_migrations(name) VALUES ('$n'); COMMIT;"; } \
      | $C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d ccm
  fi
done
install -d -m 755 /opt/ryh-ccmail/caddy-sites
# Eigene Anmeldung (Zitadel) mitführen, sobald deploy/auth/setup.sh init gelaufen ist (CCM_AUTH_ENABLED=1)
if grep -q '^CCM_AUTH_ENABLED=1' "$E"; then
  $C --profile auth up -d zitadel
  # Anmeldeseite (auth.caddy) aktuell halten, wenn sie schon aktiviert ist
  [ -f /opt/ryh-ccmail/caddy-sites/auth.caddy ] && install -m 644 "$R/deploy/caddy/auth.caddy" /opt/ryh-ccmail/caddy-sites/auth.caddy
fi
$C up -d api worker caddy
# Caddy lädt eine geänderte Caddyfile nicht selbst (admin off): bei Änderung neu erstellen (inkl. zusätzlicher Seiten)
CS=$(cat "$R/deploy/Caddyfile" /opt/ryh-ccmail/caddy-sites/*.caddy 2>/dev/null | sha256sum | cut -d" " -f1)
if [ "$(cat /opt/ryh-ccmail/.caddyfile.sha 2>/dev/null)" != "$CS" ]; then
  $C up -d --force-recreate caddy && echo "$CS" > /opt/ryh-ccmail/.caddyfile.sha && echo "Caddy neu geladen"
fi
for _ in $(seq 1 30); do $C exec -T api python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')" >/dev/null 2>&1 && break; sleep 2; done
echo "$(date -u +%FT%TZ) $REV" >> "$LOG"
# API-Vertrag und Funktionsübersicht für Lovable aktualisieren (Fehler hier stoppen den Betrieb nicht)
bash "$R/deploy/contract-publish.sh" || echo "WARNUNG: Vertragsveröffentlichung fehlgeschlagen"
$C ps
