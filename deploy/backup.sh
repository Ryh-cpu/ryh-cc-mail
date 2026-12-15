#!/bin/bash
# Datensicherung RyhCC Mail (cron: 17 3 * * * bash /opt/ryh-ccmail/repo/deploy/backup.sh; deploy.sh: pre-deploy;
# restore.sh: pre-restore). Beschreibung, Aufbewahrung, Schlüssel: docs/WIEDERHERSTELLUNG.md.
#
#   bash backup.sh [daily|pre-deploy|pre-restore|manual]
#   bash backup.sh manual --from-dump <datei>    vorhandenen Dump verschlüsseln (Tests in /root/restore-test, kein pg_dump)
#
# 1. pg_dump (Format custom) → /opt/ryh-ccmail/backup/ccm-<art>-<zeit>.dump + .sha256 (Klartext übergangsweise 14 Tage, später 3 Tage, pre-* 30 Tage,
#    für restore.sh/migrate-test.sh/Rollback; Verzeichnis 0700). Medien und Anhänge liegen in der Datenbank (kein Dateispeicher).
# 2. Integritätsprüfung des Dumps (pg_restore --list in einem Wegwerf-Container ohne Netz).
# 3. Verschlüsselt lokal: restic-Repository /opt/ryh-ccmail/backup/restic (AES-256, Schlüsseldatei /opt/ryh-ccmail/backup.key,
#    wird beim ersten Lauf erzeugt; Wiederherstellungsschlüssel offline bei Lars: deploy/ops/backup-key.sh). Inhalt: Dump +
#    Prüfsumme, Konfiguration (.env – ohne sie sind verschlüsselte Spalten nicht lesbar), Caddy-Daten (Zertifikate), deploy.log.
#    Aufbewahrung: alles der letzten 14 Tage, dazu 14 täglich / 8 wöchentlich / 12 monatlich; restic check bei jedem Lauf,
#    sonntags zusätzlich 10 % der Daten lesen.
# 4. Extern (optional): BACKUP_RESTIC_REPOSITORY in .env (z. B. s3:https://<endpunkt>/<bucket>/ccm oder
#    sftp:<user>@<host>:/ccm), Zugang AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY (S3) bzw. SSH-Schlüssel in /root/.ssh (SFTP).
#    Gleiche Aufbewahrung, prune und check (2 % lesen) sonntags. Fehlt das Ziel: Warnung external_not_configured.
# 5. Ergebnis: /opt/ryh-ccmail/ops/backup.last.json und ccm.ops_backup_report (Betreiber-API /api/admin/ops/backups).
# Fehler in 2–4 brechen nicht ab (Deploy läuft weiter), werden aber als ops_event gemeldet. Nur ein fehlender Dump ist Exit 1.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=ops/opslib.sh
. "$HERE/ops/opslib.sh"
TAG=daily; FROM=""
while [ $# -gt 0 ]; do
  case "$1" in
    daily|pre-deploy|pre-restore|manual) TAG=$1; shift ;;
    --from-dump) FROM=${2:?Datei fehlt}; shift 2 ;;
    *) echo "unbekanntes Argument: $1"; exit 2 ;;
  esac
done
D=${BACKUP_DIR:-/opt/ryh-ccmail/backup}
KEY=${BACKUP_KEY_FILE:-/opt/ryh-ccmail/backup.key}
REPORT=${REPORT:-1}; INCLUDE_ENV=${INCLUDE_ENV:-1}; INCLUDE_VOLUMES=${INCLUDE_VOLUMES:-1}
PLAIN_DAYS=${BACKUP_PLAIN_DAYS:-14}   # Übergang: 14 Tage, bis die verschlüsselte Kette 14 Tage alt ist (dann 3)
KEEP=(--keep-within 14d --keep-daily "${BACKUP_KEEP_DAILY:-14}" --keep-weekly "${BACKUP_KEEP_WEEKLY:-8}" --keep-monthly "${BACKUP_KEEP_MONTHLY:-12}")
SUNDAY=$([ "$(date -u +%u)" = 7 ] && echo 1 || echo 0)
umask 077; install -d -m 700 "$D"
exec 8>"${BACKUP_LOCK:-/run/ryh-ccmail-backup.lock}"
flock -w 900 8 || { echo "andere Sicherung läuft zu lange"; exit 1; }

START=$(now_epoch); TS=$(date -u +%Y%m%dT%H%M%SZ)
F="$D/ccm-$TAG-$TS.dump"
STAGE="$D/.stage-$TS"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

# ---------------------------------------------------------------- 1 Dump
if [ -n "$FROM" ]; then
  cp "$FROM" "$F.part"
else
  $OPS_COMPOSE exec -T postgres pg_dump -U postgres -d ccm -Fc > "$F.part"
fi
mv "$F.part" "$F"
SHA=$(sha256sum "$F" | cut -d' ' -f1); echo "$SHA" > "$F.sha256"
SIZE=$(stat -c %s "$F"); DUMP_S=$(( $(now_epoch) - START ))

# ---------------------------------------------------------------- 1b Anmeldung (Zitadel-Datenbank, falls eingerichtet)
# Eigene Datei zitadel-<art>-<zeit>.dump, gleiche Aufbewahrung; zum Lesen braucht es zusätzlich ZITADEL_MASTERKEY (.env, offline).
ZF=""; ZDUMP=absent
if [ -z "$FROM" ] && $OPS_COMPOSE exec -T postgres psql -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='zitadel'" 2>/dev/null | grep -q 1; then
  ZF="$D/zitadel-$TAG-$TS.dump"
  if $OPS_COMPOSE exec -T postgres pg_dump -U postgres -d zitadel -Fc > "$ZF.part" && mv "$ZF.part" "$ZF"; then
    sha256sum "$ZF" | cut -d' ' -f1 > "$ZF.sha256"
    ZE=$(docker run --rm -i --network none "$PG_IMAGE" pg_restore --list < "$ZF" 2>/dev/null | grep -cv '^;' || true)
    if [ "${ZE:-0}" -gt 0 ]; then ZDUMP=ok; else ZDUMP=unreadable; echo "FEHLER: Zitadel-Dump nicht lesbar"; fi
  else
    rm -f "$ZF.part"; ZF=""; ZDUMP=failed; echo "FEHLER: Zitadel-Dump fehlgeschlagen"
  fi
fi

# ---------------------------------------------------------------- 2 Integrität des Dumps
ENTRIES=$(docker run --rm -i --network none "$PG_IMAGE" pg_restore --list < "$F" 2>/dev/null | grep -cv '^;' || true)
DUMP_OK=$([ "${ENTRIES:-0}" -gt 0 ] && echo true || echo false)
[ "$DUMP_OK" = true ] || echo "FEHLER: Dump nicht lesbar (pg_restore --list)"

# ---------------------------------------------------------------- 3/4 restic
restic_run() {   # restic_run REPO [restic-args] – Repository lokal (Pfad) oder extern (URL); Passwort aus der Schlüsseldatei
  local repo=$1; shift
  local mounts=(-v "$KEY:/run/key:ro" -v "$STAGE:/stage:ro" -v "$D/.restic-cache:/root/.cache/restic")
  if [[ "$repo" == /* ]]; then mounts+=(-v "$repo:/repo"); repo=/repo; fi
  [[ "$repo" == sftp:* ]] && mounts+=(-v /root/.ssh:/root/.ssh:ro)
  docker run --rm -i "${mounts[@]}" -w /stage -e RESTIC_PASSWORD_FILE=/run/key -e RESTIC_REPOSITORY="$repo" \
    -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_DEFAULT_REGION -e RESTIC_HOST=ccm \
    "$RESTIC_IMAGE" "$@"
}
restic_backup() {   # restic_backup REPO → gibt Snapshot-ID aus
  local repo=$1 out
  restic_run "$repo" cat config >/dev/null 2>&1 || restic_run "$repo" init >/dev/null
  out=$(restic_run "$repo" backup --json --host ccm --tag ccm --tag "$TAG" . | tail -n 1)
  python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("snapshot_id","")[:16])' "$out"
}
LOCAL=fail; LOCAL_SNAP=""; LOCAL_CHECK=skipped; KEY_CREATED=false
EXT=not_configured; EXT_KIND=none; EXT_SNAP=""; EXT_CHECK=skipped
install -d -m 700 "$D/.restic-cache"
if [ ! -s "$KEY" ]; then
  ( umask 077; openssl rand -base64 48 | tr -d '\n' > "$KEY" ); KEY_CREATED=true
  echo "Schlüsseldatei angelegt: $KEY – Wiederherstellungsschlüssel offline hinterlegen (deploy/ops/backup-key.sh)"
fi
mkdir -m 700 "$STAGE" "$STAGE/db" "$STAGE/config"
ln "$F" "$STAGE/db/ccm.dump" 2>/dev/null || cp "$F" "$STAGE/db/ccm.dump"
printf '%s  ccm.dump\n%s\n' "$SHA" "$(basename "$F")" > "$STAGE/db/ccm.dump.sha256"
if [ -n "$ZF" ] && [ -f "$ZF" ]; then
  ln "$ZF" "$STAGE/db/zitadel.dump" 2>/dev/null || cp "$ZF" "$STAGE/db/zitadel.dump"
  printf '%s  zitadel.dump\n%s\n' "$(cat "$ZF.sha256")" "$(basename "$ZF")" > "$STAGE/db/zitadel.dump.sha256"
fi
[ "$INCLUDE_ENV" = 1 ] && [ -f "$OPS_ENV" ] && cp "$OPS_ENV" "$STAGE/config/ryh-ccmail.env"
[ "$INCLUDE_ENV" = 1 ] && [ -f /opt/ryh-ccmail/deploy.log ] && cp /opt/ryh-ccmail/deploy.log "$STAGE/config/"
if [ "$INCLUDE_VOLUMES" = 1 ] && docker volume inspect ryh-ccmail_caddy-data >/dev/null 2>&1; then
  docker run --rm --network none -v ryh-ccmail_caddy-data:/data:ro "$PG_IMAGE" tar -C /data -czf - . > "$STAGE/config/caddy-data.tgz" \
    || rm -f "$STAGE/config/caddy-data.tgz"
fi
if LOCAL_SNAP=$(restic_backup "$D/restic"); then
  LOCAL=ok
  restic_run "$D/restic" forget --host ccm --tag ccm "${KEEP[@]}" --prune >/dev/null || LOCAL=retention_failed
  if [ "$SUNDAY" = 1 ]; then CHK=(check --read-data-subset=10%); else CHK=(check); fi
  if restic_run "$D/restic" "${CHK[@]}" >/dev/null 2>&1; then LOCAL_CHECK=ok; else LOCAL_CHECK=failed; fi
else
  echo "FEHLER: lokale verschlüsselte Sicherung fehlgeschlagen"
fi
REMOTE=$(envget BACKUP_RESTIC_REPOSITORY)
LEGACY=$(envget BACKUP_REMOTE)
if [ -n "$REMOTE" ]; then
  EXT_KIND=$(restic_target_kind "$REMOTE")
  AWS_ACCESS_KEY_ID=$(envget AWS_ACCESS_KEY_ID); AWS_SECRET_ACCESS_KEY=$(envget AWS_SECRET_ACCESS_KEY)
  AWS_DEFAULT_REGION=$(envget AWS_DEFAULT_REGION); export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION
  if EXT_SNAP=$(restic_backup "$REMOTE"); then
    EXT=ok
    if [ "$SUNDAY" = 1 ]; then
      restic_run "$REMOTE" forget --host ccm --tag ccm "${KEEP[@]}" --prune >/dev/null || EXT=retention_failed
      if restic_run "$REMOTE" check --read-data-subset=2% >/dev/null 2>&1; then EXT_CHECK=ok; else EXT_CHECK=failed; fi
    fi
  else
    EXT=failed; echo "FEHLER: externe Sicherung fehlgeschlagen ($EXT_KIND)"
  fi
elif [ -n "$LEGACY" ] && [ -n "$(envget CCM_BACKUP_PASSPHRASE)" ]; then
  # Frühere Variante (openssl + rsync), nur solange kein restic-Ziel eingetragen ist
  EXT_KIND=rsync
  if envget CCM_BACKUP_PASSPHRASE | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass stdin -in "$F" -out "$F.enc" \
     && rsync -q -e "ssh -o BatchMode=yes" "$F.enc" "$LEGACY/"; then EXT=ok; else EXT=failed; fi
  rm -f "$F.enc"
fi

# ---------------------------------------------------------------- Aufbewahrung Klartext-Dumps
find "$D" -maxdepth 1 \( -name 'ccm-daily-*' -o -name 'ccm-manual-*' -o -name 'zitadel-daily-*' -o -name 'zitadel-manual-*' \) -mtime +"$PLAIN_DAYS" -delete
find "$D" -maxdepth 1 \( -name 'ccm-pre-deploy-*' -o -name 'ccm-pre-restore-*' -o -name 'zitadel-pre-deploy-*' -o -name 'zitadel-pre-restore-*' \) -mtime +30 -delete

# ---------------------------------------------------------------- Ergebnis
DUR=$(( $(now_epoch) - START ))
OK=$([ "$DUMP_OK" = true ] && [ "$LOCAL" = ok ] && [ "$ZDUMP" != failed ] && [ "$ZDUMP" != unreadable ] && echo true || echo false)
TOTAL=$(du -sb "$D" | cut -f1)
J=$(python3 - "$TAG" "$TS" "$(basename "$F")" "$SIZE" "$SHA" "$ENTRIES" "$DUMP_OK" "$LOCAL" "$LOCAL_SNAP" "$LOCAL_CHECK" \
     "$EXT" "$EXT_KIND" "$EXT_SNAP" "$EXT_CHECK" "$START" "$DUR" "$DUMP_S" "$TOTAL" "$KEY_CREATED" "$OK" <<'PY'
import json, sys, datetime as dt
a = sys.argv[1:]
iso = lambda e: dt.datetime.fromtimestamp(int(e), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
print(json.dumps({
  "kind": a[0], "file": a[2], "size_bytes": int(a[3]), "sha256": a[4], "dump_entries": int(a[5] or 0), "dump_ok": a[6] == "true",
  "local": {"status": a[7], "encrypted": True, "snapshot": a[8] or None, "check": a[9]},
  "external": {"status": a[10], "kind": a[11], "snapshot": a[12] or None, "check": a[13]},
  "started_at": iso(a[14]), "duration_s": int(a[15]), "dump_s": int(a[16]), "backup_dir_bytes": int(a[17]),
  "key_created": a[18] == "true", "ok": a[19] == "true",
  "retention": {"plain_days": 3, "within_days": 14, "daily": 14, "weekly": 8, "monthly": 12}}, separators=(",", ":")))
PY
)
if [ "$REPORT" = 1 ]; then
  state_write backup.last.json "$J"
  ops_report ops_backup_report "$J"
  [ "$OK" = true ] || ops_event backup backup_failed error
  [ "$EXT" = not_configured ] && ops_event backup external_not_configured warn
  [ "$EXT" = failed ] && ops_event backup external_failed error
  [ "$LOCAL_CHECK" = failed ] && ops_event backup check_failed error
else
  install -d -m 700 "$D/results"; printf '%s\n' "$J" > "$D/results/backup-$TS.json"
fi
echo "$( [ "$OK" = true ] && echo ok || echo FEHLER ) $(basename "$F") $(du -h "$F" | cut -f1) lokal=$LOCAL extern=$EXT anmeldung=$ZDUMP dauer=${DUR}s"
[ "$DUMP_OK" = true ]
