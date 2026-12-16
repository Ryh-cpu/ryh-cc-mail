#!/bin/bash
# Eigene Anmeldung RyhCC Mail (Zitadel auth.ccmail.beryh.com) einrichten und betreiben. Wiederholbar. docs/ANMELDUNG.md
#
#   bash setup.sh init                 Schlüssel in .env ergänzen, Datenbank/Benutzer anlegen (einmaliger Init-Container),
#                                      Zitadel starten (nur intern erreichbar), Erstinstanz mit Notfallkonto und Einrichtungs-Token
#   bash setup.sh configure            Richtlinien (keine Registrierung, MFA-Pflicht, Sperre), Marke, Texte, SMTP der
#                                      System-Domain, OIDC-App, Dienstkonto für Einladungen; Werte nach .env (nie ausgegeben)
#   bash setup.sh enable               Erst wenn DNS auf diesen Server zeigt: Caddy-Seite auth.ccmail.beryh.com, Prüfung der
#                                      OIDC-Discovery, API/Worker neu starten (ab dann Anmeldung über die eigene Instanz)
#   bash setup.sh operator <email> "<Name>" [de|en|vi] [heimat_org]
#                                      Betreiberkonto anlegen (Einrichtungs-Mail mit Code) und als operator_admin eintragen
#   bash setup.sh status               Zustand (ohne Geheimnisse)
#
# Geheimnisse nur in /opt/ryh-ccmail/.env (0600) und /opt/ryh-ccmail/auth (0700, Einrichtungs-Token läuft am 15.01.2027 ab).
set -euo pipefail
R=/opt/ryh-ccmail/repo; E=/opt/ryh-ccmail/.env; A=/opt/ryh-ccmail/auth; S=/opt/ryh-ccmail/caddy-sites
C="docker compose -p ryh-ccmail --env-file $E -f $R/deploy/compose.yml"
NET=ryh-ccmail_default
PY_IMAGE=python:3.12-slim
envget() { grep -E "^$1=" "$E" | tail -n 1 | cut -d= -f2- || true; }
envset() {   # envset NAME VALUE – ersetzt oder ergänzt, Wert nie ausgeben
  local tmp; tmp=$(mktemp "$E.XXXX"); chmod 600 "$tmp"
  grep -vE "^$1=" "$E" > "$tmp" || true; printf '%s=%s\n' "$1" "$2" >> "$tmp"; mv "$tmp" "$E"
}
AUTH_HOST=$(envget CCM_AUTH_HOST); AUTH_HOST=${AUTH_HOST:-auth.ccmail.beryh.com}
PUB_HOST=$(envget CCM_PUBLIC_HOST); PUB_HOST=${PUB_HOST:-ccmail.beryh.com}

wait_ready() {
  for _ in $(seq 1 90); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' ryh-ccmail-zitadel-1 2>/dev/null)" = healthy ] && return 0; sleep 2
  done
  echo "FEHLER: Zitadel nicht bereit (docker logs ryh-ccmail-zitadel-1)"; exit 1
}

bootstrap() {   # bootstrap <args…> – im internen Netz, ohne Internet-Umweg
  docker run --rm --network "$NET" -v "$R/deploy/auth:/auth:ro" -v "$A:/out" \
    -e AUTH_HOST="$AUTH_HOST" -e PUBLIC_HOST="$PUB_HOST" -e OUT_DIR=/out \
    -e SMTP_PASS -e SMTP_FROM -e BRAND_PRIMARY -e BRAND_LOGO -e BRAND_LOGO_DARK -e BRAND_ICON -e TOS_URL -e PRIVACY_URL -e SUPPORT_EMAIL -e HAVE_PAT \
    "$PY_IMAGE" python /auth/bootstrap.py "$@"
}

case "${1:-}" in
  init)
    bash "$R/deploy/gen-env.sh" >/dev/null
    install -d -m 700 -o 1000 -g 1000 "$A"; install -d -m 755 "$S"
    $C up -d postgres
    for _ in $(seq 1 30); do $C exec -T postgres pg_isready -U postgres >/dev/null 2>&1 && break; sleep 2; done
    if ! $C exec -T postgres psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='zitadel'" | grep -q 1; then
      echo "Datenbank und Benutzer anlegen (einmalig)"
      $C --profile auth-init run --rm zitadel-init
    fi
    $C --profile auth up -d zitadel
    wait_ready
    envset CCM_AUTH_ENABLED 1
    [ -s "$A/bootstrap.pat" ] && echo "OK: Zitadel läuft intern; Einrichtungs-Token vorhanden. Weiter: setup.sh configure" \
      || { echo "FEHLER: kein Einrichtungs-Token ($A/bootstrap.pat) – Erstinstanz nicht angelegt?"; exit 1; }
    ;;
  configure)
    [ -s "$A/bootstrap.pat" ] || { echo "erst: setup.sh init"; exit 1; }
    wait_ready
    export SMTP_PASS; SMTP_PASS=$(envget CCM_SYSTEM_RESEND_KEY)
    export SMTP_FROM=noreply@system.ccmail.beryh.com
    export BRAND_PRIMARY; BRAND_PRIMARY=$(envget CCM_BRAND_PRIMARY); BRAND_PRIMARY=${BRAND_PRIMARY:-#6355B9}
    export BRAND_LOGO=""
    if [ -f "$A/brand/logo.png" ]; then BRAND_LOGO=/out/brand/logo.png; elif [ -f "$A/brand/logo.svg" ]; then BRAND_LOGO=/out/brand/logo.svg; fi
    export BRAND_LOGO_DARK=""; [ -f "$A/brand/logo-dark.svg" ] && BRAND_LOGO_DARK=/out/brand/logo-dark.svg
    export BRAND_ICON=""; [ -f "$A/brand/icon.png" ] && BRAND_ICON=/out/brand/icon.png
    export TOS_URL; TOS_URL=$(envget CCM_AUTH_TOS_URL); export PRIVACY_URL; PRIVACY_URL=$(envget CCM_AUTH_PRIVACY_URL)
    export SUPPORT_EMAIL; SUPPORT_EMAIL=$(envget CCM_AUTH_SUPPORT_EMAIL)
    export HAVE_PAT; HAVE_PAT=$([ -n "$(envget CCM_ZITADEL_PAT)" ] && echo 1 || echo 0)
    bootstrap configure > /dev/null
    # Ergebnisse in .env übernehmen, Geheimnis-Dateien danach entfernen
    ORG=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["org_id"])' "$A/result.json")
    envset CCM_OIDC_ISSUER "https://$AUTH_HOST"
    envset CCM_ZITADEL_API "http://zitadel:8080"
    envset CCM_ZITADEL_ORG_ID "$ORG"
    envset CCM_IDENTITY_ACCOUNT_URL "https://$AUTH_HOST/ui/console/users/me"
    envset CCM_REQUIRE_MFA 1
    if [ -s "$A/oidc.json" ]; then
      envset CCM_OIDC_CLIENT_ID "$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["client_id"])' "$A/oidc.json")"
      envset CCM_OIDC_CLIENT_SECRET "$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["client_secret"])' "$A/oidc.json")"
      shred -u "$A/oidc.json"
    fi
    if [ -s "$A/provisioner.pat" ]; then envset CCM_ZITADEL_PAT "$(cat "$A/provisioner.pat")"; shred -u "$A/provisioner.pat"; fi
    python3 - "$A/result.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
print(f"OK: Organisation {r['org_id']}, App neu={r['app']['created']}, Dienstkonto neu={r['provisioner']['created']}, SMTP={r['smtp']}")
for w in r.get("warnings", []):
    print("HINWEIS:", w)
PY
    echo "Weiter (nach DNS): setup.sh enable"
    ;;
  enable)
    [ -n "$(envget CCM_OIDC_CLIENT_ID)" ] || { echo "erst: setup.sh configure"; exit 1; }
    IP4=$(getent ahostsv4 "$AUTH_HOST" | awk 'NR==1{print $1}' || true)
    [ -n "$IP4" ] || { echo "FEHLER: $AUTH_HOST hat noch keinen DNS-Eintrag (INBETRIEBNAHME A0)"; exit 1; }
    install -m 644 "$R/deploy/caddy/auth.caddy" "$S/auth.caddy"
    $C up -d --force-recreate caddy
    OK=0
    for _ in $(seq 1 60); do
      ISS=$(curl -fsS "https://$AUTH_HOST/.well-known/openid-configuration" 2>/dev/null \
            | python3 -c 'import json,sys;print(json.load(sys.stdin)["issuer"])' 2>/dev/null || true)
      [ "$ISS" = "https://$AUTH_HOST" ] && { OK=1; break; }; sleep 5
    done
    [ $OK = 1 ] || { echo "FEHLER: https://$AUTH_HOST liefert keine passende OIDC-Discovery (Zertifikat/DNS?)"; exit 1; }
    $C up -d api worker
    echo "OK: Anmeldung über https://$AUTH_HOST aktiv (Issuer geprüft). Öffentliche Registrierung: aus. MFA: Pflicht."
    ;;
  operator)
    # Ohne Mitgliedschaft keine Anmeldung: Heimat ist die interne Betreiber-Organisation (Versand gesperrt, keine Kundendaten)
    EMAIL=${2:?email}; NAME=${3:?Name}; LNG=${4:-de}; HOME_ORG=${5:-keyperion-ops}
    [ -s "$A/bootstrap.pat" ] || { echo "erst: setup.sh init"; exit 1; }
    OUT=$(bootstrap user "$EMAIL" "$LNG")
    UID_=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["user_id"])' "$OUT")
    echo "Konto: $UID_ ($(python3 -c 'import json,sys;print("neu – Einrichtungs-Mail mit Code versendet" if json.loads(sys.argv[1])["created"] else "bestand bereits")' "$OUT"))"
    $C exec -T postgres psql -v ON_ERROR_STOP=1 -q -U postgres -d ccm -v org="$HOME_ORG" <<'SQL'
INSERT INTO ccm.orgs(org_id, name, display_name, status, sending_mode, default_locale)
SELECT :'org', 'Keyperion Betrieb', 'Keyperion Betrieb (intern)', 'active', 'locked', 'en' WHERE :'org' = 'keyperion-ops'
ON CONFLICT (org_id) DO NOTHING;
INSERT INTO ccm.org_limits(org_id, warmup_stage) SELECT :'org', 1 WHERE EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = :'org')
ON CONFLICT (org_id) DO NOTHING;
SQL
    # Bestätigung von operator.sh: der Aufruf dieses Befehls ist die bewusste Entscheidung
    echo OPERATOR | bash "$R/deploy/ops/operator.sh" add "$UID_" "$NAME" operator_admin "$HOME_ORG"
    bash "$R/deploy/ops/operator.sh" list | grep -q "$UID_" || { echo "FEHLER: Betreiber nicht eingetragen"; exit 1; }
    ;;
  status)
    echo "Host: $AUTH_HOST  Issuer: $(envget CCM_OIDC_ISSUER)"
    echo "Zitadel: $(docker inspect -f '{{.Config.Image}} {{.State.Health.Status}}' ryh-ccmail-zitadel-1 2>/dev/null || echo 'nicht gestartet')"
    for k in ZITADEL_MASTERKEY ZITADEL_DB_PASS ZITADEL_ADMIN_PASS CCM_OIDC_CLIENT_ID CCM_OIDC_CLIENT_SECRET CCM_ZITADEL_PAT \
             CCM_ZITADEL_ORG_ID CCM_SYSTEM_RESEND_KEY CCM_REQUIRE_MFA CCM_AUTH_ENABLED; do
      printf '  %-24s %s\n' "$k" "$([ -n "$(envget "$k")" ] && echo gesetzt || echo fehlt)"
    done
    echo "Caddy-Seite: $([ -f "$S/auth.caddy" ] && echo aktiv || echo 'noch nicht (setup.sh enable)')"
    echo "Organisationen mit alter Ryh-Identity-Bindung (identity_org_id, blockiert Einladungen): $($C exec -T postgres psql -U postgres -d ccm -tAc "SELECT count(*) FROM ccm.orgs WHERE identity_org_id IS NOT NULL" 2>/dev/null || echo ?)"
    echo "DNS: $(getent ahosts "$AUTH_HOST" | awk '{print $1}' | sort -u | tr '\n' ' ' || true)"
    ;;
  *) sed -n 2,14p "$0"; exit 2 ;;
esac
