#!/usr/bin/env bash
# VAPID-Schlüsselpaar für Browser-Push erzeugen und in /opt/ryh-ccmail/.env eintragen (einmalig; Werte werden nie ausgegeben).
# Danach: docker compose … up -d api worker. Ein neues Paar macht alle bestehenden Browser-Anmeldungen ungültig.
set -euo pipefail
ENV=/opt/ryh-ccmail/.env
if grep -q '^CCM_VAPID_PRIVATE_KEY=.' "$ENV"; then echo "VAPID-Schlüssel bereits vorhanden – nichts geändert."; exit 0; fi
OUT=$(docker exec ryh-ccmail-worker-1 python -c 'from ccm import webpush; p,k=webpush.generate_keys(); print(p); print(k)')
PUB=$(sed -n 1p <<<"$OUT"); PRIV=$(sed -n 2p <<<"$OUT")
[[ "$PUB" =~ ^[A-Za-z0-9_-]{80,90}$ && "$PRIV" =~ ^[A-Za-z0-9_-]{40,45}$ ]] || { echo "Erzeugung fehlgeschlagen"; exit 1; }
sed -i '/^CCM_VAPID_PUBLIC_KEY=/d;/^CCM_VAPID_PRIVATE_KEY=/d;/^CCM_PUSH_SENDING=/d' "$ENV"
umask 077
printf 'CCM_VAPID_PUBLIC_KEY=%s\nCCM_VAPID_PRIVATE_KEY=%s\nCCM_PUSH_SENDING=1\n' "$PUB" "$PRIV" >> "$ENV"
unset OUT PRIV
echo "VAPID-Schlüssel gesetzt (öffentlicher Schlüssel: ${PUB:0:12}…)."
