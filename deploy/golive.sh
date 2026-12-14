#!/bin/bash
# Inbetriebnahme in einem Schritt: übernimmt alles, was auf der Eingabeseite (deploy/drop/open.sh) eingegeben wurde.
# Wiederholbar; fehlende Werte werden übersprungen. Zeigt nie Geheimnisse an. Schaltet den Versand NICHT frei.
#   bash golive.sh [org_id=sheslays] [Zitadel-Organisationsname=SheSlays]
set -euo pipefail
ORG=${1:-sheslays}; ZORG=${2:-SheSlays}
O=/opt/ryh-ccmail/drop/out; R=/opt/ryh-ccmail/repo; D=$R/deploy
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f $D/compose.yml"
RESTART=0
q() { $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -tA -q "$@"; }

echo "== 1. Resend"
if ls $O/resend_* >/dev/null 2>&1; then bash $D/drop/apply.sh "$ORG"; RESTART=1; else echo "keine neuen Resend-Werte"; fi

echo "== 2. Ryh Identity"
if [ -f $O/zitadel_pat ]; then
  W=$(mktemp -d /root/zitadel.XXXXXX); chmod 700 "$W"
  export ZITADEL_PAT_FILE=$O/zitadel_pat ZITADEL_BASE=https://identity.beryh.com ZITADEL_SECRET_OUT=$W/oidc ZITADEL_RESULT_OUT=$W/result.json
  python3 $D/identity/setup-zitadel.py --customer-org "$ZORG" | tee "$W/preview.txt"
  if grep -q "^Organisation $ZORG: vorhanden" "$W/preview.txt"; then
    echo "ABBRUCH Identity: Organisation $ZORG existiert bereits in Ryh Identity – Login-Richtlinie würde dort verschärft."
    echo "Bitte prüfen (wer ist Mitglied?) und dann bewusst: python3 $D/identity/setup-zitadel.py --apply --customer-org $ZORG"
  else
    python3 $D/identity/setup-zitadel.py --apply --new-secret --customer-org "$ZORG"
    if [ -f "$W/oidc" ]; then
      grep '^CCM_OIDC_CLIENT_ID=' "$W/oidc" | cut -d= -f2- > "$W/id"; grep '^CCM_OIDC_CLIENT_SECRET=' "$W/oidc" | cut -d= -f2- > "$W/sec"
      VALUE_FILE=$W/id bash $D/set-secret.sh CCM_OIDC_CLIENT_ID >/dev/null
      VALUE_FILE=$W/sec bash $D/set-secret.sh CCM_OIDC_CLIENT_SECRET >/dev/null
      echo "OIDC-Client in .env gesetzt"; RESTART=1
    fi
    IDORG=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['orgs'].get(sys.argv[2]) or '')" "$W/result.json" "$ZORG")
    if [ -n "$IDORG" ]; then
      q -v org="$ORG" -v idorg="$IDORG" <<'SQL'
UPDATE ccm.orgs SET identity_org_id = :'idorg' WHERE org_id = :'org' AND identity_org_id IS DISTINCT FROM :'idorg';
SQL
      echo "identity_org_id für $ORG gesetzt"
    fi
    shred -u $O/zitadel_pat; echo "Admin-Token gelöscht (nach Gebrauch)"
  fi
  find "$W" -type f -exec shred -u {} \; ; rmdir "$W"
else
  echo "kein Admin-Token eingegeben – übersprungen"
fi

if [ $RESTART = 1 ]; then echo "== 3. Neustart API/Worker"; $C up -d --force-recreate api worker 2>&1 | tail -1; sleep 8; fi

echo "== Status"
for k in CCM_OIDC_CLIENT_ID CCM_OIDC_CLIENT_SECRET RESEND_WEBHOOK_SECRET RESEND_RECEIVING_KEY; do
  if grep -q "^$k=." /opt/ryh-ccmail/.env; then echo "$k: gesetzt"; else echo "$k: FEHLT"; fi
done
q -v org="$ORG" <<'SQL'
SELECT 'Mandant ' || o.org_id || ': Modus ' || o.sending_mode || ', Identity ' || coalesce(o.identity_org_id, 'FEHLT')
       || ', Absenderschlüssel ' || CASE WHEN EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.org_id = o.org_id AND s.api_key_enc IS NOT NULL) THEN 'gesetzt' ELSE 'FEHLT' END
       || ', Testempfänger ' || (SELECT count(*) FROM ccm.test_recipients t WHERE t.org_id = o.org_id)
  FROM ccm.orgs o WHERE o.org_id = :'org';
SQL
curl -s -o /dev/null -w "Anmeldung /auth/login: HTTP %{http_code} (302 = bereit, 503 = OIDC fehlt)\n" https://ccmail.beryh.com/auth/login
echo "Nächster Schritt (bewusst manuell): Testempfänger + interner Testbetrieb:"
echo "  bash $D/ops/set-mode.sh $ORG test-add <adresse>   und   bash $D/ops/set-mode.sh $ORG internal_only"
