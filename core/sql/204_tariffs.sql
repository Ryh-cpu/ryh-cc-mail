-- Tarifstruktur (Auftrag Lars, 15.12.2026) in der bestehenden Tarif- und Preisverwaltung hinterlegen.
-- Keine neue Abrechnung, keine Buchung (bookable bleibt false), keine Zahlung, keine Preisfreigabe (released_at bleibt NULL:
-- Mandanten sehen keine Preise), keine Änderung bestehender Zuordnungen (orgs.plan_id) oder Freigaben.
-- Wiederholbar: vorhandene Tarife, Preise, Zusatzleistungen und Vereinbarungen werden nicht überschrieben (spätere
-- Änderungen über die Betreiberkonsole bleiben erhalten).
--
-- Neu und additiv: ccm.plans.included_quotas (jsonb) für Kontingente ohne eigene Spalte:
--   mailboxes, domains, marketing_emails_month, trial_days (ganze Zahlen ≥ 0 oder null = unbegrenzt/nicht gesetzt).
--   Wird wie alle Tarifwerte versioniert (plans_version/plans_history) und ist über PUT /api/admin/plans/{plan_id} änderbar.
--   Durchgesetzt werden weiterhin die bestehenden Grenzen (monthly_cap, daily_cap, max_members, max_contacts,
--   storage_bytes, features). mailboxes/domains/trial_days sind hinterlegt und im Controlling sichtbar, aber noch nicht
--   erzwungen (Postfächer erst mit Mailserver; Trial-Ablauf erst mit Registrierung).
SET search_path = '';
SET ROLE ccm_owner;

ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS included_quotas jsonb NOT NULL DEFAULT '{}'::jsonb;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'plans_included_quotas_check') THEN
    ALTER TABLE ccm.plans ADD CONSTRAINT plans_included_quotas_check CHECK (jsonb_typeof(included_quotas) = 'object');
  END IF;
END $$;

-- Versionierung: included_quotas zählt als Tarifänderung (sonst wie 090)
CREATE OR REPLACE FUNCTION ccm.plans_version() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF (NEW.name, NEW.monthly_cap, NEW.features, NEW.external_ref, NEW.price_ref, NEW.max_members, NEW.max_contacts,
        NEW.storage_bytes, NEW.active, NEW.daily_cap, NEW.included_quotas)
       IS NOT DISTINCT FROM
       (OLD.name, OLD.monthly_cap, OLD.features, OLD.external_ref, OLD.price_ref, OLD.max_members, OLD.max_contacts,
        OLD.storage_bytes, OLD.active, OLD.daily_cap, OLD.included_quotas) THEN
      NEW.version := OLD.version; NEW.updated_at := OLD.updated_at; NEW.updated_by := OLD.updated_by;
      RETURN NEW;
    END IF;
    NEW.version := OLD.version + 1;
  ELSE
    NEW.version := 1;
  END IF;
  NEW.updated_at := now();
  NEW.updated_by := coalesce(nullif(current_setting('ccm.actor', true), ''), 'sql:' || session_user);
  RETURN NEW;
END $f$;

-- Betreiber: Tarif anlegen/ändern – wie 090, zusätzlich included_quotas
CREATE OR REPLACE FUNCTION ccm.admin_plan_put(_tok bytea, _plan text, _d jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); d jsonb := coalesce(_d, '{}');
        cur ccm.plans; created boolean := false; errs jsonb := '{}'; k text; out ccm.plans;
BEGIN
  IF _plan IS NULL OR _plan !~ '^[a-z][a-z0-9_-]{1,39}$' THEN PERFORM ccm.fail('invalid', '{"fields": {"plan_id": "invalid"}}'); END IF;
  IF coalesce(jsonb_typeof(d), '') <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  FOR k IN SELECT x FROM jsonb_object_keys(d) x LOOP
    IF k NOT IN ('name','active','monthly_cap','daily_cap','max_members','max_contacts','storage_bytes','features','price_ref',
                 'included_quotas') THEN
      errs := errs || jsonb_build_object(k, 'unknown');
    END IF;
  END LOOP;
  IF d ? 'name' AND (jsonb_typeof(d->'name') <> 'string' OR length(btrim(d->>'name')) NOT BETWEEN 2 AND 80) THEN errs := errs || '{"name": "invalid"}'; END IF;
  IF d ? 'active' AND jsonb_typeof(d->'active') <> 'boolean' THEN errs := errs || '{"active": "invalid"}'; END IF;
  FOREACH k IN ARRAY ARRAY['monthly_cap','daily_cap','max_members','max_contacts','storage_bytes'] LOOP
    IF d ? k AND NOT (jsonb_typeof(d->k) = 'null' AND k <> 'monthly_cap'
                      OR jsonb_typeof(d->k) = 'number' AND (d->>k) ~ '^\d{1,15}$'
                         AND (k = 'storage_bytes' OR (d->>k)::bigint <= 2147483647)
                         AND (k NOT IN ('daily_cap','max_members') OR (d->>k)::bigint > 0)) THEN
      errs := errs || jsonb_build_object(k, 'invalid');
    END IF;
  END LOOP;
  IF d ? 'features' AND (jsonb_typeof(d->'features') <> 'object'
       OR EXISTS (SELECT 1 FROM jsonb_each(d->'features') e WHERE e.key !~ '^[a-z][a-z0-9_]{1,39}$' OR jsonb_typeof(e.value) <> 'boolean')) THEN
    errs := errs || '{"features": "invalid"}';
  END IF;
  IF d ? 'included_quotas' AND (jsonb_typeof(d->'included_quotas') <> 'object'
       OR EXISTS (SELECT 1 FROM jsonb_each(d->'included_quotas') e
                   WHERE e.key NOT IN ('mailboxes','domains','marketing_emails_month','trial_days')
                      OR NOT (jsonb_typeof(e.value) = 'null'
                              OR jsonb_typeof(e.value) = 'number' AND (e.value #>> '{}') ~ '^\d{1,9}$'))) THEN
    errs := errs || '{"included_quotas": "invalid"}';
  END IF;
  IF d ? 'price_ref' AND NOT (jsonb_typeof(d->'price_ref') = 'null'
       OR jsonb_typeof(d->'price_ref') = 'string' AND (d->>'price_ref') ~ '^[A-Za-z0-9_.:/-]{1,100}$') THEN
    errs := errs || '{"price_ref": "invalid"}';
  END IF;
  SELECT * INTO cur FROM ccm.plans WHERE plan_id = _plan FOR UPDATE;
  IF NOT FOUND THEN
    created := true;
    IF NOT d ? 'name' THEN errs := errs || '{"name": "required"}'; END IF;
    IF NOT d ? 'monthly_cap' THEN errs := errs || '{"monthly_cap": "required"}'; END IF;
  END IF;
  IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;

  PERFORM set_config('ccm.actor', 'operator:' || op.display_name, true);
  PERFORM set_config('ccm.reason', rsn, true);
  IF created THEN
    INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, active, daily_cap, max_members, max_contacts, storage_bytes, price_ref,
                          included_quotas)
    VALUES (_plan, btrim(d->>'name'), (d->>'monthly_cap')::int, coalesce(d->'features', '{}'::jsonb),
            coalesce((d->>'active')::boolean, true), (d->>'daily_cap')::int, (d->>'max_members')::int, (d->>'max_contacts')::int,
            (d->>'storage_bytes')::bigint, d->>'price_ref', coalesce(d->'included_quotas', '{}'::jsonb))
    RETURNING * INTO out;
  ELSE
    UPDATE ccm.plans SET
      name = CASE WHEN d ? 'name' THEN btrim(d->>'name') ELSE name END,
      active = CASE WHEN d ? 'active' THEN (d->>'active')::boolean ELSE active END,
      monthly_cap = CASE WHEN d ? 'monthly_cap' THEN (d->>'monthly_cap')::int ELSE monthly_cap END,
      daily_cap = CASE WHEN d ? 'daily_cap' THEN (d->>'daily_cap')::int ELSE daily_cap END,
      max_members = CASE WHEN d ? 'max_members' THEN (d->>'max_members')::int ELSE max_members END,
      max_contacts = CASE WHEN d ? 'max_contacts' THEN (d->>'max_contacts')::int ELSE max_contacts END,
      storage_bytes = CASE WHEN d ? 'storage_bytes' THEN (d->>'storage_bytes')::bigint ELSE storage_bytes END,
      features = CASE WHEN d ? 'features' THEN d->'features' ELSE features END,
      price_ref = CASE WHEN d ? 'price_ref' THEN d->>'price_ref' ELSE price_ref END,
      included_quotas = CASE WHEN d ? 'included_quotas' THEN d->'included_quotas' ELSE included_quotas END
     WHERE plan_id = _plan RETURNING * INTO out;
  END IF;
  IF created OR out.version <> cur.version THEN
    PERFORM ccm.op_log(op, CASE WHEN created THEN 'plan.created' ELSE 'plan.updated' END, NULL, 'plan', _plan,
                       jsonb_build_object('reason', rsn, 'version', out.version, 'changes', d), NULL, _ip);
  END IF;
  RETURN to_jsonb(out) || jsonb_build_object('created', created, 'changed', created OR out.version <> cur.version,
                                             'orgs', (SELECT count(*) FROM ccm.orgs o WHERE o.plan_id = _plan AND o.status <> 'ended'));
END $f$;

-- ===================================================================================================== Tarife
DO $$
DECLARE
  gb bigint := 1073741824;
  base jsonb := '{"ai": false, "forms": true, "inbox": true, "polls": false, "collab": true, "events": true, "archive": false,
                  "support": true, "webmail": true, "ab_tests": false, "segments": true, "tracking": true, "campaigns": true,
                  "mailboxes": true, "migration": false, "retention": true, "api_access": false, "automation": false,
                  "delegation": false, "attachments": true, "custom_fields": true, "contacts_import": true,
                  "preference_center": false}';
  business jsonb;
  free jsonb := '{"ai": false, "forms": false, "inbox": false, "polls": false, "collab": false, "events": false, "archive": false,
                  "support": true, "webmail": false, "ab_tests": false, "segments": false, "tracking": false, "campaigns": true,
                  "mailboxes": false, "migration": false, "retention": true, "api_access": false, "automation": false,
                  "delegation": false, "attachments": true, "custom_fields": false, "contacts_import": true,
                  "preference_center": false}';
  r record;
BEGIN
  business := base || '{"polls": true, "archive": true, "ab_tests": true, "automation": true, "delegation": true,
                        "preference_center": true}';
  PERFORM set_config('ccm.actor', 'migration:204', true);
  PERFORM set_config('ccm.reason', 'Tarifstruktur hinterlegt (Auftrag Lars, 15.12.2026)', true);
  -- monthly_cap = enthaltene Marketing-E-Mails (Plattformversand); KI und Migration sind Zusatzleistungen (Feature-Schalter je Org)
  FOR r IN SELECT * FROM (VALUES
      ('free',         'Free',         0,     1,  100,   NULL::bigint, free,
         '{"mailboxes": 0, "domains": 0, "marketing_emails_month": 0}'::jsonb),
      ('essential',    'Essential',    500,   2,  NULL::int, 5 * gb,   base,
         '{"mailboxes": 3, "domains": 1, "marketing_emails_month": 500}'::jsonb),
      ('business',     'Business',     2000,  5,  NULL, 15 * gb,  business,
         '{"mailboxes": 10, "domains": 2, "marketing_emails_month": 2000}'::jsonb),
      ('professional', 'Professional', 5000,  15, NULL, 50 * gb,  business,
         '{"mailboxes": 30, "domains": 5, "marketing_emails_month": 5000}'::jsonb),
      ('enterprise',   'Enterprise',   15000, 50, NULL, 150 * gb, business || '{"api_access": true}',
         '{"mailboxes": 100, "domains": 15, "marketing_emails_month": 15000}'::jsonb)
    ) AS t(plan_id, name, cap, members, contacts, storage, feats, quotas) LOOP
    INSERT INTO ccm.plans(plan_id, name, monthly_cap, max_members, max_contacts, storage_bytes, features, included_quotas,
                          visibility, bookable, active)
    VALUES (r.plan_id, r.name, r.cap, r.members, r.contacts, r.storage, r.feats, r.quotas, 'public', false, true)
    ON CONFLICT (plan_id) DO NOTHING;
  END LOOP;

  -- Trial: Business-Funktionen, begrenzter Versand (bestehende Grenzen 500/Monat, 50/Tag bleiben), 14 Tage, ohne Zahlungspflicht.
  -- Nur einmal anpassen (solange noch keine Laufzeit hinterlegt ist), spätere Betreiberänderungen bleiben unberührt.
  UPDATE ccm.plans SET features = business, max_members = 5, storage_bytes = 15 * gb, visibility = 'private',
         included_quotas = '{"mailboxes": 10, "domains": 2, "marketing_emails_month": 500, "trial_days": 14}'
   WHERE plan_id = 'trial' AND NOT (included_quotas ? 'trial_days');

  -- Founding Partner: individuell, nicht öffentlich; Grenzen und Funktionen wie der heutige Pilottarif (keine Änderung
  -- bestehender Freigaben – Zuordnung zu einer Organisation bleibt ein bewusster Betreiberschritt).
  INSERT INTO ccm.plans(plan_id, name, monthly_cap, daily_cap, max_members, max_contacts, storage_bytes, features, included_quotas,
                        visibility, bookable, active)
  SELECT 'founding-partner', 'Founding Partner (individuell)', p.monthly_cap, p.daily_cap, p.max_members, p.max_contacts,
         p.storage_bytes, p.features, '{"mailboxes": null, "domains": null, "marketing_emails_month": null}', 'individual', false, true
    FROM ccm.plans p WHERE p.plan_id = 'pilot'
  ON CONFLICT (plan_id) DO NOTHING;
END $$;

-- ===================================================================================================== Preise (Entwurf)
-- Netto, EUR, Region '*' (alle Regionen; regionale Preise/Währungen als weitere Versionen je Region/Währung möglich).
-- Jahrespreis = 12 × Monatspreis × 0,8 (20 % Rabatt). Gültig ab 2026-12-15, NICHT freigegeben.
DO $$
DECLARE r record; v int;
BEGIN
  FOR r IN SELECT * FROM (VALUES ('free', 0), ('essential', 990), ('business', 2490), ('professional', 5990), ('enterprise', 14990),
                                 ('trial', 0), ('founding-partner', 0)) AS t(plan_id, m) LOOP
    SELECT version INTO v FROM ccm.plans WHERE plan_id = r.plan_id;
    CONTINUE WHEN v IS NULL;
    IF NOT EXISTS (SELECT 1 FROM ccm.plan_prices WHERE plan_id = r.plan_id AND currency = 'EUR' AND region = '*' AND billing_interval = 'month') THEN
      INSERT INTO ccm.plan_prices(plan_id, plan_version, currency, region, billing_interval, amount_minor, valid_from, created_by, reason)
      VALUES (r.plan_id, v, 'EUR', '*', 'month', r.m, DATE '2026-12-15', 'migration:204', 'Tarifstruktur 15.12.2026 (netto)');
    END IF;
    IF r.plan_id NOT IN ('trial', 'founding-partner')
       AND NOT EXISTS (SELECT 1 FROM ccm.plan_prices WHERE plan_id = r.plan_id AND currency = 'EUR' AND region = '*' AND billing_interval = 'year') THEN
      INSERT INTO ccm.plan_prices(plan_id, plan_version, currency, region, billing_interval, amount_minor, valid_from, created_by, reason)
      VALUES (r.plan_id, v, 'EUR', '*', 'year', r.m * 12 * 8 / 10, DATE '2026-12-15', 'migration:204',
              'Tarifstruktur 15.12.2026 (netto), jährlich mit 20 % Rabatt');
    END IF;
  END LOOP;
END $$;

-- ===================================================================================================== Zusatzleistungen
-- Laufende Leistungen bekommen einen Monatspreis (Entwurf). „ab“-Preise sind als Einstiegspreis hinterlegt.
-- Einmalige Leistungen (Kollektion, Migration, Einrichtung) haben noch keine Preisversion, weil die Preisverwaltung nur
-- Monats-/Jahresintervalle kennt; ihr Einstiegspreis steht serverseitig in der Beschreibung (keine Buchung, kein Frontend-Preis).
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('extra-user',          10,  'Zusätzlicher Benutzer',              'Additional user',                    290,  NULL),
      ('extra-mailbox',       20,  'Zusätzliches Postfach',              'Additional mailbox',                 190,  NULL),
      ('storage-10gb',        30,  'Speicher +10 GB',                    'Storage +10 GB',                     290,  NULL),
      ('storage-100gb',       31,  'Speicher +100 GB',                   'Storage +100 GB',                    1490, NULL),
      ('marketing-1000',      40,  '1.000 Marketing-E-Mails',            '1,000 marketing emails',             290,  NULL),
      ('marketing-10000',     41,  '10.000 Marketing-E-Mails',           '10,000 marketing emails',            1990, NULL),
      ('ai-quota',            50,  'KI-Kontingent',                      'AI quota',                           490,  'ab 4,90 € monatlich je nach Kontingent'),
      ('premium-templates',   60,  'Premium-Vorlagen',                   'Premium templates',                  990,  'ab 9,90 €'),
      ('custom-collection',   70,  'Individuelle Vorlagenkollektion',    'Custom template collection',         NULL, 'einmalig ab 99 € (Angebot)'),
      ('migration-service',   80,  'Migration',                          'Migration service',                  NULL, 'einmalig ab 49 € (Angebot)'),
      ('business-setup',      90,  'Unternehmenseinrichtung',            'Business setup',                     NULL, 'einmalig ab 149 € (Angebot)'),
      ('white-label',         100, 'White-Label-Erweiterung',            'White-label extension',              2990, 'ab 29,90 € monatlich')
    ) AS t(addon_id, sort, de, en, m, note) LOOP
    INSERT INTO ccm.addons(addon_id, name, description, active, sort, visibility, bookable)
    VALUES (r.addon_id, jsonb_build_object('de', r.de, 'en', r.en),
            CASE WHEN r.note IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('de', r.note) END, true, r.sort, 'private', false)
    ON CONFLICT (addon_id) DO NOTHING;
    IF r.m IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.addon_prices WHERE addon_id = r.addon_id AND currency = 'EUR' AND region = '*'
                                                                     AND billing_interval = 'month') THEN
      INSERT INTO ccm.addon_prices(addon_id, currency, region, billing_interval, amount_minor, valid_from, created_by, reason)
      VALUES (r.addon_id, 'EUR', '*', 'month', r.m, DATE '2026-12-15', 'migration:204', 'Zusatzleistungen 15.12.2026 (netto)');
    END IF;
  END LOOP;
END $$;

-- ===================================================================================================== SheSlays
-- Individuelle Vereinbarung Founding Partner, 0 €; Pilotlaufzeit 90 Tage nur als Vorschlag (unverbindlich), nicht freigegeben.
-- Die Zuordnung der Organisation (orgs.plan_id) bleibt unverändert.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = 'sheslays')
     AND NOT EXISTS (SELECT 1 FROM ccm.org_price_agreements WHERE org_id = 'sheslays' AND plan_id = 'founding-partner') THEN
    INSERT INTO ccm.org_price_agreements(org_id, plan_id, active, currency, billing_interval, amount_minor, valid_from, note,
                                         created_by, reason)
    VALUES ('sheslays', 'founding-partner', true, 'EUR', 'month', 0, DATE '2026-12-15',
            'Founding Partner, 0 €. Vorgeschlagene Pilotlaufzeit 90 Tage – unverbindlich bis zur Bestätigung durch Lars.',
            'migration:204', 'Founding-Partner-Tarif SheSlays (Auftrag Lars, 15.12.2026)');
  END IF;
END $$;

-- ===================================================================================================== Controlling
-- Langfristige Zielmarge 75 %: Organisationen darunter erscheinen als „unwirtschaftlich“ (nur Warnung, keine Sperre).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.ctl_config WHERE key = 'threshold_unprofitable' AND (value->>'min_margin_bp') = '7500') THEN
    INSERT INTO ccm.ctl_config(key, value, created_by, reason)
    VALUES ('threshold_unprofitable', '{"min_contribution_minor": 0, "min_margin_bp": 7500, "include_zero_revenue": true}',
            'migration:204', 'Langfristige Zielmarge 75 % (Auftrag Lars, 15.12.2026)');
  END IF;
END $$;

-- ===================================================================================================== Stripe (nur Zuordnung)
-- Spätere Zahlungsabwicklung, Abos und Rechnungen laufen über Stripe Billing/Payments/Tax. RyhCC Mail bleibt führend für
-- Tarife, Kontingente, Funktionen, Verbrauch und Controlling. Hier nur optionale Zuordnungen lokaler Objekte zu Stripe-IDs;
-- keine Stripe-Aufrufe, keine Webhooks, keine Schlüssel. Eine aktive Integration folgt nur auf ausdrücklichen Auftrag.
--   plan / addon            → product      (prod_…)
--   plan_price / addon_price → price       (price_…)
--   org                      → customer (cus_…), subscription (sub_…)
CREATE TABLE IF NOT EXISTS ccm.stripe_refs (
  local_kind text NOT NULL CHECK (local_kind IN ('plan','addon','plan_price','addon_price','org')),
  local_id text NOT NULL CHECK (length(local_id) BETWEEN 1 AND 64),
  ref_type text NOT NULL CHECK (ref_type IN ('product','price','customer','subscription')),
  stripe_id text NOT NULL CHECK (stripe_id ~ '^(prod|price|cus|sub)_[A-Za-z0-9]{6,64}$'),
  set_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  set_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (local_kind, local_id, ref_type),
  UNIQUE (ref_type, stripe_id),
  CHECK ((local_kind IN ('plan','addon') AND ref_type = 'product')
      OR (local_kind IN ('plan_price','addon_price') AND ref_type = 'price')
      OR (local_kind = 'org' AND ref_type IN ('customer','subscription'))),
  CHECK (split_part(stripe_id, '_', 1) = CASE ref_type WHEN 'product' THEN 'prod' WHEN 'price' THEN 'price'
                                                       WHEN 'customer' THEN 'cus' ELSE 'sub' END));
ALTER TABLE ccm.stripe_refs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.stripe_refs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.stripe_refs;
CREATE POLICY system ON ccm.stripe_refs TO ccm_owner USING (true) WITH CHECK (true);
REVOKE ALL ON ccm.stripe_refs FROM PUBLIC, ccm_app, ccm_worker;

CREATE OR REPLACE FUNCTION ccm.admin_stripe_refs(_tok bytea, _kind text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false);
BEGIN
  IF _kind IS NOT NULL AND _kind NOT IN ('plan','addon','plan_price','addon_price','org') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"local_kind": "invalid"}}');
  END IF;
  RETURN jsonb_build_object('provider', 'stripe', 'integration_active', false, 'items', coalesce((
    SELECT jsonb_agg(jsonb_build_object('local_kind', r.local_kind, 'local_id', r.local_id, 'ref_type', r.ref_type,
                                        'stripe_id', r.stripe_id, 'set_by', r.set_by, 'reason', r.reason, 'set_at', r.set_at)
                     ORDER BY r.local_kind, r.local_id, r.ref_type)
      FROM ccm.stripe_refs r WHERE _kind IS NULL OR r.local_kind = _kind), '[]'::jsonb));
END $f$;

-- Zuordnung setzen (stripe_id) oder entfernen (stripe_id null). Das lokale Objekt muss existieren.
CREATE OR REPLACE FUNCTION ccm.admin_stripe_ref_put(_tok bytea, _p jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason');
        lk text; li text; rt text; sid text; prev text; errs jsonb := '{}'; ok boolean; org text;
BEGIN
  IF coalesce(jsonb_typeof(_p), '') <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  lk := CASE WHEN jsonb_typeof(_p->'local_kind') = 'string' THEN _p->>'local_kind' END;
  li := CASE WHEN jsonb_typeof(_p->'local_id') = 'string' THEN _p->>'local_id' END;
  rt := CASE WHEN jsonb_typeof(_p->'ref_type') = 'string' THEN _p->>'ref_type' END;
  IF lk IS NULL OR lk NOT IN ('plan','addon','plan_price','addon_price','org') THEN errs := errs || '{"local_kind": "invalid"}'; END IF;
  IF li IS NULL OR length(li) NOT BETWEEN 1 AND 64 THEN errs := errs || '{"local_id": "invalid"}'; END IF;
  IF rt IS NULL OR NOT ((lk IN ('plan','addon') AND rt = 'product') OR (lk IN ('plan_price','addon_price') AND rt = 'price')
                        OR (lk = 'org' AND rt IN ('customer','subscription'))) THEN
    errs := errs || '{"ref_type": "invalid"}';
  END IF;
  IF NOT (_p ? 'stripe_id') OR NOT (jsonb_typeof(_p->'stripe_id') = 'null'
       OR jsonb_typeof(_p->'stripe_id') = 'string' AND (_p->>'stripe_id') ~ '^(prod|price|cus|sub)_[A-Za-z0-9]{6,64}$'
          AND split_part(_p->>'stripe_id', '_', 1) = CASE rt WHEN 'product' THEN 'prod' WHEN 'price' THEN 'price'
                                                             WHEN 'customer' THEN 'cus' ELSE 'sub' END) THEN
    errs := errs || '{"stripe_id": "invalid"}';
  END IF;
  IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
  sid := _p->>'stripe_id';
  ok := CASE lk
    WHEN 'plan' THEN EXISTS (SELECT 1 FROM ccm.plans WHERE plan_id = li)
    WHEN 'addon' THEN EXISTS (SELECT 1 FROM ccm.addons WHERE addon_id = li)
    WHEN 'plan_price' THEN li ~ '^\d{1,18}$' AND EXISTS (SELECT 1 FROM ccm.plan_prices WHERE price_id = li::bigint)
    WHEN 'addon_price' THEN li ~ '^\d{1,18}$' AND EXISTS (SELECT 1 FROM ccm.addon_prices WHERE price_id = li::bigint)
    ELSE EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = li) END;
  IF NOT ok THEN PERFORM ccm.fail('not_found'); END IF;
  IF sid IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.stripe_refs WHERE ref_type = rt AND stripe_id = sid
                                    AND (local_kind, local_id) <> (lk, li)) THEN
    PERFORM ccm.fail('conflict', '{"fields": {"stripe_id": "taken"}}');
  END IF;
  SELECT stripe_id INTO prev FROM ccm.stripe_refs WHERE local_kind = lk AND local_id = li AND ref_type = rt;
  IF sid IS NOT NULL THEN
    INSERT INTO ccm.stripe_refs(local_kind, local_id, ref_type, stripe_id, set_by, reason)
    VALUES (lk, li, rt, sid, 'operator:' || op.display_name, rsn)
    ON CONFLICT (local_kind, local_id, ref_type) DO UPDATE SET stripe_id = excluded.stripe_id, set_by = excluded.set_by,
                                                               reason = excluded.reason, set_at = now();
  ELSE
    DELETE FROM ccm.stripe_refs WHERE local_kind = lk AND local_id = li AND ref_type = rt;
  END IF;
  org := CASE WHEN lk = 'org' THEN li END;
  PERFORM ccm.op_log(op, 'billing.stripe_ref', org, lk, li,
                     jsonb_build_object('reason', rsn, 'ref_type', rt, 'previous', prev, 'stripe_id', sid), NULL, _ip);
  RETURN ccm.admin_stripe_refs(_tok, lk);
END $f$;
REVOKE ALL ON FUNCTION ccm.admin_stripe_refs(bytea, text), ccm.admin_stripe_ref_put(bytea, jsonb, text, inet) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.admin_stripe_refs(bytea, text), ccm.admin_stripe_ref_put(bytea, jsonb, text, inet) TO ccm_app;

RESET ROLE;
