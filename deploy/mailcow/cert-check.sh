#!/bin/bash
# RyhCC Mail – Ablauf der TLS-Zertifikate prüfen (liest nur). Mailcow erneuert über den acme-Container automatisch
# (ab 30 Tagen Restlaufzeit); dieses Skript meldet, wenn das nicht passiert ist.
#
#   bash cert-check.sh            Zeilen "LEVEL code tage ziel", Exit 0 ok / 1 Warnung / 2 Fehler
#   CERT_NAMES="mta-sts.mail.example.net autodiscover.kunde.vn" bash cert-check.sh   zusätzliche Namen über 443 (SNI)
# Schwellen: CERT_WARN_DAYS (21), CERT_ERR_DAYS (7).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
valid_fqdn "${MAIL_HOSTNAME:-}" || die "MAIL_HOSTNAME fehlt"
WARN_D=${CERT_WARN_DAYS:-21}; ERR_D=${CERT_ERR_DAYS:-7}
RC=0
days_left() {   # days_left ENDDATUM(notAfter=…) → ganze Tage
  local end; end=$(date -d "${1#notAfter=}" +%s 2>/dev/null) || { echo -1; return; }
  echo $(( (end - $(date +%s)) / 86400 ))
}
report() {      # report TAGE ZIEL
  local lvl=ok code=cert_ok
  if [ "$1" -lt 0 ]; then lvl=error; code=cert_unreadable
  elif [ "$1" -lt "$ERR_D" ]; then lvl=error; code=cert_expiring
  elif [ "$1" -lt "$WARN_D" ]; then lvl=warn; code=cert_expiring; fi
  printf '%s %s %s %s\n' "$lvl" "$code" "$1" "$2"
  case "$lvl" in error) RC=2;; warn) [ "$RC" = 2 ] || RC=1;; esac
}
live() {        # live PORT NAME [starttls]
  local end
  end=$(timeout 20 openssl s_client -connect "$MAIL_HOSTNAME:$1" -servername "$2" ${3:+-starttls "$3"} </dev/null 2>/dev/null \
        | openssl x509 -noout -enddate 2>/dev/null || true)
  if [ -z "$end" ]; then printf 'error cert_unreachable -1 %s:%s\n' "$2" "$1"; RC=2; return; fi
  report "$(days_left "$end")" "$2:$1"
}
FILE=$MAILCOW_DIR/data/assets/ssl/cert.pem
if [ -r "$FILE" ]; then report "$(days_left "$(openssl x509 -noout -enddate -in "$FILE")")" "datei:cert.pem"
else printf 'warn cert_file_missing -1 %s\n' "$FILE"; [ "$RC" = 2 ] || RC=1; fi
live 443 "$MAIL_HOSTNAME"
live 993 "$MAIL_HOSTNAME"
live 465 "$MAIL_HOSTNAME"
live 587 "$MAIL_HOSTNAME" smtp
live 25 "$MAIL_HOSTNAME" smtp
for n in ${CERT_NAMES:-}; do valid_fqdn "$n" && live 443 "$n"; done
exit "$RC"
