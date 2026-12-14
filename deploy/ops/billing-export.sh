#!/bin/bash
# Abrechnungs-Ausgang für RyhPay (nicht öffentlich). Der Worker legt je Organisation und abgeschlossenem Monat ein
# Ereignis 'emails_sent' an (idempotent, Schlüssel '<org>:<YYYY-MM>:emails_sent'). Vertrag: docs/ryhpay-contract.md.
#   bash billing-export.sh preview [limit]          offene Ereignisse als JSON (ändert nichts)
#   bash billing-export.sh export  [limit]          als JSON ausgeben und als 'exported' markieren
#   bash billing-export.sh ack   <idempotency_key>  RyhPay hat übernommen
#   bash billing-export.sh reset <idempotency_key>  Export zurücknehmen (wieder 'pending'), z. B. nach Fehler der Übergabe
# Ausgabe nur JSON auf stdout (zum Weiterleiten in eine Datei); Meldungen auf stderr.
set -euo pipefail
CMD=${1:?Befehl: preview|export|ack|reset}; ARG=${2:-}
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
q() { local sql=$1; shift; echo "$sql" | $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q -tA "$@" -f -; }
case "$CMD" in
  preview|export)
    LIM=${ARG:-500}; [[ "$LIM" =~ ^[0-9]+$ ]] || { echo "limit ungültig" >&2; exit 1; }
    q "SELECT jsonb_pretty(ccm.billing_export(:'lim'::int, :'mark'::boolean))" -v lim="$LIM" \
      -v mark="$([ "$CMD" = export ] && echo true || echo false)" ;;
  ack|reset)
    [ -n "$ARG" ] || { echo "idempotency_key fehlt" >&2; exit 1; }
    N=$(q "SELECT ccm.billing_set_status(:'k', :'s')" -v k="$ARG" -v s="$([ "$CMD" = ack ] && echo acked || echo pending)")
    [ "$N" = 1 ] && echo "ok" >&2 || { echo "kein exportiertes Ereignis mit diesem Schlüssel" >&2; exit 1; } ;;
  *) echo "Befehl ungültig" >&2; exit 1 ;;
esac
