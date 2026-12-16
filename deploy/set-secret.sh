#!/bin/bash
# Geheimnis verdeckt eingeben und in /opt/ryh-ccmail/.env setzen. Nur für: CCM_AI_OPENAI_KEY (KI), CCM_SYSTEM_RESEND_KEY (System-Mails), RESEND_WEBHOOK_SECRET, RESEND_RECEIVING_KEY, CCM_OIDC_CLIENT_ID, CCM_AI_ANTHROPIC_KEY (KI, optional), MAILCOW_API_KEY,
# CCM_IMAP_MASTER_USER/CCM_IMAP_MASTER_PASS (Dovecot-Master: Webmail und Migrationscenter), MAILOPS_RESTIC_PASSWORD (Schlüssel der Mailserver-Sicherung),
# CCM_OIDC_CLIENT_SECRET, CCM_MIGRATION_{GOOGLE,MS}_CLIENT_{ID,SECRET} (OAuth-Umzug). Den Resend-API-Schlüssel eines Mandanten nicht hier, sondern mit set-sender-key.sh (verschlüsselt in der DB).
#   bash set-secret.sh RESEND_WEBHOOK_SECRET
set -euo pipefail
N=${1:?Name fehlt}
case "$N" in CCM_AI_OPENAI_KEY|CCM_SYSTEM_RESEND_KEY|RESEND_WEBHOOK_SECRET|RESEND_RECEIVING_KEY|CCM_OIDC_CLIENT_ID|CCM_OIDC_CLIENT_SECRET|CCM_AI_ANTHROPIC_KEY|MAILCOW_API_KEY|CCM_IMAP_MASTER_USER|CCM_IMAP_MASTER_PASS|MAILOPS_RESTIC_PASSWORD|CCM_MIGRATION_GOOGLE_CLIENT_ID|CCM_MIGRATION_GOOGLE_CLIENT_SECRET|CCM_MIGRATION_MS_CLIENT_ID|CCM_MIGRATION_MS_CLIENT_SECRET) ;; *) echo "nicht erlaubt: $N"; exit 1;; esac
F=/opt/ryh-ccmail/.env
if [ -n "${VALUE_FILE:-}" ]; then V=$(cat "$VALUE_FILE"); else read -r -s -p "$N: " V; echo; fi
[ -n "$V" ] || { echo "leer"; exit 1; }
case "$V" in *$'\n'*|*=*\ *) echo "ungültig"; exit 1;; esac
umask 077
grep -v "^$N=" "$F" > "$F.tmp" || true
printf '%s=%s\n' "$N" "$V" >> "$F.tmp"
mv "$F.tmp" "$F"; chmod 600 "$F"
echo "$N gesetzt. Neu starten: docker compose -p ryh-ccmail --env-file $F -f /opt/ryh-ccmail/repo/deploy/compose.yml up -d api worker"
