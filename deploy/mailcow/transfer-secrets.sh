#!/bin/bash
# RyhCC Mail – Geheimnisse des neuen Mailservers verdeckt nach ryh-ccmail-01 übernehmen (läuft auf ryh-ccmail-01, root).
#
#   MAILOPS_HOST=<tailscale-name-des-mailservers> bash transfer-secrets.sh            zeigt nur an (DRY_RUN=1)
#   MAILOPS_HOST=<…> DRY_RUN=0 bash transfer-secrets.sh                                überträgt
#
# Holt je Name die Datei /opt/ryhcc-mailops/transfer/<NAME> per SSH (Tailscale, root) und gibt sie über stdin an
# deploy/set-secret.sh (VALUE_FILE=/dev/stdin) – der Wert erscheint nie auf dem Bildschirm, in Argumenten oder Logs.
# Nach Erfolg wird die Datei auf dem Mailserver gelöscht. Voraussetzung: docs/patches/mailops-set-secret.patch eingespielt.
#   MAILCOW_API_KEY          → Abgleich-Worker/API (Mailcow-REST-API)
#   CCM_IMAP_MASTER_USER/PASS → Dovecot-Master-Benutzer für das Webmail-Gateway (nächster Strang)
#   MAILOPS_RESTIC_PASSWORD  → Schlüssel der externen Mailserver-Sicherung (Wiederherstellung, falls der Mailserver verloren ist)
set -euo pipefail
DRY_RUN=${DRY_RUN:-1}
H=${MAILOPS_HOST:?MAILOPS_HOST (Tailscale-Name des Mailservers) fehlt}
[[ "$H" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "MAILOPS_HOST ungültig"; exit 1; }
SET=/opt/ryh-ccmail/repo/deploy/set-secret.sh
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "root@$H")
for N in MAILCOW_API_KEY CCM_IMAP_MASTER_USER CCM_IMAP_MASTER_PASS MAILOPS_RESTIC_PASSWORD; do
  if [ "$DRY_RUN" != 0 ]; then echo "+ $N: $H:/opt/ryhcc-mailops/transfer/$N → set-secret.sh $N"; continue; fi
  if ! "${SSH[@]}" "test -s /opt/ryhcc-mailops/transfer/$N"; then echo "$N: nicht bereitgelegt (schon übertragen?) – übersprungen"; continue; fi
  "${SSH[@]}" "cat /opt/ryhcc-mailops/transfer/$N" | VALUE_FILE=/dev/stdin bash "$SET" "$N" >/dev/null
  grep -q "^$N=." /opt/ryh-ccmail/.env || { echo "$N: Setzen fehlgeschlagen"; exit 1; }
  "${SSH[@]}" "rm -f /opt/ryhcc-mailops/transfer/$N"
  echo "$N übertragen"
done
if [ "$DRY_RUN" = 0 ]; then "${SSH[@]}" "date +%s > /var/lib/ryhcc-mailops/transfer.done"; fi
cat <<TXT
Nicht geheim, in /opt/ryh-ccmail/.env von Hand eintragen (Werte aus dns-records.sh):
  MAILOPS_HOST=$H
  MAILOPS_TS_IP=<Tailscale-IPv4 des Mailservers>      (compose extra_hosts, docs/patches/mailops-compose.patch)
  MAILCOW_API_URL=https://<CCM_MAIL_HOST>           (über extra_hosts auf die Tailscale-IP; Zertifikat passt)
  CCM_MAIL_HOST, CCM_MAIL_SPF_INCLUDE, CCM_DMARC_RUA, CCM_TLSRPT_RUA
Dann: docker compose … up -d api worker
TXT
