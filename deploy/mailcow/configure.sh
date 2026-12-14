#!/bin/bash
# RyhCC Mail – Mailcow-Konfiguration auf dem Mailserver anwenden (idempotent, root). Standard DRY_RUN=1 (zeigt nur an).
#
#   bash configure.sh files        Postfix extra.cf, Dovecot extra.conf, Rspamd override.d, nginx-Sperre/MTA-STS → Dienste neu laden
#   bash configure.sh platform     Mail-Zone der Plattform (mail.<plattform-domain>): Domain, DKIM, Postfächer ops@/reports@,
#                                  Aliasse postmaster@ abuse@ dmarc-reports@ tls-reports@ (über die Mailcow-API)
#   bash configure.sh ratelimits   Ratelimit je Domain (RL_DOMAIN/h, Standard 500) und je Postfach (RL_MAILBOX/h, 100), wo keins gesetzt
#   bash configure.sh dkim         öffentlichen DKIM-Eintrag der Mail-Zone ausgeben (für den DNS-Eintrag; kein Geheimnis)
#   bash configure.sh verify       Prüfung: Dateien wirklich eingebunden, Postfix-Werte, API, SRS/MTA-STS-Resolver vorhanden?
#   bash configure.sh all          files + platform + ratelimits + verify
#
# Mailcow-API-Endpunkte (v1) gegen die gepinnte Version prüfen (Swagger unter /api der eigenen Instanz, nur Tailnet).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
CMD=${1:-}
valid_fqdn "${MAIL_HOSTNAME:-}" || die "MAIL_HOSTNAME fehlt"
CONFDIR=$MAILCOW_DIR/data/conf
MARK="RyhCC Mail"
RESTART=()
FAILS=0

# ------------------------------------------------------------------------------------------------ Dateien
# own SRC ZIEL DIENST [sed-Ausdruck] – legt eine Datei ab, die RyhCC Mail gehört (Kennzeichen in der ersten Zeile).
own() {
  local src=$1 dst=$2 svc=$3 expr=${4:-} tmp
  tmp=$(mktemp); if [ -n "$expr" ]; then sed "$expr" "$src" > "$tmp"; else cat "$src" > "$tmp"; fi
  if [ -s "$dst" ] && ! head -n 3 "$dst" | grep -q "$MARK"; then
    rm -f "$tmp"; die "$dst existiert und stammt nicht von RyhCC Mail – Inhalt prüfen und zusammenführen, dann Datei ersetzen"
  fi
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then rm -f "$tmp"; log "unverändert: $dst"; return 0; fi
  log "+ install $(basename "$src") -> $dst"
  if [ "$DRY_RUN" = 0 ]; then install -D -m 644 "$tmp" "$dst"; fi
  rm -f "$tmp"
  [[ " ${RESTART[*]} " == *" $svc "* ]] || RESTART+=("$svc")
}

disown_file() {   # disown_file ZIEL DIENST – eigene Datei entfernen (nur wenn von RyhCC Mail)
  if [ -f "$1" ] && head -n 3 "$1" | grep -q "$MARK"; then
    run rm -f "$1"; [[ " ${RESTART[*]} " == *" $2 "* ]] || RESTART+=("$2")
  fi
}

do_files() {
  [ -d "$CONFDIR" ] || { [ "$DRY_RUN" != 0 ] && { log "(DRY_RUN) $CONFDIR fehlt noch – würde nach Installation Dateien ablegen"; return 0; }; die "$CONFDIR fehlt"; }
  local gw; gw=$(mc_gateway)
  [[ "$MTA_STS_MODE" =~ ^(testing|enforce)$ ]] || die "MTA_STS_MODE muss testing oder enforce sein"
  own "$HERE/conf/postfix-extra.cf" "$CONFDIR/postfix/extra.cf" postfix-mailcow
  own "$HERE/conf/dovecot-extra.conf" "$CONFDIR/dovecot/extra.conf" dovecot-mailcow
  own "$HERE/conf/rspamd-greylist.conf" "$CONFDIR/rspamd/override.d/greylist.conf" rspamd-mailcow
  own "$HERE/conf/rspamd-actions.conf" "$CONFDIR/rspamd/override.d/actions.conf" rspamd-mailcow
  own "$HERE/nginx-site.ryhcc-restrict.custom" "$CONFDIR/nginx/site.ryhcc-restrict.custom" nginx-mailcow "s/@@DOCKER_GW@@/$gw/g"
  # MTA-STS-Policy nur, wenn Mailcow sie nicht selbst ausliefert (sonst doppelte location → nginx startet nicht)
  if grep -rqs --exclude='site.ryhcc-*' 'mta-sts.txt' "$CONFDIR/nginx/"; then
    log "Mailcow liefert MTA-STS selbst aus – eigene Policy-Datei nicht nötig (Policy in der Mailcow-Oberfläche je Domain pflegen)"
    disown_file "$CONFDIR/nginx/site.ryhcc-mtasts.custom" nginx-mailcow
  else
    own "$HERE/conf/nginx-site.ryhcc-mtasts.custom" "$CONFDIR/nginx/site.ryhcc-mtasts.custom" nginx-mailcow \
        "s/@@MX@@/$MAIL_HOSTNAME/g; s/@@MODE@@/$MTA_STS_MODE/g"
  fi
  local s
  for s in "${RESTART[@]}"; do run_sh "cd '$MAILCOW_DIR' && docker compose restart $s"; done
}

# ------------------------------------------------------------------------------------------------ API
api_read() { mc_api GET "$1"; }
api_write() {   # api_write PFAD JSON – Nutzlast wird nie ausgegeben (kann Passwörter enthalten)
  log "+ API POST $1"
  [ "$DRY_RUN" = 0 ] || return 0
  local res; res=$(mc_api POST "$1" "$2") || die "API $1 fehlgeschlagen"
  mc_api_ok "$res" || die "API $1 abgelehnt: $(jq -c '[.[]?.msg] // .msg' <<<"$res" 2>/dev/null | head -c 200)"
}
api_up() { [ -n "$(mc_container nginx-mailcow 2>/dev/null)" ]; }
nonempty() { jq -e 'if type=="array" then length>0 else (type=="object" and length>0) end' >/dev/null 2>&1 <<<"$1"; }

ensure_mailbox() {   # ensure_mailbox LOCAL ZONE NAME ENVKEY
  local addr="$1@$2" pw
  if nonempty "$(api_read "get/mailbox/$addr")"; then log "Postfach vorhanden: $addr"; return 0; fi
  pw=$(envfile_get "$4"); if [ -z "$pw" ]; then pw=$(openssl rand -base64 30 | tr -d '\n/+='); envfile_set "$4" "$pw"; fi
  api_write add/mailbox "$(jq -nc --arg l "$1" --arg d "$2" --arg n "$3" --arg p "$pw" \
    '{local_part:$l, domain:$d, name:$n, quota:2048, password:$p, password2:$p, active:"1", force_pw_update:"0", tls_enforce_in:"1", tls_enforce_out:"1"}')"
}

ensure_alias() {     # ensure_alias ADRESSE ZIEL[,ZIEL]
  local all id
  all=$(api_read get/alias/all)
  id=$(jq -r --arg a "$1" '[.[]? | select((.address|ascii_downcase)==$a) | .id][0] // empty' <<<"$all")
  if [ -n "$id" ]; then
    api_write edit/alias "$(jq -nc --arg i "$id" --arg a "$1" --arg g "$2" '{items:[$i], attr:{address:$a, goto:$g, active:"1", sogo_visible:"0"}}')"
  else
    api_write add/alias "$(jq -nc --arg a "$1" --arg g "$2" '{address:$a, goto:$g, active:"1", sogo_visible:"0"}')"
  fi
}

do_platform() {
  valid_fqdn "${PLATFORM_DOMAIN:-}" || die "PLATFORM_DOMAIN fehlt"
  local z="$MAIL_SUB.$PLATFORM_DOMAIN" fwd=""
  if ! api_up; then log "(Mailcow läuft nicht) – würde Domain $z, DKIM, ops@/reports@ und Aliasse anlegen"; return 0; fi
  if nonempty "$(api_read "get/domain/$z")"; then log "Domain vorhanden: $z"; else
    api_write add/domain "$(jq -nc --arg d "$z" '{domain:$d, description:"ryhcc-platform", aliases:50, mailboxes:10, defquota:1024, maxquota:10240, quota:20480, active:"1", backupmx:"0", relay_all_recipients:"0", restart_sogo:"0"}')"
  fi
  if [ "$DRY_RUN" = 0 ] && jq -e '.dkim_txt? // empty' >/dev/null <<<"$(api_read "get/dkim/$z")"; then log "DKIM vorhanden: $z"; else
    api_write add/dkim "$(jq -nc --arg d "$z" '{domains:$d, dkim_selector:"dkim", key_size:2048}')"
  fi
  ensure_mailbox ops "$z" "RyhCC Mail Betrieb" OPS_MAILBOX_PASS
  ensure_mailbox reports "$z" "DMARC/TLS-Berichte" REPORTS_MAILBOX_PASS
  [ -z "${OPS_FORWARD_TO:-}" ] || fwd=",$OPS_FORWARD_TO"
  ensure_alias "postmaster@$z" "ops@$z$fwd"
  ensure_alias "abuse@$z" "ops@$z$fwd"
  ensure_alias "dmarc-reports@$z" "reports@$z"
  ensure_alias "tls-reports@$z" "reports@$z"
}

do_ratelimits() {
  [[ "$RL_DOMAIN" =~ ^[0-9]+$ && "$RL_MAILBOX" =~ ^[0-9]+$ ]] || die "RL_DOMAIN/RL_MAILBOX müssen Zahlen sein"
  if ! api_up; then log "(Mailcow läuft nicht) – würde Ratelimits $RL_DOMAIN/h je Domain, $RL_MAILBOX/h je Postfach setzen"; return 0; fi
  local d m cur n=0
  while read -r d; do
    [ -n "$d" ] || continue
    cur=$(api_read "get/rl-domain/$d" | jq -r '.value? // empty' 2>/dev/null || true)
    if [ -z "$cur" ] || [ "$cur" = 0 ]; then
      api_write edit/rl-domain "$(jq -nc --arg d "$d" --arg v "$RL_DOMAIN" '{items:[$d], attr:{rl_value:$v, rl_frame:"h"}}')"; n=$((n + 1))
    fi
  done < <(api_read get/domain/all | jq -r '.[]?.domain_name // empty')
  while read -r m; do
    [ -n "$m" ] || continue
    cur=$(api_read "get/rl-mbox/$m" | jq -r '.value? // empty' 2>/dev/null || true)
    if [ -z "$cur" ] || [ "$cur" = 0 ]; then
      api_write edit/rl-mbox "$(jq -nc --arg m "$m" --arg v "$RL_MAILBOX" '{items:[$m], attr:{rl_value:$v, rl_frame:"h"}}')"; n=$((n + 1))
    fi
  done < <(api_read get/mailbox/all | jq -r '.[]?.username // empty')
  log "Ratelimits: $n gesetzt (bestehende Werte bleiben unverändert)"
}

do_dkim() {
  local z="$MAIL_SUB.$PLATFORM_DOMAIN" txt
  txt=$(api_read "get/dkim/$z" | jq -r '.dkim_txt // empty')
  [ -n "$txt" ] || die "kein DKIM-Schlüssel für $z (configure.sh platform mit DRY_RUN=0)"
  echo "; DNS-Eintrag (lange TXT-Werte in 255-Zeichen-Stücke geteilt, wie es die meisten DNS-Oberflächen verlangen):"
  printf 'dkim._domainkey.%s. 3600 IN TXT ' "$z"
  fold -w 255 <<<"$txt" | sed 's/.*/"&"/' | tr '\n' ' '; echo
}

ck() { printf '%-5s %-26s %s\n' "$1" "$2" "$3"; [ "$1" != FAIL ] || FAILS=$((FAILS + 1)); }
do_verify() {
  if ! api_up; then ck WARN mailcow "läuft nicht – Prüfung übersprungen"; return 0; fi
  local v
  if mc_compose exec -T nginx-mailcow nginx -T 2>/dev/null | grep -q 'ryhcc_gate'; then ck PASS nginx_restrict "Sperre eingebunden"
  else ck FAIL nginx_restrict "site.ryhcc-restrict.custom NICHT eingebunden – Oberfläche/API wären öffentlich!"; fi
  v=$(mc_compose exec -T postfix-mailcow postconf -h message_size_limit 2>/dev/null | tr -d '\r' || true)
  [ "$v" = 52428800 ] && ck PASS postfix_extra "message_size_limit=$v" || ck FAIL postfix_extra "extra.cf nicht wirksam (message_size_limit=$v)"
  v=$(mc_compose exec -T postfix-mailcow postconf -h smtp_tls_security_level 2>/dev/null | tr -d '\r' || true)
  ck INFO postfix_tls_out "smtp_tls_security_level=$v"
  if mc_compose exec -T postfix-mailcow postconf -h sender_canonical_maps recipient_canonical_maps 2>/dev/null | grep -qi srs; then
    ck PASS srs "SRS aktiv (Weiterleitungen umschreiben den Absender)"
  else ck WARN srs "kein SRS in Postfix – externe Weiterleitungen in RyhCC Mail ausgeschaltet lassen (docs/MAILSERVER.md 6)"; fi
  if mc_compose config --services 2>/dev/null | grep -qi tlspol; then ck PASS mta_sts_out "MTA-STS-Resolver-Container vorhanden"
  else ck INFO mta_sts_out "kein MTA-STS-Resolver – ausgehend nur DANE/opportunistisch"; fi
  v=$(api_read get/status/version 2>/dev/null | jq -r '.version // empty' || true)
  if [ -n "$v" ]; then ck PASS api "erreichbar, Version $v (gepinnt $(pinned_tag 2>/dev/null || echo '?'))"; else ck FAIL api "API vom Host nicht erreichbar (API_ALLOW_FROM/Gateway?)"; fi
  [ "$(mc_conf_get SKIP_SOGO)" = y ] && ck PASS sogo "SKIP_SOGO=y" || ck FAIL sogo "SOGo nicht abgeschaltet"
  for v in POP_PORT POPS_PORT IMAP_PORT SIEVE_PORT; do
    [[ "$(mc_conf_get "$v")" == 127.0.0.1:* ]] && ck PASS "$v" "$(mc_conf_get "$v")" || ck FAIL "$v" "nicht an 127.0.0.1 gebunden"
  done
  jq -e '."userland-proxy" == false' /etc/docker/daemon.json >/dev/null 2>&1 && ck PASS userland_proxy aus || ck FAIL userland_proxy "nicht aus – nginx sieht keine echten IPs"
  [ "$(stat -c %a "$MAILCOW_DIR/mailcow.conf")" = 600 ] && ck PASS conf_mode 600 || ck FAIL conf_mode "mailcow.conf nicht 0600"
  echo "== verify: $FAILS FAIL"
  [ "$FAILS" = 0 ]
}

case "$CMD" in
  files) do_files ;;
  platform) do_platform ;;
  ratelimits) do_ratelimits ;;
  dkim) do_dkim ;;
  verify) do_verify ;;
  all) do_files; do_platform; do_ratelimits; if [ "$DRY_RUN" = 0 ]; then do_verify; fi ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
