#!/bin/bash
# Öffnet die einmalige Eingabeseite für 30 Minuten und gibt den Link aus (nur der Link ist eine Fähigkeit zum EINGEBEN,
# nicht zum Lesen). Gespeicherte Werte: /opt/ryh-ccmail/drop/out/<feld> (0600, nur root).
set -euo pipefail
D=/opt/ryh-ccmail/drop; umask 077; mkdir -p "$D/out"; chmod 700 "$D" "$D/out"
TOK=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=' | cut -c1-43)
HASH=$(printf %s "$TOK" | sha256sum | cut -d' ' -f1)
docker rm -f ccm-drop >/dev/null 2>&1 || true
docker run -d --name ccm-drop --network ryh-ccmail_default --read-only --user 0 --cap-drop ALL \
  -e DROP_TOKEN_HASH="$HASH" -e DROP_TTL="${DROP_TTL:-1800}" \
  -v /opt/ryh-ccmail/repo/deploy/drop/drop.py:/drop.py:ro -v "$D/out":/out \
  python:3.12-slim python /drop.py >/dev/null
echo "https://ccmail.beryh.com/drop/$TOK"
