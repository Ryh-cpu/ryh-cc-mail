-- RyhCC Mail – Strang Kontaktfelder und Segmente (Stufe 3).
--
-- 1. Benutzerdefinierte Kontaktfelder je Organisation (ccm.contact_fields, höchstens 50 je Organisation, archivierte
--    mitgezählt). Werte liegen in ccm.contacts.custom (jsonb-Objekt {key: Wert}); geprüft serverseitig durch
--    ccm.custom_errors() im Trigger BEFORE INSERT/UPDATE OF custom (eine Quelle für API, Import und spätere Stränge).
--    Standardfeld ccm.contacts.birthday (date, optional) – Grundlage für Geburtstagsmails des Strangs Automationen (070):
--    dort Auswahl z. B. über extract(month/day FROM birthday) in der Zeitzone der Organisation.
-- 2. Segmente (ccm.segments): JSON-Regelwerk; die Übersetzung in parametrisiertes SQL liegt in Python (ccm/r_segments.py,
--    compile_definition / segment_contact_ids). Für SQL-Aufrufer (Kampagnen, Worker) gibt es den materialisierten Stand
--    ccm.segment_snapshots, der auf Anforderung (API /refresh, Speichern) neu berechnet wird.
-- 3. Kampagnen-Zielgruppe um Segmente erweitert (campaigns.audience_segment_ids; ccm.marketing_audience_v2 = Gruppen ODER
--    Tags ODER Segment-Stand; Einwilligung und Sperrliste wie bisher). Die API-Seite steht in
--    docs/patches/segments-campaign-audience.patch.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['contacts.fields','segments.read','segments.write']),
  ('admin',  ARRAY['contacts.fields','segments.read','segments.write']),
  ('sender', ARRAY['segments.read','segments.write']),
  ('viewer', ARRAY['segments.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- Tarif-Schalter: kommt aus dem Betreiber-Strang (090). Bis dahin: alles erlaubt.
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

-- =====================================================================================================
-- Kontaktfelder
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.contact_fields (
  field_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  key text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{1,39}$'),
  -- {"en": "...", "de": "...", "vi": "..."} (mindestens eine Sprache; API prüft Inhalt)
  label jsonb NOT NULL CHECK (jsonb_typeof(label) = 'object' AND octet_length(label::text) <= 1000),
  type text NOT NULL CHECK (type IN ('text','number','date','boolean','select','multiselect')),
  -- nur select/multiselect: [{"value": "...", "label": {"en": ...}}]
  options jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(options) = 'array' AND jsonb_array_length(options) <= 100
                                                    AND octet_length(options::text) <= 30000),
  required boolean NOT NULL DEFAULT false,
  position int NOT NULL DEFAULT 0 CHECK (position BETWEEN 0 AND 1000),
  archived boolean NOT NULL DEFAULT false,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, key),
  CHECK (type IN ('select','multiselect') OR jsonb_array_length(options) = 0));
CREATE INDEX IF NOT EXISTS contact_fields_org ON ccm.contact_fields(org_id, position, key);

-- Höchstens 50 Felder je Organisation (auch archivierte); serialisiert je Organisation
CREATE OR REPLACE FUNCTION ccm.contact_fields_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('ccm.contact_fields:' || NEW.org_id));
  IF (SELECT count(*) FROM ccm.contact_fields WHERE org_id = NEW.org_id) >= 50 THEN
    PERFORM ccm.fail('field_limit_reached', '{"max": 50}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS contact_fields_limit ON ccm.contact_fields;
CREATE TRIGGER contact_fields_limit BEFORE INSERT ON ccm.contact_fields FOR EACH ROW EXECUTE FUNCTION ccm.contact_fields_limit();

-- Werte und Geburtstag an den Kontakten
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS custom jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE ccm.contacts DROP CONSTRAINT IF EXISTS contacts_custom_check;
ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_custom_check
  CHECK (jsonb_typeof(custom) = 'object' AND octet_length(custom::text) <= 16384);
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS birthday date;
ALTER TABLE ccm.contacts DROP CONSTRAINT IF EXISTS contacts_birthday_check;
ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_birthday_check CHECK (birthday BETWEEN DATE '1900-01-01' AND DATE '2100-12-31');
CREATE INDEX IF NOT EXISTS contacts_custom ON ccm.contacts USING gin (custom jsonb_path_ops);
CREATE INDEX IF NOT EXISTS contacts_birthday ON ccm.contacts(org_id, birthday) WHERE birthday IS NOT NULL;
-- Engagement-Bedingungen der Segmente suchen Empfängerzeilen je Kontakt
CREATE INDEX IF NOT EXISTS message_recipients_contact ON ccm.message_recipients(contact_id) WHERE contact_id IS NOT NULL;

-- ccm.custom_errors(_org, _new, _old) -> jsonb {key: code}; '{}' = gültig.
-- Geprüft werden nur Schlüssel, deren Wert sich gegenüber _old geändert hat (alte Werte blockieren keine anderen Änderungen).
-- Codes: not_object, unknown_field, field_archived, invalid_type, invalid_value, not_an_option, too_long, required.
-- Typen: text (1..500 Zeichen, keine Steuerzeichen außer \t \n \r), number (|x| <= 1e15), date ('YYYY-MM-DD', 1900..2100),
-- boolean, select (ein Wert aus options[].value), multiselect (1..50 verschiedene Werte aus options[].value).
-- Entfernen eines Pflichtfelds (required, nicht archiviert) -> required. Leere Werte speichert die API nicht (Entfernen).
CREATE OR REPLACE FUNCTION ccm.custom_errors(_org text, _new jsonb, _old jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE errs jsonb := '{}'::jsonb; k text; v jsonb; f ccm.contact_fields; opts jsonb; s text; code text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _new IS NULL OR jsonb_typeof(_new) <> 'object' THEN RETURN '{"_": "not_object"}'::jsonb; END IF;
  FOR k, v IN SELECT e.key, e.value FROM jsonb_each(_new) e LOOP
    IF _old IS NOT NULL AND _old ? k AND _old -> k = v THEN CONTINUE; END IF;
    SELECT * INTO f FROM ccm.contact_fields x WHERE x.org_id = _org AND x.key = k;
    IF NOT FOUND THEN errs := errs || jsonb_build_object(k, 'unknown_field'); CONTINUE; END IF;
    IF f.archived THEN errs := errs || jsonb_build_object(k, 'field_archived'); CONTINUE; END IF;
    code := NULL;
    IF f.type = 'text' THEN
      IF jsonb_typeof(v) <> 'string' THEN code := 'invalid_type';
      ELSE
        s := v #>> '{}';
        IF length(s) > 500 THEN code := 'too_long';
        ELSIF length(btrim(s)) = 0 OR s ~ '[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]' THEN code := 'invalid_value';
        END IF;
      END IF;
    ELSIF f.type = 'number' THEN
      IF jsonb_typeof(v) <> 'number' THEN code := 'invalid_type';
      ELSIF abs(v::numeric) > 1e15 THEN code := 'invalid_value';
      END IF;
    ELSIF f.type = 'date' THEN
      IF jsonb_typeof(v) <> 'string' THEN code := 'invalid_type';
      ELSE
        s := v #>> '{}';
        IF s !~ '^\d{4}-\d{2}-\d{2}$' OR NOT pg_input_is_valid(s, 'date') THEN code := 'invalid_value';
        ELSIF s::date NOT BETWEEN DATE '1900-01-01' AND DATE '2100-12-31' THEN code := 'invalid_value';
        END IF;
      END IF;
    ELSIF f.type = 'boolean' THEN
      IF jsonb_typeof(v) <> 'boolean' THEN code := 'invalid_type'; END IF;
    ELSE
      opts := (SELECT coalesce(jsonb_agg(o -> 'value'), '[]'::jsonb) FROM jsonb_array_elements(f.options) o);
      IF f.type = 'select' THEN
        IF jsonb_typeof(v) <> 'string' THEN code := 'invalid_type';
        ELSIF NOT opts @> jsonb_build_array(v) THEN code := 'not_an_option';
        END IF;
      ELSE
        IF jsonb_typeof(v) <> 'array' THEN code := 'invalid_type';
        ELSIF jsonb_array_length(v) NOT BETWEEN 1 AND 50 THEN code := 'invalid_value';
        ELSIF EXISTS (SELECT 1 FROM jsonb_array_elements(v) x WHERE jsonb_typeof(x) <> 'string') THEN code := 'invalid_type';
        ELSIF EXISTS (SELECT 1 FROM jsonb_array_elements(v) x WHERE NOT opts @> jsonb_build_array(x)) THEN code := 'not_an_option';
        ELSIF (SELECT count(DISTINCT x) <> count(*) FROM jsonb_array_elements(v) x) THEN code := 'invalid_value';
        END IF;
      END IF;
    END IF;
    IF code IS NOT NULL THEN errs := errs || jsonb_build_object(k, code); END IF;
  END LOOP;
  IF _old IS NOT NULL AND jsonb_typeof(_old) = 'object' THEN
    FOR k IN SELECT e.key FROM jsonb_each(_old) e WHERE NOT _new ? e.key LOOP
      IF EXISTS (SELECT 1 FROM ccm.contact_fields x WHERE x.org_id = _org AND x.key = k AND x.required AND NOT x.archived) THEN
        errs := errs || jsonb_build_object(k, 'required');
      END IF;
    END LOOP;
  END IF;
  RETURN errs;
END $f$;

CREATE OR REPLACE FUNCTION ccm.contacts_custom_check() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE e jsonb;
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.custom = OLD.custom THEN RETURN NEW; END IF;
  IF TG_OP = 'INSERT' AND NEW.custom = '{}'::jsonb THEN RETURN NEW; END IF;
  e := ccm.custom_errors(NEW.org_id, NEW.custom, CASE WHEN TG_OP = 'UPDATE' THEN OLD.custom END);
  IF e <> '{}'::jsonb THEN PERFORM ccm.fail('custom_invalid', jsonb_build_object('fields', e)); END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS contacts_custom_check ON ccm.contacts;
CREATE TRIGGER contacts_custom_check BEFORE INSERT OR UPDATE OF custom ON ccm.contacts
  FOR EACH ROW EXECUTE FUNCTION ccm.contacts_custom_check();

-- =====================================================================================================
-- Segmente und materialisierter Stand
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.segments (
  segment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
  description text CHECK (length(description) <= 300),
  definition jsonb NOT NULL CHECK (jsonb_typeof(definition) = 'object' AND octet_length(definition::text) <= 20000),
  version int NOT NULL DEFAULT 1,
  snapshot_count int, snapshot_at timestamptz, snapshot_version int,   -- Stand von ccm.segment_snapshots
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, name));
CREATE INDEX IF NOT EXISTS segments_list ON ccm.segments(org_id, updated_at DESC, segment_id DESC);

CREATE TABLE IF NOT EXISTS ccm.segment_snapshots (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  segment_id uuid NOT NULL REFERENCES ccm.segments(segment_id) ON DELETE CASCADE,
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  computed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (segment_id, contact_id));
CREATE INDEX IF NOT EXISTS segment_snapshots_contact ON ccm.segment_snapshots(contact_id);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['contact_fields','segments','segment_snapshots'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
-- Stand nur für Segmente/Kontakte des eigenen Mandanten (Unterabfragen unter RLS)
DROP POLICY IF EXISTS app_insert_rules ON ccm.segment_snapshots;
CREATE POLICY app_insert_rules ON ccm.segment_snapshots AS RESTRICTIVE FOR INSERT TO ccm_app
  WITH CHECK (EXISTS (SELECT 1 FROM ccm.segments s WHERE s.segment_id = segment_snapshots.segment_id)
              AND EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.contact_id = segment_snapshots.contact_id));

GRANT SELECT, INSERT, DELETE ON ccm.contact_fields TO ccm_app;
GRANT UPDATE (label, options, required, position, archived, updated_at) ON ccm.contact_fields TO ccm_app;   -- key/type fest
GRANT SELECT, INSERT, DELETE ON ccm.segments TO ccm_app;
GRANT UPDATE (name, description, definition, version, snapshot_count, snapshot_at, snapshot_version, updated_at) ON ccm.segments TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.segment_snapshots TO ccm_app;
GRANT SELECT ON ccm.contact_fields, ccm.segments, ccm.segment_snapshots TO ccm_worker;

-- =====================================================================================================
-- Kampagnen-Zielgruppe mit Segmenten
-- =====================================================================================================
ALTER TABLE ccm.campaigns ADD COLUMN IF NOT EXISTS audience_segment_ids uuid[] NOT NULL DEFAULT '{}';
ALTER TABLE ccm.campaigns DROP CONSTRAINT IF EXISTS campaigns_audience_segment_ids_check;
ALTER TABLE ccm.campaigns ADD CONSTRAINT campaigns_audience_segment_ids_check CHECK (cardinality(audience_segment_ids) <= 20);
GRANT UPDATE (audience_segment_ids) ON ccm.campaigns TO ccm_app;

-- Auswahl (ohne Einwilligung): Gruppe ODER Tag ODER im Segment-Stand. Alle drei leer = alle Kontakte (wie marketing_audience).
CREATE OR REPLACE FUNCTION ccm.audience_selected(_org text, _contact uuid, _tags_of_contact text[], _group_ids uuid[], _tags text[],
                                                 _segment_ids uuid[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT (coalesce(cardinality(_group_ids), 0) = 0 AND coalesce(cardinality(_tags), 0) = 0 AND coalesce(cardinality(_segment_ids), 0) = 0)
      OR EXISTS (SELECT 1 FROM ccm.contact_group_members gm
                  WHERE gm.org_id = _org AND gm.contact_id = _contact AND gm.group_id = ANY (coalesce(_group_ids, '{}'::uuid[])))
      OR _tags_of_contact && coalesce(_tags, '{}'::text[])
      OR EXISTS (SELECT 1 FROM ccm.segment_snapshots ss
                  WHERE ss.org_id = _org AND ss.contact_id = _contact AND ss.segment_id = ANY (coalesce(_segment_ids, '{}'::uuid[]))) $f$;

-- Wie ccm.marketing_audience (020), zusätzlich Segmente: Einwilligung 'granted', keine Sperre all/marketing, je Adresse einmal.
CREATE OR REPLACE FUNCTION ccm.marketing_audience_v2(_org text, _group_ids uuid[], _tags text[], _segment_ids uuid[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email, c.email_norm, c.first_name, c.last_name, c.salutation, c.locale
    FROM ccm.contacts c
   WHERE ccm.org_guard(_org) AND c.org_id = _org
     AND ccm.audience_selected(_org, c.contact_id, c.tags, _group_ids, _tags, _segment_ids)
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, k.consent_id DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm, c.created_at, c.contact_id $f$;

CREATE OR REPLACE FUNCTION ccm.audience_matching_v2(_org text, _group_ids uuid[], _tags text[], _segment_ids uuid[]) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT count(DISTINCT c.email_norm)::int FROM ccm.contacts c
   WHERE c.org_id = _org AND ccm.org_guard(_org)
     AND ccm.audience_selected(_org, c.contact_id, c.tags, _group_ids, _tags, _segment_ids) $f$;

CREATE OR REPLACE FUNCTION ccm.audience_summary_v2(_org text, _group_ids uuid[], _tags text[], _segment_ids uuid[]) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE mode text; m int; n_all int; n int; sample jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT sending_mode INTO mode FROM ccm.orgs WHERE org_id = _org;
  m := ccm.audience_matching_v2(_org, _group_ids, _tags, _segment_ids);
  WITH a AS (
    SELECT x.*, EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = x.email_norm) AS test_allowed
      FROM ccm.marketing_audience_v2(_org, _group_ids, _tags, _segment_ids) x)
  SELECT count(*), count(*) FILTER (WHERE test_allowed OR mode <> 'internal_only'),
         coalesce((SELECT jsonb_agg(jsonb_build_object('email', y.email, 'first_name', y.first_name, 'last_name', y.last_name))
                     FROM (SELECT * FROM a WHERE test_allowed OR mode <> 'internal_only' ORDER BY email_norm LIMIT 5) y), '[]'::jsonb)
    INTO n_all, n, sample FROM a;
  RETURN jsonb_build_object('recipient_count', n, 'matching', m, 'eligible', n_all,
                            'excluded_no_consent_or_suppressed', greatest(m - n_all, 0), 'excluded_test_mode', n_all - n,
                            'sample', sample, 'sending_mode', mode);
END $f$;

-- Kampagnen-Empfänger (gleiche Signatur wie 030) jetzt mit Segmenten
CREATE OR REPLACE FUNCTION ccm.campaign_recipients(_org text, _campaign uuid)
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text,
              test_allowed boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.contact_id, a.email, a.email_norm, a.first_name, a.last_name, a.salutation, a.locale,
         EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = a.email_norm)
    FROM ccm.campaigns c, LATERAL ccm.marketing_audience_v2(_org, c.audience_group_ids, c.audience_tags, c.audience_segment_ids) a
   WHERE c.org_id = _org AND c.campaign_id = _campaign AND ccm.org_guard(_org)
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, a.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY a.email_norm $f$;

-- Vorabprüfung (wie 030), Zahl „passend“ jetzt mit Segmenten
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
  m := ccm.audience_matching_v2(_org, c.audience_group_ids, c.audience_tags, c.audience_segment_ids);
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

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.contact_fields_limit(), ccm.custom_errors(text, jsonb, jsonb), ccm.contacts_custom_check(),
  ccm.audience_selected(text, uuid, text[], uuid[], text[], uuid[]), ccm.marketing_audience_v2(text, uuid[], text[], uuid[]),
  ccm.audience_matching_v2(text, uuid[], text[], uuid[]), ccm.audience_summary_v2(text, uuid[], text[], uuid[])
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.custom_errors(text, jsonb, jsonb), ccm.marketing_audience_v2(text, uuid[], text[], uuid[]),
  ccm.audience_matching_v2(text, uuid[], text[], uuid[]), ccm.audience_summary_v2(text, uuid[], text[], uuid[])
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.marketing_audience_v2(text, uuid[], text[], uuid[]) TO ccm_worker;
RESET ROLE;
