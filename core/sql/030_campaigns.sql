-- RyhCC Mail – Strang Kampagnen/Planung: geplanter Versand regulärer Nachrichten, Newsletter-Kampagnen, Statistik.
--
-- Grundsätze
-- - Reguläre Nachrichten bleiben unverändert: ccm.enqueue_message prüft weiter alles (Marketing bleibt dort gesperrt).
--   Geplanter Versand ist nur eine Hülle (ccm.enqueue_message_at), die danach send_jobs.not_before setzt.
--   Die Reservierung im Verbrauchsbuch zählt zum Zeitpunkt des Einreihens (nicht am Versandtag).
-- - Newsletter laufen getrennt über ccm.campaigns und ccm.enqueue_campaign. Versand nur, wenn
--   orgs.marketing_enabled (Betreiberschalter, Standard false), Einwilligung 'granted' je Empfänger, nicht gesperrt
--   (scope all/marketing), Impressum (legal_name + legal_address) vorhanden. Kopfzeilen List-Unsubscribe (One-Click),
--   sichtbarer Abmeldelink und Impressum setzt der Worker (ccm/w_campaigns.py).
-- - Aufwärmstufe, Tages-/Monatslimit und Stundenlimit gelten gemeinsam für Nachrichten und Kampagnen (usage_ledger,
--   claim_jobs). Ist die Zielgruppe größer als das Tageslimit, wird der Versand abgelehnt (limit_reached mit Details);
--   es wird nicht automatisch über mehrere Tage verteilt.
-- - Keine Öffnungs-/Klickmessung (Datenschutz). Statistik nur aus Zustellereignissen, Sperrliste und Einwilligungen.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['campaigns.read','campaigns.write','campaigns.send','stats.read']),
  ('admin',  ARRAY['campaigns.read','campaigns.write','campaigns.send','stats.read']),
  ('sender', ARRAY['campaigns.read','campaigns.write','stats.read']),
  ('viewer', ARRAY['campaigns.read','stats.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Kampagnen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.campaigns (
  campaign_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
  subject text NOT NULL DEFAULT '' CHECK (length(subject) <= 250 AND subject !~ '[\r\n]'),
  preheader text NOT NULL DEFAULT '' CHECK (length(preheader) <= 200 AND preheader !~ '[\r\n]'),
  body_html text NOT NULL DEFAULT '' CHECK (length(body_html) <= 200000),            -- bereinigt (nh3)
  -- optionale Sprachfassungen {"de": {"subject","preheader","body_html"}, "vi": {...}}; Auswahl nach contacts.locale
  locale_variants jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(locale_variants) = 'object' AND octet_length(locale_variants::text) <= 700000),
  sender_id uuid REFERENCES ccm.sender_identities(sender_id),                         -- NULL = Standardabsender
  audience_group_ids uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(audience_group_ids) <= 50),
  audience_tags text[] NOT NULL DEFAULT '{}' CHECK (cardinality(audience_tags) <= 20),
  template_id uuid,                                                                    -- Herkunft (ohne FK, Strang Postfach)
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','scheduled','sending','sent','cancelled','paused')),
  version int NOT NULL DEFAULT 1,
  scheduled_at timestamptz, scheduled_by uuid,
  confirmed_count int,                                                                 -- bestätigte Empfängerzahl
  idempotency_key uuid, idempotency_fingerprint bytea,
  queued_by uuid, started_at timestamptz, finished_at timestamptz,
  paused_reason text CHECK (length(paused_reason) <= 100),
  last_error jsonb,                                                                    -- z. B. geplanter Start abgelehnt
  stats jsonb NOT NULL DEFAULT '{}'::jsonb, stats_at timestamptz,                      -- Zwischenspeicher (Worker)
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (status <> 'scheduled' OR (scheduled_at IS NOT NULL AND scheduled_by IS NOT NULL AND confirmed_count IS NOT NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS campaigns_idem ON ccm.campaigns(org_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS campaigns_due ON ccm.campaigns(scheduled_at) WHERE status = 'scheduled';
CREATE INDEX IF NOT EXISTS campaigns_list ON ccm.campaigns(org_id, updated_at DESC, campaign_id DESC);

ALTER TABLE ccm.campaigns ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.campaigns FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant ON ccm.campaigns;
CREATE POLICY tenant ON ccm.campaigns USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org());
DROP POLICY IF EXISTS system ON ccm.campaigns;
CREATE POLICY system ON ccm.campaigns TO ccm_owner USING (true) WITH CHECK (true);

GRANT SELECT, INSERT, DELETE ON ccm.campaigns TO ccm_app;
-- status, Planung, Idempotenz und Statistik nur über Funktionen
GRANT UPDATE (name, subject, preheader, body_html, locale_variants, sender_id, audience_group_ids, audience_tags, template_id,
              version, updated_at) ON ccm.campaigns TO ccm_app;
GRANT SELECT ON ccm.campaigns TO ccm_worker;

-- =====================================================================================================
-- Versandjobs: Planung (not_before) und Kampagnenjobs (kind 'campaign', ein Job je Empfänger, message_id NULL)
-- =====================================================================================================
ALTER TABLE ccm.send_jobs ADD COLUMN IF NOT EXISTS not_before timestamptz;
ALTER TABLE ccm.send_jobs ADD COLUMN IF NOT EXISTS campaign_id uuid REFERENCES ccm.campaigns(campaign_id);
ALTER TABLE ccm.send_jobs ADD COLUMN IF NOT EXISTS is_test boolean NOT NULL DEFAULT false;
ALTER TABLE ccm.send_jobs ALTER COLUMN message_id DROP NOT NULL;
DO $$
DECLARE k record;
BEGIN
  -- alte CHECKs zu kind (Liste der Arten, recipient_norm nur bei individual) durch erweiterte ersetzen
  FOR k IN SELECT conname FROM pg_constraint WHERE conrelid = 'ccm.send_jobs'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) ~ '\mkind\M' LOOP
    EXECUTE format('ALTER TABLE ccm.send_jobs DROP CONSTRAINT %I', k.conname);
  END LOOP;
END $$;
ALTER TABLE ccm.send_jobs ADD CONSTRAINT send_jobs_kind_chk CHECK (kind IN ('conversation','individual','campaign'));
ALTER TABLE ccm.send_jobs ADD CONSTRAINT send_jobs_recipient_kind_chk CHECK ((kind IN ('individual','campaign')) = (recipient_norm IS NOT NULL));
-- genau eines: Nachricht oder Kampagne; Testversand nur bei Kampagnen
ALTER TABLE ccm.send_jobs ADD CONSTRAINT send_jobs_target_kind_chk CHECK (CASE WHEN kind = 'campaign'
  THEN campaign_id IS NOT NULL AND message_id IS NULL ELSE message_id IS NOT NULL AND campaign_id IS NULL AND NOT is_test END);
CREATE UNIQUE INDEX IF NOT EXISTS send_jobs_one_per_campaign_recipient ON ccm.send_jobs(campaign_id, recipient_norm)
  WHERE kind = 'campaign' AND NOT is_test;
CREATE INDEX IF NOT EXISTS send_jobs_campaign ON ccm.send_jobs(campaign_id) WHERE campaign_id IS NOT NULL;

-- Empfänger/Zustellstatus auch für Kampagnenjobs (Webhook, Sperrliste, Notbremse und Aufwärmprüfung arbeiten über job_id
-- und zählen damit Kampagnen ohne Änderung mit). Primärschlüssel (message_id, email_norm) wird zu UNIQUE (NULL erlaubt).
ALTER TABLE ccm.message_recipients ADD COLUMN IF NOT EXISTS campaign_id uuid REFERENCES ccm.campaigns(campaign_id);
DO $$
DECLARE pk text;
BEGIN
  SELECT conname INTO pk FROM pg_constraint WHERE conrelid = 'ccm.message_recipients'::regclass AND contype = 'p';
  IF pk IS NOT NULL THEN
    EXECUTE format('ALTER TABLE ccm.message_recipients DROP CONSTRAINT %I', pk);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'ccm.message_recipients'::regclass
                  AND conname = 'message_recipients_msg_email') THEN
    ALTER TABLE ccm.message_recipients ADD CONSTRAINT message_recipients_msg_email UNIQUE (message_id, email_norm);
  END IF;
END $$;
ALTER TABLE ccm.message_recipients ALTER COLUMN message_id DROP NOT NULL;
ALTER TABLE ccm.message_recipients DROP CONSTRAINT IF EXISTS message_recipients_target_chk;
ALTER TABLE ccm.message_recipients ADD CONSTRAINT message_recipients_target_chk CHECK (num_nonnulls(message_id, campaign_id) = 1);
CREATE INDEX IF NOT EXISTS message_recipients_campaign ON ccm.message_recipients(campaign_id) WHERE campaign_id IS NOT NULL;

-- =====================================================================================================
-- Zielgruppe. ccm.marketing_audience gehört dem Strang Kontakte (020). Fehlt sie (Reihenfolge/Teilstand), legt diese
-- Migration eine gleichwertige Fassung an: letzte Einwilligung 'marketing' = 'granted', nicht gesperrt, Gruppe oder Tag,
-- je Adresse einmal.
-- =====================================================================================================
DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname = 'ccm' AND p.proname = 'marketing_audience') THEN
    EXECUTE $def$
CREATE FUNCTION ccm.marketing_audience(_org text, _group_ids uuid[], _tags text[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email, c.email_norm, c.first_name, c.last_name, c.salutation, c.locale
    FROM ccm.contacts c
   WHERE c.org_id = _org AND ccm.org_guard(_org)
     AND (c.tags && coalesce(_tags, '{}'::text[])
          OR EXISTS (SELECT 1 FROM ccm.contact_group_members g
                      WHERE g.org_id = _org AND g.contact_id = c.contact_id AND g.group_id = ANY (coalesce(_group_ids, '{}'::uuid[]))))
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, (k.status = 'withdrawn') DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm, c.created_at
$f$
$def$;
  END IF;
END $do$;
REVOKE ALL ON FUNCTION ccm.marketing_audience(text, uuid[], text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.marketing_audience(text, uuid[], text[]) TO ccm_app, ccm_worker;

-- Kontakte der Auswahl ohne Rücksicht auf Einwilligung (nur Zahl, für "ausgeschlossen")
CREATE OR REPLACE FUNCTION ccm.audience_matching(_org text, _group_ids uuid[], _tags text[]) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT count(DISTINCT c.email_norm)::int FROM ccm.contacts c
   WHERE c.org_id = _org AND ccm.org_guard(_org)
     AND (c.tags && coalesce(_tags, '{}'::text[])
          OR EXISTS (SELECT 1 FROM ccm.contact_group_members g
                      WHERE g.org_id = _org AND g.contact_id = c.contact_id AND g.group_id = ANY (coalesce(_group_ids, '{}'::uuid[])))) $f$;

-- Empfänger einer Kampagne jetzt: Zielgruppe (Einwilligung, Sperrliste) und nochmals Sperrliste all/marketing
CREATE OR REPLACE FUNCTION ccm.campaign_recipients(_org text, _campaign uuid)
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text,
              test_allowed boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.contact_id, a.email, a.email_norm, a.first_name, a.last_name, a.salutation, a.locale,
         EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = a.email_norm)
    FROM ccm.campaigns c, LATERAL ccm.marketing_audience(_org, c.audience_group_ids, c.audience_tags) a
   WHERE c.org_id = _org AND c.campaign_id = _campaign AND ccm.org_guard(_org)
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, a.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY a.email_norm $f$;

-- Vorschau einer (noch nicht gespeicherten) Auswahl: Zahlen und bis zu 5 Beispiele
CREATE OR REPLACE FUNCTION ccm.audience_summary(_org text, _group_ids uuid[], _tags text[]) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE mode text; m int; n_all int; n int; sample jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT sending_mode INTO mode FROM ccm.orgs WHERE org_id = _org;
  m := ccm.audience_matching(_org, _group_ids, _tags);
  WITH a AS (
    SELECT x.*, EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = x.email_norm) AS test_allowed
      FROM ccm.marketing_audience(_org, _group_ids, _tags) x
     WHERE NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                        WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, x.email_norm) AND s.scope IN ('all','marketing')))
  SELECT count(*), count(*) FILTER (WHERE test_allowed OR mode <> 'internal_only'),
         coalesce((SELECT jsonb_agg(jsonb_build_object('email', y.email, 'first_name', y.first_name, 'last_name', y.last_name))
                     FROM (SELECT * FROM a WHERE test_allowed OR mode <> 'internal_only' ORDER BY email_norm LIMIT 5) y), '[]'::jsonb)
    INTO n_all, n, sample FROM a;
  RETURN jsonb_build_object('recipient_count', n, 'matching', m, 'eligible', n_all,
                            'excluded_no_consent_or_suppressed', greatest(m - n_all, 0), 'excluded_test_mode', n_all - n,
                            'sample', sample, 'sending_mode', mode);
END $f$;

-- =====================================================================================================
-- Prüfungen und Versand
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.campaign_member_role(_org text, _user uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT mm.role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active' $f$;

CREATE OR REPLACE FUNCTION ccm.campaign_has_perm(_org text, _user uuid, _perm text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = ccm.campaign_member_role(_org, _user) AND p.permission = _perm) $f$;

-- Blocker einer Kampagne für _n Empfänger. _today: Tagesrest prüfen (bei Planung auf einen anderen Tag nur Tageslimit).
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
  IF btrim(c.subject) = '' THEN b := b || '[{"code":"subject_required"}]'::jsonb; END IF;
  IF btrim(regexp_replace(c.body_html, '<[^>]*>', '', 'g')) = '' THEN b := b || '[{"code":"body_required"}]'::jsonb; END IF;
  IF coalesce(_n, 0) = 0 THEN
    b := b || '[{"code":"no_recipients"}]'::jsonb;
  ELSE
    SELECT * INTO lim FROM ccm.effective_limits(o.org_id);
    kind := CASE WHEN l.warmup_stage < 10 THEN 'warmup' ELSE 'daily' END;
    IF _n > lim.daily_cap THEN
      -- größer als ein ganzer Tag: nicht verteilen, Zielgruppe verkleinern oder höhere Stufe abwarten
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

-- Blocker in Fehler übersetzen (gleiche Codes wie bei Nachrichten)
CREATE OR REPLACE FUNCTION ccm.campaign_raise(_b jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE codes text[] := ARRAY(SELECT x->>'code' FROM jsonb_array_elements(coalesce(_b, '[]'::jsonb)) x);
BEGIN
  IF cardinality(codes) = 0 THEN RETURN; END IF;
  IF 'permission_missing' = ANY (codes) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF 'org_paused' = ANY (codes) THEN PERFORM ccm.fail('org_paused'); END IF;
  IF 'sending_locked' = ANY (codes) THEN PERFORM ccm.fail('sending_locked'); END IF;
  IF 'marketing_locked' = ANY (codes) THEN PERFORM ccm.fail('marketing_locked'); END IF;
  IF codes = ARRAY['limit_reached'] THEN
    PERFORM ccm.fail('limit_reached', (SELECT x - 'code' FROM jsonb_array_elements(_b) x LIMIT 1));
  END IF;
  PERFORM ccm.fail('send_blocked', jsonb_build_object('blockers', _b));
END $f$;

-- Vorabprüfung für die Oberfläche (maßgeblich bleibt enqueue_campaign / schedule_campaign)
CREATE OR REPLACE FUNCTION ccm.campaign_check(_org text, _user uuid, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; n_all int; n int; m int; lim record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org;
  SELECT count(*), count(*) FILTER (WHERE r.test_allowed OR o.sending_mode <> 'internal_only') INTO n_all, n
    FROM ccm.campaign_recipients(_org, _campaign) r;
  m := ccm.audience_matching(_org, c.audience_group_ids, c.audience_tags);
  SELECT * INTO lim FROM ccm.effective_limits(_org);
  RETURN jsonb_build_object(
    'campaign_id', c.campaign_id, 'version', c.version, 'status', c.status, 'recipient_count', n,
    'audience', jsonb_build_object('matching', m, 'eligible', n_all, 'excluded_no_consent_or_suppressed', greatest(m - n_all, 0),
                                   'excluded_test_mode', n_all - n),
    'blockers', ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, true),
    'remaining_today', greatest(least(lim.daily_cap - lim.used_today, lim.monthly_cap - lim.used_month), 0),
    'daily_cap', lim.daily_cap, 'hourly_cap', lim.hourly_cap,
    'estimated_minutes', CASE WHEN lim.hourly_cap IS NULL OR n <= lim.hourly_cap THEN 1 ELSE ceil(n::numeric / lim.hourly_cap)::int * 60 END,
    'sending_mode', o.sending_mode);
END $f$;

-- Kern: Zielgruppe jetzt auswerten, prüfen, Jobs anlegen, reservieren. _exact: Zahl muss genau stimmen (Sofortversand);
-- sonst (geplanter Start) darf sie kleiner sein (Abmeldungen seit der Bestätigung), nie größer.
-- Nur intern (kein GRANT); Aufrufer haben org_guard/Idempotenz geprüft.
CREATE OR REPLACE FUNCTION ccm.campaign_start(_org text, _user uuid, _campaign uuid, _count int, _exact boolean, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; n int; sender uuid; r record; j uuid;
BEGIN
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF c.campaign_id IS NULL OR l.org_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;

  CREATE TEMP TABLE IF NOT EXISTS _camp_rcpt ON COMMIT DROP AS SELECT * FROM ccm.campaign_recipients(_org, _campaign) LIMIT 0;
  TRUNCATE pg_temp._camp_rcpt;
  INSERT INTO pg_temp._camp_rcpt SELECT * FROM ccm.campaign_recipients(_org, _campaign);
  IF o.sending_mode = 'internal_only' THEN
    DELETE FROM pg_temp._camp_rcpt WHERE NOT test_allowed;     -- Testmodus: nur freigegebene Testadressen
  END IF;
  SELECT count(*) INTO n FROM pg_temp._camp_rcpt;

  PERFORM ccm.campaign_raise(ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, true));
  IF (_exact AND n <> _count) OR (NOT _exact AND n > _count) THEN
    PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('recipient_count', n, 'confirmed', _count));
  END IF;

  SELECT s.sender_id INTO sender FROM ccm.sender_identities s
   WHERE s.org_id = _org AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
     AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default));
  IF sender IS NULL THEN PERFORM ccm.fail('sending_locked'); END IF;

  FOR r IN SELECT * FROM pg_temp._camp_rcpt LOOP
    INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, contact_id, recipient_norm)
    VALUES (_org, _campaign, 'campaign', r.contact_id, r.email_norm) RETURNING job_id INTO j;
    INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, name, role, contact_id, status)
    VALUES (_org, _campaign, j, r.email, r.email_norm, nullif(btrim(concat_ws(' ', r.first_name, r.last_name)), ''), 'individual',
            r.contact_id, 'queued');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (_org, 'email_reserved', 1, j);
  END LOOP;

  UPDATE ccm.campaigns SET status = 'sending', sender_id = sender, queued_by = _user, started_at = now(), confirmed_count = n,
         scheduled_at = CASE WHEN status = 'scheduled' THEN scheduled_at END, last_error = NULL, paused_reason = NULL,
         updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.started', 'campaign', _campaign::text,
                  jsonb_build_object('recipients', n, 'sending_mode', o.sending_mode, 'scheduled', NOT _exact), _ip);
  RETURN jsonb_build_object('replay', false, 'campaign_id', _campaign, 'status', 'sending', 'recipients', n);
END $f$;

-- Idempotenz je Kampagne: gleicher Schlüssel + gleiche Kampagne + gleicher Fingerabdruck -> Wiederholung, sonst Fehler
CREATE OR REPLACE FUNCTION ccm.campaign_idem(_org text, _campaign uuid, _idem uuid, _fingerprint bytea) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE prev ccm.campaigns;
BEGIN
  SELECT * INTO prev FROM ccm.campaigns WHERE org_id = _org AND idempotency_key = _idem;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF prev.campaign_id = _campaign AND prev.idempotency_fingerprint = _fingerprint THEN
    RETURN jsonb_build_object('replay', true, 'campaign_id', prev.campaign_id, 'status', prev.status,
                              'recipients', prev.confirmed_count, 'scheduled_at', prev.scheduled_at);
  END IF;
  PERFORM ccm.fail('idempotency_key_reused');
  RETURN NULL;
END $f$;

-- Sofortversand (API). Einwilligung, Sperrliste und Limits werden jetzt ausgewertet.
CREATE OR REPLACE FUNCTION ccm.enqueue_campaign(_org text, _user uuid, _campaign uuid, _idem uuid, _version int, _count int,
                                                _fingerprint bytea, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; rep jsonb; r jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;        -- serialisiert je Mandant
  rep := ccm.campaign_idem(_org, _campaign, _idem, _fingerprint);
  IF rep IS NOT NULL THEN RETURN rep; END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF c.status <> 'draft' THEN PERFORM ccm.fail('already_sent', jsonb_build_object('status', c.status)); END IF;
  IF c.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
  r := ccm.campaign_start(_org, _user, _campaign, _count, true, _ip);
  UPDATE ccm.campaigns SET idempotency_key = _idem, idempotency_fingerprint = _fingerprint WHERE campaign_id = _campaign;
  RETURN r;
END $f$;

-- Planen (API). Prüft jetzt alles außer dem Tagesrest (falls anderer Tag); der eigentliche Start mit erneuter Auswertung
-- von Einwilligung, Sperrliste und Limits erfolgt zum Termin im Worker (start_scheduled_campaign).
CREATE OR REPLACE FUNCTION ccm.schedule_campaign(_org text, _user uuid, _campaign uuid, _idem uuid, _version int, _count int,
                                                 _fingerprint bytea, _send_at timestamptz, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; rep jsonb; n int; same_day boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  rep := ccm.campaign_idem(_org, _campaign, _idem, _fingerprint);
  IF rep IS NOT NULL THEN RETURN rep; END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF c.status <> 'draft' THEN PERFORM ccm.fail('already_sent', jsonb_build_object('status', c.status)); END IF;
  IF c.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
  IF _send_at IS NULL OR _send_at <= now() OR _send_at > now() + interval '30 days' THEN
    PERFORM ccm.fail('invalid', '{"fields":{"send_at":"out_of_range"}}');
  END IF;
  SELECT count(*) FILTER (WHERE r.test_allowed OR o.sending_mode <> 'internal_only') INTO n FROM ccm.campaign_recipients(_org, _campaign) r;
  same_day := date_trunc('day', _send_at AT TIME ZONE 'UTC') = date_trunc('day', now() AT TIME ZONE 'UTC');
  PERFORM ccm.campaign_raise(ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, same_day));
  IF n <> _count THEN PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('recipient_count', n, 'confirmed', _count)); END IF;
  UPDATE ccm.campaigns SET status = 'scheduled', scheduled_at = _send_at, scheduled_by = _user, confirmed_count = n,
         idempotency_key = _idem, idempotency_fingerprint = _fingerprint, last_error = NULL, updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.scheduled', 'campaign', _campaign::text,
                  jsonb_build_object('recipients', n, 'send_at', _send_at), _ip);
  RETURN jsonb_build_object('replay', false, 'campaign_id', _campaign, 'status', 'scheduled', 'recipients', n, 'scheduled_at', _send_at);
END $f$;

-- Worker: fällige geplante Kampagnen
CREATE OR REPLACE FUNCTION ccm.due_campaigns(_limit int)
RETURNS TABLE(campaign_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT c.campaign_id, c.org_id FROM ccm.campaigns c WHERE c.status = 'scheduled' AND c.scheduled_at <= now()
   ORDER BY c.scheduled_at LIMIT _limit $f$;

-- Worker: geplante Kampagne starten. Lehnt der Kern ab (Einwilligungen/Limits/Sperren geändert), geht die Kampagne mit
-- last_error zurück in 'draft'; die Person muss neu bestätigen.
CREATE OR REPLACE FUNCTION ccm.start_scheduled_campaign(_campaign uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; _org text; msg text; det text; code text; d jsonb;
BEGIN
  SELECT x.org_id INTO _org FROM ccm.campaigns x WHERE x.campaign_id = _campaign;
  IF _org IS NULL THEN RETURN jsonb_build_object('skipped', true); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO c FROM ccm.campaigns WHERE campaign_id = _campaign FOR UPDATE;
  IF c.status <> 'scheduled' OR c.scheduled_at > now() THEN RETURN jsonb_build_object('skipped', true); END IF;
  BEGIN
    RETURN ccm.campaign_start(_org, c.scheduled_by, _campaign, c.confirmed_count, false, NULL);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    code := CASE WHEN msg LIKE 'ccm:%' THEN substr(msg, 5) ELSE 'error' END;
    d := CASE WHEN msg LIKE 'ccm:%' AND coalesce(det, '') <> '' THEN det::jsonb END;
    UPDATE ccm.campaigns SET status = 'draft', scheduled_at = NULL, scheduled_by = NULL, confirmed_count = NULL,
           idempotency_key = NULL, idempotency_fingerprint = NULL, updated_at = now(),
           last_error = jsonb_build_object('code', code, 'details', d, 'at', now(), 'during', 'scheduled_start')
     WHERE campaign_id = _campaign;
    PERFORM ccm.log(_org, NULL, 'system', 'campaign.schedule_failed', 'campaign', _campaign::text,
                    jsonb_build_object('code', code), NULL);
    RETURN jsonb_build_object('status', 'draft', 'error', code);
  END;
END $f$;

-- Testversand nur an freigegebene Testadressen der Organisation (ohne Einwilligungsprüfung, aber Sperrliste 'all' und Limits)
CREATE OR REPLACE FUNCTION ccm.campaign_test_send(_org text, _user uuid, _campaign uuid, _emails text[], _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; b jsonb; lim record; n int; n_bad int; sender uuid; r record; j uuid;
        want text[] := ARRAY(SELECT DISTINCT lower(btrim(x)) FROM unnest(coalesce(_emails, '{}'::text[])) x WHERE btrim(x) <> '');
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN PERFORM ccm.fail('org_paused'); END IF;
  IF o.sending_mode = 'locked' THEN PERFORM ccm.fail('sending_locked'); END IF;
  IF NOT o.marketing_enabled THEN PERFORM ccm.fail('marketing_locked'); END IF;
  IF cardinality(want) > 10 THEN PERFORM ccm.fail('invalid', '{"fields":{"emails":"too_many"}}'); END IF;

  CREATE TEMP TABLE IF NOT EXISTS _camp_test (email_norm text, contact_id uuid, email text, name text) ON COMMIT DROP;
  TRUNCATE pg_temp._camp_test;
  INSERT INTO pg_temp._camp_test
  SELECT t.email_norm, k.contact_id, coalesce(k.email, t.email_norm), nullif(btrim(concat_ws(' ', k.first_name, k.last_name)), '')
    FROM ccm.test_recipients t LEFT JOIN ccm.contacts k ON k.org_id = _org AND k.email_norm = t.email_norm
   WHERE t.org_id = _org AND (cardinality(want) = 0 OR t.email_norm = ANY (want))
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, t.email_norm) AND s.scope = 'all')
   ORDER BY t.email_norm LIMIT 10;
  SELECT count(*) INTO n FROM pg_temp._camp_test;
  n_bad := (SELECT count(*) FROM unnest(want) w WHERE NOT EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = w));
  IF n_bad > 0 THEN
    PERFORM ccm.fail('send_blocked', jsonb_build_object('blockers', jsonb_build_array(
      jsonb_build_object('code', 'recipient_not_allowed_in_test_mode', 'count', n_bad))));
  END IF;
  -- Inhalt, Absender, Impressum wie beim echten Versand; Berechtigung/Empfängerzahl hier eigenständig
  SELECT coalesce(jsonb_agg(x), '[]'::jsonb) INTO b
    FROM jsonb_array_elements(ccm.campaign_blockers(o, l, c, 'owner', greatest(n, 1), true)) x
   WHERE x->>'code' IN ('sender_missing','legal_info_missing','subject_required','body_required','limit_reached');
  IF n = 0 THEN b := b || '[{"code":"no_recipients"}]'::jsonb; END IF;
  PERFORM ccm.campaign_raise(b);

  SELECT s.sender_id INTO sender FROM ccm.sender_identities s
   WHERE s.org_id = _org AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
     AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default));
  FOR r IN SELECT * FROM pg_temp._camp_test LOOP
    INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, contact_id, recipient_norm, is_test)
    VALUES (_org, _campaign, 'campaign', r.contact_id, r.email_norm, true) RETURNING job_id INTO j;
    INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, name, role, contact_id, status)
    VALUES (_org, _campaign, j, r.email, r.email_norm, r.name, 'individual', r.contact_id, 'queued');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (_org, 'email_reserved', 1, j);
  END LOOP;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.test_sent', 'campaign', _campaign::text, jsonb_build_object('recipients', n), _ip);
  RETURN jsonb_build_object('queued', n, 'sender_id', sender);
END $f$;

-- Stornieren: noch nicht begonnene Jobs abbrechen, Reservierung zurückgeben. Bereits begonnene Jobs (attempts > 0) laufen
-- zu Ende (wie bei Nachrichten: der Provider hat sie evtl. schon angenommen).
CREATE OR REPLACE FUNCTION ccm.cancel_campaign(_org text, _user uuid, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; n int := 0; j record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF c.status NOT IN ('scheduled','sending','paused') THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status)); END IF;
  FOR j IN UPDATE ccm.send_jobs SET status = 'cancelled'
            WHERE org_id = _org AND campaign_id = _campaign AND NOT is_test AND status = 'queued' AND attempts = 0 RETURNING job_id LOOP
    n := n + 1;
    UPDATE ccm.message_recipients SET status = 'cancelled', updated_at = now() WHERE job_id = j.job_id AND status = 'queued';
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id)
    SELECT _org, 'email_released', -quantity, job_id FROM ccm.usage_ledger
     WHERE job_id = j.job_id AND kind = 'email_reserved' ON CONFLICT DO NOTHING;
  END LOOP;
  UPDATE ccm.campaigns SET status = 'cancelled', finished_at = now(), updated_at = now() WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.cancelled', 'campaign', _campaign::text, jsonb_build_object('jobs', n), NULL);
  RETURN jsonb_build_object('status', 'cancelled', 'cancelled_jobs', n);
END $f$;

-- Zustandswechsel ohne Versand: pause (sending->paused), resume (paused->sending), unschedule (scheduled->draft)
CREATE OR REPLACE FUNCTION ccm.campaign_transition(_org text, _user uuid, _campaign uuid, _action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; o ccm.orgs; l ccm.org_limits;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _action = 'pause' AND c.status = 'sending' THEN
    UPDATE ccm.campaigns SET status = 'paused', paused_reason = 'user', updated_at = now() WHERE campaign_id = _campaign;
  ELSIF _action = 'resume' AND c.status = 'paused' THEN
    SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
    SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org;
    IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN PERFORM ccm.fail('org_paused'); END IF;
    IF o.sending_mode = 'locked' THEN PERFORM ccm.fail('sending_locked'); END IF;
    IF NOT o.marketing_enabled THEN PERFORM ccm.fail('marketing_locked'); END IF;
    UPDATE ccm.campaigns SET status = 'sending', paused_reason = NULL, updated_at = now() WHERE campaign_id = _campaign;
  ELSIF _action = 'unschedule' AND c.status = 'scheduled' THEN
    UPDATE ccm.campaigns SET status = 'draft', scheduled_at = NULL, scheduled_by = NULL, confirmed_count = NULL,
           idempotency_key = NULL, idempotency_fingerprint = NULL, updated_at = now() WHERE campaign_id = _campaign;
  ELSE
    PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status, 'action', _action));
  END IF;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.' || _action, 'campaign', _campaign::text, '{}'::jsonb, NULL);
  RETURN jsonb_build_object('status', (SELECT status FROM ccm.campaigns WHERE campaign_id = _campaign));
END $f$;

-- =====================================================================================================
-- Geplanter Versand regulärer Nachrichten: alle Prüfungen über ccm.enqueue_message, danach not_before setzen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.enqueue_message_at(_org text, _user uuid, _message uuid, _idem uuid, _version int, _count int,
                                                  _classification text, _fingerprint bytea, _ip inet, _send_at timestamptz)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  r := ccm.enqueue_message(_org, _user, _message, _idem, _version, _count, _classification, _fingerprint, _ip);
  IF (r->>'replay')::boolean THEN
    RETURN r || jsonb_build_object('send_at', (SELECT max(j.not_before) FROM ccm.send_jobs j WHERE j.message_id = _message));
  END IF;
  -- Fehler hier rollt das Einreihen mit zurück (eine Transaktion)
  IF _send_at IS NULL OR _send_at <= now() OR _send_at > now() + interval '30 days' THEN
    PERFORM ccm.fail('invalid', '{"fields":{"send_at":"out_of_range"}}');
  END IF;
  UPDATE ccm.send_jobs SET not_before = _send_at, next_attempt_at = _send_at
   WHERE org_id = _org AND message_id = _message AND status = 'queued';
  PERFORM ccm.log(_org, _user, NULL, 'message.scheduled', 'message', _message::text, jsonb_build_object('send_at', _send_at), _ip);
  RETURN r || jsonb_build_object('send_at', _send_at);
END $f$;

-- =====================================================================================================
-- Worker: Vergabe respektiert not_before; Kampagnenjobs nur bei marketing_enabled und laufender Kampagne
-- (Testversand und bereits begonnene Jobs ausgenommen); reguläre Nachrichten vor Kampagnen. Sonst unverändert
-- (Stundenlimit, Lease, 23-h-Regel ab first_attempt_at).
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
       AND (s.kind <> 'campaign' OR (o.marketing_enabled AND (s.is_test OR s.attempts > 0 OR EXISTS (
              SELECT 1 FROM ccm.campaigns c WHERE c.campaign_id = s.campaign_id AND c.status = 'sending'))))
       AND (w.hourly_cap IS NULL OR (SELECT count(*) FROM ccm.send_jobs x
                                      WHERE x.org_id = s.org_id AND x.sent_at > now() - interval '1 hour') < w.hourly_cap)
     ORDER BY (s.kind = 'campaign'), s.next_attempt_at
     LIMIT _limit
     FOR UPDATE OF s SKIP LOCKED)
  UPDATE ccm.send_jobs s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
         first_attempt_at = coalesce(s.first_attempt_at, now())
    FROM cand WHERE s.job_id = cand.job_id
  RETURNING s.job_id, s.org_id, s.message_id, s.kind, s.recipient_norm, s.provider_key, s.attempts;
END $f$;

-- =====================================================================================================
-- Statistik (ohne Öffnungs-/Klickmessung). Kohorte = Mails nach Versandtag (sent_at, sonst created_at), Status = aktueller
-- Stand. Testversand zählt nie mit.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.stats_base(_org text, _campaign uuid, _source text, _from timestamptz, _to timestamptz, _tz text)
RETURNS TABLE(day date, is_campaign boolean, status text, sent boolean, suppressed boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT (coalesce(j.sent_at, j.created_at) AT TIME ZONE _tz)::date, j.campaign_id IS NOT NULL, mr.status, j.sent_at IS NOT NULL,
         mr.status = 'suppressed' OR (mr.status = 'failed' AND coalesce(mr.detail, '') IN ('recipient_suppressed','consent_withdrawn'))
    FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
   WHERE j.org_id = _org AND NOT j.is_test
     AND (CASE WHEN _campaign IS NOT NULL THEN j.campaign_id = _campaign
               WHEN _source = 'messages' THEN j.message_id IS NOT NULL
               WHEN _source = 'campaigns' THEN j.campaign_id IS NOT NULL
               ELSE true END)
     AND (_from IS NULL OR coalesce(j.sent_at, j.created_at) >= _from)
     AND (_to IS NULL OR coalesce(j.sent_at, j.created_at) < _to) $f$;

-- Abmeldungen: Widerruf per Abmeldelink (consents method 'unsubscribe') oder Sperre 'unsubscribed'; je Adresse einmal.
-- Mit _campaign nur Empfänger dieser Kampagne.
CREATE OR REPLACE FUNCTION ccm.unsub_events(_org text, _campaign uuid, _since timestamptz, _until timestamptz)
RETURNS TABLE(at timestamptz, email_hash bytea) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  WITH ev AS (
    SELECT k.at, ccm.email_hash(_org, c.email_norm) AS h FROM ccm.consents k JOIN ccm.contacts c ON c.contact_id = k.contact_id
     WHERE k.org_id = _org AND k.purpose = 'marketing' AND k.status = 'withdrawn' AND k.method = 'unsubscribe'
       AND k.at >= _since AND (_until IS NULL OR k.at < _until)
    UNION ALL
    SELECT s.at, s.email_hash FROM ccm.suppressions s
     WHERE s.org_id = _org AND s.reason = 'unsubscribed' AND s.at >= _since AND (_until IS NULL OR s.at < _until))
  SELECT min(ev.at), ev.h FROM ev
   WHERE _campaign IS NULL OR ev.h IN (SELECT ccm.email_hash(_org, mr.email_norm) FROM ccm.message_recipients mr
                                         JOIN ccm.send_jobs j ON j.job_id = mr.job_id WHERE j.campaign_id = _campaign AND NOT j.is_test)
   GROUP BY ev.h $f$;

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
      WITH b AS (SELECT * FROM ccm.stats_base(_org, _campaign, _source, _from, _to, _tz)),
      ub AS (SELECT (e.at AT TIME ZONE _tz)::date AS day, count(*) AS n
               FROM ccm.unsub_events(_org, _campaign, coalesce(since, 'infinity'::timestamptz), CASE WHEN _campaign IS NULL THEN _to END) e
              GROUP BY 1)
      SELECT coalesce(jsonb_agg(jsonb_build_object(
               'date', g.day::date,
               'sent', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.sent),
               'sent_messages', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.sent AND NOT b.is_campaign),
               'sent_campaigns', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.sent AND b.is_campaign),
               'delivered', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.status IN ('delivered','complained')),
               'bounced', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.status = 'bounced'),
               'complained', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.status = 'complained'),
               'failed', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.status IN ('failed','unknown') AND NOT b.suppressed),
               'suppressed', (SELECT count(*) FROM b WHERE b.day = g.day::date AND b.suppressed),
               'unsubscribes', coalesce((SELECT ub.n FROM ub WHERE ub.day = g.day::date), 0)) ORDER BY g.day), '[]'::jsonb)
        INTO s FROM generate_series(d0::timestamp, d1::timestamp, interval '1 day') g(day);
    END IF;
  END IF;
  RETURN jsonb_build_object('totals', t, 'series', CASE WHEN _series THEN s END);
END $f$;

CREATE OR REPLACE FUNCTION ccm.campaign_stats(_org text, _campaign uuid, _tz text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  RETURN ccm.send_stats(_org, _campaign, NULL, NULL, NULL, _tz, true)
         || jsonb_build_object('campaign_id', c.campaign_id, 'status', c.status, 'started_at', c.started_at,
                               'finished_at', c.finished_at, 'tz', _tz, 'tracking', '{"opens":false,"clicks":false}'::jsonb);
END $f$;

-- Organisation über einen Zeitraum (Kalendertage in _tz, beide einschließlich, höchstens 366 Tage)
CREATE OR REPLACE FUNCTION ccm.org_stats(_org text, _from date, _to date, _tz text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE f timestamptz; t timestamptz;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _from IS NULL OR _to IS NULL OR _to < _from OR _to - _from > 366 THEN
    PERFORM ccm.fail('invalid', '{"fields":{"from":"invalid_range"}}');
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z WHERE z.name = _tz) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"tz":"invalid"}}');
  END IF;
  f := _from::timestamp AT TIME ZONE _tz;
  t := (_to + 1)::timestamp AT TIME ZONE _tz;
  RETURN jsonb_build_object('from', _from, 'to', _to, 'tz', _tz,
    'all', ccm.send_stats(_org, NULL, 'all', f, t, _tz, true),
    'messages', ccm.send_stats(_org, NULL, 'messages', f, t, _tz, false)->'totals',
    'campaigns', ccm.send_stats(_org, NULL, 'campaigns', f, t, _tz, false)->'totals',
    'tracking', '{"opens":false,"clicks":false}'::jsonb);
END $f$;

-- Worker: Statistik-Zwischenspeicher und Abschluss ('sent', wenn kein Job mehr offen ist)
CREATE OR REPLACE FUNCTION ccm.campaigns_to_refresh(_limit int)
RETURNS TABLE(campaign_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT c.campaign_id, c.org_id FROM ccm.campaigns c
   WHERE (c.status IN ('sending','paused') OR (c.status IN ('sent','cancelled') AND c.finished_at > now() - interval '3 days'))
     AND (c.stats_at IS NULL OR c.stats_at < now() - interval '1 minute')
   ORDER BY c.stats_at NULLS FIRST LIMIT _limit $f$;

CREATE OR REPLACE FUNCTION ccm.refresh_campaign(_campaign uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; done boolean := false;
BEGIN
  SELECT * INTO c FROM ccm.campaigns WHERE campaign_id = _campaign FOR UPDATE SKIP LOCKED;
  IF NOT FOUND THEN RETURN false; END IF;
  IF c.status = 'sending' AND NOT EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.campaign_id = _campaign AND NOT j.is_test
                                            AND j.status IN ('queued','sending')) THEN
    done := true;
  END IF;
  UPDATE ccm.campaigns SET stats = ccm.send_stats(c.org_id, _campaign, NULL, NULL, NULL, 'UTC', false)->'totals', stats_at = now(),
         status = CASE WHEN done THEN 'sent' ELSE status END, finished_at = CASE WHEN done THEN now() ELSE finished_at END
   WHERE campaign_id = _campaign;
  IF done THEN
    PERFORM ccm.log(c.org_id, NULL, 'system', 'campaign.sent', 'campaign', _campaign::text, '{}'::jsonb, NULL);
  END IF;
  RETURN done;
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.audience_matching(text, uuid[], text[]), ccm.campaign_recipients(text, uuid),
  ccm.audience_summary(text, uuid[], text[]), ccm.campaign_member_role(text, uuid), ccm.campaign_has_perm(text, uuid, text),
  ccm.campaign_blockers(ccm.orgs, ccm.org_limits, ccm.campaigns, text, int, boolean), ccm.campaign_raise(jsonb),
  ccm.campaign_check(text, uuid, uuid), ccm.campaign_start(text, uuid, uuid, int, boolean, inet),
  ccm.campaign_idem(text, uuid, uuid, bytea), ccm.enqueue_campaign(text, uuid, uuid, uuid, int, int, bytea, inet),
  ccm.schedule_campaign(text, uuid, uuid, uuid, int, int, bytea, timestamptz, inet), ccm.due_campaigns(int),
  ccm.start_scheduled_campaign(uuid), ccm.campaign_test_send(text, uuid, uuid, text[], inet), ccm.cancel_campaign(text, uuid, uuid),
  ccm.campaign_transition(text, uuid, uuid, text),
  ccm.enqueue_message_at(text, uuid, uuid, uuid, int, int, text, bytea, inet, timestamptz), ccm.claim_jobs(int, interval),
  ccm.stats_base(text, uuid, text, timestamptz, timestamptz, text), ccm.unsub_events(text, uuid, timestamptz, timestamptz),
  ccm.send_stats(text, uuid, text, timestamptz, timestamptz, text, boolean), ccm.campaign_stats(text, uuid, text),
  ccm.org_stats(text, date, date, text), ccm.campaigns_to_refresh(int), ccm.refresh_campaign(uuid)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.audience_summary(text, uuid[], text[]), ccm.campaign_recipients(text, uuid),
  ccm.campaign_check(text, uuid, uuid), ccm.enqueue_campaign(text, uuid, uuid, uuid, int, int, bytea, inet),
  ccm.schedule_campaign(text, uuid, uuid, uuid, int, int, bytea, timestamptz, inet),
  ccm.campaign_test_send(text, uuid, uuid, text[], inet), ccm.cancel_campaign(text, uuid, uuid),
  ccm.campaign_transition(text, uuid, uuid, text),
  ccm.enqueue_message_at(text, uuid, uuid, uuid, int, int, text, bytea, inet, timestamptz),
  ccm.campaign_stats(text, uuid, text), ccm.org_stats(text, date, date, text)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.claim_jobs(int, interval), ccm.due_campaigns(int), ccm.start_scheduled_campaign(uuid),
  ccm.campaigns_to_refresh(int), ccm.refresh_campaign(uuid)
  TO ccm_worker;
RESET ROLE;
