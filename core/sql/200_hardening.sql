-- RyhCC Mail – Production Readiness: Sicherheit und Mailfluss (Bestandsaufnahme docs/SICHERHEIT-BESTAND.md).
--
--  1  Sicherheitsereignisse (ccm.security_events) – nur Zählwerte/IDs, nie Inhalte oder Adressen
--  2  Versandsperren je Benutzer/Postfach (ccm.send_blocks) bei Verdacht auf kompromittiertes Konto; Durchsetzung über Trigger
--     auf messages (draft → eingereiht), campaigns (Start/Planung/Fortsetzen) und webmail_outbox (neue Sendung).
--     Entsperren nur Betreiber (operator_admin) oder owner/admin der Organisation (Recht org.security, nie die gesperrte Person).
--  3  Reputationswächter: Bounce-/Beschwerdequote je Organisation und Strom (transaktional/klassisch vs. Marketing) über gleitende
--     Fenster (24 h, 7 Tage). Überschreitung → NUR Marketing pausieren (ccm.reputation_pauses, laufende Kampagnen 'paused',
--     neue Starts 403 marketing_locked {reason: reputation_pause}) + Betreiberwarnung. Transaktionaler Verkehr wird nie blockiert
--     (nur Warnung); die bestehende Notbremse (002/050, Resend-Grenzen 4 % / 0,08 %) bleibt unverändert.
--  4  Versuchsprotokoll je Versandjob (ccm.send_attempts, Trigger auf send_jobs) für das inhaltsfreie Zustellprotokoll
--  5  Betreiber-Funktionen: Warteschlangen je Strom, Dead-Letter (Liste, erneut einreihen), Zustellstatistik, Reputation,
--     Sperren, Sicherheitsereignisse, Zustellprotokoll je Nachricht. Prüfung wie 090 (ccm.op_auth, jede Handlung protokolliert).
--  6  Mandanten-Funktionen: eigene Sperren/Reputation lesen, Sperre aufheben, Zustellprotokoll eigener Nachrichten,
--     lokale Anmeldehistorie (aus dem Protokoll), MFA-Nachweis der Sitzung.
--  7  Rechte: keine SECURITY DEFINER-Funktion mehr über PUBLIC ausführbar (Rechte explizit an ccm_app/ccm_worker, keine Änderung
--     der Wirkung – PUBLIC umfasste genau diese Rollen).
-- Bestehende Funktionen werden NICHT ersetzt (keine CREATE OR REPLACE auf Funktionen anderer Stränge).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- 0  Schwellen (eine Zeile; Änderung nur per SQL durch den Betrieb, dokumentiert in SICHERHEIT-BESTAND.md)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.hardening_settings (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  rep_min_sample_7d int NOT NULL DEFAULT 50 CHECK (rep_min_sample_7d >= 10),
  rep_min_sample_24h int NOT NULL DEFAULT 30 CHECK (rep_min_sample_24h >= 10),
  rep_bounce_7d numeric NOT NULL DEFAULT 0.03 CHECK (rep_bounce_7d > 0 AND rep_bounce_7d < 1),
  rep_complaint_7d numeric NOT NULL DEFAULT 0.0005 CHECK (rep_complaint_7d > 0 AND rep_complaint_7d < 1),
  rep_bounce_24h numeric NOT NULL DEFAULT 0.08 CHECK (rep_bounce_24h > 0 AND rep_bounce_24h < 1),
  rep_complaint_24h numeric NOT NULL DEFAULT 0.003 CHECK (rep_complaint_24h > 0 AND rep_complaint_24h < 1),
  rep_min_complaints int NOT NULL DEFAULT 2 CHECK (rep_min_complaints >= 1),
  compromise_auto_block boolean NOT NULL DEFAULT true,
  spike_min_recipients int NOT NULL DEFAULT 300 CHECK (spike_min_recipients >= 10),
  spike_factor numeric NOT NULL DEFAULT 10 CHECK (spike_factor >= 2),
  bad_min int NOT NULL DEFAULT 20 CHECK (bad_min >= 5),
  bad_rate numeric NOT NULL DEFAULT 0.3 CHECK (bad_rate > 0 AND bad_rate < 1),
  bad_min_sample int NOT NULL DEFAULT 30 CHECK (bad_min_sample >= 5),
  login_networks_24h int NOT NULL DEFAULT 5 CHECK (login_networks_24h >= 2),
  updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO ccm.hardening_settings(id) VALUES (true) ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- 1  Tabellen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.security_events (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  org_id text REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_.]{1,59}$'),
  level text NOT NULL CHECK (level IN ('info','warn','error')),
  user_id uuid,
  mailbox_id uuid,
  details jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 2000));
CREATE INDEX IF NOT EXISTS security_events_at ON ccm.security_events(at DESC);
CREATE INDEX IF NOT EXISTS security_events_org ON ccm.security_events(org_id, at DESC);

CREATE TABLE IF NOT EXISTS ccm.send_blocks (
  block_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid REFERENCES ccm.users(user_id),
  mailbox_id uuid REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  reason text NOT NULL CHECK (reason IN ('send_spike','bad_recipients','operator')),
  metrics jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(metrics::text) <= 2000),
  note text CHECK (length(note) <= 500),
  blocked_at timestamptz NOT NULL DEFAULT now(),
  blocked_by text NOT NULL,                                -- 'system' | 'operator:<id>'
  released_at timestamptz,
  released_by text,                                        -- 'operator:<id>' | 'user:<id>'
  release_reason text CHECK (length(release_reason) <= 500),
  CHECK ((user_id IS NULL) <> (mailbox_id IS NULL)),
  CHECK ((released_at IS NULL) = (released_by IS NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS send_blocks_user_active ON ccm.send_blocks(org_id, user_id) WHERE released_at IS NULL AND user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS send_blocks_mailbox_active ON ccm.send_blocks(mailbox_id) WHERE released_at IS NULL AND mailbox_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS send_blocks_org ON ccm.send_blocks(org_id, blocked_at DESC);

CREATE TABLE IF NOT EXISTS ccm.reputation_pauses (
  pause_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  stream text NOT NULL DEFAULT 'marketing' CHECK (stream IN ('marketing')),
  reason text NOT NULL CHECK (reason IN ('bounce_rate','complaint_rate','operator')),
  metrics jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(metrics::text) <= 2000),
  paused_at timestamptz NOT NULL DEFAULT now(),
  paused_by text NOT NULL,
  campaigns_paused int NOT NULL DEFAULT 0,
  released_at timestamptz,
  released_by text,
  release_reason text CHECK (length(release_reason) <= 500),
  CHECK ((released_at IS NULL) = (released_by IS NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS reputation_pauses_active ON ccm.reputation_pauses(org_id, stream) WHERE released_at IS NULL;

CREATE TABLE IF NOT EXISTS ccm.send_attempts (
  id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL REFERENCES ccm.send_jobs(job_id) ON DELETE CASCADE,
  attempt int NOT NULL,
  event text NOT NULL CHECK (event IN ('claimed','sent','retry','failed','unknown','cancelled','suppressed','requeued')),
  error text CHECK (length(error) <= 300),
  at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE INDEX IF NOT EXISTS send_attempts_job ON ccm.send_attempts(job_id, id);
CREATE INDEX IF NOT EXISTS send_attempts_at ON ccm.send_attempts(at);

-- Indizes für die Wächter (klein: nur Anmeldungen bzw. eingereihte Nachrichten)
CREATE INDEX IF NOT EXISTS audit_login_user ON ccm.audit(user_id, at) WHERE action = 'login';
CREATE INDEX IF NOT EXISTS audit_login_at ON ccm.audit(at) WHERE action = 'login';
CREATE INDEX IF NOT EXISTS messages_queued_by ON ccm.messages(queued_at, queued_by) WHERE queued_by IS NOT NULL;
CREATE INDEX IF NOT EXISTS webmail_outbox_mailbox_created ON ccm.webmail_outbox(mailbox_id, created_at);
CREATE INDEX IF NOT EXISTS send_jobs_sent_at ON ccm.send_jobs(sent_at) WHERE sent_at IS NOT NULL;

-- RLS: tenant + system wie überall (hardening_settings ohne org_id: nur system)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['security_events','send_blocks','reputation_pauses','send_attempts'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
ALTER TABLE ccm.hardening_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.hardening_settings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.hardening_settings;
CREATE POLICY system ON ccm.hardening_settings TO ccm_owner USING (true) WITH CHECK (true);
REVOKE ALL ON ccm.hardening_settings, ccm.security_events, ccm.send_blocks, ccm.reputation_pauses, ccm.send_attempts FROM PUBLIC;
-- Mandanten lesen eigene Sperren/Pausen (RLS); geschrieben wird nur über Funktionen
GRANT SELECT ON ccm.send_blocks, ccm.reputation_pauses TO ccm_app;

-- =====================================================================================================
-- 2  Hilfen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.hard_cfg() RETURNS ccm.hardening_settings
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT * FROM ccm.hardening_settings WHERE id $f$;

-- Strom eines Versandjobs: Marketing = Kampagnenjob, sonst transaktional/klassisch
CREATE OR REPLACE FUNCTION ccm.hard_stream(_kind text) RETURNS text LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE WHEN _kind = 'campaign' THEN 'marketing' ELSE 'transactional' END $f$;

-- Rückmeldung des Empfangsservers/Fehlercode ohne Adressen, gekürzt
CREATE OR REPLACE FUNCTION ccm.hard_clean(_t text, _max int DEFAULT 200) RETURNS text LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT nullif(left(regexp_replace(regexp_replace(coalesce(_t, ''), '[^\s<>()"'',;:]+@[^\s<>()"'',;:]+', '[address]', 'g'),
                                    '[\x00-\x1f\x7f]', ' ', 'g'), _max), '') $f$;

-- Sicherheitsereignis (dedupliziert: gleiches kind/Subjekt innerhalb _dedup nur einmal). -> true, wenn neu
CREATE OR REPLACE FUNCTION ccm.hard_event(_org text, _kind text, _level text, _user uuid, _mailbox uuid, _details jsonb,
                                          _dedup interval DEFAULT interval '24 hours')
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF _dedup IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.security_events e WHERE e.kind = _kind
       AND e.org_id IS NOT DISTINCT FROM _org AND e.user_id IS NOT DISTINCT FROM _user AND e.mailbox_id IS NOT DISTINCT FROM _mailbox
       AND e.at > now() - _dedup) THEN
    RETURN false;
  END IF;
  INSERT INTO ccm.security_events(org_id, kind, level, user_id, mailbox_id, details)
  VALUES (_org, _kind, _level, _user, _mailbox, coalesce(_details, '{}'::jsonb));
  RETURN true;
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_user_blocked(_org text, _user uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT _user IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.send_blocks b WHERE b.org_id = _org AND b.user_id = _user AND b.released_at IS NULL) $f$;

CREATE OR REPLACE FUNCTION ccm.hard_mailbox_blocked(_mailbox uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT _mailbox IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.send_blocks b WHERE b.mailbox_id = _mailbox AND b.released_at IS NULL) $f$;

CREATE OR REPLACE FUNCTION ccm.hard_marketing_paused(_org text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.reputation_pauses p WHERE p.org_id = _org AND p.stream = 'marketing' AND p.released_at IS NULL) $f$;

-- =====================================================================================================
-- 3  Durchsetzung (Trigger; keine bestehende Funktion wird ersetzt)
-- =====================================================================================================
-- Nachricht verlässt den Entwurf (enqueue_message, enqueue_message_at): gesperrte Person -> sending_locked
CREATE OR REPLACE FUNCTION ccm.hard_messages_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF ccm.hard_user_blocked(NEW.org_id, coalesce(NEW.queued_by, NEW.created_by)) THEN
    PERFORM ccm.fail('sending_locked', '{"reason": "account_blocked"}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS hard_messages_guard ON ccm.messages;
CREATE TRIGGER hard_messages_guard BEFORE UPDATE OF state ON ccm.messages FOR EACH ROW
  WHEN (OLD.state = 'draft' AND NEW.state IS DISTINCT FROM 'draft') EXECUTE FUNCTION ccm.hard_messages_guard();

-- Kampagne startet/wird geplant/fortgesetzt: Reputationspause -> marketing_locked; gesperrte Person -> sending_locked
CREATE OR REPLACE FUNCTION ccm.hard_campaigns_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF ccm.hard_marketing_paused(NEW.org_id) THEN
    PERFORM ccm.fail('marketing_locked', '{"reason": "reputation_pause"}');
  END IF;
  IF ccm.hard_user_blocked(NEW.org_id, CASE WHEN NEW.status = 'scheduled' THEN NEW.scheduled_by ELSE coalesce(NEW.queued_by, NEW.created_by) END) THEN
    PERFORM ccm.fail('sending_locked', '{"reason": "account_blocked"}');
  END IF;
  -- Rechtsvorgabe T5 (Abschnitt 8b): Vietnam-Organisationen brauchen legal_phone vor dem Marketingversand
  IF EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = NEW.org_id AND o.country = 'VN' AND coalesce(btrim(o.legal_phone), '') = '') THEN
    PERFORM ccm.fail('send_blocked', '{"blockers": [{"code": "legal_info_missing"}]}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS hard_campaigns_guard ON ccm.campaigns;
CREATE TRIGGER hard_campaigns_guard BEFORE UPDATE OF status ON ccm.campaigns FOR EACH ROW
  WHEN (NEW.status IN ('sending','scheduled') AND OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION ccm.hard_campaigns_guard();

-- Webmail: neue Sendung eines gesperrten Benutzers oder Postfachs -> sending_locked
CREATE OR REPLACE FUNCTION ccm.hard_webmail_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF ccm.hard_user_blocked(NEW.org_id, NEW.user_id) OR ccm.hard_mailbox_blocked(NEW.mailbox_id) THEN
    PERFORM ccm.fail('sending_locked', '{"reason": "account_blocked"}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS hard_webmail_guard ON ccm.webmail_outbox;
CREATE TRIGGER hard_webmail_guard BEFORE INSERT ON ccm.webmail_outbox FOR EACH ROW EXECUTE FUNCTION ccm.hard_webmail_guard();

-- Versuchsprotokoll je Job (Vergabe = neuer Versuch, Ende des Versuchs = Ergebnis)
CREATE OR REPLACE FUNCTION ccm.hard_send_attempt_log() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NEW.attempts > OLD.attempts THEN
    INSERT INTO ccm.send_attempts(org_id, job_id, attempt, event) VALUES (NEW.org_id, NEW.job_id, NEW.attempts, 'claimed');
  END IF;
  IF OLD.status = 'sending' AND NEW.status <> 'sending' THEN
    INSERT INTO ccm.send_attempts(org_id, job_id, attempt, event, error)
    VALUES (NEW.org_id, NEW.job_id, NEW.attempts, CASE NEW.status WHEN 'queued' THEN 'retry' WHEN 'sent' THEN 'sent'
              WHEN 'failed' THEN 'failed' WHEN 'unknown' THEN 'unknown' WHEN 'cancelled' THEN 'cancelled' ELSE 'suppressed' END,
            ccm.hard_clean(NEW.last_error, 300));
  ELSIF OLD.status = 'queued' AND NEW.status IN ('cancelled','suppressed') THEN
    INSERT INTO ccm.send_attempts(org_id, job_id, attempt, event, error)
    VALUES (NEW.org_id, NEW.job_id, NEW.attempts, NEW.status, ccm.hard_clean(NEW.last_error, 300));
  END IF;
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS hard_send_attempt_log ON ccm.send_jobs;
CREATE TRIGGER hard_send_attempt_log AFTER UPDATE OF status, attempts ON ccm.send_jobs FOR EACH ROW
  WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.attempts IS DISTINCT FROM NEW.attempts) EXECUTE FUNCTION ccm.hard_send_attempt_log();

-- =====================================================================================================
-- 4  Sperren setzen/aufheben (intern)
-- =====================================================================================================
-- Sperre anlegen + offene Sendungen dieses Benutzers/Postfachs anhalten (nur noch nicht vergebene, attempts = 0).
-- -> block_id oder NULL, wenn schon gesperrt
CREATE OR REPLACE FUNCTION ccm.hard_block(_org text, _user uuid, _mailbox uuid, _reason text, _metrics jsonb, _by text, _note text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE b uuid; m record; nj int := 0; nw int := 0; k int;
BEGIN
  INSERT INTO ccm.send_blocks(org_id, user_id, mailbox_id, reason, metrics, blocked_by, note)
  VALUES (_org, _user, _mailbox, _reason, coalesce(_metrics, '{}'::jsonb), _by, _note)
  ON CONFLICT DO NOTHING RETURNING block_id INTO b;
  IF b IS NULL THEN RETURN NULL; END IF;
  IF _user IS NOT NULL THEN
    FOR m IN SELECT DISTINCT j.message_id FROM ccm.send_jobs j JOIN ccm.messages x ON x.message_id = j.message_id
              WHERE j.org_id = _org AND x.queued_by = _user AND j.status = 'queued' AND j.attempts = 0 LOOP
      WITH c AS (UPDATE ccm.send_jobs SET status = 'cancelled', last_error = 'account_blocked'
                  WHERE message_id = m.message_id AND status = 'queued' AND attempts = 0 RETURNING job_id),
           r AS (UPDATE ccm.message_recipients mr SET status = 'cancelled', detail = 'account_blocked', updated_at = now()
                   FROM c WHERE mr.job_id = c.job_id AND mr.status = 'queued' RETURNING 1),
           u AS (INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
                 SELECT _org, 'email_released', -l.quantity, l.job_id, m.message_id FROM ccm.usage_ledger l JOIN c ON c.job_id = l.job_id
                  WHERE l.kind = 'email_reserved' ON CONFLICT DO NOTHING RETURNING 1)
      SELECT count(*) INTO k FROM c;
      nj := nj + k;
      PERFORM ccm.refresh_message_state(m.message_id);
    END LOOP;
  END IF;
  UPDATE ccm.webmail_outbox SET state = 'cancelled', payload = NULL, cancelled_at = now(), finished_at = now(),
         last_error = 'account_blocked'
   WHERE org_id = _org AND state = 'queued' AND (user_id = _user OR mailbox_id = _mailbox);
  GET DIAGNOSTICS nw = ROW_COUNT;
  UPDATE ccm.send_blocks SET metrics = metrics || jsonb_build_object('cancelled_jobs', nj, 'cancelled_webmail', nw) WHERE block_id = b;
  PERFORM ccm.log(_org, NULL, CASE WHEN _by = 'system' THEN 'system' ELSE 'operator' END, 'security.send_blocked',
                  CASE WHEN _user IS NOT NULL THEN 'user' ELSE 'mailbox' END, coalesce(_user, _mailbox)::text,
                  jsonb_build_object('reason', _reason, 'block_id', b, 'cancelled_jobs', nj, 'cancelled_webmail', nw), NULL);
  PERFORM ccm.hard_event(_org, 'send_blocked', 'error', _user, _mailbox, jsonb_build_object('reason', _reason, 'block_id', b), NULL);
  PERFORM ccm.ops_event('security', 'send_blocked', _org, 'error');
  RETURN b;
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_block_release_do(_b ccm.send_blocks, _by text, _reason text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  UPDATE ccm.send_blocks SET released_at = now(), released_by = _by, release_reason = _reason WHERE block_id = _b.block_id;
  PERFORM ccm.log(_b.org_id, NULL, CASE WHEN _by LIKE 'operator:%' THEN 'operator' ELSE NULL END, 'security.send_unblocked',
                  CASE WHEN _b.user_id IS NOT NULL THEN 'user' ELSE 'mailbox' END, coalesce(_b.user_id, _b.mailbox_id)::text,
                  jsonb_build_object('block_id', _b.block_id), NULL);
  PERFORM ccm.hard_event(_b.org_id, 'send_unblocked', 'info', _b.user_id, _b.mailbox_id, jsonb_build_object('block_id', _b.block_id), NULL);
  RETURN jsonb_build_object('block_id', _b.block_id, 'released', true);
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_block_json(b ccm.send_blocks) RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object('block_id', b.block_id, 'org_id', b.org_id, 'user_id', b.user_id, 'mailbox_id', b.mailbox_id,
                            'subject_type', CASE WHEN b.user_id IS NOT NULL THEN 'user' ELSE 'mailbox' END,
                            'display_name', (SELECT u.display_name FROM ccm.users u WHERE u.user_id = b.user_id),
                            'mailbox_address', (SELECT x.address FROM ccm.mailboxes x WHERE x.mailbox_id = b.mailbox_id),
                            'reason', b.reason, 'metrics', b.metrics, 'note', b.note, 'blocked_at', b.blocked_at,
                            'blocked_by', CASE WHEN b.blocked_by = 'system' THEN 'system' ELSE 'operator' END,
                            'active', b.released_at IS NULL, 'released_at', b.released_at,
                            'released_by', CASE WHEN b.released_by IS NULL THEN NULL WHEN b.released_by LIKE 'operator:%' THEN 'operator'
                                                ELSE 'org_admin' END,
                            'release_reason', b.release_reason) $f$;

-- =====================================================================================================
-- 5  Wächter (Worker-Runden, w_hardening.py)
-- =====================================================================================================
-- Kennzahlen je Strom seit _since (versandte, nicht Test). Zählt Empfänger (message_recipients).
CREATE OR REPLACE FUNCTION ccm.hard_stream_metrics(_org text, _since timestamptz)
RETURNS TABLE(stream text, sent bigint, delivered bigint, bounced bigint, complained bigint, delayed bigint, failed bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ccm.hard_stream(j.kind),
         count(*) FILTER (WHERE mr.status IN ('sent','delivered','delayed','bounced','complained')),
         count(*) FILTER (WHERE mr.status = 'delivered'), count(*) FILTER (WHERE mr.status = 'bounced'),
         count(*) FILTER (WHERE mr.status = 'complained'), count(*) FILTER (WHERE mr.status = 'delayed'),
         count(*) FILTER (WHERE mr.status IN ('failed','unknown'))
    FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
   WHERE j.org_id = _org AND NOT j.is_test AND j.sent_at >= _since
   GROUP BY 1 $f$;

-- Marketing pausieren (intern; auch für den Betreiber). -> pause_id oder NULL, wenn schon pausiert
CREATE OR REPLACE FUNCTION ccm.hard_marketing_pause(_org text, _reason text, _metrics jsonb, _by text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE p uuid; n int;
BEGIN
  INSERT INTO ccm.reputation_pauses(org_id, stream, reason, metrics, paused_by)
  VALUES (_org, 'marketing', _reason, coalesce(_metrics, '{}'::jsonb), _by) ON CONFLICT DO NOTHING RETURNING pause_id INTO p;
  IF p IS NULL THEN RETURN NULL; END IF;
  UPDATE ccm.campaigns SET status = 'paused', paused_reason = 'reputation', updated_at = now()
   WHERE org_id = _org AND status = 'sending';
  GET DIAGNOSTICS n = ROW_COUNT;
  UPDATE ccm.reputation_pauses SET campaigns_paused = n WHERE pause_id = p;
  PERFORM ccm.log(_org, NULL, CASE WHEN _by = 'system' THEN 'system' ELSE 'operator' END, 'reputation.marketing_paused', 'org', _org,
                  coalesce(_metrics, '{}'::jsonb) || jsonb_build_object('reason', _reason, 'campaigns_paused', n), NULL);
  PERFORM ccm.hard_event(_org, 'marketing_paused', 'error', NULL, NULL, jsonb_build_object('reason', _reason, 'campaigns_paused', n), NULL);
  PERFORM ccm.ops_event('reputation', 'marketing_paused', _org, 'error');
  RETURN p;
END $f$;

-- Bounce-/Beschwerdequote je Organisation und Strom. -> Zahl neuer Pausen/Warnungen
CREATE OR REPLACE FUNCTION ccm.hard_reputation_watch() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cfg ccm.hardening_settings := ccm.hard_cfg(); o record; m record; n int := 0; why text; win text;
BEGIN
  FOR o IN SELECT DISTINCT j.org_id FROM ccm.send_jobs j WHERE j.sent_at > now() - interval '7 days' AND NOT j.is_test LOOP
    FOR m IN SELECT '7d' AS w, x.* FROM ccm.hard_stream_metrics(o.org_id, now() - interval '7 days') x
             UNION ALL SELECT '24h', y.* FROM ccm.hard_stream_metrics(o.org_id, now() - interval '24 hours') y LOOP
      why := NULL;
      IF m.w = '7d' AND m.sent >= cfg.rep_min_sample_7d THEN
        why := CASE WHEN m.bounced::numeric / m.sent >= cfg.rep_bounce_7d THEN 'bounce_rate'
                    WHEN m.complained >= cfg.rep_min_complaints AND m.complained::numeric / m.sent >= cfg.rep_complaint_7d THEN 'complaint_rate' END;
      ELSIF m.w = '24h' AND m.sent >= cfg.rep_min_sample_24h THEN
        why := CASE WHEN m.bounced::numeric / m.sent >= cfg.rep_bounce_24h THEN 'bounce_rate'
                    WHEN m.complained >= cfg.rep_min_complaints AND m.complained::numeric / m.sent >= cfg.rep_complaint_24h THEN 'complaint_rate' END;
      END IF;
      CONTINUE WHEN why IS NULL;
      IF m.stream = 'marketing' THEN
        IF ccm.hard_marketing_pause(o.org_id, why, jsonb_build_object('window', m.w, 'sent', m.sent, 'bounced', m.bounced,
                                    'complained', m.complained), 'system') IS NOT NULL THEN
          n := n + 1;
        END IF;
      ELSE
        -- transaktional/klassisch: nie blockieren, nur warnen (Notbremse 050 bleibt die einzige automatische Gesamtpause)
        IF ccm.hard_event(o.org_id, 'transactional_quality_warning', 'warn', NULL, NULL,
                          jsonb_build_object('reason', why, 'window', m.w, 'sent', m.sent, 'bounced', m.bounced, 'complained', m.complained)) THEN
          PERFORM ccm.ops_event('reputation', 'transactional_' || why, o.org_id, 'warn');
          n := n + 1;
        END IF;
      END IF;
    END LOOP;
  END LOOP;
  RETURN n;
END $f$;

-- Kompromittierte Konten/Postfächer. Signale (je Benutzer bzw. Postfach, ab letzter Entsperrung):
--   spike: Empfänger der letzten Stunde >= spike_min_recipients UND >= spike_factor * höchste Stundenmenge der 14 Tage davor
--   bad:   24 h: Bounces/Fehlschläge >= bad_min UND Anteil >= bad_rate (ab bad_min_sample Empfängern)
--   net:   Anmeldung aus einem /24- bzw. /48-Netz, das in den 30 Tagen davor nicht vorkam (Länder sind nicht gespeichert)
-- Sperre bei bad, oder bei spike zusammen mit net; spike allein und viele Netze -> nur Warnung. -> Zahl neuer Sperren/Warnungen
CREATE OR REPLACE FUNCTION ccm.hard_compromise_watch() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cfg ccm.hardening_settings := ccm.hard_cfg(); r record; n int := 0; since timestamptz; h bigint; base bigint; bad record;
        newnet boolean; nets int; spike boolean; isbad boolean; met jsonb;
BEGIN
  -- Benutzer mit eigenem (nicht systemischem) Versand in den letzten 24 h
  FOR r IN SELECT DISTINCT x.org_id, x.queued_by AS user_id FROM ccm.messages x
            WHERE x.queued_at > now() - interval '24 hours' AND x.queued_by IS NOT NULL AND x.automation_id IS NULL LOOP
    CONTINUE WHEN ccm.hard_user_blocked(r.org_id, r.user_id);
    since := greatest(now() - interval '24 hours', coalesce((SELECT max(b.released_at) FROM ccm.send_blocks b
                                                             WHERE b.org_id = r.org_id AND b.user_id = r.user_id), '-infinity'));
    SELECT count(*) INTO h FROM ccm.message_recipients mr JOIN ccm.messages x ON x.message_id = mr.message_id
     WHERE x.org_id = r.org_id AND x.queued_by = r.user_id AND x.automation_id IS NULL
       AND x.queued_at > greatest(now() - interval '1 hour', since) AND mr.status NOT IN ('suppressed','cancelled');
    SELECT coalesce(max(c), 0) INTO base FROM (
      SELECT count(*) AS c FROM ccm.message_recipients mr JOIN ccm.messages x ON x.message_id = mr.message_id
       WHERE x.org_id = r.org_id AND x.queued_by = r.user_id AND x.automation_id IS NULL
         AND x.queued_at > now() - interval '15 days' AND x.queued_at <= now() - interval '1 hour'
       GROUP BY date_trunc('hour', x.queued_at)) z;
    SELECT count(*) FILTER (WHERE mr.status IN ('sent','delivered','delayed','bounced','complained','failed','unknown')) AS total,
           count(*) FILTER (WHERE mr.status IN ('bounced','failed')) AS bad
      INTO bad FROM ccm.message_recipients mr JOIN ccm.messages x ON x.message_id = mr.message_id
     WHERE x.org_id = r.org_id AND x.queued_by = r.user_id AND x.queued_at > since
       AND NOT EXISTS (SELECT 1 FROM ccm.event_mailings em WHERE em.message_id = x.message_id);
    SELECT EXISTS (SELECT 1 FROM ccm.audit a WHERE a.user_id = r.user_id AND a.action = 'login' AND a.at > since AND a.ip_prefix IS NOT NULL
                     AND NOT EXISTS (SELECT 1 FROM ccm.audit p WHERE p.user_id = r.user_id AND p.action = 'login'
                                       AND p.ip_prefix = a.ip_prefix AND p.at < a.at - interval '1 minute' AND p.at > a.at - interval '30 days')
                     AND EXISTS (SELECT 1 FROM ccm.audit q WHERE q.user_id = r.user_id AND q.action = 'login' AND q.at < a.at - interval '1 minute'))
      INTO newnet;
    spike := h >= cfg.spike_min_recipients AND h >= cfg.spike_factor * base;
    isbad := bad.total >= cfg.bad_min_sample AND bad.bad >= cfg.bad_min AND bad.bad::numeric / bad.total >= cfg.bad_rate;
    met := jsonb_build_object('recipients_1h', h, 'max_hourly_14d', base, 'sent_24h', bad.total, 'bad_24h', bad.bad, 'new_network', newnet);
    IF cfg.compromise_auto_block AND (isbad OR (spike AND newnet)) THEN
      IF ccm.hard_block(r.org_id, r.user_id, NULL, CASE WHEN isbad THEN 'bad_recipients' ELSE 'send_spike' END, met, 'system', NULL) IS NOT NULL THEN
        n := n + 1;
      END IF;
    ELSIF spike OR isbad THEN
      IF ccm.hard_event(r.org_id, 'send_anomaly', 'warn', r.user_id, NULL, met) THEN
        PERFORM ccm.ops_event('security', 'send_anomaly', r.org_id, 'warn');
        n := n + 1;
      END IF;
    END IF;
  END LOOP;

  -- Webmail-Postfächer
  FOR r IN SELECT DISTINCT w.org_id, w.mailbox_id FROM ccm.webmail_outbox w WHERE w.created_at > now() - interval '24 hours' LOOP
    CONTINUE WHEN ccm.hard_mailbox_blocked(r.mailbox_id);
    since := greatest(now() - interval '24 hours', coalesce((SELECT max(b.released_at) FROM ccm.send_blocks b
                                                             WHERE b.mailbox_id = r.mailbox_id), '-infinity'));
    SELECT coalesce(sum(w.rcpt_count), 0) INTO h FROM ccm.webmail_outbox w
     WHERE w.mailbox_id = r.mailbox_id AND w.created_at > greatest(now() - interval '1 hour', since) AND w.state <> 'cancelled';
    SELECT coalesce(max(c), 0) INTO base FROM (
      SELECT sum(w.rcpt_count) AS c FROM ccm.webmail_outbox w
       WHERE w.mailbox_id = r.mailbox_id AND w.created_at > now() - interval '15 days' AND w.created_at <= now() - interval '1 hour'
         AND w.state <> 'cancelled' GROUP BY date_trunc('hour', w.created_at)) z;
    SELECT coalesce(sum(w.rcpt_count) FILTER (WHERE w.state IN ('sent','failed')), 0) AS total,
           coalesce(sum(w.rcpt_count) FILTER (WHERE w.state = 'failed'), 0) AS bad
      INTO bad FROM ccm.webmail_outbox w WHERE w.mailbox_id = r.mailbox_id AND w.created_at > since;
    spike := h >= cfg.spike_min_recipients AND h >= cfg.spike_factor * base;
    isbad := bad.total >= cfg.bad_min_sample AND bad.bad >= cfg.bad_min AND bad.bad::numeric / bad.total >= cfg.bad_rate;
    met := jsonb_build_object('recipients_1h', h, 'max_hourly_14d', base, 'sent_24h', bad.total, 'bad_24h', bad.bad);
    IF cfg.compromise_auto_block AND isbad THEN
      IF ccm.hard_block(r.org_id, NULL, r.mailbox_id, 'bad_recipients', met, 'system', NULL) IS NOT NULL THEN n := n + 1; END IF;
    ELSIF spike OR isbad THEN
      IF ccm.hard_event(r.org_id, 'mailbox_send_anomaly', 'warn', NULL, r.mailbox_id, met) THEN
        PERFORM ccm.ops_event('security', 'mailbox_send_anomaly', r.org_id, 'warn');
        n := n + 1;
      END IF;
    END IF;
  END LOOP;

  -- Anmeldungen aus vielen Netzen (nur Warnung; Mobilfunk wechselt Netze)
  FOR r IN SELECT a.user_id, (array_agg(a.org_id ORDER BY a.at DESC))[1] AS org_id, count(DISTINCT a.ip_prefix) AS nets
             FROM ccm.audit a WHERE a.action = 'login' AND a.at > now() - interval '24 hours' AND a.user_id IS NOT NULL
              AND a.ip_prefix IS NOT NULL GROUP BY a.user_id HAVING count(DISTINCT a.ip_prefix) >= cfg.login_networks_24h LOOP
    IF ccm.hard_event(r.org_id, 'login_many_networks', 'warn', r.user_id, NULL, jsonb_build_object('networks_24h', r.nets)) THEN
      PERFORM ccm.ops_event('security', 'login_many_networks', r.org_id, 'warn');
      n := n + 1;
    END IF;
  END LOOP;
  RETURN n;
END $f$;

-- Aufräumen: Versuchsprotokoll 180 Tage, Sicherheitsereignisse 400 Tage
CREATE OR REPLACE FUNCTION ccm.hard_cleanup() RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a int; b int;
BEGIN
  DELETE FROM ccm.send_attempts WHERE at < now() - interval '180 days';
  GET DIAGNOSTICS a = ROW_COUNT;
  DELETE FROM ccm.security_events WHERE at < now() - interval '400 days';
  GET DIAGNOSTICS b = ROW_COUNT;
  RETURN a + b;
END $f$;

-- =====================================================================================================
-- 6  Zustellprotokoll je Nachricht (inhaltsfrei). _full: Mandant (volle Adressen der eigenen Nachricht); sonst nur Domain.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.hard_delivery_log(_message uuid, _full boolean) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'message_id', m.message_id, 'org_id', m.org_id, 'state', m.state, 'mode', m.mode, 'queued_at', m.queued_at,
    'sender_domain', s.domain,
    'jobs', coalesce((SELECT jsonb_agg(jsonb_build_object(
        'job_id', j.job_id, 'stream', ccm.hard_stream(j.kind),
        'message_id_header', CASE WHEN s.domain IS NOT NULL THEN '<ccm-' || j.job_id || '@' || s.domain || '>' END,
        'status', j.status, 'attempts', j.attempts, 'created_at', j.created_at, 'first_attempt_at', j.first_attempt_at,
        'sent_at', j.sent_at, 'next_attempt_at', CASE WHEN j.status = 'queued' THEN j.next_attempt_at END,
        'last_error', ccm.hard_clean(j.last_error),
        'attempt_log', coalesce((SELECT jsonb_agg(jsonb_build_object('attempt', a.attempt, 'event', a.event, 'error', a.error, 'at', a.at)
                                                  ORDER BY a.id) FROM ccm.send_attempts a WHERE a.job_id = j.job_id), '[]'::jsonb),
        'recipients', coalesce((SELECT jsonb_agg(jsonb_build_object(
              'recipient', CASE WHEN _full THEN mr.email END, 'domain', split_part(mr.email_norm, '@', 2), 'role', mr.role,
              'status', mr.status, 'detail', ccm.hard_clean(mr.detail), 'updated_at', mr.updated_at) ORDER BY mr.role, mr.email_norm)
            FROM ccm.message_recipients mr WHERE mr.job_id = j.job_id), '[]'::jsonb),
        'events', coalesce((SELECT jsonb_agg(jsonb_build_object('type', e.type, 'occurred_at', e.occurred_at, 'received_at', e.received_at,
                                                               'detail', ccm.hard_clean(e.detail),
                                                               'recipient_domains', (SELECT coalesce(jsonb_agg(DISTINCT split_part(x, '@', 2)), '[]'::jsonb)
                                                                                       FROM unnest(e.recipients) x))
                                             ORDER BY coalesce(e.occurred_at, e.received_at))
            FROM ccm.delivery_events e WHERE j.provider_email_id IS NOT NULL AND e.provider_email_id = j.provider_email_id), '[]'::jsonb)
      ) ORDER BY j.created_at, j.job_id) FROM ccm.send_jobs j WHERE j.message_id = m.message_id), '[]'::jsonb))
    FROM ccm.messages m LEFT JOIN ccm.sender_identities s ON s.sender_id = m.sender_id
   WHERE m.message_id = _message $f$;

-- Mandant: eigene Nachricht (Recht prüft die API: messages.read)
CREATE OR REPLACE FUNCTION ccm.hard_message_delivery_log(_org text, _message uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.messages WHERE message_id = _message AND org_id = _org AND mailbox_folder <> 'deleted') THEN
    PERFORM ccm.fail('not_found');
  END IF;
  RETURN ccm.hard_delivery_log(_message, true) - 'org_id';
END $f$;

-- =====================================================================================================
-- 7  Betreiber (Prüfung ccm.op_auth wie 090; jede Handlung protokolliert)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.hard_admin_delivery_log(_tok bytea, _message uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); r jsonb;
BEGIN
  r := ccm.hard_delivery_log(_message, false);
  IF r IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'view.delivery_log', r->>'org_id', 'message', _message::text, '{}'::jsonb, NULL, _ip);
  RETURN r;
END $f$;

-- Warteschlangen je Strom (ohne Mailserver-Warteschlange: die liegt in Mailcow/Postfix, siehe API)
CREATE OR REPLACE FUNCTION ccm.hard_queue_row(_stream text, _server text, _depth bigint, _due bigint, _deferred bigint, _sending bigint,
                                              _oldest timestamptz, _failed24 bigint, _dead bigint, _requeue boolean)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('stream', _stream, 'server', _server, 'depth', _depth, 'due', _due, 'deferred', _deferred, 'sending', _sending,
                            'oldest_due_at', _oldest,
                            'oldest_age_seconds', CASE WHEN _oldest IS NOT NULL THEN greatest(0, floor(extract(epoch FROM now() - _oldest)))::bigint END,
                            'failed_24h', _failed24, 'dead_letter', _dead, 'requeue_supported', _requeue) $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_queues(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb := '[]'::jsonb; q record; st text;
BEGIN
  FOREACH st IN ARRAY ARRAY['transactional','marketing'] LOOP
    SELECT count(*) FILTER (WHERE j.status IN ('queued','sending')) AS depth,
           count(*) FILTER (WHERE j.status = 'queued' AND j.next_attempt_at <= now() AND (j.not_before IS NULL OR j.not_before <= now())) AS due,
           count(*) FILTER (WHERE j.status = 'queued' AND j.attempts > 0 AND j.next_attempt_at > now()) AS deferred,
           count(*) FILTER (WHERE j.status = 'sending') AS sending,
           min(greatest(j.next_attempt_at, coalesce(j.not_before, j.next_attempt_at))) FILTER (WHERE j.status = 'queued') AS oldest,
           count(*) FILTER (WHERE j.status IN ('failed','unknown') AND j.created_at > now() - interval '24 hours') AS f24,
           count(*) FILTER (WHERE j.status IN ('failed','unknown') AND j.created_at > now() - interval '30 days') AS dead
      INTO q FROM ccm.send_jobs j WHERE ccm.hard_stream(j.kind) = st AND NOT j.is_test
       AND (j.status IN ('queued','sending') OR j.created_at > now() - interval '30 days');
    out := out || jsonb_build_array(ccm.hard_queue_row(st, 'resend', q.depth, q.due, q.deferred, q.sending, q.oldest, q.f24, q.dead,
                                                       st = 'transactional'));
  END LOOP;
  SELECT count(*) FILTER (WHERE status IN ('queued','sending')) AS depth,
         count(*) FILTER (WHERE status = 'queued' AND next_attempt_at <= now()) AS due,
         count(*) FILTER (WHERE status = 'queued' AND attempts > 0 AND next_attempt_at > now()) AS deferred,
         count(*) FILTER (WHERE status = 'sending') AS sending, min(next_attempt_at) FILTER (WHERE status = 'queued') AS oldest,
         count(*) FILTER (WHERE status = 'failed' AND created_at > now() - interval '24 hours') AS f24,
         count(*) FILTER (WHERE status = 'failed' AND created_at > now() - interval '30 days') AS dead
    INTO q FROM ccm.system_mails WHERE status IN ('queued','sending') OR created_at > now() - interval '30 days';
  out := out || jsonb_build_array(ccm.hard_queue_row('system', 'resend', q.depth, q.due, q.deferred, q.sending, q.oldest, q.f24, q.dead, false));
  SELECT count(*) FILTER (WHERE status = 'pending') AS depth, count(*) FILTER (WHERE status = 'pending' AND next_attempt_at <= now()) AS due,
         count(*) FILTER (WHERE status = 'pending' AND attempts > 0 AND next_attempt_at > now()) AS deferred, 0::bigint AS sending,
         min(next_attempt_at) FILTER (WHERE status = 'pending') AS oldest,
         count(*) FILTER (WHERE status = 'failed' AND created_at > now() - interval '24 hours') AS f24,
         count(*) FILTER (WHERE status = 'failed' AND created_at > now() - interval '30 days') AS dead
    INTO q FROM ccm.event_mailings WHERE status = 'pending' OR created_at > now() - interval '30 days';
  out := out || jsonb_build_array(ccm.hard_queue_row('events', 'resend', q.depth, q.due, q.deferred, q.sending, q.oldest, q.f24, q.dead, true));
  SELECT count(*) FILTER (WHERE state IN ('queued','sending')) AS depth,
         count(*) FILTER (WHERE state = 'queued' AND not_before <= now()) AS due,
         count(*) FILTER (WHERE state = 'queued' AND attempts > 0) AS deferred, count(*) FILTER (WHERE state = 'sending') AS sending,
         min(not_before) FILTER (WHERE state = 'queued') AS oldest,
         count(*) FILTER (WHERE state = 'failed' AND created_at > now() - interval '24 hours') AS f24,
         count(*) FILTER (WHERE state = 'failed' AND created_at > now() - interval '30 days') AS dead
    INTO q FROM ccm.webmail_outbox WHERE state IN ('queued','sending') OR created_at > now() - interval '30 days';
  out := out || jsonb_build_array(ccm.hard_queue_row('webmail', 'mailserver', q.depth, q.due, q.deferred, q.sending, q.oldest, q.f24, q.dead, false));
  SELECT count(*) FILTER (WHERE fetch_status = 'pending') AS depth,
         count(*) FILTER (WHERE fetch_status = 'pending' AND next_attempt_at <= now()) AS due,
         count(*) FILTER (WHERE fetch_status = 'pending' AND attempts > 0 AND next_attempt_at > now()) AS deferred, 0::bigint AS sending,
         min(next_attempt_at) FILTER (WHERE fetch_status = 'pending') AS oldest,
         count(*) FILTER (WHERE fetch_status = 'failed' AND received_at > now() - interval '24 hours') AS f24,
         count(*) FILTER (WHERE fetch_status = 'failed' AND received_at > now() - interval '30 days') AS dead
    INTO q FROM ccm.inbound_messages WHERE fetch_status = 'pending' OR received_at > now() - interval '30 days';
  out := out || jsonb_build_array(ccm.hard_queue_row('inbound', 'resend', q.depth, q.due, q.deferred, q.sending, q.oldest, q.f24, q.dead, true));
  PERFORM ccm.op_log(op, 'view.queues', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Dead-Letter je Strom, neueste zuerst; Seite über (_before_at, _before_id)
CREATE OR REPLACE FUNCTION ccm.hard_admin_dead_letters(_tok bytea, _stream text, _org text, _before_at timestamptz, _before_id uuid,
                                                       _limit int, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); n int := least(greatest(coalesce(_limit, 50), 1), 200); out jsonb;
BEGIN
  IF _stream IS NULL OR _stream NOT IN ('transactional','marketing','system','events','webmail','inbound') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"stream": "invalid"}}');
  END IF;
  WITH d AS (
    SELECT ccm.hard_stream(j.kind) AS stream, j.job_id AS id, j.org_id, j.status, j.attempts, j.last_error AS err, j.created_at,
           coalesce(j.first_attempt_at, j.created_at) AS failed_ref,
           (j.kind <> 'campaign' AND j.status = 'failed' AND (j.first_attempt_at IS NULL OR j.first_attempt_at > now() - interval '23 hours')) AS rq
      FROM ccm.send_jobs j WHERE _stream IN ('transactional','marketing') AND ccm.hard_stream(j.kind) = _stream AND NOT j.is_test
       AND j.status IN ('failed','unknown') AND j.created_at > now() - interval '30 days'
    UNION ALL
    SELECT 'system', s.mail_id, s.org_id, s.status, s.attempts, s.last_error, s.created_at, s.created_at, false
      FROM ccm.system_mails s WHERE _stream = 'system' AND s.status = 'failed' AND s.created_at > now() - interval '30 days'
    UNION ALL
    SELECT 'events', e.mailing_id, e.org_id, e.status, e.attempts, e.last_error, e.created_at, e.created_at, true
      FROM ccm.event_mailings e WHERE _stream = 'events' AND e.status = 'failed' AND e.created_at > now() - interval '30 days'
    UNION ALL
    SELECT 'webmail', w.outbox_id, w.org_id, w.state, w.attempts, w.last_error, w.created_at, w.created_at, false
      FROM ccm.webmail_outbox w WHERE _stream = 'webmail' AND w.state = 'failed' AND w.created_at > now() - interval '30 days'
    UNION ALL
    SELECT 'inbound', i.inbound_id, i.org_id, i.fetch_status, i.attempts, NULL, i.received_at, i.received_at, true
      FROM ccm.inbound_messages i WHERE _stream = 'inbound' AND i.fetch_status = 'failed' AND i.received_at > now() - interval '30 days')
  SELECT coalesce(jsonb_agg(jsonb_build_object('stream', x.stream, 'id', x.id, 'org_id', x.org_id, 'status', x.status, 'attempts', x.attempts,
                                               'last_error', CASE WHEN x.err ~ '^[A-Za-z0-9_.:-]{1,80}$' THEN x.err WHEN x.err IS NULL THEN NULL
                                                                  ELSE 'other' END,
                                               'created_at', x.created_at, 'requeueable', x.rq) ORDER BY x.created_at DESC, x.id DESC), '[]'::jsonb)
    INTO out FROM (SELECT * FROM d WHERE (_org IS NULL OR d.org_id = _org)
                     AND (_before_at IS NULL OR (d.created_at, d.id) < (_before_at, _before_id))
                   ORDER BY d.created_at DESC, d.id DESC LIMIT n + 1) x;
  PERFORM ccm.op_log(op, 'view.dead_letters', _org, NULL, NULL, jsonb_build_object('stream', _stream), NULL, _ip);
  RETURN out;
END $f$;

-- Erneut einreihen (operator_admin, Pflichtgrund). Nur wo eine Wiederholung keine Doppelsendung erzeugen kann:
--   transactional: Job 'failed' und erster Versuch < 23 h (Resend-Idempotenz 'ccm-<job>' schützt) oder nie versucht; nie 'unknown'
--   events: Einreihung idempotent über idem_key (enqueue_message mit festem Schlüssel)
--   inbound: Abruf beim Provider ist lesend
--   marketing/system/webmail: nicht unterstützt (409 conflict, details.reason)
CREATE OR REPLACE FUNCTION ccm.hard_admin_requeue(_tok bytea, _stream text, _id uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rs text := ccm.op_text(_reason, 5, 500, 'reason'); j ccm.send_jobs; org text;
BEGIN
  IF _stream IS NULL OR _stream NOT IN ('transactional','marketing','system','events','webmail','inbound') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"stream": "invalid"}}');
  END IF;
  IF _stream IN ('marketing','system','webmail') THEN
    PERFORM ccm.fail('conflict', jsonb_build_object('reason', 'not_requeueable', 'stream', _stream));
  END IF;
  IF _stream = 'transactional' THEN
    SELECT * INTO j FROM ccm.send_jobs WHERE job_id = _id AND kind <> 'campaign' FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    IF j.status <> 'failed' THEN PERFORM ccm.fail('conflict', jsonb_build_object('reason', 'not_failed', 'status', j.status)); END IF;
    IF j.first_attempt_at IS NOT NULL AND j.first_attempt_at <= now() - interval '23 hours' THEN
      PERFORM ccm.fail('conflict', '{"reason": "idempotency_window_expired"}');
    END IF;
    UPDATE ccm.send_jobs SET status = 'queued', attempts = 0, next_attempt_at = now(), locked_until = NULL, last_error = NULL
     WHERE job_id = _id;
    UPDATE ccm.message_recipients SET status = 'queued', detail = NULL, updated_at = now() WHERE job_id = _id AND status = 'failed';
    UPDATE ccm.messages SET state = 'sending', updated_at = now() WHERE message_id = j.message_id AND state IN ('failed','partially_failed');
    INSERT INTO ccm.send_attempts(org_id, job_id, attempt, event) VALUES (j.org_id, _id, 0, 'requeued');
    org := j.org_id;
  ELSIF _stream = 'events' THEN
    UPDATE ccm.event_mailings SET status = 'pending', attempts = 0, next_attempt_at = now(), last_error = NULL, done_at = NULL
     WHERE mailing_id = _id AND status = 'failed' RETURNING org_id INTO org;
    IF org IS NULL THEN
      IF EXISTS (SELECT 1 FROM ccm.event_mailings WHERE mailing_id = _id) THEN PERFORM ccm.fail('conflict', '{"reason": "not_failed"}'); END IF;
      PERFORM ccm.fail('not_found');
    END IF;
  ELSE
    UPDATE ccm.inbound_messages SET fetch_status = 'pending', attempts = 0, next_attempt_at = now()
     WHERE inbound_id = _id AND fetch_status = 'failed' RETURNING org_id INTO org;
    IF org IS NULL THEN
      IF EXISTS (SELECT 1 FROM ccm.inbound_messages WHERE inbound_id = _id) THEN PERFORM ccm.fail('conflict', '{"reason": "not_failed"}'); END IF;
      PERFORM ccm.fail('not_found');
    END IF;
  END IF;
  PERFORM ccm.op_log(op, 'queue.requeue', org, _stream, _id::text, jsonb_build_object('reason', rs, 'stream', _stream),
                     jsonb_build_object('stream', _stream), _ip);
  RETURN jsonb_build_object('stream', _stream, 'id', _id, 'org_id', org, 'requeued', true);
END $f$;

-- Zustellstatistik (Empfänger, nach Versandtag UTC): Gruppierung day | org | domain (Absenderdomain) | stream
CREATE OR REPLACE FUNCTION ccm.hard_delivery_rows(_days int, _stream text, _org text)
RETURNS TABLE(day date, org_id text, domain text, stream text, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT (coalesce(j.sent_at, j.created_at) AT TIME ZONE 'UTC')::date, j.org_id, coalesce(s.domain, '-'), ccm.hard_stream(j.kind), mr.status
    FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
    LEFT JOIN ccm.messages m ON m.message_id = j.message_id
    LEFT JOIN ccm.campaigns c ON c.campaign_id = j.campaign_id
    LEFT JOIN ccm.sender_identities s ON s.sender_id = coalesce(m.sender_id, c.sender_id)
   WHERE NOT j.is_test AND coalesce(j.sent_at, j.created_at) >= ((now() AT TIME ZONE 'UTC')::date - (_days - 1))::timestamp AT TIME ZONE 'UTC'
     AND (_stream IS NULL OR ccm.hard_stream(j.kind) = _stream) AND (_org IS NULL OR j.org_id = _org) $f$;

CREATE OR REPLACE FUNCTION ccm.hard_counts(_sent bigint, _delivered bigint, _bounced bigint, _complained bigint, _delayed bigint,
                                           _failed bigint, _suppressed bigint)
RETURNS jsonb LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('sent', _sent, 'delivered', _delivered, 'bounced', _bounced, 'complained', _complained, 'deferred', _delayed,
                            'failed', _failed, 'suppressed', _suppressed,
                            'delivery_rate', ccm.q_rate(_delivered, _sent), 'bounce_rate', ccm.q_rate(_bounced, _sent),
                            'complaint_rate', ccm.q_rate(_complained, _sent)) $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_delivery_stats(_tok bytea, _days int, _stream text, _org text, _group text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); nd int := least(greatest(coalesce(_days, 30), 1), 90); g text := coalesce(_group, 'day');
        items jsonb; today date := (now() AT TIME ZONE 'UTC')::date;
BEGIN
  IF g NOT IN ('day','org','domain','stream') THEN PERFORM ccm.fail('invalid', '{"fields": {"group_by": "invalid"}}'); END IF;
  IF _stream IS NOT NULL AND _stream NOT IN ('transactional','marketing') THEN PERFORM ccm.fail('invalid', '{"fields": {"stream": "invalid"}}'); END IF;
  CREATE TEMP TABLE IF NOT EXISTS _hard_rows ON COMMIT DROP AS SELECT * FROM ccm.hard_delivery_rows(1, NULL, NULL) LIMIT 0;
  TRUNCATE pg_temp._hard_rows;
  INSERT INTO pg_temp._hard_rows SELECT * FROM ccm.hard_delivery_rows(nd, _stream, _org);
  IF g = 'day' THEN
    SELECT jsonb_agg(jsonb_build_object('key', gs.ts::date::text) || ccm.hard_counts(coalesce(c.sent, 0), coalesce(c.delivered, 0),
             coalesce(c.bounced, 0), coalesce(c.complained, 0), coalesce(c.delayed, 0), coalesce(c.failed, 0), coalesce(c.suppressed, 0))
           ORDER BY gs.ts) INTO items
      FROM generate_series((today - (nd - 1))::timestamp, today::timestamp, interval '1 day') gs(ts)
      LEFT JOIN LATERAL (
        SELECT count(*) FILTER (WHERE r.status IN ('sent','delivered','delayed','bounced','complained')) sent,
               count(*) FILTER (WHERE r.status = 'delivered') delivered, count(*) FILTER (WHERE r.status = 'bounced') bounced,
               count(*) FILTER (WHERE r.status = 'complained') complained, count(*) FILTER (WHERE r.status = 'delayed') delayed,
               count(*) FILTER (WHERE r.status IN ('failed','unknown')) failed, count(*) FILTER (WHERE r.status = 'suppressed') suppressed
          FROM pg_temp._hard_rows r WHERE r.day = gs.ts::date) c ON true;
  ELSE
    SELECT coalesce(jsonb_agg(jsonb_build_object('key', z.k) || ccm.hard_counts(z.sent, z.delivered, z.bounced, z.complained, z.delayed,
                                                                                z.failed, z.suppressed) ORDER BY z.sent DESC, z.k), '[]'::jsonb)
      INTO items FROM (
        SELECT CASE g WHEN 'org' THEN r.org_id WHEN 'domain' THEN r.domain ELSE r.stream END AS k,
               count(*) FILTER (WHERE r.status IN ('sent','delivered','delayed','bounced','complained')) sent,
               count(*) FILTER (WHERE r.status = 'delivered') delivered, count(*) FILTER (WHERE r.status = 'bounced') bounced,
               count(*) FILTER (WHERE r.status = 'complained') complained, count(*) FILTER (WHERE r.status = 'delayed') delayed,
               count(*) FILTER (WHERE r.status IN ('failed','unknown')) failed, count(*) FILTER (WHERE r.status = 'suppressed') suppressed
          FROM pg_temp._hard_rows r GROUP BY 1 LIMIT 500) z;
  END IF;
  PERFORM ccm.op_log(op, 'view.delivery_stats', _org, NULL, NULL, jsonb_build_object('days', nd, 'stream', _stream, 'group_by', g), NULL, _ip);
  RETURN jsonb_build_object('days', nd, 'stream', _stream, 'org_id', _org, 'group_by', g, 'items', coalesce(items, '[]'::jsonb));
END $f$;

-- Summen je Strom (für /api/admin/quality → by_stream; ohne eigenes Protokoll, die Qualitätsansicht protokolliert schon)
CREATE OR REPLACE FUNCTION ccm.hard_admin_stream_totals(_tok bytea, _days int) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); nd int := least(greatest(coalesce(_days, 30), 1), 90); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('stream', st.s) || ccm.hard_counts(coalesce(z.sent, 0), coalesce(z.delivered, 0),
           coalesce(z.bounced, 0), coalesce(z.complained, 0), coalesce(z.delayed, 0), coalesce(z.failed, 0), coalesce(z.suppressed, 0))
         ORDER BY st.s DESC), '[]'::jsonb) INTO out
    FROM unnest(ARRAY['transactional','marketing']) st(s)
    LEFT JOIN LATERAL (
      SELECT count(*) FILTER (WHERE r.status IN ('sent','delivered','delayed','bounced','complained')) sent,
             count(*) FILTER (WHERE r.status = 'delivered') delivered, count(*) FILTER (WHERE r.status = 'bounced') bounced,
             count(*) FILTER (WHERE r.status = 'complained') complained, count(*) FILTER (WHERE r.status = 'delayed') delayed,
             count(*) FILTER (WHERE r.status IN ('failed','unknown')) failed, count(*) FILTER (WHERE r.status = 'suppressed') suppressed
        FROM ccm.hard_delivery_rows(nd, st.s, NULL) r) z ON true;
  RETURN out;
END $f$;

-- Reputation je Organisation (mit Versand in 7 Tagen oder aktiver Pause/Notbremse)
CREATE OR REPLACE FUNCTION ccm.hard_admin_reputation(_tok bytea, _org text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); cfg ccm.hardening_settings := ccm.hard_cfg(); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object(
      'org_id', o.org_id, 'display_name', o.display_name, 'sending_mode', o.sending_mode, 'warmup_stage', l.warmup_stage,
      'emergency_brake', CASE WHEN l.paused_reason IN ('bounce_rate','complaint_rate') THEN l.paused_reason END,
      'org_paused_reason', l.paused_reason,
      'marketing_pause', (SELECT jsonb_build_object('pause_id', p.pause_id, 'reason', p.reason, 'metrics', p.metrics, 'paused_at', p.paused_at,
                                                    'paused_by', CASE WHEN p.paused_by = 'system' THEN 'system' ELSE 'operator' END,
                                                    'campaigns_paused', p.campaigns_paused)
                            FROM ccm.reputation_pauses p WHERE p.org_id = o.org_id AND p.released_at IS NULL),
      'windows', (SELECT coalesce(jsonb_agg(jsonb_build_object('window', w.w, 'stream', w.stream) || ccm.hard_counts(w.sent, w.delivered, w.bounced,
                                   w.complained, w.delayed, w.failed, 0) ORDER BY w.w, w.stream), '[]'::jsonb)
                    FROM (SELECT '7d' AS w, a.* FROM ccm.hard_stream_metrics(o.org_id, now() - interval '7 days') a
                          UNION ALL SELECT '24h', b.* FROM ccm.hard_stream_metrics(o.org_id, now() - interval '24 hours') b) w)
    ) ORDER BY o.org_id), '[]'::jsonb) INTO out
    FROM ccm.orgs o JOIN ccm.org_limits l ON l.org_id = o.org_id
   WHERE (_org IS NULL OR o.org_id = _org) AND o.status <> 'ended'
     AND (_org IS NOT NULL OR l.paused_reason IS NOT NULL
          OR EXISTS (SELECT 1 FROM ccm.reputation_pauses p WHERE p.org_id = o.org_id AND p.released_at IS NULL)
          OR EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.org_id = o.org_id AND j.sent_at > now() - interval '7 days'));
  PERFORM ccm.op_log(op, 'view.reputation', _org, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN jsonb_build_object('thresholds', jsonb_build_object(
             'marketing_bounce_7d', cfg.rep_bounce_7d, 'marketing_complaint_7d', cfg.rep_complaint_7d,
             'marketing_bounce_24h', cfg.rep_bounce_24h, 'marketing_complaint_24h', cfg.rep_complaint_24h,
             'min_sample_7d', cfg.rep_min_sample_7d, 'min_sample_24h', cfg.rep_min_sample_24h, 'min_complaints', cfg.rep_min_complaints,
             'brake_bounce_7d', 0.04, 'brake_complaint_7d', 0.0008),
           'items', out);
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_marketing(_tok bytea, _org text, _action text, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rs text := ccm.op_text(_reason, 5, 500, 'reason'); p uuid;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  IF _action = 'pause' THEN
    p := ccm.hard_marketing_pause(_org, 'operator', jsonb_build_object('reason_given', true), 'operator:' || op.operator_id);
    IF p IS NULL THEN PERFORM ccm.fail('conflict', '{"reason": "already_paused"}'); END IF;
  ELSIF _action = 'release' THEN
    UPDATE ccm.reputation_pauses SET released_at = now(), released_by = 'operator:' || op.operator_id, release_reason = rs
     WHERE org_id = _org AND stream = 'marketing' AND released_at IS NULL RETURNING pause_id INTO p;
    IF p IS NULL THEN PERFORM ccm.fail('conflict', '{"reason": "not_paused"}'); END IF;
    PERFORM ccm.hard_event(_org, 'marketing_resumed', 'info', NULL, NULL, jsonb_build_object('pause_id', p), NULL);
  ELSE
    PERFORM ccm.fail('invalid', '{"fields": {"action": "invalid"}}');
  END IF;
  PERFORM ccm.op_log(op, 'reputation.marketing_' || _action, _org, 'org', _org, jsonb_build_object('reason', rs, 'pause_id', p),
                     jsonb_build_object('pause_id', p), _ip);
  RETURN jsonb_build_object('org_id', _org, 'action', _action, 'pause_id', p,
                            'note', CASE WHEN _action = 'release' THEN 'paused_campaigns_stay_paused' END);
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_blocks(_tok bytea, _active boolean, _org text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(ccm.hard_block_json(b) ORDER BY b.blocked_at DESC), '[]'::jsonb) INTO out
    FROM (SELECT * FROM ccm.send_blocks x WHERE (NOT coalesce(_active, true) OR x.released_at IS NULL) AND (_org IS NULL OR x.org_id = _org)
           ORDER BY x.blocked_at DESC LIMIT 500) b;
  PERFORM ccm.op_log(op, 'view.send_blocks', _org, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_block(_tok bytea, _org text, _user uuid, _mailbox uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rs text := ccm.op_text(_reason, 5, 500, 'reason'); b uuid;
BEGIN
  IF (_user IS NULL) = (_mailbox IS NULL) THEN PERFORM ccm.fail('invalid', '{"fields": {"user_id": "user_or_mailbox_required"}}'); END IF;
  IF _user IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.memberships WHERE org_id = _org AND user_id = _user) THEN PERFORM ccm.fail('not_found'); END IF;
  IF _mailbox IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.mailboxes WHERE org_id = _org AND mailbox_id = _mailbox) THEN PERFORM ccm.fail('not_found'); END IF;
  b := ccm.hard_block(_org, _user, _mailbox, 'operator', '{}'::jsonb, 'operator:' || op.operator_id, NULL);
  IF b IS NULL THEN PERFORM ccm.fail('conflict', '{"reason": "already_blocked"}'); END IF;
  PERFORM ccm.op_log(op, 'security.block', _org, CASE WHEN _user IS NOT NULL THEN 'user' ELSE 'mailbox' END, coalesce(_user, _mailbox)::text,
                     jsonb_build_object('reason', rs, 'block_id', b), NULL, _ip);
  RETURN ccm.hard_block_json((SELECT x FROM ccm.send_blocks x WHERE x.block_id = b));
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_block_release(_tok bytea, _block uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rs text := ccm.op_text(_reason, 5, 500, 'reason'); b ccm.send_blocks;
BEGIN
  SELECT * INTO b FROM ccm.send_blocks WHERE block_id = _block FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF b.released_at IS NOT NULL THEN PERFORM ccm.fail('conflict', '{"reason": "not_blocked"}'); END IF;
  PERFORM ccm.hard_block_release_do(b, 'operator:' || op.operator_id, rs);
  PERFORM ccm.op_log(op, 'security.unblock', b.org_id, 'send_block', _block::text, jsonb_build_object('reason', rs), NULL, _ip);
  RETURN ccm.hard_block_json((SELECT x FROM ccm.send_blocks x WHERE x.block_id = _block));
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_admin_security_events(_tok bytea, _days int, _kind text, _org text, _before bigint, _limit int, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); nd int := least(greatest(coalesce(_days, 7), 1), 400);
        n int := least(greatest(coalesce(_limit, 50), 1), 200); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('id', e.id, 'at', e.at, 'org_id', e.org_id, 'kind', e.kind, 'level', e.level,
                                               'user_id', e.user_id, 'mailbox_id', e.mailbox_id, 'details', e.details) ORDER BY e.id DESC), '[]'::jsonb)
    INTO out FROM (SELECT * FROM ccm.security_events x WHERE x.at > now() - make_interval(days => nd)
                     AND (_kind IS NULL OR x.kind = _kind) AND (_org IS NULL OR x.org_id = _org) AND (_before IS NULL OR x.id < _before)
                   ORDER BY x.id DESC LIMIT n + 1) e;
  PERFORM ccm.op_log(op, 'view.security_events', _org, NULL, NULL, jsonb_build_object('days', nd), NULL, _ip);
  RETURN out;
END $f$;

-- =====================================================================================================
-- 8  Mandant
-- =====================================================================================================
-- Sperren und Reputationspause der eigenen Organisation (Recht org.security prüft die API)
CREATE OR REPLACE FUNCTION ccm.hard_org_security_state(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN jsonb_build_object(
    'blocks', (SELECT coalesce(jsonb_agg(ccm.hard_block_json(b) - 'org_id' ORDER BY b.blocked_at DESC), '[]'::jsonb)
                 FROM (SELECT * FROM ccm.send_blocks x WHERE x.org_id = _org AND (x.released_at IS NULL OR x.released_at > now() - interval '90 days')
                        ORDER BY x.blocked_at DESC LIMIT 100) b),
    'marketing_pause', (SELECT jsonb_build_object('reason', p.reason, 'paused_at', p.paused_at, 'campaigns_paused', p.campaigns_paused)
                          FROM ccm.reputation_pauses p WHERE p.org_id = _org AND p.released_at IS NULL),
    'emergency_brake', (SELECT CASE WHEN l.paused_reason IN ('bounce_rate','complaint_rate') THEN l.paused_reason END
                          FROM ccm.org_limits l WHERE l.org_id = _org));
END $f$;

-- Sperre aufheben durch owner/admin der Organisation (org.security), nie durch die gesperrte Person selbst
CREATE OR REPLACE FUNCTION ccm.hard_org_block_release(_org text, _actor uuid, _block uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE b ccm.send_blocks; rs text := ccm.op_text(_reason, 5, 500, 'reason');
BEGIN
  IF NOT ccm.org_guard(_org) OR NOT ccm.actor_has_perm(_org, _actor, 'org.security') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO b FROM ccm.send_blocks WHERE block_id = _block AND org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF b.released_at IS NOT NULL THEN PERFORM ccm.fail('conflict', '{"reason": "not_blocked"}'); END IF;
  IF b.user_id = _actor THEN PERFORM ccm.fail('forbidden', '{"reason": "self_release"}'); END IF;
  IF b.mailbox_id IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = b.mailbox_id AND mm.user_id = _actor) THEN
    PERFORM ccm.fail('forbidden', '{"reason": "self_release"}');
  END IF;
  UPDATE ccm.send_blocks SET released_at = now(), released_by = 'user:' || _actor, release_reason = rs WHERE block_id = _block;
  PERFORM ccm.log(_org, _actor, NULL, 'security.send_unblocked', CASE WHEN b.user_id IS NOT NULL THEN 'user' ELSE 'mailbox' END,
                  coalesce(b.user_id, b.mailbox_id)::text, jsonb_build_object('block_id', _block), _ip);
  PERFORM ccm.hard_event(_org, 'send_unblocked', 'info', b.user_id, b.mailbox_id, jsonb_build_object('block_id', _block, 'by', 'org_admin'), NULL);
  RETURN ccm.hard_block_json((SELECT x FROM ccm.send_blocks x WHERE x.block_id = _block)) - 'org_id';
END $f$;

-- Lokale Anmeldehistorie (aus dem Protokoll 'login'; gekürzte IP; Gerät wird nicht gespeichert) + MFA-Nachweis der Sitzung
CREATE OR REPLACE FUNCTION ccm.hard_my_logins(_tok bytea, _limit int) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE uid uuid; n int := least(greatest(coalesce(_limit, 50), 1), 100);
BEGIN
  SELECT s.user_id INTO uid FROM ccm.sessions s WHERE s.token_hash = _tok AND s.expires_at > now();
  IF uid IS NULL THEN PERFORM ccm.fail('unauthenticated'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('at', a.at, 'org_id', a.org_id, 'org_name', o.display_name, 'ip_prefix', a.ip_prefix,
                                                      'via', coalesce(a.details->>'via', 'login'), 'device', NULL) ORDER BY a.id DESC), '[]'::jsonb)
            FROM (SELECT * FROM ccm.audit x WHERE x.user_id = uid AND x.action = 'login' AND x.at > now() - interval '90 days'
                   ORDER BY x.id DESC LIMIT n) a LEFT JOIN ccm.orgs o ON o.org_id = a.org_id);
END $f$;

CREATE OR REPLACE FUNCTION ccm.hard_session_mfa(_tok bytea) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((SELECT s.mfa FROM ccm.sessions s WHERE s.token_hash = _tok AND s.expires_at > now()), false) $f$;

-- =====================================================================================================
-- 8b Marketing-Rechtsvorgaben (docs/legal/MARKETING-PRUEFUNG.md T2, T4, T5; Vietnam: Dekret 91/2020 Art. 13, 18, 19)
--    T2 Betreff-Präfix [QC]/[AD] je Organisation (auto = an für country VN), nur Kampagnen
--    T4 Frequenzgrenze Werbe-E-Mails je Empfänger und 24 h (NULL = Standard nach Land: VN 3, sonst keine; 0 = aus)
--    T5 legal_phone; für VN-Organisationen Pflicht vor Marketingversand, Ausgabe im Footer vor dem Abmeldelink
-- =====================================================================================================
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS legal_phone text
  CHECK (length(legal_phone) <= 40 AND legal_phone ~ '^\+?[0-9][0-9 ()./-]{4,38}[0-9]$');
GRANT UPDATE (legal_phone) ON ccm.orgs TO ccm_app;

CREATE TABLE IF NOT EXISTS ccm.org_marketing_rules (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  subject_prefix_mode text NOT NULL DEFAULT 'auto' CHECK (subject_prefix_mode IN ('auto','on','off')),
  subject_prefix text NOT NULL DEFAULT '[QC]' CHECK (subject_prefix IN ('[QC]','[AD]')),
  frequency_limit int CHECK (frequency_limit BETWEEN 0 AND 50),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by uuid);
ALTER TABLE ccm.org_marketing_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.org_marketing_rules FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant ON ccm.org_marketing_rules;
CREATE POLICY tenant ON ccm.org_marketing_rules USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org());
DROP POLICY IF EXISTS system ON ccm.org_marketing_rules;
CREATE POLICY system ON ccm.org_marketing_rules TO ccm_owner USING (true) WITH CHECK (true);
REVOKE ALL ON ccm.org_marketing_rules FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ccm.org_marketing_rules TO ccm_app;
GRANT SELECT ON ccm.org_marketing_rules TO ccm_worker;

-- Wirksame Regeln einer Organisation
CREATE OR REPLACE FUNCTION ccm.marketing_rules(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; r ccm.org_marketing_rules; vn boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO r FROM ccm.org_marketing_rules WHERE org_id = _org;
  vn := coalesce(o.country, '') = 'VN';
  RETURN jsonb_build_object(
    'country', o.country,
    'subject_prefix_mode', coalesce(r.subject_prefix_mode, 'auto'),
    'subject_prefix_value', coalesce(r.subject_prefix, '[QC]'),
    'subject_prefix', CASE WHEN coalesce(r.subject_prefix_mode, 'auto') = 'on' OR (coalesce(r.subject_prefix_mode, 'auto') = 'auto' AND vn)
                           THEN coalesce(r.subject_prefix, '[QC]') END,
    'frequency_limit_setting', r.frequency_limit,
    'frequency_limit', CASE WHEN r.frequency_limit IS NOT NULL THEN nullif(r.frequency_limit, 0) WHEN vn THEN 3 END,
    'frequency_window_hours', 24,
    'legal_phone_required', vn,
    'legal_phone_set', coalesce(btrim(o.legal_phone), '') <> '');
END $f$;


-- =====================================================================================================
-- 9  Rechte
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.hard_cfg(), ccm.hard_stream(text), ccm.hard_clean(text, int),
  ccm.hard_event(text, text, text, uuid, uuid, jsonb, interval), ccm.hard_user_blocked(text, uuid), ccm.hard_mailbox_blocked(uuid),
  ccm.hard_marketing_paused(text), ccm.hard_messages_guard(), ccm.hard_campaigns_guard(), ccm.hard_webmail_guard(),
  ccm.hard_send_attempt_log(), ccm.hard_block(text, uuid, uuid, text, jsonb, text, text), ccm.hard_block_release_do(ccm.send_blocks, text, text),
  ccm.hard_block_json(ccm.send_blocks), ccm.hard_stream_metrics(text, timestamptz), ccm.hard_marketing_pause(text, text, jsonb, text),
  ccm.hard_reputation_watch(), ccm.hard_compromise_watch(), ccm.hard_cleanup(), ccm.hard_delivery_log(uuid, boolean),
  ccm.hard_message_delivery_log(text, uuid), ccm.hard_admin_delivery_log(bytea, uuid, inet),
  ccm.hard_queue_row(text, text, bigint, bigint, bigint, bigint, timestamptz, bigint, bigint, boolean), ccm.hard_admin_queues(bytea, inet),
  ccm.hard_admin_dead_letters(bytea, text, text, timestamptz, uuid, int, inet), ccm.hard_admin_requeue(bytea, text, uuid, text, inet),
  ccm.hard_delivery_rows(int, text, text), ccm.hard_counts(bigint, bigint, bigint, bigint, bigint, bigint, bigint),
  ccm.hard_admin_delivery_stats(bytea, int, text, text, text, inet), ccm.hard_admin_stream_totals(bytea, int),
  ccm.hard_admin_reputation(bytea, text, inet), ccm.hard_admin_marketing(bytea, text, text, text, inet),
  ccm.hard_admin_blocks(bytea, boolean, text, inet), ccm.hard_admin_block(bytea, text, uuid, uuid, text, inet),
  ccm.hard_admin_block_release(bytea, uuid, text, inet), ccm.hard_admin_security_events(bytea, int, text, text, bigint, int, inet),
  ccm.hard_org_security_state(text), ccm.hard_org_block_release(text, uuid, uuid, text, inet), ccm.hard_my_logins(bytea, int),
  ccm.hard_session_mfa(bytea), ccm.marketing_rules(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.hard_message_delivery_log(text, uuid), ccm.hard_admin_delivery_log(bytea, uuid, inet),
  ccm.hard_admin_queues(bytea, inet), ccm.hard_admin_dead_letters(bytea, text, text, timestamptz, uuid, int, inet),
  ccm.hard_admin_requeue(bytea, text, uuid, text, inet), ccm.hard_admin_delivery_stats(bytea, int, text, text, text, inet),
  ccm.hard_admin_stream_totals(bytea, int), ccm.hard_admin_reputation(bytea, text, inet), ccm.hard_admin_marketing(bytea, text, text, text, inet),
  ccm.hard_admin_blocks(bytea, boolean, text, inet), ccm.hard_admin_block(bytea, text, uuid, uuid, text, inet),
  ccm.hard_admin_block_release(bytea, uuid, text, inet), ccm.hard_admin_security_events(bytea, int, text, text, bigint, int, inet),
  ccm.hard_org_security_state(text), ccm.hard_org_block_release(text, uuid, uuid, text, inet), ccm.hard_my_logins(bytea, int),
  ccm.hard_session_mfa(bytea), ccm.marketing_rules(text)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.marketing_rules(text) TO ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.hard_reputation_watch(), ccm.hard_compromise_watch(), ccm.hard_cleanup() TO ccm_worker;

-- Keine SECURITY DEFINER-Funktion über PUBLIC ausführbar. PUBLIC umfasste genau ccm_app/ccm_worker (einzige Login-Rollen
-- außer dem Superuser): deren Rechte werden explizit übernommen – keine Änderung der Wirkung, aber ein prüfbarer Zustand
-- (test_hardening.test_security_definer_functions).
DO $$
DECLARE f record;
BEGIN
  FOR f IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'ccm' AND p.prosecdef AND has_function_privilege('public', p.oid, 'EXECUTE') LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f.sig);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO ccm_app, ccm_worker', f.sig);
  END LOOP;
END $$;
RESET ROLE;
