#!/bin/bash
# RyhCC Mail – Zustand des Mailservers nach ryh-ccmail-01 holen (läuft auf ryh-ccmail-01, root; cron alle 5 Minuten).
#
#   bash pull-status.sh keygen    einmalig: Schlüssel /root/.ssh/ryhcc-mailops (ed25519) erzeugen, öffentlichen Teil ausgeben
#                                 → auf dem Mailserver MAILOPS_PULL_PUBKEY='<ausgabe>' DRY_RUN=0 bash install.sh (Schritt 10)
#   bash pull-status.sh pull      status.txt holen, Warnungen/Fehler als ccm.ops_event('mailserver', …) eintragen
#
# MAILOPS_HOST (Tailscale-Name oder -IP des Mailservers) aus der Umgebung oder /opt/ryh-ccmail/.env. Fehlt er, endet pull
# still (Mailserver noch nicht vorhanden) – der Cronjob kann deshalb schon vorher eingerichtet sein.
# Der Mailserver erlaubt diesem Schlüssel nur `cat status.txt` (authorized_keys restrict,command=…), nur über Tailscale.
set -euo pipefail
ENVF=/opt/ryh-ccmail/.env
KEY=/root/.ssh/ryhcc-mailops
C="docker compose -p ryh-ccmail --env-file $ENVF -f /opt/ryh-ccmail/repo/deploy/compose.yml"
HOST=${MAILOPS_HOST:-$(grep -s '^MAILOPS_HOST=' "$ENVF" | tail -n 1 | cut -d= -f2- || true)}

ops_event() {   # ops_event CODE LEVEL
  [[ "$1" =~ ^[a-z][a-z0-9_.:-]{0,79}$ ]] && [[ "$2" =~ ^(info|warn|error)$ ]] || return 0
  # shellcheck disable=SC2016
  printf '%s\n' "SELECT ccm.ops_event('mailserver', :'c', NULL, :'l');" \
    | $C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d ccm -v c="$1" -v l="$2" -f - >/dev/null
}

case "${1:-}" in
  keygen)
    install -d -m 700 /root/.ssh
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C ryhcc-mailops-pull -f "$KEY"
    cat "$KEY.pub" ;;
  pull)
    [ -n "$HOST" ] || exit 0
    [[ "$HOST" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "MAILOPS_HOST ungültig"; exit 1; }
    if ! out=$(timeout 30 ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new \
                 -o UserKnownHostsFile=/root/.ssh/known_hosts.ryhcc-mailops "mailops@$HOST" status 2>/dev/null); then
      ops_event status_unreachable error; echo "$(date -u +%FT%TZ) status_unreachable"; exit 1
    fi
    gen=$(awk '$1=="generated" {print $2; exit}' <<<"$out")
    [[ "${gen:-}" =~ ^[0-9]+$ ]] || { ops_event status_invalid error; exit 1; }
    age=$(( $(date +%s) - gen ))
    if [ "$age" -gt 3600 ]; then ops_event status_stale error; elif [ "$age" -gt 900 ]; then ops_event status_stale warn; fi
    n=0
    while read -r lvl code _; do
      case "$lvl" in warn|error) ops_event "$code" "$lvl"; n=$((n + 1));; esac
    done <<<"$out"
    echo "$(date -u +%FT%TZ) $(awk '$1=="overall" {print $2}' <<<"$out") befunde=$n alter=${age}s" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
