# RyhCC Mail – Business-Mail-Infrastruktur (Mailcow) und Trennung von Resend

Stand: 2026-12-14. **Status: vorbereitet, nichts davon ist live.** Es gibt noch keinen Mailserver. Solange
`MAILCOW_API_URL`/`MAILCOW_API_KEY` leer sind, legt RyhCC Mail Domains, Postfächer, Aliasse und Verteiler nur als
Sollzustand an (`sync_state = pending_infrastructure`); der Abgleich-Worker ruht, App-Passwörter liefern `503 pending_infrastructure`.
Alle Mailcow- und DNS-Aufrufe sind bisher **nur gegen Attrappen getestet** (`core/tests/test_domains.py`).
Betrieb des Mailservers (Installation, Konfiguration, DNS, Sicherung, Überwachung, Integrationstest) ist in `deploy/mailcow/`
vorbereitet; Schritt für Schritt in **`docs/MAILSERVER-RUNBOOK.md`**, Zusammenfassung in Abschnitt 12.

## 1. Grundentscheidung

| Verkehr | System | Absender-Domain | Reputation |
|---|---|---|---|
| Newsletter, Kampagnen, Automationen, Massenversand | **Resend** (Team „RyhCC Mail External“, bestehend) | eigene Subdomain je Kunde, z. B. `notify.kunde.vn` | getrennt (Resend-IPs, eigene Subdomain) |
| Systemmails von RyhCC Mail (Double-Opt-in, Einladungen) | Resend (bestehend) | Plattform-Subdomain des Betreibers | getrennt |
| Business-Mail: persönliche und gemeinsame Postfächer, Aliasse, Verteiler, Weiterleitungen, Antworten | **eigener Mailcow-Server** | Hauptdomain des Kunden, z. B. `kunde.vn` | eigene, saubere IPs |
| Eingang Business-Mail (MX) | Mailcow | Hauptdomain | – |
| Eingang Antworten auf Kampagnen | wie bisher (Reply-To auf ein Business-Postfach oder Resend-Inbound) | – | – |

- **Resend bleibt ausschließlich für Marketing/Massenversand** – immer auf einer dedizierten Subdomain (`notify.`, `news.`),
  nie auf der Hauptdomain. Damit kann eine schlechte Kampagne nie die Zustellbarkeit der persönlichen Postfächer beschädigen
  (und umgekehrt).
- **Business-Mail läuft auf einem eigenen Mailcow-Server** (Postfix, Dovecot, Rspamd, ClamAV, SOGo aus Mailcow).
  Der bestehende interne Mailcow des Ryh Communication Centers wird **nicht** genutzt und **nicht** angefasst.
- **RyhCC Mail ist die Steuerebene:** Der Sollzustand liegt in Postgres (Migration `core/sql/110_domains.sql`), der Worker
  (`core/ccm/w_domains.py`) gleicht ihn über die Mailcow-REST-API ab. Niemand pflegt Domains/Postfächer direkt in Mailcow;
  Änderungen in der Mailcow-Oberfläche werden beim nächsten Abgleich überschrieben.
- **Webmail ist RyhCC Mail.** Die SOGo-Oberfläche von Mailcow wird abgeschaltet bzw. nur im privaten Netz erreichbar gemacht.
  Benutzer melden sich bei RyhCC Mail über Ryh Identity an; Mail-Clients (Outlook, Thunderbird, Apple Mail, Handy) nutzen
  **App-Passwörter** je Benutzer und Postfach. Postfach-Passwörter sind zufällig, werden nie gespeichert und nie angezeigt.
- Die Mailcow-**Admin-Oberfläche und API sind nie öffentlich** – nur im privaten Netz (Tailscale/WireGuard).

## 2. Server (Voraussetzungen für Lars)

| Punkt | Anforderung |
|---|---|
| Größe | mind. 4 vCPU, 8 GB RAM (Mailcow mit ClamAV braucht ≥ 6 GB), SSD nach Speicherbedarf der Tarife + 30 % Reserve, separates Backup-Ziel |
| Betriebssystem | Debian 12 oder Ubuntu 24.04 LTS, nur Docker + Compose-Plugin aus den offiziellen Paketquellen |
| **Port 25** | ein- **und ausgehend offen**. Hetzner Cloud sperrt ausgehend 25/465 standardmäßig (Freischaltung nur auf Antrag nach der ersten bezahlten Rechnung). Daher: Anbieter/Tarif wählen, bei dem Port 25 offen ist oder schriftlich freigeschaltet wird, **vor** der Bestellung bestätigen lassen. |
| rDNS/PTR | PTR der IPv4 **und** IPv6 = Mail-Hostname (z. B. `mx1.mail.<plattform-domain>`), A/AAAA zeigen zurück (FCrDNS). Ohne eigene PTR-Verwaltung ist der Anbieter ungeeignet. |
| IP-Ruf | IPs vor Inbetriebnahme gegen Sperrlisten prüfen (Spamhaus ZEN, Barracuda, SpamCop, UCEPROTECT L1); belastete IPs sofort tauschen. |
| Netz | Tailscale (oder WireGuard) zum App-Server `ryh-ccmail-01`; nur darüber API und Admin-Oberfläche |
| Uhrzeit | NTP aktiv (DKIM/TLS) |

Port-25-Prüfung (vom neuen Server aus, vor allem anderen):
```bash
nc -vz -w 5 gmail-smtp-in.l.google.com 25   # muss "succeeded/open" melden – sonst ist ausgehend 25 gesperrt
```

## 3. Ports und Erreichbarkeit

| Port | Dienst | Erreichbar aus |
|---|---|---|
| 25 | SMTP (Eingang von anderen Servern, Ausgang) | Internet |
| 465 / 587 | SMTP-Submission (TLS / STARTTLS) für Mail-Clients mit App-Passwort | Internet |
| 993 | IMAPS für Mail-Clients mit App-Passwort | Internet |
| 80 / 443 | nur ACME (Let's Encrypt), `autodiscover.*`, `autoconfig.*`, `mta-sts.*` – alle anderen Pfade (`/`, `/admin`, `/domainadmin`, `/SOGo`, `/api`) für Nicht-Privatnetz **gesperrt** (nginx-Regel, siehe `deploy/mailcow/`) | Internet (eingeschränkt) |
| 443 vollständig (Admin, API) | Mailcow-Oberfläche/REST-API | **nur Tailscale** (`ryh-ccmail-01`, Admin-Geräte) |
| 110/143/995/4190 | POP3, IMAP ohne TLS, Sieve | **zu** |
| 22 | SSH | nur Tailscale |

## 4. DNS je Kundendomain

Der DNS-Assistent (`GET /api/domains/{id}/dns`) erzeugt die Einträge mit kopierfertigen Werten. Kurzform:

| Eintrag | Name | Typ | Wert | Pflicht |
|---|---|---|---|---|
| Eigentum | `_ryhcc-verify.kunde.vn` | TXT | `ryhcc-verify=<token>` | ja – vor jedem Postfach |
| MX | `kunde.vn` | MX 10 | `CCM_MAIL_HOST` (z. B. `mx1.mail.<plattform-domain>`) | ja |
| SPF | `kunde.vn` | TXT | `v=spf1 include:<CCM_MAIL_SPF_INCLUDE> ~all` | ja |
| DKIM (Mailcow) | `dkim._domainkey.kunde.vn` | TXT | aus Mailcow (`/api/v1/get/dkim/…`, 2048 Bit) | ja |
| DMARC | `_dmarc.kunde.vn` | TXT | Start `v=DMARC1; p=none; rua=…`, nach 2–4 Wochen sauberer Berichte `p=quarantine` | empfohlen |
| Autodiscover | `autodiscover.kunde.vn` | CNAME | Mail-Host | optional |
| Autoconfig | `autoconfig.kunde.vn` | CNAME | Mail-Host | optional |
| MTA-STS | `_mta-sts.kunde.vn` TXT `v=STSv1; id=…` + `mta-sts.kunde.vn` CNAME Mail-Host | – | optional (Policy muss der Mail-Host unter `https://mta-sts.kunde.vn/.well-known/mta-sts.txt` mit gültigem Zertifikat ausliefern → `ADDITIONAL_SAN`) |
| TLS-RPT | `_smtp._tls.kunde.vn` | TXT | `v=TLSRPTv1; rua=mailto:…` | optional |

**Marketing-Subdomain (`notify.kunde.vn`)**: nur die Einträge, die Resend für diese Subdomain vorgibt (MX und SPF auf
`send.notify.kunde.vn`, DKIM `resend._domainkey.notify.kunde.vn`). Der Betreiber hinterlegt sie mit
`SELECT ccm.mail_domain_set_marketing_records('notify.kunde.vn', '<name>', '[{"type":"TXT","name":"…","value":"…"}]')`;
der Assistent zeigt und prüft sie. **Das Resend-SPF steht nie im SPF der Hauptdomain**, das Mailcow-SPF nie auf der
Marketing-Subdomain. DKIM-Selektoren sind je System getrennt (`dkim` = Mailcow, `resend` = Resend). DMARC der Hauptdomain
gilt per Vererbung auch für Subdomains (`sp=` nur bei Bedarf).

**Plattform-SPF:** Der Betreiber veröffentlicht einmalig `spf.mail.<plattform-domain>  TXT  "v=spf1 ip4:<IPv4> ip6:<IPv6> -all"`
und setzt `CCM_MAIL_SPF_INCLUDE` darauf. Ein IP-Wechsel braucht dann keine Änderung bei den Kunden.

**DNS-Prüfung** (`POST /api/domains/{id}/check`, `core/ccm/dnscheck.py`): dnspython gegen öffentliche Resolver
(`CCM_DNS_RESOLVERS`, Standard 1.1.1.1/9.9.9.9/8.8.8.8, 2 s je Anfrage). Je Eintrag `ok | missing | mismatch | warning`
mit Code, z. B. `spf_multiple_records`, `spf_too_many_lookups` (> 10 DNS-Abfragen, rekursiv gezählt), `spf_duplicate_mechanism`,
`spf_include_missing`, `spf_allow_all`, `dkim_key_mismatch`, `dkim_key_pending`, `dmarc_policy_none`, `dmarc_invalid`,
`mx_wrong_host`, `mx_foreign_hosts`, `ownership_missing`, `dns_error`. Ergebnisse in `ccm.mail_domain_checks` (letzte 50 je Domain).
Domain-Status: `pending_dns` → (TXT bestätigt) `verified` → (in Mailcow angelegt und MX/SPF/DKIM korrekt) `active`;
fallen Pflichteinträge später weg, zurück auf `verified`. `suspended` nur durch den Betreiber.

## 5. Regeln für Domains und Adressen

- Eine Domain gehört **höchstens einer Organisation** (global eindeutig). Öffentliche Anbieter (gmail.com, outlook.com,
  yahoo.com, gmx.de, web.de, icloud.com, proton.me, qq.com, … siehe `ccm.mail_domain_blocklist`) samt Subdomains sind gesperrt;
  Plattform-Domains des Betreibers trägt der Betreiber mit `reason = 'platform'` nach.
- Subdomains einer **bestätigten** Domain einer anderen Organisation sind gesperrt (Anspruch und Bestätigung).
- Unbestätigte Ansprüche verfallen nach **14 Tagen** (gegen das Blockieren fremder Domains).
- Postfächer, Aliasse und Verteiler nur auf bestätigten Domains mit Zweck `business`. Eine Adresse ist über alle drei Arten
  eindeutig. Reserviert: `mailer-daemon`, `root`. Empfehlung: Aliasse `postmaster@` und `abuse@` je Domain auf ein Admin-Postfach.

## 6. Postfächer, Rechte, Weiterleitungen

- **Persönlich** (ein Benutzer) oder **gemeinsam** (Mitglieder mit `read`, `send_as`, `manage`). `send_as` wird in Mailcow als
  `sender_acl` des persönlichen Postfachs des Mitglieds abgebildet (zu prüfen gegen die gepinnte Version).
- **Kontingent:** Summe der Postfach-Kontingente + Anhänge ≤ Speicher des Tarifs (`ccm.plans.storage_bytes`, gemeinsame Prüfung
  `ccm.quota_check('storage_bytes')`). Verbrauch kommt alle 30 Minuten aus Mailcow (`quota_used`).
- **Löschen:** nie abgeglichene Objekte sofort; sonst Postfach 30 Tage deaktiviert (wiederherstellbar über `/restore`), danach
  endgültig in Mailcow gelöscht. Archiv: Inhalte stecken bis dahin im täglichen Mailcow-Backup (Aufbewahrung ≥ 30 Tage); eine
  Export-Funktion für Postfachinhalte ist ein späterer Schritt.
- **Externe Weiterleitung** (Weiterleitung, Alias-Ziel oder Verteiler-Mitglied außerhalb der eigenen Domains) ist standardmäßig
  **aus** und muss von owner/admin der Organisation ausdrücklich eingeschaltet werden (`PATCH /api/mail/settings`, protokolliert).
  Wird sie wieder ausgeschaltet, entfernt der nächste Abgleich alle externen Ziele (gespeichert bleiben sie, wirksam nicht).
  **Entscheidung:** keine Bestätigungsmail an das externe Ziel in dieser Stufe (dafür bräuchte es Versand über die neue
  Infrastruktur); Ausgleich: Freigabe nur durch Admins, höchstens 10 Ziele je Weiterleitung / 20 je Alias, alles protokolliert.
  **SRS:** Mailcow bringt nach unserem Kenntnisstand kein SRS (Postsrsd) mit; Rspamd signiert weitergeleitete Mails mit ARC.
  Ohne SRS scheitert bei Zielen mit strenger SPF-Prüfung die SPF-Prüfung weitergeleiteter Mails; DMARC besteht meist über die
  unveränderte DKIM-Signatur des Absenders. `configure.sh verify` meldet, ob die gepinnte Version SRS aktiv hat (`srs`).
  **Entscheidung:** ohne SRS bleibt externe Weiterleitung für alle Organisationen aus (Betreiber-Freigabe erst nach Test:
  Weiterleitung an ein Gmail-Postfach, Header prüfen). Ein Postsrsd-Zusatzcontainer ist nicht vorbereitet.
- **Verteiler:** ohne Moderation/Absenderbeschränkung als Mailcow-Alias. `members_only`, `moderated` oder `allowed_senders`
  brauchen einen Listen-Prozessor (Mail geht an RyhCC Mail, wird geprüft und verteilt), den es noch nicht gibt →
  `sync_state = unsupported`, Code `list_processor_required`; die Oberfläche zeigt das an.
- **App-Passwörter:** je Benutzer und Postfach (max. 10 aktive), Protokolle `imap`, `smtp` (nur mit Senderecht), `dav`. Werden
  synchron in Mailcow angelegt, **einmal** angezeigt, nie gespeichert (nur die Mailcow-ID). Widerruf löscht sofort in Mailcow,
  bei Fehler wiederholt der Worker.
- **Austritt eines Mitglieds aus der Organisation:** sein persönliches Postfach bleibt bestehen (Daten der Organisation); Admins
  übertragen es (Inhaber ändern ist ein späterer Schritt) oder löschen es. Offener Punkt: automatische Deaktivierung beim Austritt.
- **Webmail-Zugriff von RyhCC Mail auf die Postfächer** (nächster Strang): IMAP/Submission über das private Netz mit einem
  Dovecot-Master-Benutzer (`DOVECOT_MASTER_USER=ryhcc-webmail`/`DOVECOT_MASTER_PASS` in `mailcow.conf`, erzeugt von
  `install.sh`; auf ryh-ccmail-01 als `CCM_IMAP_MASTER_USER`/`CCM_IMAP_MASTER_PASS`, übertragen mit `transfer-secrets.sh`);
  Rechte prüft RyhCC Mail (Mitglieder/Rechte oben). Anmeldeform `<postfach>*<master>` – genaue Form meldet `itest.sh`.
  Noch nicht gebaut.

## 7. Abgleich (Reconciler)

- `ccm.mail_sync_claim` vergibt fällige Objekte mit 5-Minuten-Lease (`SKIP LOCKED`), Reihenfolge Domains → Postfächer → Aliasse →
  Verteiler → widerrufene App-Passwörter. Postfächer erst, wenn die Domain in Mailcow existiert.
- Jede Anwendung ist **idempotent**: erst lesen, dann anlegen oder ändern; Löschen nur, wenn vorhanden. Wiederholte Läufe
  erzeugen keine Duplikate.
- Fehler: kurzer Code in `last_error` (z. B. `timeout`, `unreachable`, `auth_failed`, `http_500`, `domain_quota_exceeded`),
  `sync_attempts + 1`, nächster Versuch nach 1, 2, 4 … Minuten, höchstens 6 Stunden. **Keine Schlüssel, Adressen oder
  Antworttexte in Logs.**
- Angenommene Mailcow-Endpunkte (API v1, `X-API-Key`), **gegen die gepinnte Version zu prüfen**
  (Quelle: <https://docs.mailcow.email/third_party/mailcow-api/>, Swagger der eigenen Instanz unter `/api`):

| Zweck | Aufruf | Nutzlast (Auszug) |
|---|---|---|
| Domain lesen/anlegen/ändern/löschen | `GET /api/v1/get/domain/{d}`, `POST /api/v1/add/domain`, `POST /api/v1/edit/domain`, `POST /api/v1/delete/domain` | `domain, active, quota (MiB), maxquota, defquota, mailboxes, aliases, backupmx=0, relay_all_recipients=0` |
| DKIM | `GET /api/v1/get/dkim/{d}`, `POST /api/v1/add/dkim`, `POST /api/v1/delete/dkim` | `domains, dkim_selector=dkim, key_size=2048` → `dkim_txt` |
| Postfach | `GET /api/v1/get/mailbox/{addr}`, `POST /api/v1/add/mailbox`, `POST /api/v1/edit/mailbox`, `POST /api/v1/delete/mailbox` | `local_part, domain, name, quota (MiB), password(2) zufällig, active, tls_enforce_in/out`; edit `sender_acl` |
| Verbrauch | `GET /api/v1/get/mailbox/all` | `username, quota_used` |
| Alias/Weiterleitung/Verteiler | `GET /api/v1/get/alias/{id|all}`, `POST /api/v1/add/alias`, `POST /api/v1/edit/alias`, `POST /api/v1/delete/alias` | `address, goto (Komma-Liste), active, sogo_visible=0` |
| App-Passwort | `POST /api/v1/add/app-passwd`, `GET /api/v1/get/app-passwd/all/{addr}`, `POST /api/v1/delete/app-passwd` | `username, app_name=ryhcc-<id>, app_passwd(2), protocols [imap_access, smtp_access, dav_access]` |

Weiterleitung eines Postfachs = Alias mit der Postfach-Adresse selbst (`goto` = Postfach + Ziele bei „Kopie behalten“).

## 8. Konfiguration in RyhCC Mail (`/opt/ryh-ccmail/.env`, erst mit dem Server)

| Variable | Inhalt |
|---|---|
| `MAILCOW_API_URL` | `https://<CCM_MAIL_HOST>` – in den Containern per `extra_hosts` auf die Tailscale-IP des Mailservers (`MAILOPS_TS_IP`, `docs/patches/mailops-compose.patch`); öffentliches Zertifikat passt, nginx/`API_ALLOW_FROM` lassen nur das Tailnet zu |
| `MAILCOW_API_KEY` | Lese-/Schreib-API-Schlüssel aus Mailcow (Eingabe verdeckt mit `set-secret.sh`, nie im Chat) |
| `MAILCOW_TLS_VERIFY` | `1` (Standard, mit dem obigen Weg nie `0` nötig) |
| `CCM_MAIL_HOST` | Mail-Hostname (MX-Ziel), z. B. `mx1.mail.<plattform-domain>` |
| `CCM_MAIL_SPF_INCLUDE` | z. B. `spf.mail.<plattform-domain>` |
| `CCM_DMARC_RUA`, `CCM_TLSRPT_RUA` | optionale Sammeladressen für Berichte |
| `CCM_DNS_RESOLVERS` | optional, Komma-Liste |
| `MAILOPS_HOST`, `MAILOPS_TS_IP` | Tailscale-Name und -IPv4 des Mailservers (Statusabruf `pull-status.sh`, `extra_hosts`) |
| `CCM_IMAP_MASTER_USER`, `CCM_IMAP_MASTER_PASS` | Dovecot-Master für das Webmail-Gateway (nächster Strang), nur per `transfer-secrets.sh` |
| `MAILOPS_RESTIC_PASSWORD` | Schlüssel der externen Mailserver-Sicherung (Wiederherstellung, wenn der Mailserver verloren ist) |

Die Einbindung in `deploy/compose.yml` und `deploy/set-secret.sh` liegt als Patch in `docs/patches/domains-integration.patch`
(nicht eingespielt, weil gemeinsame Dateien). Abhängigkeit: `dnspython==2.7.0` (in `core/requirements.txt`).

## 9. Bounces und Missbrauch

- **Business-Mail:** Unzustellbarkeiten erzeugt Postfix als DSN an den Absender (normales Mailverhalten). Eingehender Spam:
  Rspamd (Junk-Ordner). Ausgehend: Rspamd-Prüfung + Mailcow-Ratelimits je Domain/Postfach (500/h je Domain, 100/h je Postfach;
  `configure.sh ratelimits` stündlich für alle Domains/Postfächer ohne eigenen Wert; Aufwärmphase siehe Runbook Abschnitt 4), Warnung bei Sperrlisten-Treffern der Server-IP (Monitoring).
- **Marketing:** Bounces/Beschwerden weiterhin über den Resend-Webhook (`/hooks/resend`) → Sperrliste, Notbremse wie bisher.
- **Missbrauch:** Betreiber sperrt eine Domain mit `SELECT ccm.mail_domain_suspend('kunde.vn', '<name>', true, '<grund>')`
  (Mailcow: Domain und Postfächer inaktiv, protokolliert). `abuse@<plattform-domain>` muss existieren und gelesen werden;
  Feedback-Loops (Microsoft SNDS/JMRP, Yahoo CFL, Google Postmaster Tools) für die Server-IP/Plattform-Domain einrichten.

## 10. Was ist echt, was nicht

| Teil | Stand |
|---|---|
| Datenmodell, RLS, Rechte, API, Kontingent, Freigaben | gebaut, getestet gegen Wegwerf-Postgres |
| DNS-Assistent und Auswertung | gebaut; Tests mit Fake-Resolver (keine echten DNS-Abfragen) |
| Mailcow-Client und Reconciler | gebaut; Tests nur mit Fake-Mailcow (`httpx.MockTransport`) – **Endpunkte nicht gegen echtes Mailcow geprüft** |
| Mailcow-Server | **existiert nicht** |
| Betriebsskripte `deploy/mailcow/` (Installation, Konfiguration, DNS, Sicherung, Überwachung, Integrationstest) | geschrieben; geprüft nur Syntax, shellcheck, Selbsttest, DNS-Ausgabe gegen `dnscheck.py` – **nie gegen einen Server gelaufen** |
| Webmail auf Mailcow-Postfächern (IMAP in RyhCC Mail) | nicht gebaut |
| Listen-Prozessor (moderierte Verteiler) | nicht gebaut |

## 11. Inbetriebnahme (Reihenfolge)

Vollständig mit Befehlen: `docs/MAILSERVER-RUNBOOK.md` Abschnitt 1 und Go-live-Liste Abschnitt 3. Kurzform:
1. Lars: Server bestellen (Port 25 schriftlich, PTR, IPv4+IPv6), Port-25-Freischaltung, PTR, A/AAAA `mx1.mail.<plattform-domain>`,
   Tailscale-Anmeldung bestätigen.
2. `preflight.sh` (ohne FAIL), Mailcow-Tag in `deploy/mailcow/versions.env` pinnen, `install.sh` (Durchsicht, dann `DRY_RUN=0`).
3. Plattform-DNS aus `dns-records.sh` (Lars am Registrar), DKIM der Mail-Zone aus `configure.sh dkim`.
4. Patches `docs/patches/mailops-*.patch` einspielen, `transfer-secrets.sh` auf ryh-ccmail-01, Variablen (Abschnitt 8), Statusabruf.
5. `itest.sh` (auch extern), **Endpunkte aus Abschnitt 7 gegen die gepinnte Version prüfen**, erst dann echte Kunden.
6. Erste Kundendomain nur nach Lars' Freigabe: DNS-Assistent, Eigentum, Postfach, App-Passwort, Testmails an Gmail/Outlook
   (SPF/DKIM/DMARC pass), mail-tester.com ≥ 9/10.

## 12. Betrieb des Mailservers (Zusammenfassung; Details im Runbook)

| Bereich | Festlegung |
|---|---|
| Installation | `deploy/mailcow/install.sh`: Vorprüfung, Docker aus download.docker.com in fester Version (Schlüssel-Fingerabdruck geprüft, `apt-mark hold`), Mailcow nur per Tag (`JJJJ-MM[x]`, nie master/latest), `userland-proxy: false`, unattended-upgrades fürs OS |
| `mailcow.conf` | `SKIP_SOGO=y` (Webmail ist RyhCC Mail), ClamAV/Olefy/FTS an, `ENABLE_IPV6` nach Vorhandensein, `AUTODISCOVER_SAN=y`, `ADDITIONAL_SAN=mta-sts.*`, `ALLOW_ADMIN_EMAIL_LOGIN=n`, `API_ALLOW_FROM=<Tailscale-IP ryh-ccmail-01>,<Docker-Gateway>`, POP3/IMAP 143/Sieve/Doveadm/SQL/Redis nur `127.0.0.1`; Datei 0600 |
| Firewall | ufw: 25, 465, 587, 993, 80, 443 öffentlich; alles andere (SSH, Tailscale) nur über `tailscale0`; Docker-Ports zusätzlich durch Bindung an 127.0.0.1 bzw. nginx-Sperre geschützt |
| Postfix (`extra.cf`) | Nachrichtengröße 50 MB, TLS ≥ 1.2 für Pflicht-TLS, Eingang 25 opportunistisch, Ausgang DANE (DNSSEC über Mailcows Unbound) sonst opportunistisch, MTA-STS ausgehend nur falls die Version einen Resolver mitbringt, kein VRFY, HELO Pflicht, Warteschlange 3 Tage; Submission 465/587 nur mit Anmeldung (Mailcow-Standard, `itest.sh` prüft, auch kein AUTH auf 25) |
| Dovecot (`extra.conf`) | Kontingent je Postfach von RyhCC Mail; 50 IMAP-Verbindungen je Benutzer+IP (Gateway); Master-Benutzer für das Webmail-Gateway; Lernen aus Junk über Mailcows imapsieve |
| Rspamd | DKIM je Domain über die Mailcow-API (Selektor `dkim`, 2048 Bit, Reconciler); ARC-Signatur (Mailcow-Standard); **Greylisting aus**; Schwellen `add_header 6`, `reject 15`; ClamAV an |
| MTA-STS | Policy für alle Domains vom Mail-Host (`site.ryhcc-mtasts.custom`, `MTA_STS_MODE=testing` → nach 2–4 Wochen sauberer TLS-Berichte `enforce`), außer die gepinnte Mailcow-Version liefert sie selbst |
| TLS | Let's Encrypt über Mailcows acme-Container; `cert-check.sh` täglich + in `health.sh` (Warnung < 21, Fehler < 7 Tage) |
| DNS | `dns-records.sh <plattform-domain> <ipv4> <ipv6>`: Mail-Host A/AAAA/HELO-SPF, `spf.mail…`, Mail-Zone `mail.…` (MX, SPF, DMARC mit rua, `*._report._dmarc`, MTA-STS, TLS-RPT, autoconfig/autodiscover, SRV nach RFC 6186/8314, CAA), Beispiel je Kundendomain identisch mit `dnscheck.expected_records` (Test) |
| Sicherung | täglich Mailcow-Hilfsskript (`backup all`, lokal 3 Tage) + restic extern verschlüsselt (14 d / 8 w / 12 m); monatlicher Wiederherstellungstest ohne zweiten Server; **RPO 24 h, RTO 4 h** |
| Überwachung | `health.sh` alle 5 Min. → `status.txt`; ryh-ccmail-01 holt per SSH (Tailscale, Zwangsbefehl `cat`) → `ccm.ops_event('mailserver', …)`; Schwellen im Runbook Abschnitt 5; zusätzlich Mailcow-Watchdog |
| Test | `itest.sh` gegen den echten Server (eigene Testdomain, wird abgeräumt): 25/587/465, Relay-Schutz, falsches Passwort, IMAP 993, DKIM-Signatur, Kontingent, ManageSieve-Abwesenheit, Master-Benutzer, App-Passwort-Widerruf, optional SPF/DKIM/DMARC über ein externes Prüfpostfach |
| Upgrade | `upgrade.sh` mit neuem Tag: Sicherung → Checkout → Start → verify → itest; nicht Mailcows `update.sh` (folgt einem Zweig) |
