# RyhCC Mail – Auftrag CCM8: Betriebszentrale Sicherheit und Mailfluss

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`**. Baut auf CCM2-Betreiber (`/admin`) und dem fertigen Operations Center
auf und ergänzt es; nichts Bestehendes ersetzen.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml`
- `ryh-cc-mail/api/fragments/admin.yaml`
- `ryh-cc-mail/api/fragments/hardening.yaml` (Vertrag dieses Auftrags)
- `ryh-cc-mail/api/fragments/org.yaml` (Feld `legal_phone`)

---

## 0. Regeln

Es gelten alle Regeln aus CCM1/CCM2 unverändert: nur Oberfläche, ein API-Client, relative Aufrufe, `X-CCM-Request: 1` bei
schreibenden Aufrufen, Typen aus dem Vertrag, keine erfundenen Felder (Fehlendes in `docs/ops-api-wuensche.md`), keine
Beispieldaten, kein `localStorage` für Inhalte, Gründe nie in der URL, recharts für Diagramme. Die Sicherheit entscheidet der Server.

Betreiberzugang wie CCM2: `GET /api/admin/me` 200 = Betreiber; 404 = nichts zeigen; 403 `mfa_required` = Karte „Two-factor
sign-in required“. `can_write = false` → alle Aktionsknöpfe ausblenden. Jede Aktion verlangt einen **Grund** (5–500 Zeichen,
Pflichtfeld im Dialog); 422 `invalid` mit `details.fields.reason` am Feld zeigen.

## 1. Navigation (Operations Center)

Neue Einträge unter „Operations“: **Queues**, **Delivery**, **Reputation**, **Security**. Bestehende Seite „Quality“ bekommt eine
Karte je Strom aus `by_stream`.

## 2. Queues (`/admin/ops/queues`)

- `GET /api/admin/queues`, alle 30 s neu laden (nur solange die Seite sichtbar ist).
- Tabelle je `items[]`: Strom (Etikett: transactional „Transactional/classic“, marketing „Marketing“, system „System mails“,
  events „Event mails“, webmail „Webmail (mail server)“, inbound „Inbound fetch“), `depth`, `due`, `deferred`, `sending`,
  ältester Eintrag (`oldest_age_seconds` als „vor 3 min“; > 900 s gelb, > 3600 s rot), `failed_24h`, `dead_letter`.
- Darüber Karten aus `mail_servers[]`: Resend „External provider“; Mailserver mit `status` `not_configured` → grau „Mail server
  not configured“, `queue_not_monitored` → „Mail server queue not monitored here“.
- Klick auf `dead_letter` → Dead-Letter-Liste des Stroms: `GET /api/admin/queues/dead-letter?stream=…&org_id=…` (Seiten über
  `next_cursor`). Spalten: Zeit, Organisation (Link zum Organisationsdetail), Status, Versuche, Fehlercode (`last_error`; `other`
  als „Other error“).
- Knopf **„Requeue“** nur bei `requeueable = true` und `can_write`: Dialog mit Grund → `POST
  /api/admin/queues/dead-letter/{stream}/{id}/requeue`. 409 `conflict` → Text je `details.reason`: `not_requeueable` „This stream
  cannot be requeued (risk of duplicate mails)“, `not_failed` „Entry is no longer failed“, `idempotency_window_expired` „Older than
  23 h – requeue would risk a duplicate“. Erfolg → Liste neu laden.

## 3. Delivery (`/admin/ops/delivery`)

- Filter: Zeitraum (7/30/90 Tage), Strom (alle/transactional/marketing), Organisation (Suche über vorhandene Organisationsliste).
- Diagramm (gestapelte Fläche) aus `GET /api/admin/delivery/stats?group_by=day…`: delivered, deferred, bounced, complained,
  failed je Tag; darunter Quoten (`bounce_rate`, `complaint_rate` in %; null als „–“).
- Umschalter „Group by“ Organisation/Domain/Strom → Tabelle aus derselben Schnittstelle mit `group_by=org|domain|stream`.
- **Zustellprotokoll:** Eingabefeld „Message ID“ (UUID) → `GET /api/admin/delivery/messages/{id}`. Zeigt je Job:
  `message_id_header`, Strom, Status, Versuche als Zeitleiste aus `attempt_log` (claimed → retry → sent …, mit Zeit und Fehler),
  Empfänger als **Domain** mit Status und `detail` (SMTP-Rückmeldung, schon gekürzt), Anbieter-Ereignisse aus `events`.
  Kein Betreff, kein Inhalt – auch nicht nachladen. 404 → „Message not found“.

## 4. Reputation (`/admin/ops/reputation`)

- `GET /api/admin/reputation` (ohne Filter: nur auffällige/aktive Organisationen). Oben die Schwellen aus `thresholds`.
- Tabelle: Organisation, Versandmodus, Warmup-Stufe, Fenster 24 h/7 d je Strom (gesendet, Bounce-%, Beschwerde-%; Werte über
  der Schwelle rot), Spalte „Marketing“: aktive Pause (Grund `bounce_rate` „Bounce rate“, `complaint_rate` „Complaint rate“,
  `operator` „Operator“; „by system“/„by operator“, Zeit, Zahl pausierter Kampagnen), Spalte „Emergency brake“ aus
  `emergency_brake` (rot: hält **allen** Versand der Organisation an; Aufheben weiter über „Resume“ im Organisationsdetail).
- Aktionen (`can_write`): **„Pause marketing“** → `POST /api/admin/reputation/{org_id}/marketing/pause`; **„Release marketing
  pause“** → `…/marketing/release`. Nach Release Hinweis aus `note`: „Paused campaigns stay paused – the organisation resumes
  them.“ 409 → `already_paused` / `not_paused`.
- Hinweistext auf der Seite: „Automatic pauses affect marketing only. Transactional and classic mail keeps flowing.“

## 5. Security (`/admin/ops/security`)

- Reiter **Blocked accounts**: `GET /api/admin/security/blocks?status=active|all&org_id=…`. Spalten: Organisation, Person
  (`display_name`) bzw. Postfach (`mailbox_address`), Grund (`send_spike` „Send spike“, `bad_recipients` „Many failed recipients“,
  `operator` „Operator“), Kennzahlen aus `metrics` (recipients_1h, max_hourly_14d, sent_24h, bad_24h, new_network,
  cancelled_jobs, cancelled_webmail – fehlende Werte weglassen), gesperrt am/von, Status.
  Aktionen: **„Release“** (Dialog mit Grund) → `POST /api/admin/security/blocks/{block_id}/release`; **„Block sending“**
  (Organisation wählen, dann Person aus der Mitgliederliste des Organisationsdetails oder Postfach) → `POST
  /api/admin/security/blocks` (201). 409 `already_blocked`/`not_blocked`.
- Reiter **Events**: `GET /api/admin/security/events?days=…&kind=…&org_id=…`, Seiten über `next_cursor`. Spalten: Zeit, Stufe
  (info/warn/error als Farbe), Art (`kind` übersetzen: send_blocked, send_unblocked, send_anomaly, mailbox_send_anomaly,
  login_many_networks, marketing_paused, marketing_resumed, transactional_quality_warning), Organisation, Kennzahlen aus
  `details` als Schlüssel/Wert.

## 6. Mandantenansicht (nicht Betreiber)

- **Einstellungen → Sicherheit** (Recht `org.security`): Abschnitt „Sending protection“ aus `GET /api/org/security/sending`:
  aktive Sperren (Person/Postfach, Grund, Zeit) mit Knopf **„Release“** (Dialog mit Grund) → `POST
  /api/org/security/blocks/{block_id}/release`. 403 mit `details.reason = self_release` → „You cannot release your own block. Ask
  another admin.“ Darunter Marketingpause und Notbremse als Hinweiskarten (nur lesen).
- **Versandfehler 403 `sending_locked` mit `details.reason = account_blocked`** (Senden, Kampagne, Webmail): Meldung „Sending is
  blocked for your account because of unusual activity. An admin of your organisation or RyhCC support can release it.“
- **Kampagnen 403 `marketing_locked` mit `details.reason = reputation_pause`**: „Marketing is paused because of high bounce or
  complaint rates. Transactional mail is not affected.“
- **Nachrichtendetail** (gesendet, Recht `messages.read`): Knopf „Delivery log“ → `GET /api/messages/{id}/delivery-log`
  (gleiche Zeitleiste wie Betreiber, hier mit vollständigen Empfängeradressen).
- **Einstellungen → Organisation**: Feld „Phone (legal)“ = `legal_phone` (PATCH `/api/org/settings`; 422 → „Invalid phone
  number“). Hinweis bei `country = VN`: „Required for marketing in Vietnam.“
- **Einstellungen → Marketing rules** (lesen `campaigns.read`, ändern `org.settings`): `GET/PUT /api/org/marketing-rules` –
  Präfix-Modus (Auto/On/Off), Präfix `[QC]`/`[AD]`, Frequenzgrenze (leer = Standard, 0 = aus); anzeigen, was wirksam ist
  (`subject_prefix`, `frequency_limit`, `legal_phone_required`/`legal_phone_set`).
- **Kampagnen-Vorschau:** wenn `subject_prefix` gesetzt ist, Betreff in der Vorschau mit Präfix anzeigen (Hinweis „added on send“).

## 7. Konto und Sicherheit des Benutzers

RyhCC verwaltet **keine** 2FA, Passkeys oder Geräte – das macht Ryh Identity.
- Benutzermenü → „Account security“: Status aus `GET /api/me` → `session_mfa` (true: „Signed in with second factor“, false:
  „Signed in without second factor“ + Empfehlung), Knopf **„Manage in Ryh Identity“** öffnet `identity_account_url` in neuem Tab
  (ausblenden, wenn null).
- Liste „Recent sign-ins“ aus `GET /api/me/login-history`: Zeit, Organisation, Netz (`ip_prefix`), Gerät „–“ (nicht gespeichert).
- Bestehende Liste „Active sessions“ (`/api/me/sessions`) bleibt.
- Anmeldeseite: `/login?error=mfa_required` → „Your organisation requires a second factor. Set up an authenticator app or passkey
  in Ryh Identity and sign in again.“

## 8. Abnahme

- Keine Seite zeigt Betreff, Inhalt oder (beim Betreiber) vollständige Empfängeradressen.
- Alle Aktionen nur mit Grund, nur bei `can_write`; Fehlercodes wie oben übersetzt (en/de/vi).
- Leere Zustände ohne Beispieldaten („No blocked accounts“, „No dead letters“).
