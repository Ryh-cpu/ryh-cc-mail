#!/bin/bash
# RyhCC Mail – Sicherung des Mailservers (root). Mailcow-Hilfsskript der gepinnten Version + verschlüsselte externe Kopie (restic).
#
#   DRY_RUN=0 bash backup.sh [daily|pre-restore|pre-upgrade|manual]      (cron: täglich 02:41, siehe cron.sh)
#
# 1. helper-scripts/backup_and_restore.sh backup all → $BACKUP_DIR/mailcow-<zeit>/ (lokal LOCAL_BACKUP_DAYS Tage, Standard 3)
# 2. Integritätsprüfung (Archive, Vollständigkeit) + SHA256SUMS
# 3. restic backup nach RESTIC_REPOSITORY (verschlüsselt mit RESTIC_PASSWORD aus /opt/ryhcc-mailops/.env), Aufbewahrung
#    14 täglich / 8 wöchentlich / 12 monatlich; sonntags prune + check
# Ergebnis in /var/lib/ryhcc-mailops/backup.last (health.sh meldet Ausfall/Alter). RPO 24 h, siehe Runbook.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
KIND=${1:-daily}
case "$KIND" in daily|pre-restore|pre-upgrade|manual) ;; *) die "Art ungültig: $KIND";; esac
[[ "$LOCAL_BACKUP_DAYS" =~ ^[0-9]+$ ]] || die "LOCAL_BACKUP_DAYS ungültig"
HELPER=$MAILCOW_DIR/helper-scripts/backup_and_restore.sh
[ -x "$HELPER" ] || [ "$DRY_RUN" != 0 ] || die "$HELPER fehlt (Mailcow installiert?)"
THREADS=$(( $(nproc) > 2 ? $(nproc) - 2 : 1 ))

exec 9>/run/ryhcc-mailops-backup.lock
flock -n 9 || die "eine andere Sicherung läuft"
START=$(date +%s)
result() {   # result ok|fail OFFSITE GRUND
  state_write backup.last "$(date +%s) $1 $KIND offsite=$2 dauer=$(( $(date +%s) - START ))s ${3:-}"
  log "Ergebnis: $1 ($KIND, extern=$2) ${3:-}"
}
on_exit() { local rc=$?; [ "$rc" = 0 ] || result fail unknown "abbruch_rc_$rc"; }
trap on_exit EXIT

run install -d -m 700 "$BACKUP_DIR"
run env MAILCOW_BACKUP_LOCATION="$BACKUP_DIR" THREADS="$THREADS" "$HELPER" backup all --delete-days "$LOCAL_BACKUP_DAYS"
[ "$DRY_RUN" = 0 ] || { log "DRY_RUN – Ende"; trap - EXIT; exit 0; }

D=$(newest_backup)
[ -n "$D" ] && [ "$(stat -c %Y "$D")" -ge "$((START - 60))" ] || { result fail unknown kein_neues_verzeichnis; trap - EXIT; exit 1; }
chmod 700 "$D"
(cd "$D" && sha256sum backup_* mailcow.conf 2>/dev/null > SHA256SUMS) || true
if ! out=$(verify_backup_dir "$D"); then result fail unknown "integritaet"; log "$out"; trap - EXIT; exit 1; fi
log "lokal ok: $(basename "$D") $(du -sh "$D" | cut -f1) $(vmail_sanity "$D")"

OFF=no
if restic_env; then
  restic snapshots --quiet >/dev/null 2>&1 || restic init --quiet
  restic backup --quiet --host mailserver --tag "$KIND" "$D"
  restic forget --quiet --host mailserver --tag daily --keep-daily 14 --keep-weekly 8 --keep-monthly 12 >/dev/null
  if [ "$(date +%u)" = 7 ] && [ "$KIND" = daily ]; then
    restic prune --quiet
    restic check --quiet
  fi
  OFF=yes
else
  warn "RESTIC_REPOSITORY nicht gesetzt – keine externe Kopie (health.sh meldet backup_offsite_missing)"
fi
result ok "$OFF"
trap - EXIT
