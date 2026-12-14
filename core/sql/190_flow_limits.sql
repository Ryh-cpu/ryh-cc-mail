-- RyhCC Mail – Härtung Automationen (070) und Veranstaltungsmails (080): Durchsatz, Ketten, Wiederholungen, Fairness.
--
-- 1. Eigene Durchsatzgrenzen je Organisation (129 nahm Systemmails aus dem Stundenlimit je Person heraus):
--    org_limits.automation_hourly_sends (Standard 200) und org_limits.event_hourly_sends (Standard 500), 0 = Strom angehalten.
--    Gezählt wird je Organisation im gleitenden Stundenfenster: Automationen = eingereihte Nachrichten (messages.automation_id)
--    + gestartete Einzel-Kampagnen (campaigns.automation_id); Veranstaltungen = eingereihte event_mailings.
--    Über der Grenze wird zurückgestellt (nicht abgebrochen, kein Versuch verbraucht): bis im Fenster wieder Platz ist,
--    plus Streuung bis 5 Minuten. Prüfung unter der Sperre von org_limits (wie enqueue_message) -> keine Überschreitung
--    durch parallele Worker. Betreiber ändert die Werte über die bestehende Aktion 'limits' (admin_org_action).
-- 2. Ketten: Schritt add_to_group kann Automationen mit Auslöser contact_added_to_group auslösen (einziger Weg; andere
--    Schritte erzeugen keine Auslöser). Herkunft über contact_group_members.added_by_run -> automation_runs.depth/origin_run_id;
--    höchstens 3 Folgestufen (Tiefe 0..3), darüber kein Lauf (ops_event automation/chain_depth_exceeded). Schleifen sind
--    zusätzlich durch den eindeutigen Instanzschlüssel je (Automation, Kontakt) ausgeschlossen. Abklingzeit 24 h je
--    Automation und Kontakt für Ereignis-Auslöser (Gruppe, Einwilligung).
-- 3. Parallele Worker: automation_due_runs/advance (SKIP LOCKED, next_at erneut geprüft) unverändert; event_process_mailing
--    beachtet jetzt auch next_attempt_at unter der Sperre (Rückstellung gilt auch bei parallelem Abruf).
-- 4. Veranstaltungsmails: höchstens 48 Versuche (dann failed 'too_many_attempts:<code>'), wachsender Abstand
--    (15 min * 2^Versuche, höchstens 6 h); Ablauf: Erinnerungen nach 24 h, Einladungen/Absagen nach 72 h ('expired:<code>').
-- 5./6. Betreiberpause und Notbremse (orgs.status 'paused' bzw. org_limits.paused_reason): fällige Läufe/Mails dieser
--    Organisationen werden nicht vergeben und verbrauchen keine Versuche; Versand weiterhin nur über enqueue_message/
--    campaign_blockers (Tages-, Monats-, Aufwärmgrenzen).
-- 7. Fairness: claim_jobs, automation_due_runs und event_due_mailings verteilen eine Runde reihum je Organisation
--    (erst die ältesten Einträge jeder Organisation, dann die zweiten …); claim_jobs zieht dabei die Reststunde der
--    Aufwärmstufe je Organisation ab. Signaturen unverändert.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Spalten und Indizes
-- =====================================================================================================
ALTER TABLE ccm.org_limits ADD COLUMN IF NOT EXISTS automation_hourly_sends int NOT NULL DEFAULT 200
  CHECK (automation_hourly_sends BETWEEN 0 AND 100000);
ALTER TABLE ccm.org_limits ADD COLUMN IF NOT EXISTS event_hourly_sends int NOT NULL DEFAULT 500
  CHECK (event_hourly_sends BETWEEN 0 AND 100000);

ALTER TABLE ccm.automation_runs ADD COLUMN IF NOT EXISTS depth int NOT NULL DEFAULT 0 CHECK (depth >= 0);
ALTER TABLE ccm.automation_runs ADD COLUMN IF NOT EXISTS origin_run_id uuid;            -- ohne FK: Verlauf bleibt
ALTER TABLE ccm.contact_group_members ADD COLUMN IF NOT EXISTS added_by_run uuid;       -- NULL = Person/Formular/Import

CREATE INDEX IF NOT EXISTS messages_automation_queued ON ccm.messages(org_id, queued_at) WHERE automation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS campaigns_automation_started ON ccm.campaigns(org_id, started_at) WHERE automation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS event_mailings_org_done ON ccm.event_mailings(org_id, done_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS event_mailings_org_due ON ccm.event_mailings(org_id, next_attempt_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS automation_runs_org_due ON ccm.automation_runs(org_id, next_at) WHERE status IN ('active','blocked');
CREATE INDEX IF NOT EXISTS send_jobs_org_due ON ccm.send_jobs(org_id, next_attempt_at) WHERE status IN ('queued','sending');

-- =====================================================================================================
-- Durchsatz je Organisation und Strom ('automation' | 'event'): Grenze, Verbrauch im Stundenfenster, ältester Eintrag
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.flow_usage(_org text, _flow text)
RETURNS TABLE(cap int, used int, oldest timestamptz) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT CASE _flow WHEN 'automation' THEN l.automation_hourly_sends WHEN 'event' THEN l.event_hourly_sends END,
         u.n::int, u.t
    FROM ccm.org_limits l
   CROSS JOIN LATERAL (
     SELECT count(*) AS n, min(y.t) AS t FROM (
       SELECT m.queued_at AS t FROM ccm.messages m
        WHERE _flow = 'automation' AND m.org_id = _org AND m.automation_id IS NOT NULL AND m.queued_at > now() - interval '1 hour'
       UNION ALL
       SELECT c.started_at FROM ccm.campaigns c
        WHERE _flow = 'automation' AND c.org_id = _org AND c.automation_id IS NOT NULL AND c.started_at > now() - interval '1 hour'
       UNION ALL
       SELECT x.done_at FROM ccm.event_mailings x
        WHERE _flow = 'event' AND x.org_id = _org AND x.status = 'queued' AND x.done_at > now() - interval '1 hour') y) u
   WHERE l.org_id = _org $f$;

-- Unter der Sperre der Organisation prüfen: NULL = senden; sonst {outcome:'deferred', reason:'flow_limit', retry_at}.
CREATE OR REPLACE FUNCTION ccm.flow_defer(_org text, _flow text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE u record;
BEGIN
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO u FROM ccm.flow_usage(_org, _flow);
  IF NOT FOUND OR u.cap IS NULL OR u.used < u.cap THEN RETURN NULL; END IF;
  RETURN jsonb_build_object('outcome', 'deferred', 'reason', 'flow_limit', 'limit', _flow || '_hourly_sends',
           'retry_at', greatest(coalesce(u.oldest + interval '1 hour', now() + interval '1 hour'), now() + interval '1 minute')
                       + random() * interval '5 minutes');
END $f$;

-- Für die Oberfläche/API: Grenzen und Verbrauch der eigenen Organisation
CREATE OR REPLACE FUNCTION ccm.flow_limits(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a record; e record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.flow_usage(_org, 'automation');
  SELECT * INTO e FROM ccm.flow_usage(_org, 'event');
  RETURN jsonb_build_object('automation', jsonb_build_object('cap', a.cap, 'used', a.used),
                            'event', jsonb_build_object('cap', e.cap, 'used', e.used));
END $f$;

-- =====================================================================================================
-- Betreiber: Schlüssel der Aktion 'limits' ergänzen (admin_org_action aus 090; Text der aktuell gültigen Fassung wird nur
-- an der Schlüsselliste ergänzt, damit spätere Fassungen anderer Migrationen erhalten bleiben). Wiederholbar.
-- =====================================================================================================
DO $do$
DECLARE src text; old_txt text := '''per_user_hourly_sends'',''max_attachment_bytes''];';
BEGIN
  IF to_regprocedure('ccm.admin_org_action(bytea,text,text,jsonb,text,inet)') IS NULL THEN RETURN; END IF;
  src := pg_get_functiondef('ccm.admin_org_action(bytea,text,text,jsonb,text,inet)'::regprocedure);
  IF position('event_hourly_sends' IN src) > 0 THEN RETURN; END IF;
  IF position(old_txt IN src) = 0 THEN
    RAISE WARNING '190: Schlüsselliste in ccm.admin_org_action nicht gefunden – automation/event_hourly_sends nur per SQL änderbar';
    RETURN;
  END IF;
  EXECUTE replace(src, old_txt,
                  '''per_user_hourly_sends'',''max_attachment_bytes'',''automation_hourly_sends'',''event_hourly_sends''];');
END $do$;

-- =====================================================================================================
-- Automationen: Erkennung mit Kettentiefe und Abklingzeit (sonst wie 070)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_detect(_automation uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.automations; o ccm.orgs; tz text; since timestamptz; n int := 0; lnow timestamp; today date; hr int; gid uuid;
        fld text; off int; daily boolean; max_depth constant int := 3; cool interval; deep int := 0;
BEGIN
  SELECT * INTO a FROM ccm.automations WHERE automation_id = _automation FOR UPDATE SKIP LOCKED;
  IF NOT FOUND OR a.status <> 'active' THEN RETURN 0; END IF;
  UPDATE ccm.automations SET detected_at = now() WHERE automation_id = _automation;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = a.org_id;
  IF o.status NOT IN ('active','onboarding') OR NOT ccm.org_feature(a.org_id, 'automation') THEN RETURN 0; END IF;
  tz := ccm.automation_tz(o);
  since := greatest(coalesce(a.checkpoint, a.activated_at, now()) - interval '10 minutes', coalesce(a.activated_at, now()));
  lnow := now() AT TIME ZONE tz;
  today := lnow::date;
  hr := least(greatest(coalesce((a.trigger_config->>'send_hour')::int, 9), 0), 23);
  daily := a.trigger_type IN ('birthday','date_field');
  -- Abklingzeit je Automation und Kontakt (Ereignis-Auslöser); trigger_config.cooldown_hours 1..8760, Standard 24
  cool := make_interval(hours => least(greatest(coalesce(CASE WHEN a.trigger_config->>'cooldown_hours' ~ '^\d{1,4}$'
                                                              THEN (a.trigger_config->>'cooldown_hours')::int END, 24), 1), 8760));
  IF daily AND (extract(hour FROM lnow) < hr OR (a.checkpoint IS NOT NULL AND (a.checkpoint AT TIME ZONE tz)::date >= today
                                                  AND a.checkpoint > a.activated_at)) THEN
    RETURN 0;    -- heute schon verarbeitet oder noch zu früh
  END IF;

  IF a.trigger_type = 'contact_added_to_group' THEN
    gid := (a.trigger_config->>'group_id')::uuid;
    -- Tiefe: direkt (Person, Formular, Import) = 0; durch einen Automationsschritt = Tiefe des auslösenden Laufs + 1
    INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context, depth, origin_run_id)
    SELECT a.org_id, a.automation_id, c.contact_id, 'group:' || gid, now(),
           jsonb_build_object('trigger', 'contact_added_to_group', 'group_id', gid)
             || CASE WHEN c.origin IS NOT NULL THEN jsonb_build_object('origin_run', c.origin, 'depth', c.depth) ELSE '{}'::jsonb END,
           c.depth, c.origin
      FROM (SELECT gm.contact_id, gm.added_by_run AS origin,
                   CASE WHEN gm.added_by_run IS NULL THEN 0 ELSE coalesce(p.depth, 0) + 1 END AS depth
              FROM ccm.contact_group_members gm LEFT JOIN ccm.automation_runs p ON p.run_id = gm.added_by_run
             WHERE gm.org_id = a.org_id AND gm.group_id = gid AND gm.added_at >= since) c
     WHERE c.depth <= max_depth
       AND NOT EXISTS (SELECT 1 FROM ccm.automation_runs x WHERE x.automation_id = a.automation_id AND x.contact_id = c.contact_id
                         AND x.enrolled_at > now() - cool)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
    -- zu tiefe Ketten melden (nur neue seit dem letzten Prüfpunkt, ohne Kontaktbezug)
    SELECT count(*) INTO deep
      FROM ccm.contact_group_members gm JOIN ccm.automation_runs p ON p.run_id = gm.added_by_run
     WHERE gm.org_id = a.org_id AND gm.group_id = gid AND gm.added_at >= greatest(since, coalesce(a.checkpoint, since))
       AND p.depth + 1 > max_depth;
    IF deep > 0 THEN
      PERFORM ccm.ops_event('automation', 'chain_depth_exceeded', a.org_id, 'warn');
    END IF;
  ELSIF a.trigger_type = 'consent_granted' THEN
    INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
    SELECT a.org_id, a.automation_id, k.contact_id, 'consent:' || k.consent_id, now(),
           jsonb_build_object('trigger', 'consent_granted', 'consent_id', k.consent_id)
      FROM ccm.consents k
     WHERE k.org_id = a.org_id AND k.purpose = 'marketing' AND k.status = 'granted' AND k.at >= since
       AND ccm.consent_status(a.org_id, k.contact_id, 'marketing') = 'granted'
       AND NOT EXISTS (SELECT 1 FROM ccm.consents k2 WHERE k2.contact_id = k.contact_id AND k2.purpose = 'marketing'
                         AND (k2.at, k2.consent_id) > (k.at, k.consent_id))
       AND NOT EXISTS (SELECT 1 FROM ccm.automation_runs x WHERE x.automation_id = a.automation_id AND x.contact_id = k.contact_id
                         AND x.enrolled_at > now() - cool)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
  ELSIF a.trigger_type = 'birthday' THEN
    INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
    SELECT a.org_id, a.automation_id, c.contact_id, 'birthday:' || extract(year FROM today)::int, now(),
           jsonb_build_object('trigger', 'birthday', 'date', today)
      FROM ccm.contacts c
     WHERE c.org_id = a.org_id AND c.birthday IS NOT NULL
       AND ((extract(month FROM c.birthday) = extract(month FROM today) AND extract(day FROM c.birthday) = extract(day FROM today))
            -- 29. Februar in Nicht-Schaltjahren am 28. Februar
            OR (extract(month FROM c.birthday) = 2 AND extract(day FROM c.birthday) = 29 AND extract(month FROM today) = 2
                AND extract(day FROM today) = 28 AND extract(day FROM (date_trunc('year', today) + interval '1 month 28 days')) <> 29))
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
  ELSIF a.trigger_type = 'date_field' THEN
    fld := a.trigger_config->>'field';
    off := least(greatest(coalesce((a.trigger_config->>'offset_days')::int, 0), -365), 365);
    IF fld ~ '^[a-z][a-z0-9_]{0,39}$' THEN
      INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
      SELECT a.org_id, a.automation_id, c.contact_id, 'date:' || fld || ':' || (today - off)::text, now(),
             jsonb_build_object('trigger', 'date_field', 'field', fld, 'date', today - off, 'offset_days', off)
        FROM ccm.contacts c
       WHERE c.org_id = a.org_id AND ccm.automation_try_date(to_jsonb(c)->'custom'->>fld) = today - off
      ON CONFLICT DO NOTHING;
      GET DIAGNOSTICS n = ROW_COUNT;
    END IF;
  END IF;
  UPDATE ccm.automations SET checkpoint = now() WHERE automation_id = _automation;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Automationen: fällige Läufe reihum je Organisation; pausierte Organisationen (Betreiber/Notbremse) ausgenommen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_due_runs(_limit int)
RETURNS TABLE(run_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT x.run_id, x.org_id FROM (
    SELECT q.run_id, q.org_id, q.next_at, row_number() OVER (PARTITION BY q.org_id ORDER BY q.next_at, q.run_id) AS rn
      FROM ccm.orgs o LEFT JOIN ccm.org_limits l ON l.org_id = o.org_id
     CROSS JOIN LATERAL (
       SELECT r.run_id, r.org_id, r.next_at FROM ccm.automation_runs r JOIN ccm.automations a ON a.automation_id = r.automation_id
        WHERE r.org_id = o.org_id AND r.status IN ('active','blocked') AND r.next_at <= now() AND a.status = 'active'
        ORDER BY r.next_at LIMIT greatest(_limit, 1)) q
     WHERE o.status IN ('active','onboarding') AND l.paused_reason IS NULL
       AND EXISTS (SELECT 1 FROM ccm.automation_runs e WHERE e.org_id = o.org_id AND e.status IN ('active','blocked')
                     AND e.next_at <= now())) x
   ORDER BY x.rn, x.next_at
   LIMIT greatest(_limit, 1) $f$;

-- =====================================================================================================
-- Automationen: Versandschritt mit Durchsatzgrenze (sonst wie 070)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_send(_r ccm.automation_runs, a ccm.automations, _step jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; k ccm.contacts; c ccm.campaigns; why text; loc text; v jsonb; subj text; body text;
        variants jsonb := '{}'::jsonb; ikey text := 'auto:' || _r.run_id || ':' || _r.step_index; idem uuid; mid uuid; cid uuid;
        sender uuid; j uuid; msg text; det text; lv record; fl jsonb;
BEGIN
  idem := md5(ikey)::uuid;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _r.org_id;
  SELECT * INTO k FROM ccm.contacts WHERE contact_id = _r.contact_id;
  why := ccm.automation_owner_problem(o.org_id, a.owner_user_id, a.classification);
  IF why IS NOT NULL THEN
    UPDATE ccm.automations SET status = 'paused', paused_reason = why, updated_at = now()
     WHERE automation_id = a.automation_id AND status = 'active';
    IF FOUND THEN
      PERFORM ccm.log(o.org_id, NULL, 'system', 'automation.auto_paused', 'automation', a.automation_id::text,
                      jsonb_build_object('reason', why), NULL);
    END IF;
    RETURN jsonb_build_object('outcome', 'blocked', 'reason', why);
  END IF;
  IF o.sending_mode = 'locked' THEN RETURN '{"outcome":"blocked","reason":"sending_locked"}'; END IF;
  IF o.sending_mode = 'internal_only'
     AND NOT EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = o.org_id AND t.email_norm = k.email_norm) THEN
    RETURN '{"outcome":"skipped","reason":"recipient_not_allowed_in_test_mode"}';
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.org_id = o.org_id AND s.email_hash = ccm.email_hash(o.org_id, k.email_norm)
               AND s.scope = 'all') THEN
    RETURN '{"outcome":"skipped","reason":"suppressed"}';
  END IF;

  loc := CASE WHEN left(lower(coalesce(k.locale, '')), 2) IN ('en','de','vi') THEN left(lower(k.locale), 2) ELSE o.default_locale END;
  subj := ccm.automation_fill_ctx(_step->>'subject', _r.context, false);
  body := ccm.automation_fill_ctx(_step->>'body_html', _r.context, true);
  FOR lv IN SELECT key AS lk, value AS lval FROM jsonb_each(coalesce(_step->'locale_variants', '{}'::jsonb))
             WHERE key IN ('en','de','vi') AND jsonb_typeof(value) = 'object' LOOP
    variants := variants || jsonb_build_object(lv.lk, jsonb_strip_nulls(jsonb_build_object(
                  'subject', nullif(ccm.automation_fill_ctx(lv.lval->>'subject', _r.context, false), ''),
                  'body_html', nullif(ccm.automation_fill_ctx(lv.lval->>'body_html', _r.context, true), ''))));
  END LOOP;

  IF a.classification = 'regular' THEN
    SELECT m.message_id INTO mid FROM ccm.messages m WHERE m.org_id = o.org_id AND m.idempotency_key = idem;
    IF FOUND THEN RETURN jsonb_build_object('outcome', 'sent', 'message_id', mid, 'replay', true); END IF;
    fl := ccm.flow_defer(o.org_id, 'automation');
    IF fl IS NOT NULL THEN RETURN fl; END IF;
    v := variants->loc;
    BEGIN
      INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, declared_by, declared_at, subject,
                               body_html, recipient_contact_ids, automation_id)
      VALUES (o.org_id, a.owner_user_id, 'individual', 'regular', true, a.owner_user_id, now(),
              left(coalesce(nullif(v->>'subject', ''), subj), 250), coalesce(nullif(v->>'body_html', ''), body), ARRAY[k.contact_id],
              a.automation_id)
      RETURNING message_id INTO mid;
      PERFORM ccm.enqueue_message(o.org_id, a.owner_user_id, mid, idem, 1, 1, 'regular', public.digest(ikey, 'sha256'), NULL);
      IF a.sender_id IS NOT NULL THEN
        UPDATE ccm.messages m SET sender_id = a.sender_id WHERE m.message_id = mid
           AND EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.sender_id = a.sender_id AND s.org_id = o.org_id
                         AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL);
      END IF;
      RETURN jsonb_build_object('outcome', 'sent', 'message_id', mid);
    EXCEPTION WHEN OTHERS THEN
      GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
      RETURN ccm.automation_send_error(msg, det);
    END;
  END IF;

  IF NOT o.marketing_enabled THEN RETURN '{"outcome":"blocked","reason":"marketing_locked"}'; END IF;
  IF NOT ccm.marketing_allowed(o.org_id, k.contact_id) THEN
    RETURN jsonb_build_object('outcome', 'skipped', 'reason',
                              CASE WHEN ccm.consent_status(o.org_id, k.contact_id, 'marketing') = 'granted' THEN 'suppressed' ELSE 'consent_missing' END);
  END IF;
  SELECT x.campaign_id INTO cid FROM ccm.campaigns x WHERE x.org_id = o.org_id AND x.idempotency_key = idem;
  IF FOUND THEN RETURN jsonb_build_object('outcome', 'sent', 'campaign_id', cid, 'replay', true); END IF;
  fl := ccm.flow_defer(o.org_id, 'automation');
  IF fl IS NOT NULL THEN RETURN fl; END IF;
  BEGIN
    SELECT * INTO l FROM ccm.org_limits WHERE org_id = o.org_id FOR UPDATE;
    INSERT INTO ccm.campaigns(org_id, name, subject, body_html, locale_variants, sender_id, status, created_by, automation_id)
    VALUES (o.org_id, left('Automation: ' || a.name, 120), left(subj, 250), body, variants, a.sender_id, 'draft', a.owner_user_id,
            a.automation_id)
    RETURNING * INTO c;
    PERFORM ccm.campaign_raise(ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(o.org_id, a.owner_user_id), 1, true));
    SELECT s.sender_id INTO sender FROM ccm.sender_identities s
     WHERE s.org_id = o.org_id AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
       AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default));
    IF sender IS NULL THEN PERFORM ccm.fail('sending_locked'); END IF;
    INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, contact_id, recipient_norm)
    VALUES (o.org_id, c.campaign_id, 'campaign', k.contact_id, k.email_norm) RETURNING job_id INTO j;
    INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, name, role, contact_id, status)
    VALUES (o.org_id, c.campaign_id, j, k.email, k.email_norm, nullif(btrim(concat_ws(' ', k.first_name, k.last_name)), ''), 'individual',
            k.contact_id, 'queued');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (o.org_id, 'email_reserved', 1, j);
    UPDATE ccm.campaigns SET status = 'sending', sender_id = sender, queued_by = a.owner_user_id, started_at = now(), confirmed_count = 1,
           idempotency_key = idem, idempotency_fingerprint = public.digest(ikey, 'sha256'), updated_at = now()
     WHERE campaign_id = c.campaign_id;
    PERFORM ccm.log(o.org_id, a.owner_user_id, 'automation', 'campaign.started', 'campaign', c.campaign_id::text,
                    jsonb_build_object('recipients', 1, 'automation_id', a.automation_id, 'sending_mode', o.sending_mode), NULL);
    RETURN jsonb_build_object('outcome', 'sent', 'campaign_id', c.campaign_id);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    RETURN ccm.automation_send_error(msg, det);
  END;
END $f$;

-- =====================================================================================================
-- Automationen: Lauf fortsetzen. Neu gegenüber 070: Gruppenschritte vermerken den Lauf (Kettentiefe), 'deferred'
-- (Durchsatzgrenze, Organisation pausiert) wartet ohne Versuchszählung; sonst unverändert (72 Versuche bei 'blocked').
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_advance(_run uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r ccm.automation_runs; a ccm.automations; o ccm.orgs; l ccm.org_limits; st jsonb; typ text; n int; i int := 0; res jsonb;
        tz text; tgt int; done text; sent int := 0; gid uuid;
BEGIN
  SELECT * INTO r FROM ccm.automation_runs WHERE run_id = _run FOR UPDATE SKIP LOCKED;
  IF NOT FOUND OR r.status NOT IN ('active','blocked') OR r.next_at > now() THEN RETURN '{"skipped":true}'; END IF;
  SELECT * INTO a FROM ccm.automations WHERE automation_id = r.automation_id;
  IF a.status <> 'active' THEN RETURN '{"skipped":true}'; END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = r.org_id;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = r.org_id;
  tz := ccm.automation_tz(o);
  n := jsonb_array_length(a.steps);
  IF NOT ccm.org_feature(r.org_id, 'automation') THEN
    res := '{"outcome":"blocked","reason":"feature_disabled"}';
  ELSIF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN
    -- Betreiberpause/Notbremse: Lauf wartet, ohne Versuche zu verbrauchen
    res := jsonb_build_object('outcome', 'deferred', 'reason', 'org_paused', 'retry_at', now() + interval '15 minutes');
  END IF;

  WHILE res IS NULL LOOP
    i := i + 1;
    IF i > 25 THEN r.next_at := now(); EXIT; END IF;
    IF r.step_index >= n THEN done := 'completed'; EXIT; END IF;
    st := a.steps -> r.step_index;
    typ := st->>'type';
    IF typ = 'end' THEN
      done := 'completed'; EXIT;
    ELSIF typ = 'wait' THEN
      r.next_at := ccm.automation_wait_until(now(), st, tz);
      r.history := ccm.automation_hist(r.history, jsonb_build_object('step', r.step_index, 'type', typ, 'outcome', 'waiting',
                                                                      'until', r.next_at, 'at', now()));
      r.step_index := r.step_index + 1;
      r.status := 'active'; r.attempt := 0; r.last_reason := NULL;
      EXIT;
    ELSIF typ = 'condition' THEN
      IF ccm.automation_condition(r.org_id, r.contact_id, st->'check') THEN
        r.step_index := r.step_index + 1;
      ELSE
        r.history := ccm.automation_hist(r.history, jsonb_build_object('step', r.step_index, 'type', typ, 'outcome', 'false', 'at', now()));
        tgt := CASE WHEN jsonb_typeof(st->'on_false') = 'object' THEN (st->'on_false'->>'goto')::int END;
        IF tgt IS NOT NULL AND tgt > r.step_index AND tgt <= n THEN
          r.step_index := tgt;
        ELSE
          r.last_reason := 'condition_not_met'; done := 'completed'; EXIT;
        END IF;
      END IF;
    ELSIF typ IN ('add_to_group','remove_from_group') THEN
      gid := CASE WHEN st->>'group_id' ~ '^[0-9a-f-]{36}$' THEN (st->>'group_id')::uuid END;
      IF typ = 'add_to_group' THEN
        INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id, added_by_run)
        SELECT r.org_id, g.group_id, r.contact_id, r.run_id FROM ccm.contact_groups g WHERE g.org_id = r.org_id AND g.group_id = gid
        ON CONFLICT DO NOTHING;
      ELSE
        DELETE FROM ccm.contact_group_members WHERE org_id = r.org_id AND group_id = gid AND contact_id = r.contact_id;
      END IF;
      r.history := ccm.automation_hist(r.history, jsonb_build_object('step', r.step_index, 'type', typ, 'outcome', 'done', 'at', now()));
      r.step_index := r.step_index + 1;
    ELSIF typ = 'send_email' THEN
      res := ccm.automation_send(r, a, st);
      IF res->>'outcome' IN ('sent','skipped') THEN
        r.history := ccm.automation_hist(r.history, jsonb_build_object('step', r.step_index, 'type', typ, 'outcome', res->>'outcome',
                       'reason', res->>'reason', 'message_id', res->>'message_id', 'campaign_id', res->>'campaign_id', 'at', now()));
        IF res->>'outcome' = 'sent' THEN sent := sent + 1; END IF;
        r.step_index := r.step_index + 1; r.attempt := 0; r.last_reason := res->>'reason'; r.status := 'active';
        res := NULL;
      END IF;
    ELSE
      res := '{"outcome":"failed","reason":"invalid_step"}';
    END IF;
  END LOOP;

  IF res->>'outcome' = 'deferred' THEN
    r.status := 'blocked'; r.last_reason := res->>'reason';
    r.next_at := greatest(coalesce((res->>'retry_at')::timestamptz, now() + interval '15 minutes'), now() + interval '1 minute');
  ELSIF res->>'outcome' = 'blocked' THEN
    r.attempt := r.attempt + 1;
    r.last_reason := res->>'reason';
    IF r.attempt >= 72 THEN
      r.status := 'failed'; r.finished_at := now(); r.last_reason := 'blocked_too_long:' || left(res->>'reason', 60);
    ELSE
      r.status := 'blocked';
      r.next_at := greatest(coalesce((res->>'retry_at')::timestamptz, now() + interval '1 hour'), now() + interval '5 minutes');
    END IF;
  ELSIF res->>'outcome' = 'failed' THEN
    r.status := 'failed'; r.finished_at := now(); r.last_reason := res->>'reason';
    r.history := ccm.automation_hist(r.history, jsonb_build_object('step', r.step_index, 'type', typ, 'outcome', 'failed',
                                                                    'reason', res->>'reason', 'at', now()));
  ELSIF done IS NOT NULL THEN
    r.status := done; r.finished_at := now();
  END IF;
  UPDATE ccm.automation_runs SET status = r.status, step_index = r.step_index, next_at = r.next_at, attempt = r.attempt,
         last_reason = r.last_reason, history = r.history, finished_at = r.finished_at, updated_at = now()
   WHERE run_id = _run;
  RETURN jsonb_build_object('status', r.status, 'step_index', r.step_index, 'sent', sent, 'reason', r.last_reason);
END $f$;

-- =====================================================================================================
-- Veranstaltungen: fällige Mails reihum je Organisation, nur bis zur Restgrenze; pausierte Organisationen ausgenommen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.event_due_mailings(_limit int)
RETURNS TABLE(mailing_id uuid, org_id text, kind text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT x.mailing_id, x.org_id, x.kind FROM (
    SELECT q.mailing_id, q.org_id, q.kind, q.next_attempt_at,
           row_number() OVER (PARTITION BY q.org_id ORDER BY q.next_attempt_at, q.mailing_id) AS rn
      FROM ccm.orgs o LEFT JOIN ccm.org_limits l ON l.org_id = o.org_id
     CROSS JOIN LATERAL ccm.flow_usage(o.org_id, 'event') fu
     CROSS JOIN LATERAL (
       SELECT m.mailing_id, m.org_id, m.kind, m.next_attempt_at FROM ccm.event_mailings m
        WHERE m.org_id = o.org_id AND m.status = 'pending' AND m.next_attempt_at <= now()
        ORDER BY m.next_attempt_at LIMIT least(greatest(_limit, 1), 100, greatest(fu.cap - fu.used, 0))) q
     WHERE o.status IN ('active','onboarding') AND l.paused_reason IS NULL
       AND EXISTS (SELECT 1 FROM ccm.event_mailings e WHERE e.org_id = o.org_id AND e.status = 'pending'
                     AND e.next_attempt_at <= now())) x
   ORDER BY x.rn, x.next_attempt_at
   LIMIT least(greatest(_limit, 1), 100) $f$;

-- Unerwarteter Fehler im Worker: später erneut mit wachsendem Abstand, höchstens 48 Versuche
CREATE OR REPLACE FUNCTION ccm.event_mailing_done(_mailing uuid, _status text, _error text) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.event_mailings
     SET status = CASE WHEN _status = 'pending' AND attempts + 1 >= 48 THEN 'failed' ELSE _status END,
         last_error = left(CASE WHEN _status = 'pending' AND attempts + 1 >= 48 THEN 'too_many_attempts:' || coalesce(_error, '')
                                ELSE _error END, 100),
         attempts = attempts + 1,
         done_at = CASE WHEN _status = 'pending' AND attempts + 1 < 48 THEN NULL ELSE now() END,
         next_attempt_at = CASE WHEN _status = 'pending'
                                THEN now() + least(interval '15 minutes' * power(2, least(attempts, 5)), interval '6 hours')
                                ELSE next_attempt_at END
   WHERE mailing_id = _mailing AND status = 'pending' AND _status IN ('pending','skipped','failed') RETURNING status $f$;

-- Erinnerungen planen (wie 080); Ablauf offener Mails: Erinnerungen nach 24 h, Einladungen/Absagen nach 72 h
CREATE OR REPLACE FUNCTION ccm.event_schedule_reminders() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, offset_hours, created_by)
  SELECT e.org_id, e.event_id, i.invitee_id, 'reminder', 'evrem:' || e.event_id || ':' || h.o || ':' || i.invitee_id, h.o, e.reminder_user
    FROM ccm.events e CROSS JOIN LATERAL unnest(e.reminder_offsets) h(o)
    JOIN ccm.event_invitees i ON i.event_id = e.event_id
   WHERE e.status = 'published' AND e.reminder_user IS NOT NULL AND e.starts_at > now()
     AND now() >= e.starts_at - make_interval(hours => h.o)
     AND now() < e.starts_at - make_interval(hours => h.o) + interval '6 hours'
     AND (i.status = 'accepted' OR (i.status = 'tentative' AND e.reminder_include_tentative))
     AND i.responded_at < e.starts_at - make_interval(hours => h.o)
     AND i.contact_id IS NOT NULL
  ON CONFLICT (org_id, idem_key) DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  UPDATE ccm.event_mailings SET status = 'failed', last_error = left('expired' || coalesce(':' || last_error, ''), 100), done_at = now()
   WHERE status = 'pending'
     AND ((kind = 'reminder' AND created_at < now() - interval '24 hours') OR created_at < now() - interval '72 hours');
  RETURN n;
END $f$;

-- Wrapper wie 080. Neu: Rückstellung (next_attempt_at) gilt auch unter der Sperre; Durchsatzgrenze je Organisation
-- ('deferred', ohne Versuch); höchstens 48 Versuche; wachsender Abstand; Pause der Organisation verbraucht keine Versuche.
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

-- =====================================================================================================
-- Versandjobs: reihum je Organisation (Fairness), Reststunde der Aufwärmstufe je Organisation; sonst wie 050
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
  WITH g AS (
    SELECT o.org_id AS gorg, o.marketing_enabled AS mkt,
           CASE WHEN w.hourly_cap IS NULL THEN _limit
                ELSE greatest(w.hourly_cap
                       - (SELECT count(*) FROM ccm.send_jobs x WHERE x.org_id = o.org_id AND x.sent_at > now() - interval '1 hour')
                       - (SELECT count(*) FROM ccm.system_mails y WHERE y.org_id = o.org_id AND y.sent_at > now() - interval '1 hour'),
                       0)::int END AS room
      FROM ccm.orgs o JOIN ccm.org_limits l ON l.org_id = o.org_id JOIN ccm.warmup_stages w ON w.stage = l.warmup_stage
     WHERE o.sending_mode <> 'locked' AND o.status IN ('active','onboarding') AND l.paused_reason IS NULL
       AND EXISTS (SELECT 1 FROM ccm.send_jobs e WHERE e.org_id = o.org_id AND e.status IN ('queued','sending')
                     AND e.next_attempt_at <= now())),
  p AS (
    SELECT c.cjob, c.camp, c.due, row_number() OVER (PARTITION BY g.gorg ORDER BY c.camp, c.due, c.cjob) AS rn
      FROM g CROSS JOIN LATERAL (
        SELECT s.job_id AS cjob, (s.kind = 'campaign') AS camp, s.next_attempt_at AS due FROM ccm.send_jobs s
         WHERE s.org_id = g.gorg
           AND ((s.status = 'queued' AND s.next_attempt_at <= now() AND (s.not_before IS NULL OR s.not_before <= now()))
             OR (s.status = 'sending' AND s.locked_until < now()))
           AND (s.kind <> 'campaign' OR (g.mkt AND (s.is_test OR s.status = 'sending' OR EXISTS (
                  SELECT 1 FROM ccm.campaigns cc WHERE cc.campaign_id = s.campaign_id AND cc.status = 'sending'))))
         ORDER BY (s.kind = 'campaign'), s.next_attempt_at
         LIMIT least(_limit, g.room)) c),
  cand AS (
    SELECT s.job_id AS cjob FROM ccm.send_jobs s JOIN p ON p.cjob = s.job_id
     WHERE ((s.status = 'queued' AND s.next_attempt_at <= now() AND (s.not_before IS NULL OR s.not_before <= now()))
         OR (s.status = 'sending' AND s.locked_until < now()))
     ORDER BY p.rn, p.camp, p.due
     LIMIT _limit
     FOR UPDATE OF s SKIP LOCKED)
  UPDATE ccm.send_jobs s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
         first_attempt_at = coalesce(s.first_attempt_at, now())
    FROM cand WHERE s.job_id = cand.cjob
  RETURNING s.job_id, s.org_id, s.message_id, s.kind, s.recipient_norm, s.provider_key, s.attempts;
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.flow_usage(text, text), ccm.flow_defer(text, text), ccm.flow_limits(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.flow_limits(text) TO ccm_app;
RESET ROLE;
