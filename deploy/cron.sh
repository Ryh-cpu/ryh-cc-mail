#!/bin/bash
# Richtet die Betriebs-Cronjobs ein (idempotent). Nach jeder Änderung dieser Datei erneut ausführen (Deploy-Schritt).
#   täglich 03:17 UTC Sicherung (lokal verschlüsselt + extern, falls eingetragen), sonntags 04:47 Wiederherstellungstest
#   (Datenbank + Anwendung), alle 5 Minuten Hostzustand und öffentliche Statusdaten, Mailserver-Zustand.
set -euo pipefail
R=/opt/ryh-ccmail/repo
F=/etc/cron.d/ryh-ccmail
cat > $F.tmp <<CRON
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
17 3 * * * root bash $R/deploy/backup.sh >> /var/log/ryh-ccmail-backup.log 2>&1
47 4 * * 0 root bash $R/deploy/restore-test.sh >> /var/log/ryh-ccmail-backup.log 2>&1
# Hostzustand für die Betreiber-API und öffentliche Statusdaten (deploy/ops/ops-collect.sh, status-export.sh)
*/5 * * * * root bash $R/deploy/ops/ops-collect.sh >> /var/log/ryh-ccmail-ops.log 2>&1
1-59/5 * * * * root bash $R/deploy/ops/status-export.sh >> /var/log/ryh-ccmail-ops.log 2>&1
# Zustand des Business-Mailservers holen (still, solange MAILOPS_HOST fehlt) – deploy/mailcow/pull-status.sh
*/5 * * * * root bash $R/deploy/mailcow/pull-status.sh pull >> /var/log/ryh-ccmail-mailops.log 2>&1
CRON
chmod 644 $F.tmp && mv $F.tmp $F
cat > /etc/logrotate.d/ryh-ccmail <<'ROT'
/var/log/ryh-ccmail-*.log {
  weekly
  rotate 8
  compress
  missingok
  notifempty
}
ROT
echo "cron eingerichtet: $F"
