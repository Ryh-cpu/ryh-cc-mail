-- RyhCC Mail – Strang Betrieb (ops): Datensicherung/Wiederherstellungstests als Betriebsdaten, Hostzustand (Dienste, Platte,
-- Zertifikat, Version, Mailserver je Host), Speicherverbrauch je Organisation und Postfach, Postfachdiagnose, technische Störungen
-- und Wartungen als Erweiterung der Systemmeldungen (ccm.system_notices aus 170, keine zweite Struktur), öffentliche Statusdaten.
--
-- Grundsätze
--   * Hostdaten schreibt nur der Host (deploy/ops/ops-collect.sh, deploy/backup.sh, deploy/ops/restore-test.sh) als Superuser über
--     ccm.ops_*_report(jsonb). Die Rollen ccm_app/ccm_worker können diese Funktionen nicht aufrufen.
--   * Betreiberansichten wie 090: Hash des Sitzungstokens, ccm.op_auth (Nicht-Betreiber → not_found), ccm.op_log (jede Handlung,
--     auch Lesen). Schreiben nur operator_admin mit Pflichtgrund.
--   * Sicherheitsvorfälle im Datenschutzsinn führt der Rechtsstrang (ccm.security_incidents, 199). Hier nur ein optionaler Verweis
--     (system_notices.security_incident_id, ohne Fremdschlüssel – Reihenfolge der Stränge unabhängig).
--   * Öffentliche Statusdaten (ccm.ops_public_status) enthalten nur Bereichszustände und die öffentlichen Texte öffentlicher Meldungen:
--     keine Organisationen, Hostnamen, Versionen, IPs, internen Notizen.
--   * Nie Inhalte oder Adressen von Empfängern: Zustellfehler nur als Zeit, Empfängerdomain, SMTP-Code.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Betriebsdaten vom Host
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ops_backups (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind IN ('daily','pre-deploy','pre-restore','manual')),
  ok boolean NOT NULL,
  started_at timestamptz,
  duration_s int CHECK (duration_s >= 0),
  size_bytes bigint CHECK (size_bytes >= 0),
  local_status text NOT NULL,
  external_status text NOT NULL,
  external_kind text NOT NULL,
  data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'));
CREATE INDEX IF NOT EXISTS ops_backups_at ON ccm.ops_backups(at DESC);

CREATE TABLE IF NOT EXISTS ccm.ops_restore_tests (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  mode text NOT NULL CHECK (mode IN ('db','app','all')),
  source text NOT NULL CHECK (source IN ('plain','restic')),
  ok boolean NOT NULL,
  rto_s numeric CHECK (rto_s >= 0),
  backup_age_s int,
  data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'));
CREATE INDEX IF NOT EXISTS ops_restore_tests_at ON ccm.ops_restore_tests(at DESC);

-- Letzter Zustand je Quelle (derzeit nur 'host'), überschrieben alle 5 Minuten
CREATE TABLE IF NOT EXISTS ccm.ops_host_state (
  key text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_.:-]{0,39}$'),
  at timestamptz NOT NULL DEFAULT now(),
  data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'));

-- =====================================================================================================
-- Störungen und Wartungen: Erweiterung von ccm.system_notices (170)
--   kind notice (bisher) | incident (technische Störung) | maintenance (Wartung)
--   status incident: investigating → identified → monitoring → resolved; maintenance: scheduled → in_progress → completed | cancelled
--   title/body = Text für Mandanten und (bei public) für die öffentliche Statusseite; internal_notes nur Betreiber.
-- =====================================================================================================
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'notice';
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS status text;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS components text[] NOT NULL DEFAULT '{}';
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS public boolean NOT NULL DEFAULT false;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS internal_notes text;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS window_starts_at timestamptz;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS window_ends_at timestamptz;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS resolved_at timestamptz;
ALTER TABLE ccm.system_notices ADD COLUMN IF NOT EXISTS security_incident_id uuid;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'system_notices_ops_check') THEN
    ALTER TABLE ccm.system_notices ADD CONSTRAINT system_notices_ops_check CHECK (
      kind IN ('notice','incident','maintenance')
      AND ((kind = 'notice' AND status IS NULL)
        OR (kind = 'incident' AND status IN ('investigating','identified','monitoring','resolved'))
        OR (kind = 'maintenance' AND status IN ('scheduled','in_progress','completed','cancelled')))
      AND components <@ ARRAY['sending','mailboxes','webmail','api']::text[]
      AND (internal_notes IS NULL OR length(internal_notes) <= 5000)
      AND (window_ends_at IS NULL OR window_starts_at IS NULL OR window_ends_at > window_starts_at)
      AND (NOT public OR org_ids IS NULL));
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS ccm.system_notice_updates (
  id bigserial PRIMARY KEY,
  notice_id uuid NOT NULL REFERENCES ccm.system_notices(notice_id) ON DELETE CASCADE,
  at timestamptz NOT NULL DEFAULT now(),
  status text,
  public_message text CHECK (length(public_message) <= 2000),
  internal_note text CHECK (length(internal_note) <= 5000),
  operator_id uuid);
CREATE INDEX IF NOT EXISTS system_notice_updates_notice ON ccm.system_notice_updates(notice_id, at);

-- RLS: keine Mandantendaten; ccm_app/ccm_worker ohne Tabellenrechte (nur Funktionen)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ops_backups','ops_restore_tests','ops_host_state','system_notice_updates'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (false) WITH CHECK (false)', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
REVOKE ALL ON ccm.ops_backups, ccm.ops_restore_tests, ccm.ops_host_state, ccm.system_notice_updates FROM PUBLIC;

-- =====================================================================================================
-- Berichte vom Host (nur Superuser; Eingaben werden auf bekannte Felder reduziert)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ops_backup_report(_d jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE i bigint;
BEGIN
  IF _d IS NULL OR jsonb_typeof(_d) <> 'object' OR coalesce(_d->>'kind', '') NOT IN ('daily','pre-deploy','pre-restore','manual') THEN
    PERFORM ccm.fail('invalid');
  END IF;
  INSERT INTO ccm.ops_backups(kind, ok, started_at, duration_s, size_bytes, local_status, external_status, external_kind, data)
  VALUES (_d->>'kind', coalesce((_d->>'ok')::boolean, false), (_d->>'started_at')::timestamptz, (_d->>'duration_s')::int,
          (_d->>'size_bytes')::bigint, left(coalesce(_d#>>'{local,status}', 'unknown'), 40),
          left(coalesce(_d#>>'{external,status}', 'unknown'), 40), left(coalesce(_d#>>'{external,kind}', 'none'), 20),
          jsonb_strip_nulls(jsonb_build_object(
            'file', left(_d->>'file', 120), 'sha256', left(_d->>'sha256', 64), 'dump_entries', _d->'dump_entries',
            'dump_ok', _d->'dump_ok', 'dump_s', _d->'dump_s', 'local', _d->'local', 'external', _d->'external',
            'backup_dir_bytes', _d->'backup_dir_bytes', 'key_created', _d->'key_created', 'retention', _d->'retention')))
  RETURNING id INTO i;
  DELETE FROM ccm.ops_backups WHERE id < i - 1000;
  RETURN i;
END $f$;

CREATE OR REPLACE FUNCTION ccm.ops_restore_report(_d jsonb) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE i bigint;
BEGIN
  IF _d IS NULL OR jsonb_typeof(_d) <> 'object' OR coalesce(_d->>'mode', '') NOT IN ('db','app','all')
     OR coalesce(_d->>'source', '') NOT IN ('plain','restic') THEN
    PERFORM ccm.fail('invalid');
  END IF;
  INSERT INTO ccm.ops_restore_tests(at, mode, source, ok, rto_s, backup_age_s, data)
  VALUES (coalesce((_d->>'tested_at')::timestamptz, now()), _d->>'mode', _d->>'source', coalesce((_d->>'ok')::boolean, false),
          (_d->>'rto_s')::numeric, (_d->>'backup_age_s')::int,
          jsonb_strip_nulls(jsonb_build_object(
            'backup_file', left(_d->>'backup_file', 120), 'backup_taken_at', _d->'backup_taken_at',
            'backup_size_bytes', _d->'backup_size_bytes', 'steps_s', _d->'steps_s', 'checks', _d->'checks',
            'error', left(_d->>'error', 80), 'interval_last_s', _d->'interval_last_s', 'interval_median_s', _d->'interval_median_s',
            'interval_configured_s', _d->'interval_configured_s')))
  RETURNING id INTO i;
  DELETE FROM ccm.ops_restore_tests WHERE id < i - 500;
  RETURN i;
END $f$;

CREATE OR REPLACE FUNCTION ccm.ops_host_report(_d jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF _d IS NULL OR jsonb_typeof(_d) <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  INSERT INTO ccm.ops_host_state AS s (key, at, data) VALUES ('host', now(), _d)
  ON CONFLICT (key) DO UPDATE SET at = now(), data = excluded.data;
END $f$;

-- =====================================================================================================
-- Hilfen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ops_host() RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((SELECT s.data || jsonb_build_object('reported_at', s.at, 'age_s', extract(epoch FROM now() - s.at)::int)
                     FROM ccm.ops_host_state s WHERE s.key = 'host'), '{}'::jsonb) $f$;

-- Rang eines Bereichszustands (öffentliche Statusseite): höher = schlechter
CREATE OR REPLACE FUNCTION ccm.ops_status_rank(_s text) RETURNS int LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE _s WHEN 'major_outage' THEN 5 WHEN 'partial_outage' THEN 4 WHEN 'degraded' THEN 3 WHEN 'maintenance' THEN 2
                 WHEN 'operational' THEN 1 ELSE 0 END $f$;

-- Zustand der Mailserver aus dem Hostbericht (keine erfundenen Werte: fehlende Felder bleiben null)
CREATE OR REPLACE FUNCTION ccm.ops_mailservers_state(_configured boolean) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE h jsonb := ccm.ops_host(); items jsonb; st text;
BEGIN
  items := coalesce(h->'mailservers', '[]'::jsonb);
  IF jsonb_typeof(items) <> 'array' THEN items := '[]'::jsonb; END IF;
  IF NOT coalesce(_configured, false) AND NOT coalesce((h->>'mail_configured')::boolean, false) AND jsonb_array_length(items) = 0 THEN
    RETURN jsonb_build_object('status', 'not_configured', 'items', '[]'::jsonb, 'reported_at', h->'reported_at');
  END IF;
  SELECT CASE WHEN count(*) = 0 THEN 'unknown'
              WHEN bool_or(x->>'status' = 'down') THEN 'down'
              WHEN bool_or(x->>'status' IN ('degraded','stale','unknown')) THEN 'degraded'
              ELSE 'ok' END INTO st
    FROM jsonb_array_elements(items) x;
  IF h ? 'age_s' AND (h->>'age_s')::int > 900 THEN st := 'unknown'; END IF;
  RETURN jsonb_build_object('status', st, 'items', items, 'reported_at', h->'reported_at');
END $f$;

-- SMTP-Code aus einem Zustelltext (nur der Code, nie der Text): erweiterter Code bevorzugt, sonst dreistellig
CREATE OR REPLACE FUNCTION ccm.ops_smtp_code(_t text) RETURNS text LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT coalesce(substring(_t FROM '\m([245]\.[0-9]{1,3}\.[0-9]{1,3})\M'), substring(_t FROM '\m([245][0-9]{2})\M')) $f$;

-- =====================================================================================================
-- Betreiberansichten
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.admin_ops_system(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); h jsonb := ccm.ops_host(); probs text[] := '{}'; w record; s jsonb;
        lvl int := 0;   -- 0 ok, 1 degraded, 2 unknown (Hostbericht fehlt)
BEGIN
  SELECT max(last_seen) AS last_seen INTO w FROM ccm.worker_heartbeats;
  IF h = '{}'::jsonb THEN
    probs := array_append(probs, 'host_report_missing'); lvl := 2;
  ELSE
    IF (h->>'age_s')::int > 900 THEN probs := array_append(probs, 'host_report_stale'); lvl := greatest(lvl, 1); END IF;
    FOR s IN SELECT x FROM jsonb_array_elements(coalesce(h->'services', '[]'::jsonb)) x LOOP
      IF s->>'state' IS DISTINCT FROM 'running' THEN probs := array_append(probs, ('service_down:' || (s->>'name'))); lvl := greatest(lvl, 1);
      ELSIF s->>'health' = 'unhealthy' THEN probs := array_append(probs, ('service_unhealthy:' || (s->>'name'))); lvl := greatest(lvl, 1); END IF;
    END LOOP;
    IF (h#>>'{disk,root,used_pct}')::numeric >= 85 THEN probs := array_append(probs, 'disk_high'); lvl := greatest(lvl, 1); END IF;
    IF (h#>>'{cert,days_left}')::int < 21 THEN probs := array_append(probs, 'cert_expiring'); lvl := greatest(lvl, 1); END IF;
  END IF;
  IF w.last_seen IS NULL OR w.last_seen < now() - interval '5 minutes' THEN probs := array_append(probs, 'worker_stale'); lvl := greatest(lvl, 1); END IF;
  PERFORM ccm.op_log(op, 'view.ops_system', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN jsonb_build_object(
    'now', now(),
    'status', CASE lvl WHEN 0 THEN 'ok' WHEN 1 THEN 'degraded' ELSE 'unknown' END,
    'problems', to_jsonb(probs),
    'host', CASE WHEN h = '{}'::jsonb THEN NULL ELSE jsonb_build_object(
              'reported_at', h->'reported_at', 'age_s', h->'age_s', 'services', coalesce(h->'services', '[]'::jsonb),
              'disk', h->'disk', 'load', h->'load', 'memory', h->'memory', 'uptime_s', h->'uptime_s', 'cert', h->'cert',
              'version', h->'version') END,
    'database', jsonb_build_object(
              'schema_bytes', (SELECT coalesce(sum(pg_total_relation_size(c.oid)), 0) FROM pg_catalog.pg_class c
                                WHERE c.relnamespace = 'ccm'::regnamespace AND c.relkind IN ('r','m')),
              'size_bytes', h#>'{database,size_bytes}', 'connections', h#>'{database,connections}',
              'migrations', h#>'{database,migrations}', 'last_migration', h#>'{database,last_migration}',
              'server_version', current_setting('server_version_num')::int / 10000),
    'worker', jsonb_build_object('last_seen', w.last_seen,
              'age_s', CASE WHEN w.last_seen IS NULL THEN NULL ELSE extract(epoch FROM now() - w.last_seen)::int END));
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_ops_mailservers(_tok bytea, _configured boolean, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb := ccm.ops_mailservers_state(_configured);
BEGIN
  PERFORM ccm.op_log(op, 'view.ops_mailservers', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out || jsonb_build_object('recent_events', coalesce((
    SELECT jsonb_agg(jsonb_build_object('code', e.code, 'level', e.level, 'count', e.count, 'last_seen', e.last_seen)
                     ORDER BY e.last_seen DESC)
      FROM (SELECT * FROM ccm.ops_events WHERE component = 'mailserver' AND last_seen > now() - interval '24 hours'
             ORDER BY last_seen DESC LIMIT 50) e), '[]'::jsonb));
END $f$;

-- Speicher je Organisation (Anhänge, Medien, Postfächer); Datenbank gesamt und Sicherungen aus dem Hostbericht
CREATE OR REPLACE FUNCTION ccm.ops_org_storage(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'org_id', o.org_id, 'display_name', o.display_name, 'status', o.status, 'plan_id', o.plan_id,
    'storage_cap_bytes', p.storage_bytes,
    'attachments_bytes', (SELECT coalesce(sum(a.size), 0) FROM ccm.attachments a WHERE a.org_id = o.org_id),
    'attachments', (SELECT count(*) FROM ccm.attachments a WHERE a.org_id = o.org_id),
    'media_bytes', (SELECT coalesce(sum(m.size), 0) FROM ccm.media m WHERE m.org_id = o.org_id),
    'mailboxes', (SELECT count(*) FROM ccm.mailboxes b WHERE b.org_id = o.org_id AND b.status <> 'deleted'),
    'mailbox_quota_bytes', (SELECT coalesce(sum(b.quota_bytes), 0) FROM ccm.mailboxes b WHERE b.org_id = o.org_id AND b.status <> 'deleted'),
    'mailbox_used_bytes', (SELECT sum(b.used_bytes) FROM ccm.mailboxes b WHERE b.org_id = o.org_id AND b.status <> 'deleted'),
    'mailbox_usage_at', (SELECT min(b.usage_at) FROM ccm.mailboxes b WHERE b.org_id = o.org_id AND b.status <> 'deleted'))
  FROM ccm.orgs o JOIN ccm.plans p ON p.plan_id = o.plan_id WHERE o.org_id = _org $f$;

CREATE OR REPLACE FUNCTION ccm.admin_ops_storage(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); h jsonb := ccm.ops_host();
BEGIN
  PERFORM ccm.op_log(op, 'view.ops_storage', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN jsonb_build_object(
    'database', jsonb_build_object(
      'size_bytes', h#>'{database,size_bytes}',
      'schema_bytes', (SELECT coalesce(sum(pg_total_relation_size(c.oid)), 0) FROM pg_catalog.pg_class c
                        WHERE c.relnamespace = 'ccm'::regnamespace AND c.relkind IN ('r','m')),
      'largest_tables', (SELECT coalesce(jsonb_agg(jsonb_build_object('table', t.relname, 'bytes', t.b) ORDER BY t.b DESC), '[]'::jsonb)
                           FROM (SELECT c.relname, pg_total_relation_size(c.oid) AS b FROM pg_catalog.pg_class c
                                  WHERE c.relnamespace = 'ccm'::regnamespace AND c.relkind = 'r'
                                  ORDER BY 2 DESC LIMIT 10) t)),
    'backups', jsonb_build_object('dir_bytes', h#>'{backups,dir_bytes}', 'encrypted_bytes', h#>'{backups,encrypted_bytes}',
                                  'plain_files', h#>'{backups,plain_files}'),
    'reported_at', h->'reported_at',
    'items', (SELECT coalesce(jsonb_agg(ccm.ops_org_storage(o.org_id) ORDER BY o.org_id), '[]'::jsonb)
                FROM ccm.orgs o WHERE o.status <> 'ended'));
END $f$;

-- Speicher einer Organisation je Postfach. Adressen nur für operator_admin/operator_support (wie Mitgliederlisten in 090).
CREATE OR REPLACE FUNCTION ccm.admin_ops_org_storage(_tok bytea, _org text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb := ccm.ops_org_storage(_org);
        see boolean := op.role IN ('operator_admin','operator_support');
BEGIN
  IF out IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'view.ops_org_storage', _org, 'org', _org, '{}'::jsonb, NULL, _ip);
  RETURN out || jsonb_build_object('mailbox_items', coalesce((
    SELECT jsonb_agg(jsonb_build_object(
             'mailbox_id', b.mailbox_id, 'address', CASE WHEN see THEN b.address END, 'domain', d.domain, 'kind', b.kind,
             'status', b.status, 'quota_bytes', b.quota_bytes, 'used_bytes', b.used_bytes, 'usage_at', b.usage_at,
             'used_ratio', CASE WHEN b.used_bytes IS NULL THEN NULL ELSE round(b.used_bytes::numeric / b.quota_bytes, 4) END,
             'sync_state', b.sync_state) ORDER BY d.domain, b.local_part)
      FROM ccm.mailboxes b JOIN ccm.mail_domains d ON d.domain_id = b.domain_id
     WHERE b.org_id = _org AND b.status <> 'deleted'), '[]'::jsonb));
END $f$;

-- Postfachdiagnose: Abgleich, Quota, Domainprüfung, letzte Zustellfehler des Postfachinhabers (nur Zeit, Empfängerdomain, Code)
CREATE OR REPLACE FUNCTION ccm.admin_ops_mailbox(_tok bytea, _mailbox uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); b ccm.mailboxes; d ccm.mail_domains;
        see boolean := op.role IN ('operator_admin','operator_support'); fails jsonb;
BEGIN
  SELECT * INTO b FROM ccm.mailboxes x WHERE x.mailbox_id = _mailbox AND x.status <> 'deleted';
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO d FROM ccm.mail_domains x WHERE x.domain_id = b.domain_id;
  IF b.owner_user_id IS NOT NULL THEN
    SELECT coalesce(jsonb_agg(jsonb_build_object('at', r.updated_at, 'recipient_domain', split_part(r.email_norm, '@', 2),
                                                 'status', r.status, 'smtp_code', ccm.ops_smtp_code(r.detail))
                              ORDER BY r.updated_at DESC), '[]'::jsonb) INTO fails
      FROM (SELECT mr.updated_at, mr.email_norm, mr.status, mr.detail
              FROM ccm.message_recipients mr JOIN ccm.messages m ON m.message_id = mr.message_id
             WHERE mr.org_id = b.org_id AND m.created_by = b.owner_user_id AND mr.status IN ('bounced','failed','complained','delayed')
               AND mr.updated_at > now() - interval '30 days'
             ORDER BY mr.updated_at DESC LIMIT 20) r;
  END IF;
  PERFORM ccm.op_log(op, 'view.ops_mailbox', b.org_id, 'mailbox', b.mailbox_id::text, '{}'::jsonb, NULL, _ip);
  RETURN jsonb_build_object(
    'mailbox_id', b.mailbox_id, 'org_id', b.org_id, 'address', CASE WHEN see THEN b.address END, 'domain', d.domain,
    'kind', b.kind, 'status', b.status,
    'quota', jsonb_build_object('quota_bytes', b.quota_bytes, 'used_bytes', b.used_bytes, 'usage_at', b.usage_at,
                                'used_ratio', CASE WHEN b.used_bytes IS NULL THEN NULL ELSE round(b.used_bytes::numeric / b.quota_bytes, 4) END),
    'sync', jsonb_build_object('state', b.sync_state, 'attempts', b.sync_attempts, 'next_attempt_at', b.next_attempt_at,
                               'last_error', b.last_error, 'synced_at', b.mailcow_synced_at),
    'domain_state', jsonb_build_object('status', d.status, 'sync_state', d.sync_state, 'last_check_at', d.last_check_at,
                                       'last_check_overall', d.last_check_overall),
    'forwarding', cardinality(b.forward_to) > 0,
    'delivery_failures', jsonb_build_object('source', CASE WHEN b.owner_user_id IS NULL THEN 'not_attributable' ELSE 'platform_sending' END,
                                            'items', coalesce(fails, '[]'::jsonb)),
    'mailserver', ccm.ops_mailservers_state(NULL)->>'status');
END $f$;

-- Sicherungen und Wiederherstellungstests (Ziel nur als Art, keine Hostnamen)
CREATE OR REPLACE FUNCTION ccm.admin_ops_backups(_tok bytea, _limit int, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); n int := least(greatest(coalesce(_limit, 30), 1), 200);
        last_ok ccm.ops_backups; last_any ccm.ops_backups; last_ext ccm.ops_backups; rt ccm.ops_restore_tests;
        rt_app ccm.ops_restore_tests; probs text[] := '{}'; bj jsonb; h jsonb := ccm.ops_host();
BEGIN
  SELECT * INTO last_any FROM ccm.ops_backups ORDER BY id DESC LIMIT 1;
  SELECT * INTO last_ok FROM ccm.ops_backups WHERE ok ORDER BY id DESC LIMIT 1;
  SELECT * INTO last_ext FROM ccm.ops_backups WHERE external_status = 'ok' ORDER BY id DESC LIMIT 1;
  SELECT * INTO rt FROM ccm.ops_restore_tests ORDER BY id DESC LIMIT 1;
  SELECT * INTO rt_app FROM ccm.ops_restore_tests WHERE mode IN ('app','all') AND ok ORDER BY id DESC LIMIT 1;
  IF last_ok.id IS NULL THEN probs := array_append(probs, 'no_successful_backup');
  ELSIF last_ok.at < now() - interval '26 hours' THEN probs := array_append(probs, 'backup_stale'); END IF;
  IF last_any.id IS NOT NULL AND NOT last_any.ok THEN probs := array_append(probs, 'last_backup_failed'); END IF;
  IF last_any.id IS NOT NULL AND last_any.external_status = 'not_configured' THEN probs := array_append(probs, 'external_not_configured');
  ELSIF last_any.id IS NOT NULL AND last_any.external_status <> 'ok' THEN probs := array_append(probs, 'external_failed'); END IF;
  IF rt.id IS NULL THEN probs := array_append(probs, 'no_restore_test');
  ELSIF NOT rt.ok THEN probs := array_append(probs, 'restore_test_failed');
  ELSIF rt.at < now() - interval '8 days' THEN probs := array_append(probs, 'restore_test_stale'); END IF;
  bj := (SELECT coalesce(jsonb_agg(jsonb_build_object(
            'id', x.id, 'at', x.at, 'kind', x.kind, 'ok', x.ok, 'started_at', x.started_at, 'duration_s', x.duration_s,
            'size_bytes', x.size_bytes, 'file', x.data->>'file', 'sha256', x.data->>'sha256', 'dump_entries', x.data->'dump_entries',
            'local', jsonb_build_object('status', x.local_status, 'encrypted', true, 'check', x.data#>'{local,check}'),
            'external', jsonb_build_object('status', x.external_status, 'kind', x.external_kind, 'check', x.data#>'{external,check}'))
          ORDER BY x.id DESC), '[]'::jsonb)
           FROM (SELECT * FROM ccm.ops_backups ORDER BY id DESC LIMIT n) x);
  PERFORM ccm.op_log(op, 'view.ops_backups', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN jsonb_build_object(
    'status', CASE WHEN probs && ARRAY['no_successful_backup','backup_stale','last_backup_failed','restore_test_failed']::text[]
                   THEN 'error' WHEN cardinality(probs) > 0 THEN 'warning' ELSE 'ok' END,
    'problems', to_jsonb(probs),
    'last_success', CASE WHEN last_ok.id IS NULL THEN NULL ELSE jsonb_build_object(
                      'at', last_ok.at, 'kind', last_ok.kind, 'duration_s', last_ok.duration_s, 'size_bytes', last_ok.size_bytes,
                      'age_s', extract(epoch FROM now() - last_ok.at)::int) END,
    'targets', jsonb_build_array(
                 jsonb_build_object('type', 'local', 'encrypted', true, 'status', coalesce(last_any.local_status, 'unknown'),
                                    'last_success_at', last_ok.at),
                 jsonb_build_object('type', 'external', 'kind', coalesce(last_any.external_kind, 'none'),
                                    'configured', coalesce(last_any.external_status, 'not_configured') <> 'not_configured',
                                    'encrypted', true, 'status', coalesce(last_any.external_status, 'not_configured'),
                                    'last_success_at', last_ext.at)),
    'schedule', jsonb_build_object('interval_s', 86400, 'cron_utc', '17 3 * * *', 'restore_test_cron_utc', '47 4 * * 0',
                                   'retention', coalesce(last_ok.data->'retention', '{}'::jsonb)),
    'storage', jsonb_build_object('dir_bytes', h#>'{backups,dir_bytes}', 'encrypted_bytes', h#>'{backups,encrypted_bytes}'),
    'restore_test', CASE WHEN rt.id IS NULL THEN NULL ELSE jsonb_build_object(
                      'at', rt.at, 'mode', rt.mode, 'source', rt.source, 'ok', rt.ok, 'error', rt.data->>'error',
                      'rto_s', rt.rto_s, 'db_rto_s', coalesce(rt.data#>'{steps_s,db_rto}', rt.data#>'{steps_s,verified}'),
                      'backup_age_s', rt.backup_age_s, 'rpo_s', greatest(coalesce(rt.backup_age_s, 0), 86400),
                      'checks', rt.data->'checks', 'steps_s', rt.data->'steps_s') END,
    'last_app_restore', CASE WHEN rt_app.id IS NULL THEN NULL ELSE jsonb_build_object('at', rt_app.at, 'rto_s', rt_app.rto_s) END,
    'restore_tests', (SELECT coalesce(jsonb_agg(jsonb_build_object('id', t.id, 'at', t.at, 'mode', t.mode, 'source', t.source,
                                                                   'ok', t.ok, 'rto_s', t.rto_s, 'backup_age_s', t.backup_age_s,
                                                                   'error', t.data->>'error') ORDER BY t.id DESC), '[]'::jsonb)
                        FROM (SELECT * FROM ccm.ops_restore_tests ORDER BY id DESC LIMIT 20) t),
    'items', bj);
END $f$;

-- =====================================================================================================
-- Systemmeldungen (170) erweitert: Störungen/Wartungen. Gleiche Signaturen, bisherige Felder unverändert.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ops_notice_json(_n ccm.system_notices) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT to_jsonb(_n) || jsonb_build_object('updates', coalesce((
    SELECT jsonb_agg(jsonb_build_object('id', u.id, 'at', u.at, 'status', u.status, 'public_message', u.public_message,
                                        'internal_note', u.internal_note, 'operator_id', u.operator_id) ORDER BY u.at, u.id)
      FROM ccm.system_notice_updates u WHERE u.notice_id = _n.notice_id), '[]'::jsonb)) $f$;

CREATE OR REPLACE FUNCTION ccm.admin_notices(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(ccm.ops_notice_json(n) ORDER BY n.created_at DESC), '[]'::jsonb) INTO out FROM ccm.system_notices n;
  PERFORM ccm.op_log(op, 'view.notices', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Status prüfen und Folgen setzen (abgeschlossen → resolved_at, für Mandanten ausgeblendet; wieder offen → resolved_at leer)
CREATE OR REPLACE FUNCTION ccm.ops_notice_status(_n ccm.system_notices, _status text) RETURNS ccm.system_notices
LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF (_n.kind = 'incident' AND _status NOT IN ('investigating','identified','monitoring','resolved'))
     OR (_n.kind = 'maintenance' AND _status NOT IN ('scheduled','in_progress','completed','cancelled'))
     OR (_n.kind = 'notice' AND _status IS NOT NULL) OR (_n.kind <> 'notice' AND _status IS NULL) THEN
    PERFORM ccm.fail('invalid', '{"fields": {"status": "invalid"}}');
  END IF;
  IF _status IN ('resolved','completed','cancelled') THEN
    IF _n.status IS DISTINCT FROM _status THEN _n.resolved_at := now(); _n.active := false; END IF;
  ELSE
    _n.resolved_at := NULL;
  END IF;
  _n.status := _status;
  RETURN _n;
END $f$;

-- _id NULL = anlegen. _d: wie 170 (title, body, severity, org_ids, starts_at, ends_at, active) und neu: kind, status, components,
-- public, internal_notes, window_starts_at, window_ends_at, security_incident_id, update_message (öffentliche Fortschrittsmeldung)
CREATE OR REPLACE FUNCTION ccm.admin_notice_put(_tok bytea, _id uuid, _d jsonb, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); n ccm.system_notices; orgs text[]; bad text[]; old_status text;
        comps text[]; msg text;
BEGIN
  IF _id IS NOT NULL THEN
    SELECT * INTO n FROM ccm.system_notices x WHERE x.notice_id = _id FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    IF _d ? 'kind' AND _d->>'kind' IS DISTINCT FROM n.kind THEN PERFORM ccm.fail('invalid', '{"fields": {"kind": "immutable"}}'); END IF;
  ELSE
    n.kind := coalesce(_d->>'kind', 'notice');
    IF n.kind NOT IN ('notice','incident','maintenance') THEN PERFORM ccm.fail('invalid', '{"fields": {"kind": "invalid"}}'); END IF;
    n.components := '{}'; n.public := false;
  END IF;
  old_status := n.status;
  IF _id IS NULL OR _d ? 'title' THEN n.title := ccm.op_text(_d->>'title', 1, 120, 'title'); END IF;
  IF _id IS NULL OR _d ? 'body' THEN n.body := coalesce(ccm.op_text(coalesce(_d->>'body', ''), 0, 2000, 'body'), ''); END IF;
  IF _id IS NULL OR _d ? 'severity' THEN
    IF coalesce(_d->>'severity', '') NOT IN ('info','warning','critical') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"severity": "invalid"}}');
    END IF;
    n.severity := _d->>'severity';
  END IF;
  IF _id IS NULL OR _d ? 'org_ids' THEN
    IF _d->'org_ids' IS NULL OR jsonb_typeof(_d->'org_ids') = 'null' THEN
      n.org_ids := NULL;
    ELSIF jsonb_typeof(_d->'org_ids') <> 'array' OR jsonb_array_length(_d->'org_ids') NOT BETWEEN 1 AND 100 THEN
      PERFORM ccm.fail('invalid', '{"fields": {"org_ids": "invalid"}}');
    ELSE
      orgs := ARRAY(SELECT DISTINCT x FROM jsonb_array_elements_text(_d->'org_ids') x ORDER BY 1);
      bad := ARRAY(SELECT x FROM unnest(orgs) x WHERE NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = x));
      IF cardinality(bad) > 0 THEN PERFORM ccm.fail('invalid', '{"fields": {"org_ids": "unknown_org"}}'); END IF;
      n.org_ids := orgs;
    END IF;
  END IF;
  BEGIN
    IF _id IS NULL OR _d ? 'starts_at' THEN n.starts_at := coalesce((_d->>'starts_at')::timestamptz, now()); END IF;
    IF _id IS NULL OR _d ? 'ends_at' THEN n.ends_at := (_d->>'ends_at')::timestamptz; END IF;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow OR invalid_text_representation THEN
    PERFORM ccm.fail('invalid', '{"fields": {"starts_at": "invalid"}}');
  END;
  IF n.ends_at IS NOT NULL AND n.ends_at <= n.starts_at THEN PERFORM ccm.fail('invalid', '{"fields": {"ends_at": "invalid"}}'); END IF;
  BEGIN
    IF _d ? 'window_starts_at' THEN n.window_starts_at := (_d->>'window_starts_at')::timestamptz; END IF;
    IF _d ? 'window_ends_at' THEN n.window_ends_at := (_d->>'window_ends_at')::timestamptz; END IF;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow OR invalid_text_representation THEN
    PERFORM ccm.fail('invalid', '{"fields": {"window_starts_at": "invalid"}}');
  END;
  IF n.window_ends_at IS NOT NULL AND n.window_starts_at IS NOT NULL AND n.window_ends_at <= n.window_starts_at THEN
    PERFORM ccm.fail('invalid', '{"fields": {"window_ends_at": "invalid"}}');
  END IF;
  IF (n.window_starts_at IS NOT NULL OR n.window_ends_at IS NOT NULL) AND n.kind <> 'maintenance' THEN
    PERFORM ccm.fail('invalid', '{"fields": {"window_starts_at": "maintenance_only"}}');
  END IF;
  IF _id IS NULL OR _d ? 'active' THEN
    IF _d ? 'active' AND jsonb_typeof(_d->'active') <> 'boolean' THEN PERFORM ccm.fail('invalid', '{"fields": {"active": "invalid"}}'); END IF;
    n.active := coalesce((_d->>'active')::boolean, coalesce(n.active, true));
  END IF;
  IF _d ? 'components' THEN
    IF jsonb_typeof(_d->'components') <> 'array' THEN PERFORM ccm.fail('invalid', '{"fields": {"components": "invalid"}}'); END IF;
    comps := ARRAY(SELECT DISTINCT x FROM jsonb_array_elements_text(_d->'components') x ORDER BY 1);
    IF NOT comps <@ ARRAY['sending','mailboxes','webmail','api']::text[] THEN
      PERFORM ccm.fail('invalid', '{"fields": {"components": "invalid"}}');
    END IF;
    n.components := comps;
  END IF;
  IF _d ? 'public' THEN
    IF jsonb_typeof(_d->'public') <> 'boolean' THEN PERFORM ccm.fail('invalid', '{"fields": {"public": "invalid"}}'); END IF;
    n.public := (_d->>'public')::boolean;
  END IF;
  IF n.public AND n.org_ids IS NOT NULL THEN PERFORM ccm.fail('invalid', '{"fields": {"public": "targeted_notice"}}'); END IF;
  IF _d ? 'internal_notes' THEN
    n.internal_notes := CASE WHEN jsonb_typeof(_d->'internal_notes') = 'null' THEN NULL
                             ELSE ccm.op_text(_d->>'internal_notes', 0, 5000, 'internal_notes') END;
  END IF;
  IF _d ? 'security_incident_id' THEN
    BEGIN
      n.security_incident_id := (_d->>'security_incident_id')::uuid;
    EXCEPTION WHEN invalid_text_representation THEN
      PERFORM ccm.fail('invalid', '{"fields": {"security_incident_id": "invalid"}}');
    END;
  END IF;
  IF _d ? 'status' OR (_id IS NULL AND n.kind <> 'notice') THEN
    n := ccm.ops_notice_status(n, coalesce(_d->>'status', CASE n.kind WHEN 'incident' THEN 'investigating'
                                                                       WHEN 'maintenance' THEN 'scheduled' END));
  END IF;
  msg := nullif(btrim(coalesce(_d->>'update_message', '')), '');
  IF msg IS NOT NULL THEN msg := ccm.op_text(msg, 1, 2000, 'update_message'); END IF;
  IF _id IS NULL THEN
    INSERT INTO ccm.system_notices(title, body, severity, org_ids, starts_at, ends_at, active, created_by, kind, status, components,
                                   public, internal_notes, window_starts_at, window_ends_at, resolved_at, security_incident_id)
    VALUES (n.title, n.body, n.severity, n.org_ids, n.starts_at, n.ends_at, n.active, 'operator:' || op.operator_id::text, n.kind,
            n.status, n.components, n.public, n.internal_notes, n.window_starts_at, n.window_ends_at, n.resolved_at,
            n.security_incident_id)
    RETURNING * INTO n;
  ELSE
    UPDATE ccm.system_notices x SET title = n.title, body = n.body, severity = n.severity, org_ids = n.org_ids,
           starts_at = n.starts_at, ends_at = n.ends_at, active = n.active, updated_at = now(), status = n.status,
           components = n.components, public = n.public, internal_notes = n.internal_notes, window_starts_at = n.window_starts_at,
           window_ends_at = n.window_ends_at, resolved_at = n.resolved_at, security_incident_id = n.security_incident_id
     WHERE x.notice_id = _id RETURNING * INTO n;
  END IF;
  IF n.kind <> 'notice' AND (old_status IS DISTINCT FROM n.status OR msg IS NOT NULL) THEN
    INSERT INTO ccm.system_notice_updates(notice_id, status, public_message, operator_id)
    VALUES (n.notice_id, n.status, msg, op.operator_id);
  END IF;
  PERFORM ccm.op_log(op, CASE WHEN _id IS NULL THEN 'notice.created' ELSE 'notice.updated' END, NULL, 'notice', n.notice_id::text,
                     jsonb_build_object('severity', n.severity, 'targeted', n.org_ids IS NOT NULL, 'kind', n.kind, 'status', n.status,
                                        'public', n.public), NULL, _ip);
  RETURN ccm.ops_notice_json(n);
END $f$;

-- Fortschritt einer Störung/Wartung (operator_admin, Pflichtgrund): neuer Status und/oder öffentliche Mitteilung und/oder interne Notiz
CREATE OR REPLACE FUNCTION ccm.admin_notice_add_update(_tok bytea, _id uuid, _status text, _message text, _internal text,
                                                       _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); n ccm.system_notices; rsn text := ccm.op_text(_reason, 5, 500, 'reason');
        msg text := nullif(btrim(coalesce(_message, '')), ''); note text := nullif(btrim(coalesce(_internal, '')), '');
BEGIN
  SELECT * INTO n FROM ccm.system_notices x WHERE x.notice_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF n.kind = 'notice' THEN PERFORM ccm.fail('invalid', '{"fields": {"notice_id": "not_incident_or_maintenance"}}'); END IF;
  IF _status IS NULL AND msg IS NULL AND note IS NULL THEN PERFORM ccm.fail('invalid', '{"fields": {"message": "required"}}'); END IF;
  IF msg IS NOT NULL THEN msg := ccm.op_text(msg, 1, 2000, 'message'); END IF;
  IF note IS NOT NULL THEN note := ccm.op_text(note, 1, 5000, 'internal_note'); END IF;
  IF _status IS NOT NULL THEN
    n := ccm.ops_notice_status(n, _status);
    UPDATE ccm.system_notices x SET status = n.status, resolved_at = n.resolved_at, active = n.active, updated_at = now()
     WHERE x.notice_id = _id RETURNING * INTO n;
  ELSE
    UPDATE ccm.system_notices x SET updated_at = now() WHERE x.notice_id = _id RETURNING * INTO n;
  END IF;
  INSERT INTO ccm.system_notice_updates(notice_id, status, public_message, internal_note, operator_id)
  VALUES (_id, n.status, msg, note, op.operator_id);
  PERFORM ccm.op_log(op, 'notice.progress', NULL, 'notice', _id::text,
                     jsonb_build_object('reason', rsn, 'status', n.status, 'public_message', msg IS NOT NULL), NULL, _ip);
  RETURN ccm.ops_notice_json(n);
END $f$;
CREATE OR REPLACE FUNCTION ccm.ops_dns_none() RETURNS jsonb LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('spf', NULL, 'dkim', NULL, 'dmarc', NULL, 'mx', NULL, 'checked_at', NULL, 'source', NULL) $f$;


-- Domainübersicht (170) erweitert um den DNS-Prüfstand je Domain (SPF/DKIM/DMARC/MX aus bestehender Prüflogik):
-- Versanddomains aus ccm.domain_checks (090), Postfach-Domains aus der letzten ccm.mail_domain_checks-Prüfung (110, dnscheck.py).
CREATE OR REPLACE FUNCTION ccm.admin_domain_overview(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(d ORDER BY d->>'domain', d->>'kind'), '[]'::jsonb) INTO out FROM (
    SELECT jsonb_build_object('kind', 'sending', 'id', s.sender_id, 'org_id', s.org_id, 'org_display_name', o.display_name,
                              'domain', s.domain, 'status', s.domain_status, 'purpose', 'marketing_and_regular',
                              'sync_state', NULL, 'created_at', s.created_at,
                              'dns', coalesce((SELECT jsonb_build_object('spf', c.spf, 'dkim', c.dkim, 'dmarc', c.dmarc, 'mx', NULL,
                                                                'checked_at', c.checked_at, 'source', c.source)
                                        FROM ccm.domain_checks c WHERE c.sender_id = s.sender_id ORDER BY c.checked_at DESC LIMIT 1), ccm.ops_dns_none())) AS d
      FROM ccm.sender_identities s JOIN ccm.orgs o ON o.org_id = s.org_id
    UNION ALL
    SELECT jsonb_build_object('kind', 'mail', 'id', m.domain_id, 'org_id', m.org_id, 'org_display_name', o.display_name,
                              'domain', m.domain, 'status', m.status, 'purpose', m.purpose, 'sync_state', m.sync_state,
                              'last_check', m.last_check_overall, 'created_at', m.created_at,
                              'dns', coalesce((SELECT jsonb_build_object(
                                         'spf', (SELECT r->>'status' FROM jsonb_array_elements(k.results) r WHERE r->>'key' = 'spf' LIMIT 1),
                                         'dkim', (SELECT r->>'status' FROM jsonb_array_elements(k.results) r WHERE r->>'key' = 'dkim' LIMIT 1),
                                         'dmarc', (SELECT r->>'status' FROM jsonb_array_elements(k.results) r WHERE r->>'key' = 'dmarc' LIMIT 1),
                                         'mx', (SELECT r->>'status' FROM jsonb_array_elements(k.results) r WHERE r->>'key' = 'mx' LIMIT 1),
                                         'checked_at', k.checked_at, 'source', 'dnscheck')
                                        FROM ccm.mail_domain_checks k WHERE k.domain_id = m.domain_id AND k.kind = 'full'
                                       ORDER BY k.checked_at DESC LIMIT 1), ccm.ops_dns_none()))
      FROM ccm.mail_domains m JOIN ccm.orgs o ON o.org_id = m.org_id WHERE m.deleted_at IS NULL) x(d);
  PERFORM ccm.op_log(op, 'view.domain_overview', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- =====================================================================================================
-- Öffentliche Statusdaten (GET /api/public/status, statische Statusseite). Bereiche exakt: sending, mailboxes, webmail, api.
-- Zustände: operational | degraded | partial_outage | major_outage | maintenance | not_available (Bereich nicht angeboten).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ops_public_status(_mail_configured boolean, _webmail_configured boolean) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE st jsonb := '{}'::jsonb; c text; s text; ms text; beat timestamptz; due int; r record; overall text := 'operational';
        open_n ccm.system_notices[];
BEGIN
  -- automatisch erkannt
  SELECT max(last_seen) INTO beat FROM ccm.worker_heartbeats;
  SELECT extract(epoch FROM now() - min(j.next_attempt_at))::int INTO due FROM ccm.send_jobs j
   WHERE j.status = 'queued' AND j.next_attempt_at <= now();
  st := st || jsonb_build_object('api', 'operational');
  st := st || jsonb_build_object('sending', CASE WHEN beat IS NULL OR beat < now() - interval '10 minutes' THEN 'major_outage'
                                                 WHEN coalesce(due, 0) > 1800 THEN 'partial_outage'
                                                 WHEN coalesce(due, 0) > 900 THEN 'degraded' ELSE 'operational' END);
  ms := ccm.ops_mailservers_state(_mail_configured)->>'status';
  s := CASE ms WHEN 'not_configured' THEN 'not_available' WHEN 'down' THEN 'major_outage' WHEN 'degraded' THEN 'degraded'
               ELSE 'operational' END;
  st := st || jsonb_build_object('mailboxes', s);
  st := st || jsonb_build_object('webmail', CASE WHEN NOT coalesce(_webmail_configured, false) OR ms = 'not_configured'
                                                 THEN 'not_available' ELSE s END);
  -- öffentliche Störungen/Wartungen überschreiben (schlechtester Zustand gewinnt)
  FOR r IN SELECT n.* FROM ccm.system_notices n
            WHERE n.public AND n.org_ids IS NULL AND n.kind IN ('incident','maintenance')
              AND n.status IN ('investigating','identified','monitoring','in_progress')
               OR (n.public AND n.org_ids IS NULL AND n.kind = 'maintenance' AND n.status = 'scheduled'
                   AND n.window_starts_at <= now() AND (n.window_ends_at IS NULL OR n.window_ends_at > now())) LOOP
    s := CASE WHEN r.kind = 'maintenance' THEN 'maintenance'
              WHEN r.status = 'monitoring' THEN 'degraded'
              WHEN r.severity = 'critical' THEN 'major_outage' WHEN r.severity = 'warning' THEN 'partial_outage' ELSE 'degraded' END;
    FOREACH c IN ARRAY CASE WHEN cardinality(r.components) = 0 THEN ARRAY['sending','mailboxes','webmail','api'] ELSE r.components END LOOP
      IF st->>c <> 'not_available' AND ccm.ops_status_rank(s) > ccm.ops_status_rank(st->>c) THEN
        st := st || jsonb_build_object(c, s);
      END IF;
    END LOOP;
  END LOOP;
  FOREACH c IN ARRAY ARRAY['sending','mailboxes','webmail','api'] LOOP
    IF ccm.ops_status_rank(st->>c) > ccm.ops_status_rank(overall) THEN overall := st->>c; END IF;
  END LOOP;
  RETURN jsonb_build_object(
    'schema', 1,
    'generated_at', date_trunc('second', now()),
    'status', overall,
    'components', st,
    'incidents', coalesce((SELECT jsonb_agg(jsonb_build_object(
                     'id', n.notice_id, 'title', n.title, 'message', n.body, 'status', n.status, 'severity', n.severity,
                     'components', to_jsonb(n.components), 'started_at', n.starts_at, 'updated_at', n.updated_at,
                     'resolved_at', n.resolved_at,
                     'updates', coalesce((SELECT jsonb_agg(jsonb_build_object('at', u.at, 'status', u.status, 'message', u.public_message)
                                                           ORDER BY u.at DESC)
                                            FROM (SELECT * FROM ccm.system_notice_updates u0
                                                   WHERE u0.notice_id = n.notice_id AND u0.public_message IS NOT NULL
                                                   ORDER BY u0.at DESC LIMIT 10) u), '[]'::jsonb))
                     ORDER BY n.starts_at DESC)
                   FROM ccm.system_notices n
                  WHERE n.public AND n.org_ids IS NULL AND n.kind = 'incident'
                    AND (n.status <> 'resolved' OR n.resolved_at > now() - interval '24 hours')), '[]'::jsonb),
    'maintenance', coalesce((SELECT jsonb_agg(jsonb_build_object(
                     'id', n.notice_id, 'title', n.title, 'message', n.body, 'status', n.status,
                     'components', to_jsonb(n.components), 'starts_at', n.window_starts_at, 'ends_at', n.window_ends_at)
                     ORDER BY n.window_starts_at NULLS LAST)
                   FROM ccm.system_notices n
                  WHERE n.public AND n.org_ids IS NULL AND n.kind = 'maintenance'
                    AND (n.status IN ('scheduled','in_progress') OR (n.status = 'completed' AND n.resolved_at > now() - interval '24 hours'))),
                   '[]'::jsonb));
END $f$;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
REVOKE ALL ON FUNCTION
  ccm.ops_backup_report(jsonb), ccm.ops_restore_report(jsonb), ccm.ops_host_report(jsonb), ccm.ops_host(), ccm.ops_status_rank(text),
  ccm.ops_mailservers_state(boolean), ccm.ops_smtp_code(text), ccm.admin_ops_system(bytea, inet),
  ccm.admin_ops_mailservers(bytea, boolean, inet), ccm.ops_org_storage(text), ccm.admin_ops_storage(bytea, inet),
  ccm.admin_ops_org_storage(bytea, text, inet), ccm.admin_ops_mailbox(bytea, uuid, inet), ccm.admin_ops_backups(bytea, int, inet),
  ccm.ops_notice_json(ccm.system_notices), ccm.ops_notice_status(ccm.system_notices, text),
  ccm.admin_notice_add_update(bytea, uuid, text, text, text, text, inet), ccm.ops_public_status(boolean, boolean)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  ccm.admin_ops_system(bytea, inet), ccm.admin_ops_mailservers(bytea, boolean, inet), ccm.admin_ops_storage(bytea, inet),
  ccm.admin_ops_org_storage(bytea, text, inet), ccm.admin_ops_mailbox(bytea, uuid, inet), ccm.admin_ops_backups(bytea, int, inet),
  ccm.admin_notice_add_update(bytea, uuid, text, text, text, text, inet), ccm.ops_public_status(boolean, boolean)
TO ccm_app;
RESET ROLE;
