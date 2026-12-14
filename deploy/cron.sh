#!/bin/bash
# Richtet die Betriebs-Cronjobs ein (idempotent): tägliche Sicherung, wöchentlicher Wiederherstellungstest.
set -euo pipefail
R=/opt/ryh-ccmail/repo
F=/etc/cron.d/ryh-ccmail
cat > $F <<CRON
SHELL=/bin/bash
17 3 * * * root bash $R/deploy/backup.sh >> /var/log/ryh-ccmail-backup.log 2>&1
47 4 * * 0 root bash $R/deploy/restore-test.sh >> /var/log/ryh-ccmail-backup.log 2>&1
CRON
chmod 644 $F; echo "cron eingerichtet: $F"
