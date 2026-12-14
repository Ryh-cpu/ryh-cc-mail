# Webmail-Gateway (Business-Postfächer)

Stand: Strang Webmail, Migration `150_webmail.sql`. Vertrag: `api/fragments/webmail.yaml`. Oberfläche: `docs/lovable/ccm4-webmail.md`.

> **Ehrlicher Stand:** Alles hier ist nur gegen **Attrappen** getestet (IMAP im Speicher, Submission- und ManageSieve-Liste,
> Mailcow-API über `httpx.MockTransport`). **Gegen echten Dovecot, Postfix, ManageSieve oder die Mailcow-API ist nichts
> getestet.** Die angenommenen Mailcow-Endpunkte (Quarantäne, Spam-Schwellen) und das Verhalten von Dovecot bei Master-Anmeldung,
> SPECIAL-USE, CONDSTORE/QRESYNC, MOVE/UIDPLUS müssen bei der Inbetriebnahme gegen die gepinnte Mailcow-Version geprüft werden
> (Abschnitt 9).

## 1. Überblick

```
Browser (Lovable-PWA) ──HTTPS── Caddy ── api (FastAPI) ──Tailscale/TLS──► Mailcow: Dovecot IMAP 993, Submission 587, ManageSieve 4190
                                           │                                     Mailcow-API (Quarantäne, Spam-Schwellen)
                                           └── Postgres (nur Steuerdaten) ◄── worker (Versand, Snooze, Sieve, Abfrage)
```

- **Mails bleiben auf dem Mailserver.** Die Datenbank enthält nur Steuerdaten: Versandrichtlinie, Etiketten, Standardsignatur,
  Postausgang, Snoozes, Filter/Abwesenheit/Weiterleitung/Absenderlisten, Änderungsstände je Ordner, aktive Sitzungen,
  Push-Abos, Benachrichtigungseinstellungen.
- **Einzige Ausnahme:** der **Postausgang** (Rückgängig-Fenster und geplanter Versand). Die fertige Mail liegt bis zum Versand
  AES-256-GCM-verschlüsselt (`CCM_SECRET_KEY`, AAD = `outbox_id`) in `webmail_outbox.payload` und wird beim Versand, Abbruch oder
  endgültigen Fehler **sofort geleert** (CHECK-Constraint: nur `queued`/`sending` dürfen Inhalt haben). Erledigte Einträge
  (ohne Inhalt, nur Zähler) werden nach 30 Tagen gelöscht.
- **Ohne Konfiguration** (`CCM_IMAP_HOST`, `CCM_IMAP_MASTER_USER`, `CCM_IMAP_MASTER_PASS`) liefern alle Aufrufe, die den Mailserver
  brauchen, `503 mail_infrastructure_pending`. Steuerdaten bleiben bedienbar; Regeln werden mit
  `sync_state = pending_infrastructure` gespeichert und später angewendet. Worker-Runden ruhen.

## 2. Zugriff auf den Mailserver

**IMAP (Lesen, Ordnen, Entwürfe, „Gesendet“):** `imaplib.IMAP4_SSL` auf Port 993 (TLS geprüft, `CCM_IMAP_TLS_VERIFY=1`; nur über
Tailscale – Port 143/4190 sind öffentlich zu). Anmeldung mit dem **Dovecot-Master-Benutzer** als `<postfach>*<master>`
(`auth_master_user_separator = *`, Mailcow-Standard). Die API prüft **vorher** in der Datenbank, ob der angemeldete Benutzer
das Postfach lesen/senden/verwalten darf (Abschnitt 4); der Master-Zugang wird nie für ein Postfach geöffnet, für das diese Prüfung
fehlschlägt. Eine Verbindung je Anfrage (kein Pool), `ENABLE QRESYNC` bzw. `CONDSTORE`, wenn angeboten.

- Ordnernamen: Unicode in der API, modified UTF-7 auf der Leitung (`mutf7_encode/decode`), `folder_id` = base64url des Namens.
- Sonderordner über SPECIAL-USE, sonst übliche Namen (Sent/Gesendet …); fehlende werden bei Bedarf angelegt (Archive, Junk, Snoozed).
- Alle Argumente laufen über `imap_string()`: druckbares ASCII als quoted string (nur `\` und `"` escaped), sonst LITERAL+
  (`{n+}`); **CR, LF und NUL werden immer abgelehnt** – kein Wert kann einen neuen Befehl beginnen. UID-Mengen nur aus Zahlen.
- `imaplib.uid()` verwirft getaggte Antwortdaten; für COPYUID/APPENDUID nutzt `imapgw._uid()` daher `_simple_command`.

**Versand:** `smtplib` auf Submission 587 mit STARTTLS (geprüft), Anmeldung ebenfalls `<postfach>*<master>`. Damit setzt Postfix
die Absenderprüfung (`smtpd_sender_login_maps`) für genau dieses Postfach durch. Danach APPEND in „Gesendet“ (mit Bcc-Zeile, `\Seen`).
5xx = dauerhafter Fehler, 4xx/Netz = erneuter Versuch.
**Inbetriebnahme prüfen:** ob Mailcow Master-Anmeldungen auf Submission zulässt (SASL über Dovecot – normalerweise ja). Falls
nicht: eigener SASL-Zugang nur für das Gateway oder Versand mit `sender_dependent`-Freigabe; die Schnittstelle `imapgw.submit()`
bleibt gleich.

**Sieve:** Minimaler ManageSieve-Client (RFC 5804: STARTTLS, `AUTHENTICATE "PLAIN"` mit `<postfach>*<master>`, PUTSCRIPT als
LITERAL+, SETACTIVE). Genau ein Skript `ryhcc-webmail` je Postfach. Ein vom Benutzer selbst (z. B. über SOGo/Roundcube) gepflegtes
Skript wird dadurch **deaktiviert** – bewusst: RyhCC Mail ist die Quelle der Wahrheit (Abschnitt 6).

**Mailcow-API** (`core/ccm/webmail_mailcow.py`, erbt den Client aus Strang Domains): Quarantäne (Liste gefiltert nach Empfänger,
Freigabe/Löschen nur nach Eigentumsprüfung) und Spam-Schwellen je Postfach. Endpunkte angenommen, siehe Modulkopf.

**Zugangsdaten** (`CCM_IMAP_MASTER_PASS`, `MAILCOW_API_KEY`) werden nie geloggt, nie in Fehlermeldungen übernommen (`from None`),
nie an die Oberfläche geliefert. Worker-Logs enthalten nur IDs und Fehlercodes – nie Adressen, Betreffs oder Inhalte (Test
`test_worker_failures_revalidation_and_retry` prüft die Logausgabe).

## 3. Funktionen

| Bereich | Umsetzung |
|---|---|
| Ordner | Liste mit Sonderrollen und Zählern (STATUS), anlegen (auch Unterordner), umbenennen, leere löschen; Sonderordner geschützt |
| Liste | UID-Blättern mit Cursor `{uidvalidity, letzte UID, Position, Filter-Hash}`; Sortierung SORT (RFC 5256) wenn vorhanden, sonst UID; Filter ungelesen/Stern/Etikett/Suchoperatoren; Gruppierung nach Unterhaltung innerhalb der Seite (`thread_root` = erste Reference, sonst In-Reply-To, sonst Message-ID) |
| Lesen | MIME zerlegen (`email`, policy.default); HTML über `content.clean_inbound_html` (keine Skripte, Stile, Formulare, Ereignisse); **alle Bilder** standardmäßig ersetzt und gezählt (`remote_images_blocked`); `load_images=true` liefert sie unverändert – **ohne Proxy**, der Absender sieht dann IP und Zeitpunkt (Hinweis in der Oberfläche); Text; Anhangliste |
| Anhänge | gestreamt, immer `application/octet-stream`, `Content-Disposition: attachment` mit ASCII-Ersatz und RFC 5987, `nosniff`, `no-store`; Rohdaten `.eml` ebenso |
| Markierungen | gelesen/ungelesen, Stern (`\Flagged`), Etiketten (IMAP-Schlüsselwörter `$ccm_xxxxxxxx` je Organisation – Umbenennen ändert nichts an den Mails) |
| Verschieben | verschieben/kopieren (MOVE, sonst COPY+EXPUNGE mit UIDPLUS), archivieren, Papierkorb, endgültig löschen nur mit `permanent: true`, Spam/kein Spam |
| Spam-Lernen | **Mailcow trainiert Rspamd selbst über IMAPSieve**, wenn eine Mail in den Junk-Ordner bzw. heraus verschoben wird. RyhCC Mail verschiebt nur – keine eigenen Rspamd-Aufrufe |
| Suche | Felder (from/to/cc/bcc/subject/body/text, Datum, Flags, Größe, Etikett) und Operatoren in `q` (`core/ccm/searchq.py`, wiederverwendbar für `/api/conversations`). Strenger Builder `imapgw.build_search`: nur geprüfte Felder, Werte als ein Argument, Unicode als Literal mit `CHARSET UTF-8`. „Hat Anhang“ ist eine Näherung (`Content-Type: multipart/mixed`) |
| Verfassen | neu, Antworten, Allen antworten (eigene Adressen und Aliasse fallen weg; Antwort auf eigene gesendete Mail geht an die ursprünglichen Empfänger), Weiterleiten (inline mit Zitat, als `.eml`-Anhang oder mit Originalanhängen), Entwürfe per APPEND (`\Draft`), In-Reply-To/References (höchstens 10), Message-ID der Postfach-Domain, Priorität (`X-Priority`/`Importance`), Bcc nie im Kopf der versendeten Mail |
| Signaturen | mehrere je Benutzer aus `ccm.signatures` (Strang Postfach); neu: Standardsignatur je Postfach und Benutzer. Die Oberfläche fügt sie beim Öffnen des Editors ein; **der Server hängt nie etwas an** |
| Anhänge (neu) | über `POST /api/attachments` (ClamAV im Worker); Versand nur mit `scan_status = clean`, nur eigene Uploads. Originalanhänge beim Weiterleiten kommen vom Mailserver (dort von Mailcow/ClamAV geprüft) |
| Rückgängig | Postausgang, `not_before = jetzt + undo_seconds` (5–30 s, Richtlinie der Organisation, je Mail überschreibbar); `POST /outbox/{id}/recall` bis zum Versandbeginn, danach `409 too_late` |
| Geplant | `options.send_at` 1 min bis 30 Tage; zurücknehmen genauso |
| Limits | je Organisation: Empfänger je Mail (Standard 50), externe Empfänger je Mail (30), je Postfach pro Stunde (100) und Tag (500), geprüft unter Advisory-Lock; zusätzlich 30 Sendungen/min je Benutzer |
| Snooze | Mail wandert in „Snoozed“, Eintrag mit Message-ID/UID/UIDVALIDITY; der Worker legt sie zur Weckzeit zurück in den Posteingang und markiert sie ungelesen (Suche über Message-ID, falls die UID nicht mehr passt; verschwunden → `failed`/`message_gone`) |
| Filter | Regeln in der DB → Sieve (Abschnitt 6) |
| Abwesenheit | Sieve `vacation` mit Zeitraum (`currentdate` in der Zeitzone der Organisation), `days`, eigene Adressen/Aliasse, optional nur interne Absender; nie für Spam, Listen, Massenmails. Vorlagen en/de/vi |
| Weiterleitung | Sieve `redirect` (`:copy` = Kopie behalten), nie für Spam (Abschnitt 6) |
| Absenderlisten | Sperrliste → Junk + stop, Erlaubtliste hat Vorrang (Sieve, je Postfach) |
| Quarantäne | Mailcow-API: Liste, freigeben, löschen (nur eigene Einträge) |
| Spam-Schwellen | Mailcow-API je Postfach (`low` → Junk, `high` → ablehnen) |
| Benachrichtigungen | Worker fragt alle 30 s STATUS (UIDNEXT, HIGHESTMODSEQ, Zähler) für Postfächer mit aktiver Web-Sitzung (letzte 15 min) ab; Änderungen bekommen eine fortlaufende `change_seq` → `GET /api/webmail/changes?since=`. Kein IMAP IDLE (eine dauerhafte Verbindung je Postfach wäre zu teuer) |
| Push | Abos werden gespeichert (nur bekannte Push-Dienste, Schlüsselformat geprüft), öffentlicher VAPID-Schlüssel über `/push/config`. **Versand von Push-Nachrichten ist der nächste Schritt** (Abschnitt 10) |
| Delta-Abgleich | `GET …/sync?uidvalidity=&modseq=`: geänderte Flags seit `modseq` (CONDSTORE `CHANGEDSINCE`), entfernte UIDs (QRESYNC `VANISHED`), vollständige UID-Menge; UIDVALIDITY geändert → `reset` |

**Marketing läuft nie über diesen Weg.** Newsletter/Kampagnen gehen über Strang Kampagnen (Resend, eigene Subdomains,
Einwilligung, Abmeldung). Die Empfänger- und Ratenlimits hier sind bewusst eng; wer viele Empfänger braucht, wird in der
Oberfläche auf Kampagnen verwiesen.

## 4. Rechte

| Recht | Rollen | erlaubt |
|---|---|---|
| `webmail.use` | owner, admin, sender, viewer | lesen, Markierungen, Etiketten setzen, verschieben, archivieren, Spam, Snooze, Suche |
| `webmail.send` | owner, admin, sender | senden, Entwürfe, Regeln/Abwesenheit/Weiterleitung/Absenderlisten, Quarantäne freigeben, Spam-Schwellen |
| `webmail.admin` | owner, admin | Versandrichtlinie, Etiketten der Organisation |

Zusätzlich **je Postfach** (Daten aus Strang Domains): persönliches Postfach = nur der Inhaber; gemeinsames = Mitglieder mit
`can_read` (lesen), `can_send_as` (senden), `can_manage` (Ordner, Regeln, Abwesenheit, Weiterleitung, Quarantäne, Spam).
**Organisations-Admins lesen fremde oder gemeinsame Postfächer nicht automatisch** – sie müssen sich als Mitglied eintragen
(sichtbar und im Protokoll). Das Postfach muss aktiv und im Mailserver angelegt sein (`mailcow_synced_at`), die Domain nicht gesperrt.
Beim **Versand prüft der Worker alle Rechte erneut** (`ccm.webmail_may_send`); entzogene Rechte → `failed/revalidation_failed`.

Mandantentrennung: RLS (ENABLE + FORCE) auf allen neuen Tabellen mit `tenant`- und `system`-Policy; Worker-Funktionen
SECURITY DEFINER mit `SET search_path = ''`; `ccm_app` darf am Postausgang nur Zustand/Inhalt beim Abbrechen ändern
(Spalten-GRANT). Fremde IDs → 404, der Mailserver wird für fremde Mandanten nie geöffnet.

## 5. Postausgang (Rückgängig, geplant)

1. API prüft Eingaben, Rechte, Richtlinie, Anhänge; baut die Mail (Quelle für Antwort/Weiterleitung live vom Mailserver).
2. Unter Advisory-Lock je Postfach: Stunden-/Tageslimit, Idempotency-Key, Eintrag mit verschlüsseltem Inhalt und `not_before`.
3. Worker (`send_round`): `webmail_outbox_claim` vergibt fällige Einträge (SKIP LOCKED), prüft Rechte erneut, setzt `sending`
   mit Lease. Abgelaufene Leases werden **nicht** erneut gesendet (`failed/interrupted`) – **höchstens einmal zustellen**; der
   Benutzer sieht den Fehler und prüft „Gesendet“.
4. Submission, dann Kopie in „Gesendet“, Quelle `\Answered`/`$Forwarded`, Entwurf löschen. Schlägt nur die Nachbereitung fehl,
   bleibt der Versand erfolgreich (`last_error = sent_copy_failed:…`).
5. Vorübergehende Fehler: bis zu 5 Versuche (1, 5, 15, 30, 60 min), dann `failed`. Inhalt wird in jedem Endzustand geleert.

Protokoll (`ccm.audit`): `webmail.send_queued` (Zähler, Modus), `webmail.send_cancelled`, `webmail.sent`, `webmail.send_failed`
(Fehlercode) – **nie Adressen, Betreffs oder Inhalte**.

## 6. Sieve (Filter, Abwesenheit, Weiterleitung, Absenderlisten)

- Quelle der Wahrheit ist `ccm.webmail_sieve` (JSON, Version). Jede Änderung erhöht `version` und setzt `sync_state = pending`
  (ohne Mailserver `pending_infrastructure`). Der Worker übersetzt (`webmail_sieve.compile_script`) und lädt hoch; `synced` nur,
  wenn sich die Quelle inzwischen nicht geändert hat. Fehler → Backoff bis 6 h, `last_error` sichtbar.
- Reihenfolge: Sperrliste → Abwesenheit → Weiterleitung → Benutzerregeln.
- **Escaping:** jede Zeichenkette über `q()` (nur `\` und `"` escaped, Steuerzeichen entfernt, keine Zeilenumbrüche außer im
  Abwesenheitstext, dort CRLF); nur `:is`/`:contains` (kein `:matches`), Kopfzeilennamen `[A-Za-z0-9-]`, Schlüsselwörter nur
  `$ccm_…`. Golden- und Angriffstests: `test_sieve_golden`, `test_sieve_escaping_attacks_and_forward_policy`.
- **Weiterleitung nach außen** braucht beides: die Freigabe der Organisation (`ccm.mail_settings.external_forwarding`,
  Strang Domains) **und** die Bestätigung durch das Ziel. Weil der Versand der Bestätigungsmail noch nicht gebaut ist, bleibt ein
  externes Ziel `target_status = pending_confirmation` und wird **nicht** in Sieve übernommen (`effective: false`). Ziele in
  den eigenen Domains gelten als bestätigt. In **Regeln** ist Weiterleiten nur an eigene Domains erlaubt (sonst ließe sich die
  Bestätigung umgehen). Wird die Freigabe der Organisation entzogen, fallen externe Ziele beim nächsten Übersetzen weg.
- Verhältnis zur **Admin-Weiterleitung aus Strang Domains** (`mailboxes.forward_to`, Mailcow-Alias): beide können gleichzeitig
  aktiv sein; die API meldet das als `mailbox_forward_active`, die Oberfläche weist darauf hin (doppelte Zustellung möglich).
- Abwesenheit „nur Kontakte“ wurde durch „nur interne Absender“ (`internal_only`) ersetzt – Sieve kennt das Adressbuch nicht.

## 7. Browser: keine dauerhafte Speicherung (verbindliche Regel)

**Vertrauliche Mails, Anhänge und Zugangsdaten werden im Browser nie dauerhaft gespeichert** – kein IndexedDB, kein
localStorage/sessionStorage, kein Cache Storage, kein Service-Worker-Cache für `/api/*`, **auch nicht verschlüsselt**.

- Der Delta-Abgleich (`/sync`, `/changes`) dient nur einem **Sitzungs-Cache im Arbeitsspeicher** (z. B. TanStack Query ohne
  Persistenz). Neuladen, Abmelden oder Schließen des Tabs verwirft alles.
- Die API setzt auf allen Webmail-Antworten `Cache-Control: no-store, private` und `Pragma: no-cache` (auch bei Anhängen und
  `.eml`; Test `test_folders_list_read_attachments_raw_and_no_store`). Der Service Worker darf `/api/*` nicht anfassen.
- Offline zeigt die Oberfläche nur einen **Verbindungsstatus** („offline – Inhalte werden nach Verbindung neu geladen“); kein
  Offline-Lesen, kein Offline-Verfassen mit Speicherung. Ungesendete Editor-Inhalte leben nur im Arbeitsspeicher; zum Sichern gibt es
  „Entwurf speichern“ (auf dem Mailserver).
- Mail-HTML nur in `<iframe sandbox srcdoc>` **ohne** `allow-scripts`/`allow-same-origin`; Links mit `rel="noopener noreferrer"`
  und `target="_blank"`. Anhänge nur als Download, nie inline im eigenen Ursprung rendern.
- Benachrichtigungstexte (Push, später) ohne Betreff/Absender auf dem Sperrbildschirm, sofern nicht ausdrücklich gewählt.

**Offene Entscheidung „Bilder laden“:** Die CSP der Oberfläche (`deploy/Caddyfile`) erlaubt `img-src 'self' data: blob:`. Damit
zeigt die Oberfläche auch nach `load_images=true` keine entfernten Bilder an. Möglichkeiten: (a) `img-src … https:` ergänzen –
die API entfernt Bilder ohnehin standardmäßig, also wirkt das nur nach ausdrücklichem Klick; (b) Bild-Proxy (nicht gebaut);
(c) Funktion ausblenden. **Nicht eingespielt** – Entscheidung Lars/Integrator. Bis dahin blendet die Oberfläche „Bilder laden“
aus, wenn das Bild nicht lädt (siehe Lovable-Auftrag).

## 8. Konfiguration

| Variable | Dienst | Bedeutung |
|---|---|---|
| `CCM_IMAP_HOST` | api, worker | Dovecot über Tailscale (z. B. Tailscale-Name des Mailservers); leer = 503 |
| `CCM_IMAP_PORT` | api, worker | Standard 993 (implizites TLS) |
| `CCM_IMAP_MASTER_USER` / `CCM_IMAP_MASTER_PASS` | api, worker | Dovecot-Master-Benutzer; Passwort nur über `set-secret.sh` |
| `CCM_IMAP_TLS_VERIFY` | api, worker | `1` (Standard); `0` nur für Tests |
| `CCM_SMTP_HOST` / `CCM_SMTP_PORT` | worker (api nicht nötig) | Submission, Standard Host = IMAP-Host, Port 587 |
| `CCM_SIEVE_HOST` / `CCM_SIEVE_PORT` | api (Anzeige), worker | ManageSieve, Standard Host = IMAP-Host, Port 4190 |
| `CCM_SECRET_KEY` | **api** und worker | Postausgang verschlüsseln (api) und entschlüsseln (worker) – neu für die api |
| `CCM_VAPID_PUBLIC_KEY` | api | öffentlicher Web-Push-Schlüssel (privater erst mit Push-Versand) |
| `MAILCOW_API_URL` / `MAILCOW_API_KEY` | api | Quarantäne, Spam-Schwellen (schon aus Strang Domains) |

Patch: `docs/patches/webmail-integration.patch` (compose.yml für api/worker, `set-secret.sh` für `CCM_IMAP_MASTER_PASS`,
Zeile in `ENTWICKLUNG.md`). Caddy braucht keine Änderung (`/api/*` ist schon durchgereicht; 25 MB Body-Grenze passt).

## 9. Voraussetzungen auf dem Mailserver (Lars)

1. Dovecot-Master-Benutzer in Mailcow anlegen (`data/conf/dovecot/dovecot-master.passwd` bzw. `DOVECOT_MASTER_USER`/
   `DOVECOT_MASTER_PASS` in `mailcow.conf`), Separator `*` prüfen. Passwort nur per `set-secret.sh` in `.env`.
2. Erreichbarkeit nur über Tailscale: 993, 587, 4190 vom RyhCC-Mail-Host; öffentlich bleiben 143/4190 zu.
3. TLS-Zertifikat muss für den verwendeten Hostnamen gültig sein (sonst `CCM_IMAP_HOST` auf den Zertifikatsnamen setzen).
4. Prüfen: Master-Anmeldung über Submission (SASL) erlaubt; `smtpd_sender_login_maps` akzeptiert den Postfachnamen.
5. Prüfen: Dovecot bietet `SPECIAL-USE`, `MOVE`, `UIDPLUS`, `CONDSTORE`, `QRESYNC`, `SORT`, `LITERAL+` (Mailcow-Standard: ja).
6. Prüfen: Mailcow-IMAPSieve für Spam-Lernen aktiv (Standard: ja), ManageSieve erreichbar.
7. Prüfen: Mailcow-API-Endpunkte `get/quarantine/all`, `edit/qitem`, `delete/qitem`, `get|edit/spam-score` in der gepinnten
   Version (sonst `webmail_mailcow.py` anpassen).
8. Danach: ein echtes Testpostfach durchspielen (lesen, senden, Antwort mit References, Snooze, Regel, Abwesenheit,
   Delta-Abgleich, Quarantäne) – erst dann gilt der Strang als integriert.

## 10. Nächste Schritte

- **Push-Versand:** privater VAPID-Schlüssel, Bibliothek (z. B. `pywebpush`, gepinnt) im Worker, Auslöser aus `webmail_state`
  (neue Mails), ungültige Abos (404/410) löschen, Inhalt ohne Betreff/Absender.
- **Bestätigungsmail für externe Weiterleitung** (Token, Ablauf, Widerruf) → `target_status = confirmed`.
- Serverseitige Unterhaltungen (THREAD=REFERENCES) über Seiten hinweg; Volltextsuche (Dovecot FTS (fts-flatcurve) in Mailcow).
- Bild-Proxy (falls „Bilder laden“ ohne IP-Weitergabe gewünscht).
- IMAP-Verbindungspool je Postfach, falls Lastmessungen das verlangen.

## 11. Entscheidungen

| Entscheidung | Begründung |
|---|---|
| Dovecot-Master-Benutzer statt gespeicherter Benutzerpasswörter | keine Postfach-Passwörter in RyhCC Mail; Rechte prüft die eigene DB; ein Geheimnis, rotierbar |
| Eine IMAP-Verbindung je Anfrage | einfach, keine geteilten Zustände; Kosten ~1 TLS-Handshake über Tailscale |
| Abfrage statt IDLE | nur Postfächer mit aktiver Sitzung, alle 30 s; keine Dauerverbindungen |
| Sieve-Quelle in der DB, ein generiertes Skript | strenges Escaping, Freigaben (externe Weiterleitung) zentral durchsetzbar |
| Höchstens einmal zustellen | doppelte Geschäftsmails sind schlimmer als ein sichtbarer Fehler |
| Postausgang verschlüsselt in der DB | Rückgängig/geplant brauchen den Inhalt serverseitig; minimiert auf die Wartezeit |
| Alle Bilder standardmäßig gesperrt, kein Proxy | Schutz vor Tracking; Proxy wäre ein eigener Dienst |
| Organisations-Admins lesen gemeinsame Postfächer nicht automatisch | Vertraulichkeit; Mitgliedschaft ist sichtbar und protokolliert |
| Externe Weiterleitung in Regeln gesperrt, Bestätigung für Weiterleitung | sonst Abfluss von Mails ohne Zustimmung des Ziels/der Organisation |
| Keine Browser-Persistenz | Regel von Lars (Abschnitt 7) |
| Etiketten als IMAP-Schlüsselwörter `$ccm_…` | auch in Mail-Programmen sichtbar, Umbenennen ohne Mails anzufassen |
| `has:attachment` als Näherung | IMAP hat kein Kriterium; exakt wäre BODYSTRUCTURE je Mail |
