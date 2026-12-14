# shellcheck shell=bash
# RyhCC Mail – gemeinsame Hilfen für die Mailserver-Skripte (wird mit `. lib.sh` eingebunden, nie direkt ausgeführt).
#
# Instanz-Konfiguration: /opt/ryhcc-mailops/.env (root, 0600). Enthält Einstellungen und als einziges Geheimnis
# RESTIC_PASSWORD. Wird NICHT mit `source` geladen (kein Code aus Dateien ausführen), sondern Schlüssel für Schlüssel gelesen.
# Umgebungsvariablen haben Vorrang vor der Datei.
set -euo pipefail

HERE=${HERE:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}
OPS_HOME=${OPS_HOME:-/opt/ryhcc-mailops}
ENV_FILE=${ENV_FILE:-$OPS_HOME/.env}
STATE_DIR=${STATE_DIR:-/var/lib/ryhcc-mailops}
DRY_RUN=${DRY_RUN:-1}

ENV_KEYS=(MAIL_HOSTNAME PLATFORM_DOMAIN MAIL_SUB CCMAIL_TS_IP MAILCOW_DIR MAILCOW_TZ BACKUP_DIR PUBLIC_IPV4 PUBLIC_IPV6
  OPS_FORWARD_TO WATCHDOG_EMAIL ACME_CONTACT RESTIC_REPOSITORY RESTIC_PASSWORD LOCAL_BACKUP_DAYS RL_DOMAIN RL_MAILBOX
  MTA_STS_MODE MAILOPS_PULL_PUBKEY SSH_PUBLIC)

log()  { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
warn() { log "WARNUNG: $*" >&2; }
die()  { log "FEHLER: $*" >&2; exit 1; }

# run CMD ARGS…  – führt nur bei DRY_RUN=0 aus, zeigt sonst an (Argumente ohne eval, keine Shell-Auswertung).
run() {
  log "+ $*"
  if [ "$DRY_RUN" = 0 ]; then "$@"; fi
}
# run_sh 'Befehl mit | oder >'  – für Pipelines; der Text stammt immer aus den Skripten selbst, nie aus Eingaben.
run_sh() {
  log "+ $1"
  if [ "$DRY_RUN" = 0 ]; then bash -c "set -euo pipefail; $1"; fi
}

envfile_get() {   # envfile_get KEY [DATEI]  → Wert oder leer
  local f=${2:-$ENV_FILE}
  [ -r "$f" ] || return 0
  grep -E "^$1=" "$f" | tail -n 1 | cut -d= -f2- || true
}

load_env() {
  local k v
  for k in "${ENV_KEYS[@]}"; do
    if [ -z "${!k:-}" ]; then
      v=$(envfile_get "$k")
      if [ -n "$v" ]; then printf -v "$k" '%s' "$v"; export "${k?}"; fi
    fi
  done
  MAIL_SUB=${MAIL_SUB:-mail}
  MAILCOW_DIR=${MAILCOW_DIR:-/opt/mailcow-dockerized}
  MAILCOW_TZ=${MAILCOW_TZ:-Asia/Ho_Chi_Minh}
  BACKUP_DIR=${BACKUP_DIR:-/srv/mailcow-backup}
  LOCAL_BACKUP_DAYS=${LOCAL_BACKUP_DAYS:-3}
  RL_DOMAIN=${RL_DOMAIN:-500}
  RL_MAILBOX=${RL_MAILBOX:-100}
  MTA_STS_MODE=${MTA_STS_MODE:-testing}
  if [ -z "${MAIL_HOSTNAME:-}" ] && [ -n "${PLATFORM_DOMAIN:-}" ]; then MAIL_HOSTNAME="mx1.$MAIL_SUB.$PLATFORM_DOMAIN"; fi
  export MAIL_SUB MAILCOW_DIR MAILCOW_TZ BACKUP_DIR LOCAL_BACKUP_DAYS RL_DOMAIN RL_MAILBOX MTA_STS_MODE
}

envfile_set() {   # envfile_set KEY WERT  – idempotent, Datei bleibt 0600 (Wert wird nie ausgegeben)
  local k=$1 v=$2
  if [ "$DRY_RUN" != 0 ]; then log "+ $ENV_FILE: $k=$(secret_mask "$k" "$v")"; return 0; fi
  umask 077; mkdir -p "$(dirname "$ENV_FILE")"; touch "$ENV_FILE"; chmod 600 "$ENV_FILE"
  grep -vE "^$k=" "$ENV_FILE" > "$ENV_FILE.tmp" || true
  printf '%s=%s\n' "$k" "$v" >> "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"; chmod 600 "$ENV_FILE"
}

secret_mask() {   # secret_mask KEY WERT → Wert oder *** für Geheimnisse
  case "$1" in *PASS*|*KEY*|*SECRET*|*TOKEN*) echo '***';; *) echo "$2";; esac
}

# ---------------------------------------------------------------- Versionen
versions_get() { envfile_get "$1" "$HERE/versions.env"; }

tag_ok() {        # tag_ok TAG → 0 nur für gepinnte Release-Tags (JJJJ-MM[x])
  case "${1:-}" in ""|master|main|nightly|latest|legacy|staging|HEAD) return 1;; esac
  [[ "$1" =~ ^20[0-9]{2}-(0[1-9]|1[0-2])[a-z]?$ ]]
}

pinned_tag() {    # MAILCOW_TAG aus Umgebung, sonst versions.env; bricht ab, wenn nicht gepinnt
  local t=${MAILCOW_TAG:-$(versions_get MAILCOW_TAG)}
  tag_ok "$t" || die "Mailcow-Tag nicht gepinnt oder ungültig ('$t'): JJJJ-MM[x] in deploy/mailcow/versions.env oder MAILCOW_TAG setzen, nie master/latest"
  echo "$t"
}

# ---------------------------------------------------------------- Mailcow
need_root() { [ "$(id -u)" = 0 ] || die "als root ausführen"; }

mc_conf_get() { envfile_get "$1" "$MAILCOW_DIR/mailcow.conf"; }

mc_compose() { (cd "$MAILCOW_DIR" && docker compose "$@"); }

mc_container() {  # mc_container DIENST → Container-ID (leer, wenn nicht laufend)
  mc_compose ps -q "$1" 2>/dev/null | head -n 1
}

mc_gateway() {    # IP des Docker-Hosts im Mailcow-Netz (Quelle für Aufrufe vom Host an nginx, keine NAT)
  local net
  net=$(mc_conf_get IPV4_NETWORK); net=${net:-172.22.1}
  echo "$net.1"
}

mc_nginx_ip() {
  local id
  id=$(mc_container nginx-mailcow)
  [ -n "$id" ] || die "nginx-mailcow läuft nicht"
  docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$id" | awk '{print $1}'
}

# mc_api METHODE PFAD [JSON]  – Mailcow-API vom Host aus (direkt an die Container-IP von nginx, Quelle = Gateway-IP,
# die in API_ALLOW_FROM und in der nginx-Sperre freigegeben ist). Schlüssel nur über eine Dateibeschreibung, nie als Argument.
mc_api() {
  local m=$1 p=$2 data=${3:-} key ip port
  key=$(mc_conf_get API_KEY); [ -n "$key" ] || die "API_KEY fehlt in mailcow.conf"
  ip=$(mc_nginx_ip); port=$(mc_conf_get HTTPS_PORT); port=${port:-443}
  local args=(-sS --fail-with-body --max-time 30 --resolve "$MAIL_HOSTNAME:$port:$ip" -H @- -H 'Accept: application/json')
  if [ -n "$data" ]; then args+=(-H 'Content-Type: application/json' --data-binary "$data"); fi
  printf 'X-API-Key: %s\n' "$key" | curl "${args[@]}" -X "$m" "https://$MAIL_HOSTNAME:$port/api/v1/$p"
}

# mc_api_ok JSON-ANTWORT → 0, wenn keine Meldung vom Typ danger/error
mc_api_ok() { ! jq -e 'if type=="array" then any(.[]; .type=="danger" or .type=="error") else (.type? // "")=="danger" or (.type? // "")=="error" end' >/dev/null <<<"$1"; }

# ---------------------------------------------------------------- Status/Prüfungen
state_write() {   # state_write NAME TEXT  – kleine Zustandsdateien (Zeitstempel letzter Läufe), keine Geheimnisse
  mkdir -p "$STATE_DIR"; chmod 755 "$STATE_DIR"
  printf '%s\n' "$2" > "$STATE_DIR/$1.tmp" && mv "$STATE_DIR/$1.tmp" "$STATE_DIR/$1"
}

valid_fqdn() { [[ "${1:-}" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$ ]]; }
valid_ipv4() {
  [[ "${1:-}" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  local o; for o in "${BASH_REMATCH[@]:1}"; do [ "$o" -le 255 ] || return 1; done
}
valid_ipv6() { [[ "${1:-}" =~ ^[0-9a-fA-F:]+$ ]] && [[ "$1" == *:* ]] && [ "${#1}" -le 39 ]; }
valid_ts_ip() { [[ "${1:-}" =~ ^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; }

# IPv6 voll ausschreiben (für DNSBL-Nibble-Abfragen), nur Bash
ipv6_expand() {
  local ip=$1 left right out="" g i n
  if [[ "$ip" == *::* ]]; then left=${ip%%::*}; right=${ip##*::}; else left=$ip; right=""; fi
  local -a ip6_l=() ip6_r=()
  [ -n "$left" ] && IFS=: read -r -a ip6_l <<<"$left"
  [ -n "$right" ] && IFS=: read -r -a ip6_r <<<"$right"
  n=$((8 - ${#ip6_l[@]} - ${#ip6_r[@]}))
  for g in "${ip6_l[@]}"; do out+=$(printf '%04x' "0x$g"); done
  for ((i = 0; i < n; i++)); do out+="0000"; done
  for g in "${ip6_r[@]}"; do out+=$(printf '%04x' "0x$g"); done
  echo "$out"
}

# dnsbl_name IP ZONE → Abfragename (IPv4 umgedrehte Oktette, IPv6 umgedrehte Nibbles)
dnsbl_name() {
  local ip=$1 zone=$2 rev="" hex i a b c d
  if [[ "$ip" == *:* ]]; then
    hex=$(ipv6_expand "$ip")
    for ((i = ${#hex} - 1; i >= 0; i--)); do rev+="${hex:i:1}."; done
    echo "${rev}${zone}"
  else
    IFS=. read -r a b c d <<<"$ip"
    echo "$d.$c.$b.$a.$zone"
  fi
}

# dq ARGS… → dig +short ohne Fehlerzeilen (";; …"), leer bei Fehler
dq() { dig +short +time=3 +tries=2 "$@" 2>/dev/null | grep -v '^;' || true; }

# dnsbl_check IP ZONE → listed | clean | unknown. NXDOMAIN = nicht gelistet; 127.0.0.x = gelistet; 127.255.255.x (Abfrage
# abgelehnt, z. B. über öffentliche Resolver), Zeitüberschreitung oder Serverfehler = unknown (nie als „sauber“ werten).
# DNSBL_RESOLVER: eigener rekursiver Resolver (health.sh nutzt Mailcows Unbound, IPV4_NETWORK.254), damit Spamhaus antwortet.
dnsbl_check() {
  local out
  out=$(dig ${DNSBL_RESOLVER:+"@$DNSBL_RESOLVER"} +noall +comments +answer +time=3 +tries=2 A "$(dnsbl_name "$1" "$2")" 2>/dev/null || true)
  if grep -q 'status: NXDOMAIN' <<<"$out"; then echo clean
  elif ! grep -q 'status: NOERROR' <<<"$out"; then echo unknown
  elif grep -qE 'IN[[:space:]]+A[[:space:]]+127\.255\.255\.' <<<"$out"; then echo unknown
  elif grep -qE 'IN[[:space:]]+A[[:space:]]+127\.' <<<"$out"; then echo listed
  else echo clean
  fi
}
# shellcheck disable=SC2034  # genutzt von preflight.sh und health.sh
DNSBL_ZONES_V4=(zen.spamhaus.org b.barracudacentral.org bl.spamcop.net)
# shellcheck disable=SC2034
DNSBL_ZONES_V6=(zen.spamhaus.org)
# shellcheck disable=SC2034
DNSBL_INFO_ZONES=(dnsbl-1.uceprotect.net)

# ---------------------------------------------------------------- Sicherungen
# verify_backup_dir VERZEICHNIS → prüft ein Mailcow-Sicherungsverzeichnis (Vollständigkeit + Archiv-Integrität).
# Gibt Befunde zeilenweise aus; Rückgabe 0 nur, wenn alles in Ordnung ist.
verify_backup_dir() {
  local d=$1 f n=0 bad=0 part
  [ -d "$d" ] || { echo "kein Verzeichnis: $d"; return 1; }
  for f in "$d"/backup_*.tar*; do
    [ -e "$f" ] || continue
    n=$((n + 1))
    case "$f" in
      *.zst) zstd -tq "$f" 2>/dev/null ;;
      *.gz) gzip -t "$f" 2>/dev/null ;;
      *) tar -tf "$f" >/dev/null 2>&1 ;;
    esac || { echo "defekt: $(basename "$f")"; bad=1; }
  done
  for part in vmail crypt; do
    compgen -G "$d/backup_${part}*" >/dev/null || { echo "fehlt: backup_$part"; bad=1; }
  done
  compgen -G "$d/backup_mysql*" >/dev/null || compgen -G "$d/backup_mariadb*" >/dev/null || { echo "fehlt: Datenbank-Sicherung"; bad=1; }
  [ -f "$d/mailcow.conf" ] || { echo "fehlt: mailcow.conf"; bad=1; }
  [ "$n" -gt 0 ] || { echo "keine Archive"; bad=1; }
  if [ -f "$d/SHA256SUMS" ]; then (cd "$d" && sha256sum --quiet -c SHA256SUMS) || { echo "Prüfsummen falsch"; bad=1; }; fi
  [ "$bad" = 0 ]
}

# vmail_sanity VERZEICHNIS → "postfaecher=N ohne_uidlist=M" aus dem vmail-Archiv (Maildir-Struktur; Inhalte sind mit
# mail_crypt verschlüsselt und werden nicht gelesen). Dovecot-Indizes liegen bei Mailcow in einem eigenen Volume und werden
# nach einer Wiederherstellung neu aufgebaut – geprüft wird deshalb die Maildir-Struktur (cur/new/tmp, dovecot-uidlist).
vmail_sanity() {
  local f list
  f=$(compgen -G "$1/backup_vmail*" | head -n 1) || return 1
  case "$f" in
    *.zst) list=$(tar -I zstd -tf "$f") ;;
    *.gz) list=$(tar -tzf "$f") ;;
    *) list=$(tar -tf "$f") ;;
  esac
  local boxes uids n miss
  # Hauptordner je Postfach: Pfad endet auf /cur/ bzw. /dovecot-uidlist ohne Unterordner (.Sent usw. beginnen mit Punkt)
  boxes=$(grep -E '/cur/$' <<<"$list" | grep -vE '/\.[^/]+/cur/$' | sed -E 's#(/Maildir)?/cur/$##' | sort -u || true)
  uids=$(grep -E '/dovecot-uidlist$' <<<"$list" | grep -vE '/\.[^/]+/dovecot-uidlist$' | sed -E 's#(/Maildir)?/dovecot-uidlist$##' | sort -u || true)
  n=$(grep -c . <<<"$boxes" || true)
  miss=$(comm -23 <(printf '%s\n' "$boxes") <(printf '%s\n' "$uids") | grep -c . || true)
  echo "postfaecher=$n ohne_uidlist=$miss"
}

newest_backup() {   # newest_backup → neuestes mailcow-*-Verzeichnis in BACKUP_DIR (leer, wenn keins)
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d \( -name 'mailcow-*' -o -name 'mailcow_*' \) -printf '%T@ %p\n' 2>/dev/null \
    | sort -n | tail -n 1 | cut -d' ' -f2- || true
}

restic_env() {      # exportiert RESTIC_REPOSITORY/RESTIC_PASSWORD aus der Instanz-Konfiguration (nie ausgeben)
  [ -n "${RESTIC_REPOSITORY:-}" ] || return 1
  [ -n "${RESTIC_PASSWORD:-}" ] || die "RESTIC_PASSWORD fehlt in $ENV_FILE"
  export RESTIC_REPOSITORY RESTIC_PASSWORD
}
