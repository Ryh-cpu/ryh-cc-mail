#!/bin/bash
# Änderungsanträge der Organisationen bearbeiten (Absender, Tarif, Löschung). Jede Entscheidung wird protokolliert.
#   bash change-requests.sh list [org_id]
#   bash change-requests.sh show <request_id>
#   bash change-requests.sh apply <request_id> "<Betreiber>" ["Notiz"]
#   bash change-requests.sh reject <request_id> "<Betreiber>" ["Notiz"]
# sender_change: übernimmt from_name/reply_to in den Standardabsender (Domain/Adresse bleiben; neue Domain = provision-org.sh).
# plan_change:   setzt den Tarif.
# org_deletion:  beendet die Organisation (status ended, Versand gesperrt, Sitzungen und offene Einladungen beendet).
#                Endgültiges Löschen der Daten ist ein eigener Betreiberschritt nach Ablauf der Aufbewahrungsfrist (noch kein Skript).
set -euo pipefail
CMD=${1:?Befehl: list|show|apply|reject}; ID=${2:-}; BY=${3:-}; NOTE=${4:-}
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml"
q() { local sql=$1; shift; echo "$sql" | $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -q "$@" -f -; }
case "$CMD" in
  list)
    q "SELECT request_id, org_id, kind, status, requested_at, decided_by FROM ccm.change_requests
        WHERE (:'org' = '' OR org_id = :'org') ORDER BY (status = 'pending') DESC, requested_at DESC LIMIT 50" -v org="$ID" ;;
  show)
    q "SELECT request_id, org_id, kind, status, jsonb_pretty(payload) AS payload, requested_at, decided_by, decided_at, decision_note
         FROM ccm.change_requests WHERE request_id = :'id'::uuid" -v id="${ID:?request_id}" -x ;;
  apply|reject)
    [ -n "$ID" ] && [ -n "$BY" ] || { echo "request_id und Name des Betreibers nötig"; exit 1; }
    KIND=$(q "SELECT kind FROM ccm.change_requests WHERE request_id = :'id'::uuid AND status = 'pending'" -tA -v id="$ID")
    [ -n "$KIND" ] || { echo "kein offener Antrag $ID"; exit 1; }
    q "SELECT org_id, kind, jsonb_pretty(payload) AS payload FROM ccm.change_requests WHERE request_id = :'id'::uuid" -x -v id="$ID"
    if [ "$CMD" = apply ] && [ "$KIND" = org_deletion ]; then
      read -r -p "Organisation wird beendet (kein Login, kein Versand). Tippe BEENDEN: " OK; [ "$OK" = BEENDEN ] || { echo "abgebrochen"; exit 1; }
    fi
    q "SELECT ccm.change_request_$CMD(:'id'::uuid, :'by', nullif(:'note', '')) AS result" -tA -v id="$ID" -v by="$BY" -v note="$NOTE" ;;
  *) echo "Befehl ungültig"; exit 1 ;;
esac
