-- RyhCC Mail – Kampagnen-Ausbau (Stufe 4): Medienbibliothek, Inhaltsblöcke, A/B-Tests, Empfängerzeitzonen, Folgeversand,
-- Umfragen, Präferenzcenter, Kampagnenarchiv. API: ccm/r_campaigns_plus.py, Worker: ccm/w_campaigns_plus.py.
--
-- Grundsätze
-- - Jeder neue Versandweg läuft über die bestehenden Bausteine: Zielgruppe mit Einwilligung/Sperrliste
--   (ccm.campaign_recipients bzw. ccm.cplus_eligible mit denselben Regeln), ccm.campaign_blockers (marketing_enabled,
--   Absender, Impressum, Rechte, Tages-/Monatslimit), Jobs + Reservierung wie ccm.campaign_start, Versand über claim_jobs und
--   w_campaigns.build_campaign_payload (Einwilligung/Sperrliste erneut, List-Unsubscribe, Abmeldelink, Impressum).
-- - A/B-Test: Elternkampagne = Container (Zielgruppe, Absender, Messung). Beim Start wird die Zielgruppe deterministisch
--   (md5(Kampagne:Adresse)) geteilt; je Variante entsteht eine Kind-Kampagne (campaigns.ab_parent_id) mit eigenen Jobs,
--   damit Zustellung und Messung je Variante getrennt zählen. Der Rest (Gruppe 0, nur Hash in ccm.ab_assignments) erhält
--   später die Gewinnervariante über die Elternkampagne. Während des Tests steht die Elternkampagne auf
--   status 'paused' mit paused_reason 'ab_test' (Trigger verhindert Fortsetzen von Hand).
-- - Präferenzen sind keine Einwilligung: Themen (öffentliche Kontaktgruppen), Sprache und Pause ändern nie ccm.consents;
--   „alles abbestellen“ nutzt ccm.unsubscribe_apply wie die Abmeldeseite.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte und Tarif-Schalter
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['media.read','media.write']),
  ('admin',  ARRAY['media.read','media.write']),
  ('sender', ARRAY['media.read','media.write']),
  ('viewer', ARRAY['media.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname = 'ccm' AND p.proname = 'org_feature') THEN
    EXECUTE $def$
CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$ SELECT true $f$
$def$;
    EXECUTE 'REVOKE ALL ON FUNCTION ccm.org_feature(text, text) FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION ccm.org_feature(text, text) TO ccm_app, ccm_worker';
  END IF;
END $do$;

-- Pilot-Tarif: neue Schalter an (ergänzt nur fehlende Schlüssel)
UPDATE ccm.plans
   SET features = '{"ab_tests": true, "polls": true, "preference_center": true, "archive": true}'::jsonb || features
 WHERE plan_id = 'pilot';

-- =====================================================================================================
-- Spalten an bestehenden Tabellen
-- =====================================================================================================
-- Zeitzone je Kontakt (IANA-Name; ungültige Namen gelten beim Versand als nicht gesetzt -> Zeitzone der Organisation)
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS timezone text;
ALTER TABLE ccm.contacts DROP CONSTRAINT IF EXISTS contacts_timezone_chk;
ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_timezone_chk
  CHECK (timezone IS NULL OR (length(timezone) BETWEEN 1 AND 64 AND timezone ~ '^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$'));
-- Pause aus dem Präferenzcenter (keine Einwilligungsänderung): bis dahin keine Newsletter
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS marketing_paused_until timestamptz;

-- Kind-Kampagnen: A/B-Varianten (ab_parent_id) und Folgeversand (followup_of)
ALTER TABLE ccm.campaigns ADD COLUMN IF NOT EXISTS ab_parent_id uuid REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE;
ALTER TABLE ccm.campaigns ADD COLUMN IF NOT EXISTS followup_of uuid REFERENCES ccm.campaigns(campaign_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS campaigns_ab_parent ON ccm.campaigns(ab_parent_id) WHERE ab_parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS campaigns_followup_of ON ccm.campaigns(followup_of) WHERE followup_of IS NOT NULL;

-- Themen des Präferenzcenters = Kontaktgruppen mit public_topic (Kampagnen zielen über audience_group_ids darauf)
ALTER TABLE ccm.contact_groups ADD COLUMN IF NOT EXISTS public_topic boolean NOT NULL DEFAULT false;
ALTER TABLE ccm.contact_groups ADD COLUMN IF NOT EXISTS topic_label jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE ccm.contact_groups ADD COLUMN IF NOT EXISTS topic_description jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE ccm.contact_groups DROP CONSTRAINT IF EXISTS contact_groups_topic_chk;
ALTER TABLE ccm.contact_groups ADD CONSTRAINT contact_groups_topic_chk
  CHECK (jsonb_typeof(topic_label) = 'object' AND jsonb_typeof(topic_description) = 'object'
         AND octet_length(topic_label::text) <= 1000 AND octet_length(topic_description::text) <= 3000);

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
-- Medienbibliothek: Bilder öffentlich unter /m/{org}/{media_id}/{filename} (E-Mails verweisen darauf; media_id ist zufällig)
CREATE TABLE IF NOT EXISTS ccm.media (
  media_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  filename text NOT NULL CHECK (filename ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$'),
  content_type text NOT NULL CHECK (content_type IN ('image/png','image/jpeg','image/gif','image/webp')),
  size int NOT NULL CHECK (size > 0 AND size <= 2097152),
  width int CHECK (width > 0), height int CHECK (height > 0),
  sha256 bytea NOT NULL,
  alt text NOT NULL DEFAULT '' CHECK (length(alt) <= 300),
  data bytea NOT NULL,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, sha256));
CREATE INDEX IF NOT EXISTS media_list ON ccm.media(org_id, created_at DESC, media_id DESC);

-- Wiederverwendbare Inhaltsblöcke (bereinigtes HTML, Variablen [[name]] mit Standardwerten)
CREATE TABLE IF NOT EXISTS ccm.content_blocks (
  block_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('header','footer','cta','text','image','social','divider')),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
  html text NOT NULL CHECK (length(html) <= 50000),
  variables jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(variables) = 'object' AND octet_length(variables::text) <= 5000),
  version int NOT NULL DEFAULT 1,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, name));
CREATE INDEX IF NOT EXISTS content_blocks_list ON ccm.content_blocks(org_id, kind, name);

-- A/B-Test je Elternkampagne
CREATE TABLE IF NOT EXISTS ccm.ab_tests (
  campaign_id uuid PRIMARY KEY REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  test_share int NOT NULL DEFAULT 20 CHECK (test_share BETWEEN 5 AND 50),
  criterion text NOT NULL DEFAULT 'manual' CHECK (criterion IN ('clicks','opens','manual')),
  wait_hours int NOT NULL DEFAULT 4 CHECK (wait_hours BETWEEN 1 AND 168),
  state text NOT NULL DEFAULT 'draft'
    CHECK (state IN ('draft','testing','awaiting_choice','winner_pending','done','cancelled','failed')),
  started_by uuid, started_at timestamptz, decide_at timestamptz,
  test_count int, remainder_count int, remainder_sent int,
  winner_variant_id uuid, winner_reason jsonb, decided_by uuid, decided_at timestamptz,
  next_try_at timestamptz, last_error jsonb,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ab_tests_due ON ccm.ab_tests(decide_at) WHERE state IN ('testing','awaiting_choice','winner_pending');

CREATE TABLE IF NOT EXISTS ccm.campaign_variants (
  variant_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid NOT NULL REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  label text NOT NULL CHECK (label IN ('A','B','C','D')),
  subject text CHECK (length(subject) <= 250 AND subject !~ '[\r\n]'),          -- NULL = wie Elternkampagne
  preheader text CHECK (length(preheader) <= 200 AND preheader !~ '[\r\n]'),
  body_html text CHECK (length(body_html) <= 200000),
  child_campaign_id uuid REFERENCES ccm.campaigns(campaign_id),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (campaign_id, label));

-- Aufteilung beim Start: nur Hash der Adresse (wie ccm.suppressions). grp 0 = Rest, 1..4 = Variante A..D
CREATE TABLE IF NOT EXISTS ccm.ab_assignments (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid NOT NULL REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  email_hash bytea NOT NULL,
  grp smallint NOT NULL CHECK (grp BETWEEN 0 AND 4),
  PRIMARY KEY (campaign_id, email_hash));

-- Folgeversand: Kind-Kampagne (Entwurf) mit Bezug auf die Elternkampagne
CREATE TABLE IF NOT EXISTS ccm.campaign_followups (
  campaign_id uuid PRIMARY KEY REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  parent_id uuid NOT NULL REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  audience text NOT NULL CHECK (audience IN ('non_clickers','non_openers','all_received','segment')),
  delay_days int NOT NULL CHECK (delay_days BETWEEN 1 AND 30),
  state text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','armed','sent','failed','cancelled')),
  armed_by uuid, armed_at timestamptz, started_at timestamptz, recipients int,
  next_try_at timestamptz, last_error jsonb,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS campaign_followups_parent ON ccm.campaign_followups(parent_id);

-- Visueller Editor: Bausteine je Sprache {"default": [...], "de": [...]}; gerendert (API) in body_html bzw. Sprachfassung
CREATE TABLE IF NOT EXISTS ccm.campaign_blocks (
  campaign_id uuid PRIMARY KEY REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  blocks jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(blocks) = 'object' AND octet_length(blocks::text) <= 600000),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());

-- Versand zur Ortszeit der Empfänger (Information für Oberfläche/Bericht; maßgeblich sind send_jobs.not_before)
CREATE TABLE IF NOT EXISTS ccm.campaign_local_send (
  campaign_id uuid PRIMARY KEY REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  local_time timestamp NOT NULL,
  fallback_tz text NOT NULL,
  first_at timestamptz, last_at timestamptz, by_timezone jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now());

-- Umfragen (eine Frage, 2–6 Antworten) je Kampagne
CREATE TABLE IF NOT EXISTS ccm.polls (
  poll_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid NOT NULL REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  question text NOT NULL CHECK (length(btrim(question)) BETWEEN 1 AND 300),
  options jsonb NOT NULL CHECK (jsonb_typeof(options) = 'array' AND jsonb_array_length(options) BETWEEN 2 AND 6
                                AND octet_length(options::text) <= 2000),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS polls_campaign ON ccm.polls(campaign_id);

-- Antwort je Empfänger nur mit Rechtsgrundlage der empfängerbezogenen Messung (per_recipient); sonst nur Zähler
CREATE TABLE IF NOT EXISTS ccm.poll_answers (
  poll_id uuid NOT NULL REFERENCES ccm.polls(poll_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL,
  option smallint NOT NULL CHECK (option BETWEEN 0 AND 5),
  at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (poll_id, job_id));
CREATE INDEX IF NOT EXISTS poll_answers_job ON ccm.poll_answers(job_id);
CREATE TABLE IF NOT EXISTS ccm.poll_counts (
  poll_id uuid NOT NULL REFERENCES ccm.polls(poll_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  option smallint NOT NULL CHECK (option BETWEEN 0 AND 5),
  n int NOT NULL DEFAULT 0 CHECK (n >= 0),
  PRIMARY KEY (poll_id, option));

-- Präferenzcenter je Organisation
CREATE TABLE IF NOT EXISTS ccm.preference_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  enabled boolean NOT NULL DEFAULT false,
  allow_pause boolean NOT NULL DEFAULT true,
  allow_language boolean NOT NULL DEFAULT true,
  intro jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(intro) = 'object' AND octet_length(intro::text) <= 3000),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());

-- Archiv (Webversion) je Kampagne: Opt-in
CREATE TABLE IF NOT EXISTS ccm.campaign_archive (
  campaign_id uuid PRIMARY KEY REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  slug text NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,78}[a-z0-9]$'),
  published boolean NOT NULL DEFAULT false,
  published_at timestamptz, published_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, slug));

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['media','content_blocks','campaign_blocks','ab_tests','campaign_variants','ab_assignments','campaign_followups',
                           'campaign_local_send','polls','poll_answers','poll_counts','preference_settings','campaign_archive'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

GRANT SELECT, INSERT, DELETE ON ccm.media TO ccm_app;
GRANT UPDATE (alt, filename, updated_at) ON ccm.media TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.content_blocks TO ccm_app;
GRANT UPDATE (kind, name, html, variables, version, updated_at) ON ccm.content_blocks TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.ab_tests TO ccm_app;
GRANT UPDATE (test_share, criterion, wait_hours, updated_at) ON ccm.ab_tests TO ccm_app;    -- Zustand nur über Funktionen
GRANT SELECT, INSERT, DELETE ON ccm.campaign_variants TO ccm_app;
GRANT UPDATE (subject, preheader, body_html, updated_at) ON ccm.campaign_variants TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.campaign_followups TO ccm_app;
GRANT UPDATE (audience, delay_days, updated_at) ON ccm.campaign_followups TO ccm_app;
GRANT SELECT ON ccm.campaign_local_send TO ccm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.campaign_blocks TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.polls TO ccm_app;
GRANT UPDATE (question, options, status, updated_at) ON ccm.polls TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.preference_settings TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.campaign_archive TO ccm_app;
GRANT UPDATE (slug, published, published_at, published_by, updated_at) ON ccm.campaign_archive TO ccm_app;
GRANT SELECT ON ccm.preference_settings, ccm.campaign_variants, ccm.ab_tests, ccm.polls TO ccm_worker;

-- Löschen eines Kontakts (auch ccm.forget_contact) entfernt seine Umfrageantworten (Bezug über send_jobs.contact_id)
CREATE OR REPLACE FUNCTION ccm.cplus_forget_contact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  DELETE FROM ccm.poll_answers a USING ccm.send_jobs j
   WHERE j.job_id = a.job_id AND j.org_id = OLD.org_id AND j.contact_id = OLD.contact_id;
  RETURN OLD;
END $f$;
DROP TRIGGER IF EXISTS contacts_cplus_forget ON ccm.contacts;
CREATE TRIGGER contacts_cplus_forget BEFORE DELETE ON ccm.contacts FOR EACH ROW EXECUTE FUNCTION ccm.cplus_forget_contact();

-- =====================================================================================================
-- Zielgruppe: Pause aus dem Präferenzcenter (sonst unverändert gegenüber 060)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.marketing_audience_v2(_org text, _group_ids uuid[], _tags text[], _segment_ids uuid[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email, c.email_norm, c.first_name, c.last_name, c.salutation, c.locale
    FROM ccm.contacts c
   WHERE ccm.org_guard(_org) AND c.org_id = _org
     AND ccm.audience_selected(_org, c.contact_id, c.tags, _group_ids, _tags, _segment_ids)
     AND (c.marketing_paused_until IS NULL OR c.marketing_paused_until <= now())
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, k.consent_id DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm, c.created_at, c.contact_id $f$;

-- Gleiche Regeln für eine feste Adressliste (A/B-Rest, Folgeversand): Einwilligung 'granted', keine Sperre, keine Pause
CREATE OR REPLACE FUNCTION ccm.cplus_eligible(_org text, _norms text[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT c.contact_id, c.email, c.email_norm, c.first_name, c.last_name FROM ccm.contacts c
   WHERE c.org_id = _org AND c.email_norm = ANY (coalesce(_norms, '{}'::text[]))
     AND (c.marketing_paused_until IS NULL OR c.marketing_paused_until <= now())
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, k.consent_id DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm $f$;

-- =====================================================================================================
-- Schutz der Abläufe: A/B- und Folge-Kampagnen nie über den normalen Versand/Plan starten; laufender A/B-Test nicht von Hand
-- fortsetzen. Eigene Funktionen setzen ccm.cplus_internal = 'on' (nur in der Transaktion).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.cplus_campaign_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF coalesce(current_setting('ccm.cplus_internal', true), '') = 'on' THEN RETURN NEW; END IF;
  IF OLD.status = 'draft' AND NEW.status IN ('scheduled','sending') THEN
    IF EXISTS (SELECT 1 FROM ccm.ab_tests a WHERE a.campaign_id = NEW.campaign_id) THEN
      PERFORM ccm.fail('invalid_state', jsonb_build_object('status', OLD.status, 'reason', 'ab_test_configured'));
    END IF;
    IF EXISTS (SELECT 1 FROM ccm.campaign_followups f WHERE f.campaign_id = NEW.campaign_id) THEN
      PERFORM ccm.fail('invalid_state', jsonb_build_object('status', OLD.status, 'reason', 'followup_campaign'));
    END IF;
  END IF;
  IF OLD.status = 'paused' AND OLD.paused_reason = 'ab_test' AND NEW.status IS DISTINCT FROM OLD.status AND NEW.status <> 'cancelled' THEN
    PERFORM ccm.fail('invalid_state', jsonb_build_object('status', OLD.status, 'reason', 'ab_test_running'));
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS campaigns_cplus_guard ON ccm.campaigns;
CREATE TRIGGER campaigns_cplus_guard BEFORE UPDATE OF status ON ccm.campaigns
  FOR EACH ROW EXECUTE FUNCTION ccm.cplus_campaign_guard();

CREATE OR REPLACE FUNCTION ccm.cplus_internal(_on boolean) RETURNS void
LANGUAGE sql SET search_path = '' AS $f$ SELECT set_config('ccm.cplus_internal', CASE WHEN _on THEN 'on' ELSE 'off' END, true) $f$;

-- Tarif-Schalter für Definer-Funktionen ohne Sitzungsmandant (öffentliche Seiten, Worker): gleiche Quelle wie ccm.org_feature
-- (ccm.feature_flags aus 090: Ausnahme je Organisation, sonst Tarif), aber ohne org_guard. Nur intern (kein GRANT).
CREATE OR REPLACE FUNCTION ccm.cplus_feature(_org text, _feature text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  RETURN coalesce((ccm.feature_flags(_org)->>_feature)::boolean, false);
EXCEPTION WHEN undefined_function THEN
  RETURN true;                      -- Teilstand ohne Betreiber-Strang (090): wie dessen Platzhalter
END $f$;

-- =====================================================================================================
-- Kern: Jobs für eine feste Adressliste anlegen (A/B-Varianten, A/B-Rest, Folgeversand). Wie ccm.campaign_start:
-- Einwilligung/Sperre/Pause jetzt, Testmodus (nur Testadressen), Blocker inkl. Limits, Reservierung im Verbrauchsbuch.
-- Nur intern (kein GRANT).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.cplus_enqueue(_org text, _user uuid, _campaign uuid, _norms text[], _today boolean, _ip inet)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; n int; sender uuid; r record; j uuid;
BEGIN
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF c.campaign_id IS NULL OR l.org_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  CREATE TEMP TABLE IF NOT EXISTS _cplus_rcpt (contact_id uuid, email text, email_norm text, first_name text, last_name text)
    ON COMMIT DROP;
  TRUNCATE pg_temp._cplus_rcpt;
  INSERT INTO pg_temp._cplus_rcpt
  SELECT e.contact_id, e.email, e.email_norm, e.first_name, e.last_name FROM ccm.cplus_eligible(_org, _norms) e
   WHERE (o.sending_mode <> 'internal_only'
          OR EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = e.email_norm))
     AND NOT EXISTS (SELECT 1 FROM ccm.send_jobs x WHERE x.campaign_id = _campaign AND x.recipient_norm = e.email_norm AND NOT x.is_test);
  SELECT count(*) INTO n FROM pg_temp._cplus_rcpt;
  PERFORM ccm.campaign_raise(ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, _today));
  SELECT s.sender_id INTO sender FROM ccm.sender_identities s
   WHERE s.org_id = _org AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
     AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default));
  IF sender IS NULL THEN PERFORM ccm.fail('sending_locked'); END IF;
  FOR r IN SELECT * FROM pg_temp._cplus_rcpt ORDER BY email_norm LOOP
    INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, contact_id, recipient_norm)
    VALUES (_org, _campaign, 'campaign', r.contact_id, r.email_norm) RETURNING job_id INTO j;
    INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, name, role, contact_id, status)
    VALUES (_org, _campaign, j, r.email, r.email_norm, nullif(btrim(concat_ws(' ', r.first_name, r.last_name)), ''), 'individual',
            r.contact_id, 'queued');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (_org, 'email_reserved', 1, j);
  END LOOP;
  PERFORM ccm.cplus_internal(true);
  UPDATE ccm.campaigns SET status = 'sending', sender_id = sender, queued_by = coalesce(queued_by, _user),
         started_at = coalesce(started_at, now()), confirmed_count = coalesce(confirmed_count, n), scheduled_at = NULL,
         last_error = NULL, paused_reason = NULL, updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.cplus_internal(false);
  PERFORM ccm.log(_org, _user, NULL, 'campaign.started', 'campaign', _campaign::text,
                  jsonb_build_object('recipients', n, 'sending_mode', o.sending_mode, 'via', 'campaigns_plus'), _ip);
  RETURN n;
END $f$;

-- Noch nicht vergebene Jobs einer Kampagne abbrechen und Reservierung freigeben (wie ccm.cancel_campaign, ohne Rechteprüfung)
CREATE OR REPLACE FUNCTION ccm.cplus_cancel(_campaign uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; n int := 0; j record;
BEGIN
  SELECT * INTO c FROM ccm.campaigns WHERE campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND OR c.status NOT IN ('draft','scheduled','sending','paused') THEN RETURN 0; END IF;
  FOR j IN UPDATE ccm.send_jobs SET status = 'cancelled', locked_until = NULL
            WHERE campaign_id = _campaign AND NOT is_test AND status = 'queued' RETURNING job_id, org_id LOOP
    n := n + 1;
    UPDATE ccm.message_recipients SET status = 'cancelled', updated_at = now() WHERE job_id = j.job_id AND status IN ('queued','sending');
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id)
    SELECT j.org_id, 'email_released', -quantity, job_id FROM ccm.usage_ledger
     WHERE job_id = j.job_id AND kind = 'email_reserved' ON CONFLICT DO NOTHING;
  END LOOP;
  PERFORM ccm.cplus_internal(true);
  UPDATE ccm.campaigns SET status = 'cancelled', finished_at = now(), updated_at = now() WHERE campaign_id = _campaign;
  PERFORM ccm.cplus_internal(false);
  RETURN n;
END $f$;

-- =====================================================================================================
-- A/B-Tests
-- =====================================================================================================
-- Deterministischer Eimer 0..9999 je (Kampagne, Adresse)
CREATE OR REPLACE FUNCTION ccm.cplus_ab_bucket(_campaign uuid, _email_norm text) RETURNS int
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT (('x' || substr(md5(_campaign::text || ':' || _email_norm), 1, 7))::bit(28)::int % 10000) $f$;

-- Größe der Testgruppe: Anteil, mindestens eine Adresse je Variante, mindestens eine Adresse Rest
CREATE OR REPLACE FUNCTION ccm.cplus_ab_test_size(_n int, _share int, _k int) RETURNS int
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT least(greatest(_n - 1, 0), greatest(_k, round(_n * _share / 100.0)::int)) $f$;

-- Kriterium passt zur Messung? -> NULL oder Fehlercode
CREATE OR REPLACE FUNCTION ccm.cplus_ab_criterion_problem(_org text, _criterion text, _campaign_tracking text) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m text;
BEGIN
  SELECT s.mode INTO m FROM ccm.tracking_settings s WHERE s.org_id = _org;
  m := coalesce(m, 'off');
  IF _criterion = 'clicks' AND (m = 'off' OR coalesce(_campaign_tracking, 'off') = 'off') THEN RETURN 'criterion_requires_tracking'; END IF;
  IF _criterion = 'opens' AND (m <> 'per_recipient' OR coalesce(_campaign_tracking, 'off') <> 'per_recipient') THEN
    RETURN 'criterion_requires_per_recipient_tracking';
  END IF;
  RETURN NULL;
END $f$;

-- Vorabprüfung (Oberfläche): Aufteilung und Blocker
CREATE OR REPLACE FUNCTION ccm.ab_check(_org text, _user uuid, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; a ccm.ab_tests; n int; k int; n_test int; b jsonb; lim record; p text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO a FROM ccm.ab_tests WHERE campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org;
  SELECT count(*) INTO k FROM ccm.campaign_variants v WHERE v.campaign_id = _campaign;
  SELECT count(*) FILTER (WHERE r.test_allowed OR o.sending_mode <> 'internal_only') INTO n FROM ccm.campaign_recipients(_org, _campaign) r;
  n_test := ccm.cplus_ab_test_size(n, a.test_share, k);
  b := ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, false);
  IF NOT ccm.cplus_feature(_org, 'ab_tests') THEN b := b || '[{"code":"feature_disabled","feature":"ab_tests"}]'::jsonb; END IF;
  IF k < 2 THEN b := b || '[{"code":"ab_variants_required"}]'::jsonb; END IF;
  IF n > 0 AND n < k + 1 THEN b := b || '[{"code":"ab_audience_too_small"}]'::jsonb; END IF;
  p := ccm.cplus_ab_criterion_problem(_org, a.criterion, c.tracking);
  IF p IS NOT NULL THEN b := b || jsonb_build_array(jsonb_build_object('code', p)); END IF;
  SELECT * INTO lim FROM ccm.effective_limits(_org);
  IF n_test > 0 AND lim.used_today + n_test > lim.daily_cap AND NOT b @> '[{"code":"limit_reached"}]' THEN
    b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', 'daily', 'required', n_test,
               'remaining', greatest(lim.daily_cap - lim.used_today, 0), 'resets_at', lim.resets_at));
  END IF;
  RETURN jsonb_build_object('campaign_id', _campaign, 'version', c.version, 'status', c.status, 'state', a.state,
    'recipient_count', n, 'test_count', n_test, 'remainder_count', greatest(n - n_test, 0), 'variants', k,
    'per_variant', CASE WHEN k > 0 THEN n_test / k END, 'blockers', b,
    'decide_after_hours', a.wait_hours, 'criterion', a.criterion);
END $f$;

-- Start: Aufteilung festschreiben, Kind-Kampagnen je Variante anlegen und deren Testgruppe einreihen.
CREATE OR REPLACE FUNCTION ccm.ab_start(_org text, _user uuid, _campaign uuid, _idem uuid, _version int, _count int, _fp bytea, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; c ccm.campaigns; a ccm.ab_tests; rep jsonb; n int; k int; n_test int; v record; child uuid;
        idx int := 0; p text; norms text[]; lv jsonb; drop_keys text[];
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  rep := ccm.campaign_idem(_org, _campaign, _idem, _fp);
  IF rep IS NOT NULL THEN RETURN rep; END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.cplus_feature(_org, 'ab_tests') THEN PERFORM ccm.fail('feature_disabled', '{"feature":"ab_tests"}'); END IF;
  IF c.status <> 'draft' THEN PERFORM ccm.fail('already_sent', jsonb_build_object('status', c.status)); END IF;
  IF c.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
  SELECT * INTO a FROM ccm.ab_tests WHERE campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND OR a.state <> 'draft' THEN PERFORM ccm.fail('invalid_state', '{"reason":"ab_not_configured"}'); END IF;
  SELECT count(*) INTO k FROM ccm.campaign_variants x WHERE x.campaign_id = _campaign;
  IF k < 2 THEN PERFORM ccm.fail('invalid', '{"fields":{"variants":"at_least_two"}}'); END IF;
  p := ccm.cplus_ab_criterion_problem(_org, a.criterion, c.tracking);
  IF p IS NOT NULL THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('criterion', p))); END IF;

  CREATE TEMP TABLE IF NOT EXISTS _ab_rcpt (email_norm text, b int, grp smallint) ON COMMIT DROP;
  TRUNCATE pg_temp._ab_rcpt;
  INSERT INTO pg_temp._ab_rcpt(email_norm, b)
  SELECT r.email_norm, ccm.cplus_ab_bucket(_campaign, r.email_norm) FROM ccm.campaign_recipients(_org, _campaign) r
   WHERE r.test_allowed OR o.sending_mode <> 'internal_only';
  SELECT count(*) INTO n FROM pg_temp._ab_rcpt;
  IF n <> _count THEN PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('recipient_count', n, 'confirmed', _count)); END IF;
  -- Gesamtzahl gegen Tageskapazität/Monat, Absender, Impressum, Rechte, Marketing (Testgruppe heute prüft cplus_enqueue)
  PERFORM ccm.campaign_raise(ccm.campaign_blockers(o, l, c, ccm.campaign_member_role(_org, _user), n, false));
  IF n < k + 1 THEN PERFORM ccm.fail('invalid', '{"fields":{"audience":"ab_audience_too_small"}}'); END IF;
  n_test := ccm.cplus_ab_test_size(n, a.test_share, k);
  -- Testgruppe = die n_test kleinsten Eimer; reihum auf die Varianten verteilt
  WITH ranked AS (SELECT x.email_norm, row_number() OVER (ORDER BY x.b, x.email_norm) AS rn FROM pg_temp._ab_rcpt x)
  UPDATE pg_temp._ab_rcpt t SET grp = CASE WHEN r.rn <= n_test THEN ((r.rn - 1) % k) + 1 ELSE 0 END
    FROM ranked r WHERE r.email_norm = t.email_norm;
  DELETE FROM ccm.ab_assignments WHERE campaign_id = _campaign;
  INSERT INTO ccm.ab_assignments(org_id, campaign_id, email_hash, grp)
  SELECT _org, _campaign, ccm.email_hash(_org, x.email_norm), x.grp FROM pg_temp._ab_rcpt x;

  FOR v IN SELECT * FROM ccm.campaign_variants x WHERE x.campaign_id = _campaign ORDER BY x.label LOOP
    idx := idx + 1;
    -- Sprachfassungen: überschriebene Felder der Variante gelten für alle Sprachen (Feld aus den Sprachfassungen entfernen)
    drop_keys := ARRAY[]::text[];
    IF v.subject IS NOT NULL THEN drop_keys := array_append(drop_keys, 'subject'); END IF;
    IF v.preheader IS NOT NULL THEN drop_keys := array_append(drop_keys, 'preheader'); END IF;
    IF v.body_html IS NOT NULL THEN drop_keys := array_append(drop_keys, 'body_html'); END IF;
    SELECT coalesce(jsonb_object_agg(e.key, e.value - drop_keys), '{}'::jsonb) INTO lv FROM jsonb_each(c.locale_variants) e;
    INSERT INTO ccm.campaigns(org_id, created_by, name, subject, preheader, body_html, locale_variants, sender_id, audience_group_ids,
                              audience_tags, audience_segment_ids, template_id, tracking, ab_parent_id)
    VALUES (_org, _user, left(c.name, 114) || ' [' || v.label || ']', coalesce(v.subject, c.subject), coalesce(v.preheader, c.preheader),
            coalesce(v.body_html, c.body_html), lv, c.sender_id, c.audience_group_ids, c.audience_tags, c.audience_segment_ids,
            c.template_id, c.tracking, _campaign)
    RETURNING campaign_id INTO child;
    UPDATE ccm.campaign_variants SET child_campaign_id = child, updated_at = now() WHERE variant_id = v.variant_id;
    norms := ARRAY(SELECT x.email_norm FROM pg_temp._ab_rcpt x WHERE x.grp = idx ORDER BY x.email_norm);
    PERFORM ccm.cplus_enqueue(_org, _user, child, norms, true, _ip);
  END LOOP;

  PERFORM ccm.cplus_internal(true);
  UPDATE ccm.campaigns SET status = 'paused', paused_reason = 'ab_test', confirmed_count = n, queued_by = _user, started_at = now(),
         idempotency_key = _idem, idempotency_fingerprint = _fp, last_error = NULL, updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.cplus_internal(false);
  UPDATE ccm.ab_tests SET state = 'testing', started_by = _user, started_at = now(), decide_at = now() + make_interval(hours => wait_hours),
         test_count = n_test, remainder_count = n - n_test, last_error = NULL, updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.ab_started', 'campaign', _campaign::text,
                  jsonb_build_object('recipients', n, 'test_recipients', n_test, 'variants', k, 'criterion', a.criterion), _ip);
  RETURN jsonb_build_object('replay', false, 'campaign_id', _campaign, 'status', 'paused', 'ab_state', 'testing', 'recipients', n,
                            'test_recipients', n_test, 'remainder', n - n_test,
                            'decide_at', now() + make_interval(hours => a.wait_hours));
END $f$;

-- Ergebnisse je Variante (Zustellung aus Jobs, Messung aus tracking_counts der Kind-Kampagne)
CREATE OR REPLACE FUNCTION ccm.ab_variant_stats(_org text, _campaign uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce(jsonb_agg(jsonb_build_object(
           'variant_id', v.variant_id, 'label', v.label, 'child_campaign_id', v.child_campaign_id,
           'recipients', coalesce(j.recipients, 0), 'sent', coalesce(j.sent, 0), 'delivered', coalesce(j.delivered, 0),
           'bounced', coalesce(j.bounced, 0),
           'human_clicks', coalesce(t.clicks_h, 0), 'unique_clicks', t.uclick, 'unique_human_opens', t.uopen_h,
           'per_recipient_data', coalesce(t.has_per, false)) ORDER BY v.label), '[]'::jsonb)
    FROM ccm.campaign_variants v
    LEFT JOIN LATERAL (
      SELECT count(*) AS recipients, count(*) FILTER (WHERE sj.sent_at IS NOT NULL) AS sent,
             count(*) FILTER (WHERE mr.status IN ('delivered','complained')) AS delivered,
             count(*) FILTER (WHERE mr.status = 'bounced') AS bounced
        FROM ccm.send_jobs sj JOIN ccm.message_recipients mr ON mr.job_id = sj.job_id
       WHERE sj.campaign_id = v.child_campaign_id AND NOT sj.is_test) j ON true
    LEFT JOIN LATERAL (
      SELECT sum(x.n) FILTER (WHERE x.metric = 'click' AND x.ua_class = 'other' AND NOT x.scanner) AS clicks_h,
             sum(x.n) FILTER (WHERE x.metric = 'uclick') AS uclick,
             sum(x.n) FILTER (WHERE x.metric = 'uopen_h') AS uopen_h,
             bool_or(x.metric IN ('uclick','uopen','uopen_h')) AS has_per
        FROM ccm.tracking_counts x WHERE x.org_id = _org AND x.campaign_id = v.child_campaign_id) t ON true
   WHERE v.org_id = _org AND v.campaign_id = _campaign AND ccm.org_guard(_org) $f$;

-- Gewinner nach Kriterium: Rate = Wert / versandte Mails der Variante; Gleichstand -> frühere Variante (A vor B).
-- clicks: eindeutige Klicker (per_recipient) sonst menschliche Klicks ohne Scanner; opens: eindeutige menschliche Öffnungen.
CREATE OR REPLACE FUNCTION ccm.ab_pick_winner(_org text, _campaign uuid, _criterion text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s jsonb; best jsonb; second numeric; x jsonb; val numeric; rate numeric; rates jsonb := '[]'::jsonb; best_rate numeric := -1;
BEGIN
  s := ccm.ab_variant_stats(_org, _campaign);
  FOR x IN SELECT * FROM jsonb_array_elements(s) LOOP
    val := CASE WHEN _criterion = 'opens' THEN coalesce((x->>'unique_human_opens')::numeric, 0)
                WHEN (x->>'per_recipient_data')::boolean AND x->>'unique_clicks' IS NOT NULL THEN (x->>'unique_clicks')::numeric
                ELSE coalesce((x->>'human_clicks')::numeric, 0) END;
    rate := round(val / greatest(coalesce((x->>'sent')::numeric, 0), 1), 6);
    rates := rates || jsonb_build_array(jsonb_build_object('label', x->>'label', 'value', val, 'rate', rate));
    IF rate > best_rate THEN second := best_rate; best_rate := rate; best := x;
    ELSIF rate > coalesce(second, -1) THEN second := rate; END IF;
  END LOOP;
  RETURN jsonb_build_object('variant_id', best->>'variant_id', 'label', best->>'label', 'criterion', _criterion, 'rates', rates,
                            'tie', second IS NOT NULL AND second = best_rate, 'no_data', best_rate <= 0);
END $f$;

-- Handwahl (oder vorzeitige Entscheidung)
CREATE OR REPLACE FUNCTION ccm.ab_choose(_org text, _user uuid, _campaign uuid, _variant uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.ab_tests; lbl text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.ab_tests WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF a.state NOT IN ('testing','awaiting_choice') THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('state', a.state)); END IF;
  SELECT v.label INTO lbl FROM ccm.campaign_variants v WHERE v.campaign_id = _campaign AND v.variant_id = _variant;
  IF lbl IS NULL THEN PERFORM ccm.fail('invalid', '{"fields":{"variant_id":"not_found"}}'); END IF;
  UPDATE ccm.ab_tests SET winner_variant_id = _variant, decided_by = _user, decided_at = now(), state = 'winner_pending',
         winner_reason = jsonb_build_object('manual', true, 'label', lbl, 'criterion', a.criterion,
                                            'stats', ccm.ab_pick_winner(_org, _campaign, CASE WHEN a.criterion = 'opens' THEN 'opens' ELSE 'clicks' END)),
         next_try_at = NULL, updated_at = now()
   WHERE campaign_id = _campaign;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.ab_winner', 'campaign', _campaign::text, jsonb_build_object('label', lbl, 'manual', true), _ip);
  RETURN jsonb_build_object('state', 'winner_pending', 'winner', lbl);
END $f$;

-- Worker: fällige Schritte
CREATE OR REPLACE FUNCTION ccm.ab_due(_limit int) RETURNS TABLE(campaign_id uuid, org_id text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.campaign_id, a.org_id FROM ccm.ab_tests a JOIN ccm.campaigns c ON c.campaign_id = a.campaign_id
   WHERE (a.state IN ('testing','awaiting_choice','winner_pending') AND c.status = 'cancelled')
      OR (a.state = 'testing' AND a.decide_at <= now())
      OR (a.state = 'winner_pending' AND (a.next_try_at IS NULL OR a.next_try_at <= now()))
   ORDER BY a.decide_at LIMIT _limit $f$;

-- Worker: Gewinner bestimmen und Rest mit dem Gewinner über die Elternkampagne einreihen (Einwilligung, Sperren, Limits jetzt).
-- Reicht die Tageskapazität nicht, wird bis zum nächsten Tag gewartet (höchstens 7 Tage), sonst endet der Test mit 'failed'.
CREATE OR REPLACE FUNCTION ccm.ab_process(_campaign uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.ab_tests; c ccm.campaigns; w ccm.campaigns; _org text; win jsonb; norms text[]; n int; lim record; ch record;
        msg text; det text; code text; d jsonb;
BEGIN
  SELECT x.org_id INTO _org FROM ccm.ab_tests x WHERE x.campaign_id = _campaign;
  IF _org IS NULL THEN RETURN jsonb_build_object('skipped', true); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO a FROM ccm.ab_tests WHERE campaign_id = _campaign FOR UPDATE;
  SELECT * INTO c FROM ccm.campaigns WHERE campaign_id = _campaign FOR UPDATE;
  IF a.state NOT IN ('testing','awaiting_choice','winner_pending') THEN RETURN jsonb_build_object('skipped', true); END IF;

  IF c.status = 'cancelled' THEN
    FOR ch IN SELECT x.campaign_id FROM ccm.campaigns x WHERE x.ab_parent_id = _campaign LOOP
      PERFORM ccm.cplus_cancel(ch.campaign_id);
    END LOOP;
    UPDATE ccm.ab_tests SET state = 'cancelled', updated_at = now() WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'cancelled');
  END IF;

  IF a.state = 'testing' THEN
    IF a.decide_at > now() THEN RETURN jsonb_build_object('skipped', true); END IF;
    IF a.criterion = 'manual' THEN
      UPDATE ccm.ab_tests SET state = 'awaiting_choice', updated_at = now() WHERE campaign_id = _campaign;
      RETURN jsonb_build_object('state', 'awaiting_choice');
    END IF;
    win := ccm.ab_pick_winner(_org, _campaign, a.criterion);
    UPDATE ccm.ab_tests SET winner_variant_id = (win->>'variant_id')::uuid, winner_reason = win, decided_at = now(),
           state = 'winner_pending', next_try_at = NULL, updated_at = now()
     WHERE campaign_id = _campaign RETURNING * INTO a;
    PERFORM ccm.log(_org, NULL, 'system', 'campaign.ab_winner', 'campaign', _campaign::text,
                    jsonb_build_object('label', win->>'label', 'criterion', a.criterion, 'tie', win->'tie'), NULL);
  END IF;
  IF a.state <> 'winner_pending' THEN RETURN jsonb_build_object('state', a.state); END IF;

  -- Rest jetzt auswerten: aktuelle Zielgruppe (Einwilligung, Sperren, Pause) ∩ beim Start festgelegte Restgruppe
  norms := ARRAY(SELECT r.email_norm FROM ccm.campaign_recipients(_org, _campaign) r
                  WHERE EXISTS (SELECT 1 FROM ccm.ab_assignments x WHERE x.campaign_id = _campaign AND x.grp = 0
                                   AND x.email_hash = ccm.email_hash(_org, r.email_norm)));
  n := cardinality(norms);
  IF n = 0 THEN
    PERFORM ccm.cplus_internal(true);
    UPDATE ccm.campaigns SET status = 'sent', paused_reason = NULL, finished_at = now(), updated_at = now() WHERE campaign_id = _campaign;
    PERFORM ccm.cplus_internal(false);
    UPDATE ccm.ab_tests SET state = 'done', remainder_sent = 0, last_error = NULL, updated_at = now() WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'done', 'remainder', 0);
  END IF;
  SELECT * INTO lim FROM ccm.effective_limits(_org);
  IF lim.used_today + n > lim.daily_cap OR lim.used_month + n > lim.monthly_cap THEN
    IF now() > coalesce(a.decided_at, now()) + interval '7 days' THEN
      UPDATE ccm.ab_tests SET state = 'failed', last_error = jsonb_build_object('code', 'capacity_timeout', 'at', now()), updated_at = now()
       WHERE campaign_id = _campaign;
      RETURN jsonb_build_object('state', 'failed', 'error', 'capacity_timeout');
    END IF;
    UPDATE ccm.ab_tests SET next_try_at = CASE WHEN lim.used_month + n > lim.monthly_cap THEN now() + interval '6 hours' ELSE lim.resets_at END,
           last_error = jsonb_build_object('code', 'waiting_for_capacity', 'required', n,
                                           'remaining_today', greatest(lim.daily_cap - lim.used_today, 0), 'at', now()),
           updated_at = now()
     WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'winner_pending', 'waiting', 'capacity');
  END IF;
  BEGIN
    SELECT x.* INTO w FROM ccm.campaign_variants v JOIN ccm.campaigns x ON x.campaign_id = v.child_campaign_id
     WHERE v.variant_id = a.winner_variant_id;
    UPDATE ccm.campaigns SET subject = w.subject, preheader = w.preheader, body_html = w.body_html, locale_variants = w.locale_variants,
           updated_at = now()
     WHERE campaign_id = _campaign;
    n := ccm.cplus_enqueue(_org, a.started_by, _campaign, norms, true, NULL);
    UPDATE ccm.ab_tests SET state = 'done', remainder_sent = n, last_error = NULL, next_try_at = NULL, updated_at = now()
     WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'done', 'remainder', n);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    code := CASE WHEN msg LIKE 'ccm:%' THEN substr(msg, 5) ELSE 'error' END;
    d := CASE WHEN msg LIKE 'ccm:%' AND coalesce(det, '') <> '' THEN det::jsonb END;
    UPDATE ccm.ab_tests SET state = 'failed', last_error = jsonb_build_object('code', code, 'details', d, 'at', now()), updated_at = now()
     WHERE campaign_id = _campaign;
    UPDATE ccm.campaigns SET last_error = jsonb_build_object('code', code, 'details', d, 'at', now(), 'during', 'ab_remainder')
     WHERE campaign_id = _campaign;
    PERFORM ccm.log(_org, NULL, 'system', 'campaign.ab_failed', 'campaign', _campaign::text, jsonb_build_object('code', code), NULL);
    RETURN jsonb_build_object('state', 'failed', 'error', code);
  END;
END $f$;

-- =====================================================================================================
-- Versand zur Ortszeit der Empfänger: Jobs jetzt (Einwilligung, Limits, Reservierung wie Sofortversand), not_before je Empfänger.
-- Liegt die Ortszeit eines Empfängers bereits in der Vergangenheit, geht seine Mail sofort.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.cplus_valid_tz(_tz text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT _tz IS NOT NULL AND EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z WHERE z.name = _tz) $f$;

CREATE OR REPLACE FUNCTION ccm.cplus_local_plan(_org text, _campaign uuid, _local timestamp)
RETURNS TABLE(tz text, recipients int, send_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE otz text; mode text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT coalesce(o.timezone, 'Asia/Ho_Chi_Minh'), o.sending_mode INTO otz, mode FROM ccm.orgs o WHERE o.org_id = _org;
  RETURN QUERY
  WITH r AS (SELECT k.timezone AS ktz FROM ccm.campaign_recipients(_org, _campaign) x
               JOIN ccm.contacts k ON k.contact_id = x.contact_id
              WHERE x.test_allowed OR mode <> 'internal_only'),
       v AS (SELECT DISTINCT r.ktz FROM r WHERE r.ktz IS NOT NULL),
       ok AS (SELECT v.ktz FROM v WHERE ccm.cplus_valid_tz(v.ktz))
  SELECT coalesce(ok.ktz, otz), count(*)::int, (_local AT TIME ZONE coalesce(ok.ktz, otz))
    FROM r LEFT JOIN ok ON ok.ktz = r.ktz
   GROUP BY coalesce(ok.ktz, otz) ORDER BY 3;
END $f$;

CREATE OR REPLACE FUNCTION ccm.cplus_schedule_local(_org text, _user uuid, _campaign uuid, _idem uuid, _version int, _count int,
                                                    _fp bytea, _local timestamp, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; rep jsonb; r jsonb; otz text; plan jsonb; t0 timestamptz; t1 timestamptz; n int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  rep := ccm.campaign_idem(_org, _campaign, _idem, _fp);
  IF rep IS NOT NULL THEN RETURN rep; END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF c.status <> 'draft' THEN PERFORM ccm.fail('already_sent', jsonb_build_object('status', c.status)); END IF;
  IF c.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
  IF EXISTS (SELECT 1 FROM ccm.ab_tests x WHERE x.campaign_id = _campaign)
     OR EXISTS (SELECT 1 FROM ccm.campaign_followups x WHERE x.campaign_id = _campaign) THEN
    PERFORM ccm.fail('invalid_state', '{"reason":"not_supported_for_ab_or_followup"}');
  END IF;
  SELECT coalesce(o.timezone, 'Asia/Ho_Chi_Minh') INTO otz FROM ccm.orgs o WHERE o.org_id = _org;
  SELECT coalesce(jsonb_agg(jsonb_build_object('timezone', p.tz, 'recipients', p.recipients, 'send_at', p.send_at) ORDER BY p.send_at), '[]'::jsonb),
         min(p.send_at), max(p.send_at)
    INTO plan, t0, t1 FROM ccm.cplus_local_plan(_org, _campaign, _local) p;
  -- Ortszeit der Organisation muss in der Zukunft liegen; spätester Empfänger höchstens 30 Tage voraus
  IF (_local AT TIME ZONE otz) <= now() OR coalesce(t1, _local AT TIME ZONE otz) > now() + interval '30 days' THEN
    PERFORM ccm.fail('invalid', '{"fields":{"local_time":"out_of_range"}}');
  END IF;
  r := ccm.campaign_start(_org, _user, _campaign, _count, true, _ip);
  WITH t AS (SELECT j.job_id, (_local AT TIME ZONE CASE WHEN ccm.cplus_valid_tz(k.timezone) THEN k.timezone ELSE otz END) AS at
               FROM ccm.send_jobs j LEFT JOIN ccm.contacts k ON k.contact_id = j.contact_id
              WHERE j.campaign_id = _campaign AND NOT j.is_test AND j.status = 'queued')
  UPDATE ccm.send_jobs s SET not_before = t.at, next_attempt_at = t.at FROM t WHERE s.job_id = t.job_id AND t.at > now();
  GET DIAGNOSTICS n = ROW_COUNT;
  UPDATE ccm.campaigns SET idempotency_key = _idem, idempotency_fingerprint = _fp WHERE campaign_id = _campaign;
  INSERT INTO ccm.campaign_local_send(campaign_id, org_id, local_time, fallback_tz, first_at, last_at, by_timezone, created_by)
  VALUES (_campaign, _org, _local, otz, t0, t1, plan, _user)
  ON CONFLICT (campaign_id) DO UPDATE SET local_time = EXCLUDED.local_time, fallback_tz = EXCLUDED.fallback_tz,
     first_at = EXCLUDED.first_at, last_at = EXCLUDED.last_at, by_timezone = EXCLUDED.by_timezone;
  PERFORM ccm.log(_org, _user, NULL, 'campaign.scheduled_local', 'campaign', _campaign::text,
                  jsonb_build_object('recipients', r->'recipients', 'local_time', _local, 'deferred_jobs', n), _ip);
  RETURN r || jsonb_build_object('local_time', _local, 'first_at', t0, 'last_at', t1, 'deferred_jobs', n, 'by_timezone', plan);
END $f$;

-- =====================================================================================================
-- Folgeversand
-- =====================================================================================================
-- Adressen der Zielgruppe (noch ohne Einwilligungsprüfung; die macht cplus_enqueue)
CREATE OR REPLACE FUNCTION ccm.followup_norms(_org text, _campaign uuid) RETURNS text[]
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE f ccm.campaign_followups;
BEGIN
  SELECT * INTO f FROM ccm.campaign_followups WHERE campaign_id = _campaign AND org_id = _org;
  IF NOT FOUND THEN RETURN '{}'::text[]; END IF;
  IF f.audience = 'segment' THEN
    RETURN ARRAY(SELECT r.email_norm FROM ccm.campaign_recipients(_org, _campaign) r);
  END IF;
  -- erhalten: versandt und nicht gescheitert (Eltern- und A/B-Kind-Kampagnen)
  RETURN ARRAY(
    SELECT DISTINCT j.recipient_norm FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
     WHERE j.org_id = _org AND NOT j.is_test AND j.sent_at IS NOT NULL AND mr.status IN ('sent','delivered','delayed')
       AND (j.campaign_id = f.parent_id OR j.campaign_id IN (SELECT x.campaign_id FROM ccm.campaigns x WHERE x.ab_parent_id = f.parent_id))
       AND (f.audience = 'all_received' OR (
            -- nicht geklickt/nicht geöffnet: nur Empfänger mit Rechtsgrundlage für empfängerbezogene Messung (sonst unbekannt ->
            -- nicht dabei). Maschinelle Öffnungen (Apple MPP, Bots) und Link-Scanner zählen nicht; ein Klick gilt als Öffnung.
            ccm.tracking_job_mode(j.job_id)->>'mode' = 'per_recipient'
            AND NOT EXISTS (SELECT 1 FROM ccm.tracking_events e
                             WHERE e.job_id = j.job_id AND e.ua_class = 'other' AND NOT e.scanner
                               AND (e.kind = 'click' OR f.audience = 'non_openers')))));
END $f$;

CREATE OR REPLACE FUNCTION ccm.followup_estimate(_org text, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE norms text[]; mode text; n int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT sending_mode INTO mode FROM ccm.orgs WHERE org_id = _org;
  norms := ccm.followup_norms(_org, _campaign);
  SELECT count(*) INTO n FROM ccm.cplus_eligible(_org, norms) e
   WHERE mode <> 'internal_only' OR EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = e.email_norm);
  RETURN jsonb_build_object('candidates', cardinality(norms), 'eligible_now', n);
END $f$;

CREATE OR REPLACE FUNCTION ccm.followup_arm(_org text, _user uuid, _campaign uuid, _version int, _arm boolean, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE f ccm.campaign_followups; c ccm.campaigns; p ccm.campaigns; prob text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO f FROM ccm.campaign_followups WHERE org_id = _org AND campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO c FROM ccm.campaigns WHERE campaign_id = _campaign;
  SELECT * INTO p FROM ccm.campaigns WHERE campaign_id = f.parent_id;
  IF _arm THEN
    IF f.state <> 'draft' OR c.status <> 'draft' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('state', f.state)); END IF;
    IF c.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
    IF p.status IN ('cancelled') THEN PERFORM ccm.fail('invalid_state', '{"reason":"parent_cancelled"}'); END IF;
    IF f.audience IN ('non_clickers','non_openers') THEN
      prob := ccm.cplus_ab_criterion_problem(_org, 'opens', p.tracking);
      IF prob IS NOT NULL THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('audience', f.audience || '_requires_per_recipient_tracking'))); END IF;
    END IF;
    UPDATE ccm.campaign_followups SET state = 'armed', armed_by = _user, armed_at = now(), last_error = NULL, next_try_at = NULL,
           updated_at = now() WHERE campaign_id = _campaign;
  ELSE
    IF f.state <> 'armed' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('state', f.state)); END IF;
    UPDATE ccm.campaign_followups SET state = 'draft', updated_at = now() WHERE campaign_id = _campaign;
  END IF;
  PERFORM ccm.log(_org, _user, NULL, CASE WHEN _arm THEN 'campaign.followup_armed' ELSE 'campaign.followup_disarmed' END,
                  'campaign', _campaign::text, jsonb_build_object('audience', f.audience, 'delay_days', f.delay_days), _ip);
  RETURN jsonb_build_object('state', CASE WHEN _arm THEN 'armed' ELSE 'draft' END,
                            'due_at', CASE WHEN p.started_at IS NOT NULL THEN p.started_at + make_interval(days => f.delay_days) END);
END $f$;

CREATE OR REPLACE FUNCTION ccm.followup_due(_limit int) RETURNS TABLE(campaign_id uuid, org_id text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT f.campaign_id, f.org_id FROM ccm.campaign_followups f JOIN ccm.campaigns p ON p.campaign_id = f.parent_id
   WHERE f.state = 'armed' AND (f.next_try_at IS NULL OR f.next_try_at <= now())
     AND (p.status = 'cancelled'
          OR (p.started_at IS NOT NULL AND p.status IN ('sending','sent','paused') AND p.started_at + make_interval(days => f.delay_days) <= now()))
   ORDER BY f.armed_at LIMIT _limit $f$;

CREATE OR REPLACE FUNCTION ccm.followup_start(_campaign uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE f ccm.campaign_followups; p ccm.campaigns; _org text; norms text[]; n int; lim record; msg text; det text; code text; d jsonb;
BEGIN
  SELECT x.org_id INTO _org FROM ccm.campaign_followups x WHERE x.campaign_id = _campaign;
  IF _org IS NULL THEN RETURN jsonb_build_object('skipped', true); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  SELECT * INTO f FROM ccm.campaign_followups WHERE campaign_id = _campaign FOR UPDATE;
  IF f.state <> 'armed' THEN RETURN jsonb_build_object('skipped', true); END IF;
  SELECT * INTO p FROM ccm.campaigns WHERE campaign_id = f.parent_id;
  IF p.status = 'cancelled' THEN
    UPDATE ccm.campaign_followups SET state = 'cancelled', updated_at = now() WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'cancelled');
  END IF;
  norms := ccm.followup_norms(_org, _campaign);
  SELECT * INTO lim FROM ccm.effective_limits(_org);
  IF lim.used_today + cardinality(norms) > lim.daily_cap AND cardinality(norms) <= lim.daily_cap
     AND now() < p.started_at + make_interval(days => f.delay_days + 3) THEN
    UPDATE ccm.campaign_followups SET next_try_at = lim.resets_at,
           last_error = jsonb_build_object('code', 'waiting_for_capacity', 'required', cardinality(norms), 'at', now()), updated_at = now()
     WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'armed', 'waiting', 'capacity');
  END IF;
  BEGIN
    n := ccm.cplus_enqueue(_org, f.armed_by, _campaign, norms, true, NULL);
    UPDATE ccm.campaign_followups SET state = 'sent', started_at = now(), recipients = n, last_error = NULL, updated_at = now()
     WHERE campaign_id = _campaign;
    RETURN jsonb_build_object('state', 'sent', 'recipients', n);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    code := CASE WHEN msg LIKE 'ccm:%' THEN substr(msg, 5) ELSE 'error' END;
    d := CASE WHEN msg LIKE 'ccm:%' AND coalesce(det, '') <> '' THEN det::jsonb END;
    UPDATE ccm.campaign_followups SET state = 'failed', last_error = jsonb_build_object('code', code, 'details', d, 'at', now()),
           updated_at = now() WHERE campaign_id = _campaign;
    UPDATE ccm.campaigns SET last_error = jsonb_build_object('code', code, 'details', d, 'at', now(), 'during', 'followup_start')
     WHERE campaign_id = _campaign;
    PERFORM ccm.log(_org, NULL, 'system', 'campaign.followup_failed', 'campaign', _campaign::text, jsonb_build_object('code', code), NULL);
    RETURN jsonb_build_object('state', 'failed', 'error', code);
  END;
END $f$;

-- =====================================================================================================
-- Umfragen (öffentlich, Token in der API geprüft)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.poll_public(_poll uuid)
RETURNS TABLE(org_id text, campaign_id uuid, question text, options jsonb, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT p.org_id, p.campaign_id, p.question, p.options, p.status FROM ccm.polls p JOIN ccm.orgs o ON o.org_id = p.org_id
   WHERE p.poll_id = _poll AND o.status <> 'ended' AND ccm.cplus_feature(p.org_id, 'polls') $f$;

-- -> 'recorded' | 'closed' | NULL (unbekannt). Mit Job und Rechtsgrundlage per_recipient: eine Antwort je Empfänger
-- (Änderung erlaubt); sonst nur anonymer Zähler.
CREATE OR REPLACE FUNCTION ccm.poll_record(_poll uuid, _option int, _job uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE p ccm.polls; per boolean := false;
BEGIN
  SELECT * INTO p FROM ccm.polls WHERE poll_id = _poll;
  IF NOT FOUND OR NOT ccm.cplus_feature(p.org_id, 'polls') THEN RETURN NULL; END IF;
  IF _option IS NULL OR _option < 0 OR _option >= jsonb_array_length(p.options) THEN RETURN NULL; END IF;
  IF p.status <> 'open' THEN RETURN 'closed'; END IF;
  IF _job IS NOT NULL AND EXISTS (
       SELECT 1 FROM ccm.send_jobs j WHERE j.job_id = _job AND j.org_id = p.org_id AND NOT j.is_test
          AND (j.campaign_id = p.campaign_id OR j.campaign_id IN (SELECT x.campaign_id FROM ccm.campaigns x WHERE x.ab_parent_id = p.campaign_id))) THEN
    PERFORM set_config('ccm.org_id', p.org_id, true);         -- org_guard in tracking_job_mode/org_feature
    per := ccm.tracking_job_mode(_job)->>'mode' = 'per_recipient';
  END IF;
  IF per THEN
    INSERT INTO ccm.poll_answers(poll_id, org_id, job_id, option) VALUES (_poll, p.org_id, _job, _option)
    ON CONFLICT (poll_id, job_id) DO UPDATE SET option = EXCLUDED.option, at = now();
  ELSE
    INSERT INTO ccm.poll_counts(poll_id, org_id, option, n) VALUES (_poll, p.org_id, _option, 1)
    ON CONFLICT (poll_id, option) DO UPDATE SET n = ccm.poll_counts.n + 1;
  END IF;
  RETURN 'recorded';
END $f$;

CREATE OR REPLACE FUNCTION ccm.poll_results(_org text, _poll uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE p ccm.polls; res jsonb; tot int; per int; anon int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO p FROM ccm.polls WHERE org_id = _org AND poll_id = _poll;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT coalesce(sum(1), 0) INTO per FROM ccm.poll_answers a WHERE a.poll_id = _poll;
  SELECT coalesce(sum(c.n), 0) INTO anon FROM ccm.poll_counts c WHERE c.poll_id = _poll;
  tot := per + anon;
  SELECT jsonb_agg(jsonb_build_object('index', o.i - 1, 'label', o.v,
           'count', coalesce((SELECT count(*) FROM ccm.poll_answers a WHERE a.poll_id = _poll AND a.option = o.i - 1), 0)
                  + coalesce((SELECT c.n FROM ccm.poll_counts c WHERE c.poll_id = _poll AND c.option = o.i - 1), 0)) ORDER BY o.i)
    INTO res FROM jsonb_array_elements_text(p.options) WITH ORDINALITY o(v, i);
  SELECT jsonb_agg(x || jsonb_build_object('share', CASE WHEN tot > 0 THEN round((x->>'count')::numeric / tot, 4) END))
    INTO res FROM jsonb_array_elements(res) x;
  RETURN jsonb_build_object('poll_id', p.poll_id, 'campaign_id', p.campaign_id, 'question', p.question, 'status', p.status,
                            'options', res, 'total', tot, 'per_recipient_answers', per, 'anonymous_answers', anon);
END $f$;

-- =====================================================================================================
-- Präferenzcenter (öffentlich, Token = Abmelde-Token, geprüft in der API)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.pc_state(_org text, _email_norm text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.preference_settings; k ccm.contacts; topics jsonb; sup boolean; cs text;
BEGIN
  SELECT * INTO s FROM ccm.preference_settings WHERE org_id = _org;
  IF NOT FOUND OR NOT s.enabled OR NOT ccm.cplus_feature(_org, 'preference_center') THEN
    RETURN jsonb_build_object('enabled', false);
  END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND email_norm = _email_norm;
  sup := EXISTS (SELECT 1 FROM ccm.suppressions x WHERE x.org_id = _org AND x.email_hash = ccm.email_hash(_org, _email_norm)
                   AND x.scope IN ('all','marketing'));
  IF k.contact_id IS NOT NULL THEN
    SELECT x.status INTO cs FROM ccm.consents x WHERE x.org_id = _org AND x.contact_id = k.contact_id AND x.purpose = 'marketing'
     ORDER BY x.at DESC, x.consent_id DESC LIMIT 1;
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('group_id', g.group_id, 'name', g.name, 'label', g.topic_label,
           'description', g.topic_description,
           'member', k.contact_id IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.contact_group_members m
                                                           WHERE m.group_id = g.group_id AND m.contact_id = k.contact_id))
           ORDER BY g.name), '[]'::jsonb)
    INTO topics FROM ccm.contact_groups g WHERE g.org_id = _org AND g.public_topic;
  RETURN jsonb_build_object('enabled', true, 'allow_pause', s.allow_pause, 'allow_language', s.allow_language, 'intro', s.intro,
                            'contact_known', k.contact_id IS NOT NULL, 'locale', k.locale,
                            'paused_until', CASE WHEN k.marketing_paused_until > now() THEN k.marketing_paused_until END,
                            'suppressed', sup, 'consent', coalesce(cs, 'none'), 'topics', topics);
END $f$;

CREATE OR REPLACE FUNCTION ccm.pc_apply(_org text, _email_norm text, _topics uuid[], _locale text, _pause_days int, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.preference_settings; k ccm.contacts; added int := 0; removed int := 0;
BEGIN
  SELECT * INTO s FROM ccm.preference_settings WHERE org_id = _org;
  IF NOT FOUND OR NOT s.enabled OR NOT ccm.cplus_feature(_org, 'preference_center') THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND email_norm = _email_norm FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('contact_known', false); END IF;
  -- Themen: nur öffentliche Gruppen der Organisation
  DELETE FROM ccm.contact_group_members m USING ccm.contact_groups g
   WHERE m.group_id = g.group_id AND g.org_id = _org AND g.public_topic AND m.contact_id = k.contact_id
     AND NOT (g.group_id = ANY (coalesce(_topics, '{}'::uuid[])));
  GET DIAGNOSTICS removed = ROW_COUNT;
  INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id)
  SELECT _org, g.group_id, k.contact_id FROM ccm.contact_groups g
   WHERE g.org_id = _org AND g.public_topic AND g.group_id = ANY (coalesce(_topics, '{}'::uuid[]))
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS added = ROW_COUNT;
  IF s.allow_language AND _locale IN ('en','de','vi') THEN
    UPDATE ccm.contacts SET locale = _locale, updated_at = now() WHERE contact_id = k.contact_id;
  END IF;
  IF s.allow_pause AND _pause_days IS NOT NULL THEN
    UPDATE ccm.contacts SET marketing_paused_until = CASE WHEN _pause_days IN (30, 90) THEN now() + make_interval(days => _pause_days) END,
           updated_at = now()
     WHERE contact_id = k.contact_id;
  END IF;
  PERFORM ccm.log(_org, NULL, 'recipient', 'contact.preferences_changed', 'contact', k.contact_id::text,
                  jsonb_build_object('topics_added', added, 'topics_removed', removed,
                                     'locale', CASE WHEN s.allow_language AND _locale IN ('en','de','vi') THEN _locale END,
                                     'pause_days', CASE WHEN s.allow_pause THEN _pause_days END), _ip);
  RETURN jsonb_build_object('contact_known', true, 'topics_added', added, 'topics_removed', removed);
END $f$;

-- =====================================================================================================
-- Archiv (öffentlich): nur veröffentlichte, versandte Kampagnen; Inhalte als Vorlage (Platzhalter rendert die API neutral)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.archive_public_list(_org text)
RETURNS TABLE(slug text, subject text, locale_variants jsonb, published_at timestamptz, sent_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.slug, c.subject, c.locale_variants, a.published_at, c.started_at
    FROM ccm.campaign_archive a JOIN ccm.campaigns c ON c.campaign_id = a.campaign_id JOIN ccm.orgs o ON o.org_id = a.org_id
   WHERE a.org_id = _org AND a.published AND c.status IN ('sending','sent') AND c.ab_parent_id IS NULL AND o.status <> 'ended'
     AND ccm.cplus_feature(_org, 'archive')
   ORDER BY c.started_at DESC NULLS LAST LIMIT 200 $f$;

CREATE OR REPLACE FUNCTION ccm.archive_public_get(_org text, _slug text)
RETURNS TABLE(subject text, preheader text, body_html text, locale_variants jsonb, sent_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT c.subject, c.preheader, c.body_html, c.locale_variants, c.started_at
    FROM ccm.campaign_archive a JOIN ccm.campaigns c ON c.campaign_id = a.campaign_id JOIN ccm.orgs o ON o.org_id = a.org_id
   WHERE a.org_id = _org AND a.slug = _slug AND a.published AND c.status IN ('sending','sent') AND c.ab_parent_id IS NULL
     AND o.status <> 'ended' AND ccm.cplus_feature(_org, 'archive') $f$;

-- Kampagnenliste: Empfänger und Öffnungsrate. Rate nur mit empfängerbezogener Messung (eindeutige menschliche Öffnungen,
-- ohne Apple MPP/Bots) und ab 5 erreichten Empfängern, sonst NULL. Bei A/B-Tests inkl. Varianten.
CREATE OR REPLACE FUNCTION ccm.cplus_campaign_rows(_org text, _ids uuid[])
RETURNS TABLE(campaign_id uuid, recipients int, reached int, open_rate numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT c.campaign_id,
         coalesce(nullif(j.n, 0), c.confirmed_count)::int,
         coalesce(j.reached, 0)::int,
         CASE WHEN c.tracking = 'per_recipient' AND s.mode = 'per_recipient' AND coalesce(ccm.cplus_feature(_org, 'tracking'), false)
                   AND coalesce(j.reached, 0) >= 5
              THEN round(least(coalesce(t.u, 0)::numeric / j.reached, 1), 4) END
    FROM ccm.campaigns c
    LEFT JOIN ccm.tracking_settings s ON s.org_id = c.org_id
    LEFT JOIN LATERAL (
      SELECT count(*) AS n, count(*) FILTER (WHERE sj.sent_at IS NOT NULL AND mr.status NOT IN ('bounced','failed','suppressed')) AS reached
        FROM ccm.send_jobs sj JOIN ccm.message_recipients mr ON mr.job_id = sj.job_id
       WHERE NOT sj.is_test AND (sj.campaign_id = c.campaign_id
             OR sj.campaign_id IN (SELECT x.campaign_id FROM ccm.campaigns x WHERE x.ab_parent_id = c.campaign_id))) j ON true
    LEFT JOIN LATERAL (
      SELECT sum(x.n) AS u FROM ccm.tracking_counts x
       WHERE x.org_id = _org AND x.metric = 'uopen_h' AND (x.campaign_id = c.campaign_id
             OR x.campaign_id IN (SELECT y.campaign_id FROM ccm.campaigns y WHERE y.ab_parent_id = c.campaign_id))) t ON true
   WHERE c.org_id = _org AND c.campaign_id = ANY (coalesce(_ids, '{}'::uuid[])) AND ccm.org_guard(_org) $f$;

-- Medien öffentlich (zufällige ID, nur Bildtypen)
CREATE OR REPLACE FUNCTION ccm.media_public(_org text, _media uuid)
RETURNS TABLE(filename text, content_type text, data bytea, sha256 bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT m.filename, m.content_type, m.data, m.sha256 FROM ccm.media m JOIN ccm.orgs o ON o.org_id = m.org_id
   WHERE m.org_id = _org AND m.media_id = _media AND o.status <> 'ended' $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.cplus_forget_contact(), ccm.cplus_eligible(text, text[]), ccm.cplus_campaign_guard(), ccm.cplus_internal(boolean),
  ccm.cplus_feature(text, text), ccm.cplus_enqueue(text, uuid, uuid, text[], boolean, inet), ccm.cplus_cancel(uuid),
  ccm.cplus_ab_bucket(uuid, text), ccm.cplus_ab_test_size(int, int, int), ccm.cplus_ab_criterion_problem(text, text, text),
  ccm.ab_check(text, uuid, uuid), ccm.ab_start(text, uuid, uuid, uuid, int, int, bytea, inet), ccm.ab_variant_stats(text, uuid),
  ccm.ab_pick_winner(text, uuid, text), ccm.ab_choose(text, uuid, uuid, uuid, inet), ccm.ab_due(int), ccm.ab_process(uuid),
  ccm.cplus_valid_tz(text), ccm.cplus_local_plan(text, uuid, timestamp),
  ccm.cplus_schedule_local(text, uuid, uuid, uuid, int, int, bytea, timestamp, inet),
  ccm.followup_norms(text, uuid), ccm.followup_estimate(text, uuid), ccm.followup_arm(text, uuid, uuid, int, boolean, inet),
  ccm.followup_due(int), ccm.followup_start(uuid), ccm.poll_public(uuid), ccm.poll_record(uuid, int, uuid), ccm.poll_results(text, uuid),
  ccm.pc_state(text, text), ccm.pc_apply(text, text, uuid[], text, int, inet), ccm.archive_public_list(text),
  ccm.archive_public_get(text, text), ccm.media_public(text, uuid), ccm.cplus_campaign_rows(text, uuid[])
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.cplus_ab_bucket(uuid, text), ccm.cplus_ab_test_size(int, int, int), ccm.cplus_valid_tz(text)
  TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.ab_check(text, uuid, uuid), ccm.ab_start(text, uuid, uuid, uuid, int, int, bytea, inet),
  ccm.ab_variant_stats(text, uuid), ccm.ab_pick_winner(text, uuid, text), ccm.ab_choose(text, uuid, uuid, uuid, inet),
  ccm.cplus_local_plan(text, uuid, timestamp), ccm.cplus_schedule_local(text, uuid, uuid, uuid, int, int, bytea, timestamp, inet),
  ccm.followup_estimate(text, uuid), ccm.followup_arm(text, uuid, uuid, int, boolean, inet),
  ccm.poll_public(uuid), ccm.poll_record(uuid, int, uuid), ccm.poll_results(text, uuid),
  ccm.pc_state(text, text), ccm.pc_apply(text, text, uuid[], text, int, inet),
  ccm.archive_public_list(text), ccm.archive_public_get(text, text), ccm.media_public(text, uuid),
  ccm.cplus_campaign_rows(text, uuid[])
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.ab_due(int), ccm.ab_process(uuid), ccm.followup_due(int), ccm.followup_start(uuid)
  TO ccm_worker;
RESET ROLE;
