#!/bin/bash
# RyhCC Mail – monatlicher Wiederherstellungstest ohne zweiten Server (root; ändert am Betrieb nichts).
#
#   bash restore-test.sh            (cron: am 3. jedes Monats 05:23, siehe cron.sh)
#
# - restic check mit Stichprobe der Daten (10 %) – ist die externe Kopie lesbar und unversehrt?
# - neuesten Snapshot in ein Wegwerfverzeichnis unter /var/tmp wiederherstellen (wenn genug Platz) und prüfen:
#   Archive vollständig und lesbar (zstd/gzip -t), mailcow.conf vorhanden, Maildir-Struktur je Postfach (cur/new/tmp,
#   dovecot-uidlist), Anzahl Postfächer im Archiv vs. aktuell in Mailcow. Danach Verzeichnis löschen.
# - ohne restic: dieselben Prüfungen an der neuesten lokalen Sicherung.
# Ergebnis in /var/lib/ryhcc-mailops/restoretest.last (health.sh: Fehler sofort, Warnung wenn älter als 40 Tage).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
exec 9>/run/ryhcc-mailops-backup.lock
flock -w 3600 9 || die "Sicherung läuft zu lange – später erneut"
TMP=""
cleanup() { [ -z "$TMP" ] || rm -rf --one-file-system "$TMP"; }
trap cleanup EXIT
done_with() { state_write restoretest.last "$(date +%s) $1 $2"; log "Wiederherstellungstest: $1 $2"; [ "$1" = ok ]; }

SRC=local; D=""
if restic_env; then
  restic check --quiet --read-data-subset=10% || { done_with fail restic_check; exit 1; }
  need=$(restic stats latest --host mailserver --mode restore-size --json 2>/dev/null | jq -r '.total_size // 0' || echo 0)
  free=$(( $(df -P -B1 /var/tmp | awk 'NR==2 {print $4}') ))
  if [ "${need:-0}" -gt 0 ] && [ "$free" -gt $(( need + need / 5 )) ]; then
    TMP=$(mktemp -d /var/tmp/ryhcc-restoretest.XXXXXX); chmod 700 "$TMP"
    restic restore latest --host mailserver --target "$TMP" --quiet || { done_with fail restic_restore; exit 1; }
    D=$(find "$TMP" -type d \( -name 'mailcow-*' -o -name 'mailcow_*' \) -prune -print | head -n 1)
    SRC=restic
  else
    warn "zu wenig Platz in /var/tmp für eine volle Rücksicherung ($need Bytes) – prüfe lokale Sicherung, restic nur per check"
  fi
fi
[ -n "$D" ] || D=$(newest_backup)
[ -n "$D" ] || { done_with fail keine_sicherung; exit 1; }
if ! out=$(verify_backup_dir "$D"); then log "$out"; done_with fail "integritaet_$SRC"; exit 1; fi
san=$(vmail_sanity "$D")
boxes=${san#postfaecher=}; boxes=${boxes%% *}; miss=${san##*ohne_uidlist=}
live=$(mc_api GET get/mailbox/all 2>/dev/null | jq 'length' 2>/dev/null || echo "?")
log "Quelle=$SRC $(basename "$D"): $san, Postfächer jetzt in Mailcow: $live"
if [ "$miss" != 0 ]; then done_with fail "maildir_ohne_uidlist_$miss"; exit 1; fi
if [[ "$live" =~ ^[0-9]+$ ]] && [ "$live" -gt 0 ] && [ "$boxes" = 0 ]; then done_with fail maildir_leer; exit 1; fi
done_with ok "quelle=$SRC postfaecher=$boxes live=$live"
