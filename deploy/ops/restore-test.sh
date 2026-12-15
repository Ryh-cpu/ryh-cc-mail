#!/bin/bash
# Wiederherstellungstest RyhCC Mail in einer isolierten Wegwerf-Umgebung (eigenes Compose-Projekt ccm-restore-test-<zeit>,
# internes Docker-Netz ohne Internet, keine veröffentlichten Ports, kein Caddy). Ändert nichts am Betrieb.
#   bash restore-test.sh [db|app|all]          (Standard all; cron wöchentlich über deploy/restore-test.sh)
# Umgebung: SOURCE=plain|restic (Standard: restic, wenn das lokale verschlüsselte Repository existiert, sonst plain),
#   BACKUP_DIR (/opt/ryh-ccmail/backup), BACKUP_KEY_FILE (/opt/ryh-ccmail/backup.key), WORK (/root/restore-test),
#   IMAGE (ryh-ccmail/core:local), REPORT=1 (Ergebnis an Betreiber-API/Statusdatei; 0 = nur $WORK/results).
#
# db : neueste Sicherung (Prüfsumme!) wie restore.sh einspielen (initdb.sh legt Rollen an, DB neu, pg_restore --exit-on-error),
#      dann prüfen: Tabellen/Funktionen/RLS, Migrationsstand gegen core/sql, Zeilen gesamt, ungültige Constraints,
#      Audit-Hash-Kette vollständig nachrechnen, Stichproben (Fremdschlüssel, Funktionsaufruf, RLS als ccm_app = 0 Zeilen).
# app: zusätzlich API und Worker aus dem Image mit Wegwerf-Schlüsseln starten; intern prüfen: /healthz 200, /api/me 401,
#      /api/admin/me 404, /api/public/status 200 (falls vorhanden), Worker-Lebenszeichen in der DB.
# Gemessen: Dauer je Schritt, RTO (Start bis geprüft), Alter der Sicherung (RPO zum Testzeitpunkt), Abstand der letzten
# Sicherungen. Ausgabe nur Zahlen und Status – nie Inhalte. Aufräumen immer (trap): compose down -v, Arbeitsverzeichnis.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=opslib.sh
. "$HERE/opslib.sh"
MODE=${1:-all}
case "$MODE" in db|app|all) ;; *) echo "Modus: db|app|all"; exit 2 ;; esac
BACKUP_DIR=${BACKUP_DIR:-/opt/ryh-ccmail/backup}
KEY=${BACKUP_KEY_FILE:-/opt/ryh-ccmail/backup.key}
WORK=${WORK:-/root/restore-test}
IMAGE=${IMAGE:-ryh-ccmail/core:local}
REPORT=${REPORT:-1}
REPO_ROOT=$(cd "$HERE/../.." && pwd)
if [ -z "${SOURCE:-}" ]; then
  if [ -f "$BACKUP_DIR/restic/config" ] && [ -s "$KEY" ]; then SOURCE=restic; else SOURCE=plain; fi
fi

if deploy_running; then echo "übersprungen: Deploy/Wiederherstellung läuft"; exit 0; fi
TS=$(date -u +%Y%m%dT%H%M%SZ)
P=ccm-restore-test-$(tr 'TZ' 'tz' <<<"$TS")
WD=$WORK/$TS
umask 077; install -d -m 700 "$WORK" "$WORK/results" "$WD"
DC="docker compose -p $P --env-file $WD/env -f $WD/compose.yml"
cleanup() {
  [ -f "$WD/compose.yml" ] && $DC --profile app down -v --remove-orphans >/dev/null 2>&1 || true
  # Sicherheitsnetz: nichts dieses Projekts darf übrig bleiben (Container, anonyme Volumes, Netz)
  docker ps -aq --filter "label=com.docker.compose.project=$P" | xargs -r docker rm -fv >/dev/null 2>&1 || true
  docker volume ls -q --filter "label=com.docker.compose.project=$P" | xargs -r docker volume rm >/dev/null 2>&1 || true
  docker network rm "${P}_iso" >/dev/null 2>&1 || true
  rm -rf "$WD"
}
trap cleanup EXIT
T0=$(date +%s.%N)
declare -A STEP
mark() { STEP[$1]=$(python3 -c "import sys;print(round(float(sys.argv[2])-float(sys.argv[1]),1))" "$T0" "$(date +%s.%N)"); }
FAIL=""
fail() { FAIL=$1; echo "FEHLER: $1"; finish; exit 1; }

# ---------------------------------------------------------------- Quelle
if [ "$SOURCE" = restic ]; then
  install -d -m 700 "$WD/src"
  docker run --rm -v "$BACKUP_DIR/restic:/repo:ro" -v "$KEY:/run/key:ro" -v "$WD/src:/out" -e RESTIC_PASSWORD_FILE=/run/key \
    "$RESTIC_IMAGE" -r /repo --no-lock --no-cache restore latest --host ccm --tag ccm --include /db --target /out >/dev/null \
    || { FAIL=restic_restore_failed; }
  F=$(find "$WD/src" -name ccm.dump -type f | head -n 1)
  ZF=$(find "$WD/src" -name zitadel.dump -type f | head -n 1)
  SUMF=$(find "$WD/src" -name ccm.dump.sha256 -type f | head -n 1)
  NAME=$(sed -n 2p "$SUMF" 2>/dev/null || true); WANT=$(head -n 1 "$SUMF" 2>/dev/null | cut -d' ' -f1 || true)
else
  F=$(find "$BACKUP_DIR" -maxdepth 1 -name 'ccm-*.dump' -type f -printf '%T@ %p\n' | sort -nr | head -n 1 | cut -d' ' -f2-)
  NAME=$(basename "${F:-none}"); WANT=$(cat "$F.sha256" 2>/dev/null || true)
  ZF=$(find "$BACKUP_DIR" -maxdepth 1 -name 'zitadel-*.dump' -type f -printf '%T@ %p\n' | sort -nr | head -n 1 | cut -d' ' -f2-)
fi
mark source
finish() {   # Ergebnis schreiben (auch bei Fehler)
  local tot; tot=$(python3 -c "import sys;print(round(float(sys.argv[2])-float(sys.argv[1]),1))" "$T0" "$(date +%s.%N)")
  local steps=""; for k in "${!STEP[@]}"; do steps+="$k=${STEP[$k]},"; done
  J=$(python3 - "$MODE" "$SOURCE" "${NAME:-}" "$TS" "$tot" "$steps" "${FAIL:-}" "${CHECKS:-}" "${INTERVALS:-}" "${SIZE:-0}" <<'PY'
import json, sys, datetime as dt, re
mode, source, name, ts, total, steps, fail, checks, intervals, size = sys.argv[1:]
now = dt.datetime.strptime(ts, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
m = re.search(r"(\d{8}T\d{6}Z)", name or "")
taken = dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc) if m else None
st = {k: float(v) for k, v in (x.split("=") for x in steps.split(",") if x)}
ck = {}
for x in checks.split(";"):
    if "=" in x:
        k, v = x.split("=", 1)
        ck[k] = int(v) if re.fullmatch(r"-?\d+", v) else (v == "true" if v in ("true", "false") else v)
iv = [int(x) for x in intervals.split(",") if x]
out = {"mode": mode, "source": source, "backup_file": name or None, "tested_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
       "backup_taken_at": taken.strftime("%Y-%m-%dT%H:%M:%SZ") if taken else None,
       "backup_age_s": int((now - taken).total_seconds()) if taken else None, "backup_size_bytes": int(size or 0),
       "rto_s": float(total), "steps_s": st, "checks": ck, "ok": not fail, "error": fail or None,
       "interval_last_s": iv[0] if iv else None, "interval_median_s": sorted(iv)[len(iv) // 2] if iv else None,
       "interval_configured_s": 86400}
print(json.dumps(out, separators=(",", ":")))
PY
)
  printf '%s\n' "$J" > "$WORK/results/restore-test-$TS-$MODE.json"
  if [ "$REPORT" = 1 ]; then
    state_write "restore-test.last.json" "$J"
    ops_report ops_restore_report "$J"
    [ -z "$FAIL" ] || ops_event backup "restore_test_failed:$MODE" error
  fi
  echo "$J"
}
[ -z "$FAIL" ] || fail "$FAIL"
[ -n "${F:-}" ] && [ -f "$F" ] || fail no_backup
SIZE=$(stat -c %s "$F")
[ -n "$WANT" ] && [ "$(sha256sum "$F" | cut -d' ' -f1)" = "$WANT" ] || fail checksum_mismatch
# Abstände der letzten täglichen Sicherungen (Sekunden, neueste zuerst) aus den Dateinamen
INTERVALS=$(find "$BACKUP_DIR" -maxdepth 1 -name 'ccm-daily-*.dump' -printf '%f\n' | sort -r | head -n 15 | python3 -c '
import sys, re, datetime as dt
t = [dt.datetime.strptime(re.search(r"(\d{8}T\d{6}Z)", l).group(1), "%Y%m%dT%H%M%SZ") for l in sys.stdin if re.search(r"\d{8}T\d{6}Z", l)]
print(",".join(str(int((a - b).total_seconds())) for a, b in zip(t, t[1:])))')
# Platz: Arbeitsverzeichnis und Docker-Daten brauchen ein Vielfaches der Sicherung
for d in "$WORK" /var/lib/docker; do
  free=$(df -PB1 "$d" | awk 'NR==2 {print $4}')
  [ "$free" -gt $(( SIZE * 20 + 2147483648 )) ] || fail "disk_low"
done

# ---------------------------------------------------------------- Wegwerf-Umgebung
gen() { openssl rand -hex 24; }
printf 'RT_SUPER=%s\nRT_APP=%s\nRT_WRK=%s\nRT_IMAGE=%s\nRT_PG=%s\nRT_INITDB=%s\nRT_SECRET=%s\nRT_UNSUB=%s\n' \
  "$(gen)" "$(gen)" "$(gen)" "$IMAGE" "$PG_IMAGE" "$REPO_ROOT/deploy/postgres/initdb.sh" "$(openssl rand -base64 32)" "$(gen)" > "$WD/env"
cat > "$WD/compose.yml" <<'YAML'
# Wegwerf-Projekt für den Wiederherstellungstest: internes Netz (kein Internet), keine Ports, kein Caddy, Wegwerf-Schlüssel.
networks:
  iso: { internal: true }
x-app-env: &appenv
  CCM_PUBLIC_URL: https://restore-test.invalid
  CCM_OIDC_ISSUER: https://identity.invalid
  CCM_OIDC_CLIENT_ID: ""
  CCM_SECRET_KEY: ${RT_SECRET}
  CCM_UNSUB_KEY: ${RT_UNSUB}
  CCM_AI_ENABLED: "0"
services:
  db:
    image: ${RT_PG}
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: ${RT_SUPER}
      POSTGRES_DB: ccm
      CCM_APP_DB_PASS: ${RT_APP}
      CCM_WORKER_DB_PASS: ${RT_WRK}
    volumes: ["${RT_INITDB}:/docker-entrypoint-initdb.d/10-roles.sh:ro"]
    networks: [iso]
    mem_limit: 1g
    cpus: 1.5
    labels: { ccm.restore-test: "1" }
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U postgres -d ccm"], interval: 2s, retries: 60 }
  api:
    image: ${RT_IMAGE}
    profiles: [app]
    environment:
      <<: *appenv
      CCM_DB_DSN: postgresql://ccm_app:${RT_APP}@db:5432/ccm
    networks: [iso]
    mem_limit: 768m
    labels: { ccm.restore-test: "1" }
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3)"]
      interval: 2s
      retries: 60
  worker:
    image: ${RT_IMAGE}
    profiles: [app]
    command: ["python", "-m", "ccm.worker"]
    environment:
      <<: *appenv
      CCM_WORKER_DB_DSN: postgresql://ccm_worker:${RT_WRK}@db:5432/ccm
      CCM_CLAMD_HOST: clamav.invalid
    networks: [iso]
    mem_limit: 512m
    labels: { ccm.restore-test: "1" }
YAML
$DC up -d --quiet-pull db >/dev/null 2>&1 || fail db_start_failed
ok=0; for _ in $(seq 1 90); do
  # initdb startet den Server einmal neu: erst bereit, wenn die Rolle ccm_app existiert
  if [ "$($DC exec -T db psql -X -tA -U postgres -d ccm -c "SELECT 1 FROM pg_roles WHERE rolname='ccm_app'" 2>/dev/null)" = 1 ]; then ok=1; break; fi
  sleep 1
done
[ "$ok" = 1 ] || fail db_not_ready
sleep 2
mark db_ready
q() { $DC exec -T db psql -X -v ON_ERROR_STOP=1 -tA -U postgres -d ccm -c "$1"; }

# ---------------------------------------------------------------- Einspielen (wie deploy/restore.sh)
$DC exec -T db psql -X -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<'SQL' || fail recreate_failed
DROP DATABASE ccm;
CREATE DATABASE ccm OWNER postgres;
REVOKE ALL ON DATABASE ccm FROM PUBLIC;
GRANT CREATE, TEMPORARY ON DATABASE ccm TO ccm_owner;
GRANT CONNECT ON DATABASE ccm TO ccm_app, ccm_worker;
SQL
TOC=$($DC exec -T db pg_restore --list < "$F" | grep -cv '^;' || true)
$DC exec -T db pg_restore -U postgres -d ccm --exit-on-error < "$F" >/dev/null 2>&1 || fail pg_restore_failed
mark restored

# ---------------------------------------------------------------- Prüfungen (nur Zahlen)
TABLES=$(q "SELECT count(*) FROM pg_tables WHERE schemaname='ccm'")
FUNCS=$(q "SELECT count(*) FROM pg_proc WHERE pronamespace='ccm'::regnamespace")
NORLS=$(q "SELECT count(*) FROM pg_class c WHERE c.relnamespace='ccm'::regnamespace AND c.relkind='r' AND NOT (c.relrowsecurity AND c.relforcerowsecurity)")
MIGS=$(q "SELECT count(*) FROM public.ccm_migrations")
LASTMIG=$(q "SELECT max(name) FROM public.ccm_migrations")
REPO_MIGS=$(find "$REPO_ROOT/core/sql" -maxdepth 1 -name '*.sql' -printf '%f\n' | sort)
INDB=$(q "SELECT name FROM public.ccm_migrations ORDER BY 1")
PENDING=$(comm -23 <(printf '%s\n' "$REPO_MIGS") <(printf '%s\n' "$INDB") | grep -c . || true)
UNKNOWN=$(comm -13 <(printf '%s\n' "$REPO_MIGS") <(printf '%s\n' "$INDB") | grep -c . || true)
ROWS=$(q "SELECT coalesce(sum((xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', schemaname, tablename), false, true, '')))[1]::text::bigint), 0) FROM pg_tables WHERE schemaname='ccm'")
ORGS=$(q "SELECT count(*) FROM ccm.orgs")
INVALID=$(q "SELECT count(*) FROM pg_constraint WHERE connamespace='ccm'::regnamespace AND NOT convalidated")
read -r AUD AUD_BADHASH AUD_BADLINK < <(q "
WITH a AS (
  SELECT hash, prev_hash, lag(hash) OVER (ORDER BY id) AS lag_hash,
         public.digest(coalesce(prev_hash, '\x'::bytea) || convert_to(jsonb_build_object('at', at, 'org', org_id, 'user', user_id,
           'actor', actor_label, 'action', action, 'tt', target_type, 'tid', target_id, 'd', details, 'ip', ip_prefix)::text, 'UTF8'),
           'sha256') AS calc
    FROM ccm.audit)
SELECT count(*), count(*) FILTER (WHERE calc <> hash), count(*) FILTER (WHERE prev_hash IS DISTINCT FROM lag_hash) FROM a" | tr '|' ' ')
FK_OK=$(q "SELECT (SELECT count(*) FROM ccm.orgs o JOIN ccm.plans p ON p.plan_id = o.plan_id) = (SELECT count(*) FROM ccm.orgs)")
FN_OK=$(q "SELECT count(*) = count(ccm.org_features(org_id)) FROM ccm.orgs")
APPPW=$(grep '^RT_APP=' "$WD/env" | cut -d= -f2)
RLS_APP=$($DC exec -T -e PGPASSWORD="$APPPW" db psql -X -tA -h 127.0.0.1 -U ccm_app -d ccm -c "SELECT count(*) FROM ccm.contacts" 2>/dev/null || echo err)
mark verified
CHECKS="toc_entries=$TOC;tables=$TABLES;functions=$FUNCS;tables_without_rls=$NORLS;migrations=$MIGS;last_migration=$LASTMIG"
CHECKS+=";migrations_pending_vs_repo=$PENDING;migrations_unknown_to_repo=$UNKNOWN;rows_total=$ROWS;orgs=$ORGS"
CHECKS+=";invalid_constraints=$INVALID;audit_rows=$AUD;audit_bad_hash=$AUD_BADHASH;audit_bad_link=$AUD_BADLINK"
CHECKS+=";sample_fk=$FK_OK;sample_function=$FN_OK;rls_app_rows_without_org=$RLS_APP"
[ "$AUD_BADHASH" = 0 ] && [ "$AUD_BADLINK" = 0 ] || fail audit_chain_broken
[ "$INVALID" = 0 ] && [ "$FK_OK" = t ] && [ "$FN_OK" = t ] && [ "$RLS_APP" = 0 ] \
  || fail consistency_failed

# ---------------------------------------------------------------- Anmeldung (Zitadel-Datenbank, falls gesichert)
# Nur Struktur und Ereignisanzahl; Inhalte bleiben verschlüsselt bzw. ungelesen. Ohne Sicherung: zitadel=absent (kein Fehler).
if [ -n "${ZF:-}" ] && [ -f "$ZF" ]; then
  $DC exec -T db psql -X -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<'SQL' || fail zitadel_recreate_failed
CREATE ROLE zitadel LOGIN;
CREATE DATABASE zitadel OWNER zitadel;
SQL
  $DC exec -T db pg_restore -U postgres -d zitadel --exit-on-error < "$ZF" >/dev/null 2>&1 || fail zitadel_restore_failed
  ZEV=$($DC exec -T db psql -X -tA -U postgres -d zitadel -c "SELECT count(*) FROM eventstore.events2" 2>/dev/null || echo err)
  ZINST=$($DC exec -T db psql -X -tA -U postgres -d zitadel -c "SELECT count(DISTINCT instance_id) FROM eventstore.events2" 2>/dev/null || echo err)
  CHECKS+=";zitadel=restored;zitadel_events=$ZEV;zitadel_instances=$ZINST"
  [ "$ZINST" = 1 ] || fail zitadel_check_failed
  mark zitadel_verified
else
  CHECKS+=";zitadel=absent"
fi

# ---------------------------------------------------------------- Anwendung
if [ "$MODE" != db ]; then
  STEP[db_rto]=${STEP[verified]}
  APP_T=$(q "SELECT now()")
  $DC --profile app up -d --quiet-pull api worker >/dev/null 2>&1 || fail app_start_failed
  ok=0; for _ in $(seq 1 120); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$($DC ps -q api)" 2>/dev/null)" = healthy ] && { ok=1; break; }; sleep 1
  done
  [ "$ok" = 1 ] || fail api_not_healthy
  mark api_healthy
  HTTP=$($DC exec -T api python - <<'PY'
import urllib.request, urllib.error
def st(p):
    try:
        return urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8000" + p), timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0
print(f"http_healthz={st('/healthz')};http_me={st('/api/me')};http_admin_me={st('/api/admin/me')};http_public_status={st('/api/public/status')}")
PY
)
  BEAT=0; for _ in $(seq 1 60); do
    BEAT=$(q "SELECT count(*) FROM ccm.worker_heartbeats WHERE last_seen > '$APP_T'::timestamptz" 2>/dev/null || echo 0)
    [ "$BEAT" -gt 0 ] && break; sleep 1
  done
  mark app_verified
  CHECKS+=";$HTTP;worker_heartbeat=$BEAT"
  grep -q 'http_healthz=200;http_me=401;http_admin_me=404' <<<"$HTTP" || fail app_http_failed
  [ "$BEAT" -gt 0 ] || fail worker_no_heartbeat
fi
finish >/dev/null
echo "ok $MODE quelle=$SOURCE rto=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["rto_s"])' "$J")s $(cat "$WORK/results/restore-test-$TS-$MODE.json")"
