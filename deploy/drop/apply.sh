#!/bin/bash
# Übernimmt Werte der Eingabeseite, ohne sie anzuzeigen, und löscht die Dateien danach (shred).
#   bash apply.sh <org_id>      (resend_system_key: Systemversand und SMTP der eigenen Anmeldung, docs/ANMELDUNG.md)
set -euo pipefail
ORG=${1:?org_id fehlt}; O=/opt/ryh-ccmail/drop/out; R=/opt/ryh-ccmail/repo/deploy
[ -f $O/resend_send_key ] && { KEY_FILE=$O/resend_send_key bash $R/set-sender-key.sh "$ORG"; shred -u $O/resend_send_key; }
[ -f $O/resend_webhook_secret ] && { VALUE_FILE=$O/resend_webhook_secret bash $R/set-secret.sh RESEND_WEBHOOK_SECRET >/dev/null; shred -u $O/resend_webhook_secret; echo "Webhook-Secret gesetzt"; }
[ -f $O/resend_receiving_key ] && { VALUE_FILE=$O/resend_receiving_key bash $R/set-secret.sh RESEND_RECEIVING_KEY >/dev/null; shred -u $O/resend_receiving_key; echo "Empfangsschlüssel gesetzt"; }
[ -f $O/resend_system_key ] && { VALUE_FILE=$O/resend_system_key bash $R/set-secret.sh CCM_SYSTEM_RESEND_KEY >/dev/null; shred -u $O/resend_system_key; echo "System-Schlüssel gesetzt (danach: deploy/auth/setup.sh configure)"; }
[ -f $O/openai_key ] && { VALUE_FILE=$O/openai_key bash $R/set-secret.sh CCM_AI_OPENAI_KEY >/dev/null; shred -u $O/openai_key; echo "OpenAI-Schlüssel gesetzt (KI bleibt aus, bis CCM_AI_ENABLED=1)"; }
ls $O
