#!/bin/bash
# Erzeugt /opt/ryh-ccmail/.env (chmod 600) mit Zufallswerten. Ergänzt nur fehlende Einträge, überschreibt nie.
# Resend- und OIDC-Werte setzt set-secret.sh (Eingabe verdeckt im Terminal, nie im Chat).
set -euo pipefail
F=/opt/ryh-ccmail/.env
umask 077; mkdir -p /opt/ryh-ccmail; touch "$F"; chmod 600 "$F"
add() { grep -q "^$1=" "$F" || echo "$1=$2" >> "$F"; }
rnd() { openssl rand -base64 36 | tr -d '/+=' | cut -c1-40; }
add POSTGRES_SUPER_PASS "$(rnd)"
add CCM_APP_DB_PASS "$(rnd)"
add CCM_WORKER_DB_PASS "$(rnd)"
add CCM_SECRET_KEY "$(openssl rand -base64 32)"
add CCM_UNSUB_KEY "$(openssl rand -hex 32)"
add CCM_TRACK_KEY "$(openssl rand -hex 32)"
add CCM_CONTRACT_TOKEN "$(openssl rand -hex 16)"
add CCM_MIGRATION_KEY "$(openssl rand -base64 32)"   # Migrationscenter: Quell-Zugangsdaten (AES-256-GCM)
add CCM_PUBLIC_HOST "ccmail.beryh.com"
# Eigene Anmeldung (Zitadel-Instanz, docs/ANMELDUNG.md). CCM_OIDC_ISSUER/CLIENT_* setzt deploy/auth/setup.sh.
add CCM_AUTH_HOST "auth.ccmail.beryh.com"
add ZITADEL_MASTERKEY "$(openssl rand -hex 16)"                 # genau 32 Zeichen; zusätzlich offline sichern (INBETRIEBNAHME A0)
add ZITADEL_DB_PASS "$(rnd)"
add ZITADEL_ADMIN_PASS "Aa1!$(rnd)"                              # Notfallkonto ccm-admin; Wechsel beim ersten Anmelden
echo "OK: $F (nur Namen): $(cut -d= -f1 "$F" | tr '\n' ' ')"
