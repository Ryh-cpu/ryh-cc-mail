# Business-Mailserver (Mailcow) für RyhCC Mail – Betriebsskripte

Architektur und Entscheidungen: `docs/MAILSERVER.md`. Schritt-für-Schritt-Betrieb (Installation, Go-live, Störungen, Upgrade,
Rückbau): `docs/MAILSERVER-RUNBOOK.md`. **Noch nicht gegen einen echten Server ausgeführt** – geprüft sind nur Syntax,
shellcheck, Selbsttest und die DNS-Ausgabe gegen `core/ccm/dnscheck.py`. Der bestehende interne Mailcow des Ryh Communication
Centers wird nicht verwendet und nicht verändert.

## Dateien
| Datei | Läuft auf | Zweck |
|---|---|---|
| `versions.env` | – | gepinnte Versionen: `MAILCOW_TAG` (beim Einrichten eintragen), Docker, Python-Image für den Test |
| `lib.sh` | – | gemeinsame Hilfen (DRY_RUN, `.env` lesen ohne `source`, Mailcow-API vom Host, DNSBL, Sicherungsprüfung) |
| `preflight.sh` | Mailserver | Vorprüfung (liest nur): OS, RAM, Platte, Port 25 ausgehend (`nc -vz`), rDNS/FCrDNS, Sperrlisten, NTP, IPv6, Tailscale |
| `install.sh` | Mailserver | Installation: Pakete, Docker (gepinnt, Schlüssel geprüft), Mailcow-Tag, `mailcow.conf`, Firewall, Start, Konfiguration, Cron |
| `configure.sh` | Mailserver | `files` (Postfix/Dovecot/Rspamd/nginx), `platform` (Mail-Zone, DKIM, ops@/reports@, Aliasse), `ratelimits`, `dkim`, `verify` |
| `conf/*` | – | Vorlagen: `postfix-extra.cf`, `dovecot-extra.conf`, `rspamd-greylist.conf`, `rspamd-actions.conf`, MTA-STS-Policy |
| `nginx-site.ryhcc-restrict.custom` | – | Oberfläche/API/SOGo nur aus Tailnet und vom Host; öffentlich nur ACME, Autodiscover, Autoconfig, MTA-STS |
| `dns-records.sh` | überall | DNS-Einträge der Plattform-Domain und Beispiel je Kundendomain ausgeben (ändert nichts) |
| `cert-check.sh` | Mailserver | Zertifikatsablauf (Datei + 443/993/465/587/25 live) |
| `backup.sh` / `restore.sh` / `restore-test.sh` | Mailserver | Mailcow-Sicherung + restic extern / Wiederherstellung (Bestätigungswort) / monatlicher Test |
| `health.sh` | Mailserver | Zustand → `/var/lib/ryhcc-mailops/status.{json,txt}` (Warteschlange, Platte, Container, Zertifikat, DNSBL, Berichte, Sicherung) |
| `cron.sh` | Mailserver | Cronjobs: Sicherung 02:41, Test am 3., Zustand alle 5 Min., Ratelimits stündlich, Zertifikate täglich |
| `upgrade.sh` | Mailserver | gepinnten Tag anheben (Sicherung → Tag → Start → verify → itest) |
| `itest.sh` + `itest.py` | Mailserver | Integrationstest gegen den echten Mailcow (Testdomain, SMTP/IMAP/DKIM/Sieve/Kontingent/App-Passwort, Aufräumen) |
| `pull-status.sh` | ryh-ccmail-01 | Zustand per SSH (Tailscale, Zwangsbefehl) holen → `ccm.ops_event('mailserver', …)` |
| `transfer-secrets.sh` | ryh-ccmail-01 | API-Schlüssel, Master-Zugang, Sicherungs-Passwort verdeckt per `set-secret.sh` übernehmen |
| `selftest.sh` + `testdata/` | Entwickler/CI | Selbsttest ohne Server (Syntax, Regeln, Golden-Datei, Hilfsfunktionen, shellcheck) |

## Regeln
- Alle Skripte: `set -euo pipefail`, idempotent, **`DRY_RUN=1` ist Standard** (zeigt nur an); ausführen mit `DRY_RUN=0`.
  Ausnahmen, weil nur lesend: `preflight.sh`, `health.sh`, `cert-check.sh`, `dns-records.sh`, `restore-test.sh` (arbeitet in
  einem Wegwerfverzeichnis), `pull-status.sh`.
- Geheimnisse nur in `/opt/ryhcc-mailops/.env` (0600: `RESTIC_PASSWORD`, `OPS_MAILBOX_PASS`, `REPORTS_MAILBOX_PASS`) und in
  Mailcows eigener `mailcow.conf` (0600: `API_KEY`, `DOVECOT_MASTER_PASS`, DB-Passwörter). Nie im Repo, nie in Ausgaben.
- Versionen fest: `MAILCOW_TAG` (JJJJ-MM[x], nie master/latest), Docker `DOCKER_CE_VERSION`, Python-Image mit Patch-Version.
- Öffentlich nur 25, 465, 587, 993, 80, 443 (nginx-Sperre). SSH, Admin-Oberfläche, API, Rspamd-UI nur über Tailscale.
- Mailcow-Dateien werden nie verändert; eigene Dateien nur dort, wo Mailcow sie vorsieht (`extra.cf`, `extra.conf`,
  `override.d/`, `site.*.custom`) und mit Kennzeichen „RyhCC Mail“ in den ersten Zeilen (fremde Dateien → Abbruch).

## Selbsttest (ohne Server)
```bash
bash deploy/mailcow/selftest.sh
```
`core/tests/test_mailserver_scripts.py` prüft im Test-Image (nur `core/`) die eingebettete Golden-Ausgabe gegen `dnscheck.py`;
mit `-v <repo>/deploy:/deploy:ro` (CI-Patch `docs/patches/mailops-ci.patch`) zusätzlich Skriptausgabe und Regeln.
