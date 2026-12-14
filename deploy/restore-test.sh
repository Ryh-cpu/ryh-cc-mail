#!/bin/bash
# Wöchentlicher Wiederherstellungstest (cron: 47 4 * * 0 bash /opt/ryh-ccmail/repo/deploy/restore-test.sh).
# Weiterleitung auf deploy/ops/restore-test.sh (Datenbank + Anwendung in isoliertem Wegwerf-Projekt, Ergebnis an die
# Betreiber-API). Ändert nichts am Betrieb. Modus als Argument: db | app | all (Standard all).
set -euo pipefail
exec bash "$(cd "$(dirname "$0")" && pwd)/ops/restore-test.sh" "${1:-all}"
