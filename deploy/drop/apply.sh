#!/bin/bash
# Übernimmt Werte der Eingabeseite, ohne sie anzuzeigen, und löscht die Dateien danach (shred).
#   bash apply.sh <org_id>      (zitadel_pat wird separat per Pipe an ryh-identity-01 übergeben)
set -euo pipefail
ORG=${1:?org_id fehlt}; O=/opt/ryh-ccmail/drop/out; R=/opt/ryh-ccmail/repo/deploy
[ -f $O/resend_send_key ] && { KEY_FILE=$O/resend_send_key bash $R/set-sender-key.sh "$ORG"; shred -u $O/resend_send_key; }
[ -f $O/resend_webhook_secret ] && { VALUE_FILE=$O/resend_webhook_secret bash $R/set-secret.sh RESEND_WEBHOOK_SECRET >/dev/null; shred -u $O/resend_webhook_secret; echo "Webhook-Secret gesetzt"; }
[ -f $O/resend_receiving_key ] && { VALUE_FILE=$O/resend_receiving_key bash $R/set-secret.sh RESEND_RECEIVING_KEY >/dev/null; shred -u $O/resend_receiving_key; echo "Empfangsschlüssel gesetzt"; }
ls $O
