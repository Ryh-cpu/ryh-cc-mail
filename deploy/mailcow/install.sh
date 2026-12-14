#!/bin/bash
# RyhCC Mail – Business-Mailserver (Mailcow) einrichten. Idempotenter Ablauf, NUR auf dem NEUEN, eigenen Mailserver ausführen
# (nie auf ryh-ccmail-01, nie auf dem internen Mailcow des Ryh Communication Centers). Siehe deploy/mailcow/README.md.
#
#   MAILCOW_TAG=<gepinnter Release-Tag, z. B. 2025-xx> MAIL_HOSTNAME=mx1.mail.<plattform-domain> \
#   CCMAIL_TS_IP=<Tailscale-IP von ryh-ccmail-01> BACKUP_DIR=/srv/mailcow-backup  bash install.sh
#
# Standard ist DRY_RUN=1: zeigt nur, was passieren würde. Ausführen erst mit DRY_RUN=0 nach Durchsicht.
# Stand: Entwurf, nicht gegen einen echten Server gelaufen. Mailcow-Optionen gegen die gepinnte Version prüfen.
set -euo pipefail

: "${MAILCOW_TAG:?gepinnten Mailcow-Release-Tag angeben (nie master/latest)}"
: "${MAIL_HOSTNAME:?Mail-Hostname (FQDN mit A/AAAA und PTR) angeben}"
: "${CCMAIL_TS_IP:?Tailscale-IP von ryh-ccmail-01 angeben}"
BACKUP_DIR=${BACKUP_DIR:-/srv/mailcow-backup}
DIR=${MAILCOW_DIR:-/opt/mailcow-dockerized}
TZ_NAME=${MAILCOW_TZ:-Asia/Ho_Chi_Minh}
DRY_RUN=${DRY_RUN:-1}

case "$MAILCOW_TAG" in master|main|latest|nightly|"") echo "Tag nicht gepinnt: $MAILCOW_TAG"; exit 1;; esac
[[ "$MAIL_HOSTNAME" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || { echo "Hostname ungültig"; exit 1; }
[[ "$CCMAIL_TS_IP" =~ ^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+$ ]] || { echo "keine Tailscale-IPv4: $CCMAIL_TS_IP"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "als root ausführen"; exit 1; }

run() { echo "+ $*"; if [ "$DRY_RUN" = 0 ]; then eval "$@"; fi; }
setconf() {   # setconf KEY VALUE  – setzt/ersetzt eine Zeile in mailcow.conf (idempotent)
  local k=$1 v=$2 f=$DIR/mailcow.conf
  if [ "$DRY_RUN" != 0 ]; then echo "+ mailcow.conf: $k=$( [[ $k == *PASS* || $k == API_KEY* ]] && echo '***' || echo "$v")"; return 0; fi
  if grep -q "^$k=" "$f"; then sed -i "s|^$k=.*|$k=$v|" "$f"; else echo "$k=$v" >> "$f"; fi
}
rnd() { openssl rand -hex 24; }

echo "== 0. Schutz: kein fremder/bestehender Mailcow"
if [ -f "$DIR/mailcow.conf" ]; then
  have=$(grep -E '^MAILCOW_HOSTNAME=' "$DIR/mailcow.conf" | cut -d= -f2)
  [ "$have" = "$MAIL_HOSTNAME" ] || { echo "In $DIR läuft ein anderer Mailcow ($have) – Abbruch."; exit 1; }
fi

echo "== 1. Port 25 ausgehend prüfen (Anbieter-Sperre?)"
if ! timeout 8 bash -c 'exec 3<>/dev/tcp/gmail-smtp-in.l.google.com/25' 2>/dev/null; then
  echo "WARNUNG: ausgehend Port 25 gesperrt – beim Anbieter freischalten lassen, sonst kein Versand möglich."
  [ "${IGNORE_PORT25:-0}" = 1 ] || exit 1
fi

echo "== 2. Pakete und Docker (offizielle Quellen); userland-proxy aus, damit nginx echte Client-IPs sieht"
run "apt-get update -q && apt-get install -y -q git curl jq ufw ca-certificates openssl"
command -v docker >/dev/null || echo "Docker fehlt: nach https://docs.docker.com/engine/install/ installieren (Paketquelle, nicht Skript aus dem Netz)"
if [ ! -f /etc/docker/daemon.json ] || ! jq -e '."userland-proxy" == false' /etc/docker/daemon.json >/dev/null 2>&1; then
  run "mkdir -p /etc/docker && (test -f /etc/docker/daemon.json || echo '{}' > /etc/docker/daemon.json) && jq '. + {\"userland-proxy\": false}' /etc/docker/daemon.json > /etc/docker/daemon.json.new && mv /etc/docker/daemon.json.new /etc/docker/daemon.json && systemctl restart docker"
fi

echo "== 3. Mailcow in fester Version"
if [ ! -d "$DIR/.git" ]; then
  run "git clone https://github.com/mailcow/mailcow-dockerized '$DIR'"
fi
run "git -C '$DIR' fetch --tags -q && git -C '$DIR' -c advice.detachedHead=false checkout -q 'refs/tags/$MAILCOW_TAG'"

echo "== 4. Konfiguration erzeugen (nur beim ersten Mal)"
if [ ! -f "$DIR/mailcow.conf" ]; then
  # generate_config.sh fragt interaktiv; MAILCOW_HOSTNAME/MAILCOW_TZ als Umgebung werden übernommen (gegen Version prüfen)
  run "cd '$DIR' && MAILCOW_HOSTNAME='$MAIL_HOSTNAME' MAILCOW_TZ='$TZ_NAME' MAILCOW_BRANCH=master ./generate_config.sh"
fi
setconf MAILCOW_HOSTNAME "$MAIL_HOSTNAME"
setconf SKIP_SOGO y                      # Webmail ist RyhCC Mail; SOGo nicht starten
setconf SKIP_CLAMD n                     # Virenprüfung bleibt an
setconf ENABLE_SSL_SNI y
setconf ADDITIONAL_SAN "mta-sts.*"
setconf API_ALLOW_FROM "$CCMAIL_TS_IP"   # API nur von ryh-ccmail-01 über Tailscale
if [ "$DRY_RUN" != 0 ] || ! grep -q "^API_KEY=..*" "$DIR/mailcow.conf"; then setconf API_KEY "$(rnd)"; fi
if [ "$DRY_RUN" != 0 ] || ! grep -q "^DOVECOT_MASTER_PASS=..*" "$DIR/mailcow.conf"; then
  setconf DOVECOT_MASTER_USER ryhcc-webmail; setconf DOVECOT_MASTER_PASS "$(rnd)"
fi
setconf WATCHDOG_NOTIFY_EMAIL "${WATCHDOG_EMAIL:-}"

echo "== 5. nginx: Admin, API, SOGo nur aus dem Tailnet; öffentlich nur ACME, Autodiscover/Autoconfig, MTA-STS"
run "install -m 644 '$(dirname "$0")/nginx-site.ryhcc-restrict.custom' '$DIR/data/conf/nginx/site.ryhcc-restrict.custom'"

echo "== 6. Firewall (ufw): Mail öffentlich, Verwaltung nur Tailscale"
for p in 25 465 587 993 80 443; do run "ufw allow $p/tcp"; done
run "ufw allow in on tailscale0"
for p in 110 143 995 4190; do run "ufw deny $p/tcp"; done
run "ufw default deny incoming && ufw default allow outgoing && ufw --force enable"
echo "   Hinweis: Docker veröffentlicht Ports an ufw vorbei (iptables). POP3/IMAP ohne TLS/Sieve zusätzlich in mailcow.conf"
echo "   (POP_PORT/IMAP_PORT/SIEVE_PORT an 127.0.0.1 binden, z. B. IMAP_PORT=127.0.0.1:143) – gegen Version prüfen."
setconf POP_PORT 127.0.0.1:110
setconf POPS_PORT 127.0.0.1:995
setconf IMAP_PORT 127.0.0.1:143
setconf SIEVE_PORT 127.0.0.1:4190

echo "== 7. Start"
run "cd '$DIR' && docker compose pull -q && docker compose up -d"

echo "== 8. Sicherung täglich 02:41 (Mailcow-Hilfsskript), 30 Tage"
run "mkdir -p '$BACKUP_DIR' && chmod 700 '$BACKUP_DIR'"
CRON="41 2 * * * root MAILCOW_BACKUP_LOCATION=$BACKUP_DIR $DIR/helper-scripts/backup_and_restore.sh backup all --delete-days 30 >/var/log/mailcow-backup.log 2>&1"
run "echo '$CRON' > /etc/cron.d/mailcow-backup && chmod 644 /etc/cron.d/mailcow-backup"

echo "== Fertig. Weiter mit der Härtungsliste in deploy/mailcow/README.md (API-Schlüssel nur verdeckt nach ryh-ccmail-01 übertragen)."
