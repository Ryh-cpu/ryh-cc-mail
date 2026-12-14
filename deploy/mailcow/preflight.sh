#!/bin/bash
# RyhCC Mail – Vorprüfung des NEUEN Mailservers (liest nur, ändert nichts). Auf dem Mailserver als root ausführen.
#
#   MAIL_HOSTNAME=mx1.mail.<plattform-domain> bash preflight.sh
#   (Werte sonst aus /opt/ryhcc-mailops/.env; PUBLIC_IPV4/PUBLIC_IPV6 setzen, falls der Server hinter NAT steht)
#
# Prüft: Betriebssystem, RAM, Plattenplatz, Port 25 ausgehend (nc -vz mit Zeitlimit zu echten MX), rDNS/FCrDNS v4+v6,
# Sperrlisten (Spamhaus ZEN, Barracuda, SpamCop; UCEPROTECT L1 nur zur Info), Zeitsynchronisation, IPv6, Tailscale,
# belegte Mail-Ports. Ergebnis je Zeile PASS/WARN/FAIL; Exit 1 bei mindestens einem FAIL.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env

FAILS=0; WARNS=0
pass() { printf 'PASS  %-22s %s\n' "$1" "$2"; }
wrn()  { printf 'WARN  %-22s %s\n' "$1" "$2"; WARNS=$((WARNS + 1)); }
fail() { printf 'FAIL  %-22s %s\n' "$1" "$2"; FAILS=$((FAILS + 1)); }

valid_fqdn "${MAIL_HOSTNAME:-}" || die "MAIL_HOSTNAME fehlt oder ungültig"
for c in dig nc ip awk; do command -v "$c" >/dev/null || die "Werkzeug fehlt: $c (apt-get install -y dnsutils netcat-openbsd iproute2)"; done

# ---- Betriebssystem
# shellcheck disable=SC1091
OS_ID=$(. /etc/os-release && echo "${ID:-}"); OS_VER=$(. /etc/os-release && echo "${VERSION_ID:-}")
case "$OS_ID:$OS_VER" in
  debian:12|ubuntu:24.04) pass os "$OS_ID $OS_VER" ;;
  debian:13) wrn os "$OS_ID $OS_VER – nicht die geprüfte Zielplattform (Debian 12/Ubuntu 24.04); Docker-Version prüfen" ;;
  *) fail os "$OS_ID $OS_VER – nur Debian 12 oder Ubuntu 24.04 LTS" ;;
esac
[ "$(uname -m)" = x86_64 ] && pass arch x86_64 || wrn arch "$(uname -m) – Mailcow-Images für amd64 sind der Normalfall"

# ---- RAM / Platte
MEM_KB=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
if [ "$MEM_KB" -ge 7500000 ]; then pass ram "$((MEM_KB / 1024)) MiB"
elif [ "$MEM_KB" -ge 5800000 ]; then wrn ram "$((MEM_KB / 1024)) MiB – mit ClamAV knapp (≥ 8 GB empfohlen)"
else fail ram "$((MEM_KB / 1024)) MiB – Mailcow mit ClamAV braucht ≥ 6 GB, empfohlen 8 GB"; fi
CPUS=$(nproc); [ "$CPUS" -ge 4 ] && pass cpu "$CPUS vCPU" || wrn cpu "$CPUS vCPU (empfohlen ≥ 4)"
PARENT=$(dirname "$MAILCOW_DIR"); [ -d "$PARENT" ] || PARENT=/
FREE_GB=$(df -P -BG "$PARENT" | awk 'NR==2 {gsub("G","",$4); print $4}')
if [ "$FREE_GB" -ge 80 ]; then pass disk "${FREE_GB} GB frei auf $PARENT"
elif [ "$FREE_GB" -ge 40 ]; then wrn disk "${FREE_GB} GB frei – nur für wenige Postfächer"
else fail disk "${FREE_GB} GB frei – zu wenig (Postfächer + lokale Sicherungen)"; fi
BFREE=$(df -P -BG "$(dirname "$BACKUP_DIR")" 2>/dev/null | awk 'NR==2 {gsub("G","",$4); print $4}' || echo 0)
[ "${BFREE:-0}" -ge 40 ] && pass backup_disk "${BFREE} GB frei für $BACKUP_DIR" || wrn backup_disk "${BFREE:-?} GB frei für lokale Sicherungen"

# ---- Öffentliche IPs
V4=${PUBLIC_IPV4:-$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1 || true)}
V6=${PUBLIC_IPV6:-$(ip -6 route get 2606:4700:4700::1111 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1 || true)}
if valid_ipv4 "$V4"; then
  case "$V4" in 10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|100.*) fail ipv4 "$V4 ist privat/NAT – PUBLIC_IPV4 setzen; Mailserver braucht eine eigene öffentliche IPv4";;
    *) pass ipv4 "$V4";; esac
else fail ipv4 "keine IPv4 gefunden"; fi
if [ -n "$V6" ] && valid_ipv6 "$V6" && [[ ! "$V6" =~ ^(fe80|fd|fc) ]]; then pass ipv6 "$V6"
else wrn ipv6 "keine öffentliche IPv6 – Versand nur über IPv4 (Mailcow ENABLE_IPV6=false), Gmail/Outlook gehen trotzdem"; V6=""; fi

# ---- Port 25 ausgehend (Anbieter-Sperre?) – zu echten MX großer Anbieter
P25_OK=""; P25_BAD=""
for dom in gmail.com outlook.com; do
  mx=$(dq MX "$dom" | sort -n | awk 'NR==1 {print $2}' | sed 's/\.$//' || true)
  [ -n "$mx" ] || continue
  if timeout 12 nc -4 -vz -w 8 "$mx" 25 >/dev/null 2>&1; then P25_OK="$P25_OK $mx"; else P25_BAD="$P25_BAD $mx"; fi
done
if [ -n "$P25_OK" ] && [ -z "$P25_BAD" ]; then pass port25_out "erreichbar:$P25_OK"
elif [ -n "$P25_OK" ]; then wrn port25_out "erreichbar:$P25_OK, nicht:$P25_BAD"
else fail port25_out "ausgehend Port 25 gesperrt (${P25_BAD:- keine MX auflösbar}) – beim Anbieter freischalten lassen"; fi
if [ -n "$V6" ]; then
  mx=$(dq MX gmail.com | sort -n | awk 'NR==1 {print $2}' | sed 's/\.$//' || true)
  if timeout 12 nc -6 -vz -w 8 "$mx" 25 >/dev/null 2>&1; then pass port25_out_v6 "$mx:25 über IPv6"
  else wrn port25_out_v6 "IPv6 zu $mx:25 nicht möglich – ggf. IPv6-Ausgang prüfen"; fi
fi
echo "INFO  port25_in              Eingang 25 lässt sich nur von außen prüfen: nc -vz -w 5 $MAIL_HOSTNAME 25 (von ryh-ccmail-01)"

# ---- rDNS / FCrDNS
chk_ptr() {   # chk_ptr NAME IP TYP
  local ptr fwd
  ptr=$(dq -x "$2" | sed 's/\.$//' | head -n1 || true)
  fwd=$(dq "$3" "$MAIL_HOSTNAME")
  if [ "$ptr" != "$MAIL_HOSTNAME" ]; then fail "$1" "PTR $2 = '${ptr:-leer}', erwartet $MAIL_HOSTNAME (beim Anbieter setzen)"
  elif ! grep -qxF "$2" <<<"$fwd"; then fail "$1" "$MAIL_HOSTNAME $3 = '${fwd:-leer}', erwartet $2 (FCrDNS)"
  else pass "$1" "$2 <-> $MAIL_HOSTNAME"; fi
}
valid_ipv4 "$V4" && chk_ptr rdns_v4 "$V4" A
[ -z "$V6" ] || chk_ptr rdns_v6 "$V6" AAAA

# ---- Sperrlisten
RES=$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf 2>/dev/null || true)
bl() {   # bl IP ZONE STUFE(fail|warn)
  local st; st=$(dnsbl_check "$1" "$2")
  case "$st" in
    clean) pass "dnsbl" "$1 nicht gelistet in $2" ;;
    unknown) wrn "dnsbl" "$2 beantwortet Abfragen über Resolver $RES nicht (öffentlicher Resolver?) – manuell prüfen" ;;
    listed) if [ "$3" = fail ]; then fail dnsbl "$1 GELISTET in $2 – IP tauschen oder Delisting (Runbook)"; else wrn dnsbl "$1 gelistet in $2 (nur Info)"; fi ;;
  esac
}
if valid_ipv4 "$V4"; then
  for z in "${DNSBL_ZONES_V4[@]}"; do bl "$V4" "$z" fail; done
  for z in "${DNSBL_INFO_ZONES[@]}"; do bl "$V4" "$z" warn; done
fi
if [ -n "$V6" ]; then for z in "${DNSBL_ZONES_V6[@]}"; do bl "$V6" "$z" fail; done; fi

# ---- Zeit
if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo no)" = yes ]; then pass time "NTP synchronisiert"
else fail time "Uhr nicht synchronisiert (systemd-timesyncd/chrony aktivieren) – DKIM/TLS/TOTP brauchen genaue Zeit"; fi

# ---- Hostname
HN=$(hostname -f 2>/dev/null || hostname)
[ "$HN" = "$MAIL_HOSTNAME" ] && pass hostname "$HN" || wrn hostname "hostname -f = $HN (empfohlen: $MAIL_HOSTNAME; hostnamectl set-hostname)"

# ---- Tailscale
if command -v tailscale >/dev/null && TS=$(tailscale ip -4 2>/dev/null | head -n1) && valid_ts_ip "$TS"; then
  pass tailscale "$TS"
  if [ -n "${CCMAIL_TS_IP:-}" ]; then
    if timeout 8 tailscale ping -c 1 "$CCMAIL_TS_IP" >/dev/null 2>&1; then pass tailscale_peer "ryh-ccmail-01 ($CCMAIL_TS_IP) erreichbar"
    else wrn tailscale_peer "ryh-ccmail-01 ($CCMAIL_TS_IP) per tailscale ping nicht erreichbar (ACL?)"; fi
  fi
else fail tailscale "Tailscale nicht angemeldet – Admin/API/SSH laufen nur darüber (Freigabe der Anmeldung: Lars)"; fi

# ---- Ports frei / fremde Dienste
BUSY=$(ss -Hltnp 2>/dev/null | awk '{print $4" "$6}' | grep -E ':(25|465|587|993|143|110|995|4190|80|443) ' | grep -v docker-proxy || true)
if [ -z "$BUSY" ] || [ -n "$(docker ps -q --filter name=postfix-mailcow 2>/dev/null || true)" ]; then pass ports "Mail-/Web-Ports frei oder von Mailcow belegt"
else fail ports "belegt durch anderen Dienst: $(tr '\n' ';' <<<"$BUSY")"; fi
if [ -f "$MAILCOW_DIR/mailcow.conf" ]; then
  have=$(envfile_get MAILCOW_HOSTNAME "$MAILCOW_DIR/mailcow.conf")
  [ "$have" = "$MAIL_HOSTNAME" ] && pass mailcow_dir "bestehende Installation für $have" || fail mailcow_dir "$MAILCOW_DIR gehört zu '$have' – Abbruch (fremder Mailcow?)"
fi

echo "== Ergebnis: $FAILS FAIL, $WARNS WARN"
[ "$FAILS" = 0 ]
