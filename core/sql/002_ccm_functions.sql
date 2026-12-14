-- RyhCC Mail – Systemfunktionen: Anmeldung/Sitzung, Empfängerauflösung, Warteschlange mit Limits und Idempotenz,
-- Worker (Vergabe/Ergebnis), Webhook-Verarbeitung mit Sperrliste und Notbremse, Aufwärmstufen.
-- Fehler als RAISE EXCEPTION 'ccm:<code>' (die API übersetzt in HTTP); Details über DETAIL als JSON.
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.email_hash(_org text, _email_norm text) RETURNS bytea LANGUAGE sql IMMUTABLE AS $f$
  SELECT public.digest(_org || ':' || _email_norm, 'sha256') $f$;

CREATE OR REPLACE FUNCTION ccm.fail(_code text, _detail jsonb DEFAULT NULL) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
  IF _detail IS NULL THEN RAISE EXCEPTION 'ccm:%', _code;
  ELSE RAISE EXCEPTION 'ccm:%', _code USING DETAIL = _detail::text; END IF;
END $f$;

-- =====================================================================================================
-- Anmeldung (OIDC gegen Ryh Identity) und Sitzungen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.login_begin(_state_hash bytea, _nonce text, _verifier text, _return_to text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.login_flows WHERE expires_at < now();
  INSERT INTO ccm.login_flows(state_hash, nonce, code_verifier, return_to)
  VALUES (_state_hash, _nonce, _verifier,
          CASE WHEN _return_to ~ '^/[A-Za-z0-9/_\-?=&.%]*$' AND _return_to !~ '^//' THEN _return_to ELSE '/' END) $f$;

-- einmal nutzbar
CREATE OR REPLACE FUNCTION ccm.login_take(_state_hash bytea)
RETURNS TABLE(nonce text, code_verifier text, return_to text) LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.login_flows f WHERE f.state_hash = _state_hash AND f.expires_at >= now()
  RETURNING f.nonce, f.code_verifier, f.return_to $f$;

-- Benutzer nur über (issuer, subject) – nie über die E-Mail – zuordnen. Mitgliedschaften legt der Betreiber an.
CREATE OR REPLACE FUNCTION ccm.login_complete(_issuer text, _subject text, _email text, _name text, _identity_org text,
                                              _token_hash bytea, _ttl interval, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE u ccm.users; org text;
BEGIN
  SELECT * INTO u FROM ccm.users WHERE identity_issuer = _issuer AND identity_subject = _subject;
  IF NOT FOUND THEN
    PERFORM ccm.log(NULL, NULL, 'identity', 'login.unknown_user', NULL, NULL, jsonb_build_object('identity_org', _identity_org), _ip);
    PERFORM ccm.fail('no_membership');
  END IF;
  IF u.status <> 'active' THEN PERFORM ccm.fail('account_disabled'); END IF;
  SELECT m.org_id INTO org FROM ccm.memberships m JOIN ccm.orgs o USING (org_id)
   WHERE m.user_id = u.user_id AND m.status = 'active' AND o.status IN ('onboarding','active','paused')
   ORDER BY (o.identity_org_id IS NOT DISTINCT FROM _identity_org) DESC, m.granted_at LIMIT 1;
  IF org IS NULL THEN PERFORM ccm.fail('no_membership'); END IF;
  UPDATE ccm.users SET email_norm = lower(btrim(_email)), display_name = left(coalesce(_name, ''), 120), last_login = now()
   WHERE user_id = u.user_id;
  DELETE FROM ccm.sessions WHERE expires_at < now();
  INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at, ip_prefix)
  VALUES (_token_hash, u.user_id, org, now() + _ttl, _ip);
  PERFORM ccm.log(org, u.user_id, NULL, 'login', NULL, NULL, '{}'::jsonb, _ip);
  RETURN jsonb_build_object('user_id', u.user_id, 'org_id', org);
END $f$;

-- Sitzung prüfen: Konto aktiv, Mitgliedschaft aktiv, Organisation nicht beendet. Leerlauf max. 2 h.
CREATE OR REPLACE FUNCTION ccm.session_resolve(_token_hash bytea)
RETURNS TABLE(user_id uuid, org_id text, role text, permissions text[], display_name text, email text, locale text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  RETURN QUERY
  UPDATE ccm.sessions s SET last_seen = now()
    FROM ccm.users u, ccm.memberships m, ccm.orgs o
   WHERE s.token_hash = _token_hash AND s.expires_at > now() AND s.last_seen > now() - interval '2 hours'
     AND u.user_id = s.user_id AND u.status = 'active'
     AND m.user_id = s.user_id AND m.org_id = s.org_id AND m.status = 'active'
     AND o.org_id = s.org_id AND o.status IN ('onboarding','active','paused')
  RETURNING s.user_id, s.org_id, m.role,
            ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = m.role ORDER BY 1),
            u.display_name, u.email_norm, u.locale, s.expires_at;
END $f$;

CREATE OR REPLACE FUNCTION ccm.session_switch(_token_hash bytea, _org text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE uid uuid;
BEGIN
  SELECT s.user_id INTO uid FROM ccm.sessions s WHERE s.token_hash = _token_hash AND s.expires_at > now();
  IF uid IS NULL THEN RETURN false; END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.memberships m JOIN ccm.orgs o USING (org_id)
                  WHERE m.user_id = uid AND m.org_id = _org AND m.status = 'active' AND o.status IN ('onboarding','active','paused')) THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  UPDATE ccm.sessions SET org_id = _org WHERE token_hash = _token_hash;
  PERFORM ccm.log(_org, uid, NULL, 'session.switch_org', 'org', _org, '{}'::jsonb, NULL);
  RETURN true;
END $f$;

CREATE OR REPLACE FUNCTION ccm.session_end(_token_hash bytea) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.sessions WHERE token_hash = _token_hash $f$;

CREATE OR REPLACE FUNCTION ccm.my_memberships(_user uuid)
RETURNS TABLE(org_id text, name text, role text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT o.org_id, o.display_name, m.role FROM ccm.memberships m JOIN ccm.orgs o USING (org_id)
   WHERE m.user_id = _user AND m.status = 'active' AND o.status IN ('onboarding','active','paused') ORDER BY o.display_name $f$;

CREATE OR REPLACE FUNCTION ccm.set_my_locale(_user uuid, _locale text) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.users SET locale = _locale WHERE user_id = _user AND _locale IN ('en','vi') $f$;

-- Mitglieder der eigenen Organisation (API prüft org.members)
CREATE OR REPLACE FUNCTION ccm.org_members(_org text)
RETURNS TABLE(user_id uuid, display_name text, email text, role text, status text, last_login timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT u.user_id, u.display_name, u.email_norm, m.role, CASE WHEN u.status = 'disabled' THEN 'disabled' ELSE m.status END, u.last_login
    FROM ccm.memberships m JOIN ccm.users u USING (user_id) WHERE m.org_id = _org AND ccm.org_guard(_org) ORDER BY u.display_name $f$;

-- =====================================================================================================
-- Limits
-- =====================================================================================================
-- Verbrauch heute/Monat (UTC): reservierte minus freigegebene Mails
CREATE OR REPLACE FUNCTION ccm.usage_since(_org text, _since timestamptz) RETURNS int LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce(sum(quantity), 0)::int FROM ccm.usage_ledger
   WHERE org_id = _org AND ccm.org_guard(_org) AND at >= _since AND kind IN ('email_reserved','email_released') $f$;

CREATE OR REPLACE FUNCTION ccm.effective_limits(_org text)
RETURNS TABLE(daily_cap int, hourly_cap int, monthly_cap int, used_today int, used_month int, resets_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT least(w.daily_cap, coalesce(l.contract_daily_cap, w.daily_cap)),
         w.hourly_cap,
         p.monthly_cap,
         ccm.usage_since(_org, date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
         ccm.usage_since(_org, date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
         (date_trunc('day', now() AT TIME ZONE 'UTC') + interval '1 day') AT TIME ZONE 'UTC'
    FROM ccm.org_limits l JOIN ccm.warmup_stages w ON w.stage = l.warmup_stage
    JOIN ccm.orgs o ON o.org_id = l.org_id JOIN ccm.plans p ON p.plan_id = o.plan_id
   WHERE l.org_id = _org AND ccm.org_guard(_org) $f$;

-- =====================================================================================================
-- Empfänger auflösen (für /check und für die Warteschlange; immer ausdrücklich auf _org begrenzt)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.resolve_recipients(_org text, _message uuid)
RETURNS TABLE(email text, email_norm text, name text, role text, contact_id uuid, relationship text,
              suppressed boolean, test_allowed boolean, first_name text, last_name text, salutation text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  WITH m AS (SELECT * FROM ccm.messages WHERE org_id = _org AND message_id = _message AND ccm.org_guard(_org)),
  conv AS (
    SELECT a->>'email' AS email, lower(btrim(a->>'email')) AS email_norm, nullif(a->>'name', '') AS name, r.role, r.ord
      FROM m, LATERAL (VALUES ('to', m.to_addrs, 1), ('cc', m.cc_addrs, 2), ('bcc', m.bcc_addrs, 3)) r(role, arr, ord),
           LATERAL jsonb_array_elements(r.arr) a
     WHERE m.mode = 'conversation'),
  conv1 AS (SELECT DISTINCT ON (email_norm) * FROM conv ORDER BY email_norm, ord),   -- doppelte Adresse: To vor Cc vor Bcc
  ind AS (
    SELECT DISTINCT ON (c.email_norm) c.email, c.email_norm,
           nullif(btrim(concat_ws(' ', c.first_name, c.last_name)), '') AS name, 'individual'::text AS role, c.contact_id
      FROM m JOIN ccm.contacts c ON c.org_id = _org
     WHERE m.mode = 'individual' AND (c.contact_id = ANY (m.recipient_contact_ids) OR c.tags && m.recipient_tags)
     ORDER BY c.email_norm),
  allr AS (
    SELECT c1.email, c1.email_norm, c1.name, c1.role, k.contact_id FROM conv1 c1
      LEFT JOIN ccm.contacts k ON k.org_id = _org AND k.email_norm = c1.email_norm
    UNION ALL SELECT email, email_norm, name, role, contact_id FROM ind)
  SELECT r.email, r.email_norm, r.name, r.role, r.contact_id, k.relationship,
         EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, r.email_norm) AND s.scope = 'all'),
         EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = r.email_norm),
         k.first_name, k.last_name, k.salutation
    FROM allr r LEFT JOIN ccm.contacts k ON k.org_id = _org AND k.contact_id = r.contact_id $f$;

-- =====================================================================================================
-- Warteschlange: Entwurf -> queued, atomar mit Rechte-, Klassifizierungs-, Limit- und Idempotenzprüfung
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.enqueue_message(_org text, _user uuid, _message uuid, _idem uuid, _version int,
                                               _count int, _classification text, _fingerprint bytea, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE
  o ccm.orgs; l ccm.org_limits; m ccm.messages; prev ccm.messages; _role text; perms text[];
  lim record; n_deliver int; n_suppr int; n_norel int; n_test int; total int; sender uuid; j uuid; r record;
  user_actions int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  -- Organisation sperren: serialisiert Limits und Idempotenz je Mandant
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND OR l.org_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;

  -- Idempotenz: gleicher Schlüssel schon verwendet?
  SELECT * INTO prev FROM ccm.messages WHERE org_id = _org AND idempotency_key = _idem;
  IF FOUND THEN
    IF prev.message_id = _message AND prev.idempotency_fingerprint = _fingerprint THEN
      RETURN jsonb_build_object('replay', true, 'message_id', prev.message_id, 'state', prev.state);
    END IF;
    PERFORM ccm.fail('idempotency_key_reused');
  END IF;

  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.state <> 'draft' THEN PERFORM ccm.fail('already_sent'); END IF;
  IF m.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;

  -- Rechte (nochmals im Datenbankkern, unabhängig von der API)
  SELECT mm.role INTO _role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active';
  IF _role IS NULL THEN PERFORM ccm.fail('forbidden'); END IF;
  perms := ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = _role);
  IF NOT 'messages.send' = ANY (perms) OR (m.mode = 'individual' AND NOT 'messages.send_individual' = ANY (perms)) THEN
    PERFORM ccm.fail('forbidden');
  END IF;

  -- Organisation und Versandmodus
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN PERFORM ccm.fail('org_paused'); END IF;
  IF o.sending_mode = 'locked' THEN PERFORM ccm.fail('sending_locked'); END IF;

  -- Klassifizierung
  IF m.classification IS NULL THEN PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"classification_required"}]}'); END IF;
  IF m.classification IS DISTINCT FROM _classification THEN PERFORM ccm.fail('confirm_mismatch'); END IF;
  IF m.classification = 'marketing' THEN
    -- Marketing bleibt gesperrt, bis Einwilligung, Abmeldung und Sperrliste produktiv sind (zusätzlich CHECK in messages)
    PERFORM ccm.fail('marketing_locked');
  END IF;
  IF m.mode = 'individual' AND NOT m.declaration_regular THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"declaration_required"}]}');
  END IF;
  IF btrim(m.subject) = '' THEN PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"subject_required"}]}'); END IF;

  -- Anhänge: alle geprüft und sauber
  IF EXISTS (SELECT 1 FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
              WHERE ma.message_id = _message AND (a.org_id <> _org OR a.scan_status <> 'clean' OR a.direction <> 'out')) THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"attachment_pending"}]}');
  END IF;
  IF (SELECT coalesce(sum(a.size), 0) FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
       WHERE ma.message_id = _message) > l.max_attachment_bytes THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"attachments_too_large"}]}');
  END IF;

  -- Empfänger
  CREATE TEMP TABLE IF NOT EXISTS _rcpt ON COMMIT DROP AS SELECT * FROM ccm.resolve_recipients(_org, _message) LIMIT 0;
  TRUNCATE pg_temp._rcpt;
  INSERT INTO pg_temp._rcpt SELECT * FROM ccm.resolve_recipients(_org, _message);
  SELECT count(*) FILTER (WHERE NOT suppressed), count(*) FILTER (WHERE suppressed),
         count(*) FILTER (WHERE NOT suppressed AND role = 'individual' AND relationship IS NULL),
         count(*) FILTER (WHERE NOT suppressed AND NOT test_allowed), count(*)
    INTO n_deliver, n_suppr, n_norel, n_test, total FROM pg_temp._rcpt;
  IF n_deliver = 0 THEN PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"no_recipients"}]}'); END IF;
  IF n_deliver <> _count THEN PERFORM ccm.fail('confirm_mismatch'); END IF;
  IF m.mode = 'conversation' AND total > l.max_conversation_recipients
     OR m.mode = 'individual' AND n_deliver > l.max_individual_recipients THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"too_many_recipients"}]}');
  END IF;
  IF m.mode = 'individual' AND m.classification = 'regular' AND n_norel > 0 THEN
    PERFORM ccm.fail('send_blocked', jsonb_build_object('blockers', jsonb_build_array(jsonb_build_object('code', 'relationship_missing', 'count', n_norel))));
  END IF;
  IF m.mode = 'individual' AND n_deliver > l.owner_review_threshold AND _role NOT IN ('owner','admin') THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"permission_missing"}]}');
  END IF;
  IF o.sending_mode = 'internal_only' AND n_test > 0 THEN
    PERFORM ccm.fail('send_blocked', jsonb_build_object('blockers', jsonb_build_array(jsonb_build_object('code', 'recipient_not_allowed_in_test_mode', 'count', n_test))));
  END IF;

  -- Absender
  SELECT sender_id INTO sender FROM ccm.sender_identities
   WHERE org_id = _org AND is_default AND domain_status = 'verified' AND api_key_enc IS NOT NULL;
  IF sender IS NULL THEN PERFORM ccm.fail('sending_locked'); END IF;

  -- Limits: Sendeaktionen je Person und Stunde, Tag (Aufwärmstufe/Vertrag), Monat (Tarif)
  SELECT count(*) INTO user_actions FROM ccm.messages
   WHERE org_id = _org AND queued_by = _user AND queued_at > now() - interval '1 hour';
  IF user_actions >= l.per_user_hourly_sends THEN
    PERFORM ccm.fail('limit_reached', jsonb_build_object('limit', 'user_rate', 'resets_at', now() + interval '1 hour'));
  END IF;
  SELECT * INTO lim FROM ccm.effective_limits(_org);
  IF lim.used_today + n_deliver > lim.daily_cap THEN
    PERFORM ccm.fail('limit_reached', jsonb_build_object('limit', CASE WHEN l.warmup_stage < 10 THEN 'warmup' ELSE 'daily' END,
                     'resets_at', lim.resets_at, 'remaining', greatest(lim.daily_cap - lim.used_today, 0)));
  END IF;
  IF lim.used_month + n_deliver > lim.monthly_cap THEN
    PERFORM ccm.fail('limit_reached', jsonb_build_object('limit', 'monthly'));
  END IF;

  -- Jobs anlegen
  IF m.mode = 'conversation' THEN
    INSERT INTO ccm.send_jobs(org_id, message_id, kind) VALUES (_org, _message, 'conversation') RETURNING job_id INTO j;
    INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, name, role, contact_id, status)
    SELECT _org, _message, j, email, email_norm, name, role, contact_id, CASE WHEN suppressed THEN 'suppressed' ELSE 'queued' END FROM pg_temp._rcpt;
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id) VALUES (_org, 'email_reserved', n_deliver, j, _message);
  ELSE
    FOR r IN SELECT * FROM pg_temp._rcpt LOOP
      INSERT INTO ccm.send_jobs(org_id, message_id, kind, contact_id, recipient_norm, status)
      VALUES (_org, _message, 'individual', r.contact_id, r.email_norm, CASE WHEN r.suppressed THEN 'suppressed' ELSE 'queued' END)
      RETURNING job_id INTO j;
      INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, name, role, contact_id, status)
      VALUES (_org, _message, j, r.email, r.email_norm, r.name, 'individual', r.contact_id, CASE WHEN r.suppressed THEN 'suppressed' ELSE 'queued' END);
      IF NOT r.suppressed THEN
        INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id) VALUES (_org, 'email_reserved', 1, j, _message);
      END IF;
    END LOOP;
  END IF;

  UPDATE ccm.messages SET state = 'queued', idempotency_key = _idem, idempotency_fingerprint = _fingerprint,
         sender_id = sender, queued_by = _user, queued_at = now(), updated_at = now()
   WHERE message_id = _message;
  PERFORM ccm.log(_org, _user, NULL, 'message.queued', 'message', _message::text,
                  jsonb_build_object('mode', m.mode, 'classification', m.classification, 'recipients', n_deliver,
                                     'suppressed', n_suppr, 'declaration_regular', m.declaration_regular,
                                     'sending_mode', o.sending_mode), _ip);
  RETURN jsonb_build_object('replay', false, 'message_id', _message, 'state', 'queued', 'recipients', n_deliver, 'suppressed', n_suppr);
END $f$;

-- Noch nicht begonnene Jobs abbrechen; Reservierung zurückgeben
CREATE OR REPLACE FUNCTION ccm.cancel_message(_org text, _user uuid, _message uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := 0; j record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.memberships mm JOIN ccm.role_permissions p ON p.role = mm.role
                  WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND p.permission = 'messages.send') THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  FOR j IN UPDATE ccm.send_jobs SET status = 'cancelled'
            WHERE org_id = _org AND message_id = _message AND status = 'queued' AND attempts = 0 RETURNING job_id, kind LOOP
    n := n + 1;
    UPDATE ccm.message_recipients SET status = 'cancelled', updated_at = now() WHERE job_id = j.job_id AND status = 'queued';
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
    SELECT _org, 'email_released', -quantity, job_id, _message FROM ccm.usage_ledger
     WHERE job_id = j.job_id AND kind = 'email_reserved' ON CONFLICT DO NOTHING;
  END LOOP;
  PERFORM ccm.refresh_message_state(_message);
  PERFORM ccm.log(_org, _user, NULL, 'message.cancelled', 'message', _message::text, jsonb_build_object('jobs', n), NULL);
  RETURN n;
END $f$;

CREATE OR REPLACE FUNCTION ccm.refresh_message_state(_message uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c record;
BEGIN
  SELECT count(*) FILTER (WHERE status IN ('queued','sending')) AS open,
         count(*) FILTER (WHERE status IN ('sent')) AS ok,
         count(*) FILTER (WHERE status IN ('failed','unknown')) AS bad,
         count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
         count(*) AS total
    INTO c FROM ccm.send_jobs WHERE message_id = _message AND status <> 'suppressed';
  UPDATE ccm.messages SET updated_at = now(), state = CASE
      WHEN c.total = 0 THEN 'failed'
      WHEN c.open > 0 THEN CASE WHEN c.ok + c.bad > 0 THEN 'sending' ELSE state END
      WHEN c.ok = c.total THEN 'sent'
      WHEN c.cancelled = c.total THEN 'cancelled'
      WHEN c.ok = 0 AND c.bad > 0 THEN 'failed'
      WHEN c.ok > 0 AND c.ok < c.total THEN 'partially_failed'
      ELSE state END
   WHERE message_id = _message AND state NOT IN ('draft');
END $f$;

-- =====================================================================================================
-- Worker
-- =====================================================================================================
-- Fällige Jobs vergeben (SKIP LOCKED), mit Stundenlimit je Organisation. Abgelaufene Leases werden wieder vergeben,
-- aber nur innerhalb von 23 h nach dem ersten Versuch (Resend hält den Idempotency-Key 24 h); danach 'unknown'.
CREATE OR REPLACE FUNCTION ccm.claim_jobs(_limit int, _lease interval)
RETURNS TABLE(job_id uuid, org_id text, message_id uuid, kind text, recipient_norm text, provider_key text, attempts int)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  -- Ungewisse Altfälle nie automatisch wiederholen
  WITH u AS (
    UPDATE ccm.send_jobs s SET status = 'unknown', locked_until = NULL, last_error = 'lease_expired_after_idempotency_window'
     WHERE s.status = 'sending' AND s.locked_until < now() AND s.first_attempt_at < now() - interval '23 hours'
    RETURNING s.job_id, s.message_id)
  UPDATE ccm.message_recipients mr SET status = 'unknown', updated_at = now() FROM u WHERE mr.job_id = u.job_id AND mr.status IN ('queued','sending');

  RETURN QUERY
  WITH cand AS (
    SELECT s.job_id FROM ccm.send_jobs s
      JOIN ccm.orgs o ON o.org_id = s.org_id
      JOIN ccm.org_limits l ON l.org_id = s.org_id
      JOIN ccm.warmup_stages w ON w.stage = l.warmup_stage
     WHERE ((s.status = 'queued' AND s.next_attempt_at <= now())
         OR (s.status = 'sending' AND s.locked_until < now()))
       AND o.sending_mode <> 'locked' AND o.status IN ('active','onboarding') AND l.paused_reason IS NULL
       AND (w.hourly_cap IS NULL OR (SELECT count(*) FROM ccm.send_jobs x
                                      WHERE x.org_id = s.org_id AND x.sent_at > now() - interval '1 hour') < w.hourly_cap)
     ORDER BY s.next_attempt_at
     LIMIT _limit
     FOR UPDATE OF s SKIP LOCKED)
  UPDATE ccm.send_jobs s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
         first_attempt_at = coalesce(s.first_attempt_at, now())
    FROM cand WHERE s.job_id = cand.job_id
  RETURNING s.job_id, s.org_id, s.message_id, s.kind, s.recipient_norm, s.provider_key, s.attempts;
END $f$;

-- Ergebnis eines Versuchs: 'sent' | 'retry' | 'failed'
CREATE OR REPLACE FUNCTION ccm.job_result(_job uuid, _outcome text, _provider_id text, _error text, _retry_at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.send_jobs;
BEGIN
  SELECT * INTO s FROM ccm.send_jobs WHERE job_id = _job FOR UPDATE;
  IF NOT FOUND OR s.status <> 'sending' THEN RETURN; END IF;     -- doppelte/verspätete Meldung: nichts tun
  IF _outcome = 'sent' THEN
    UPDATE ccm.send_jobs SET status = 'sent', provider_email_id = _provider_id, sent_at = now(), locked_until = NULL, last_error = NULL
     WHERE job_id = _job;
    UPDATE ccm.message_recipients SET status = 'sent', updated_at = now() WHERE job_id = _job AND status IN ('queued','sending');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
    SELECT s.org_id, 'email_sent', quantity, _job, s.message_id FROM ccm.usage_ledger WHERE job_id = _job AND kind = 'email_reserved'
    ON CONFLICT DO NOTHING;
  ELSIF _outcome = 'retry' AND s.first_attempt_at > now() - interval '23 hours' AND s.attempts < 6 THEN
    UPDATE ccm.send_jobs SET status = 'queued', next_attempt_at = coalesce(_retry_at, now() + interval '5 minutes'),
           locked_until = NULL, last_error = left(_error, 300) WHERE job_id = _job;
  ELSE
    UPDATE ccm.send_jobs SET status = 'failed', locked_until = NULL, last_error = left(_error, 300) WHERE job_id = _job;
    UPDATE ccm.message_recipients SET status = 'failed', detail = left(_error, 300), updated_at = now()
     WHERE job_id = _job AND status IN ('queued','sending');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
    SELECT s.org_id, 'email_released', -quantity, _job, s.message_id FROM ccm.usage_ledger WHERE job_id = _job AND kind = 'email_reserved'
    ON CONFLICT DO NOTHING;
  END IF;
  PERFORM ccm.refresh_message_state(s.message_id);
END $f$;

-- =====================================================================================================
-- Webhook (Resend): Zustellstatus, Sperrliste, Notbremse
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.status_rank(_s text) RETURNS int LANGUAGE sql IMMUTABLE AS $f$
  SELECT CASE _s WHEN 'queued' THEN 0 WHEN 'sending' THEN 1 WHEN 'sent' THEN 2 WHEN 'delayed' THEN 3 WHEN 'delivered' THEN 4
                 WHEN 'failed' THEN 5 WHEN 'bounced' THEN 6 WHEN 'complained' THEN 7 ELSE -1 END $f$;

-- Gibt false zurück, wenn das Ereignis schon verarbeitet war.
CREATE OR REPLACE FUNCTION ccm.ingest_event(_event_id text, _type text, _email_id text, _occurred timestamptz,
                                            _recipients text[], _hard_bounce boolean, _detail text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.send_jobs; st text; rc text[] := ARRAY(SELECT lower(btrim(x)) FROM unnest(coalesce(_recipients, '{}')) x);
        q record; e text;
BEGIN
  SELECT * INTO s FROM ccm.send_jobs WHERE provider_email_id = _email_id;
  INSERT INTO ccm.delivery_events(event_id, org_id, provider_email_id, type, occurred_at, recipients, detail)
  VALUES (_event_id, s.org_id, _email_id, _type, _occurred, rc, left(_detail, 300))
  ON CONFLICT (event_id) DO NOTHING;
  IF NOT FOUND THEN RETURN false; END IF;
  IF s.job_id IS NULL THEN RETURN true; END IF;   -- unbekannte Mail (z. B. anderer Dienst im Team): nur protokolliert

  st := CASE _type WHEN 'email.delivered' THEN 'delivered' WHEN 'email.delivery_delayed' THEN 'delayed'
                   WHEN 'email.bounced' THEN 'bounced' WHEN 'email.complained' THEN 'complained'
                   WHEN 'email.failed' THEN 'failed' WHEN 'email.suppressed' THEN 'suppressed' WHEN 'email.sent' THEN 'sent' END;
  IF st IS NULL THEN RETURN true; END IF;

  UPDATE ccm.message_recipients mr SET status = st, detail = left(_detail, 300), updated_at = now()
   WHERE mr.job_id = s.job_id
     AND (s.kind = 'individual' OR cardinality(rc) = 0 OR mr.email_norm = ANY (rc))
     AND mr.status NOT IN ('suppressed','cancelled')
     AND (ccm.status_rank(st) > ccm.status_rank(mr.status) OR st = 'suppressed');

  -- Sperrliste: harte Bounces, Beschwerden, vom Provider unterdrückte Adressen
  IF st IN ('complained','suppressed') OR (st = 'bounced' AND coalesce(_hard_bounce, true)) THEN
    FOR e IN SELECT mr.email_norm FROM ccm.message_recipients mr
              WHERE mr.job_id = s.job_id AND (s.kind = 'individual' OR cardinality(rc) = 0 OR mr.email_norm = ANY (rc)) LOOP
      INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
      VALUES (s.org_id, ccm.email_hash(s.org_id, e), CASE st WHEN 'complained' THEN 'complaint' ELSE 'hard_bounce' END, 'all', _event_id)
      ON CONFLICT DO NOTHING;
    END LOOP;
  END IF;

  -- Notbremse: 7 Tage, ab 50 Mails: Bounces >= 4 % oder Beschwerden >= 0,08 % (Resend-Grenzen)
  IF st IN ('bounced','complained') THEN
    SELECT count(*) AS n, count(*) FILTER (WHERE mr.status = 'bounced') AS b, count(*) FILTER (WHERE mr.status = 'complained') AS c
      INTO q FROM ccm.message_recipients mr JOIN ccm.send_jobs j USING (job_id)
     WHERE j.org_id = s.org_id AND j.sent_at > now() - interval '7 days';
    IF q.n >= 50 AND (q.b::numeric / q.n >= 0.04 OR q.c::numeric / q.n >= 0.0008) THEN
      UPDATE ccm.org_limits SET paused_reason = CASE WHEN q.b::numeric / q.n >= 0.04 THEN 'bounce_rate' ELSE 'complaint_rate' END,
             paused_at = now(), warmup_held = true
       WHERE org_id = s.org_id AND paused_reason IS NULL;
      IF FOUND THEN
        PERFORM ccm.log(s.org_id, NULL, 'system', 'org.auto_paused', 'org', s.org_id,
                        jsonb_build_object('sample', q.n, 'bounced', q.b, 'complained', q.c), NULL);
      END IF;
    END IF;
  END IF;
  RETURN true;
END $f$;

-- =====================================================================================================
-- Aufwärmen: einmal täglich je Organisation. Nächste Stufe nur bei ausreichender Nutzung und guter Qualität.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.warmup_review(_org text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE l ccm.org_limits; cap int; q record; reason text; day_start timestamptz := (date_trunc('day', now() AT TIME ZONE 'UTC') - interval '1 day') AT TIME ZONE 'UTC';
BEGIN
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF l.warmup_reviewed_at >= day_start + interval '1 day' THEN RETURN jsonb_build_object('skipped', 'already_reviewed'); END IF;
  SELECT daily_cap INTO cap FROM ccm.warmup_stages WHERE stage = l.warmup_stage;
  -- Qualität über die letzten 3 Tage (Zustellereignisse kommen verzögert)
  SELECT count(*) AS n,
         count(*) FILTER (WHERE mr.status = 'delivered') AS d,
         count(*) FILTER (WHERE mr.status = 'bounced') AS b,
         count(*) FILTER (WHERE mr.status = 'complained') AS c,
         count(*) FILTER (WHERE j.sent_at >= day_start AND j.sent_at < day_start + interval '1 day') AS yesterday
    INTO q FROM ccm.message_recipients mr JOIN ccm.send_jobs j USING (job_id)
   WHERE j.org_id = _org AND j.sent_at > now() - interval '3 days' AND j.sent_at < now() - interval '2 hours';
  reason := CASE
    WHEN l.paused_reason IS NOT NULL THEN 'paused'
    WHEN q.yesterday < cap * 0.6 THEN 'volume_below_60_percent'      -- Stufe nur erhöhen, wenn sie gebraucht wurde
    WHEN q.n < 50 THEN 'sample_too_small'
    WHEN q.b::numeric / q.n >= 0.02 THEN 'bounce_rate_above_2_percent'
    WHEN q.c::numeric / q.n >= 0.0005 THEN 'complaint_rate_above_0_05_percent'
    WHEN q.d::numeric / q.n < 0.95 THEN 'delivered_below_95_percent'
    WHEN NOT EXISTS (SELECT 1 FROM ccm.warmup_stages WHERE stage = l.warmup_stage + 1) THEN 'max_stage'
    ELSE NULL END;
  IF reason IS NULL THEN
    UPDATE ccm.org_limits SET warmup_stage = warmup_stage + 1, warmup_held = false, warmup_reason = NULL, warmup_reviewed_at = now()
     WHERE org_id = _org;
    PERFORM ccm.log(_org, NULL, 'system', 'warmup.advanced', 'org', _org, jsonb_build_object('stage', l.warmup_stage + 1), NULL);
  ELSE
    UPDATE ccm.org_limits SET warmup_held = reason NOT IN ('volume_below_60_percent','max_stage'), warmup_reason = reason,
           warmup_reviewed_at = now() WHERE org_id = _org;
  END IF;
  RETURN jsonb_build_object('stage', l.warmup_stage, 'reason', reason, 'sample', q.n);
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ccm FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.current_org(), ccm.email_hash(text, text), ccm.status_rank(text) TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.login_begin(bytea, text, text, text), ccm.login_take(bytea),
  ccm.login_complete(text, text, text, text, text, bytea, interval, inet), ccm.session_resolve(bytea),
  ccm.session_switch(bytea, text), ccm.session_end(bytea), ccm.my_memberships(uuid), ccm.set_my_locale(uuid, text),
  ccm.org_members(text), ccm.effective_limits(text), ccm.usage_since(text, timestamptz), ccm.resolve_recipients(text, uuid),
  ccm.enqueue_message(text, uuid, uuid, uuid, int, int, text, bytea, inet), ccm.cancel_message(text, uuid, uuid),
  ccm.ingest_event(text, text, text, timestamptz, text[], boolean, text), ccm.log(text, uuid, text, text, text, text, jsonb, inet)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.claim_jobs(int, interval), ccm.job_result(uuid, text, text, text, timestamptz),
  ccm.warmup_review(text), ccm.resolve_recipients(text, uuid), ccm.log(text, uuid, text, text, text, text, jsonb, inet)
  TO ccm_worker;
RESET ROLE;
