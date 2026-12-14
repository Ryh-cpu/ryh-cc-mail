# RyhCC Mail – Betriebshandbuch Business-Mailserver (Mailcow)

Stand: 2026-12-14. **Der Server existiert noch nicht. Alles hier ist vorbereitet, aber noch nie gegen einen echten Server
gelaufen.** Geprüft sind Syntax, shellcheck, der Selbsttest (`deploy/mailcow/selftest.sh`) und die DNS-Ausgabe gegen
`core/ccm/dnscheck.py` (`core/tests/test_mailserver_scripts.py`). Architektur und Entscheidungen: `docs/MAILSERVER.md`.
Skripte: `deploy/mailcow/` (Übersicht in der README dort).

Begriffe: **Mailserver** = neuer, eigener Mailcow-Host (Tailscale-Name z. B. `ryh-mail-01`). **ryh-ccmail-01** = App-Server von
RyhCC Mail. **Plattform-Domain** `D` = Domain des Betreibers; die Mail-Zone ist `mail.D`, der Mail-Host `mx1.mail.D`.
**Lars** = Inhaber; Schritte mit „Lars“ kann nur er erledigen (Konten, Verträge, Anmeldungen).

Alle Skripte zeigen standardmäßig nur an (`DRY_RUN=1`). Erst nach Durchsicht der Ausgabe mit `DRY_RUN=0` wiederholen.

---

## 1. Installation (Reihenfolge)

| # | Schritt | Wer | Befehl / Ort |
|---|---|---|---|
| 1 | Server bestellen: ≥ 4 vCPU, ≥ 8 GB RAM, SSD (Tarif-Speicher + 30 % + lokale Sicherungen), Debian 12 oder Ubuntu 24.04, **eigene öffentliche IPv4 + IPv6**, **Port 25 ein-/ausgehend offen** (schriftlich bestätigen lassen), PTR selbst setzbar | Lars | Anbieter |
| 2 | Antrag auf Freischaltung Port 25 ausgehend (falls der Anbieter sperrt, z. B. Hetzner Cloud: nach erster bezahlter Rechnung) | Lars | Anbieter-Support |
| 3 | Reverse DNS: PTR IPv4 und IPv6 → `mx1.mail.D` | Lars | Anbieter-Konsole |
| 4 | DNS beim Registrar von `D`: mindestens `mx1.mail.D` A/AAAA (Rest folgt in Schritt 10) | Lars | Registrar |
| 5 | Tailscale installieren und anmelden; Anmeldung im Tailscale-Admin **bestätigen**; ACL: nur ryh-ccmail-01 und Admin-Geräte → Mailserver | Lars (Bestätigung) / Betrieb | `curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg` … (Paketquelle, nicht Install-Skript) |
| 6 | Repo-Ordner auf den Mailserver kopieren (von ryh-ccmail-01 über Tailscale) | Betrieb | `scp -r /opt/ryh-ccmail/repo/deploy/mailcow root@ryh-mail-01:/root/mailcow-setup` |
| 7 | Vorprüfung – **muss ohne FAIL durchlaufen** (rDNS darf noch fehlen, Port 25 nie) | Betrieb | `MAIL_HOSTNAME=mx1.mail.D bash /root/mailcow-setup/preflight.sh` |
| 8 | Mailcow-Tag wählen (aktueller stabiler Release, Format `JJJJ-MM[x]`), in `deploy/mailcow/versions.env` eintragen und committen | Betrieb | <https://github.com/mailcow/mailcow-dockerized/releases> |
| 9 | Durchsicht und Installation | Betrieb | `PLATFORM_DOMAIN=D CCMAIL_TS_IP=100.x.y.z MAILCOW_TAG=… RESTIC_REPOSITORY=sftp:… OPS_FORWARD_TO=… WATCHDOG_EMAIL=… ACME_CONTACT=… bash install.sh` → prüfen → mit `DRY_RUN=0` |
| 10 | DNS der Plattform-Domain vollständig eintragen (Ausgabe kopieren); DKIM der Mail-Zone nachtragen | Lars (Registrar) | `bash dns-records.sh D <ipv4> <ipv6>`, `bash configure.sh dkim` |
| 11 | Statusabruf einrichten | Betrieb | ryh-ccmail-01: `bash deploy/mailcow/pull-status.sh keygen` → Mailserver: `MAILOPS_PULL_PUBKEY='ssh-ed25519 …' DRY_RUN=0 bash install.sh` |
| 12 | Patches einspielen: `mailops-set-secret`, `mailops-compose`, `mailops-cron` (und `mailops-ci`) | Integrator | `git apply docs/patches/mailops-*.patch` |
| 13 | Geheimnisse verdeckt übernehmen | Betrieb | ryh-ccmail-01: `MAILOPS_HOST=ryh-mail-01 bash deploy/mailcow/transfer-secrets.sh` → `DRY_RUN=0` |
| 14 | Variablen in `/opt/ryh-ccmail/.env`: `MAILOPS_HOST`, `MAILOPS_TS_IP`, `MAILCOW_API_URL=https://mx1.mail.D`, `CCM_MAIL_HOST`, `CCM_MAIL_SPF_INCLUDE`, `CCM_DMARC_RUA`, `CCM_TLSRPT_RUA`; `up -d api worker`; `bash deploy/cron.sh` | Betrieb | |
| 15 | Integrationstest | Betrieb | Mailserver: `DRY_RUN=0 bash itest.sh`, danach mit `ITEST_EXTERNAL_RCPT=check-auth@verifier.port25.com` |
| 16 | Mailcow-API-Endpunkte aus `docs/MAILSERVER.md` Abschnitt 7 gegen die gepinnte Version prüfen (Testdomain); Befunde in `core/ccm/mailcow.py` nachziehen | Entwicklung | Swagger der Instanz unter `https://mx1.mail.D/api` (nur Tailnet) |
| 17 | Go-live-Liste (Abschnitt 3) abhaken | Betrieb + Lars | |
| 18 | Feedback-Loops/Postmaster-Konten anlegen (Google Postmaster Tools, Microsoft SNDS + JMRP, Yahoo CFL) für `mail.D` und die IPs | Lars (Konten) | Abschnitt 6 |

**Hinweise zur Installation**
- `generate_config.sh` von Mailcow kann je nach Version nachfragen; `install.sh` übergibt Hostname/Zeitzone/Zweig über die
  Umgebung und bricht ab, wenn trotzdem gefragt wird. Dann einmal von Hand `cd /opt/mailcow-dockerized && ./generate_config.sh`
  (Hostname `mx1.mail.D`, Zeitzone, Zweig `master`) und `install.sh` erneut starten – es setzt die übrigen Werte idempotent.
- `install.sh` bricht ab, wenn du nicht über Tailscale angemeldet bist (sonst sperrt die Firewall SSH). Notfallzugang:
  Konsole des Anbieters. Übergangsweise `SSH_PUBLIC=1`.
- Docker veröffentlicht Ports an ufw vorbei. Deshalb sind POP3/IMAP ohne TLS/Sieve/Doveadm/SQL/Redis in `mailcow.conf`
  an `127.0.0.1` gebunden; Oberfläche und API sperrt nginx (`site.ryhcc-restrict.custom`). `configure.sh verify` prüft beides.

## 2. Nach der Installation – was wo liegt

| Was | Wo | Rechte |
|---|---|---|
| Mailcow | `/opt/mailcow-dockerized` (Tag aus `versions.env`) | `mailcow.conf` 0600 |
| Instanz-Einstellungen + `RESTIC_PASSWORD`, Postfach-Passwörter ops@/reports@ | `/opt/ryhcc-mailops/.env` | 0600 root |
| Skripte | `/opt/ryhcc-mailops/scripts` (Kopie von `deploy/mailcow`) | root |
| Zustand, letzte Sicherung/Test | `/var/lib/ryhcc-mailops/{status.json,status.txt,backup.last,restoretest.last}` | lesbar, keine Geheimnisse |
| Protokolle | `/var/log/ryhcc-mailops/*.log` (logrotate wöchentlich, 8 Wochen) | root |
| lokale Sicherungen | `/srv/mailcow-backup/mailcow-*` (3 Tage) | 0700 |
| externe Sicherung | restic-Repository `RESTIC_REPOSITORY` (verschlüsselt) | Passwort zusätzlich auf ryh-ccmail-01 (`MAILOPS_RESTIC_PASSWORD`) und in Lars' Passwortmanager |

**Mail-Zone der Plattform** (`configure.sh platform`): Domain `mail.D` in Mailcow mit DKIM; Postfächer `ops@mail.D` (Betrieb)
und `reports@mail.D` (DMARC-/TLS-Berichte); Aliasse `postmaster@`, `abuse@` → ops@ (+ `OPS_FORWARD_TO`), `dmarc-reports@`,
`tls-reports@` → reports@. `*._report._dmarc.mail.D` erlaubt DMARC-Berichte der Kundendomains an diese Adresse.
`abuse@D` und `postmaster@D` der Hauptdomain liegen beim bisherigen Mailanbieter von `D` und müssen dort existieren.

**Dovecot-Master-Benutzer** (Webmail-Gateway/Migration): `DOVECOT_MASTER_USER=ryhcc-webmail`, Passwort zufällig in
`mailcow.conf`. Auf ryh-ccmail-01 als `CCM_IMAP_MASTER_USER`/`CCM_IMAP_MASTER_PASS` (nur über `transfer-secrets.sh`).
Anmeldung als `<postfach>*<master>` – welche Form die gepinnte Version erwartet (`…*ryhcc-webmail` oder
`…*ryhcc-webmail@mailcow.local`), meldet `itest.sh` (`imap_master_user`). Das Gateway verbindet sich über Tailscale
(`extra_hosts` aus `mailops-compose.patch`). Risiko: IMAPS 993 ist öffentlich, der Master-Zugang daher nur durch das lange
Zufallspasswort geschützt (Dovecot-Master in Mailcow kennt keine IP-Bindung). Passwort nie außerhalb der zwei `.env`-Dateien;
bei Verdacht sofort neu setzen (Abschnitt 8.1).

## 3. Go-live-Checkliste (vor dem ersten Kunden)

- [ ] `preflight.sh` ohne FAIL; PTR v4/v6 = `mx1.mail.D`, FCrDNS ok; IPs auf keiner Sperrliste
- [ ] Port 25 eingehend von außen: `nc -vz -w 5 mx1.mail.D 25` (von ryh-ccmail-01) → offen; 110/143/4190 → zu
- [ ] Von außen (nicht Tailnet): `curl -s -o /dev/null -w '%{http_code}' https://mx1.mail.D/` → `403`, ebenso `/api/v1/get/status/version`, `/rspamd/`, `/SOGo/`
- [ ] Von außen erreichbar: `https://mta-sts.mail.D/.well-known/mta-sts.txt` (Policy mit `mx: mx1.mail.D`), `https://autoconfig.mail.D/mail/config-v1.1.xml`
- [ ] Aus dem Tailnet: Mailcow-Oberfläche erreichbar; **Admin-Passwort geändert, 2FA für alle Admins**; keine Domain-Admins
- [ ] `configure.sh verify` ohne FAIL (nginx-Sperre eingebunden, `extra.cf` wirksam, SOGo aus, Ports an 127.0.0.1, userland-proxy aus)
- [ ] `itest.sh` ohne FAIL; extern (port25-Prüfpostfach): SPF, DKIM, DMARC `pass`
- [ ] Testmail an Gmail und Outlook.com aus `ops@mail.D`: Header `spf=pass dkim=pass dmarc=pass`, Posteingang (nicht Spam); mail-tester.com ≥ 9/10
- [ ] Erste Sicherung gelaufen (`backup.last` ok, `offsite=yes`); `restore-test.sh` einmal von Hand ok
- [ ] `health.sh --print` overall `ok`; auf ryh-ccmail-01 kommt `pull-status.sh pull` durch (Betreiberkonsole zeigt keine `mailserver`-Fehler)
- [ ] Mailcow-Watchdog-Mails kommen an (`WATCHDOG_EMAIL`)
- [ ] `abuse@mail.D`, `postmaster@mail.D` zugestellt und gelesen (`OPS_FORWARD_TO`); `abuse@D` existiert
- [ ] Google Postmaster Tools (Domain `mail.D` verifiziert), Microsoft SNDS + JMRP (IPs), Yahoo CFL beantragt
- [ ] SRS-Stand bekannt (`configure.sh verify` → `srs`): ohne SRS bleibt externe Weiterleitung in RyhCC Mail für alle Organisationen aus
- [ ] Mailcow-API-Endpunkte (MAILSERVER.md 7) gegen die gepinnte Version geprüft
- [ ] Warm-up-Plan (Abschnitt 4) mit Lars abgestimmt; erste Kundendomain nur nach Lars' ausdrücklicher Freigabe

## 4. Warm-up neuer IPs

Neue IPs haben keinen Ruf. Große Anbieter drosseln oder sortieren in Spam, wenn plötzlich viel kommt. Business-Mail (1:1) ist
unkritischer als Newsletter – Massenversand läuft ohnehin nie über diesen Server (Resend).

| Woche | Erlaubt | Ratelimit je Domain (`RL_DOMAIN`) | Bedingung zum Weitergehen |
|---|---|---|---|
| 1 | nur Betreiber/Testpostfächer, Mails an bekannte Empfänger mit Antworten | 50/h | keine Sperrliste, Google Postmaster „Reputation“ nicht „Bad“ |
| 2 | erste Kundendomain (kleine Organisation) | 100/h | Bounce-Rate < 2 %, keine Beschwerden über JMRP/CFL |
| 3–4 | weitere Domains schrittweise | 200/h | DMARC-Berichte sauber (`reports@`) |
| ab 5 | Normalbetrieb | 500/h (Postfach 100/h) | – |

`RL_DOMAIN`/`RL_MAILBOX` in `/opt/ryhcc-mailops/.env` setzen; `configure.sh ratelimits` setzt nur, wo noch nichts steht –
für eine Absenkung bestehender Werte in der Mailcow-Oberfläche (Tailnet) anpassen. Keine Kaltakquise, keine gekauften Listen
über Business-Postfächer (AGB der Organisationen). Täglich in Woche 1–4: Google Postmaster, SNDS, `health.sh --print`.

## 5. Überwachung und Alarmschwellen

`health.sh` (alle 5 Min.) schreibt `status.json`/`status.txt`. ryh-ccmail-01 holt `status.txt` alle 5 Min. per SSH über
Tailscale als Benutzer `mailops`, dessen Schlüssel nur `cat status.txt` darf (`restrict,command=…`), und trägt Warnungen und
Fehler als `ccm.ops_event('mailserver', code, NULL, level)` in die Betreiberkonsole ein. Kein neuer Endpunkt, kein Port.
Zusätzlich: Mailcow-Watchdog (Mail an `WATCHDOG_EMAIL`).

| Code | Stufe | Schwelle | Erste Reaktion |
|---|---|---|---|
| `status_unreachable` / `status_stale` | Fehler / Warnung | kein Abruf / Stand > 15 Min. (> 60 Min. Fehler) | Tailscale beider Seiten, `systemctl status cron`, Server erreichbar? |
| `mailcow_down`, `container_down:<dienst>`, `container_unhealthy:<dienst>` | Fehler | sofort | `docker compose ps`, `docker compose logs --tail 200 <dienst>`, `docker compose up -d` |
| `queue_total` | Info / Warnung / Fehler | 100 / 500 | Abschnitt 8.2 (Spam?) oder Zielstörung |
| `queue_deferred`, `queue_deferred_age_h` | Warnung / Fehler | 50 / 200 Mails; 12 h / 48 h | `postqueue -p`, Ursache je Zieldomain (Sperre? DNS?) |
| `disk_used:<pfad>` | Warnung / Fehler | 80 % / 90 % | lokale Sicherungen (`LOCAL_BACKUP_DAYS`), Docker-Images (`docker image prune`), Platte vergrößern |
| `cert_expiring`, `cert_unreachable`, `cert_file_missing` | Warnung / Fehler | < 21 / < 7 Tage | `docker compose logs acme-mailcow`; DNS der Zusatznamen; `docker compose restart acme-mailcow` |
| `dnsbl_listed:<liste>` | Fehler (UCEPROTECT: Warnung) | gelistet | Abschnitt 7 |
| `reports_none_7d`, `reports_mailbox_full` | Warnung | 0 Berichte in 7 Tagen (nach 14 Tagen Betrieb) / > 80 % | DNS `_dmarc`/`*._report._dmarc`, Postfach leeren/auswerten |
| `backup_failed`, `backup_stale`, `backup_never` | Fehler | Fehlschlag / > 26 h | `/var/log/ryhcc-mailops/backup.log`, Platz, restic-Ziel |
| `backup_offsite_missing` | Warnung | kein `RESTIC_REPOSITORY` | Ziel einrichten |
| `restore_test_failed` / `restore_test_stale` | Fehler / Warnung | Fehlschlag / > 40 Tage | `restore-test.log`; Sicherung sofort neu prüfen |
| `mailcow_version_drift` | Warnung | Tag ≠ `versions.env` | ungeplantes Update? `git -C /opt/mailcow-dockerized describe --tags` |
| `time_not_synced` | Warnung | NTP aus | `timedatectl`, `systemctl restart systemd-timesyncd` |

## 6. Missbrauch (Abuse) bearbeiten

1. Eingang: `abuse@mail.D` (→ ops@ und `OPS_FORWARD_TO`), Feedback-Loops (JMRP/CFL berichten an eine dort hinterlegte
   Adresse – `abuse@mail.D` angeben), Spamhaus/Barracuda-Hinweise, Hinweise von Kunden.
2. Innerhalb von 24 h (bei laufendem Spamversand sofort, Abschnitt 8.2): Absenderadresse/Postfach aus den Headern bestimmen
   (`Authenticated sender`, `Received` mit SASL-Benutzer), in Mailcow-Protokollen bestätigen:
   `docker compose logs postfix-mailcow --since 24h | grep 'sasl_username=<postfach>'` (Ausgabe nicht weitergeben).
3. Einordnen: kompromittiertes Postfach (8.1), Missbrauch durch die Organisation selbst (Domain sperren:
   `SELECT ccm.mail_domain_suspend('kunde.vn','<name>',true,'<grund>')`, Organisation informieren), Fehlalarm (Antwort).
4. Dem Meldenden kurz antworten (ohne Kundendaten), Vorgang mit Datum, Postfach, Maßnahme im Betriebsprotokoll festhalten.

## 7. Sperrlisten-Delisting

1. Welche Liste, welche IP: `health.sh --print`, `preflight.sh` (Abschnitt Sperrlisten), Rückgabecode der Liste notieren.
2. **Erst Ursache beheben** (kompromittiertes Postfach, offene Weiterleitung, Spam in der Warteschlange – Abschnitt 8.2).
   Ein Delisting ohne Ursachenbehebung führt zur erneuten, längeren Listung.
3. Austragen:
   - Spamhaus (ZEN = SBL/XBL/CSS/PBL): <https://check.spamhaus.org/> – IP prüfen, Anweisungen folgen. PBL bei eigener Server-IP
     mit korrektem PTR: Austragung beantragen. CSS/XBL: Ursache (Bot/kompromittiert) angeben.
   - Barracuda: <https://www.barracudacentral.org/rbl/removal-request> (Formular, 12–24 h).
   - SpamCop: läuft nach 24 h ohne neue Meldungen von selbst aus; <https://www.spamcop.net/bl.shtml>.
   - UCEPROTECT L1: läuft nach 7 Tagen aus; bezahlte Expressaustragung **nicht** nutzen. L2/L3 betreffen den Anbieter-Bereich.
   - Microsoft (Outlook.com-Ablehnungen `S3150`/`5.7.1`): <https://sender.office.com/> ; Google: Postmaster Tools, ggf.
     Kontaktformular für Absender.
4. Während der Listung: betroffene Kunden informieren; dringende Mails ggf. über einen anderen Weg (Smarthost des Anbieters nur
   nach Absprache mit Lars).
5. Erledigung festhalten; `rm /var/lib/ryhcc-mailops/dnsbl.cache` erzwingt sofortige Neuprüfung.

## 8. Störfälle

### 8.1 Kompromittiertes Postfach (Passwort/App-Passwort gestohlen)
1. **Sofort Versand stoppen** (Mailcow, Tailnet-Oberfläche): Postfach → Bearbeiten → „Aktiv“ aus bzw. „Senden nicht erlaubt“;
   alle App-Passwörter des Postfachs löschen. Wirkt in Sekunden.
2. **Gleichzeitig in RyhCC Mail** (sonst setzt ein späterer Abgleich den Zustand zurück): Organisation (owner/admin) setzt
   das Postfach auf `disabled` (`PATCH /api/mail/mailboxes/{id}` `{"status":"disabled"}`) und widerruft alle App-Passwörter.
   Reagiert die Organisation nicht: Domain sperren (`ccm.mail_domain_suspend`).
3. Warteschlange von Mails dieses Absenders befreien:
   `cd /opt/mailcow-dockerized && docker compose exec -T postfix-mailcow postqueue -j | jq -r 'select(.sender=="<adresse>") | .queue_id' | docker compose exec -T postfix-mailcow postsuper -d -`
4. Prüfen: Weiterleitungen/Sieve-Regeln des Postfachs (Angreifer legen gern Weiterleitungen an) – in RyhCC Mail und Mailcow.
5. Neue App-Passwörter erst, wenn der Benutzer seine Geräte geprüft hat. Sperrlisten prüfen (Abschnitt 7).
6. Bei Verdacht auf den Master-Zugang: `DOVECOT_MASTER_PASS` in `mailcow.conf` neu (`openssl rand -hex 24`),
   `docker compose up -d dovecot-mailcow`, Datei nach `/opt/ryhcc-mailops/transfer/CCM_IMAP_MASTER_PASS` legen, `rm /var/lib/ryhcc-mailops/transfer.done`
   und `transfer-secrets.sh` erneut ausführen. Gleiches Vorgehen für `API_KEY` (dann `docker compose restart php-fpm-mailcow`).

### 8.2 Ausgehender Spam / Warteschlange läuft voll
1. `health.sh --print`; `docker compose exec postfix-mailcow postqueue -p | tail`; Top-Absender:
   `docker compose exec -T postfix-mailcow postqueue -j | jq -r .sender | sort | uniq -c | sort -rn | head`
2. Verursacher wie 8.1 sperren; Mails des Verursachers löschen (8.1 Schritt 3).
3. Ratelimit der Domain vorübergehend senken (Mailcow-Oberfläche, Domain → Ratelimit).
4. Ist eine Weiterleitung die Ursache (eingehender Spam wird extern weitergeleitet): Weiterleitung in RyhCC Mail entfernen;
   externe Weiterleitung für die Organisation ausschalten.
5. Sperrlisten prüfen, Delisting (Abschnitt 7) erst nach leerer Warteschlange.

### 8.3 Mailserver ausgefallen / defekt
- Eingehende Mails: andere Server versuchen bis zu 5 Tage erneut zuzustellen – kein Mailverlust bei Ausfällen < 4 Tage.
- Kurzer Ausfall: `docker compose up -d`, `health.sh --print`. Platte voll: Abschnitt 5 `disk_used`.
- Server verloren: Ersatzserver nach Abschnitt 9.3.

### 8.4 Zertifikat abgelaufen
`docker compose logs --tail 200 acme-mailcow`; häufige Ursachen: Port 80 von außen nicht erreichbar (ACME-HTTP-Prüfung),
DNS von `mx1.mail.D` zeigt nicht auf den Server, Let's-Encrypt-Ratelimit. Zusatznamen (`mta-sts.*`, `autodiscover.*` je Domain),
deren DNS (noch) nicht auf den Server zeigt, lässt der acme-Container weg – dann fehlt nur dieser Name im Zertifikat. Danach `docker compose restart
acme-mailcow` und `cert-check.sh`.

## 9. Sicherung und Wiederherstellung

**Ablauf:** täglich 02:41 `backup.sh` → Mailcow-Hilfsskript der gepinnten Version (`backup all`: vmail, crypt, redis, rspamd,
postfix, mysql, `mailcow.conf`) nach `/srv/mailcow-backup` (3 Tage), Integritätsprüfung, dann verschlüsselt mit restic an
`RESTIC_REPOSITORY` (14 täglich / 8 wöchentlich / 12 monatlich; sonntags prune + check). Monatlich (3., 05:23) `restore-test.sh`:
`restic check --read-data-subset=10%`, neuesten Snapshot in ein Wegwerfverzeichnis zurückholen, Archive testen (zstd/gzip -t),
Maildir-Struktur je Postfach (cur/new/tmp, `dovecot-uidlist`), Postfachzahl gegen Mailcow; danach löschen.

**RPO 24 h** (Mails, die nach der letzten Sicherung eingingen und dann verloren gehen; eingehende Mails während eines Ausfalls
gehen nicht verloren, sie werden nachgeliefert). **RTO 4 h** für einen Ersatzserver (bestellen ~1 h, Installation ~1 h,
Rücksicherung abhängig von Datenmenge, ~1 h je 50 GB über das Netz). Einzelnes Postfach: ~30 Min.

Hinweise: Mails liegen mit Dovecot `mail_crypt` verschlüsselt; Schlüssel (`crypt`) und Inhalte (`vmail`) müssen aus derselben
Sicherung stammen. Dovecot-Indizes sind nicht gesichert (eigenes Volume) und werden beim ersten Zugriff neu aufgebaut.

### 9.1 Einzelne gelöschte Mails/Ordner eines Postfachs
Mailcow kann Postfachinhalte nicht einzeln zurückspielen. Vorgehen: Sicherung in Wegwerfverzeichnis holen
(`restic restore <id> --target /var/tmp/x`), `vmail` daraus auf einen **separaten Test-Mailcow** zurückspielen oder an den
Mailcow-Support verweisen. Bis eine Exportfunktion existiert (MAILSERVER.md 6): nur bei begründetem Bedarf und mit Lars.

### 9.2 Ganzer Server (gleicher Host, z. B. nach Fehlbedienung)
```bash
cd /opt/ryhcc-mailops/scripts
bash restore.sh /srv/mailcow-backup/mailcow-<zeit> WIEDERHERSTELLEN           # Durchsicht
DRY_RUN=0 bash restore.sh /srv/mailcow-backup/mailcow-<zeit> WIEDERHERSTELLEN # legt vorher pre-restore an, dann interaktiv: Sicherung wählen, 'all'
```

### 9.3 Ersatzserver (Server verloren)
1. Neuen Server wie Abschnitt 1, Schritte 1–7 (gleiches `MAIL_HOSTNAME`; neue IP → PTR, A/AAAA, `spf.mail.D` anpassen,
   TTL vorher senken, falls möglich).
2. `/opt/ryhcc-mailops/.env` mit `RESTIC_REPOSITORY` und `RESTIC_PASSWORD` anlegen (Passwort von ryh-ccmail-01
   `MAILOPS_RESTIC_PASSWORD` oder aus Lars' Passwortmanager – nie über Chat).
3. `install.sh` mit **demselben `MAILCOW_TAG`** wie in der Sicherung (`mailcow.conf`/Release-Notizen) und `DRY_RUN=0`.
4. `DRY_RUN=0 SKIP_PRE_BACKUP=1 bash restore.sh restic:latest WIEDERHERSTELLEN` → im Hilfsskript `all` wählen.
   Die `mailcow.conf` der Sicherung liegt nur zum Vergleich im Sicherungsverzeichnis; der Ersatzserver behält seine eigene
   (neuer `API_KEY`, neues `DOVECOT_MASTER_PASS`, aktuelle Tailscale-IP in `API_ALLOW_FROM`). Ob die gepinnte Version beim
   Zurückspielen doch etwas aus der alten `mailcow.conf` übernimmt, beim ersten Wiederherstellungstest prüfen und hier festhalten.
5. `configure.sh verify`, `itest.sh`, `health.sh --print`; auf ryh-ccmail-01 `transfer-secrets.sh` erneut (neue Schlüssel),
   `MAILOPS_TS_IP` anpassen, `up -d api worker`; Host-Schlüssel des Mailservers für den Statusabruf erneuern
   (`ssh-keygen -R <host> -f /root/.ssh/known_hosts.ryhcc-mailops`).
6. Der Abgleich-Worker legt Postfächer, die nach der Sicherung angelegt wurden, neu an (leer).

## 10. Upgrade (neuer Mailcow-Tag)

Monatlich Release-Notizen prüfen; Sicherheitsupdates innerhalb einer Woche einspielen, sonst bündeln.
1. Release-Notizen des Ziel-Tags lesen (Änderungen an API, `mailcow.conf`, Dovecot/Postfix/Rspamd, bekannte Probleme).
2. `MAILCOW_TAG=<neu> bash upgrade.sh` (Durchsicht: zeigt neue `mailcow.conf`-Schlüssel und Änderungen an `docker-compose.yml`).
3. Wartungsfenster (nachts, ~15 Min. ohne IMAP/SMTP; eingehende Mails werden nachgeliefert):
   `MAILCOW_TAG=<neu> DRY_RUN=0 bash upgrade.sh` – Sicherung `pre-upgrade`, Checkout, Pull/Start, `configure.sh files/verify`, `itest.sh`.
4. API-Endpunkte (MAILSERVER.md 7) mit der Testdomain prüfen; RyhCC Mail Abgleich beobachten (`last_error` in `ccm.mail_*`).
5. `MAILCOW_TAG` in `deploy/mailcow/versions.env` committen.

**Zurücknehmen** (itest FAIL oder Störung): `MAILCOW_TAG=<alt> DRY_RUN=0 bash upgrade.sh` (Checkout alter Tag) – reicht, wenn sich das
Datenbankschema nicht geändert hat. Sonst: alter Tag + `restore.sh /srv/mailcow-backup/<pre-upgrade> WIEDERHERSTELLEN` (Teile
`mysql`, `redis`; vmail nur bei Bedarf). Mails seit dem Upgrade bleiben im vmail-Volume erhalten, solange vmail nicht zurückgespielt wird.

Docker-Upgrade: `DOCKER_CE_VERSION` in `versions.env` anheben, `DOCKER_UPGRADE=1 DRY_RUN=0 bash install.sh` (Paket-Sperre
wird vorher mit `apt-mark unhold docker-ce docker-ce-cli` aufgehoben). Betriebssystem: unattended-upgrades (nur Sicherheit).

## 11. Rückbau (Decommission)

1. Lars entscheidet und informiert die Organisationen mit Frist (mind. 30 Tage); Export der Postfächer (IMAP-Umzug, z. B.
   imapsync über den Master-Zugang) zum neuen Anbieter.
2. Kunden stellen MX/SPF/DKIM ihrer Domains um; RyhCC Mail: Domains auf `suspended`, dann löschen (30 Tage Schonfrist).
3. Warten, bis 7 Tage lang keine Mail mehr eingeht (`docker compose logs postfix-mailcow | grep -c 'status=sent'`).
4. Letzte Sicherung (`backup.sh manual`), restic-Repository nach Aufbewahrungsfrist (vertraglich, mind. 30 Tage, steuer-/
   handelsrechtlich ggf. länger – Lars) löschen; lokale Sicherungen sofort.
5. Plattform-DNS entfernen (`mail.D`-Zone, `spf.mail.D`), PTR zurücksetzen, Feedback-Loops/Postmaster-Konten abmelden.
6. RyhCC Mail: `MAILCOW_*`, `MAILOPS_*`, `CCM_IMAP_*` aus `/opt/ryh-ccmail/.env`, Cronjob `pull-status` entfernen,
   Schlüssel `/root/.ssh/ryhcc-mailops` löschen; Tailscale-Gerät entfernen.
7. Server beim Anbieter löschen (Platten werden vom Anbieter überschrieben – schriftlich bestätigen lassen).
