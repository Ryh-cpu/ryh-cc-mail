-- Korrektur (gefunden durch Ende-zu-Ende-Tests): Systemmails aus Automationen und Veranstaltungen zählen seit 129 nicht
-- gegen per_user_hourly_sends, wurden aber trotzdem davon aufgehalten, wenn die verantwortliche Person ihr Stundenlimit mit
-- eigenen Mails ausgeschöpft hatte. Jetzt: keine Sperre durch das Personenlimit; eigene Grenzen (190) gelten weiter.
-- event_process_mailing ist die Fassung aus 190, ergänzt um die Verknüpfung vor dem Einreihen.
SET search_path = '';
SET ROLE ccm_owner;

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
   WHERE org_id = _org AND queued_by = _user AND queued_at > now() - interval '1 hour'
     AND automation_id IS NULL
     AND NOT EXISTS (SELECT 1 FROM ccm.event_mailings x WHERE x.message_id = messages.message_id);
  -- Systemmails (Automation, Veranstaltung) zählen nicht und werden vom ausgeschöpften Personenlimit auch nicht aufgehalten
  IF user_actions >= l.per_user_hourly_sends AND m.automation_id IS NULL
     AND NOT EXISTS (SELECT 1 FROM ccm.event_mailings x WHERE x.message_id = _message) THEN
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

CREATE OR REPLACE FUNCTION ccm.event_process_mailing(_mailing uuid, _subject text, _body_html text, _ics bytea, _ics_name text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE mg ccm.event_mailings; e ccm.events; i ccm.event_invitees; blk text; mid uuid; aid uuid; r jsonb;
        msg text; det text; code text; dj jsonb; retry_at timestamptz; fl jsonb;
BEGIN
  SELECT * INTO mg FROM ccm.event_mailings WHERE mailing_id = _mailing FOR UPDATE;
  IF NOT FOUND OR mg.status <> 'pending' OR mg.next_attempt_at > now() THEN RETURN 'noop'; END IF;
  SELECT * INTO e FROM ccm.events WHERE event_id = mg.event_id;
  SELECT * INTO i FROM ccm.event_invitees WHERE invitee_id = mg.invitee_id;
  blk := CASE
    WHEN mg.kind = 'invitation' AND e.status <> 'published' THEN 'event_' || e.status
    WHEN mg.kind = 'invitation' AND i.status <> 'invited' THEN 'responded'
    WHEN mg.kind = 'reminder' AND e.status <> 'published' THEN 'event_' || e.status
    WHEN mg.kind = 'reminder' AND NOT (i.status = 'accepted' OR (i.status = 'tentative' AND e.reminder_include_tentative)) THEN 'not_attending'
    WHEN mg.kind = 'cancellation' AND e.status <> 'cancelled' THEN 'event_' || e.status
    WHEN mg.kind <> 'cancellation' AND e.starts_at <= now() THEN 'event_started'
    WHEN NOT ccm.org_feature(mg.org_id, 'events') THEN 'feature_disabled'
    WHEN NOT ccm.event_has_perm(mg.org_id, mg.created_by, 'events.send') THEN 'forbidden'
    ELSE ccm.event_recipient_block(mg.org_id, i.contact_id) END;
  IF blk IS NOT NULL THEN
    UPDATE ccm.event_mailings SET status = 'skipped', last_error = blk, done_at = now() WHERE mailing_id = _mailing;
    RETURN 'skipped:' || blk;
  END IF;
  fl := ccm.flow_defer(mg.org_id, 'event');
  IF fl IS NOT NULL THEN
    UPDATE ccm.event_mailings SET next_attempt_at = (fl->>'retry_at')::timestamptz, last_error = 'flow_limit:event_hourly_sends'
     WHERE mailing_id = _mailing;
    RETURN 'deferred';
  END IF;
  BEGIN
    INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, declared_by, declared_at,
                             subject, body_html, recipient_contact_ids)
    VALUES (mg.org_id, mg.created_by, 'individual', 'regular', true, mg.created_by, now(), _subject, _body_html, ARRAY[i.contact_id])
    RETURNING message_id INTO mid;
    IF _ics IS NOT NULL THEN
      INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, scan_status, scan_detail,
                                  scanned_at, data)
      VALUES (mg.org_id, 'out', mg.created_by, coalesce(nullif(_ics_name, ''), 'event.ics'), 'text/calendar', octet_length(_ics),
              public.digest(_ics, 'sha256'), 'clean', 'generated:ics', now(), _ics)
      RETURNING attachment_id INTO aid;
      INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (mg.org_id, mid, aid, 0);
    END IF;
    -- vor enqueue_message verknüpfen: so erkennt enqueue_message die Systemmail (bei Fehler rollt der Block die Verknüpfung zurück)
    UPDATE ccm.event_mailings SET message_id = mid WHERE mailing_id = _mailing;
    r := ccm.enqueue_message(mg.org_id, mg.created_by, mid, md5(mg.org_id || ':' || mg.idem_key)::uuid, 1, 1, 'regular',
                             public.digest(mg.idem_key, 'sha256'), NULL);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    code := CASE WHEN msg LIKE 'ccm:%' THEN substr(msg, 5) ELSE 'internal' END;
    BEGIN dj := nullif(det, '')::jsonb; EXCEPTION WHEN OTHERS THEN dj := NULL; END;
    IF code = 'org_paused' THEN
      UPDATE ccm.event_mailings SET next_attempt_at = now() + interval '15 minutes', last_error = 'org_paused' WHERE mailing_id = _mailing;
      RETURN 'retry';
    END IF;
    IF code IN ('limit_reached','sending_locked') THEN
      code := left(code || coalesce(':' || (dj->>'limit'), ''), 80);
      IF mg.attempts + 1 >= 48 THEN
        UPDATE ccm.event_mailings SET status = 'failed', attempts = attempts + 1, last_error = left('too_many_attempts:' || code, 100),
               done_at = now() WHERE mailing_id = _mailing;
        RETURN 'failed:too_many_attempts';
      END IF;
      retry_at := CASE WHEN (dj->>'resets_at') IS NOT NULL
                       THEN least(greatest((dj->>'resets_at')::timestamptz, now() + interval '1 minute'), now() + interval '6 hours')
                       ELSE now() + least(interval '15 minutes' * power(2, least(mg.attempts, 5)), interval '6 hours') END;
      UPDATE ccm.event_mailings SET attempts = attempts + 1, next_attempt_at = retry_at, last_error = code WHERE mailing_id = _mailing;
      RETURN 'retry';
    END IF;
    code := code || coalesce(':' || (dj->'blockers'->0->>'code'), '');
    UPDATE ccm.event_mailings SET status = 'failed', attempts = attempts + 1, last_error = left(code, 100), done_at = now()
     WHERE mailing_id = _mailing;
    RETURN 'failed:' || code;
  END;
  UPDATE ccm.event_mailings SET status = 'queued', attempts = attempts + 1, message_id = mid, last_error = NULL, done_at = now()
   WHERE mailing_id = _mailing;
  IF mg.kind = 'invitation' THEN
    UPDATE ccm.event_invitees SET invited_at = now(), updated_at = now() WHERE invitee_id = i.invitee_id;
  END IF;
  RETURN 'queued';
END $f$;

RESET ROLE;
