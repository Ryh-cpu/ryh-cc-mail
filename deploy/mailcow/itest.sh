#!/bin/bash
# RyhCC Mail – Integrationstest gegen den echten Mailcow (auf dem Mailserver als root, NACH install.sh).
#
#   bash itest.sh                    zeigt nur, was passieren würde (DRY_RUN=1)
#   DRY_RUN=0 bash itest.sh          legt Testdomain itest.<MAIL_SUB>.<PLATFORM_DOMAIN> an, prüft, räumt ab
#   DRY_RUN=0 ITEST_EXTERNAL_RCPT=check-auth@verifier.port25.com bash itest.sh    + SPF/DKIM/DMARC über ein externes Prüfpostfach
#                                    (nutzt ein Wegwerf-Postfach in der Mail-Zone mail.<plattform-domain>, deren DNS stehen muss)
#
# Läuft in einem Wegwerf-Container (gepinntes Python-Image, nur Standardbibliothek, schreibgeschützt, ohne Rechte) im
# Netz des Hosts: SMTP/IMAP über den öffentlichen Namen, API direkt an nginx (Gateway-IP, in API_ALLOW_FROM), ManageSieve an
# 127.0.0.1:4190. Schlüssel gehen nur als Umgebung (-e NAME ohne Wert) hinein, nie als Argument, nie in die Ausgabe.
# Ausgabe PASS/FAIL je Prüfung; Exit 1 bei FAIL. Kundendomains werden nie berührt (Domain muss "ryhcc-itest" gehören).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
valid_fqdn "${PLATFORM_DOMAIN:-}" || die "PLATFORM_DOMAIN fehlt"
IMG=$(versions_get ITEST_PYTHON_IMAGE)
[[ "$IMG" =~ ^python:[0-9]+\.[0-9]+\.[0-9]+-slim ]] || die "ITEST_PYTHON_IMAGE nicht gepinnt"
ITEST_DOMAIN=${ITEST_DOMAIN:-itest.$MAIL_SUB.$PLATFORM_DOMAIN}
valid_fqdn "$ITEST_DOMAIN" || die "ITEST_DOMAIN ungültig"
if [ -n "${ITEST_EXTERNAL_RCPT:-}" ]; then ITEST_EXTERNAL_DOMAIN=${ITEST_EXTERNAL_DOMAIN:-$MAIL_SUB.$PLATFORM_DOMAIN}; fi

if [ "$DRY_RUN" != 0 ]; then
  log "DRY_RUN: würde $IMG starten und gegen $MAIL_HOSTNAME prüfen (Testdomain $ITEST_DOMAIN, extern: ${ITEST_EXTERNAL_RCPT:-nein})"
  exit 0
fi
ITEST_API_KEY=$(mc_conf_get API_KEY)
ITEST_MASTER_USER=$(mc_conf_get DOVECOT_MASTER_USER)
ITEST_MASTER_PASS=$(mc_conf_get DOVECOT_MASTER_PASS)
ITEST_NGINX_IP=$(mc_nginx_ip)
ITEST_HTTPS_PORT=$(mc_conf_get HTTPS_PORT); ITEST_HTTPS_PORT=${ITEST_HTTPS_PORT:-443}
ITEST_HOST=$MAIL_HOSTNAME
export ITEST_API_KEY ITEST_MASTER_USER ITEST_MASTER_PASS ITEST_NGINX_IP ITEST_HTTPS_PORT ITEST_HOST ITEST_DOMAIN
export ITEST_EXTERNAL_RCPT="${ITEST_EXTERNAL_RCPT:-}" ITEST_EXTERNAL_DOMAIN="${ITEST_EXTERNAL_DOMAIN:-}"
exec docker run --rm --network host --read-only --tmpfs /tmp --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
  -e ITEST_API_KEY -e ITEST_MASTER_USER -e ITEST_MASTER_PASS -e ITEST_NGINX_IP -e ITEST_HTTPS_PORT -e ITEST_HOST \
  -e ITEST_DOMAIN -e ITEST_EXTERNAL_RCPT -e ITEST_EXTERNAL_DOMAIN -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$HERE/itest.py:/itest/itest.py:ro" "$IMG" python -I /itest/itest.py
