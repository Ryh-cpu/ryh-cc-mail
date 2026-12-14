#!/bin/bash
# RyhCC Mail – Mailserver aus einer Sicherung wiederherstellen (root). Standard DRY_RUN=1; Bestätigungswort Pflicht.
#
#   DRY_RUN=0 bash restore.sh /srv/mailcow-backup/mailcow-<zeit> WIEDERHERSTELLEN      lokale Sicherung
#   DRY_RUN=0 bash restore.sh restic:latest WIEDERHERSTELLEN                            externe Kopie (oder restic:<snapshot-id>)
#
# Ablauf: Quelle holen → Integrität prüfen → Sicherung des jetzigen Stands (pre-restore, außer SKIP_PRE_BACKUP=1 auf einem
# leeren Ersatzserver) → Mailcow-Hilfsskript im Wiederherstellungsmodus (INTERAKTIV: fragt Sicherung und Teile ab) →
# Start → configure.sh verify. Vollständiger Ablauf inkl. Ersatzserver: docs/MAILSERVER-RUNBOOK.md „Wiederherstellung“.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
SRC=${1:?Quelle fehlt (Verzeichnis oder restic:<id>)}
[ "${2:-}" = WIEDERHERSTELLEN ] || die "Bestätigung fehlt: zweites Argument WIEDERHERSTELLEN"
HELPER=$MAILCOW_DIR/helper-scripts/backup_and_restore.sh
[ -x "$HELPER" ] || die "$HELPER fehlt – zuerst install.sh mit gleichem MAILCOW_TAG und MAIL_HOSTNAME"

if [[ "$SRC" == restic:* ]]; then
  ID=${SRC#restic:}; [[ "$ID" =~ ^(latest|[0-9a-f]{8,64})$ ]] || die "Snapshot-ID ungültig"
  restic_env || die "RESTIC_REPOSITORY nicht gesetzt"
  T="$BACKUP_DIR/restore-$(date -u +%Y%m%dT%H%M%SZ)"
  run install -d -m 700 "$T"
  run restic restore "$ID" --host mailserver --target "$T"
  if [ "$DRY_RUN" = 0 ]; then
    D=$(find "$T" -type d \( -name 'mailcow-*' -o -name 'mailcow_*' \) -prune -print | head -n 1)
    [ -n "$D" ] || die "keine Mailcow-Sicherung im Snapshot"
    run mv "$D" "$BACKUP_DIR/"; D="$BACKUP_DIR/$(basename "$D")"; run rm -rf "$T"
  else D="$T/<snapshot>"; fi
else
  D=$(cd "$SRC" 2>/dev/null && pwd) || die "Verzeichnis fehlt: $SRC"
  [[ "$D" == "$BACKUP_DIR"/* ]] || die "Quelle muss unter $BACKUP_DIR liegen"
fi

if [ "$DRY_RUN" = 0 ]; then
  verify_backup_dir "$D" || die "Sicherung unvollständig oder defekt – nicht wiederherstellen"
  log "Sicherung ok: $(basename "$D") $(vmail_sanity "$D")"
fi
if [ "${SKIP_PRE_BACKUP:-0}" != 1 ] && [ -n "$(mc_container postfix-mailcow 2>/dev/null)" ]; then
  run env DRY_RUN=0 bash "$HERE/backup.sh" pre-restore
fi

cat <<TXT
== Jetzt fragt das Mailcow-Hilfsskript interaktiv:
   1. Sicherung auswählen: $(basename "$D")
   2. Teile: 'all' für den kompletten Server; für einzelne Teile z. B. nur 'vmail' (Postfachinhalte) oder 'mysql'
      (Domains/Postfächer/Aliasse/App-Passwörter). 'crypt' NIE ohne 'vmail' aus einer anderen Sicherung mischen
      (Mails sind mit mail_crypt verschlüsselt; Schlüssel und Inhalte müssen zusammenpassen).
   Danach gleicht RyhCC Mail beim nächsten Abgleich den Sollzustand wieder an (Postfächer, die nach der Sicherung angelegt
   wurden, legt der Worker neu an – leer).
TXT
run env MAILCOW_BACKUP_LOCATION="$BACKUP_DIR" "$HELPER" restore
run_sh "cd '$MAILCOW_DIR' && docker compose up -d"
if [ "$DRY_RUN" = 0 ]; then DRY_RUN=0 bash "$HERE/configure.sh" verify || warn "verify meldet Fehler – Runbook prüfen"; fi
log "Wiederherstellung abgeschlossen: $(basename "$D")"
