#!/bin/bash
# Tägliche DB-Sicherung (cron: 17 3 * * * bash /opt/ryh-ccmail/repo/deploy/backup.sh). 14 Tage aufbewahren.
# Zusätzlich Hetzner-Backups des Servers. Sicherungen enthalten Kundendaten: Verzeichnis nur root (0700).
set -euo pipefail
D=/opt/ryh-ccmail/backup; umask 077; mkdir -p "$D"; chmod 700 "$D"
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
F="$D/ccm-$(date -u +%Y%m%dT%H%M%SZ).dump"
$C exec -T postgres pg_dump -U postgres -d ccm -Fc > "$F.part" && mv "$F.part" "$F"
find "$D" -name 'ccm-*.dump' -mtime +14 -delete
echo "ok $(basename "$F") $(du -h "$F" | cut -f1)"
