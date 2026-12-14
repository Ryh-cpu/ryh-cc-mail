#!/bin/bash
# RyhCC Mail – Business-Mailserver (Mailcow) einrichten. Idempotent. NUR auf dem NEUEN, eigenen Mailserver als root ausführen
# (nie auf ryh-ccmail-01, nie auf dem internen Mailcow des Ryh Communication Centers). Ablauf: docs/MAILSERVER-RUNBOOK.md.
#
#   PLATFORM_DOMAIN=<plattform-domain> CCMAIL_TS_IP=<Tailscale-IP ryh-ccmail-01> MAILCOW_TAG=<JJJJ-MM[x]> bash install.sh
#   … prüfen, dann dasselbe mit DRY_RUN=0
#
# Optional: MAIL_SUB (mail), MAIL_HOSTNAME (mx1.<MAIL_SUB>.<PLATFORM_DOMAIN>), MAILCOW_DIR (/opt/mailcow-dockerized),
# MAILCOW_TZ, BACKUP_DIR (/srv/mailcow-backup), RESTIC_REPOSITORY (externes Sicherungsziel, z. B. sftp:u1@u1.your-storagebox.de:/mailcow),
# OPS_FORWARD_TO (externe Adresse für abuse@/postmaster@), WATCHDOG_EMAIL, ACME_CONTACT, MAILOPS_PULL_PUBKEY (Schlüssel von
# ryh-ccmail-01 für den Statusabruf), SSH_PUBLIC=1 (SSH vorübergehend öffentlich lassen), PREFLIGHT_ALLOW_FAIL=1 (z. B. solange
# rDNS noch fehlt – nie für Port 25). Einmal gesetzte Werte stehen danach in /opt/ryhcc-mailops/.env.
#
# Standard DRY_RUN=1: zeigt nur an. Geheimnisse (API-Schlüssel, Master-Passwort, Sicherungs-Passwort) werden erzeugt, nie
# ausgegeben, und liegen nur in mailcow.conf bzw. /opt/ryhcc-mailops/.env (0600) und zur Übertragung in
# /opt/ryhcc-mailops/transfer/ (0600, transfer-secrets.sh holt sie nach ryh-ccmail-01 und löscht sie hier).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root

TAG=$(pinned_tag)
valid_fqdn "${PLATFORM_DOMAIN:-}" || die "PLATFORM_DOMAIN fehlt oder ungültig"
valid_fqdn "${MAIL_HOSTNAME:-}" || die "MAIL_HOSTNAME ungültig"
valid_ts_ip "${CCMAIL_TS_IP:-}" || die "CCMAIL_TS_IP ist keine Tailscale-IPv4: '${CCMAIL_TS_IP:-}'"
[ "$MAIL_HOSTNAME" = "mx1.$MAIL_SUB.$PLATFORM_DOMAIN" ] || warn "MAIL_HOSTNAME weicht vom Schema mx1.$MAIL_SUB.$PLATFORM_DOMAIN ab (dns-records.sh anpassen)"
[ -z "${OPS_FORWARD_TO:-}" ] || [[ "$OPS_FORWARD_TO" =~ ^[^@[:space:]]+@[a-z0-9.-]+\.[a-z]{2,}$ ]] || die "OPS_FORWARD_TO ungültig"
CONF=$MAILCOW_DIR/mailcow.conf
SCRIPTS=$OPS_HOME/scripts
# shellcheck disable=SC1091
OS_ID=$(. /etc/os-release && echo "$ID"); CODENAME=$(. /etc/os-release && echo "${VERSION_CODENAME:-}")
log "Modus: $([ "$DRY_RUN" = 0 ] && echo AUSFÜHREN || echo 'NUR ANZEIGE (DRY_RUN=1)'); Mailcow $TAG; Host $MAIL_HOSTNAME"

# setconf KEY WERT – Zeile in mailcow.conf setzen/ersetzen (idempotent, Geheimnisse nie ausgeben)
setconf() {
  local k=$1 v=$2
  if [ "$DRY_RUN" != 0 ]; then log "+ mailcow.conf: $k=$(secret_mask "$k" "$v")"; return 0; fi
  if [ "$(envfile_get "$k" "$CONF")" = "$v" ] && grep -qE "^$k=" "$CONF"; then return 0; fi
  grep -vE "^$k=" "$CONF" > "$CONF.tmp" || true
  printf '%s=%s\n' "$k" "$v" >> "$CONF.tmp"
  cat "$CONF.tmp" > "$CONF"; rm -f "$CONF.tmp"
  log "mailcow.conf: $k=$(secret_mask "$k" "$v")"
}
rnd() { openssl rand -hex 24; }

log "== 0. Vorprüfung"
if ! bash "$HERE/preflight.sh"; then
  [ "${PREFLIGHT_ALLOW_FAIL:-0}" = 1 ] || die "Vorprüfung mit FAIL – beheben (oder bewusst PREFLIGHT_ALLOW_FAIL=1, nie bei Port 25)"
  warn "Vorprüfung mit FAIL, fortgesetzt wegen PREFLIGHT_ALLOW_FAIL=1"
fi
if [ -f "$CONF" ] && [ "$(envfile_get MAILCOW_HOSTNAME "$CONF")" != "$MAIL_HOSTNAME" ]; then
  die "In $MAILCOW_DIR liegt ein anderer Mailcow – Abbruch"
fi

log "== 1. Instanz-Konfiguration $ENV_FILE (0600) und Skripte nach $SCRIPTS"
run install -d -m 700 "$OPS_HOME" "$OPS_HOME/transfer"
run install -d -m 755 "$STATE_DIR" /var/log/ryhcc-mailops
for k in PLATFORM_DOMAIN MAIL_SUB MAIL_HOSTNAME CCMAIL_TS_IP MAILCOW_DIR MAILCOW_TZ BACKUP_DIR RESTIC_REPOSITORY OPS_FORWARD_TO \
         WATCHDOG_EMAIL ACME_CONTACT PUBLIC_IPV4 PUBLIC_IPV6 MTA_STS_MODE; do
  [ -z "${!k:-}" ] || envfile_set "$k" "${!k}"
done
if [ -z "$(envfile_get RESTIC_PASSWORD)" ]; then envfile_set RESTIC_PASSWORD "$(openssl rand -base64 36 | tr -d '\n/+=')"; fi
if [ "$HERE" != "$SCRIPTS" ]; then run_sh "install -d -m 755 '$SCRIPTS' && cp -a '$HERE/.' '$SCRIPTS/' && chown -R root:root '$SCRIPTS'"; fi

log "== 2. Betriebssystem-Pakete (Distribution) und automatische Sicherheitsupdates"
run apt-get update -q
run apt-get install -y -q git curl jq ufw dnsutils netcat-openbsd openssl ca-certificates gnupg restic zstd unattended-upgrades logrotate
run_sh "echo 'APT::Periodic::Update-Package-Lists \"1\"; APT::Periodic::Unattended-Upgrade \"1\";' > /etc/apt/apt.conf.d/20auto-upgrades"

log "== 3. Docker Engine $(versions_get DOCKER_CE_VERSION) (gepinnt, offizielle Paketquelle, Schlüssel-Fingerabdruck geprüft)"
install_docker() {
  local ver fp key=/etc/apt/keyrings/docker.asc arch have full got
  ver=$(versions_get DOCKER_CE_VERSION); fp=$(versions_get DOCKER_GPG_FINGERPRINT)
  [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "DOCKER_CE_VERSION in versions.env ungültig"
  have=$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)
  if [ -n "$have" ]; then
    if [ "$have" = "$ver" ]; then log "Docker $have vorhanden"; return 0; fi
    warn "Docker $have installiert, gepinnt ist $ver"
    [ "${DOCKER_UPGRADE:-0}" = 1 ] || { log "Docker unverändert gelassen (DOCKER_UPGRADE=1 zum Angleichen, Runbook Upgrade)"; return 0; }
  fi
  arch=$(dpkg --print-architecture)
  run install -m 0755 -d /etc/apt/keyrings
  run curl -fsSL "https://download.docker.com/linux/$OS_ID/gpg" -o "$key"
  if [ "$DRY_RUN" = 0 ]; then
    got=$(gpg --show-keys --with-colons "$key" | awk -F: '/^fpr/ {print $10; exit}')
    [ "$got" = "$fp" ] || { rm -f "$key"; die "Docker-Paketschlüssel hat falschen Fingerabdruck ($got)"; }
  fi
  run_sh "echo 'deb [arch=$arch signed-by=$key] https://download.docker.com/linux/$OS_ID $CODENAME stable' > /etc/apt/sources.list.d/docker.list"
  run apt-get update -q
  if [ "$DRY_RUN" = 0 ]; then
    full=$(apt-cache madison docker-ce | awk -v v="$ver" '$3 ~ ("^5:" v "-") {print $3; exit}')
    [ -n "$full" ] || die "Docker $ver nicht in der Paketquelle. Verfügbar: $(apt-cache madison docker-ce | awk '{print $3}' | head -n 5 | tr '\n' ' ')"
  else full="5:$ver-<distribution>"; fi
  run apt-get install -y -q "docker-ce=$full" "docker-ce-cli=$full" containerd.io docker-buildx-plugin docker-compose-plugin
  run apt-mark hold docker-ce docker-ce-cli containerd.io docker-compose-plugin
}
install_docker
# userland-proxy aus (nginx sieht echte Client-IPs), Protokolle begrenzen
if [ ! -f /etc/docker/daemon.json ] || ! jq -e '."userland-proxy" == false and ."log-opts"."max-size" != null' /etc/docker/daemon.json >/dev/null 2>&1; then
  run_sh "install -d /etc/docker && (test -s /etc/docker/daemon.json || echo '{}' > /etc/docker/daemon.json) && jq '. + {\"userland-proxy\": false, \"log-driver\": \"json-file\", \"log-opts\": {\"max-size\": \"50m\", \"max-file\": \"5\"}}' /etc/docker/daemon.json > /etc/docker/daemon.json.new && mv /etc/docker/daemon.json.new /etc/docker/daemon.json && systemctl restart docker"
fi

log "== 4. Mailcow $TAG (fester Tag, nie master)"
if [ ! -d "$MAILCOW_DIR/.git" ]; then run git clone -q https://github.com/mailcow/mailcow-dockerized "$MAILCOW_DIR"; fi
run git -C "$MAILCOW_DIR" fetch -q --tags origin
if [ "$DRY_RUN" = 0 ]; then git -C "$MAILCOW_DIR" rev-parse -q --verify "refs/tags/$TAG" >/dev/null || die "Tag $TAG existiert nicht"; fi
run git -C "$MAILCOW_DIR" -c advice.detachedHead=false checkout -q "refs/tags/$TAG"

log "== 5. mailcow.conf"
if [ ! -f "$CONF" ]; then
  # generate_config.sh übernimmt MAILCOW_HOSTNAME/MAILCOW_TZ/MAILCOW_BRANCH aus der Umgebung. Fragt die gepinnte Version
  # trotzdem etwas, bricht der Lauf ab (stdin leer) → einmal interaktiv ausführen (Runbook Schritt 4) und install.sh erneut starten.
  run_sh "cd '$MAILCOW_DIR' && MAILCOW_HOSTNAME='$MAIL_HOSTNAME' MAILCOW_TZ='$MAILCOW_TZ' MAILCOW_BRANCH=master ./generate_config.sh </dev/null"
fi
[ "$DRY_RUN" != 0 ] || [ -f "$CONF" ] || die "mailcow.conf fehlt nach generate_config.sh"
GW=$( [ -f "$CONF" ] && mc_gateway || echo 172.22.1.1 )
IPV6_ON=false; if ip -6 route get 2606:4700:4700::1111 >/dev/null 2>&1; then IPV6_ON=true; fi
setconf MAILCOW_HOSTNAME "$MAIL_HOSTNAME"
setconf TZ "$MAILCOW_TZ"
setconf SKIP_SOGO y                       # Webmail ist RyhCC Mail
setconf SKIP_CLAMD n                      # Virenprüfung an
setconf SKIP_OLEFY n                      # Office-Makro-Prüfung an
setconf SKIP_FTS n                        # Volltextsuche (IMAP SEARCH für das Webmail-Gateway)
setconf FTS_HEAP 256
setconf FTS_PROCS 1
setconf ENABLE_IPV6 "$IPV6_ON"
setconf SKIP_LETS_ENCRYPT n
setconf ENABLE_SSL_SNI y
setconf AUTODISCOVER_SAN y
setconf ADDITIONAL_SAN "mta-sts.*"
setconf ADDITIONAL_SERVER_NAMES "mta-sts.*"
[ -z "${ACME_CONTACT:-}" ] || setconf ACME_CONTACT "$ACME_CONTACT"
setconf USE_WATCHDOG y
[ -z "${WATCHDOG_EMAIL:-}" ] || setconf WATCHDOG_NOTIFY_EMAIL "$WATCHDOG_EMAIL"
setconf ALLOW_ADMIN_EMAIL_LOGIN n
# API: nur ryh-ccmail-01 (Tailscale) und der Host selbst (Gateway-IP, für configure.sh/health.sh/itest.sh)
setconf API_ALLOW_FROM "$CCMAIL_TS_IP,$GW"
if [ "$DRY_RUN" != 0 ] || [ -z "$(envfile_get API_KEY "$CONF")" ]; then setconf API_KEY "$(rnd | tr 'a-f' 'A-F')"; fi
# Dovecot-Master-Benutzer (Webmail-Gateway/Migration von ryh-ccmail-01); Passwort zufällig, nur root
setconf DOVECOT_MASTER_USER ryhcc-webmail
if [ "$DRY_RUN" != 0 ] || [ -z "$(envfile_get DOVECOT_MASTER_PASS "$CONF")" ]; then setconf DOVECOT_MASTER_PASS "$(rnd)"; fi
# Ports ohne TLS bzw. intern nur an 127.0.0.1 (Docker veröffentlicht Ports an ufw vorbei!)
setconf POP_PORT 127.0.0.1:110
setconf POPS_PORT 127.0.0.1:995
setconf IMAP_PORT 127.0.0.1:143
setconf SIEVE_PORT 127.0.0.1:4190
for k in DOVEADM_PORT SQL_PORT REDIS_PORT; do
  v=$( [ -f "$CONF" ] && envfile_get "$k" "$CONF" || true )
  case "$v" in 127.0.0.1:*|"") ;; *) setconf "$k" "127.0.0.1:${v##*:}";; esac
done
run chmod 600 "$CONF"

log "== 6. Firewall (ufw): Mail + 80/443 öffentlich, SSH und alles Übrige nur über tailscale0"
FROM_IP=${SSH_CONNECTION:-}; FROM_IP=${FROM_IP%% *}
if [ "${SSH_PUBLIC:-0}" != 1 ] && [ -n "${SSH_CONNECTION:-}" ] && ! valid_ts_ip "$FROM_IP" && [[ "$FROM_IP" != fd7a:115c:a1e0:* ]]; then
  die "Du bist nicht über Tailscale angemeldet ($FROM_IP) – SSH wäre danach gesperrt. Über Tailscale verbinden oder SSH_PUBLIC=1"
fi
run ufw default deny incoming
run ufw default allow outgoing
for p in 25 465 587 993 80 443; do run ufw allow "$p/tcp"; done
run ufw allow in on tailscale0
run ufw allow 41641/udp                   # Tailscale direkte Verbindungen
if [ "${SSH_PUBLIC:-0}" = 1 ]; then run ufw allow 22/tcp; else run_sh "ufw delete allow 22/tcp >/dev/null 2>&1 || true"; fi
run ufw --force enable

log "== 7. Start (Images der gepinnten Version)"
run_sh "cd '$MAILCOW_DIR' && docker compose pull -q && docker compose up -d --remove-orphans"
if [ "$DRY_RUN" = 0 ]; then
  for _ in $(seq 1 60); do
    [ "$(mc_compose ps --format '{{.Health}}' 2>/dev/null | grep -c unhealthy || true)" = 0 ] && [ -n "$(mc_container nginx-mailcow)" ] && break
    sleep 10
  done
fi

log "== 8. Konfiguration (Postfix/Dovecot/Rspamd/nginx), Plattform-Domain, Ratelimits, Prüfung"
DRY_RUN=$DRY_RUN bash "$HERE/configure.sh" all

log "== 9. Cronjobs (Sicherung, Wiederherstellungstest, Zustand, Ratelimits, Zertifikate)"
DRY_RUN=$DRY_RUN bash "$HERE/cron.sh"

log "== 10. Statusabruf durch ryh-ccmail-01 (Benutzer mailops, nur 'cat status.txt', nur über Tailscale)"
if ! id mailops >/dev/null 2>&1; then run useradd --system --create-home --home-dir /var/lib/ryhcc-mailops-ssh --shell /bin/sh mailops; fi
if [ -n "${MAILOPS_PULL_PUBKEY:-}" ]; then
  [[ "$MAILOPS_PULL_PUBKEY" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ [A-Za-z0-9@._-]+)?$ ]] || die "MAILOPS_PULL_PUBKEY ist kein ed25519-Schlüssel"
  run_sh "install -d -m 700 -o mailops -g mailops /var/lib/ryhcc-mailops-ssh/.ssh && printf '%s\n' 'restrict,command=\"cat $STATE_DIR/status.txt\" $MAILOPS_PULL_PUBKEY' > /var/lib/ryhcc-mailops-ssh/.ssh/authorized_keys && chown mailops:mailops /var/lib/ryhcc-mailops-ssh/.ssh/authorized_keys && chmod 600 /var/lib/ryhcc-mailops-ssh/.ssh/authorized_keys"
else
  log "MAILOPS_PULL_PUBKEY nicht gesetzt – später: pull-status.sh keygen auf ryh-ccmail-01, dann install.sh erneut mit dem Schlüssel"
fi

log "== 11. Geheimnisse zur Übertragung nach ryh-ccmail-01 bereitlegen (0600; transfer-secrets.sh holt und löscht sie)"
if [ "$DRY_RUN" = 0 ]; then
  umask 077
  put() { [ -n "$2" ] || die "Wert für $1 fehlt"; printf '%s' "$2" > "$OPS_HOME/transfer/$1"; chmod 600 "$OPS_HOME/transfer/$1"; }
  if [ ! -f "$STATE_DIR/transfer.done" ]; then
    put MAILCOW_API_KEY "$(envfile_get API_KEY "$CONF")"
    put CCM_IMAP_MASTER_USER "$(envfile_get DOVECOT_MASTER_USER "$CONF")"
    put CCM_IMAP_MASTER_PASS "$(envfile_get DOVECOT_MASTER_PASS "$CONF")"
    put MAILOPS_RESTIC_PASSWORD "$(envfile_get RESTIC_PASSWORD)"
    log "bereit: MAILCOW_API_KEY CCM_IMAP_MASTER_USER CCM_IMAP_MASTER_PASS MAILOPS_RESTIC_PASSWORD"
  else
    log "bereits übertragen ($STATE_DIR/transfer.done) – nichts neu bereitgelegt"
  fi
else
  log "+ $OPS_HOME/transfer/{MAILCOW_API_KEY,CCM_IMAP_MASTER_USER,CCM_IMAP_MASTER_PASS,MAILOPS_RESTIC_PASSWORD}"
fi

log "== Fertig. Weiter: Runbook Abschnitt 'Nach der Installation' (DNS mit dns-records.sh, transfer-secrets.sh, itest.sh, Go-live-Liste)."
