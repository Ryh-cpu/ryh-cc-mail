# Sicherheit und Mailfluss – Bestandsaufnahme (Production Readiness)

Stand: Strang Härtung, Migration `core/sql/200_hardening.sql`, Code `core/ccm/r_hardening.py`, `core/ccm/w_hardening.py`,
Tests `core/tests/test_hardening.py`, Vertrag `api/fragments/hardening.yaml`. Basis: main 944522b (Vertrag 2.3.0).

Legende: **B** = Bestand (was existiert), **O** = Ort, **T** = Test, **L** = Lücke, **M** = Maßnahme (✔ umgesetzt, ⧗ Patch,
✋ manueller Schritt, → Empfehlung).

---

## 1 Mandantentrennung

- **B** Rollen `ccm_owner` (NOLOGIN, Eigentümer), `ccm_app` (API), `ccm_worker`; keine mit BYPASSRLS/Superuser. Jede Tabelle mit
  `org_id` hat RLS ENABLE + FORCE und die Policies `tenant` (`org_id = ccm.current_org()`) und `system TO ccm_owner`.
  `db.tenant(org)` setzt `ccm.org_id` je Transaktion. SECURITY DEFINER-Funktionen mit `SET search_path = ''` und
  `ccm.org_guard(_org)` (verhindert, dass `ccm_app` eine fremde Organisation übergibt).
- **O** `core/sql/001_ccm_core.sql` (RLS-Block nach `ccm.log`), alle späteren Migrationen je Tabelle; `core/ccm/db.py` (`tenant`,
  `system`, `_translate`); `ccm.org_guard` (001/002).
- **T** bisher je Strang einzelne Isolationsproben (`test_isolation_and_queue.py`, `test_saas.py` …).
- **L** Keine Invariante, die eine *künftige* Tabelle ohne RLS oder eine Definer-Funktion ohne `search_path` erkennt. SECURITY
  DEFINER-Funktionen waren über PUBLIC ausführbar (Standard von PostgreSQL; nur 002 entzog pauschal).
- **M** ✔ `test_rls_forced_on_every_org_table` (pg_class/information_schema: jede Tabelle mit `org_id` → RLS + FORCE + Policy),
  ✔ `test_security_definer_functions` (fester `search_path`, nicht PUBLIC-ausführbar), ✔ `test_app_roles_cannot_bypass_rls`,
  ✔ 200 entzieht PUBLIC das Ausführungsrecht aller Definer-Funktionen und vergibt es explizit an `ccm_app`/`ccm_worker`
  (gleiche Wirkung, prüfbarer Zustand). Neue Tabellen in 200 mit RLS FORCE (`test_new_tables_are_tenant_isolated`).

## 2 Authentifizierung (OIDC, Ryh Identity)

- **B** Vertraulicher Client gegen Zitadel (`identity.beryh.com`), Authorization Code + PKCE S256, `state` (Hash gespeichert,
  an Cookie `__Host-ccm-login` gebunden), `nonce`, Signaturprüfung über JWKS (RS256/ES256/EdDSA), Pflicht-Claims
  exp/iat/iss/aud/sub/nonce, `azp`-Prüfung, 30 s Toleranz. `email_verified = false` → Abbruch. Öffentliche Registrierung aus.
- **O** `core/ccm/oidc.py` (`authorize_url`, `exchange`, `verify_id_token` Z. 63–66); `core/ccm/app.py` `auth_login` (Z. 217),
  `auth_callback` (Z. 250).
- **T** `test_admin.py` (Callback mit amr), `test_org.py`, `test_saas.py` (Registrierung zu).
- **L** `/auth/callback` ohne Ratenbegrenzung. MFA-Pflicht (`org_security.require_mfa`, laut Vertrag „immer true“) wurde nicht
  durchgesetzt.
- **M** ✔ Begrenzung `/auth/callback` (30/300 s je IP-Präfix wie `/auth/login`). ✔ `CCM_REQUIRE_MFA=1` lehnt Anmeldungen ohne
  zweiten Faktor ab (amr: mfa/otp/u2f/webauthn oder user+hwk/swk, wie `ccm.session_set_mfa`) → `/login?error=mfa_required`.
  Standard aus. ✋ Einschalten erst nach Prüfung von Zitadel (Abschnitt 15).

## 3 Sitzungen

- **B** Cookie `__Host-ccm` (HttpOnly, Secure, SameSite=Strict, Path=/), Laufzeit 12 h (`SESSION_TTL`), Leerlauf 2 h
  (`last_seen`), `org_security.session_hours` kürzt je Organisation. Token zufällig, gespeichert nur SHA-256. Neues Token bei jeder
  Anmeldung. Abmelden löscht die Sitzung; eigene Sitzungen ansehen/beenden (`/api/me/sessions`), Betreiber
  `revoke-sessions`. CSRF: jede Änderung verlangt `X-CCM-Request: 1` + Origin-Prüfung (Middleware `guard`, app.py Z. 187).
- **O** `core/ccm/app.py` (`SESSION_TTL` Z. 31, `guard`, `switch_org` Z. 393), `core/sql/170_saas.sql` (`session_resolve`),
  `core/sql/040_org.sql` (`my_sessions`, `my_sessions_revoke`).
- **T** `test_org.py`, `test_saas.py`, `test_http_smoke.py`.
- **L** Beim Wechsel der Organisation bleibt das Token gleich (keine Rotation).
- **M** ⧗ `docs/patches/hardening-session-rotation.patch` (neues Token bei `POST /api/session/org`). Nicht direkt eingespielt:
  laufende SPA-Anfragen mit altem Cookie bekämen 401 – vorher mit Lovable abstimmen.

## 4 Zugriffskontrolle

- **B** Rollen owner/admin/sender/editor/viewer + eigene Rollen (`ccm.role_permissions`, `custom_roles`), jede Operation mit
  `x-permission` (statisch geprüft gegen den Code). Betreiber getrennt (`ccm.operators`, nur per `deploy/ops/operator.sh`),
  `/api/admin/*`: kein Betreiber 404, ohne MFA 403 `mfa_required`, Schreiben nur `operator_admin` mit Pflichtgrund, jede
  Handlung protokolliert.
- **O** `core/ccm/app.py` `need`, `core/ccm/r_admin.py` `_op`, `core/sql/090_admin.sql` `op_auth`, `op_log`.
- **T** `test_admin.py`, `test_contract_coverage.py` (Negativproben je Recht), `tests/contract/test_static.py`.
- **L** keine.
- **M** ✔ neue Betreiber-Endpunkte nutzen dieselbe Prüfung (`_op` aus r_admin, `ccm.op_auth` in SQL).

## 5 Verschlüsselung

- **B** Ruhende Daten: AES-256-GCM `seal/unseal` (Schlüssel `CCM_SECRET_KEY`, AAD = Datensatz-ID) für Resend-API-Schlüssel
  (`sender_identities.api_key_enc`) und Webmail-Ausgang (`webmail_outbox.payload`, nach Abschluss NULL). Tokens nur als SHA-256,
  IP-Adressen nur gekürzt (/24 bzw. /48). Datenträgerverschlüsselung des Servers liegt beim Hoster. TLS: Caddy (HSTS 1 Jahr,
  includeSubDomains), Mailcow mit MTA-STS. Webhooks: Svix-HMAC-SHA256 mit 300 s Toleranz.
- **O** `core/ccm/security.py` (`seal` Z. 39, `unseal` Z. 44, `ip_prefix` Z. 50, `verify_webhook`), `deploy/Caddyfile` Z. 13.
- **T** `test_units.py`, `test_isolation_and_queue.py`.
- **L** Ungültige Webhook-Signaturen unbegrenzt (Last/Log-Flut). Schlüsselwechsel von `CCM_SECRET_KEY` nicht vorgesehen.
- **M** ✔ Begrenzung ungültiger Signaturen (60/300 s je IP-Präfix, nur Fehlversuche zählen). → Schlüsselrotation
  (`CCM_SECRET_KEY_PREVIOUS` + Neuverschlüsselung) als eigener Schritt; ✋ Schlüssel nur im Secret-Store.

## 6 Eingehender Spam und Viren

- **B** Mailcow: rspamd (reject 15, add_header 6, Greylisting aus), ClamAV an (`SKIP_CLAMD n`), olefy an. Resend-Eingang:
  Anhänge werden im Worker per clamd INSTREAM geprüft; `pending` wird nie versandt. Upload: Endungs-Whitelist + Magic Bytes,
  Richtlinie `allow/scan/block_risky` (`ccm.attachment_ext_allowed`).
- **O** `deploy/mailcow/install.sh` Z. 123, `deploy/mailcow/conf/rspamd-actions.conf`, `core/ccm/worker.py` `scan_round`,
  `core/ccm/app.py` `att_upload` (Z. 718), `core/sql/170_saas.sql` (`risky_extensions`, `attachment_ext_allowed`).
- **T** `test_units.py`, `test_saas.py`, `test_mailbox.py`.
- **L** Weiterleiten/Antworten mit Anhängen (r_mailbox) prüfte `block_risky` nicht (offener Punkt 2 aus `docs/SAAS.md` §12).
- **M** ✔ `_copy_inbound_attachments` und Weiterleiten gesendeter Nachrichten prüfen die Richtlinie; übersprungen mit
  `file_type_blocked_by_policy` (Vertrag mailbox.yaml ergänzt). Test `test_forward_respects_block_risky`.

## 7 Versandgrenzen

- **B** Tarif-Kontingente (Tag/Monat) und Empfänger je Nachricht (`ccm.effective_limits`, `enqueue_message` → 429
  `limit_reached`), Warmup-Stundenkappe je Organisation (`claim_jobs`), Systemmails je Benutzer (196), Webmail je Postfach
  Stunde/Tag + externe Empfänger, Mailcow-Ratelimit je Domain 500/h und je Postfach 100/h, App-Passwörter 10/h je Benutzer.
- **O** `core/sql/196_system_mail_user_limit.sql`, `190_flow_limits.sql`, `150_webmail.sql`, `deploy/mailcow/configure.sh`
  `do_ratelimits`.
- **T** `test_review_fixes.py`, `test_flow_limits.py`, `test_webmail.py`.
- **L** keine harte Lücke; Grenzen je Absenderdomain nur über Mailcow.
- **M** – (Missbrauch über Spitzen siehe 8).

## 8 Missbrauchsschutz

- **B** Betreiberansicht `admin_abuse` (Schwellen, Notbremsen, abgelehnte Sendungen, Spitzen, große Importe, Ratenbegrenzungen),
  Begrenzungen auf öffentlichen Endpunkten (Formulare, Abmeldung, Tracking …).
- **O** `core/sql/090_admin.sql` `admin_abuse`, `core/ccm/app.py` `LIMIT`.
- **T** `test_admin.py`.
- **L** Keine automatische Reaktion auf kompromittierte Konten/Postfächer; Anmeldeanomalien nicht ausgewertet; SMTP-Versand mit
  App-Passwort läuft an der Datenbank vorbei (keine Daten); Link-/Inhaltsprüfung ausgehend fehlt.
- **M** ✔ Wächter `ccm.hard_compromise_watch` (alle 5 min): Spitze (≥ 300 Empfänger/h und ≥ 10× Stundenmaximum der 14 Tage
  davor), Fehlzustellungen (24 h ≥ 20 und ≥ 30 % ab 30 Empfängern), Anmeldung aus neuem Netz (/24 bzw. /48, 30 Tage).
  Sperre bei vielen Fehlzustellungen oder Spitze + neuem Netz → `ccm.send_blocks`, offene Sendungen storniert, Protokoll
  `security.send_blocked`, Betreiberwarnung (`ops_event`), Sicherheitsereignis. Spitze allein und ≥ 5 Netze/24 h → nur Warnung.
  Durchsetzung per Trigger (Einreihen, Kampagnenstart, Webmail) → 403 `sending_locked` (`account_blocked`). Aufheben nur
  `operator_admin` oder owner/admin (`org.security`), nie die gesperrte Person. Schwellen in `ccm.hardening_settings`.
  ✋ Mailcow-Logs (SASL-Anmeldungen, Versand mit App-Passwort) anbinden, Länderdaten (GeoIP) wären nötig für „neues Land“.
  → Ausgehende Link-Reputation (z. B. Safe-Browsing) als eigener Strang.

## 9 Protokollierung

- **B** `ccm.audit` als Hash-Kette (`ccm.log`, advisory lock), ohne Inhalte/Adressen/Schlüssel; Betreiberhandlungen mit Grund;
  technische Ereignisse `ccm.ops_events`. Caddy ohne Access-Log (Tokens in URLs). Worker loggen nur Fehlertypen.
- **O** `core/sql/001_ccm_core.sql` `ccm.log`, `090_admin.sql` `ops_event`, `op_log`.
- **T** `test_isolation_and_queue.py`, `test_admin.py`.
- **L** Keine eigene Sicht auf Sicherheitsereignisse.
- **M** ✔ `ccm.security_events` (nur Zählwerte/IDs, ≤ 2000 Byte, 400 Tage), Betreiber `GET /api/admin/security/events`.

## 10 Trennung klassisch/transaktional vs. Marketing

- **B** Marketing nur über Kampagnen (`orgs.marketing_enabled` + Einwilligung je Kontakt, Sperrliste, Abmeldelink/One-Click);
  `classification = 'marketing'` in Nachrichten ist immer gesperrt (`marketing_locked`). Kampagnenjobs eigene Art `campaign`;
  `claim_jobs` vergibt sie nur bei Status `sending`.
- **O** `core/sql/030_campaigns.sql`, `190_flow_limits.sql` (`claim_jobs`), `core/ccm/w_campaigns.py`.
- **T** `test_campaigns.py`, `test_campaigns_plus.py`.
- **L** Gleiche Resend-Organisation und gleiche Absenderdomain/Return-Path für beide Ströme; keine getrennten Grenzen; Qualität
  nicht je Strom sichtbar.
- **M** ✔ Ströme in Warteschlangen, Statistik, Reputation und `/api/admin/quality` (`by_stream`) getrennt; Reputationspause nur
  für Marketing. ✋ Eigene Subdomain (z. B. `news.<domain>`) bzw. eigener Resend-Stream/-Team für Marketing.

## 11 Warteschlangen und Wiederholungen

- **B** Backoff 60/300/900/1800/3600/7200 s, höchstens 6 Versuche und nur innerhalb 23 h nach dem ersten (Resend-Idempotenz
  `ccm-<job_id>` 24 h), danach `failed`; abgelaufene Leases → `unknown` (nie wiederholt). Eingang bis 8 Versuche, Events mit
  Idempotenzschlüssel, Webmail mit Lease.
- **O** `core/ccm/worker.py` (`BACKOFF`, `send_round`), `core/sql/002_ccm_functions.sql` (`job_result`), 190 (`claim_jobs`).
- **T** `test_isolation_and_queue.py`, `test_e2e_flows.py`.
- **L** Kein Dead-Letter-Überblick, kein kontrolliertes erneutes Einreihen, keine Versuchshistorie.
- **M** ✔ `ccm.send_attempts` (Trigger: Vergabe/Ergebnis je Versuch, Fehler gekürzt, Adressen ersetzt, 180 Tage).
  ✔ `GET /api/admin/queues`, `GET /api/admin/queues/dead-letter`, `POST …/{stream}/{id}/requeue` (nur transaktional innerhalb
  23 h bzw. nie versucht, Events, Eingang; nie `unknown`, nie Marketing/System/Webmail; Kontingent nicht neu reserviert).

## 12 Bounces und Beschwerden

- **B** Resend-Webhooks → `ccm.ingest_event`: hard bounce/complaint → Sperrliste (`hard_bounce`/`complaint`), Notbremse 7 Tage
  ab 50 Mails bei ≥ 4 % Bounce bzw. ≥ 0,08 % Beschwerden (`org_limits.paused_reason` – hält **jeden** Versand an, auch
  transaktional), Warnungen 2 %/0,05 % (`ops_quality_alerts`), Warmup-Stufen nur bei guter Qualität.
- **O** `core/sql/050_review_fixes.sql` (`ingest_event`), `090_admin.sql`, `002` (`warmup_review`).
- **T** `test_review_fixes.py`, `test_admin.py`.
- **L** Keine automatische *Marketing*-Pause vor der Gesamtbremse.
- **M** ✔ Reputationswächter (unten 14). → Notbremse künftig zuerst Marketing anhalten und transaktional nur bei deutlich
  höheren Werten (Verhaltensänderung, mit Betrieb abstimmen).

## 13 Sperrlisten

- **B** Je Organisation, gespeichert als `sha256(org_id:email_norm)`, Gründe hard_bounce/complaint/unsubscribed/manual,
  Geltung `all`/`marketing`; vor jedem Versand erneut geprüft.
- **O** `core/sql/001_ccm_core.sql` (`suppressions`, `email_hash`), `w_campaigns.build_campaign_payload`.
- **T** `test_contacts.py`, `test_campaigns.py`.
- **L** Keine plattformweite Liste (z. B. Spamfallen, wiederholte Beschwerden über Organisationen hinweg).
- **M** → globale, gehashte Liste (eigener Hash ohne org_id) als Entscheidung des Betriebs (Datenschutzprüfung nötig).

## 14 Reputationsschutz

- **B** Notbremse, Warnungen, Warmup (siehe 12), Betreiberansicht Qualität.
- **L** keine Sicht je Strom, keine stromgenaue Reaktion.
- **M** ✔ `ccm.hard_reputation_watch` (alle 5 min) je Organisation und Strom, Fenster 24 h und 7 Tage:
  Marketing ab 50 (7 d) bzw. 30 (24 h) Empfängern: Bounce ≥ 3 % (7 d) / ≥ 8 % (24 h) oder ≥ 2 Beschwerden und ≥ 0,05 % / 0,3 %
  → `ccm.reputation_pauses`, laufende Kampagnen `paused` (`paused_reason reputation`), neue Starts 403 `marketing_locked`
  (`reputation_pause`), Betreiberwarnung. Transaktional: nur Warnung (`transactional_quality_warning`), nie Sperre.
  Betreiber: `GET /api/admin/reputation`, `POST /api/admin/reputation/{org}/marketing/pause|release`.

## 15 Benutzersicherheit und Ryh Identity (2FA, Geräte, Anmeldehistorie)

Geprüft (nur lesend) im Repo `ryh-identity`: reines Deploy-/Konfigurations-Repo für **Zitadel v4.20.5** mit Login v2
(`/ui/v2/login`) und Konsole (`https://identity.beryh.com/ui/console`).

| Funktion | Ryh Identity | RyhCC Mail |
|---|---|---|
| 2FA (TOTP, E-Mail/SMS-OTP, U2F, Passkeys) | Login-v2-Masken vorhanden; welche Faktoren aktiv sind, ist im Repo **nicht** festgelegt | verwaltet nichts; Link `identity_account_url` in `GET /api/me` |
| MFA-Pflicht | Zitadel-Loginrichtlinie `forceMFA` – im Repo **nicht** konfiguriert | `CCM_REQUIRE_MFA=1` prüft amr beim Callback; `session_mfa` in `GET /api/me` |
| Geräte/Sitzungen | Zitadel-Sessions nur per API mit Service-Account-PAT, keine Selbstbedienungsliste im Repo | eigene RyhCC-Sitzungen: `GET /api/me/sessions` (Bestand) |
| Anmeldehistorie | nicht konfiguriert/kein Endpunkt für Benutzer | `GET /api/me/login-history` (aus Protokoll `login`, gekürzte IP, Gerät nicht gespeichert → null) |
| Sicherheitsbenachrichtigungen | nur „Passwort geändert“ | keine (kein paralleler Versand) |
| Abmelden in Identity | `https://identity.beryh.com/ui/v2/login/logout?post_logout_redirect=…` | Oberfläche verlinkt nach `/auth/logout` |

- amr/acr: Zitadel liefert standardmäßig `amr` (pwd, mfa, otp, user, hwk/swk); im Repo nicht dokumentiert. RyhCC wertet amr
  schon für Betreiber aus (`session_set_mfa`). **Keine** parallele Identitätsverwaltung in RyhCC.
- ✋ In Zitadel: Loginrichtlinie `forceMFA` (bzw. „Multifaktor erzwingen“) für die Organisation(en) setzen, Faktoren TOTP +
  Passkey aktivieren, einen echten ID-Token prüfen (amr enthält `mfa`/`otp`/`hwk`), dann `CCM_REQUIRE_MFA=1` setzen.
  ✋ `CCM_IDENTITY_ACCOUNT_URL` setzen (Standard: `<issuer>/ui/console/users/me`). → Benachrichtigung bei neuer Anmeldung in
  Zitadel (Notification-Provider) statt in RyhCC.

## 16 Sicherheits-Header

- **B** Caddy: HSTS, `-Server`, kein Access-Log; Frontend mit strenger CSP, nosniff, `Referrer-Policy no-referrer`,
  `Permissions-Policy`; API setzt selbst `default-src 'none'; frame-ancestors 'none'`, nosniff, no-referrer, no-store.
  CI prüft mit `caddy validate` (`.github/workflows/ci.yml`).
- **O** `deploy/Caddyfile`, `core/ccm/app.py` `guard`.
- **L** keine. **M** keine Änderung.

## 17 Marketing-Rechtsvorgaben (aus `docs/legal/MARKETING-PRUEFUNG.md`, Versandpfad)

- ✔ T1 Kein Öffnungspixel im Modus `aggregate` (nur bei messungsdeckender Einwilligung, Modus `per_recipient`); `tracking.py`
  `Tracker.pixel`. Tracking ist nirgends live.
- ✔ T2 Betreff-Präfix `[QC]`/`[AD]` je Organisation (`ccm.org_marketing_rules`, `auto` = an bei `country = VN`), nur Kampagnen,
  `GET/PUT /api/org/marketing-rules`.
- ✔ T4 Frequenzgrenze je Empfänger und 24 h (Standard VN 3, einstellbar, 0 = aus); überzählige Empfänger mit
  `frequency_limit` übersprungen (`w_campaigns.build_campaign_payload`).
- ✔ T5 `orgs.legal_phone` (`PATCH /api/org/settings`); für VN Pflicht vor Marketingversand (Trigger → 422 `send_blocked`
  `legal_info_missing`, Worker prüft erneut); Absenderangaben im Footer vor dem Abmeldelink (VN oder Telefon gesetzt).
- ✔ T7 `CCM_UNSUB_KEY_PREVIOUS`: alte Abmeldelinks bleiben bei Schlüsselwechsel gültig (`unsub.verify`). → Formular-,
  Umfrage-, DOI- und Event-Tokens leiten ebenfalls aus `CCM_UNSUB_KEY` ab – Rotation dort erst nach gleicher Übergangsprüfung.

## 18 Restrisiken

1. Notbremse stoppt bei Überschreitung weiterhin auch transaktionalen Versand (Bestand, Empfehlung 12).
2. Marketing und transaktional teilen Resend-Konto/Absenderdomain (Reputation koppelt), ✋ Trennung.
3. SMTP-Versand mit App-Passwörtern ist für die Erkennung unsichtbar (nur Mailcow-Ratelimits).
4. Kein GeoIP: „neues Land“ wird als „neues Netz“ angenähert; Mobilfunk kann Fehlalarme (nur Warnungen) erzeugen.
5. Ratenbegrenzer je Prozess (mehrere API-Prozesse → Grenzen multiplizieren sich).
6. Sitzungsrotation beim Organisationswechsel erst mit Patch.
7. MFA-Pflicht wirkt erst nach Zitadel-Konfiguration und `CCM_REQUIRE_MFA=1`.
