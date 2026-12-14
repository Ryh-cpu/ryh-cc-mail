#!/bin/bash
# DB-Sicherung (cron: 17 3 * * * bash /opt/ryh-ccmail/repo/deploy/backup.sh). 14 Tage aufbewahren, pre-deploy 30 Tage.
# Sicherungen enthalten Kundendaten: Verzeichnis nur root (0700). Zusätzlich Hetzner-Backups des Servers.
# Optional externe Kopie: BACKUP_REMOTE in /opt/ryh-ccmail/.env (rsync-Ziel, z. B. Hetzner Storage Box) – verschlüsselt mit
# CCM_BACKUP_PASSPHRASE (age/openssl), nie im Klartext außer Haus.
set -euo pipefail
TAG=${1:-daily}
D=/opt/ryh-ccmail/backup; umask 077; mkdir -p "$D"; chmod 700 "$D"
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
F="$D/ccm-$TAG-$(date -u +%Y%m%dT%H%M%SZ).dump"
$C exec -T postgres pg_dump -U postgres -d ccm -Fc > "$F.part" && mv "$F.part" "$F"
sha256sum "$F" | cut -d' ' -f1 > "$F.sha256"
find "$D" -name 'ccm-daily-*' -mtime +14 -delete
find "$D" -name 'ccm-pre-deploy-*' -mtime +30 -delete
REMOTE=$(grep -s '^BACKUP_REMOTE=' /opt/ryh-ccmail/.env | cut -d= -f2- || true)
PASS=$(grep -s '^CCM_BACKUP_PASSPHRASE=' /opt/ryh-ccmail/.env | cut -d= -f2- || true)
if [ -n "$REMOTE" ] && [ -n "$PASS" ]; then
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass fd:3 -in "$F" -out "$F.enc" 3<<<"$PASS"
  rsync -q -e "ssh -o BatchMode=yes" "$F.enc" "$REMOTE/" && rm -f "$F.enc" && echo "extern kopiert"
fi
echo "ok $(basename "$F") $(du -h "$F" | cut -f1)"
