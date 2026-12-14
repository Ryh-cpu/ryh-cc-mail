#!/bin/bash
# RyhCC Mail – Cronjobs auf dem Mailserver einrichten (idempotent, root). Standard DRY_RUN=1 (zeigt nur an).
# Skripte laufen aus /opt/ryhcc-mailops/scripts (install.sh kopiert deploy/mailcow dorthin).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
need_root
S=$OPS_HOME/scripts
L=/var/log/ryhcc-mailops
F=/etc/cron.d/ryhcc-mailops
CRON="SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# RyhCC Mail – Mailserver-Betrieb (deploy/mailcow/cron.sh)
41 2 * * * root DRY_RUN=0 bash $S/backup.sh daily >> $L/backup.log 2>&1
23 5 3 * * root bash $S/restore-test.sh >> $L/restore-test.log 2>&1
*/5 * * * * root bash $S/health.sh >> $L/health.log 2>&1
17 * * * * root DRY_RUN=0 bash $S/configure.sh ratelimits >> $L/configure.log 2>&1
7 6 * * * root bash $S/cert-check.sh >> $L/cert.log 2>&1"
ROT="$L/*.log {
  weekly
  rotate 8
  compress
  missingok
  notifempty
}"
if [ "$DRY_RUN" != 0 ]; then printf '+ %s:\n%s\n+ /etc/logrotate.d/ryhcc-mailops\n' "$F" "$CRON"; exit 0; fi
install -d -m 755 "$L"
printf '%s\n' "$CRON" > "$F.tmp" && chmod 644 "$F.tmp" && mv "$F.tmp" "$F"
printf '%s\n' "$ROT" > /etc/logrotate.d/ryhcc-mailops
rm -f /etc/cron.d/mailcow-backup      # Entwurf aus einer früheren Fassung von install.sh
log "cron eingerichtet: $F"
