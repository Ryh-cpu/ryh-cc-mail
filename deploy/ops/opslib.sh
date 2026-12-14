#!/bin/bash
# Gemeinsame Hilfen der Betriebsskripte (backup.sh, ops/restore-test.sh, ops/ops-collect.sh, ops/status-export.sh).
# Wird mit `source` eingebunden; führt selbst nichts aus. Liest Werte aus /opt/ryh-ccmail/.env Schlüssel für Schlüssel
# (nie `source .env`, nie ausgeben).
# shellcheck disable=SC2034
OPS_ENV=${CCM_ENV_FILE:-/opt/ryh-ccmail/.env}
OPS_REPO=${CCM_REPO:-/opt/ryh-ccmail/repo}
OPS_STATE=${OPS_STATE_DIR:-/opt/ryh-ccmail/ops}
OPS_COMPOSE="docker compose -p ryh-ccmail --env-file $OPS_ENV -f $OPS_REPO/deploy/compose.yml"
# Gepinnte Werkzeug-Images (nie latest). restic: Verschlüsselung, Deduplizierung, Aufbewahrung, Integritätsprüfung.
RESTIC_IMAGE=${RESTIC_IMAGE:-restic/restic:0.18.0}
PG_IMAGE=${PG_IMAGE:-postgres:17.10-alpine}

envget() {   # envget SCHLÜSSEL → Wert aus .env (leer, wenn nicht vorhanden)
  grep -s "^$1=" "$OPS_ENV" | tail -n 1 | cut -d= -f2- || true
}

now_epoch() { date -u +%s; }
now_iso() { date -u +%FT%TZ; }

# SQL gegen die produktive DB (Superuser im laufenden postgres-Container, nur lesend bzw. über Berichtsfunktionen).
# Werte nur als psql-Variablen (:'name'), nie in den SQL-Text einsetzen.
ops_psql() {   # ops_psql "SQL" [-v name=wert ...]
  local sql=$1; shift
  printf '%s\n' "$sql" | $OPS_COMPOSE exec -T postgres psql -X -v ON_ERROR_STOP=1 -q -tA -U postgres -d ccm "$@" -f -
}

ops_has_func() {   # ops_has_func 'ccm.name(jsonb)' → 0, wenn die Funktion existiert (Migration eingespielt)
  [ "$(ops_psql "SELECT to_regprocedure(:'f') IS NOT NULL" -v f="$1" 2>/dev/null)" = t ]
}

ops_event() {   # ops_event KOMPONENTE CODE STUFE – Betreiberkonsole (ccm.ops_event), Fehler hier stoppen nie den Ablauf
  [[ "$1" =~ ^[a-z][a-z0-9_.-]{0,39}$ ]] && [[ "$2" =~ ^[a-z][a-z0-9_.:-]{0,79}$ ]] && [[ "$3" =~ ^(info|warn|error)$ ]] || return 0
  ops_psql "SELECT ccm.ops_event(:'c', :'k', NULL, :'l')" -v c="$1" -v k="$2" -v l="$3" >/dev/null 2>&1 || true
}

ops_report() {   # ops_report FUNKTION JSON – Bericht an ccm.<FUNKTION>(jsonb), still, wenn Migration 201 fehlt
  ops_has_func "ccm.$1(jsonb)" || { echo "Hinweis: ccm.$1 fehlt (Migration 201 noch nicht eingespielt) – nur Datei"; return 0; }
  ops_psql "SELECT ccm.$1(:'j'::jsonb)" -v j="$2" >/dev/null || echo "WARNUNG: Bericht ccm.$1 fehlgeschlagen"
}

state_write() {   # state_write DATEI INHALT – atomar, 0644 (nur Zahlen/Status, keine Geheimnisse)
  install -d -m 755 "$OPS_STATE"
  printf '%s\n' "$2" > "$OPS_STATE/$1.tmp" && mv "$OPS_STATE/$1.tmp" "$OPS_STATE/$1"
}

deploy_running() {   # läuft gerade deploy.sh/rollback.sh/restore.sh? Dann keine Wiederherstellungstests (Ressourcen)
  pgrep -f 'deploy/(deploy|rollback|restore)\.sh' >/dev/null 2>&1
}

restic_target_kind() {   # Art des externen Ziels ohne Hostnamen: s3 | sftp | rest | b2 | azure | gs | other
  case "$1" in
    s3:*) echo s3 ;; sftp:*) echo sftp ;; rest:*) echo rest ;; b2:*) echo b2 ;; azure:*) echo azure ;; gs:*) echo gs ;;
    *) echo other ;;
  esac
}
