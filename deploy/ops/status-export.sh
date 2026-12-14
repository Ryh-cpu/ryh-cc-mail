#!/bin/bash
# Öffentliche Statusdaten aus der DB erzeugen, statisches Bündel bauen und – falls eingetragen – auf einen zweiten Host
# hochladen (Push-Variante; die bevorzugte Pull-Variante holt GET /api/public/status von außen: deploy/status/statuspage-workflow.yml).
#   bash status-export.sh          (cron alle 5 Minuten; ohne STATUS_REMOTE nur lokale Vorschau unter /opt/ryh-ccmail/ops/status-site)
# STATUS_REMOTE in .env: rsync-Ziel auf dem unabhängigen Host, z. B. statuspush@<host>:/srv/status (eigener SSH-Schlüssel
# /root/.ssh/ryhcc-status, dort per authorized_keys auf rsync in dieses Verzeichnis beschränkt). Inhalt nur Positivliste
# (deploy/status/build.py): keine Hostnamen, Versionen, IPs, Organisationen.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=opslib.sh
. "$HERE/opslib.sh"
ops_has_func 'ccm.ops_public_status_v2(boolean,boolean)' || { echo "Migration 203 fehlt"; exit 0; }
MAIL=$([ -n "$(envget MAILCOW_API_URL)" ] && [ -n "$(envget MAILCOW_API_KEY)" ] && echo true || echo false)
WEB=$([ -n "$(envget CCM_IMAP_HOST)" ] && [ -n "$(envget CCM_IMAP_MASTER_USER)" ] && echo true || echo false)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
ops_psql "SELECT ccm.ops_public_status_v2(:'m'::boolean, :'w'::boolean)" -v m="$MAIL" -v w="$WEB" > "$TMP/status.json"
OUT=$OPS_STATE/status-site
install -d -m 755 "$OPS_STATE"
python3 "$OPS_REPO/deploy/status/build.py" build --status "$TMP/status.json" --out "$TMP/site" >/dev/null
rm -rf "$OUT.new"; cp -r "$TMP/site" "$OUT.new"; rm -rf "$OUT"; mv "$OUT.new" "$OUT"
REMOTE=$(envget STATUS_REMOTE)
if [ -n "$REMOTE" ]; then
  [ -f /root/.ssh/ryhcc-status ] || { echo "Schlüssel /root/.ssh/ryhcc-status fehlt"; exit 1; }
  rsync -rt --delete -e "ssh -i /root/.ssh/ryhcc-status -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new" \
    "$OUT/" "$REMOTE/" || { ops_event ops status_push_failed warn; exit 1; }
fi
