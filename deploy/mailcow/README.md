# Business-Mailserver (Mailcow) für RyhCC Mail

Architektur, DNS, Abgleich und offene Punkte: `docs/MAILSERVER.md`. **Noch nicht eingerichtet; nichts hier wurde gegen einen
echten Server ausgeführt.** Der bestehende interne Mailcow des Ryh Communication Centers wird nicht verwendet und nicht verändert.

## Dateien
| Datei | Zweck |
|---|---|
| `install.sh` | idempotenter Ablauf: Port-25-Test, Docker-Einstellung, Mailcow in fester Version, `mailcow.conf`, nginx-Sperre, Firewall, Start, tägliche Sicherung. Standard `DRY_RUN=1` (zeigt nur an). |
| `nginx-site.ryhcc-restrict.custom` | Oberfläche/API/SOGo nur aus dem Tailnet; öffentlich nur ACME, Autodiscover, Autoconfig, MTA-STS |

## Voraussetzungen (vor dem Kauf klären)
1. **Eigener Server** (nicht ryh-ccmail-01): ≥ 4 vCPU, ≥ 8 GB RAM, SSD nach Tarif-Speicher + 30 %, Debian 12 / Ubuntu 24.04.
2. **Port 25 ein- und ausgehend offen.** Hetzner Cloud sperrt ausgehend 25/465 standardmäßig (Freischaltung auf Antrag, frühestens
   nach der ersten bezahlten Rechnung). Anbieter/Tarif wählen, der Port 25 freigibt, und das **schriftlich** bestätigen lassen.
3. **rDNS/PTR selbst setzbar** für IPv4 und IPv6: PTR = `mx1.mail.<plattform-domain>`, A/AAAA zurück auf dieselbe IP.
4. **Saubere IPs:** Spamhaus ZEN, Barracuda, SpamCop, UCEPROTECT L1 prüfen; belastete IPs tauschen lassen.
5. Tailscale auf dem neuen Server und auf `ryh-ccmail-01` (gleiches Tailnet, ACL: nur ryh-ccmail-01 und Admin-Geräte → Port 443).
6. **Mailcow-Version festlegen:** Release-Tags von `mailcow/mailcow-dockerized` heißen nach Jahr-Monat, ggf. mit Buchstaben
   (Format `JJJJ-MM` bzw. `JJJJ-MMx`). Beim Einrichten den aktuellen stabilen Tag aus den Releases wählen, in `install.sh`-Aufruf und
   hier eintragen: **gepinnt: `<pinned tag>` (bei Installation festlegen)**. Updates nur bewusst über `update.sh` mit neuem Tag,
   vorher Sicherung und Prüfung der API-Endpunkte (`docs/MAILSERVER.md` Abschnitt 7).

Port-25-Prüfung vom neuen Server:
```bash
timeout 8 bash -c 'exec 3<>/dev/tcp/gmail-smtp-in.l.google.com/25' && echo offen || echo GESPERRT
```

## Ablauf
```bash
# Durchsicht (ändert nichts):
MAILCOW_TAG=<tag> MAIL_HOSTNAME=mx1.mail.<plattform-domain> CCMAIL_TS_IP=100.x.y.z bash install.sh
# Ausführen:
DRY_RUN=0 MAILCOW_TAG=<tag> MAIL_HOSTNAME=mx1.mail.<plattform-domain> CCMAIL_TS_IP=100.x.y.z bash install.sh
```
Danach in der Mailcow-Oberfläche (nur über Tailscale): Admin-Passwort ändern, 2FA aktivieren, Lese-/Schreib-API-Schlüssel prüfen
(`API_KEY` in `mailcow.conf`, `API_ALLOW_FROM` = Tailscale-IP von ryh-ccmail-01). Den Schlüssel **verdeckt** auf ryh-ccmail-01 setzen
(`set-secret.sh MAILCOW_API_KEY` nach Einspielen von `docs/patches/domains-integration.patch`), nie in Chat/Ticket/Repo.

## Härtungsliste (vor dem ersten Kunden abhaken)
- [ ] Port 25 aus- und eingehend geprüft; PTR v4/v6 = Hostname; FCrDNS ok
- [ ] IPs auf keiner Sperrliste; Google Postmaster Tools, Microsoft SNDS/JMRP für die IPs eingerichtet
- [ ] `https://mx1…/` und `/api/v1/get/domain/all` von außen → 403; aus dem Tailnet erreichbar
- [ ] `https://autodiscover.<testdomain>/autodiscover/autodiscover.xml` und `/.well-known/mta-sts.txt` von außen erreichbar
- [ ] SOGo nicht gestartet (`SKIP_SOGO=y`), `docker compose ps` ohne sogo
- [ ] POP3, IMAP ohne TLS, Sieve nur an 127.0.0.1 (von außen `nc -vz host 110/143/4190` scheitert)
- [ ] Docker `"userland-proxy": false` (sonst sieht nginx keine echten IPs)
- [ ] Admin-Passwort geändert, 2FA für alle Admins, keine Domain-Admins außer bei Bedarf
- [ ] API-Schlüssel nur Lesen/Schreiben für RyhCC Mail, `API_ALLOW_FROM` gesetzt, kein Nur-Lese-Schlüssel ungenutzt offen
- [ ] Ratelimit je Domain (Start 500/h) und je Postfach (Start 100/h) in Mailcow aktiv; Rspamd-Ausgangsprüfung an
- [ ] Postsrsd/SRS für Weiterleitungen geprüft (sonst externe Weiterleitung in RyhCC Mail ausgeschaltet lassen)
- [ ] ClamAV läuft, Rspamd-Webinterface nur Tailnet, Watchdog-Mail an Betreiber
- [ ] tägliche Sicherung (`/etc/cron.d/mailcow-backup`) läuft; Rücksicherung einmal in Testumgebung geprobt; Kopie extern verschlüsselt
- [ ] Unattended-Upgrades für das Betriebssystem; Mailcow-Updates nur bewusst
- [ ] `abuse@` und `postmaster@` der Plattform-Domain existieren und werden gelesen
- [ ] Plattform-SPF `spf.mail.<plattform-domain>` mit ip4/ip6 veröffentlicht; `CCM_MAIL_HOST`, `CCM_MAIL_SPF_INCLUDE` gesetzt
- [ ] alle API-Aufrufe aus `docs/MAILSERVER.md` Abschnitt 7 einmal gegen die gepinnte Version geprüft (Testdomain)
- [ ] Testmail an Gmail/Outlook: SPF, DKIM, DMARC `pass`; mail-tester.com ≥ 9/10
