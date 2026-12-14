#!/bin/bash
# shellcheck disable=SC2016  # Muster in einfachen Anführungszeichen sind gewollt (grep)
# RyhCC Mail – Selbsttest der Mailserver-Skripte OHNE Server (Entwicklerrechner/CI; ändert nichts, keine Netzzugriffe).
#   bash deploy/mailcow/selftest.sh
# Prüft: Syntax (bash -n), set -euo pipefail, DRY_RUN-Standard 1, keine ungepinnten Versionen, keine Geheimnisse,
# dns-records.sh gegen die Golden-Datei testdata/dns-records.example.net.txt, Hilfsfunktionen aus lib.sh, shellcheck (falls da).
# Ergänzt core/tests/test_mailserver_scripts.py (das im Test-Image nur core/ sieht und dort die DNS-Werte gegen dnscheck prüft).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"
F=0
ok()  { printf 'PASS  %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; F=$((F + 1)); }

for s in ./*.sh; do
  bash -n "$s" && ok "syntax $s" || bad "syntax $s"
  head -n 25 "$s" | grep -q '^set -euo pipefail$' && ok "pipefail $s" || bad "set -euo pipefail fehlt in $s"
done
grep -q '^DRY_RUN=\${DRY_RUN:-1}$' lib.sh && ok "lib.sh DRY_RUN=1 Standard" || bad "lib.sh: DRY_RUN-Standard nicht 1"
grep -q '^DRY_RUN=\${DRY_RUN:-1}$' transfer-secrets.sh && ok "transfer-secrets DRY_RUN=1" || bad "transfer-secrets: DRY_RUN-Standard"
for s in install.sh configure.sh backup.sh restore.sh upgrade.sh itest.sh cron.sh; do
  grep -q '\. "\$HERE/lib.sh"' "$s" && ok "$s nutzt lib.sh (DRY_RUN)" || bad "$s bindet lib.sh nicht ein"
done
if grep -nE 'DRY_RUN=\$\{DRY_RUN:-0\}|^DRY_RUN=0' ./*.sh; then bad "DRY_RUN=0 als Standard"; else ok "kein DRY_RUN=0 als Standard"; fi
grep -q 'WIEDERHERSTELLEN' restore.sh && ok "restore.sh Bestätigungswort" || bad "restore.sh ohne Bestätigungswort"
if grep -nE '(python|docker|mailcow|image)[^ ]*:latest\b|checkout[^#]*[[:space:]](master|main)\b|MAILCOW_TAG=(master|latest)' --exclude=selftest.sh ./*.sh versions.env; then bad "ungepinnte Version"
else ok "keine ungepinnten Versionen"; fi
grep -qE '^ITEST_PYTHON_IMAGE=python:[0-9]+\.[0-9]+\.[0-9]+-' versions.env && ok "Python-Image gepinnt" || bad "ITEST_PYTHON_IMAGE ungepinnt"
grep -qE '^DOCKER_CE_VERSION=[0-9]+\.[0-9]+\.[0-9]+$' versions.env && ok "Docker gepinnt" || bad "DOCKER_CE_VERSION ungepinnt"
if grep -rnE '(API_KEY|_PASS|RESTIC_PASSWORD)=[A-Za-z0-9+/]{16,}' . --include='*' | grep -v 'selftest.sh'; then bad "Geheimnis im Repo?"
else ok "keine Geheimnisse"; fi

# Golden-Vergleich dns-records.sh
if diff -u testdata/dns-records.example.net.txt <(STS_ID=202612140000 bash dns-records.sh example.net 203.0.113.10 2001:db8::10); then
  ok "dns-records.sh == Golden"; else bad "dns-records.sh weicht von testdata/dns-records.example.net.txt ab"; fi
for args in "x_y.de 1.2.3.4" "example.net 1.2.3.400" "example.net 1.2.3.4 nonsense" ""; do
  # shellcheck disable=SC2086
  if bash dns-records.sh $args >/dev/null 2>&1; then bad "dns-records.sh akzeptiert '$args'"; else ok "dns-records.sh lehnt '$args' ab"; fi
done
out=$(bash dns-records.sh example.net 203.0.113.10 -)
grep -q ' IN AAAA ' <<<"$out" && bad "ohne IPv6 trotzdem AAAA" || ok "ohne IPv6 kein AAAA"
grep -q '"v=spf1 ip4:203.0.113.10 -all"' <<<"$out" && ok "SPF ohne ip6" || bad "SPF ohne IPv6 falsch"

# lib.sh-Funktionen
# shellcheck source=lib.sh
. ./lib.sh
[ "$(dnsbl_name 203.0.113.10 zen.spamhaus.org)" = 10.113.0.203.zen.spamhaus.org ] && ok "dnsbl_name v4" || bad "dnsbl_name v4"
want="0.1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.8.b.d.0.1.0.0.2.zen.spamhaus.org"
[ "$(dnsbl_name 2001:db8::10 zen.spamhaus.org)" = "$want" ] && ok "dnsbl_name v6" || bad "dnsbl_name v6: $(dnsbl_name 2001:db8::10 zen.spamhaus.org)"
[ "$(ipv6_expand ::1)" = 00000000000000000000000000000001 ] && ok "ipv6_expand ::1" || bad "ipv6_expand ::1"
for t in 2026-07 2026-07a 2025-12b; do tag_ok "$t" && ok "tag_ok $t" || bad "tag_ok $t"; done
for t in master latest nightly 2026-13 26-07 2026-07-1 ""; do tag_ok "$t" && bad "tag_ok akzeptiert '$t'" || ok "tag_ok lehnt '$t' ab"; done
valid_ts_ip 100.101.102.103 && ok "valid_ts_ip" || bad "valid_ts_ip"
valid_ts_ip 100.128.0.1 && bad "valid_ts_ip 100.128" || ok "valid_ts_ip lehnt 100.128 ab"
[ "$(secret_mask API_KEY x)" = '***' ] && [ "$(secret_mask TZ x)" = x ] && ok "secret_mask" || bad "secret_mask"
grep -q '@@DOCKER_GW@@' nginx-site.ryhcc-restrict.custom && ok "nginx-Vorlage" || bad "nginx-Vorlage ohne Platzhalter"

if command -v shellcheck >/dev/null; then
  shellcheck -x ./*.sh && ok "shellcheck" || bad "shellcheck"
else printf 'SKIP  shellcheck nicht installiert\n'; fi
echo "== selftest: $F FAIL"
[ "$F" = 0 ]
