-- RyhCC Mail – Strang Webmail-Gateway (Business-Postfächer auf Mailcow über IMAP/Submission/ManageSieve, siehe docs/WEBMAIL.md)
--
-- Grundsatz: Mailinhalte bleiben auf dem Mailserver (Dovecot). Diese Migration speichert nur Steuerdaten:
--   * Einstellungen je Organisation (Rückgängig-Fenster, Empfänger- und Ratenlimits)
--   * Etiketten der Organisation (Name/Farbe → IMAP-Schlüsselwort $ccm_xxxxxxxx)
--   * Standardsignatur je Postfach und Benutzer (Signaturen selbst: ccm.signatures aus Strang Postfach)
--   * Postausgang für verzögerten/geplanten Versand – die fertige Mail liegt nur bis zum Versand verschlüsselt
--     (AES-256-GCM, CCM_SECRET_KEY) in payload und wird beim Versand/Abbruch/Fehler sofort geleert
--   * Snooze-Einträge (Message-ID + UID im Ordner „Snoozed“, Weckzeit)
--   * Filterregeln/Abwesenheit/Weiterleitung/Absenderlisten je Postfach (Quelle der Wahrheit; der Worker übersetzt sie
--     nach Sieve und lädt sie per ManageSieve hoch)
--   * Änderungsstand je Ordner (UIDNEXT/HIGHESTMODSEQ/Zähler) für Benachrichtigungen, aktive Web-Sitzungen, Push-Abos
-- Ohne konfigurierten Mailserver (CCM_IMAP_*) liefern alle Mail-Aufrufe 503 mail_infrastructure_pending.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission) VALUES
  ('owner', 'webmail.use'), ('admin', 'webmail.use'), ('sender', 'webmail.use'), ('viewer', 'webmail.use'),
  ('owner', 'webmail.send'), ('admin', 'webmail.send'), ('sender', 'webmail.send'),
  ('owner', 'webmail.admin'), ('admin', 'webmail.admin')
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.webmail_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  undo_seconds int NOT NULL DEFAULT 10 CHECK (undo_seconds BETWEEN 5 AND 30),
  max_recipients int NOT NULL DEFAULT 50 CHECK (max_recipients BETWEEN 1 AND 100),
  max_external_recipients int NOT NULL DEFAULT 30 CHECK (max_external_recipients BETWEEN 0 AND 100),
  mailbox_hourly_limit int NOT NULL DEFAULT 100 CHECK (mailbox_hourly_limit BETWEEN 1 AND 2000),
  mailbox_daily_limit int NOT NULL DEFAULT 500 CHECK (mailbox_daily_limit BETWEEN 1 AND 10000),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (mailbox_daily_limit >= mailbox_hourly_limit));

-- Etiketten (Organisation). keyword = IMAP-Schlüsselwort, fest je Etikett (Umbenennen ändert nichts an den Mails).
CREATE TABLE IF NOT EXISTS ccm.webmail_tags (
  tag_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 40 AND name !~ '[\x00-\x1f\x7f]'),
  color text NOT NULL DEFAULT '#6b7385' CHECK (color ~ '^#[0-9a-fA-F]{6}$'),
  keyword text NOT NULL CHECK (keyword ~ '^\$ccm_[a-z0-9]{8}$'),
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, keyword));
CREATE UNIQUE INDEX IF NOT EXISTS webmail_tags_name ON ccm.webmail_tags(org_id, lower(name));

-- Standardsignatur je Postfach und Benutzer (mehrere Signaturen je Benutzer: ccm.signatures)
CREATE TABLE IF NOT EXISTS ccm.webmail_signature_defaults (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  signature_id uuid NOT NULL REFERENCES ccm.signatures(signature_id) ON DELETE CASCADE,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (mailbox_id, user_id));

-- Postausgang (Rückgängig-Fenster und geplanter Versand). payload = verschlüsselte Mail + Umschlagempfänger, nur bis zum
-- Versand; Zähler ohne Adressen für Limits und Anzeige.
CREATE TABLE IF NOT EXISTS ccm.webmail_outbox (
  outbox_id uuid PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','sending','sent','failed','cancelled')),
  scheduled boolean NOT NULL DEFAULT false,
  not_before timestamptz NOT NULL,
  payload bytea CHECK (length(payload) <= 40000000),
  rcpt_count int NOT NULL CHECK (rcpt_count BETWEEN 1 AND 100),
  external_count int NOT NULL CHECK (external_count BETWEEN 0 AND 100),
  size_bytes int NOT NULL CHECK (size_bytes >= 0),
  message_id_hdr text CHECK (length(message_id_hdr) <= 500),
  draft_uid bigint,                       -- Entwurf im Ordner Drafts, der nach dem Versand gelöscht wird
  idempotency_key text CHECK (length(idempotency_key) BETWEEN 8 AND 100),
  attempts int NOT NULL DEFAULT 0,
  lease_until timestamptz,
  last_error text CHECK (length(last_error) <= 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz, cancelled_at timestamptz, finished_at timestamptz,
  CHECK (state IN ('queued','sending') OR payload IS NULL),
  CHECK (state NOT IN ('queued','sending') OR payload IS NOT NULL));
CREATE UNIQUE INDEX IF NOT EXISTS webmail_outbox_idem ON ccm.webmail_outbox(mailbox_id, user_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS webmail_outbox_due ON ccm.webmail_outbox(not_before) WHERE state IN ('queued','sending');
CREATE INDEX IF NOT EXISTS webmail_outbox_rate ON ccm.webmail_outbox(mailbox_id, created_at);
CREATE INDEX IF NOT EXISTS webmail_outbox_user ON ccm.webmail_outbox(org_id, user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ccm.webmail_snoozes (
  snooze_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  message_id_hdr text CHECK (length(message_id_hdr) <= 500),
  snoozed_uid bigint,                     -- UID im Ordner Snoozed (falls COPYUID geliefert)
  uidvalidity bigint,
  wake_at timestamptz NOT NULL,
  state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting','woken','cancelled','failed')),
  attempts int NOT NULL DEFAULT 0,
  lease_until timestamptz,
  last_error text CHECK (length(last_error) <= 200),
  created_at timestamptz NOT NULL DEFAULT now(), woken_at timestamptz);
CREATE INDEX IF NOT EXISTS webmail_snoozes_due ON ccm.webmail_snoozes(wake_at) WHERE state = 'waiting';
CREATE INDEX IF NOT EXISTS webmail_snoozes_mb ON ccm.webmail_snoozes(mailbox_id, state, wake_at);

-- Sieve-Quelle je Postfach. Der Worker übersetzt (core/ccm/webmail_sieve.py) und lädt hoch; version steigt bei jeder Änderung.
CREATE TABLE IF NOT EXISTS ccm.webmail_sieve (
  mailbox_id uuid PRIMARY KEY REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  rules jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(rules) = 'array' AND jsonb_array_length(rules) <= 100),
  vacation jsonb NOT NULL DEFAULT '{"enabled": false}'::jsonb CHECK (jsonb_typeof(vacation) = 'object'),
  forwarding jsonb NOT NULL DEFAULT '{"enabled": false, "target": null, "keep_copy": true, "target_status": null}'::jsonb CHECK (jsonb_typeof(forwarding) = 'object'),
  senders jsonb NOT NULL DEFAULT '{"block": [], "allow": []}'::jsonb CHECK (jsonb_typeof(senders) = 'object'),
  version int NOT NULL DEFAULT 1,
  synced_version int,
  sync_state text NOT NULL DEFAULT 'pending' CHECK (sync_state IN ('pending_infrastructure','pending','synced','error')),
  sync_attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  synced_at timestamptz,
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (length(rules::text) + length(vacation::text) + length(forwarding::text) + length(senders::text) <= 400000));
CREATE INDEX IF NOT EXISTS webmail_sieve_due ON ccm.webmail_sieve(next_attempt_at) WHERE sync_state <> 'synced';

-- Aktive Web-Sitzungen je Postfach (für die Abfrage neuer Mails durch den Worker) und Abfrageplan
CREATE TABLE IF NOT EXISTS ccm.webmail_watch (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (mailbox_id, user_id));
CREATE TABLE IF NOT EXISTS ccm.webmail_poll (
  mailbox_id uuid PRIMARY KEY REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  next_poll_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  polled_at timestamptz);
CREATE INDEX IF NOT EXISTS webmail_poll_due ON ccm.webmail_poll(next_poll_at);

-- Zustand je Ordner; change_seq aus einer Sequenz → Cursor für GET /api/webmail/changes
CREATE SEQUENCE IF NOT EXISTS ccm.webmail_change_seq;
CREATE TABLE IF NOT EXISTS ccm.webmail_state (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  folder text NOT NULL CHECK (length(folder) BETWEEN 1 AND 500),
  uidvalidity bigint, uidnext bigint, highestmodseq numeric(20,0), messages int, unseen int,
  change_seq bigint NOT NULL,
  changed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (mailbox_id, folder));
CREATE INDEX IF NOT EXISTS webmail_state_seq ON ccm.webmail_state(org_id, change_seq);

-- Benachrichtigungseinstellungen je Benutzer (Organisation). Ausgewertet von späteren Strängen (Push, Digest, Zusammenarbeit).
CREATE TABLE IF NOT EXISTS ccm.webmail_notification_settings (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  new_mail boolean NOT NULL DEFAULT true,
  mentions boolean NOT NULL DEFAULT true,
  assignments boolean NOT NULL DEFAULT true,
  campaign_done boolean NOT NULL DEFAULT true,
  digest text NOT NULL DEFAULT 'off' CHECK (digest IN ('off','daily','weekly')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id));

-- Web-Push-Abos (Vorbereitung; Versand von Push-Nachrichten ist ein späterer Schritt, siehe docs/WEBMAIL.md)
CREATE TABLE IF NOT EXISTS ccm.webmail_push_subscriptions (
  subscription_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  endpoint text NOT NULL CHECK (length(endpoint) BETWEEN 12 AND 1000 AND endpoint ~ '^https://[^\s]+$'),
  p256dh text NOT NULL CHECK (p256dh ~ '^[A-Za-z0-9_-]{40,200}={0,2}$'),
  auth text NOT NULL CHECK (auth ~ '^[A-Za-z0-9_-]{8,64}={0,2}$'),
  created_at timestamptz NOT NULL DEFAULT now(), last_used_at timestamptz,
  UNIQUE (user_id, endpoint));

-- =====================================================================================================
-- Row-Level-Security
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['webmail_settings','webmail_tags','webmail_signature_defaults','webmail_outbox','webmail_snoozes',
                           'webmail_sieve','webmail_watch','webmail_poll','webmail_state','webmail_push_subscriptions',
                           'webmail_notification_settings'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- =====================================================================================================
-- Rechteprüfung (auch zum Versandzeitpunkt): aktives Mitglied mit webmail.send, Postfach aktiv und im Mailserver,
-- Domain nicht gesperrt, persönlich = Inhaber, gemeinsam = Mitglied mit Lesen + Senden-als.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.webmail_may_send(_org text, _mailbox uuid, _user uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ccm.org_guard(_org)
     AND EXISTS (SELECT 1 FROM ccm.memberships ms JOIN ccm.users u ON u.user_id = ms.user_id JOIN ccm.orgs o ON o.org_id = ms.org_id
                   JOIN ccm.role_permissions rp ON rp.role = ms.role AND rp.permission = 'webmail.send'
                  WHERE ms.org_id = _org AND ms.user_id = _user AND ms.status = 'active' AND u.status = 'active'
                    AND o.status IN ('onboarding','active'))
     AND EXISTS (SELECT 1 FROM ccm.mailboxes m JOIN ccm.mail_domains d ON d.domain_id = m.domain_id
                  WHERE m.mailbox_id = _mailbox AND m.org_id = _org AND m.status = 'active' AND m.mailcow_synced_at IS NOT NULL
                    AND d.status <> 'suspended' AND d.deleted_at IS NULL
                    AND ((m.kind = 'personal' AND m.owner_user_id = _user)
                         OR EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = m.mailbox_id AND mm.user_id = _user
                                                                          AND mm.can_read AND mm.can_send_as))) $f$;

-- Lesen/Organisieren (für Worker: Snooze)
CREATE OR REPLACE FUNCTION ccm.webmail_may_read(_org text, _mailbox uuid, _user uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ccm.org_guard(_org)
     AND EXISTS (SELECT 1 FROM ccm.memberships ms JOIN ccm.users u ON u.user_id = ms.user_id
                  WHERE ms.org_id = _org AND ms.user_id = _user AND ms.status = 'active' AND u.status = 'active')
     AND EXISTS (SELECT 1 FROM ccm.mailboxes m
                  WHERE m.mailbox_id = _mailbox AND m.org_id = _org AND m.status = 'active' AND m.mailcow_synced_at IS NOT NULL
                    AND ((m.kind = 'personal' AND m.owner_user_id = _user)
                         OR EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = m.mailbox_id AND mm.user_id = _user
                                                                          AND mm.can_read))) $f$;

-- =====================================================================================================
-- Worker: Postausgang
-- =====================================================================================================
-- Fällige Einträge vergeben (SKIP LOCKED). Abgelaufene Leases ('sending', Worker abgestürzt) werden NICHT erneut gesendet
-- (höchstens einmal zustellen): failed/interrupted – der Benutzer prüft den Ordner „Gesendet“.
CREATE OR REPLACE FUNCTION ccm.webmail_outbox_claim(_limit int, _lease interval DEFAULT interval '3 minutes')
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record;
BEGIN
  UPDATE ccm.webmail_outbox SET state = 'failed', payload = NULL, last_error = 'interrupted', finished_at = now(), lease_until = NULL
   WHERE state = 'sending' AND lease_until < now();
  FOR r IN
    SELECT o.*, m.address, m.display_name FROM ccm.webmail_outbox o JOIN ccm.mailboxes m ON m.mailbox_id = o.mailbox_id
     WHERE o.state = 'queued' AND o.not_before <= now()
     ORDER BY o.not_before LIMIT greatest(least(coalesce(_limit, 10), 100), 1) FOR UPDATE OF o SKIP LOCKED
  LOOP
    IF NOT ccm.webmail_may_send(r.org_id, r.mailbox_id, r.user_id) THEN
      UPDATE ccm.webmail_outbox SET state = 'failed', payload = NULL, last_error = 'revalidation_failed', finished_at = now()
       WHERE outbox_id = r.outbox_id;
      PERFORM ccm.log(r.org_id, r.user_id, 'system', 'webmail.send_failed', 'webmail_outbox', r.outbox_id::text,
                      '{"error": "revalidation_failed"}'::jsonb, NULL);
      CONTINUE;
    END IF;
    UPDATE ccm.webmail_outbox SET state = 'sending', attempts = attempts + 1, lease_until = now() + _lease
     WHERE outbox_id = r.outbox_id;
    RETURN NEXT jsonb_build_object('outbox_id', r.outbox_id, 'org_id', r.org_id, 'mailbox_id', r.mailbox_id,
      'user_id', r.user_id, 'address', r.address, 'payload', encode(r.payload, 'base64'), 'attempts', r.attempts + 1,
      'draft_uid', r.draft_uid, 'message_id_hdr', r.message_id_hdr);
  END LOOP;
END $f$;

-- Ergebnis: sent | retry | failed. _note: Hinweis bei Erfolg (z. B. sent_copy_failed)
CREATE OR REPLACE FUNCTION ccm.webmail_outbox_done(_id uuid, _outcome text, _error text, _retry_at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.webmail_outbox; err text := left(regexp_replace(coalesce(_error, ''), '[^a-z0-9_:.-]', '', 'gi'), 200);
BEGIN
  SELECT * INTO o FROM ccm.webmail_outbox WHERE outbox_id = _id FOR UPDATE;
  IF NOT FOUND OR o.state <> 'sending' THEN RETURN; END IF;
  IF _outcome = 'sent' THEN
    UPDATE ccm.webmail_outbox SET state = 'sent', payload = NULL, sent_at = now(), finished_at = now(), lease_until = NULL,
           last_error = nullif(err, '') WHERE outbox_id = _id;
    PERFORM ccm.log(o.org_id, o.user_id, 'system', 'webmail.sent', 'webmail_outbox', _id::text,
                    jsonb_build_object('recipients', o.rcpt_count, 'external', o.external_count), NULL);
  ELSIF _outcome = 'retry' AND o.attempts < 5 THEN
    UPDATE ccm.webmail_outbox SET state = 'queued', lease_until = NULL, last_error = nullif(err, ''),
           not_before = greatest(coalesce(_retry_at, now() + interval '1 minute'), now()) WHERE outbox_id = _id;
  ELSE
    UPDATE ccm.webmail_outbox SET state = 'failed', payload = NULL, finished_at = now(), lease_until = NULL,
           last_error = coalesce(nullif(err, ''), 'failed') WHERE outbox_id = _id;
    PERFORM ccm.log(o.org_id, o.user_id, 'system', 'webmail.send_failed', 'webmail_outbox', _id::text,
                    jsonb_build_object('error', coalesce(nullif(err, ''), 'failed')), NULL);
  END IF;
END $f$;

-- =====================================================================================================
-- Worker: Snooze
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.webmail_snooze_claim(_limit int, _lease interval DEFAULT interval '3 minutes')
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT s.*, m.address FROM ccm.webmail_snoozes s JOIN ccm.mailboxes m ON m.mailbox_id = s.mailbox_id
     WHERE s.state = 'waiting' AND s.wake_at <= now() AND (s.lease_until IS NULL OR s.lease_until < now())
     ORDER BY s.wake_at LIMIT greatest(least(coalesce(_limit, 20), 200), 1) FOR UPDATE OF s SKIP LOCKED
  LOOP
    -- Auch wenn der Benutzer inzwischen keinen Zugriff mehr hat, wird die Mail in den Posteingang zurückgelegt:
    -- sie gehört dem Postfach, nicht dem Benutzer.
    UPDATE ccm.webmail_snoozes SET lease_until = now() + _lease, attempts = attempts + 1 WHERE snooze_id = r.snooze_id;
    RETURN NEXT jsonb_build_object('snooze_id', r.snooze_id, 'org_id', r.org_id, 'mailbox_id', r.mailbox_id, 'address', r.address,
      'message_id_hdr', r.message_id_hdr, 'snoozed_uid', r.snoozed_uid, 'uidvalidity', r.uidvalidity, 'attempts', r.attempts + 1);
  END LOOP;
END $f$;

CREATE OR REPLACE FUNCTION ccm.webmail_snooze_done(_id uuid, _ok boolean, _error text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.webmail_snoozes; err text := left(regexp_replace(coalesce(_error, 'error'), '[^a-z0-9_:.-]', '', 'gi'), 200);
BEGIN
  SELECT * INTO s FROM ccm.webmail_snoozes WHERE snooze_id = _id FOR UPDATE;
  IF NOT FOUND OR s.state <> 'waiting' THEN RETURN; END IF;
  IF _ok THEN
    UPDATE ccm.webmail_snoozes SET state = 'woken', woken_at = now(), lease_until = NULL, last_error = NULL WHERE snooze_id = _id;
  ELSIF s.attempts >= 10 OR err = 'message_gone' THEN
    UPDATE ccm.webmail_snoozes SET state = 'failed', lease_until = NULL, last_error = err WHERE snooze_id = _id;
  ELSE
    UPDATE ccm.webmail_snoozes SET lease_until = now() + least(interval '6 hours', interval '1 minute' * power(2, least(s.attempts, 12))),
           last_error = err WHERE snooze_id = _id;
  END IF;
END $f$;

-- =====================================================================================================
-- Worker: Sieve-Abgleich
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.webmail_sieve_claim(_limit int, _lease interval DEFAULT interval '5 minutes')
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT s.*, m.address, m.status AS mb_status, o.timezone,
           coalesce((SELECT ms.external_forwarding FROM ccm.mail_settings ms WHERE ms.org_id = s.org_id), false) AS ext_ok
      FROM ccm.webmail_sieve s JOIN ccm.mailboxes m ON m.mailbox_id = s.mailbox_id JOIN ccm.orgs o ON o.org_id = s.org_id
     WHERE s.sync_state <> 'synced' AND s.next_attempt_at <= now() AND m.status = 'active' AND m.mailcow_synced_at IS NOT NULL
     ORDER BY s.next_attempt_at LIMIT greatest(least(coalesce(_limit, 20), 200), 1) FOR UPDATE OF s SKIP LOCKED
  LOOP
    UPDATE ccm.webmail_sieve SET next_attempt_at = now() + _lease WHERE mailbox_id = r.mailbox_id;
    RETURN NEXT jsonb_build_object('mailbox_id', r.mailbox_id, 'org_id', r.org_id, 'address', r.address, 'version', r.version,
      'rules', r.rules, 'vacation', r.vacation, 'forwarding', r.forwarding, 'senders', r.senders, 'timezone', r.timezone,
      'external_forwarding', r.ext_ok,
      'org_domains', (SELECT coalesce(jsonb_agg(d.domain ORDER BY d.domain), '[]'::jsonb) FROM ccm.mail_domains d
                       WHERE d.org_id = r.org_id AND d.deleted_at IS NULL AND d.purpose = 'business'),
      'tags', (SELECT coalesce(jsonb_object_agg(t.tag_id::text, t.keyword), '{}'::jsonb) FROM ccm.webmail_tags t WHERE t.org_id = r.org_id),
      'own_addresses', (SELECT coalesce(jsonb_agg(DISTINCT x), '[]'::jsonb) FROM (
                          SELECT r.address AS x
                          UNION SELECT a.address FROM ccm.mail_aliases a
                           WHERE a.org_id = r.org_id AND r.mailbox_id = ANY (a.target_mailbox_ids) AND a.status = 'active') q));
  END LOOP;
END $f$;

CREATE OR REPLACE FUNCTION ccm.webmail_sieve_done(_mailbox uuid, _version int, _ok boolean, _error text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE err text := left(regexp_replace(coalesce(_error, 'error'), '[^a-z0-9_:.-]', '', 'gi'), 200);
BEGIN
  IF _ok THEN
    -- nur übernehmen, wenn sich die Quelle inzwischen nicht geändert hat (sonst bleibt pending)
    UPDATE ccm.webmail_sieve SET sync_state = CASE WHEN version = _version THEN 'synced' ELSE 'pending' END,
           synced_version = _version, synced_at = now(), sync_attempts = 0, last_error = NULL, next_attempt_at = now()
     WHERE mailbox_id = _mailbox;
  ELSE
    UPDATE ccm.webmail_sieve SET sync_state = 'error', sync_attempts = sync_attempts + 1, last_error = err,
           next_attempt_at = now() + least(interval '6 hours', interval '1 minute' * power(2, least(sync_attempts, 12)))
     WHERE mailbox_id = _mailbox;
  END IF;
END $f$;

-- =====================================================================================================
-- Worker: Abfrage neuer Mails (nur Postfächer mit aktiver Web-Sitzung in den letzten 15 Minuten)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.webmail_poll_claim(_limit int, _interval interval DEFAULT interval '30 seconds')
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT p.mailbox_id, p.org_id, m.address FROM ccm.webmail_poll p JOIN ccm.mailboxes m ON m.mailbox_id = p.mailbox_id
     WHERE p.next_poll_at <= now() AND m.status = 'active' AND m.mailcow_synced_at IS NOT NULL
       AND EXISTS (SELECT 1 FROM ccm.webmail_watch w WHERE w.mailbox_id = p.mailbox_id AND w.last_seen_at > now() - interval '15 minutes')
     ORDER BY p.next_poll_at LIMIT greatest(least(coalesce(_limit, 20), 200), 1) FOR UPDATE OF p SKIP LOCKED
  LOOP
    UPDATE ccm.webmail_poll SET next_poll_at = now() + _interval WHERE mailbox_id = r.mailbox_id;
    RETURN NEXT jsonb_build_object('mailbox_id', r.mailbox_id, 'org_id', r.org_id, 'address', r.address,
      'known', (SELECT coalesce(jsonb_object_agg(s.folder, jsonb_build_object('uidvalidity', s.uidvalidity, 'uidnext', s.uidnext,
                  'highestmodseq', s.highestmodseq, 'messages', s.messages, 'unseen', s.unseen)), '{}'::jsonb)
                  FROM ccm.webmail_state s WHERE s.mailbox_id = r.mailbox_id));
  END LOOP;
END $f$;

-- _states: {"<folder>": {"uidvalidity", "uidnext", "highestmodseq", "messages", "unseen"}}; nur Änderungen erhalten eine neue change_seq.
-- Ordner, die es nicht mehr gibt, werden entfernt (mit _complete = true).
CREATE OR REPLACE FUNCTION ccm.webmail_state_update(_mailbox uuid, _states jsonb, _complete boolean, _error text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE org text; k text; v jsonb; n int := 0; cur ccm.webmail_state;
BEGIN
  SELECT p.org_id INTO org FROM ccm.webmail_poll p WHERE p.mailbox_id = _mailbox;
  IF org IS NULL THEN SELECT m.org_id INTO org FROM ccm.mailboxes m WHERE m.mailbox_id = _mailbox; END IF;
  IF org IS NULL OR NOT ccm.org_guard(org) THEN RETURN 0; END IF;
  IF _error IS NOT NULL THEN
    UPDATE ccm.webmail_poll SET last_error = left(regexp_replace(_error, '[^a-z0-9_:.-]', '', 'gi'), 200) WHERE mailbox_id = _mailbox;
    RETURN 0;
  END IF;
  FOR k, v IN SELECT * FROM jsonb_each(coalesce(_states, '{}'::jsonb)) LOOP
    IF length(k) NOT BETWEEN 1 AND 500 THEN CONTINUE; END IF;
    SELECT * INTO cur FROM ccm.webmail_state WHERE mailbox_id = _mailbox AND folder = k FOR UPDATE;
    IF NOT FOUND THEN
      INSERT INTO ccm.webmail_state(org_id, mailbox_id, folder, uidvalidity, uidnext, highestmodseq, messages, unseen, change_seq)
      VALUES (org, _mailbox, k, (v->>'uidvalidity')::bigint, (v->>'uidnext')::bigint, (v->>'highestmodseq')::numeric,
              (v->>'messages')::int, (v->>'unseen')::int, nextval('ccm.webmail_change_seq'));
      n := n + 1;
    ELSIF cur.uidvalidity IS DISTINCT FROM (v->>'uidvalidity')::bigint OR cur.uidnext IS DISTINCT FROM (v->>'uidnext')::bigint
       OR cur.highestmodseq IS DISTINCT FROM (v->>'highestmodseq')::numeric OR cur.messages IS DISTINCT FROM (v->>'messages')::int
       OR cur.unseen IS DISTINCT FROM (v->>'unseen')::int THEN
      UPDATE ccm.webmail_state SET uidvalidity = (v->>'uidvalidity')::bigint, uidnext = (v->>'uidnext')::bigint,
             highestmodseq = (v->>'highestmodseq')::numeric, messages = (v->>'messages')::int, unseen = (v->>'unseen')::int,
             change_seq = nextval('ccm.webmail_change_seq'), changed_at = now()
       WHERE mailbox_id = _mailbox AND folder = k;
      n := n + 1;
    END IF;
  END LOOP;
  IF _complete THEN
    DELETE FROM ccm.webmail_state WHERE mailbox_id = _mailbox AND NOT (_states ? folder);
  END IF;
  UPDATE ccm.webmail_poll SET polled_at = now(), last_error = NULL WHERE mailbox_id = _mailbox;
  RETURN n;
END $f$;

-- Aufräumen: Inhalte im Postausgang nie länger als nötig; erledigte Einträge nach 30 Tagen, alte Snoozes, Sitzungen
CREATE OR REPLACE FUNCTION ccm.webmail_housekeeping() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a int; b int; c int;
BEGIN
  DELETE FROM ccm.webmail_outbox WHERE state IN ('sent','failed','cancelled') AND coalesce(finished_at, cancelled_at, created_at) < now() - interval '30 days';
  GET DIAGNOSTICS a = ROW_COUNT;
  DELETE FROM ccm.webmail_snoozes WHERE state <> 'waiting' AND created_at < now() - interval '30 days';
  GET DIAGNOSTICS b = ROW_COUNT;
  DELETE FROM ccm.webmail_watch WHERE last_seen_at < now() - interval '1 day';
  GET DIAGNOSTICS c = ROW_COUNT;
  DELETE FROM ccm.webmail_poll p WHERE NOT EXISTS (SELECT 1 FROM ccm.webmail_watch w WHERE w.mailbox_id = p.mailbox_id);
  RETURN a + b + c;
END $f$;

-- =====================================================================================================
-- Rechte auf Tabellen und Funktionen
-- =====================================================================================================
GRANT SELECT, INSERT, UPDATE ON ccm.webmail_settings TO ccm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.webmail_tags, ccm.webmail_signature_defaults, ccm.webmail_push_subscriptions TO ccm_app;
GRANT SELECT, INSERT ON ccm.webmail_outbox TO ccm_app;
GRANT UPDATE (state, payload, cancelled_at, finished_at) ON ccm.webmail_outbox TO ccm_app;       -- nur Abbrechen
GRANT SELECT, INSERT ON ccm.webmail_snoozes TO ccm_app;
GRANT UPDATE (state, wake_at) ON ccm.webmail_snoozes TO ccm_app;
GRANT SELECT, INSERT ON ccm.webmail_sieve TO ccm_app;
GRANT UPDATE (rules, vacation, forwarding, senders, version, sync_state, next_attempt_at, updated_by, updated_at) ON ccm.webmail_sieve TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.webmail_watch, ccm.webmail_poll TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.webmail_notification_settings TO ccm_app;
GRANT SELECT ON ccm.webmail_state TO ccm_app;

REVOKE ALL ON FUNCTION ccm.webmail_may_send(text, uuid, uuid), ccm.webmail_may_read(text, uuid, uuid),
  ccm.webmail_outbox_claim(int, interval), ccm.webmail_outbox_done(uuid, text, text, timestamptz),
  ccm.webmail_snooze_claim(int, interval), ccm.webmail_snooze_done(uuid, boolean, text),
  ccm.webmail_sieve_claim(int, interval), ccm.webmail_sieve_done(uuid, int, boolean, text),
  ccm.webmail_poll_claim(int, interval), ccm.webmail_state_update(uuid, jsonb, boolean, text), ccm.webmail_housekeeping()
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.webmail_may_send(text, uuid, uuid), ccm.webmail_may_read(text, uuid, uuid),
  ccm.webmail_state_update(uuid, jsonb, boolean, text) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.webmail_may_send(text, uuid, uuid), ccm.webmail_may_read(text, uuid, uuid),
  ccm.webmail_outbox_claim(int, interval), ccm.webmail_outbox_done(uuid, text, text, timestamptz),
  ccm.webmail_snooze_claim(int, interval), ccm.webmail_snooze_done(uuid, boolean, text),
  ccm.webmail_sieve_claim(int, interval), ccm.webmail_sieve_done(uuid, int, boolean, text),
  ccm.webmail_poll_claim(int, interval), ccm.webmail_state_update(uuid, jsonb, boolean, text), ccm.webmail_housekeeping()
TO ccm_worker;
RESET ROLE;
