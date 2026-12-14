-- RyhCC Mail – Strang Öffnungen/Klicks: datenschutzfreundliche Messung (Opt-in) und erweiterte Statistik.
--
-- Grundsätze (Entscheidung in docs/ENTSCHEIDUNGEN.md, Abschnitt „Öffnungs- und Klickmessung“)
-- - Standard überall AUS. Messung nur, wenn die Organisation sie einschaltet (ccm.tracking_settings.mode) UND die einzelne
--   Kampagne sie einschaltet (ccm.campaigns.tracking). Wirksam ist immer das Kleinere von beiden.
-- - aggregate: Zähler je Kampagne/Link ohne Empfängerbezug. Tokens enthalten nur Link bzw. Kampagne, nie einen Job.
-- - per_recipient: nur für Kampagnen (Marketing), nur mit bestätigter Rechtsgrundlage der Organisation und nur für Kontakte,
--   deren jüngste Marketing-Einwilligung eine Textfassung hat, die die Messung abdeckt (Liste consent_versions der
--   Organisation) oder deren Nachweis ausdrücklich evidence.tracking = true enthält. Sonst fällt der Empfänger auf aggregate.
--   Gespeichert werden je Ereignis nur Job, Art, UA-Klasse (bot/apple_mpp/other), Scanner-Kennzeichen und Zeit –
--   keine IP (auch nicht gekürzt oder gehasht), kein vollständiger User-Agent.
-- - Reguläre Nachrichten: nie je Empfänger; höchstens Klickzählung (aggregate), wenn die Organisation regular_clicks einschaltet.
--   Unterhaltungen (conversation) und Testversand werden nie gemessen.
-- - Abmelde-, Bestätigungs- (DOI) und Veranstaltungslinks werden nie umgeschrieben (ccm/tracking.py).
-- - Empfänger können die Messung abschalten (ccm.tracking_optouts, Hash wie Sperrliste); vorhandene Rohdaten werden gelöscht.
-- - Rohereignisse (ccm.tracking_events) werden nach 90 Tagen gelöscht (w_tracking); Zähler (ccm.tracking_counts) bleiben.
-- - Öffnungen sind unzuverlässig (Apple Mail Privacy Protection, Scanner) und werden getrennt als Maschinenöffnungen
--   ausgewiesen; sie steuern nichts automatisch.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Tariffunktion (gehört dem Betreiber-Strang 090; hier nur, falls noch nicht vorhanden)
-- =====================================================================================================
DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname = 'ccm' AND p.proname = 'org_feature') THEN
    EXECUTE $def$
CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$ SELECT true $f$
$def$;
  END IF;
END $do$;

-- =====================================================================================================
-- Einstellungen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.tracking_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  mode text NOT NULL DEFAULT 'off' CHECK (mode IN ('off','aggregate','per_recipient')),
  track_opens boolean NOT NULL DEFAULT true,          -- Zählpixel (nur Kampagnen); Klicks immer, wenn mode <> off
  regular_clicks boolean NOT NULL DEFAULT false,      -- reguläre Einzelnachrichten: nur Klickzählung ohne Empfängerbezug
  track_mailto boolean NOT NULL DEFAULT false,        -- mailto-Links zählen (Standard: nein)
  legal_basis text CHECK (length(legal_basis) <= 2000),
  basis_confirmed_by uuid, basis_confirmed_at timestamptz,
  consent_versions text[] NOT NULL DEFAULT '{}' CHECK (cardinality(consent_versions) <= 20),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (mode <> 'per_recipient' OR (length(btrim(coalesce(legal_basis, ''))) >= 20
                                     AND basis_confirmed_by IS NOT NULL AND basis_confirmed_at IS NOT NULL)));

ALTER TABLE ccm.campaigns ADD COLUMN IF NOT EXISTS tracking text NOT NULL DEFAULT 'off'
  CHECK (tracking IN ('off','aggregate','per_recipient'));

-- Links: Ziel-URL steht nur hier; der Token trägt die link_id (kein offener Redirect)
CREATE TABLE IF NOT EXISTS ccm.tracked_links (
  link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid REFERENCES ccm.campaigns(campaign_id) ON DELETE CASCADE,
  message_id uuid REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  position int NOT NULL CHECK (position BETWEEN 1 AND 500),
  url text NOT NULL CHECK (length(url) BETWEEN 8 AND 2048 AND url ~* '^(https?://[^/\s]|mailto:[^\s])' AND url !~ '[[:space:]<>"\\]'),
  url_md5 text GENERATED ALWAYS AS (md5(url)) STORED,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (num_nonnulls(campaign_id, message_id) = 1),
  CONSTRAINT tracked_links_key UNIQUE NULLS NOT DISTINCT (campaign_id, message_id, position, url_md5));
CREATE INDEX IF NOT EXISTS tracked_links_message ON ccm.tracked_links(message_id) WHERE message_id IS NOT NULL;

-- Rohereignisse nur im Modus per_recipient (für Eindeutigkeit); Aufbewahrung 90 Tage. Keine IP, kein User-Agent.
CREATE TABLE IF NOT EXISTS ccm.tracking_events (
  id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid, message_id uuid, link_id uuid,
  job_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('open','click')),
  ua_class text NOT NULL CHECK (ua_class IN ('bot','apple_mpp','other')),
  scanner boolean NOT NULL DEFAULT false,
  at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS tracking_events_job ON ccm.tracking_events(job_id, kind);
CREATE INDEX IF NOT EXISTS tracking_events_at ON ccm.tracking_events(at);

-- Zähler (bleiben dauerhaft). metric: open, click (alle Ereignisse); uopen, uopen_h, uclick (eindeutig je Empfänger, nur
-- per_recipient). domain_group/locale nur bei per_recipient bekannt, sonst 'unknown'. tto_bucket: Zeit bis zur Öffnung.
CREATE TABLE IF NOT EXISTS ccm.tracking_counts (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  campaign_id uuid, message_id uuid, link_id uuid,
  at_hour timestamptz NOT NULL,
  metric text NOT NULL CHECK (metric IN ('open','click','uopen','uopen_h','uclick')),
  ua_class text NOT NULL CHECK (ua_class IN ('bot','apple_mpp','other')),
  scanner boolean NOT NULL DEFAULT false,
  domain_group text NOT NULL DEFAULT 'unknown' CHECK (domain_group IN ('gmail','outlook','yahoo','other','unknown')),
  locale text NOT NULL DEFAULT 'unknown' CHECK (locale IN ('en','de','vi','unknown')),
  tto_bucket smallint CHECK (tto_bucket BETWEEN 0 AND 7),
  n int NOT NULL DEFAULT 0 CHECK (n >= 0),
  CONSTRAINT tracking_counts_key UNIQUE NULLS NOT DISTINCT
    (org_id, campaign_id, message_id, link_id, at_hour, metric, ua_class, scanner, domain_group, locale, tto_bucket));
CREATE INDEX IF NOT EXISTS tracking_counts_campaign ON ccm.tracking_counts(campaign_id) WHERE campaign_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS tracking_counts_org_hour ON ccm.tracking_counts(org_id, at_hour);

-- Widerspruch eines Empfängers gegen die Messung (Hash wie ccm.suppressions, überlebt das Löschen des Kontakts)
CREATE TABLE IF NOT EXISTS ccm.tracking_optouts (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email_hash bytea NOT NULL,
  at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, email_hash));

-- Organisationsstatistik über Zeiträume (GROUP BY Tag)
CREATE INDEX IF NOT EXISTS send_jobs_org_sent ON ccm.send_jobs(org_id, sent_at);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['tracking_settings','tracked_links','tracking_events','tracking_counts','tracking_optouts'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
-- Lesen der Einstellungen im Mandantenkontext; alles Schreiben und alle Auswertungen nur über Funktionen
GRANT SELECT ON ccm.tracking_settings TO ccm_app, ccm_worker;

-- =====================================================================================================
-- Hilfsfunktionen
-- =====================================================================================================
-- Anbietergruppe der Empfängeradresse (keine vollständigen Adressen in Auswertungen)
CREATE OR REPLACE FUNCTION ccm.domain_group(_email text) RETURNS text LANGUAGE sql IMMUTABLE AS $f$
  SELECT CASE WHEN d IN ('gmail.com','googlemail.com') THEN 'gmail'
              WHEN d ~ '^(outlook|hotmail|live|msn|windowslive)\.' THEN 'outlook'
              WHEN d ~ '^(yahoo|ymail|rocketmail)\.' THEN 'yahoo'
              ELSE 'other' END
    FROM (SELECT lower(split_part(coalesce(_email, ''), '@', 2)) AS d) x $f$;

-- Sprachfassung wie w_campaigns.pick_locale: Kontakt (en/de/vi), sonst Standard der Organisation, sonst en
CREATE OR REPLACE FUNCTION ccm.tracking_locale(_contact text, _org_default text) RETURNS text LANGUAGE sql IMMUTABLE AS $f$
  SELECT CASE WHEN lower(left(btrim(coalesce(_contact, '')), 2)) IN ('en','de','vi') THEN lower(left(btrim(_contact), 2))
              WHEN _org_default IN ('en','de','vi') THEN _org_default ELSE 'en' END $f$;

-- Zeit bis zur Öffnung: 0 <1h, 1 1–3h, 2 3–6h, 3 6–12h, 4 12–24h, 5 1–2d, 6 2–7d, 7 >7d
CREATE OR REPLACE FUNCTION ccm.tto_bucket(_d interval) RETURNS smallint LANGUAGE sql IMMUTABLE AS $f$
  SELECT (CASE WHEN _d IS NULL OR _d < interval '0' THEN NULL
               WHEN _d < interval '1 hour' THEN 0 WHEN _d < interval '3 hours' THEN 1 WHEN _d < interval '6 hours' THEN 2
               WHEN _d < interval '12 hours' THEN 3 WHEN _d < interval '24 hours' THEN 4 WHEN _d < interval '48 hours' THEN 5
               WHEN _d < interval '7 days' THEN 6 ELSE 7 END)::smallint $f$;

CREATE OR REPLACE FUNCTION ccm.tracking_bump(_org text, _camp uuid, _msg uuid, _link uuid, _hour timestamptz, _metric text,
                                             _cls text, _scan boolean, _dom text, _loc text, _bucket smallint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  INSERT INTO ccm.tracking_counts AS t (org_id, campaign_id, message_id, link_id, at_hour, metric, ua_class, scanner, domain_group,
                                        locale, tto_bucket, n)
  VALUES (_org, _camp, _msg, _link, _hour, _metric, _cls, _scan, _dom, _loc, _bucket, 1)
  ON CONFLICT ON CONSTRAINT tracking_counts_key DO UPDATE SET n = t.n + 1 $f$;

-- =====================================================================================================
-- Einstellungen lesen/ändern (API)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.tracking_settings_view(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.tracking_settings;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO s FROM ccm.tracking_settings x WHERE x.org_id = _org;
  RETURN jsonb_build_object(
    'mode', coalesce(s.mode, 'off'), 'track_opens', coalesce(s.track_opens, true),
    'regular_clicks', coalesce(s.regular_clicks, false), 'track_mailto', coalesce(s.track_mailto, false),
    'legal_basis', s.legal_basis, 'legal_basis_confirmed', s.basis_confirmed_at IS NOT NULL,
    'legal_basis_confirmed_at', s.basis_confirmed_at,
    'legal_basis_confirmed_by', (SELECT u.display_name FROM ccm.users u WHERE u.user_id = s.basis_confirmed_by),
    'consent_versions', coalesce(to_jsonb(s.consent_versions), '[]'::jsonb),
    'known_consent_versions', (SELECT coalesce(jsonb_agg(q.v ORDER BY q.v), '[]'::jsonb)
                                 FROM (SELECT DISTINCT k.text_version AS v FROM ccm.consents k
                                        WHERE k.org_id = _org AND k.purpose = 'marketing' AND k.text_version IS NOT NULL LIMIT 50) q),
    'plan_allows', coalesce(ccm.org_feature(_org, 'tracking'), false),
    'retention_days', 90, 'updated_at', s.updated_at);
END $f$;

CREATE OR REPLACE FUNCTION ccm.tracking_settings_set(_org text, _user uuid, _mode text, _opens boolean, _regular_clicks boolean,
                                                     _mailto boolean, _basis text, _confirm boolean, _versions text[], _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE prev ccm.tracking_settings; v_basis text := nullif(btrim(coalesce(_basis, '')), ''); v_by uuid; v_at timestamptz;
        v_versions text[] := ARRAY(SELECT DISTINCT btrim(x) FROM unnest(coalesce(_versions, '{}'::text[])) x WHERE btrim(x) <> '');
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'org.settings') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _mode IS NULL OR _mode NOT IN ('off','aggregate','per_recipient') THEN
    PERFORM ccm.fail('invalid', '{"fields":{"mode":"invalid"}}');
  END IF;
  IF _mode <> 'off' AND NOT coalesce(ccm.org_feature(_org, 'tracking'), false) THEN
    PERFORM ccm.fail('forbidden', '{"reason":"plan_feature_missing"}');
  END IF;
  IF cardinality(v_versions) > 20 OR EXISTS (SELECT 1 FROM unnest(v_versions) x WHERE length(x) > 100) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"consent_versions":"invalid"}}');
  END IF;
  IF v_basis IS NOT NULL AND length(v_basis) > 2000 THEN PERFORM ccm.fail('invalid', '{"fields":{"legal_basis":"too_long"}}'); END IF;
  SELECT * INTO prev FROM ccm.tracking_settings x WHERE x.org_id = _org FOR UPDATE;
  -- Bestätigung gilt für genau diesen Text; geänderter Text braucht eine neue Bestätigung
  IF v_basis IS NOT NULL AND coalesce(_confirm, false) THEN
    v_by := _user; v_at := now();
  ELSIF v_basis IS NOT NULL AND v_basis = prev.legal_basis AND prev.basis_confirmed_at IS NOT NULL THEN
    v_by := prev.basis_confirmed_by; v_at := prev.basis_confirmed_at;
  END IF;
  IF _mode = 'per_recipient' THEN
    IF v_basis IS NULL OR length(v_basis) < 20 THEN PERFORM ccm.fail('invalid', '{"fields":{"legal_basis":"required"}}'); END IF;
    IF v_at IS NULL THEN PERFORM ccm.fail('invalid', '{"fields":{"confirm_legal_basis":"required"}}'); END IF;
  END IF;
  INSERT INTO ccm.tracking_settings AS t (org_id, mode, track_opens, regular_clicks, track_mailto, legal_basis, basis_confirmed_by,
                                          basis_confirmed_at, consent_versions, updated_by, updated_at)
  VALUES (_org, _mode, coalesce(_opens, true), coalesce(_regular_clicks, false), coalesce(_mailto, false), v_basis, v_by, v_at,
          v_versions, _user, now())
  ON CONFLICT (org_id) DO UPDATE SET mode = EXCLUDED.mode, track_opens = EXCLUDED.track_opens,
         regular_clicks = EXCLUDED.regular_clicks, track_mailto = EXCLUDED.track_mailto, legal_basis = EXCLUDED.legal_basis,
         basis_confirmed_by = EXCLUDED.basis_confirmed_by, basis_confirmed_at = EXCLUDED.basis_confirmed_at,
         consent_versions = EXCLUDED.consent_versions, updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at;
  PERFORM ccm.log(_org, _user, NULL, 'tracking.settings_changed', 'org', _org,
                  jsonb_build_object('mode', _mode, 'previous_mode', coalesce(prev.mode, 'off'), 'track_opens', coalesce(_opens, true),
                                     'regular_clicks', coalesce(_regular_clicks, false), 'track_mailto', coalesce(_mailto, false),
                                     'legal_basis_confirmed', v_at IS NOT NULL,
                                     'legal_basis_newly_confirmed', v_at IS NOT NULL AND v_at IS DISTINCT FROM prev.basis_confirmed_at,
                                     'consent_versions', cardinality(v_versions)), _ip);
  RETURN ccm.tracking_settings_view(_org);
END $f$;

-- Messung je Kampagne (nur im Entwurf; erhöht die Version, damit die Versandbestätigung neu erfolgt)
CREATE OR REPLACE FUNCTION ccm.campaign_tracking_view(_org text, _campaign uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; v_org_mode text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns x WHERE x.org_id = _org AND x.campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT coalesce(max(x.mode), 'off') INTO v_org_mode FROM ccm.tracking_settings x WHERE x.org_id = _org;
  RETURN jsonb_build_object('campaign_id', c.campaign_id, 'status', c.status, 'version', c.version, 'mode', c.tracking,
    'org_mode', v_org_mode,
    'effective_mode', CASE WHEN c.tracking = 'off' OR v_org_mode = 'off' THEN 'off'
                           WHEN c.tracking = 'per_recipient' AND v_org_mode = 'per_recipient' THEN 'per_recipient'
                           ELSE 'aggregate' END,
    'allowed_modes', CASE v_org_mode WHEN 'per_recipient' THEN '["off","aggregate","per_recipient"]'::jsonb
                                     WHEN 'aggregate' THEN '["off","aggregate"]'::jsonb ELSE '["off"]'::jsonb END,
    'editable', c.status = 'draft');
END $f$;

CREATE OR REPLACE FUNCTION ccm.campaign_tracking_set(_org text, _user uuid, _campaign uuid, _mode text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; v_org_mode text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns x WHERE x.org_id = _org AND x.campaign_id = _campaign FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.campaign_has_perm(_org, _user, 'campaigns.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _mode IS NULL OR _mode NOT IN ('off','aggregate','per_recipient') THEN PERFORM ccm.fail('invalid', '{"fields":{"mode":"invalid"}}'); END IF;
  IF c.status <> 'draft' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status)); END IF;
  SELECT coalesce(max(x.mode), 'off') INTO v_org_mode FROM ccm.tracking_settings x WHERE x.org_id = _org;
  IF NOT (_mode = 'off' OR (_mode = 'aggregate' AND v_org_mode IN ('aggregate','per_recipient'))
          OR (_mode = 'per_recipient' AND v_org_mode = 'per_recipient')) THEN
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('mode', 'not_allowed_by_org'), 'org_mode', v_org_mode));
  END IF;
  IF c.tracking <> _mode THEN
    UPDATE ccm.campaigns SET tracking = _mode, version = version + 1, updated_at = now() WHERE campaign_id = _campaign;
    PERFORM ccm.log(_org, _user, NULL, 'campaign.tracking_changed', 'campaign', _campaign::text,
                    jsonb_build_object('mode', _mode, 'previous_mode', c.tracking), _ip);
  END IF;
  RETURN ccm.campaign_tracking_view(_org, _campaign);
END $f$;

-- =====================================================================================================
-- Worker: wirksamer Modus je Job und Link-Registrierung
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.tracking_job_mode(_job uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE j ccm.send_jobs; s ccm.tracking_settings; v_camp_mode text; v_cls text; k record; v_mode text := 'off';
        v_opens boolean := false; v_cur text := nullif(current_setting('ccm.org_id', true), '');
BEGIN
  SELECT * INTO j FROM ccm.send_jobs x WHERE x.job_id = _job;
  IF NOT FOUND OR (v_cur IS NOT NULL AND v_cur <> j.org_id) THEN
    RETURN jsonb_build_object('mode', 'off', 'opens', false, 'mailto', false);
  END IF;
  SELECT * INTO s FROM ccm.tracking_settings x WHERE x.org_id = j.org_id;
  IF j.is_test OR j.kind NOT IN ('campaign','individual') OR coalesce(s.mode, 'off') = 'off'
     OR NOT coalesce(ccm.org_feature(j.org_id, 'tracking'), false)
     OR EXISTS (SELECT 1 FROM ccm.tracking_optouts t
                 WHERE t.org_id = j.org_id AND t.email_hash = ccm.email_hash(j.org_id, j.recipient_norm)) THEN
    v_mode := 'off';
  ELSIF j.kind = 'campaign' THEN
    SELECT c.tracking INTO v_camp_mode FROM ccm.campaigns c WHERE c.campaign_id = j.campaign_id;
    IF coalesce(v_camp_mode, 'off') <> 'off' THEN
      v_mode := 'aggregate';
      v_opens := s.track_opens;
      IF v_camp_mode = 'per_recipient' AND s.mode = 'per_recipient' AND s.basis_confirmed_at IS NOT NULL AND j.contact_id IS NOT NULL THEN
        SELECT x.status, x.text_version, x.evidence INTO k FROM ccm.consents x
         WHERE x.org_id = j.org_id AND x.contact_id = j.contact_id AND x.purpose = 'marketing'
         ORDER BY x.at DESC, (x.status = 'withdrawn') DESC LIMIT 1;
        IF k.status = 'granted' AND (k.text_version = ANY (s.consent_versions) OR coalesce(k.evidence->>'tracking', '') = 'true') THEN
          v_mode := 'per_recipient';
        END IF;
      END IF;
    END IF;
  ELSE
    -- reguläre Einzelnachricht: höchstens Klickzählung ohne Empfängerbezug, nie Zählpixel
    SELECT m.classification INTO v_cls FROM ccm.messages m WHERE m.message_id = j.message_id;
    IF v_cls = 'regular' AND s.regular_clicks THEN v_mode := 'aggregate'; END IF;
  END IF;
  RETURN jsonb_build_object('mode', v_mode, 'opens', v_mode <> 'off' AND v_opens AND j.kind = 'campaign',
                            'mailto', v_mode <> 'off' AND coalesce(s.track_mailto, false),
                            'org_id', j.org_id, 'campaign_id', j.campaign_id, 'message_id', j.message_id);
END $f$;

CREATE OR REPLACE FUNCTION ccm.track_link_id(_org text, _campaign uuid, _message uuid, _pos int, _url text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE v_id uuid; v_cur text := nullif(current_setting('ccm.org_id', true), '');
BEGIN
  IF v_cur IS NOT NULL AND v_cur <> _org THEN PERFORM ccm.fail('forbidden'); END IF;
  IF num_nonnulls(_campaign, _message) <> 1
     OR (_campaign IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.campaigns c WHERE c.campaign_id = _campaign AND c.org_id = _org))
     OR (_message IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.messages m WHERE m.message_id = _message AND m.org_id = _org)) THEN
    PERFORM ccm.fail('not_found');
  END IF;
  INSERT INTO ccm.tracked_links(org_id, campaign_id, message_id, position, url) VALUES (_org, _campaign, _message, _pos, _url)
  ON CONFLICT ON CONSTRAINT tracked_links_key DO NOTHING RETURNING link_id INTO v_id;
  IF v_id IS NULL THEN
    SELECT l.link_id INTO v_id FROM ccm.tracked_links l
     WHERE l.campaign_id IS NOT DISTINCT FROM _campaign AND l.message_id IS NOT DISTINCT FROM _message
       AND l.position = _pos AND l.url_md5 = md5(_url);
  END IF;
  RETURN v_id;
END $f$;

-- =====================================================================================================
-- Öffentliche Endpunkte /t (Klick) und /o (Öffnung). Rückgabe: Ziel-URL bzw. 'ok'; NULL = Token passt zu nichts (404).
-- Gemessen wird nur, solange Organisation und Kampagne es erlauben und der Empfänger nicht widersprochen hat.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.track_event(_kind text, _link uuid, _campaign uuid, _job uuid, _ua text, _head boolean, _record boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE l ccm.tracked_links; j ccm.send_jobs; s ccm.tracking_settings; c ccm.campaigns;
        v_org text; v_camp uuid; v_msg uuid; v_res text; v_per boolean := false; v_scan boolean := false; v_human boolean;
        v_ref timestamptz; v_dom text := 'unknown'; v_loc text := 'unknown'; v_bucket smallint;
        v_hour timestamptz := date_trunc('hour', now());
        v_cls text := CASE WHEN _ua IN ('bot','apple_mpp','other') THEN _ua ELSE 'other' END;
BEGIN
  IF _kind = 'click' THEN
    SELECT * INTO l FROM ccm.tracked_links x WHERE x.link_id = _link;
    IF NOT FOUND THEN RETURN NULL; END IF;
    v_org := l.org_id; v_camp := l.campaign_id; v_msg := l.message_id; v_res := l.url;
  ELSIF _kind = 'open' THEN
    SELECT x.org_id INTO v_org FROM ccm.campaigns x WHERE x.campaign_id = _campaign;
    IF v_org IS NULL THEN RETURN NULL; END IF;
    v_camp := _campaign; v_res := 'ok';
  ELSE
    RETURN NULL;
  END IF;
  IF _job IS NOT NULL THEN
    SELECT * INTO j FROM ccm.send_jobs x WHERE x.job_id = _job AND x.org_id = v_org
       AND x.campaign_id IS NOT DISTINCT FROM v_camp AND x.message_id IS NOT DISTINCT FROM v_msg;
    IF NOT FOUND THEN RETURN NULL; END IF;
  END IF;
  IF NOT coalesce(_record, false) THEN RETURN v_res; END IF;

  SELECT * INTO s FROM ccm.tracking_settings x WHERE x.org_id = v_org;
  IF coalesce(s.mode, 'off') = 'off' THEN RETURN v_res; END IF;
  IF v_camp IS NOT NULL THEN
    SELECT * INTO c FROM ccm.campaigns x WHERE x.campaign_id = v_camp;
    IF c.tracking = 'off' OR (_kind = 'open' AND NOT s.track_opens) THEN RETURN v_res; END IF;
  ELSIF NOT s.regular_clicks THEN
    RETURN v_res;
  END IF;
  IF j.job_id IS NOT NULL THEN
    IF j.is_test OR EXISTS (SELECT 1 FROM ccm.tracking_optouts t
                             WHERE t.org_id = v_org AND t.email_hash = ccm.email_hash(v_org, j.recipient_norm)) THEN
      RETURN v_res;
    END IF;
    -- Empfängerbezug nur, wenn beides weiterhin per_recipient ist; sonst als aggregate zählen (Job wird verworfen)
    v_per := v_camp IS NOT NULL AND s.mode = 'per_recipient' AND c.tracking = 'per_recipient';
    v_ref := coalesce((SELECT max(e.occurred_at) FROM ccm.delivery_events e
                        WHERE e.provider_email_id = j.provider_email_id AND e.type = 'email.delivered'), j.sent_at);
  END IF;
  -- Link-Scanner: HEAD-Anfragen oder Klick innerhalb von 2 s nach Zustellung
  v_scan := _kind = 'click' AND (coalesce(_head, false) OR (v_ref IS NOT NULL AND now() - v_ref < interval '2 seconds'));
  v_human := v_cls = 'other' AND NOT v_scan;
  IF _kind = 'open' AND v_human THEN
    v_bucket := ccm.tto_bucket(now() - coalesce(j.sent_at, c.started_at));
  END IF;
  IF v_per THEN
    v_dom := ccm.domain_group(j.recipient_norm);
    v_loc := ccm.tracking_locale((SELECT k.locale FROM ccm.contacts k WHERE k.contact_id = j.contact_id),
                                 (SELECT o.default_locale FROM ccm.orgs o WHERE o.org_id = v_org));
    PERFORM pg_advisory_xact_lock(hashtextextended(_job::text, 100));
    IF _kind = 'open' THEN
      IF NOT EXISTS (SELECT 1 FROM ccm.tracking_events e WHERE e.job_id = _job AND e.kind = 'open') THEN
        PERFORM ccm.tracking_bump(v_org, v_camp, NULL, NULL, v_hour, 'uopen', v_cls, false, v_dom, v_loc, NULL);
      END IF;
      IF v_human AND NOT EXISTS (SELECT 1 FROM ccm.tracking_events e WHERE e.job_id = _job AND e.kind = 'open' AND e.ua_class = 'other') THEN
        PERFORM ccm.tracking_bump(v_org, v_camp, NULL, NULL, v_hour, 'uopen_h', 'other', false, v_dom, v_loc, v_bucket);
      END IF;
    ELSIF v_human AND NOT EXISTS (SELECT 1 FROM ccm.tracking_events e
                                   WHERE e.job_id = _job AND e.kind = 'click' AND e.ua_class = 'other' AND NOT e.scanner) THEN
      PERFORM ccm.tracking_bump(v_org, v_camp, v_msg, NULL, v_hour, 'uclick', 'other', false, v_dom, v_loc, NULL);
    END IF;
    INSERT INTO ccm.tracking_events(org_id, campaign_id, message_id, link_id, job_id, kind, ua_class, scanner)
    VALUES (v_org, v_camp, v_msg, CASE WHEN _kind = 'click' THEN _link END, _job, _kind, v_cls, v_scan);
  END IF;
  PERFORM ccm.tracking_bump(v_org, v_camp, v_msg, CASE WHEN _kind = 'click' THEN _link END, v_hour, _kind, v_cls, v_scan,
                            v_dom, v_loc, v_bucket);
  RETURN v_res;
END $f$;

-- =====================================================================================================
-- Widerspruch des Empfängers (Abmeldeseite, Token geprüft in der API)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.tracking_optout_state(_org text, _email_norm text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'tracking_on', coalesce((SELECT s.mode <> 'off' FROM ccm.tracking_settings s WHERE s.org_id = _org), false),
    'opted_out', EXISTS (SELECT 1 FROM ccm.tracking_optouts t WHERE t.org_id = _org AND t.email_hash = ccm.email_hash(_org, _email_norm))) $f$;

CREATE OR REPLACE FUNCTION ccm.tracking_optout(_org text, _email_norm text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = _org) THEN RETURN false; END IF;
  INSERT INTO ccm.tracking_optouts(org_id, email_hash) VALUES (_org, ccm.email_hash(_org, _email_norm)) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN RETURN true; END IF;
  -- vorhandene Rohdaten dieses Empfängers löschen (Zähler ohne Empfängerbezug bleiben)
  DELETE FROM ccm.tracking_events e USING ccm.send_jobs j
   WHERE e.job_id = j.job_id AND j.org_id = _org AND e.org_id = _org AND j.recipient_norm = _email_norm;
  GET DIAGNOSTICS n = ROW_COUNT;
  PERFORM ccm.log(_org, NULL, 'recipient', 'tracking.recipient_optout', NULL, NULL, jsonb_build_object('events_deleted', n), NULL);
  RETURN true;
END $f$;

-- Aufbewahrung: Rohereignisse nach _days Tagen löschen (Worker, Standard 90)
CREATE OR REPLACE FUNCTION ccm.tracking_purge(_days int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  DELETE FROM ccm.tracking_events WHERE at < now() - make_interval(days => greatest(coalesce(_days, 90), 1));
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Statistik je Kampagne: Zustellung (ccm.campaign_stats aus 030) + Messung, Linkkarte, Anbieter, Sprache, Zeit bis Öffnung.
-- Aufschlüsselungen der Messung je Gruppe erst ab 5 Empfängern (keine Rückschlüsse auf Einzelne).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.tracking_campaign_report(_org text, _campaign uuid, _tz text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.campaigns; s ccm.tracking_settings; v_base jsonb; v_del int; t record; v_per boolean; v_links jsonb; v_dom jsonb;
        v_loc jsonb; v_hist jsonb; v_min int := 5; v_src text; v_def text; v_org_mode text; v_eff text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO c FROM ccm.campaigns x WHERE x.org_id = _org AND x.campaign_id = _campaign;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO s FROM ccm.tracking_settings x WHERE x.org_id = _org;
  v_org_mode := coalesce(s.mode, 'off');
  v_eff := CASE WHEN c.tracking = 'off' OR v_org_mode = 'off' THEN 'off'
                WHEN c.tracking = 'per_recipient' AND v_org_mode = 'per_recipient' THEN 'per_recipient' ELSE 'aggregate' END;
  SELECT o.default_locale INTO v_def FROM ccm.orgs o WHERE o.org_id = _org;
  v_base := ccm.campaign_stats(_org, _campaign, _tz);
  v_del := coalesce((v_base->'totals'->>'delivered')::int, 0);

  SELECT coalesce(sum(x.n) FILTER (WHERE x.metric = 'open'), 0) AS opens,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'open' AND x.ua_class = 'other'), 0) AS opens_h,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'open' AND x.ua_class = 'apple_mpp'), 0) AS opens_mpp,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'open' AND x.ua_class = 'bot'), 0) AS opens_bot,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'uopen'), 0) AS uopen,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'uopen_h'), 0) AS uopen_h,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'click'), 0) AS clicks,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'click' AND x.ua_class = 'other' AND NOT x.scanner), 0) AS clicks_h,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'click' AND x.scanner), 0) AS clicks_scan,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'click' AND x.ua_class <> 'other' AND NOT x.scanner), 0) AS clicks_bot,
         coalesce(sum(x.n) FILTER (WHERE x.metric = 'uclick'), 0) AS uclick,
         count(*) FILTER (WHERE x.metric IN ('uopen','uclick')) > 0 AS has_per
    INTO t FROM ccm.tracking_counts x WHERE x.org_id = _org AND x.campaign_id = _campaign;
  v_per := t.has_per OR v_eff = 'per_recipient';

  SELECT coalesce(jsonb_agg(jsonb_build_object('link_id', l.link_id, 'position', l.position, 'url', l.url,
            'clicks', coalesce(y.total, 0), 'human_clicks', coalesce(y.human, 0),
            'flagged_clicks', coalesce(y.total, 0) - coalesce(y.human, 0),
            'share', CASE WHEN t.clicks_h > 0 THEN round(coalesce(y.human, 0)::numeric / t.clicks_h, 4) END)
          ORDER BY coalesce(y.human, 0) DESC, l.position, l.link_id), '[]'::jsonb)
    INTO v_links
    FROM (SELECT * FROM ccm.tracked_links z WHERE z.org_id = _org AND z.campaign_id = _campaign ORDER BY z.position, z.link_id LIMIT 200) l
    LEFT JOIN (SELECT z.link_id, sum(z.n) AS total, sum(z.n) FILTER (WHERE z.ua_class = 'other' AND NOT z.scanner) AS human
                 FROM ccm.tracking_counts z WHERE z.org_id = _org AND z.campaign_id = _campaign AND z.metric = 'click'
                GROUP BY z.link_id) y ON y.link_id = l.link_id;

  WITH r AS (SELECT ccm.domain_group(mr.email_norm) AS g, mr.status
               FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
              WHERE j.org_id = _org AND j.campaign_id = _campaign AND NOT j.is_test),
  rg AS (SELECT r.g, count(*) AS recipients, count(*) FILTER (WHERE r.status IN ('delivered','complained')) AS delivered,
                count(*) FILTER (WHERE r.status = 'bounced') AS bounced, count(*) FILTER (WHERE r.status = 'complained') AS complained
           FROM r GROUP BY r.g),
  tg AS (SELECT z.domain_group AS g, sum(z.n) FILTER (WHERE z.metric = 'uopen_h') AS uo, sum(z.n) FILTER (WHERE z.metric = 'uclick') AS uc
           FROM ccm.tracking_counts z WHERE z.org_id = _org AND z.campaign_id = _campaign AND z.domain_group <> 'unknown'
          GROUP BY z.domain_group)
  SELECT jsonb_agg(jsonb_build_object('group', v.g, 'recipients', coalesce(rg.recipients, 0), 'delivered', coalesce(rg.delivered, 0),
           'bounced', coalesce(rg.bounced, 0), 'complained', coalesce(rg.complained, 0),
           'bounce_rate', CASE WHEN rg.recipients > 0 THEN round(rg.bounced::numeric / rg.recipients, 4) END,
           'unique_opens_human', CASE WHEN v_per AND coalesce(rg.recipients, 0) >= v_min THEN coalesce(tg.uo, 0) END,
           'unique_clicks', CASE WHEN v_per AND coalesce(rg.recipients, 0) >= v_min THEN coalesce(tg.uc, 0) END,
           'small_group', coalesce(rg.recipients, 0) < v_min) ORDER BY v.i)
    INTO v_dom
    FROM (VALUES (1, 'gmail'), (2, 'outlook'), (3, 'yahoo'), (4, 'other')) v(i, g)
    LEFT JOIN rg ON rg.g = v.g LEFT JOIN tg ON tg.g = v.g;

  WITH r AS (SELECT ccm.tracking_locale(k.locale, v_def) AS g, mr.status
               FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
               LEFT JOIN ccm.contacts k ON k.contact_id = j.contact_id
              WHERE j.org_id = _org AND j.campaign_id = _campaign AND NOT j.is_test),
  rg AS (SELECT r.g, count(*) AS recipients, count(*) FILTER (WHERE r.status IN ('delivered','complained')) AS delivered,
                count(*) FILTER (WHERE r.status = 'bounced') AS bounced
           FROM r GROUP BY r.g),
  tg AS (SELECT z.locale AS g, sum(z.n) FILTER (WHERE z.metric = 'uopen_h') AS uo, sum(z.n) FILTER (WHERE z.metric = 'uclick') AS uc
           FROM ccm.tracking_counts z WHERE z.org_id = _org AND z.campaign_id = _campaign AND z.locale <> 'unknown' GROUP BY z.locale)
  SELECT jsonb_agg(jsonb_build_object('locale', v.g, 'recipients', coalesce(rg.recipients, 0), 'delivered', coalesce(rg.delivered, 0),
           'bounced', coalesce(rg.bounced, 0),
           'unique_opens_human', CASE WHEN v_per AND coalesce(rg.recipients, 0) >= v_min THEN coalesce(tg.uo, 0) END,
           'unique_clicks', CASE WHEN v_per AND coalesce(rg.recipients, 0) >= v_min THEN coalesce(tg.uc, 0) END,
           'small_group', coalesce(rg.recipients, 0) < v_min) ORDER BY v.i)
    INTO v_loc
    FROM (VALUES (1, 'en'), (2, 'de'), (3, 'vi')) v(i, g)
    LEFT JOIN rg ON rg.g = v.g LEFT JOIN tg ON tg.g = v.g;

  -- per_recipient: erste menschliche Öffnung je Empfänger ab Versand; sonst alle menschlichen Öffnungen ab Kampagnenstart
  v_src := CASE WHEN t.has_per THEN 'uopen_h' ELSE 'open' END;
  SELECT jsonb_agg(jsonb_build_object('bucket', b.i - 1, 'label', b.label, 'opens', coalesce(y.n, 0)) ORDER BY b.i)
    INTO v_hist
    FROM unnest(ARRAY['<1h','1-3h','3-6h','6-12h','12-24h','1-2d','2-7d','>7d']) WITH ORDINALITY b(label, i)
    LEFT JOIN (SELECT z.tto_bucket, sum(z.n) AS n FROM ccm.tracking_counts z
                WHERE z.org_id = _org AND z.campaign_id = _campaign AND z.metric = v_src AND z.ua_class = 'other'
                  AND z.tto_bucket IS NOT NULL GROUP BY z.tto_bucket) y ON y.tto_bucket = b.i - 1;

  RETURN (v_base - 'tracking') || jsonb_build_object(
    'tracking', jsonb_build_object('campaign_mode', c.tracking, 'org_mode', v_org_mode, 'effective_mode', v_eff,
                                   'per_recipient_data', v_per, 'opens_measured', coalesce(s.track_opens, true) AND v_eff <> 'off',
                                   'min_group_size', v_min,
                                   'note', 'machine_opens_reported_separately_never_used_for_automation'),
    'opens', jsonb_build_object('total', t.opens, 'human', t.opens_h, 'machine', t.opens_mpp + t.opens_bot,
                                'apple_mpp', t.opens_mpp, 'bot', t.opens_bot,
                                'unique', CASE WHEN v_per THEN t.uopen END,
                                'unique_human', CASE WHEN v_per THEN t.uopen_h END,
                                'unique_machine_only', CASE WHEN v_per THEN greatest(t.uopen - t.uopen_h, 0) END),
    'clicks', jsonb_build_object('total', t.clicks, 'human', t.clicks_h, 'flagged_scanner', t.clicks_scan, 'bot', t.clicks_bot,
                                 'unique_clickers', CASE WHEN v_per THEN t.uclick END),
    'rates', jsonb_build_object(
      'unique_open_rate_human', CASE WHEN v_per AND v_del > 0 THEN round(t.uopen_h::numeric / v_del, 4) END,
      'unique_open_rate_all', CASE WHEN v_per AND v_del > 0 THEN round(t.uopen::numeric / v_del, 4) END,
      'ctr', CASE WHEN v_per AND v_del > 0 THEN round(t.uclick::numeric / v_del, 4) END,
      'ctor', CASE WHEN v_per AND t.uopen_h > 0 THEN round(t.uclick::numeric / t.uopen_h, 4) END,
      'clicks_per_delivered', CASE WHEN v_del > 0 THEN round(t.clicks_h::numeric / v_del, 4) END,
      'machine_open_share', CASE WHEN t.opens > 0 THEN round((t.opens_mpp + t.opens_bot)::numeric / t.opens, 4) END),
    'links', v_links, 'by_domain', v_dom, 'by_locale', v_loc, 'time_to_open', v_hist);
END $f$;

-- =====================================================================================================
-- Statistik der Organisation: Verlauf 7/30/90/365 Tage (GROUP BY Tag + generate_series), Zustellbarkeit, Sendezeit-Hinweis
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.tracking_org_report(_org text, _days int, _tz text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.tracking_settings; d0 date; d1 date; v_from timestamptz; v_to timestamptz; v_series jsonb; tot record; v_best jsonb;
        v_hours jsonb; v_sample bigint; v_mode text; v_br numeric; v_cr numeric; v_status text; v_paused text; v_min int := 50;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _days IS NULL OR _days NOT IN (7, 30, 90, 365) THEN PERFORM ccm.fail('invalid', '{"fields":{"days":"invalid"}}'); END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z WHERE z.name = _tz) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"tz":"invalid"}}');
  END IF;
  SELECT * INTO s FROM ccm.tracking_settings x WHERE x.org_id = _org;
  v_mode := coalesce(s.mode, 'off');
  d1 := (now() AT TIME ZONE _tz)::date;
  d0 := d1 - (_days - 1);
  v_from := d0::timestamp AT TIME ZONE _tz;
  v_to := (d1 + 1)::timestamp AT TIME ZONE _tz;

  WITH g AS (SELECT gs::date AS day FROM generate_series(d0::timestamp, d1::timestamp, interval '1 day') gs),
  snd AS (SELECT (coalesce(j.sent_at, j.created_at) AT TIME ZONE _tz)::date AS day,
                 count(*) FILTER (WHERE j.sent_at IS NOT NULL) AS sent,
                 count(*) FILTER (WHERE j.sent_at IS NOT NULL AND j.campaign_id IS NOT NULL) AS sent_campaigns,
                 count(*) FILTER (WHERE mr.status IN ('delivered','complained')) AS delivered,
                 count(*) FILTER (WHERE mr.status = 'bounced') AS bounced,
                 count(*) FILTER (WHERE mr.status = 'complained') AS complained
            FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
           WHERE j.org_id = _org AND NOT j.is_test
             AND coalesce(j.sent_at, j.created_at) >= v_from AND coalesce(j.sent_at, j.created_at) < v_to
           GROUP BY 1),
  trk AS (SELECT (z.at_hour AT TIME ZONE _tz)::date AS day,
                 sum(z.n) FILTER (WHERE z.metric = 'open' AND z.ua_class = 'other') AS opens_h,
                 sum(z.n) FILTER (WHERE z.metric = 'open' AND z.ua_class <> 'other') AS opens_m,
                 sum(z.n) FILTER (WHERE z.metric = 'click' AND z.ua_class = 'other' AND NOT z.scanner) AS clicks_h,
                 sum(z.n) FILTER (WHERE z.metric = 'click' AND (z.ua_class <> 'other' OR z.scanner)) AS clicks_f
            FROM ccm.tracking_counts z WHERE z.org_id = _org AND z.at_hour >= v_from AND z.at_hour < v_to
           GROUP BY 1)
  SELECT jsonb_agg(jsonb_build_object('date', g.day, 'sent', coalesce(snd.sent, 0), 'sent_campaigns', coalesce(snd.sent_campaigns, 0),
           'delivered', coalesce(snd.delivered, 0), 'bounced', coalesce(snd.bounced, 0), 'complained', coalesce(snd.complained, 0),
           'opens_human', coalesce(trk.opens_h, 0), 'opens_machine', coalesce(trk.opens_m, 0),
           'clicks_human', coalesce(trk.clicks_h, 0), 'clicks_flagged', coalesce(trk.clicks_f, 0)) ORDER BY g.day)
    INTO v_series
    FROM g LEFT JOIN snd ON snd.day = g.day LEFT JOIN trk ON trk.day = g.day;

  SELECT coalesce(sum((e->>'sent')::bigint), 0) AS sent, coalesce(sum((e->>'sent_campaigns')::bigint), 0) AS sent_campaigns,
         coalesce(sum((e->>'delivered')::bigint), 0) AS delivered, coalesce(sum((e->>'bounced')::bigint), 0) AS bounced,
         coalesce(sum((e->>'complained')::bigint), 0) AS complained, coalesce(sum((e->>'opens_human')::bigint), 0) AS opens_h,
         coalesce(sum((e->>'opens_machine')::bigint), 0) AS opens_m, coalesce(sum((e->>'clicks_human')::bigint), 0) AS clicks_h,
         coalesce(sum((e->>'clicks_flagged')::bigint), 0) AS clicks_f
    INTO tot FROM jsonb_array_elements(v_series) e;

  v_br := CASE WHEN tot.sent > 0 THEN round(tot.bounced::numeric / tot.sent, 4) END;
  v_cr := CASE WHEN tot.sent > 0 THEN round(tot.complained::numeric / tot.sent, 5) END;
  v_status := CASE WHEN tot.sent < 50 THEN 'insufficient_data'
                   WHEN v_br >= 0.04 OR v_cr >= 0.0008 THEN 'critical'
                   WHEN v_br >= 0.02 OR v_cr >= 0.0005 THEN 'warning' ELSE 'ok' END;
  SELECT l.paused_reason INTO v_paused FROM ccm.org_limits l WHERE l.org_id = _org;

  IF v_mode = 'off' THEN
    v_best := jsonb_build_object('available', false, 'reason', 'tracking_off');
  ELSE
    SELECT coalesce(jsonb_agg(jsonb_build_object('hour', h.h, 'opens', coalesce(y.n, 0)) ORDER BY h.h), '[]'::jsonb), coalesce(sum(y.n), 0)
      INTO v_hours, v_sample
      FROM generate_series(0, 23) h(h)
      LEFT JOIN (SELECT extract(hour FROM (z.at_hour AT TIME ZONE _tz))::int AS hr, sum(z.n) AS n FROM ccm.tracking_counts z
                  WHERE z.org_id = _org AND z.metric = 'open' AND z.ua_class = 'other' AND z.at_hour >= v_from AND z.at_hour < v_to
                  GROUP BY 1) y ON y.hr = h.h;
    IF v_sample < v_min THEN
      v_best := jsonb_build_object('available', false, 'reason', 'sample_too_small', 'sample', v_sample, 'min_sample', v_min,
                                   'by_hour', v_hours);
    ELSE
      v_best := jsonb_build_object('available', true, 'basis', 'human_opens', 'sample', v_sample, 'min_sample', v_min,
        'best_hours', (SELECT jsonb_agg(q.e->'hour') FROM (SELECT e FROM jsonb_array_elements(v_hours) e
                                                           ORDER BY (e->>'opens')::int DESC, (e->>'hour')::int LIMIT 3) q),
        'by_hour', v_hours);
    END IF;
  END IF;

  RETURN jsonb_build_object('from', d0, 'to', d1, 'days', _days, 'tz', _tz,
    'tracking', jsonb_build_object('mode', v_mode, 'track_opens', coalesce(s.track_opens, true),
                                   'regular_clicks', coalesce(s.regular_clicks, false)),
    'totals', jsonb_build_object('sent', tot.sent, 'sent_campaigns', tot.sent_campaigns, 'delivered', tot.delivered,
                                 'bounced', tot.bounced, 'complained', tot.complained, 'opens_human', tot.opens_h,
                                 'opens_machine', tot.opens_m, 'clicks_human', tot.clicks_h, 'clicks_flagged', tot.clicks_f),
    'series', v_series,
    'deliverability', jsonb_build_object('status', v_status, 'bounce_rate', v_br, 'complaint_rate', v_cr, 'sample', tot.sent,
      'delivery_rate', CASE WHEN tot.sent > 0 THEN round(tot.delivered::numeric / tot.sent, 4) END,
      'thresholds', '{"bounce_rate":{"warning":0.02,"critical":0.04},"complaint_rate":{"warning":0.0005,"critical":0.0008},"min_sample":50}'::jsonb,
      'paused_reason', v_paused),
    'best_send_time', v_best);
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.domain_group(text), ccm.tracking_locale(text, text), ccm.tto_bucket(interval),
  ccm.tracking_bump(text, uuid, uuid, uuid, timestamptz, text, text, boolean, text, text, smallint),
  ccm.tracking_settings_view(text), ccm.tracking_settings_set(text, uuid, text, boolean, boolean, boolean, text, boolean, text[], inet),
  ccm.campaign_tracking_view(text, uuid), ccm.campaign_tracking_set(text, uuid, uuid, text, inet), ccm.tracking_job_mode(uuid),
  ccm.track_link_id(text, uuid, uuid, int, text), ccm.track_event(text, uuid, uuid, uuid, text, boolean, boolean),
  ccm.tracking_optout_state(text, text), ccm.tracking_optout(text, text), ccm.tracking_purge(int),
  ccm.tracking_campaign_report(text, uuid, text), ccm.tracking_org_report(text, int, text)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.domain_group(text), ccm.tracking_locale(text, text), ccm.tto_bucket(interval) TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.tracking_settings_view(text),
  ccm.tracking_settings_set(text, uuid, text, boolean, boolean, boolean, text, boolean, text[], inet),
  ccm.campaign_tracking_view(text, uuid), ccm.campaign_tracking_set(text, uuid, uuid, text, inet),
  ccm.track_event(text, uuid, uuid, uuid, text, boolean, boolean), ccm.tracking_optout_state(text, text),
  ccm.tracking_optout(text, text), ccm.tracking_campaign_report(text, uuid, text), ccm.tracking_org_report(text, int, text)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.tracking_job_mode(uuid), ccm.track_link_id(text, uuid, uuid, int, text), ccm.tracking_purge(int)
  TO ccm_worker;
RESET ROLE;
