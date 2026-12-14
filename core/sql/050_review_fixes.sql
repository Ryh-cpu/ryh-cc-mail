-- RyhCC Mail – Korrekturen nach der Sicherheitsprüfung (Dezember 2026). Nur additiv: neue Spalten/Trigger/CHECKs und
-- CREATE OR REPLACE bestehender Funktionen (jeweils die zuletzt gültige Fassung aus 002/010/020/030/040, ergänzt).
-- Wiederholbar (IF NOT EXISTS / DROP ... IF EXISTS / OR REPLACE).
--
--  1  Einwilligung gehört zur Adresse, nicht zum Datensatz: Adresswechsel widerruft (method 'address_changed'),
--     macht offene DOI-Token ungültig und sperrt wartende Bestätigungsmails.
--  2  Endgültiges Löschen gesendeter Nachrichten: frühestens 7 Tage nach dem letzten Versand ('too_recent'); danach bleibt
--     eine inhaltsleere Hülle (mailbox_folder 'deleted') mit Jobs, Empfängern (pseudonymisiert, Hash gesichert) und
--     Zustellereignissen. So wirken Sperrliste bei späten Beschwerden, Notbremse, Aufwärmprüfung und Stundenlimit weiter.
--  3  Systemmails (DOI) zählen gegen Tages-/Monats-/Stundenlimit (Reservierung bei Vergabe); Bounces/Beschwerden zu
--     Systemmails sperren die Adresse und zählen für die Notbremse.
--  4  Abmeldung ist nur per erneutem Double-Opt-in umkehrbar (Sperre entfernen, manuelle Einwilligung).
--  5  Statistik: Tagesreihe mit einer Gruppierung statt Unterabfragen je Tag.
--  6  Leere Zielgruppe ist ein Blocker ('audience_required'), nie „alle Kontakte“.
--  7  Geplante reguläre Nachrichten werden vor dem Versand erneut geprüft ('revalidation_failed').
--  8  Wiederholungen nach Pause/Storno einer Kampagne: nur abgelaufene Leases laufen weiter; Storno bricht auch
--     wartende Wiederholungen ab.
-- 10  Mitglieder-Kontingent bei Reaktivierung.
-- 11  „Kontakt vergessen“ bricht noch nicht vergebene Jobs an die Adresse ab und gibt die Reservierung frei.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Schema-Ergänzungen
-- =====================================================================================================
ALTER TABLE ccm.consents DROP CONSTRAINT IF EXISTS consents_method_check;
ALTER TABLE ccm.consents ADD CONSTRAINT consents_method_check
  CHECK (method IN ('double_opt_in','form','imported_evidence','unsubscribe','manual_withdrawal','address_changed'));

-- Hülle einer endgültig gelöschten, versandten Nachricht
ALTER TABLE ccm.messages DROP CONSTRAINT IF EXISTS messages_mailbox_folder_check;
ALTER TABLE ccm.messages ADD CONSTRAINT messages_mailbox_folder_check CHECK (mailbox_folder IN ('main','trash','deleted'));

-- Sperr-Hash (ccm.email_hash) eines Empfängers, gesichert bevor die Adresse pseudonymisiert wird
ALTER TABLE ccm.message_recipients ADD COLUMN IF NOT EXISTS email_hash bytea;

-- Zustellstatus einer Systemmail aus dem Webhook (für Notbremse und Anzeige)
ALTER TABLE ccm.system_mails ADD COLUMN IF NOT EXISTS delivery_status text
  CHECK (delivery_status IN ('sent','delayed','delivered','bounced','complained','failed','suppressed'));
CREATE INDEX IF NOT EXISTS system_mails_provider ON ccm.system_mails(provider_email_id) WHERE provider_email_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS system_mails_sent ON ccm.system_mails(org_id, sent_at) WHERE sent_at IS NOT NULL;

-- =====================================================================================================
-- Hilfen
-- =====================================================================================================
-- Reservierung einer Systemmail freigeben (idempotent)
CREATE OR REPLACE FUNCTION ccm.system_mail_release(_mail uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id)
  SELECT u.org_id, 'email_released', -u.quantity, u.job_id FROM ccm.usage_ledger u
   WHERE u.job_id = _mail AND u.kind = 'email_reserved'
  ON CONFLICT DO NOTHING $f$;

-- Versand des letzten Jobs einer Nachricht liegt weniger als 7 Tage zurück (Webhooks und Beschwerden kommen verzögert)
CREATE OR REPLACE FUNCTION ccm.mailbox_msg_too_recent(_mid uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((SELECT max(coalesce(j.sent_at, j.first_attempt_at)) FROM ccm.send_jobs j WHERE j.message_id = _mid)
                  > now() - interval '7 days', false) $f$;

-- =====================================================================================================
-- 1  Adresswechsel eines Kontakts: Einwilligung widerrufen, DOI-Token ungültig, wartende Bestätigungsmails sperren
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.contacts_email_changed() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE st text; m record; n_tok int; n_mail int := 0;
BEGIN
  IF NEW.email_norm IS NOT DISTINCT FROM OLD.email_norm THEN RETURN NULL; END IF;
  SELECT k.status INTO st FROM ccm.consents k
   WHERE k.org_id = NEW.org_id AND k.contact_id = NEW.contact_id AND k.purpose = 'marketing'
   ORDER BY k.at DESC, k.consent_id DESC LIMIT 1;
  IF st IN ('granted','pending') THEN
    -- Die Einwilligung galt der alten Adresse; für die neue braucht es eine neue (z. B. Double-Opt-in).
    INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, evidence)
    VALUES (NEW.org_id, NEW.contact_id, 'marketing', 'withdrawn', clock_timestamp(), 'address_changed',
            jsonb_build_object('via', 'address_changed', 'previous_status', st));
  END IF;
  UPDATE ccm.consent_tokens SET expires_at = least(expires_at, now())
   WHERE contact_id = NEW.contact_id AND used_at IS NULL AND expires_at > now();
  GET DIAGNOSTICS n_tok = ROW_COUNT;
  FOR m IN UPDATE ccm.system_mails s SET status = 'blocked', locked_until = NULL, last_error = 'address_changed'
            WHERE s.org_id = NEW.org_id AND s.status = 'queued' AND s.payload->>'contact_id' = NEW.contact_id::text
            RETURNING s.mail_id LOOP
    n_mail := n_mail + 1;
    PERFORM ccm.system_mail_release(m.mail_id);
  END LOOP;
  PERFORM ccm.log(NEW.org_id, NULL, 'system', 'contact.address_changed', 'contact', NEW.contact_id::text,
                  jsonb_build_object('consent_withdrawn', coalesce(st IN ('granted','pending'), false),
                                     'tokens_invalidated', n_tok, 'system_mails_blocked', n_mail), NULL);
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS contacts_email_changed ON ccm.contacts;
CREATE TRIGGER contacts_email_changed AFTER UPDATE OF email_norm ON ccm.contacts
  FOR EACH ROW WHEN (OLD.email_norm IS DISTINCT FROM NEW.email_norm) EXECUTE FUNCTION ccm.contacts_email_changed();

-- =====================================================================================================
-- 4  Manuelle Einwilligung (form/imported_evidence) hebt keine Abmeldung auf; Zeitpunkt nie in der Zukunft
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.consents_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE em text; last_doi timestamptz;
BEGIN
  IF NEW.status = 'granted' AND NEW.method IN ('form','imported_evidence') THEN
    NEW.at := least(NEW.at, now());
    SELECT c.email_norm INTO em FROM ccm.contacts c WHERE c.contact_id = NEW.contact_id;
    SELECT max(k.at) INTO last_doi FROM ccm.consents k
     WHERE k.contact_id = NEW.contact_id AND k.purpose = NEW.purpose AND k.status = 'granted' AND k.method = 'double_opt_in';
    IF EXISTS (SELECT 1 FROM ccm.consents k
                WHERE k.contact_id = NEW.contact_id AND k.purpose = NEW.purpose AND k.status = 'withdrawn'
                  AND k.method = 'unsubscribe' AND k.at > coalesce(last_doi, '-infinity'::timestamptz))
       OR EXISTS (SELECT 1 FROM ccm.suppressions s
                   WHERE s.org_id = NEW.org_id AND s.email_hash = ccm.email_hash(NEW.org_id, em) AND s.reason = 'unsubscribed') THEN
      PERFORM ccm.fail('requires_double_opt_in');
    END IF;
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS consents_guard ON ccm.consents;
CREATE TRIGGER consents_guard BEFORE INSERT ON ccm.consents FOR EACH ROW EXECUTE FUNCTION ccm.consents_guard();

-- Sperre 'unsubscribed' darf die API nur entfernen, wenn danach ein Double-Opt-in bestätigt wurde
DROP POLICY IF EXISTS app_delete_rules ON ccm.suppressions;
CREATE POLICY app_delete_rules ON ccm.suppressions AS RESTRICTIVE FOR DELETE TO ccm_app
  USING (reason = 'manual'
         OR (reason = 'unsubscribed' AND EXISTS (
               SELECT 1 FROM ccm.contacts c JOIN ccm.consents k ON k.contact_id = c.contact_id
                WHERE ccm.email_hash(c.org_id, c.email_norm) = suppressions.email_hash AND k.purpose = 'marketing'
                  AND k.status = 'granted' AND k.method = 'double_opt_in' AND k.at > suppressions.at)));

-- Double-Opt-in bestätigen: wie 020, zusätzlich Abmeldesperren (reason 'unsubscribed') dieser Adresse aufheben –
-- die Person hat den Empfang eben ausdrücklich bestätigt. Beschwerden/Bounces/manuelle Sperren bleiben.
CREATE OR REPLACE FUNCTION ccm.doi_confirm(_org text, _token_hash bytea, _ip inet) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE t ccm.consent_tokens; cid uuid; em text; n_sup int;
BEGIN
  SELECT * INTO t FROM ccm.consent_tokens WHERE org_id = _org AND token_hash = _token_hash FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF t.used_at IS NOT NULL THEN RETURN 'used'; END IF;
  IF t.expires_at < now() THEN RETURN 'expired'; END IF;
  UPDATE ccm.consent_tokens SET used_at = now() WHERE token_hash = _token_hash;
  INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, ip_prefix, evidence)
  VALUES (_org, t.contact_id, t.purpose, 'granted', clock_timestamp(), 'double_opt_in', t.text_version, _ip,
          jsonb_build_object('request_consent_id', t.request_consent_id, 'mail_id', t.mail_id, 'requested_at', t.created_at,
                             'requested_by', t.created_by, 'via', 'confirmation_page'))
  RETURNING consent_id INTO cid;
  SELECT c.email_norm INTO em FROM ccm.contacts c WHERE c.contact_id = t.contact_id;
  DELETE FROM ccm.suppressions s WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, em) AND s.reason = 'unsubscribed';
  GET DIAGNOSTICS n_sup = ROW_COUNT;
  PERFORM ccm.log(_org, NULL, 'recipient', 'consent.doi_confirmed', 'contact', t.contact_id::text,
                  jsonb_build_object('consent_id', cid, 'text_version', t.text_version, 'unsubscribe_lifted', n_sup), _ip);
  RETURN 'confirmed';
END $f$;

-- =====================================================================================================
-- 6  Zielgruppe: leere Auswahl = niemand (wie ccm.audience_matching). Sonst unverändert gegenüber 020.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.marketing_audience(_org text, _group_ids uuid[], _tags text[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email, c.email_norm, c.first_name, c.last_name, c.salutation, c.locale
    FROM ccm.contacts c
   WHERE ccm.org_guard(_org) AND c.org_id = _org
     AND (EXISTS (SELECT 1 FROM ccm.contact_group_members gm
                   WHERE gm.org_id = _org AND gm.contact_id = c.contact_id AND gm.group_id = ANY (coalesce(_group_ids, '{}'::uuid[])))
          OR c.tags && coalesce(_tags, '{}'::text[]))
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, k.consent_id DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm, c.created_at, c.contact_id $f$;

CREATE OR REPLACE FUNCTION ccm.campaign_blockers(o ccm.orgs, l ccm.org_limits, c ccm.campaigns, _role text, _n int, _today boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE b jsonb := '[]'::jsonb; lim record; kind text;
BEGIN
  IF _role IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = _role AND p.permission = 'campaigns.send') THEN
    b := b || '[{"code":"permission_missing"}]'::jsonb;
  END IF;
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN b := b || '[{"code":"org_paused"}]'::jsonb; END IF;
  IF o.sending_mode = 'locked' THEN b := b || '[{"code":"sending_locked"}]'::jsonb; END IF;
  IF NOT o.marketing_enabled THEN b := b || '[{"code":"marketing_locked"}]'::jsonb; END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities s
                  WHERE s.org_id = o.org_id AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
                    AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default))) THEN
    b := b || '[{"code":"sender_missing"}]'::jsonb;
  END IF;
  IF coalesce(btrim(o.legal_name), '') = '' OR coalesce(btrim(o.legal_address), '') = '' THEN
    b := b || '[{"code":"legal_info_missing"}]'::jsonb;
  END IF;
  -- Ohne Gruppe und ohne Tag gibt es keine Zielgruppe (keine Option „alle Kontakte“)
  IF coalesce(cardinality(c.audience_group_ids), 0) = 0 AND coalesce(cardinality(c.audience_tags), 0) = 0 THEN
    b := b || '[{"code":"audience_required"}]'::jsonb;
  END IF;
  IF btrim(c.subject) = '' THEN b := b || '[{"code":"subject_required"}]'::jsonb; END IF;
  IF btrim(regexp_replace(c.body_html, '<[^>]*>', '', 'g')) = '' THEN b := b || '[{"code":"body_required"}]'::jsonb; END IF;
  IF coalesce(_n, 0) = 0 THEN
    b := b || '[{"code":"no_recipients"}]'::jsonb;
  ELSE
    SELECT * INTO lim FROM ccm.effective_limits(o.org_id);
    kind := CASE WHEN l.warmup_stage < 10 THEN 'warmup' ELSE 'daily' END;
    IF _n > lim.daily_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', kind, 'exceeds_daily_cap', true,
                 'required', _n, 'daily_cap', lim.daily_cap));
    ELSIF _today AND lim.used_today + _n > lim.daily_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', kind, 'exceeds_daily_cap', false,
                 'required', _n, 'daily_cap', lim.daily_cap, 'remaining', greatest(lim.daily_cap - lim.used_today, 0),
                 'resets_at', lim.resets_at));
    ELSIF lim.used_month + _n > lim.monthly_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', 'monthly', 'required', _n,
                 'remaining', greatest(lim.monthly_cap - lim.used_month, 0)));
    END IF;
  END IF;
  RETURN b;
END $f$;

-- =====================================================================================================
-- 7  Geplante reguläre Nachrichten unmittelbar vor dem Versand erneut prüfen (Worker, build_payload).
-- -> NULL (in Ordnung) oder Grund. Nur Jobs mit not_before; Kampagnen prüft w_campaigns selbst.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.job_revalidate(_job uuid) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE j ccm.send_jobs; m ccm.messages; o ccm.orgs; l ccm.org_limits; _role text; perms text[];
BEGIN
  SELECT * INTO j FROM ccm.send_jobs WHERE job_id = _job;
  IF NOT FOUND OR j.kind = 'campaign' OR j.not_before IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO m FROM ccm.messages WHERE message_id = j.message_id;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = j.org_id;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = j.org_id;
  SELECT mm.role INTO _role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE mm.org_id = j.org_id AND mm.user_id = m.queued_by AND mm.status = 'active' AND u.status = 'active';
  IF _role IS NULL THEN RETURN 'member_inactive'; END IF;
  perms := ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = _role);
  IF NOT 'messages.send' = ANY (perms) OR (m.mode = 'individual' AND NOT 'messages.send_individual' = ANY (perms)) THEN
    RETURN 'permission_missing';
  END IF;
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN RETURN 'org_paused'; END IF;
  IF o.sending_mode = 'locked' THEN RETURN 'sending_locked'; END IF;
  IF o.sending_mode = 'internal_only' AND EXISTS (
       SELECT 1 FROM ccm.message_recipients mr
        WHERE mr.job_id = _job AND mr.status NOT IN ('suppressed','cancelled')
          AND NOT EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = j.org_id AND t.email_norm = mr.email_norm)) THEN
    RETURN 'recipient_not_allowed_in_test_mode';
  END IF;
  RETURN NULL;
END $f$;

-- =====================================================================================================
-- 8 (+3)  Vergabe: Kampagnenjobs nur bei laufender Kampagne; Ausnahme Testversand und abgelaufene Leases (bereits beim
-- Provider, gleicher Idempotency-Key). Wartende Wiederholungen (queued, attempts > 0) warten bei Pause wie alle.
-- Stundenlimit zählt Systemmails mit.
-- =====================================================================================================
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
     WHERE ((s.status = 'queued' AND s.next_attempt_at <= now() AND (s.not_before IS NULL OR s.not_before <= now()))
         OR (s.status = 'sending' AND s.locked_until < now()))
       AND o.sending_mode <> 'locked' AND o.status IN ('active','onboarding') AND l.paused_reason IS NULL
       AND (s.kind <> 'campaign' OR (o.marketing_enabled AND (s.is_test OR s.status = 'sending' OR EXISTS (
              SELECT 1 FROM ccm.campaigns c WHERE c.campaign_id = s.campaign_id AND c.status = 'sending'))))
       AND (w.hourly_cap IS NULL OR
            (SELECT count(*) FROM ccm.send_jobs x WHERE x.org_id = s.org_id AND x.sent_at > now() - interval '1 hour')
          + (SELECT count(*) FROM ccm.system_mails y WHERE y.org_id = s.org_id AND y.sent_at > now() - interval '1 hour') < w.hourly_cap)
     ORDER BY (s.kind = 'campaign'), s.next_attempt_at
     LIMIT _limit
     FOR UPDATE OF s SKIP LOCKED)
  UPDATE ccm.send_jobs s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
         first_attempt_at = coalesce(s.first_attempt_at, now())
    FROM cand WHERE s.job_id = cand.job_id
  RETURNING s.job_id, s.org_id, s.message_id, s.kind, s.recipient_norm, s.provider_key, s.attempts;
END $f$;

-- Storno: auch wartende Wiederholungen (queued, attempts > 0) abbrechen; nur gerade vergebene Jobs (sending) laufen zu Ende.
CREATE OR REPLACE FUNCTION ccm.cancel_campaign(_org text, _user uuid, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; n int := 0; j record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF c.status NOT IN ('scheduled','sending','paused') THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status)); END IF;
  FOR j IN UPDATE ccm.send_jobs SET status = 'cancelled', locked_until = NULL
            WHERE org_id = _org AND campaign_id = _campaign AND NOT is_test AND status = 'queued' RETURNING job_id LOOP
    n := n + 1;
    UPDATE ccm.message_recipients SET status = 'cancelled', updated_at = now() WHERE job_id = j.job_id AND status IN ('queued','sending');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id)
    SELECT _org, 'email_released', -quantity, job_id FROM ccm.usage_ledger
     WHERE job_id = j.job_id AND kind = 'email_reserved' ON CONFLICT DO NOTHING;
  END LOOP;
  UPDATE ccm.campaigns SET status = 'cancelled', finished_at = now(), updated_at = now() WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.cancelled', 'campaign', _campaign::text, jsonb_build_object('jobs', n), NULL);
  RETURN jsonb_build_object('status', 'cancelled', 'cancelled_jobs', n);
END $f$;

-- =====================================================================================================
-- 3  Systemmails: Vergabe nur im Rahmen von Tages-, Monats- und Stundenlimit; Reservierung bei Vergabe,
--    Freigabe bei Fehlschlag/Sperre, Abschluss wie bei Versandjobs.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.claim_system_mails(_limit int, _lease interval)
RETURNS TABLE(mail_id uuid, org_id text, kind text, attempts int)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
#variable_conflict use_column
DECLARE r record; lim record; reserved boolean; hour_used bigint; n int := 0; a int;
BEGIN
  FOR r IN UPDATE ccm.system_mails s SET status = 'failed', locked_until = NULL, last_error = 'lease_expired_after_idempotency_window'
            WHERE s.status = 'sending' AND s.locked_until < now() AND s.first_attempt_at < now() - interval '23 hours'
            RETURNING s.mail_id AS mid LOOP
    PERFORM ccm.system_mail_release(r.mid);
  END LOOP;
  FOR r IN
    SELECT s.mail_id AS mid, s.org_id AS oid, s.kind AS k, s.status AS st FROM ccm.system_mails s
      JOIN ccm.orgs o ON o.org_id = s.org_id
      JOIN ccm.org_limits l ON l.org_id = s.org_id
     WHERE ((s.status = 'queued' AND s.next_attempt_at <= now()) OR (s.status = 'sending' AND s.locked_until < now()))
       AND o.status IN ('active','onboarding') AND l.paused_reason IS NULL
     ORDER BY s.next_attempt_at
     LIMIT greatest(coalesce(_limit, 10), 1) * 5
     FOR UPDATE OF s SKIP LOCKED
  LOOP
    EXIT WHEN n >= _limit;
    reserved := EXISTS (SELECT 1 FROM ccm.usage_ledger u WHERE u.job_id = r.mid AND u.kind = 'email_reserved');
    SELECT * INTO lim FROM ccm.effective_limits(r.oid);
    IF NOT reserved AND (lim.used_today + 1 > lim.daily_cap OR lim.used_month + 1 > lim.monthly_cap) THEN
      CONTINUE;                    -- Tages-/Monatslimit erreicht: bleibt in der Warteschlange
    END IF;
    IF lim.hourly_cap IS NOT NULL AND r.st = 'queued' THEN
      hour_used := (SELECT count(*) FROM ccm.send_jobs x WHERE x.org_id = r.oid AND x.sent_at > now() - interval '1 hour')
                 + (SELECT count(*) FROM ccm.system_mails y WHERE y.org_id = r.oid
                       AND (y.sent_at > now() - interval '1 hour' OR y.status = 'sending'));
      IF hour_used >= lim.hourly_cap THEN CONTINUE; END IF;
    END IF;
    UPDATE ccm.system_mails s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
           first_attempt_at = coalesce(s.first_attempt_at, now())
     WHERE s.mail_id = r.mid RETURNING s.attempts INTO a;
    IF NOT reserved THEN
      INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (r.oid, 'email_reserved', 1, r.mid) ON CONFLICT DO NOTHING;
    END IF;
    mail_id := r.mid; org_id := r.oid; kind := r.k; attempts := a;
    RETURN NEXT;
    n := n + 1;
  END LOOP;
END $f$;

CREATE OR REPLACE FUNCTION ccm.system_mail_result(_mail uuid, _outcome text, _provider_id text, _error text, _retry_at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.system_mails;
BEGIN
  SELECT * INTO s FROM ccm.system_mails WHERE mail_id = _mail FOR UPDATE;
  IF NOT FOUND OR s.status <> 'sending' THEN RETURN; END IF;
  IF _outcome = 'sent' THEN
    UPDATE ccm.system_mails SET status = 'sent', provider_email_id = left(_provider_id, 100), sent_at = now(), locked_until = NULL,
           last_error = NULL WHERE mail_id = _mail;
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (s.org_id, 'email_reserved', 1, _mail), (s.org_id, 'email_sent', 1, _mail)
    ON CONFLICT DO NOTHING;
  ELSIF _outcome = 'retry' AND s.first_attempt_at > now() - interval '23 hours' AND s.attempts < 6 THEN
    UPDATE ccm.system_mails SET status = 'queued', next_attempt_at = coalesce(_retry_at, now() + interval '5 minutes'),
           locked_until = NULL, last_error = left(_error, 300) WHERE mail_id = _mail;
  ELSE
    UPDATE ccm.system_mails SET status = CASE WHEN _outcome = 'blocked' THEN 'blocked' ELSE 'failed' END, locked_until = NULL,
           last_error = left(_error, 300) WHERE mail_id = _mail;
    PERFORM ccm.system_mail_release(_mail);
    -- Nicht versandte Bestätigungsanfrage: Token sofort ungültig
    UPDATE ccm.consent_tokens SET expires_at = least(expires_at, now()) WHERE mail_id = _mail AND used_at IS NULL;
  END IF;
END $f$;

-- Webhook: wie 002, zusätzlich
--   * Systemmails (system_mails.provider_email_id): Status, Sperrliste, Notbremse
--   * Empfänger mit gesichertem Hash (pseudonymisierte Hülle, siehe 2): Zuordnung und Sperre über email_hash
CREATE OR REPLACE FUNCTION ccm.ingest_event(_event_id text, _type text, _email_id text, _occurred timestamptz,
                                            _recipients text[], _hard_bounce boolean, _detail text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.send_jobs; sm ccm.system_mails; org text; st text; rch bytea[];
        rc text[] := ARRAY(SELECT lower(btrim(x)) FROM unnest(coalesce(_recipients, '{}')) x);
        q record; e bytea; sup boolean;
BEGIN
  SELECT * INTO s FROM ccm.send_jobs WHERE provider_email_id = _email_id;
  IF s.job_id IS NULL AND _email_id IS NOT NULL THEN
    SELECT * INTO sm FROM ccm.system_mails WHERE provider_email_id = _email_id ORDER BY created_at DESC LIMIT 1;
  END IF;
  org := coalesce(s.org_id, sm.org_id);
  INSERT INTO ccm.delivery_events(event_id, org_id, provider_email_id, type, occurred_at, recipients, detail)
  VALUES (_event_id, org, _email_id, _type, _occurred, rc, left(_detail, 300))
  ON CONFLICT (event_id) DO NOTHING;
  IF NOT FOUND THEN RETURN false; END IF;
  IF org IS NULL THEN RETURN true; END IF;   -- unbekannte Mail (z. B. anderer Dienst im Team): nur protokolliert

  st := CASE _type WHEN 'email.delivered' THEN 'delivered' WHEN 'email.delivery_delayed' THEN 'delayed'
                   WHEN 'email.bounced' THEN 'bounced' WHEN 'email.complained' THEN 'complained'
                   WHEN 'email.failed' THEN 'failed' WHEN 'email.suppressed' THEN 'suppressed' WHEN 'email.sent' THEN 'sent' END;
  IF st IS NULL THEN RETURN true; END IF;
  sup := st IN ('complained','suppressed') OR (st = 'bounced' AND coalesce(_hard_bounce, true));

  IF s.job_id IS NOT NULL THEN
    rch := ARRAY(SELECT ccm.email_hash(org, x) FROM unnest(rc) x);
    UPDATE ccm.message_recipients mr SET status = st, detail = left(_detail, 300), updated_at = now()
     WHERE mr.job_id = s.job_id
       AND (s.kind = 'individual' OR cardinality(rc) = 0 OR mr.email_norm = ANY (rc) OR mr.email_hash = ANY (rch))
       AND mr.status NOT IN ('suppressed','cancelled')
       AND (ccm.status_rank(st) > ccm.status_rank(mr.status) OR st = 'suppressed');
    -- Sperrliste: harte Bounces, Beschwerden, vom Provider unterdrückte Adressen
    IF sup THEN
      FOR e IN SELECT coalesce(mr.email_hash, ccm.email_hash(org, mr.email_norm)) FROM ccm.message_recipients mr
                WHERE mr.job_id = s.job_id
                  AND (s.kind = 'individual' OR cardinality(rc) = 0 OR mr.email_norm = ANY (rc) OR mr.email_hash = ANY (rch)) LOOP
        INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
        VALUES (org, e, CASE st WHEN 'complained' THEN 'complaint' ELSE 'hard_bounce' END, 'all', _event_id)
        ON CONFLICT DO NOTHING;
      END LOOP;
    END IF;
  ELSE
    UPDATE ccm.system_mails SET delivery_status = st
     WHERE mail_id = sm.mail_id
       AND (delivery_status IS NULL OR ccm.status_rank(st) > ccm.status_rank(delivery_status) OR st = 'suppressed');
    IF sup AND lower(btrim(sm.to_email)) NOT LIKE '%@invalid' THEN
      INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
      VALUES (org, ccm.email_hash(org, lower(btrim(sm.to_email))), CASE st WHEN 'complained' THEN 'complaint' ELSE 'hard_bounce' END,
              'all', _event_id)
      ON CONFLICT DO NOTHING;
    END IF;
  END IF;

  -- Notbremse: 7 Tage, ab 50 Mails (Versandjobs und Systemmails): Bounces >= 4 % oder Beschwerden >= 0,08 % (Resend-Grenzen)
  IF st IN ('bounced','complained') THEN
    SELECT count(*) AS n, count(*) FILTER (WHERE z.x = 'bounced') AS b, count(*) FILTER (WHERE z.x = 'complained') AS c
      INTO q FROM (
        SELECT mr.status AS x FROM ccm.message_recipients mr JOIN ccm.send_jobs j USING (job_id)
         WHERE j.org_id = org AND j.sent_at > now() - interval '7 days'
        UNION ALL
        SELECT coalesce(y.delivery_status, 'sent') FROM ccm.system_mails y WHERE y.org_id = org AND y.sent_at > now() - interval '7 days') z;
    IF q.n >= 50 AND (q.b::numeric / q.n >= 0.04 OR q.c::numeric / q.n >= 0.0008) THEN
      UPDATE ccm.org_limits SET paused_reason = CASE WHEN q.b::numeric / q.n >= 0.04 THEN 'bounce_rate' ELSE 'complaint_rate' END,
             paused_at = now(), warmup_held = true
       WHERE org_id = org AND paused_reason IS NULL;
      IF FOUND THEN
        PERFORM ccm.log(org, NULL, 'system', 'org.auto_paused', 'org', org,
                        jsonb_build_object('sample', q.n, 'bounced', q.b, 'complained', q.c), NULL);
      END IF;
    END IF;
  END IF;
  RETURN true;
END $f$;

-- =====================================================================================================
-- 2  Endgültig löschen: gesendete Nachrichten werden zur Hülle (Entscheidung siehe docs/ENTSCHEIDUNGEN.md, Postfach).
--    Nachrichten ohne Versandjobs (Entwürfe) werden wie bisher ganz gelöscht.
--    Hülle: Betreff/Text/Adresslisten leer, mailbox_folder 'deleted' (API: 404). Jobs, Empfänger und Zustellereignisse bleiben
--    für Sperrliste, Notbremse, Aufwärmprüfung und Stundenlimit; Adressen werden wie bei „Kontakt vergessen“ pseudonymisiert,
--    der Sperr-Hash bleibt in message_recipients.email_hash. Verbrauch (usage_ledger) bleibt ohnehin.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mailbox_drop_message(_org text, _mid uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE atts uuid[];
BEGIN
  PERFORM 1 FROM ccm.messages WHERE message_id = _mid AND org_id = _org AND mailbox_folder = 'trash'
     AND state IN ('draft','sent','partially_failed','failed','cancelled') FOR UPDATE;
  IF NOT FOUND THEN RETURN false; END IF;
  IF ccm.mailbox_msg_too_recent(_mid) THEN RETURN false; END IF;     -- Aufrufer prüfen vorher ('too_recent')
  atts := ARRAY(SELECT attachment_id FROM ccm.message_attachments WHERE message_id = _mid);
  DELETE FROM ccm.message_attachments WHERE message_id = _mid;
  IF EXISTS (SELECT 1 FROM ccm.send_jobs WHERE message_id = _mid) THEN
    UPDATE ccm.message_recipients mr
       SET email_hash = coalesce(mr.email_hash, ccm.email_hash(_org, mr.email_norm)),
           email = 'deleted@invalid', name = NULL, contact_id = NULL,
           email_norm = 'deleted-' || left(encode(coalesce(mr.email_hash, ccm.email_hash(_org, mr.email_norm)), 'hex'), 16) || '@invalid',
           detail = CASE WHEN mr.detail ~ '^[a-z_:]{1,60}$' THEN mr.detail END
     WHERE mr.message_id = _mid AND mr.org_id = _org AND mr.email_norm !~ '^deleted-[0-9a-f]{16}@invalid$';
    UPDATE ccm.send_jobs j
       SET contact_id = NULL,
           recipient_norm = CASE WHEN j.recipient_norm IS NULL OR j.recipient_norm ~ '^deleted-[0-9a-f]{16}@invalid$' THEN j.recipient_norm
                                 ELSE 'deleted-' || left(encode(ccm.email_hash(_org, j.recipient_norm), 'hex'), 16) || '@invalid' END,
           last_error = CASE WHEN j.last_error ~ '^[a-z_:]{1,60}$' THEN j.last_error END
     WHERE j.message_id = _mid AND j.org_id = _org;
    UPDATE ccm.delivery_events e
       SET recipients = ARRAY(SELECT 'deleted@invalid'::text FROM unnest(e.recipients) r), detail = NULL
      FROM ccm.send_jobs j
     WHERE j.message_id = _mid AND j.provider_email_id IS NOT NULL AND e.provider_email_id = j.provider_email_id;
    UPDATE ccm.messages
       SET subject = '', body_html = '', to_addrs = '[]', cc_addrs = '[]', bcc_addrs = '[]', recipient_contact_ids = '{}',
           recipient_tags = '{}', in_reply_to = NULL, references_hdr = NULL, conversation_id = NULL,
           mailbox_folder = 'deleted', trashed_at = NULL, updated_at = now()
     WHERE message_id = _mid AND org_id = _org;
  ELSE
    DELETE FROM ccm.messages WHERE message_id = _mid AND org_id = _org;
  END IF;
  DELETE FROM ccm.attachments a WHERE a.attachment_id = ANY (atts) AND a.org_id = _org AND a.direction = 'out'
     AND NOT EXISTS (SELECT 1 FROM ccm.message_attachments x WHERE x.attachment_id = a.attachment_id);
  RETURN true;
END $f$;

-- API: endgültig löschen. -> 'deleted' | 'not_in_trash' | 'in_use' | 'too_recent' (letzter Versand < 7 Tage)
CREATE OR REPLACE FUNCTION ccm.mailbox_delete(_org text, _user uuid, _kind text, _id uuid, _ip inet) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ok boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  -- Recht nochmals im Datenbankkern prüfen
  IF NOT EXISTS (SELECT 1 FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
                   JOIN ccm.role_permissions p ON p.role = mm.role AND p.permission = 'mailbox.delete'
                  WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active') THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  IF _kind NOT IN ('conversation','message') THEN PERFORM ccm.fail('invalid'); END IF;
  IF _kind = 'message' AND ccm.mailbox_msg_too_recent(_id)
     AND EXISTS (SELECT 1 FROM ccm.messages WHERE message_id = _id AND org_id = _org AND mailbox_folder = 'trash') THEN
    RETURN 'too_recent';
  END IF;
  BEGIN
    IF _kind = 'conversation' THEN ok := ccm.mailbox_drop_conversation(_org, _id);
    ELSE ok := ccm.mailbox_drop_message(_org, _id); END IF;
  EXCEPTION WHEN foreign_key_violation THEN
    RETURN 'in_use';
  END;
  IF NOT ok THEN RETURN 'not_in_trash'; END IF;
  PERFORM ccm.log(_org, _user, NULL, 'mailbox.deleted', _kind, _id::text, '{}'::jsonb, _ip);
  RETURN 'deleted';
END $f$;

-- Worker: wie 010; Nachrichten mit Versand in den letzten 7 Tagen bleiben bis dahin im Papierkorb.
CREATE OR REPLACE FUNCTION ccm.mailbox_purge_due(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record; n int := 0; ok boolean;
BEGIN
  FOR r IN
    SELECT * FROM (
      SELECT 'conversation'::text AS kind, c.org_id, c.conversation_id AS id, c.trashed_at FROM ccm.conversations c
       WHERE c.folder = 'trash' AND c.trashed_at < now() - interval '30 days'
      UNION ALL
      SELECT 'message', m.org_id, m.message_id, m.trashed_at FROM ccm.messages m
       WHERE m.mailbox_folder = 'trash' AND m.trashed_at < now() - interval '30 days'
         AND m.state IN ('draft','sent','partially_failed','failed','cancelled')
         AND NOT ccm.mailbox_msg_too_recent(m.message_id)) x
     ORDER BY x.trashed_at LIMIT least(greatest(coalesce(_limit, 100), 1), 500)
  LOOP
    BEGIN
      IF r.kind = 'conversation' THEN ok := ccm.mailbox_drop_conversation(r.org_id, r.id);
      ELSE ok := ccm.mailbox_drop_message(r.org_id, r.id); END IF;
      IF ok THEN
        n := n + 1;
        PERFORM ccm.log(r.org_id, NULL, 'system', 'mailbox.purged', r.kind, r.id::text, '{}'::jsonb, NULL);
      END IF;
    EXCEPTION WHEN foreign_key_violation THEN
      NULL;   -- ein anderer Strang verweist noch darauf: bleibt im Papierkorb
    END;
  END LOOP;
  RETURN n;
END $f$;

-- =====================================================================================================
-- 5  Statistik: Tagesreihe mit einer Gruppierung je Tag (vorher je Tag und Kennzahl eine Unterabfrage). Sonst wie 030.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.send_stats(_org text, _campaign uuid, _source text, _from timestamptz, _to timestamptz, _tz text,
                                          _series boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE t jsonb; s jsonb := '[]'::jsonb; u int := 0; since timestamptz; d0 date; d1 date; sent int; deliv int;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z WHERE z.name = _tz) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"tz":"invalid"}}');
  END IF;
  SELECT jsonb_build_object(
           'recipients', count(*), 'sent', count(*) FILTER (WHERE b.sent),
           'delivered', count(*) FILTER (WHERE b.status IN ('delivered','complained')),
           'delayed', count(*) FILTER (WHERE b.status = 'delayed'),
           'bounced', count(*) FILTER (WHERE b.status = 'bounced'),
           'complained', count(*) FILTER (WHERE b.status = 'complained'),
           'failed', count(*) FILTER (WHERE b.status IN ('failed','unknown') AND NOT b.suppressed),
           'suppressed', count(*) FILTER (WHERE b.suppressed),
           'pending', count(*) FILTER (WHERE b.status IN ('queued','sending')),
           'cancelled', count(*) FILTER (WHERE b.status = 'cancelled')),
         min(b.day), max(b.day)
    INTO t, d0, d1 FROM ccm.stats_base(_org, _campaign, _source, _from, _to, _tz) b;
  since := CASE WHEN _campaign IS NOT NULL THEN (SELECT c.started_at FROM ccm.campaigns c WHERE c.campaign_id = _campaign) ELSE _from END;
  IF since IS NOT NULL THEN
    SELECT count(*) INTO u FROM ccm.unsub_events(_org, _campaign, since, CASE WHEN _campaign IS NULL THEN _to END);
  END IF;
  sent := (t->>'sent')::int; deliv := (t->>'delivered')::int;
  t := t || jsonb_build_object('unsubscribes', u,
         'delivery_rate', CASE WHEN sent > 0 THEN round(deliv::numeric / sent, 4) END,
         'bounce_rate', CASE WHEN sent > 0 THEN round((t->>'bounced')::numeric / sent, 4) END,
         'complaint_rate', CASE WHEN sent > 0 THEN round((t->>'complained')::numeric / sent, 4) END);
  IF _series THEN
    IF _campaign IS NULL AND _from IS NOT NULL AND _to IS NOT NULL THEN
      d0 := (_from AT TIME ZONE _tz)::date; d1 := ((_to - interval '1 microsecond') AT TIME ZONE _tz)::date;
    ELSIF d0 IS NOT NULL THEN
      d1 := least(greatest(d1, (now() AT TIME ZONE _tz)::date), d0 + 92);
    END IF;
    IF d0 IS NOT NULL THEN
      d1 := least(d1, d0 + 366);
      WITH agg AS (
        SELECT b.day,
               count(*) FILTER (WHERE b.sent) AS sent,
               count(*) FILTER (WHERE b.sent AND NOT b.is_campaign) AS sent_messages,
               count(*) FILTER (WHERE b.sent AND b.is_campaign) AS sent_campaigns,
               count(*) FILTER (WHERE b.status IN ('delivered','complained')) AS delivered,
               count(*) FILTER (WHERE b.status = 'bounced') AS bounced,
               count(*) FILTER (WHERE b.status = 'complained') AS complained,
               count(*) FILTER (WHERE b.status IN ('failed','unknown') AND NOT b.suppressed) AS failed,
               count(*) FILTER (WHERE b.suppressed) AS suppressed
          FROM ccm.stats_base(_org, _campaign, _source, _from, _to, _tz) b
         WHERE b.day BETWEEN d0 AND d1
         GROUP BY b.day),
      ub AS (SELECT (e.at AT TIME ZONE _tz)::date AS day, count(*) AS n
               FROM ccm.unsub_events(_org, _campaign, coalesce(since, 'infinity'::timestamptz), CASE WHEN _campaign IS NULL THEN _to END) e
              GROUP BY 1)
      SELECT coalesce(jsonb_agg(jsonb_build_object(
               'date', g.day,
               'sent', coalesce(a.sent, 0), 'sent_messages', coalesce(a.sent_messages, 0),
               'sent_campaigns', coalesce(a.sent_campaigns, 0), 'delivered', coalesce(a.delivered, 0),
               'bounced', coalesce(a.bounced, 0), 'complained', coalesce(a.complained, 0), 'failed', coalesce(a.failed, 0),
               'suppressed', coalesce(a.suppressed, 0), 'unsubscribes', coalesce(ub.n, 0)) ORDER BY g.day), '[]'::jsonb)
        INTO s
        FROM (SELECT gs::date AS day FROM generate_series(d0::timestamp, d1::timestamp, interval '1 day') gs) g
        LEFT JOIN agg a ON a.day = g.day
        LEFT JOIN ub ON ub.day = g.day;
    END IF;
  END IF;
  RETURN jsonb_build_object('totals', t, 'series', CASE WHEN _series THEN s END);
END $f$;

-- =====================================================================================================
-- 10  Mitglied reaktivieren nur im Rahmen des Mitglieder-Kontingents. Sonst wie 040.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.member_change(_org text, _actor uuid, _user uuid, _role text, _status text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.memberships := ccm.member_guard(_org, _actor, _user, _role, _status, false); n int := 0; q jsonb;
BEGIN
  IF m.status <> 'active' AND coalesce(_status, m.status) = 'active' THEN
    PERFORM 1 FROM ccm.orgs WHERE org_id = _org FOR UPDATE;      -- Mitgliederzahl je Organisation serialisieren
    q := ccm.quota_check(_org, 'members', 1);
    IF NOT (q->>'allowed')::boolean THEN PERFORM ccm.fail('limit_reached', q); END IF;
  END IF;
  UPDATE ccm.memberships SET role = coalesce(_role, role), status = coalesce(_status, status) WHERE org_id = _org AND user_id = _user;
  IF coalesce(_status, m.status) = 'disabled' THEN
    DELETE FROM ccm.sessions WHERE org_id = _org AND user_id = _user;
    GET DIAGNOSTICS n = ROW_COUNT;
  END IF;
  RETURN jsonb_build_object('old_role', m.role, 'role', coalesce(_role, m.role), 'old_status', m.status,
                            'status', coalesce(_status, m.status), 'sessions_revoked', n);
END $f$;

-- =====================================================================================================
-- 11  Kontakt vergessen: wie 020, zusätzlich noch nicht vergebene Jobs an die Adresse abbrechen (Reservierung freigeben),
--     die Adresse aus noch nicht versandten Unterhaltungsmails nehmen und Reservierungen gesperrter Systemmails freigeben.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.forget_contact(_org text, _contact uuid, _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k ccm.contacts; addr text[]; res jsonb; n_mr int; n_sj int; n_ev int; n_in int; n_msg int; n_conv int; n_sys int := 0;
        n_cj int := 0; jr record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  -- alle Adressen dieses Kontakts in Versanddaten (auch frühere, über contact_id)
  addr := ARRAY(SELECT DISTINCT x FROM (
            SELECT k.email_norm AS x
            UNION SELECT mr.email_norm FROM ccm.message_recipients mr WHERE mr.org_id = _org AND mr.contact_id = _contact) a);

  -- Noch nicht vergebene Einzel-/Kampagnenjobs abbrechen (vergebene Jobs, status 'sending', laufen zu Ende)
  FOR jr IN UPDATE ccm.send_jobs x SET status = 'cancelled', locked_until = NULL, last_error = 'contact_forgotten'
             WHERE x.org_id = _org AND x.status = 'queued' AND x.kind IN ('individual','campaign')
               AND (x.recipient_norm = ANY (addr) OR x.contact_id = _contact)
             RETURNING x.job_id, x.message_id LOOP
    n_cj := n_cj + 1;
    UPDATE ccm.message_recipients SET status = 'cancelled', detail = 'contact_forgotten', updated_at = now()
     WHERE job_id = jr.job_id AND status IN ('queued','sending');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
    SELECT _org, 'email_released', -u.quantity, u.job_id, jr.message_id FROM ccm.usage_ledger u
     WHERE u.job_id = jr.job_id AND u.kind = 'email_reserved' ON CONFLICT DO NOTHING;
    IF jr.message_id IS NOT NULL THEN PERFORM ccm.refresh_message_state(jr.message_id); END IF;
  END LOOP;
  -- Unterhaltung (ein Job, mehrere Empfänger): Adresse aus der noch nicht versandten Mail nehmen
  UPDATE ccm.message_recipients mr SET status = 'cancelled', detail = 'contact_forgotten', updated_at = now()
    FROM ccm.send_jobs x
   WHERE x.job_id = mr.job_id AND x.status = 'queued' AND x.kind = 'conversation' AND mr.org_id = _org AND mr.status = 'queued'
     AND (mr.email_norm = ANY (addr) OR mr.contact_id = _contact);

  DELETE FROM ccm.contacts WHERE contact_id = _contact;

  UPDATE ccm.message_recipients mr
     SET email = 'deleted@invalid', name = NULL, contact_id = NULL,
         email_norm = 'deleted-' || left(encode(ccm.email_hash(_org, mr.email_norm), 'hex'), 16) || '@invalid'
   WHERE mr.org_id = _org AND (mr.email_norm = ANY (addr) OR mr.contact_id = _contact);
  GET DIAGNOSTICS n_mr = ROW_COUNT;
  UPDATE ccm.send_jobs j
     SET contact_id = NULL,
         recipient_norm = CASE WHEN j.recipient_norm IS NULL THEN NULL
                               ELSE 'deleted-' || left(encode(ccm.email_hash(_org, j.recipient_norm), 'hex'), 16) || '@invalid' END
   WHERE j.org_id = _org AND (j.recipient_norm = ANY (addr) OR j.contact_id = _contact);
  GET DIAGNOSTICS n_sj = ROW_COUNT;
  UPDATE ccm.delivery_events e
     SET recipients = ARRAY(SELECT CASE WHEN r = ANY (addr) THEN 'deleted@invalid' ELSE r END FROM unnest(e.recipients) r)
   WHERE e.org_id = _org AND e.recipients && addr;
  GET DIAGNOSTICS n_ev = ROW_COUNT;
  -- Adresslisten (jsonb [{email, name}]) in Entwürfen/Nachrichten und Eingängen
  UPDATE ccm.messages m SET
     to_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.to_addrs) a),
     cc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.cc_addrs) a),
     bcc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.bcc_addrs) a),
     recipient_contact_ids = array_remove(m.recipient_contact_ids, _contact)
   WHERE m.org_id = _org AND (_contact = ANY (m.recipient_contact_ids)
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(m.to_addrs || m.cc_addrs || m.bcc_addrs) a WHERE lower(btrim(a->>'email')) = ANY (addr)));
  GET DIAGNOSTICS n_msg = ROW_COUNT;
  UPDATE ccm.inbound_messages i SET
     from_email = CASE WHEN lower(i.from_email) = ANY (addr) THEN 'deleted@invalid' ELSE i.from_email END,
     from_name = CASE WHEN lower(i.from_email) = ANY (addr) THEN NULL ELSE i.from_name END,
     to_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid', 'name', NULL) ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(i.to_addrs) a),
     cc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid', 'name', NULL) ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(i.cc_addrs) a)
   WHERE i.org_id = _org AND (lower(i.from_email) = ANY (addr)
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(i.to_addrs || i.cc_addrs) a WHERE lower(btrim(a->>'email')) = ANY (addr)));
  GET DIAGNOSTICS n_in = ROW_COUNT;
  UPDATE ccm.conversations c SET
     participants = ARRAY(SELECT CASE WHEN p = ANY (addr) THEN 'deleted@invalid' ELSE p END FROM unnest(c.participants) p),
     last_from = CASE WHEN lower(c.last_from) = ANY (addr) THEN 'deleted@invalid' ELSE c.last_from END
   WHERE c.org_id = _org AND (c.participants && addr OR lower(c.last_from) = ANY (addr));
  GET DIAGNOSTICS n_conv = ROW_COUNT;
  FOR jr IN UPDATE ccm.system_mails s SET to_email = 'deleted@invalid',
                   status = CASE WHEN s.status IN ('queued','sending') THEN 'blocked' ELSE s.status END,
                   last_error = CASE WHEN s.status IN ('queued','sending') THEN 'contact_forgotten' ELSE s.last_error END
             WHERE s.org_id = _org AND lower(s.to_email) = ANY (addr)
             RETURNING s.mail_id, s.status LOOP
    n_sys := n_sys + 1;
    IF jr.status = 'blocked' THEN PERFORM ccm.system_mail_release(jr.mail_id); END IF;
  END LOOP;

  res := jsonb_build_object('message_recipients', n_mr, 'send_jobs', n_sj, 'delivery_events', n_ev, 'messages', n_msg,
                            'inbound_messages', n_in, 'conversations', n_conv, 'system_mails', n_sys, 'cancelled_jobs', n_cj);
  PERFORM ccm.log(_org, _user, NULL, 'contact.forgotten', 'contact', _contact::text, res, _ip);
  RETURN res;
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen (neue Funktionen sind sonst für PUBLIC ausführbar; ersetzte behalten ihre Rechte)
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.system_mail_release(uuid), ccm.mailbox_msg_too_recent(uuid), ccm.contacts_email_changed(),
  ccm.consents_guard(), ccm.job_revalidate(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.job_revalidate(uuid) TO ccm_worker;
RESET ROLE;
