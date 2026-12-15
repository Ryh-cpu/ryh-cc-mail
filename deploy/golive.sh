#!/bin/bash
# Inbetriebnahme in einem Schritt: übernimmt alles, was auf der Eingabeseite (deploy/drop/open.sh) eingegeben wurde.
# Wiederholbar; fehlende Werte werden übersprungen. Zeigt nie Geheimnisse an. Schaltet den Versand NICHT frei.
#   bash golive.sh [org_id=sheslays]
set -euo pipefail
ORG=${1:-sheslays}
O=/opt/ryh-ccmail/drop/out; R=/opt/ryh-ccmail/repo; D=$R/deploy
C="docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f $D/compose.yml"
RESTART=0
q() { $C exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -d ccm -tA -q "$@"; }

echo "== 1. Resend"
if ls $O/resend_* >/dev/null 2>&1; then bash $D/drop/apply.sh "$ORG"; RESTART=1; else echo "keine neuen Resend-Werte"; fi

echo "== 2. Anmeldung (eigene Instanz auth.ccmail.beryh.com, docs/ANMELDUNG.md)"
# Ryh Identity ist keine Voraussetzung mehr (Entscheidung 15.12.2026). Einrichtung: deploy/auth/setup.sh init|configure|enable.
bash $D/auth/setup.sh status || true
[ -n "$(grep '^CCM_SYSTEM_RESEND_KEY=.' /opt/ryh-ccmail/.env || true)" ] && [ -s /opt/ryh-ccmail/auth/bootstrap.pat ] \
  && echo "Hinweis: nach neuem System-Schlüssel einmal 'bash $D/auth/setup.sh configure' ausführen (SMTP der Anmeldung)"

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
