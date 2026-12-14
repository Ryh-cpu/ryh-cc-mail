#!/bin/bash
# Schlüssel der verschlüsselten Sicherung (restic) verwalten – nur auf ryh-ccmail-01 an der Konsole, nie im Chat.
#   bash backup-key.sh add-recovery   Lars legt einen eigenen Wiederherstellungsschlüssel an (Passwort wird interaktiv
#                                      zweimal abgefragt, nicht angezeigt; danach offline aufbewahren, z. B. Passwortmanager
#                                      + Papier im Safe). Für lokales und – falls eingetragen – externes Repository.
#   bash backup-key.sh list           vorhandene Schlüssel (IDs, Anlagedatum; keine Geheimnisse)
#   bash backup-key.sh test           prüft ohne Wiederherstellung, ob ein eingegebenes Passwort das Repository öffnet
# Die Schlüsseldatei /opt/ryh-ccmail/backup.key (automatische Läufe) bleibt auf dem Server. Geht der Server verloren, öffnet
# nur der Wiederherstellungsschlüssel die externe Sicherung (docs/WIEDERHERSTELLUNG.md, Abschnitt Totalverlust).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=opslib.sh
. "$HERE/opslib.sh"
D=${BACKUP_DIR:-/opt/ryh-ccmail/backup}; KEY=${BACKUP_KEY_FILE:-/opt/ryh-ccmail/backup.key}
[ -s "$KEY" ] && [ -f "$D/restic/config" ] || { echo "noch keine verschlüsselte Sicherung (deploy/backup.sh zuerst)"; exit 1; }
repos=("$D/restic"); R=$(envget BACKUP_RESTIC_REPOSITORY); [ -n "$R" ] && repos+=("$R")
AWS_ACCESS_KEY_ID=$(envget AWS_ACCESS_KEY_ID); AWS_SECRET_ACCESS_KEY=$(envget AWS_SECRET_ACCESS_KEY)
AWS_DEFAULT_REGION=$(envget AWS_DEFAULT_REGION); export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION
run() {   # run REPO [-t] restic-args
  local repo=$1; shift
  local m=(-v "$KEY:/run/key:ro") tty=()
  if [ "${1:-}" = -t ]; then tty=(-it); shift; fi
  if [[ "$repo" == /* ]]; then m+=(-v "$repo:/repo"); repo=/repo; fi
  [[ "$repo" == sftp:* ]] && m+=(-v /root/.ssh:/root/.ssh:ro)
  docker run --rm "${tty[@]}" "${m[@]}" -e RESTIC_PASSWORD_FILE=/run/key -e RESTIC_REPOSITORY="$repo" \
    -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_DEFAULT_REGION "$RESTIC_IMAGE" "$@"
}
case "${1:-}" in
  add-recovery)
    for r in "${repos[@]}"; do echo "Repository: $([[ "$r" == /* ]] && echo lokal || restic_target_kind "$r")"; run "$r" -t key add --host recovery; done
    ops_event backup recovery_key_added info ;;
  list) for r in "${repos[@]}"; do run "$r" key list; done ;;
  test)
    read -r -s -p "Wiederherstellungspasswort: " PW; echo
    T=$(mktemp -p /dev/shm); trap 'rm -f "$T"' EXIT; printf '%s' "$PW" > "$T"; unset PW
    for r in "${repos[@]}"; do
      if KEY=$T run "$r" snapshots --latest 1 >/dev/null 2>&1; then echo "ok"; else echo "FEHLER: Passwort öffnet das Repository nicht"; fi
    done ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
