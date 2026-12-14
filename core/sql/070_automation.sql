-- RyhCC Mail – Strang Formulare/Automationen (Stufe 3)
--
-- 1. Anmeldeformulare (ccm.signup_forms): öffentlich unter /f/{org}/{form_id}. Double-Opt-in ist für den Zweck 'marketing'
--    immer an und nutzt ausschließlich den Mechanismus aus 020 (ccm.consents 'pending', ccm.consent_tokens nur als Hash,
--    ccm.system_mails 'doi_confirm', Bestätigung über ccm.doi_confirm auf /c/...). Gruppen des Formulars werden erst nach
--    der Bestätigung gesetzt (ccm.form_signups_confirm, Worker), damit niemand fremde Adressen in Verteiler (und damit in
--    Willkommens-Automationen) eintragen kann. Gesperrte Adressen erhalten keine Bestätigungsmail; die Seite zeigt trotzdem
--    die gleiche Erfolgsmeldung (keine Auskunft, ob eine Adresse existiert).
-- 2. Automationen (ccm.automations, ccm.automation_runs): Auslöser werden im Worker erkannt (Polling mit Prüfpunkt je
--    Automation), Schritte im Worker ausgeführt. Versand NUR über die bestehenden Wege:
--      regular   -> Nachricht mode 'individual' (1 Empfänger) + ccm.enqueue_message (alle Limits, Idempotenz, Klassifizierung,
--                   Beziehung, Testmodus) im Namen des verantwortlichen Benutzers (owner_user_id).
--      marketing -> Einzel-Kampagne (campaigns.automation_id) mit den Prüfungen von enqueue_campaign
--                   (ccm.campaign_blockers/campaign_raise, ccm.marketing_allowed) und denselben Jobs wie ccm.campaign_start.
--                   enqueue_campaign selbst kann keinen Einzelempfänger adressieren (Zielgruppe nur über Gruppen/Tags).
--    Idempotenz je Lauf und Schritt: Schlüssel 'auto:<run_id>:<step>' (uuid = md5 davon).
-- 3. Schnittstelle für andere Stränge (Veranstaltungen): ccm.automation_enqueue(_org, _automation_id, _contact_id, _due, _context).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['automation.read','automation.write','forms.write']),
  ('admin',  ARRAY['automation.read','automation.write','forms.write']),
  ('sender', ARRAY['automation.read']),
  ('viewer', ARRAY['automation.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Tarif-Schalter: echte Fassung kommt aus 090 (Betreiber). Bis dahin Platzhalter (immer true), nur wenn nicht vorhanden.
-- =====================================================================================================
DO $do$
BEGIN
  IF to_regprocedure('ccm.org_feature(text,text)') IS NULL THEN
    EXECUTE $def$
CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$ SELECT true $f$
$def$;
    REVOKE ALL ON FUNCTION ccm.org_feature(text, text) FROM PUBLIC;
  END IF;
  GRANT EXECUTE ON FUNCTION ccm.org_feature(text, text) TO ccm_app, ccm_worker;
END $do$;

-- =====================================================================================================
-- Kontakte: Geburtstag (gleiche Spalte wie Strang Segmente/060; beide Reihenfolgen funktionieren), Herkunft 'form'
-- =====================================================================================================
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS birthday date;
DO $$
DECLARE k record; vals text[];
BEGIN
  -- vorhandene Werteliste übernehmen (andere Stränge können eigene Werte ergänzt haben) und 'form' hinzufügen
  FOR k IN SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint
            WHERE conrelid = 'ccm.contacts'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) ~ '\msource\M'
              AND pg_get_constraintdef(oid) !~ '''form''' LOOP
    vals := ARRAY(SELECT DISTINCT x FROM unnest(ARRAY(SELECT m[1] FROM regexp_matches(k.def, '''([a-z_]+)''', 'g') m) || ARRAY['form']) x);
    EXECUTE format('ALTER TABLE ccm.contacts DROP CONSTRAINT %I', k.conname);
    EXECUTE format('ALTER TABLE ccm.contacts ADD CONSTRAINT %I CHECK (source IN (%s))', k.conname,
                   (SELECT string_agg(quote_literal(v), ',' ORDER BY v) FROM unnest(vals) v));
  END LOOP;
END $$;

-- Herkunft von Automationsmails in Nachrichten und Kampagnen (ohne FK: Automation darf gelöscht werden, Verlauf bleibt)
ALTER TABLE ccm.messages ADD COLUMN IF NOT EXISTS automation_id uuid;
ALTER TABLE ccm.campaigns ADD COLUMN IF NOT EXISTS automation_id uuid;
CREATE INDEX IF NOT EXISTS messages_automation ON ccm.messages(automation_id) WHERE automation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS campaigns_automation ON ccm.campaigns(automation_id) WHERE automation_id IS NOT NULL;

-- =====================================================================================================
-- Anmeldeformulare
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.signup_forms (
  form_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused')),
  -- Felder außer E-Mail (immer Pflicht): 'off' | 'optional' | 'required'
  fields jsonb NOT NULL DEFAULT '{"first_name":"optional","last_name":"off","locale":"off"}'::jsonb CHECK (jsonb_typeof(fields) = 'object'),
  group_ids uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(group_ids) <= 20),          -- nach Bestätigung
  tags text[] NOT NULL DEFAULT '{}' CHECK (cardinality(tags) <= 20),                      -- nur neue Kontakte
  relationship text CHECK (relationship IN ('member','volunteer','partner','participant','supporter','other')),   -- nur neue Kontakte
  consent_text jsonb NOT NULL CHECK (jsonb_typeof(consent_text) = 'object' AND consent_text <> '{}'::jsonb),        -- {en,de,vi}
  text_version text NOT NULL CHECK (length(btrim(text_version)) BETWEEN 1 AND 100),
  texts jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(texts) = 'object'),        -- {en:{title,intro,button,success}}
  default_locale text NOT NULL DEFAULT 'en' CHECK (default_locale IN ('en','de','vi')),
  allowed_origins text[] NOT NULL DEFAULT '{}' CHECK (cardinality(allowed_origins) <= 10),
  daily_cap int NOT NULL DEFAULT 500 CHECK (daily_cap BETWEEN 1 AND 10000),
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (octet_length(consent_text::text) + octet_length(texts::text) <= 60000));
CREATE INDEX IF NOT EXISTS signup_forms_org ON ccm.signup_forms(org_id, updated_at DESC);

-- Zähler je Formular und Tag (UTC): Tagesgrenze und Übersicht ohne Adressen
CREATE TABLE IF NOT EXISTS ccm.signup_form_stats (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  form_id uuid NOT NULL REFERENCES ccm.signup_forms(form_id) ON DELETE CASCADE,
  day date NOT NULL,
  total int NOT NULL DEFAULT 0,          -- alle Einsendungen
  doi_queued int NOT NULL DEFAULT 0,     -- Bestätigungsmail eingereiht
  rejected int NOT NULL DEFAULT 0,       -- Honeypot, zu schnell, ungültige Herkunft
  skipped int NOT NULL DEFAULT 0,        -- schon angemeldet, gesperrt, Grenze, Testmodus, Kontingent
  PRIMARY KEY (form_id, day));

-- Anmeldungen über Formulare (eine Zeile je Bestätigungsanfrage)
CREATE TABLE IF NOT EXISTS ccm.form_signups (
  signup_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  form_id uuid REFERENCES ccm.signup_forms(form_id) ON DELETE SET NULL,
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  consent_id uuid,
  mail_id uuid UNIQUE,
  group_ids uuid[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','confirmed','expired')),
  created_at timestamptz NOT NULL DEFAULT now(), confirmed_at timestamptz);
CREATE INDEX IF NOT EXISTS form_signups_pending ON ccm.form_signups(created_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS form_signups_form ON ccm.form_signups(form_id, created_at DESC);

-- =====================================================================================================
-- Automationen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.automations (
  automation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
  description text CHECK (length(description) <= 500),
  trigger_type text NOT NULL CHECK (trigger_type IN ('contact_added_to_group','consent_granted','birthday','date_field',
                                                     'scheduled_for_contact','manual')),
  trigger_config jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(trigger_config) = 'object'),
  steps jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(steps) = 'array' AND jsonb_array_length(steps) <= 20
                                                  AND octet_length(steps::text) <= 900000),
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','paused')),
  classification text NOT NULL CHECK (classification IN ('regular','marketing')),
  owner_user_id uuid NOT NULL REFERENCES ccm.users(user_id),    -- verantwortlich; Rechte werden bei jedem Versand geprüft
  sender_id uuid REFERENCES ccm.sender_identities(sender_id),   -- NULL = Standardabsender
  version int NOT NULL DEFAULT 1,
  paused_reason text CHECK (length(paused_reason) <= 100),
  activated_at timestamptz, activated_by uuid,
  checkpoint timestamptz,        -- Erkennung: letzter Durchlauf (Ereignisse) bzw. letzter verarbeiteter Tag (Geburtstag/Datum)
  detected_at timestamptz,       -- letzter Erkennungsversuch (Drosselung)
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS automations_org ON ccm.automations(org_id, updated_at DESC, automation_id DESC);
CREATE INDEX IF NOT EXISTS automations_active ON ccm.automations(detected_at NULLS FIRST) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS ccm.automation_runs (
  run_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  automation_id uuid NOT NULL REFERENCES ccm.automations(automation_id) ON DELETE CASCADE,
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  instance_key text NOT NULL CHECK (length(instance_key) BETWEEN 1 AND 160),   -- z. B. 'birthday:2027', 'group:<id>'
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','blocked','completed','failed','cancelled')),
  step_index int NOT NULL DEFAULT 0 CHECK (step_index >= 0),
  next_at timestamptz NOT NULL DEFAULT now(),
  attempt int NOT NULL DEFAULT 0,
  context jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(context) = 'object' AND octet_length(context::text) <= 4000),
  last_reason text CHECK (length(last_reason) <= 100),
  history jsonb NOT NULL DEFAULT '[]'::jsonb,       -- je Schritt {step, type, outcome, reason, message_id|campaign_id, at}; max. 40
  enrolled_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
  UNIQUE (automation_id, contact_id, instance_key));
CREATE INDEX IF NOT EXISTS automation_runs_due ON ccm.automation_runs(next_at) WHERE status IN ('active','blocked');
CREATE INDEX IF NOT EXISTS automation_runs_list ON ccm.automation_runs(automation_id, enrolled_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS automation_runs_contact ON ccm.automation_runs(contact_id);

-- ---------- RLS ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['signup_forms','signup_form_stats','form_signups','automations','automation_runs'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- ---------- Tabellenrechte ----------
GRANT SELECT, INSERT, DELETE ON ccm.signup_forms TO ccm_app;
GRANT UPDATE (name, status, fields, group_ids, tags, relationship, consent_text, text_version, texts, default_locale, allowed_origins,
              daily_cap, updated_at) ON ccm.signup_forms TO ccm_app;
GRANT SELECT ON ccm.signup_form_stats, ccm.form_signups TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.automations TO ccm_app;
-- status/Prüfpunkt nur über Funktionen
GRANT UPDATE (name, description, trigger_type, trigger_config, steps, classification, owner_user_id, sender_id, version, updated_at)
  ON ccm.automations TO ccm_app;
GRANT SELECT ON ccm.automation_runs TO ccm_app;
GRANT SELECT ON ccm.signup_forms, ccm.form_signups, ccm.automations, ccm.automation_runs TO ccm_worker;

-- =====================================================================================================
-- Hilfen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_tz(o ccm.orgs) RETURNS text LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names z WHERE z.name = to_jsonb(o)->>'timezone')
              THEN to_jsonb(o)->>'timezone' ELSE 'Asia/Ho_Chi_Minh' END $f$;

CREATE OR REPLACE FUNCTION ccm.automation_try_date(_v text) RETURNS date LANGUAGE plpgsql IMMUTABLE SET search_path = '' AS $f$
BEGIN
  IF _v IS NULL OR _v !~ '^\d{4}-\d{2}-\d{2}' THEN RETURN NULL; END IF;
  RETURN left(_v, 10)::date;
EXCEPTION WHEN OTHERS THEN RETURN NULL;
END $f$;

CREATE OR REPLACE FUNCTION ccm.automation_html_escape(_t text) RETURNS text LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT replace(replace(replace(replace(replace(coalesce(_t, ''), '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '"', '&quot;'), '''', '&#39;') $f$;

-- Platzhalter {{ctx.<key>}} aus dem Laufkontext (z. B. Veranstaltungsname) einsetzen; Standard-Platzhalter ({{first_name}} …)
-- ersetzt der Versand-Worker wie bisher.
CREATE OR REPLACE FUNCTION ccm.automation_fill_ctx(_t text, _ctx jsonb, _html boolean) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = '' AS $f$
DECLARE r record; res text := coalesce(_t, ''); v text;
BEGIN
  IF _ctx IS NULL OR jsonb_typeof(_ctx) <> 'object' OR position('{{ctx.' IN res) = 0 THEN RETURN res; END IF;
  FOR r IN SELECT key, value FROM jsonb_each(_ctx) WHERE key ~ '^[a-z][a-z0-9_]{0,39}$' AND jsonb_typeof(value) IN ('string','number') LOOP
    v := left(r.value #>> '{}', 300);
    v := CASE WHEN _html THEN ccm.automation_html_escape(v) ELSE regexp_replace(v, '[\r\n]+', ' ', 'g') END;
    res := replace(res, '{{ctx.' || r.key || '}}', v);
  END LOOP;
  RETURN res;
END $f$;

CREATE OR REPLACE FUNCTION ccm.automation_hist(_h jsonb, _x jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT coalesce(jsonb_agg(e ORDER BY o), '[]'::jsonb)
    FROM (SELECT e, o FROM jsonb_array_elements(coalesce(_h, '[]'::jsonb) || jsonb_build_array(_x)) WITH ORDINALITY t(e, o)
           ORDER BY o DESC LIMIT 40) x $f$;

-- Problem mit dem verantwortlichen Benutzer (NULL = in Ordnung). regular: messages.send + messages.send_individual;
-- marketing: campaigns.send. Aktive Mitgliedschaft und aktives Konto immer.
CREATE OR REPLACE FUNCTION ccm.automation_owner_problem(_org text, _user uuid, _classification text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  WITH m AS (SELECT mm.role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
              WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active')
  SELECT CASE
    WHEN NOT EXISTS (SELECT 1 FROM m) THEN 'owner_not_member'
    WHEN _classification = 'regular' AND (SELECT count(*) FROM ccm.role_permissions p, m WHERE p.role = m.role
                                            AND p.permission IN ('messages.send','messages.send_individual')) < 2 THEN 'owner_not_permitted'
    WHEN _classification = 'marketing' AND NOT EXISTS (SELECT 1 FROM ccm.role_permissions p, m WHERE p.role = m.role
                                                         AND p.permission = 'campaigns.send') THEN 'owner_not_permitted'
    ELSE NULL END $f$;

-- Nächster Zeitpunkt eines Warte-Schritts: {"duration":{"days","hours","minutes"}} oder
-- {"until":{"weekdays":[1..7 ISO],"time":"HH:MM"}} in der Zeitzone der Organisation.
CREATE OR REPLACE FUNCTION ccm.automation_wait_until(_from timestamptz, _step jsonb, _tz text) RETURNS timestamptz
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE d jsonb := _step->'duration'; u jsonb := _step->'until'; t time; days int[]; ld date; c timestamptz;
BEGIN
  IF d IS NOT NULL AND jsonb_typeof(d) = 'object' THEN
    RETURN _from + make_interval(days => least(coalesce((d->>'days')::int, 0), 365), hours => coalesce((d->>'hours')::int, 0),
                                 mins => coalesce((d->>'minutes')::int, 0));
  END IF;
  t := coalesce((u->>'time')::time, '09:00'::time);
  days := ARRAY(SELECT x::int FROM jsonb_array_elements_text(coalesce(u->'weekdays', '[]'::jsonb)) x);
  IF cardinality(days) = 0 THEN days := '{1,2,3,4,5,6,7}'; END IF;
  ld := (_from AT TIME ZONE _tz)::date;
  FOR i IN 0..8 LOOP
    c := ((ld + i) + t) AT TIME ZONE _tz;
    IF c > _from AND extract(isodow FROM ld + i)::int = ANY (days) THEN RETURN c; END IF;
  END LOOP;
  RETURN _from + interval '1 day';
END $f$;

-- Bedingung: {"kind":"consent_granted"} | {"kind":"in_group","group_id"} | {"kind":"field_equals","field","value"}
-- field: first_name, last_name, salutation, organisation, locale, relationship, source oder custom.<schlüssel> (Strang 060)
CREATE OR REPLACE FUNCTION ccm.automation_condition(_org text, _contact uuid, _check jsonb) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE kind text := _check->>'kind'; f text := _check->>'field'; v text; j jsonb;
BEGIN
  IF kind = 'consent_granted' THEN
    RETURN ccm.marketing_allowed(_org, _contact);
  ELSIF kind = 'in_group' THEN
    RETURN EXISTS (SELECT 1 FROM ccm.contact_group_members gm WHERE gm.org_id = _org AND gm.contact_id = _contact
                     AND gm.group_id::text = _check->>'group_id');
  ELSIF kind = 'field_equals' THEN
    SELECT to_jsonb(c) INTO j FROM ccm.contacts c WHERE c.org_id = _org AND c.contact_id = _contact;
    IF f LIKE 'custom.%' THEN v := j->'custom'->>substr(f, 8);
    ELSIF f IN ('first_name','last_name','salutation','organisation','locale','relationship','source') THEN v := j->>f;
    ELSE RETURN false; END IF;
    RETURN lower(btrim(coalesce(v, ''))) = lower(btrim(coalesce(_check->>'value', '')));
  END IF;
  RETURN false;
END $f$;

-- =====================================================================================================
-- Anmeldeformulare: öffentliche Funktionen (ohne Sitzung; Mandant aus der URL, Formular muss dazu gehören)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.form_public(_org text, _form uuid)
RETURNS TABLE(form_id uuid, org_id text, name text, status text, fields jsonb, consent_text jsonb, text_version text, texts jsonb,
              default_locale text, allowed_origins text[], org_display_name text, primary_color text, has_logo boolean,
              legal_name text, legal_address text, available boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT f.form_id, f.org_id, f.name, f.status, f.fields, f.consent_text, f.text_version, f.texts, f.default_locale, f.allowed_origins,
         o.display_name, o.primary_color, o.logo_png IS NOT NULL, o.legal_name, o.legal_address,
         f.status = 'active' AND o.status IN ('active','onboarding') AND o.sending_mode <> 'locked'
           AND EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.org_id = o.org_id AND s.is_default AND s.domain_status = 'verified'
                         AND s.api_key_enc IS NOT NULL)
    FROM ccm.signup_forms f JOIN ccm.orgs o ON o.org_id = f.org_id
   WHERE f.org_id = _org AND f.form_id = _form AND o.status <> 'ended' $f$;

-- Einsendung verarbeiten. _reject (honeypot|too_fast|origin) zählt nur. Token-Hash und mail_id erzeugt die API
-- (token = HMAC(CCM_UNSUB_KEY, 'doi:v1:' || mail_id), wie in 020). Ergebnis (nie an Einsendende weitergeben):
-- doi_queued | already_subscribed | suppressed | rate_limited | test_mode | quota | rejected | capped | unavailable | invalid
CREATE OR REPLACE FUNCTION ccm.form_submit(_org text, _form uuid, _email text, _first text, _last text, _locale text,
                                           _mail_id uuid, _token_hash bytea, _ip inet, _reject text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE f ccm.signup_forms; o ccm.orgs; k ccm.contacts; norm text := lower(btrim(coalesce(_email, ''))); cnt int; st text;
        loc text; consent uuid; q jsonb; d date := (now() AT TIME ZONE 'UTC')::date; res text;
BEGIN
  SELECT * INTO f FROM ccm.signup_forms WHERE org_id = _org AND form_id = _form;
  IF NOT FOUND THEN RETURN '{"result":"not_found"}'; END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF f.status <> 'active' OR o.status NOT IN ('active','onboarding') OR o.sending_mode = 'locked' THEN
    RETURN '{"result":"unavailable"}';
  END IF;
  INSERT INTO ccm.signup_form_stats(org_id, form_id, day, total) VALUES (_org, _form, d, 1)
  ON CONFLICT (form_id, day) DO UPDATE SET total = ccm.signup_form_stats.total + 1 RETURNING total INTO cnt;
  IF _reject IS NOT NULL THEN
    UPDATE ccm.signup_form_stats SET rejected = rejected + 1 WHERE form_id = _form AND day = d;
    RETURN jsonb_build_object('result', 'rejected', 'reason', left(_reject, 40));
  END IF;
  IF cnt > f.daily_cap THEN
    UPDATE ccm.signup_form_stats SET skipped = skipped + 1 WHERE form_id = _form AND day = d;
    RETURN '{"result":"capped"}';
  END IF;
  IF length(norm) > 254 OR norm !~ '^[^@\s<>"'',;()\[\]\\]+@[a-z0-9.-]+\.[a-z]{2,}$' THEN
    UPDATE ccm.signup_form_stats SET rejected = rejected + 1 WHERE form_id = _form AND day = d;
    RETURN '{"result":"invalid"}';
  END IF;
  loc := CASE WHEN _locale IN ('en','de','vi') THEN _locale END;

  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND email_norm = norm FOR UPDATE;
  IF NOT FOUND THEN
    -- Kontaktkontingent des Tarifs (plans.max_contacts aus 040; ohne Spalte unbegrenzt)
    SELECT to_jsonb(p) INTO q FROM ccm.plans p WHERE p.plan_id = o.plan_id;
    IF (q->>'max_contacts') IS NOT NULL
       AND (SELECT count(*) FROM ccm.contacts c WHERE c.org_id = _org) >= (q->>'max_contacts')::bigint THEN
      UPDATE ccm.signup_form_stats SET skipped = skipped + 1 WHERE form_id = _form AND day = d;
      RETURN '{"result":"quota"}';
    END IF;
    INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, last_name, locale, relationship, tags, source, source_note)
    VALUES (_org, btrim(_email), norm, nullif(left(btrim(coalesce(_first, '')), 80), ''), nullif(left(btrim(coalesce(_last, '')), 80), ''),
            loc, f.relationship, f.tags, 'form', left('form: ' || f.name, 200))
    ON CONFLICT (org_id, email_norm) DO NOTHING;
    SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND email_norm = norm FOR UPDATE;
  ELSE
    -- Bestehende Kontakte: nur leere Felder ergänzen (Fremde sollen keine Daten überschreiben können)
    UPDATE ccm.contacts SET first_name = coalesce(first_name, nullif(left(btrim(coalesce(_first, '')), 80), '')),
           last_name = coalesce(last_name, nullif(left(btrim(coalesce(_last, '')), 80), '')),
           locale = coalesce(locale, loc), updated_at = now()
     WHERE contact_id = k.contact_id;
  END IF;

  -- Gesperrt (jede Sperre, auch Beschwerde/Bounce/Abmeldung): keine Bestätigungsmail
  IF EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, norm)) THEN
    res := 'suppressed';
  ELSE
    SELECT x.status INTO st FROM ccm.consents x WHERE x.org_id = _org AND x.contact_id = k.contact_id AND x.purpose = 'marketing'
     ORDER BY x.at DESC, x.consent_id DESC LIMIT 1;
    IF st = 'granted' THEN
      -- bereits bestätigte Adresse: Gruppen sofort
      INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id)
      SELECT _org, g.group_id, k.contact_id FROM ccm.contact_groups g WHERE g.org_id = _org AND g.group_id = ANY (f.group_ids)
      ON CONFLICT DO NOTHING;
      res := 'already_subscribed';
    ELSIF EXISTS (SELECT 1 FROM ccm.consent_tokens t WHERE t.contact_id = k.contact_id AND t.created_at > now() - interval '10 minutes')
       OR (SELECT count(*) FROM ccm.consent_tokens t WHERE t.contact_id = k.contact_id AND t.created_at > now() - interval '24 hours') >= 3 THEN
      res := 'rate_limited';
    ELSIF o.sending_mode = 'internal_only'
          AND NOT EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = norm) THEN
      res := 'test_mode';
    END IF;
  END IF;
  IF res IS NOT NULL THEN
    UPDATE ccm.signup_form_stats SET skipped = skipped + 1 WHERE form_id = _form AND day = d;
    RETURN jsonb_build_object('result', res);
  END IF;

  -- Double-Opt-in wie /api/contacts/{id}/consents/double-opt-in (Strang 020)
  loc := coalesce(loc, CASE WHEN left(lower(k.locale), 2) IN ('en','de','vi') THEN left(lower(k.locale), 2) END, f.default_locale);
  INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, ip_prefix, evidence)
  VALUES (_org, k.contact_id, 'marketing', 'pending', clock_timestamp(), 'double_opt_in', f.text_version, _ip,
          jsonb_build_object('via', 'signup_form', 'form_id', _form, 'mail_id', _mail_id, 'locale', loc))
  RETURNING consent_id INTO consent;
  INSERT INTO ccm.consent_tokens(token_hash, org_id, contact_id, request_consent_id, mail_id, text_version, created_by)
  VALUES (_token_hash, _org, k.contact_id, consent, _mail_id, f.text_version, NULL);
  INSERT INTO ccm.system_mails(mail_id, org_id, to_email, kind, locale, payload, created_by)
  VALUES (_mail_id, _org, k.email, 'doi_confirm', loc,
          jsonb_build_object('contact_id', k.contact_id, 'consent_id', consent, 'text_version', f.text_version, 'form_id', _form), NULL);
  INSERT INTO ccm.form_signups(org_id, form_id, contact_id, consent_id, mail_id, group_ids)
  VALUES (_org, _form, k.contact_id, consent, _mail_id, f.group_ids);
  UPDATE ccm.signup_form_stats SET doi_queued = doi_queued + 1 WHERE form_id = _form AND day = d;
  PERFORM ccm.log(_org, NULL, 'form', 'consent.doi_requested', 'contact', k.contact_id::text,
                  jsonb_build_object('form_id', _form, 'mail_id', _mail_id, 'text_version', f.text_version, 'locale', loc), _ip);
  RETURN jsonb_build_object('result', 'doi_queued', 'mail_id', _mail_id);
END $f$;

-- Worker: bestätigte Formular-Anmeldungen -> Gruppen des Formulars setzen; abgelaufene markieren
CREATE OR REPLACE FUNCTION ccm.form_signups_confirm(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := 0; s record;
BEGIN
  FOR s IN SELECT fs.signup_id, fs.org_id, fs.contact_id, fs.group_ids FROM ccm.form_signups fs
             JOIN ccm.consent_tokens t ON t.mail_id = fs.mail_id
            WHERE fs.status = 'pending' AND t.used_at IS NOT NULL
            ORDER BY fs.created_at LIMIT _limit FOR UPDATE OF fs SKIP LOCKED LOOP
    INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id)
    SELECT s.org_id, g.group_id, s.contact_id FROM ccm.contact_groups g WHERE g.org_id = s.org_id AND g.group_id = ANY (s.group_ids)
    ON CONFLICT DO NOTHING;
    UPDATE ccm.form_signups SET status = 'confirmed', confirmed_at = now() WHERE signup_id = s.signup_id;
    n := n + 1;
  END LOOP;
  UPDATE ccm.form_signups fs SET status = 'expired'
    FROM ccm.consent_tokens t
   WHERE fs.status = 'pending' AND t.mail_id = fs.mail_id AND t.used_at IS NULL AND t.expires_at < now();
  UPDATE ccm.form_signups fs SET status = 'expired'
   WHERE fs.status = 'pending' AND fs.created_at < now() - interval '8 days'
     AND NOT EXISTS (SELECT 1 FROM ccm.consent_tokens t WHERE t.mail_id = fs.mail_id);
  RETURN n;
END $f$;

-- =====================================================================================================
-- Automationen: Aktivieren/Pausieren (API)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_set_status(_org text, _user uuid, _automation uuid, _action text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.automations; o ccm.orgs; why text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.memberships mm JOIN ccm.role_permissions p ON p.role = mm.role
                  WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND p.permission = 'automation.write') THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  SELECT * INTO a FROM ccm.automations WHERE org_id = _org AND automation_id = _automation FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF _action = 'activate' AND a.status IN ('draft','paused') THEN
    IF NOT ccm.org_feature(_org, 'automation') THEN PERFORM ccm.fail('feature_disabled', '{"feature":"automation"}'); END IF;
    why := ccm.automation_owner_problem(_org, a.owner_user_id, a.classification);
    IF why IS NOT NULL THEN PERFORM ccm.fail('owner_not_permitted', jsonb_build_object('reason', why)); END IF;
    IF a.classification = 'marketing' AND NOT o.marketing_enabled THEN PERFORM ccm.fail('marketing_locked'); END IF;
    IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(a.steps) s WHERE s->>'type' = 'send_email') THEN
      PERFORM ccm.fail('invalid', '{"fields":{"steps":"send_email_required"}}');
    END IF;
    -- Prüfpunkt = jetzt: Ereignisse vor der (Re-)Aktivierung lösen nichts aus
    UPDATE ccm.automations SET status = 'active', paused_reason = NULL, activated_at = now(), activated_by = _user,
           checkpoint = now(), detected_at = NULL, updated_at = now() WHERE automation_id = _automation;
  ELSIF _action = 'pause' AND a.status = 'active' THEN
    UPDATE ccm.automations SET status = 'paused', paused_reason = 'user', updated_at = now() WHERE automation_id = _automation;
  ELSE
    PERFORM ccm.fail('invalid_state', jsonb_build_object('status', a.status, 'action', _action));
  END IF;
  PERFORM ccm.log(_org, _user, NULL, 'automation.' || _action, 'automation', _automation::text,
                  jsonb_build_object('trigger', a.trigger_type, 'classification', a.classification), NULL);
  RETURN jsonb_build_object('status', (SELECT status FROM ccm.automations WHERE automation_id = _automation));
END $f$;

-- =====================================================================================================
-- Einschreiben (Läufe)
-- =====================================================================================================
-- Manuell (API): Kontakte des Mandanten; Schlüssel 'manual:<key>' (Standard: Datum) -> höchstens ein Lauf je Kontakt und Schlüssel
CREATE OR REPLACE FUNCTION ccm.automation_enrol_manual(_org text, _user uuid, _automation uuid, _contacts uuid[], _key text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.automations; n int; m int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.automations WHERE org_id = _org AND automation_id = _automation;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF a.trigger_type <> 'manual' THEN PERFORM ccm.fail('invalid_state', '{"reason":"trigger_not_manual"}'); END IF;
  IF a.status = 'draft' THEN PERFORM ccm.fail('invalid_state', '{"status":"draft"}'); END IF;
  SELECT count(*) INTO m FROM ccm.contacts c WHERE c.org_id = _org AND c.contact_id = ANY (_contacts);
  INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
  SELECT _org, _automation, c.contact_id, 'manual:' || left(coalesce(nullif(_key, ''), (now() AT TIME ZONE 'UTC')::date::text), 100),
         now(), jsonb_build_object('trigger', 'manual', 'by', _user)
    FROM ccm.contacts c WHERE c.org_id = _org AND c.contact_id = ANY (_contacts)
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  PERFORM ccm.log(_org, _user, NULL, 'automation.enrolled', 'automation', _automation::text, jsonb_build_object('enrolled', n), NULL);
  RETURN jsonb_build_object('enrolled', n, 'already_enrolled', m - n, 'not_found', cardinality(_contacts) - m);
END $f$;

-- Schnittstelle für andere Stränge (z. B. Veranstaltungen: Erinnerung vor einem Termin).
-- ccm.automation_enqueue(_org text, _automation_id uuid, _contact_id uuid, _due timestamptz, _context jsonb) RETURNS uuid (run_id)
--   - Automation des Mandanten mit Auslöser 'scheduled_for_contact', Status active oder paused (nicht draft).
--   - _due: Start des ersten Schritts (frühestens jetzt, höchstens 400 Tage voraus).
--   - _context: kleines JSON-Objekt (<= 4 KB); _context.key = Instanzschlüssel (z. B. 'event:<id>:24h'), sonst _due.
--     Werte stehen in Mails als {{ctx.<schlüssel>}} zur Verfügung (z. B. {{ctx.event_name}}).
--   - Idempotent je (Automation, Kontakt, Schlüssel). Noch nicht begonnener Lauf: neuer Termin/Kontext werden übernommen.
CREATE OR REPLACE FUNCTION ccm.automation_enqueue(_org text, _automation_id uuid, _contact_id uuid, _due timestamptz, _context jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.automations; rid uuid; ctx jsonb := coalesce(_context, '{}'::jsonb); ikey text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.automations WHERE org_id = _org AND automation_id = _automation_id;
  IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.org_id = _org AND c.contact_id = _contact_id) THEN
    PERFORM ccm.fail('not_found');
  END IF;
  IF a.trigger_type <> 'scheduled_for_contact' OR a.status = 'draft' THEN
    PERFORM ccm.fail('invalid_state', jsonb_build_object('status', a.status, 'trigger', a.trigger_type));
  END IF;
  IF jsonb_typeof(ctx) <> 'object' OR octet_length(ctx::text) > 4000 OR _due IS NULL OR _due > now() + interval '400 days' THEN
    PERFORM ccm.fail('invalid', '{"fields":{"context":"invalid"}}');
  END IF;
  ikey := 'sched:' || left(coalesce(nullif(ctx->>'key', ''), to_char(_due AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI')), 150);
  INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
  VALUES (_org, _automation_id, _contact_id, ikey, greatest(_due, now()), ctx || jsonb_build_object('trigger', 'scheduled_for_contact'))
  ON CONFLICT (automation_id, contact_id, instance_key) DO UPDATE
     SET next_at = EXCLUDED.next_at, context = EXCLUDED.context, updated_at = now()
   WHERE ccm.automation_runs.status = 'active' AND ccm.automation_runs.step_index = 0 AND ccm.automation_runs.attempt = 0
  RETURNING run_id INTO rid;
  IF rid IS NULL THEN
    SELECT run_id INTO rid FROM ccm.automation_runs WHERE automation_id = _automation_id AND contact_id = _contact_id AND instance_key = ikey;
  END IF;
  RETURN rid;
END $f$;

-- Lauf abbrechen (API)
CREATE OR REPLACE FUNCTION ccm.automation_cancel_run(_org text, _user uuid, _run uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r ccm.automation_runs;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO r FROM ccm.automation_runs WHERE org_id = _org AND run_id = _run FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF r.status NOT IN ('active','blocked') THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', r.status)); END IF;
  UPDATE ccm.automation_runs SET status = 'cancelled', last_reason = 'cancelled_by_user', finished_at = now(), updated_at = now()
   WHERE run_id = _run;
  PERFORM ccm.log(_org, _user, NULL, 'automation.run_cancelled', 'automation', r.automation_id::text,
                  jsonb_build_object('run_id', _run), NULL);
  RETURN jsonb_build_object('status', 'cancelled');
END $f$;

-- =====================================================================================================
-- Worker: Auslöser erkennen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_detect_candidates(_limit int)
RETURNS TABLE(automation_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.automation_id, a.org_id FROM ccm.automations a JOIN ccm.orgs o ON o.org_id = a.org_id
   WHERE a.status = 'active' AND o.status IN ('active','onboarding')
     AND a.trigger_type IN ('contact_added_to_group','consent_granted','birthday','date_field')
     AND (a.detected_at IS NULL OR a.detected_at < now() - interval '20 seconds')
   ORDER BY a.detected_at NULLS FIRST LIMIT _limit $f$;

-- Erkennung für eine Automation -> Zahl neu eingeschriebener Läufe. Ereignis-Auslöser lesen ab Prüfpunkt minus 10 Minuten
-- (laufende Transaktionen), nie vor der Aktivierung; doppelte Treffer verhindert der eindeutige Instanzschlüssel.
-- Geburtstag/Datum: einmal je Ortstag ab send_hour (Standard 9) in der Zeitzone der Organisation.
CREATE OR REPLACE FUNCTION ccm.automation_detect(_automation uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.automations; o ccm.orgs; tz text; since timestamptz; n int := 0; lnow timestamp; today date; hr int; gid uuid;
        fld text; off int; daily boolean;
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
  IF daily AND (extract(hour FROM lnow) < hr OR (a.checkpoint IS NOT NULL AND (a.checkpoint AT TIME ZONE tz)::date >= today
                                                  AND a.checkpoint > a.activated_at)) THEN
    RETURN 0;    -- heute schon verarbeitet oder noch zu früh
  END IF;

  IF a.trigger_type = 'contact_added_to_group' THEN
    gid := (a.trigger_config->>'group_id')::uuid;
    INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
    SELECT a.org_id, a.automation_id, gm.contact_id, 'group:' || gid, now(),
           jsonb_build_object('trigger', 'contact_added_to_group', 'group_id', gid)
      FROM ccm.contact_group_members gm
     WHERE gm.org_id = a.org_id AND gm.group_id = gid AND gm.added_at >= since
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
  ELSIF a.trigger_type = 'consent_granted' THEN
    INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at, context)
    SELECT a.org_id, a.automation_id, k.contact_id, 'consent:' || k.consent_id, now(),
           jsonb_build_object('trigger', 'consent_granted', 'consent_id', k.consent_id)
      FROM ccm.consents k
     WHERE k.org_id = a.org_id AND k.purpose = 'marketing' AND k.status = 'granted' AND k.at >= since
       AND ccm.consent_status(a.org_id, k.contact_id, 'marketing') = 'granted'
       AND NOT EXISTS (SELECT 1 FROM ccm.consents k2 WHERE k2.contact_id = k.contact_id AND k2.purpose = 'marketing'
                         AND (k2.at, k2.consent_id) > (k.at, k.consent_id))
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
      -- Eigene Felder kommen aus Strang 060 (contacts.custom jsonb); fehlt die Spalte, ist to_jsonb(c)->'custom' NULL.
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
-- Worker: Läufe fortsetzen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.automation_due_runs(_limit int)
RETURNS TABLE(run_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT r.run_id, r.org_id FROM ccm.automation_runs r
    JOIN ccm.automations a ON a.automation_id = r.automation_id
    JOIN ccm.orgs o ON o.org_id = r.org_id
   WHERE r.status IN ('active','blocked') AND r.next_at <= now() AND a.status = 'active' AND o.status IN ('active','onboarding')
   ORDER BY r.next_at LIMIT _limit $f$;

-- Fehler aus enqueue_message/campaign_raise in Ergebnis übersetzen: blocked (später erneut), skipped (Schritt auslassen),
-- failed (Lauf endet).
CREATE OR REPLACE FUNCTION ccm.automation_send_error(_msg text, _det text) RETURNS jsonb
LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE code text := CASE WHEN _msg LIKE 'ccm:%' THEN substr(_msg, 5) ELSE 'error' END; d jsonb; b text[];
BEGIN
  BEGIN
    d := CASE WHEN coalesce(_det, '') <> '' THEN _det::jsonb END;
  EXCEPTION WHEN OTHERS THEN d := NULL;
  END;
  b := ARRAY(SELECT x->>'code' FROM jsonb_array_elements(coalesce(d->'blockers', '[]'::jsonb)) x);
  IF code = 'limit_reached' THEN
    RETURN jsonb_build_object('outcome', 'blocked', 'reason', 'limit_reached',
                              'retry_at', coalesce((d->>'resets_at')::timestamptz, now() + interval '1 hour'));
  ELSIF code IN ('sending_locked','org_paused','marketing_locked','forbidden','error') THEN
    RETURN jsonb_build_object('outcome', 'blocked', 'reason', CASE WHEN code = 'forbidden' THEN 'owner_not_permitted' ELSE code END);
  ELSIF code = 'send_blocked' AND 'recipient_not_allowed_in_test_mode' = ANY (b) THEN
    RETURN jsonb_build_object('outcome', 'skipped', 'reason', 'recipient_not_allowed_in_test_mode');
  ELSIF code = 'send_blocked' AND 'no_recipients' = ANY (b) THEN
    RETURN jsonb_build_object('outcome', 'skipped', 'reason', 'suppressed');
  ELSIF code = 'send_blocked' AND 'limit_reached' = ANY (b) THEN
    RETURN jsonb_build_object('outcome', 'blocked', 'reason', 'limit_reached', 'retry_at', now() + interval '1 hour');
  ELSIF code = 'send_blocked' AND ('sender_missing' = ANY (b) OR 'org_paused' = ANY (b)) THEN
    RETURN jsonb_build_object('outcome', 'blocked', 'reason', b[1]);
  END IF;
  RETURN jsonb_build_object('outcome', 'failed', 'reason', left(coalesce(b[1], code), 100));
END $f$;

-- Einen Versandschritt ausführen. Nur über die bestehenden Wege (siehe Kopf). -> {outcome, reason?, message_id|campaign_id}
CREATE OR REPLACE FUNCTION ccm.automation_send(_r ccm.automation_runs, a ccm.automations, _step jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits; k ccm.contacts; c ccm.campaigns; why text; loc text; v jsonb; subj text; body text;
        variants jsonb := '{}'::jsonb; ikey text := 'auto:' || _r.run_id || ':' || _r.step_index; idem uuid; mid uuid; cid uuid;
        sender uuid; j uuid; msg text; det text; lv record;
BEGIN
  idem := md5(ikey)::uuid;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _r.org_id;
  SELECT * INTO k FROM ccm.contacts WHERE contact_id = _r.contact_id;
  -- verantwortlicher Benutzer: aktiv, Mitglied, Senderechte – sonst Automation anhalten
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

  -- Inhalt: Sprachfassung nach Kontakt, sonst Organisation; Kontext-Platzhalter {{ctx.*}} jetzt einsetzen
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

  -- Marketing: Freischaltung, Einwilligung, Sperre (scope all/marketing) wie enqueue_campaign
  IF NOT o.marketing_enabled THEN RETURN '{"outcome":"blocked","reason":"marketing_locked"}'; END IF;
  IF NOT ccm.marketing_allowed(o.org_id, k.contact_id) THEN
    RETURN jsonb_build_object('outcome', 'skipped', 'reason',
                              CASE WHEN ccm.consent_status(o.org_id, k.contact_id, 'marketing') = 'granted' THEN 'suppressed' ELSE 'consent_missing' END);
  END IF;
  SELECT x.campaign_id INTO cid FROM ccm.campaigns x WHERE x.org_id = o.org_id AND x.idempotency_key = idem;
  IF FOUND THEN RETURN jsonb_build_object('outcome', 'sent', 'campaign_id', cid, 'replay', true); END IF;
  BEGIN
    SELECT * INTO l FROM ccm.org_limits WHERE org_id = o.org_id FOR UPDATE;      -- wie campaign_start: je Mandant serialisiert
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

-- Einen fälligen Lauf fortsetzen: Schritte nacheinander bis Warten, Ende, Sperre oder Fehler (höchstens 25 je Aufruf).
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
    res := '{"outcome":"blocked","reason":"org_paused"}';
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
        INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id)
        SELECT r.org_id, g.group_id, r.contact_id FROM ccm.contact_groups g WHERE g.org_id = r.org_id AND g.group_id = gid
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

  IF res->>'outcome' = 'blocked' THEN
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

-- Statistik je Automation (Läufe nach Status; versandte Mails aus Nachrichten/Kampagnen der Automation)
CREATE OR REPLACE FUNCTION ccm.automation_stats(_org text, _automation uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE t jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.automations WHERE org_id = _org AND automation_id = _automation) THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT jsonb_build_object('enrolled', count(*), 'active', count(*) FILTER (WHERE status IN ('active','blocked')),
                            'blocked', count(*) FILTER (WHERE status = 'blocked'),
                            'completed', count(*) FILTER (WHERE status = 'completed'),
                            'failed', count(*) FILTER (WHERE status = 'failed'),
                            'cancelled', count(*) FILTER (WHERE status = 'cancelled'),
                            'last_enrolled_at', max(enrolled_at))
    INTO t FROM ccm.automation_runs WHERE org_id = _org AND automation_id = _automation;
  RETURN t || jsonb_build_object(
    'emails_queued', (SELECT count(*) FROM ccm.messages m WHERE m.org_id = _org AND m.automation_id = _automation AND m.state <> 'draft')
                   + (SELECT count(*) FROM ccm.campaigns c WHERE c.org_id = _org AND c.automation_id = _automation AND c.status <> 'draft'),
    'emails_sent', (SELECT count(*) FROM ccm.send_jobs j JOIN ccm.messages m ON m.message_id = j.message_id
                     WHERE j.org_id = _org AND m.automation_id = _automation AND j.status = 'sent')
                 + (SELECT count(*) FROM ccm.send_jobs j JOIN ccm.campaigns c ON c.campaign_id = j.campaign_id
                     WHERE j.org_id = _org AND c.automation_id = _automation AND j.status = 'sent' AND NOT j.is_test));
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.automation_tz(ccm.orgs), ccm.automation_try_date(text), ccm.automation_html_escape(text),
  ccm.automation_fill_ctx(text, jsonb, boolean), ccm.automation_hist(jsonb, jsonb), ccm.automation_owner_problem(text, uuid, text),
  ccm.automation_wait_until(timestamptz, jsonb, text), ccm.automation_condition(text, uuid, jsonb), ccm.form_public(text, uuid),
  ccm.form_submit(text, uuid, text, text, text, text, uuid, bytea, inet, text), ccm.form_signups_confirm(int),
  ccm.automation_set_status(text, uuid, uuid, text), ccm.automation_enrol_manual(text, uuid, uuid, uuid[], text),
  ccm.automation_enqueue(text, uuid, uuid, timestamptz, jsonb), ccm.automation_cancel_run(text, uuid, uuid),
  ccm.automation_detect_candidates(int), ccm.automation_detect(uuid), ccm.automation_due_runs(int),
  ccm.automation_send_error(text, text), ccm.automation_send(ccm.automation_runs, ccm.automations, jsonb), ccm.automation_advance(uuid),
  ccm.automation_stats(text, uuid)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.automation_owner_problem(text, uuid, text) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.form_public(text, uuid), ccm.form_submit(text, uuid, text, text, text, text, uuid, bytea, inet, text),
  ccm.automation_set_status(text, uuid, uuid, text), ccm.automation_enrol_manual(text, uuid, uuid, uuid[], text),
  ccm.automation_cancel_run(text, uuid, uuid), ccm.automation_stats(text, uuid)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.automation_enqueue(text, uuid, uuid, timestamptz, jsonb) TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.form_signups_confirm(int), ccm.automation_detect_candidates(int), ccm.automation_detect(uuid),
  ccm.automation_due_runs(int), ccm.automation_advance(uuid)
  TO ccm_worker;
RESET ROLE;
