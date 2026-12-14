#!/bin/bash
# RyhCC Mail – Zustand des Mailservers (root, liest nur; cron alle 5 Minuten).
#
#   bash health.sh            schreibt /var/lib/ryhcc-mailops/status.json (Menschen/Werkzeuge) und status.txt (für ryh-ccmail-01)
#   bash health.sh --print    zusätzlich auf der Konsole
#
# Weitergabe ohne neuen Endpunkt: ryh-ccmail-01 holt status.txt alle 5 Minuten per SSH über Tailscale als Benutzer mailops
# (authorized_keys: restrict,command="cat …/status.txt" – kann nichts anderes) und schreibt Warnungen/Fehler als
# ccm.ops_event('mailserver', code, NULL, level) in die Betreiberkonsole (pull-status.sh). Bleibt der Abruf aus oder ist der
# Stand älter als 15 Minuten, meldet ryh-ccmail-01 status_unreachable/status_stale. Zusätzlich mailt der Mailcow-Watchdog.
# status.txt: "generated <epoch>", "overall <level>", dann je Befund "<level> <code> <wert>" (nur info/warn/error, keine Adressen).
#
# Schwellen (Umgebung überschreibbar): Warteschlange 100/500, zurückgestellt 50/200, älteste zurückgestellte 12 h/48 h,
# Platte 80/90 %, Zertifikat 21/7 Tage, Sicherung älter 26 h = Fehler, Wiederherstellungstest älter 40 Tage = Warnung,
# Sperrliste gelistet = Fehler (stündlich), keine DMARC-Berichte seit 7 Tagen (nach 14 Tagen Betrieb) = Warnung,
# Berichts-Postfach > 80 % = Warnung.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
Q_WARN=${Q_WARN:-100}; Q_ERR=${Q_ERR:-500}; DEF_WARN=${DEF_WARN:-50}; DEF_ERR=${DEF_ERR:-200}
AGE_WARN_H=${AGE_WARN_H:-12}; AGE_ERR_H=${AGE_ERR_H:-48}; DISK_WARN=${DISK_WARN:-80}; DISK_ERR=${DISK_ERR:-90}
install -d -m 755 "$STATE_DIR"
NOW=$(date +%s)
LINES=()
add() {   # add LEVEL CODE WERT
  [[ "$2" =~ ^[a-z][a-z0-9_.:-]{0,79}$ ]] || return 0
  LINES+=("$1 $2 ${3// /_}")
}
lvl3() {  # lvl3 WERT WARN ERR → ok|warn|error
  if [ "$1" -ge "$3" ]; then echo error; elif [ "$1" -ge "$2" ]; then echo warn; else echo ok; fi
}

# ---- Container
if [ -z "$(mc_container nginx-mailcow 2>/dev/null)" ]; then add error mailcow_down -
else
  while read -r svc state health; do
    [ -n "$svc" ] || continue
    if [ "$state" != running ]; then add error "container_down:$svc" "$state"
    elif [ "$health" = unhealthy ]; then add error "container_unhealthy:$svc" unhealthy; fi
  done < <(mc_compose ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null || true)

  # ---- Warteschlange
  if qj=$(mc_compose exec -T postfix-mailcow postqueue -j 2>/dev/null); then
    total=$(grep -c . <<<"$qj" || true)
    deferred=$(jq -s '[.[] | select(.queue_name=="deferred")] | length' <<<"$qj" 2>/dev/null || echo 0)
    oldest=$(jq -s '[.[] | select(.queue_name=="deferred") | .arrival_time] | min // 0' <<<"$qj" 2>/dev/null || echo 0)
    l=$(lvl3 "$total" "$Q_WARN" "$Q_ERR"); add "$([ "$l" = ok ] && echo info || echo "$l")" queue_total "$total"
    l=$(lvl3 "$deferred" "$DEF_WARN" "$DEF_ERR"); [ "$l" = ok ] || add "$l" queue_deferred "$deferred"
    if [ "$oldest" -gt 0 ]; then
      h=$(( (NOW - oldest) / 3600 )); l=$(lvl3 "$h" "$AGE_WARN_H" "$AGE_ERR_H"); [ "$l" = ok ] || add "$l" queue_deferred_age_h "$h"
    fi
  else add error queue_unreadable -; fi

  # ---- Berichts-Postfach (DMARC/TLS-RPT)
  if [ -n "${PLATFORM_DOMAIN:-}" ]; then
    R="reports@$MAIL_SUB.$PLATFORM_DOMAIN"
    n=$(mc_compose exec -T dovecot-mailcow doveadm search -u "$R" mailbox '*' SAVEDSINCE 7d 2>/dev/null | grep -c . || true)
    inst=$(stat -c %Y "$OPS_HOME/.env" 2>/dev/null || echo "$NOW")
    if [ "$n" = 0 ] && [ $(( NOW - inst )) -gt $(( 14 * 86400 )) ]; then add warn reports_none_7d 0; else add info reports_7d "$n"; fi
    pct=$(mc_compose exec -T dovecot-mailcow doveadm -f tab quota get -u "$R" 2>/dev/null | awk -F'\t' '$3=="STORAGE" {print $6; exit}' || true)
    if [[ "${pct:-}" =~ ^[0-9]+$ ]] && [ "$pct" -ge 80 ]; then add warn reports_mailbox_full "$pct"; fi
  fi

  # ---- Version
  want=$(pinned_tag 2>/dev/null || true); have=$(git -C "$MAILCOW_DIR" describe --tags --exact-match 2>/dev/null || echo "?")
  [ -z "$want" ] || [ "$have" = "$want" ] || add warn mailcow_version_drift "$have"
fi

# ---- Platte
for p in / "$BACKUP_DIR" /var/lib/docker; do
  [ -e "$p" ] || continue
  use=$(df -P "$p" | awk 'NR==2 {gsub("%","",$5); print $5}')
  l=$(lvl3 "$use" "$DISK_WARN" "$DISK_ERR"); [ "$l" = ok ] || add "$l" "disk_used:${p//\//_}" "$use"
done

# ---- Zertifikate (cert-check.sh)
while read -r l code days target; do
  [ -n "${l:-}" ] || continue
  [ "$l" = ok ] || add "$l" "$code" "$days@$target"
done < <(bash "$HERE/cert-check.sh" 2>/dev/null || true)

# ---- Sperrlisten (stündlich, zwischengespeichert)
C=$STATE_DIR/dnsbl.cache
# Mailcows eigener Unbound (rekursiv von der Server-IP) – öffentliche/Anbieter-Resolver beantwortet Spamhaus oft nicht
if [ -n "$(mc_container unbound-mailcow 2>/dev/null)" ]; then net=$(mc_conf_get IPV4_NETWORK); DNSBL_RESOLVER="${net:-172.22.1}.254"; export DNSBL_RESOLVER; fi
if [ ! -f "$C" ] || [ $(( NOW - $(stat -c %Y "$C") )) -gt 3600 ]; then
  {
    for ip in $(dq A "$MAIL_HOSTNAME" | grep -E '^[0-9.]+$') $(dq AAAA "$MAIL_HOSTNAME" | grep -E '^[0-9a-f:]+$'); do
      if [[ "$ip" == *:* ]]; then zones=("${DNSBL_ZONES_V6[@]}"); else zones=("${DNSBL_ZONES_V4[@]}" "${DNSBL_INFO_ZONES[@]}"); fi
      for z in "${zones[@]}"; do echo "$(dnsbl_check "$ip" "$z") $z $ip"; done
    done
  } > "$C.tmp" && mv "$C.tmp" "$C"
fi
while read -r st z ip; do
  case "$st" in
    listed) if [[ " ${DNSBL_INFO_ZONES[*]} " == *" $z "* ]]; then add warn "dnsbl_listed:$z" "$ip"; else add error "dnsbl_listed:$z" "$ip"; fi ;;
    unknown) add info "dnsbl_unknown:$z" "$ip" ;;
  esac
done < "$C"

# ---- Sicherung / Wiederherstellungstest
if read -r ts res _ off _ 2>/dev/null < "$STATE_DIR/backup.last"; then
  [ "$res" = ok ] || add error backup_failed "$ts"
  [ $(( NOW - ts )) -lt $(( 26 * 3600 )) ] || add error backup_stale "$(( (NOW - ts) / 3600 ))h"
  [ "$off" = offsite=yes ] || add warn backup_offsite_missing -
else add error backup_never -; fi
if read -r ts res _ 2>/dev/null < "$STATE_DIR/restoretest.last"; then
  [ "$res" = ok ] || add error restore_test_failed "$ts"
  [ $(( NOW - ts )) -lt $(( 40 * 86400 )) ] || add warn restore_test_stale "$(( (NOW - ts) / 86400 ))d"
else add warn restore_test_never -; fi

# ---- Zeit
[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo no)" = yes ] || add warn time_not_synced -

# ---- Ausgabe
overall=ok
for x in "${LINES[@]}"; do
  case "${x%% *}" in error) overall=error;; warn) [ "$overall" = error ] || overall=warn;; esac
done
install -d -m 755 "$STATE_DIR"
{ echo "generated $NOW"; echo "overall $overall"; printf '%s\n' "${LINES[@]}"; } > "$STATE_DIR/status.txt.tmp"
printf '%s\n' "${LINES[@]}" | jq -R -s --arg h "$MAIL_HOSTNAME" --arg o "$overall" --argjson t "$NOW" \
  '{host:$h, generated_at:($t|todate), overall:$o, checks:[split("\n")[] | select(length>0) | split(" ") | {level:.[0], code:.[1], value:.[2]}]}' \
  > "$STATE_DIR/status.json.tmp"
chmod 644 "$STATE_DIR/status.txt.tmp" "$STATE_DIR/status.json.tmp"
mv "$STATE_DIR/status.txt.tmp" "$STATE_DIR/status.txt"; mv "$STATE_DIR/status.json.tmp" "$STATE_DIR/status.json"
if [ "${1:-}" = --print ]; then cat "$STATE_DIR/status.txt"; fi
[ "$overall" = ok ] || log "Zustand $overall: $(grep -cE '^(warn|error) ' "$STATE_DIR/status.txt") Befunde"
