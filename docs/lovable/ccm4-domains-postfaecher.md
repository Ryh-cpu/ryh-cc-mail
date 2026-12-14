# RyhCC Mail – Auftrag CCM4: Domains, DNS-Assistent, Postfächer, Aliasse, Verteiler, App-Passwörter

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1–CCM3 auf.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/domains.yaml` (Vertrag dieses Auftrags)

---

## 0. Worum es geht

Organisationen verbinden ihre **eigene Domain** (z. B. `kunde.vn`) mit RyhCC Mail und bekommen darauf **echte Postfächer**:
persönliche Postfächer, gemeinsame Postfächer (z. B. `info@`), Aliasse, Verteiler und Weiterleitungen. Mail-Programme
(Outlook, Thunderbird, Apple Mail, Handy) verbinden sich mit **App-Passwörtern**. Ein **DNS-Assistent** führt Schritt für
Schritt durch die nötigen Einträge beim Domain-Anbieter – ohne Fachwissen vorauszusetzen.

**Wichtig – ehrlicher Zustand:** Der Mailserver dafür ist **noch nicht in Betrieb**. Der Server liefert dann
`GET /api/mail/infrastructure → state: "pending_infrastructure"` und alle Objekte mit `sync_state: "pending_infrastructure"`.
Die Oberfläche zeigt das überall deutlich (siehe 4.1) und **täuscht nie funktionierende Postfächer vor**.

Es gelten **alle Regeln aus CCM1–CCM3 unverändert**, insbesondere:
- **Du baust nur die Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener
  Server-Code, keine Schlüssel, keine Aufrufe an fremde Dienste (auch **keine eigenen DNS-Abfragen** im Browser, kein
  DNS-over-HTTPS, keine Anbieter-APIs). Die DNS-Prüfung macht ausschließlich der Server (`POST /api/domains/{id}/check`).
- Alle Aufrufe relativ (`/api/...`) über den einen API-Client (`src/lib/api.ts`), `credentials: "same-origin"`,
  `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE.
- Typen aus dem Vertrag erzeugen (beide Dateien). Keine erfundenen Felder oder Endpunkte; Fehlendes in `docs/api-wuensche.md`.
- Keine Beispieldaten, keine Knöpfe, die Erfolg vortäuschen. Mock-Adapter nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- **App-Passwörter werden nie gespeichert** – nicht in Storage, nicht im Query-Cache über den Dialog hinaus, nicht in Logs/Analytics,
  nicht in der URL. Nach Schließen des Dialogs ist das Passwort weg.
- Strenge CSP: keine Inline-Skripte, keine externen Ressourcen. Sichtbarkeit nach `me.permissions`; der Server prüft trotzdem.

## 1. Sprachen

Alle neuen Texte in `en.json`, `de.json`, `vi.json` (gleiche Schlüssel). **Du füllst Englisch und Deutsch vollständig**
(Deutsch: Sie-Form, sachlich, kurz); `vi.json` bekommt die Schlüssel mit leeren Werten. `npm run i18n:check` grün.
Texte müssen 40 % länger ins Layout passen. Neue Schlüsselgruppen: `domains.*`, `dns.*`, `mailboxes.*`, `aliases.*`,
`lists.*`, `apppw.*`, `storage.*`, `infra.*`. Der Server liefert Erklärungen als Schlüssel (`dns.explain.spf` …) und
Prüfcodes (`spf_too_many_lookups` …) – für jeden Schlüssel/Code aus Abschnitt 6 und 7 einen Text anlegen; unbekannte
Codes zeigen einen allgemeinen Text plus den Code klein in grau.

## 2. Routen und Navigation

Neuer Hauptpunkt **„Mail & Domains“** in der Navigation (für alle mit `mailboxes.read`).

| Route | Inhalt | Zugriff |
|---|---|---|
| `/mail` | weiter zu `/mail/mailboxes` | `mailboxes.read` |
| `/mail/domains` | Domainliste | `mailboxes.read` (Ändern: `domains.manage`) |
| `/mail/domains/new` | Domain hinzufügen | `domains.manage` |
| `/mail/domains/:id` | Domain-Details mit DNS-Assistent | `mailboxes.read` |
| `/mail/mailboxes` | Postfächer (Verzeichnis) | `mailboxes.read` (Anlegen: `mailboxes.manage`) |
| `/mail/mailboxes/:id` | Postfach-Details: Allgemein, Mitglieder, Weiterleitung, App-Passwörter | `mailboxes.read`; Bereiche nach `my_rights` |
| `/mail/aliases` | Aliasse | `mailboxes.read` (Ändern: `mailboxes.manage`) |
| `/mail/lists` | Verteiler | `mailboxes.read` (Ändern: `mailboxes.manage`) |
| `/mail/storage` | Speicherübersicht | `mailboxes.read` |
| `/mail/settings` | Externe Weiterleitung (Schalter) | sehen alle; ändern `domains.manage` |
| `/mail/connect` | „Mein Mailprogramm verbinden“ (eigene Postfächer + App-Passwörter) | alle |

**Layout:** Desktop: linke Unternavigation (Postfächer, Domains, Aliasse, Verteiler, Speicher, Einstellungen), Inhalt max. 1100 px.
Tablet (768–1023 px): Unternavigation als horizontale, scrollbare Leiste. Handy (< 768 px): Bereichsliste als eigene Seite,
Tabellen werden zu Karten, Dialoge als Vollbild-Sheet von unten, Kopierknöpfe groß (mind. 44 × 44 px).

## 3. Bereiche

### 3.1 Domainliste (`GET /api/domains`)
Karte/Zeile je Domain: Name (Unicode-Anzeige von Punycode, z. B. `bücher.vn`, darunter klein `xn--…`), Zweck-Etikett
(**Business** / **Marketing**), Status-Etikett (`pending_dns` „DNS ausstehend“ gelb, `verified` „Bestätigt“ blau,
`active` „Aktiv“ grün, `suspended` „Gesperrt“ rot), Abgleich (siehe 4.2), Anzahl Postfächer, „Zuletzt geprüft …“ mit Ampel
aus `last_check_overall`. Knopf **„Domain hinzufügen“** (mit `domains.manage`). Leerer Zustand: kurze Erklärung, was eine
eigene Domain bringt, und der Knopf.

### 3.2 Domain hinzufügen (`POST /api/domains`)
Ein Feld „Domain“ (Eingabe tolerant: `https://`, `www.`, Leerzeichen, Großbuchstaben → vorher entfernen und Hinweis zeigen,
was gesendet wird), Auswahl Zweck:
- **Business-Mail** (Standard): „Postfächer und Adressen wie name@ihre-domain“.
- **Marketing-Versand**: „Nur für Newsletter über eine Subdomain wie notify.ihre-domain. Die Einträge stellt der RyhCC-Support bereit.“
  Hinweis, wenn eine Hauptdomain (ohne Subdomain) als Marketing gewählt wird: „Wir empfehlen eine Subdomain, damit Newsletter
  Ihre normale Mail nicht beeinflussen.“
Fehler: `domain_blocked` „Öffentliche Mail-Anbieter wie gmail.com können nicht verwendet werden.“, `domain_taken` „Diese Domain
ist bereits mit einer anderen Organisation verbunden. Wenn sie Ihnen gehört, wenden Sie sich an den Support.“, `domain_exists`
„Diese Domain ist bereits hinzugefügt.“ Nach Erfolg direkt zum Assistenten.

### 3.3 DNS-Assistent (`/mail/domains/:id`)
Oben: Domain, Status, Fortschrittsleiste in **vier Schritten**: **1 Eigentum bestätigen → 2 Einträge setzen → 3 Prüfen →
4 Fertig**. Daten aus `GET /api/domains/{id}/dns` (`records`) und der letzten Prüfung (`GET /api/domains/{id}/checks?limit=1`).

**Schritt 1 – Eigentum bestätigen.** Nur der Eintrag `key = ownership`. Erklärung in Alltagssprache: „Damit niemand fremde
Domains nutzt, setzen Sie einmalig einen TXT-Eintrag. Er ändert nichts an Ihrer Website oder bestehender Mail.“
Knopf **„Jetzt prüfen“** → `POST /api/domains/{id}/verify`. `verified: false` → Ampel rot/gelb mit Text zum `code`
(`ownership_missing` „Eintrag noch nicht gefunden. Änderungen brauchen oft 5–30 Minuten, manchmal bis zu 24 Stunden.“,
`ownership_token_mismatch` „Es gibt einen Eintrag, aber mit anderem Wert. Bitte genau den angezeigten Wert kopieren.“).
`verified: true` → grüner Haken, weiter zu Schritt 2.

**Schritt 2 – Einträge setzen.** Tabelle/Karten aller `records` (ohne ownership), gruppiert: **Pflicht** (`required: true`)
und **Empfohlen/Optional**. Je Eintrag:
- Typ (TXT/MX/CNAME), **Name/Host** in zwei Varianten mit Umschalter „Anbieter verlangt nur den Teil vor der Domain“ (`host`,
  `@` für die Domain selbst) / „vollständiger Name“ (`name`), **Wert**, bei MX **Priorität**, TTL (Vorschlag 3600).
- Je Feld ein **Kopierknopf** (Clipboard-API, Bestätigung „Kopiert“ 2 s, Screenreader-Meldung). Werte in Monospace, umbrechend,
  nie abgeschnitten (DKIM ist lang).
- „Was ist das?“ klappt die Erklärung aus (`explain`-Schlüssel, Texte siehe Abschnitt 6).
- `pending: true` (z. B. DKIM vor Einrichtung des Mailservers): Wert-Feld grau „Wird erzeugt, sobald der Mailserver bereit ist“,
  kein Kopierknopf.
- `suggestion: dns.suggest.dmarc_quarantine`: Hinweis „Nach 2–4 Wochen ohne Probleme auf ‚quarantine‘ umstellen“ mit Knopf, der
  `PATCH /api/domains/{id} { dmarc_policy: "quarantine" }` sendet (nur `domains.manage`, mit Bestätigung).
- Bereich **„Anleitung für Ihren Anbieter“**: anbieterunabhängige Schritte (DNS-Verwaltung öffnen → „Eintrag hinzufügen“ →
  Typ wählen → Name/Host → Wert → speichern) und Hinweise auf typische Fallen: **nur ein SPF-Eintrag** je Domain (bestehenden
  ergänzen statt zweiten anlegen), Anbieter hängen die Domain teils automatisch an (dann nur `host` eintragen),
  Anführungszeichen bei TXT setzen manche Anbieter selbst, alte MX-Einträge entfernen, wenn die Mail umziehen soll
  (Warnung: „Ab dann kommt neue Mail in RyhCC Mail an“).
- Erweiterte Optionen (eingeklappt, `domains.manage`): Schalter MTA-STS und TLS-Berichte (`PATCH mta_sts`, `tls_rpt`),
  DMARC-Berichtsadresse `dmarc_rua`.

**Schritt 3 – Prüfen (Live-Prüfung mit Ampel).** Knopf **„Alles prüfen“** → `POST /api/domains/{id}/check` (Ladeanzeige
„Prüfe DNS …“, kann einige Sekunden dauern). Ergebnis je Eintrag aus `results`:
- Ampel: `ok` grün, `warning` gelb, `missing` grau-rot, `mismatch` rot; dazu Text zum `code` (Abschnitt 7) und ausklappbar
  „Gefunden:“ mit `found`-Werten (Monospace). Bei SPF zusätzlich `details.lookups` („7 von max. 10 DNS-Abfragen“).
- Oben Gesamtergebnis aus `overall` und `ready`. Nach dem Prüfen läuft **kein automatisches Dauer-Polling**; erlaubt ist ein
  Knopf „In 1 Minute erneut prüfen“ (einmalig, Countdown sichtbar). `rate_limited` → „Bitte kurz warten und erneut prüfen.“
- Verlauf: „Frühere Prüfungen“ (eingeklappt) aus `GET /api/domains/{id}/checks`.

**Schritt 4 – Fertig.** Bei `status = active`: „Ihre Domain ist bereit.“ mit Knöpfen „Postfach anlegen“, „Alias anlegen“.
Bei `verified`, aber Mailserver ausstehend (`infrastructure_pending`): Hinweis aus 4.1 statt „Fertig“.

**Marketing-Domains:** Schritt 2 zeigt die vom Support hinterlegten Einträge (`marketing_<n>`); gibt es noch keine
(`marketing_pending`): „Der RyhCC-Support hinterlegt die Einträge für Ihren Newsletter-Versand. Sie werden hier angezeigt.“
Keine Postfächer auf Marketing-Domains (Knöpfe ausblenden; Server: `purpose_mismatch`).

**Domain löschen** (`domains.manage`, Gefahrenbereich unten): Bestätigung durch Eintippen der Domain. `domain_in_use` →
„Bitte zuerst alle Postfächer, Aliasse und Verteiler dieser Domain löschen.“

### 3.4 Postfächer (`GET/POST /api/mail/mailboxes`)
Liste mit Filter Domain und Art (Persönlich/Gemeinsam), Suche im geladenen Bestand, Seiten über `next_cursor`.
Zeile: Adresse, Anzeigename, Art-Etikett, Inhaber (Name aus `/api/org/members`), Speicherbalken `used_bytes / quota_bytes`
(ohne Verbrauch: „–“), Status (`disabled` „Deaktiviert“, `deleting` „Wird gelöscht am {delete_after}“ mit Knopf
„Wiederherstellen“), Abgleich (4.2).

**Anlegen** (Dialog, `mailboxes.manage`): Domain (nur `status` verified/active, Zweck business), Adresse (Feld + „@domain“
fest dahinter, Kleinbuchstaben automatisch, erlaubt `a–z 0–9 . _ + -`), Anzeigename, Art:
- **Persönlich**: Auswahl des Mitglieds (aus `/api/org/members`, nur aktive).
- **Gemeinsam**: z. B. info@, support@ – Mitglieder danach im Postfach festlegen.
Kontingent als Auswahl (0,5 / 1 / 2 / 5 / 10 GB) plus „Eigene Größe“ in GB (Server erwartet `quota_bytes`, Vielfaches von 1 MiB);
darunter **„Noch verfügbar: …“** aus `/api/mail/storage` (`available_bytes`). Fehler: `limit_reached` (storage_bytes)
„Der Speicher Ihres Tarifs reicht dafür nicht. Verkleinern Sie andere Postfächer oder ändern Sie den Tarif.“,
`address_taken` „Diese Adresse ist schon vergeben (Postfach, Alias oder Verteiler).“, `domain_not_verified` „Bitte zuerst
die Domain bestätigen.“, Feldfehler `reserved`, `not_a_member`.

### 3.5 Postfach-Details (`/mail/mailboxes/:id`)
Tabs je nach `my_rights`:
- **Allgemein**: Anzeigename, Kontingent (Fehler `below_usage` „Kleiner als der aktuelle Verbrauch.“), Status
  aktiv/deaktiviert (`PATCH`, `mailboxes.manage`). **Löschen** mit Erklärung: „Das Postfach wird sofort deaktiviert und nach
  30 Tagen endgültig gelöscht. Bis dahin können Sie es wiederherstellen.“ (Bestätigung durch Eintippen der Adresse).
  Wiederherstellen → `POST …/restore`.
- **Mitglieder** (nur gemeinsame Postfächer): Liste mit Häkchen **Lesen**, **Senden als**, **Verwalten**; hinzufügen aus den
  Mitgliedern der Organisation → `PUT …/members/{user_id}`; entfernen → `DELETE` (Hinweis: „Seine App-Passwörter für dieses
  Postfach werden widerrufen.“). „Senden als“/„Verwalten“ setzen „Lesen“ voraus (UI erzwingt das). Bearbeiten nur mit
  `my_rights.members`.
- **Weiterleitung** (`my_rights.forwarding`): bis 10 Zieladressen, Schalter **„Kopie im Postfach behalten“** (Standard an),
  Speichern → `PUT …/forwarding`; leere Liste = aus. Externe Ziele (`external_forwarding_targets`) mit Etikett „Extern“.
  Ist externe Weiterleitung in der Organisation aus, Hinweis vor dem Speichern; `external_forwarding_disabled` →
  „Weiterleitung an fremde Domains ist in Ihrer Organisation ausgeschaltet. Ein Admin kann sie unter Einstellungen erlauben.“
- **App-Passwörter** (`my_rights.app_passwords`, siehe 3.8).

### 3.6 Aliasse (`/mail/aliases`)
Liste: Adresse → Ziele (Postfach-Chips und Adress-Chips, externe mit Etikett „Extern“), Beschreibung, Abgleich.
Anlegen/Bearbeiten (Dialog, `mailboxes.manage`): Domain, Adresse, Ziele aus Postfächern (Mehrfachauswahl mit Suche) und/oder
Adressen (Chips-Eingabe, max. 20), Beschreibung, aktiv/deaktiviert. Empfehlung im leeren Zustand: „Legen Sie `postmaster@` und
`abuse@` als Alias auf ein Admin-Postfach an.“ Fehler wie 3.4/3.5.

### 3.7 Verteiler (`/mail/lists`)
Liste: Adresse, Name, Mitgliederzahl, Moderation, Abgleich. Anlegen/Bearbeiten: Domain, Adresse, Name, Mitglieder (Postfächer und
Adressen gemischt, max. 500; `PATCH` mit `members` ersetzt die Liste), **Moderation** `none` „Jeder darf schreiben“,
`members_only` „Nur Mitglieder“, `moderated` „Freigabe nötig“, optional erlaubte Absender.
**Wenn `requires_list_processor = true`:** gelber Hinweis „Moderierte Verteiler und Absenderbeschränkungen sind vorbereitet, aber
noch nicht aktiv. Der Verteiler wird erst zugestellt, wenn diese Funktion verfügbar ist.“ – passend zu `sync_state = unsupported`
(`last_error = list_processor_required`). Nicht als Fehler, sondern als Info darstellen.

### 3.8 App-Passwörter (Postfach-Tab und `/mail/connect`)
`/mail/connect` zeigt die eigenen Postfächer (persönliche mit Inhaber = ich, gemeinsame mit `my_rights.read`) und je Postfach die
eigenen App-Passwörter (`GET …/app-passwords`: Name, Protokolle, erstellt am; Knopf „Widerrufen“ mit Bestätigung → `DELETE`).
**Neues App-Passwort:** Dialog mit Name (z. B. „iPhone“, „Outlook Büro“) und Protokollen (IMAP Lesen, SMTP Senden – nur wenn
`my_rights.send_as`, Kalender/Kontakte DAV) → `POST`. Danach **einmalige Anzeige**:
- großes Feld mit dem Passwort (Monospace, Gruppen à 4 Zeichen nur optisch; kopiert wird das Original), Kopierknopf,
- Benutzername = `username`, Server-Einstellungen aus `clients` (IMAP 993 SSL, SMTP 465 SSL; zusätzlich 587 STARTTLS aus
  `/api/mail/infrastructure`), je Wert Kopierknopf,
- rote Zeile: „Dieses Passwort wird nur jetzt angezeigt. Wir speichern es nicht.“,
- Schließen nur über „Ich habe es gespeichert“ (kein Klick daneben schließt den Dialog); danach Passwort aus dem Speicher
  entfernen.
Kurzanleitungen (ausklappbar, neutral) für Outlook, Apple Mail/iPhone, Thunderbird, Android-Mail: welche Felder wohin.
Fehler: `pending_infrastructure` (503) siehe 4.1; `mailbox_not_ready` „Das Postfach wird gerade eingerichtet. Bitte später erneut
versuchen.“; `mailcow_error` „Der Mailserver hat die Anfrage abgelehnt. Bitte später erneut versuchen.“ (Code klein in grau);
`limit_reached` (app_passwords) „Maximal 10 aktive App-Passwörter je Postfach.“; Feldfehler `send_not_allowed`.

### 3.9 Speicher (`/mail/storage`)
Großer Balken: Anhänge (`attachments_bytes`) + zugeteilt an Postfächer (`mailbox_allocated_bytes`) von `limit` (oder
„unbegrenzt“), darunter „davon tatsächlich belegt“ (`mailbox_used_bytes`) und „frei zuteilbar“ (`available_bytes`). Tabelle der
Postfächer mit Kontingent, Verbrauch, Prozent (über 90 % gelb, über 100 % rot), sortierbar. `usage_source = none`:
„Verbrauchswerte erscheinen, sobald der Mailserver in Betrieb ist.“ Einheiten mit `Intl.NumberFormat` (MB/GB, 1 GB = 1024³ Byte
wie der Server).

### 3.10 Einstellungen (`/mail/settings`)
Schalter **„Weiterleitung an fremde Domains erlauben“** (`PATCH /api/mail/settings`, nur `domains.manage`), mit Erklärung:
„Erlaubt Weiterleitungen, Aliasse und Verteiler an Adressen außerhalb Ihrer Domains. Risiko: Daten verlassen die Organisation,
und Weiterleitungen können Spam weitertragen. Ausschalten stoppt alle externen Weiterleitungen beim nächsten Abgleich.“
Einschalten mit Bestätigungsdialog.

## 4. Zustände

### 4.1 Infrastruktur ausstehend
Einmal beim Öffnen von „Mail & Domains“ `GET /api/mail/infrastructure` laden. Bei `state = pending_infrastructure` oben in allen
Bereichen ein **blaues Band**: „Der Mailserver wird gerade vorbereitet. Sie können Domains bestätigen und Postfächer planen –
sie werden aktiv, sobald der Server bereit ist. Bis dahin empfangen und senden diese Postfächer keine E-Mails.“
Objekte mit `sync_state = pending_infrastructure` bekommen das Etikett **„Wartet auf Mailserver“** (grau, Uhr-Symbol). Keine
Erfolgsmeldungen wie „Postfach ist bereit“ in diesem Zustand; App-Passwort-Knöpfe deaktiviert mit Tooltip.

### 4.2 Abgleich (`sync_state`)
| Wert | Anzeige |
|---|---|
| `synced` | nichts (oder kleiner grüner Punkt in Details) |
| `pending` | „Wird übernommen …“ (grau) |
| `pending_infrastructure` | „Wartet auf Mailserver“ |
| `error` | „Fehler beim Übernehmen – wird automatisch erneut versucht“ (gelb), Code aus `last_error` klein |
| `unsupported` | „Noch nicht verfügbar“ (Info, siehe 3.7) |
| `not_required` | nichts |
Nach Änderungen die betroffenen Daten nach 10 s und 30 s einmal neu laden (kein Dauer-Polling).

## 5. Fehlercodes (zusätzlich zu CCM1–CCM3)
| Code | Status | Text (en) |
|---|---|---|
| `domain_blocked` | 422 | „Public mail providers like gmail.com can't be used.“ |
| `domain_taken` | 409 | „This domain is already connected to another organisation. If it belongs to you, contact support.“ |
| `domain_exists` | 409 | „This domain has already been added.“ |
| `domain_not_verified` | 409 | „Please confirm the domain first.“ |
| `domain_in_use` | 409 | „Delete all mailboxes, aliases and lists of this domain first.“ |
| `purpose_mismatch` | 422 | „Marketing domains can't have mailboxes.“ |
| `address_taken` | 409 | „This address is already in use (mailbox, alias or list).“ |
| `external_forwarding_disabled` | 403 | „Forwarding to other domains is turned off for your organisation.“ |
| `limit_reached` (+`details.kind`) | 429 | storage_bytes / app_passwords / domains – eigene Texte |
| `mailbox_not_ready` | 409 | „This mailbox is still being set up.“ |
| `mailbox_deleting` | 409 | „This mailbox is scheduled for deletion. Restore it first.“ |
| `not_restorable` | 409 | „This mailbox can't be restored.“ |
| `not_shared` | 422 | „Members are only available for shared mailboxes.“ |
| `pending_infrastructure` | 503 | „The mail server isn't ready yet.“ |
| `mailcow_error` | 502 | „The mail server rejected the request. Please try again later.“ |
| `rate_limited` | 429 | „Please wait a moment and try again.“ |

## 6. Erklärungen für den DNS-Assistenten (`explain`-Schlüssel, Alltagssprache, je 1–3 Sätze)
- `dns.explain.ownership` – Beweist, dass Ihnen die Domain gehört. Ändert nichts an Website oder Mail.
- `dns.explain.mx` – Sagt anderen Mailservern, wohin E-Mails an @ihre-domain zugestellt werden. Ab diesem Eintrag kommt neue Mail bei RyhCC Mail an.
- `dns.explain.spf` – Liste der Server, die im Namen Ihrer Domain senden dürfen. Es darf nur **einen** SPF-Eintrag geben; haben Sie schon einen, ergänzen Sie ihn.
- `dns.explain.dkim` – Digitale Unterschrift für jede gesendete E-Mail. Empfänger erkennen so, dass die Mail echt und unverändert ist.
- `dns.explain.dmarc` – Regel, was Empfänger mit Mails tun sollen, die SPF/DKIM nicht bestehen. Start mit „none“ (nur beobachten), später „quarantine“.
- `dns.explain.autodiscover` / `dns.explain.autoconfig` – Damit Outlook bzw. Thunderbird die Servereinstellungen selbst finden.
- `dns.explain.mta_sts`, `dns.explain.mta_sts_host` – Erzwingt verschlüsselte Zustellung an Ihre Domain (optional).
- `dns.explain.tls_rpt` – Berichte über Verschlüsselungsprobleme bei der Zustellung (optional).
- `dns.explain.marketing` / `dns.explain.marketing_pending` – Einträge für den Newsletter-Versand über Ihre Subdomain.
- `dns.suggest.dmarc_quarantine` – siehe 3.3.

## 7. Prüfcodes (Texte je Code, en/de)
`ownership_ok`, `ownership_missing`, `ownership_token_mismatch`; `mx_ok`, `mx_missing`, `mx_wrong_host` („zeigt auf einen anderen
Server“), `mx_foreign_hosts` („zusätzliche fremde MX-Einträge – Mail kann dort landen“), `mail_host_pending`; `spf_ok`,
`spf_missing`, `spf_multiple_records` („mehrere SPF-Einträge – zu einem zusammenführen“), `spf_include_missing`,
`spf_mail_host_missing`, `spf_allow_all` („+all erlaubt jedem das Senden – unbedingt entfernen“), `spf_no_all`,
`spf_duplicate_mechanism`, `spf_too_many_lookups` („mehr als 10 DNS-Abfragen – manche Empfänger werten SPF dann als Fehler“);
`dkim_ok`, `dkim_missing`, `dkim_key_mismatch`, `dkim_revoked`, `dkim_key_pending`; `dmarc_ok`, `dmarc_missing`,
`dmarc_multiple_records`, `dmarc_invalid`, `dmarc_policy_none` („nur Beobachtung – später verschärfen“); `autodiscover_ok`,
`autodiscover_missing`, `autodiscover_wrong_target`, `autoconfig_*` entsprechend, `mta_sts_*`, `mta_sts_host_*`, `tls_rpt_*`;
`record_ok`, `record_missing`, `record_mismatch` (Marketing); `dns_error` („DNS gerade nicht erreichbar – später erneut prüfen“).

## 8. Barrierefreiheit
Ampeln nie nur über Farbe (Symbol + Text), Kopierknöpfe mit `aria-label` („SPF-Wert kopieren“) und `aria-live`-Bestätigung,
Tastaturbedienung aller Dialoge, Fokus nach dem Schließen zurück auf den auslösenden Knopf, Kontrast ≥ 4.5:1.

## 9. Abnahme (prüft Claude am Server)
- Build fehlerfrei, `i18n:check` grün für en/de/vi, `de.json` vollständig.
- Alle Bereiche auf Handy (375 px), Tablet (768 px) und Desktop bedienbar; Tabellen am Handy als Karten; lange DKIM-Werte
  vollständig sichtbar und kopierbar.
- Mit `state = pending_infrastructure`: Band sichtbar, Etiketten „Wartet auf Mailserver“, keine vorgetäuschte Bereitschaft,
  App-Passwort-Knöpfe deaktiviert.
- App-Passwort erscheint nur im Dialog direkt nach dem Erzeugen, nirgends gespeichert (auch nicht im Query-Cache), nicht in der URL.
- Ohne `domains.manage`/`mailboxes.manage` keine Ändern-Knöpfe; Postfach-Tabs nach `my_rights`; der Server lehnt trotzdem ab.
- Keine DNS-Abfragen und keine Aufrufe außer `/api/*`.

## 10. Reihenfolge
1. Band/Zustände (4.1, 4.2), Navigation, Domainliste, Domain hinzufügen
2. DNS-Assistent (Schritte 1–4, Kopierknöpfe, Prüfung mit Ampeln, Erklärungen)
3. Postfächer (Liste, Anlegen, Details inkl. Mitglieder und Weiterleitung)
4. Aliasse, Verteiler
5. App-Passwörter und „Mailprogramm verbinden“
6. Speicher, Einstellungen

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist.
