#!/bin/bash
# RyhCC Mail – Mailcow auf einen NEUEN gepinnten Tag heben (root). Standard DRY_RUN=1. Ablauf: Runbook, Abschnitt Upgrade.
#
#   MAILCOW_TAG=<neuer JJJJ-MM[x]> bash upgrade.sh            Durchsicht
#   MAILCOW_TAG=<neuer> DRY_RUN=0 bash upgrade.sh             Ausführen (danach den Tag in versions.env committen)
#
# Bewusst NICHT Mailcows update.sh: das folgt einem Zweig (master/nightly) statt einem festen Tag. Stattdessen:
# Sicherung (pre-upgrade) → git checkout des Tags → neue mailcow.conf-Schlüssel erkennen (CONFIG_ARRAY aus update.sh des
# neuen Tags; fehlende → Abbruch, außer UPGRADE_ALLOW_MISSING=1, dann gelten die Standardwerte der compose-Datei) →
# docker compose pull/up → configure.sh files + verify → itest.sh. Rückweg: Runbook (alter Tag + restore.sh pre-upgrade).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"
load_env
need_root
NEW=$(pinned_tag)
[ -d "$MAILCOW_DIR/.git" ] || die "kein Mailcow in $MAILCOW_DIR"
OLD=$(git -C "$MAILCOW_DIR" describe --tags --exact-match 2>/dev/null || echo "?")
log "Mailcow $OLD → $NEW ($([ "$DRY_RUN" = 0 ] && echo AUSFÜHREN || echo DURCHSICHT))"
[ "$OLD" != "$NEW" ] || { log "bereits auf $NEW"; exit 0; }
run git -C "$MAILCOW_DIR" fetch -q --tags origin
git -C "$MAILCOW_DIR" rev-parse -q --verify "refs/tags/$NEW" >/dev/null || [ "$DRY_RUN" != 0 ] || die "Tag $NEW existiert nicht"
if [ -n "$(git -C "$MAILCOW_DIR" status --porcelain --untracked-files=no)" ]; then
  git -C "$MAILCOW_DIR" status --short --untracked-files=no
  die "lokale Änderungen an versionierten Mailcow-Dateien – erst klären (eigene Dateien gehören nur nach extra.cf/override.d/*.custom)"
fi
if git -C "$MAILCOW_DIR" rev-parse -q --verify "refs/tags/$NEW" >/dev/null; then
  missing=$(git -C "$MAILCOW_DIR" show "refs/tags/$NEW:update.sh" 2>/dev/null \
    | sed -n '/^CONFIG_ARRAY=(/,/^)/p' | grep -oE '"[A-Z0-9_]+"' | tr -d '"' \
    | while read -r k; do grep -qE "^#? ?$k=" "$MAILCOW_DIR/mailcow.conf" || echo "$k"; done | tr '\n' ' ')
  if [ -n "${missing// /}" ]; then
    warn "neue mailcow.conf-Schlüssel in $NEW: $missing"
    [ "${UPGRADE_ALLOW_MISSING:-0}" = 1 ] || die "Schlüssel prüfen (Release Notes), ggf. eintragen, dann erneut (oder UPGRADE_ALLOW_MISSING=1)"
  fi
  log "Änderungen docker-compose.yml $OLD..$NEW: $(git -C "$MAILCOW_DIR" diff --stat "refs/tags/$OLD" "refs/tags/$NEW" -- docker-compose.yml 2>/dev/null | tail -n 1)"
fi
run env DRY_RUN=0 bash "$HERE/backup.sh" pre-upgrade
run git -C "$MAILCOW_DIR" -c advice.detachedHead=false checkout -q "refs/tags/$NEW"
run_sh "cd '$MAILCOW_DIR' && docker compose pull -q && docker compose up -d --remove-orphans"
if [ "$DRY_RUN" = 0 ]; then
  sleep 60
  DRY_RUN=0 bash "$HERE/configure.sh" files
  DRY_RUN=0 bash "$HERE/configure.sh" verify
  DRY_RUN=0 bash "$HERE/itest.sh" || die "itest.sh nach dem Upgrade mit FAIL – Runbook (Upgrade zuruecknehmen)"
fi
log "Fertig. MAILCOW_TAG=$NEW in deploy/mailcow/versions.env eintragen und committen; Mailcow-API-Endpunkte (docs/MAILSERVER.md 7) prüfen."
